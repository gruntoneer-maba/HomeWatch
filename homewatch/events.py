"""SQLite event store with search."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


VEHICLES = {"car", "truck", "bus", "motorcycle", "bicycle", "train", "boat", "airplane"}
ANIMALS = {"dog", "cat", "bird", "horse", "sheep", "cow", "bear", "elephant", "zebra", "giraffe"}


def category(labels) -> str:
    """One colour per event on charts and the timeline: person > vehicle > animal > other."""
    labels = set(labels or [])
    if "person" in labels:
        return "person"
    if labels & VEHICLES:
        return "vehicle"
    if labels & ANIMALS:
        return "animal"
    return "other"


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
            cols = {r[1] for r in c.execute("PRAGMA table_info(events)")}
            if "starred" not in cols:  # added in 0.3: starred events are kept forever
                c.execute("ALTER TABLE events ADD COLUMN starred INTEGER DEFAULT 0")
            c.execute("CREATE INDEX IF NOT EXISTS ix_events_camera_started ON events(camera, started)")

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
        values = {
            "labels": json.dumps(sorted(set(labels))) if labels is not None else None,
            "people": json.dumps(sorted(set(people))) if people is not None else None,
            "unknown_faces": unknown_faces,
            "max_confidence": max_confidence,
            "clip": clip,
            "snapshot": snapshot,
            "ended": ended,
        }
        if not any(value is not None for value in values.values()):
            return
        with self._lock, self._conn() as c:
            c.execute(
                """UPDATE events SET
                    labels = CASE WHEN ? THEN ? ELSE labels END,
                    people = CASE WHEN ? THEN ? ELSE people END,
                    unknown_faces = CASE WHEN ? THEN ? ELSE unknown_faces END,
                    max_confidence = CASE WHEN ? THEN ? ELSE max_confidence END,
                    clip = CASE WHEN ? THEN ? ELSE clip END,
                    snapshot = CASE WHEN ? THEN ? ELSE snapshot END,
                    ended = CASE WHEN ? THEN ? ELSE ended END
                   WHERE id = ?""",
                (
                    values["labels"] is not None, values["labels"],
                    values["people"] is not None, values["people"],
                    values["unknown_faces"] is not None, values["unknown_faces"],
                    values["max_confidence"] is not None, values["max_confidence"],
                    values["clip"] is not None, values["clip"],
                    values["snapshot"] is not None, values["snapshot"],
                    values["ended"] is not None, values["ended"],
                    event_id,
                ),
            )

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

    def face_gallery(self, limit: int = 120, offset: int = 0) -> list[dict]:
        """Unknown faces, newest first, with the camera and time of the event they came from."""
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT u.id, u.event_id, u.image, u.created, e.camera, e.started FROM unknown_faces u "
                "LEFT JOIN events e ON e.id = u.event_id ORDER BY u.id DESC LIMIT ? OFFSET ?", (limit, offset))]

    def name_event_face(self, event_id: int, name: str):
        """A face from this event got a name: list the person on the event, one fewer unknown."""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT people, unknown_faces FROM events WHERE id=?", (event_id,)).fetchone()
            if not row:
                return
            people = sorted(set(json.loads(row["people"] or "[]")) | {name})
            c.execute("UPDATE events SET people=?, unknown_faces=? WHERE id=?",
                      (json.dumps(people), max(0, (row["unknown_faces"] or 0) - 1), event_id))

    def count_unknown_faces(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM unknown_faces").fetchone()[0]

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

    def _filters(self, camera=None, label=None, person=None, unknown_only=False, since=None, until=None,
                 starred_only=False, before_id=None):
        q, args = [], []
        if before_id:
            q.append("AND id < ?"); args.append(before_id)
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
        if starred_only:
            q.append("AND starred = 1")
        return q, args

    def search(self, camera: str | None = None, label: str | None = None, person: str | None = None,
               unknown_only: bool = False, since: float | None = None, until: float | None = None,
               limit: int = 50, offset: int = 0, starred_only: bool = False,
               oldest_first: bool = False, before_id: int | None = None) -> list[dict]:
        f, args = self._filters(camera, label, person, unknown_only, since, until, starred_only, before_id)
        order = ("ORDER BY started ASC, id ASC LIMIT ? OFFSET ?" if oldest_first
                 else "ORDER BY started DESC, id DESC LIMIT ? OFFSET ?")
        q = " ".join(["SELECT * FROM events WHERE 1=1", *f, order])
        with self._conn() as c:
            return [self._row(r) for r in c.execute(q, [*args, limit, offset])]

    def count(self, **filters) -> int:
        f, args = self._filters(**filters)
        with self._conn() as c:
            return c.execute(" ".join(["SELECT COUNT(*) FROM events WHERE 1=1", *f]), args).fetchone()[0]

    # ------------------------------------------------------------------ dashboard / timeline
    def stats(self, since: float, until: float, buckets: int = 24) -> dict:
        """Counts for the dashboard: totals, per-bucket histogram, top objects/people/cameras."""
        rows = self.search(since=since, until=until, limit=100_000)
        width = (until - since) / buckets
        hist = [{"person": 0, "vehicle": 0, "animal": 0, "other": 0} for _ in range(buckets)]
        labels: dict[str, int] = {}
        people: dict[str, int] = {}
        cams: dict[str, int] = {}
        unknown = 0
        for r in rows:
            i = min(buckets - 1, max(0, int((r["started"] - since) // width)))
            hist[i][category(r["labels"])] += 1
            for lab in r["labels"]:
                labels[lab] = labels.get(lab, 0) + 1
            for p in r["people"]:
                people[p] = people.get(p, 0) + 1
            cams[r["camera"]] = cams.get(r["camera"], 0) + 1
            unknown += 1 if r["unknown_faces"] else 0
        top = lambda d: sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))  # noqa: E731
        return {"total": len(rows), "unknown_events": unknown, "histogram": hist,
                "labels": top(labels), "people": top(people), "cameras": top(cams)}

    def timeline(self, since: float, until: float, cameras: list[str] | None = None) -> list[dict]:
        """Light rows for the timeline (no paging): events overlapping [since, until)."""
        q = ["SELECT id, camera, started, ended, labels, people, unknown_faces, starred, clip, snapshot "
             "FROM events WHERE started < ? AND COALESCE(ended, started + 60) >= ?"]
        args: list = [until, since]
        if cameras:
            q.append("AND camera IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(list(cameras)))
        q.append("ORDER BY started LIMIT 20000")
        with self._conn() as c:
            return [self._row(r) for r in c.execute(" ".join(q), args)]

    def neighbours(self, event_id: int) -> tuple[int | None, int | None]:
        """(older, newer) event ids, for previous/next buttons."""
        ev = self.get(event_id)
        if not ev:
            return None, None
        with self._conn() as c:
            older = c.execute("SELECT id FROM events WHERE (started < ?) OR (started = ? AND id < ?) "
                              "ORDER BY started DESC, id DESC LIMIT 1",
                              (ev["started"], ev["started"], event_id)).fetchone()
            newer = c.execute("SELECT id FROM events WHERE (started > ?) OR (started = ? AND id > ?) "
                              "ORDER BY started ASC, id ASC LIMIT 1",
                              (ev["started"], ev["started"], event_id)).fetchone()
        return (older[0] if older else None), (newer[0] if newer else None)

    def set_starred(self, event_id: int, starred: bool):
        with self._lock, self._conn() as c:
            c.execute("UPDATE events SET starred=? WHERE id=?", (1 if starred else 0, event_id))

    def delete(self, event_id: int) -> dict | None:
        """Remove one event; returns its row (with _unknown_faces) so the caller can delete files."""
        ev = self.get(event_id)
        if not ev:
            return None
        with self._lock, self._conn() as c:
            ev["_unknown_faces"] = [r[0] for r in c.execute(
                "SELECT image FROM unknown_faces WHERE event_id=?", (event_id,))]
            c.execute("DELETE FROM unknown_faces WHERE event_id=?", (event_id,))
            c.execute("DELETE FROM events WHERE id=?", (event_id,))
        return ev

    def latest_id(self) -> int:
        with self._conn() as c:
            return c.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

    def since_id(self, last_id: int, limit: int = 20) -> list[dict]:
        with self._conn() as c:
            return [self._row(r) for r in c.execute(
                "SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?", (last_id, limit))]

    def distinct(self, column: str) -> list[str]:
        if column == "labels":
            query = "SELECT DISTINCT j.value FROM events, json_each(events.labels) j ORDER BY j.value"
        elif column == "people":
            query = "SELECT DISTINCT j.value FROM events, json_each(events.people) j ORDER BY j.value"
        else:
            raise ValueError(column)
        with self._conn() as c:
            rows = c.execute(query).fetchall()
        return [r[0] for r in rows]

    def delete_older_than(self, cutoff: float) -> list[dict]:
        """Remove old events; returns removed rows so caller can delete files."""
        with self._lock, self._conn() as c:
            # starred events are kept forever
            rows = [self._row(r) for r in c.execute(
                "SELECT * FROM events WHERE started < ? AND COALESCE(starred, 0) = 0", (cutoff,))]
            faces = [dict(r) for r in c.execute(
                "SELECT * FROM unknown_faces WHERE event_id IN "
                "(SELECT id FROM events WHERE started < ? AND COALESCE(starred, 0) = 0)", (cutoff,))]
            c.execute("DELETE FROM unknown_faces WHERE event_id IN "
                      "(SELECT id FROM events WHERE started < ? AND COALESCE(starred, 0) = 0)", (cutoff,))
            c.execute("DELETE FROM events WHERE started < ? AND COALESCE(starred, 0) = 0", (cutoff,))
        for r in rows:
            r["_unknown_faces"] = [x["image"] for x in faces if x["event_id"] == r["id"]]
        return rows
