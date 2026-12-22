"""Safety API — monitor status, emergency contacts, alert control and events.

Endpoints (all under /v1/safety):

  GET    /status                  monitor state, countdowns and signal levels
  GET    /incidents?limit=50      recent incidents, newest last
  GET    /contacts                list emergency contacts
  POST   /contacts                add a contact
  DELETE /contacts/{contact_id}   remove a contact
  POST   /test_alert              start a confirmation without detection
  POST   /fall                    a fall seen by the phone: start the usual check
  POST   /help                    the wearer asked for help: alert contacts now
  POST   /cancel                  "I'm okay" button: cancel a pending confirmation
  POST   /all_clear               tell alerted contacts the wearer is okay
  POST   /voice_heard             transcribed words from the wearer
  POST   /voice_audio             recorded words; transcribed server-side
  WS     /events                  live state changes and alert lifecycle

Auth: when AEROGRAPH_AUTH_TOKEN is set, every endpoint requires it (Bearer
header, or for the WebSocket an ``auth.<token>`` subprotocol). Status and
incidents reveal where the wearer is and when, and contacts hold phone
numbers, so nothing here is public. Writes and WebSockets from a web page on
another origin are refused by the request guards in backend/security.py.
Mutating endpoints are rate limited per client, except /cancel: an
"I'm okay" press must never be refused.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Optional

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator, model_validator

from backend.security import (
    SAFE_ID_PATTERN,
    RateLimiter,
    client_key,
    read_upload_limited,
    require_auth,
    validate_safe_id,
    websocket_subprotocol,
)

logger = logging.getLogger("aerograph.api.safety")

router = APIRouter(prefix="/v1/safety", tags=["safety"], dependencies=[Depends(require_auth)])

ALLOWED_CHANNELS = ("telegram", "whatsapp", "call")
_MAX_ANSWER_AUDIO_BYTES = 2 * 1024 * 1024  # a spoken "I'm okay" is a few KB
_WS_PING_INTERVAL_S = 15.0

_limiter = RateLimiter(max_requests=20, window_s=60.0)


async def rate_limit(request: Request) -> None:
    _limiter.check(client_key(request))


# A call for help must never wait behind other requests, so it counts alone:
# one is refused only when 30 others got through in the same minute.
_help_limiter = RateLimiter(max_requests=30, window_s=60.0)


async def help_limit(request: Request) -> None:
    _help_limiter.check(f"{request.url.path} {client_key(request)}")


def _monitor() -> Any:
    from backend.pipeline import registry

    sm = registry.safety_monitor
    if sm is None:
        raise HTTPException(status_code=503, detail="Safety monitor is not running.")
    return sm


def _store() -> Any:
    from backend.pipeline import registry

    store = registry.safety_store
    if store is None:
        raise HTTPException(status_code=503, detail="Safety store is not available.")
    return store


# ---------------------------------------------------------------------------
# Contact validation
# ---------------------------------------------------------------------------
_PHONE_CHARS = set("+0123456789 -().")
_TELEGRAM_ID_RE = re.compile(r"^-?\d{1,20}$")
_TELEGRAM_USERNAME_RE = re.compile(r"^@[A-Za-z0-9_]{4,32}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_phone(value: str) -> str:
    """Accept common human formats ("+216 25-123 456") and return the
    trimmed input; reject anything that is not 5-15 digits."""
    value = (value or "").strip()
    if not value:
        return ""
    if not set(value) <= _PHONE_CHARS or "+" in value[1:]:
        raise ValueError("phone may only contain digits, spaces, dashes, brackets and a leading +")
    digits = sum(c.isdigit() for c in value)
    if not 5 <= digits <= 15:
        raise ValueError("phone must contain 5 to 15 digits")
    return value


class ContactCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    phone: str = Field(default="", max_length=24)
    telegram_user_id: str = Field(default="", max_length=24)
    telegram_username: str = Field(default="", max_length=40)
    channels: list[str] = Field(default_factory=list, max_length=len(ALLOWED_CHANNELS))
    notes: str = Field(default="", max_length=500)

    @field_validator("name", "notes")
    @classmethod
    def _no_control_chars(cls, v: str) -> str:
        v = v.strip()
        if _CONTROL_RE.search(v.replace("\n", " ")):
            raise ValueError("must not contain control characters")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_phone(v)

    @field_validator("telegram_user_id")
    @classmethod
    def _telegram_id(cls, v: str) -> str:
        v = v.strip()
        if v and not _TELEGRAM_ID_RE.fullmatch(v):
            raise ValueError("Telegram chat id must be a number")
        return v

    @field_validator("telegram_username")
    @classmethod
    def _telegram_username(cls, v: str) -> str:
        v = v.strip()
        if not v:
            return v
        if not v.startswith("@"):
            v = f"@{v}"
        if not _TELEGRAM_USERNAME_RE.fullmatch(v):
            raise ValueError("Telegram username must be 5-32 letters, digits or underscores")
        return v

    @field_validator("channels")
    @classmethod
    def _channels(cls, v: list[str]) -> list[str]:
        # Unknown names (e.g. from an older dashboard) are dropped, duplicates removed.
        return [ch for ch in ALLOWED_CHANNELS if ch in v]

    @model_validator(mode="after")
    def _reachable(self) -> "ContactCreateRequest":
        if not self.name:
            raise ValueError("name is required")
        if not self.channels:
            raise ValueError("choose at least one alert channel")
        if "telegram" in self.channels and not (self.telegram_user_id or self.telegram_username):
            raise ValueError("Telegram needs the contact's Telegram chat id")
        if ("whatsapp" in self.channels or "call" in self.channels) and not self.phone:
            raise ValueError("WhatsApp and voice calls need a phone number")
        return self


class VoiceHeardRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)


class IncidentRef(BaseModel):
    """Optional body of /cancel and /all_clear: which check the press is for."""
    incident_id: Optional[str] = Field(default=None, pattern=SAFE_ID_PATTERN)


class EmptyBody(BaseModel):
    pass


class SourceBody(BaseModel):
    """Which sensor or command raised it, e.g. "phone-accelerometer"."""
    source: str = Field(..., pattern=r"^[a-z0-9-]{1,40}$")


# ---------------------------------------------------------------------------
# Status and incidents
# ---------------------------------------------------------------------------
@router.get("/status")
def status() -> dict:
    from backend.pipeline import registry

    sm = registry.safety_monitor
    if sm is None:
        return {"state": "disabled", "detail": "Safety monitor is not running."}
    return sm.status()


@router.get("/incidents")
def incidents(limit: int = Query(default=50, ge=1, le=500)) -> dict:
    incs = _store().list_incidents(limit=limit)
    return {"incidents": incs, "total_returned": len(incs)}


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------
@router.get("/contacts")
def list_contacts() -> dict:
    return {"contacts": _store().list_contacts()}


@router.post("/contacts", dependencies=[Depends(rate_limit)])
def create_contact(req: ContactCreateRequest) -> dict:
    return _store().add_contact(
        name=req.name,
        phone=req.phone,
        telegram_user_id=req.telegram_user_id,
        telegram_username=req.telegram_username,
        channels=req.channels,
        notes=req.notes,
    )


@router.delete("/contacts/{contact_id}", dependencies=[Depends(rate_limit)])
def delete_contact(contact_id: str) -> dict:
    validate_safe_id(contact_id, "contact id")
    if not _store().delete_contact(contact_id):
        raise HTTPException(status_code=404, detail="Contact not found.")
    return {"deleted": True, "contact_id": contact_id}


# ---------------------------------------------------------------------------
# Alert control
# ---------------------------------------------------------------------------
@router.post("/test_alert", dependencies=[Depends(rate_limit)])
def test_alert(_body: Optional[EmptyBody] = Body(default=None)) -> dict:
    sm = _monitor()
    if not sm.trigger_test_alert():
        raise HTTPException(
            status_code=409,
            detail=f"A test alert cannot start while the monitor is {sm.state.value}.",
        )
    return {"triggered": True, "state": sm.state.value, "incident_id": sm.current_incident_id}


@router.post("/fall", dependencies=[Depends(help_limit)])
def report_fall(body: SourceBody) -> dict:
    """A fall seen by the phone's accelerometer: start the usual check."""
    sm = _monitor()
    if not sm.report_fall(body.source):
        raise HTTPException(
            status_code=409,
            detail=f"A fall check cannot start while the monitor is {sm.state.value}.",
        )
    return {"triggered": True, "state": sm.state.value, "incident_id": sm.current_incident_id}


