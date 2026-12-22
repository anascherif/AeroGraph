"""Deleting a session and expiring old ones: the manifest on disk, the
keyframe embeddings, the HTTP route and the retention job."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.session import router
from backend.pipeline import registry, retention
from backend.pipeline.camera_stream import CameraStream
from backend.pipeline.spatial_graph import SessionIsRecording, SpatialGraph
from backend.test_camera_stream import FakeCapture

DAY = 86_400.0


def _stopped(sg: SpatialGraph, name: str = "kitchen") -> str:
    sid = sg.start_session(name)["session_id"]
    sg.stop_session(sid)
    return sid


def _age(sg: SpatialGraph, sid: str, days: float) -> None:
    """Rewrite a stopped session as if it had ended ``days`` ago."""
    manifest = sg.get_manifest(sid)
    ended = time.time() - days * DAY
    manifest["started_at"] = ended - 60
    manifest["stopped_at"] = ended
    with sg._lock:
        _, version = sg._snapshot_locked(manifest)
    sg._write(manifest, version)


def test_delete_removes_a_stopped_session_everywhere(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    keep = _stopped(sg, "hall")
    sid = _stopped(sg)
    sg.list_sessions()  # warm the summary cache

    assert sg.delete_session(sid) is True

    assert sg.get_manifest(sid) is None
    assert [s["session_id"] for s in sg.list_sessions()] == [keep]
    assert not (tmp_path / f"{sid}.json").exists()


def test_delete_unknown_session_returns_false(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    assert sg.delete_session("session_does_not_exist") is False


def test_delete_never_builds_a_path_from_an_unsafe_id(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    victim = tmp_path / "victim.json"
    victim.write_text("{}")
    sg = SpatialGraph(sessions_dir=sessions)
    assert sg.delete_session("../victim") is False
    assert victim.exists()


def test_delete_refuses_a_recording_session(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    sid = sg.start_session("kitchen")["session_id"]
    with pytest.raises(SessionIsRecording):
        sg.delete_session(sid)
    assert sg.is_active(sid)


def test_expired_sessions_lists_only_stopped_sessions_past_the_cutoff(tmp_path: Path) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    old = _stopped(sg, "old")
    _age(sg, old, days=40)
    recent = _stopped(sg, "recent")
    _age(sg, recent, days=2)
    recording = sg.start_session("now")["session_id"]

    expired = sg.expired_session_ids(older_than=time.time() - 30 * DAY)

    assert expired == [old]
    assert recording not in expired


class FakeKeyframes:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete_session(self, session_id: str) -> int:
        self.deleted.append(session_id)
        return 3


def test_delete_session_data_also_drops_keyframes(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    kf = FakeKeyframes()
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", kf)
    sid = _stopped(sg)

    result = retention.delete_session_data(sid)

    assert result == {"session_id": sid, "keyframes_removed": 3}
    assert kf.deleted == [sid]
    assert sg.get_manifest(sid) is None


def test_delete_session_data_works_without_visual_search(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", None)
    sid = _stopped(sg)
    assert retention.delete_session_data(sid) == {"session_id": sid, "keyframes_removed": 0}


def test_delete_session_data_also_drops_its_object_memory(tmp_path: Path, monkeypatch) -> None:
    from backend.pipeline.memory_store import MemoryStore

    sg = SpatialGraph(sessions_dir=tmp_path)
    store = MemoryStore(tmp_path / "memory.sqlite3")
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", None)
    monkeypatch.setattr(registry, "memory_store", store)
    sid = _stopped(sg)
    oid = store.add_object("kitchen", "cup", "cup 1", "m", ts=1.0)
    store.add_sighting(oid, sid, 2.0, "left", "close", [])

    retention.delete_session_data(sid)

    assert store.objects("kitchen") == []


def test_purge_expired_deletes_old_sessions_and_their_keyframes(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    kf = FakeKeyframes()
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", kf)
    old = _stopped(sg, "old")
    _age(sg, old, days=10)
    recent = _stopped(sg, "recent")

    assert retention.purge_expired(max_age_days=7) == [old]
    assert kf.deleted == [old]
    assert [s["session_id"] for s in sg.list_sessions()] == [recent]


def test_purge_expired_is_off_when_retention_is_zero(tmp_path: Path, monkeypatch) -> None:
    sg = SpatialGraph(sessions_dir=tmp_path)
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", None)
    old = _stopped(sg)
    _age(sg, old, days=400)
    assert retention.purge_expired(max_age_days=0) == []
    assert sg.get_manifest(old) is not None


def test_keyframe_index_deletes_only_that_sessions_embeddings() -> None:
    chromadb = pytest.importorskip("chromadb")
    from backend.pipeline.keyframe_index import KeyframeIndex

    collection = chromadb.EphemeralClient().get_or_create_collection(
        f"kf_test_{time.time_ns()}", metadata={"hnsw:space": "cosine"}
    )
    for i, sid in enumerate(["session_a", "session_a", "session_b"]):
        collection.add(ids=[f"kf_{i}"], embeddings=[[1.0, 0.0, float(i)]],
                       metadatas=[{"session_id": sid}])
    index = KeyframeIndex.__new__(KeyframeIndex)
    index._deleted_sessions, index._delete_lock = set(), threading.Lock()
    index._collection = collection

    assert index.delete_session("session_a") == 2
    assert collection.get()["ids"] == ["kf_2"]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    sg = SpatialGraph(sessions_dir=tmp_path)
    monkeypatch.setattr(registry, "spatial_graph", sg)
    monkeypatch.setattr(registry, "keyframe_index", None)
    monkeypatch.setattr(
        registry, "camera_stream", CameraStream(capture_factory=lambda _s: FakeCapture(), fps=0)
    )
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as c:
        yield c, sg
    registry.camera_stream.shutdown()


def test_delete_route_removes_a_stopped_session(client) -> None:
    c, sg = client
    sid = _stopped(sg)
    r = c.delete(f"/v1/session/{sid}")
    assert r.status_code == 200
    assert r.json() == {"session_id": sid, "deleted": True, "keyframes_removed": 0}
    assert c.get(f"/v1/session/{sid}/objects").status_code == 404


def test_delete_route_answers_404_for_an_unknown_session(client) -> None:
    c, _ = client
    assert c.delete("/v1/session/session_missing").status_code == 404


def test_delete_route_answers_409_while_recording(client) -> None:
    c, _ = client
    sid = c.post("/v1/session/start", json={"location_name": "kitchen"}).json()["session_id"]
    r = c.delete(f"/v1/session/{sid}")
    assert r.status_code == 409
    assert "stop" in r.json()["detail"].lower()
    c.post(f"/v1/session/{sid}/stop")


def test_delete_route_rejects_unsafe_ids(client) -> None:
    c, _ = client
    assert c.delete("/v1/session/bad..id").status_code in (400, 422)


def test_session_routes_begin_and_end_the_object_memory_walk(client, tmp_path, monkeypatch) -> None:
    from backend.pipeline.memory_store import MemoryStore
    from backend.pipeline.object_memory import ObjectMemory

    c, _ = client
    memory = ObjectMemory(MemoryStore(tmp_path / "m.sqlite3"), "m")
    monkeypatch.setattr(registry, "object_memory", memory)
    sid = c.post("/v1/session/start", json={"location_name": "kitchen"}).json()["session_id"]
    assert memory.is_walking(sid) and memory.place(sid) == "kitchen"
    c.post(f"/v1/session/{sid}/stop")
    assert not memory.is_walking(sid)


def test_a_session_file_being_read_is_deleted_a_moment_later(tmp_path, monkeypatch) -> None:
    """Windows refuses to delete a file that a dashboard request has open."""
    from pathlib import Path

    from backend.pipeline.spatial_graph import SpatialGraph

    graph = SpatialGraph(sessions_dir=tmp_path)
    sid = graph.start_session("hall")["session_id"]
    graph.stop_session(sid)
    real, refusals = Path.unlink, iter([True, True])

    def unlink(self, *a, **kw):
        if next(refusals, False):
            raise PermissionError(32, "in use by another process")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert graph.delete_session(sid) is True
    assert not (tmp_path / f"{sid}.json").exists()


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A graph, a memory and a walk going on, as on the phone."""
    import types

    from backend import config
    from backend.pipeline.auto_walk import AutoWalk
    from backend.pipeline.memory_store import MemoryStore

    class Index:
        def __init__(self):
            self.deleted = []

        def delete_session(self, sid):
            self.deleted.append(sid)
            return 1

        def clear(self):
            pass

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    sg = SpatialGraph(sessions_dir=tmp_path / "sessions")
    store, index = MemoryStore(tmp_path / "memory.sqlite3"), Index()
    cam = types.SimpleNamespace(start_recording=lambda _s: True, stop_recording=lambda *_a, **_k: None)
    link = types.SimpleNamespace(publish=lambda _e: None)
    walk = AutoWalk(sg, cam, lambda: None, link)
    for name, value in (("spatial_graph", sg), ("memory_store", store), ("keyframe_index", index),
                        ("auto_walk", walk), ("camera_stream", cam), ("personal_objects", object())):
        monkeypatch.setattr(registry, name, value)

    def see(sid, ts):
        oid = store.add_object("kitchen", "cup", "cup", "m", ts)
        store.add_sighting(oid, sid, ts, "left", "near", [])
        store.add_personal_sighting(store.personal_id("keys", create=True), sid, "kitchen", ts, "left", "near")

    return types.SimpleNamespace(sg=sg, store=store, index=index, walk=walk, see=see, dir=tmp_path)


