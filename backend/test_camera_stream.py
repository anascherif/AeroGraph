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
from backend.pipeline.camera_stream import CameraStream, FrameResult, SubscriberQueue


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


def _next_of(q: queue.Queue, predicate, timeout: float = 10.0):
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
        # A frame already on its way may still carry the observer's event.
        _next_of(q, lambda i: isinstance(i, FrameResult) and "events" not in i.to_message())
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
    q = SubscriberQueue(maxsize=2)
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

    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        assert cam.start_recording(sid)
        sg.stop_session(sid)  # stopped while the camera is still bound to it
        result = cam.process_frame(np.zeros((48, 64, 3), dtype=np.uint8))
        assert result.frame_shape == (48, 64)
        assert cam.get_live_snapshot()["session_id"] == sid
    finally:
        cam.shutdown()


def test_stopped_session_cannot_be_bound_or_recorded(tmp_path) -> None:
    from backend.pipeline.spatial_graph import SpatialGraph

    sg = SpatialGraph(sessions_dir=tmp_path)
    registry.spatial_graph = sg
    sid = sg.start_session("room")["session_id"]
    sg.stop_session(sid)

    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    assert cam.subscribe_to_session(sid) is None
    assert not cam.start_recording(sid)
    assert cam.subscriber_count == 0
    assert cam.session_id == "" and not cam.recording and not cam.is_running


def test_stop_race_never_leaves_recording_on(tmp_path) -> None:
    """A stream client joining while the session stops cannot keep it on."""
    from backend.pipeline.spatial_graph import SpatialGraph

    sg = SpatialGraph(sessions_dir=tmp_path)
    registry.spatial_graph = sg
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        for _ in range(50):
            sid = sg.start_session("room")["session_id"]
            assert cam.start_recording(sid)
            barrier = threading.Barrier(2)
            joined: list = []

            def bind() -> None:
                barrier.wait()
                joined.append(cam.subscribe_to_session(sid))

            def stop() -> None:
                barrier.wait()
                sg.stop_session(sid)
                remaining = sg.active_session_ids()
                cam.stop_recording(sid, next_session_id=remaining[0] if remaining else "")

            threads = [threading.Thread(target=bind), threading.Thread(target=stop)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert not cam.recording and cam.session_id == ""
            # Refused outright, or joined and then ended by the stop.
            assert cam.subscriber_count == 0
            if joined[0] is not None:
                _, q = joined[0]
                end = _next_of(q, lambda i: isinstance(i, dict) and i["type"] == "error")
                assert end["code"] == "session_stopped"
    finally:
        cam.shutdown()


def test_slow_client_never_loses_announcements() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    q = SubscriberQueue(maxsize=2)
    cam._subscribers[0] = q
    frame = np.zeros((4, 4, 3), dtype=np.uint8)

    def result(i: int, events: list[dict]) -> FrameResult:
        return FrameResult(timestamp=float(i), frame_shape=(4, 4), detections=[],
                           roll=i, frame=frame, events=events)

    shared = result(0, [{"type": "announce", "text": "Chair ahead"}])
    cam._broadcast(shared)
    cam._broadcast({"type": "camera", "state": "reconnecting"})
    for i in range(1, 6):
        cam._broadcast(result(i, [{"type": "announce", "text": f"a{i}"}] if i == 2 else []))
    cam._broadcast({"type": "camera", "state": "connected"})
    cam._broadcast(result(9, []))

    items = []
    while not q.empty():
        items.append(q.get_nowait())
    texts = [e["text"] for it in items if isinstance(it, FrameResult) for e in it.events]
    assert texts == ["Chair ahead", "a2"]
    states = [it["state"] for it in items if isinstance(it, dict)]
    # Control events are dropped only when nothing else is queued.
    assert states == ["connected"]
    # The frame other subscribers share is never modified.
    assert shared.events == [{"type": "announce", "text": "Chair ahead"}]


def test_camera_state_is_connected_only_once_frames_flow() -> None:
    gate = threading.Event()

    class SlowCapture(FakeCapture):
        def read(self):
            gate.wait(2.0)
            return super().read()

    cam = CameraStream(capture_factory=lambda _src: SlowCapture(), fps=0)
    sub, q = cam.subscribe()
    try:
        assert cam.camera_state == "starting"
        assert cam.is_running and not cam.frames_flowing
        gate.set()
        _next_of(q, lambda i: isinstance(i, dict) and i.get("state") == "connected")
        assert cam.camera_state == "connected" and cam.frames_flowing
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()


def test_recording_camera_that_never_opens_reports_reconnecting() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(opened=False), fps=0,
                       reopen_backoff_s=(0.01, 0.02))
    try:
        assert cam.start_recording("session_a")
        assert _wait_until(lambda: cam.camera_state == "reconnecting")
        assert cam.is_running and not cam.frames_flowing
    finally:
        cam.shutdown()


