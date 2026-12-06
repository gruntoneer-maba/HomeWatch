"""Wires everything together: models, stores, camera workers, retention cleanup."""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

from .camera import CameraWorker, RtspSource
from .config import CameraConfig, Config, save_config
from .events import EventStore
from .faces import FaceDB, OpenCVFaceEngine
from .notify import Notifier
from .gpus import choose, describe, list_adapters
from .recorder import ENCODERS, EncoderChoice

log = logging.getLogger(__name__)


class HomeWatch:
    def __init__(self, cfg: Config, detector=None, face_engine=None, source_factory=RtspSource):
        self.cfg = cfg
        data = cfg.data_path
        data.mkdir(parents=True, exist_ok=True)
        # which graphics card unpacks video and which runs detection (two cards: one job each)
        self.gpus = list_adapters()
        self.decode_gpu, self.detect_gpu = choose(self.gpus, cfg.detection.decode_gpu, cfg.detection.detect_gpu)
        if self.gpus:
            log.info("Graphics cards: %s. Video: %s. Detection: %s", "; ".join(g["name"] for g in self.gpus),
                     describe(self.decode_gpu), describe(self.detect_gpu))
        if detector is None or face_engine is None:
            from .detector import make_detector
            from .models import ensure_models

            paths = ensure_models(cfg.detection)
            device = "cuda" if cfg.detection.use_cuda else cfg.detection.device
            detector = detector or make_detector(str(paths["object"]), device,
                                                 self.detect_gpu["index"] if self.detect_gpu else None)
            face_engine = face_engine or OpenCVFaceEngine(str(paths["face_detect"]),
                                                          str(paths["face_recognize"]))
        self.detector = detector
        self.face_engine = face_engine
        self.started_at = time.time()
        self.restart = None   # set by the launcher: a callable that restarts the program
        self.shutdown = None  # set by the Windows launcher: a callable that closes HomeWatch (not Windows)
        self.recovered = None  # set by the launcher after a crash: {"at", "why", "recent"}
        self.pending_paths: dict = {}   # folders chosen on the Settings page, used from the next start
        self.pending_moves: list = []
        self.restart_needed: set[str] = set()
        self._storage_cache: tuple[float, dict] | None = None
        cfg.clips_path.mkdir(parents=True, exist_ok=True)
        self.store = EventStore(data / "homewatch.db")
        self.facedb = FaceDB(data / "faces.db", data / "known_faces", cfg.detection.face_match_threshold)
        self.notifier = Notifier(cfg.mqtt, cfg.webhook, cfg.cameras, cfg.email)
        if source_factory is RtspSource:
            # read the setting each time so a change applies when a camera restarts
            card = self.decode_gpu["index"] if self.decode_gpu else -1
            source_factory = lambda url: RtspSource(url, hw=self.cfg.detection.hw_decode, hw_device=card)  # noqa: E731
        self.source_factory = source_factory
        self.encoder = EncoderChoice(cfg.events.video_encoder)
        self._cam_lock = threading.Lock()
        self.workers: dict[str, CameraWorker] = {}
        for cam in cfg.cameras:
            if cam.enabled:
                self.workers[cam.slug] = self._worker(cam)
        self._stop = threading.Event()

    # ------------------------------------------------------------------ cameras (live changes)
    def _worker(self, cam: CameraConfig) -> CameraWorker:
        w = CameraWorker(cam, self.cfg, self.detector, self.face_engine, self.facedb,
                         self.store, self.notifier, self.source_factory)
        w.encoder = self.encoder
        return w

    def set_video_encoder(self, preference: str):
        """Change the clip encoder; clips already recording keep theirs."""
        self.encoder.preference = preference if preference in ENCODERS or preference == "auto" else "auto"
        self.encoder.failed.clear()

    def gpu_status(self) -> dict:
        cams = []
        for slug, w in list(self.workers.items()):
            src = w.source
            cams.append({"slug": slug, "name": w.cam.name,
                         "decode": "gpu" if getattr(src, "hw", False) else "cpu",
                         "online": w.status == "online"})
        return {"decode_enabled": self.cfg.detection.hw_decode, "cameras": cams,
                "encoder": self.encoder.status(),
                "detector": getattr(self.detector, "device", "cpu")}

    def _announce(self, cam: CameraConfig):
        mqtt = getattr(self.notifier, "mqtt", None)
        if mqtt is not None:
            try:
                mqtt._discovery(cam)  # Home Assistant entities for the new camera
            except Exception:  # noqa: BLE001 - HA entities also appear on the next reconnect
                log.warning("Couldn't announce %s to Home Assistant yet", cam.name)

    def _stop_worker(self, slug: str):
        w = self.workers.pop(slug, None)
        if w:
            w.stop()
            if w.is_alive():
                w.join(timeout=10)

    def add_camera(self, cam: CameraConfig) -> None:
        """Start a newly added camera without restarting HomeWatch."""
        with self._cam_lock:
            if any(c.slug == cam.slug for c in self.cfg.cameras):
                raise ValueError(f"There's already a camera called {cam.name!r}")
            self.cfg.cameras.append(cam)
            if cam.enabled:
                w = self._worker(cam)
                self.workers[cam.slug] = w
                w.start()
        self._announce(cam)

    def update_camera(self, old_slug: str, cam: CameraConfig) -> None:
        """Replace a camera's settings and restart just that camera."""
        with self._cam_lock:
            idx = next((i for i, c in enumerate(self.cfg.cameras) if c.slug == old_slug), None)
            if idx is None:
                raise KeyError(old_slug)
            if any(c.slug == cam.slug for i, c in enumerate(self.cfg.cameras) if i != idx):
                raise ValueError(f"There's already a camera called {cam.name!r}")
            self._stop_worker(old_slug)
            self.cfg.cameras[idx] = cam
            if cam.enabled:
                w = self._worker(cam)
                self.workers[cam.slug] = w
                w.start()
        self._announce(cam)

    def remove_camera(self, slug: str) -> CameraConfig | None:
        with self._cam_lock:
            self._stop_worker(slug)
            cam = next((c for c in self.cfg.cameras if c.slug == slug), None)
            self.cfg.cameras[:] = [c for c in self.cfg.cameras if c.slug != slug]
        return cam

    def move_camera(self, slug: str, step: int) -> None:
        cams = self.cfg.cameras
        i = next((i for i, c in enumerate(cams) if c.slug == slug), None)
        if i is not None and 0 <= i + step < len(cams):
            cams[i], cams[i + step] = cams[i + step], cams[i]

    def save(self) -> bool:
        """Write the current settings to the config file. False when there's no file to write."""
        if not self.cfg.source:
            return False
        out = self.cfg
        if self.pending_paths:
            from dataclasses import replace
            out = replace(self.cfg, **self.pending_paths)
        save_config(out, self.cfg.source)
        return True

    def reconfigure_notifications(self) -> None:
        self.notifier.reconfigure(self.cfg.mqtt, self.cfg.webhook, self.cfg.cameras, self.cfg.email)

    # ------------------------------------------------------------------ events & storage
    def delete_event(self, event_id: int) -> bool:
        ev = self.store.delete(event_id)
        if not ev:
            return False
        self._remove_event_files(ev)
        self._storage_cache = None
        return True

    def _remove_event_files(self, ev: dict):
        data = self.cfg.data_path
        if ev.get("clip"):
            self.cfg.clip_file(ev["clip"]).unlink(missing_ok=True)
        if ev.get("snapshot"):
            (data / "snapshots" / ev["snapshot"]).unlink(missing_ok=True)
        for img in ev.get("_unknown_faces", []):
            (data / "unknown_faces" / img).unlink(missing_ok=True)
            (data / "unknown_faces" / img.replace(".jpg", ".npy")).unlink(missing_ok=True)

    def storage(self, max_age: float = 60) -> dict:
        """Disk use for the dashboard and settings (cached: walking big folders is slow)."""
        now = time.time()
        if self._storage_cache and now - self._storage_cache[0] < max_age:
            return self._storage_cache[1]
        clips = self.cfg.clips_path
        used = _folder_size(clips)
        data_used = _folder_size(self.cfg.data_path) - (used if _inside(clips, self.cfg.data_path) else 0)
        try:
            disk = shutil.disk_usage(clips if clips.exists() else self.cfg.data_path)
            free, total = disk.free, disk.total
        except OSError:
            free = total = 0
        info = {"clips_bytes": used, "data_bytes": max(0, data_used), "free_bytes": free, "total_bytes": total,
                "limit_bytes": int(self.cfg.events.max_storage_gb * 1024 ** 3)}
        self._storage_cache = (now, info)
        return info

    def start(self):
        self.encoder.probe_in_background()
        for w in self.workers.values():
            w.start()
        threading.Thread(target=self._retention_loop, daemon=True, name="retention").start()

    def stop(self):
        self._stop.set()
        for w in self.workers.values():
            w.stop()
        for w in self.workers.values():
            w.join(timeout=40)     # a camera finishes its recording before it stops
        self.notifier.close()

    def cleanup(self) -> int:
        cutoff = time.time() - self.cfg.events.retention_days * 86400
        data = self.cfg.data_path
        removed = self.store.delete_older_than(cutoff)
        for ev in removed:
            self._remove_event_files(ev)
        removed += self._enforce_storage_limit()
        # remove empty day folders
        for day in self.cfg.clips_path.glob("*/*"):
            if day.is_dir() and not any(day.iterdir()):
                day.rmdir()
        if removed:
            log.info("Retention: removed %d old events", len(removed))
        return len(removed)

    def _enforce_storage_limit(self) -> list[dict]:
        """With a storage limit set, delete the oldest (unstarred) events until clips fit under it."""
        limit = self.cfg.events.max_storage_gb * 1024 ** 3
        if limit <= 0:
            return []
        used = _folder_size(self.cfg.clips_path)
        removed: list[dict] = []
        while used > limit:
            batch = self.store.search(limit=50, oldest_first=True)
            batch = [e for e in batch if not e.get("starred") and e.get("ended")]
            if not batch:
                break
            for ev in batch:
                path = self.cfg.clip_file(ev["clip"]) if ev.get("clip") else None
                size = path.stat().st_size if path and path.exists() else 0
                gone = self.store.delete(ev["id"])
                if gone:
                    self._remove_event_files(gone)
                    removed.append(gone)
                used -= size
                if used <= limit:
                    break
        if removed:
            log.info("Storage limit: removed %d oldest events", len(removed))
            self._storage_cache = None
        return removed

    def _retention_loop(self):
        while not self._stop.wait(5):
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                log.exception("Retention cleanup failed")
            self._stop.wait(900 if self.cfg.events.max_storage_gb else 3600)


def _folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False
