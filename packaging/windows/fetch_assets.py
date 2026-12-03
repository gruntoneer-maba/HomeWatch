"""Download what the Windows app ships with: the ONNX models and a Windows ffmpeg build.

Usage (from the repository root, with the GitHub CLI signed in):
    python packaging/windows/fetch_assets.py dist/HomeWatch
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the homewatch package

FFMPEG_REPO = "BtbN/FFmpeg-Builds"
# Release builds (not nightly master), GPL so libx264 is included, e.g. ffmpeg-n7.1-latest-win64-gpl-7.1.zip
FFMPEG_ASSET = re.compile(r"^ffmpeg-n(\d+)\.(\d+)-latest-win64-gpl-\d+\.\d+\.zip$")


def fetch_models(dest: Path) -> None:
    from homewatch.config import DetectionConfig
    from homewatch.models import ensure_models

    paths = ensure_models(DetectionConfig(model_dir=str(dest)))
    for p in paths.values():
        print(f"model {p.name}: {p.stat().st_size:,} bytes")


def fetch_ffmpeg(dest: Path, work: Path) -> None:
    out = subprocess.run(["gh", "release", "view", "latest", "-R", FFMPEG_REPO, "--json", "assets"],
                         check=True, capture_output=True, text=True).stdout
    names = [a["name"] for a in json.loads(out)["assets"]]
    matches = sorted((tuple(map(int, m.groups())), n) for n in names if (m := FFMPEG_ASSET.match(n)))
    if not matches:
        sys.exit(f"No Windows ffmpeg release build found in {FFMPEG_REPO}; assets were: {names}")
    name = matches[-1][1]
    print("ffmpeg:", name)
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(["gh", "release", "download", "latest", "-R", FFMPEG_REPO, "-p", name,
                    "-p", "checksums.sha256", "-D", str(work), "--clobber"], check=True)
    # Check the download against the checksum list published with the same release.
    expected = None
    for line in (work / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            expected = parts[0].lower()
    if not expected:
        sys.exit(f"{name} isn't listed in the release's checksums.sha256")
    digest = hashlib.sha256((work / name).read_bytes()).hexdigest()
    if digest != expected:
        sys.exit(f"{name} doesn't match its published SHA-256 ({digest} != {expected})")
    print(f"ffmpeg SHA-256 verified: {digest}")
    with zipfile.ZipFile(work / name) as z:
        z.extractall(work)
    top = work / name[:-4]
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(top / "bin" / "ffmpeg.exe", dest / "ffmpeg.exe")
    shutil.copy2(top / "LICENSE.txt", dest / "LICENSE.txt")


def main() -> None:
    app = Path(sys.argv[1] if len(sys.argv) > 1 else "dist/HomeWatch")
    if not app.is_dir():
        sys.exit(f"{app} doesn't exist - run PyInstaller first")
    fetch_models(app / "models")
    fetch_ffmpeg(app / "ffmpeg", Path("build") / "ffmpeg-download")


if __name__ == "__main__":
    main()
