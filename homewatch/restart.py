"""Restarting HomeWatch from the web page (Settings > System), and moving data folders.

Some settings (folders, web address/port, GPU) only take effect when the program starts.
The web page saves them, then asks for a restart: the running copy stops its cameras,
optionally moves the old recordings to the new folder, starts a fresh copy of itself and exits.
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

ENV_FLAG = "HOMEWATCH_RESTARTING"


def is_restart() -> bool:
    return os.environ.get(ENV_FLAG) == "1"


def wait_until_free(host: str, port: int, timeout: float = 30) -> bool:
    """Wait for the previous copy to let go of the web port."""
    from .desktop import _local_host

    host = _local_host(host)  # a listen-on-everything address means "this computer"
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex((host, port)) != 0:
                return True
        time.sleep(0.5)
    return False


def child_command() -> list[str]:
    """How the supervisor starts HomeWatch: the same program, without opening the browser."""
    cmd = _command()
    return cmd if "--no-browser" in cmd else [*cmd, "--no-browser"]


def _command() -> list[str]:
    if getattr(sys, "frozen", False):                      # Windows app (PyInstaller)
        return [sys.executable, *sys.argv[1:]]
    if sys.argv and sys.argv[0].endswith("__main__.py"):   # python -m homewatch
        return [sys.executable, "-m", "homewatch", *sys.argv[1:]]
    return [sys.executable, *sys.argv]


def move_folder_contents(src: Path, dst: Path) -> list[str]:
    """Move everything from src into dst without overwriting. Returns names it had to skip."""
    skipped: list[str] = []
    src, dst = Path(src), Path(dst)
    if not src.is_dir() or src.resolve() == dst.resolve():
        return skipped
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dst / item.name
        if target.exists():
            if item.is_dir() and target.is_dir():
                skipped += [f"{item.name}/{s}" for s in move_folder_contents(item, target)]
                try:
                    item.rmdir()
                except OSError:
                    pass
            else:
                skipped.append(item.name)
            continue
        shutil.move(str(item), str(target))
    return skipped


def restart_now(hw, moves: list[tuple[Path, Path]] | None = None) -> None:
    """Stop, move folders, start a new copy and exit. Runs on a background thread."""
    log.info("Restarting HomeWatch...")
    try:
        hw.stop()
    except Exception:  # noqa: BLE001
        log.exception("Problem while stopping")
    for src, dst in moves or []:
        try:
            skipped = move_folder_contents(src, dst)
            log.info("Moved %s -> %s%s", src, dst, f" (kept {len(skipped)} existing)" if skipped else "")
        except Exception:  # noqa: BLE001 - never block the restart on a move problem
            log.exception("Couldn't move %s to %s", src, dst)
    logging.shutdown()
    if Path("/.dockerenv").exists():
        os._exit(3)  # Docker's restart policy starts us again
    from .watchdog import RESTART_CODE, is_child

    if is_child():
        os._exit(RESTART_CODE)   # the supervisor starts HomeWatch again
    env = {**os.environ, ENV_FLAG: "1"}
    kw: dict = {"env": env, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(_command(), **kw)
    os._exit(0)


def make_restarter(hw):
    """The function the web page calls; returns immediately so the page can say 'restarting'."""
    def restart(moves=None):
        threading.Timer(0.8, restart_now, args=(hw, moves)).start()
    return restart
