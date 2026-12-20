"""Query API: the main user-facing endpoints for AeroGraph.

POST /v1/query                answer a text question
POST /v1/query/voice          transcribe an audio question, then answer it
POST /v1/query/speak          like /voice, and also speak the answer aloud
POST /v1/query/visual_search  search keyframes by text description

Speech-to-text and the LLM are blocking network calls, so they run in the
threadpool; the event loop stays free for the live stream WebSockets.

Answers carry ``source`` ("memory" when the spatial memory answered on its
own, "llm" when the language model did) and ``intent`` ("where", "around"
or null) so the client can tell an offline answer from a model answer.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.pipeline import registry
from backend.pipeline.query_engine import QueryEngine
from backend.security import (
    DEFAULT_MAX_UPLOAD_BYTES,
    read_upload_limited,
    redact_secrets,
    validate_safe_id,
)

logger = logging.getLogger("aerograph.api.query")

router = APIRouter(prefix="/v1/query", tags=["query"])

# Voice questions are a few seconds of compressed audio; anything larger is
# a client bug or abuse. Same limit as the safety voice-answer upload.
MAX_AUDIO_BYTES = DEFAULT_MAX_UPLOAD_BYTES

_query_engine: Optional[QueryEngine] = None


def _get_engine() -> QueryEngine:
    """Shared engine. It reads the spatial graph and camera from the registry
    on each call, so it never needs rebuilding."""
    global _query_engine
    if _query_engine is None:
        _query_engine = QueryEngine()
    return _query_engine


def _resolve_session(session_id: str) -> str:
    """The session to answer from: the one given, or the most recent one."""
    sg = registry.spatial_graph
    if sg is None:
        raise HTTPException(status_code=503, detail="Spatial memory is not ready yet.")
    if session_id:
        return validate_safe_id(session_id, "session_id")
    default = sg.default_session_id()
    if not default:
        raise HTTPException(status_code=400, detail="No session yet. Start one first.")
    return default


def _answer(question: str, session_id: str, location_name: str) -> dict:
    """Blocking: run the query engine.

    The engine answers from memory when the LLM is slow, failing or not
    configured, so there is no LLM error to map here.
    """
    result = _get_engine().answer_detailed(
        question, session_id=session_id, location_name=location_name
    )
    logger.debug("Q: %r -> A (%s): %r", question, result.get("source"), result.get("answer"))
    return result


def _transcribe(audio_bytes: bytes, mime_type: str) -> str:
    """Blocking: speech-to-text, mapping failures to 503 and silence to 422."""
    from backend.pipeline.stt_engine import transcribe_audio_bytes

    try:
        text = transcribe_audio_bytes(audio_bytes, mime_type=mime_type)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=redact_secrets(str(exc))) from exc
    if not text:
        raise HTTPException(
            status_code=422, detail="No speech recognised. Please try again."
        )
    return text


async def _answer_voice(
    audio: UploadFile, session_id: str, location_name: str
) -> tuple[str, dict, str]:
    """Shared body of /voice and /speak. Returns (transcription, result, session_id)."""
    session_id = _resolve_session(session_id)
    audio_bytes = await read_upload_limited(audio, MAX_AUDIO_BYTES)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    transcription = await run_in_threadpool(
        _transcribe, audio_bytes, audio.content_type or "audio/webm"
    )
    result = await run_in_threadpool(_answer, transcription, session_id, location_name)
    return transcription, result, session_id


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class TextQueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    session_id: str = Field(default="")
    location_name: str = Field(default="")


class AnswerFields(BaseModel):
    answer: str
    # "memory": answered from the spatial memory alone (works offline).
    # "llm": written by the language model from the memory context.
    source: Literal["memory", "llm"]
    # "where" / "around" for questions answered by the memory fast path.
    intent: Optional[str] = None


class TextQueryResponse(AnswerFields):
    session_id: str
    location_name: str


class VoiceQueryResponse(AnswerFields):
    transcription: str
    session_id: str


class SpeakQueryResponse(VoiceQueryResponse):
    spoken: bool


class VisualSearchRequest(BaseModel):
    query_text: str = Field(..., min_length=1, max_length=200)
    location_name: str = Field(default="")
    n_results: int = Field(default=5, ge=1, le=20)


def _answer_fields(result: dict) -> dict:
    return {
        "answer": result["answer"],
        "source": result.get("source", "memory"),
        "intent": result.get("intent"),
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post("", response_model=TextQueryResponse)
def query_text(req: TextQueryRequest) -> TextQueryResponse:
    """Answer a text question about the user's surroundings."""
    session_id = _resolve_session(req.session_id)
    result = _answer(req.question, session_id, req.location_name)
    return TextQueryResponse(
        **_answer_fields(result), session_id=session_id, location_name=req.location_name
    )


@router.post("/voice", response_model=VoiceQueryResponse)
async def query_voice(
    audio: UploadFile = File(...),
    session_id: str = Form(default=""),
    location_name: str = Form(default=""),
) -> VoiceQueryResponse:
    """Transcribe an audio question and answer it."""
    transcription, result, session_id = await _answer_voice(audio, session_id, location_name)
    return VoiceQueryResponse(
        **_answer_fields(result), transcription=transcription, session_id=session_id
    )


@router.post("/speak", response_model=SpeakQueryResponse)
async def query_speak(
    audio: UploadFile = File(...),
    session_id: str = Form(default=""),
    location_name: str = Form(default=""),
) -> SpeakQueryResponse:
    """Like ``/voice``, and also speak the answer on the server's speaker."""
    from backend.pipeline.tts_engine import speak_async

    transcription, result, session_id = await _answer_voice(audio, session_id, location_name)
    # The user is waiting for this answer: it replaces queued chatter but
    # never talks over a hazard warning or the safety check.
    speak_async(result["answer"], priority="answer")
    return SpeakQueryResponse(
        **_answer_fields(result),
        transcription=transcription,
        session_id=session_id,
        spoken=True,
    )


@router.post("/visual_search")
def visual_search(req: VisualSearchRequest) -> dict:
    """Search the keyframe index by text description."""
    kfi = registry.keyframe_index
    if kfi is None:
        return {
            "query": req.query_text,
            "results": [],
            "total": 0,
            "error": f"Visual search is not available: {registry.keyframe_index_status}.",
        }
    try:
        results = kfi.search_by_text(
            req.query_text, location_name=req.location_name, n_results=req.n_results
        )
    except Exception as exc:
        logger.warning("Visual search failed: %s", exc)
        raise HTTPException(status_code=503, detail="Visual search failed.") from exc
    return {"query": req.query_text, "results": results, "total": len(results)}
