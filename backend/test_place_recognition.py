"""Where am I: the room recognised from earlier visits, or asked once."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from backend.pipeline.auto_walk import AutoWalk
from backend.pipeline.phone_link import PhoneLink
from backend.pipeline.place_recognition import recognise
from backend.pipeline.spatial_graph import SpatialGraph
from backend.test_auto_walk import FakeCamera


def test_a_clear_winner_is_recognised() -> None:
    assert recognise({"kitchen": 0.91, "bedroom": 0.84}, min_sim=0.80, margin=0.03) == "kitchen"


def test_a_close_call_is_not_guessed() -> None:
    assert recognise({"kitchen": 0.86, "bedroom": 0.85}, min_sim=0.80, margin=0.03) is None


def test_an_unfamiliar_room_is_not_named_after_the_only_known_one() -> None:
    assert recognise({"kitchen": 0.70}, min_sim=0.80, margin=0.03) is None
    assert recognise({"kitchen": 0.85}, min_sim=0.80, margin=0.03) == "kitchen"


def test_nothing_known_is_none() -> None:
    assert recognise({}, min_sim=0.80, margin=0.03) is None


def _index_with(rows):
    chromadb = pytest.importorskip("chromadb")
    from backend.pipeline.keyframe_index import KeyframeIndex

    collection = chromadb.EphemeralClient().get_or_create_collection(
        f"kf_place_{time.time_ns()}", metadata={"hnsw:space": "cosine"}
    )
    for i, (sid, place, vec) in enumerate(rows):
        collection.add(ids=[f"kf_{i}"], embeddings=[vec.tolist()],
                       metadatas=[{"session_id": sid, "location_name": place}])
    index = KeyframeIndex.__new__(KeyframeIndex)
    index._collection = collection
    return index


def _u(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_place_scores_take_each_places_best_match() -> None:
    index = _index_with([
        ("s1", "kitchen", _u(1, 0, 0)),
        ("s1", "kitchen", _u(1, 1, 0)),
        ("s2", "bedroom", _u(0, 1, 0)),
        ("s3", "Unknown place", _u(1, 0, 0)),
        ("s4", "", _u(1, 0, 0)),
    ])
    scores = index.place_scores([_u(1, 0, 0), _u(1, 0.1, 0)])
    assert set(scores) == {"kitchen", "bedroom"}
    assert scores["kitchen"] > 0.99
    assert scores["kitchen"] - scores["bedroom"] > 0.5


def test_relabel_session_renames_its_keyframes() -> None:
    index = _index_with([("s1", "Unknown place", _u(1, 0, 0)), ("s2", "bedroom", _u(0, 1, 0))])
    assert index.relabel_session("s1", "kitchen") == 1
    assert set(index.place_scores([_u(1, 0, 0)])) == {"kitchen", "bedroom"}


def _walk(tmp_path: Path, scores):
    sg = SpatialGraph(sessions_dir=tmp_path)
    link = PhoneLink()
    relabelled = []
    calls = []

    def recogniser(frames):
        calls.append(len(frames))
        return scores(len(calls)) if callable(scores) else scores

    walk = AutoWalk(sg, FakeCamera(), lambda: None, link, place_scores=recogniser,
                    relabel=lambda sid, name: relabelled.append((sid, name)))
    return walk, sg, link, calls, relabelled


def _frames(walk, until: float, step: float = 0.5):
    t = 0.0
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    while t <= until:
        walk.on_frame(t, frame)
        t += step


def test_the_room_is_recognised_once_after_three_seconds(tmp_path: Path) -> None:
    walk, sg, link, calls, relabelled = _walk(tmp_path, {"kitchen": 0.92, "bedroom": 0.80})
    _frames(walk, 2.0)
    walk.tick(2.5)
    assert calls == []
    _frames(walk, 3.5)
    walk.tick(3.5)
    walk.tick(4.5)
    assert len(calls) == 1 and 3 <= calls[0] <= 5
    assert sg.get_location_name(walk.session_id) == "kitchen"
    places = [e for e in link.drain() if e["type"] == "place"]
    assert places == [{"type": "place", "name": "kitchen", "how": "recognised"}]
    assert relabelled == [(walk.session_id, "kitchen")]


def test_an_unknown_room_is_asked_about_once(tmp_path: Path) -> None:
    walk, _, link, calls, _ = _walk(tmp_path, {"kitchen": 0.70})
    _frames(walk, 3.5)
    walk.tick(3.5)
    walk.tick(10.0)
    assert len(calls) == 1
    assert [e["type"] for e in link.drain()].count("place_unknown") == 1


def test_waits_for_visual_search_then_gives_up_and_asks(tmp_path: Path) -> None:
    walk, _, link, calls, _ = _walk(tmp_path, None)
    _frames(walk, 3.5)
    walk.tick(5.0)
    assert [e for e in link.drain() if e["type"] == "place_unknown"] == []
    walk.tick(15.5)
    assert [e["type"] for e in link.drain()].count("place_unknown") == 1


def test_a_place_already_told_is_not_recognised(tmp_path: Path) -> None:
    walk, _, _, calls, _ = _walk(tmp_path, {"kitchen": 0.95})
    walk.set_place("hall")
    _frames(walk, 3.5)
    walk.tick(4.0)
    assert calls == []
