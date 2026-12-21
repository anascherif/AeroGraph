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

EXCLUDED_CLASSES = frozenset({"person"})


@dataclass(frozen=True)
class Observation:
    cls: str
    embedding: np.ndarray
    # Normalised (x, y) centre in the frame, 0..1.
    center: tuple[float, float]
    neighbours: frozenset = frozenset()


@dataclass(frozen=True)
class Assignment:
    label: str
    # "confirmed", "provisional" (seen once), "ambiguous" or "excluded".
    status: str
    track_id: Optional[int] = None


@dataclass
class _Track:
    track_id: int
    cls: str
    number: int
    bank: list[np.ndarray]
    first_seen: float
    last_seen: float
    last_center: tuple[float, float]
    hits: int = 1
    neighbours: Counter = field(default_factory=Counter)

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
    ) -> None:
        # Starting points for CLIP RN50 crops; tune with AEROGRAPH_REID_* if
        # objects split into two identities (lower) or merge (raise).
        self.new_threshold = new_threshold
        self.ambiguity_margin = ambiguity_margin
        self.context_weight = context_weight
        self.confirm_hits = confirm_hits
        self.bank_size = bank_size
        self._tracks: list[_Track] = []
        self._ids = itertools.count(1)
        self._numbers: Counter = Counter()

    def _score(self, obs: Observation, track: _Track) -> float:
        appearance = max(float(np.dot(obs.embedding, e)) for e in track.bank)
        known = set(track.neighbours)
        if not obs.neighbours or not known:
            return appearance
        overlap = len(obs.neighbours & known) / len(obs.neighbours | known)
        return appearance + self.context_weight * overlap

    def _status(self, track: _Track) -> str:
        return "confirmed" if track.hits >= self.confirm_hits else "provisional"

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
                [[self._score(observations[i], t) for t in tracks] for i in idxs]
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
                    out[i] = Assignment(track.label, self._status(track), track.track_id)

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
                "last_center": list(t.last_center),
                "seen_with": [name for name, _ in t.neighbours.most_common(3)],
            }
            for t in self._tracks
        ]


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
    ) -> None:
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
        if not sid:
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
        wanted = [d for d in detections if d["class"] not in EXCLUDED_CLASSES]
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
            observations.append(Observation(
                cls=d["class"], embedding=np.asarray(emb, dtype=np.float32),
                center=(((x1 + x2) / 2) / w, ((y1 + y2) / 2) / h), neighbours=others,
            ))
        with self._lock:
            tracker = self._trackers.setdefault(sid, self._tracker_factory())
        assignments = tracker.update(observations, ts)
        with self._lock:
            self._labelled = [(d["bbox"], a) for d, a in zip(wanted, assignments, strict=True)]
        return assignments

    def identities(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            tracker = self._trackers.get(session_id)
        return tracker.identities() if tracker is not None else []
