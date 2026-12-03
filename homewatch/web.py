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
from urllib.parse import urlsplit

import cv2
import numpy as np
from flask import (Flask, Response, abort, flash, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.security import check_password_hash

from . import __version__, discovery
from .app import HomeWatch
from .config import DEFAULT_OBJECTS, CameraConfig, append_camera
from .faces import Face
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
    def login_required(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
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
        if request.method == "POST" and request.endpoint != "login":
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
            user_ok = hmac.compare_digest(request.form.get("username", ""), hw.cfg.web.username)
            given = request.form.get("password", "")
            if hw.cfg.web.password_hash:
                pw_ok = check_password_hash(hw.cfg.web.password_hash, given)
            else:
                pw_ok = hmac.compare_digest(given, hw.cfg.web.password)
            if user_ok and pw_ok:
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
        return render_template("faces.html", people=hw.facedb.people(), unknown=hw.store.unknown_faces(limit=48),
                               page_title="Faces")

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

    @app.post("/faces/unknown/<int:fid>/enrol")
    @login_required
    def enrol_unknown(fid):
        rec = hw.store.get_unknown_face(fid) or abort(404)
        name = request.form.get("name", "").strip()
        if not name:
            flash("Name is required")
            return _face_back(rec)
        img_path = data / "unknown_faces" / rec["image"]
        emb_path = img_path.with_suffix(".npy")
        crop = cv2.imread(str(img_path))
        if crop is None or not emb_path.exists():
            abort(404)
        hw.facedb.add(name, Face((0, 0, crop.shape[1], crop.shape[0]), 1.0, np.load(emb_path), crop))
        flash(f"Saved as {name} - they'll be recognised from now on")
        return _face_back(rec)

    @app.post("/faces/unknown/<int:fid>/dismiss")
    @login_required
    def dismiss_unknown(fid):
        rec = hw.store.get_unknown_face(fid)
        hw.store.delete_unknown_face(fid)
        return _face_back(rec)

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

        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")

    # ----------------------------------------------------------------- camera discovery
    def _json() -> dict:
        body = request.get_json(silent=True)
        return body if isinstance(body, dict) else {}

    def _bad(msg: str, code: int = 400):
        return jsonify(error=msg), code

    def _rtsp_url_problem(url: str) -> str:
        if not url.lower().startswith("rtsp://"):
            return "The address must start with rtsp://"
        return discovery.host_problem(urlsplit(url).hostname or "")

    @app.get("/cameras/find")
    @login_required
    def find_cameras():
        subnets = discovery.local_subnets()
        return render_template("find.html", subnet=subnets[0] if subnets else "192.168.1.0/24",
                               config_file=hw.cfg.source, page_title="Add camera")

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
        ip, user, password = str(b.get("ip", "")), str(b.get("user", "")), str(b.get("password", ""))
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
        return jsonify(result)

    @app.post("/api/discover/preview")
    @login_required
    def api_discover_preview():
        url = str(_json().get("url", ""))
        problem = _rtsp_url_problem(url)
        if problem:
            return _bad(problem)
        try:
            jpg = discovery.grab_frame_jpeg(url)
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
        name, url = str(b.get("name", "")).strip(), str(b.get("url", "")).strip()
        if not name or len(name) > 60:
            return _bad("Give the camera a name (up to 60 characters).")
        problem = _rtsp_url_problem(url)
        if problem:
            return _bad(problem)
        cam = CameraConfig(name=name, url=url, objects=list(DEFAULT_OBJECTS),
                           face_recognition=bool(b.get("face_recognition", True)))
        if any(c.slug == cam.slug for c in hw.cfg.cameras):
            return _bad(f"There's already a camera called {name!r}.")
        saved = False
        if hw.cfg.source:
            try:
                append_camera(hw.cfg.source, cam)
                saved = True
            except Exception:  # noqa: BLE001 - still start it; the page says it won't survive a restart
                app.logger.warning("Couldn't save the new camera to %s", hw.cfg.source, exc_info=True)
        try:
            hw.add_camera(cam)
        except ValueError:
            return _bad(f"There's already a camera called {name!r}.")
        return jsonify(ok=True, slug=cam.slug, saved=saved)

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

    from .web_pages import register_pages
    from .web_settings import register_settings

    helpers = {"login_required": login_required, "send": _send, "data": data,
               "credential_tag": credential_tag, "throttle": throttle}
    register_pages(app, hw, helpers)
    register_settings(app, hw, helpers)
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
