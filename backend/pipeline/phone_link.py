"""Events from the laptop to the phone, carried on the camera push socket.

Anything that should be spoken or felt on the phone (walk started, "You're in
the kitchen", what changed, obstacle warnings, what is nearby for the sonar)
is published here and sent after the next frame's ack, or within 200 ms when
no frame comes. Bounded: if the phone is away, old events are dropped.
"""

from __future__ import annotations

import collections
import threading
from typing import Any

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.identity import EXCLUDED_CLASSES

NEARBY_MAX_ITEMS = 3


class PhoneLink:
    def __init__(self, maxlen: int = 32) -> None:
        self._events: collections.deque[dict[str, Any]] = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._connections = 0

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._events.append(event)

    def drain(self) -> list[dict[str, Any]]:
        with self._lock:
            events = list(self._events)
            self._events.clear()
        return events

    def attach(self) -> None:
        with self._lock:
            self._connections += 1

    def detach(self) -> None:
        with self._lock:
            self._connections = max(0, self._connections - 1)

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._connections > 0


def nearby_items(detections: list[dict[str, Any]], frame_w: float, frame_h: float) -> list[dict[str, str]]:
    """The closest few objects (never people), for the phone's sonar."""
    items = []
    for det in detections:
        if det.get("class") in EXCLUDED_CLASSES:
            continue
        pos = sp.position_of({**det, "frame_w": frame_w, "frame_h": frame_h}, cls=det["class"])
        items.append((sp.band_rank(pos["distance"]), {
            "class": det["class"], "side": pos["side"], "distance": pos["distance"],
        }))
    items.sort(key=lambda it: it[0])
    return [item for _, item in items[:NEARBY_MAX_ITEMS]]


phone_link = PhoneLink()
