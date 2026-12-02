"""Face detection (YuNet) + recognition (SFace) and the known-faces database."""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np


@dataclass
class Face:
    box: tuple[int, int, int, int]       # x1, y1, x2, y2
    score: float
    embedding: np.ndarray                # L2-normalised
    crop: np.ndarray                     # aligned 112x112 BGR crop
    name: str | None = None              # None => unknown
    similarity: float = 0.0


class FaceEngine(Protocol):
    def find_faces(self, frame: np.ndarray, min_size: int = 40) -> list[Face]: ...


def _normalise(v: np.ndarray) -> np.ndarray:
    v = v.astype(np.float32).flatten()
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


class OpenCVFaceEngine:
    """YuNet detector + SFace embedder, both bundled with OpenCV's model zoo."""

    MAX_WIDTH = 1280

    def __init__(self, detect_model: str, recognize_model: str, score_threshold: float = 0.8):
        self.detector = cv2.FaceDetectorYN.create(detect_model, "", (320, 320), score_threshold, 0.3, 5000)
        self.recognizer = cv2.FaceRecognizerSF.create(recognize_model, "")
        self._lock = threading.Lock()  # OpenCV DNN objects are not thread-safe

    def find_faces(self, frame: np.ndarray, min_size: int = 40) -> list[Face]:
        h, w = frame.shape[:2]
        s = min(1.0, self.MAX_WIDTH / w)
        img = cv2.resize(frame, (int(w * s), int(h * s))) if s < 1 else frame
        with self._lock:
            self.detector.setInputSize((img.shape[1], img.shape[0]))
            _, raw = self.detector.detect(img)
            faces = []
            if raw is None:
                return faces
            for row in raw:
                x, y, fw, fh = row[:4] / s
                if min(fw, fh) < min_size:
                    continue
                aligned = self.recognizer.alignCrop(img, row)
                emb = _normalise(self.recognizer.feature(aligned))
                faces.append(Face((int(max(x, 0)), int(max(y, 0)), int(x + fw), int(y + fh)),
                                  float(row[14]), emb, aligned))
        return faces


class FaceDB:
    """Known people stored in SQLite: several embeddings per person."""

    def __init__(self, db_path: Path, images_dir: Path, threshold: float = 0.40):
        self.db_path = db_path
        self.images_dir = images_dir
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.threshold = threshold
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS faces (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                embedding BLOB NOT NULL, image TEXT, created REAL DEFAULT (strftime('%s','now')))""")
        self._reload()

    def _conn(self):
        return sqlite3.connect(self.db_path, timeout=10)

    def _reload(self):
        with self._conn() as c:
            rows = c.execute("SELECT name, embedding FROM faces").fetchall()
        self._names = [r[0] for r in rows]
        self._matrix = (np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
                        if rows else np.zeros((0, 128), np.float32))

    def add(self, name: str, face: Face) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Name is required")
        with self._lock, self._conn() as c:
            cur = c.execute("INSERT INTO faces (name, embedding) VALUES (?, ?)",
                            (name, face.embedding.astype(np.float32).tobytes()))
            fid = cur.lastrowid
            img = f"{fid}.jpg"
            cv2.imwrite(str(self.images_dir / img), face.crop)
            c.execute("UPDATE faces SET image=? WHERE id=?", (img, fid))
        self._reload()
        return fid

    def delete_sample(self, face_id: int):
        with self._lock, self._conn() as c:
            row = c.execute("SELECT image FROM faces WHERE id=?", (face_id,)).fetchone()
            c.execute("DELETE FROM faces WHERE id=?", (face_id,))
        if row and row[0]:
            (self.images_dir / row[0]).unlink(missing_ok=True)
        self._reload()

    def delete_person(self, name: str):
        with self._conn() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM faces WHERE name=?", (name,))]
        for i in ids:
            self.delete_sample(i)

    def people(self) -> dict[str, list[dict]]:
        with self._conn() as c:
            rows = c.execute("SELECT id, name, image FROM faces ORDER BY name, id").fetchall()
        out: dict[str, list[dict]] = {}
        for fid, name, image in rows:
            out.setdefault(name, []).append({"id": fid, "image": image})
        return out

    def identify(self, face: Face) -> Face:
        """Fill in face.name / face.similarity using the best-matching sample."""
        if len(self._names) == 0:
            return face
        sims = self._matrix @ face.embedding
        best = int(np.argmax(sims))
        face.similarity = float(sims[best])
        face.name = self._names[best] if sims[best] >= self.threshold else None
        return face
