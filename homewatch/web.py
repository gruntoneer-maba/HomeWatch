"""Flask web UI: live view, event search, face management."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
import time
from datetime import datetime
from functools import wraps
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

import cv2
import numpy as np
from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from . import __version__, discovery
from .app import HomeWatch
from .config import DEFAULT_OBJECTS, CameraConfig
from .faces import Face
from .phones import PhoneStore
from .throttle import LoginThrottle

MAX_LIVE_STREAMS = 8  # each open live view holds one of the server's 16 worker threads
# The Live page uses continuous video only up to this many tiles (so two people watching
# still fit in MAX_LIVE_STREAMS); bigger grids show small pictures refreshed quickly.
from .web_pages import MAX_STREAM_TILES  # noqa: E402,F401 - re-exported for tests


def _secret(hw: HomeWatch) -> str:
    if hw.cfg.web.secret_key:
        return hw.cfg.web.secret_key
    p = hw.cfg.data_path / "secret_key"
    if not p.exists():
        p.write_text(secrets.token_hex(32))
        p.chmod(0o600)
    return p.read_text().strip()


def create_app(hw: HomeWatch) -> Flask:
    app = Flask(__name__)
    app.secret_key = _secret(hw)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      MAX_CONTENT_LENGTH=20 * 1024 * 1024, PERMANENT_SESSION_LIFETIME=30 * 86400)
    data: Path = hw.cfg.data_path.resolve()
    cams = {c.slug: c for c in hw.cfg.cameras}
    throttle = LoginThrottle()
    streams = threading.BoundedSemaphore(MAX_LIVE_STREAMS)
    scanning = threading.Lock()  # one network scan at a time

    def credential_tag() -> str:
        """Changes whenever the username or password changes, which signs out existing sessions."""
        material = "\0".join((hw.cfg.web.username, hw.cfg.web.password_hash or hw.cfg.web.password))
        return hmac.new(app.secret_key.encode(), material.encode(), hashlib.sha256).hexdigest()[:32]

    # ----------------------------------------------------------------- auth + csrf
    if getattr(hw, "phones", None) is None:
        hw.phones = PhoneStore(data / "phones.json")

    def phone_signed_in() -> dict | None:
        """The phone making this request, if it sent a valid "Authorization: Bearer" key.
        Browsers never add this header by themselves, so these requests need no CSRF token."""
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        if "phone" not in g:
            g.phone = hw.phones.check(auth[7:].strip(), credential_tag())
        return g.phone

    def password_ok(user: str, given: str) -> bool:
        user_ok = hmac.compare_digest(user, hw.cfg.web.username)
        if hw.cfg.web.password_hash:
            pw_ok = check_password_hash(hw.cfg.web.password_hash, given)
        else:
            pw_ok = hmac.compare_digest(given, hw.cfg.web.password)
        return user_ok and pw_ok

    def login_required(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if request.headers.get("Authorization", "").startswith("Bearer "):
                if phone_signed_in():
                    return fn(*a, **kw)
                return jsonify(error="unauthorised"), 401
            if session.get("user") and not hmac.compare_digest(session.get("cred", ""), credential_tag()):
                session.clear()  # signed in before the password was changed
            if not session.get("user"):
                if request.path.startswith("/api/"):
                    return jsonify(error="unauthorised"), 401
                return redirect(url_for("login", next=request.path))
            return fn(*a, **kw)
        return wrapper

    @app.before_request
    def csrf_protect():
        if request.method == "POST" and request.endpoint not in ("login", "phone_login"):
            if phone_signed_in():
                return
            token = request.form.get("csrf") or request.headers.get("X-CSRF-Token")
            if not token or not hmac.compare_digest(token, session.get("csrf", "")):
                abort(400, "Invalid CSRF token")

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    @app.context_processor
    def inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        ctx = {"csrf": session["csrf"], "cameras": hw.cfg.cameras, "now": time.time(), "ui": hw.cfg.ui,
               "version": __version__}
        rec = getattr(hw, "recovered", None)
        if rec and time.time() - rec["at"] < 86400:
            ctx["recovered"] = rec        # HomeWatch restarted itself after a crash in the last day
        if session.get("user"):
            enabled = [c for c in hw.cfg.cameras if c.enabled]
            ctx.update(cams_enabled=len(enabled),
                       cams_online=sum(1 for c in enabled if getattr(hw.workers.get(c.slug), "status", "") == "online"),
                       unknown_to_review=hw.store.count_unknown_faces(),
                       last_event_id=hw.store.latest_id())
        return ctx

    def _tfmt(with_seconds=False):
        if hw.cfg.ui.clock_24h:
            return "%H:%M:%S" if with_seconds else "%H:%M"
        return "%I:%M:%S %p" if with_seconds else "%I:%M %p"

    app.jinja_env.globals["tfmt"] = _tfmt

    @app.template_filter("dt")
    def fmt_dt(ts):
        return datetime.fromtimestamp(ts).strftime(f"%d %b %Y {_tfmt(True)}") if ts else "—"

    @app.template_filter("time")
    def fmt_time(ts):
        return datetime.fromtimestamp(ts).strftime(_tfmt()).lstrip("0") if ts else "—"

    @app.template_filter("day")
    def fmt_day(ts):
        d = datetime.fromtimestamp(ts).date()
        today = datetime.now().date()
        if d == today:
            return "Today"
        if (today - d).days == 1:
            return "Yesterday"
        return d.strftime("%A %d %B" if d.year == today.year else "%d %B %Y")

    @app.template_filter("ymd")
    def fmt_ymd(ts):
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    @app.template_filter("category")
    def fmt_category(labels):
        from .events import category
        return category(labels)

    @app.template_filter("bytes")
    def fmt_bytes(n):
        n = float(n or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
            n /= 1024

    @app.template_filter("dur")
    def fmt_dur(ev):
        if not ev.get("ended"):
            return "live"
        s = int(ev["ended"] - ev["started"])
        return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"

    @app.get("/favicon.ico")
    def favicon():
        return redirect(url_for("static", filename="favicon.svg"), 301)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            addr = request.remote_addr or "?"
            wait = throttle.retry_after(addr)
            if wait:
                flash(f"Too many wrong passwords. Try again in {int(wait) + 1} seconds.")
                return render_template("login.html"), 429
            if password_ok(request.form.get("username", ""), request.form.get("password", "")):
                throttle.succeeded(addr)
                session.clear()
                session.permanent = True
                session["user"] = hw.cfg.web.username
                session["cred"] = credential_tag()
                nxt = request.args.get("next", "/")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
            if throttle.failed(addr):
                flash("Too many wrong passwords. Please wait before trying again.")
            else:
                flash("Wrong username or password")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ----------------------------------------------------------------- pages

    @app.get("/events")
    @login_required
    def events():
        a = request.args
        page = max(1, a.get("page", 1, type=int))
        since = _date(a.get("date"))
        evs = hw.store.search(camera=a.get("camera") or None, label=a.get("label") or None,
                              person=a.get("person") or None, unknown_only=a.get("unknown") == "1",
                              since=since, until=since + 86400 if since else None,
                              starred_only=a.get("starred") == "1", limit=48, offset=(page - 1) * 48)
        return render_template("events.html", events=evs, page=page, args=a, page_title="Events",
                               labels=hw.store.distinct("labels"), people=hw.store.distinct("people"))

    @app.get("/events/<int:eid>")
    @login_required
    def event_detail(eid):
        ev = hw.store.get(eid) or abort(404)
        older, newer = hw.store.neighbours(eid)
        cam_slug = next((c.slug for c in hw.cfg.cameras if c.name == ev["camera"]), None)
        return render_template("event.html", ev=ev, unknown=hw.store.unknown_faces(eid), older=older, newer=newer,
                               cam_slug=cam_slug,
                               known_people=sorted(hw.facedb.people()), page_title=ev["camera"])

    @app.post("/events/<int:eid>/delete")
    @login_required
    def event_delete(eid):
        older, newer = hw.store.neighbours(eid)
        if not hw.delete_event(eid):
            abort(404)
        flash("Event deleted")
        nxt = request.form.get("next")
        if nxt == "neighbour" and (older or newer):
            return redirect(url_for("event_detail", eid=older or newer))
        return redirect(url_for("events"))

    @app.post("/events/<int:eid>/star")
    @login_required
    def event_star(eid):
        ev = hw.store.get(eid) or abort(404)
        hw.store.set_starred(eid, not ev.get("starred"))
        if request.headers.get("Accept") == "application/json":
            return jsonify(starred=not ev.get("starred"))
        return redirect(url_for("event_detail", eid=eid))

    @app.post("/events/delete-many")
    @login_required
    def events_delete_many():
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:500]
        n = sum(1 for i in ids if hw.delete_event(i))
        flash(f"Deleted {n} event{'s' if n != 1 else ''}")
        return events()  # the form posts with the page's filters in its address, so the same list shows again

    @app.get("/faces")
    @login_required
    def faces():
        page = max(1, request.args.get("page", 1, type=int))
        per = 120
        faces = hw.store.face_gallery(limit=per, offset=(page - 1) * per)
        groups = _group_faces(faces, data / "unknown_faces", hw.facedb)
        total = hw.store.count_unknown_faces()
        return render_template("faces.html", people=hw.facedb.people(), groups=groups, total=total,
                               page=page, more=total > page * per, page_title="Faces")

    @app.post("/faces/upload")
    @login_required
    def faces_upload():
        name = request.form.get("name", "").strip()
        files = request.files.getlist("images")
        if not name or not files:
            flash("Give a name and at least one photo")
            return redirect(url_for("faces"))
        added, skipped = 0, 0
        for f in files:
            img = cv2.imdecode(np.frombuffer(f.read(), np.uint8), cv2.IMREAD_COLOR)
            found = hw.face_engine.find_faces(img, 30) if img is not None else []
            if not found:
                skipped += 1
                continue
            best = max(found, key=lambda x: (x.box[2] - x.box[0]) * (x.box[3] - x.box[1]))
            hw.facedb.add(name, best)
            added += 1
        flash(f"Added {added} photo(s) for {name}" + (f"; {skipped} had no clear face" if skipped else ""))
        return redirect(url_for("faces"))

    def _face_back(rec):
        """Back to the event page if the form came from there (form field back=event), else Faces."""
        if request.form.get("back") == "event" and rec and hw.store.get(rec["event_id"]):
            return redirect(url_for("event_detail", eid=int(rec["event_id"])))
        return redirect(url_for("faces"))

    def _unknown_files(rec) -> tuple[Path, Path]:
        img = data / "unknown_faces" / Path(rec["image"]).name
        return img, img.with_suffix(".npy")

    def _forget_unknown(rec):
        hw.store.delete_unknown_face(rec["id"])
        for f in _unknown_files(rec):
            f.unlink(missing_ok=True)

    def _enrol(rec, name: str) -> bool:
        """Make an unknown face a known person's photo, and put the name on its event."""
        img_path, emb_path = _unknown_files(rec)
        crop = cv2.imread(str(img_path))
        if crop is None or not emb_path.exists():
            return False
        hw.facedb.add(name, Face((0, 0, crop.shape[1], crop.shape[0]), 1.0, np.load(emb_path), crop))
        hw.store.name_event_face(rec["event_id"], name)
        _forget_unknown(rec)
        return True

    def _clean_name(raw: str) -> str:
        return " ".join((raw or "").split())[:60]

    @app.post("/faces/unknown/<int:fid>/enrol")
    @login_required
    def enrol_unknown(fid):
        rec = hw.store.get_unknown_face(fid) or abort(404)
        name = _clean_name(request.form.get("name", ""))
        if not name:
            flash("Name is required")
            return _face_back(rec)
        if not _enrol(rec, name):
            abort(404)
        flash(f"Saved as {name} - they'll be recognised from now on")
        return _face_back(rec)

    @app.post("/faces/unknown/<int:fid>/dismiss")
    @login_required
    def dismiss_unknown(fid):
        rec = hw.store.get_unknown_face(fid)
        if rec:
            _forget_unknown(rec)
        return _face_back(rec)

    def _picked():
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:500]
        return [r for r in (hw.store.get_unknown_face(i) for i in ids) if r]

    @app.post("/faces/gallery/assign")
    @login_required
    def gallery_assign():
        name = _clean_name(request.form.get("name", ""))
        recs = _picked()
        if not name or not recs:
            flash("Choose some faces and type a name", "error")
            return redirect(url_for("faces"))
        added = sum(1 for r in recs if _enrol(r, name))
        flash(f"Added {added} photo{'s' if added != 1 else ''} to {name}. They'll be recognised from now on")
        return redirect(url_for("faces"))

    @app.post("/faces/gallery/dismiss")
    @login_required
    def gallery_dismiss():
        recs = _picked()
        for r in recs:
            _forget_unknown(r)
        flash(f"Removed {len(recs)} face{'s' if len(recs) != 1 else ''} from the gallery")
        return redirect(url_for("faces"))

    @app.post("/faces/sample/<int:fid>/delete")
    @login_required
    def delete_sample(fid):
        hw.facedb.delete_sample(fid)
        return redirect(url_for("faces"))

    @app.post("/faces/person/delete")
    @login_required
    def delete_person():
        hw.facedb.delete_person(request.form.get("name", ""))
        flash("Person removed")
        return redirect(url_for("faces"))

    # ----------------------------------------------------------------- media
    def _send(path: Path, mimetype=None, root: Path | None = None, download: str | None = None):
        path = path.resolve()
        root = (root or data).resolve()
        if root not in path.parents or not path.is_file():
            abort(404)
        return send_file(path, mimetype=mimetype, conditional=True,
                         as_attachment=bool(download), download_name=download)

    @app.get("/media/clip/<int:eid>")
    @login_required
    def clip(eid):
        ev = hw.store.get(eid) or abort(404)
        if not ev.get("clip"):
            abort(404)
        name = None
        if request.args.get("download"):
            stamp = datetime.fromtimestamp(ev["started"]).strftime("%Y-%m-%d_%H-%M-%S")
            name = f"{ev['camera']}_{stamp}.mp4".replace(" ", "_")
        return _send(hw.cfg.clip_file(ev["clip"]), "video/mp4", root=hw.cfg.clips_path, download=name)

    @app.get("/media/snapshot/<int:eid>")
    @login_required
    def snapshot(eid):
        ev = hw.store.get(eid) or abort(404)
        return _send(data / "snapshots" / (ev.get("snapshot") or "missing"), "image/jpeg")

    @app.get("/media/unknown/<int:fid>")
    @login_required
    def unknown_img(fid):
        rec = hw.store.get_unknown_face(fid) or abort(404)
        return _send(data / "unknown_faces" / rec["image"], "image/jpeg")

    @app.get("/media/known/<int:fid>")
    @login_required
    def known_img(fid):
        return _send(data / "known_faces" / f"{fid}.jpg", "image/jpeg")

    @app.get("/live/<slug>.jpg")
    @login_required
    def live_jpg(slug):
        w = hw.workers.get(slug) or abort(404)
        width = request.args.get("w", type=int)
        width = min(1280, max(160, width)) if width else None
        jpg = w.live_jpeg(width) or abort(503)
        return Response(jpg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/stream/<slug>")
    @login_required
    def stream(slug):
        w = hw.workers.get(slug) or abort(404)
        if not streams.acquire(blocking=False):
            abort(503, "Too many live views open - close one and try again")

        def gen():
            last = None
            try:
                while True:
                    jpg = w.live_jpeg()
                    if jpg is not None and jpg is not last:
                        last = jpg
                        yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
                    time.sleep(0.1)
            finally:  # runs when the viewer disconnects
                streams.release()

        # never kept: a cached copy would show one frozen picture instead of the stream
        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"})

    # ----------------------------------------------------------------- camera discovery
    def _json() -> dict:
        body = request.get_json(silent=True)
        return body if isinstance(body, dict) else {}

    def _bad(msg: str, code: int = 400):
        return jsonify(error=msg), code

    def _login(user: str, password: str) -> tuple[str, str]:
        """Empty login boxes mean "use the default camera login from Settings". The saved password
        stays on the server: addresses sent back to the page carry only the username."""
        d = hw.cfg.discovery
        if not user and not password and d.username:
            return d.username, ""
        return user, password

    def _with_default_password(url: str, user: str, password: str) -> str:
        """Password to use when talking to the camera (the default one if the boxes were empty)."""
        return password or (hw.cfg.discovery.password if user == hw.cfg.discovery.username else "")

    def _fill_default_password(url: str) -> str:
        """rtsp://admin@ip/... from the page + the saved default password -> the address to use."""
        from .web_settings import join_url

        p = urlsplit(url)
        d = hw.cfg.discovery
        if p.password or not d.password or not p.username or unquote(p.username) != d.username:
            return url
        return join_url(url.replace(f"{p.username}:@", f"{p.username}@", 1), d.password)

    def _rtsp_url_problem(url: str) -> str:
        if not url.lower().startswith("rtsp://"):
            return "The address must start with rtsp://"
        return discovery.host_problem(urlsplit(url).hostname or "")

    @app.get("/cameras/find")
    @login_required
    def find_cameras():
        subnets = discovery.local_subnets()
        return render_template("find.html", subnet=subnets[0] if subnets else "192.168.1.0/24",
                               config_file=hw.cfg.source, page_title="Add camera",
                               default_user=hw.cfg.discovery.username,
                               default_password_set=bool(hw.cfg.discovery.password),
                               max_channels=discovery.MAX_CHANNELS)

    @app.post("/api/discover")
    @login_required
    def api_discover():
        subnet = str(_json().get("subnet", "")).strip()
        problem = discovery.network_problem(subnet) if subnet else ""
        if problem:
            return _bad(problem)
        if not scanning.acquire(blocking=False):
            return _bad("A scan is already running - wait for it to finish.", 409)
        try:
            found: dict[str, dict] = {}
            for d in discovery.ws_discover(timeout=3):
                found[d["ip"]] = {**d, "onvif": bool(d["xaddrs"]), "rtsp_ports": [], "http_ports": []}
            for d in (discovery.scan_subnet(subnet) if subnet else []):
                entry = found.setdefault(d["ip"], {"ip": d["ip"], "xaddrs": [], "onvif": False})
                entry["rtsp_ports"], entry["http_ports"] = d["rtsp_ports"], d["http_ports"]
            configured = {urlsplit(c.url).hostname for c in hw.cfg.cameras}
            for entry in found.values():
                entry["configured"] = entry["ip"] in configured
            return jsonify(cameras=sorted(found.values(), key=lambda d: ipaddress.ip_address(d["ip"])))
        finally:
            scanning.release()

    @app.post("/api/discover/streams")
    @login_required
    def api_discover_streams():
        b = _json()
        ip = str(b.get("ip", ""))
        user, typed = _login(str(b.get("user", "")).strip(), str(b.get("password", "")))
        password = _with_default_password("", user, typed)
        xaddr = str(b.get("xaddr", ""))
        problem = discovery.host_problem(ip)
        if problem:
            return _bad(problem)
        try:
            port = int(b.get("rtsp_port") or 554)
        except (TypeError, ValueError):
            port = 0
        if not 1 <= port <= 65535:
            return _bad("The RTSP port must be a number from 1 to 65535.")
        result = {"found": [], "error": "", "method": ""}
        if xaddr:
            result = {**discovery.onvif_streams(xaddr, user, password), "method": "ONVIF"}
        if not result["found"]:
            onvif_error = result["error"]
            result = {**discovery.find_rtsp_paths(ip, port, user, password), "method": "RTSP paths"}
            if onvif_error and not result["found"]:
                result["error"] = f"{onvif_error} {result['error']}".strip()
        if not typed:  # used the saved default password: don't send it to the page
            for s_ in result["found"]:
                s_["url"] = discovery.with_credentials(_strip_login(s_["url"]), user, "")
        result["used_default"] = not typed and user == hw.cfg.discovery.username and bool(user)
        return jsonify(result)

    probing = threading.Semaphore(2)  # recorders don't like many probes at once

    @app.post("/api/discover/channels")
    @login_required
    def api_discover_channels():
        b = _json()
        ip = str(b.get("ip", ""))
        problem = discovery.host_problem(ip)
        if problem:
            return _bad(problem)
        try:
            port = int(b.get("rtsp_port") or 554)
            channels = int(b.get("channels") or 16)
        except (TypeError, ValueError):
            return _bad("Port and number of channels must be numbers.")
        if not 1 <= port <= 65535:
            return _bad("The RTSP port must be a number from 1 to 65535.")
        if not 1 <= channels <= discovery.MAX_CHANNELS:
            return _bad(f"Choose 1 to {discovery.MAX_CHANNELS} channels.")
        stream = str(b.get("stream", "sub"))
        if stream not in ("sub", "main", "both"):
            return _bad("Choose sub, main or both.")
        user, typed = _login(str(b.get("user", "")).strip(), str(b.get("password", "")))
        password = _with_default_password("", user, typed)
        if not probing.acquire(blocking=False):
            return _bad("Another recorder is being checked - wait for it to finish.", 409)
        try:
            result = discovery.find_nvr_channels(ip, port, user, password, channels=channels, stream=stream)
        finally:
            probing.release()
        if not typed:
            for ch in result["found"]:
                ch["url"] = discovery.with_credentials(_strip_login(ch["url"]), user, "")
        return jsonify(result)

    @app.post("/api/discover/preview")
    @login_required
    def api_discover_preview():
        url = str(_json().get("url", ""))
        problem = _rtsp_url_problem(url)
        if problem:
            return _bad(problem)
        try:
            jpg = discovery.grab_frame_jpeg(_fill_default_password(url))
        except Exception:  # noqa: BLE001 - details go to the log, not the browser
            app.logger.warning("Test picture failed", exc_info=True)
            jpg = None
        if not jpg:
            return _bad("Couldn't get a picture from this address.", 422)
        return Response(jpg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/cameras/add")
    @login_required
    def add_camera():
        b = _json()
        err = _start_camera(str(b.get("name", "")).strip(), str(b.get("url", "")).strip(),
                            bool(b.get("face_recognition", True)))
        if err:
            return _bad(err)
        saved = False
        try:
            # same writer as the Settings pages: keeps ${ENV} secrets and a .bak of a hand-written file
            saved = hw.save()
        except Exception:  # noqa: BLE001 - it's running; the page says it won't survive a restart
            app.logger.warning("Couldn't save the new camera to %s", hw.cfg.source, exc_info=True)
        return jsonify(ok=True, slug=CameraConfig(name=str(b.get("name", "")).strip(), url="").slug, saved=saved)

    def _start_camera(name: str, url: str, faces: bool = True) -> str:
        """Add and start one camera; returns why not ('' when it worked)."""
        if not name or len(name) > 60:
            return "Give the camera a name (up to 60 characters)."
        problem = _rtsp_url_problem(url)
        if problem:
            return problem
        cam = CameraConfig(name=name, url=_fill_default_password(url), objects=list(DEFAULT_OBJECTS),
                           face_recognition=faces)
        try:
            hw.add_camera(cam)
        except ValueError:
            return f"There's already a camera called {name!r}."
        return ""

    @app.post("/cameras/add-many")
    @login_required
    def add_many_cameras():
        """Add several recorder channels at once, saving the settings once at the end."""
        items = _json().get("cameras")
        if not isinstance(items, list) or not 1 <= len(items) <= discovery.MAX_CHANNELS * 2:
            return _bad("Choose the channels to add.")
        results = []
        for it in items:
            it = it if isinstance(it, dict) else {}
            name = str(it.get("name", "")).strip()
            err = _start_camera(name, str(it.get("url", "")).strip(), bool(it.get("face_recognition", True)))
            results.append({"name": name, "ok": not err, "error": err})
        saved = False
        if any(r["ok"] for r in results):
            try:
                saved = hw.save()
            except Exception:  # noqa: BLE001
                app.logger.warning("Couldn't save the new cameras to %s", hw.cfg.source, exc_info=True)
        return jsonify(results=results, saved=saved)

    # ----------------------------------------------------------------- JSON API
    @app.get("/api/status")
    @login_required
    def api_status():
        return jsonify(_status(hw))

    @app.get("/api/events")
    @login_required
    def api_events():
        a = request.args
        return jsonify(hw.store.search(camera=a.get("camera"), label=a.get("label"),
                                       person=a.get("person"), unknown_only=a.get("unknown") == "1",
                                       limit=max(1, min(200, a.get("limit", 50, type=int)))))

    from .web_mobile import register_mobile
    from .web_pages import register_pages
    from .web_settings import register_settings

    helpers = {"login_required": login_required, "send": _send, "data": data,
               "credential_tag": credential_tag, "throttle": throttle, "password_ok": password_ok,
               "status": lambda: _status(hw)}
    register_pages(app, hw, helpers)
    register_settings(app, hw, helpers)
    register_mobile(app, hw, helpers)
    return app


def _date(s: str | None) -> float | None:
    if not s:
        return None
    try:
        d = datetime.strptime(s, "%Y-%m-%d")
        return d.timestamp() if 2000 <= d.year <= 2100 else None
    except (ValueError, OSError, OverflowError):  # Windows can't convert dates near 1970
        return None


def _status(hw: HomeWatch) -> dict:
    now = time.time()
    out = {}
    for s, w in list(hw.workers.items()):
        out[s] = {"status": w.status, "recording": w.event is not None, "fps": round(getattr(w, "fps", 0.0), 1),
                  "last_frame_age": round(now - w.last_frame_at, 1) if getattr(w, "last_frame_at", 0) else None}
    return out


def _strip_login(url: str) -> str:
    """rtsp://user:pass@host/x -> rtsp://host/x"""
    p = urlsplit(url)
    host = p.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment))


def _group_faces(faces: list[dict], folder: Path, facedb, same: float = 0.45) -> list[dict]:
    """Put look-alike unknown faces together (each joins the first group whose first face it
    matches), biggest groups first, each with a suggested known person if one is close."""
    groups: list[dict] = []
    for f in faces:
        try:
            emb = np.load(folder / Path(f["image"]).with_suffix(".npy").name)
        except (OSError, ValueError):
            emb = None
        f = {**f, "camera": f.get("camera") or "", "started": f.get("started") or f.get("created")}
        home = None
        if emb is not None:
            for g in groups:
                if g["emb"] is not None and float(g["emb"] @ emb) >= same:
                    home = g
                    break
        if home is None:
            groups.append({"emb": emb, "faces": [f]})
        else:
            home["faces"].append(f)
    for g in groups:
        g["suggest"] = None
        if g["emb"] is not None and getattr(facedb, "_names", None):
            sims = facedb._matrix @ g["emb"]
            best = int(np.argmax(sims))
            if float(sims[best]) >= 0.3:
                g["suggest"] = facedb._names[best]
        g.pop("emb")
    groups.sort(key=lambda g: -len(g["faces"]))
    return groups
