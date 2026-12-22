"""Live spoken alerts for obstacles in the user's way.

:class:`HazardAnnouncer` is pure: feed it each frame's smoothed detections
and it returns the alerts to speak, if any. It is meant to be called from
the camera-stream loop after the detection smoother, with its events
broadcast to clients (``{"type": "announce", ...}``) for text-to-speech.

Input detection shape (the detector / smoother output)::

    {"class": "chair", "bbox": [x1, y1, x2, y2], "confidence": 0.91,
     "centroid": [cx, cy]}          # centroid optional, derived from bbox

Output event shape::

    {"type": "announce", "priority": "high" | "normal",
     "text": "Chair ahead, within reach", "class": "chair",
     "distance": "within_reach", "side": "ahead", "clock": 12,
     "timestamp": 1723456789.1}

Rules, chosen to keep the user informed without talking over everything:

* Only obstacle classes are announced (hazard-category objects from the
  config plus furniture you can walk into, people and vehicles).
* A class is announced when it appears, or when it first comes within a
  few steps. Objects across the room are not announced.
* While an object stays put it is not repeated. It is announced again only
  if it gets closer (escalation) or disappears for a while and comes back
  after the per-class cooldown.
* At most one announcement per ``min_gap_s`` overall. When several are due,
  the most urgent (high priority, then closest) wins and the others wait
  for a later frame.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional

from backend.config import OBJECT_CATEGORIES
from backend.pipeline import spatial_phrasing as sp

# Things you can walk into that are not in the config's "hazard" category.
OBSTACLE_CLASSES: frozenset[str] = frozenset({
    "chair", "bench", "person", "bicycle", "motorcycle", "car", "bus", "truck",
    "potted plant", "suitcase", "stool", "trash can", "bucket", "laundry basket", "dog",
    "wheelchair", "stroller", "traffic cone", "fire hydrant",
})

# Moving vehicles are always urgent.
VEHICLE_CLASSES: frozenset[str] = frozenset({"bicycle", "motorcycle", "car", "bus", "truck"})

DEFAULT_CLASSES: frozenset[str] = frozenset(
    {c for c, cat in OBJECT_CATEGORIES.items() if cat == "hazard"} | OBSTACLE_CLASSES
)

# On the phone, which looks at desks and shelves too: only what stands in the way.
WALK_INTO_CLASSES: frozenset[str] = DEFAULT_CLASSES - {
    "bottle", "bowl", "vase", "teddy bear", "knife", "scissors", "handbag", "umbrella"}

# Bands that are worth saying out loud; "across the room" is not.
_ANNOUNCE_BANDS = frozenset({sp.REACH, sp.NEAR, sp.STEPS})


RETRY_S = 3.0


def is_own_body(bbox: list[float], frame_h: float) -> bool:
    """Hands and legs come in from the bottom edge and stay low."""
    return bbox[3] >= 0.97 * frame_h and bbox[1] >= 0.4 * frame_h


@dataclass
class _Track:
    """What we know about one class across frames."""

    last_seen: float = 0.0
    announced: bool = False
    announced_rank: int = len(sp.DISTANCE_BANDS)  # band rank last spoken
    last_announced_at: float = float("-inf")
    last_rank: int = len(sp.DISTANCE_BANDS)  # kept when it leaves the view


class HazardAnnouncer:
    """Decide which obstacle alerts to speak for a stream of frames."""

    def __init__(
        self,
        *,
        classes: Optional[Iterable[str]] = None,
        cooldown_s: float = 8.0,
        min_gap_s: float = 2.5,
        absent_reset_s: float = 3.0,
        worn: bool = False,
    ) -> None:
        """
        ``cooldown_s``      — per-class quiet time after an announcement,
                              unless the object gets closer.
        ``min_gap_s``       — minimum time between any two announcements.
        ``absent_reset_s``  — how long a class must be out of view before
                              it counts as gone (absorbs detector flicker).
        ``worn``            — the camera is on the person, whose own hands
                              and legs are not someone ahead. Events then
                              carry the box, to be measured.
        """
        self.classes = frozenset(classes) if classes is not None else DEFAULT_CLASSES
        self.cooldown_s = cooldown_s
        self.min_gap_s = min_gap_s
        self.absent_reset_s = absent_reset_s
        self.worn = worn
        self._tracks: dict[str, _Track] = {}
        self._last_spoken_at = float("-inf")

    def reset(self) -> None:
        """Forget all state (e.g. when the stream restarts)."""
        self._tracks.clear()
        self._last_spoken_at = float("-inf")

    def update(
        self,
        detections: list[dict[str, Any]],
        frame_w: float,
        frame_h: float,
        now: float,
    ) -> list[dict[str, Any]]:
        """Process one frame and return zero or one ``announce`` events."""
        closest = self._closest_per_class(detections, frame_w, frame_h)

        # Classes that have been out of view long enough count as gone, so a
        # later return is a fresh appearance.
        for cls, track in self._tracks.items():
            if cls not in closest and now - track.last_seen > self.absent_reset_s:
                track.announced = False
                track.announced_rank = len(sp.DISTANCE_BANDS)

        candidates: list[tuple[int, int, str, dict[str, Any]]] = []
        for cls, (det, pos) in closest.items():
            track = self._tracks.setdefault(cls, _Track())
            track.last_seen = now

            band = pos["distance"]
            if band not in _ANNOUNCE_BANDS:
                continue
            rank = sp.band_rank(band)
            if track.announced:
                # Still in view: speak again only if it came closer.
                if rank >= track.announced_rank:
                    continue
            elif now - track.last_announced_at < self.cooldown_s and rank >= track.last_rank:
                continue

            priority = self._priority(cls, pos)
            candidates.append((0 if priority == "high" else 1, rank, cls, {
                "type": "announce",
                "priority": priority,
                "text": self._text(cls, pos),
                "class": cls,
                "distance": band,
                "side": pos["side"],
                "clock": pos["clock"],
                "timestamp": now,
                **({"bbox": list(det["bbox"])} if self.worn else {}),
            }))

        if not candidates or now - self._last_spoken_at < self.min_gap_s:
            return []

        candidates.sort(key=lambda c: (c[0], c[1], c[2]))
        _, rank, cls, event = candidates[0]
        track = self._tracks[cls]
        track.announced = True
        track.announced_rank = track.last_rank = rank
        track.last_announced_at = now
        self._last_spoken_at = now
        return [event]

    def withdraw(self, cls: str, now: float) -> None:
        """What was just announced turned out to be far: look again soon."""
        track = self._tracks.get(cls)
        if track is not None:
            track.announced = False
            track.announced_rank = len(sp.DISTANCE_BANDS)
            track.last_rank = 0
            track.last_announced_at = now + RETRY_S - self.cooldown_s

    # ------------------------------------------------------------------
    def _closest_per_class(
        self,
        detections: list[dict[str, Any]],
        frame_w: float,
        frame_h: float,
    ) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
        out: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        for det in detections:
            cls = det.get("class")
            bbox = det.get("bbox")
            if cls not in self.classes or not bbox or len(bbox) != 4:
                continue
            if self.worn and cls == "person" and is_own_body(bbox, frame_h):
                continue
            shaped = {**det, "frame_w": frame_w, "frame_h": frame_h}
            pos = sp.position_of(shaped)
            prev = out.get(cls)
            if prev is None or sp.band_rank(pos["distance"]) < sp.band_rank(prev[1]["distance"]):
                out[cls] = (det, pos)
        return out

    @staticmethod
    def _priority(cls: str, pos: dict[str, Any]) -> str:
        band = pos["distance"]
        if cls in VEHICLE_CLASSES:
            return "high"
        if band == sp.REACH:
            return "high"
        if band == sp.NEAR and pos["side"] == sp.AHEAD:
            return "high"
        return "normal"

    @staticmethod
    def _text(cls: str, pos: dict[str, Any]) -> str:
        """e.g. 'Chair ahead, within reach', 'Someone on your left, close by'."""
        name = "Someone" if cls == "person" else sp.capitalize_first(sp.spoken_name(cls))
        direction = "ahead" if pos["side"] == sp.AHEAD else (
            "on your left" if pos["side"] == sp.LEFT else "on your right"
        )
        return f"{name} {direction}, {sp.distance_phrase(pos['distance'])}"
