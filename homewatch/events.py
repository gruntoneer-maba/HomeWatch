"""SQLite event store with search."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


class EventStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                camera TEXT NOT NULL,
                started REAL NOT NULL,
                ended REAL,
                labels TEXT DEFAULT '[]',      -- object labels seen
                people TEXT DEFAULT '[]',      -- recognised names
                unknown_faces INTEGER DEFAULT 0,
                max_confidence REAL DEFAULT 0,
                clip TEXT, snapshot TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_events_started ON events(started);
            CREATE TABLE IF NOT EXISTS unknown_faces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL, image TEXT NOT NULL, created REAL NOT NULL
            );
            """)

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def start(self, camera: str, started: float | None = None) -> int:
        with self._lock, self._conn() as c:
            return c.execute("INSERT INTO events (camera, started) VALUES (?, ?)",
                             (camera, started or time.time())).lastrowid

    def update(self, event_id: int, *, labels=None, people=None, unknown_faces=None,
               max_confidence=None, clip=None, snapshot=None, ended=None):
        fields, vals = [], []
        for col, v in (("labels", labels), ("people", people)):
            if v is not None:
                fields.append(f"{col}=?")
                vals.append(json.dumps(sorted(set(v))))
        for col, v in (("unknown_faces", unknown_faces), ("max_confidence", max_confidence),
                       ("clip", clip), ("snapshot", snapshot), ("ended", ended)):
            if v is not None:
                fields.append(f"{col}=?")
                vals.append(v)
        if not fields:
            return
        with self._lock, self._conn() as c:
            c.execute(f"UPDATE events SET {', '.join(fields)} WHERE id=?", (*vals, event_id))

    def add_unknown_face(self, event_id: int, image: str) -> int:
        with self._lock, self._conn() as c:
            return c.execute("INSERT INTO unknown_faces (event_id, image, created) VALUES (?, ?, ?)",
                             (event_id, image, time.time())).lastrowid

    def unknown_faces(self, event_id: int | None = None, limit: int = 60) -> list[dict]:
        q, args = "SELECT * FROM unknown_faces", []
        if event_id is not None:
            q += " WHERE event_id=?"
            args.append(event_id)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._conn() as c:
            return [dict(r) for r in c.execute(q, args)]

    def get_unknown_face(self, face_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM unknown_faces WHERE id=?", (face_id,)).fetchone()
        return dict(r) if r else None

    def delete_unknown_face(self, face_id: int):
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM unknown_faces WHERE id=?", (face_id,))

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["labels"] = json.loads(d["labels"] or "[]")
        d["people"] = json.loads(d["people"] or "[]")
        return d

    def get(self, event_id: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return self._row(r) if r else None

    def search(self, camera: str | None = None, label: str | None = None, person: str | None = None,
               unknown_only: bool = False, since: float | None = None, until: float | None = None,
               limit: int = 50, offset: int = 0) -> list[dict]:
        q, args = ["SELECT * FROM events WHERE 1=1"], []
        if camera:
            q.append("AND camera=?"); args.append(camera)
        if label:
            q.append("AND EXISTS (SELECT 1 FROM json_each(labels) WHERE value=?)"); args.append(label)
        if person:
            q.append("AND EXISTS (SELECT 1 FROM json_each(people) WHERE value=?)"); args.append(person)
        if unknown_only:
            q.append("AND unknown_faces > 0")
        if since:
            q.append("AND started >= ?"); args.append(since)
        if until:
            q.append("AND started < ?"); args.append(until)
        q.append("ORDER BY started DESC, id DESC LIMIT ? OFFSET ?"); args += [limit, offset]
        with self._conn() as c:
            return [self._row(r) for r in c.execute(" ".join(q), args)]

    def distinct(self, column: str) -> list[str]:
        if column not in ("labels", "people"):
            raise ValueError(column)
        with self._conn() as c:
            rows = c.execute(f"SELECT DISTINCT j.value FROM events, json_each(events.{column}) j "
                             "ORDER BY j.value").fetchall()
        return [r[0] for r in rows]

    def delete_older_than(self, cutoff: float) -> list[dict]:
        """Remove old events; returns removed rows so caller can delete files."""
        with self._lock, self._conn() as c:
            rows = [self._row(r) for r in c.execute("SELECT * FROM events WHERE started < ?", (cutoff,))]
            faces = [dict(r) for r in c.execute(
                "SELECT * FROM unknown_faces WHERE event_id IN (SELECT id FROM events WHERE started < ?)",
                (cutoff,))]
            c.execute("DELETE FROM unknown_faces WHERE event_id IN (SELECT id FROM events WHERE started < ?)",
                      (cutoff,))
            c.execute("DELETE FROM events WHERE started < ?", (cutoff,))
        for r in rows:
            r["_unknown_faces"] = [x["image"] for x in faces if x["event_id"] == r["id"]]
        return rows
