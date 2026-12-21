"""WS /v1/camera/push — the phone page sends its camera frames here.

Each binary message is one JPEG; each gets ``{"type": "ack", "ok": bool}``
back, so the phone sends the next frame only when the last one arrived and
a slow Wi-Fi link never builds a queue of stale pictures. The same socket
carries events the other way (pipeline.phone_link): walk started, the place,
what changed, obstacle warnings. Closed with 4409 unless CAMERA_SOURCE=phone.
Auth is the router-level ``require_auth``.
"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from backend.pipeline import phone_camera, phone_link, registry
from backend.security import websocket_subprotocol

router = APIRouter(prefix="/v1", tags=["phone"])

WS_NOT_PHONE_SOURCE = 4409
EVENT_POLL_S = 0.2


def _accept_frame(data: bytes) -> bool:
    ok = phone_camera.phone_frames.push(data)
    walk = registry.auto_walk
    if ok and walk is not None:
        walk.on_frame(time.time(), phone_camera.phone_frames.latest())
    return ok


async def _send_events(ws: WebSocket, link: phone_link.PhoneLink) -> None:
    for event in link.drain():
        await ws.send_json(event)


@router.websocket("/camera/push")
async def camera_push(ws: WebSocket) -> None:
    await ws.accept(subprotocol=websocket_subprotocol(ws))
    if not phone_camera.phone_source_configured():
        await ws.close(code=WS_NOT_PHONE_SOURCE,
                       reason="The server's camera is not the phone (set CAMERA_SOURCE=phone).")
        return
    link = phone_link.phone_link
    link.attach()
    try:
        while True:
            try:
                message = await asyncio.wait_for(ws.receive(), timeout=EVENT_POLL_S)
            except asyncio.TimeoutError:
                await _send_events(ws, link)
                continue
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is None:
                return
            ok = await run_in_threadpool(_accept_frame, data)
            await ws.send_json({"type": "ack", "ok": ok})
            await _send_events(ws, link)
    except WebSocketDisconnect:
        return
    finally:
        link.detach()