def test_latest_frame_is_cleared_when_the_loop_stops() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    sub, q = cam.subscribe()
    _next_of(q, lambda i: isinstance(i, FrameResult))
    assert cam.get_live_snapshot() is not None
    cam.unsubscribe(sub)
    assert _wait_until(lambda: not cam.is_running)
    cam.shutdown()
    assert cam.get_live_snapshot() is None


def test_a_failing_frame_does_not_end_recording(monkeypatch) -> None:
    calls = {"n": 0}
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    real_process = cam.process_frame

    def flaky_process(frame, ts=None):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("one bad frame")
        return real_process(frame, ts)

    monkeypatch.setattr(cam, "process_frame", flaky_process)
    try:
        assert cam.start_recording("session_a")
        assert _wait_until(lambda: calls["n"] > 10)
        assert cam.is_running and cam.recording
    finally:
        cam.shutdown()


def test_crashed_loop_restarts_while_recording(monkeypatch) -> None:
    from backend.pipeline import camera_stream as cs

    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    real_wait = cs._LatestFrameReader.wait_for_frame
    state = {"crashed": False}

    def crash_once(self, after_seq, timeout):
        if not state["crashed"] and after_seq >= 2:
            state["crashed"] = True
            raise RuntimeError("reader broke")
        return real_wait(self, after_seq, timeout)

    monkeypatch.setattr(cs._LatestFrameReader, "wait_for_frame", crash_once)
    try:
        assert cam.start_recording("session_a")
        assert _wait_until(lambda: state["crashed"])
        sub, q = cam.subscribe()
        _next_of(q, lambda i: isinstance(i, FrameResult))
        assert cam.recording and cam.is_running
        cam.unsubscribe(sub)
    finally:
        cam.shutdown()
    assert FakeCapture.open_now == 0


def test_a_viewer_who_joins_while_a_crashed_loop_winds_down_gets_frames(monkeypatch) -> None:
    from backend.pipeline import camera_stream as cs

    winding_down, let_go = threading.Event(), threading.Event()
    real_wait, real_join = cs._LatestFrameReader.wait_for_frame, cs._LatestFrameReader.join
    crashed = []

    def crash_once(self, after_seq, timeout):
        if not crashed:
            crashed.append(self)
            raise RuntimeError("reader broke")
        return real_wait(self, after_seq, timeout)

    def slow_join(self, timeout=None):
        if crashed and self is crashed[0]:
            winding_down.set()
            assert let_go.wait(5)
        real_join(self, timeout)

    monkeypatch.setattr(cs._LatestFrameReader, "wait_for_frame", crash_once)
    monkeypatch.setattr(cs._LatestFrameReader, "join", slow_join)
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        assert cam.start_recording("session_a")
        assert winding_down.wait(5)
        _, q = cam.subscribe()
        let_go.set()
        _next_of(q, lambda i: isinstance(i, FrameResult), timeout=3.0)
    finally:
        let_go.set()
        cam.shutdown()


