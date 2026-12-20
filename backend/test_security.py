"""Tests for backend/security.py (runs without torch/ultralytics/chromadb)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, HTTPException, UploadFile, WebSocket
from fastapi.testclient import TestClient

from backend import config, security


# ---------------------------------------------------------------------------
# Token comparison + HTTP auth dependency
# ---------------------------------------------------------------------------
def test_tokens_match_is_exact_and_rejects_empty() -> None:
    assert security.tokens_match("s3cret-token", "s3cret-token")
    assert not security.tokens_match("s3cret-tokeN", "s3cret-token")
    assert not security.tokens_match("s3cret", "s3cret-token")
    assert not security.tokens_match("", "s3cret-token")
    assert not security.tokens_match(None, "s3cret-token")
    assert not security.tokens_match("anything", "")


def test_bearer_token_parsing() -> None:
    assert security.bearer_token("Bearer abc") == "abc"
    assert security.bearer_token("bearer   abc ") == "abc"
    assert security.bearer_token("Basic abc") is None
    assert security.bearer_token("Bearer ") is None
    assert security.bearer_token("") is None


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/private", dependencies=[Depends(security.require_auth)])
    def private() -> dict:
        return {"ok": True}

    @app.websocket("/ws", dependencies=[Depends(security.require_auth)])
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept(subprotocol=security.websocket_subprotocol(ws))
        await ws.send_json({"hello": True})
        await ws.close()

    return app


def test_require_auth_open_when_no_token(monkeypatch) -> None:
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    client = TestClient(_app())
    assert client.get("/private").status_code == 200


def test_require_auth_enforced_when_token_set(monkeypatch) -> None:
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "letmein-123456")
    client = TestClient(_app())
    assert client.get("/private").status_code == 401
    assert client.get("/private", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/private", headers={"Authorization": "letmein-123456"}).status_code == 401
    ok = client.get("/private", headers={"Authorization": "Bearer letmein-123456"})
    assert ok.status_code == 200


def test_websocket_auth_via_subprotocol(monkeypatch) -> None:
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "letmein-123456")
    client = TestClient(_app())

    with client.websocket_connect(
        "/ws", subprotocols=["aerograph", "auth.letmein-123456"]
    ) as ws:
        assert ws.accepted_subprotocol == "aerograph"
        assert ws.receive_json() == {"hello": True}

    # Wrong, missing, or URL tokens: accepted, then closed with 4401.
    for path, protocols in [
        ("/ws", ["aerograph", "auth.wrong"]),
        ("/ws", ["aerograph"]),
        ("/ws", None),
        ("/ws?token=letmein-123456", None),
    ]:
        kwargs = {"subprotocols": protocols} if protocols else {}
        with client.websocket_connect(path, **kwargs) as ws:
            if protocols:
                assert ws.accepted_subprotocol == "aerograph"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
        assert exc.value.code == security.WS_UNAUTHORIZED, (path, protocols)


def test_websocket_open_without_configured_token(monkeypatch) -> None:
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    client = TestClient(_app())
    with client.websocket_connect("/ws", subprotocols=["aerograph"]) as ws:
        assert ws.accepted_subprotocol == "aerograph"
        assert ws.receive_json() == {"hello": True}


# ---------------------------------------------------------------------------
# Safe ids / paths
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    ["session_0123456789ab", "c_abc", "inc_deadbeef0001", "A-b_9"],
)
def test_safe_id_accepts_generated_ids(value: str) -> None:
    assert security.validate_safe_id(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "..", "../etc/passwd", "a/b", "a\\b", "x.json", "-leading", "a" * 65, "sp ace", "é"],
)
def test_safe_id_rejects_traversal_and_junk(value: str) -> None:
    with pytest.raises(HTTPException) as exc:
        security.validate_safe_id(value)
    assert exc.value.status_code == 400


def test_safe_join_blocks_escape(tmp_path: Path) -> None:
    assert security.safe_join(tmp_path, "a.json") == (tmp_path / "a.json").resolve()
    with pytest.raises(ValueError):
        security.safe_join(tmp_path, "../outside.json")
    with pytest.raises(ValueError):
        security.safe_join(tmp_path, "/etc/passwd")


# ---------------------------------------------------------------------------
# Upload limits
# ---------------------------------------------------------------------------
def _upload(data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename="a.webm")


def test_read_upload_limited_returns_small_bodies() -> None:
    data = b"x" * 1000
    assert asyncio.run(security.read_upload_limited(_upload(data), max_bytes=2000)) == data


def test_read_upload_limited_rejects_large_bodies() -> None:
    with pytest.raises(HTTPException) as exc:
        asyncio.run(security.read_upload_limited(_upload(b"x" * 5000), max_bytes=4096))
    assert exc.value.status_code == 413


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------
def test_rate_limiter_blocks_after_limit_and_tracks_keys_separately() -> None:
    rl = security.RateLimiter(max_requests=3, window_s=60.0)
    for _ in range(3):
        rl.check("1.2.3.4")
    with pytest.raises(HTTPException) as exc:
        rl.check("1.2.3.4")
    assert exc.value.status_code == 429
    rl.check("5.6.7.8")  # other clients unaffected


def test_rate_limiter_key_table_is_bounded() -> None:
    rl = security.RateLimiter(max_requests=5, window_s=60.0, max_keys=10)
    for i in range(100):
        rl.check(f"10.0.0.{i}")
    assert len(rl._hits) <= 10


# ---------------------------------------------------------------------------
# Log hygiene
# ---------------------------------------------------------------------------
def test_mask_phone_keeps_only_last_digits() -> None:
    assert security.mask_phone("+216 25 123 456") == "+********456"
    assert security.mask_phone("12") == "**"
    assert security.mask_phone("") == ""


def test_redact_secrets_removes_configured_and_token_shaped_values(monkeypatch) -> None:
    monkeypatch.setattr(config, "TWILIO_TOKEN", "twilio-secret-value-123")
    text = (
        "POST https://api.telegram.org/bot123456789:AAEhBP0av28_abcdefghijklmnopqrstuvwx/sendMessage "
        "failed; auth twilio-secret-value-123"
    )
    out = security.redact_secrets(text)
    assert "AAEhBP0av28" not in out
    assert "twilio-secret-value-123" not in out
    assert out.count("[redacted]") == 2


# ---------------------------------------------------------------------------
# Outbound URLs
# ---------------------------------------------------------------------------
def test_check_outbound_url() -> None:
    assert security.check_outbound_url("http://127.0.0.1:7878/") == "http://127.0.0.1:7878"
    assert security.check_outbound_url("http://localhost:7878", require_loopback=True)
    assert security.check_outbound_url("http://[::1]:7878", require_loopback=True)
    for bad in ("file:///etc/passwd", "gopher://x", "http://", "http://u:p@127.0.0.1"):
        with pytest.raises(ValueError):
            security.check_outbound_url(bad)
    with pytest.raises(ValueError):
        security.check_outbound_url("http://169.254.169.254/latest", require_loopback=True)
