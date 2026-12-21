"""The lasting object memory: REMIND's identities kept across walks, with
room-anchored positions, usual places, and honest changes."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from backend.pipeline.identity import IdentityTracker, Observation
from backend.pipeline.memory_store import MemoryStore
from backend.pipeline.object_memory import ObjectMemory

MODEL = "dino-test"


def _unit(seed: int, dim: int = 64) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=dim)
    return v / np.linalg.norm(v)


CUP, DESK, BED, DOOR = _unit(1), _unit(2), _unit(3), _unit(4)


def _tracker() -> IdentityTracker:
    return IdentityTracker(new_threshold=0.6, ambiguity_margin=0.02, context_weight=0.05)


def _memory(tmp_path: Path) -> ObjectMemory:
    return ObjectMemory(MemoryStore(tmp_path / "m.sqlite3"), MODEL, tracker_factory=_tracker)


def _o(cls, vec, x, y=0.5, side="ahead", distance="few_steps") -> Observation:
    return Observation(cls=cls, embedding=vec, center=(x, y), side=side, distance=distance)


def _walk(mem: ObjectMemory, sid: str, place: str, frame: list[Observation], *,
          t0: float = 0.0, frames: int = 3, end: bool = True) -> None:
    mem.begin_walk(sid, place)
    tracker = mem.tracker(sid)
    for k in range(frames):
        assignments = tracker.update(frame, ts=t0 + k)
        mem.record(sid, assignments, frame, ts=t0 + k)
    if end:
        mem.end_walk(sid)


def _by_status(changes, status):
    return [c for c in changes if c["status"] == status]


def test_first_visit_reports_no_changes(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6)], end=False)
    assert mem.changes("s1") == []


def test_remembered_object_is_matched_next_day(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    frame = [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6)]
    _walk(mem, "s1", "bedroom", frame)
    mem.begin_walk("s2", "bedroom")
    tracker = mem.tracker("s2")
    first = tracker.update(frame, ts=100)
    second = tracker.update(frame, ts=101)
    assert (first[0].label, first[0].status) == ("cup 1", "provisional")
    assert (second[0].label, second[0].status) == ("cup 1", "confirmed")
    assert second[0].memory_id is not None
    assert len(mem.store.objects("bedroom")) == 2


def test_moved_between_walks(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6), _o("bed", BED, 0.05, 0.95)])
    _walk(mem, "s2", "bedroom", [_o("cup", CUP, 0.1, 0.9), _o("desk", DESK, 0.6), _o("bed", BED, 0.05, 0.95)],
          t0=100, end=False)
    moved = _by_status(mem.changes("s2"), "moved")
    assert [(c["label"], c["before"], c["now"], c["confidence"]) for c in moved] == [
        ("cup 1", "near the desk", "near the bed", "sure")
    ]


def test_usual_place_and_out_of_place(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    near_desk = [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6), _o("door", DOOR, 0.1, 0.9)]
    for n in range(3):
        _walk(mem, f"s{n}", "bedroom", near_desk, t0=100 * n)
    assert mem.usual_place("cup 1") == "near the desk in the bedroom"

    _walk(mem, "s9", "bedroom", [_o("cup", CUP, 0.12, 0.88), _o("desk", DESK, 0.6), _o("door", DOOR, 0.1, 0.9)],
          t0=1000, end=False)
    changes = mem.changes("s9")
    out = _by_status(changes, "out_of_place")
    assert [(c["label"], c["before"], c["now"]) for c in out] == [("cup 1", "near the desk", "near the door")]
    assert _by_status(changes, "moved") == []


def test_missing_only_when_its_spot_was_in_view(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6), _o("bed", BED, 0.05, 0.95)])
    _walk(mem, "s2", "bedroom", [_o("desk", DESK, 0.6)], t0=100, end=False)
    missing = _by_status(mem.changes("s2"), "missing")
    assert [(c["label"], c["before"]) for c in missing] == [("cup 1", "near the desk")]

    mem.end_walk("s2")
    _walk(mem, "s3", "bedroom", [_o("bed", BED, 0.05, 0.95)], t0=200, end=False)
    assert _by_status(mem.changes("s3"), "missing") == []


def test_new_object_ahead_and_close_is_a_hazard(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("desk", DESK, 0.6)])
    _walk(mem, "s2", "bedroom", [_o("desk", DESK, 0.6), _o("backpack", _unit(9), 0.5, 0.8,
                                                            side="ahead", distance="within_reach")],
          t0=100, end=False)
    new = _by_status(mem.changes("s2"), "new")
    assert [(c["label"], c["hazard"]) for c in new] == [("backpack 1", True)]


def test_two_identical_chairs_never_swap_or_merge(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    a = _unit(30)
    p = _unit(31) - float(np.dot(_unit(31), a)) * a
    b = 0.99 * a + np.sqrt(1 - 0.99 ** 2) * p / np.linalg.norm(p)
    _walk(mem, "s1", "bedroom", [_o("chair", a, 0.2), _o("chair", b, 0.8),
                                 _o("desk", DESK, 0.25), _o("door", DOOR, 0.85)])
    assert sorted(o.label for o in mem.store.objects("bedroom") if o.cls == "chair") == ["chair 1", "chair 2"]

    _walk(mem, "s2", "bedroom", [_o("chair", b, 0.2), _o("chair", a, 0.8),
                                 _o("desk", DESK, 0.25), _o("door", DOOR, 0.85)], t0=100, end=False)
    changes = mem.changes("s2")
    assert not [c for c in changes if c["cls"] == "chair" and c["confidence"] == "sure"]
    assert not [c for c in changes if c["cls"] == "chair" and c["status"] == "missing"]
    assert len([o for o in mem.store.objects("bedroom") if o.cls == "chair"]) == 2


def test_people_are_never_stored(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("person", _unit(40), 0.5), _o("desk", DESK, 0.6)])
    assert [o.cls for o in mem.store.objects("bedroom")] == ["desk"]


def test_story_lists_sightings_newest_first(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6)])
    _walk(mem, "s2", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6)], t0=100)
    story = mem.story("cup 1")
    assert [s.session_id for s in story][:1] == ["s2"]
    assert story[0].ts > story[-1].ts
    assert mem.story("umbrella") == []


def test_not_walking_until_begin(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    assert not mem.is_walking("s1") and mem.tracker("s1") is None
    mem.begin_walk("s1", "bedroom")
    assert mem.is_walking("s1")
    mem.end_walk("s1")
    assert not mem.is_walking("s1")


def test_last_seen_text_names_the_spot_and_the_time(tmp_path: Path) -> None:
    mem = _memory(tmp_path)
    _walk(mem, "s1", "bedroom", [_o("cup", CUP, 0.5), _o("desk", DESK, 0.6)], t0=1000)
    assert mem.last_seen_text("cup", now=1600) == (
        "I last saw your cup near the desk in the bedroom, about 10 minutes ago.")
    assert mem.last_seen_text("desk", now=1600) == "I last saw the desk in the bedroom, about 10 minutes ago."
    assert mem.last_seen_text("umbrella", now=1600) is None
