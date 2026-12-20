"""Speech-to-text for AeroGraph.

Primary: Groq cloud Whisper (fast, free tier).
Fallback: local faster-whisper (works offline but slower on CPU).

``language`` is an ISO 639-1 code such as ``"en"``; ``None`` lets Whisper
detect the language (used for safety answers, which may not be English).
"""

from __future__ import annotations

import io
import logging
from typing import Optional

from backend.config import GROQ_API_KEY, GROQ_STT_MODEL
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.stt")

_groq_client = None
_local_model = None

# MIME subtype -> file extension Groq accepts. Browsers report things like
# "audio/webm;codecs=opus" or "audio/x-m4a"; Groq picks the decoder from the
# filename extension, so an unknown suffix makes every request fail.
_EXTENSIONS: dict[str, str] = {
    "webm": "webm",
    "ogg": "ogg",
    "opus": "ogg",
    "mp4": "mp4",
    "m4a": "m4a",
    "x-m4a": "m4a",
    "aac": "m4a",
    "mpeg": "mp3",
    "mp3": "mp3",
    "mpga": "mp3",
    "wav": "wav",
    "x-wav": "wav",
    "wave": "wav",
    "vnd.wave": "wav",
    "flac": "flac",
    "x-flac": "flac",
}
_DEFAULT_EXTENSION = "webm"  # what MediaRecorder produces in Chrome/Firefox


def audio_filename(mime_type: str | None) -> str:
    """Return an upload filename whose extension matches ``mime_type``.

    >>> audio_filename("audio/webm;codecs=opus")
    'audio.webm'
    """
    base = (mime_type or "").split(";", 1)[0].strip().lower()
    subtype = base.rsplit("/", 1)[-1] if base else ""
    return f"audio.{_EXTENSIONS.get(subtype, _DEFAULT_EXTENSION)}"


def _get_groq_client():
    global _groq_client
    if _groq_client is None:
        if not GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY not set; cannot use Groq STT.")
        from groq import Groq

        _groq_client = Groq(api_key=GROQ_API_KEY, timeout=15.0, max_retries=1)
    return _groq_client


def _get_local_model():
    global _local_model
    if _local_model is None:
        from faster_whisper import WhisperModel

        _local_model = WhisperModel("base", device="cpu", compute_type="int8")
    return _local_model


def _transcribe_groq(audio_bytes: bytes, mime_type: str, language: Optional[str]) -> str:
    client = _get_groq_client()
    buf = io.BytesIO(audio_bytes)
    buf.name = audio_filename(mime_type)
    options = {"language": language} if language else {}  # omitted = auto-detect
    resp = client.audio.transcriptions.create(model=GROQ_STT_MODEL, file=buf, **options)
    return (resp.text or "").strip()


def _transcribe_local(audio_bytes: bytes, language: Optional[str]) -> str:
    model = _get_local_model()
    segments, _info = model.transcribe(io.BytesIO(audio_bytes), language=language)
    return " ".join(seg.text.strip() for seg in segments).strip()


def transcribe_audio_bytes(
    audio_bytes: bytes,
    *,
    mime_type: str = "audio/webm",
    language: Optional[str] = "en",
) -> str:
    """Transcribe raw audio bytes. Tries Groq first, then the local model.

    ``language=None`` auto-detects the spoken language.

    Returns ``""`` when the audio holds no recognisable speech.

    Raises
    ------
    RuntimeError
        If no speech-to-text backend could run at all (no Groq key or Groq
        failed, and faster-whisper is missing or failed).
    """
    groq_error: Exception | None = None
    if GROQ_API_KEY:
        try:
            text = _transcribe_groq(audio_bytes, mime_type, language)
            logger.debug("Groq STT: %r", text)
            return text
        except Exception as exc:
            groq_error = exc
            logger.warning(
                "Groq STT failed (%s); trying the local model.", redact_secrets(str(exc))
            )

    try:
        text = _transcribe_local(audio_bytes, language)
    except Exception as exc:
        logger.warning("Local STT failed: %s", redact_secrets(str(exc)))
        reason = f"Groq: {groq_error}" if groq_error else "GROQ_API_KEY is not set"
        raise RuntimeError(
            f"Speech-to-text is unavailable ({reason}; local model: {exc})."
        ) from exc
    logger.debug("Local STT: %r", text)
    return text
