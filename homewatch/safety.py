"""Guards for values that come from the browser: folders chosen in Settings, and 'go back' redirects."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

# Folders HomeWatch must never store recordings in, even if a signed-in user asks.
_SYSTEM_LINUX = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/proc", "/run", "/sbin",
                 "/sys", "/usr", "/var/log", "/var/run")


def _system_dirs() -> list[str]:
    if os.name == "nt":
        out = []
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            v = os.environ.get(var)
            if v:
                out.append(os.path.normcase(os.path.realpath(v)))
        return out
    return [os.path.realpath(p) for p in _SYSTEM_LINUX]


def storage_roots(extra: list[str] | None = None) -> list[str]:
    """Places a recordings or data folder may go: any mounted drive, the user's home, and
    HomeWatch's own folders. On Linux the system disk's root itself isn't one of them,
    only the usual data places on it (/home, /srv, /mnt, /media, /opt, /data, /var/lib)."""
    roots: set[str] = set()
    try:
        import psutil

        for part in psutil.disk_partitions(all=False):
            roots.add(part.mountpoint)
    except Exception:  # noqa: BLE001 - psutil missing or no permission
        pass
    if os.name == "nt":
        import string

        roots |= {f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")}
    else:
        roots.discard("/")
        roots |= {"/home", "/srv", "/mnt", "/media", "/opt", "/data", "/var/lib", "/app"}
    roots.add(str(Path.home()))
    roots |= set(extra or [])
    return sorted({os.path.normcase(os.path.realpath(r)) for r in roots if r})


def _inside(path: str, root: str) -> bool:
    root = root.rstrip("\\/")
    return path == root or path.startswith(root + os.sep)


def safe_folder(raw: str, extra_roots: list[str] | None = None) -> tuple[str, str]:
    """Check a folder typed in Settings. Returns (problem, normalised_path); problem is '' if fine.

    The folder is created (and a test file written) only when it passes the checks."""
    raw = (raw or "").strip()
    example = r"D:\HomeWatch" if os.name == "nt" else "/srv/homewatch"
    if not raw:
        return "", ""
    if len(raw) > 400 or "\0" in raw:
        return "That folder path is too long.", ""
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        return f"Use a full folder path, for example {example}.", ""
    real = os.path.realpath(os.path.normpath(expanded))
    path = os.path.normcase(real)          # case-insensitive comparisons on Windows
    roots = storage_roots(extra_roots)
    if not any(_inside(path, r) for r in roots):
        return (f"Choose a folder on a data drive or in your user folder, for example {example}.", "")
    if any(_inside(path, s) for s in _system_dirs()):
        return "That's a system folder. Choose a folder for your own files.", ""
    if path in roots and os.name != "nt" and path in ("/home", "/srv", "/mnt", "/media", "/opt", "/var/lib"):
        return f"Choose a folder inside {path}, for example {path}{os.sep}homewatch.", ""
    path = real
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".homewatch-write-test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
    except OSError as e:
        return f"HomeWatch can't write to {path}: {e.strerror or e}.", ""
    return "", path


def safe_back(referrer: str | None, host: str, default: str) -> str:
    """Where to send the browser 'back' to: only a page on this HomeWatch, never another site."""
    if not referrer:
        return default
    parts = urlsplit(referrer)
    if parts.netloc and parts.netloc != host:
        return default
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        return default
    return path + (f"?{parts.query}" if parts.query else "")

