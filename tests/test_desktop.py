"""Tests for the desktop (Windows) launcher helpers."""
import socket
import threading
import time

import yaml

from homewatch import desktop
from homewatch.config import load_config


def test_first_start_creates_working_config(tmp_path):
    root = tmp_path / "Home Watch\\odd path"
    models = tmp_path / "C:\\Program Files\\HomeWatch\\models"
    path, password = desktop.ensure_config(root, models)
    assert password and len(password) >= 12
    cfg = load_config(path)
    assert cfg.web.password == password
    assert cfg.web.host == "127.0.0.1"          # safe default: this PC only
    assert cfg.cameras == []
    assert cfg.mqtt.enabled is False
    assert cfg.detection.model_dir == str(models)  # backslashes survive the YAML round trip
    assert cfg.data_dir == str(root / "data")
    assert (root / "data").is_dir()


def test_existing_config_is_left_alone(tmp_path):
    path, first = desktop.ensure_config(tmp_path, tmp_path / "m")
    path.write_text(path.read_text(encoding="utf-8").replace(first, "my-own-password"), encoding="utf-8")
    again, password = desktop.ensure_config(tmp_path, tmp_path / "m")
    assert again == path and password is None
    assert load_config(path).web.password == "my-own-password"


def test_template_examples_parse_when_uncommented(tmp_path):
    path, _ = desktop.ensure_config(tmp_path, tmp_path / "m")
    text = path.read_text(encoding="utf-8").replace("cameras: []", "cameras:")
    text = text.replace("#  - name", "  - name").replace("#    ", "    ")
    path.write_text(text, encoding="utf-8")
    cfg = load_config(path)
    assert [c.name for c in cfg.cameras] == ["Front Door", "Driveway"]
    assert cfg.cameras[1].face_recognition is False


def test_browser_url_and_port_check():
    assert desktop.browser_url("0.0.0.0", 8080) == "http://127.0.0.1:8080/"  # nosec B104 - test data
    assert desktop.browser_url("::", 8080) == "http://127.0.0.1:8080/"
    assert desktop.browser_url("localhost", 8080) == "http://localhost:8080/"
    assert desktop.browser_url("192.168.1.5", 9000) == "http://192.168.1.5:9000/"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert desktop.port_in_use("127.0.0.1", port)
    assert not desktop.port_in_use("127.0.0.1", port)


def test_stop_request_reaches_running_copy(tmp_path):
    stopped = threading.Event()
    desktop.watch_for_stop(tmp_path, stopped.set, interval=0.05)
    time.sleep(0.1)
    assert not stopped.is_set()
    desktop.request_stop(tmp_path)
    assert stopped.wait(2)
    assert not (tmp_path / desktop.STOP_FILE).exists()


def test_stale_stop_request_is_ignored_on_start(tmp_path):
    desktop.request_stop(tmp_path)          # left over from an earlier stop
    stopped = threading.Event()
    desktop.watch_for_stop(tmp_path, stopped.set, interval=0.05)
    assert not stopped.wait(0.3)


def test_app_root_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert desktop.app_root() == tmp_path / "HomeWatch"
