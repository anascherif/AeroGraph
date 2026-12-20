"""Tests for diff priority ordering, live not-in-view logic and the spoken
summary produced by the temporal diff engine."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.pipeline.spatial_graph import SpatialGraph
from backend.pipeline.temporal_diff import (
    TemporalDiff,
    change_priority,
    spoken_summary,
)


def _det(cls: str, cx: float, cy: float, w: float = 80, h: float = 80, conf: float = 0.9) -> dict:
    return {
        "class": cls,
        "bbox": [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2],
        "centroid": [cx, cy],
        "confidence": conf,
    }


def _feed(sg: SpatialGraph, sid: str, dets: list[dict], t0: float, frames: int = 10) -> None:
    for i in range(frames):
        sg.add_detections(sid, dets, (480, 640), timestamp=t0 + i * 0.1)


def _live(dets: list[dict], ts: float = 0.0) -> dict:
    out = []
    for d in dets:
        out.append({**d, "frame_w": 640, "frame_h": 480})
    return {"frame_shape": [480, 640], "detections": out, "timestamp": ts, "session_id": ""}


@pytest.fixture()
def sg(tmp_path: Path) -> SpatialGraph:
    return SpatialGraph(sessions_dir=tmp_path)


# --- priority --------------------------------------------------------------

def test_change_priority_puts_hazards_first() -> None:
    changes = [
        {"object": "tv", "status": "unchanged", "category": "anchor"},
        {"object": "cup", "status": "missing", "category": "personal"},
        {"object": "laptop", "status": "new", "category": "personal"},
        {"object": "chair", "status": "moved", "category": "anchor"},
        {"object": "table", "status": "context_changed", "category": "anchor"},
        {"object": "bottle", "status": "new", "category": "hazard"},
        {"object": "vase", "status": "missing", "category": "hazard"},
        {"object": "backpack", "status": "moved", "category": "hazard"},
    ]
    ordered = [c["object"] for c in sorted(changes, key=change_priority)]
    assert ordered == [
        "backpack",  # hazard, moved
        "bottle",    # hazard, new
        "chair",     # moved
        "laptop",    # new
        "cup",       # missing
        "vase",      # missing hazard is not urgent
        "table",     # context changed
        "tv",        # unchanged
    ]


def test_compare_orders_changes_and_adds_spoken(sg: SpatialGraph) -> None:
    t = time.time() - 3600
    ref = sg.start_session("kitchen")["session_id"]
    _feed(sg, ref, [_det("chair", 175, 310), _det("dining table", 350, 380), _det("cup", 320, 340)], t)
    sg.stop_session(ref)
    cur = sg.start_session("kitchen")["session_id"]
    _feed(sg, cur, [_det("chair", 400, 310), _det("dining table", 350, 380), _det("bottle", 325, 355)], t + 100)
    sg.stop_session(cur)

    result = TemporalDiff(sg).compare(ref, cur)
    statuses = [(c["object"], c["status"]) for c in result["changes"]]
    assert statuses[0] == ("bottle", "new")
    assert statuses[1] == ("chair", "moved")
    assert statuses[2] == ("cup", "missing")
    assert result["not_in_view"] == []
    assert result["summary"]["not_in_view"] == 0
    assert result["spoken"].startswith("3 changes ")
    assert "Careful, a bottle is new" in result["spoken"]
    # Stored-vs-stored diffs never claim a live direction.
    assert "ahead of you" not in result["spoken"]
    assert all("where" not in c for c in result["changes"])


# --- spoken summary --------------------------------------------------------

def _morning(hour: int = 9) -> float:
    base = time.localtime()
    return time.mktime((base.tm_year, base.tm_mon, base.tm_mday, hour, 0, 0, 0, 0, -1))


def test_spoken_summary_example() -> None:
    now = _morning(20)
    result = {
        "reference_session": {"started_at": _morning(9)},
        "live": True,
        "changes": [
            {"object": "cup", "status": "moved", "category": "personal",
             "movement": "a little to your right"},
            {"object": "suitcase", "status": "new", "category": "hazard",
             "where": {"phrase": "ahead of you, a few steps away"}},
            {"object": "tv", "status": "unchanged", "category": "anchor"},
        ],
    }
    assert spoken_summary(result, now=now) == (
        "2 changes since this morning. "
        "Careful, a suitcase is new, ahead of you, a few steps away. "
        "Your cup moved a little to your right."
    )


def test_spoken_summary_limits_items_and_counts_rest() -> None:
    now = _morning(20)
    changes = [
        {"object": c, "status": "missing", "category": "personal",
         "co_occurrence_before": ["dining table"]}
        for c in ("book", "cup", "laptop", "remote", "mouse")
    ]
    text = spoken_summary(
        {"reference_session": {"started_at": _morning(14)}, "changes": changes},
        max_items=2, now=now,
    )
    assert text.startswith("5 changes since this afternoon.")
    assert "Your book is no longer near the table." in text
    assert text.endswith("And 3 more changes.")
    assert text.count("no longer") == 2


def test_spoken_summary_nothing_changed_and_person_wording() -> None:
    now = _morning(20)
    ref = {"started_at": _morning(9)}
    assert spoken_summary({"reference_session": ref, "changes": []}, now=now) == \
        "Nothing has changed since this morning."
    assert spoken_summary({"reference_session": ref, "changes": [], "live": True}, now=now) == \
        "Nothing has changed since this morning in what I can see."
    text = spoken_summary({"reference_session": ref, "changes": [
        {"object": "person", "status": "new", "category": "personal",
         "where": {"phrase": "on your left, close by"}},
        {"object": "person", "status": "missing", "category": "personal"},
    ]}, now=now)
    assert "Someone is here, on your left, close by." in text
    assert "The person is not where it was." in text
    assert "your person" not in text.lower()
    assert spoken_summary(None) == ""
    assert spoken_summary({"changes": []}, now=now) == "Nothing has changed since last time."


# --- live diff: not in view vs missing -------------------------------------

def _two_scene_reference(sg: SpatialGraph) -> str:
    """Scene A: chair, tv, cup. Scene B (camera turned): couch, bed."""
    t = time.time() - 600
    ref = sg.start_session("home")["session_id"]
    _feed(sg, ref, [_det("chair", 150, 300), _det("tv", 320, 200), _det("cup", 500, 300)], t)
    _feed(sg, ref, [_det("couch", 200, 300), _det("bed", 450, 300)], t + 10)
    sg.stop_session(ref)
    return ref


def test_live_out_of_view_objects_are_not_missing(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    snap = _live([_det("chair", 150, 300), _det("tv", 320, 200), _det("cup", 500, 300)])
    result = TemporalDiff(sg).compare_live_to_location("home", snap)
    assert result["live"] is True
    assert sorted(result["not_in_view"]) == ["bed", "couch"]
    assert result["summary"]["missing"] == 0
    assert result["summary"]["not_in_view"] == 2
    assert result["spoken"].startswith("Nothing has changed")
    assert "couch" not in result["spoken"] and "bed" not in result["spoken"]
    # Neighbours that are merely out of view are not lost context.
    assert result["summary"]["context_changed"] == 0


def test_live_missing_when_expected_in_frame(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    snap = _live([_det("chair", 150, 300), _det("tv", 320, 200)])
    result = TemporalDiff(sg).compare_live_to_location("home", snap)
    missing = [c["object"] for c in result["changes"] if c["status"] == "missing"]
    assert missing == ["cup"]
    assert "Your cup is no longer near the" in result["spoken"]


def test_live_reanchors_on_camera_pan(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    td = TemporalDiff(sg)
    # Camera panned right: chair and tv shifted left by ~25 % of the frame.
    # The cup (was at x=0.78) should now be at ~0.53, still in view.
    snap = _live([_det("chair", 10, 300), _det("tv", 160, 200)])
    result = td.compare_live_to_location("home", snap)
    assert [c["object"] for c in result["changes"] if c["status"] == "missing"] == ["cup"]

    # Camera panned left: chair and tv shifted right by ~30 %, so the cup
    # would be past the right edge. It is out of view, not missing.
    snap = _live([_det("chair", 340, 300), _det("tv", 510, 200)])
    result = td.compare_live_to_location("home", snap)
    assert "cup" in result["not_in_view"]
    assert result["summary"]["missing"] == 0


def test_live_new_objects_get_a_position(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    snap = _live([
        _det("chair", 150, 300), _det("tv", 320, 200), _det("cup", 500, 300),
        _det("suitcase", 330, 330, w=200, h=260),
    ])
    result = TemporalDiff(sg).compare_live_to_location("home", snap)
    first = result["changes"][0]
    assert first["object"] == "suitcase" and first["status"] == "new"
    assert first["where"]["side"] == "ahead"
    assert first["where"]["clock"] == 12
    assert result["spoken"].startswith("1 change ")
    assert "Careful, a suitcase is new, ahead of you" in result["spoken"]


def test_live_duplicate_classes_keep_closest_box(sg: SpatialGraph) -> None:
    objs = TemporalDiff._live_objects(_live([
        _det("chair", 100, 300, w=40, h=40),
        _det("chair", 500, 300, w=200, h=300),
    ]))
    assert objs["chair"]["last_centroid"] == [500, 300]
    assert objs["chair"]["total_frames"] == 2


def test_live_without_previous_session_returns_none(sg: SpatialGraph) -> None:
    assert TemporalDiff(sg).compare_live_to_location("nowhere", _live([])) is None


def test_live_camera_turned_is_not_moved(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    td = TemporalDiff(sg)
    # Same room, nothing moved; the camera points further right, so every
    # object sits about 20 % further left in the frame than last time.
    snap = _live([_det("chair", 22, 300), _det("tv", 192, 200), _det("cup", 372, 300)])
    result = td.compare_live_to_location("home", snap)
    assert result["summary"]["moved"] == 0
    assert result["spoken"].startswith("Nothing has changed")


def test_live_reports_real_move_after_camera_turn(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    td = TemporalDiff(sg)
    # Camera turned (chair and tv shifted left by 128 px) and the cup was
    # also carried from the right of the tv to its left.
    snap = _live([_det("chair", 22, 300), _det("tv", 192, 200), _det("cup", 60, 300)])
    result = td.compare_live_to_location("home", snap)
    moved = [c["object"] for c in result["changes"] if c["status"] == "moved"]
    assert moved == ["cup"]


def test_live_without_visible_neighbours_is_never_moved(sg: SpatialGraph) -> None:
    _two_scene_reference(sg)
    # Only the cup is visible, far from where it was: we can't tell whether
    # it moved or the camera turned.
    snap = _live([_det("cup", 60, 300)])
    result = TemporalDiff(sg).compare_live_to_location("home", snap)
    assert result["summary"]["moved"] == 0
