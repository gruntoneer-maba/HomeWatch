"""Settings and System pages: everything in config.yaml can be changed from the web page.

Changes to cameras, detection thresholds, Home Assistant and the look of the app apply at once.
Folders, the web address/port and the GPU setting apply after a restart (one button).
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from flask import (
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from . import __version__, discovery
from .config import DEVICES, LAYOUTS, CameraConfig, config_dict
from .detector import COCO_CLASSES
from .gpus import describe
from .recorder import ENCODER_NAMES, ENCODERS
from .safety import safe_folder
from .streams import main_stream_for, stream_answers, sub_stream_for

COMMON_OBJECTS = ["person", "car", "truck", "bus", "motorcycle", "bicycle", "dog", "cat", "bird",
                  "horse", "backpack", "handbag", "suitcase", "umbrella"]
SECTIONS = [("general", "General", "i-sliders"), ("cameras", "Cameras", "i-cctv"),
            ("detection", "Detection", "i-eye"), ("recording", "Recording & storage", "i-hdd"),
            ("notifications", "Home Assistant & alerts", "i-bell"), ("email", "Email alerts", "i-mail"),
            ("access", "Sign-in & access", "i-shield"),
            ("system", "System", "i-chip")]


# ------------------------------------------------------------------ log buffer for the System page
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _RingHandler(logging.Handler):
    def __init__(self, size=400):
        super().__init__(logging.INFO)
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))

    def emit(self, record):
        if record.name in ("werkzeug", "waitress") or record.name.startswith("waitress."):
            return  # one line per web request would drown everything else
        try:
            self.lines.append(_ANSI.sub("", self.format(record)))
        except Exception:  # noqa: BLE001
            pass


ENCODER_CHOICES = ("auto", *ENCODERS)
RING = _RingHandler()


def _attach_ring():
    root = logging.getLogger()
    if RING not in root.handlers:
        root.addHandler(RING)
        if root.level > logging.INFO or root.level == logging.NOTSET:
            root.setLevel(logging.INFO)


# ------------------------------------------------------------------ helpers
def split_url(url: str) -> tuple[str, str]:
    """('rtsp://user@host/path', 'password') - the password is never sent to the browser."""
    p = urlsplit(url)
    if p.password is None:
        return url, ""
    host = p.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{quote(unquote(p.username or ''), safe='')}@{host}" + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment)), unquote(p.password)


def join_url(url: str, password: str) -> str:
    """Put a password into an rtsp://user@host/... address."""
    p = urlsplit(url)
    if not password or p.password is not None or not p.hostname:
        return url
    host = p.hostname if ":" not in p.hostname else f"[{p.hostname}]"
    user = quote(unquote(p.username or ""), safe="")
    netloc = f"{user}:{quote(password, safe='')}@{host}" + (f":{p.port}" if p.port else "")
    return urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment))


def url_problem(url: str) -> str:
    if not url.lower().startswith("rtsp://"):
        return "The camera address must start with rtsp://"
    return discovery.host_problem(urlsplit(url).hostname or "")


def path_problem(raw: str, extra_roots: list[str] | None = None) -> str:
    """Why this folder can't be used ('' if it can). Creates it if needed."""
    return safe_folder(raw, extra_roots)[0]


