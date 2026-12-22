"""What went wrong in the second test on a real phone: silence in the kitchen,
"something is in the way" over a bare floor, and rooms never recognised."""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

from backend.pipeline import depth
from backend.pipeline.auto_walk import AutoWalk
from backend.pipeline.depth import Clearance, clearance
from backend.pipeline.guide import BLOCKED_M, CLOSE_LOOKS, Guide, Sight
from backend.pipeline.hazard_announcer import WALK_INTO_CLASSES, HazardAnnouncer
from backend.pipeline.hazard_check import HazardCheck
from backend.pipeline.phone_link import PhoneLink
from backend.pipeline.room_signs import RoomSigns
from backend.pipeline.spatial_graph import SpatialGraph
from backend.test_auto_walk import FakeCamera
from backend.test_guide import CUP

SHAPE = (1138, 640)
FRIDGE = {"class": "refrigerator", "bbox": [410, 274, 639, 1135], "confidence": 0.9}
OVEN = {"class": "oven", "bbox": [97, 418, 383, 720], "confidence": 0.64}
BED = {"class": "bed", "bbox": [2, 669, 638, 1136], "confidence": 0.78}
TOILET = {"class": "toilet", "bbox": [117, 826, 474, 1131], "confidence": 0.7}


def _look(signs: RoomSigns, dets, start: float, seconds: float):
    found = []
    for i in range(int(seconds * 5)):
        room = signs.update(dets, SHAPE, start + i / 5)
        if room:
            found.append(room)
    return found


def test_a_fridge_and_an_oven_are_a_kitchen() -> None:
    assert _look(RoomSigns(), [FRIDGE, OVEN], 0.0, 4.0)[0] == "kitchen"
    assert _look(RoomSigns(), [BED], 0.0, 4.0)[0] == "bedroom"
    assert _look(RoomSigns(), [TOILET], 0.0, 4.0)[0] == "bathroom"


def test_a_glimpse_a_far_thing_or_two_rooms_at_once_name_no_room() -> None:
    assert _look(RoomSigns(), [FRIDGE, OVEN], 0.0, 0.8) == []
    far = {"class": "refrigerator", "bbox": [300, 500, 330, 580], "confidence": 0.9}
    assert _look(RoomSigns(), [far], 0.0, 5.0) == []
    assert _look(RoomSigns(), [FRIDGE, BED], 0.0, 5.0) == []
    assert _look(RoomSigns(), [{**BED, "confidence": 0.4}], 0.0, 5.0) == []


def test_the_person_is_right_about_the_room_while_the_same_things_are_in_view() -> None:
    signs = RoomSigns()
    _look(signs, [BED], 0.0, 4.0)
    signs.told(4.0)
    assert _look(signs, [BED], 4.0, 30.0) == []
    assert _look(signs, [FRIDGE, OVEN], 40.0, 5.0)[0] == "kitchen"
    assert _look(signs, [BED], 90.0, 5.0)[0] == "bedroom"


def _walk(tmp_path: Path, scores=None):
    sg, link = SpatialGraph(sessions_dir=tmp_path), PhoneLink()
    walk = AutoWalk(sg, FakeCamera(), lambda: None, link, place_scores=scores)
    return walk, sg, link


def _places(link):
    return [e for e in link.drain() if e["type"] == "place"]


def test_walking_into_the_kitchen_says_so_and_starts_a_new_walk(tmp_path: Path) -> None:
    walk, sg, link = _walk(tmp_path)
    walk.on_frame(0.0)
    walk.saw(  [BED], SHAPE, "bedroom")
    first = walk.session_id
    assert sg.get_location_name(first) == "bedroom"
    walk.on_frame(60.0)
    walk.saw([FRIDGE, OVEN], SHAPE, "kitchen")
    assert walk.place == "kitchen" and walk.session_id != first
    assert sg.get_location_name(first) == "bedroom"
    last = _places(link)[-1]
    assert last["how"] == "seen"
    assert last["text"] == ("This looks like the kitchen. I can see a refrigerator on your right "
                            "and an oven ahead of you.")
    walk.saw([FRIDGE, OVEN], SHAPE, "kitchen")
    assert _places(link) == []


def test_a_room_told_right_after_a_wrong_guess_corrects_it(tmp_path: Path) -> None:
    walk, sg, _ = _walk(tmp_path)
    walk.on_frame(0.0)
    walk.saw([BED], SHAPE, "bedroom")
    sid = walk.session_id
    walk.on_frame(5.0)
    walk.set_place("living room")
    assert walk.session_id == sid and sg.get_location_name(sid) == "living room"
    walk.on_frame(200.0)
    walk.set_place("kitchen")
    assert walk.session_id != sid and sg.get_location_name(sid) == "living room"


def test_a_room_not_recognised_at_first_is_tried_again_quietly(tmp_path: Path) -> None:
    answers = [{}, {"kitchen": 0.95}]
    walk, _, link = _walk(tmp_path, lambda frames: answers.pop(0))
    frame = np.zeros((48, 64, 3), np.uint8)
    for i in range(80):
        walk.on_frame(i / 2, frame)
        walk.tick(i / 2)
        if not answers:
            break
    events = link.drain()
    assert [e["type"] for e in events].count("place_unknown") == 1
    assert walk.place == "kitchen"


