"""Desktop launcher used by the Windows app (HomeWatch.exe).

It keeps everything in one per-user folder, creates a working config with a
random password on first start, runs HomeWatch in the background and opens the
web page. Running HomeWatch.exe again while it is already running just opens the
page; ``--stop`` asks the running copy to shut down cleanly.

It works on any OS (the tests run it on Linux); only the dialog is Windows-only.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

APP_NAME = "HomeWatch"
STOP_FILE = "stop.request"

CONFIG_TEMPLATE = """\
# HomeWatch settings. Save this file, then use "Stop HomeWatch" and start
# HomeWatch again from the Start menu for changes to take effect.
# Any value can come from an environment variable: ${{VAR}} or ${{VAR:-default}}

data_dir: {data_dir}         # clips, snapshots and databases

web:
  # 127.0.0.1 = only this PC can open HomeWatch. To open it from your phone on
  # the same Wi-Fi, change this to 0.0.0.0 (Windows will ask to allow it through
  # the firewall). Never forward this port on your router: use a VPN instead.
  host: 127.0.0.1
  port: {port}
  username: admin
  password: {password}       # change it here if you like (8+ characters)

# Add your cameras below: remove the [] and copy the example, without the "#".
# Find your camera's RTSP address in its app or manual. Common patterns:
#   Reolink:   rtsp://user:pass@IP:554/h264Preview_01_sub
#   Hikvision: rtsp://user:pass@IP:554/Streaming/Channels/102
#   Dahua:     rtsp://user:pass@IP:554/cam/realmonitor?channel=1&subtype=1
#   Tapo:      rtsp://user:pass@IP:554/stream2
# Tip: use the camera's sub-stream (lower resolution); detection works just as well.
cameras: []
#  - name: Front Door
#    url: rtsp://admin:camera-password@192.168.1.50:554/h264Preview_01_sub
#    objects: [person, car, dog, cat]
#  - name: Driveway
#    url: rtsp://admin:camera-password@192.168.1.51:554/stream2
#    objects: [person, car, truck, motorcycle, bicycle]
#    face_recognition: false   # too far away for faces

detection:
  model_dir: {model_dir}
  face_match_threshold: 0.40   # raise (e.g. 0.45) if strangers get mislabelled

events:
  pre_roll_seconds: 3
  post_roll_seconds: 5
  max_event_seconds: 120
  retention_days: 14

# Home Assistant via MQTT (entities appear under Settings > Devices)
mqtt:
  enabled: false
  host: 192.168.1.10
  port: 1883
  username: homewatch
  password: ""
"""


def app_root() -> Path:
    """Per-user folder for settings, recordings and logs."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / ".homewatch"


def install_dir() -> Path:
    """Folder holding HomeWatch.exe (or the source tree when run from Python)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bundled_models_dir() -> Path:
    """Models shipped next to the exe; falls back to a per-user download folder."""
    shipped = install_dir() / "models"
    if shipped.is_dir() and any(shipped.glob("*.onnx")):
        return shipped
    return app_root() / "models"


def _yaml_str(value: str) -> str:
    # JSON strings are valid YAML double-quoted strings, so Windows backslashes are escaped safely.
    return json.dumps(value)


def ensure_config(root: Path, models_dir: Path, port: int = 8080) -> tuple[Path, str | None]:
    """Create config.yaml on first start. Returns (path, new_password or None)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "config.yaml"
    if path.exists():
        return path, None
    password = secrets.token_urlsafe(12)
    text = CONFIG_TEMPLATE.format(
        data_dir=_yaml_str(str(root / "data")),
        model_dir=_yaml_str(str(models_dir)),
        port=port,
        password=_yaml_str(password),
    )
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    (root / "data").mkdir(exist_ok=True)
    return path, password


def _local_host(host: str) -> str:
    """The address to connect to: a wildcard listen address (all interfaces) means this PC."""
    try:
        if not host or ipaddress.ip_address(host).is_unspecified:
            return "127.0.0.1"
    except ValueError:  # a hostname such as "localhost"
        pass
    return host