# ---------------------------------------------------------------------------
# Recording keeps the camera running without any subscriber
# ---------------------------------------------------------------------------
def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class _SafetySpy:
    def __init__(self) -> None:
        self.frames = 0

    def observe(self, frame, detections, ts) -> None:
        self.frames += 1


def test_recording_runs_the_camera_with_no_subscribers(tmp_path, monkeypatch) -> None:
    from backend.pipeline.spatial_graph import SpatialGraph

    sg = SpatialGraph(sessions_dir=tmp_path)
    spy = _SafetySpy()
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "safety_monitor", spy)
    sid = sg.start_session("hall")["session_id"]

    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        cam.start_recording(sid)
        assert cam.recording and cam.session_id == sid
        # The safety monitor sees frames even though nobody is watching.
        assert _wait_until(lambda: spy.frames >= 3)
        assert cam.is_running and cam.subscriber_count == 0

        # A dashboard joining and leaving does not stop the camera.
        sub, q = cam.subscribe()
        _next_of(q, lambda i: isinstance(i, FrameResult))
        cam.unsubscribe(sub)
        seen = spy.frames
        assert _wait_until(lambda: spy.frames > seen + 2)
        assert cam.is_running

        cam.stop_recording(sid)
        assert not cam.recording and cam.session_id == ""
        assert _wait_until(lambda: not cam.is_running)
    finally:
        cam.shutdown()
    assert FakeCapture.max_open == 1
    assert FakeCapture.open_now == 0


def test_stop_recording_keeps_streaming_for_raw_taps() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        cam.start_recording("session_a")
        sub, q = cam.subscribe()
        cam.stop_recording("session_a")
        assert cam.is_running
        _next_of(q, lambda i: isinstance(i, FrameResult))
        cam.unsubscribe(sub)
        assert _wait_until(lambda: not cam.is_running)
    finally:
        cam.shutdown()
    assert FakeCapture.max_open == 1


def test_stop_recording_switches_to_the_next_session_or_ignores_others() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        cam.start_recording("session_a")
        cam.start_recording("session_b")
        # Not the bound session, and session_b still records: no change.
        cam.stop_recording("session_a", next_session_id="session_b")
        assert cam.session_id == "session_b" and cam.recording
        cam.stop_recording("session_b", next_session_id="session_a")
        assert cam.session_id == "session_a" and cam.recording
        assert cam.is_running
    finally:
        cam.shutdown()
    assert not cam.recording
    assert FakeCapture.max_open == 1
    assert FakeCapture.open_now == 0


def test_recording_keeps_retrying_a_camera_that_is_not_up_yet() -> None:
    attempts: list[FakeCapture] = []

    def factory(_src):
        cap = FakeCapture(opened=len(attempts) >= 3)
        attempts.append(cap)
        return cap

    cam = CameraStream(capture_factory=factory, fps=0, reopen_backoff_s=(0.01, 0.02))
    try:
        cam.start_recording("session_a")
        sub, q = cam.subscribe()
        _next_of(q, lambda i: isinstance(i, FrameResult))
        assert len(attempts) >= 4
        assert cam.last_error == ""
        cam.unsubscribe(sub)
    finally:
        cam.shutdown()
    assert FakeCapture.open_now == 0


def test_start_listeners_run_on_every_loop_start() -> None:
    starts: list[str] = []
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    remove = cam.add_start_listener(lambda: starts.append(threading.current_thread().name))
    cam.add_start_listener(lambda: (_ for _ in ()).throw(RuntimeError("ignored")))
    try:
        for expected in (1, 2):
            sub, q = cam.subscribe()
            # A frame from the previous loop may still arrive, so wait for
            # the listener rather than for a frame.
            assert _wait_until(lambda: len(starts) == expected)
            _next_of(q, lambda i: isinstance(i, FrameResult))
            cam.unsubscribe(sub)
            assert _wait_until(lambda: not cam.is_running)
        assert set(starts) == {"camera-detection"}
        remove()
        sub, q = cam.subscribe()
        _next_of(q, lambda i: isinstance(i, FrameResult))
        time.sleep(0.05)
        cam.unsubscribe(sub)
        assert len(starts) == 2
    finally:
        cam.shutdown()


