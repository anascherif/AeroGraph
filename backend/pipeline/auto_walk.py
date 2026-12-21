"""Walks that start and stop by themselves (CAMERA_SOURCE=phone).

The first frame from the phone starts a walk; two minutes without frames end
it. A short drop (Wi-Fi, screen briefly off) continues the same walk. The
person never starts or names a "session": the place is recognised or told
("I'm in the kitchen") and the walk is renamed then.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline.phone_link import PhoneLink

logger = logging.getLogger("aerograph.auto_walk")

UNKNOWN_PLACE = "Unknown place"
RECORDING_FPS = 6.0


class AutoWalk:
    def __init__(
        self,
        spatial_graph: Any,
        camera: Any,
        object_memory: Callable[[], Any],
        link: PhoneLink,
        *,
        idle_stop_s: float = 120.0,
        clock: Callable[[], float] = time.time,
        record_dir: Optional[Path] = None,
    ) -> None:
        self._sg = spatial_graph
        self._camera = camera
        self._memory = object_memory
        self._link = link
        self._idle_stop_s = idle_stop_s
        self._clock = clock
        self._record_dir = record_dir
        self._writer: Any = None
        self._lock = threading.RLock()
        self._session_id = ""
        self._place = ""
        self._pending_place = ""
        self._last_frame = 0.0

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def place(self) -> str:
        with self._lock:
            return self._place

    def on_frame(self, ts: float, frame: Optional[np.ndarray] = None) -> None:
        with self._lock:
            self._last_frame = ts
            if not self._session_id:
                self._start(ts)
            if frame is not None and self._record_dir is not None:
                self._record(frame)

    def _start(self, ts: float) -> None:
        place = self._pending_place
        self._pending_place = ""
        manifest = self._sg.start_session(place or UNKNOWN_PLACE)
        self._session_id = manifest["session_id"]
        self._place = place
        self._camera.start_recording(self._session_id)
        self._link.publish({"type": "walk", "state": "started", "session_id": self._session_id})
        if place:
            self._begin_memory()
        logger.info("Walk started: %s", self._session_id)

    def tick(self, now: Optional[float] = None) -> None:
        now = self._clock() if now is None else now
        with self._lock:
            if not self._session_id:
                return
            if now - self._last_frame > self._idle_stop_s:
                self._end()
                return
            self._begin_memory()

    def _begin_memory(self) -> None:
        memory = self._memory()
        if memory is not None and self._place and not memory.is_walking(self._session_id):
            memory.begin_walk(self._session_id, self._place)

    def _end(self) -> None:
        sid = self._session_id
        self._sg.stop_session(sid)
        others = [s for s in self._sg.active_session_ids() if s != sid]
        self._camera.stop_recording(sid, next_session_id=others[0] if others else "")
        memory = self._memory()
        if memory is not None:
            memory.end_walk(sid)
        if self._writer is not None:
            self._writer.release()
            self._writer = None
        self._session_id = ""
        self._place = ""
        self._link.publish({"type": "walk", "state": "ended", "session_id": sid})
        logger.info("Walk ended after no frames: %s", sid)

    def set_place(self, name: str, *, how: str = "told") -> None:
        name = name.strip()
        if not name:
            return
        with self._lock:
            if not self._session_id:
                self._pending_place = name
                return
            if name == self._place:
                return
            self._sg.rename_session(self._session_id, name)
            memory = self._memory()
            if memory is not None and memory.is_walking(self._session_id):
                memory.end_walk(self._session_id)
            self._place = name
            self._begin_memory()
        self._link.publish({"type": "place", "name": name, "how": how})

    def stop(self) -> None:
        with self._lock:
            if self._session_id:
                self._end()

    def _record(self, frame: np.ndarray) -> None:
        import cv2

        if self._writer is None:
            self._record_dir.mkdir(parents=True, exist_ok=True)
            h, w = frame.shape[:2]
            path = self._record_dir / f"{self._session_id}.mp4"
            self._writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), RECORDING_FPS, (w, h))
            logger.warning("Recording this walk's frames to %s (AEROGRAPH_RECORD_WALK=1)", path)
        self._writer.write(frame)