def browser_url(host: str, port: int) -> str:
    return f"http://{_local_host(host)}:{port}/"


def port_in_use(host: str, port: int) -> bool:
    host = _local_host(host)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def request_stop(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / STOP_FILE).write_text(str(time.time()), encoding="utf-8")


def watch_for_stop(root: Path, on_stop, interval: float = 1.0) -> threading.Thread:
    """Calls on_stop() once a stop request file appears (written by `HomeWatch.exe --stop`)."""
    flag = root / STOP_FILE
    flag.unlink(missing_ok=True)

    def loop():
        while True:
            if flag.exists():
                flag.unlink(missing_ok=True)
                on_stop()
                return
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True, name="stop-watch")
    t.start()
    return t


def show_message(title: str, text: str) -> None:
    """Windows dialog box; printed elsewhere (or when no dialog is wanted)."""
    if os.name == "nt" and not os.environ.get("HOMEWATCH_NO_DIALOG"):
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION
            return
        except Exception:  # pragma: no cover - only reached if the dialog fails
            pass
    print(f"{title}: {text}")


def open_file(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]  # opens in Notepad or the YAML editor
    else:
        webbrowser.open(path.as_uri())


def setup_logging(root: Path, verbose: bool = False) -> None:
    handler = logging.handlers.RotatingFileHandler(root / "homewatch.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handlers: list[logging.Handler] = [handler]
    if sys.stdout is not None:  # the windowed exe has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("--stop", action="store_true", help="stop the running HomeWatch")
    ap.add_argument("--settings", action="store_true", help="open the settings file")
    ap.add_argument("--folder", action="store_true", help="open the HomeWatch data folder")
    ap.add_argument("--no-browser", action="store_true", help="don't open the web page")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    root = app_root()
    # Bundled ffmpeg (clips that play in the browser) is found through PATH.
    for extra in (install_dir() / "ffmpeg", install_dir()):
        if extra.is_dir():
            os.environ["PATH"] = str(extra) + os.pathsep + os.environ.get("PATH", "")

    if args.stop:
        request_stop(root)
        return 0

    cfg_path, new_password = ensure_config(root, bundled_models_dir())
    if args.settings:
        open_file(cfg_path)
        return 0
    if args.folder:
        open_file(root)
        return 0

    from .config import load_config

    try:
        cfg = load_config(cfg_path)
    except Exception as exc:
        show_message(APP_NAME, f"The settings file has a mistake, so HomeWatch can't start:\n\n{exc}\n\n"
                               f"Fix it in:\n{cfg_path}")
        return 2
    url = browser_url(cfg.web.host, cfg.web.port)

    if port_in_use(cfg.web.host, cfg.web.port):
        # Already running (or another program uses the port): just open the page.
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    if len(cfg.web.password) < 8:
        show_message(APP_NAME, f"Set a password of 8 or more characters in the settings file first:\n{cfg_path}")
        return 2

    setup_logging(root, args.verbose)
    log = logging.getLogger("homewatch.desktop")
    os.chdir(root)

    if new_password:
        show_message(f"{APP_NAME} is set up",
                     f"Sign in with:\n\n    Username: admin\n    Password: {new_password}\n\n"
                     f"Add your cameras with \"HomeWatch settings\" in the Start menu, "
                     f"then stop and start HomeWatch.\n\nSettings: {cfg_path}")

    from .app import HomeWatch
    from .web import create_app

    try:
        hw = HomeWatch(cfg)
    except Exception as exc:
        log.exception("Startup failed")
        show_message(APP_NAME, f"HomeWatch couldn't start:\n\n{exc}\n\nDetails are in {root / 'homewatch.log'}")
        return 1
    hw.start()
    app = create_app(hw)

    def shutdown():
        log.info("Stop requested, shutting down...")
        try:
            hw.stop()
        finally:
            logging.shutdown()
            os._exit(0)

    watch_for_stop(root, shutdown)
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()

    from waitress import serve

    log.info("Web UI on %s", url)
    serve(app, host=cfg.web.host, port=cfg.web.port, threads=16, channel_timeout=3600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
