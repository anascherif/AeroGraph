"""The lasting object memory: REMIND's identities kept across walks.

Each walk at a place seeds the identity tracker with that place's remembered
objects, so "cup 1" today is "cup 1" from yesterday. Positions are kept
relative to large, rarely moved objects (anchors), because the camera never
stands in the same spot twice. From that come usual places, moves, things
out of place and things missing, each marked sure or unsure.
"""

from __future__ import annotations

import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.identity import (
    EXCLUDED_CLASSES,
    Assignment,
    IdentityTracker,
    Observation,
    RememberedObject,
)
from backend.pipeline.memory_store import MemoryStore, Sighting, StoredObject

# Classes outside COCO only take effect once the detector knows them.
ANCHOR_CLASSES = frozenset({
    "bed", "couch", "dining table", "tv", "refrigerator", "oven", "sink", "toilet", "desk", "door",
})
ANCHOR_RADIUS = 0.35
MAX_ANCHORS = 2
HAZARD_BANDS = frozenset({"within_reach", "close"})
BANK_KEEP = 16
USUAL_MIN_WALKS = 3
USUAL_RECENT_WALKS = 5
USUAL_MIN_SHARE = 0.6

_SIDE_PHRASES = {sp.LEFT: "on your left", sp.AHEAD: "ahead of you", sp.RIGHT: "on your right"}


def place_phrase(place: str) -> str:
    """'in the kitchen', 'at home'; '' for an unnamed place."""
    p = place.strip()
    if not p or p.lower() == "unknown place":
        return ""
    if p.lower() == "home":
        return "at home"
    if p.lower().startswith("the "):
        return f"in {p}"
    return f"in the {p}"


@dataclass
class _Walk:
    place: str
    tracker: IdentityTracker
    seeded: dict[int, StoredObject]
    prev_anchors: dict[int, list[str]]
    prev_seen: set[int]
    had_previous_walk: bool
    previous_ts: Optional[float] = None
    anchors_now: dict[int, Counter] = field(default_factory=lambda: defaultdict(Counter))
    seen_now: set[int] = field(default_factory=set)
    seen_labels: set[str] = field(default_factory=set)
    created: set[int] = field(default_factory=set)
    ambiguous_classes: set[str] = field(default_factory=set)
    last: dict[int, Observation] = field(default_factory=dict)


