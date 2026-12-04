import io
import re

import cv2
import pytest

from homewatch.app import HomeWatch
from homewatch.web import create_app
from tests.conftest import FakeDetector, FakeFaceEngine
from tests.test_pipeline import run_scenario


@pytest.fixture
def client(cfg, frames):
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(),
                   source_factory=lambda url: None)
    run_scenario(hw, frames)
    app = create_app(hw)
    app.config["TESTING"] = True
    c = app.test_client()
    c.hw = hw
    yield c
    hw.notifier.close()


def csrf(c, path="/faces"):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', c.get(path).text).group(1)


def login(c):
    return c.post("/login", data={"username": "admin", "password": "testpassword"})


def test_requires_login(client):
    assert client.get("/").status_code == 302
    assert client.get("/api/events").status_code == 401
    assert client.get("/media/clip/1").status_code == 302
    r = client.post("/login", data={"username": "admin", "password": "wrong"})
    assert "Wrong username" in r.text


def test_login_with_password_hash(client):
    from werkzeug.security import generate_password_hash

    client.hw.cfg.web.password = ""
    client.hw.cfg.web.password_hash = generate_password_hash("hashed-secret")
    assert "Wrong username" in client.post("/login", data={"username": "admin", "password": ""}).text
    r = client.post("/login", data={"username": "admin", "password": "hashed-secret"})
    assert r.status_code == 302


def test_pages_and_media(client):
    assert login(client).status_code == 302
    assert "Front Door" in client.get("/").text
    ev = client.hw.store.search()[0]
    r = client.get("/events?label=person")
    assert f'/events/{ev["id"]}' in r.text
    assert f'/events/{ev["id"]}' not in client.get("/events?label=car").text
    r = client.get(f'/events/{ev["id"]}')
    assert "<video" in r.text and "Unknown faces in this event" in r.text
    clip = client.get(f'/media/clip/{ev["id"]}')
    assert clip.status_code == 200 and clip.mimetype == "video/mp4"
    rng = client.get(f'/media/clip/{ev["id"]}', headers={"Range": "bytes=0-99"})
    assert rng.status_code == 206 and len(rng.data) == 100    # seeking works on phones
    assert client.get(f'/media/snapshot/{ev["id"]}').status_code == 200
    assert client.get("/live/front_door.jpg").data[:2] == b"\xff\xd8"
    assert client.get("/api/events").json[0]["id"] == ev["id"]
    assert client.get("/live/nope.jpg").status_code == 404


def test_csrf_required(client):
    login(client)
    assert client.post("/faces/upload", data={"name": "x"}).status_code == 400


def test_enrol_unknown_then_recognised(client, frames):
    login(client)
    token = csrf(client)
    u = client.hw.store.unknown_faces()[0]
    r = client.post(f'/faces/unknown/{u["id"]}/enrol', data={"name": "Postman", "csrf": token})
    assert r.status_code == 302
    assert "Postman" in client.get("/faces").text
    run_scenario(client.hw, frames)   # same face again
    assert client.hw.store.search()[0]["people"] == ["Postman"]


def test_upload_photo(client, frames):
    login(client)
    token = csrf(client)
    jpg = cv2.imencode(".jpg", frames(person=True, who=3))[1].tobytes()
    r = client.post("/faces/upload", data={"name": "Ana", "csrf": token,
                    "images": [(io.BytesIO(jpg), "ana.jpg"), (io.BytesIO(b"junk"), "x.jpg")]},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "Added 1 photo(s) for Ana; 1 had no clear face" in r.text
    assert "Ana" in client.hw.facedb.people()


def test_open_redirect_blocked(client):
    r = client.post("/login?next=//evil.com", data={"username": "admin", "password": "testpassword"})
    assert r.headers["Location"] == "/"


def test_mqtt_client_id_is_unique_and_drops_are_logged(monkeypatch, caplog):
    import types

    from homewatch import notify
    from homewatch.config import MqttConfig

    made = []

    class FakeClient:
        def __init__(self, *a, client_id=None, **kw):
            made.append(client_id)
        def __getattr__(self, name):
            return lambda *a, **k: None

    fake = types.SimpleNamespace(Client=FakeClient, CallbackAPIVersion=types.SimpleNamespace(VERSION2=2))
    monkeypatch.setattr(notify, "paho", fake)
    a = notify.MqttPublisher(MqttConfig(enabled=True), [])
    notify.MqttPublisher(MqttConfig(enabled=True), [])
    assert made[0] != made[1] and made[0].startswith("homewatch-") and made[0] != "homewatch"
    with caplog.at_level("WARNING"):
        a._on_disconnect(None, None, {}, "Session taken over", None)
        a._on_disconnect(None, None, {}, "Normal disconnection", None)
    assert [r.message for r in caplog.records if "lost" in r.message] == [
        "MQTT connection to localhost:1883 lost (Session taken over) - reconnecting"]
