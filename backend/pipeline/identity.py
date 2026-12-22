"""Which chair is which: object identities across a walk.

After REMIND, "RE-Identification with Memory for INDoor Navigation"
(Diaz-Pereda et al., 2026; github.com/cvar-vision-dl/remind-reid-tracker,
MIT). Like REMIND, every object keeps an appearance memory (a small bank of
image embeddings) and the set of objects it is usually seen with; each frame
is assigned one-to-one per class (Hungarian), and an object that looks like
two known ones stays "ambiguous" instead of being given a guessed identity.
Unlike REMIND, the embeddings are CLIP's, which AeroGraph already loads for
scene search, rather than DINOv3 part descriptors, so it runs on a laptop CPU
with no gated model.

People are never identified: recognising a person across visits is
surveillance, not navigation.
"""

from __future__ import annotations

import itertools
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline import vocabulary

EXCLUDED_CLASSES = frozenset({"person"})


@dataclass(frozen=True)
class Observation:
    cls: str
    embedding: np.ndarray
    # Normalised (x, y) centre in the frame, 0..1.
    center: tuple[float, float]
    neighbours: frozenset = frozenset()
    # Coarse spoken position (spatial_phrasing.side / distance band).
    side: str = ""
    distance: str = ""


@dataclass(frozen=True)
class Assignment:
    label: str
    # "confirmed", "provisional" (seen once), "ambiguous" or "excluded".
    status: str
    track_id: Optional[int] = None
    memory_id: Optional[int] = None


@dataclass(frozen=True)
class RememberedObject:
    """An object from earlier walks at this place, to be recognised again."""
    memory_id: int
    cls: str
    label: str
    bank: list[np.ndarray]
    # Classes it was seen with, and how often.
    neighbours: Counter


@dataclass
class _Track:
    track_id: int
    cls: str
    number: int
    bank: list[np.ndarray]
    first_seen: float
    last_seen: float
    last_center: Optional[tuple[float, float]]
    hits: int = 1
    neighbours: Counter = field(default_factory=Counter)
    memory_id: Optional[int] = None

    @property
    def label(self) -> str:
        return f"{self.cls} {self.number}"


