"""Each phone gets its own key, from a code that works once; any phone can be cut off."""
from __future__ import annotations

import json

import pytest
from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import config, devices, security
from backend.api import pairing
from backend.devices import CODE_LASTS_S, Devices

OWNER = "owner-token-abcdefghijkl-0123"


@pytest.fixture()
def env(monkeypatch, tmp_path):
    now = [1000.0]
    known = Devices(tmp_path / "devices.json", clock=lambda: now[0])
    monkeypatch.setattr(devices, "devices", known)
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", OWNER)
    monkeypatch.setattr(pairing, "limiter", security.RateLimiter(max_requests=10, window_s=60.0))
    app = FastAPI()
    app.include_router(pairing.router)

    @app.get("/private", dependencies=[Depends(security.require_auth)])
    def private():
        return {}

    @app.websocket("/ws", dependencies=[Depends(security.require_auth)])
    async def ws(ws: WebSocket):
        await ws.accept(subprotocol=security.websocket_subprotocol(ws))
        try:
            while True:
                await ws.send_text(await ws.receive_text())
        except WebSocketDisconnect:
            pass

    with TestClient(app) as client:
        yield type("Env", (), {"client": client, "known": known, "now": now, "path": tmp_path / "devices.json"})


def _as(token):
    return {"Authorization": f"Bearer {token}"}


def _pair(env, name="Android phone"):
    code = env.client.post("/v1/devices/code", headers=_as(OWNER)).json()["code"]
    return env.client.post("/v1/pair", json={"code": code, "name": name}), code


def test_a_code_gives_a_key_that_works_and_works_once(env) -> None:
    res, code = _pair(env)
    token = res.json()["token"]
    assert token != OWNER and env.client.get("/private", headers=_as(token)).status_code == 200
    again = env.client.post("/v1/pair", json={"code": code, "name": "x"})
    assert again.status_code == 403 and "new one" in again.json()["detail"]


def test_an_old_code_is_refused(env) -> None:
    code = env.known.new_code()
    env.now[0] += CODE_LASTS_S + 1
    assert env.client.post("/v1/pair", json={"code": code, "name": "x"}).status_code == 403


def test_guessing_codes_is_limited(env) -> None:
    codes = [env.client.post("/v1/pair", json={"code": f"wrong-{i}", "name": "x"}).status_code for i in range(12)]
    assert codes[0] == 403 and codes[-1] == 429


def test_the_file_holds_no_usable_key(env) -> None:
    token = _pair(env)[0].json()["token"]
    text = env.path.read_text()
    assert token not in text and OWNER not in text
    assert json.loads(text)[0]["name"] == "Android phone"


def test_a_restart_keeps_the_phones(env) -> None:
    token = _pair(env)[0].json()["token"]
    assert Devices(env.path).accepts(token) and not Devices(env.path).accepts("nope") and not Devices(env.path).accepts("")


def test_a_removed_phone_is_out_at_once_and_the_others_stay(env) -> None:
    lost, kept = _pair(env)[0].json()["token"], _pair(env, "Tablet")[0].json()["token"]
    listed = env.client.get("/v1/devices", headers=_as(OWNER)).json()["devices"]
    assert [d["name"] for d in listed] == ["Android phone", "Tablet"] and "hash" not in json.dumps(listed)
    with env.client.websocket_connect("/ws", subprotocols=["aerograph", f"auth.{lost}"]) as ws:
        ws.send_text("hi")
        assert ws.receive_text() == "hi"
        assert env.client.delete(f"/v1/devices/{listed[0]['id']}", headers=_as(OWNER)).status_code == 200
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
        assert closed.value.code == security.WS_UNAUTHORIZED
    assert env.client.get("/private", headers=_as(lost)).status_code == 401
    assert env.client.get("/private", headers=_as(kept)).status_code == 200
    assert env.client.get("/private", headers=_as(OWNER)).status_code == 200


def test_only_the_laptop_manages_phones(env) -> None:
    token = _pair(env)[0].json()["token"]
    for call in (env.client.get("/v1/devices", headers=_as(token)), env.client.post("/v1/devices/code", headers=_as(token)),
                 env.client.delete("/v1/devices/x", headers=_as(token)), env.client.get("/v1/devices")):
        assert call.status_code in (401, 403)


def test_an_unknown_phone_cannot_be_removed(env) -> None:
    assert env.client.delete("/v1/devices/nope", headers=_as(OWNER)).status_code == 404


def test_the_first_code_comes_from_the_start_script(env, monkeypatch) -> None:
    env.known.expect("printed-in-the-qr-code")
    res = env.client.post("/v1/pair", json={"code": "printed-in-the-qr-code", "name": "x"})
    assert env.known.accepts(res.json()["token"])


def test_a_broken_file_does_not_let_anyone_in_or_stop_the_server(tmp_path) -> None:
    (tmp_path / "devices.json").write_text("{broken")
    assert not Devices(tmp_path / "devices.json").accepts("x")
