"""Telling objects of the same kind apart and recognising them when they come
back, after REMIND (github.com/cvar-vision-dl/remind-reid-tracker): an
appearance memory per object, the objects around it, one-to-one assignment,
and "not sure yet" instead of a guess."""
from __future__ import annotations

import numpy as np

from backend.pipeline.identity import IdentityTracker, Observation


def _unit(seed: int, dim: int = 64) -> np.ndarray:
    v = np.random.default_rng(seed).normal(size=dim)
    return v / np.linalg.norm(v)


def _near(v: np.ndarray, seed: int, noise: float = 0.05) -> np.ndarray:
    w = v + noise * _unit(seed + 1000, v.size)
    return w / np.linalg.norm(w)


def _tracker(**kw) -> IdentityTracker:
    # Random 64-d vectors are near-orthogonal, unlike CLIP crops of one kind
    # of object, so the thresholds are set for them, not left at CLIP's.
    return IdentityTracker(**{"new_threshold": 0.6, "ambiguity_margin": 0.05, "context_weight": 0.1, **kw})


def _obs(cls: str, emb: np.ndarray, x: float = 0.5, neighbours: frozenset = frozenset()) -> Observation:
    return Observation(cls=cls, embedding=emb, center=(x, 0.5), neighbours=neighbours)


def test_the_same_object_keeps_its_identity_and_is_confirmed() -> None:
    t = _tracker()
    chair = _unit(1)
    first = t.update([_obs("chair", chair)], ts=0)
    second = t.update([_obs("chair", _near(chair, 2))], ts=1)
    assert first[0].label == second[0].label == "chair 1"
    assert first[0].status == "provisional"
    assert second[0].status == "confirmed"


def test_two_chairs_are_told_apart_by_appearance_not_position() -> None:
    t = _tracker()
    a, b = _unit(1), _unit(2)
    out = t.update([_obs("chair", a, x=0.2), _obs("chair", b, x=0.8)], ts=0)
    assert [o.label for o in out] == ["chair 1", "chair 2"]
    swapped = t.update([_obs("chair", _near(b, 3), x=0.2), _obs("chair", _near(a, 4), x=0.8)], ts=1)
    assert [o.label for o in swapped] == ["chair 2", "chair 1"]


def test_an_object_is_recognised_when_it_comes_back() -> None:
    t = _tracker()
    bag = _unit(5)
    t.update([_obs("backpack", bag)], ts=0)
    t.update([_obs("cup", _unit(6))], ts=30)
    back = t.update([_obs("backpack", _near(bag, 7))], ts=300)
    assert back[0].label == "backpack 1"
    assert len(t.identities()) == 2


def test_a_look_alike_between_two_known_objects_is_not_guessed() -> None:
    t = _tracker()
    a, b = _unit(1), _unit(2)
    t.update([_obs("cup", a), _obs("cup", b)], ts=0)
    t.update([_obs("cup", _near(a, 3)), _obs("cup", _near(b, 4))], ts=1)
    between = (a + b) / np.linalg.norm(a + b)
    out = t.update([_obs("cup", between)], ts=2)
    assert out[0].status == "ambiguous"
    assert out[0].label == "cup"
    assert len(t.identities()) == 2


def test_the_objects_around_settle_a_close_call() -> None:
    t = _tracker()
    a, b = _unit(1), _unit(2)
    by_laptop, by_sink = frozenset({"laptop"}), frozenset({"sink"})
    for ts in (0, 1, 2):
        t.update([_obs("cup", _near(a, 10 + ts), neighbours=by_laptop),
                  _obs("cup", _near(b, 20 + ts), neighbours=by_sink)], ts=ts)
    between = (a + b) / np.linalg.norm(a + b)
    out = t.update([_obs("cup", between, neighbours=by_sink)], ts=3)
    assert out[0].label == "cup 2"


def test_a_different_object_of_the_same_kind_gets_a_new_identity() -> None:
    t = _tracker()
    t.update([_obs("chair", _unit(1))], ts=0)
    out = t.update([_obs("chair", _unit(9))], ts=1)
    assert out[0].label == "chair 2"


def test_people_are_never_identified() -> None:
    t = _tracker()
    out = t.update([_obs("person", _unit(1))], ts=0)
    assert out[0].label == "person" and out[0].status == "excluded"
    assert t.identities() == []


def test_the_appearance_memory_stays_small() -> None:
    t = _tracker(bank_size=4)
    chair = _unit(1)
    for ts in range(20):
        t.update([_obs("chair", _near(chair, ts))], ts=ts)
    assert len(t._tracks[0].bank) == 4


def test_identities_summary_lists_each_object_with_its_sightings() -> None:
    t = _tracker()
    a, b = _unit(1), _unit(2)
    t.update([_obs("chair", a), _obs("chair", b)], ts=10)
    t.update([_obs("chair", _near(a, 3))], ts=20)
    summary = {s["label"]: s for s in t.identities()}
    assert summary["chair 1"]["sightings"] == 2 and summary["chair 1"]["last_seen"] == 20
    assert summary["chair 2"]["sightings"] == 1 and summary["chair 2"]["class"] == "chair"


def _worker(embed, sid="s1"):
    from backend.pipeline.identity import IdentityWorker

    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    return IdentityWorker(embed=embed, latest_frame=lambda: frame, session_id=lambda: sid,
                          tracker_factory=_tracker), frame


def _det(cls, x1, x2):
    return {"class": cls, "confidence": 0.9, "bbox": [x1, 10, x2, 90]}


