"""Walks that start and stop by themselves from the phone's frames."""
from __future__ import annotations

from pathlib import Path

from backend.pipeline.auto_walk import UNKNOWN_PLACE, AutoWalk
from backend.pipeline.phone_link import PhoneLink, nearby_items
from backend.pipeline.spatial_graph import SpatialGraph


class FakeCamera:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []

    def start_recording(self, sid: str) -> bool:
        self.started.append(sid)
        return True

    def stop_recording(self, sid: str, *, next_session_id: str = "") -> None:
        self.stopped.append(sid)


class FakeMemory:
    def __init__(self) -> None:
        self.walks: dict[str, str] = {}
        self.ended: list[str] = []

    def begin_walk(self, sid: str, place: str) -> None:
        self.walks[sid] = place

    def end_walk(self, sid: str) -> None:
        self.walks.pop(sid, None)
        self.ended.append(sid)

    def is_walking(self, sid: str) -> bool:
        return sid in self.walks


def _walk(tmp_path: Path, memory=None):
    sg = SpatialGraph(sessions_dir=tmp_path)
    cam, link = FakeCamera(), PhoneLink()
    box = {"memory": memory}
    walk = AutoWalk(sg, cam, lambda: box["memory"], link, idle_stop_s=120.0)
    return walk, sg, cam, link, box


def _types(events):
    return [(e["type"], e.get("state") or e.get("name")) for e in events]


def test_first_frame_starts_one_walk(tmp_path: Path) -> None:
    walk, sg, cam, link, _ = _walk(tmp_path)
    walk.on_frame(0.0)
    walk.on_frame(0.2)
    assert len(sg.active_session_ids()) == 1
    assert cam.started == [walk.session_id]
    assert sg.get_location_name(walk.session_id) == UNKNOWN_PLACE
    events = link.drain()
    assert _types(events) == [("walk", "started")]
    assert events[0]["session_id"] == walk.session_id


def test_idle_two_minutes_ends_walk(tmp_path: Path) -> None:
    memory = FakeMemory()
    walk, sg, cam, link, _ = _walk(tmp_path, memory)
    walk.on_frame(0.0)
    sid = walk.session_id
    walk.set_place("kitchen")
    link.drain()
    walk.tick(119.0)
    assert sg.active_session_ids() == [sid]
    walk.tick(121.0)
    assert sg.active_session_ids() == [] and cam.stopped == [sid]
    # Once when the room became known, once when the walk ended.
    assert memory.ended == [sid, sid] and walk.session_id == ""
    assert _types(link.drain()) == [("walk", "ended")]


def test_reconnect_within_two_minutes_keeps_walk(tmp_path: Path) -> None:
    walk, sg, cam, link, _ = _walk(tmp_path)
    for t in (0.0, 1.0, 2.0):
        walk.on_frame(t)
    sid = walk.session_id
    walk.tick(100.0)
    walk.on_frame(100.0)
    walk.tick(130.0)
    assert walk.session_id == sid and sg.active_session_ids() == [sid]
    assert cam.started == [sid]
    assert _types(link.drain()) == [("walk", "started")]


def test_set_place_renames_and_seeds_memory(tmp_path: Path) -> None:
    memory = FakeMemory()
    walk, sg, _, link, _ = _walk(tmp_path, memory)
    walk.on_frame(0.0)
    link.drain()
    walk.set_place("kitchen")
    assert sg.get_location_name(walk.session_id) == "kitchen"
    assert memory.walks == {walk.session_id: "kitchen"} and walk.place == "kitchen"
    assert link.drain() == [{"type": "place", "name": "kitchen", "how": "told"}]

    in_the_kitchen = walk.session_id
    walk.set_place("bedroom")
    assert memory.ended[:2] == [in_the_kitchen, in_the_kitchen]
    assert memory.walks == {walk.session_id: "bedroom"} and walk.session_id != in_the_kitchen


def test_memory_loaded_later_starts_the_walk_on_the_next_tick(tmp_path: Path) -> None:
    walk, _, _, _, box = _walk(tmp_path)
    walk.on_frame(0.0)
    walk.set_place("kitchen")
    memory = FakeMemory()
    box["memory"] = memory
    walk.tick(1.0)
    assert memory.walks == {walk.session_id: "kitchen"}


def test_place_said_before_any_frame_is_used_for_the_next_walk(tmp_path: Path) -> None:
    walk, sg, _, _, _ = _walk(tmp_path)
    walk.set_place("hall")
    walk.on_frame(0.0)
    assert sg.get_location_name(walk.session_id) == "hall"


def test_rename_session_persists(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("Unknown place")["session_id"]
    assert sg.rename_session(sid, "kitchen")
    sg.stop_session(sid)
    assert SpatialGraph(sessions_dir=tmp_path).get_location_name(sid) == "kitchen"
    assert sg.rename_session(sid, "bedroom")
    assert SpatialGraph(sessions_dir=tmp_path).get_location_name(sid) == "bedroom"
    assert not sg.rename_session("session_missing", "x")


def test_link_keeps_the_newest_events() -> None:
    link = PhoneLink(maxlen=3)
    for i in range(5):
        link.publish({"type": "n", "i": i})
    assert [e["i"] for e in link.drain()] == [2, 3, 4]
    assert link.drain() == []


def test_nearby_items_are_closest_first_without_people() -> None:
    dets = [
        {"class": "person", "bbox": [0, 0, 600, 470]},
        {"class": "chair", "bbox": [500, 100, 640, 480]},
        {"class": "cup", "bbox": [300, 200, 330, 230]},
    ]
    items = nearby_items(dets, 640, 480)
    assert [i["class"] for i in items] == ["chair", "cup"]
    assert items[0]["side"] == "right"
    assert set(items[0]) == {"class", "side", "distance"}
