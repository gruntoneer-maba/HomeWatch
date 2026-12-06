"""Per-camera pipeline: RTSP reader -> motion gate -> objects -> faces -> events/clips/alerts."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .config import CameraConfig, Config
from .detector import Detection, ObjectDetector, in_zone
from .events import EventStore
from .faces import Face, FaceDB, FaceEngine
from .notify import Notifier
from .recorder import ClipWriter, MotionDetector, PreRollBuffer, SegmentRecorder

log = logging.getLogger(__name__)

# RTSP over TCP is far more reliable than UDP on Wi-Fi cameras
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

COLORS = {"known": (80, 200, 80), "unknown": (40, 40, 230), "object": (230, 160, 40)}


class RtspSource:
    """Reads frames on a background thread and keeps only the newest (avoids RTSP lag)."""

    def __init__(self, url: str, hw: bool = True, hw_device: int = -1):
        self.url = url
        self.want_hw = hw
        self.hw_device = hw_device   # graphics card number for decoding; -1 = Windows' choice
        self.max_fps = 0.0       # >0: only convert this many frames a second into pictures
        self.hw = False          # True while the graphics card decodes this stream
        self._hw_broken = False  # opening with the card failed once: stay on the processor
        self._frame: np.ndarray | None = None
        self._seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.connected = False
        self._t = threading.Thread(target=self._run, daemon=True, name=f"rtsp")
        self._t.start()

    def _run(self):
        backoff = 1
        while not self._stop.is_set():
            cap = self._open()
            if not cap.isOpened():
                self.connected = False
                self._hw_broken = False
                log.warning("Cannot open %s - retrying in %ss", _redact(self.url), backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)
                continue
            log.info("Connected to %s", _redact(self.url))
            self.connected, backoff = True, 1
            got = 0
            next_due = 0.0
            while not self._stop.is_set():
                # grab() takes the next frame from the stream (it has to, to keep up); turning it into
                # a picture (retrieve) is skipped for frames nobody would use
                ok = cap.grab()
                frame = None
                if ok:
                    now = time.monotonic()
                    if self.max_fps <= 0 or now >= next_due:
                        next_due = max(next_due + 1.0 / self.max_fps, now) if self.max_fps > 0 else 0.0
                        ok, frame = cap.retrieve()
                    else:
                        continue
                if not ok:
                    if self.hw and got == 0:
                        # opened on the card but no picture came out: use the processor next time
                        self._hw_broken = True
                        log.warning("No picture from graphics card decoding for %s - "
                                    "switching to the processor", _redact(self.url))
                    else:
                        log.warning("Stream lost: %s", _redact(self.url))
                    break
                got += 1
                with self._lock:
                    self._frame, self._seq = frame, self._seq + 1
            self.connected = False
            cap.release()
            self._stop.wait(1)

    def _open(self):
        if self.url.isdigit():
            self.hw = False
            return cv2.VideoCapture(int(self.url), cv2.CAP_ANY)
        accel = getattr(cv2, "CAP_PROP_HW_ACCELERATION", None)
        if self.want_hw and not self._hw_broken and accel is not None:
            params = [accel, getattr(cv2, "VIDEO_ACCELERATION_ANY", 1)]
            device_prop = getattr(cv2, "CAP_PROP_HW_DEVICE", None)
            if self.hw_device >= 0 and device_prop is not None:
                params += [device_prop, self.hw_device]
            try:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, params)
            except cv2.error:
                cap = None
            if cap is not None and cap.isOpened():
                self.hw = cap.get(accel) > 0
                if not self.hw:
                    log.info("Graphics card decoding not available for %s - using the processor",
                             _redact(self.url))
                return cap
            if cap is not None:
                cap.release()
            # the stream may be fine but the card refused it: try once more without
            self._hw_broken = True
            log.info("Opening %s with graphics card decoding failed - trying the processor",
                     _redact(self.url))
        self.hw = False
        return cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)

    def read(self) -> tuple[int, np.ndarray | None]:
        with self._lock:
            return self._seq, self._frame

    def close(self):
        self._stop.set()


def _redact(url: str) -> str:
    """Hide passwords in rtsp://user:pass@host URLs when logging."""
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return url


