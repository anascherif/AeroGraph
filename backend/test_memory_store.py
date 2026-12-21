from pathlib import Path

import numpy as np

from backend.pipeline.memory_store import MemoryStore

MODEL = "dino-test"


def _vec(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_objects_round_trip_per_place(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    mug = store.add_object("Kitchen", "cup", "cup 1", MODEL, ts=100.0)
    store.add_object("Bedroom", "chair", "chair 1", MODEL, ts=101.0)

    objs = store.objects("Kitchen")
    assert [(o.id, o.cls, o.label, o.name, o.model) for o in objs] == [(mug, "cup", "cup 1", None, MODEL)]
    assert objs[0].first_seen == 100.0 and objs[0].last_seen == 100.0
    assert objs[0].usual_anchor is None
    assert sorted(store.places()) == ["Bedroom", "Kitchen"]


def test_embeddings_keep_the_newest_per_model(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    oid = store.add_object("Kitchen", "cup", "cup 1", MODEL, ts=1.0)
    store.add_embeddings(oid, MODEL, [_vec(1, i) for i in range(20)], keep=16)
    store.add_embeddings(oid, "other-model", [_vec(0, 1)])

    kept = store.embeddings(oid, MODEL)
    assert len(kept) == 16
    np.testing.assert_allclose(kept[-1], _vec(1, 19), rtol=1e-6)
    np.testing.assert_allclose(kept[0], _vec(1, 4), rtol=1e-6)
    assert len(store.embeddings(oid, "other-model")) == 1


def test_sightings_newest_first_and_update_last_seen(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    oid = store.add_object("Kitchen", "cup", "cup 1", MODEL, ts=1.0)
    store.add_sighting(oid, "s1", 10.0, "left", "close", ["dining table 1"])
    store.add_sighting(oid, "s2", 20.0, "ahead", "far", [])

    sightings = store.sightings(oid)
    assert [(s.session_id, s.ts, s.side, s.distance, s.anchors) for s in sightings] == [
        ("s2", 20.0, "ahead", "far", []),
        ("s1", 10.0, "left", "close", ["dining table 1"]),
    ]
    assert store.objects("Kitchen")[0].last_seen == 20.0
    assert len(store.sightings(oid, limit=1)) == 1


def test_neighbours_are_counted(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    a, b, c = (store.add_object("K", "cup", f"cup {i}", MODEL, ts=1.0) for i in (1, 2, 3))
    store.bump_neighbours(a, [b, c])
    store.bump_neighbours(a, [b])
    assert store.neighbours(a) == {b: 2, c: 1}


def test_rename_usual_anchor_and_delete(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    oid = store.add_object("K", "cup", "cup 1", MODEL, ts=1.0)
    store.rename(oid, "my blue mug")
    store.set_usual_anchor(oid, "dining table 1")
    o = store.objects("K")[0]
    assert o.name == "my blue mug" and o.usual_anchor == "dining table 1"
    assert store.get(oid).label == "cup 1"
    store.delete_object(oid)
    assert store.objects("K") == [] and store.get(oid) is None


def test_delete_session_drops_its_sightings_and_orphans_only(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    only_s1 = store.add_object("K", "cup", "cup 1", MODEL, ts=1.0)
    both = store.add_object("K", "chair", "chair 1", MODEL, ts=1.0)
    store.add_embeddings(only_s1, MODEL, [_vec(1, 0)])
    store.add_sighting(only_s1, "s1", 10.0, "left", "close", [])
    store.add_sighting(both, "s1", 10.0, "left", "close", [])
    store.add_sighting(both, "s2", 30.0, "right", "far", [])
    store.bump_neighbours(both, [only_s1])

    removed = store.delete_session("s1")

    assert removed == 2
    assert [o.id for o in store.objects("K")] == [both]
    assert [s.session_id for s in store.sightings(both)] == ["s2"]
    assert store.embeddings(only_s1, MODEL) == []
    assert store.neighbours(both) == {}


def test_data_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "m.sqlite3"
    oid = MemoryStore(path).add_object("K", "cup", "cup 1", MODEL, ts=1.0)
    MemoryStore(path).add_embeddings(oid, MODEL, [_vec(1, 0)])
    again = MemoryStore(path)
    assert again.objects("K")[0].id == oid
    assert len(again.embeddings(oid, MODEL)) == 1


def test_find_by_name_label_or_kind_across_places(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    mug = store.add_object("Kitchen", "cup", "cup 1", MODEL, ts=1.0)
    store.add_object("Bedroom", "cup", "cup 2", MODEL, ts=1.0)
    store.rename(mug, "Blue Mug")
    assert [o.id for o in store.find("blue mug")] == [mug]
    assert [o.label for o in store.find("cup 2")] == ["cup 2"]
    assert len(store.find("cup")) == 2
    assert store.find("chair") == []
