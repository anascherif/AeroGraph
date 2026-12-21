"""Stage 2: Spatial Graph for AeroGraph.

A per-session "spatial memory" built from the live detection stream.

Design
------
Because the camera moves with the user, raw pixel coordinates are not a
stable "where". Instead of pretending we can build a metric map, we group
detections into **scenes** (short time windows where the camera was pointing
at roughly the same area) and record, for each scene:

* which objects appeared (class + frame count + confidence)
* which other objects **co-occurred** with them (so we can later say
  "your keys were near the table")
* the last in-frame centroid / bbox of the object in that scene (so a live
  query can answer "on your left, fairly close")

A scene closes when detections stop for ``SCENE_WINDOW_S`` or once it is
``SCENE_MAX_DURATION_S`` long, whichever comes first.

Sessions are persisted as one JSON file per session under ``SESSIONS_DIR``.
ChromaDB is deliberately *not* used here; it is reserved for the keyframe
index, where CLIP embeddings genuinely need vector similarity search.

Concurrency
-----------
The camera thread writes while request threads read, so every access to an
active manifest happens under one re-entrant lock. Only the newest scene of
an active session ever changes, so a snapshot copies that scene under the
lock and shares the closed ones; deep copies for readers and JSON writes to
disk happen outside the lock from such a snapshot.

Persistence
-----------
An active session is written when a scene closes and at most every
``_PERSIST_INTERVAL_S`` seconds in between, plus on start and stop.
:meth:`SpatialGraph.close_abandoned_sessions` closes sessions a previous
run left recording, and :meth:`SpatialGraph.stop_all` stops (and saves) the
active ones at shutdown.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from backend.config import (
    MIN_FRAMES_FOR_STABLE,
    SCENE_MAX_DURATION_S,
    SCENE_WINDOW_S,
    SESSIONS_DIR,
)
from backend.security import is_safe_id

logger = logging.getLogger("aerograph.spatial_graph")

# Longest time an active session's newest scene goes unsaved.
_PERSIST_INTERVAL_S = 5.0


# ---------------------------------------------------------------------------
# Data shapes (kept as plain dicts for JSON friendliness)
# ---------------------------------------------------------------------------
#
# A *sighting* is one observation of an object inside one scene:
#   {
#     "class": "chair",
#     "frame_count": 14,
#     "first_seen": 1723456789.12,
#     "last_seen": 1723456792.05,
#     "last_bbox": [x1, y1, x2, y2],
#     "last_centroid": [cx, cy],
#     "avg_confidence": 0.91,
#     "frame_w": 640, "frame_h": 480,
#   }
#
# A *scene* is a time window with a set of sightings keyed by class:
#   {
#     "index": 0,
#     "start": 1723456789.12,
#     "end": 1723456792.05,
#     "sightings": { "chair": {sighting}, "table": {sighting}, ... }
#   }
#
# A *session manifest* is the whole session record:
#   {
#     "session_id": "session_<hex>",
#     "location_name": "kitchen",
#     "started_at": 1723456789.12,
#     "stopped_at": null,
#     "scenes": [ {scene}, {scene}, ... ]
#   }


class SessionIsRecording(RuntimeError):
    """Raised when deleting a session that is still recording."""


def _unlink_soon(path: Path, tries: int = 20, wait_s: float = 0.05) -> None:
    """Delete ``path``, waiting out a reader: Windows refuses to delete a file
    while a request that lists the sessions has it open."""
    for left in range(tries - 1, -1, -1):
        try:
            path.unlink()
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(wait_s)


class SpatialGraph:
    """Per-session spatial memory backed by JSON manifest files.

    One instance is shared across the API (see :mod:`backend.pipeline.registry`).
    All public methods are thread-safe.
    """

    def __init__(
        self,
        sessions_dir: Path = SESSIONS_DIR,
        *,
        scene_window_s: float = SCENE_WINDOW_S,
        scene_max_duration_s: float = SCENE_MAX_DURATION_S,
    ) -> None:
        self.sessions_dir = Path(sessions_dir)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.scene_window_s = scene_window_s
        self.scene_max_duration_s = scene_max_duration_s

        self._lock = threading.RLock()
        # session_id -> manifest dict for sessions that are still recording
        self._active: dict[str, dict[str, Any]] = {}
        # session_id -> time.monotonic() of the last write to disk
        self._last_persist: dict[str, float] = {}
        # Snapshot versions, so a slow write never overwrites a newer one.
        self._write_lock = threading.Lock()
        self._next_version = 0
        self._written_version: dict[str, int] = {}
        # Periodic saves of active sessions are written by a background
        # thread so the camera thread never waits on the disk.
        self._writer_cond = threading.Condition()
        self._pending_writes: dict[str, tuple[dict[str, Any], int]] = {}
        self._writes_in_flight = 0
        self._writer: Optional[threading.Thread] = None
        # session_id -> (file mtime_ns, summary) for stopped sessions on disk
        self._summary_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        logger.info("SpatialGraph ready (sessions dir: %s)", self.sessions_dir)

    # ------------------------------------------------------------------
    # Session lifecycle
    # ------------------------------------------------------------------
    def start_session(self, location_name: str) -> dict[str, Any]:
        """Create a new capture session and return a copy of its manifest."""
        session_id = f"session_{uuid.uuid4().hex[:12]}"
        manifest = {
            "session_id": session_id,
            "location_name": location_name,
            "started_at": time.time(),
            "stopped_at": None,
            "scenes": [],
        }
        with self._lock:
            self._active[session_id] = manifest
            self._last_persist[session_id] = time.monotonic()
            snapshot, version = self._snapshot_locked(manifest)
        self._write(snapshot, version)
        logger.info("Session started: %s @ %s", session_id, location_name)
        return copy.deepcopy(snapshot)

    def stop_session(self, session_id: str) -> Optional[dict[str, Any]]:
        """Mark a session as stopped, persist it and return a copy.

        Stopping a session that already stopped changes nothing and returns
        it as it is. ``None`` if the session does not exist.
        """
        with self._lock:
            manifest = self._active.pop(session_id, None)
            self._last_persist.pop(session_id, None)
            if manifest is None:
                # Not recording in this process; it may still exist on disk.
                manifest = self._load(session_id)
                if manifest is None:
                    return None
                if manifest.get("stopped_at") is not None:
                    return manifest
            manifest["stopped_at"] = time.time()
            snapshot, version = self._snapshot_locked(manifest)
        self._write(snapshot, version)
        # Earlier background saves are superseded; let any in flight finish
        # so the file is final when this returns.
        self.flush()
        logger.info(
            "Session stopped: %s (%d scenes)", session_id, len(snapshot["scenes"])
        )
        return copy.deepcopy(snapshot)

    def rename_session(self, session_id: str, location_name: str) -> bool:
        """Change a session's place name (active or stopped). False if unknown."""
        with self._lock:
            manifest = self._active.get(session_id)
            if manifest is None:
                manifest = self._load(session_id)
                if manifest is None:
                    return False
            manifest["location_name"] = location_name
            snapshot, version = self._snapshot_locked(manifest)
        self._write(snapshot, version)
        logger.info("Session %s is now at %s", session_id, location_name)
        return True

    def stop_all(self) -> list[str]:
        """Stop and save every active session (server shutdown)."""
        stopped = [sid for sid in self.active_session_ids() if self.stop_session(sid)]
        if stopped:
            logger.info("Stopped %d recording session(s) at shutdown", len(stopped))
        return stopped

    def delete_session(self, session_id: str) -> bool:
        """Delete a stopped session's manifest from disk.

        Returns ``False`` if there is no such session. Raises
        :class:`SessionIsRecording` if it is still recording: stop it first.
        """
        if not is_safe_id(session_id):
            return False
        path = self.sessions_dir / f"{session_id}.json"
        with self._lock:
            if session_id in self._active:
                raise SessionIsRecording(session_id)
            with self._writer_cond:
                self._pending_writes.pop(session_id, None)
            # Taking the write lock waits out a save already in progress, so
            # it cannot recreate the file after it is removed.
            with self._write_lock:
                try:
                    _unlink_soon(path)
                except FileNotFoundError:
                    return False
            self._summary_cache.pop(session_id, None)
            self._last_persist.pop(session_id, None)
        logger.info("Session deleted: %s", session_id)
        return True

    def expired_session_ids(self, older_than: float) -> list[str]:
        """Stopped sessions that ended before ``older_than`` (epoch seconds)."""
        return [
            s["session_id"]
            for s in self.list_sessions()
            if s["stopped_at"] is not None
            and s["stopped_at"] < older_than
            and not self.is_active(s["session_id"])
        ]

    def close_abandoned_sessions(self) -> list[str]:
        """Close sessions on disk that a previous run left recording.

        A server that was killed never stopped its sessions, so they would
        read as recording forever. Each is closed at the end of its last
        scene (or its start, if it saw nothing). Call this at startup,
        before any session starts. Returns the ids it closed.
        """
        closed: list[str] = []
        for path in sorted(self.sessions_dir.glob("session_*.json")):
            sid = path.stem
            if self.is_active(sid):
                continue
            manifest = self._load(sid)
            if manifest is None or manifest.get("stopped_at") is not None:
                continue
            ends = [sc.get("end") or 0.0 for sc in manifest.get("scenes", [])]
            end = max([manifest.get("started_at") or 0.0, *ends])
            manifest["stopped_at"] = end
            with self._lock:
                snapshot, version = self._snapshot_locked(manifest)
            self._write(snapshot, version)
            closed.append(sid)
        if closed:
            logger.info("Closed %d session(s) left recording by a previous run", len(closed))
        return closed

    def is_active(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._active

    def active_session_ids(self) -> list[str]:
        """IDs of sessions currently recording, newest first."""
        with self._lock:
            ordered = sorted(
                self._active.values(), key=lambda m: m["started_at"], reverse=True
            )
            return [m["session_id"] for m in ordered]

    def default_session_id(self) -> str:
        """Session a query should use when the client did not name one.

        The newest active session if any is recording, otherwise the most
        recently started session on disk, otherwise ``""``.
        """
        active = self.active_session_ids()
        if active:
            return active[0]
        sessions = self.list_sessions()
        return sessions[0]["session_id"] if sessions else ""

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------
    def add_detections(
        self,
        session_id: str,
        detections: list[dict[str, Any]],
        frame_shape: tuple[int, int],  # (H, W)
        timestamp: Optional[float] = None,
    ) -> dict[str, Any]:
        """Merge a frame's detections into the session's current scene.

        Returns a small summary dict (handy for logging / WS ack).
        Raises ``KeyError`` if the session is not active.
        """
        if not detections:
            return {"added": 0, "updated": 0, "scene_index": None}

        ts = timestamp if timestamp is not None else time.time()
        frame_h, frame_w = frame_shape

        pending: Optional[tuple[dict[str, Any], int]] = None
        with self._lock:
            manifest = self._active.get(session_id)
            if manifest is None:
                raise KeyError(f"Session {session_id} is not active.")

            scene_count = len(manifest["scenes"])
            scene = self._current_scene(manifest, ts)
            # A new scene means the previous one just closed: save it.
            scene_closed = 0 < scene_count < len(manifest["scenes"])
            sightings: dict[str, dict[str, Any]] = scene["sightings"]
            added = 0
            updated = 0

            for det in detections:
                cls = det["class"]
                conf = det["confidence"]
                s = sightings.get(cls)
                if s is None:
                    sightings[cls] = {
                        "class": cls,
                        "frame_count": 1,
                        "first_seen": ts,
                        "last_seen": ts,
                        "last_bbox": list(det["bbox"]),
                        "last_centroid": list(det["centroid"]),
                        "avg_confidence": conf,
                        "frame_w": frame_w,
                        "frame_h": frame_h,
                    }
                    added += 1
                    continue
                n = s["frame_count"]
                s["avg_confidence"] = round((s["avg_confidence"] * n + conf) / (n + 1), 3)
                s["frame_count"] = n + 1
                s["last_seen"] = ts
                s["last_bbox"] = list(det["bbox"])
                s["last_centroid"] = list(det["centroid"])
                s["frame_w"] = frame_w
                s["frame_h"] = frame_h
                updated += 1

            scene["end"] = max(scene["end"], ts)

            now = time.monotonic()
            last = self._last_persist.get(session_id, 0.0)
            if scene_closed or now - last >= _PERSIST_INTERVAL_S:
                self._last_persist[session_id] = now
                pending = self._snapshot_locked(manifest)
            result = {"added": added, "updated": updated, "scene_index": scene["index"]}

        if pending is not None:
            self._write_later(*pending)
        return result

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_manifest(self, session_id: str) -> Optional[dict[str, Any]]:
        """Return a copy of the full manifest for a session (active or on disk)."""
        with self._lock:
            manifest = self._active.get(session_id)
            snapshot = self._snapshot_locked(manifest)[0] if manifest is not None else None
        if snapshot is not None:
            return copy.deepcopy(snapshot)
        return self._load(session_id)

    def get_location_name(self, session_id: str) -> str:
        """Location name of a session, or ``""`` if unknown. Cheap for active sessions."""
        with self._lock:
            manifest = self._active.get(session_id)
            if manifest is not None:
                return manifest.get("location_name", "") or ""
        manifest = self._load(session_id)
        return (manifest or {}).get("location_name", "") or ""

    def get_objects(self, session_id: str) -> list[dict[str, Any]]:
        """Return the deduplicated object list across all scenes of a session."""
        manifest = self.get_manifest(session_id)
        if manifest is None:
            return []
        # Collapse sightings across scenes: keep the most recent sighting per
        # class and the union of classes it shared a scene with.
        by_class: dict[str, dict[str, Any]] = {}
        for scene in manifest["scenes"]:
            classes = set(scene["sightings"])
            for cls, s in scene["sightings"].items():
                co = classes - {cls}
                e = by_class.get(cls)
                if e is None:
                    by_class[cls] = {
                        "class": cls,
                        "total_frames": s["frame_count"],
                        "first_seen": s["first_seen"],
                        "last_seen": s["last_seen"],
                        "last_bbox": s["last_bbox"],
                        "last_centroid": s["last_centroid"],
                        "frame_w": s.get("frame_w"),
                        "frame_h": s.get("frame_h"),
                        "avg_confidence": s["avg_confidence"],
                        "co_occurred_with": set(co),
                    }
                    continue
                e["total_frames"] += s["frame_count"]
                e["first_seen"] = min(e["first_seen"], s["first_seen"])
                if s["last_seen"] > e["last_seen"]:
                    e["last_seen"] = s["last_seen"]
                    e["last_bbox"] = s["last_bbox"]
                    e["last_centroid"] = s["last_centroid"]
                    e["frame_w"] = s.get("frame_w")
                    e["frame_h"] = s.get("frame_h")
                e["co_occurred_with"].update(co)

        out: list[dict[str, Any]] = []
        for e in by_class.values():
            if e["total_frames"] < MIN_FRAMES_FOR_STABLE:
                continue
            e["co_occurred_with"] = sorted(e["co_occurred_with"])
            out.append(e)
        out.sort(key=lambda d: d["last_seen"], reverse=True)
        return out

    def get_scenes(self, session_id: str) -> list[dict[str, Any]]:
        """Return the raw scene list for a session."""
        manifest = self.get_manifest(session_id)
        if manifest is None:
            return []
        return manifest["scenes"]

    def list_sessions(self) -> list[dict[str, Any]]:
        """Summaries of every known session (active + on disk), newest first.

        Summaries of stopped sessions are cached by file modification time,
        so repeated calls do not re-read every JSON file.
        """
        with self._lock:
            out = {sid: self.summary(m) for sid, m in self._active.items()}

        for path in self.sessions_dir.glob("session_*.json"):
            sid = path.stem
            if sid in out:
                continue
            try:
                mtime = path.stat().st_mtime_ns
            except OSError:
                continue  # removed between glob and stat
            cached = self._summary_cache.get(sid)
            if cached is not None and cached[0] == mtime:
                out[sid] = cached[1]
                continue
            manifest = self._load(sid)
            if manifest is None:
                continue
            summary = self.summary(manifest)
            self._summary_cache[sid] = (mtime, summary)
            out[sid] = summary

        return sorted(out.values(), key=lambda s: s["started_at"] or 0, reverse=True)

    @staticmethod
    def summary(manifest: dict[str, Any]) -> dict[str, Any]:
        """Compact description of a manifest, as returned by ``list_sessions``."""
        return {
            "session_id": manifest["session_id"],
            "location_name": manifest["location_name"],
            "started_at": manifest["started_at"],
            "stopped_at": manifest["stopped_at"],
            "object_count": len(
                {cls for scene in manifest["scenes"] for cls in scene["sightings"]}
            ),
            "scene_count": len(manifest["scenes"]),
        }

    # ------------------------------------------------------------------
    # Helpers (call with self._lock held where they touch active state)
    # ------------------------------------------------------------------
    def _current_scene(self, manifest: dict[str, Any], ts: float) -> dict[str, Any]:
        scenes = manifest["scenes"]
        if scenes:
            last = scenes[-1]
            within_gap = ts - last["end"] <= self.scene_window_s
            within_length = ts - last["start"] < self.scene_max_duration_s
            if within_gap and within_length:
                return last
        scene = {
            "index": len(scenes),
            "start": ts,
            "end": ts,
            "sightings": {},
        }
        scenes.append(scene)
        return scene

    def _snapshot_locked(self, manifest: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """Cheap point-in-time copy of a manifest plus a write version.

        Caller holds ``self._lock``. Only the newest scene can still change,
        so it is the only one copied; the snapshot must not be mutated.
        """
        scenes = list(manifest["scenes"])
        if scenes:
            scenes[-1] = copy.deepcopy(scenes[-1])
        self._next_version += 1
        return {**manifest, "scenes": scenes}, self._next_version

    def _persist(self, manifest: dict[str, Any]) -> None:
        """Snapshot a manifest and write it to disk."""
        with self._lock:
            snapshot, version = self._snapshot_locked(manifest)
        self._write(snapshot, version)

    def _write_later(self, snapshot: dict[str, Any], version: int) -> None:
        """Queue a snapshot for the background writer (newest per session wins)."""
        sid = snapshot["session_id"]
        with self._writer_cond:
            queued = self._pending_writes.get(sid)
            if queued is None or queued[1] < version:
                self._pending_writes[sid] = (snapshot, version)
            if self._writer is None or not self._writer.is_alive():
                self._writer = threading.Thread(
                    target=self._writer_loop, name="session-writer", daemon=True
                )
                self._writer.start()
            self._writer_cond.notify_all()

    def _writer_loop(self) -> None:
        while True:
            with self._writer_cond:
                while not self._pending_writes:
                    self._writer_cond.wait()
                _, item = self._pending_writes.popitem()
                self._writes_in_flight += 1
            try:
                self._write(*item)
            except Exception:
                logger.exception("Failed to save session %s", item[0]["session_id"])
            finally:
                with self._writer_cond:
                    self._writes_in_flight -= 1
                    self._writer_cond.notify_all()

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until queued background saves are on disk."""
        with self._writer_cond:
            return self._writer_cond.wait_for(
                lambda: not self._pending_writes and not self._writes_in_flight,
                timeout=timeout,
            )

    def _write(self, snapshot: dict[str, Any], version: int) -> None:
        """Write a snapshot atomically, unless a newer one was written already.

        Runs without ``self._lock`` so the camera thread never waits on the
        disk. Each write goes to its own temp file in the same directory and
        is then renamed over the target, so a reader never sees a
        half-written file.
        """
        sid = snapshot["session_id"]
        path = self.sessions_dir / f"{sid}.json"
        with self._write_lock:
            if version <= self._written_version.get(sid, 0):
                return
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{path.stem}.", suffix=".tmp", dir=self.sessions_dir
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(snapshot, f, default=_json_default, separators=(",", ":"))
                os.replace(tmp_name, path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            self._written_version[sid] = version

    def _load(self, session_id: str) -> Optional[dict[str, Any]]:
        # Session ids come from URLs and request bodies; anything that is not
        # a plain generated id must never become part of a file path.
        if not is_safe_id(session_id):
            return None
        path = self.sessions_dir / f"{session_id}.json"
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, json.JSONDecodeError):
            logger.exception("Failed to read session file %s", path)
            return None
        # Drop a bookkeeping field that older versions wrote into each scene.
        for scene in manifest.get("scenes", []):
            scene.pop("persist_counter", None)
        return manifest


def _json_default(obj: Any) -> Any:
    if isinstance(obj, set):
        return sorted(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serialisable")