@router.post("/help", dependencies=[Depends(help_limit)])
def request_help(body: SourceBody) -> dict:
    """The wearer asked for help: alert the emergency contacts now."""
    sm = _monitor()
    requested = sm.request_help(body.source)
    if not requested:
        raise HTTPException(status_code=409, detail="Help could not be requested right now. Please try again.")
    return {"requested": True, "state": sm.state.value, "incident_id": sm.current_incident_id}


_ENDED = "That safety check already ended"


@router.post("/cancel")
def cancel(body: Optional[IncidentRef] = Body(default=None)) -> dict:
    """The "I'm okay" button. With ``incident_id`` the press only counts for
    that check, so a late press can never cancel the next one."""
    sm = _monitor()
    incident_id = body.incident_id if body else None
    if incident_id is not None and incident_id != sm.active_incident_id:
        raise HTTPException(status_code=409, detail=_ENDED)
    cancelled = sm.cancel_external(incident_id)
    return {"cancelled": cancelled, "state": sm.state.value}


@router.post("/all_clear", dependencies=[Depends(rate_limit)])
def all_clear(body: Optional[IncidentRef] = Body(default=None)) -> dict:
    """After an alert went out: send the contacts who got it a short "they
    say they're okay" update. Sending happens in the background; the result
    arrives as an ``all_clear`` event."""
    from backend.pipeline.safety_monitor import FollowUpUnavailable

    sm = _monitor()
    try:
        result = sm.send_all_clear(body.incident_id if body else None)
    except FollowUpUnavailable as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    return {**result, "state": sm.state.value}


