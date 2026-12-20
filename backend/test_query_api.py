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

    def __init__(self, answer: str = "On the table.", source: str = "llm", intent=None) -> None:
        self._result = {"answer": answer, "source": source, "intent": intent}
        self.calls: list = []

    def answer_detailed(self, question, *, session_id="", location_name=""):
        self.calls.append((question, session_id, location_name))
        return dict(self._result)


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


def test_text_query_uses_active_session_and_reports_source(client, monkeypatch) -> None:
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    engine = FakeEngine("Your cup is ahead, close by.", source="memory", intent="where")
    _use_engine(monkeypatch, engine)
    r = client.post("/v1/query", json={"question": "where is my cup?"})
    assert r.status_code == 200
    assert r.json() == {
        "answer": "Your cup is ahead, close by.",
        "source": "memory",
        "intent": "where",
        "session_id": sid,
        "location_name": "",
    }
    assert engine.calls == [("where is my cup?", sid, "")]


def test_text_query_rejects_unsafe_session_id(client, monkeypatch) -> None:
    registry.spatial_graph.start_session("kitchen")
    engine = FakeEngine()
    _use_engine(monkeypatch, engine)
    for bad in ("../etc/passwd", "a/b", "x" * 80, "session 1"):
        r = client.post("/v1/query", json={"question": "hi", "session_id": bad})
        assert r.status_code == 400, bad
    r = client.post("/v1/query/voice", files=_audio(), data={"session_id": "../x"})
    assert r.status_code == 400
    assert engine.calls == []


def test_llm_failure_answers_from_memory_instead_of_503(client, monkeypatch) -> None:
    """With the real engine, a failing LLM still yields a 200 memory answer."""
    from backend.pipeline import query_engine as qe

    def boom(*_a, **_kw):
        raise RuntimeError("NVIDIA_API_KEY is not set")

    monkeypatch.setattr(qe, "llm_ask", boom)
    registry.spatial_graph.start_session("kitchen")
    r = client.post("/v1/query", json={"question": "how many chairs did I pass?"})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "memory"
    assert body["intent"] is None
    assert body["answer"]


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


def test_voice_returns_transcription_source_and_intent(client, monkeypatch) -> None:
    sid = registry.spatial_graph.start_session("kitchen")["session_id"]
    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", lambda *_a, **_kw: "where is my cup")
    _use_engine(monkeypatch, FakeEngine("I haven't seen a cup yet.", source="memory", intent="where"))
    r = client.post("/v1/query/voice", files=_audio())
    assert r.status_code == 200
    assert r.json() == {
        "answer": "I haven't seen a cup yet.",
        "source": "memory",
        "intent": "where",
        "transcription": "where is my cup",
        "session_id": sid,
    }


def test_stt_error_detail_is_redacted(client, monkeypatch) -> None:
    from backend import config

    registry.spatial_graph.start_session("kitchen")
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_supersecretvalue123")

    def leaky(*_a, **_kw):
        raise RuntimeError("Speech-to-text is unavailable (Groq: bad key gsk_supersecretvalue123).")

    monkeypatch.setattr(stt_engine, "transcribe_audio_bytes", leaky)
    r = client.post("/v1/query/voice", files=_audio())
    assert r.status_code == 503
    assert "gsk_supersecretvalue123" not in r.text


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
        "source": "llm",
        "intent": None,
        "transcription": "where is my cup",
        "session_id": sid,
        "spoken": True,
    }
    assert client.spoken == [("On the table.", "answer")]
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
