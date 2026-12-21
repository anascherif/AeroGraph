"""Your own things: taught once by holding them up, found later by look."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from backend.pipeline.memory_store import MemoryStore
from backend.pipeline.personal_objects import PersonalObjects

GRAY = (128, 128, 128)
RED = (255, 0, 0)


def colour_encoder(crops):
    out = []
    for c in crops:
        v = c.reshape(-1, 3).astype(np.float32).mean(axis=0)
        out.append(v / np.linalg.norm(v))
    return out


def _frame(square_at=None, size=90):
    f = np.full((size, size, 3), GRAY, dtype=np.uint8)
    if square_at is not None:
        x, y = square_at
        f[y:y + 30, x:x + 30] = RED
    return f


def _held_up():
    f = _frame()
    f[22:68, 22:68] = RED
    return f


def _personal(tmp_path: Path) -> PersonalObjects:
    return PersonalObjects(MemoryStore(tmp_path / "m.sqlite3"), colour_encoder, threshold=0.95)


def test_teach_then_find_it_on_the_second_of_three_checks(tmp_path: Path) -> None:
    p = _personal(tmp_path)
    assert p.teach("keys", [_held_up()] * 5) == 5
    left = _frame(square_at=(0, 30))
    assert p.scan(left, [], "s1", "kitchen", ts=1.0) == []
    assert p.scan(left, [], "s1", "kitchen", ts=2.0) == ["keys"]
    assert p.scan(left, [], "s1", "kitchen", ts=3.0) == []
    seen = p.last_seen("keys")
    assert (seen.place, seen.side, seen.ts) == ("kitchen", "left", 3.0)


def test_a_one_off_match_is_not_a_sighting(tmp_path: Path) -> None:
    p = _personal(tmp_path)
    p.teach("keys", [_held_up()])
    p.scan(_frame(square_at=(0, 30)), [], "s1", "kitchen", ts=1.0)
    p.scan(_frame(), [], "s1", "kitchen", ts=2.0)
    p.scan(_frame(), [], "s1", "kitchen", ts=3.0)
    assert p.last_seen("keys") is None


def test_a_detection_box_is_a_candidate_too(tmp_path: Path) -> None:
    p = _personal(tmp_path)
    p.teach("wallet", [_held_up()])
    f = _frame()
    f[10:25, 70:85] = RED
    box = [{"class": "handbag", "bbox": [70, 10, 85, 25], "confidence": 0.9}]
    p.scan(f, box, "s1", "hall", ts=1.0)
    assert p.scan(f, box, "s1", "hall", ts=2.0) == ["wallet"]
    assert p.last_seen("wallet").side == "right"


def test_names_are_trimmed_and_case_insensitive_and_can_be_forgotten(tmp_path: Path) -> None:
    p = _personal(tmp_path)
    p.teach("  Keys ", [_held_up()])
    p.teach("keys", [_held_up()])
    assert p.names() == ["keys"]
    assert p.forget("KEYS") and p.names() == [] and not p.forget("keys")


def test_nothing_taught_means_no_encoding(tmp_path: Path) -> None:
    calls = []
    p = PersonalObjects(MemoryStore(tmp_path / "m.sqlite3"), lambda c: calls.append(c) or [], threshold=0.9)
    assert p.scan(_frame(), [], "s1", "k", ts=1.0) == []
    assert calls == []


def test_deleting_a_walk_deletes_its_sightings(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "m.sqlite3")
    p = PersonalObjects(store, colour_encoder, threshold=0.95)
    p.teach("keys", [_held_up()])
    for t in (1.0, 2.0):
        p.scan(_frame(square_at=(0, 30)), [], "s1", "kitchen", ts=t)
    store.delete_session("s1")
    assert p.last_seen("keys") is None and p.names() == ["keys"]