def test_live_detections_get_the_identity_found_at_their_place() -> None:
    vectors = iter([[_unit(1), _unit(2)]])
    worker, frame = _worker(lambda crops: next(vectors))
    dets = [_det("chair", 0, 60), _det("chair", 120, 190), _det("person", 70, 110)]
    worker.process_now("s1", frame, dets, (100, 200), ts=0)
    later = [_det("chair", 118, 188), _det("person", 70, 110)]
    worker.observe(later, (100, 200), ts=0.2)
    assert later[0]["identity"] == "chair 2"
    assert "identity" not in later[1]


def test_people_are_not_even_cropped() -> None:
    seen = []
    worker, frame = _worker(lambda crops: seen.append(len(crops)) or [_unit(1)])
    worker.process_now("s1", frame, [_det("person", 0, 50), _det("cup", 60, 90)], (100, 200), ts=0)
    assert seen == [1]


def test_each_walk_has_its_own_identities() -> None:
    worker, frame = _worker(lambda crops: [_unit(1)])
    worker.process_now("s1", frame, [_det("cup", 0, 50)], (100, 200), ts=0)
    worker.process_now("s2", frame, [_det("cup", 0, 50)], (100, 200), ts=0)
    assert [i["label"] for i in worker.identities("s1")] == ["cup 1"]
    assert [i["label"] for i in worker.identities("s2")] == ["cup 1"]
    assert worker.identities("unknown") == []


def _remembered(memory_id: int, cls: str, label: str, emb: np.ndarray):
    from collections import Counter

    from backend.pipeline.identity import RememberedObject

    return RememberedObject(memory_id=memory_id, cls=cls, label=label, bank=[emb], neighbours=Counter())


def test_a_remembered_object_keeps_its_label_and_numbering_continues() -> None:
    t = _tracker()
    chair = _unit(1)
    t.seed([_remembered(7, "chair", "chair 2", chair)])
    assert [i["status"] for i in t.identities()] == ["remembered"]

    first = t.update([_obs("chair", _near(chair, 2)), _obs("chair", _unit(3), x=0.9)], ts=0)
    assert (first[0].label, first[0].status, first[0].memory_id) == ("chair 2", "provisional", 7)
    assert first[1].label == "chair 3" and first[1].memory_id is None
    again = t.update([_obs("chair", _near(chair, 4))], ts=1)
    assert again[0].status == "confirmed"


def test_bind_attaches_a_memory_id_to_a_new_track() -> None:
    t = _tracker()
    out = t.update([_obs("cup", _unit(1))], ts=0)
    t.bind(out[0].track_id, 42)
    again = t.update([_obs("cup", _near(_unit(1), 2))], ts=1)
    assert again[0].memory_id == 42


def test_identical_objects_are_kept_apart_by_where_they_were_a_moment_ago() -> None:
    t = _tracker(ambiguity_margin=0.02)
    a = _unit(1)
    p = _unit(2) - float(np.dot(_unit(2), a)) * a
    b = 0.99 * a + np.sqrt(1 - 0.99 ** 2) * p / np.linalg.norm(p)
    t.update([_obs("chair", a, x=0.2), _obs("chair", b, x=0.8)], ts=0)
    out = t.update([_obs("chair", a, x=0.21), _obs("chair", b, x=0.79)], ts=1)
    assert [(o.label, o.status) for o in out] == [("chair 1", "confirmed"), ("chair 2", "confirmed")]


def test_identical_objects_far_apart_in_time_are_not_guessed() -> None:
    t = _tracker(ambiguity_margin=0.02)
    a = _unit(1)
    p = _unit(2) - float(np.dot(_unit(2), a)) * a
    b = 0.99 * a + np.sqrt(1 - 0.99 ** 2) * p / np.linalg.norm(p)
    t.update([_obs("chair", a, x=0.2), _obs("chair", b, x=0.8)], ts=0)
    t.update([_obs("chair", a, x=0.2), _obs("chair", b, x=0.8)], ts=1)
    later = t.update([_obs("chair", b, x=0.2)], ts=60)
    assert later[0].status == "ambiguous"


def test_with_a_memory_the_worker_waits_for_the_walk_and_records(tmp_path) -> None:
    from backend.pipeline.identity import IdentityWorker
    from backend.pipeline.memory_store import MemoryStore
    from backend.pipeline.object_memory import ObjectMemory

    memory = ObjectMemory(MemoryStore(tmp_path / "m.sqlite3"), "m", tracker_factory=_tracker)
    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    worker = IdentityWorker(embed=lambda crops: [_unit(1)], latest_frame=lambda: frame,
                            session_id=lambda: "s1", tracker_factory=_tracker, memory=memory)
    assert worker.process_now("s1", frame, [_det("cup", 0, 50)], (100, 200), ts=0) == []

    memory.begin_walk("s1", "kitchen")
    worker.process_now("s1", frame, [_det("cup", 0, 50)], (100, 200), ts=1)
    worker.process_now("s1", frame, [_det("cup", 0, 50)], (100, 200), ts=2)
    stored = memory.store.objects("kitchen")
    assert [o.label for o in stored] == ["cup 1"]
    sighting = memory.store.sightings(stored[0].id)[0]
    assert sighting.side == "left" and sighting.distance in ("within_reach", "close", "few_steps", "far")
    assert [i["label"] for i in worker.identities("s1")] == ["cup 1"]


def test_a_paused_worker_neither_looks_nor_labels() -> None:
    worker, frame = _worker(lambda crops: [_unit(0)])
    worker.process_now("s1", frame, [_det("chair", 0, 60)], (100, 200), ts=0)
    worker._paused = lambda: True
    later = [_det("chair", 0, 60)]
    worker.observe(later, (100, 200), ts=5.0)
    assert "identity" not in later[0] and not worker._busy
