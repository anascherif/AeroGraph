"""The phone's own camera as AeroGraph's camera (CAMERA_SOURCE=phone).

The phone page sends JPEG frames over ``/v1/camera/push``; this object hands
them to the camera loop through the same ``read()`` interface as an OpenCV
capture, so detection, recording and the safety monitor work unchanged.
No extra app on the phone: the browser takes the pictures.
"""

from __future__ import annotations

import threading
from typing import Optional

import cv2
import numpy as np

from backend import config

MAX_FRAME_BYTES = 2 * 1024 * 1024
# The camera loop counts a failed read as a dropped frame; it reconnects after
# CAMERA_MAX_READ_FAILURES of them, which then reads as "camera reconnecting".
READ_TIMEOUT_S = 0.25


def phone_source_configured() -> bool:
    return str(config.CAMERA_SOURCE).strip().lower() == "phone"


class PushedFrames:
    """Latest-wins frame slot with an OpenCV ``VideoCapture``-like face."""

    def __init__(self, *, read_timeout_s: float = READ_TIMEOUT_S, max_bytes: int = MAX_FRAME_BYTES) -> None:
        self._cond = threading.Condition()
        self._frame: Optional[np.ndarray] = None
        self._seq = 0
        self._read_seq = 0
        self._timeout = read_timeout_s
        self._max_bytes = max_bytes

    def push(self, data: bytes) -> bool:
        """Decode one JPEG and make it the newest frame. False if it is not one."""
        if not data or len(data) > self._max_bytes:
            return False
        frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None or frame.size == 0:
            return False
        with self._cond:
            self._frame = frame
            self._seq += 1
            self._cond.notify_all()
        return True

    def latest(self) -> Optional[np.ndarray]:
        with self._cond:
            return self._frame

    def capture_frames(self, n: int = 5, over_s: float = 2.0) -> list[np.ndarray]:
        """``n`` new frames spread over about ``over_s`` seconds ([] if none arrive)."""
        import time

        gap = over_s / max(1, n)
        out: list[np.ndarray] = []
        seen = self._seq
        deadline = time.monotonic() + over_s + 2.0
        while len(out) < n and time.monotonic() < deadline:
            with self._cond:
                if not self._cond.wait_for(lambda s=seen: self._seq > s, timeout=self._timeout):
                    if not out:
                        return []
                    continue
                seen = self._seq
                out.append(self._frame.copy())
            if len(out) < n:
                time.sleep(gap)
        return out

    def read(self) -> tuple[bool, Optional[np.ndarray]]:
        with self._cond:
            if not self._cond.wait_for(lambda: self._seq > self._read_seq, timeout=self._timeout):
                return False, None
            self._read_seq = self._seq
            return True, self._frame

    def isOpened(self) -> bool:  # noqa: N802 - OpenCV's name
        return True

    def set(self, *_args) -> bool:
        return False

    def release(self) -> None:
        # Shared by every camera loop: the phone keeps pushing across restarts.
        pass


phone_frames = PushedFrames()
