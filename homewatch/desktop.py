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
# HomeWatch settings. The easiest way to change them is the Settings page in
# HomeWatch itself. If you edit this file by hand instead, save it, then use
# "Stop HomeWatch" and start HomeWatch again from the Start menu.
# Any value can come from an environment variable: ${{VAR}} or ${{VAR:-default}}

data_dir: {data_dir}         # clips, snapshots and databases

web:
  # 127.0.0.1 = only this PC can open HomeWatch. To open it from your phone on
  # the same Wi-Fi, change this to 0.0.0.0 (Windows will ask to allow it through
  # the firewall). Never forward this port on your router: use a VPN instead.
  host: 127.0.0.1
  port: {port}
  username: admin
  # Only a scrambled (hashed) copy of the password is stored. Forgot it? Use
  # "Reset HomeWatch password" in the Start menu. To pick your own password
  # instead, delete the password_hash line and add:  password: "your-password"
  password_hash: {digest}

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


def fresh_login() -> tuple[str, str]:
    """A random sign-in phrase and its one-way scrypt digest. Only the digest is written to disk."""
    from werkzeug.security import generate_password_hash as one_way_digest

    phrase = secrets.token_urlsafe(12)
    return phrase, one_way_digest(phrase)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def ensure_config(root: Path, models_dir: Path, port: int = 8080) -> tuple[Path, str | None]:
    """Create config.yaml on first start. Returns (path, new_password or None)."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "config.yaml"
    if path.exists():
        return path, None
    phrase, digest = fresh_login()
    _write_atomic(path, CONFIG_TEMPLATE.format(
        data_dir=_yaml_str(str(root / "data")),
        model_dir=_yaml_str(str(models_dir)),
        port=port,
        digest=_yaml_str(digest),
    ))
    (root / "data").mkdir(exist_ok=True)
    return path, phrase


def reset_password(path: Path) -> str:
    """Give the web login a new random password: sets web.password_hash and
    comments out any plain web.password. Other sections (e.g. mqtt) are untouched."""
    phrase, digest = fresh_login()
    hash_line = f"password_hash: {_yaml_str(digest)}"
    out, section, done = [], None, False
    lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines:
        stripped = line.strip()
        if line and not line[0].isspace() and not stripped.startswith("#"):
            if section == "web" and not done:  # leaving web: without a hash line yet
                out.insert(web_at + 1, f"  {hash_line}")
                done = True
            section = stripped.split(":", 1)[0]
            if section == "web":
                web_at = len(out)
        elif section == "web" and stripped.startswith("password_hash:"):
            indent = line[: len(line) - len(line.lstrip())]
            line, done = f"{indent}{hash_line}", True
        elif section == "web" and stripped.startswith("password:"):
            indent = line[: len(line) - len(line.lstrip())]
            line = f"{indent}# password: (replaced by Reset HomeWatch password)"
        out.append(line)
    if section == "web" and not done:
        out.insert(web_at + 1, f"  {hash_line}")
        done = True
    if not done:  # no web: section at all
        out += ["", "web:", f"  {hash_line}"]
    _write_atomic(path, "\n".join(out) + "\n")
    return phrase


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


def wait_until_stopped(root: Path, timeout: float = 90) -> bool:
    """After a stop request: wait until HomeWatch has finished saving and let go of its port."""
    try:
        from .config import load_config

        cfg = load_config(root / "config.yaml")
        host, port = cfg.web.host, cfg.web.port
    except Exception:  # noqa: BLE001 - no settings yet: nothing is running
        return True
    if not port_in_use(host, port):          # not running: nobody will pick the request up
        (root / STOP_FILE).unlink(missing_ok=True)
        return True
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not port_in_use(host, port):
            time.sleep(2)          # the supervisor closes right after
            return True
        time.sleep(0.5)
    return False


def watch_for_stop(root: Path, on_stop, interval: float = 1.0) -> threading.Thread:
    """Calls on_stop() once a stop request file appears (written by `HomeWatch.exe --stop`)."""
    flag = root / STOP_FILE
    try:
        flag.unlink(missing_ok=True)  # a leftover request from an earlier stop
    except OSError:
        pass

    def loop():
        while True:
            if flag.exists():
                try:
                    flag.unlink()
                except FileNotFoundError:
                    pass
                except OSError:  # Windows: the writer still has the file open, try again shortly
                    time.sleep(interval)
                    continue
                on_stop()
                return
            time.sleep(interval)

    t = threading.Thread(target=loop, daemon=True, name="stop-watch")
    t.start()
    return t


def _dialog(title: str, text: str) -> bool:
    if os.name != "nt" or os.environ.get("HOMEWATCH_NO_DIALOG"):
        return False
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION
        return True
    except Exception:  # pragma: no cover - only reached if the dialog fails
        return False


def copy_to_clipboard(text: str) -> bool:
    """Put text on the Windows clipboard, marked so it stays out of clipboard history (Win+V)
    and isn't synced to other devices. Windows only; returns False if it couldn't."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        import time
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]

        def put(fmt: int, data: bytes) -> bool:
            handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
            if not handle:
                return False
            ptr = kernel32.GlobalLock(handle)
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(handle)
            return bool(user32.SetClipboardData(fmt, handle))  # the clipboard owns it now

        for _ in range(10):  # another program may have the clipboard open for a moment
            if user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            return False
        try:
            user32.EmptyClipboard()
            ok = put(13, (text + "\0").encode("utf-16-le"))  # CF_UNICODETEXT
            zero = (0).to_bytes(4, "little")
            for name, data in (("ExcludeClipboardContentFromMonitorProcessing", zero),
                               ("CanIncludeInClipboardHistory", zero), ("CanUploadToCloudClipboard", zero)):
                fmt = user32.RegisterClipboardFormatW(name)
                if fmt:
                    put(fmt, data)
            return ok
        finally:
            user32.CloseClipboard()
    except Exception:  # pragma: no cover - only on unusual Windows setups
        return False


