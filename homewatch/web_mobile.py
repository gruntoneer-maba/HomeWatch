"""JSON API for the HomeWatch Android app.

A phone signs in once with the HomeWatch username and password and gets its own key, which it
sends as "Authorization: Bearer <key>". The key also opens the existing picture, clip and live
addresses (/live/<camera>.jpg, /stream/<camera>, /media/...), so the app reuses those.
"""
from __future__ import annotations

import time

from flask import abort, g, jsonify, request

from . import __version__

ALERT_SETTLE_SECONDS = 4   # give face recognition a moment before an event is announced


def _event(ev: dict, slugs: dict[str, str]) -> dict:
    return {"id": ev["id"], "camera": ev["camera"], "camera_slug": slugs.get(ev["camera"]),
            "started": ev["started"], "ended": ev.get("ended"), "labels": ev["labels"],
            "people": ev["people"], "unknown_faces": ev.get("unknown_faces") or 0,
            "starred": bool(ev.get("starred")), "has_clip": bool(ev.get("clip")),
            "has_snapshot": bool(ev.get("snapshot"))}


def register_mobile(app, hw, helpers):
    login_required = helpers["login_required"]
    credential_tag = helpers["credential_tag"]
    throttle = helpers["throttle"]
    password_ok = helpers["password_ok"]
    status = helpers["status"]

    def slugs() -> dict[str, str]:
        return {c.name: c.slug for c in hw.cfg.cameras}

    @app.post("/api/m/login")
    def phone_login():
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        addr = request.remote_addr or "?"
        wait = throttle.retry_after(addr)
        if wait:
            return jsonify(error=f"Too many wrong passwords. Try again in {int(wait) + 1} seconds."), 429
        if not password_ok(str(body.get("username", "")), str(body.get("password", ""))):
            throttle.failed(addr)
            return jsonify(error="Wrong username or password"), 401
        throttle.succeeded(addr)
        phone, key = hw.phones.add(str(body.get("device", "") or "Phone"), credential_tag())
        app.logger.info("Phone signed in: %s", phone["name"])
        return jsonify(token=key, phone=phone, server=_server(hw))

    @app.post("/api/m/logout")
    @login_required
    def phone_logout():
        if g.get("phone"):
            hw.phones.remove(g.phone["id"])
        return jsonify(ok=True)

    @app.get("/api/m/overview")
    @login_required
    def phone_overview():
        st = status()
        cams = []
        for c in hw.cfg.cameras:
            s = st.get(c.slug)
            cams.append({"slug": c.slug, "name": c.name, "enabled": c.enabled,
                         "status": s["status"] if s else "disabled",
                         "recording": bool(s and s["recording"]), "fps": s["fps"] if s else 0})
        midnight = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        return jsonify(server=_server(hw), cameras=cams,
                       today={"events": hw.store.count(since=midnight),
                              "unknown": hw.store.count(since=midnight, unknown_only=True)},
                       latest_event_id=hw.store.latest_id())

    @app.get("/api/m/events")
    @login_required
    def phone_events():
        a = request.args
        rows = hw.store.search(camera=a.get("camera") or None, label=a.get("label") or None,
                               person=a.get("person") or None, unknown_only=a.get("unknown") == "1",
                               starred_only=a.get("starred") == "1",
                               before_id=a.get("before", type=int),
                               limit=max(1, min(100, a.get("limit", 30, type=int))))
        sl = slugs()
        return jsonify(events=[_event(e, sl) for e in rows])

    @app.get("/api/m/events/<int:eid>")
    @login_required
    def phone_event(eid):
        ev = hw.store.get(eid) or abort(404)
        out = _event(ev, slugs())
        out["unknown_face_ids"] = [f["id"] for f in hw.store.unknown_faces(eid)]
        return jsonify(event=out)

    @app.post("/api/m/events/<int:eid>/star")
    @login_required
    def phone_star(eid):
        ev = hw.store.get(eid) or abort(404)
        body = request.get_json(silent=True)
        want = bool(body.get("starred")) if isinstance(body, dict) and "starred" in body else not ev.get("starred")
        hw.store.set_starred(eid, want)
        return jsonify(starred=want)

    @app.post("/api/m/events/<int:eid>/delete")
    @login_required
    def phone_delete(eid):
        if not hw.delete_event(eid):
            abort(404)
        return jsonify(ok=True)

    @app.get("/api/m/alerts")
    @login_required
    def phone_alerts():
        """Events newer than ?after=<id>. The app asks every few seconds while alerts are on.
        Without ?after it only returns the newest id, so a new phone isn't flooded."""
        after = request.args.get("after", type=int)
        latest = hw.store.latest_id()
        if after is None or after > latest:
            return jsonify(events=[], latest=latest)
        now = time.time()
        settle = ALERT_SETTLE_SECONDS + hw.cfg.events.pre_roll_seconds   # started includes the pre-roll
        sl = slugs()
        out = []
        for ev in hw.store.since_id(after, limit=50):
            if ev.get("ended") is None and now - ev["started"] < settle:
                break   # still settling: the next poll picks it (and everything after it) up
            out.append(_event(ev, sl))
        cursor = out[-1]["id"] if out else after
        return jsonify(events=out, latest=cursor)


def _server(hw) -> dict:
    return {"name": hw.cfg.ui.title, "version": __version__}
