"""Live page: continuous video for a few cameras, refreshed pictures for many."""
import re

from homewatch import web
from homewatch.config import CameraConfig
from tests.test_web import client, login  # noqa: F401 - fixture reuse


def _modes(html):
    return re.findall(r'data-live="(\w+)"', html)


def test_few_cameras_get_live_video(client):
    login(client)
    html = client.get("/").text
    assert _modes(html) == ["stream"] and 'href="/camera/front_door"' in html


def test_many_cameras_get_refreshed_pictures(client):
    login(client)
    for i in range(web.MAX_STREAM_TILES):
        client.hw.cfg.cameras.append(CameraConfig(name=f"Cam {i}", url="fake"))
    html = client.get("/").text
    assert _modes(html) == ["poll"] * (web.MAX_STREAM_TILES + 1)
    assert "Pictures refresh every second" in html


def test_disabled_cameras_not_counted(client):
    login(client)
    for i in range(web.MAX_STREAM_TILES):
        client.hw.cfg.cameras.append(CameraConfig(name=f"Off {i}", url="fake", enabled=False))
    assert _modes(client.get("/").text) == ["stream"]


def test_camera_page(client):
    login(client)
    r = client.get("/camera/front_door")
    assert r.status_code == 200 and _modes(r.text) == ["stream"] and "livenote" in r.text
    assert client.get("/camera/nope").status_code == 404
    assert client.get("/static/live.js").status_code == 200


def test_camera_page_needs_login(client):
    assert client.get("/camera/front_door").status_code == 302