def test_shutdown_stops_a_recording_camera() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    cam.start_recording("session_a")
    assert _wait_until(lambda: FakeCapture.open_now == 1)
    cam.shutdown()
    assert not cam.is_running and not cam.recording
    assert FakeCapture.open_now == 0


# ---------------------------------------------------------------------------
# Stopping a session ends the streams watching it
# ---------------------------------------------------------------------------
def _drain_until_error(q: queue.Queue, timeout: float = 3.0) -> dict:
    return _next_of(q, lambda i: isinstance(i, dict) and i.get("type") == "error", timeout)


def test_stopping_a_session_ends_its_streams_and_stops_the_camera() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        assert cam.start_recording("session_a")
        sub, q = cam.subscribe_to_session("session_a")
        _next_of(q, lambda i: isinstance(i, FrameResult))

        # The WebSocket handler has not unsubscribed yet: the camera must
        # stop anyway, and the client is told why.
        cam.stop_recording("session_a")
        assert cam.subscriber_count == 0
        assert _wait_until(lambda: not cam.is_running)
        assert not cam.frames_flowing
        end = _drain_until_error(q)
        assert end == {
            "type": "error",
            "code": "session_stopped",
            "detail": "This session was stopped.",
        }
        # Nothing follows the final error.
        cam._broadcast({"type": "camera", "state": "connected"})
        assert q.empty()
        cam.unsubscribe(sub)  # the handler's own clean-up is harmless
    finally:
        cam.shutdown()
    assert FakeCapture.open_now == 0


def test_stopping_one_session_keeps_streams_of_another() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    try:
        cam.start_recording("session_a")
        cam.start_recording("session_b")
        _, qa = cam.subscribe_to_session("session_a")
        sub_b, qb = cam.subscribe_to_session("session_b")

        cam.stop_recording("session_a", next_session_id="session_b")
        assert _drain_until_error(qa)["code"] == "session_stopped"
        assert cam.subscriber_count == 1 and cam.session_id == "session_b"
        while not qb.empty():
            qb.get_nowait()
        assert isinstance(_next_of(qb, lambda i: True), (FrameResult, dict))
        assert cam.is_running

        cam.stop_recording("session_b")
        assert _drain_until_error(qb)["code"] == "session_stopped"
        assert _wait_until(lambda: not cam.is_running)
        cam.unsubscribe(sub_b)
    finally:
        cam.shutdown()


def test_stopping_a_session_ends_streams_even_without_a_camera() -> None:
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(opened=False), fps=0,
                       reopen_backoff_s=(0.01, 0.02))
    try:
        assert cam.start_recording("session_a")
        _, q = cam.subscribe_to_session("session_a")
        assert _wait_until(lambda: cam.camera_state == "reconnecting")
        cam.stop_recording("session_a")
        assert _drain_until_error(q)["code"] == "session_stopped"
        assert _wait_until(lambda: not cam.is_running)
    finally:
        cam.shutdown()


def test_an_error_is_never_dropped_from_a_full_queue() -> None:
    q = SubscriberQueue(maxsize=2)
    for state in ("a", "b"):
        q.offer({"type": "camera", "state": state})
    q.offer({"type": "error", "code": "session_stopped", "detail": ""})
    q.offer({"type": "camera", "state": "late"})
    q.offer(FrameResult(timestamp=0.0, frame_shape=(4, 4), detections=[], roll=0,
                        frame=np.zeros((4, 4, 3), dtype=np.uint8)))
    items = [q.get_nowait(), q.get_nowait()]
    assert items[-1]["type"] == "error"
    assert q.empty()


