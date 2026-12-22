"""SQLite store for the lasting object memory.

One row per remembered object (per place), its appearance fingerprints, its
sightings (which walk, when, which side, how far, near which anchors) and
how often it was seen with each other object. Kept in DATA_DIR beside the
session manifests; deleting a walk deletes its share.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    place TEXT NOT NULL,
    cls TEXT NOT NULL,
    label TEXT NOT NULL,
    name TEXT,
    model TEXT NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    usual_anchor TEXT
);
CREATE INDEX IF NOT EXISTS objects_place ON objects(place);
CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    object_id INTEGER NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    vec BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS embeddings_object ON embeddings(object_id, model);
CREATE TABLE IF NOT EXISTS sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    object_id INTEGER NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    ts REAL NOT NULL,
    side TEXT NOT NULL,
    distance TEXT NOT NULL,
    anchors TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sightings_object ON sightings(object_id, ts);
CREATE INDEX IF NOT EXISTS sightings_session ON sightings(session_id);
CREATE TABLE IF NOT EXISTS neighbours (
    object_id INTEGER NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    other_id INTEGER NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
    count INTEGER NOT NULL,
    PRIMARY KEY (object_id, other_id)
);
CREATE TABLE IF NOT EXISTS personal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS personal_embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    personal_id INTEGER NOT NULL REFERENCES personal(id) ON DELETE CASCADE,
    vec BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS personal_sightings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    personal_id INTEGER NOT NULL REFERENCES personal(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    place TEXT NOT NULL,
    ts REAL NOT NULL,
    side TEXT NOT NULL,
    distance TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS personal_sightings_item ON personal_sightings(personal_id, ts);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task TEXT NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    matches TEXT NOT NULL,
    due REAL,
    daily INTEGER NOT NULL,
    created REAL NOT NULL
);
"""


_SELECT_OBJECTS = (
    "SELECT id, place, cls, label, name, model, first_seen, last_seen, usual_anchor FROM objects"
)


@dataclass(frozen=True)
class StoredObject:
    id: int
    place: str
    cls: str
    label: str
    name: Optional[str]
    model: str
    first_seen: float
    last_seen: float
    usual_anchor: Optional[str]


@dataclass(frozen=True)
class PersonalSighting:
    name: str
    session_id: str
    place: str
    ts: float
    side: str
    distance: str


@dataclass(frozen=True)
class Sighting:
    object_id: int
    session_id: str
    ts: float
    side: str
    distance: str
    anchors: list[str]


class MemoryStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # A model may still be working on a walk while it is deleted.
        self._deleted_sessions: set[str] = set()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        # Forgotten means overwritten, not only unlinked.
        self._db.execute("PRAGMA secure_delete=ON")
        self._db.executescript(_SCHEMA)
        self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self._db.commit()

    def _write(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _read(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def add_object(self, place: str, cls: str, label: str, model: str, ts: float) -> int:
        cur = self._write(
            "INSERT INTO objects (place, cls, label, model, first_seen, last_seen) VALUES (?,?,?,?,?,?)",
            (place, cls, label, model, ts, ts),
        )
        return int(cur.lastrowid)

    def objects(self, place: str) -> list[StoredObject]:
        rows = self._read(_SELECT_OBJECTS + " WHERE place=? ORDER BY id", (place,))
        return [StoredObject(*r) for r in rows]

    def get(self, object_id: int) -> Optional[StoredObject]:
        rows = self._read(_SELECT_OBJECTS + " WHERE id=?", (object_id,))
        return StoredObject(*rows[0]) if rows else None

    def find(self, text: str) -> list[StoredObject]:
        """Objects whose given name, label or kind is ``text`` (any case), newest first."""
        t = text.strip().lower()
        rows = self._read(
            _SELECT_OBJECTS + " WHERE lower(name)=? OR lower(label)=? OR lower(cls)=?"
            " ORDER BY last_seen DESC, id DESC",
            (t, t, t),
        )
        return [StoredObject(*r) for r in rows]

    def places(self) -> list[str]:
        return [r[0] for r in self._read("SELECT DISTINCT place FROM objects ORDER BY place")]

    def add_embeddings(self, object_id: int, model: str, vecs: list[np.ndarray], keep: int = 16) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT INTO embeddings (object_id, model, vec) VALUES (?,?,?)",
                [(object_id, model, np.asarray(v, dtype=np.float32).tobytes()) for v in vecs],
            )
            self._db.execute(
                "DELETE FROM embeddings WHERE object_id=? AND model=? AND id NOT IN ("
                " SELECT id FROM embeddings WHERE object_id=? AND model=? ORDER BY id DESC LIMIT ?)",
                (object_id, model, object_id, model, keep),
            )
            self._db.commit()

    def embeddings(self, object_id: int, model: str) -> list[np.ndarray]:
        rows = self._read(
            "SELECT vec FROM embeddings WHERE object_id=? AND model=? ORDER BY id", (object_id, model)
        )
        return [np.frombuffer(r[0], dtype=np.float32).copy() for r in rows]

    def add_sighting(self, object_id: int, session_id: str, ts: float, side: str,
                     distance: str, anchors: list[str]) -> None:
        with self._lock:
            if session_id in self._deleted_sessions:
                return
            self._db.execute(
                "INSERT INTO sightings (object_id, session_id, ts, side, distance, anchors)"
                " VALUES (?,?,?,?,?,?)",
                (object_id, session_id, ts, side, distance, json.dumps(list(anchors))),
            )
            self._db.execute(
                "UPDATE objects SET last_seen=MAX(last_seen, ?) WHERE id=?", (ts, object_id)
            )
            self._db.commit()

    def sightings(self, object_id: int, limit: int = 50) -> list[Sighting]:
        rows = self._read(
            "SELECT object_id, session_id, ts, side, distance, anchors FROM sightings"
            " WHERE object_id=? ORDER BY ts DESC, id DESC LIMIT ?",
            (object_id, limit),
        )
        return [Sighting(r[0], r[1], r[2], r[3], r[4], json.loads(r[5])) for r in rows]

    def bump_neighbours(self, object_id: int, other_ids: Iterable[int]) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT INTO neighbours (object_id, other_id, count) VALUES (?,?,1)"
                " ON CONFLICT(object_id, other_id) DO UPDATE SET count=count+1",
                [(object_id, o) for o in other_ids if o != object_id],
            )
            self._db.commit()

    def neighbours(self, object_id: int) -> Counter:
        rows = self._read("SELECT other_id, count FROM neighbours WHERE object_id=?", (object_id,))
        return Counter({r[0]: r[1] for r in rows})

    def set_usual_anchor(self, object_id: int, anchor: Optional[str]) -> None:
        self._write("UPDATE objects SET usual_anchor=? WHERE id=?", (anchor, object_id))

    def rename(self, object_id: int, name: Optional[str]) -> None:
        self._write("UPDATE objects SET name=? WHERE id=?", (name, object_id))

    def delete_object(self, object_id: int) -> None:
        self._write("DELETE FROM objects WHERE id=?", (object_id,))

    def personal_id(self, name: str, *, create: bool = False, ts: float = 0.0) -> Optional[int]:
        with self._lock:
            row = self._db.execute("SELECT id FROM personal WHERE name=?", (name,)).fetchone()
            if row is not None or not create:
                return row[0] if row else None
            cur = self._db.execute("INSERT INTO personal (name, created) VALUES (?,?)", (name, ts))
            self._db.commit()
            return int(cur.lastrowid)

    def personal_names(self) -> list[str]:
        return [r[0] for r in self._read("SELECT name FROM personal ORDER BY name")]

    def add_personal_embeddings(self, personal_id: int, vecs: list[np.ndarray], keep: int = 20) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT INTO personal_embeddings (personal_id, vec) VALUES (?,?)",
                [(personal_id, np.asarray(v, dtype=np.float32).tobytes()) for v in vecs],
            )
            self._db.execute(
                "DELETE FROM personal_embeddings WHERE personal_id=? AND id NOT IN ("
                " SELECT id FROM personal_embeddings WHERE personal_id=? ORDER BY id DESC LIMIT ?)",
                (personal_id, personal_id, keep),
            )
            self._db.commit()

    def personal_embeddings(self, personal_id: int) -> list[np.ndarray]:
        rows = self._read("SELECT vec FROM personal_embeddings WHERE personal_id=? ORDER BY id", (personal_id,))
        return [np.frombuffer(r[0], dtype=np.float32).copy() for r in rows]

    def add_personal_sighting(self, personal_id: int, session_id: str, place: str, ts: float,
                              side: str, distance: str) -> None:
        with self._lock:
            if session_id in self._deleted_sessions:
                return
            self._db.execute(
                "INSERT INTO personal_sightings (personal_id, session_id, place, ts, side, distance)"
                " VALUES (?,?,?,?,?,?)",
                (personal_id, session_id, place, ts, side, distance),
            )
            self._db.commit()

    def personal_sightings_between(self, start: float, end: float) -> list[PersonalSighting]:
        rows = self._read(
            "SELECT p.name, s.session_id, s.place, s.ts, s.side, s.distance"
            " FROM personal_sightings s JOIN personal p ON p.id = s.personal_id"
            " WHERE s.ts>=? AND s.ts<? ORDER BY s.ts",
            (start, end),
        )
        return [PersonalSighting(*r) for r in rows]

    def last_personal_sighting(self, name: str) -> Optional[PersonalSighting]:
        rows = self._read(
            "SELECT p.name, s.session_id, s.place, s.ts, s.side, s.distance"
            " FROM personal_sightings s JOIN personal p ON p.id = s.personal_id"
            " WHERE p.name=? ORDER BY s.ts DESC, s.id DESC LIMIT 1",
            (name,),
        )
        return PersonalSighting(*rows[0]) if rows else None

    def delete_personal(self, name: str) -> bool:
        return self._write("DELETE FROM personal WHERE name=?", (name,)).rowcount > 0

    def add_reminder(self, task: str, kind: str, value: str, matches: str, due: Optional[float],
                     daily: bool, ts: float) -> None:
        self._write(
            "INSERT INTO reminders (task, kind, value, matches, due, daily, created) VALUES (?,?,?,?,?,?,?)",
            (task, kind, value, matches, due, int(daily), ts),
        )

    def reminders(self) -> list[tuple]:
        return self._read("SELECT id, task, kind, value, matches, due, daily FROM reminders ORDER BY id")

    def move_reminder(self, reminder_id: int, due: float) -> None:
        self._write("UPDATE reminders SET due=? WHERE id=?", (due, reminder_id))

    def delete_reminder(self, reminder_id: int) -> None:
        self._write("DELETE FROM reminders WHERE id=?", (reminder_id,))

    def wipe(self) -> None:
        with self._lock:
            # The tables below these go with them (ON DELETE CASCADE).
            self._db.execute("DELETE FROM personal")
            self._db.execute("DELETE FROM objects")
            self._db.execute("DELETE FROM reminders")
            self._db.commit()
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def delete_session(self, session_id: str) -> int:
        with self._lock:
            self._deleted_sessions.add(session_id)
            self._db.execute("DELETE FROM personal_sightings WHERE session_id=?", (session_id,))
            removed = self._db.execute(
                "DELETE FROM sightings WHERE session_id=?", (session_id,)
            ).rowcount
            self._db.execute(
                "DELETE FROM objects WHERE id NOT IN (SELECT DISTINCT object_id FROM sightings)"
            )
            self._db.commit()
        return removed