def _ask(title: str, text: str) -> bool | None:
    """Yes/No dialog. True = Yes, False = No, None = no dialog available (not Windows)."""
    if os.name != "nt" or os.environ.get("HOMEWATCH_NO_DIALOG"):
        return None
    try:
        import ctypes

        return ctypes.windll.user32.MessageBoxW(None, text, title, 0x40 | 0x04) == 6  # MB_YESNO -> IDYES
    except Exception:  # pragma: no cover
        return None


def show_message(title: str, text: str) -> None:
    """Windows dialog box; printed elsewhere (or when no dialog is wanted)."""
    if not _dialog(title, text):
        print(f"{title}: {text}")


def show_password(password: str, cfg_path: Path, first_start: bool) -> None:
    """Show a new password once, in a dialog only: it is never printed or logged."""
    head = f"{APP_NAME} is set up." if first_start else "Your HomeWatch password has been reset."
    text = (f"{head}\n\nSign in with:\n\n    Username: admin\n    Password: {password}\n\n"
            "Write it down or save it in your password manager: it isn't stored anywhere "
            "readable and won't be shown again. If you lose it, use \"Reset HomeWatch password\" "
            "in the Start menu.")
    if first_start:
        text += ("\n\nAdd your cameras on the web page: Add camera finds them on your network, "
                 "and Settings changes everything else.")
    text += "\n\nCopy the password now, so you can paste it into the sign-in page?"
    answer = _ask(APP_NAME, text)
    if answer is None:
        print(f"{head} The new password can only be shown in the Windows dialog. "
              f"Run with --reset-password on Windows, or set web.password in {cfg_path}.")
    elif answer:
        if copy_to_clipboard(password):
            _dialog(APP_NAME, "Password copied. Paste it into the sign-in page with Ctrl+V.\n\n"
                              "It isn't kept in Windows clipboard history. Copy something else afterwards "
                              "if other people use this PC.")
        else:
            _dialog(APP_NAME, f"Couldn't copy it. Type it in instead:\n\n    {password}")


