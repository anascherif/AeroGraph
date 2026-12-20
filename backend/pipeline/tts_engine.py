"""Text-to-speech for AeroGraph.

All speech goes through one worker thread that owns the speech engine, so
utterances never overlap and COM objects never cross threads.

Backends, picked on first use:

* **SAPI5** (Windows, via comtypes). We drive ``SAPI.SpVoice`` directly
  because pyttsx3's ``setProperty('voice')`` is a no-op on recent Windows
  builds. Supports instant interruption.
* **pyttsx3** (macOS NSSpeech, Linux eSpeak) when installed.
* **silent**: logs the text. Used when no engine is available so the rest
  of the backend keeps working on headless machines.

Public API:

* ``speak(text, priority=False)``: block until the text has been spoken.
* ``speak_async(text, priority=False)``: queue the text and return at once.
* ``save_to_file(text, path)``: render to a 16 kHz mono .wav file.
* ``stop()``: interrupt current speech and drop everything queued.

``priority=True`` is for messages that must be heard now (safety prompts,
hazard warnings): it interrupts whatever is being said and drops queued,
now stale, messages.

Voice selection: Windows often defaults to the OS language voice (French on
a French install). We pin the first English voice, or the one named by
``AEROGRAPH_TTS_VOICE_ID``.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from backend.config import TTS_VOICE_ID

logger = logging.getLogger("aerograph.tts")

# Voice-description hints we treat as English (the SAPI ``languages``
# attribute is empty on some installs).
_ENGLISH_NAME_HINTS = ("english", "zira", "aria", "david", "eva mobile", "mark mobile")

# SAPI SpeechVoiceSpeakFlags
_SVSF_ASYNC = 1
_SVSF_PURGE_BEFORE_SPEAK = 2
# SpFileStream: SSFMCreateForWrite = 3, SAFT16kHz16BitMono = 22
_SSFM_CREATE_FOR_WRITE = 3
_SAFT_16KHZ_16BIT_MONO = 22


@dataclass
class _Job:
    text: str
    path: Optional[str] = None  # render to file instead of the speaker
    generation: int = 0
    done: threading.Event = field(default_factory=threading.Event)
    error: Optional[BaseException] = None


# ---------------------------------------------------------------------------
# Backends (constructed and used only on the worker thread)
# ---------------------------------------------------------------------------
class _SilentBackend:
    name = "silent"

    def speak(self, text: str, should_stop: Callable[[], bool]) -> None:
        logger.debug("TTS (no engine available): %s", text)

    def save(self, text: str, path: str) -> None:
        raise RuntimeError("No text-to-speech engine is available on this machine.")

    def interrupt(self) -> None:
        pass


class _SapiBackend:
    name = "sapi5"

    def __init__(self) -> None:
        import comtypes
        import comtypes.client

        try:
            comtypes.CoInitialize()
        except OSError:
            pass  # already initialised on this thread
        self._client = comtypes.client
        self._voice = comtypes.client.CreateObject("SAPI.SpVoice")
        self._pin_voice()

    def _pin_voice(self) -> None:
        voices = self._voice.GetVoices()
        tokens = [voices.Item(i) for i in range(voices.Count)]

        def describe(token) -> str:
            try:
                return token.GetDescription() or ""
            except Exception:
                return ""

        target = None
        wanted = TTS_VOICE_ID.strip()
        if wanted:
            target = next((t for t in tokens if wanted in describe(t)), None)
        if target is None:
            target = next(
                (t for t in tokens if any(h in describe(t).lower() for h in _ENGLISH_NAME_HINTS)),
                None,
            )
        if target is None:
            logger.warning(
                "TTS: no English voice found; using the system default. "
                "Set AEROGRAPH_TTS_VOICE_ID to force one."
            )
            return
        self._voice.Voice = target
        try:
            self._voice.Rate = 1  # slightly faster than the default 0
        except Exception:
            pass
        logger.info("TTS: pinned voice to %s", describe(target) or "<unknown>")

    def speak(self, text: str, should_stop: Callable[[], bool]) -> None:
        self._voice.Speak(text, _SVSF_ASYNC)
        # Poll so a priority message can cut this one off mid-sentence.
        while not self._voice.WaitUntilDone(100):
            if should_stop():
                self._voice.Speak("", _SVSF_ASYNC | _SVSF_PURGE_BEFORE_SPEAK)
                return

    def save(self, text: str, path: str) -> None:
        stream = self._client.CreateObject("SAPI.SpFileStream")
        try:
            stream.Format.Type = _SAFT_16KHZ_16BIT_MONO
            stream.Open(str(path), _SSFM_CREATE_FOR_WRITE, False)
            self._voice.AudioOutputStream = stream
            self._voice.Speak(text, 0)
        finally:
            # Point output back at the speaker for later utterances.
            try:
                self._voice.AudioOutputStream = None
            except Exception:
                pass
            try:
                stream.Close()
            except Exception:
                pass

    def interrupt(self) -> None:
        pass  # handled on the worker thread inside speak()


class _Pyttsx3Backend:
    name = "pyttsx3"

    def __init__(self) -> None:
        import pyttsx3

        self._engine = pyttsx3.init()
        wanted = TTS_VOICE_ID.strip()
        if wanted:
            try:
                self._engine.setProperty("voice", wanted)
            except Exception:
                logger.warning("TTS: could not select voice %r", wanted)

    def speak(self, text: str, should_stop: Callable[[], bool]) -> None:
        self._engine.say(text)
        self._engine.runAndWait()

    def save(self, text: str, path: str) -> None:
        self._engine.save_to_file(text, str(path))
        self._engine.runAndWait()

    def interrupt(self) -> None:
        # pyttsx3 documents stop() as callable from another thread.
        try:
            self._engine.stop()
        except Exception:
            pass


def _create_backend():
    factories = [_SapiBackend, _Pyttsx3Backend] if sys.platform == "win32" else [_Pyttsx3Backend]
    for factory in factories:
        try:
            backend = factory()
            logger.info("TTS engine: %s", backend.name)
            return backend
        except Exception as exc:
            logger.info("TTS engine %s unavailable: %s", factory.name, exc)
    logger.warning(
        "No TTS engine available; speech is only logged at DEBUG level."
    )
    return _SilentBackend()


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
class _SpeechWorker:
    """Owns the engine and plays jobs one at a time.

    ``clear()`` bumps a generation counter: queued speech from an older
    generation is skipped and the utterance playing now is cut short.
    """

    def __init__(self, backend_factory=_create_backend) -> None:
        self._backend_factory = backend_factory
        self._backend = None
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._lock = threading.Lock()
        self._generation = 0
        self._thread: Optional[threading.Thread] = None

    def submit(self, job: _Job, priority: bool = False) -> _Job:
        with self._lock:
            if priority:
                self._clear_locked()
            job.generation = self._generation
            self._ensure_started_locked()
        self._queue.put(job)
        return job

    def clear(self) -> None:
        """Interrupt current speech and drop queued utterances."""
        with self._lock:
            self._clear_locked()

    def _clear_locked(self) -> None:
        self._generation += 1
        backend = self._backend
        if backend is not None:
            backend.interrupt()

    def _ensure_started_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="tts-worker", daemon=True)
            self._thread.start()

    def _is_stale(self, job: _Job) -> bool:
        return job.generation != self._generation

    def _run(self) -> None:
        backend = self._backend_factory()
        with self._lock:
            self._backend = backend
        while True:
            job = self._queue.get()
            try:
                if job.path is not None:
                    # File renders are never dropped; a caller is waiting on them.
                    backend.save(job.text, job.path)
                elif not self._is_stale(job):
                    backend.speak(job.text, lambda job=job: self._is_stale(job))
            except Exception as exc:  # reported to the caller; the worker keeps going
                job.error = exc
                logger.warning("TTS failed: %s", exc)
            finally:
                job.done.set()

    @property
    def backend_name(self) -> str:
        return getattr(self._backend, "name", "")


_worker = _SpeechWorker()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def speak_async(text: str, priority: bool = False) -> None:
    """Queue ``text`` to be spoken and return immediately."""
    if text and text.strip():
        _worker.submit(_Job(text=text.strip()), priority=priority)


def speak(text: str, priority: bool = False, timeout: float | None = 60.0) -> None:
    """Speak ``text`` and wait until it has finished (or been interrupted)."""
    if not text or not text.strip():
        return
    job = _worker.submit(_Job(text=text.strip()), priority=priority)
    job.done.wait(timeout)


def save_to_file(text: str, path: str | Path, timeout: float = 30.0) -> None:
    """Render ``text`` to a 16 kHz mono .wav file (Telegram voice notes).

    Raises ``RuntimeError`` if no engine is available or rendering fails.
    """
    if not text or not text.strip():
        return
    job = _worker.submit(_Job(text=text.strip(), path=str(path)))
    if not job.done.wait(timeout):
        raise RuntimeError("Text-to-speech rendering timed out.")
    if job.error is not None:
        raise RuntimeError(f"Text-to-speech rendering failed: {job.error}") from job.error


def stop() -> None:
    """Interrupt current speech and drop queued utterances."""
    _worker.clear()
