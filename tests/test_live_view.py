"""Live view wall (1-16 camera grids), dashboard pictures and the camera page."""
import json
import re

from homewatch import web
from homewatch.config import LAYOUTS, CameraConfig
from tests.test_web import client, csrf, login  # noqa: F401 - fixture reuse


def _wall(html):
    return json.loads(re.search(r'<script id="wall-data" type="application/json">(.*?)</script>', html, re.S).group(1))


def test_live_page_offers_every_layout(client):
    login(client)
    html = client.get("/live").text
    assert [int(n) for n in re.findall(r'data-layout="(\d+)"', html)] == list(LAYOUTS)
    assert set(LAYOUTS) >= {2, 3, 4, 6, 8, 10, 12, 14, 16}
    d = _wall(html)
    assert d["cameras"] == [{"slug": "front_door", "name": "Front Door"}]
    assert d["maxStream"] == web.MAX_STREAM_TILES and d["layout"] == 4


def test_layout_from_query_and_settings(client):
    login(client)
    assert _wall(client.get("/live?layout=16").text)["layout"] == 16
    assert _wall(client.get("/live?layout=7").text)["layout"] == 4      # not a layout: default
    client.hw.cfg.ui.live_layout = 9
    assert _wall(client.get("/live").text)["layout"] == 4


def test_disabled_cameras_not_on_the_wall(client):
    login(client)
    client.hw.cfg.cameras.append(CameraConfig(name="Off", url="fake", enabled=False))
    assert [c["slug"] for c in _wall(client.get("/live").text)["cameras"]] == ["front_door"]


def test_small_pictures_for_big_grids(client):
    login(client)
    full = client.get("/live/front_door.jpg").data
    small = client.get("/live/front_door.jpg?w=320").data
    assert full[:2] == small[:2] == b"\xff\xd8"
    import cv2
    import numpy as np
    w_full = cv2.imdecode(np.frombuffer(full, np.uint8), 1).shape[1]
    w_small = cv2.imdecode(np.frombuffer(small, np.uint8), 1).shape[1]
    assert w_small == 320 < w_full
    assert client.get("/live/front_door.jpg?w=320").data == small       # cached per frame


def test_saved_views(client):
    login(client)
    t = csrf(client)
    h = {"X-CSRF-Token": t}
    assert client.post("/api/views", json={"name": "Outside", "layout": 16}).status_code == 400  # no token
    r = client.post("/api/views", json={"name": "Outside", "layout": 16, "order": ["front_door", None, "x;rm"]}, headers=h)
    assert r.status_code == 200 and r.json["views"] == [{"name": "Outside", "layout": 16, "order": ["front_door", None]}]
    assert client.post("/api/views", json={"name": "Bad", "layout": 5}, headers=h).status_code == 400
    assert "Outside" in _wall(client.get("/live").text)["views"][0]["name"]
    assert client.post("/api/views/delete", json={"name": "Outside"}, headers=h).json["views"] == []


def test_camera_page_and_snapshot(client):
    login(client)
    r = client.get("/camera/front_door")
    assert r.status_code == 200 and 'data-live="stream"' in r.text and "livenote" in r.text
    assert client.get("/camera/nope").status_code == 404
    snap = client.get("/api/camera/front_door/snapshot.jpg?download=1")
    assert snap.status_code == 200 and snap.data[:2] == b"\xff\xd8"
    assert "attachment" in snap.headers["Content-Disposition"]
    for f in ("live.js", "app.js", "timeline.js", "settings.js", "style.css", "favicon.svg"):
        assert client.get(f"/static/{f}").status_code == 200


def test_pages_need_login(client):
    for path in ("/", "/live", "/timeline", "/camera/front_door", "/settings/general", "/settings/system"):
        assert client.get(path).status_code == 302, path
    for path in ("/api/timeline", "/api/activity", "/api/camera/front_door/snapshot.jpg"):
        assert client.get(path).status_code == 401, path
