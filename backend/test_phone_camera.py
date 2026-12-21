"""The phone's own camera: frames pushed over a WebSocket feed the normal
detection loop, as if the phone were any other camera."""
from __future__ import annotations

import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.pipeline import phone_camera, registry
from backend.pipeline.camera_stream import CameraStream
from backend.test_main_app import ChairDetector, app_env  # noqa: F401


def _jpeg(w: int = 320, h: int = 240) -> bytes:
    img = np.full((h, w, 3), 120, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_a_pushed_frame_is_read_like_a_camera_frame() -> None:
    frames = phone_camera.PushedFrames(read_timeout_s=0.05)
    assert frames.isOpened()
    assert frames.push(_jpeg(320, 240))
    ok, frame = frames.read()
    assert ok and frame.shape == (240, 320, 3)


def test_no_new_frame_reads_as_a_failed_read() -> None:
    frames = phone_camera.PushedFrames(read_timeout_s=0.05)
    frames.push(_jpeg())
    frames.read()
    t0 = time.monotonic()
    ok, frame = frames.read()
    assert (ok, frame) == (False, None)
    assert time.monotonic() - t0 < 0.5


@pytest.mark.parametrize("data", [b"", b"not a jpeg", b"\xff\xd8" + b"\x00" * 100])
def test_garbage_is_refused(data) -> None:
    frames = phone_camera.PushedFrames(read_timeout_s=0.01)
    assert not frames.push(data)
    assert frames.read() == (False, None)


def test_oversized_frames_are_refused() -> None:
    frames = phone_camera.PushedFrames(read_timeout_s=0.01, max_bytes=1000)
    assert not frames.push(_jpeg(640, 480) + b"\x00" * 2000)


def test_the_camera_loop_records_what_the_phone_sees(tmp_path) -> None:
    from backend.pipeline.spatial_graph import SpatialGraph

    frames = phone_camera.PushedFrames(read_timeout_s=0.05)
    sg = SpatialGraph(sessions_dir=tmp_path)
    old = (registry.detector, registry.spatial_graph)
    registry.detector, registry.spatial_graph = ChairDetector(), sg
    cam = CameraStream(capture_factory=lambda _src: frames, fps=0)
    try:
        sid = sg.start_session("hallway")["session_id"]
        cam.start_recording(sid)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not sg.get_objects(sid):
            frames.push(_jpeg())
            time.sleep(0.05)
        assert "chair" in {o.get("class") or o.get("class_name") or o.get("name") for o in sg.get_objects(sid)}
    finally:
        cam.shutdown()
        registry.detector, registry.spatial_graph = old


def test_phone_source_uses_the_shared_pushed_frames() -> None:
    cam = CameraStream(source="phone")
    assert cam._open_capture() is phone_camera.phone_frames


def _next(ws, kind: str) -> dict:
    """The next message of one type; walk and nearby events may come between."""
    while True:
        msg = ws.receive_json()
        if msg["type"] == kind:
            return msg


def test_push_socket_feeds_frames_and_acknowledges_each(app_env, monkeypatch) -> None:  # noqa: F811
    main, _ = app_env
    frames = phone_camera.PushedFrames(read_timeout_s=0.05)
    monkeypatch.setattr(phone_camera, "phone_frames", frames)
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    with TestClient(main.app) as client, client.websocket_connect("/v1/camera/push") as ws:
        ws.send_bytes(_jpeg())
        assert _next(ws, "ack") == {"type": "ack", "ok": True}
        ws.send_bytes(b"junk")
        assert _next(ws, "ack") == {"type": "ack", "ok": False}
    ok, frame = frames.read()
    assert ok and frame.shape == (240, 320, 3)


def test_push_socket_is_closed_when_the_phone_is_not_the_camera(app_env, monkeypatch) -> None:  # noqa: F811
    main, _ = app_env
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: False)
    with TestClient(main.app) as client, client.websocket_connect("/v1/camera/push") as ws:
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 4409


def test_push_socket_sends_events_after_the_ack(app_env, monkeypatch) -> None:  # noqa: F811
    from backend.pipeline import phone_link

    main, _ = app_env
    link = phone_link.PhoneLink()
    monkeypatch.setattr(phone_link, "phone_link", link)
    monkeypatch.setattr(phone_camera, "phone_frames", phone_camera.PushedFrames(read_timeout_s=0.05))
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    with TestClient(main.app) as client, client.websocket_connect("/v1/camera/push") as ws:
        link.publish({"type": "place", "name": "kitchen", "how": "recognised"})
        ws.send_bytes(_jpeg())
        assert _next(ws, "ack") == {"type": "ack", "ok": True}
        assert _next(ws, "place") == {"type": "place", "name": "kitchen", "how": "recognised"}
        link.publish({"type": "changes", "text": "Your cup moved."})
        assert _next(ws, "changes") == {"type": "changes", "text": "Your cup moved."}
        assert link.connected
    assert not link.connected


def test_capture_frames_takes_new_frames_over_time() -> None:
    import threading

    frames = phone_camera.PushedFrames(read_timeout_s=0.05)
    stop = threading.Event()

    def pusher():
        while not stop.is_set():
            frames.push(_jpeg())
            time.sleep(0.02)

    threading.Thread(target=pusher, daemon=True).start()
    try:
        t0 = time.monotonic()
        got = frames.capture_frames(n=5, over_s=0.5)
        elapsed = time.monotonic() - t0
    finally:
        stop.set()
    assert len(got) == 5 and all(f.shape == (240, 320, 3) for f in got)
    assert 0.35 <= elapsed <= 2.0
    assert phone_camera.PushedFrames(read_timeout_s=0.01).capture_frames(n=3, over_s=0.1) == []
