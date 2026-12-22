"""Stage 3 — Temporal Difference Engine for AeroGraph.

Compares a "reference" visit (last time) with a "current" one (this visit,
either a stored session or the live camera) and produces a structured list
of changes:

  * ``unchanged``        — object present in both, same neighbourhood
  * ``moved``            — same object, but centroid shifted enough to matter
  * ``missing``          — was there last time, gone now
  * ``new``              — appeared since last visit (hazard classes get a
                           warning in their note)
  * ``context_changed``  — still there, but the objects around it changed
                           (e.g. "the table is there but the cup on it is gone")

Each change carries a human-readable ``note``; :func:`spoken_summary` turns
a whole result into a few short sentences for text-to-speech.

Because the camera moves with the user, ``moved`` requires at least one
shared neighbour between visits: if the surroundings changed, the viewpoint
probably changed too and a pixel-space shift means nothing.

The live diff compares one camera frame against a whole earlier visit, so
most remembered objects are simply out of frame. An object is only called
``missing`` when its remembered position, re-anchored on neighbours that are
visible now, falls inside the current frame. Everything else is listed in
``not_in_view`` and never spoken. Likewise an object is only called
``moved`` in a live diff after the camera's own movement, estimated from
the objects that did not move, has been taken out.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Optional

from backend.config import CENTROID_SHIFT_THRESHOLD, object_category
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline import vocabulary
from backend.pipeline.spatial_graph import SpatialGraph

logger = logging.getLogger("aerograph.temporal_diff")


# Status constants — kept as plain strings for JSON friendliness
UNCHANGED = "unchanged"
MOVED = "moved"
MISSING = "missing"
NEW = "new"
CONTEXT_CHANGED = "context_changed"

STATUSES: tuple[str, ...] = (UNCHANGED, MOVED, MISSING, NEW, CONTEXT_CHANGED)

# Order in which changes are listed (and spoken). Hazards that are new or
# moved come before everything else, because they are what the user can
# trip over; a missing hazard is good news and keeps its normal place.
_STATUS_RANK = {MOVED: 0, NEW: 1, MISSING: 2, CONTEXT_CHANGED: 3, UNCHANGED: 4}
_HAZARD_STATUSES = frozenset({NEW, MOVED})

# A re-anchored position must land at least this far inside the frame edges
# to count as "in view" (objects half out of frame are easy to miss).
_VIEW_MARGIN = 0.05

_DEFAULT_W = 640
_DEFAULT_H = 480


def _is_hazard_change(change: dict[str, Any]) -> bool:
    return change.get("category") == "hazard" and change.get("status") in _HAZARD_STATUSES


def change_priority(change: dict[str, Any]) -> tuple[int, int, str]:
    """Sort key: hazards first, then moved, new, missing, context, unchanged."""
    return (
        0 if _is_hazard_change(change) else 1,
        _STATUS_RANK.get(change.get("status", ""), 9),
        change.get("object", ""),
    )


def _norm_centroid(obj: dict[str, Any]) -> tuple[float, float]:
    """Centroid as 0..1 fractions of its own frame."""
    cx, cy = obj.get("last_centroid") or (0.0, 0.0)
    w = obj.get("frame_w") or _DEFAULT_W
    h = obj.get("frame_h") or _DEFAULT_H
    return (cx / w, cy / h)


def _consensus_offset(offsets: list[tuple[float, float]]) -> Optional[tuple[float, float]]:
    """The frame shift that most of ``offsets`` agree on, or ``None``.

    Offsets agree when they are closer than the movement threshold. A
    strict majority must agree, so one carried-off object cannot drag the
    estimate, and two objects that disagree tell us nothing.
    """
    best: list[tuple[float, float]] = []
    for ox, oy in offsets:
        group = [
            (x, y) for x, y in offsets
            if math.hypot(x - ox, y - oy) < CENTROID_SHIFT_THRESHOLD
        ]
        if len(group) > len(best):
            best = group
    if not best or 2 * len(best) <= len(offsets):
        return None
    return (
        sum(o[0] for o in best) / len(best),
        sum(o[1] for o in best) / len(best),
    )


def _box_area(bbox: list[float]) -> float:
    if len(bbox) != 4:
        return 0.0
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def without_wide(objects: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Without the second detector's things: it looks too rarely for "gone" or
    "new" to mean anything."""
    return {c: o for c, o in objects.items() if c not in vocabulary.WIDE}


