"""Dashboard, Live view, Timeline and camera pages, plus the JSON they use."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta

import cv2
from flask import Response, abort, jsonify, render_template, request

from .config import LAYOUTS
from .events import category

MAX_STREAM_TILES = 4  # continuous video up to this many tiles; bigger grids refresh pictures
_views_lock = threading.Lock()


def _midnight(ts: float | None = None) -> float:
    d = datetime.fromtimestamp(ts or time.time())
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def day_bounds(text: str | None) -> tuple[datetime, float, float]:
    """(day, start, end) for a YYYY-MM-DD day in local time; today if missing or out of range.

    Windows can't convert dates near or before 1970 to timestamps, so far-away dates count as invalid."""
    try:
        d = datetime.strptime(text or "", "%Y-%m-%d")
        if not 2000 <= d.year <= 2100:
            raise ValueError(text)
        start = d.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start.timestamp(), (start + timedelta(days=1)).timestamp()
    except (ValueError, OSError, OverflowError):
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start.timestamp(), (start + timedelta(days=1)).timestamp()


def _event_json(ev: dict, fmt) -> dict:
    return {"id": ev["id"], "camera": ev["camera"], "start": ev["started"], "end": ev.get("ended"),
            "category": category(ev["labels"]), "labels": ev["labels"], "people": ev["people"],
            "unknown_faces": ev["unknown_faces"], "starred": bool(ev.get("starred")),
            "clip": bool(ev.get("clip")), "snapshot": bool(ev.get("snapshot")),
            "time": datetime.fromtimestamp(ev["started"]).strftime(fmt).lstrip("0")}


