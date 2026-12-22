"""WS /v1/camera/push — the phone page sends its camera frames here.

Each binary message is one JPEG; each gets ``{"type": "ack", "ok": bool}``
back, so the phone sends the next frame only when the last one arrived and
a slow Wi-Fi link never builds a queue of stale pictures. The same socket
carries events the other way (pipeline.phone_link): walk started, the place,
what changed, obstacle warnings. Closed with 4409 unless CAMERA_SOURCE=phone.

POST /v1/phone/command (audio) and /v1/phone/command_text run one spoken
command (pipeline.phone_commands) and return what to say and do.
POST /v1/phone/read takes one sharp photo and returns the words on it.
Auth is the router-level ``require_auth``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal, Optional

import cv2
import numpy as np
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.api.query import MAX_AUDIO_BYTES, _transcribe
from backend.pipeline import phone_camera, phone_commands, phone_link, registry, stt_engine, understand
from backend.security import RateLimiter, client_key, read_upload_limited, websocket_subprotocol

router = APIRouter(prefix="/v1", tags=["phone"])

WS_NOT_PHONE_SOURCE = 4409
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_PHOTO_SIDE = 2400

logger = logging.getLogger("aerograph.phone")

# Reading a photo takes a second of every CPU core, which obstacle warnings need.
_limiter = RateLimiter(max_requests=40, window_s=60.0)


async def photo_limit(request: Request) -> None:
    _limiter.check(client_key(request))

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


class CommandText(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)
    brief: bool = False


class CommandResponse(BaseModel):
    transcription: str
    intent: str
    arg: str
    speech: str
    client_action: Optional[Literal["sonar_on", "sonar_off", "quieter", "louder",
                                    "help_countdown", "ask_place", "teach", "read",
                                    "repeat", "slower", "faster", "tutorial",
                                    "shorter", "longer", "practice_help"]] = None


@router.post("/phone/command_text", response_model=CommandResponse)
def phone_command_text(req: CommandText) -> dict:
    return phone_commands.run_command(req.text, brief=req.brief)


@router.post("/phone/command", response_model=CommandResponse)
async def phone_command(audio: UploadFile = File(...), brief: bool = Form(False)) -> dict:
    data = await read_upload_limited(audio, MAX_AUDIO_BYTES)
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    text = await run_in_threadpool(_hear, data, audio.content_type or "audio/webm")
    return await run_in_threadpool(lambda: phone_commands.run_command(
        text, spoken=True, brief=brief, audio=data, mime=audio.content_type or ""))


def _hear(data: bytes, mime: str) -> str:
    start = time.monotonic()
    text = _transcribe(data, mime)
    heard = time.monotonic()
    known = bool(understand.by_rules(text))
    if not known:
        text = understand.better_heard(text, stt_engine.second_opinion(data, mime))
    logger.info("Heard a command in %.1f s, second opinion %.1f s", heard - start,
                0.0 if known else time.monotonic() - heard)
    return text


class ReadResponse(BaseModel):
    done: bool
    speech: str


def _decode_photo(data: bytes) -> Optional[np.ndarray]:
    photo = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if photo is None:
        return None
    scale = MAX_PHOTO_SIDE / max(photo.shape[:2])
    return photo if scale >= 1 else cv2.resize(photo, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


@router.post("/phone/read", response_model=ReadResponse, dependencies=[Depends(photo_limit)])
async def phone_read(image: UploadFile = File(...), final: bool = Form(False)) -> dict:
    data = await read_upload_limited(image, MAX_PHOTO_BYTES)
    photo = await run_in_threadpool(_decode_photo, data) if data else None
    if photo is None:
        raise HTTPException(status_code=400, detail="That is not a picture.")
    return await run_in_threadpool(lambda: phone_commands.read_page(photo, final=final))
