"""Your own things: "remember this as my keys", then "where are my keys?".

Teaching stores CLIP embeddings of the middle of a few frames while the
object is held up to the camera. While walking, once a second, the frame's
3x3 tiles and the detector's boxes are compared with every taught object; a
match in 2 of the last 3 checks counts as a sighting (time, place, side),
so one lucky tile never sends the person to the wrong room.
"""

from __future__ import annotations

import collections
import threading
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.identity import EXCLUDED_CLASSES
from backend.pipeline.memory_store import MemoryStore, PersonalSighting

HISTORY = 3
NEEDED = 2


def normalise_name(name: str) -> str:
    return " ".join(name.strip().lower().split())


def _centre_crop(frame: np.ndarray) -> np.ndarray:
    h, w = frame.shape[:2]
    return frame[h // 4: h - h // 4, w // 4: w - w // 4]


class PersonalObjects:
    def __init__(
        self,
        store: MemoryStore,
        encode_crops: Callable[[list[np.ndarray]], list[np.ndarray]],
        threshold: float = 0.80,
    ) -> None:
        self._store = store
        self._encode = encode_crops
        self._threshold = threshold
        self._lock = threading.Lock()
        self._history: dict[str, collections.deque[bool]] = {}
        self._seen: set[str] = set()
        self._boxes: dict[str, tuple[list[float], float]] = {}

    def teach(self, name: str, frames_rgb: list[np.ndarray],
              boxes: Optional[list[list[float]]] = None) -> int:
        """Learn it from ``boxes``, one for each picture, or from the middle of each."""
        name = normalise_name(name)
        if not name or not frames_rgb:
            return 0
        if boxes is None:
            crops = [_centre_crop(f) for f in frames_rgb]
        else:
            crops = [f[max(0, int(y1)):int(y2), max(0, int(x1)):int(x2)]
                     for f, (x1, y1, x2, y2) in zip(frames_rgb, boxes, strict=True)]
            crops = [c for c in crops if min(c.shape[:2]) >= 8]
        vecs = self._encode(crops) if crops else []
        if not vecs:
            return 0
        pid = self._store.personal_id(name, create=True)
        self._store.add_personal_embeddings(pid, vecs)
        return len(vecs)

    def names(self) -> list[str]:
        return self._store.personal_names()

    def forget(self, name: str) -> bool:
        name = normalise_name(name)
        with self._lock:
            self._history.pop(name, None)
            self._seen.discard(name)
            self._boxes.pop(name, None)
        return self._store.delete_personal(name)

    def last_seen(self, name: str) -> Optional[PersonalSighting]:
        return self._store.last_personal_sighting(normalise_name(name))

    def last_box(self, name: str) -> Optional[tuple[list[float], float]]:
        """(box, time) of the latest match; a ninth of the frame when only a tile matched."""
        with self._lock:
            return self._boxes.get(name)

    def scan(self, frame_rgb: np.ndarray, detections: list[dict[str, Any]],
             session_id: str, place: str, ts: float) -> list[str]:
        taught = {n: self._store.personal_embeddings(self._store.personal_id(n)) for n in self.names()}
        taught = {n: np.stack(v) for n, v in taught.items() if v}
        if not taught:
            return []
        h, w = frame_rgb.shape[:2]
        boxes = [
            [w * c / 3, h * r / 3, w * (c + 1) / 3, h * (r + 1) / 3] for r in range(3) for c in range(3)
        ]
        boxes += [d["bbox"] for d in detections if d.get("class") not in EXCLUDED_CLASSES]
        crops = [frame_rgb[int(y1):int(y2), int(x1):int(x2)] for x1, y1, x2, y2 in boxes]
        keep = [i for i, c in enumerate(crops) if min(c.shape[:2]) >= 8]
        vecs = self._encode([crops[i] for i in keep])
        if not vecs:
            return []
        cand = np.stack(vecs)
        newly: list[str] = []
        for name, bank in taught.items():
            sims = (cand @ bank.T).max(axis=1)
            best = int(np.argmax(sims))
            hit = float(sims[best]) >= self._threshold
            with self._lock:
                hist = self._history.setdefault(name, collections.deque(maxlen=HISTORY))
                hist.append(hit)
                seen = sum(hist) >= NEEDED
                was_seen = name in self._seen
                (self._seen.add if seen else self._seen.discard)(name)
            if seen and hit:
                x1, y1, x2, y2 = boxes[keep[best]]
                with self._lock:
                    self._boxes[name] = ([x1, y1, x2, y2], ts)
                cx = ((x1 + x2) / 2) / w
                distance = "" if keep[best] < 9 else sp.distance_band([x1, y1, x2, y2], w, h, "")
                self._store.add_personal_sighting(
                    self._store.personal_id(name), session_id, place, ts, sp.side(cx), distance
                )
            if seen and not was_seen:
                newly.append(name)
        return newly