# ---------------------------------------------------------------------------
# Video file sources loop instead of reconnecting
# ---------------------------------------------------------------------------
class FakeFileCapture(FakeCapture):
    """A short video file: ``length`` frames, then end of file until rewound."""

    def __init__(self, length: int = 5, fps: float = 200.0) -> None:
        super().__init__()
        self.length = length
        self.fps = fps
        self.pos = 0
        self.rewinds = 0
        self.reads = 0

    def get(self, prop) -> float:
        return self.fps if prop == cv2.CAP_PROP_FPS else 0.0

    def set(self, prop, value) -> bool:
        if prop == cv2.CAP_PROP_POS_FRAMES:
            self.pos = int(value)
            self.rewinds += 1
        return True

    def read(self):
        self.reads += 1
        if self.pos >= self.length:
            return False, None
        self.pos += 1
        return True, np.full((48, 64, 3), self.pos, dtype=np.uint8)


def test_video_file_source_loops_without_reconnecting(tmp_path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"not decoded by the fake")
    captures: list[FakeFileCapture] = []

    def factory(src):
        assert src == str(video)
        cap = FakeFileCapture(length=5, fps=200.0)
        captures.append(cap)
        return cap

    cam = CameraStream(str(video), capture_factory=factory, fps=0, max_read_failures=2,
                       reopen_backoff_s=(0.01, 0.02))
    sub, q = cam.subscribe()
    try:
        assert _wait_until(lambda: captures and captures[0].rewinds >= 3)
        states = []
        while not q.empty():
            item = q.get_nowait()
            if isinstance(item, dict):
                states.append(item.get("state"))
        assert "reconnecting" not in states
        assert len(captures) == 1  # rewound in place, never reopened
        assert cam.camera_state == "connected"
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()


def test_video_file_is_played_at_its_own_frame_rate(tmp_path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"x")
    cap = FakeFileCapture(length=1000, fps=20.0)
    cam = CameraStream(str(video), capture_factory=lambda _s: cap, fps=0)
    sub, _ = cam.subscribe()
    try:
        assert _wait_until(lambda: cap.reads > 0)
        start = cap.reads
        time.sleep(0.5)
        # About 10 frames in 0.5 s at 20 fps, not hundreds.
        assert 5 <= cap.reads - start <= 16
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()


def test_file_source_detection_and_fallback_fps(tmp_path) -> None:
    from backend.pipeline.camera_stream import file_playback_fps, is_file_source

    video = tmp_path / "clip.avi"
    video.write_bytes(b"x")
    assert is_file_source(str(video))
    assert not is_file_source(0)
    assert not is_file_source("http://192.168.1.20:8080/video")
    assert not is_file_source(str(tmp_path / "missing.avi"))
    assert not is_file_source(str(tmp_path))  # a directory is not a video

    class NoFps:
        def __init__(self, fps):
            self.fps = fps

        def get(self, _prop):
            return self.fps

    assert file_playback_fps(NoFps(25.0)) == 25.0
    assert file_playback_fps(NoFps(0.0)) == 15.0
    assert file_playback_fps(NoFps(float("nan"))) == 15.0
    assert file_playback_fps(NoFps(10_000.0)) == 15.0


def test_an_empty_video_file_is_retried_like_a_dropped_camera(tmp_path) -> None:
    video = tmp_path / "empty.mp4"
    video.write_bytes(b"x")
    captures: list[FakeFileCapture] = []

    def factory(_src):
        cap = FakeFileCapture(length=0)
        captures.append(cap)
        return cap

    cam = CameraStream(str(video), capture_factory=factory, fps=0, max_read_failures=3,
                       reopen_backoff_s=(0.01, 0.02))
    sub, q = cam.subscribe()
    try:
        _next_of(q, lambda i: isinstance(i, dict) and i.get("state") == "reconnecting")
        assert _wait_until(lambda: len(captures) >= 2)
    finally:
        cam.unsubscribe(sub)
        cam.shutdown()
