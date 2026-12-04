"""Tests for the desktop (Windows) launcher helpers."""
import socket
import threading
import time

import yaml

from werkzeug.security import check_password_hash

from homewatch import desktop
from homewatch.config import load_config, login_configured


def test_first_start_creates_working_config(tmp_path):
    root = tmp_path / "Home Watch\\odd path"
    models = tmp_path / "C:\\Program Files\\HomeWatch\\models"
    path, password = desktop.ensure_config(root, models)
    assert password and len(password) >= 12
    assert password not in path.read_text(encoding="utf-8")   # only the hash is stored
    cfg = load_config(path)
    assert cfg.web.password == ""
    assert check_password_hash(cfg.web.password_hash, password)
    assert login_configured(cfg.web)
    assert cfg.web.host == "127.0.0.1"          # safe default: this PC only
    assert cfg.cameras == []
    assert cfg.mqtt.enabled is False
    assert cfg.detection.model_dir == str(models)  # backslashes survive the YAML round trip
    assert cfg.data_dir == str(root / "data")
    assert (root / "data").is_dir()


def test_existing_config_is_left_alone(tmp_path):
    path, _ = desktop.ensure_config(tmp_path, tmp_path / "m")
    before = path.read_text(encoding="utf-8")
    again, password = desktop.ensure_config(tmp_path, tmp_path / "m")
    assert again == path and password is None
    assert path.read_text(encoding="utf-8") == before


def test_reset_password_replaces_hash_only_in_web(tmp_path):
    path, first = desktop.ensure_config(tmp_path, tmp_path / "m")
    new = desktop.reset_password(path)
    cfg = load_config(path)
    assert new != first and new not in path.read_text(encoding="utf-8")
    assert check_password_hash(cfg.web.password_hash, new)
    assert not check_password_hash(cfg.web.password_hash, first)
    assert cfg.mqtt.password == ""                      # mqtt's password line untouched
    assert cfg.events.retention_days == 14


def test_reset_password_replaces_plain_password(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("web:\n  port: 9000\n  password: plain-old-one\nmqtt:\n  password: broker-pw\n",
                    encoding="utf-8")
    new = desktop.reset_password(path)
    cfg = load_config(path)
    assert cfg.web.password == "" and cfg.web.port == 9000
    assert check_password_hash(cfg.web.password_hash, new)
    assert cfg.mqtt.password == "broker-pw"
    assert "plain-old-one" not in path.read_text(encoding="utf-8")


def test_reset_password_adds_web_section_if_missing(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("data_dir: data\n", encoding="utf-8")
    new = desktop.reset_password(path)
    assert check_password_hash(load_config(path).web.password_hash, new)


def test_new_password_never_printed(tmp_path, capsys):
    desktop.show_password("s3cret-value-xyz", tmp_path / "config.yaml", first_start=True)
    assert "s3cret-value-xyz" not in capsys.readouterr().out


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


def test_password_dialog_offers_to_copy(tmp_path, monkeypatch):
    asked, copied, shown = [], [], []
    monkeypatch.setattr(desktop, "_ask", lambda title, text: asked.append(text) or True)
    monkeypatch.setattr(desktop, "copy_to_clipboard", lambda text: copied.append(text) or True)
    monkeypatch.setattr(desktop, "_dialog", lambda title, text: shown.append(text) or True)
    desktop.show_password("s3cret-value-xyz", tmp_path / "config.yaml", first_start=False)
    assert "Copy the password now" in asked[0] and "s3cret-value-xyz" in asked[0]
    assert copied == ["s3cret-value-xyz"] and "Password copied" in shown[0]
    monkeypatch.setattr(desktop, "_ask", lambda title, text: False)
    copied.clear()
    desktop.show_password("other-value", tmp_path / "config.yaml", first_start=False)
    assert copied == []


def test_clipboard_is_windows_only():
    import os
    if os.name != "nt":
        assert desktop.copy_to_clipboard("x") is False


# --------------------------------------------------------------------------- uninstalling

def test_uninstall_lists_data_and_recordings_folders(tmp_path, monkeypatch):
    from homewatch.config import load_config, save_config

    monkeypatch.setattr(desktop.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(desktop, "install_dir", lambda: tmp_path / "Programs" / "HomeWatch")
    path, _ = desktop.ensure_config(tmp_path / "root", tmp_path / "models")
    (tmp_path / "root" / "data" / "snapshots").mkdir(parents=True)
    (tmp_path / "root" / "data" / "snapshots" / "1.jpg").write_bytes(b"x" * 2048)
    rec = tmp_path / "bigdrive" / "HomeWatch clips"
    rec.mkdir(parents=True)
    cfg = load_config(path)
    cfg.recordings_dir = str(rec)
    save_config(cfg)
    got = desktop.media_folders(path)
    assert [p for p, _ in got] == [(tmp_path / "root" / "data").resolve(), rec.resolve()]
    out = tmp_path / "info.txt"
    desktop.write_uninstall_info(path, out)
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                       # UTF-8 with BOM for the uninstaller
    lines = raw.decode("utf-8-sig").splitlines()
    assert lines[0] == f"{(tmp_path / 'root' / 'data').resolve()}|2 KB" and lines[1].startswith(f"{rec.resolve()}|")


def test_uninstall_never_offers_dangerous_folders(tmp_path, monkeypatch):
    from homewatch.config import load_config, save_config

    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setattr(desktop.Path, "home", lambda: home)
    monkeypatch.setattr(desktop, "install_dir", lambda: tmp_path / "Programs" / "HomeWatch")
    path, _ = desktop.ensure_config(tmp_path / "root", tmp_path / "models")
    cfg = load_config(path)
    for bad in (str(home), str(home / "Documents"), str(tmp_path), "/"):
        cfg.recordings_dir = bad
        save_config(cfg)
        folders = [p for p, _ in desktop.media_folders(path)]
        assert folders == [(tmp_path / "root" / "data").resolve()], bad
    # recordings inside the data folder: listed once
    cfg.recordings_dir = str(tmp_path / "root" / "data" / "clips")
    (tmp_path / "root" / "data" / "clips").mkdir(parents=True)
    save_config(cfg)
    assert [p for p, _ in desktop.media_folders(path)] == [(tmp_path / "root" / "data").resolve()]


def test_uninstall_info_without_settings(tmp_path):
    out = tmp_path / "info.txt"
    desktop.write_uninstall_info(tmp_path / "missing.yaml", out)
    assert out.read_text(encoding="utf-8-sig") == ""
