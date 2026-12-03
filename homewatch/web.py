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

from . import discovery
from .app import HomeWatch
from .config import DEFAULT_OBJECTS, CameraConfig, append_camera
from .faces import Face
from .throttle import LoginThrottle

MAX_LIVE_STREAMS = 8  # each open live view holds one of the server's 16 worker threads
# The Live page uses continuous video only up to this many cameras (so two people watching
# still fit in MAX_LIVE_STREAMS); with more it shows pictures refreshed every second.
MAX_STREAM_TILES = 4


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
        return {"csrf": session["csrf"], "cameras": hw.cfg.cameras, "now": time.time()}

    @app.template_filter("dt")
    def fmt_dt(ts):
        return datetime.fromtimestamp(ts).strftime("%d %b %Y %H:%M:%S") if ts else "—"

    @app.template_filter("dur")
    def fmt_dur(ev):
        if not ev.get("ended"):
            return "live"
        s = int(ev["ended"] - ev["started"])
        return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"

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
    @app.get("/")
    @login_required
    def dashboard():
        status = {s: w.status for s, w in hw.workers.items()}
        return render_template("dashboard.html", status=status, events=hw.store.search(limit=12),
                               max_stream_tiles=MAX_STREAM_TILES)

    @app.get("/camera/<slug>")
    @login_required
    def camera_page(slug):
        cam = next((c for c in hw.cfg.cameras if c.slug == slug), None) or abort(404)
        w = hw.workers.get(slug)
        return render_template("camera.html", cam=cam, status=w.status if w else "disabled",
                               events=hw.store.search(camera=cam.name, limit=12))

    @app.get("/events")
    @login_required
    def events():
        a = request.args
        page = max(1, a.get("page", 1, type=int))
        since = _date(a.get("date"))
        evs = hw.store.search(camera=a.get("camera") or None, label=a.get("label") or None,
                              person=a.get("person") or None, unknown_only=a.get("unknown") == "1",
                              since=since, until=since + 86400 if since else None,
                              limit=48, offset=(page - 1) * 48)
        return render_template("events.html", events=evs, page=page, args=a,
                               labels=hw.store.distinct("labels"), people=hw.store.distinct("people"))

    @app.get("/events/<int:eid>")
    @login_required
    def event_detail(eid):
        ev = hw.store.get(eid) or abort(404)
        return render_template("event.html", ev=ev, unknown=hw.store.unknown_faces(eid),
                               known_people=sorted(hw.facedb.people()))

    @app.post("/events/<int:eid>/delete")
    @login_required
    def event_delete(eid):
        ev = hw.store.get(eid) or abort(404)
        if ev.get("clip"):
            (data / ev["clip"]).unlink(missing_ok=True)
        hw.store.update(eid, clip="")
        with hw.store._conn() as c:  # small enough not to warrant a store method
            c.execute("DELETE FROM unknown_faces WHERE event_id=?", (eid,))
            c.execute("DELETE FROM events WHERE id=?", (eid,))
        flash("Event deleted")
        return redirect(url_for("events"))

    @app.get("/faces")
    @login_required
    def faces():
        return render_template("faces.html", people=hw.facedb.people(), unknown=hw.store.unknown_faces(limit=48))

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

    @app.post("/faces/unknown/<int:fid>/enrol")
    @login_required
    def enrol_unknown(fid):
        rec = hw.store.get_unknown_face(fid) or abort(404)
        name = request.form.get("name", "").strip()
        if not name:
            flash("Name is required")
            return redirect(request.referrer or url_for("faces"))
        img_path = data / "unknown_faces" / rec["image"]
        emb_path = img_path.with_suffix(".npy")
        crop = cv2.imread(str(img_path))
        if crop is None or not emb_path.exists():
            abort(404)
        hw.facedb.add(name, Face((0, 0, crop.shape[1], crop.shape[0]), 1.0, np.load(emb_path), crop))
        flash(f"Saved as {name} - they'll be recognised from now on")
        return redirect(request.referrer or url_for("faces"))

    @app.post("/faces/unknown/<int:fid>/dismiss")
    @login_required
    def dismiss_unknown(fid):
        hw.store.delete_unknown_face(fid)
        return redirect(request.referrer or url_for("faces"))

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
    def _send(path: Path, mimetype=None):
        path = path.resolve()
        if data not in path.parents or not path.is_file():
            abort(404)
        return send_file(path, mimetype=mimetype, conditional=True)

    @app.get("/media/clip/<int:eid>")
    @login_required
    def clip(eid):
        ev = hw.store.get(eid) or abort(404)
        return _send(data / (ev.get("clip") or "missing"), "video/mp4")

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
        jpg = w.live_jpeg() or abort(503)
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
                               config_file=hw.cfg.source)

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
        return jsonify({s: {"status": w.status, "recording": w.event is not None}
                        for s, w in hw.workers.items()})

    @app.get("/api/events")
    @login_required
    def api_events():
        a = request.args
        return jsonify(hw.store.search(camera=a.get("camera"), label=a.get("label"),
                                       person=a.get("person"), unknown_only=a.get("unknown") == "1",
                                       limit=max(1, min(200, a.get("limit", 50, type=int)))))

    return app


def _date(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").timestamp()
    except ValueError:
        return None