def _f(form, key, lo, hi, default, cast=float):
    try:
        v = cast(form.get(key, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def register_settings(app, hw, h):
    login_required = h["login_required"]
    credential_tag = h["credential_tag"]
    cfg = hw.cfg
    _attach_ring()
    if not hasattr(hw, "restart_needed"):
        hw.restart_needed = set()
    hw.pending_moves = getattr(hw, "pending_moves", [])

    def own_roots() -> list[str]:
        """HomeWatch's own folders are always allowed (e.g. moving back to the default)."""
        roots = [str(cfg.data_path.resolve().parent), str(cfg.clips_path.resolve().parent)]
        if cfg.source:
            roots.append(str(Path(cfg.source).resolve().parent))
        return roots

    def page(name, **kw):
        return render_template(f"settings/{name}.html", section=name, sections=SECTIONS,
                               page_title="System" if name == "system" else "Settings",
                               restart_needed=sorted(hw.restart_needed), can_restart=bool(hw.restart),
                               can_shutdown=bool(hw.shutdown),
                               config_file=cfg.source, **kw)

    def persist(message: str, restart_reason: str | None = None):
        if restart_reason:
            hw.restart_needed.add(restart_reason)
        try:
            saved = hw.save()
        except Exception as e:  # noqa: BLE001
            app.logger.warning("Couldn't save settings", exc_info=True)
            flash(f"Couldn't save the settings file: {e}", "error")
            return
        flash(message if saved else f"{message} (there's no settings file, so this lasts until HomeWatch restarts)")

    @app.get("/settings")
    @login_required
    def settings_home():
        return redirect(url_for("settings_general"))

    # ------------------------------------------------------------------ general
    @app.route("/settings/general", methods=["GET", "POST"])
    @login_required
    def settings_general():
        if request.method == "POST":
            f = request.form
            title = f.get("title", "").strip()[:40] or "HomeWatch"
            theme = f.get("theme") if f.get("theme") in ("dark", "light", "auto") else "dark"
            layout = _f(f, "live_layout", 1, 16, 4, int)
            cfg.ui = replace(cfg.ui, title=title, theme=theme, clock_24h=f.get("clock_24h") == "1",
                             live_layout=layout if layout in LAYOUTS else 4,
                             live_refresh_ms=_f(f, "live_refresh_ms", 200, 5000, 500, int))
            persist("General settings saved")
            return redirect(url_for("settings_general"))
        return page("general", layouts=LAYOUTS)

    # ------------------------------------------------------------------ cameras
    @app.get("/settings/cameras")
    @login_required
    def settings_cameras():
        rows = []
        for c in cfg.cameras:
            w = hw.workers.get(c.slug)
            rows.append({"cam": c, "status": w.status if w else "disabled", "fps": round(getattr(w, "fps", 0), 1) if w else 0,
                         "host": urlsplit(c.url).hostname or c.url,
                         "switchable": not c.record_url and sub_stream_for(c.url) is not None})
        return page("cameras", rows=rows, d=cfg.discovery)

    @app.post("/settings/cameras/default-login")
    @login_required
    def settings_default_login():
        f = request.form
        user = f.get("username", "").strip()[:64]
        pw = f.get("password", "")
        if f.get("clear") == "1" or not user:
            cfg.discovery = replace(cfg.discovery, username="", password="")
            persist("Default camera login removed")
        else:
            keep = cfg.discovery.password if user == cfg.discovery.username else ""
            cfg.discovery = replace(cfg.discovery, username=user, password=pw or keep)
            persist("Default camera login saved. Add camera uses it when the login boxes are left empty")
        return redirect(url_for("settings_cameras"))

    @app.get("/settings/cameras/new")
    @app.get("/settings/cameras/<slug>")
    @login_required
    def settings_camera(slug=None):
        cam = next((c for c in cfg.cameras if c.slug == slug), None) if slug else CameraConfig(name="", url="")
        if cam is None:
            abort(404)
        url, password = split_url(cam.url)
        record_url, _ = split_url(cam.record_url) if cam.record_url else ("", "")
        return page("camera", cam=cam, slug=slug, url=url, has_password=bool(password),
                    record_url=record_url, suggested_main=main_stream_for(url) or "",
                    common=COMMON_OBJECTS, more=[c for c in COCO_CLASSES if c not in COMMON_OBJECTS],
                    has_picture=bool(slug and hw.workers.get(slug)))

    def _camera_from_form(old: CameraConfig | None) -> CameraConfig:
        f = request.form
        name = f.get("name", "").strip()
        if not name or len(name) > 60:
            raise ValueError("Give the camera a name (up to 60 characters).")
        url = f.get("url", "").strip()
        password = f.get("password", "")
        if not password and old:
            old_url, old_pw = split_url(old.url)
            if old_pw and urlsplit(url).hostname == urlsplit(old_url).hostname \
                    and urlsplit(url).username == urlsplit(old_url).username:
                password = old_pw  # left blank: keep the saved password
        full = join_url(url, password)
        if not old or full != old.url:
            problem = url_problem(full)
            if problem:
                raise ValueError(problem)
        objects = [o for o in f.getlist("objects") if o in COCO_CLASSES] or ["person"]
        zone = None
        try:
            pts = json.loads(f.get("zone") or "null")
            if isinstance(pts, list) and len(pts) >= 3:
                zone = [[round(min(1, max(0, float(x))), 4), round(min(1, max(0, float(y))), 4)] for x, y in pts[:40]]
        except (ValueError, TypeError):
            zone = old.zone if old else None
        record_url = f.get("record_url", "").strip()
        if record_url:
            rp, ru = urlsplit(record_url), urlsplit(full)
            if not rp.password and ru.password and rp.hostname == ru.hostname and rp.username == ru.username:
                record_url = join_url(record_url, unquote(ru.password))   # same camera: same password
            if not old or record_url != old.record_url:
                problem = url_problem(record_url)
                if problem:
                    raise ValueError(f"Recording stream: {problem}")
        return CameraConfig(
            name=name, url=full, record_url=record_url, enabled="enabled" in f, record="record" in f,
            face_recognition="face_recognition" in f, notify="notify" in f, objects=objects,
            min_confidence=round(_f(f, "min_confidence", 0.2, 0.95, 0.5), 2),
            motion_threshold=round(_f(f, "motion_pct", 0.05, 10, 0.4) / 100, 5),
            analysis_fps=_f(f, "analysis_fps", 1, 15, 5), record_fps=_f(f, "record_fps", 2, 25, 10), zone=zone)

    @app.post("/settings/cameras/save")
    @login_required
    def settings_camera_save():
        old_slug = request.form.get("old_slug") or None
        old = next((c for c in cfg.cameras if c.slug == old_slug), None) if old_slug else None
        if old_slug and not old:
            abort(404)
        try:
            cam = _camera_from_form(old)
            if old:
                hw.update_camera(old_slug, cam)
            else:
                hw.add_camera(cam)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("settings_camera", slug=old.slug) if old else url_for("settings_camera"))
        persist(f"Saved {cam.name}")
        return redirect(url_for("settings_cameras"))

    @app.post("/settings/cameras/two-streams")
    @login_required
    def settings_two_streams():
        """Watch each camera's small stream and record its main stream (copied, not decoded)."""
        changed, skipped = [], []
        for c in list(cfg.cameras):
            if c.record_url:
                continue
            sub = sub_stream_for(c.url)
            if not sub or not stream_answers(sub):
                skipped.append(c.name)
                continue
            hw.update_camera(c.slug, replace(c, url=sub, record_url=c.url))
            changed.append(c.name)
        if changed:
            persist(f"Now watching the small stream and recording the main stream for: {', '.join(changed)}")
        if skipped:
            flash("Left as they were (no small stream found): " + ", ".join(skipped)
                  + ". You can set them by hand on each camera's page.", "error" if not changed else "info")
        if not changed and not skipped:
            flash("Every camera already uses two streams.")
        return redirect(url_for("settings_cameras"))

    @app.post("/settings/cameras/<slug>/delete")
    @login_required
    def settings_camera_delete(slug):
        cam = hw.remove_camera(slug) or abort(404)
        persist(f"Removed {cam.name}. Its recordings stay until they get old enough to be cleared")
        return redirect(url_for("settings_cameras"))

    @app.post("/settings/cameras/<slug>/toggle")
    @login_required
    def settings_camera_toggle(slug):
        cam = next((c for c in cfg.cameras if c.slug == slug), None) or abort(404)
        hw.update_camera(slug, replace(cam, enabled=not cam.enabled))
        persist(f"{cam.name} {'paused' if cam.enabled else 'switched on'}")
        return redirect(url_for("settings_cameras"))

    @app.post("/settings/cameras/<slug>/move")
    @login_required
    def settings_camera_move(slug):
        hw.move_camera(slug, -1 if request.form.get("dir") == "up" else 1)
        persist("Camera order saved")
        return redirect(url_for("settings_cameras"))

    @app.post("/settings/cameras/test")
    @login_required
    def settings_camera_test():
        url = request.form.get("url", "").strip()
        password = request.form.get("password", "")
        slug = request.form.get("slug")
        old = next((c for c in cfg.cameras if c.slug == slug), None) if slug else None
        if not password and old:
            old_url, old_pw = split_url(old.url)
            if urlsplit(url).hostname == urlsplit(old_url).hostname:
                password = old_pw
        full = join_url(url, password)
        problem = url_problem(full)
        if problem:
            return jsonify(error=problem), 400
        try:
            jpg = discovery.grab_frame_jpeg(full)
        except Exception:  # noqa: BLE001
            app.logger.warning("Camera test failed", exc_info=True)
            jpg = None
        if not jpg:
            return jsonify(error="No picture from this address. Check the address, username and password."), 422
        return Response(jpg, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ detection
    @app.route("/settings/detection", methods=["GET", "POST"])
    @login_required
    def settings_detection():
        d = cfg.detection
        if request.method == "POST":
            f = request.form
            device = f.get("device") if f.get("device") in DEVICES else "auto"
            model_dir = f.get("model_dir", "").strip() or d.model_dir
            if model_dir != d.model_dir:
                problem, model_dir = safe_folder(model_dir, own_roots() + [str(Path(d.model_dir).resolve().parent)])
                if problem:
                    flash(problem, "error")
                    return redirect(url_for("settings_detection"))
            restart = device != d.device or model_dir != d.model_dir or (d.use_cuda and device != "cuda")
            hw_decode = d.hw_decode
            decode_gpu, detect_gpu = d.decode_gpu, d.detect_gpu
            names = {g["name"] for g in hw.gpus}
            if f.get("gpu_section"):
                hw_decode = f.get("hw_decode") == "1"
                if "decode_gpu" in f:
                    decode_gpu = f["decode_gpu"] if f["decode_gpu"] in names else "auto"
                if "detect_gpu" in f:
                    detect_gpu = f["detect_gpu"] if f["detect_gpu"] in names else "auto"
                enc = f.get("video_encoder") if f.get("video_encoder") in ENCODER_CHOICES else "auto"
                if enc != cfg.events.video_encoder:
                    cfg.events = replace(cfg.events, video_encoder=enc)
                    hw.set_video_encoder(enc)
            cfg.detection = replace(d, device=device, use_cuda=False, model_dir=model_dir, hw_decode=hw_decode,
                                    decode_gpu=decode_gpu, detect_gpu=detect_gpu,
                                    face_match_threshold=round(_f(f, "face_threshold", 0.3, 0.8, 0.4), 2),
                                    face_min_size=_f(f, "face_min_size", 20, 200, 40, int))
            hw.facedb.threshold = cfg.detection.face_match_threshold
            reasons = []
            if restart:
                reasons.append("detection processor or models folder")
            if hw_decode != d.hw_decode:
                reasons.append("video decoding")
            if (decode_gpu, detect_gpu) != (d.decode_gpu, d.detect_gpu):
                reasons.append("graphics card choice")
            persist("Detection settings saved", " and ".join(reasons) or None)
            return redirect(url_for("settings_detection"))
        try:
            import onnxruntime as ort
            providers = ort.get_available_providers()
        except Exception:  # noqa: BLE001
            providers = []
        return page("detection", d=d, running_on=getattr(hw.detector, "device", "CPU"), providers=providers,
                    gpu=hw.gpu_status(), encoder_pref=cfg.events.video_encoder, gpus=hw.gpus,
                    decode_card=describe(hw.decode_gpu), detect_card=describe(hw.detect_gpu),
                    encoder_names=ENCODER_NAMES)

    # ------------------------------------------------------------------ recording & storage
    @app.route("/settings/recording", methods=["GET", "POST"])
    @login_required
    def settings_recording():
        e = cfg.events
        if request.method == "POST":
            f = request.form
            cfg.events = replace(e, pre_roll_seconds=_f(f, "pre_roll", 0, 30, 3), post_roll_seconds=_f(f, "post_roll", 1, 60, 5),
                                 max_event_seconds=_f(f, "max_event", 10, 1800, 120),
                                 retention_days=_f(f, "retention_days", 1, 3650, 14, int),
                                 max_storage_gb=round(_f(f, "max_storage_gb", 0, 100000, 0), 1))
            # Folders change at the next start; until then the running copy keeps using the old ones.
            pend = hw.pending_paths
            cur_data = pend.get("data_dir", cfg.data_dir)
            cur_rec = pend.get("recordings_dir", cfg.recordings_dir)
            data_dir = f.get("data_dir", "").strip() or cur_data
            rec_dir = f.get("recordings_dir", "").strip()
            move = f.get("move") == "1"
            if data_dir != cur_data:
                problem, data_dir = safe_folder(data_dir, own_roots())
                if problem:
                    flash(problem, "error")
                    return redirect(url_for("settings_recording"))
            if rec_dir and rec_dir != cur_rec:
                problem, rec_dir = safe_folder(rec_dir, own_roots())
                if problem:
                    flash(problem, "error")
                    return redirect(url_for("settings_recording"))
            reason = None
            if data_dir != cur_data or rec_dir != cur_rec:
                pend.update(data_dir=data_dir, recordings_dir=rec_dir)
                if pend == {"data_dir": cfg.data_dir, "recordings_dir": cfg.recordings_dir}:
                    pend.clear()   # changed back: nothing to do
                    hw.pending_moves.clear()
                    hw.restart_needed.discard("folders")
                else:
                    reason = "folders"
                    hw.pending_moves.clear()
                    if move:
                        # data_dir and rec_dir were checked and normalised by safe_folder above
                        new_clips = rec_dir or os.path.join(data_dir, "clips")
                        same = lambda a, b: os.path.normcase(a) == os.path.normcase(os.path.realpath(b))  # noqa: E731
                        if not same(new_clips, cfg.clips_path):
                            hw.pending_moves.append((cfg.clips_path, Path(new_clips)))
                        if not same(data_dir, cfg.data_path):
                            hw.pending_moves.append((cfg.data_path, Path(data_dir)))
            for w in hw.workers.values():
                w.preroll.frames = type(w.preroll.frames)(maxlen=max(1, int(cfg.events.pre_roll_seconds * w.cam.record_fps)))
            hw._storage_cache = None
            persist("Recording settings saved", reason)
            return redirect(url_for("settings_recording"))
        pend = hw.pending_paths
        return page("recording", e=e, storage=hw.storage(max_age=10), clips_path=str(cfg.clips_path.resolve()),
                    data_path=str(cfg.data_path.resolve()),
                    data_dir=pend.get("data_dir", cfg.data_dir), recordings_dir=pend.get("recordings_dir", cfg.recordings_dir),
                    pending=bool(pend), moving=bool(hw.pending_moves))

    @app.post("/settings/recording/cleanup")
    @login_required
    def settings_cleanup():
        n = hw.cleanup()
        hw._storage_cache = None
        flash(f"Cleared {n} old event{'s' if n != 1 else ''}" if n else "Nothing old enough to clear")
        return redirect(url_for("settings_recording"))

    # ------------------------------------------------------------------ notifications
    @app.route("/settings/notifications", methods=["GET", "POST"])
    @login_required
    def settings_notifications():
        m = cfg.mqtt
        if request.method == "POST":
            f = request.form
            pw = f.get("mqtt_password", "")
            cfg.mqtt = replace(m, enabled="mqtt_enabled" in f, host=f.get("mqtt_host", "").strip() or "localhost",
                               port=_f(f, "mqtt_port", 1, 65535, 1883, int), username=f.get("mqtt_username", "").strip() or None,
                               password=(pw if pw else m.password) if f.get("mqtt_username", "").strip() else None,
                               base_topic=(f.get("base_topic", "").strip() or "homewatch")[:60],
                               discovery_prefix=(f.get("discovery_prefix", "").strip() or "homeassistant")[:60],
                               publish_snapshots="publish_snapshots" in f)
            url = f.get("webhook_url", "").strip()
            if url and not url.lower().startswith(("http://", "https://")):
                flash("The webhook address must start with http:// or https://", "error")
                return redirect(url_for("settings_notifications"))
            cfg.webhook = replace(cfg.webhook, enabled="webhook_enabled" in f and bool(url), url=url)
            try:
                hw.reconfigure_notifications()
            except Exception as e:  # noqa: BLE001
                flash(f"Saved, but couldn't connect to MQTT yet: {e}", "error")
            persist("Home Assistant settings saved")
            return redirect(url_for("settings_notifications"))
        connected = bool(getattr(hw.notifier, "mqtt", None)) and getattr(getattr(hw.notifier.mqtt, "client", None),
                                                                         "is_connected", lambda: False)()
        return page("notifications", m=m, w=cfg.webhook, connected=connected)

    @app.post("/settings/notifications/test")
    @login_required
    def settings_notifications_test():
        if not (hw.notifier.mqtt or hw.notifier.webhook):
            flash("Switch on MQTT or a webhook first", "error")
            return redirect(url_for("settings_notifications"))
        cam = cfg.cameras[0] if cfg.cameras else CameraConfig(name="HomeWatch test", url="")
        hw.notifier.event(cam, "test", {"message": "Test alert from HomeWatch settings"})
        flash("Test alert sent. Check Home Assistant (MQTT topic homewatch/<camera>/event, or your webhook automation)")
        return redirect(url_for("settings_notifications"))

    # ------------------------------------------------------------------ email
    @app.route("/settings/email", methods=["GET", "POST"])
    @login_required
    def settings_email():
        from . import mailer

        em = cfg.email
        if request.method == "POST":
            f = request.form
            provider = f.get("provider") if f.get("provider") in mailer.PROVIDERS else "custom"
            security = f.get("security") if f.get("security") in mailer.SECURITY else "starttls"
            host = f.get("host", "").strip()[:253]
            if host and not re.fullmatch(r"[A-Za-z0-9.\-]+", host):
                flash("The mail server should be a name like smtp.gmail.com", "error")
                return redirect(url_for("settings_email"))
            username = f.get("username", "").strip()[:254]
            sender = f.get("sender", "").strip()[:254]
            if sender and not mailer.valid_address(sender):
                flash(f"{sender} doesn't look like an email address", "error")
                return redirect(url_for("settings_email"))
            to, bad = mailer.parse_recipients(f.get("recipients", ""))
            if bad:
                flash(f"These don't look like email addresses: {', '.join(bad[:3])}", "error")
                return redirect(url_for("settings_email"))
            link = f.get("link_base", "").strip()[:200]
            if link and not link.lower().startswith(("http://", "https://")):
                flash("The HomeWatch address must start with http:// or https://", "error")
                return redirect(url_for("settings_email"))
            pw = f.get("password", "")
            enabled = "enabled" in f
            if enabled and not (host and to):
                flash("Fill in the mail server and at least one address to send to", "error")
                enabled = False
            cfg.email = replace(em, enabled=enabled, provider=provider, host=host,
                                port=_f(f, "port", 1, 65535, 587, int), security=security, username=username,
                                password=pw if pw else (em.password if username == em.username else ""),
                                sender=sender, recipients=to,
                                alerts=[k for k in mailer.KINDS if k in f.getlist("alerts")],
                                attach_picture="attach_picture" in f,
                                cooldown_minutes=_f(f, "cooldown_minutes", 0, 1440, 10),
                                link_base=link)
            hw.reconfigure_notifications()
            persist("Email settings saved" + ("" if cfg.email.enabled else ". Email alerts are off"))
            return redirect(url_for("settings_email"))
        lan = _lan_address()
        return page("email", em=em, providers=mailer.PROVIDERS, kinds=mailer.KINDS,
                    suggested_link=f"http://{lan}:{cfg.web.port}" if lan else "",
                    last_error=getattr(hw.notifier.email, "last_error", ""), sent=getattr(hw.notifier.email, "sent", 0))

    @app.post("/settings/email/test")
    @login_required
    def settings_email_test():
        from . import mailer

        em = cfg.email
        if not (em.host and em.recipients):
            flash("Save the mail server and an address to send to first", "error")
            return redirect(url_for("settings_email"))
        cam = CameraConfig(name="HomeWatch", url="")
        try:
            mailer.send(em, mailer.build_message(em, "test", cam, {"time": time.time()}, None))
        except Exception as e:  # noqa: BLE001 - shown to the user in words
            flash(f"The test email wasn't sent: {mailer.explain(e, em)}", "error")
            return redirect(url_for("settings_email"))
        flash(f"Test email sent to {', '.join(em.recipients)}. Check the spam folder if it isn't there in a minute")
        return redirect(url_for("settings_email"))

    # ------------------------------------------------------------------ access
    @app.route("/settings/access", methods=["GET", "POST"])
    @login_required
    def settings_access():
        web = cfg.web
        if request.method == "POST":
            f = request.form
            action = f.get("action")
            if action == "login":
                current = f.get("current", "")
                ok = check_password_hash(web.password_hash, current) if web.password_hash else current == web.password
                user = f.get("username", "").strip() or web.username
                new, new2 = f.get("new", ""), f.get("new2", "")
                if not ok:
                    flash("Your current password isn't right, so nothing was changed", "error")
                elif new and (len(new) < 8 or new != new2):
                    flash("The new password needs at least 8 characters, typed the same twice", "error")
                elif len(user) > 40:
                    flash("Choose a shorter username", "error")
                else:
                    cfg.web = replace(web, username=user, password_hash=generate_password_hash(new) if new else web.password_hash,
                                      password="" if new else web.password)
                    session["user"] = user
                    session["cred"] = credential_tag()   # stay signed in here; other devices sign in again
                    persist("Sign-in details saved. Other devices will need to sign in again")
            elif action == "network":
                # LAN access is the user's explicit choice on this page (the default is 127.0.0.1)
                host = "0.0.0.0" if f.get("lan") == "1" else "127.0.0.1"  # nosec B104
                port = _f(f, "port", 1024, 65535, 8080, int)
                changed = (host, port) != (web.host, web.port)
                cfg.web = replace(web, host=host, port=port)
                persist("Network access saved", "web address or port" if changed else None)
            elif action == "phone_remove":
                if hw.phones.remove(f.get("phone", "")):
                    flash("Phone removed. It's signed out now.")
            return redirect(url_for("settings_access"))
        return page("access", web=web, lan_open=web.host not in ("127.0.0.1", "localhost", "::1"),
                    lan_hint=_lan_address(), tailscale=_tailscale_address(),
                    phones=hw.phones.all(credential_tag()))

    # ------------------------------------------------------------------ system
    @app.get("/settings/system")
    @login_required
    def settings_system():
        rows = []
        for c in cfg.cameras:
            w = hw.workers.get(c.slug)
            age = time.time() - w.last_frame_at if w and w.last_frame_at else None
            rows.append({"cam": c, "status": w.status if w else "disabled", "fps": round(w.fps, 1) if w else 0,
                         "age": age, "recording": bool(w and w.event),
                         "copying": bool(w and w.segments and w.segments.running),
                         "decode": ("Graphics card" if getattr(w.source, "hw", False) else "Processor")
                         if w and w.source and w.status == "online" else None})
        info = {"version": __version__, "python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
                "device": getattr(hw.detector, "device", "CPU"), "uptime": time.time() - hw.started_at,
                "events": hw.store.count(), "people": len(hw.facedb.people())}
        try:
            import psutil
            info["cpu"] = psutil.cpu_percent(interval=0.2)
            vm = psutil.virtual_memory()
            info["ram"] = f"{vm.percent:.0f}% of {vm.total / 1024 ** 3:.0f} GB"
            info["proc_ram"] = psutil.Process().memory_info().rss
        except Exception:  # noqa: BLE001
            pass
        info["encoder"] = hw.encoder.status()["current_name"]
        return page("system", rows=rows, info=info, storage=hw.storage(max_age=30), log=list(RING.lines)[-250:])

    @app.get("/settings/system/log.txt")
    @login_required
    def settings_log():
        return Response("\n".join(RING.lines) + "\n", mimetype="text/plain",
                        headers={"Content-Disposition": 'attachment; filename="homewatch-log.txt"'})

    @app.get("/settings/system/config.json")
    @login_required
    def settings_export():
        """Settings backup with passwords removed."""
        d = config_dict(cfg)
        d["web"].update(password="", password_hash="", secret_key="")
        d["discovery"]["password"] = ""
        d["email"]["password"] = ""
        if d["mqtt"].get("password"):
            d["mqtt"]["password"] = ""
        for c in d["cameras"]:
            c["url"] = split_url(c["url"])[0]
            if c.get("record_url"):
                c["record_url"] = split_url(c["record_url"])[0]
        return Response(json.dumps(d, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": 'attachment; filename="homewatch-settings.json"'})

    @app.post("/settings/system/restart")
    @login_required
    def settings_restart():
        if not hw.restart:
            flash("This copy of HomeWatch can't restart itself. Stop and start it the way you normally do", "error")
            return redirect(url_for("settings_system"))
        moves, hw.pending_moves = list(hw.pending_moves), []
        hw.restart(moves)
        return render_template("settings/restarting.html", page_title="Restarting", moving=bool(moves),
                               port=cfg.web.port, boot=hw.started_at)

    @app.post("/settings/system/shutdown")
    @login_required
    def settings_shutdown():
        """Close the HomeWatch program. Windows (or whatever it runs on) keeps running."""
        if not hw.shutdown:
            flash("This copy of HomeWatch can't shut itself down. Stop it the way you started it", "error")
            return redirect(url_for("settings_system"))
        app.logger.warning("HomeWatch shut down from the web page (%s)", request.remote_addr)
        hw.shutdown()
        return render_template("settings/stopped.html", page_title="HomeWatch stopped")


def _lan_address() -> str:
    """This computer's address on the home network, for the 'open on your phone' hint."""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 1))  # no packet is sent; just picks the LAN interface
        ip = s.getsockname()[0]
        return ip if not ip.startswith("127.") else ""
    except OSError:
        return ""
    finally:
        s.close()


def _tailscale_address() -> str:
    """This computer's Tailscale address (100.64.0.0/10), if Tailscale is running."""
    import ipaddress

    try:
        import psutil
        addrs = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001
        return ""
    cgnat = ipaddress.ip_network("100.64.0.0/10")
    for name, items in addrs.items():
        for a in items:
            try:
                ip = ipaddress.ip_address(a.address.split("%")[0])
            except ValueError:
                continue
            if ip.version == 4 and ip in cgnat:
                return str(ip)
    return ""
