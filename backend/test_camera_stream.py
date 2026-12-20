"""CameraStream lifecycle, reconnect and fan-out tests using a fake capture."""

from __future__ import annotations

import base64
import queue
import threading
import time

import cv2
import numpy as np
import pytest

from backend.pipeline import registry
from backend.pipeline.camera_stream import CameraStream, FrameResult


class FakeCapture:
    """Stands in for cv2.VideoCapture. Tracks how many are open at once."""

    lock = threading.Lock()
    open_now = 0
    max_open = 0

    def __init__(self, *, opened: bool = True, frames_before_failure: int | None = None,
                 value: int = 0) -> None:
        self._opened = opened
        self._remaining = frames_before_failure
        self._value = value
        self.released = False
        if opened:
            with FakeCapture.lock:
                FakeCapture.open_now += 1
                FakeCapture.max_open = max(FakeCapture.max_open, FakeCapture.open_now)

    def isOpened(self) -> bool:
        return self._opened

    def set(self, *_args) -> bool:
        return True

    def read(self):
        time.sleep(0.005)
        if self._remaining is not None:
            if self._remaining <= 0:
                return False, None
            self._remaining -= 1
        return True, np.full((48, 64, 3), self._value, dtype=np.uint8)

    def release(self) -> None:
        if self._opened and not self.released:
            with FakeCapture.lock:
                FakeCapture.open_now -= 1
        self.released = True


@pytest.fixture(autouse=True)
def _isolate_registry(monkeypatch):
    monkeypatch.setattr(registry, "detector", None)
    monkeypatch.setattr(registry, "spatial_graph", None)
    monkeypatch.setattr(registry, "keyframe_index", None)
    monkeypatch.setattr(registry, "safety_monitor", None)
    FakeCapture.open_now = 0
    FakeCapture.max_open = 0


def _get(q: queue.Queue, timeout: float = 2.0):
    return q.get(timeout=timeout)


def _next_of(q: queue.Queue, predicate, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = q.get(timeout=0.1)
        except queue.Empty:
            continue
        if predicate(item):
            return item
    raise AssertionError("expected item never arrived")


def test_unavailable_camera_sends_error_and_stops() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(opened=False), fps=0)
    sub, q = cam.subscribe()
    item = _get(q)
    assert item["type"] == "error"
    assert item["code"] == "camera_unavailable"
    time.sleep(0.05)
    assert not cam.is_running
    assert "Could not open camera" in cam.last_error
    cam.unsubscribe(sub)


def test_frames_are_broadcast_with_observer_events() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    seen = []

    def observer(dets, shape, ts):
        seen.append(shape)
        return [{"type": "hazard", "label": "test"}]

    def broken_observer(dets, shape, ts):
        raise ValueError("boom")

    cam.register_observer(broken_observer)
    unregister = cam.register_observer(observer)
    sub, q = cam.subscribe()
    try:
        item = _next_of(q, lambda i: isinstance(i, FrameResult))
        msg = item.to_message()
        assert msg["type"] == "frame"
        assert msg["frame_shape"] == [48, 64]
        assert msg["events"] == [{"type": "hazard", "label": "test"}]
        assert seen and seen[0] == (48, 64)

        unregister()
        while not q.empty():
            q.get_nowait()
        item = _next_of(q, lambda i: isinstance(i, FrameResult))
        assert "events" not in item.to_message()
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()


def test_reconnects_after_repeated_empty_reads() -> None:
    captures: list[FakeCapture] = []

    def factory(_src):
        # First capture dies after 3 frames; the next one is healthy.
        cap = FakeCapture(frames_before_failure=3 if not captures else None)
        captures.append(cap)
        return cap

    cam = CameraStream(
        capture_factory=factory, fps=0, max_read_failures=3, reopen_backoff_s=(0.01, 0.05)
    )
    sub, q = cam.subscribe()
    try:
        _next_of(q, lambda i: isinstance(i, dict) and i.get("state") == "reconnecting")
        _next_of(q, lambda i: isinstance(i, dict) and i.get("state") == "connected")
        _next_of(q, lambda i: isinstance(i, FrameResult))
        assert len(captures) >= 2
        assert captures[0].released
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()


def test_unsubscribe_does_not_block_and_restart_never_double_opens() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    for _ in range(10):
        sub, q = cam.subscribe()
        _next_of(q, lambda i: isinstance(i, FrameResult))
        t0 = time.perf_counter()
        cam.unsubscribe(sub)
        assert time.perf_counter() - t0 < 0.05
    cam.shutdown()
    assert FakeCapture.max_open == 1
    assert FakeCapture.open_now == 0


def test_concurrent_subscribers_share_one_loop() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    subs = []
    lock = threading.Lock()

    def join():
        s = cam.subscribe()
        with lock:
            subs.append(s)

    threads = [threading.Thread(target=join) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        for _, q in subs:
            _next_of(q, lambda i: isinstance(i, FrameResult))
        assert FakeCapture.max_open == 1
    finally:
        for sub, _ in subs:
            cam.unsubscribe(sub)
        cam.shutdown()
    assert not cam.is_running


def test_jpeg_is_encoded_from_the_matching_frame() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    white = np.full((48, 64, 3), 255, dtype=np.uint8)
    black = np.zeros((48, 64, 3), dtype=np.uint8)
    first = cam.process_frame(white, ts=1.0)
    cam.process_frame(black, ts=2.0)  # becomes the "latest" frame

    decoded = cv2.imdecode(
        np.frombuffer(base64.b64decode(first.jpeg_b64()), np.uint8), cv2.IMREAD_COLOR
    )
    assert decoded.shape == (48, 64, 3)
    assert decoded.mean() > 200  # still the white frame, not the newer black one
    assert first.jpeg_b64() is first.jpeg_b64()  # encoded once


def test_full_queue_drops_oldest_and_keeps_errors() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    q: queue.Queue = queue.Queue(maxsize=2)
    cam._subscribers[0] = q
    for i in range(5):
        cam._broadcast({"type": "camera", "state": str(i)})
    cam._broadcast({"type": "error", "code": "x", "detail": ""})
    items = [q.get_nowait(), q.get_nowait()]
    assert items[0]["state"] == "4"
    assert items[1]["type"] == "error"


def test_stopped_session_does_not_break_the_loop(tmp_path) -> None:
    from backend.pipeline.spatial_graph import SpatialGraph

    sg = SpatialGraph(sessions_dir=tmp_path)
    registry.spatial_graph = sg
    sid = sg.start_session("room")["session_id"]
    sg.stop_session(sid)

    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    cam.set_session(sid)
    result = cam.process_frame(np.zeros((48, 64, 3), dtype=np.uint8))
    assert result.frame_shape == (48, 64)
    assert cam.get_live_snapshot()["session_id"] == sid
