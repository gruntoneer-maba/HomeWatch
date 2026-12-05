"""The Android app's API: phone sign-in keys, cameras, events, alerts and removing phones."""
import time

import pytest

from homewatch.app import HomeWatch
from homewatch.phones import PhoneStore
from homewatch.web import create_app
from tests.conftest import FakeDetector, FakeFaceEngine
from tests.test_settings import IdleSource, post, sc  # noqa: F401 - fixture reuse


@pytest.fixture
def api(cfg):
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda u: IdleSource())
    c = create_app(hw).test_client()
    c.hw = hw
    return c


def _sign_in(c, password="testpassword", device="Pixel 8"):
    return c.post("/api/m/login", json={"username": "admin", "password": password, "device": device})


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def test_phone_signs_in_and_reads(api):
    assert _sign_in(api, "wrong").status_code == 401
    r = _sign_in(api)
    assert r.status_code == 200
    token = r.json["token"]
    assert token.startswith("hwp_") and r.json["phone"]["name"] == "Pixel 8"
    assert token not in (api.hw.cfg.data_path / "phones.json").read_text()   # only a fingerprint is kept
    ov = api.get("/api/m/overview", headers=_h(token)).json
    assert ov["cameras"][0]["slug"] == "front_door" and ov["server"]["name"]
    assert api.get("/api/m/overview").status_code == 401                     # no key
    assert api.get("/api/m/overview", headers=_h("hwp_nope")).status_code == 401
    assert api.get("/api/status", headers=_h(token)).status_code == 200       # existing API works too


def test_events_paging_star_delete_without_csrf(api):
    token = _sign_in(api).json["token"]
    store = api.hw.store
    ids = [store.start("Front Door", time.time() - 100 + i) for i in range(5)]
    store.update(ids[-1], labels={"person"}, people={"Ana"})
    page = api.get("/api/m/events?limit=3", headers=_h(token)).json["events"]
    assert [e["id"] for e in page] == ids[:1:-1]
    assert page[0]["people"] == ["Ana"] and page[0]["camera_slug"] == "front_door"
    rest = api.get(f"/api/m/events?limit=3&before={page[-1]['id']}", headers=_h(token)).json["events"]
    assert [e["id"] for e in rest] == ids[1::-1]
    assert api.post(f"/api/m/events/{ids[0]}/star", json={"starred": True}, headers=_h(token)).json["starred"]
    assert store.get(ids[0])["starred"]
    assert api.post(f"/api/m/events/{ids[1]}/delete", headers=_h(token)).json["ok"]
    assert store.get(ids[1]) is None
    # a cookie session still needs its CSRF token: the phone exemption is only for valid keys
    assert api.post(f"/api/m/events/{ids[0]}/star", headers=_h("hwp_bad")).status_code == 400


def test_alerts_wait_for_events_to_settle(api):
    token = _sign_in(api).json["token"]
    store = api.hw.store
    first = api.get("/api/m/alerts", headers=_h(token)).json
    assert first == {"events": [], "latest": 0}
    old = store.start("Front Door", time.time() - 60)
    store.update(old, labels={"person"}, unknown_faces=1)
    fresh = store.start("Front Door", time.time())
    r = api.get("/api/m/alerts?after=0", headers=_h(token)).json
    assert [e["id"] for e in r["events"]] == [old] and r["latest"] == old
    assert r["events"][0]["unknown_faces"] == 1
    store.update(fresh, ended=time.time())
    r = api.get(f"/api/m/alerts?after={old}", headers=_h(token)).json
    assert [e["id"] for e in r["events"]] == [fresh]


def test_password_change_and_removal_sign_phone_out(sc):  # noqa: F811
    r = sc.post("/api/m/login", json={"username": "admin", "password": "testpassword", "device": "Kitchen"})
    token = r.json["token"]
    page = sc.get("/settings/access").text
    assert "Kitchen" in page and "Phones" in page
    pid = sc.hw.phones.all()[0]["id"]
    post(sc, "/settings/access", action="phone_remove", phone=pid)
    assert sc.get("/api/m/overview", headers=_h(token)).status_code == 401
    token = sc.post("/api/m/login", json={"username": "admin", "password": "testpassword"}).json["token"]
    post(sc, "/settings/access", action="login", username="admin", current="testpassword",
         new="another-password", new2="another-password")
    assert sc.get("/api/m/overview", headers=_h(token)).status_code == 401
    assert "Signed out (password changed)" in sc.get("/settings/access").text


def test_phone_logout_and_store_file(api, tmp_path):
    token = _sign_in(api).json["token"]
    assert api.post("/api/m/logout", headers=_h(token)).json["ok"]
    assert api.get("/api/m/overview", headers=_h(token)).status_code == 401
    store = PhoneStore(tmp_path / "p.json")
    phone, key = store.add("   ", "cred")
    assert phone["name"] == "Phone"
    assert PhoneStore(tmp_path / "p.json").check(key, "cred")["id"] == phone["id"]   # survives restart
    assert store.check(key, "other") is None


def test_live_picture_with_phone_key(api):
    token = _sign_in(api).json["token"]
    assert api.get("/live/front_door.jpg", headers=_h(token)).status_code in (200, 503)
    assert api.get("/live/front_door.jpg", headers=_h("hwp_x")).status_code == 401
