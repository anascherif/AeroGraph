"""Which speech-to-text engine answers: Handy's offline Parakeet model first,
Groq in the cloud, then faster-whisper."""
from __future__ import annotations

import io
import math
import struct
import time
import wave

import pytest

from backend.pipeline import stt_engine


@pytest.fixture()
def engines(monkeypatch):
    calls: list[str] = []
    outcomes: dict[str, object] = {"parakeet": "parakeet text", "groq": "groq text", "whisper": "whisper text"}

    def make(name):
        def run(*_a, **_kw):
            calls.append(name)
            outcome = outcomes[name]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return run

    monkeypatch.setattr(stt_engine, "_transcribe_parakeet", make("parakeet"))
    monkeypatch.setattr(stt_engine, "_transcribe_groq", make("groq"))
    monkeypatch.setattr(stt_engine, "_transcribe_local", make("whisper"))
    monkeypatch.setattr(stt_engine, "parakeet_installed", lambda: True)
    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "k")
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "auto")
    return calls, outcomes


def test_questions_are_transcribed_offline_first(engines) -> None:
    calls, _ = engines
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "parakeet text"
    assert calls == ["parakeet"]


def test_groq_takes_over_when_the_offline_model_fails(engines) -> None:
    calls, outcomes = engines
    outcomes["parakeet"] = RuntimeError("model missing")
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "groq text"
    assert calls == ["parakeet", "groq"]


def test_any_language_answers_go_to_groq_first(engines) -> None:
    # Parakeet knows 25 European languages but not Arabic ("labas").
    calls, _ = engines
    assert stt_engine.transcribe_audio_bytes(b"audio", language=None) == "groq text"
    assert calls == ["groq"]


def test_the_cloud_can_be_preferred(engines, monkeypatch) -> None:
    calls, _ = engines
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "groq")
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "groq text"
    assert calls == ["groq"]


def test_offline_only_never_calls_the_cloud(engines, monkeypatch) -> None:
    calls, outcomes = engines
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "local")
    outcomes["parakeet"] = RuntimeError("broken")
    assert stt_engine.transcribe_audio_bytes(b"audio", language=None) == "whisper text"
    assert calls == ["parakeet", "whisper"]


def test_without_parakeet_installed_the_old_order_stays(engines, monkeypatch) -> None:
    calls, _ = engines
    monkeypatch.setattr(stt_engine, "parakeet_installed", lambda: False)
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "groq text"
    assert calls == ["groq"]


def test_every_engine_failing_raises(engines) -> None:
    _, outcomes = engines
    for name in outcomes:
        outcomes[name] = RuntimeError(name)
    with pytest.raises(RuntimeError, match="unavailable"):
        stt_engine.transcribe_audio_bytes(b"audio")


def _wav_bytes(seconds: float, rate: int = 48000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<hh", s, s)
            for s in (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(seconds * rate)))
        )
        w.writeframes(frames)
    return buf.getvalue()


def test_browser_audio_is_decoded_to_16khz_mono() -> None:
    pytest.importorskip("av")
    samples = stt_engine.decode_audio(_wav_bytes(0.5))
    assert samples.ndim == 1
    assert abs(len(samples) - 8000) < 400
    assert 0.1 < float(abs(samples).max()) <= 1.0


def _webm_bytes() -> bytes:
    import av
    import numpy as np

    out = io.BytesIO()
    with av.open(out, "w", format="webm") as container:
        stream = container.add_stream("libopus", rate=48000, layout="mono")
        frame = av.AudioFrame.from_ndarray(np.zeros((1, 48000), np.int16), format="s16", layout="mono")
        frame.rate = 48000
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            container.mux(packet)
    return out.getvalue()


@pytest.mark.parametrize("kept", [36, 120, 300])
def test_a_tap_too_short_to_hold_sound_is_silence(monkeypatch, kept) -> None:
    def must_not_run(*_args):
        raise AssertionError("a backup engine was tried")

    monkeypatch.setattr(stt_engine, "STT_ENGINE", "auto")
    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "")
    monkeypatch.setattr(stt_engine, "parakeet_installed", lambda: True)
    monkeypatch.setattr(stt_engine, "_transcribe_local", must_not_run)
    assert stt_engine.transcribe_audio_bytes(_webm_bytes()[:kept]) == ""


def test_another_alphabet_is_a_mishearing_when_english_is_spoken(engines) -> None:
    calls, outcomes = engines
    outcomes["parakeet"] = "Стоп."
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "groq text"
    assert calls == ["parakeet", "groq"]


def test_another_alphabet_is_kept_when_nothing_else_answers(engines) -> None:
    _, outcomes = engines
    outcomes.update(parakeet="Стоп.", groq=RuntimeError("offline"), whisper=RuntimeError("missing"))
    assert stt_engine.transcribe_audio_bytes(b"audio", language="en") == "Стоп."


def test_the_second_opinion_is_groq_with_a_hint_and_never_fails(engines, monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(stt_engine, "_transcribe_groq", lambda *a, **k: seen.append(k) or "take me to my cup")
    assert stt_engine.second_opinion(b"audio", "audio/webm") == "take me to my cup" and seen[0]["prompt"]
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "local")
    assert stt_engine.second_opinion(b"audio", "audio/webm") == "" and len(seen) == 1
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "auto")

    def broken(*_a, **_k):
        raise RuntimeError("no internet")
    monkeypatch.setattr(stt_engine, "_transcribe_groq", broken)
    assert stt_engine.second_opinion(b"audio", "audio/webm") == ""


def test_a_slow_second_opinion_is_not_waited_for(monkeypatch) -> None:
    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "key")
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "auto")
    monkeypatch.setattr(stt_engine, "SECOND_OPINION_S", 0.2, raising=False)
    monkeypatch.setattr(stt_engine, "_transcribe_groq", lambda *a, **k: time.sleep(1.5) or "late")
    start = time.monotonic()
    assert stt_engine.second_opinion(b"audio", "audio/webm") == ""
    assert time.monotonic() - start < 1.0


def test_the_cloud_client_is_ready_before_the_first_question(monkeypatch) -> None:
    made = []
    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "key")
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "auto")
    monkeypatch.setattr(stt_engine, "_get_groq_client", lambda: made.append(1))
    monkeypatch.setattr(stt_engine, "_get_parakeet", lambda: None)
    stt_engine.preload()
    assert made
    monkeypatch.setattr(stt_engine, "STT_ENGINE", "local")
    stt_engine.preload()
    assert len(made) == 1