def test_forget_today_includes_the_walk_going_on_and_keeps_older_ones(home) -> None:
    old = _stopped(home.sg)
    _age(home.sg, old, 3)
    home.see(old, time.time() - 3 * DAY)
    home.walk.on_frame(time.time())
    now_sid = home.walk.session_id
    home.see(now_sid, time.time())

    assert retention.forget_since(retention.day_start(time.time())) == 1

    assert [s["session_id"] for s in home.sg.list_sessions()] == [old]
    assert home.index.deleted == [now_sid]
    assert home.walk.session_id == ""
    assert home.store.personal_names() == ["keys"]
    assert home.store.last_personal_sighting("keys").session_id == old


def test_forget_everything_leaves_no_trace(home) -> None:
    old = _stopped(home.sg)
    _age(home.sg, old, 3)
    home.see(old, 1.0)
    home.store.personal_id("wallet", create=True)
    assert retention.forget_since(None) == 1
    assert home.sg.list_sessions() == [] and home.store.places() == [] and home.store.personal_names() == []
    assert registry.personal_objects is None


def test_what_a_model_was_still_working_on_does_not_come_back(home) -> None:
    sid = _stopped(home.sg)
    home.see(sid, 1.0)
    retention.delete_session_data(sid)
    late = home.store.add_object("kitchen", "cup", "cup", "m", 2.0)
    home.store.add_sighting(late, sid, 2.0, "left", "near", [])
    home.store.add_personal_sighting(home.store.personal_id("keys"), sid, "kitchen", 2.0, "left", "near")
    assert home.store.sightings(late) == [] and home.store.last_personal_sighting("keys") is None


