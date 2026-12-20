"""LLM client configuration and speech-to-text upload naming."""

from __future__ import annotations

import pytest

from backend.pipeline import llm_client, stt_engine


@pytest.mark.parametrize(
    ("mime", "expected"),
    [
        ("audio/webm;codecs=opus", "audio.webm"),
        ("audio/webm", "audio.webm"),
        ("audio/ogg; codecs=opus", "audio.ogg"),
        ("audio/mp4", "audio.mp4"),
        ("audio/x-m4a", "audio.m4a"),
        ("audio/mpeg", "audio.mp3"),
        ("audio/wav", "audio.wav"),
        ("audio/x-wav", "audio.wav"),
        ("AUDIO/WAVE", "audio.wav"),
        ("", "audio.webm"),
        (None, "audio.webm"),
        ("application/octet-stream", "audio.webm"),
    ],
)
def test_audio_filename_strips_codec_parameters(mime, expected) -> None:
    assert stt_engine.audio_filename(mime) == expected


def test_llm_client_uses_short_timeout(monkeypatch) -> None:
    captured: dict = {}

    class _FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(llm_client, "OpenAI", _FakeOpenAI)
    monkeypatch.setattr(llm_client, "NVIDIA_API_KEY", "test-key")
    monkeypatch.setattr(llm_client, "_client", None)

    llm_client._get_client()

    assert captured["timeout"] == llm_client.LLM_TIMEOUT_S
    assert captured["timeout"] <= 30
    assert captured["max_retries"] == llm_client.LLM_MAX_RETRIES
    assert captured["max_retries"] <= 1


def test_llm_ask_without_key_raises_runtime_error(monkeypatch) -> None:
    monkeypatch.setattr(llm_client, "NVIDIA_API_KEY", "")
    monkeypatch.setattr(llm_client, "_client", None)
    with pytest.raises(RuntimeError):
        llm_client.ask("where is my cup?")


def test_stt_without_any_backend_raises(monkeypatch) -> None:
    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "")

    def _no_local(*_a, **_kw):
        raise ImportError("faster_whisper not installed")

    monkeypatch.setattr(stt_engine, "_transcribe_local", _no_local)
    with pytest.raises(RuntimeError, match="unavailable"):
        stt_engine.transcribe_audio_bytes(b"\x00\x01", mime_type="audio/webm")


def test_stt_sends_clean_filename_to_groq(monkeypatch) -> None:
    seen: dict = {}

    class _Transcriptions:
        def create(self, *, model, file, language):
            seen["name"] = file.name
            return type("R", (), {"text": " hello "})()

    class _FakeGroq:
        audio = type("A", (), {"transcriptions": _Transcriptions()})()

    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "k")
    monkeypatch.setattr(stt_engine, "_groq_client", _FakeGroq())
    text = stt_engine.transcribe_audio_bytes(b"x", mime_type="audio/webm;codecs=opus")
    assert text == "hello"
    assert seen["name"] == "audio.webm"


def test_transcripts_and_answers_stay_out_of_info_logs(monkeypatch, caplog) -> None:
    import logging
    import types

    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "k")
    monkeypatch.setattr(stt_engine, "_transcribe_groq", lambda *_a: "my keys are under the bed")

    class _Completions:
        def create(self, **_kw):
            message = types.SimpleNamespace(content="Your keys are under the bed.")
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(message=message)],
                usage=types.SimpleNamespace(total_tokens=12),
            )

    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Completions()))
    monkeypatch.setattr(llm_client, "_get_client", lambda: fake)

    with caplog.at_level(logging.INFO):
        assert stt_engine.transcribe_audio_bytes(b"x") == "my keys are under the bed"
        assert llm_client.ask("where are my keys") == "Your keys are under the bed."
    assert "under the bed" not in caplog.text
    assert "12 tokens" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        stt_engine.transcribe_audio_bytes(b"x")
    assert "under the bed" in caplog.text


def test_llm_failure_log_is_redacted(monkeypatch, caplog) -> None:
    import logging
    import types

    from backend import config

    monkeypatch.setattr(config, "NVIDIA_API_KEY", "nvapi-very-secret-123")

    class _Completions:
        def create(self, **_kw):
            raise ValueError("401 for key nvapi-very-secret-123")

    fake = types.SimpleNamespace(chat=types.SimpleNamespace(completions=_Completions()))
    monkeypatch.setattr(llm_client, "_get_client", lambda: fake)
    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError):
        llm_client.ask("hi")
    assert "nvapi-very-secret-123" not in caplog.text
    assert "[redacted]" in caplog.text


@pytest.mark.parametrize("language,expected", [("en", {"language": "en"}), (None, {})])
def test_stt_language_reaches_groq_or_is_auto_detected(monkeypatch, language, expected) -> None:
    seen: dict = {}

    class _Transcriptions:
        def create(self, *, model, file, **options):
            seen.update(options)
            return type("R", (), {"text": "oui"})()

    class _FakeGroq:
        audio = type("A", (), {"transcriptions": _Transcriptions()})()

    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "k")
    monkeypatch.setattr(stt_engine, "_groq_client", _FakeGroq())
    assert stt_engine.transcribe_audio_bytes(b"x", language=language) == "oui"
    assert seen == expected


def test_stt_language_reaches_local_model(monkeypatch) -> None:
    seen: list = []

    class _Model:
        def transcribe(self, _audio, language=None):
            seen.append(language)
            return [type("S", (), {"text": " ja "})()], None

    monkeypatch.setattr(stt_engine, "GROQ_API_KEY", "")
    monkeypatch.setattr(stt_engine, "_local_model", _Model())
    assert stt_engine.transcribe_audio_bytes(b"x", language=None) == "ja"
    assert stt_engine.transcribe_audio_bytes(b"x") == "ja"
    assert seen == [None, "en"]
