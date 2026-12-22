"""Speech-to-text for AeroGraph.

Engines, in the order AEROGRAPH_STT_ENGINE sets:
- Parakeet V2, the English model of Handy (github.com/cjpais/handy), run
  with onnx-asr: private, no internet, under a second for a question on CPU.
  V3 guesses among 25 languages and misheard accents more.
- Groq cloud Whisper (fast, free tier, every language).
- faster-whisper "base" (offline, slower and less accurate).

``language`` is an ISO 639-1 code such as ``"en"``; ``None`` lets Whisper
detect the language (used for safety answers, which may not be English).
"""

from __future__ import annotations

import importlib.util
import io
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

import numpy as np

from backend.config import GROQ_API_KEY, GROQ_STT_MODEL, PARAKEET_MODEL, STT_ENGINE
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.stt")

_groq_client = None
_local_model = None
_parakeet_model = None
_parakeet_lock = threading.Lock()

SAMPLE_RATE = 16000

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


def _transcribe_groq(audio_bytes: bytes, mime_type: str, language: Optional[str], *,
                     prompt: str = "", timeout: Optional[float] = None) -> str:
    client = _get_groq_client()
    if timeout is not None:
        client = client.with_options(timeout=timeout, max_retries=0)
    buf = io.BytesIO(audio_bytes)
    buf.name = audio_filename(mime_type)
    options = {"language": language} if language else {}  # omitted = auto-detect
    if prompt:
        options["prompt"] = prompt
    resp = client.audio.transcriptions.create(model=GROQ_STT_MODEL, file=buf, **options)
    return (resp.text or "").strip()


def _transcribe_local(audio_bytes: bytes, language: Optional[str]) -> str:
    model = _get_local_model()
    segments, _info = model.transcribe(io.BytesIO(audio_bytes), language=language)
    return " ".join(seg.text.strip() for seg in segments).strip()


def parakeet_installed() -> bool:
    return importlib.util.find_spec("onnx_asr") is not None


def decode_audio(audio_bytes: bytes) -> np.ndarray:
    """Decode any browser recording (WebM/Opus, MP4/AAC, WAV) to 16 kHz mono float32."""
    import av

    out: list[np.ndarray] = []
    try:
        with av.open(io.BytesIO(audio_bytes)) as container:
            resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(audio=0):
                out.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(frame))
            out.extend(f.to_ndarray().reshape(-1) for f in resampler.resample(None))
    except (av.error.EOFError, av.error.OSError):
        # A quick tap gives a recording that ends before any sound. That is
        # silence, not a broken engine: the backups can't read it either.
        logger.info("The recording ended early (%d bytes)", len(audio_bytes))
    if not out:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(out).astype(np.float32, copy=False)


def _get_parakeet():
    global _parakeet_model
    with _parakeet_lock:
        if _parakeet_model is None:
            import onnx_asr

            from backend.pipeline.hf_models import load_public_model

            _parakeet_model = load_public_model(
                lambda: onnx_asr.load_model(PARAKEET_MODEL, quantization="int8"),
                "the Parakeet speech model",
            )
            logger.info("Offline speech model ready (%s)", PARAKEET_MODEL)
        return _parakeet_model


def preload() -> None:
    """Load the offline model now (downloads ~660 MB the first time) so the
    first question is not slow. Failures only mean Groq answers instead."""
    if GROQ_API_KEY and STT_ENGINE != "local":
        try:
            _get_groq_client()
        except Exception as exc:
            logger.warning("Groq speech-to-text not available: %s", redact_secrets(str(exc)))
    if STT_ENGINE == "groq" or not parakeet_installed():
        return
    try:
        _get_parakeet()
    except Exception as exc:
        logger.warning("Offline speech model not available: %s", redact_secrets(str(exc)))


def _transcribe_parakeet(audio_bytes: bytes, language: Optional[str]) -> str:
    samples = decode_audio(audio_bytes)
    if len(samples) < SAMPLE_RATE // 10:
        return ""
    model = _get_parakeet()
    # One ONNX session; concurrent calls would only fight over the CPU.
    with _parakeet_lock:
        return str(model.recognize(samples, sample_rate=SAMPLE_RATE)).strip()


def _engines(language: Optional[str], mime_type: str) -> list[tuple[str, Callable[[], str]]]:
    def parakeet(audio: bytes):
        return lambda: _transcribe_parakeet(audio, language)

    def groq(audio: bytes):
        return lambda: _transcribe_groq(audio, mime_type, language)

    def whisper(audio: bytes):
        return lambda: _transcribe_local(audio, language)

    order: list[tuple[str, Callable]] = []
    offline = [("parakeet", parakeet)] if parakeet_installed() else []
    cloud = [("groq", groq)] if GROQ_API_KEY and STT_ENGINE != "local" else []
    if STT_ENGINE == "groq" or language is None:
        order = cloud + offline
    else:
        order = offline + cloud
    return order + [("faster-whisper", whisper)]


def _other_alphabet(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and all(ord(c) > 0x24F for c in letters)


# What Whisper expects to hear. No call for help and no "forget": a hint can
# turn up in the answer when the recording is only noise.
_HINT = ("Someone tells their phone: This is my mouse. I'm in the kitchen. This is my bedroom. Take me to my cup. "
         "Guide me to my keys. Where is my phone? What is around me? Read this to me. Remember this as my wallet.")


# The client's own timeout restarts at every step (name lookup, connect, send,
# read), so a bad network could keep a blind person waiting much longer.
SECOND_OPINION_S = 4.0
_second = ThreadPoolExecutor(max_workers=2, thread_name_prefix="second-opinion")


def second_opinion(audio_bytes: bytes, mime_type: str) -> str:
    """What Groq's Whisper hears in words that made no command; "" when it
    can't be asked (offline, no key, or AEROGRAPH_STT_ENGINE=local)."""
    if not GROQ_API_KEY or STT_ENGINE == "local":
        return ""
    try:
        return _second.submit(_transcribe_groq, audio_bytes, mime_type, "en",
                              prompt=_HINT, timeout=SECOND_OPINION_S).result(SECOND_OPINION_S)
    except Exception as exc:
        logger.info("No second opinion on the words: %s", redact_secrets(str(exc)) or type(exc).__name__)
        return ""


def transcribe_audio_bytes(
    audio_bytes: bytes,
    *,
    mime_type: str = "audio/webm",
    language: Optional[str] = "en",
) -> str:
    """Transcribe raw audio bytes with the first engine that works.

    ``language=None`` auto-detects the spoken language.

    Returns ``""`` when the audio holds no recognisable speech.

    Raises
    ------
    RuntimeError
        If no speech-to-text engine could run at all.
    """
    errors: list[str] = []
    foreign = ""
    for name, make in _engines(language, mime_type):
        try:
            text = make(audio_bytes)()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            logger.warning("%s speech-to-text failed (%s); trying the next engine.",
                           name, redact_secrets(str(exc)))
            continue
        logger.debug("%s STT: %r", name, text)
        # Parakeet guesses the language itself: an accented "stop" came out in Cyrillic.
        if language == "en" and _other_alphabet(text):
            foreign = foreign or text
            continue
        return text
    if foreign:
        return foreign
    if not GROQ_API_KEY:
        errors.append("GROQ_API_KEY is not set")
    raise RuntimeError(f"Speech-to-text is unavailable ({'; '.join(errors)}).")