class TemporalDiff:
    """Compare two visits and compute the list of changes."""

    def __init__(self, spatial_graph: SpatialGraph) -> None:
        self.sg = spatial_graph

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def compare(
        self,
        reference_session_id: str,
        current_session_id: str,
    ) -> Optional[dict[str, Any]]:
        """Compare two stored sessions. ``None`` if either does not exist."""
        ref = self.sg.get_manifest(reference_session_id)
        cur = self.sg.get_manifest(current_session_id)
        if ref is None or cur is None:
            return None

        changes, not_in_view = self._diff_objects(
            self._indexed_objects(reference_session_id),
            self._indexed_objects(current_session_id),
            live=False,
        )
        return self._result(
            reference_session=self.sg.summary(ref),
            current_session=self.sg.summary(cur),
            location_name=ref.get("location_name") or cur.get("location_name"),
            changes=changes,
            not_in_view=not_in_view,
        )

    def compare_by_location(
        self,
        location_name: str,
        current_session_id: str,
    ) -> Optional[dict[str, Any]]:
        """Diff ``current_session_id`` against the most recent *previous*
        stopped session at ``location_name``.

        ``None`` if there is no such session or the current one is unknown.
        """
        if self.sg.get_manifest(current_session_id) is None:
            return None
        ref_id = self._latest_stopped_session(location_name, exclude=current_session_id)
        if ref_id is None:
            return None
        return self.compare(ref_id, current_session_id)

    def compare_live_to_location(
        self,
        location_name: str,
        live_snapshot: dict[str, Any],
        live_session_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """Diff the *live* camera snapshot against the most recent stopped
        session at ``location_name``.

        ``live_snapshot`` is what ``CameraStream.get_live_snapshot()`` returns:
            {
              "frame_shape": [h, w],
              "detections": [{"class", "confidence", "bbox", "centroid",
                              "frame_w", "frame_h"}, ...],
              "timestamp": float,
              "session_id": str,
            }

        ``None`` if no previous session exists at that location.
        """
        ref_id = self._latest_stopped_session(location_name, exclude=live_session_id)
        if ref_id is None:
            return None
        ref = self.sg.get_manifest(ref_id)
        if ref is None:
            return None

        cur_objs = self._live_objects(live_snapshot)
        changes, not_in_view = self._diff_objects(
            self._indexed_objects(ref_id),
            cur_objs,
            live=True,
            anchors=self._last_scene_anchors(ref_id),
        )
        # The "current" side is a synthetic live visit so the UI can label it.
        cur_summary = {
            "session_id": "live_camera",
            "location_name": location_name,
            "started_at": live_snapshot.get("timestamp", 0.0),
            "stopped_at": None,
            "object_count": len(cur_objs),
            "scene_count": 1,
            "live": True,
        }
        return self._result(
            reference_session=self.sg.summary(ref),
            current_session=cur_summary,
            location_name=location_name,
            changes=changes,
            not_in_view=not_in_view,
            live=True,
        )

    # ------------------------------------------------------------------
    # Core diff
    # ------------------------------------------------------------------
    def _diff_objects(
        self,
        ref_objs: dict[str, dict[str, Any]],
        cur_objs: dict[str, dict[str, Any]],
        *,
        live: bool,
        anchors: Optional[dict[str, dict[str, dict[str, Any]]]] = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return ``(changes sorted by priority, classes out of view)``.

        ``anchors`` (live diff only) maps each reference class to the
        sightings of its own last scene, see :meth:`_last_scene_anchors`.
        """
        ref_objs, cur_objs = without_wide(ref_objs), without_wide(cur_objs)
        ref_classes = set(ref_objs)
        cur_classes = set(cur_objs)

        not_in_view: set[str] = set()
        changes: list[dict[str, Any]] = []

        for cls in sorted(ref_classes - cur_classes):
            if live and not self._expected_in_view(cls, ref_objs, cur_objs, anchors):
                not_in_view.add(cls)
                continue
            changes.append(self._missing_change(cls, ref_objs[cls]))

        for cls in sorted(ref_classes & cur_classes):
            ref_pos: Optional[tuple[float, float]] = None
            if live:
                # Where the object would be now if it had not moved: the
                # camera points elsewhere than last time, so a raw pixel
                # shift would call the whole room "moved".
                ref_pos = self._reanchored_position(cls, ref_objs, cur_objs, anchors)
            changes.append(
                self._diff_same_class(
                    cls, ref_objs[cls], cur_objs[cls],
                    ignore=not_in_view, live=live, ref_position=ref_pos,
                )
            )

        for cls in sorted(cur_classes - ref_classes):
            changes.append(self._new_change(cls, cur_objs[cls]))

        if live:
            # Positions in a live frame are relative to where the user faces
            # right now, so they are worth saying out loud.
            for ch in changes:
                if ch["status"] != MISSING:
                    ch["where"] = sp.position_of(cur_objs[ch["object"]])

        changes.sort(key=change_priority)
        return changes, sorted(not_in_view)

    @staticmethod
    def _result(
        *,
        reference_session: dict[str, Any],
        current_session: dict[str, Any],
        location_name: Optional[str],
        changes: list[dict[str, Any]],
        not_in_view: list[str],
        live: bool = False,
    ) -> dict[str, Any]:
        summary = {s: 0 for s in STATUSES}
        for ch in changes:
            summary[ch["status"]] += 1
        summary["not_in_view"] = len(not_in_view)
        result: dict[str, Any] = {
            "reference_session": reference_session,
            "current_session": current_session,
            "location_name": location_name,
            "changes": changes,
            "summary": summary,
            "not_in_view": not_in_view,
        }
        if live:
            result["live"] = True
        result["spoken"] = spoken_summary(result)
        return result

    @staticmethod
    def _reanchored_position(
        cls: str,
        ref_objs: dict[str, dict[str, Any]],
        cur_objs: dict[str, dict[str, Any]],
        anchors: Optional[dict[str, dict[str, dict[str, Any]]]] = None,
    ) -> Optional[tuple[float, float]]:
        """Where a remembered object would sit in the current frame.

        Take the scene where the object was last seen and compare it with
        the objects from that scene that are visible now. Most of them did
        not move, so the shift most of them agree on is the camera's own
        movement; the object's remembered position is shifted by that.
        ``None`` when nothing from the scene is visible or the visible
        objects disagree, because then we cannot tell.
        """
        scene = (anchors or {}).get(cls)
        if scene is None or cls not in scene:
            # No scene data: fall back to the session-level neighbours.
            scene = {cls: ref_objs[cls]}
            for nb in ref_objs[cls].get("co_occurred_with", []):
                if nb in ref_objs:
                    scene[nb] = ref_objs[nb]

        offsets: list[tuple[float, float]] = []
        for name, seen in scene.items():
            if name in cur_objs:
                rx, ry = _norm_centroid(seen)
                cx, cy = _norm_centroid(cur_objs[name])
                offsets.append((cx - rx, cy - ry))
        camera = _consensus_offset(offsets)
        if camera is None:
            return None
        px, py = _norm_centroid(scene[cls])
        return px + camera[0], py + camera[1]

    @classmethod
    def _expected_in_view(
        cls_,
        cls: str,
        ref_objs: dict[str, dict[str, Any]],
        cur_objs: dict[str, dict[str, Any]],
        anchors: Optional[dict[str, dict[str, dict[str, Any]]]] = None,
    ) -> bool:
        """Would this remembered object be inside the current frame?

        With no shared neighbour visible we cannot tell where it should be,
        so it is treated as out of view rather than missing.
        """
        pos = cls_._reanchored_position(cls, ref_objs, cur_objs, anchors)
        if pos is None:
            return False
        lo, hi = _VIEW_MARGIN, 1.0 - _VIEW_MARGIN
        return lo <= pos[0] <= hi and lo <= pos[1] <= hi

    def _last_scene_anchors(self, session_id: str) -> dict[str, dict[str, dict[str, Any]]]:
        """Map each class to all sightings of the scene it was last seen in.

        Positions are only comparable within one scene (one camera
        viewpoint), so this is what re-anchoring needs.
        """
        last: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
        for scene in self.sg.get_scenes(session_id):
            sightings = scene.get("sightings", {})
            for cls, s in sightings.items():
                seen = s.get("last_seen", 0.0)
                if cls not in last or seen >= last[cls][0]:
                    last[cls] = (seen, sightings)
        return {cls: sightings for cls, (_, sightings) in last.items()}

    def _latest_stopped_session(self, location_name: str, *, exclude: str) -> Optional[str]:
        candidates = [
            s for s in self.sg.list_sessions()
            if s["location_name"] == location_name
            and s["session_id"] != exclude
            and s["stopped_at"] is not None
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda s: s["started_at"], reverse=True)
        return candidates[0]["session_id"]

    @staticmethod
    def _live_objects(live_snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Convert a live detection snapshot into the same shape as
        :meth:`SpatialGraph.get_objects`.

        A snapshot is a single instant, so duplicate classes are collapsed
        into one entry; the largest box is kept because it is the closest
        instance, which is the one that matters for directions.
        """
        ts = live_snapshot.get("timestamp", 0.0)
        shape = live_snapshot.get("frame_shape") or [None, None]
        frame_h, frame_w = shape[0], shape[1]
        by_class: dict[str, dict[str, Any]] = {}
        for d in live_snapshot.get("detections", []):
            cls = d["class"]
            bbox = list(d.get("bbox", [0, 0, 0, 0]))
            centroid = d.get("centroid")
            if centroid is None and len(bbox) == 4:
                centroid = [(bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0]
            entry = {
                "class": cls,
                "total_frames": 1,
                "first_seen": ts,
                "last_seen": ts,
                "last_bbox": bbox,
                "last_centroid": list(centroid or [0, 0]),
                "frame_w": d.get("frame_w") or frame_w,
                "frame_h": d.get("frame_h") or frame_h,
                "avg_confidence": d.get("confidence", 0.0),
                "co_occurred_with": [],
            }
            prev = by_class.get(cls)
            if prev is None:
                by_class[cls] = entry
                continue
            prev["total_frames"] += 1
            prev["avg_confidence"] = max(prev["avg_confidence"], entry["avg_confidence"])
            if _box_area(bbox) > _box_area(prev["last_bbox"]):
                prev["last_bbox"] = entry["last_bbox"]
                prev["last_centroid"] = entry["last_centroid"]

        classes = sorted(by_class)
        for cls in classes:
            by_class[cls]["co_occurred_with"] = [c for c in classes if c != cls]
        return by_class

    # ------------------------------------------------------------------
    # Per-object changes
    # ------------------------------------------------------------------
    def _diff_same_class(
        self,
        cls: str,
        ref: dict[str, Any],
        cur: dict[str, Any],
        *,
        ignore: Optional[set[str]] = None,
        live: bool = False,
        ref_position: Optional[tuple[float, float]] = None,
    ) -> dict[str, Any]:
        """Classify an object present in both visits.

        ``ignore`` holds neighbours that are merely out of view (live diff);
        they are not counted as lost context. In a live diff
        ``ref_position`` is the remembered position re-anchored on the
        current view (see :meth:`_reanchored_position`); without one the
        object is never called moved, since the camera may simply point
        another way.
        """
        cat = object_category(cls)
        co_before = set(ref.get("co_occurred_with", [])) - (ignore or set())
        co_after = set(cur.get("co_occurred_with", []))
        base = {
            "object": cls,
            "category": cat,
            "co_occurrence_before": sorted(co_before),
            "co_occurrence_after": sorted(co_after),
        }

        ref_n = _norm_centroid(ref)
        if live:
            ref_n = ref_position if ref_position is not None else ref_n
        cur_n = _norm_centroid(cur)
        shift = math.hypot(cur_n[0] - ref_n[0], cur_n[1] - ref_n[1])
        shared_neighbors = bool(co_before & co_after)
        can_tell = not live or ref_position is not None

        if shift >= CENTROID_SHIFT_THRESHOLD and shared_neighbors and can_tell:
            movement = sp.movement_phrase(ref_n, cur_n)
            return {
                **base,
                "status": MOVED,
                # Kept (always null) for API compatibility: one moving phone
                # camera cannot measure real distance, so no metres are given.
                "displacement_m": None,
                "direction": self._direction(ref_n, cur_n),
                "movement": movement,
                "note": self._moved_note(cls, movement),
            }

        if co_before != co_after and co_before and co_after:
            lost = sorted(co_before - co_after)
            gained = sorted(co_after - co_before)
            return {
                **base,
                "status": CONTEXT_CHANGED,
                "gained_neighbors": gained,
                "lost_neighbors": lost,
                "note": self._context_note(cls, lost, gained),
            }

        return {**base, "status": UNCHANGED, "note": self._unchanged_note(cls)}

    def _missing_change(self, cls: str, ref: dict[str, Any]) -> dict[str, Any]:
        co = sorted(ref.get("co_occurred_with", []))
        return {
            "object": cls,
            "status": MISSING,
            "category": object_category(cls),
            "co_occurrence_before": co,
            "co_occurrence_after": [],
            "note": self._missing_note(cls, co),
        }

    def _new_change(self, cls: str, cur: dict[str, Any]) -> dict[str, Any]:
        cat = object_category(cls)
        co = sorted(cur.get("co_occurred_with", []))
        return {
            "object": cls,
            "status": NEW,
            "category": cat,
            "co_occurrence_before": [],
            "co_occurrence_after": co,
            "note": self._new_note(cls, co, cat),
        }

    # ------------------------------------------------------------------
    # Notes (one sentence per change, read aloud by the UI)
    # ------------------------------------------------------------------
    @staticmethod
    def _direction(ref_n: tuple[float, float], cur_n: tuple[float, float]) -> str:
        dx = cur_n[0] - ref_n[0]  # +ve = moved right
        dy = cur_n[1] - ref_n[1]  # +ve = lower in frame = closer
        if abs(dx) < 0.05 and abs(dy) < 0.05:
            return "in_place"
        if abs(dx) > abs(dy):
            return "right" if dx > 0 else "left"
        return "further" if dy < 0 else "closer"

    @staticmethod
    def _moved_note(cls: str, movement: str) -> str:
        return f"{sp.capitalize_first(sp.object_reference(cls))} moved {movement}."

    @staticmethod
    def _context_note(cls: str, lost: list[str], gained: list[str]) -> str:
        subject = sp.capitalize_first(sp.object_reference(cls))
        parts = [f"{subject} {sp.verb_be(cls)} still there"]
        if lost:
            names = sp.names_list(lost)
            verb = "are" if len(names) > 1 else "is"
            parts.append(f"but the {sp.join_and(names)} near it {verb} gone")
        if gained:
            parts.append("and" if lost else "but")
            gained_names = [sp.with_article(n) for n in sp.names_list(gained)]
            verb = "are" if len(gained_names) > 1 else "is"
            parts.append(f"{sp.join_and(gained_names)} {verb} now nearby")
        return " ".join(parts) + "."

    @staticmethod
    def _missing_note(cls: str, co: list[str]) -> str:
        subject = sp.capitalize_first(sp.object_reference(cls))
        was = "were" if sp.is_plural_noun(sp.spoken_name(cls)) else "was"
        near = f" near the {sp.join_and(sp.names_list(co))}" if co else ""
        return f"{subject} {was}{near} last time, but it's not there now."

    @staticmethod
    def _new_note(cls: str, co: list[str], cat: str) -> str:
        what = sp.capitalize_first(sp.object_reference(cls, definite=False))
        near = f" near the {sp.join_and(sp.names_list(co))}" if co else ""
        if cat == "hazard":
            return f"{what} appeared{near}. Possible hazard, watch your step."
        if near:
            return f"{what} appeared{near}."
        return f"{what} appeared in this area."

    @staticmethod
    def _unchanged_note(cls: str) -> str:
        subject = sp.capitalize_first(sp.object_reference(cls))
        return f"{subject} {sp.verb_be(cls)} still there."

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------
    def _indexed_objects(self, session_id: str) -> dict[str, dict[str, Any]]:
        """Return ``{class_name: object_dict}`` for a session's deduped objects."""
        return {o["class"]: o for o in self.sg.get_objects(session_id) if "class" in o}


# ---------------------------------------------------------------------------
# Spoken summary
# ---------------------------------------------------------------------------

_SPOKEN_STATUSES = (MOVED, NEW, MISSING)


def _spoken_change(change: dict[str, Any]) -> str:
    """One short sentence for a single change."""
    cls = change["object"]
    status = change["status"]
    where = (change.get("where") or {}).get("phrase", "")

    if status == NEW:
        if cls == "person":
            text = "someone is here"
        else:
            text = f"{sp.object_reference(cls, definite=False)} {sp.verb_be(cls)} new"
        if where:
            text += f", {where}"
        elif change.get("co_occurrence_after"):
            near = sp.names_list(change["co_occurrence_after"])[:2]
            text += f", near the {sp.join_and(near)}"
    elif status == MOVED:
        text = f"{sp.object_reference(cls)} moved {change.get('movement') or 'since last time'}"
        if where:
            text += f". It's now {where}"
    elif status == MISSING:
        near = sp.names_list(change.get("co_occurrence_before") or [])[:2]
        subject = sp.object_reference(cls)
        if near:
            text = f"{subject} {sp.verb_be(cls)} no longer near the {sp.join_and(near)}"
        else:
            text = f"{subject} {sp.verb_be(cls)} not where it was"
    else:
        return change.get("note", "")

    if _is_hazard_change(change):
        return f"Careful, {text}."
    return sp.capitalize_first(text) + "."


def has_spoken_changes(result: Optional[dict[str, Any]]) -> bool:
    """True if :func:`spoken_summary` would mention at least one change."""
    return bool(result) and any(
        c.get("status") in _SPOKEN_STATUSES for c in result.get("changes", [])
    )


def spoken_summary(
    result: Optional[dict[str, Any]],
    max_items: int = 3,
    now: Optional[float] = None,
) -> str:
    """A few short sentences describing a diff, hazards first.

    e.g. "2 changes since this morning. Careful, a bottle is new, ahead of
    you, a few steps away. Your cup moved a little to your right."

    Only moved, new and missing objects are spoken; objects that are just
    out of view are never mentioned.
    """
    if not result:
        return ""
    now = time.time() if now is None else now
    ref_ts = (result.get("reference_session") or {}).get("started_at")
    if isinstance(ref_ts, (int, float)) and ref_ts > 0:
        when = sp.since_phrase(ref_ts, now)
    else:
        when = "since last time"

    changes = sorted(
        (c for c in result.get("changes", []) if c.get("status") in _SPOKEN_STATUSES),
        key=change_priority,
    )
    if not changes:
        if result.get("live"):
            return f"Nothing has changed {when} in what I can see."
        return f"Nothing has changed {when}."

    max_items = max(1, max_items)
    n = len(changes)
    parts = [f"{n} {'change' if n == 1 else 'changes'} {when}."]
    parts += [_spoken_change(c) for c in changes[:max_items]]
    rest = len(changes) - max_items
    if rest == 1:
        parts.append("And 1 more change.")
    elif rest > 1:
        parts.append(f"And {rest} more changes.")
    return " ".join(p for p in parts if p)
