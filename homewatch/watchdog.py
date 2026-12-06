"""Keeps HomeWatch running.

The Windows app starts as a small supervisor that starts the real HomeWatch as a second process
and waits. If HomeWatch dies (for example a graphics driver crashes inside it), the supervisor
starts it again a few seconds later. A normal stop (Shut down button, "Stop HomeWatch",
uninstall) ends both. A restart from the web page is just a quick stop and start.
"""
from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

log = logging.getLogger("homewatch.watchdog")

CHILD_ENV = "HOMEWATCH_CHILD"          # set in the HomeWatch process the supervisor starts
CRASH_ENV = "HOMEWATCH_RECOVERED"      # "<time>|<what happened>|<crashes in the last hour>"
RESTART_CODE = 75                      # HomeWatch asking to be started again (web page Restart)

_KNOWN = {
    0xC0000005: "a program part crashed (access violation), most often the graphics card driver",
    0xC0000409: "a program part crashed (stack check failure)",
    0xC0000374: "a program part crashed (memory corruption)",
    0xC000001D: "a program part crashed (illegal instruction)",
    0xC00000FD: "a program part crashed (stack overflow)",
    0xE06D7363: "a program part crashed (unhandled C++ error)",
    0xC0000017: "the computer ran out of memory",
    0x40010004: "HomeWatch was ended by Windows or another program",
    1: "HomeWatch was ended by Task Manager or another program",
}


def exit_description(code: int) -> str:
    unsigned = code & 0xFFFFFFFF
    text = _KNOWN.get(unsigned) or _KNOWN.get(code)
    return f"{text} (exit code {unsigned:#010x})" if text else f"it stopped with exit code {unsigned:#x}"


def is_child() -> bool:
    return os.environ.get(CHILD_ENV) == "1"


def recovered_info() -> dict | None:
    """In the HomeWatch process: what the supervisor told it about the crash it recovered from."""
    raw = os.environ.get(CRASH_ENV, "")
    parts = raw.split("|", 2)
    if len(parts) != 3:
        return None
    try:
        return {"at": float(parts[0]), "why": parts[1], "recent": int(parts[2])}
    except ValueError:
        return None


def supervise(cmd: list[str], stop_flag: Path, restart_flag_env: str, *, spawn=subprocess.Popen,
              sleep=time.sleep, clock=time.monotonic, now=time.time, max_runs: int | None = None) -> int:
    """Run HomeWatch and start it again whenever it stops unexpectedly. Returns its exit code
    when it stops normally."""
    crashes: list[float] = []
    extra: dict[str, str] = {}
    runs = 0
    while max_runs is None or runs < max_runs:
        runs += 1
        env = {**os.environ, CHILD_ENV: "1", **extra}
        try:
            proc = spawn(cmd, env=env)
        except OSError as e:
            log.error("Couldn't start HomeWatch: %s", e)
            return 1
        code = proc.wait()
        extra = {}
        if code == 0:
            log.info("HomeWatch stopped normally")
            return 0
        if code == RESTART_CODE:
            log.info("HomeWatch restarting")
            extra = {restart_flag_env: "1"}
            continue
        t = clock()
        crashes = [c for c in crashes if t - c < 3600] + [t]
        why = exit_description(code)
        recent_10min = sum(1 for c in crashes if t - c < 600)
        delay = 5 if recent_10min < 3 else 60      # crashing over and over: give the card a minute
        log.error("HomeWatch stopped unexpectedly: %s. Starting it again in %ss (%d crash(es) in the last hour)",
                  why, delay, len(crashes))
        extra = {restart_flag_env: "1", CRASH_ENV: f"{now():.0f}|{why}|{len(crashes)}"}
        waited = 0.0
        while waited < delay:                       # "Stop HomeWatch" while waiting: just stop
            if stop_flag.exists():
                try:
                    stop_flag.unlink()
                except OSError:
                    pass
                log.info("Stop requested while HomeWatch was down - not starting it again")
                return 0
            sleep(0.5)
            waited += 0.5
    return 0


def setup_log(root: Path) -> None:
    import logging.handlers

    h = logging.handlers.RotatingFileHandler(root / "watchdog.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False
