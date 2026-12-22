"""Request guards: cross-origin writes and WebSockets, body size, API docs,
and the safety API contract that depends on them (incident-bound cancel,
follow-up, 503 without speech-to-text)."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI, File, Request, UploadFile, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import config, security
from backend.pipeline.safety_monitor import SafetyState
from backend.test_main_app import app_env  # noqa: F401  (fixture)
from backend.test_safety import api, last_incident, resolved, wait_for  # noqa: F401  (fixture)

ALLOWED = "http://localhost:3000"
EVIL = "https://evil.example"


@pytest.fixture()
def guarded(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(config, "CORS_ORIGINS", [ALLOWED])
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    app = FastAPI()

    @app.get("/thing")
    def get_thing() -> dict:
        return {"ok": True}

    @app.post("/thing")
    def post_thing() -> dict:
        return {"ok": True}

    @app.post("/raw")
    async def raw(request: Request) -> dict:
        return {"size": len(await request.body())}

    @app.post("/upload")
    async def upload(file: UploadFile = File(...)) -> dict:
        return {"size": len(await file.read())}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_json({"hello": True})
        await socket.close()

    app.add_middleware(security.OriginGuardMiddleware)
    app.add_middleware(security.BodySizeLimitMiddleware, max_bytes=1024)
    return TestClient(app, base_url="http://127.0.0.1:8000")


# ---------------------------------------------------------------------------
# Origins
# ---------------------------------------------------------------------------
def test_cross_origin_writes_are_refused(guarded: TestClient) -> None:
    r = guarded.post("/thing", headers={"Origin": EVIL})
    assert r.status_code == 403 and r.json() == {"detail": "Origin not allowed"}
    assert guarded.post("/thing", headers={"Origin": "null"}).status_code == 403


@pytest.mark.parametrize("origin", [ALLOWED, ALLOWED + "/", "HTTP://LOCALHOST:3000",
                                    "http://127.0.0.1:8000", None])
def test_allowed_and_missing_origins_pass(guarded: TestClient, origin: str | None) -> None:
    headers = {"Origin": origin} if origin else {}
    assert guarded.post("/thing", headers=headers).status_code == 200


def test_cross_origin_reads_are_left_to_cors(guarded: TestClient) -> None:
    assert guarded.get("/thing", headers={"Origin": EVIL}).status_code == 200


def test_cross_origin_websockets_are_closed_with_4403(guarded: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect) as exc:
        with guarded.websocket_connect("/ws", headers={"Origin": EVIL}) as ws:
            ws.receive_json()
    assert exc.value.code == security.WS_ORIGIN_REFUSED == 4403
    with guarded.websocket_connect("/ws", headers={"Origin": ALLOWED}) as ws:
        assert ws.receive_json() == {"hello": True}
    with guarded.websocket_connect("/ws") as ws:  # native client: no Origin
        assert ws.receive_json() == {"hello": True}


# ---------------------------------------------------------------------------
# Body size
# ---------------------------------------------------------------------------
def test_declared_oversized_body_is_refused_before_reading(guarded: TestClient) -> None:
    r = guarded.post("/upload", files={"file": ("a.bin", b"x" * 4096)})
    assert r.status_code == 413 and "too large" in r.json()["detail"]


def test_chunked_oversized_body_is_cut_off(guarded: TestClient) -> None:
    def chunks():
        for _ in range(8):
            yield b"y" * 512

    r = guarded.post("/raw", content=chunks())
    assert r.status_code == 413 and "too large" in r.json()["detail"]


def test_small_bodies_pass(guarded: TestClient) -> None:
    r = guarded.post("/upload", files={"file": ("a.bin", b"x" * 100)})
    assert r.status_code == 200 and r.json() == {"size": 100}


def test_max_body_bytes_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEROGRAPH_MAX_BODY_BYTES", "2048")
    assert security.max_body_bytes() == 2048
    monkeypatch.setenv("AEROGRAPH_MAX_BODY_BYTES", "lots")
    assert security.max_body_bytes() == security.DEFAULT_MAX_BODY_BYTES
    monkeypatch.delenv("AEROGRAPH_MAX_BODY_BYTES")
    assert security.max_body_bytes() == 12 * 1024 * 1024


# ---------------------------------------------------------------------------
# The real app
# ---------------------------------------------------------------------------
def test_app_refuses_cross_origin_session_start_and_stream(app_env) -> None:  # noqa: F811
    main, _ = app_env
    with TestClient(main.app) as client:
        r = client.post("/v1/session/start", json={"location_name": "kitchen"},
                        headers={"Origin": EVIL})
        assert r.status_code == 403
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/v1/session/live/stream", headers={"Origin": EVIL}) as ws:
                ws.receive_json()
        assert exc.value.code == 4403


def test_app_hides_docs_only_when_a_token_is_set(app_env, monkeypatch) -> None:  # noqa: F811
    main, _ = app_env
    with TestClient(main.app) as client:
        assert client.get("/openapi.json").status_code == 200
        monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "t" * 32)
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path


def test_open_server_logs_a_warning(monkeypatch, caplog) -> None:
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    with caplog.at_level(logging.WARNING, logger="aerograph.security"):
        security.install_request_guards(FastAPI())
    assert any("AEROGRAPH_AUTH_TOKEN is not set" in r.message for r in caplog.records)
    caplog.clear()
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "kJ8-s0Qe_vN2xRt7bWq1")
    with caplog.at_level(logging.WARNING, logger="aerograph.security"):
        security.install_request_guards(FastAPI())
    assert not caplog.records


# ---------------------------------------------------------------------------
# Safety API contract
# ---------------------------------------------------------------------------
def test_cancel_is_bound_to_its_incident(api) -> None:  # noqa: F811
    client, sm, store = api
    assert client.post("/v1/safety/test_alert", json={}).status_code == 200
    current = sm.active_incident_id
    r = client.post("/v1/safety/cancel", json={"incident_id": "inc_old0000000"})
    assert r.status_code == 409 and r.json()["detail"] == "That safety check already ended"
    assert sm.state is SafetyState.CONFIRMING
    assert client.post("/v1/safety/cancel", json={"incident_id": "../x"}).status_code == 422
    r = client.post("/v1/safety/cancel", json={"incident_id": current})
    assert r.json() == {"cancelled": True, "state": "cooldown"}
    # A late second press for the same check gets the same clear answer.
    assert client.post("/v1/safety/cancel", json={"incident_id": current}).status_code == 409
    # Without an id (older clients) it still works and never errors.
    assert client.post("/v1/safety/cancel", json={}).json()["cancelled"] is False
    assert client.post("/v1/safety/cancel").status_code == 200


def test_voice_audio_is_503_without_speech_to_text(api, monkeypatch) -> None:  # noqa: F811
    client, sm, _ = api
    sm.trigger_test_alert()

    def broken(audio, mime_type=""):
        raise RuntimeError("Speech-to-text is unavailable (GROQ_API_KEY is not set)")

    monkeypatch.setattr(sm, "_stt_transcribe", broken)
    monkeypatch.setattr(sm, "_stt_takes_language", False)
    r = client.post("/v1/safety/voice_audio",
                    files={"audio": ("a.webm", b"\x1a" * 100, "audio/webm")})
    assert r.status_code == 503 and "I'm okay" in r.json()["detail"]
    assert sm.state is SafetyState.CONFIRMING


def test_all_clear_endpoint(api) -> None:  # noqa: F811
    client, sm, store = api
    assert client.post("/v1/safety/all_clear", json={}).status_code == 409
    sm._notifier_bus.follow_up_channels = lambda: {"telegram"}  # type: ignore[attr-defined]
    sm.trigger_test_alert()
    sm.push_heard_text("help")
    assert wait_for(resolved(store))
    incident_id = last_incident(store)["incident_id"]
    status = client.get("/v1/safety/status").json()
    assert status["follow_up"] == {"incident_id": incident_id, "pending": False,
                                   "available": True, "sent": False}
    assert client.post("/v1/safety/all_clear",
                       json={"incident_id": "inc_other000000"}).status_code == 409
    r = client.post("/v1/safety/all_clear", json={"incident_id": incident_id})
    assert r.status_code == 200 and r.json()["queued"] is True
    assert wait_for(lambda: "follow_up" in last_incident(store))
    assert last_incident(store)["follow_up"]["delivered"] == 1
    assert client.post("/v1/safety/all_clear", json={}).status_code == 409



# ---------------------------------------------------------------------------
# DNS rebinding: "same origin" only counts at a host that cannot be rebound
# ---------------------------------------------------------------------------
def test_own_origin_at_a_rebindable_host_is_refused(guarded: TestClient, monkeypatch) -> None:
    monkeypatch.delenv("AEROGRAPH_ALLOWED_HOSTS", raising=False)
    headers = {"Origin": "http://evil.example:8000", "Host": "evil.example:8000"}
    assert guarded.post("/thing", headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect) as exc:
        with guarded.websocket_connect("/ws", headers=headers) as ws:
            ws.receive_json()
    assert exc.value.code == security.WS_ORIGIN_REFUSED


@pytest.mark.parametrize("host", ["192.168.1.20:8000", "10.0.0.5:8000", "[::1]:8000",
                                  "localhost:8000", "app.localhost:8000"])
def test_own_origin_at_a_literal_ip_or_localhost_passes(guarded: TestClient, host: str) -> None:
    headers = {"Origin": f"http://{host}", "Host": host}
    assert guarded.post("/thing", headers=headers).status_code == 200


def test_allowed_hosts_extend_the_own_origin_rule(guarded: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("AEROGRAPH_ALLOWED_HOSTS", "laptop.local, other.lan:8000")
    for host in ("laptop.local:8000", "other.lan:8000"):
        headers = {"Origin": f"http://{host}", "Host": host}
        assert guarded.post("/thing", headers=headers).status_code == 200
    headers = {"Origin": "http://evil.example:8000", "Host": "evil.example:8000"}
    assert guarded.post("/thing", headers=headers).status_code == 403


def test_host_is_trusted() -> None:
    assert security.host_is_trusted("127.0.0.1:8000")
    assert security.host_is_trusted("[fe80::1]")
    assert not security.host_is_trusted("127.0.0.1.evil.example")
    assert not security.host_is_trusted("")


# ---------------------------------------------------------------------------
# Who says the safety prompts
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("raw", "expected"), [("", True), ("1", True), ("off", False),
                                               ("false", False), ("0", False)])
def test_health_reports_safety_server_speech(app_env, monkeypatch, raw, expected) -> None:  # noqa: F811
    main, _ = app_env
    monkeypatch.setenv("AEROGRAPH_SAFETY_SERVER_SPEECH", raw)
    with TestClient(main.app) as client:
        assert client.get("/health").json()["safety_server_speech"] is expected
