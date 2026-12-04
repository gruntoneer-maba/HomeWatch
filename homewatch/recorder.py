"""Motion detection and clip recording (H.264 via ffmpeg so clips play in the browser)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from collections import deque
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)


class MotionDetector:
    """Cheap background-subtraction gate so the neural nets only run when something moves."""

    # A single running-average background (not MOG2): multi-modal models "remember" an object
    # that was seen before, so a person returning to the same spot could be missed.

    def __init__(self, threshold: float = 0.004, width: int = 320, alpha: float = 0.05,
                 pixel_threshold: int = 25):
        self.threshold = threshold
        self.width = width
        self.alpha = alpha
        self.pixel_threshold = pixel_threshold
        self.bg: np.ndarray | None = None
        self.kernel = np.ones((3, 3), np.uint8)

    def __call__(self, frame: np.ndarray) -> float:
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (self.width, max(1, int(h * self.width / w))))
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0).astype(np.float32)
        if self.bg is None or self.bg.shape != gray.shape:
            self.bg = gray
            return 0.0
        diff = cv2.absdiff(gray, self.bg)
        cv2.accumulateWeighted(gray, self.bg, self.alpha)
        mask = (diff > self.pixel_threshold).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self.kernel)
        return float(np.count_nonzero(mask)) / mask.size

    def moving(self, frame: np.ndarray) -> bool:
        return self(frame) >= self.threshold


def _no_window() -> dict:
    """On Windows, start ffmpeg without a console window. The HomeWatch app has no console,
    so otherwise Windows opens a CMD window for every clip being recorded."""
    if os.name != "nt":
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}


class ClipWriter:
    """Writes frames to an MP4. Uses ffmpeg/libx264 when available, else OpenCV mp4v."""

    def __init__(self, path: Path, fps: float, size: tuple[int, int]):
        self.path = path
        self.size = size  # (w, h)
        self.proc = None
        self.writer = None
        w, h = size
        if shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                   "-s", f"{w}x{h}", "-r", f"{fps:g}", "-i", "-",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)]
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, **_no_window())
        else:
            log.warning("ffmpeg not found - clips use mp4v and may not play in browsers")
            self.writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)

    def write(self, frame: np.ndarray):
        if (frame.shape[1], frame.shape[0]) != self.size:
            frame = cv2.resize(frame, self.size)
        try:
            if self.proc:
                self.proc.stdin.write(frame.tobytes())
            else:
                self.writer.write(frame)
        except (BrokenPipeError, OSError) as e:
            log.error("Clip write failed for %s: %s", self.path, e)

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        if self.writer:
            self.writer.release()


class PreRollBuffer:
    """Keeps the last N seconds of frames so clips start before the trigger."""

    def __init__(self, seconds: float, fps: float):
        self.frames: deque[np.ndarray] = deque(maxlen=max(1, int(seconds * fps)))

    def add(self, frame: np.ndarray):
        self.frames.append(frame)

    def drain(self) -> list[np.ndarray]:
        out = list(self.frames)
        self.frames.clear()
        return out