@router.post("/voice_heard", dependencies=[Depends(rate_limit)])
def voice_heard(req: VoiceHeardRequest) -> dict:
    """Pass transcribed words to the monitor.

    While a confirmation is pending, a clear "I'm okay" cancels and "help",
    "I'm not okay" and similar escalate immediately. After an alert went
    out, "tell my contacts I'm okay" sends the follow-up. At other times the
    words are ignored (``accepted`` is false). ``handled`` says whether the
    words did anything.
    """
    sm = _monitor()
    accepted = sm.accepts_speech()
    classification, handled = sm.hear(req.text)
    return {
        "accepted": accepted,
        "handled": handled,
        "classification": classification.value,
        "state": sm.state.value,
    }


@router.post("/voice_audio", dependencies=[Depends(rate_limit)])
async def voice_audio(audio: UploadFile = File(...)) -> dict:
    """Recorded answer to "Are you okay?", or "tell my contacts I'm okay"
    after an alert, transcribed with the backend's STT."""
    sm = _monitor()
    if not sm.accepts_speech():
        raise HTTPException(status_code=409, detail="No safety check is waiting for an answer.")
    data = await read_upload_limited(audio, _MAX_ANSWER_AUDIO_BYTES)
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio.")
    mime = (audio.content_type or "audio/webm").split(";")[0].strip() or "audio/webm"
    from backend.pipeline.safety_monitor import Response, SpeechToTextUnavailable

    try:
        text = await run_in_threadpool(sm.transcribe, data, mime)
    except SpeechToTextUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Speech recognition is not available right now. Press \"I'm okay\" instead.",
        ) from None
    if text:
        classification, handled = await run_in_threadpool(sm.hear, text)
    else:
        classification, handled = Response.UNCLEAR, False
    return {
        "transcription": text,
        "classification": classification.value,
        # False when the words were about neither the check nor the alert
        # ("where is my mug?" after an alert): the dashboard then asks them
        # as an ordinary question.
        "handled": handled,
        "state": sm.state.value,
    }


# ---------------------------------------------------------------------------
# Events WebSocket
# ---------------------------------------------------------------------------
# Auth is enforced by the router-level require_auth dependency, which also
# covers WebSocket handshakes.
@router.websocket("/events")
async def events(ws: WebSocket) -> None:
    from backend.pipeline import registry

    # Accept first so the browser sees the close code, not a failed handshake.
    await ws.accept(subprotocol=websocket_subprotocol(ws))
    sm = registry.safety_monitor
    if sm is None:
        await ws.close(code=4005, reason="safety monitor not available")
        return

    sub_id, sub_q = sm.events.subscribe(maxsize=128)
    try:
        await ws.send_json({"type": "snapshot", "ts": time.time(), "data": sm.status()})
        last_sent = time.monotonic()
        while True:
            try:
                event: Optional[dict] = sub_q.popleft()
            except IndexError:
                event = None
            if event is not None:
                await ws.send_json(event)
                last_sent = time.monotonic()
            elif time.monotonic() - last_sent >= _WS_PING_INTERVAL_S:
                # Keeps proxies from idling the socket out and surfaces a
                # dead client, since a send to it fails.
                await ws.send_json({"type": "ping", "ts": time.time()})
                last_sent = time.monotonic()
            else:
                await asyncio.sleep(0.05)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("safety events socket %d failed", sub_id)
    finally:
        sm.events.unsubscribe(sub_id)
