"""App wiring: startup without heavy packages, auth on every router, the
recording-driven camera, hazard announcements in frame events, CORS and a
/health that leaks nothing."""

from __future__ import annotations

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import config
from backend.pipeline import registry, tts_engine
from backend.pipeline.camera_stream import CameraStream
from backend.test_camera_stream import FakeCapture

TOKEN = "integration-token-0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class ChairDetector:
    """Always sees a chair filling the middle of the frame."""

    def detect(self, frame):
        h, w = frame.shape[:2]
        return [{
            "class": "chair",
            "confidence": 0.9,
            "bbox": [w * 0.3, h * 0.1, w * 0.7, h * 0.99],
            "centroid": [w * 0.5, h * 0.55],
        }]


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    from backend import main

    monkeypatch.setattr(main, "ensure_dirs", lambda: None)
    monkeypatch.setattr(main, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(main, "_init_safety", lambda: None)
    # Where ultralytics and the model are installed, startup would otherwise
    # replace the test's detector with the real YOLO model.
    monkeypatch.setattr(main, "_init_detector", lambda: None)
    monkeypatch.setattr(main, "_init_second_look", lambda: None)
    monkeypatch.setattr(main, "_start_speech_model_loader", lambda: None)
    monkeypatch.setattr(main, "_load_identity_model", lambda: None)
    monkeypatch.setattr(main, "MEMORY_DB_PATH", tmp_path / "memory.sqlite3")
    monkeypatch.setattr(main, "VISUAL_SEARCH_ENABLED", False)
    monkeypatch.setattr(main, "DEPTH_ENABLED", False)
    for name in ("spatial_graph", "detector", "keyframe_index", "safety_monitor"):
        monkeypatch.setattr(registry, name, None)
    cam = CameraStream(capture_factory=lambda _src: FakeCapture(), fps=0)
    monkeypatch.setattr(registry, "camera_stream", cam)
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    FakeCapture.open_now = 0
    FakeCapture.max_open = 0
    yield main, cam
    cam.shutdown()


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_app_starts_and_reports_health(app_env) -> None:
    main, _ = app_env
    with TestClient(main.app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["spatial_graph_ready"] is True
        assert body["visual_search_status"].startswith("disabled")
        assert body["camera_streaming"] is False

        started = client.post("/v1/session/start", json={"location_name": "kitchen"})
        assert started.status_code == 200
        sessions = client.get("/v1/sessions").json()["sessions"]
        assert sessions[0]["session_id"] == started.json()["session_id"]


def test_health_is_open_and_leaks_no_secrets(app_env, monkeypatch) -> None:
    main, _ = app_env
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", TOKEN)
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123456789:telegram-secret-value-abcdefghij")
    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_SECRET", "bridge-secret-value")
    with TestClient(main.app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        for secret in (TOKEN, "telegram-secret-value", "bridge-secret-value", "sessions"):
            assert secret not in r.text
        assert all(isinstance(v, (bool, str)) for v in r.json().values())


def test_every_router_requires_the_token_when_set(app_env, monkeypatch) -> None:
    main, _ = app_env
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", TOKEN)
    with TestClient(main.app) as client:
        for method, path, kwargs in [
            ("get", "/v1/sessions", {}),
            ("post", "/v1/session/start", {"json": {"location_name": "x"}}),
            ("post", "/v1/query", {"json": {"question": "where is my cup"}}),
            ("post", "/v1/diff/compare", {"json": {"reference_session_id": "a",
                                                   "current_session_id": "b"}}),
            ("get", "/v1/session/session_x/snapshot", {}),
            ("get", "/v1/safety/contacts", {}),
        ]:
            r = getattr(client, method)(path, **kwargs)
            assert r.status_code == 401, path
        assert client.get("/v1/sessions", headers=AUTH).status_code == 200
        # The token is never accepted from the URL.
        assert client.get(f"/v1/sessions?token={TOKEN}").status_code == 401


def test_stream_websocket_auth_contract(app_env, monkeypatch) -> None:
    main, _ = app_env
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", TOKEN)
    with TestClient(main.app) as client:
        sid = client.post(
            "/v1/session/start", json={"location_name": "hall"}, headers=AUTH
        ).json()["session_id"]
        path = f"/v1/session/{sid}/stream"

        for url, kwargs in [
            (path, {}),
            (path, {"subprotocols": ["aerograph", "auth.wrong"]}),
            (f"{path}?token={TOKEN}", {}),
        ]:
            with client.websocket_connect(url, **kwargs) as ws:
                with pytest.raises(WebSocketDisconnect) as exc:
                    ws.receive_json()
            assert exc.value.code == 4401, url

        with client.websocket_connect(path, subprotocols=["aerograph", f"auth.{TOKEN}"]) as ws:
            assert ws.accepted_subprotocol == "aerograph"
            assert ws.receive_json()["type"] == "status"
            msg = ws.receive_json()
            while msg["type"] == "camera":  # state change racing the first frame
                msg = ws.receive_json()
            assert msg["type"] == "frame"


def test_camera_runs_while_a_session_records(app_env) -> None:
    main, cam = app_env
    with TestClient(main.app) as client:
        a = client.post("/v1/session/start", json={"location_name": "kitchen"}).json()
        assert cam.recording and cam.session_id == a["session_id"]
        # Frames flow with no WebSocket client connected.
        assert _wait_until(lambda: cam.get_live_snapshot() is not None)
        assert cam.subscriber_count == 0
        assert client.get("/health").json()["camera_streaming"] is True

        b = client.post("/v1/session/start", json={"location_name": "hall"}).json()
        assert cam.session_id == b["session_id"]
        # Stopping the newest session hands the camera back to the other one.
        assert client.post(f"/v1/session/{b['session_id']}/stop").status_code == 200
        assert cam.session_id == a["session_id"] and cam.recording

        assert client.post(f"/v1/session/{a['session_id']}/stop").status_code == 200
        assert not cam.recording
        assert _wait_until(lambda: not cam.is_running)
        assert client.get("/health").json()["camera_streaming"] is False
    assert FakeCapture.max_open == 1
    assert FakeCapture.open_now == 0


def test_bad_session_ids_are_rejected(app_env) -> None:
    main, _ = app_env
    with TestClient(main.app) as client:
        assert client.post("/v1/session/bad.id/stop").status_code == 400
        assert client.get("/v1/session/a%20b/objects").status_code == 400


@pytest.mark.parametrize("server_speech", [False, True])
def test_hazard_announcements_reach_frame_events(app_env, monkeypatch, server_speech) -> None:
    main, _ = app_env
    monkeypatch.setattr(registry, "detector", ChairDetector())
    monkeypatch.setattr(main, "SERVER_SPEECH", server_speech)
    spoken: list = []
    monkeypatch.setattr(
        tts_engine, "speak_async", lambda text, priority=False: spoken.append((text, priority))
    )
    with TestClient(main.app) as client:
        sid = client.post("/v1/session/start", json={"location_name": "hall"}).json()["session_id"]
        with client.websocket_connect(
            f"/v1/session/{sid}/stream", subprotocols=["aerograph"]
        ) as ws:
            assert ws.receive_json()["type"] == "status"
            events: list = []
            for _ in range(300):
                msg = ws.receive_json()
                if msg.get("type") == "frame" and msg.get("events"):
                    events = msg["events"]
                    break
    assert events, "no announce event arrived"
    event = events[0]
    assert event["type"] == "announce"
    assert event["class"] == "chair"
    assert event["priority"] == "high"
    assert event["text"] == "Chair ahead, within reach"
    assert (event["distance"], event["side"], event["clock"]) == ("within_reach", "ahead", 12)
    assert isinstance(event["timestamp"], float)
    if server_speech:
        assert (event["text"], "hazard") in spoken
    else:
        assert spoken == []


def test_cors_allows_only_configured_origins(app_env) -> None:
    main, _ = app_env
    with TestClient(main.app) as client:
        ok = client.options("/v1/sessions", headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        })
        assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
        assert "access-control-allow-credentials" not in ok.headers
        bad = client.options("/v1/sessions", headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        })
        assert "access-control-allow-origin" not in bad.headers


def test_csv_env_parsing(monkeypatch) -> None:
    monkeypatch.setenv("AEROGRAPH_TEST_ORIGINS", " http://phone.local:3000 ,http://10.0.0.5:3000,")
    assert config._csv_env("AEROGRAPH_TEST_ORIGINS", "x") == [
        "http://phone.local:3000",
        "http://10.0.0.5:3000",
    ]
    monkeypatch.delenv("AEROGRAPH_TEST_ORIGINS")
    assert config._csv_env("AEROGRAPH_TEST_ORIGINS", "a,b") == ["a", "b"]


def test_shutdown_stops_sessions_and_startup_closes_abandoned_ones(app_env, tmp_path) -> None:
    import json

    from backend.pipeline.spatial_graph import SpatialGraph

    main, _ = app_env
    # A session a killed server left recording.
    crashed = SpatialGraph(sessions_dir=tmp_path).start_session("attic")["session_id"]
    with TestClient(main.app) as client:
        by_id = {s["session_id"]: s for s in client.get("/v1/sessions").json()["sessions"]}
        assert by_id[crashed]["stopped_at"] is not None
        sid = client.post("/v1/session/start", json={"location_name": "kitchen"}).json()[
            "session_id"]
    saved = json.loads((tmp_path / f"{sid}.json").read_text())
    assert saved["stopped_at"] is not None


def test_chroma_ready_is_false_without_visual_search(app_env) -> None:
    main, _ = app_env
    with TestClient(main.app) as client:
        assert client.get("/health").json()["chroma_ready"] is False


def test_startup_deletes_sessions_past_the_retention_period(app_env, tmp_path, monkeypatch) -> None:
    import json

    main, _ = app_env
    monkeypatch.setattr(main, "RETENTION_DAYS", 7.0)
    ended = time.time() - 30 * 86_400
    (tmp_path / "session_old0000").with_suffix(".json").write_text(json.dumps({
        "session_id": "session_old0000", "location_name": "hall",
        "started_at": ended - 60, "stopped_at": ended, "scenes": [],
    }))
    with TestClient(main.app) as client:
        assert _wait_until(lambda: client.get("/v1/sessions").json()["sessions"] == [])


class _BrokenGraph:
    def __getattr__(self, name):
        raise RuntimeError("disk on fire")


def test_server_errors_keep_cors_headers_and_hide_details(app_env) -> None:
    main, _ = app_env
    with TestClient(main.app, raise_server_exceptions=False) as client:
        graph = registry.spatial_graph
        registry.spatial_graph = _BrokenGraph()
        try:
            res = client.get("/v1/sessions", headers={"Origin": "http://localhost:3000"})
        finally:
            registry.spatial_graph = graph
    assert res.status_code == 500
    # Without the header the browser reports a CORS error instead of the 500.
    assert res.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "disk on fire" not in res.text
    assert res.json()["detail"]


def test_identity_memory_starts_with_the_fingerprint_model(app_env, monkeypatch) -> None:
    main, _cam = app_env

    class FakeFingerprints:
        model_name = "dino-fake"

        def embed(self, crops):
            return []

    monkeypatch.setattr(main, "_load_identity_model", lambda: FakeFingerprints())
    with TestClient(main.app):
        assert registry.memory_store is not None
        assert _wait_until(lambda: registry.object_memory is not None)
        assert registry.object_memory.model_name == "dino-fake"
        assert registry.identity_worker is not None
    assert registry.object_memory is None and registry.identity_worker is None


class _ObserverCam:
    def __init__(self) -> None:
        self.observers = []

    def register_observer(self, fn):
        self.observers.append(fn)
        return lambda: self.observers.remove(fn)

    def add_start_listener(self, fn):
        return lambda: None


def test_phone_gets_warnings_and_what_is_nearby(monkeypatch) -> None:
    from backend import main
    from backend.pipeline import phone_camera, phone_link

    link = phone_link.PhoneLink()
    monkeypatch.setattr(phone_link, "phone_link", link)
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    cam = _ObserverCam()
    cam.latest_frame = lambda: None
    main._attach_hazard_announcer(cam)
    main._attach_phone_link(cam)
    chair = [{"class": "chair", "confidence": 0.9, "bbox": [200, 60, 440, 479], "centroid": [320, 270]}]
    for fn in cam.observers:
        fn(chair, (480, 640), 10.0)
    events = link.drain()
    assert [e["type"] for e in events].count("announce") == 1
    nearby = [e for e in events if e["type"] == "nearby"]
    assert nearby and nearby[0]["items"][0]["class"] == "chair"
    for fn in cam.observers:
        fn(chair, (480, 640), 10.2)
    assert [e for e in link.drain() if e["type"] == "nearby"] == []


def test_phone_source_starts_automatic_walks(app_env, monkeypatch) -> None:
    from backend.pipeline import phone_camera

    main, _cam = app_env
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    with TestClient(main.app):
        assert registry.auto_walk is not None
    assert registry.auto_walk is None


def test_personal_scanner_looks_for_taught_things_while_walking(tmp_path, monkeypatch) -> None:
    from backend import main
    from backend.pipeline.memory_store import MemoryStore
    from backend.pipeline.spatial_graph import SpatialGraph

    scanned = []

    class FakeIndex:
        def encode_crops(self, crops):
            return []

    class FakePersonal:
        def scan(self, frame, detections, sid, place, ts):
            scanned.append((sid, place, frame.shape))
            return []

    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("kitchen")["session_id"]

    class Cam:
        session_id = sid

        def latest_frame(self):
            return np.zeros((48, 64, 3), dtype=np.uint8)

        def get_live_snapshot(self):
            return {"detections": []}

    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", FakeIndex())
    monkeypatch.setattr(registry, "memory_store", MemoryStore(tmp_path / "m.sqlite3"))
    monkeypatch.setattr(registry, "personal_objects", None)
    monkeypatch.setattr(main, "PersonalObjects", lambda store, enc, threshold: FakePersonal())
    stop = main._start_personal_scanner(Cam(), interval_s=0.05)
    try:
        assert _wait_until(lambda: scanned)
    finally:
        stop()
    assert scanned[0] == (sid, "kitchen", (48, 64, 3))
    assert registry.personal_objects is None


def test_the_phone_gets_a_guide_and_a_failed_depth_model_is_survived(app_env, monkeypatch) -> None:
    from backend.pipeline import depth, hands

    main, _ = app_env

    def broken(*_):
        raise RuntimeError("offline")

    monkeypatch.setattr(main, "DEPTH_ENABLED", True)
    monkeypatch.setattr(depth, "load_estimator", broken)
    monkeypatch.setattr(hands, "load_hand_finder", broken)
    with TestClient(main.app):
        assert registry.guide is None
    monkeypatch.setattr(config, "CAMERA_SOURCE", "phone")
    with TestClient(main.app):
        assert registry.guide is not None and not registry.guide.active
    assert registry.guide is None