def test_deleting_a_walk_deletes_its_video(home) -> None:
    sid = _stopped(home.sg)
    video = home.dir / "recordings" / f"{sid}.mp4"
    video.parent.mkdir()
    video.write_bytes(b"home")
    retention.delete_session_data(sid)
    assert not video.exists()


def test_forgetting_says_so_when_part_of_it_failed(home, monkeypatch) -> None:
    _stopped(home.sg)

    def broken(_sid):
        raise RuntimeError("index is locked")

    monkeypatch.setattr(home.index, "delete_session", broken)
    with pytest.raises(retention.NotAllForgotten):
        retention.forget_since(None)


def test_deleted_rows_are_overwritten_on_disk(home) -> None:
    home.store.personal_id("my-secret-diary", create=True)
    retention.forget_since(None)
    raw = b"".join(p.read_bytes() for p in home.dir.glob("memory.sqlite3*"))
    assert b"my-secret-diary" not in raw


def test_a_picture_still_encoding_does_not_come_back(tmp_path) -> None:
    chromadb = pytest.importorskip("chromadb")
    from backend.pipeline.keyframe_index import KeyframeIndex

    index = KeyframeIndex.__new__(KeyframeIndex)
    index._deleted_sessions, index._delete_lock = set(), threading.Lock()
    index._collection = chromadb.EphemeralClient().get_or_create_collection(f"late_{time.time_ns()}")
    index.encode_image = lambda _frame: np.ones(4, dtype=np.float32)
    index.add_keyframe(None, session_id="s1", timestamp=1.0)
    index.delete_session("s1")
    index.add_keyframe(None, session_id="s1", timestamp=2.0)
    assert index._collection.count() == 0
    index.add_keyframe(None, session_id="s2", timestamp=3.0)
    index.clear()
    assert index._collection.count() == 0
