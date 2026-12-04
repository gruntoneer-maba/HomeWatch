"""Settings pages: everything can be changed from the web page and is saved to config.yaml."""
import json
import re

import pytest
import yaml

from homewatch.app import HomeWatch
from homewatch.config import load_config, save_config
from homewatch.restart import move_folder_contents
from homewatch.web import create_app
from homewatch.web_settings import join_url, split_url
from tests.conftest import FakeDetector, FakeFaceEngine


class IdleSource:
    connected = True
    def read(self): return 0, None
    def close(self): pass


@pytest.fixture
def sc(cfg, tmp_path):
    """Signed-in client whose settings live in a real config.yaml."""
    cfg.cameras[0].url = "rtsp://admin:cam-secret@192.168.1.50:554/stream2"
    path = save_config(cfg, tmp_path / "config.yaml")
    cfg = load_config(path)
    hw = HomeWatch(cfg, detector=FakeDetector(), face_engine=FakeFaceEngine(), source_factory=lambda u: IdleSource())
    hw.start()
    app = create_app(hw)
    c = app.test_client()
    c.hw, c.path = hw, path
    c.post("/login", data={"username": "admin", "password": "testpassword"})
    c.token = re.search(r'name="csrf" value="([0-9a-f]+)"', c.get("/settings/general").text).group(1)
    yield c
    hw.stop()


def saved(c):
    return load_config(c.path)


class _Page:
    def __init__(self, r):
        import html
        self.text, self.status_code = html.unescape(r.text), r.status_code


def post(c, _path, **data):
    return _Page(c.post(_path, data={"csrf": c.token, **data}, follow_redirects=True))


def test_every_settings_page_renders(sc):
    for s in ("general", "cameras", "cameras/new", "cameras/front_door", "detection", "recording",
              "notifications", "access", "system"):
        r = sc.get(f"/settings/{s}")
        assert r.status_code == 200, s
    assert sc.get("/settings").headers["Location"].endswith("/settings/general")
    assert sc.get("/settings/cameras/nope").status_code == 404


def test_general(sc):
    r = post(sc, "/settings/general", title="Workshop", theme="light", clock_24h="0", live_layout="16",
             live_refresh_ms="250")
    assert "General settings saved" in r.text and "Workshop" in r.text
    ui = saved(sc).ui
    assert (ui.title, ui.theme, ui.clock_24h, ui.live_layout, ui.live_refresh_ms) == ("Workshop", "light", False, 16, 250)
    post(sc, "/settings/general", title="x", theme="evil", live_layout="5", live_refresh_ms="1")
    ui = saved(sc).ui
    assert ui.theme == "dark" and ui.live_layout == 4 and ui.live_refresh_ms == 200


def test_camera_password_never_sent_to_browser_and_kept(sc):
    html = sc.get("/settings/cameras/front_door").text
    assert "cam-secret" not in html and "rtsp://admin@192.168.1.50:554/stream2" in html
    r = post(sc, "/settings/cameras/save", old_slug="front_door", name="Front Door",
             url="rtsp://admin@192.168.1.50:554/stream2", objects=["person", "dog"], min_confidence="0.6",
             motion_pct="1", analysis_fps="4", record_fps="12", enabled="on", record="on",
             zone=json.dumps([[0, 0.5], [1, 0.5], [1, 1], [0, 1]]))
    assert "Saved Front Door" in r.text
    cam = saved(sc).cameras[0]
    assert cam.url == "rtsp://admin:cam-secret@192.168.1.50:554/stream2"      # blank password: kept
    assert cam.objects == ["person", "dog"] and cam.min_confidence == 0.6 and cam.motion_threshold == 0.01
    assert cam.zone == [[0, 0.5], [1, 0.5], [1, 1], [0, 1]]
    assert cam.face_recognition is False and cam.notify is False
    assert sc.hw.workers["front_door"].cam.objects == ["person", "dog"]        # running camera updated


def test_add_rename_toggle_move_delete_camera(sc):
    r = post(sc, "/settings/cameras/save", name="Garage", url="rtsp://u@192.168.1.60/s", password="p@ss/word",
             objects=["car"], enabled="on")
    assert "Saved Garage" in r.text
    cam = saved(sc).cameras[1]
    assert cam.url == "rtsp://u:p%40ss%2Fword@192.168.1.60/s" and split_url(cam.url)[1] == "p@ss/word"
    assert "garage" in sc.hw.workers
    post(sc, "/settings/cameras/garage/move", dir="up")
    assert [c.name for c in saved(sc).cameras] == ["Garage", "Front Door"]
    post(sc, "/settings/cameras/garage/toggle")
    assert saved(sc).cameras[0].enabled is False and "garage" not in sc.hw.workers
    post(sc, "/settings/cameras/save", old_slug="garage", name="Car Port", url="rtsp://u@192.168.1.60/s", objects=["car"])
    assert [c.name for c in saved(sc).cameras] == ["Car Port", "Front Door"]
    r = post(sc, "/settings/cameras/save", name="front door", url="rtsp://192.168.1.61/s")
    assert "already a camera" in r.text
    post(sc, "/settings/cameras/car_port/delete")
    assert [c.name for c in saved(sc).cameras] == ["Front Door"]


