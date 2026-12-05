"""Motion detection and clip recording (H.264 via ffmpeg so clips play in the browser)."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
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


# Video encoders, best first. Each: (ffmpeg codec, extra arguments, pixel format fed to it).
ENCODERS: dict[str, tuple[str, list[str], str]] = {
    "nvenc": ("h264_nvenc", ["-preset", "p4", "-rc", "vbr", "-cq", "28", "-b:v", "0"], "yuv420p"),
    "amf": ("h264_amf", ["-quality", "speed", "-rc", "cqp", "-qp_i", "26", "-qp_p", "28"], "nv12"),
    "qsv": ("h264_qsv", ["-preset", "veryfast", "-global_quality", "26"], "nv12"),
    "mf": ("h264_mf", ["-hw_encoding", "1", "-b:v", "3M"], "nv12"),
    "cpu": ("libx264", ["-preset", "veryfast", "-crf", "26"], "yuv420p"),
}
ENCODER_NAMES = {"nvenc": "NVIDIA (NVENC)", "amf": "AMD (AMF)", "qsv": "Intel Quick Sync",
                 "mf": "Windows Media Foundation", "cpu": "Processor (x264)"}
HW_ORDER = ("nvenc", "amf", "qsv", "mf")


class EncoderChoice:
    """Works out which H.264 encoder to use for clips and remembers failures.

    Graphics card encoders are tried with a tiny test clip when HomeWatch starts; one that
    fails later while recording is dropped and the processor takes over.
    """

    def __init__(self, preference: str = "auto"):
        self.preference = preference if preference in ENCODERS or preference == "auto" else "auto"
        self.available: list[str] | None = None    # None = not probed yet
        self.failed: set[str] = set()
        self._lock = threading.Lock()

    def probe(self, ffmpeg: str | None = None, timeout: float = 15.0) -> list[str]:
        ffmpeg = ffmpeg or shutil.which("ffmpeg")
        found: list[str] = []
        if ffmpeg:
            for key in HW_ORDER:
                if _try_encoder(ffmpeg, key, timeout):
                    found.append(key)
            found.append("cpu")
        with self._lock:
            self.available = found
        if found:
            log.info("Clip encoders available: %s", ", ".join(ENCODER_NAMES[k] for k in found))
        return found

    def probe_in_background(self):
        threading.Thread(target=self.probe, daemon=True, name="encoder-probe").start()

    def current(self) -> str:
        with self._lock:
            avail, failed = self.available, set(self.failed)
        if self.preference != "auto":
            if self.preference == "cpu" or self.preference not in failed:
                return self.preference
            return "cpu"
        if not avail:            # still probing: be safe
            return "cpu"
        for key in avail:
            if key not in failed:
                return key
        return "cpu"

    def mark_failed(self, key: str):
        if key == "cpu":
            return
        with self._lock:
            self.failed.add(key)
        log.warning("%s encoder failed while recording - clips now use the processor",
                    ENCODER_NAMES.get(key, key))

    def status(self) -> dict:
        with self._lock:
            avail = None if self.available is None else list(self.available)
            failed = sorted(self.failed)
        cur = self.current()
        return {"preference": self.preference, "current": cur, "current_name": ENCODER_NAMES[cur],
                "available": avail, "failed": failed,
                "gpu": cur != "cpu", "probing": avail is None}


def encode_args(key: str) -> list[str]:
    codec, extra, pix = ENCODERS[key]
    return ["-c:v", codec, *extra, "-pix_fmt", pix]


def _try_encoder(ffmpeg: str, key: str, timeout: float) -> bool:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "color=c=gray:s=640x360:r=10", "-frames:v", "10", *encode_args(key), "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=timeout, **_no_window())
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        log.debug("Encoder %s not usable: %s", key, r.stderr.decode(errors="replace").strip()[:300])
    return r.returncode == 0


_default_choice = EncoderChoice()


class ClipWriter:
    """Writes frames to an MP4 with ffmpeg (graphics card encoder when there is one, else
    libx264). If the card's encoder stops part way, the clip is restarted on the processor.
    Without ffmpeg, falls back to OpenCV mp4v."""

    def __init__(self, path: Path, fps: float, size: tuple[int, int],
                 encoder: EncoderChoice | None = None):
        self.path = path
        self.size = size  # (w, h)
        self.fps = fps
        self.proc = None
        self.writer = None
        self.choice = encoder or _default_choice
        self.encoder = "cpu"
        self._frames: list[np.ndarray] = []   # kept until the encoder proves itself
        self._ffmpeg = shutil.which("ffmpeg")
        if self._ffmpeg:
            self._open(self.choice.current())
        else:
            log.warning("ffmpeg not found - clips use mp4v and may not play in browsers")
            self.writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)

    def _open(self, key: str):
        w, h = self.size
        self.encoder = key
        cmd = [self._ffmpeg, "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
               "-s", f"{w}x{h}", "-r", f"{self.fps:g}", "-i", "-",
               *encode_args(key), "-movflags", "+faststart", str(self.path)]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, **_no_window())

    KEEP = 60   # frames held back so a failed card encoder can be replaced without losing the start

    def write(self, frame: np.ndarray):
        if (frame.shape[1], frame.shape[0]) != self.size:
            frame = cv2.resize(frame, self.size)
        if self.writer is not None:
            self.writer.write(frame)
            return
        if self.encoder != "cpu" and len(self._frames) < self.KEEP:
            self._frames.append(frame)
        elif self._frames:
            self._frames = []
        try:
            self.proc.stdin.write(frame.tobytes())
        except (BrokenPipeError, OSError) as e:
            self._failed(e)

    def _failed(self, err: Exception):
        if self.encoder == "cpu":
            log.error("Clip write failed for %s: %s", self.path, err)
            return
        self.choice.mark_failed(self.encoder)
        replay = self._frames
        self._frames = []
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        self._open("cpu")
        try:
            for f in replay:
                self.proc.stdin.write(f.tobytes())
        except (BrokenPipeError, OSError) as e:
            log.error("Clip write failed for %s: %s", self.path, e)

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                code = self.proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                self.proc.kill()
                code = -1
            if code != 0 and self.encoder != "cpu":
                # the card's encoder gave up at the end; nothing more to rescue than a log line
                log.warning("Clip %s: %s encoder exited with %s", self.path.name,
                            ENCODER_NAMES[self.encoder], code)
                self.choice.mark_failed(self.encoder)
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


class SegmentRecorder:
    """Records a camera's main (high quality) stream without decoding it.

    ffmpeg copies the stream into short MPEG-TS pieces named after their start time. When an
    event ends, the pieces covering it (plus the seconds before and after) are joined into an
    MP4, again without re-encoding. This costs almost no processor time, whatever the resolution.
    Old pieces are deleted after `keep_seconds`.
    """

    SEGMENT = 2          # seconds per piece (cameras cut at key frames, so pieces vary)
    NAME = "%Y%m%d-%H%M%S.ts"

    def __init__(self, url: str, folder: Path, keep_seconds: float, name: str = "camera"):
        self.url, self.folder, self.keep, self.name = url, folder, max(30.0, keep_seconds), name
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in self.folder.glob("*.ts"):
            old.unlink(missing_ok=True)
        self.proc: subprocess.Popen | None = None
        self.running = False
        self._halt = threading.Event()
        self._ffmpeg = shutil.which("ffmpeg")
        self._t = threading.Thread(target=self._run, daemon=True, name=f"segments-{name}")
        if self._ffmpeg:
            self._t.start()

    @property
    def available(self) -> bool:
        return self._ffmpeg is not None

    def command(self) -> list[str]:
        cmd = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if self.url.lower().startswith("rtsp"):
            cmd += ["-rtsp_transport", "tcp", "-timeout", "5000000"]
        elif "://" not in self.url:
            cmd += ["-re"]          # a file (tests): read it at normal speed, like a camera
        return cmd + ["-i", self.url, "-map", "0:v:0", "-c", "copy", "-f", "segment",
                      "-segment_time", str(self.SEGMENT), "-segment_format", "mpegts",
                      "-reset_timestamps", "1", "-strftime", "1", str(self.folder / self.NAME)]

    def _run(self):
        backoff = 2
        while not self._halt.is_set():
            started = time.monotonic()
            errlog = self.folder / "ffmpeg-errors.log"
            try:
                # errors go to a file: a pipe nobody reads would fill up and stall ffmpeg
                with open(errlog, "wb") as err_out:
                    self.proc = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=err_out, **_no_window())
            except OSError as e:
                log.error("[%s] can't start ffmpeg for recording: %s", self.name, e)
                return
            self.running = True
            last_clean = 0.0
            while self.proc.poll() is None and not self._halt.is_set():
                if time.monotonic() - last_clean > 10:
                    self._clean()
                    last_clean = time.monotonic()
                self._halt.wait(1)
            self.running = False
            if self._halt.is_set():
                break
            try:
                err = errlog.read_bytes()[-2000:].decode(errors="replace").strip()
            except OSError:
                err = ""
            err = re.sub(r"://[^/@\s]+@", "://***@", err)   # ffmpeg repeats the address, password and all
            log.warning("[%s] recording stream stopped%s - retrying in %ss", self.name,
                        f": {err.splitlines()[-1][:200]}" if err else "", backoff)
            backoff = 2 if time.monotonic() - started > 60 else min(backoff * 2, 60)
            self._halt.wait(backoff)
        self._stop_proc()

    def _stop_proc(self):
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                p.kill()

    def _clean(self):
        cutoff = time.time() - self.keep
        for seg, start in self.segments():
            if start < cutoff - self.SEGMENT * 3:
                seg.unlink(missing_ok=True)

    def segments(self) -> list[tuple[Path, float]]:
        out = []
        for p in self.folder.glob("*.ts"):
            try:
                out.append((p, time.mktime(time.strptime(p.stem, "%Y%m%d-%H%M%S"))))
            except ValueError:
                continue
        return sorted(out, key=lambda x: x[1])

    def save_clip(self, start: float, end: float, out: Path) -> bool:
        """Join the pieces covering [start, end] into an MP4. While recording, the piece still
        being written is left out, so call this a few seconds after `end`. Once recording has
        stopped (HomeWatch shutting down), the last piece is complete and is used too."""
        segs = self.segments()
        finished = not self.running
        chosen = []
        for i, (p, s) in enumerate(segs):
            nxt = segs[i + 1][1] if i + 1 < len(segs) else None
            if nxt is None and not finished:
                break                       # still being written
            if nxt is None:
                nxt = s + self.SEGMENT * 2
            if nxt > start and s <= end:
                chosen.append(p)
        if not chosen:
            return False
        out.parent.mkdir(parents=True, exist_ok=True)
        listing = out.with_suffix(".txt")
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in chosen), encoding="utf-8")
        tmp = out.with_name(out.stem + ".part.mp4")
        cmd = [self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0",
               "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(tmp)]
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               timeout=120, **_no_window())
            ok = r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0
            if ok:
                tmp.replace(out)
            else:
                log.error("[%s] couldn't join clip %s: %s", self.name, out.name,
                          r.stderr.decode(errors="replace").strip()[:300])
            return ok
        except (OSError, subprocess.SubprocessError) as e:
            log.error("[%s] couldn't join clip %s: %s", self.name, out.name, e)
            return False
        finally:
            listing.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)

    def close(self):
        """Stop recording; the piece being written is closed off."""
        self._halt.set()
        self._stop_proc()
        self.running = False
