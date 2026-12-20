"""Query API: the main user-facing endpoints for AeroGraph.

POST /v1/query                answer a text question
POST /v1/query/voice          transcribe an audio question, then answer it
POST /v1/query/speak          like /voice, and also speak the answer aloud
POST /v1/query/visual_search  search keyframes by text description

Speech-to-text and the LLM are blocking network calls, so they run in the
threadpool; the event loop stays free for the live stream WebSockets.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from backend.pipeline import registry
from backend.pipeline.query_engine import QueryEngine

logger = logging.getLogger("aerograph.api.query")

router = APIRouter(prefix="/v1/query", tags=["query"])

# Voice questions are a few seconds of compressed audio; anything larger is
# a client bug or abuse.
MAX_AUDIO_BYTES = 10 * 1024 * 1024

_query_engine: Optional[QueryEngine] = None
_engine_keyframe_index: object = None


def _get_engine() -> QueryEngine:
    """Shared engine; rebuilt once the keyframe index finishes loading."""
    global _query_engine, _engine_keyframe_index
    kfi = registry.keyframe_index
    if _query_engine is None or kfi is not _engine_keyframe_index:
        _query_engine = QueryEngine(keyframe_index=kfi)
        _engine_keyframe_index = kfi
    return _query_engine


def _resolve_session(session_id: str) -> str:
    sg = registry.spatial_graph
    if sg is None:
        raise HTTPException(status_code=503, detail="Spatial memory is not ready yet.")
    if session_id:
        return session_id
    default = sg.default_session_id()
    if not default:
        raise HTTPException(status_code=400, detail="No session yet. Start one first.")
    return default


def _answer(question: str, session_id: str, location_name: str) -> str:
    """Blocking: run the query engine, mapping LLM failures to 503."""
    try:
        return _get_engine().answer(
            question, session_id=session_id, location_name=location_name
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _transcribe(audio_bytes: bytes, mime_type: str) -> str:
    """Blocking: speech-to-text, mapping failures to 503 and silence to 422."""
    from backend.pipeline.stt_engine import transcribe_audio_bytes

    try:
        text = transcribe_audio_bytes(audio_bytes, mime_type=mime_type)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not text:
        raise HTTPException(
            status_code=422, detail="No speech recognised. Please try again."
        )
    return text


async def _answer_voice(
    audio: UploadFile, session_id: str, location_name: str
) -> tuple[str, str, str]:
    """Shared body of /voice and /speak. Returns (transcription, answer, session_id)."""
    audio_bytes = await audio.read(MAX_AUDIO_BYTES + 1)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio file is too large.")

    session_id = _resolve_session(session_id)
    transcription = await run_in_threadpool(
        _transcribe, audio_bytes, audio.content_type or "audio/webm"
    )
    answer = await run_in_threadpool(_answer, transcription, session_id, location_name)
    return transcription, answer, session_id


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class TextQueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    session_id: str = Field(default="")
    location_name: str = Field(default="")


class TextQueryResponse(BaseModel):
    answer: str
    session_id: str
    location_name: str


class VoiceQueryResponse(BaseModel):
    answer: str
    transcription: str
    session_id: str


class SpeakQueryResponse(VoiceQueryResponse):
    spoken: bool


class VisualSearchRequest(BaseModel):
    query_text: str = Field(..., min_length=1, max_length=200)
    location_name: str = Field(default="")
    n_results: int = Field(default=5, ge=1, le=20)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post("", response_model=TextQueryResponse)
def query_text(req: TextQueryRequest) -> TextQueryResponse:
    """Answer a text question about the user's surroundings."""
    session_id = _resolve_session(req.session_id)
    answer = _answer(req.question, session_id, req.location_name)
    return TextQueryResponse(
        answer=answer, session_id=session_id, location_name=req.location_name
    )


@router.post("/voice", response_model=VoiceQueryResponse)
async def query_voice(
    audio: UploadFile = File(...),
    session_id: str = Form(default=""),
    location_name: str = Form(default=""),
) -> VoiceQueryResponse:
    """Transcribe an audio question and answer it."""
    transcription, answer, session_id = await _answer_voice(audio, session_id, location_name)
    return VoiceQueryResponse(
        answer=answer, transcription=transcription, session_id=session_id
    )


@router.post("/speak", response_model=SpeakQueryResponse)
async def query_speak(
    audio: UploadFile = File(...),
    session_id: str = Form(default=""),
    location_name: str = Form(default=""),
) -> SpeakQueryResponse:
    """Like ``/voice``, and also speak the answer on the server's speaker."""
    from backend.pipeline.tts_engine import speak_async

    transcription, answer, session_id = await _answer_voice(audio, session_id, location_name)
    # The user is waiting for this answer, so it replaces anything queued.
    speak_async(answer, priority=True)
    return SpeakQueryResponse(
        answer=answer, transcription=transcription, session_id=session_id, spoken=True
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
