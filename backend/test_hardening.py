"""Headers, limits on heavy requests, and wrong tokens being noticed."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend import config, security
from backend.api import phone, safety
from backend.pipeline import registry


class Monitor:
    state = SimpleNamespace(value="monitoring")
    current_incident_id = "i1"

    def __init__(self) -> None:
        self.helped = self.falls = 0

    def request_help(self, _source):
        self.helped += 1
        return True

    def report_fall(self, _source):
        self.falls += 1
        return True

    def accepts_speech(self):
        return False

    def hear(self, _text):
        return SimpleNamespace(value="unclear"), False


@pytest.fixture()
def api(monkeypatch):
    monitor = Monitor()
    monkeypatch.setattr(registry, "safety_monitor", monitor)
    for module, name in ((safety, "_limiter"), (safety, "_help_limiter"), (phone, "_limiter")):
        old = getattr(module, name)
        monkeypatch.setattr(module, name, security.RateLimiter(old._max, old._window_s))
    app = FastAPI()
    security.install_request_guards(app)
    app.include_router(safety.router)
    app.include_router(phone.router, dependencies=[Depends(security.require_auth)])

    @app.get("/v1/ping", dependencies=[Depends(security.require_auth)])
    def ping() -> dict:
        return {}

    return SimpleNamespace(client=TestClient(app), monitor=monitor)


def test_a_busy_minute_never_blocks_a_call_for_help(api) -> None:
    codes = [api.client.post("/v1/safety/voice_heard", json={"text": "hm"}).status_code for _ in range(25)]
    assert codes[-1] == 429
    assert api.client.post("/v1/safety/help", json={"source": "phone-voice"}).status_code == 200
    assert api.client.post("/v1/safety/fall", json={"source": "phone"}).status_code == 200
    assert (api.monitor.helped, api.monitor.falls) == (1, 1)


def test_help_itself_cannot_be_flooded_without_end(api) -> None:
    codes = [api.client.post("/v1/safety/help", json={"source": "x"}).status_code for _ in range(40)]
    assert codes[0] == 200 and codes[-1] == 429


def test_photo_reading_is_limited_and_does_not_block_commands(api) -> None:
    codes = [api.client.post("/v1/phone/read", files={"image": ("p", b"x")}).status_code for _ in range(45)]
    assert codes[0] == 400 and codes[-1] == 429
    assert api.client.post("/v1/phone/command_text", json={"text": "help"}).status_code == 200


def test_every_answer_carries_the_security_headers(api) -> None:
    for res in (api.client.get("/v1/ping"), api.client.get("/nothing-here"),
                api.client.post("/v1/ping", headers={"origin": "http://evil.example"})):
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["x-frame-options"] == "DENY"
        assert res.headers["referrer-policy"] == "no-referrer"
        assert "camera=(self)" in res.headers["permissions-policy"]
        csp = res.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp and "object-src 'none'" in csp


def test_private_answers_are_not_cached(api) -> None:
    assert api.client.get("/v1/ping").headers["cache-control"] == "no-store"
    assert "cache-control" not in api.client.get("/logo.png").headers


def test_wrong_tokens_are_logged_once_without_the_token(api, monkeypatch, caplog) -> None:
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "the-right-token-is-long")
    security.failed_tokens.reset()
    with caplog.at_level(logging.WARNING, logger="aerograph.security"):
        for i in range(30):
            assert api.client.get("/v1/ping", headers={"authorization": f"Bearer guess-{i}"}).status_code == 401
    lines = [r.getMessage() for r in caplog.records if "wrong token" in r.getMessage()]
    assert len(lines) == 1 and "guess-" not in lines[0]
    ok = api.client.get("/v1/ping", headers={"authorization": "Bearer the-right-token-is-long"})
    assert ok.status_code == 200


@pytest.mark.parametrize("token,weak", [("", False), ("1234", True), ("password12345", True),
                                        ("aaaaaaaaaaaaaaaaaaaaaaaa", True), ("kJ8-s0Qe_vN2xRt7bWq1", False)])
def test_a_guessable_token_is_called_weak(token, weak) -> None:
    assert security.is_weak_token(token) is weak