def register_pages(app, hw, h):
    login_required = h["login_required"]
    tfmt = app.jinja_env.globals["tfmt"]
    views_file = hw.cfg.data_path / "views.json"

    def cam_by_slug(slug):
        return next((c for c in hw.cfg.cameras if c.slug == slug), None)

    # ---------------------------------------------------------------- dashboard
    @app.get("/")
    @login_required
    def dashboard():
        rng = request.args.get("range", "24h")
        now = time.time()
        if rng == "7d":
            start = _midnight(now) - 6 * 86400
            stats = hw.store.stats(start, _midnight(now) + 86400, buckets=7)
            ticks = [datetime.fromtimestamp(start + i * 86400 + 3600).strftime("%a") for i in range(7)]
        else:
            rng = "24h"
            end = (int(now) // 3600 + 1) * 3600
            start = end - 24 * 3600
            stats = hw.store.stats(start, end, buckets=24)
            ticks = [datetime.fromtimestamp(start + i * 3600).strftime("%H") for i in range(24)]
        today = _midnight(now)
        today_n = hw.store.count(since=today)
        yday_n = hw.store.count(since=today - 86400, until=now - 86400)
        today_stats = hw.store.stats(today, now + 1, buckets=1)
        faces = hw.facedb.people()
        people_today = [{"name": n, "count": c, "face": (faces.get(n) or [{}])[0].get("id")}
                        for n, c in today_stats["people"]]
        cams_today = dict(today_stats["cameras"])
        cams = []
        for c in hw.cfg.cameras:
            w = hw.workers.get(c.slug)
            cams.append({"cam": c, "status": w.status if w else "disabled", "recording": bool(w and w.event),
                         "fps": round(getattr(w, "fps", 0.0), 1) if w else 0, "events": cams_today.get(c.name, 0)})
        storage = hw.storage()
        peak = max([sum(b.values()) for b in stats["histogram"]] + [1])
        return render_template(
            "dashboard.html", page_title="Dashboard", rng=rng, stats=stats, ticks=ticks, peak=peak,
            today_n=today_n, yday_n=yday_n, unknown_today=today_stats["unknown_events"],
            people_today=people_today, cams=cams, storage=storage,
            device=getattr(hw.detector, "device", "CPU"), recent=hw.store.search(limit=8),
            review=hw.store.unknown_faces(limit=6), uptime=now - hw.started_at)

    # ---------------------------------------------------------------- live wall
    @app.get("/live")
    @login_required
    def live():
        cams = [{"slug": c.slug, "name": c.name} for c in hw.cfg.cameras if c.enabled]
        layout = request.args.get("layout", type=int) or hw.cfg.ui.live_layout
        if layout not in LAYOUTS:
            layout = 4
        return render_template("live.html", page_title="Live view", live_cams=cams, layout=layout,
                               layouts=LAYOUTS, views=_read_views(), max_stream_tiles=MAX_STREAM_TILES,
                               refresh_ms=max(200, min(5000, hw.cfg.ui.live_refresh_ms)))

    @app.get("/camera/<slug>")
    @login_required
    def camera_page(slug):
        cam = cam_by_slug(slug) or abort(404)
        w = hw.workers.get(slug)
        today = _midnight()
        return render_template("camera.html", cam=cam, status=w.status if w else "disabled", page_title=cam.name,
                               events=hw.store.search(camera=cam.name, limit=12),
                               today_n=hw.store.count(camera=cam.name, since=today),
                               fps=round(getattr(w, "fps", 0.0), 1) if w else 0, worker=w)

    @app.get("/api/camera/<slug>/snapshot.jpg")
    @login_required
    def camera_snapshot(slug):
        w = hw.workers.get(slug) or abort(404)
        frame = w.raw_snapshot()
        if frame is None:
            abort(503)
        jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()
        headers = {"Cache-Control": "no-store"}
        if request.args.get("download"):
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            headers["Content-Disposition"] = f'attachment; filename="{slug}_{stamp}.jpg"'
        return Response(jpg, mimetype="image/jpeg", headers=headers)

    # ---------------------------------------------------------------- timeline
    @app.get("/timeline")
    @login_required
    def timeline():
        d, _s, _e = day_bounds(request.args.get("date"))
        return render_template("timeline.html", page_title="Timeline", day=d.strftime("%Y-%m-%d"),
                               prev_day=(d - timedelta(days=1)).strftime("%Y-%m-%d"),
                               next_day=(d + timedelta(days=1)).strftime("%Y-%m-%d"),
                               is_today=d.date() == datetime.now().date(),
                               tl_cams=[c.name for c in hw.cfg.cameras])

    @app.get("/api/timeline")
    @login_required
    def api_timeline():
        _d, s, e = day_bounds(request.args.get("date"))
        cams = request.args.getlist("camera") or None
        evs = hw.store.timeline(s, e, cams)
        names = [c.name for c in hw.cfg.cameras]
        names += sorted({ev["camera"] for ev in evs} - set(names))  # removed cameras still show history
        fmt = tfmt()
        return jsonify(day_start=s, day_end=e, now=time.time(), cameras=names,
                       events=[_event_json(ev, fmt) for ev in evs])

    # ---------------------------------------------------------------- live data for every page
    @app.get("/api/activity")
    @login_required
    def api_activity():
        after = request.args.get("after", 0, type=int)
        fmt = tfmt()
        evs = hw.store.since_id(after) if after > 0 else []
        from .web import _status
        return jsonify(events=[_event_json(ev, fmt) for ev in evs], status=_status(hw))

    @app.get("/api/boot")
    @login_required
    def api_boot():
        """Changes every time HomeWatch starts: the restart page waits for a new value."""
        return jsonify(boot=hw.started_at)

    @app.get("/api/stats")
    @login_required
    def api_stats():
        hours = max(1, min(24 * 31, request.args.get("hours", 24, type=int)))
        now = time.time()
        return jsonify(hw.store.stats(now - hours * 3600, now, buckets=min(hours, 48)))

    # ---------------------------------------------------------------- saved live views
    def _read_views() -> list[dict]:
        try:
            views = json.loads(views_file.read_text(encoding="utf-8")).get("views", [])
            return [v for v in views if isinstance(v, dict) and "name" in v][:50]
        except (OSError, ValueError, AttributeError):
            return []

    @app.post("/api/views")
    @login_required
    def api_views_save():
        b = request.get_json(silent=True) or {}
        name = str(b.get("name", "")).strip()[:40]
        if not name:
            return jsonify(error="Give the view a name."), 400
        layout = b.get("layout")
        if layout not in LAYOUTS:
            return jsonify(error="Unknown layout."), 400
        order = [None if s is None else str(s) for s in (b.get("order") or [])
                 if s is None or re.fullmatch(r"[a-z0-9_]{1,64}", str(s))][:64]
        with _views_lock:
            views = [v for v in _read_views() if v["name"].lower() != name.lower()]
            views.append({"name": name, "layout": layout, "order": order})
            views_file.write_text(json.dumps({"views": views}, indent=1), encoding="utf-8")
        return jsonify(ok=True, views=views)

    @app.post("/api/views/delete")
    @login_required
    def api_views_delete():
        name = str((request.get_json(silent=True) or {}).get("name", ""))
        with _views_lock:
            views = [v for v in _read_views() if v["name"] != name]
            views_file.write_text(json.dumps({"views": views}, indent=1), encoding="utf-8")
        return jsonify(ok=True, views=views)
