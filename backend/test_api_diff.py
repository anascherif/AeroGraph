"""HTTP-level tests for the diff endpoints' additive ``spoken`` and
``not_in_view`` fields.

The router imports the pipeline registry, which imports the YOLO detector.
To keep this test runnable without ultralytics, a throwaway stub module is
installed for the duration of each test and every module imported while it
was present is forgotten afterwards.
"""

from __future__ import annotations

import importlib
import sys
import time
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.pipeline.spatial_graph import SpatialGraph


@pytest.fixture()
def diff_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    before = set(sys.modules)
    if importlib.util.find_spec("ultralytics") is None:
        stub = types.ModuleType("ultralytics")
        stub.YOLO = object  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "ultralytics", stub)

    diff_mod = importlib.import_module("backend.api.diff")
    registry = diff_mod.registry

    sg = SpatialGraph(sessions_dir=tmp_path)
    monkeypatch.setattr(registry, "spatial_graph", sg)

    class FakeCamera:
        snapshot: dict | None = None
        is_running = True

        def get_live_snapshot(self):
            return self.snapshot

    cam = FakeCamera()
    monkeypatch.setattr(registry, "camera_stream", cam)

    app = FastAPI()
    app.include_router(diff_mod.router)
    try:
        yield TestClient(app), sg, cam
    finally:
        # Forget backend modules that were imported against the stub, so a
        # later import sees the real environment again.
        for name in set(sys.modules) - before:
            if not name.startswith("backend."):
                continue
            module = sys.modules.pop(name, None)
            parent_name, _, attr = name.rpartition(".")
            parent = sys.modules.get(parent_name)
            if parent is not None and getattr(parent, attr, None) is module:
                delattr(parent, attr)


def _feed(sg: SpatialGraph, sid: str, dets: list[dict], t0: float) -> None:
    for i in range(10):
        sg.add_detections(sid, dets, (480, 640), timestamp=t0 + i * 0.1)


def _det(cls: str, cx: float, cy: float) -> dict:
    return {"class": cls, "bbox": [cx - 40, cy - 40, cx + 40, cy + 40],
            "centroid": [cx, cy], "confidence": 0.9}


def _sessions(sg: SpatialGraph) -> tuple[str, str]:
    t = time.time() - 600
    ref = sg.start_session("kitchen")["session_id"]
    _feed(sg, ref, [_det("chair", 150, 300), _det("tv", 320, 200), _det("cup", 500, 300)], t)
    _feed(sg, ref, [_det("couch", 200, 300)], t + 10)
    sg.stop_session(ref)
    cur = sg.start_session("kitchen")["session_id"]
    _feed(sg, cur, [_det("chair", 150, 300), _det("tv", 320, 200), _det("bottle", 420, 330)], t + 100)
    sg.stop_session(cur)
    return ref, cur


def test_compare_includes_spoken(diff_api) -> None:
    client, sg, _ = diff_api
    ref, cur = _sessions(sg)
    res = client.post("/v1/diff/compare",
                      json={"reference_session_id": ref, "current_session_id": cur})
    assert res.status_code == 200
    body = res.json()
    # Existing fields are still there.
    for key in ("reference_session", "current_session", "location_name", "changes", "summary"):
        assert key in body
    assert body["changes"][0]["object"] == "bottle"
    assert body["spoken"].startswith("3 changes ")
    assert body["not_in_view"] == []


def test_location_includes_spoken(diff_api) -> None:
    client, sg, _ = diff_api
    _, cur = _sessions(sg)
    res = client.post("/v1/diff/location",
                      json={"location_name": "kitchen", "current_session_id": cur})
    assert res.status_code == 200
    assert "Careful, a bottle is new" in res.json()["spoken"]


def test_location_with_only_one_visit_says_so_without_ids(diff_api) -> None:
    client, sg, _ = diff_api
    only = sg.start_session("garage")["session_id"]
    _feed(sg, only, [_det("chair", 150, 300)], time.time())
    sg.stop_session(only)
    res = client.post("/v1/diff/location",
                      json={"location_name": "garage", "current_session_id": only})
    assert res.status_code == 404
    detail = res.json()["detail"]
    assert "only visit to garage" in detail
    assert only not in detail


def test_location_with_a_missing_session_says_so_without_ids(diff_api) -> None:
    client, sg, _ = diff_api
    _sessions(sg)
    res = client.post("/v1/diff/location",
                      json={"location_name": "kitchen", "current_session_id": "session_gone"})
    assert res.status_code == 404
    detail = res.json()["detail"]
    assert "no longer exists" in detail
    assert "session_gone" not in detail


def test_live_includes_spoken_and_not_in_view(diff_api) -> None:
    client, sg, cam = diff_api
    _sessions(sg)
    dets = [{**_det("chair", 150, 300), "frame_w": 640, "frame_h": 480},
            {**_det("tv", 320, 200), "frame_w": 640, "frame_h": 480}]
    cam.snapshot = {"frame_shape": [480, 640], "detections": dets,
                    "timestamp": time.time(), "session_id": ""}
    res = client.post("/v1/diff/live", json={"location_name": "kitchen"})
    assert res.status_code == 200
    body = res.json()
    assert body["live"] is True
    # The latest stopped visit has the bottle; it is in frame but not seen.
    assert [c["object"] for c in body["changes"] if c["status"] == "missing"] == ["bottle"]
    assert body["spoken"]
    assert isinstance(body["not_in_view"], list)


def test_live_without_frames_is_503(diff_api) -> None:
    client, sg, cam = diff_api
    _sessions(sg)
    cam.snapshot = None
    res = client.post("/v1/diff/live", json={"location_name": "kitchen"})
    assert res.status_code == 503


@pytest.mark.parametrize("path,body", [
    ("/v1/diff/compare", {"reference_session_id": "../secret", "current_session_id": "session_a"}),
    ("/v1/diff/compare", {"reference_session_id": "session_a", "current_session_id": "a/b"}),
    ("/v1/diff/location", {"location_name": "kitchen", "current_session_id": "..\\x"}),
    ("/v1/diff/live", {"location_name": "kitchen", "session_id": "../../etc"}),
])
def test_unsafe_session_ids_are_400(diff_api, path, body) -> None:
    client, _, cam = diff_api
    cam.snapshot = {"frame_shape": [480, 640], "detections": [],
                    "timestamp": time.time(), "session_id": ""}
    res = client.post(path, json=body)
    assert res.status_code == 400


def test_live_with_stale_frame_or_stopped_camera_is_503(diff_api) -> None:
    client, sg, cam = diff_api
    _sessions(sg)
    dets = [{**_det("chair", 150, 300), "frame_w": 640, "frame_h": 480}]
    cam.snapshot = {"frame_shape": [480, 640], "detections": dets,
                    "timestamp": time.time() - 30, "session_id": ""}
    assert client.post("/v1/diff/live", json={"location_name": "kitchen"}).status_code == 503
    cam.snapshot["timestamp"] = time.time()
    cam.is_running = False
    assert client.post("/v1/diff/live", json={"location_name": "kitchen"}).status_code == 503
    cam.is_running = True
    assert client.post("/v1/diff/live", json={"location_name": "kitchen"}).status_code == 200