class IdentityTracker:
    """Identities for one walk (one session). Not thread-safe; one caller."""

    def __init__(
        self,
        *,
        new_threshold: float = 0.80,
        ambiguity_margin: float = 0.02,
        context_weight: float = 0.05,
        confirm_hits: int = 2,
        bank_size: int = 8,
        position_weight: float = 0.05,
        position_radius: float = 0.15,
        position_window_s: float = 3.0,
    ) -> None:
        # Starting points for CLIP RN50 crops; tune with AEROGRAPH_REID_* if
        # objects split into two identities (lower) or merge (raise).
        self.new_threshold = new_threshold
        self.ambiguity_margin = ambiguity_margin
        self.context_weight = context_weight
        self.confirm_hits = confirm_hits
        self.bank_size = bank_size
        # Within a walk the camera moves smoothly, so a look-alike at nearly
        # the same place in the image a moment later is the same object.
        # Across walks there is no such cue, and look-alikes stay unsure.
        self.position_weight = position_weight
        self.position_radius = position_radius
        self.position_window_s = position_window_s
        self._tracks: list[_Track] = []
        self._ids = itertools.count(1)
        self._numbers: Counter = Counter()

    def _score(self, obs: Observation, track: _Track, ts: float) -> float:
        score = max(float(np.dot(obs.embedding, e)) for e in track.bank)
        known = set(track.neighbours)
        if obs.neighbours and known:
            overlap = len(obs.neighbours & known) / len(obs.neighbours | known)
            score += self.context_weight * overlap
        if track.last_center is not None and ts - track.last_seen <= self.position_window_s:
            dx = obs.center[0] - track.last_center[0]
            dy = obs.center[1] - track.last_center[1]
            if (dx * dx + dy * dy) ** 0.5 <= self.position_radius:
                score += self.position_weight
        return score

    def _status(self, track: _Track) -> str:
        if track.hits == 0:
            return "remembered"
        return "confirmed" if track.hits >= self.confirm_hits else "provisional"

    def seed(self, remembered: list[RememberedObject]) -> None:
        """Add objects from earlier walks; they keep their labels."""
        for r in remembered:
            if r.cls in EXCLUDED_CLASSES or not r.bank:
                continue
            number = _label_number(r.label)
            self._numbers[r.cls] = max(self._numbers[r.cls], number)
            self._tracks.append(_Track(
                track_id=next(self._ids), cls=r.cls, number=number,
                bank=list(r.bank)[-self.bank_size:], first_seen=0.0, last_seen=0.0,
                last_center=None, hits=0, neighbours=Counter(r.neighbours),
                memory_id=r.memory_id,
            ))

    def bind(self, track_id: int, memory_id: int) -> None:
        for t in self._tracks:
            if t.track_id == track_id:
                t.memory_id = memory_id
                return

    def unmatched_memory_ids(self) -> list[int]:
        """Remembered objects not seen again in this walk."""
        return [t.memory_id for t in self._tracks if t.memory_id is not None and t.hits == 0]

    def _new_track(self, obs: Observation, ts: float) -> _Track:
        self._numbers[obs.cls] += 1
        track = _Track(
            track_id=next(self._ids), cls=obs.cls, number=self._numbers[obs.cls],
            bank=[obs.embedding], first_seen=ts, last_seen=ts, last_center=obs.center,
            neighbours=Counter(obs.neighbours),
        )
        self._tracks.append(track)
        return track

    def _match(self, track: _Track, obs: Observation, ts: float) -> None:
        track.bank = (track.bank + [obs.embedding])[-self.bank_size:]
        track.hits += 1
        track.last_seen = ts
        track.last_center = obs.center
        track.neighbours.update(obs.neighbours)

    def update(self, observations: list[Observation], ts: float) -> list[Assignment]:
        from scipy.optimize import linear_sum_assignment

        out: list[Optional[Assignment]] = [None] * len(observations)
        by_class: dict[str, list[int]] = {}
        for i, obs in enumerate(observations):
            if obs.cls in EXCLUDED_CLASSES:
                out[i] = Assignment(obs.cls, "excluded")
            else:
                by_class.setdefault(obs.cls, []).append(i)

        for cls, idxs in by_class.items():
            tracks = [t for t in self._tracks if t.cls == cls]
            scores = np.array(
                [[self._score(observations[i], t, ts) for t in tracks] for i in idxs]
            ).reshape(len(idxs), len(tracks))

            candidates: list[int] = []
            for row, i in enumerate(idxs):
                ranked = np.sort(scores[row])[::-1] if tracks else np.array([])
                two_close = (
                    len(ranked) >= 2
                    and ranked[1] >= self.new_threshold
                    and ranked[0] - ranked[1] < self.ambiguity_margin
                )
                if two_close:
                    out[i] = Assignment(cls, "ambiguous")
                else:
                    candidates.append(row)

            taken: set[int] = set()
            if candidates and tracks:
                sub = scores[candidates]
                cost = np.where(sub >= self.new_threshold, -sub, 1e6)
                rows, cols = linear_sum_assignment(cost)
                for r, c in zip(rows, cols, strict=True):
                    if cost[r, c] >= 1e6:
                        continue
                    i = idxs[candidates[r]]
                    track = tracks[c]
                    self._match(track, observations[i], ts)
                    taken.add(c)
                    out[i] = Assignment(track.label, self._status(track), track.track_id,
                                        track.memory_id)

            for row in candidates:
                i = idxs[row]
                if out[i] is not None:
                    continue
                best = float(scores[row].max()) if tracks else -1.0
                if best >= self.new_threshold:
                    # Its look-alike is already in view: two of them, but which
                    # one this is cannot be told yet.
                    out[i] = Assignment(cls, "ambiguous")
                    continue
                track = self._new_track(observations[i], ts)
                out[i] = Assignment(track.label, self._status(track), track.track_id)

        return [a for a in out if a is not None]

    def identities(self) -> list[dict[str, Any]]:
        return [
            {
                "label": t.label,
                "class": t.cls,
                "status": self._status(t),
                "sightings": t.hits,
                "first_seen": t.first_seen,
                "last_seen": t.last_seen,
                "last_center": list(t.last_center) if t.last_center else None,
                "seen_with": [name for name, _ in t.neighbours.most_common(3)],
            }
            for t in self._tracks
        ]


def _label_number(label: str) -> int:
    tail = label.rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else 1


