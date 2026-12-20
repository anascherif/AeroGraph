"""Tests for the query engine's memory fast path and LLM fallback.

Everything runs offline: the LLM call is monkeypatched and the spatial
graph lives in a temporary directory.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.pipeline import query_engine as qe
from backend.pipeline.query_engine import QueryEngine, parse_intent, resolve_classes
from backend.pipeline.spatial_graph import SpatialGraph

T0 = 1_750_000_000.0


def _det(cls: str, cx: float, cy: float, w: float = 60, h: float = 80) -> dict:
    return {"class": cls, "bbox": [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2],
            "centroid": [cx, cy], "confidence": 0.9}


def _feed(sg: SpatialGraph, sid: str, dets: list[dict], t0: float) -> None:
    for i in range(5):
        sg.add_detections(sid, dets, (480, 640), timestamp=t0 + i * 0.1)


@pytest.fixture()
def sg(tmp_path: Path) -> SpatialGraph:
    return SpatialGraph(sessions_dir=tmp_path)


@pytest.fixture()
def no_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("the LLM must not be called on the fast path")
    monkeypatch.setattr(qe, "llm_ask", boom)


def _engine(sg: SpatialGraph, now: float, snapshot: dict | None = None, **kw) -> QueryEngine:
    return QueryEngine(sg, live_snapshot=lambda: snapshot, clock=lambda: now, **kw)


def _kitchen(sg: SpatialGraph) -> str:
    sid = sg.start_session("kitchen")["session_id"]
    _feed(sg, sid, [_det("cup", 600, 300, 40, 60), _det("laptop", 320, 300, 160, 120)], T0)
    return sid


# --- intent parsing --------------------------------------------------------

@pytest.mark.parametrize("question,intent,obj", [
    ("Where is my cup?", "where", "cup"),
    ("where's the sofa", "where", "sofa"),
    ("Where did I leave my phone?", "where", "phone"),
    ("where have i put my laptop", "where", "laptop"),
    ("Have you seen my red coffee mugs?", "where", "red coffee mugs"),
    ("find my bag please", "where", "bag"),
    ("Is there anyone here?", "where", "anyone"),
    ("What's around me?", "around", ""),
    ("what do you see", "around", ""),
    ("Is there anything in front of me?", "around", ""),
    ("Describe the room", "around", ""),
    ("where did I put it", None, ""),
    ("What's the weather like?", None, ""),
    ("where is the nearest pharmacy open on sunday", None, ""),
])
def test_parse_intent(question: str, intent: str | None, obj: str) -> None:
    assert parse_intent(question) == (intent, obj)


@pytest.mark.parametrize("phrase,classes", [
    ("cup", ["cup"]),
    ("mugs", ["cup"]),
    ("red coffee mugs", ["cup"]),
    ("phone", ["cell phone"]),
    ("cell phones", ["cell phone"]),
    ("chairs", ["chair"]),
    ("fridge", ["refrigerator"]),
    ("table", ["dining table"]),
    ("people", ["person"]),
    ("knives", ["knife"]),
    ("bag", ["handbag", "backpack", "suitcase"]),
    ("keys", []),
    ("unicorn", []),
])
def test_resolve_classes(phrase: str, classes: list[str]) -> None:
    assert resolve_classes(phrase) == classes


# --- where answers ---------------------------------------------------------

def test_where_just_seen(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    res = _engine(sg, T0 + 3).answer_detailed("Where is my mug?", session_id=sid)
    assert res == {
        "answer": "Your cup is at 2 o'clock, close by, near the laptop.",
        "source": "memory",
        "intent": "where",
    }


def test_where_seen_a_while_ago(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    engine = _engine(sg, T0 + 40)
    assert engine.answer("where did I leave my cup", session_id=sid) == (
        "I saw your cup 40 seconds ago, near the laptop. It was at 2 o'clock, close by."
    )
    engine = _engine(sg, T0 + 300)
    assert engine.answer("where is my cup", session_id=sid).endswith(
        "from where you were facing then."
    )


def test_where_prefers_live_view(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    snap = {"timestamp": T0 + 100, "session_id": sid, "frame_shape": [480, 640],
            "detections": [_det("cup", 80, 300, 120, 200)]}
    answer = _engine(sg, T0 + 101, snap).answer("where's my cup", session_id=sid)
    assert answer == "Your cup is at 10 o'clock, within reach."


def test_where_ignores_stale_or_foreign_live_view(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    stale = {"timestamp": T0 + 10, "session_id": sid, "frame_shape": [480, 640],
             "detections": [_det("cup", 80, 300, 120, 200)]}
    assert "2 o'clock" in _engine(sg, T0 + 60, stale).answer("where is my cup", session_id=sid)
    foreign = {**stale, "timestamp": T0 + 59, "session_id": "session_other"}
    assert "2 o'clock" in _engine(sg, T0 + 60, foreign).answer("where is my cup", session_id=sid)


def test_where_falls_back_to_previous_visit(sg: SpatialGraph, no_llm: None) -> None:
    old = sg.start_session("kitchen")["session_id"]
    _feed(sg, old, [_det("remote", 300, 300), _det("couch", 320, 320, 400, 200)], T0)
    sg.stop_session(old)
    sid = sg.start_session("kitchen")["session_id"]
    _feed(sg, sid, [_det("chair", 300, 300)], T0 + 600)
    answer = _engine(sg, T0 + 610).answer(
        "where's the remote control", session_id=sid, location_name="kitchen")
    assert answer == (
        "I haven't seen your remote during this visit. "
        "I last saw it here about 10 minutes ago, near the couch."
    )


def test_where_unknown_and_unseen(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    engine = _engine(sg, T0 + 5)
    assert engine.answer("where are my keys", session_id=sid).startswith(
        "I can't recognise keys yet.")
    assert engine.answer("where is the umbrella", session_id=sid).startswith(
        "I haven't seen an umbrella yet.")
    assert engine.answer("is there anyone here", session_id=sid) == (
        "I haven't seen anyone during this visit.")


def test_where_person_is_never_your_person(sg: SpatialGraph, no_llm: None) -> None:
    sid = sg.start_session("hall")["session_id"]
    _feed(sg, sid, [_det("person", 320, 240, 120, 400), _det("chair", 100, 300)], T0)
    answer = _engine(sg, T0 + 2).answer("where is the person", session_id=sid)
    assert answer.startswith("Someone is at 12 o'clock")
    assert "your person" not in answer.lower()


# --- around answers --------------------------------------------------------

def test_around_live_orders_closest_first(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    snap = {"timestamp": T0 + 10, "session_id": sid, "frame_shape": [480, 640], "detections": [
        _det("cup", 600, 300, 40, 60),
        _det("chair", 320, 250, 300, 460),
        _det("chair", 60, 250, 40, 60),
        _det("bottle", 100, 300, 30, 60),
    ]}
    res = _engine(sg, T0 + 10, snap).answer_detailed("What's around me?", session_id=sid)
    assert res["source"] == "memory" and res["intent"] == "around"
    assert res["answer"] == (
        "I can see 2 chairs ahead of you, within reach, "
        "a bottle on your left, close by "
        "and a cup on your right, close by."
    )


def test_around_from_memory_without_live_view(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    answer = _engine(sg, T0 + 40).answer("what do you see", session_id=sid)
    assert answer.startswith("I don't have a live view right now. During this visit I've seen")
    assert "a cup" in answer and "a laptop" in answer
    assert answer.endswith("40 seconds ago.")


def test_around_with_nothing_seen(sg: SpatialGraph, no_llm: None) -> None:
    sid = sg.start_session("empty")["session_id"]
    assert _engine(sg, T0).answer("what's around me", session_id=sid).startswith(
        "I haven't recognised anything yet.")


# --- LLM path --------------------------------------------------------------

def test_llm_answer_uses_spatial_context(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = _kitchen(sg)
    seen: dict = {}

    def fake_ask(question: str, *, context: str = "") -> str:
        seen["context"] = context
        return "  The laptop is in front of the cup.  "

    monkeypatch.setattr(qe, "llm_ask", fake_ask)
    res = _engine(sg, T0 + 40).answer_detailed("Is the cup next to the laptop?", session_id=sid)
    assert res == {"answer": "The laptop is in front of the cup.", "source": "llm", "intent": None}
    assert "- cup (personal): 2 o'clock, close by, seen 40 s ago, near laptop" in seen["context"]


def test_llm_failure_falls_back_to_memory(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = _kitchen(sg)

    def failing(*_a, **_k):
        raise RuntimeError("LLM request failed.")

    monkeypatch.setattr(qe, "llm_ask", failing)
    res = _engine(sg, T0 + 3).answer_detailed("Is my mug still on the desk?", session_id=sid)
    assert res["source"] == "memory"
    assert res["answer"] == (
        "I'm offline right now, so this is from memory. "
        "Your cup is at 2 o'clock, close by, near the laptop."
    )

    res = _engine(sg, T0 + 3).answer_detailed("Should I go left?", session_id=sid)
    assert res["source"] == "memory"
    assert res["answer"].startswith("I'm offline right now, so this is from memory. ")


def test_llm_timeout_falls_back_to_memory(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = _kitchen(sg)

    def slow(*_a, **_k):
        time.sleep(0.5)
        return "too late"

    monkeypatch.setattr(qe, "llm_ask", slow)
    started = time.perf_counter()
    res = _engine(sg, T0 + 3, llm_timeout_s=0.05).answer_detailed(
        "Tell me about the laptop", session_id=sid)
    assert time.perf_counter() - started < 0.4
    assert res["source"] == "memory"
    assert "laptop" in res["answer"]


def test_llm_empty_answer_falls_back(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = _kitchen(sg)
    monkeypatch.setattr(qe, "llm_ask", lambda *_a, **_k: "   ")
    assert _engine(sg, T0 + 3).answer_detailed("hmm?", session_id=sid)["source"] == "memory"


def test_no_session(no_llm: None) -> None:
    engine = QueryEngine(object())
    assert engine.answer("where is my cup") == "No active session. Please start a session first."
