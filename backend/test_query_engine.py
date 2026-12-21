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


def test_llm_failures_log_one_short_warning_a_minute(
    sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    sid = _kitchen(sg)

    def no_key(*_a, **_k):
        raise RuntimeError("NVIDIA_API_KEY is not set")

    clock = {"now": 1000.0}
    monkeypatch.setattr(qe, "llm_ask", no_key)
    monkeypatch.setattr(qe, "_last_llm_warning", float("-inf"))
    monkeypatch.setattr(qe, "_monotonic", lambda: clock["now"])
    engine = _engine(sg, T0 + 3)

    def warnings() -> list[logging.LogRecord]:
        return [r for r in caplog.records
                if r.name == "aerograph.query_engine" and r.levelno >= logging.WARNING]

    with caplog.at_level(logging.WARNING, logger="aerograph.query_engine"):
        for _ in range(5):
            assert engine.answer_detailed("Should I go left?", session_id=sid)["source"] == "memory"
        assert len(warnings()) == 1
        record = warnings()[0]
        assert "NVIDIA_API_KEY is not set" in record.getMessage()
        assert record.exc_info is None  # no traceback at WARNING level

        clock["now"] += 61
        engine.answer_detailed("Should I go left?", session_id=sid)
        assert len(warnings()) == 2

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="aerograph.query_engine"):
        engine.answer_detailed("Should I go left?", session_id=sid)
    assert any(r.exc_info for r in caplog.records if r.levelno == logging.DEBUG)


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


# --- phrasing table --------------------------------------------------------
# Each row: question, expected intent, and the classes the object phrase must
# resolve to ([] for things the detector honestly can't see). Questions with
# intent None must reach the LLM instead of a wrong memory answer.

_PHRASINGS = [
    # objects the detector knows
    ("Where is my cup?", "where", ["cup"]),
    ("where's my phone", "where", ["cell phone"]),
    ("where did I leave my phone yesterday", "where", ["cell phone"]),
    ("where did I put my laptop this morning", "where", ["laptop"]),
    ("Where is my phone, I can't find it", "where", ["cell phone"]),
    ("where is my phone that I left in the kitchen", "where", ["cell phone"]),
    ("Is there a chair near me?", "where", ["chair"]),
    ("Is there a cup on the table?", "where", ["cup"]),
    ("Where is the cup on the table?", "where", ["cup"]),
    ("where is my cup now", "where", ["cup"]),
    ("Have you seen my red coffee mugs?", "where", ["cup"]),
    ("find me a chair please", "where", ["chair"]),
    ("Can you find my bag?", "where", ["handbag", "backpack", "suitcase"]),
    ("is there a glass of water", "where", ["cup"]),
    ("where is the TV remote", "where", ["remote"]),
    ("where is the bathroom", "where", ["toilet"]),
    ("look for my umbrella", "where", ["umbrella"]),
    ("where is my coffee", "where", ["cup"]),
    ("are there any people here", "where", ["person"]),
    ("is there anyone in the room", "where", ["person"]),
    ("where's the nearest chair", "where", ["chair"]),
    ("where is my pair of scissors", "where", ["scissors"]),
    ("Are there chairs in the kitchen?", "where", ["chair"]),
    ("did you see where I put my laptop", "where", ["laptop"]),
    # everyday things the detector can't see: honest answer, no guessing
    ("where are my glasses", "where", []),
    ("where are my reading glasses", "where", []),
    ("where are my keys", "where", []),
    ("did you see where I put my keys", "where", []),
    ("where's my wallet", "where", []),
    ("Where's my phone charger?", "where", []),
    ("where are the stairs", "where", []),
    # the user's own surroundings
    ("What's in front of me?", "around", None),
    ("what's around me right now", "around", None),
    ("tell me what's around me", "around", None),
    ("what can you see", "around", None),
    ("is there anything here", "around", None),
    ("describe my surroundings", "around", None),
    ("Where am I?", "around", None),
    # everything else goes to the LLM
    ("where can I sit", None, None),
    ("is there a car coming", None, None),
    ("Is there a bus coming?", None, None),
    ("What's in front of the TV?", None, None),
    ("what do you see on the table", None, None),
    ("is there anything on the table", None, None),
    ("What's on the table?", None, None),
    ("where should I put my bag", None, None),
    ("where did i leave it", None, None),
    ("where is the dog", None, None),
    ("what is the weather", None, None),
    ("Is my mug still on the desk?", None, None),
]


@pytest.mark.parametrize("question,intent,classes", _PHRASINGS)
def test_phrasing_table(question: str, intent: str | None, classes: list[str] | None) -> None:
    got_intent, phrase = parse_intent(question)
    assert got_intent == intent
    if intent == "where":
        assert resolve_classes(phrase) == classes
    else:
        assert phrase == ""


