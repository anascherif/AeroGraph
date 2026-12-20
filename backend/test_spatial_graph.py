"""Concurrency, persistence and scene-splitting tests for SpatialGraph."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from backend.pipeline.spatial_graph import SpatialGraph


def _det(cls: str, x: int = 100) -> dict:
    return {
        "class": cls,
        "bbox": [x, 100, x + 40, 140],
        "centroid": [x + 20, 120],
        "confidence": 0.9,
    }


def test_concurrent_writer_and_readers_do_not_race(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path, scene_max_duration_s=0.05)
    sid = sg.start_session("kitchen")["session_id"]
    stop = threading.Event()
    errors: list[BaseException] = []
    classes = ["cup", "bottle", "chair", "book", "laptop", "person"]

    def writer() -> None:
        i = 0
        try:
            while not stop.is_set():
                ts = 1_700_000_000.0 + i * 0.01
                dets = [_det(classes[(i + k) % len(classes)], k * 50) for k in range(3)]
                sg.add_detections(sid, dets, (480, 640), timestamp=ts)
                i += 1
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                json.dumps(sg.get_manifest(sid))
                sg.get_objects(sid)
                sg.list_sessions()
                sg.default_session_id()
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=writer)] + [
        threading.Thread(target=reader) for _ in range(4)
    ]
    for t in threads:
        t.start()
    time.sleep(1.0)
    stop.set()
    for t in threads:
        t.join(timeout=5)

    assert not errors, errors
    # The file on disk must always be valid JSON and no temp files may leak.
    sg.stop_session(sid)
    data = json.loads((tmp_path / f"{sid}.json").read_text())
    assert data["session_id"] == sid
    assert not list(tmp_path.glob("*.tmp"))


def test_parallel_persists_of_same_session_do_not_collide(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("hall")["session_id"]
    errors: list[BaseException] = []

    def persist_many() -> None:
        try:
            for _ in range(50):
                with sg._lock:
                    sg._persist(sg._active[sid])
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=persist_many) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert json.loads((tmp_path / f"{sid}.json").read_text())["session_id"] == sid


def test_scene_is_split_after_max_duration(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path, scene_window_s=3.0, scene_max_duration_s=5.0)
    sid = sg.start_session("flat")["session_id"]
    t0 = 1_700_000_000.0
    # Continuous detections every 0.5s for 12s: without a cap this would be
    # one scene and cup would "co-occur" with the sofa seen 10s later.
    for i in range(25):
        ts = t0 + i * 0.5
        dt = ts - t0
        cls = "cup" if dt < 2 else ("book" if dt < 9 else "couch")
        sg.add_detections(sid, [_det(cls)], (480, 640), timestamp=ts)

    scenes = sg.get_scenes(sid)
    assert len(scenes) >= 3
    assert all(s["end"] - s["start"] < 5.0 for s in scenes)
    cup = next(o for o in sg.get_objects(sid) if o["class"] == "cup")
    assert cup["co_occurred_with"] == ["book"]


def test_scene_ends_after_gap(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path, scene_window_s=3.0)
    sid = sg.start_session("room")["session_id"]
    sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=100.0)
    sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=104.0)
    assert len(sg.get_scenes(sid)) == 2


def test_scenes_do_not_expose_internal_counters(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("room")["session_id"]
    for i in range(12):
        sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=100.0 + i * 0.1)
    for scene in sg.get_scenes(sid):
        assert set(scene) == {"index", "start", "end", "sightings"}


def test_get_manifest_returns_a_copy(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("room")["session_id"]
    m = sg.get_manifest(sid)
    m["scenes"].append({"bogus": True})
    assert sg.get_manifest(sid)["scenes"] == []


def test_default_session_prefers_active_then_newest(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    assert sg.default_session_id() == ""

    ids = []
    for name in ("a", "b", "c"):
        ids.append(sg.start_session(name)["session_id"])
        time.sleep(0.01)
    for sid in ids:
        sg.stop_session(sid)
    # Nothing active: newest stopped session, regardless of UUID order.
    assert sg.default_session_id() == ids[-1]

    sg2 = SpatialGraph(sessions_dir=tmp_path)  # fresh process, disk only
    assert sg2.default_session_id() == ids[-1]

    live = sg.start_session("d")["session_id"]
    assert sg.default_session_id() == live
    sg.stop_session(live)
    older_active = ids[0]
    # An active session wins over a newer stopped one.
    sg._active[older_active] = sg._load(older_active)
    assert sg.default_session_id() == older_active


def test_list_sessions_is_newest_first_and_cached(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    ids = []
    for name in ("a", "b"):
        ids.append(sg.start_session(name)["session_id"])
        time.sleep(0.01)
        sg.stop_session(ids[-1])

    first = sg.list_sessions()
    assert [s["session_id"] for s in first] == list(reversed(ids))

    loads = []
    original = sg._load
    monkeypatch.setattr(sg, "_load", lambda sid: loads.append(sid) or original(sid))
    assert sg.list_sessions() == first
    assert loads == []


def test_load_rejects_path_traversal(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path / "sessions")
    (tmp_path / "secret.json").write_text("{}")
    assert sg.get_manifest("../secret") is None


def test_load_rejects_unsafe_ids_even_inside_the_sessions_dir(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sg = SpatialGraph(sessions_dir=sessions)
    # A dot-file next to the real sessions must not be reachable by id.
    (sessions / ".hidden.json").write_text("{}")
    for bad in (".hidden", "a b", "x" * 65, "", "session_1.json", "..\\secret"):
        assert sg.get_manifest(bad) is None, bad
        assert sg.get_location_name(bad) == ""


def test_stop_is_idempotent(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("hall")["session_id"]
    first = sg.stop_session(sid)
    time.sleep(0.01)
    again = sg.stop_session(sid)
    assert again["stopped_at"] == first["stopped_at"]
    assert SpatialGraph(sessions_dir=tmp_path).stop_session(sid)["stopped_at"] == first["stopped_at"]
    assert sg.stop_session("session_missing") is None


def test_sessions_left_recording_are_closed_at_startup(tmp_path: Path) -> None:
    crashed = SpatialGraph(sessions_dir=tmp_path, scene_window_s=1.0)
    sid = crashed.start_session("kitchen")["session_id"]
    t0 = 1_700_000_000.0
    crashed.add_detections(sid, [_det("cup")], (480, 640), timestamp=t0)
    crashed.add_detections(sid, [_det("cup")], (480, 640), timestamp=t0 + 5)  # closes scene 0
    empty = crashed.start_session("hall")
    assert crashed.flush()
    # The process dies here without stopping either session.

    restarted = SpatialGraph(sessions_dir=tmp_path)
    assert sorted(restarted.close_abandoned_sessions()) == sorted([sid, empty["session_id"]])
    by_id = {s["session_id"]: s for s in restarted.list_sessions()}
    assert by_id[sid]["stopped_at"] >= t0
    assert by_id[empty["session_id"]]["stopped_at"] == empty["started_at"]
    assert restarted.close_abandoned_sessions() == []


def test_stop_all_saves_active_sessions(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("kitchen")["session_id"]
    sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=1_700_000_000.0)
    assert sg.stop_all() == [sid]
    data = json.loads((tmp_path / f"{sid}.json").read_text())
    assert data["stopped_at"] is not None
    assert "cup" in data["scenes"][0]["sightings"]
    assert sg.active_session_ids() == []


def test_frames_within_a_scene_are_not_written_each_time(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path, scene_window_s=1.0)
    sid = sg.start_session("kitchen")["session_id"]
    writes: list[int] = []
    original = sg._write
    monkeypatch.setattr(sg, "_write", lambda snap, v: writes.append(len(snap["scenes"]))
                        or original(snap, v))
    t0 = 1_700_000_000.0
    for i in range(100):
        sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=t0 + i * 0.01)
    assert writes == []
    # A gap closes the scene, which is saved straight away.
    sg.add_detections(sid, [_det("chair")], (480, 640), timestamp=t0 + 10)
    assert sg.flush()
    assert writes == [2]
    saved = json.loads((tmp_path / f"{sid}.json").read_text())
    assert saved["scenes"][0]["sightings"]["cup"]["frame_count"] == 100


def test_stale_snapshot_never_overwrites_a_newer_one(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("kitchen")["session_id"]
    with sg._lock:
        old = sg._snapshot_locked(sg._active[sid])
    sg.add_detections(sid, [_det("cup")], (480, 640), timestamp=1_700_000_000.0)
    sg._persist(sg._active[sid])
    sg._write(*old)
    data = json.loads((tmp_path / f"{sid}.json").read_text())
    assert data["scenes"], "the older, empty snapshot overwrote the newer one"