# ------------------------------------------------------------------ uninstalling
def _folder_bytes(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def _human(n: int) -> str:
    size = float(n)
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("bytes", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _never_delete() -> list[Path]:
    """Folders the uninstaller must never offer to delete, whatever the settings say."""
    out = [Path.home(), install_dir()]
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "USERPROFILE",
                "LOCALAPPDATA", "APPDATA", "OneDrive", "PUBLIC"):
        if os.environ.get(var):
            out.append(Path(os.environ[var]))
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"):
        out.append(Path.home() / name)
    return [p.resolve() for p in out]


def media_folders(cfg_path: Path) -> list[tuple[Path, int]]:
    """The data and recordings folders HomeWatch uses, with their sizes, for the uninstaller.

    Only folders that exist and are safe to delete whole: never a drive root, the user's home,
    a standard Windows folder, or a folder holding the others (e.g. a whole D: data drive)."""
    from .config import load_config

    try:
        cfg = load_config(cfg_path)
    except Exception:  # noqa: BLE001 - unreadable settings: fall back to the default data folder
        default = cfg_path.parent / "data"
        candidates = [default]
    else:
        candidates = [cfg.data_path, cfg.clips_path]
    blocked = _never_delete()
    found: list[Path] = []
    for raw in candidates:
        try:
            p = Path(raw).expanduser().resolve()
        except OSError:
            continue
        if not p.is_dir() or p.parent == p or p in blocked:
            continue
        if any(b.is_relative_to(p) for b in blocked):   # it would take a protected folder with it
            continue
        if any(p == f or p.is_relative_to(f) for f in found):
            continue                                       # already inside a listed folder
        found = [f for f in found if not f.is_relative_to(p)] + [p]
    return [(p, _folder_bytes(p)) for p in found]


def write_uninstall_info(cfg_path: Path, out: Path) -> None:
    """One 'folder|size' line per media folder, read by the uninstaller (installer.iss)."""
    lines = [f"{p}|{_human(n)}" for p, n in media_folders(cfg_path)] if cfg_path.exists() else []
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8-sig")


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
    ap.add_argument("--wait", action="store_true", help="with --stop: wait until HomeWatch has closed")
    ap.add_argument("--settings", action="store_true", help="open the settings file")
    ap.add_argument("--folder", action="store_true", help="open the HomeWatch data folder")
    ap.add_argument("--reset-password", action="store_true", help="set a new random web password")
    ap.add_argument("--no-browser", action="store_true", help="don't open the web page")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--uninstall-info", metavar="FILE", help=argparse.SUPPRESS)  # used by the uninstaller
    args = ap.parse_args(argv)

    root = app_root()
    # Bundled ffmpeg (clips that play in the browser) is found through PATH.
    for extra in (install_dir() / "ffmpeg", install_dir()):
        if extra.is_dir():
            os.environ["PATH"] = str(extra) + os.pathsep + os.environ.get("PATH", "")

    if args.stop:
        request_stop(root)
        if args.wait:
            wait_until_stopped(root)
        return 0
    if args.uninstall_info:
        write_uninstall_info(root / "config.yaml", Path(args.uninstall_info))
        return 0

    cfg_path, first_password = ensure_config(root, bundled_models_dir())
    if args.reset_password:
        if first_password:
            show_password(first_password, cfg_path, first_start=True)
        else:
            reset = reset_password(cfg_path)
            show_password(reset, cfg_path, first_start=False)
            show_message(APP_NAME, "If HomeWatch is running, stop and start it for the new password to work.")
        return 0
    if args.settings:
        open_file(cfg_path)
        return 0
    if args.folder:
        open_file(root)
        return 0

    from .config import load_config, login_configured

    try:
        cfg = load_config(cfg_path)
    except Exception as exc:
        show_message(APP_NAME, f"The settings file has a mistake, so HomeWatch can't start:\n\n{exc}\n\n"
                               f"Fix it in:\n{cfg_path}")
        return 2
    url = browser_url(cfg.web.host, cfg.web.port)

    from . import restart

    if restart.is_restart():  # restarted from the web page: wait for the old copy, no new tab
        restart.wait_until_free(cfg.web.host, cfg.web.port)
        args.no_browser = True
    if port_in_use(cfg.web.host, cfg.web.port):
        # Already running (or another program uses the port): just open the page.
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    if not login_configured(cfg.web):
        show_message(APP_NAME, "There's no sign-in password set. Use \"Reset HomeWatch password\" in the "
                               f"Start menu, or set a password of 8+ characters in:\n{cfg_path}")
        return 2

    if first_password:
        show_password(first_password, cfg_path, first_start=True)

    from . import watchdog

    if os.name == "nt" and not watchdog.is_child() and not os.environ.get("HOMEWATCH_NO_WATCHDOG"):
        # This process only keeps HomeWatch running: it starts HomeWatch as a second process and
        # starts it again if it ever dies (e.g. a graphics driver crash inside it).
        watchdog.setup_log(root)
        watchdog.log.info("Starting HomeWatch; it will be started again if it stops unexpectedly")
        if not args.no_browser:
            threading.Timer(2.5, webbrowser.open, args=(url,)).start()
        cmd = restart.child_command()
        return watchdog.supervise(cmd, root / STOP_FILE, restart.ENV_FLAG)

    setup_logging(root, args.verbose)
    log = logging.getLogger("homewatch.desktop")
    os.chdir(root)
    recovered = watchdog.recovered_info()
    if recovered:
        log.warning("HomeWatch was started again after it stopped unexpectedly: %s", recovered["why"])

    from .app import HomeWatch
    from .web import create_app

    try:
        hw = HomeWatch(cfg)
    except Exception as exc:
        log.exception("Startup failed")
        show_message(APP_NAME, f"HomeWatch couldn't start:\n\n{exc}\n\nDetails are in {root / 'homewatch.log'}")
        return 1
    hw.restart = restart.make_restarter(hw)
    hw.recovered = recovered
    hw.start()
    app = create_app(hw)

    def shutdown():
        log.info("Stop requested, shutting down HomeWatch (the computer stays on)...")
        try:
            hw.stop()
        finally:
            logging.shutdown()
            os._exit(0)

    # "Shut down HomeWatch" on the web page: answer the page first, then close this program only.
    hw.shutdown = lambda: threading.Timer(0.8, shutdown).start()
    watch_for_stop(root, shutdown)
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()

    from waitress import serve

    log.info("Web UI on %s", url)
    serve(app, host=cfg.web.host, port=cfg.web.port, threads=16, channel_timeout=3600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