def test_glasses_are_not_cups(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    answer = _engine(sg, T0 + 3).answer("where are my glasses", session_id=sid)
    assert answer.startswith("I can't recognise glasses yet.")


def test_object_on_furniture_answers_about_the_object(sg: SpatialGraph, no_llm: None) -> None:
    sid = _kitchen(sg)
    answer = _engine(sg, T0 + 3).answer("Is there a cup on the table?", session_id=sid)
    assert answer.startswith("Your cup is at 2 o'clock")


@pytest.mark.parametrize("question", ["where can I sit", "is there a car coming",
                                      "What's in front of the TV?"])
def test_open_questions_reach_the_llm(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch,
                                      question: str) -> None:
    sid = _kitchen(sg)
    monkeypatch.setattr(qe, "llm_ask", lambda *_a, **_k: "From the LLM.")
    res = _engine(sg, T0 + 3).answer_detailed(question, session_id=sid)
    assert res == {"answer": "From the LLM.", "source": "llm", "intent": None}


def test_offline_answers_stay_honest(sg: SpatialGraph, monkeypatch: pytest.MonkeyPatch,
                                    tmp_path: Path) -> None:
    sid = sg.start_session("lounge")["session_id"]
    _feed(sg, sid, [_det("couch", 320, 300, 300, 200)], T0)

    def failing(*_a, **_k):
        raise RuntimeError("offline")

    monkeypatch.setattr(qe, "llm_ask", failing)
    engine = _engine(sg, T0 + 3)
    sit = engine.answer("where can I sit", session_id=sid)
    assert sit.startswith("I'm offline right now, so this is from memory. The couch is at 12 o'clock")
    fresh = SpatialGraph(sessions_dir=tmp_path / "fresh")
    empty = fresh.start_session("hall")["session_id"]
    assert _engine(fresh, T0 + 3).answer("where can I sit", session_id=empty) == (
        "I'm offline right now, so this is from memory. I haven't seen a seat yet. "
        "Try turning slowly so the camera can look around.")
    dog = engine.answer("where is the dog", session_id=sid)
    assert dog == ("I'm offline right now and can't find the dog from memory. "
                   "I can find everyday things like cups, phones, bags, chairs and laptops.")


# --- object identities (pipeline.identity) ----------------------------------

class _Identities:
    def __init__(self, by_session: dict) -> None:
        self.by_session = by_session

    def identities(self, session_id: str) -> list[dict]:
        return self.by_session.get(session_id, [])


def test_context_tells_the_model_which_chair_is_which(sg, monkeypatch) -> None:
    from backend.pipeline import registry

    sid = _kitchen(sg)
    monkeypatch.setattr(registry, "identity_worker", _Identities({sid: [
        {"label": "chair 1", "class": "chair", "status": "confirmed", "sightings": 4,
         "first_seen": T0, "last_seen": T0 + 50, "last_center": [0.15, 0.6], "seen_with": ["table"]},
        {"label": "chair 2", "class": "chair", "status": "confirmed", "sightings": 2,
         "first_seen": T0, "last_seen": T0 + 10, "last_center": [0.85, 0.6], "seen_with": []},
        {"label": "cup 1", "class": "cup", "status": "provisional", "sightings": 1,
         "first_seen": T0, "last_seen": T0, "last_center": [0.5, 0.5], "seen_with": []},
    ]}))
    context = _engine(sg, T0 + 60)._build_context(sid, "kitchen", "how many chairs are there?")
    assert "2 different chairs" in context
    assert "chair 1: on the left, seen 10 s ago, near table" in context
    assert "chair 2: on the right, seen 50 s ago" in context
    assert "cup 1" not in context


def test_context_without_identities_is_unchanged(sg, monkeypatch) -> None:
    from backend.pipeline import registry

    sid = _kitchen(sg)
    monkeypatch.setattr(registry, "identity_worker", None)
    context = _engine(sg, T0 + 60)._build_context(sid, "kitchen", "where is my cup?")
    assert "different" not in context


def test_find_returns_none_when_nothing_is_known(sg: SpatialGraph, no_llm: None) -> None:
    old = sg.start_session("kitchen")["session_id"]
    _feed(sg, old, [_det("remote", 300, 300)], T0)
    sg.stop_session(old)
    sid = _kitchen(sg)
    engine = _engine(sg, T0 + 600)
    assert engine.find("cup", session_id=sid).startswith("I saw your cup")
    assert engine.find("keys", session_id=sid) is None
    assert engine.find("umbrella", session_id=sid) is None
    assert engine.find("remote", session_id=sid, location_name="kitchen").startswith(
        "I haven't seen your remote during this visit.")
    assert engine.find("remote", session_id=sid, include_past=False) is None
    assert engine.find("cup", session_id="") is None
