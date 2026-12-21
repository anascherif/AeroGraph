"""WS /v1/camera/push — the phone page sends its camera frames here.

Each binary message is one JPEG; each gets ``{"type": "ack", "ok": bool}``
back, so the phone sends the next frame only when the last one arrived and
a slow Wi-Fi link never builds a queue of stale pictures. Closed with 4409
unless CAMERA_SOURCE=phone. Auth is the router-level ``require_auth``.
"""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from backend.pipeline import phone_camera
from backend.security import websocket_subprotocol

router = APIRouter(prefix="/v1", tags=["phone"])

WS_NOT_PHONE_SOURCE = 4409


@router.websocket("/camera/push")
async def camera_push(ws: WebSocket) -> None:
    await ws.accept(subprotocol=websocket_subprotocol(ws))
    if not phone_camera.phone_source_configured():
        await ws.close(code=WS_NOT_PHONE_SOURCE,
                       reason="The server's camera is not the phone (set CAMERA_SOURCE=phone).")
        return
    try:
        while True:
            data = await ws.receive_bytes()
            ok = await run_in_threadpool(phone_camera.phone_frames.push, data)
            await ws.send_json({"type": "ack", "ok": ok})
    except (WebSocketDisconnect, KeyError):
        # KeyError: a text message instead of bytes.
        return
