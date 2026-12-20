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
active manifest happens under one re-entrant lock, and readers get deep
copies they can serialise without racing the writer.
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

# Persist an active session to disk every N ingested frames.
_PERSIST_EVERY_N_FRAMES = 10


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
        # session_id -> frames ingested since the last write to disk
        self._unsaved_frames: dict[str, int] = {}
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
            self._unsaved_frames[session_id] = 0
            self._persist(manifest)
            snapshot = copy.deepcopy(manifest)
        logger.info("Session started: %s @ %s", session_id, location_name)
        return snapshot

    def stop_session(self, session_id: str) -> Optional[dict[str, Any]]:
        """Mark a session as stopped, persist it and return a copy."""
        with self._lock:
            manifest = self._active.pop(session_id, None)
            self._unsaved_frames.pop(session_id, None)
            if manifest is None:
                # Not recording in this process; it may still exist on disk.
                manifest = self._load(session_id)
                if manifest is None:
                    return None
            manifest["stopped_at"] = time.time()
            self._persist(manifest)
            snapshot = copy.deepcopy(manifest)
        logger.info(
            "Session stopped: %s (%d scenes)", session_id, len(snapshot["scenes"])
        )
        return snapshot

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

        with self._lock:
            manifest = self._active.get(session_id)
            if manifest is None:
                raise KeyError(f"Session {session_id} is not active.")

            scene = self._current_scene(manifest, ts)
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

            unsaved = self._unsaved_frames.get(session_id, 0) + 1
            if unsaved >= _PERSIST_EVERY_N_FRAMES:
                self._persist(manifest)
                unsaved = 0
            self._unsaved_frames[session_id] = unsaved

            return {"added": added, "updated": updated, "scene_index": scene["index"]}

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_manifest(self, session_id: str) -> Optional[dict[str, Any]]:
        """Return a copy of the full manifest for a session (active or on disk)."""
        with self._lock:
            manifest = self._active.get(session_id)
            if manifest is not None:
                return copy.deepcopy(manifest)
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

    # Kept for callers written before ``summary`` was public.
    _summary = summary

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

    def _persist(self, manifest: dict[str, Any]) -> None:
        """Write a manifest atomically. Caller holds ``self._lock``.

        Each write goes to its own temp file in the same directory and is
        then renamed over the target, so a reader never sees a half-written
        file and concurrent writers never share a temp path.
        """
        path = self.sessions_dir / f"{manifest['session_id']}.json"
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.stem}.", suffix=".tmp", dir=self.sessions_dir
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(manifest, f, default=_json_default, indent=2)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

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