class ObjectMemory:
    def __init__(
        self,
        store: MemoryStore,
        model_name: str,
        *,
        tracker_factory: Callable[[], IdentityTracker] = IdentityTracker,
    ) -> None:
        self.store = store
        self.model_name = model_name
        self._tracker_factory = tracker_factory
        self._lock = threading.Lock()
        self._walks: dict[str, _Walk] = {}

    def begin_walk(self, session_id: str, place: str) -> None:
        objects = self.store.objects(place)
        remembered: list[RememberedObject] = []
        prev_anchors: dict[int, list[str]] = {}
        latest: dict[str, float] = {}
        by_session: dict[str, set[int]] = defaultdict(set)
        for o in objects:
            sightings = self.store.sightings(o.id, limit=200)
            if sightings:
                prev_anchors[o.id] = sightings[0].anchors
            for s in sightings:
                if s.session_id == session_id:
                    continue
                latest[s.session_id] = max(latest.get(s.session_id, 0.0), s.ts)
                by_session[s.session_id].add(o.id)
            bank = self.store.embeddings(o.id, self.model_name)
            if not bank:
                continue
            neighbours: Counter = Counter()
            for other_id, count in self.store.neighbours(o.id).items():
                other = self.store.get(other_id)
                if other is not None:
                    neighbours[other.cls] += count
            remembered.append(RememberedObject(o.id, o.cls, o.label, bank, neighbours))
        previous = max(latest, key=latest.get) if latest else None
        tracker = self._tracker_factory()
        tracker.seed(remembered)
        walk = _Walk(
            place=place,
            tracker=tracker,
            seeded={o.id: o for o in objects},
            prev_anchors=prev_anchors,
            prev_seen=by_session.get(previous, set()) if previous else set(),
            had_previous_walk=previous is not None,
            previous_ts=latest[previous] if previous else None,
        )
        with self._lock:
            self._walks[session_id] = walk

    def previous_walk_ts(self, session_id: str) -> Optional[float]:
        """When the place's previous walk last saw something; None on a first visit."""
        with self._lock:
            walk = self._walks.get(session_id)
        return walk.previous_ts if walk else None

    def is_walking(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._walks

    def tracker(self, session_id: str) -> Optional[IdentityTracker]:
        with self._lock:
            walk = self._walks.get(session_id)
        return walk.tracker if walk else None

    def place(self, session_id: str) -> str:
        with self._lock:
            walk = self._walks.get(session_id)
        return walk.place if walk else ""

    def record(self, session_id: str, assignments: list[Assignment],
               observations: list[Observation], ts: float) -> None:
        with self._lock:
            walk = self._walks.get(session_id)
        if walk is None:
            return
        confirmed: list[tuple[int, Assignment, Observation]] = []
        for a, o in zip(assignments, observations, strict=True):
            if o.cls in EXCLUDED_CLASSES:
                continue
            if a.status == "ambiguous":
                walk.ambiguous_classes.add(o.cls)
                continue
            if a.status != "confirmed":
                continue
            mid = a.memory_id
            if mid is None:
                mid = self.store.add_object(walk.place, o.cls, a.label, self.model_name, ts)
                if a.track_id is not None:
                    walk.tracker.bind(a.track_id, mid)
                walk.created.add(mid)
            confirmed.append((mid, a, o))

        anchor_points = [(a.label, o.center) for _, a, o in confirmed if o.cls in ANCHOR_CLASSES]
        for mid, a, o in confirmed:
            near = sorted(
                (_dist(o.center, c), label) for label, c in anchor_points if label != a.label
            )
            anchors = [label for d, label in near if d <= ANCHOR_RADIUS][:MAX_ANCHORS]
            self.store.add_embeddings(mid, self.model_name, [np.asarray(o.embedding, dtype=np.float32)],
                                      keep=BANK_KEEP)
            self.store.add_sighting(mid, session_id, ts, o.side, o.distance, anchors)
            walk.anchors_now[mid].update(anchors)
            walk.seen_now.add(mid)
            walk.seen_labels.add(a.label)
            walk.last[mid] = o
        mids = [mid for mid, _, _ in confirmed]
        for mid in mids:
            self.store.bump_neighbours(mid, mids)

    def end_walk(self, session_id: str) -> None:
        with self._lock:
            walk = self._walks.pop(session_id, None)
        if walk is None:
            return
        for o in self.store.objects(walk.place):
            self.store.set_usual_anchor(o.id, self._usual_anchor(self.store.sightings(o.id, limit=500)))

    @staticmethod
    def _usual_anchor(sightings: list[Sighting]) -> Optional[str]:
        per_walk: dict[str, Counter] = defaultdict(Counter)
        last_ts: dict[str, float] = {}
        for s in sightings:
            per_walk[s.session_id][s.anchors[0] if s.anchors else None] += 1
            last_ts[s.session_id] = max(last_ts.get(s.session_id, 0.0), s.ts)
        recent = sorted(per_walk, key=lambda sid: last_ts[sid], reverse=True)[:USUAL_RECENT_WALKS]
        if len(recent) < USUAL_MIN_WALKS:
            return None
        votes = Counter(per_walk[sid].most_common(1)[0][0] for sid in recent)
        winner, count = votes.most_common(1)[0]
        if winner is None or count / len(recent) < USUAL_MIN_SHARE:
            return None
        return winner

    def changes(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            walk = self._walks.get(session_id)
        if walk is None or not walk.had_previous_walk:
            return []
        counts = Counter(o.cls for o in self.store.objects(walk.place))
        out: list[dict[str, Any]] = []

        def entry(mid: int, obj: StoredObject, status: str, before: str, now: str) -> dict[str, Any]:
            last = walk.last.get(mid)
            hazard = (
                status in ("new", "moved", "out_of_place")
                and last is not None
                and last.side == sp.AHEAD
                and last.distance in HAZARD_BANDS
            )
            return {
                "label": obj.name or obj.label,
                "spoken": _spoken_ref(obj, counts),
                "cls": obj.cls,
                "status": status,
                "before": before,
                "now": now,
                "hazard": hazard,
                "confidence": "unsure" if obj.cls in walk.ambiguous_classes else "sure",
            }

        for mid in sorted(walk.seen_now & set(walk.seeded)):
            obj = walk.seeded[mid]
            now_anchor = walk.anchors_now[mid].most_common(1)[0][0] if walk.anchors_now[mid] else None
            now_set = set(walk.anchors_now[mid])
            before = walk.prev_anchors.get(mid, [])
            now_text = self._anchor_phrase(now_anchor, counts) if now_anchor else self._side_phrase(walk, mid)
            if obj.usual_anchor and now_anchor and now_anchor != obj.usual_anchor:
                out.append(entry(mid, obj, "out_of_place", self._anchor_phrase(obj.usual_anchor, counts), now_text))
            elif before and now_set and not (set(before) & now_set):
                out.append(entry(mid, obj, "moved", self._anchor_phrase(before[0], counts), now_text))
            elif mid not in walk.prev_seen:
                out.append(entry(mid, obj, "back", "", now_text))

        for mid in walk.tracker.unmatched_memory_ids():
            obj = walk.seeded.get(mid)
            if obj is None or obj.cls in walk.ambiguous_classes or mid not in walk.prev_seen:
                continue
            before = walk.prev_anchors.get(mid, [])
            if before and any(label in walk.seen_labels for label in before):
                out.append(entry(mid, obj, "missing", self._anchor_phrase(before[0], counts), ""))

        for mid in sorted(walk.created):
            obj = self.store.get(mid)
            if obj is None:
                continue
            anchor = walk.anchors_now[mid].most_common(1)[0][0] if walk.anchors_now[mid] else None
            now_text = self._anchor_phrase(anchor, counts) if anchor else self._side_phrase(walk, mid)
            out.append(entry(mid, obj, "new", "", now_text))
        return out

    @staticmethod
    def _anchor_phrase(label: str, counts: Counter) -> str:
        cls, _, number = label.rpartition(" ")
        if not number.isdigit():
            cls = label
        name = sp.spoken_name(cls)
        if counts.get(cls, 0) <= 1 or not number.isdigit():
            return f"near the {name}"
        return f"near {name} {number}"

    @staticmethod
    def _side_phrase(walk: _Walk, mid: int) -> str:
        last = walk.last.get(mid)
        return _SIDE_PHRASES.get(last.side, "") if last else ""

    def _find(self, label_or_name: str) -> Optional[StoredObject]:
        found = self.store.find(label_or_name)
        return found[0] if found else None

    def story(self, label_or_name: str, limit: int = 5) -> list[Sighting]:
        obj = self._find(label_or_name)
        return self.store.sightings(obj.id, limit=limit) if obj else []

    def last_seen_text(self, text: str, now: float) -> Optional[str]:
        """'I last saw your cup near the desk in the bedroom, 10 minutes ago.'"""
        for obj in self.store.find(text):
            sightings = self.store.sightings(obj.id, limit=1)
            if not sightings:
                continue
            last = sightings[0]
            counts = Counter(o.cls for o in self.store.objects(obj.place))
            near = self._anchor_phrase(last.anchors[0], counts) if last.anchors else ""
            where = " ".join(p for p in (near, place_phrase(obj.place)) if p)
            ref = _spoken_ref(obj, counts)
            seen = f"I last saw {ref} {where}" if where else f"I last saw {ref}"
            return f"{seen}, {sp.recency_phrase(last.ts, now)}."
        return None

    def usual_place(self, label_or_name: str) -> Optional[str]:
        for obj in self.store.find(label_or_name):
            if obj.usual_anchor:
                counts = Counter(o.cls for o in self.store.objects(obj.place))
                where = place_phrase(obj.place)
                anchor = self._anchor_phrase(obj.usual_anchor, counts)
                return f"{anchor} {where}".strip()
        return None


def describe_stored(store: MemoryStore, obj: StoredObject,
                    counts: Optional[Counter] = None) -> tuple[str, Optional[str]]:
    """(where it was last seen, where it usually is): 'near the desk in the
    bedroom', 'near the desk'. Needs only the store, not a loaded model."""
    counts = counts if counts is not None else Counter(o.cls for o in store.objects(obj.place))
    last = store.sightings(obj.id, limit=1)
    near = ObjectMemory._anchor_phrase(last[0].anchors[0], counts) if last and last[0].anchors else ""
    where = " ".join(p for p in (near, place_phrase(obj.place)) if p)
    usual = ObjectMemory._anchor_phrase(obj.usual_anchor, counts) if obj.usual_anchor else None
    return where, usual


def side_phrase(side: str) -> str:
    return _SIDE_PHRASES.get(side, "")


def _spoken_ref(obj: StoredObject, counts: Counter) -> str:
    if obj.name:
        return f"your {obj.name}"
    if counts.get(obj.cls, 0) > 1:
        return obj.label.replace(obj.cls, sp.spoken_name(obj.cls), 1)
    return sp.object_reference(obj.cls)


_SPOKEN_ORDER = {"out_of_place": 0, "moved": 1, "missing": 2, "new": 3, "back": 4}


def _change_sentence(c: dict[str, Any]) -> str:
    ref, before, now = c["spoken"], c.get("before", ""), c.get("now", "")
    status = c["status"]
    if status == "moved":
        text = f"{ref} moved: it was {before}, now it's {now}."
    elif status == "out_of_place":
        text = f"{ref} is not {before} where it usually is; it's {now}."
    elif status == "missing":
        text = f"I don't see {ref} {before}."
    elif status == "new":
        text = f"there's a new {sp.spoken_name(c['cls'])} {now}."
    else:
        text = f"{ref} is back, {now}."
    if c.get("hazard"):
        return "Careful, " + text
    if c.get("confidence") == "unsure":
        return "I think " + text
    return sp.capitalize_first(text)


def spoken_memory_changes(changes: list[dict[str, Any]], max_items: int = 3, when: str = "") -> str:
    """A few sentences, hazards first, then out of place, moved, missing, new, back."""
    if not changes:
        return ""
    ordered = sorted(changes, key=lambda c: (0 if c.get("hazard") else 1, _SPOKEN_ORDER.get(c["status"], 9)))
    parts = [_change_sentence(c) for c in ordered[:max_items]]
    if len(ordered) > max_items:
        parts.append("Say what changed for more.")
    text = " ".join(parts)
    return f"{sp.capitalize_first(when)}: {text}" if when else text


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