@pytest.mark.parametrize("url,msg", [("http://192.168.1.5/x", "must start with rtsp://"),
                                     ("rtsp://8.8.8.8/x", "private home network"),
                                     ("rtsp://camera.example.com/x", "isn't an IP address")])
def test_camera_address_rules(sc, url, msg):
    r = post(sc, "/settings/cameras/save", name="Bad", url=url)
    assert msg in r.text and len(saved(sc).cameras) == 1
    assert sc.post("/settings/cameras/test", data={"csrf": sc.token, "url": url}).status_code == 400


def test_detection(sc):
    r = post(sc, "/settings/detection", device="directml", face_threshold="0.47", face_min_size="60",
             model_dir=saved(sc).detection.model_dir)
    assert "Restart HomeWatch to start using the new detection processor" in r.text
    d = saved(sc).detection
    assert (d.device, d.face_match_threshold, d.face_min_size) == ("directml", 0.47, 60)
    assert sc.hw.facedb.threshold == 0.47


def test_recording_and_pending_folders(sc, tmp_path):
    old_data = sc.hw.cfg.data_dir
    post(sc, "/settings/recording", pre_roll="5", post_roll="8", max_event="300", retention_days="30",
         max_storage_gb="250", data_dir=old_data, recordings_dir="")
    e = saved(sc).events
    assert (e.pre_roll_seconds, e.post_roll_seconds, e.max_event_seconds, e.retention_days, e.max_storage_gb) == (5, 8, 300, 30, 250)
    assert "Restart" not in sc.get("/settings/recording").text.split("<main")[1][:400]
    r = post(sc, "/settings/recording", data_dir=old_data, recordings_dir="relative/path")
    assert "full folder path" in r.text and saved(sc).recordings_dir == ""
    big = tmp_path / "bigdrive" / "clips"
    r = post(sc, "/settings/recording", retention_days="30", data_dir=old_data, recordings_dir=str(big), move="1")
    assert "Restart HomeWatch to start using the new folders" in r.text
    assert saved(sc).recordings_dir == str(big)              # written to the file...
    assert sc.hw.cfg.recordings_dir == ""                    # ...but the running copy keeps recording where it was
    assert sc.hw.pending_moves == [(sc.hw.cfg.clips_path, big)]
    post(sc, "/settings/general", title="Still pending")      # other saves keep the new folder
    assert saved(sc).recordings_dir == str(big)
    post(sc, "/settings/recording", retention_days="30", data_dir=old_data, recordings_dir="")
    assert not sc.hw.pending_paths and not sc.hw.pending_moves


def test_restart_button(sc):
    calls = []
    sc.hw.restart = lambda moves=None: calls.append(moves)
    sc.hw.pending_moves = [("a", "b")]
    r = post(sc, "/settings/system/restart")
    assert "Restarting HomeWatch" in r.text and calls == [[("a", "b")]] and sc.hw.pending_moves == []
    sc.hw.restart = None
    assert "can't restart itself" in post(sc, "/settings/system/restart").text


def test_notifications(sc):
    r = post(sc, "/settings/notifications", webhook_enabled="on", webhook_url="ftp://x")
    assert "must start with http" in r.text
    post(sc, "/settings/notifications", webhook_enabled="on", webhook_url="http://ha.local:8123/api/webhook/abc",
         mqtt_host="192.168.1.10", mqtt_port="1884", mqtt_username="hw", mqtt_password="broker-pw")
    c = saved(sc)
    assert c.webhook.enabled and sc.hw.notifier.webhook.url.endswith("/abc")
    assert (c.mqtt.host, c.mqtt.port, c.mqtt.username, c.mqtt.password, c.mqtt.enabled) == ("192.168.1.10", 1884, "hw", "broker-pw", False)
    assert "broker-pw" not in sc.get("/settings/notifications").text
    assert "Test alert sent" in post(sc, "/settings/notifications/test").text
    post(sc, "/settings/notifications", mqtt_host="192.168.1.10", mqtt_username="hw", mqtt_password="")
    assert saved(sc).mqtt.password == "broker-pw"            # blank keeps it
    assert "Switch on MQTT or a webhook first" in post(sc, "/settings/notifications/test").text


def test_access_password_and_network(sc):
    other = sc.application.test_client()
    other.post("/login", data={"username": "admin", "password": "testpassword"})
    assert other.get("/").status_code == 200
    r = post(sc, "/settings/access", action="login", current="wrong", new="new-password-1", new2="new-password-1")
    assert "isn't right" in r.text
    r = post(sc, "/settings/access", action="login", current="testpassword", username="mihai",
             new="new-password-1", new2="new-password-1")
    assert "Sign-in details saved" in r.text
    w = saved(sc).web
    assert w.username == "mihai" and w.password == "" and w.password_hash
    assert "new-password-1" not in sc.path.read_text()
    assert sc.get("/").status_code == 200                    # this browser stays signed in
    assert other.get("/").status_code == 302                 # other devices sign in again
    r = post(sc, "/settings/access", action="network", lan="1", port="8090")
    assert "web address or port" in r.text
    assert (saved(sc).web.host, saved(sc).web.port) == ("0.0.0.0", 8090)