def _iou(a: list[float], b: list[float]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class IdentityWorker:
    """Runs the tracker beside the camera loop, off its thread.

    As a frame observer it hands a frame to a background thread about once
    a second (latest wins), and labels each frame's detections with the
    identity found at the same place in the last processed frame.
    """

    def __init__(
        self,
        *,
        embed: Callable[[list[np.ndarray]], Optional[list[np.ndarray]]],
        latest_frame: Callable[[], Optional[np.ndarray]],
        session_id: Callable[[], str],
        interval_s: float = 1.0,
        tracker_factory: Callable[[], IdentityTracker] = IdentityTracker,
        memory: Any = None,
        paused: Callable[[], bool] = lambda: False,
    ) -> None:
        # memory: an ObjectMemory. With one, a walk is processed only once its
        # place is known (begin_walk), so remembered objects are seeded first.
        self._memory = memory
        self._paused = paused
        self._embed = embed
        self._latest_frame = latest_frame
        self._session_id = session_id
        self._interval_s = interval_s
        self._tracker_factory = tracker_factory
        self._lock = threading.Lock()
        self._trackers: dict[str, IdentityTracker] = {}
        self._labelled: list[tuple[list[float], Assignment]] = []
        self._last_submit = 0.0
        self._busy = False

    def observe(self, detections: list[dict], frame_shape: tuple[int, int], ts: float) -> list[dict]:
        sid = self._session_id()
        # While paused the old labels would stick to whatever is there now.
        if not sid or self._paused():
            return []
        with self._lock:
            labelled = list(self._labelled)
            start = not self._busy and ts - self._last_submit >= self._interval_s
            if start:
                self._busy = True
                self._last_submit = ts
        for det in detections:
            best = max(labelled, key=lambda la: _iou(la[0], det["bbox"]), default=None)
            if best is not None and _iou(best[0], det["bbox"]) >= 0.3:
                det["identity"] = best[1].label
                det["identity_status"] = best[1].status
        if start:
            frame = self._latest_frame()
            if frame is None:
                with self._lock:
                    self._busy = False
            else:
                snapshot = [dict(d) for d in detections]
                threading.Thread(
                    target=self._process, args=(sid, frame, snapshot, frame_shape, ts),
                    name="identity", daemon=True,
                ).start()
        return []

    def _process(self, sid: str, frame: np.ndarray, detections: list[dict],
                 frame_shape: tuple[int, int], ts: float) -> None:
        try:
            self._process_now(sid, frame, detections, frame_shape, ts)
        finally:
            with self._lock:
                self._busy = False

    def process_now(self, sid: str, frame: np.ndarray, detections: list[dict],
                    frame_shape: tuple[int, int], ts: float) -> list[Assignment]:
        """Synchronous version of one background step (tests, tools)."""
        return self._process_now(sid, frame, detections, frame_shape, ts)

    def _process_now(self, sid, frame, detections, frame_shape, ts) -> list[Assignment]:
        h, w = frame_shape
        memory = self._memory
        if memory is not None and not memory.is_walking(sid):
            return []
        wanted = [d for d in detections if d["class"] not in EXCLUDED_CLASSES and d["class"] not in vocabulary.WIDE]
        if not wanted:
            return []
        crops = []
        for d in wanted:
            x1, y1, x2, y2 = d["bbox"]
            pad_x, pad_y = 0.1 * (x2 - x1), 0.1 * (y2 - y1)
            xa, ya = int(max(0, x1 - pad_x)), int(max(0, y1 - pad_y))
            xb, yb = int(min(w, x2 + pad_x)), int(min(h, y2 + pad_y))
            crops.append(frame[ya:yb, xa:xb, ::-1].copy())  # BGR -> RGB
        embeddings = self._embed(crops)
        if not embeddings:
            return []
        classes = [d["class"] for d in detections]
        observations = []
        for d, emb in zip(wanted, embeddings, strict=True):
            x1, y1, x2, y2 = d["bbox"]
            others = frozenset(c for c in classes if c != d["class"])
            pos = sp.position_of({**d, "frame_w": w, "frame_h": h}, cls=d["class"])
            observations.append(Observation(
                cls=d["class"], embedding=np.asarray(emb, dtype=np.float32),
                center=(((x1 + x2) / 2) / w, ((y1 + y2) / 2) / h), neighbours=others,
                side=pos["side"], distance=pos["distance"],
            ))
        tracker = memory.tracker(sid) if memory is not None else None
        if tracker is None:
            with self._lock:
                tracker = self._trackers.setdefault(sid, self._tracker_factory())
        assignments = tracker.update(observations, ts)
        if memory is not None:
            memory.record(sid, assignments, observations, ts)
        with self._lock:
            self._labelled = [(d["bbox"], a) for d, a in zip(wanted, assignments, strict=True)]
        return assignments

    def identities(self, session_id: str) -> list[dict[str, Any]]:
        tracker = self._memory.tracker(session_id) if self._memory is not None else None
        if tracker is None:
            with self._lock:
                tracker = self._trackers.get(session_id)
        return tracker.identities() if tracker is not None else []