@dataclass
class ActiveEvent:
    id: int
    started: float
    last_seen: float
    labels: set[str] = field(default_factory=set)
    people: set[str] = field(default_factory=set)
    unknown_embeddings: list[np.ndarray] = field(default_factory=list)
    max_confidence: float = 0.0
    has_face_snapshot: bool = False
    writer: ClipWriter | None = None
    clip: str | None = None


class CameraWorker(threading.Thread):
    MAX_UNKNOWN_PER_EVENT = 6

    def __init__(self, cam: CameraConfig, cfg: Config, detector: ObjectDetector,
                 face_engine: FaceEngine | None, facedb: FaceDB | None, store: EventStore,
                 notifier: Notifier, source_factory: Callable[[str], object] = RtspSource):
        super().__init__(daemon=True, name=f"cam-{cam.slug}")
        self.cam, self.cfg = cam, cfg
        self.detector, self.face_engine, self.facedb = detector, face_engine, facedb
        self.store, self.notifier = store, notifier
        self.source_factory = source_factory
        self.source = None
        self.encoder = None    # recorder.EncoderChoice shared by all cameras (set by the app)
        self.segments: SegmentRecorder | None = None   # main stream copied to disk (two-stream cameras)
        self._joins: list[threading.Thread] = []        # clips still being joined from pieces
        self.motion = MotionDetector(cam.motion_threshold)
        self.preroll = PreRollBuffer(cfg.events.pre_roll_seconds, cam.record_fps)
        self.event: ActiveEvent | None = None
        # not "_stop": threading.Thread has its own _stop() that join() calls on Python 3.12
        self._halt = threading.Event()
        self._motion_state = False
        self._person_state = False
        self._overlay: tuple[float, list[Detection], list[Face]] = (0.0, [], [])
        self._live_state: tuple | None = None   # (time, detections, faces, recording)
        self._live_cache: tuple | None = None   # (frame number, picture, jpeg) - made on demand
        self._live_small: tuple[int, bytes] | None = None   # (frame number, jpeg) for big grids
        self._raw_frame: np.ndarray | None = None
        self._live_seq = 0
        self._live_lock = threading.Lock()
        self.last_frame_at = 0.0
        self.fps = 0.0
        self.status = "starting"
        data = cfg.data_path
        self.clips_dir = cfg.clips_path / cam.slug
        self.snap_dir = data / "snapshots"
        self.unknown_dir = data / "unknown_faces"
        for d in (self.clips_dir, self.snap_dir, self.unknown_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ thread loop
    def run(self):
        src = self.source = self.source_factory(self.cam.url)
        if hasattr(src, "max_fps"):
            src.max_fps = self.cam.record_fps
        if self.cam.record and self.cam.record_url:
            ev = self.cfg.events
            seg = SegmentRecorder(self.cam.record_url, self.cfg.data_path / "segments" / self.cam.slug,
                                  ev.pre_roll_seconds + ev.max_event_seconds + ev.post_roll_seconds + 60,
                                  name=self.cam.name)
            if seg.available:
                self.segments = seg
                log.info("[%s] recording the main stream without re-encoding", self.cam.name)
            else:
                log.warning("[%s] ffmpeg not found: recording the detection stream instead", self.cam.name)
        tick = 1.0 / self.cam.record_fps
        every = max(1, round(self.cam.record_fps / self.cam.analysis_fps))
        n, last_seq = 0, -1
        try:
            while not self._halt.is_set():
                t0 = time.monotonic()
                seq, frame = src.read()
                self.status = "online" if getattr(src, "connected", True) else "reconnecting"
                if frame is not None and seq != last_seq:
                    last_seq = seq
                    try:
                        self.process_frame(frame, time.time(), analyse=(n % every == 0))
                    except Exception:  # noqa: BLE001
                        log.exception("[%s] frame processing failed", self.cam.name)
                    n += 1
                elif self.event and time.time() - self.event.last_seen > self._post_roll + 10:
                    self._end_event(time.time())  # stream died mid-event
                self._halt.wait(max(0.0, tick - (time.monotonic() - t0)))
        finally:
            # Shutting down: finish the recording in progress, then wait for clips still being
            # joined, so nothing recorded is lost.
            if self.segments:
                self.segments.close()
            if self.event:
                self._end_event(time.time(), final=True)
            for t in self._joins:
                t.join(timeout=30)
            src.close()

    def stop(self):
        self._halt.set()

    @property
    def _post_roll(self) -> float:
        return self.cfg.events.post_roll_seconds

    # ------------------------------------------------------------------ pipeline
    def process_frame(self, frame: np.ndarray, now: float, analyse: bool = True):
        if analyse:
            self._analyse(frame, now)
        # recording
        if self.event and self.event.writer:
            self.event.writer.write(frame)
        elif self.cam.record and not self.segments:
            self.preroll.add(frame)
        self._update_live(frame, now)

    def _analyse(self, frame: np.ndarray, now: float):
        moving = self.motion.moving(frame)
        if moving != self._motion_state:
            self._motion_state = moving
            self.notifier.state(self.cam, "motion", moving)

        dets: list[Detection] = []
        faces: list[Face] = []
        if moving or self.event:
            dets = [d for d in self.detector.detect(frame, self.cam.min_confidence)
                    if d.label in self.cam.objects and in_zone(d, self.cam.zone, frame.shape)]
            if (self.cam.face_recognition and self.face_engine
                    and any(d.label == "person" for d in dets)):
                faces = self.face_engine.find_faces(frame, self.cfg.detection.face_min_size)
                if self.facedb:
                    faces = [self.facedb.identify(f) for f in faces]
        self._overlay = (now, dets, faces)

        person = any(d.label == "person" for d in dets)
        if person != self._person_state:
            self._person_state = person
            self.notifier.state(self.cam, "person", person)

        if dets:
            if not self.event:
                self._start_event(frame, now, dets)
            ev = self.event
            ev.last_seen = now
            new_labels = {d.label for d in dets} - ev.labels
            ev.labels |= {d.label for d in dets}
            ev.max_confidence = max(ev.max_confidence, max(d.confidence for d in dets))
            if new_labels:
                self.notifier.state(self.cam, "last_object", sorted(new_labels)[0])
            self._handle_faces(frame, faces, now)
            self.store.update(ev.id, labels=ev.labels, people=ev.people,
                              unknown_faces=len(ev.unknown_embeddings), max_confidence=ev.max_confidence)
        if self.event:
            idle = now - self.event.last_seen
            if idle > self._post_roll or now - self.event.started > self.cfg.events.max_event_seconds:
                self._end_event(now)

    def _handle_faces(self, frame: np.ndarray, faces: list[Face], now: float):
        ev = self.event
        for f in faces:
            if f.name:
                if f.name not in ev.people:
                    ev.people.add(f.name)
                    self.notifier.state(self.cam, "last_person", f.name)
                    self.notifier.event(self.cam, "known_person",
                                        {"event_id": ev.id, "person": f.name,
                                         "similarity": round(f.similarity, 3)},
                                        self._jpeg(self._annotate(frame, [], [f])))
                continue
            # unknown: keep a few distinct crops per event so they can be enrolled later
            if any(float(e @ f.embedding) > 0.5 for e in ev.unknown_embeddings):
                continue
            if len(ev.unknown_embeddings) >= self.MAX_UNKNOWN_PER_EVENT:
                continue
            first = not ev.unknown_embeddings
            ev.unknown_embeddings.append(f.embedding)
            name = f"{ev.id}_{len(ev.unknown_embeddings)}.jpg"
            cv2.imwrite(str(self.unknown_dir / name), f.crop)
            np.save(self.unknown_dir / name.replace(".jpg", ".npy"), f.embedding)
            self.store.add_unknown_face(ev.id, name)
            if first:
                self.notifier.state(self.cam, "unknown_face", True)
                self.notifier.event(self.cam, "unknown_face", {"event_id": ev.id},
                                    self._jpeg(self._annotate(frame, [], [f])))
        if faces and not ev.has_face_snapshot:
            ev.has_face_snapshot = True
            self._save_snapshot(frame, [], faces)

    def _start_event(self, frame: np.ndarray, now: float, dets: list[Detection]):
        eid = self.store.start(self.cam.name, now - (self.cfg.events.pre_roll_seconds if self.cam.record else 0))
        ev = ActiveEvent(eid, now, now)
        if self.cam.record:
            day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            (self.clips_dir / day).mkdir(exist_ok=True)
            rel = f"clips/{self.cam.slug}/{day}/{eid}.mp4"
        if self.cam.record and self.segments:
            ev.clip = rel        # joined from the main stream's pieces when the event ends
        elif self.cam.record:
            h, w = frame.shape[:2]
            ev.writer = ClipWriter(self.cfg.clip_file(rel), self.cam.record_fps, (w - w % 2, h - h % 2),
                                   encoder=self.encoder)
            ev.clip = rel
            for f in self.preroll.drain():
                ev.writer.write(f)
        self.event = ev
        snap = self._save_snapshot(frame, dets, [])
        self.store.update(eid, clip=ev.clip)
        log.info("[%s] event %s started: %s", self.cam.name, eid, ", ".join(d.label for d in dets))
        self.notifier.event(self.cam, "event_start",
                            {"event_id": eid, "labels": sorted({d.label for d in dets})}, snap)

    def _end_event(self, now: float, final: bool = False):
        ev, self.event = self.event, None
        if ev.writer:
            ev.writer.close()
        self.store.update(ev.id, ended=now)
        if self.segments and ev.clip:
            start = ev.started - self.cfg.events.pre_roll_seconds
            if final:
                self._join_clip(self.segments, ev.id, ev.clip, start, now, wait=False)
            else:
                t = threading.Thread(target=self._join_clip, args=(self.segments, ev.id, ev.clip, start, now),
                                     daemon=True, name=f"clip-{ev.id}")
                self._joins = [j for j in self._joins if j.is_alive()] + [t]
                t.start()
        if ev.unknown_embeddings:
            self.notifier.state(self.cam, "unknown_face", False)
        if self._person_state:
            self._person_state = False
            self.notifier.state(self.cam, "person", False)
        log.info("[%s] event %s ended (%.0fs)", self.cam.name, ev.id, now - ev.started)
        self.notifier.event(self.cam, "event_end",
                            {"event_id": ev.id, "labels": sorted(ev.labels), "people": sorted(ev.people),
                             "unknown_faces": len(ev.unknown_embeddings),
                             "duration": round(now - ev.started, 1)})

    def _join_clip(self, seg: SegmentRecorder, eid: int, rel: str, start: float, end: float, wait: bool = True):
        """Wait for the last piece to be finished, then make the event's clip from the pieces."""
        if wait:
            deadline = time.monotonic() + seg.SEGMENT * 3 + 2
            while seg.running and time.monotonic() < deadline:   # stop waiting if HomeWatch is closing
                time.sleep(0.25)
        if not seg.save_clip(start, end, self.cfg.clip_file(rel)):
            log.warning("[%s] no recording for event %s (main stream unavailable?)", self.cam.name, eid)
            self.store.update(eid, clip="")   # empty: no clip

    def _save_snapshot(self, frame, dets, faces) -> bytes:
        jpeg = self._jpeg(self._annotate(frame, dets, faces))
        name = f"{self.event.id}.jpg"
        (self.snap_dir / name).write_bytes(jpeg)
        self.store.update(self.event.id, snapshot=name)
        return jpeg

    # ------------------------------------------------------------------ live view
    @staticmethod
    def _jpeg(img: np.ndarray, quality: int = 80) -> bytes:
        return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()

    def _annotate(self, frame: np.ndarray, dets: list[Detection], faces: list[Face]) -> np.ndarray:
        img = frame.copy()
        for d in dets:
            cv2.rectangle(img, d.box[:2], d.box[2:], COLORS["object"], 2)
            _label(img, f"{d.label} {d.confidence:.0%}", d.box, COLORS["object"])
        for f in faces:
            color = COLORS["known" if f.name else "unknown"]
            cv2.rectangle(img, f.box[:2], f.box[2:], color, 2)
            _label(img, f.name or "Unknown", f.box, color)
        return img

    def _update_live(self, frame: np.ndarray, now: float):
        """Only remembers the newest frame. The picture for the live view is drawn and
        compressed when someone actually looks at it (see live_jpeg)."""
        t, dets, faces = self._overlay
        if now - t > 1.5:   # stale boxes disappear
            dets, faces = [], []
        if self.last_frame_at:
            dt = max(1e-3, now - self.last_frame_at)
            self.fps = 0.9 * self.fps + 0.1 * (1.0 / dt) if self.fps else 1.0 / dt
        self.last_frame_at = now
        with self._live_lock:
            self._raw_frame = frame
            self._live_state = (now, dets, faces, self.event is not None)
            self._live_seq += 1

    def _render_live(self, frame: np.ndarray, now: float, dets, faces, recording: bool) -> np.ndarray:
        h, w = frame.shape[:2]
        img = self._annotate(frame, dets, faces)
        if w > 1280:
            img = cv2.resize(img, (1280, int(h * 1280 / w)))
        if self.cam.zone and len(self.cam.zone) >= 3:
            zh, zw = img.shape[:2]
            pts = np.array([[int(x * zw), int(y * zh)] for x, y in self.cam.zone], np.int32)
            cv2.polylines(img, [pts], True, (0, 200, 255), 1, cv2.LINE_AA)
        if recording:
            cv2.circle(img, (20, 20), 8, (0, 0, 255), -1)
        cv2.putText(img, datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"),
                    (36, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
        return img

    def _live_image(self) -> tuple[int, np.ndarray | None, bytes | None]:
        """(frame number, annotated picture, full-size JPEG), made once per frame on demand."""
        with self._live_lock:
            seq, frame, state = self._live_seq, self._raw_frame, self._live_state
            if self._live_cache and self._live_cache[0] == seq:
                return self._live_cache
        if frame is None or state is None:
            return seq, None, None
        img = self._render_live(frame, *state)
        jpg = self._jpeg(img, 70)
        with self._live_lock:
            if not self._live_cache or self._live_cache[0] < seq:
                self._live_cache = (seq, img, jpg)
        return seq, img, jpg

    def live_jpeg(self, width: int | None = None) -> bytes | None:
        """Latest annotated picture; with width, a smaller copy (cached per frame) for big grids."""
        seq, img, jpg = self._live_image()
        if img is None:
            return None
        if not width or img.shape[1] <= width:
            return jpg
        with self._live_lock:
            if self._live_small and self._live_small[0] == seq:
                return self._live_small[1]
        h, w = img.shape[:2]
        small = cv2.resize(img, (width, max(1, int(h * width / w))), interpolation=cv2.INTER_AREA)
        sjpg = self._jpeg(small, 70)
        with self._live_lock:
            self._live_small = (seq, sjpg)
        return sjpg

    def raw_snapshot(self) -> np.ndarray | None:
        """Latest picture without overlays (used to draw a detection zone)."""
        with self._live_lock:
            return None if self._raw_frame is None else self._raw_frame.copy()


def _label(img, text, box, color):
    x1, y1 = box[0], box[1]
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
    y = max(y1, th + 6)
    cv2.rectangle(img, (x1, y - th - 6), (x1 + tw + 6, y), color, -1)
    cv2.putText(img, text, (x1 + 3, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
