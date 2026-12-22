"""What changed: said once on arrival, and on request, without sessions."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from backend.pipeline.auto_walk import AutoWalk
from backend.pipeline.object_memory import spoken_memory_changes
from backend.pipeline.phone_link import PhoneLink
from backend.pipeline.spatial_graph import SpatialGraph
from backend.pipeline.what_changed import changes_text
from backend.test_auto_walk import FakeCamera


def _c(status, spoken, cls, before="", now="", hazard=False, confidence="sure"):
    return {"label": spoken, "spoken": spoken, "cls": cls, "status": status, "before": before,
            "now": now, "hazard": hazard, "confidence": confidence}


def test_hazards_first_then_out_of_place_moved_missing_new_back() -> None:
    changes = [
        _c("moved", "your cup", "cup", "near the desk", "near the bed"),
        _c("missing", "your remote", "remote", "near the couch"),
        _c("out_of_place", "the chair", "chair", "near the desk", "near the door"),
        _c("new", "a backpack", "backpack", now="ahead of you", hazard=True),
        _c("back", "your bag", "handbag", now="on your left"),
    ]
    assert spoken_memory_changes(changes, max_items=3, when="since yesterday") == (
        "Since yesterday: Careful, there's a new backpack ahead of you. "
        "The chair is not near the desk where it usually is; it's near the door. "
        "Your cup moved: it was near the desk, now it's near the bed. "
        "Say what changed for more."
    )
    assert spoken_memory_changes(changes, max_items=6, when="") == (
        "Careful, there's a new backpack ahead of you. "
        "The chair is not near the desk where it usually is; it's near the door. "
        "Your cup moved: it was near the desk, now it's near the bed. "
        "I don't see your remote near the couch. "
        "Your bag is back, on your left."
    )


def test_unsure_changes_say_i_think() -> None:
    text = spoken_memory_changes([_c("moved", "the chair", "chair", "near the desk", "near the door",
                                     confidence="unsure")], when="")
    assert text == "I think the chair moved: it was near the desk, now it's near the door."


def test_no_changes_is_silence() -> None:
    assert spoken_memory_changes([], when="since yesterday") == ""


class FakeMemory:
    def __init__(self, changes, previous_ts=None) -> None:
        self._changes = changes
        self._previous_ts = previous_ts

    def is_walking(self, sid):
        return True

    def previous_walk_ts(self, sid):
        return self._previous_ts

    def changes(self, sid):
        return self._changes


DAY = 86_400.0


def test_memory_changes_come_first() -> None:
    now = 10 * DAY + 12 * 3600
    memory = FakeMemory([_c("moved", "your cup", "cup", "near the desk", "near the bed")], previous_ts=now - DAY)
    text, changed = changes_text(memory, None, None, "s2", "bedroom", 3, now=now)
    assert changed and text.startswith("Since yesterday: Your cup moved")


def test_nothing_changed_is_said_only_on_request() -> None:
    now = 10 * DAY + 12 * 3600
    memory = FakeMemory([], previous_ts=now - DAY)
    assert changes_text(memory, None, None, "s2", "bedroom", 3, now=now) == (
        "Nothing has changed since yesterday in what I can see.", False)


class FakeDiff:
    def __init__(self, result) -> None:
        self.result = result

    def compare_live_to_location(self, place, snapshot, sid):
        return self.result


def test_without_memory_history_the_live_comparison_is_used() -> None:
    now = 10 * DAY + 12 * 3600
    memory = FakeMemory([], previous_ts=None)
    result = {"reference_session": {"started_at": now - DAY}, "live": True, "changes": [
        {"status": "new", "object": "backpack", "category": "hazard", "note": "",
         "where": {"phrase": "ahead of you, within reach"}},
    ]}
    text, changed = changes_text(memory, FakeDiff(result), {"timestamp": now}, "s2", "bedroom", 3, now=now)
    assert changed and "backpack" in text
    assert changes_text(memory, FakeDiff(None), {"timestamp": now}, "s2", "bedroom", 3, now=now) is None
    assert changes_text(None, None, None, "s2", "bedroom", 3, now=now) is None


def _walk(tmp_path: Path, answers):
    sg = SpatialGraph(sessions_dir=tmp_path)
    link = PhoneLink()
    calls = []

    def text_for(sid, place, max_items):
        calls.append((place, max_items))
        return answers

    walk = AutoWalk(sg, FakeCamera(), lambda: None, link, changes_text=text_for)
    walk.on_frame(0.0, np.zeros((8, 8, 3), dtype=np.uint8))
    link.drain()
    return walk, link, calls


def test_arrival_changes_are_said_once_in_each_room_eight_seconds_after_it_is_known(tmp_path: Path) -> None:
    walk, link, calls = _walk(tmp_path, ("Since yesterday: Your cup moved.", True))
    walk.set_place("bedroom")
    walk._place_known_at = 1.0
    walk.on_frame(5.0)
    walk.tick(5.0)
    assert calls == []
    walk.on_frame(9.5)
    walk.tick(9.5)
    walk.set_place("kitchen")
    walk.on_frame(30.0)
    walk.tick(30.0)
    changes = [e for e in link.drain() if e["type"] == "changes"]
    assert changes == [{"type": "changes", "text": "Since yesterday: Your cup moved."}] * 2
    assert calls == [("bedroom", 3), ("kitchen", 3)]


def test_nothing_changed_on_arrival_says_nothing(tmp_path: Path) -> None:
    walk, link, _ = _walk(tmp_path, ("Nothing has changed since yesterday in what I can see.", False))
    walk.set_place("bedroom")
    walk._place_known_at = 0.0
    walk.on_frame(9.0)
    walk.tick(9.0)
    assert [e for e in link.drain() if e["type"] == "changes"] == []


def test_what_changed_on_request(tmp_path: Path) -> None:
    walk, _, calls = _walk(tmp_path, ("Since yesterday: Your cup moved.", True))
    assert walk.what_changed() == "I don't know where you are yet. Say, for example, I'm in the kitchen."
    walk.set_place("bedroom")
    assert walk.what_changed() == "Since yesterday: Your cup moved."
    assert calls[-1] == ("bedroom", 6)

    first, _, _ = _walk(tmp_path, None)
    first.set_place("hall")
    assert first.what_changed() == "This is my first visit here, so I have nothing to compare with yet."
