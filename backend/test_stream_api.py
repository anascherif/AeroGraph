"""WebSocket stream endpoint behaviour with a fake camera."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.api.stream import router
from backend.pipeline import registry
from backend.pipeline.camera_stream import CameraStream
from backend.pipeline.spatial_graph import SpatialGraph
from backend.test_camera_stream import FakeCapture


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "detector", None)
    monkeypatch.setattr(registry, "keyframe_index", None)
    monkeypatch.setattr(registry, "safety_monitor", None)
    monkeypatch.setattr(registry, "spatial_graph", SpatialGraph(sessions_dir=tmp_path))
    monkeypatch.setattr(
        registry, "camera_stream", CameraStream(capture_factory=lambda _s: FakeCapture(), fps=0)
    )
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as c:
        yield c
    registry.camera_stream.shutdown()


def _close_code(client: TestClient, path: str) -> int:
    with client.websocket_connect(path) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    return exc.value.code


def test_unknown_session_closes_with_4004(client) -> None:
    assert _close_code(client, "/v1/session/session_nope/stream") == 4004


def test_stopped_session_cannot_rebind_camera(client) -> None:
    sg = registry.spatial_graph
    live = sg.start_session("kitchen")["session_id"]
    registry.camera_stream.set_session(live)
    old = sg.start_session("hall")["session_id"]
    sg.stop_session(old)

    assert _close_code(client, f"/v1/session/{old}/stream") == 4009
    assert registry.camera_stream.session_id == live


def test_active_session_streams_frames_with_jpeg(client) -> None:
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    with client.websocket_connect(f"/v1/session/{sid}/stream?include_frame=true") as ws:
        status = ws.receive_json()
        assert status["type"] == "status" and status["session_id"] == sid
        assert status["camera"] in ("starting", "connected")
        msg = ws.receive_json()
        while msg["type"] != "frame":
            msg = ws.receive_json()
        assert msg["frame_shape"] == [48, 64]
        assert msg["frame_b64"]
    assert registry.camera_stream.session_id == sid


def test_camera_failure_is_reported_then_socket_closes(client, monkeypatch) -> None:
    monkeypatch.setattr(
        registry,
        "camera_stream",
        CameraStream(capture_factory=lambda _s: FakeCapture(opened=False), fps=0),
    )
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    with client.websocket_connect(f"/v1/session/{sid}/stream") as ws:
        assert ws.receive_json()["type"] == "status"
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == "camera_unavailable"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1011


def test_late_subscriber_learns_the_camera_is_down(client, monkeypatch) -> None:
    from backend.test_camera_stream import _wait_until

    cam = CameraStream(capture_factory=lambda _s: FakeCapture(opened=False), fps=0,
                       reopen_backoff_s=(0.01, 0.02))
    monkeypatch.setattr(registry, "camera_stream", cam)
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    assert cam.start_recording(sid)
    assert _wait_until(lambda: cam.camera_state == "reconnecting")
    with client.websocket_connect(f"/v1/session/{sid}/stream") as ws:
        status = ws.receive_json()
        assert status["type"] == "status" and status["camera"] == "reconnecting"
    cam.shutdown()