def test_room_scores_survive_an_index_full_of_unnamed_pictures(tmp_path: Path) -> None:
    chromadb = pytest.importorskip("chromadb")
    from backend.pipeline.keyframe_index import KeyframeIndex

    rng = np.random.default_rng(0)
    vecs = rng.normal(size=(400, 512)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    index = KeyframeIndex.__new__(KeyframeIndex)
    index._collection = chromadb.EphemeralClient().get_or_create_collection(
        f"kf_{time.time_ns()}", metadata={"hnsw:space": "cosine"})
    index._collection.add(
        ids=[str(i) for i in range(400)], embeddings=vecs.tolist(),
        metadatas=[{"location_name": "kitchen" if i == 7 else "Unknown place"} for i in range(400)])
    assert index.place_scores([vecs[7]] * 3) == {"kitchen": pytest.approx(1.0, abs=1e-3)}


def _scene(tilt_deg: float, height: float, box=None, wall: float = 6.0) -> np.ndarray:
    """Depth picture of a floor and a far wall, with a box (metres, columns, top row)."""
    h, w = 398, 224
    f = (h / 2) / np.tan(np.radians(35))
    y = ((np.arange(h) - h / 2) / f)[:, None]
    a = np.radians(tilt_deg)
    down, ahead = np.sin(a) + y * np.cos(a), np.cos(a) - y * np.sin(a)
    z = np.minimum(np.where(down > 1e-3, height / np.maximum(down, 1e-3), 99),
                   wall / np.maximum(ahead, 1e-3))
    z = np.repeat(z, w, axis=1)
    if box:
        metres, c1, c2, top = box
        z[top:, c1:c2] = np.minimum(z[top:, c1:c2], metres)
    noise = np.random.default_rng(0).normal(1, 0.02, z.shape)
    return (z * noise).astype(np.float32)


@pytest.mark.parametrize("tilt", [0, 20, 40, 50])
def test_a_bare_floor_is_not_in_the_way(tilt: int) -> None:
    assert clearance(_scene(tilt, 1.3)).ahead > BLOCKED_M


@pytest.mark.parametrize("tilt", [0, 20, 40])
def test_a_box_on_the_floor_a_table_and_a_wall_still_are(tilt: int) -> None:
    assert clearance(_scene(tilt, 1.3, box=(0.9, 70, 160, 120))).ahead < BLOCKED_M
    assert clearance(_scene(tilt, 1.3, wall=0.8)).ahead < BLOCKED_M
    assert clearance(_scene(max(tilt, 20), 0.5)).ahead < BLOCKED_M  # a table top half a metre below


def test_one_odd_look_is_not_an_obstacle_but_a_very_near_one_is() -> None:
    g, sight = Guide(CUP), Sight(0.5, 0.5, 3.0)
    blocked, clear = Clearance(1.0, 1.0, 1.0), Clearance(3, 3, 3)
    assert "in the way" not in g.update(sight, blocked, 0.0)["text"]
    assert "in the way" not in g.update(sight, clear, 0.5)["text"]
    said = [g.update(sight, blocked, 1.0 + i)["text"] for i in range(CLOSE_LOOKS)]
    assert "in the way" in said[-1]
    assert "in the way" in Guide(CUP).update(sight, Clearance(2, 0.6, 2), 0.0)["text"]


def test_your_own_legs_and_hands_are_not_someone_ahead() -> None:
    lap = {"class": "person", "bbox": [1, 755, 399, 1136], "confidence": 0.6}
    someone = {"class": "person", "bbox": [192, 219, 373, 1138], "confidence": 0.8}
    a = HazardAnnouncer(classes=WALK_INTO_CLASSES, worn=True)
    assert a.update([lap], 640, 1138, 0.0) == []
    assert a.update([someone], 640, 1138, 5.0)[0]["text"].startswith("Someone")
    assert HazardAnnouncer().update([lap], 640, 1138, 0.0) != []


CHAIR = {"class": "chair", "bbox": [200, 300, 440, 1100], "confidence": 0.9}


def _check(metres, announcer):
    said = []
    estimate = None if metres is None else (lambda rgb: np.full((60, 34), metres, np.float32))
    check = HazardCheck(lambda: estimate, lambda: np.zeros((*SHAPE, 3), np.uint8), said.append,
                        announcer.withdraw, threaded=False)
    return check, said


def test_a_chair_that_only_looks_near_is_not_announced_until_it_is() -> None:
    a = HazardAnnouncer(classes=WALK_INTO_CLASSES, cooldown_s=30.0, worn=True)
    check, said = _check(4.5, a)
    for e in a.update([CHAIR], 640, 1138, 0.0):
        check.submit(e, SHAPE)
    assert said == []
    check, said = _check(1.5, a)
    assert a.update([CHAIR], 640, 1138, 1.0) == []
    for e in a.update([CHAIR], 640, 1138, 4.0):
        check.submit(e, SHAPE)
    assert [e["text"] for e in said] == ["Chair ahead, about 2 steps"]
    assert "bbox" not in said[0]
    assert a.update([CHAIR], 640, 1138, 8.0) == []


def test_without_depth_the_chair_is_announced_by_size() -> None:
    a = HazardAnnouncer(worn=True)
    check, said = _check(None, a)
    for e in a.update([CHAIR], 640, 1138, 0.0):
        check.submit(e, SHAPE)
    assert said[0]["text"] == "Chair ahead, within reach"


def test_a_failing_depth_model_never_silences_a_warning() -> None:
    a = HazardAnnouncer(worn=True)
    said = []

    def broken(_):
        raise RuntimeError("no memory")

    check = HazardCheck(lambda: broken, lambda: np.zeros((*SHAPE, 3), np.uint8), said.append, a.withdraw, threaded=False)
    check.submit(a.update([CHAIR], 640, 1138, 0.0)[0], SHAPE)
    assert len(said) == 1
    assert depth.distance_in(np.ones((4, 4)), [0, 0, 4, 4], 4, 4) == 1.0
