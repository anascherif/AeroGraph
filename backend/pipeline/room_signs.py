"""Which room this is, from the things in it: a fridge and an oven are a kitchen.

It works on the first visit, when there are no earlier pictures to compare
with. One sure sign, near and seen for a moment, is enough; things of two
rooms at once (a bed seen past an open door) name none.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any, Optional

from backend.pipeline import spatial_phrasing as sp

SIGNS: dict[str, dict[str, int]] = {
    "kitchen": {"refrigerator": 2, "oven": 2, "stove": 2, "microwave": 1, "dishwasher": 1, "toaster": 1},
    "bathroom": {"toilet": 2, "bathtub": 2},
    "bedroom": {"bed": 2},
    "living room": {"couch": 1, "tv": 1},
}
_ROOM_OF = {cls: (room, weight) for room, signs in SIGNS.items() for cls, weight in signs.items()}
ENOUGH = 2
MIN_CONFIDENCE = 0.55
WINDOW_S = 4.0
MIN_LOOKS = 5
MIN_SPAN_S = 1.5
# After the person named the room, its things say nothing new until they were out of sight this long.
OUT_OF_SIGHT_S = 20.0


class RoomSigns:
    def __init__(self) -> None:
        self._looks: dict[str, deque[float]] = defaultdict(deque)
        self._last: dict[str, float] = {}
        self._overruled: set[str] = set()

    def update(self, detections: list[dict[str, Any]], shape: tuple[int, int], now: float) -> Optional[str]:
        h, w = shape
        for cls in {d["class"] for d in detections
                    if d["class"] in _ROOM_OF and d.get("confidence", 0.0) >= MIN_CONFIDENCE
                    and sp.distance_band(d["bbox"], w, h, d["class"]) != sp.FAR}:
            room = _ROOM_OF[cls][0]
            if now - self._last.get(room, now) > OUT_OF_SIGHT_S:
                self._overruled.discard(room)
            self._last[room] = now
            self._looks[cls].append(now)

        scores: dict[str, int] = defaultdict(int)
        for cls, looks in self._looks.items():
            while looks and now - looks[0] > WINDOW_S:
                looks.popleft()
            if len(looks) >= MIN_LOOKS and looks[-1] - looks[0] >= MIN_SPAN_S:
                room, weight = _ROOM_OF[cls]
                scores[room] += weight
        if len(scores) != 1:
            return None
        [(room, score)] = scores.items()
        return room if score >= ENOUGH and room not in self._overruled else None

    def told(self, now: float) -> None:
        """The person said where they are: they know better than the things in view."""
        self._overruled |= {room for room, seen in self._last.items() if now - seen <= OUT_OF_SIGHT_S}
