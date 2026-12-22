"""Measures an obstacle before the phone warns about it.

The announcer judges distance by size in the picture, so a big chair across
the room sounds close. The depth model takes about half a second, too long
for the camera's thread, so the check runs on its own.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import depth as dp
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.guide import steps_phrase
from backend.pipeline.hazard_announcer import VEHICLE_CLASSES

logger = logging.getLogger("aerograph.hazards")

FAR_M = 2.6
URGENT_M = 1.3


class HazardCheck:
    def __init__(
        self,
        estimate: Callable[[], Optional[dp.Estimate]],
        frame: Callable[[], Optional[np.ndarray]],
        publish: Callable[[dict[str, Any]], Any],
        withdraw: Callable[[str, float], None],
        *,
        threaded: bool = True,
    ) -> None:
        self._estimate = estimate
        self._frame = frame
        self._publish = publish
        self._withdraw = withdraw
        self._threaded = threaded

    def submit(self, event: dict[str, Any], shape: tuple[int, int]) -> None:
        bbox = event.get("bbox")
        event = {k: v for k, v in event.items() if k != "bbox"}
        estimate = self._estimate()
        frame = self._frame() if estimate is not None and bbox else None
        if frame is None or event["class"] in VEHICLE_CLASSES:
            self._publish(event)
        elif self._threaded:
            threading.Thread(target=self._measure, args=(estimate, frame, bbox, shape, event),
                             name="hazard-check", daemon=True).start()
        else:
            self._measure(estimate, frame, bbox, shape, event)

    def _measure(self, estimate: dp.Estimate, frame: np.ndarray, bbox: list[float],
                 shape: tuple[int, int], event: dict[str, Any]) -> None:
        h, w = shape
        try:
            metres = dp.distance_in(estimate(frame[:, :, ::-1]), bbox, w, h)
        except Exception:
            logger.warning("Could not measure an obstacle; warning by its size", exc_info=True)
            metres = None
        if metres is None:
            self._publish(event)
        elif metres > FAR_M:
            self._withdraw(event["class"], event["timestamp"])
        else:
            what = event["text"].rsplit(", ", 1)[0]
            urgent = metres <= URGENT_M and event["side"] == sp.AHEAD
            self._publish({**event, "text": f"{what}, {steps_phrase(metres)}",
                           "priority": "high" if urgent else "normal"})
