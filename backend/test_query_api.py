"""Query API error handling with fake STT / LLM."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import query as query_api
from backend.pipeline import registry, stt_engine, tts_engine
from backend.pipeline.spatial_graph import SpatialGraph


class FakeEngine:
    """Stands in for QueryEngine so these tests only exercise the API layer."""

    def __init__(self, answer: str = "On the table.", error: str = "") -> None:
        self._answer = answer
        self._error = error

    def answer(self, question, *, session_id="", location_name=""):
        if self._error:
            raise RuntimeError(self._error)
        return self._answer


def _use_engine(monkeypatch, engine: FakeEngine) -> None:
    monkeypatch.setattr(query_api, "_get_engine", lambda: engine)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    sg = SpatialGraph(sessions_dir=tmp_path)
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", None)
    monkeypatch.setattr(registry, "keyframe_index_status", "missing packages: torch")
    monkeypatch.setattr(query_api, "_query_engine", None)
    spoken: list = []
    monkeypatch.setattr(tts_engine, "speak_async", lambda text, priority=False: spoken.append((text, priority)))
    app = FastAPI()
    app.include_router(query_api.router)
    with TestClient(app) as c:
        c.spoken = spoken
        yield c


def _audio():
    return {"audio": ("q.webm", b"\x1a\x45\xdf\xa3fake", "audio/webm;codecs=opus")}


def test_text_query_without_any_session_is_400(client) -> None:
    r = client.post("/v1/query", json={"question": "where is my cup?"})
    assert r.status_code == 400


def test_text_query_uses_active_session_and_maps_llm_failure_to_503(client, monkeypatch) -> None:
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]

    _use_engine(monkeypatch, FakeEngine(error="The language model did not answer."))
    r = client.post("/v1/query", json={"question": "where is my cup?"})
    assert r.status_code == 503
    assert "did not answer" in r.json()["detail"]

    _use_engine(monkeypatch, FakeEngine())
    r = client.post("/v1/query", json={"question": "where is my cup?"})
    assert r.status_code == 200
    assert r.json()["session_id"] == sid


def test_voice_stt_unavailable_is_503_json(client, monkeypatch) -> None:
    registry.spatial_graph.start_session("kitchen")

    def unavailable(*_a, **_kw):
        raise RuntimeError("Speech-to-text is unavailable (GROQ_API_KEY is not set).")

    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", unavailable)
    r = client.post("/v1/query/voice", files=_audio())
    assert r.status_code == 503
    assert "Speech-to-text" in r.json()["detail"]


def test_voice_silence_is_422(client, monkeypatch) -> None:
    registry.spatial_graph.start_session("kitchen")
    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", lambda *_a, **_kw: "")
    r = client.post("/v1/query/voice", files=_audio())
    assert r.status_code == 422


def test_voice_llm_failure_is_503(client, monkeypatch) -> None:
    registry.spatial_graph.start_session("kitchen")
    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", lambda *_a, **_kw: "where is my cup")
    _use_engine(monkeypatch, FakeEngine(error="NVIDIA_API_KEY is not set"))
    r = client.post("/v1/query/voice", files=_audio())
    assert r.status_code == 503


def test_speak_answers_and_queues_priority_speech(client, monkeypatch) -> None:
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    seen_mime = []

    def fake_stt(audio_bytes, *, mime_type):
        seen_mime.append(mime_type)
        return "where is my cup"

    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", fake_stt)
    _use_engine(monkeypatch, FakeEngine())
    r = client.post("/v1/query/speak", files=_audio())
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "answer": "On the table.",
        "transcription": "where is my cup",
        "session_id": sid,
        "spoken": True,
    }
    assert client.spoken == [("On the table.", True)]
    assert seen_mime == ["audio/webm;codecs=opus"]


def test_empty_and_oversized_audio_rejected(client, monkeypatch) -> None:
    registry.spatial_graph.start_session("kitchen")
    r = client.post("/v1/query/voice", files={"audio": ("q.webm", b"", "audio/webm")})
    assert r.status_code == 400
    monkeypatch.setattr(query_api, "MAX_AUDIO_BYTES", 8)
    r = client.post("/v1/query/voice", files={"audio": ("q.webm", b"0123456789", "audio/webm")})
    assert r.status_code == 413


def test_visual_search_reports_why_it_is_unavailable(client) -> None:
    r = client.post("/v1/query/visual_search", json={"query_text": "red mug"})
    assert r.status_code == 200
    assert r.json()["error"] == "Visual search is not available: missing packages: torch."
