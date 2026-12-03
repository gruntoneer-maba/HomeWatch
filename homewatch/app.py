"""Wires everything together: models, stores, camera workers, retention cleanup."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from .camera import CameraWorker, RtspSource
from .config import Config
from .events import EventStore
from .faces import FaceDB, OpenCVFaceEngine
from .notify import Notifier

log = logging.getLogger(__name__)


class HomeWatch:
    def __init__(self, cfg: Config, detector=None, face_engine=None, source_factory=RtspSource):
        self.cfg = cfg
        data = cfg.data_path
        data.mkdir(parents=True, exist_ok=True)
        if detector is None or face_engine is None:
            from .detector import YoloxDetector
            from .models import ensure_models

            paths = ensure_models(cfg.detection)
            detector = detector or YoloxDetector(str(paths["object"]), use_cuda=cfg.detection.use_cuda)
            face_engine = face_engine or OpenCVFaceEngine(str(paths["face_detect"]),
                                                          str(paths["face_recognize"]))
        self.detector = detector
        self.face_engine = face_engine
        self.store = EventStore(data / "homewatch.db")
        self.facedb = FaceDB(data / "faces.db", data / "known_faces", cfg.detection.face_match_threshold)
        self.notifier = Notifier(cfg.mqtt, cfg.webhook, cfg.cameras)
        self.source_factory = source_factory
        self._cam_lock = threading.Lock()
        self.workers: dict[str, CameraWorker] = {}
        for cam in cfg.cameras:
            if cam.enabled:
                self.workers[cam.slug] = CameraWorker(cam, cfg, detector, face_engine, self.facedb,
                                                      self.store, self.notifier, source_factory)
        self._stop = threading.Event()

    def add_camera(self, cam) -> None:
        """Start a newly added camera without restarting HomeWatch."""
        with self._cam_lock:
            if any(c.slug == cam.slug for c in self.cfg.cameras):
                raise ValueError(f"There's already a camera called {cam.name!r}")
            self.cfg.cameras.append(cam)
            if cam.enabled:
                w = CameraWorker(cam, self.cfg, self.detector, self.face_engine, self.facedb,
                                 self.store, self.notifier, self.source_factory)
                self.workers[cam.slug] = w
                w.start()
        mqtt = getattr(self.notifier, "mqtt", None)
        if mqtt is not None:
            try:
                mqtt._discovery(cam)  # Home Assistant entities for the new camera
            except Exception:  # noqa: BLE001 - HA entities also appear on the next reconnect
                log.warning("Couldn't announce %s to Home Assistant yet", cam.name)

    def start(self):
        for w in self.workers.values():
            w.start()
        threading.Thread(target=self._retention_loop, daemon=True, name="retention").start()

    def stop(self):
        self._stop.set()
        for w in self.workers.values():
            w.stop()
        for w in self.workers.values():
            w.join(timeout=10)
        self.notifier.close()

    def cleanup(self) -> int:
        cutoff = time.time() - self.cfg.events.retention_days * 86400
        data = self.cfg.data_path
        removed = self.store.delete_older_than(cutoff)
        for ev in removed:
            if ev.get("clip"):
                (data / ev["clip"]).unlink(missing_ok=True)
            if ev.get("snapshot"):
                (data / "snapshots" / ev["snapshot"]).unlink(missing_ok=True)
            for img in ev.get("_unknown_faces", []):
                (data / "unknown_faces" / img).unlink(missing_ok=True)
                (data / "unknown_faces" / img.replace(".jpg", ".npy")).unlink(missing_ok=True)
        # remove empty day folders
        for day in (data / "clips").glob("*/*"):
            if day.is_dir() and not any(day.iterdir()):
                day.rmdir()
        if removed:
            log.info("Retention: removed %d old events", len(removed))
        return len(removed)

    def _retention_loop(self):
        while not self._stop.wait(5):
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                log.exception("Retention cleanup failed")
            self._stop.wait(3600)