def test_system_page_log_and_backup(sc):
    import logging
    logging.getLogger("homewatch.test").warning("hello from the test")
    r = sc.get("/settings/system")
    assert "Camera health" in r.text and "hello from the test" in r.text
    assert "hello from the test" in sc.get("/settings/system/log.txt").text
    backup = sc.get("/settings/system/config.json").text
    assert "cam-secret" not in backup and "testpassword" not in backup and '"password_hash": ""' in backup


def test_save_keeps_env_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("CAM_PW", "very-secret")
    monkeypatch.setenv("HW_PW", "long-enough-password")
    p = tmp_path / "config.yaml"
    p.write_text("# my notes\ncameras:\n  - name: Front\n    url: rtsp://a:${CAM_PW}@192.168.1.5/x\n"
                 "web:\n  password: ${HW_PW}\n", encoding="utf-8")
    cfg = load_config(p)
    cfg.events.retention_days = 9
    save_config(cfg)
    text = p.read_text(encoding="utf-8")
    assert "very-secret" not in text and "${CAM_PW}" in text and "${HW_PW}" in text
    assert (tmp_path / "config.yaml.bak").read_text(encoding="utf-8").startswith("# my notes")
    again = load_config(p)
    assert again.events.retention_days == 9 and again.cameras[0].url == "rtsp://a:very-secret@192.168.1.5/x"
    cfg.cameras[0].url = "rtsp://a:changed@192.168.1.5/x"    # changed on purpose: the new value is written
    save_config(cfg)
    assert "changed" in p.read_text(encoding="utf-8")
    assert yaml.safe_load(p.read_text(encoding="utf-8"))["events"]["retention_days"] == 9


def test_url_helpers():
    assert split_url("rtsp://admin:p%40ss@192.168.1.2:554/a?b=1") == ("rtsp://admin@192.168.1.2:554/a?b=1", "p@ss")
    assert split_url("rtsp://192.168.1.2/a") == ("rtsp://192.168.1.2/a", "")
    assert join_url("rtsp://admin@192.168.1.2:554/a", "p@ss") == "rtsp://admin:p%40ss@192.168.1.2:554/a"
    assert join_url("rtsp://admin:x@192.168.1.2/a", "y") == "rtsp://admin:x@192.168.1.2/a"


def test_move_folder_contents(tmp_path):
    src, dst = tmp_path / "old", tmp_path / "new"
    (src / "clips" / "cam").mkdir(parents=True)
    (src / "clips" / "cam" / "1.mp4").write_text("a")
    (src / "homewatch.db").write_text("db")
    (dst / "clips").mkdir(parents=True)
    (dst / "homewatch.db").write_text("keep me")
    skipped = move_folder_contents(src, dst)
    assert (dst / "clips" / "cam" / "1.mp4").read_text() == "a"
    assert (dst / "homewatch.db").read_text() == "keep me" and skipped == ["homewatch.db"]
    assert move_folder_contents(dst, dst) == []


def test_boot_id_changes_only_on_restart(sc):
    assert sc.get("/api/boot").json["boot"] == sc.hw.started_at


def test_folder_rules(tmp_path):
    import os

    from homewatch.safety import safe_folder

    ok, path = safe_folder(str(tmp_path / "rec"), [str(tmp_path)])
    assert ok == "" and os.path.isdir(path)
    assert "full folder path" in safe_folder("relative/rec")[0]
    if os.name != "nt":
        assert "data drive" in safe_folder("/rec-at-the-root")[0]
        assert "system folder" in safe_folder("/etc/homewatch", ["/"])[0]
        assert safe_folder("/srv")[0] != ""                          # a data area itself, not a folder in it
    assert safe_folder(str(tmp_path / "x"), [])[0] != "" or str(tmp_path).startswith(os.path.expanduser("~"))


def test_default_camera_login_setting(sc):
    r = post(sc, "/settings/cameras/default-login", username="admin", password="nvr-pass")
    assert "Default camera login saved" in r.text and "nvr-pass" not in r.text
    assert (saved(sc).discovery.username, saved(sc).discovery.password) == ("admin", "nvr-pass")
    post(sc, "/settings/cameras/default-login", username="admin", password="")       # blank keeps it
    assert saved(sc).discovery.password == "nvr-pass"
    post(sc, "/settings/cameras/default-login", username="other", password="")       # new user: no old password
    assert saved(sc).discovery.password == ""
    post(sc, "/settings/cameras/default-login", username="x", clear="1")
    assert saved(sc).discovery.username == ""
    post(sc, "/settings/cameras/default-login", username="admin", password="nvr-pass")
    assert "nvr-pass" not in sc.get("/settings/system/config.json").text
