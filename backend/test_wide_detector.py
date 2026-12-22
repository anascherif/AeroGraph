"""The second detector: more kinds of things, slower, and only when it is sure."""
from __future__ import annotations

import threading

import numpy as np
import pytest

from backend.config import DETECTION_CLASSES
from backend.pipeline import registry, vocabulary
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.camera_stream import CameraStream
from backend.pipeline.hazard_announcer import HazardAnnouncer
from backend.pipeline.query_engine import is_unsupported, resolve_classes
from backend.pipeline.temporal_diff import without_wide
from backend.pipeline.wide_detector import SecondLook, boxes_from

FRAME = np.zeros((480, 640, 3), np.uint8)


def _det(cls, bbox=(100, 100, 200, 200), conf=0.8):
    x1, y1, x2, y2 = bbox
    return {"class": cls, "bbox": list(bbox), "centroid": [(x1 + x2) // 2, (y1 + y2) // 2], "confidence": conf}


@pytest.fixture()
def wide():
    vocabulary.enable(vocabulary.WIDE)
    yield
    vocabulary.enable(())


class Script:
    def __init__(self, *looks) -> None:
        self.looks = list(looks)

    def __call__(self, _frame):
        return self.looks.pop(0) if self.looks else []


def _run(script, times, core=(), **kw):
    second = SecondLook(script, threaded=False, every_s=1.0, **kw)
    return [[d["class"] for d in second.look(FRAME, t, list(core))] for t in times]


def test_something_is_believed_only_when_seen_twice() -> None:
    assert _run(Script([_det("lamp")], [_det("lamp")]), [0, 1]) == [[], ["lamp"]]
    assert _run(Script([_det("lamp")], [], [], []), [0, 1, 2, 3]) == [[], [], [], []]


def test_it_looks_once_a_second_and_forgets_what_is_gone() -> None:
    script = Script([_det("lamp")], [_det("lamp")], [], [])
    assert _run(script, [0, 0.5, 1, 1.5, 2, 3]) == [[], [], ["lamp"], ["lamp"], ["lamp"], []]


def test_an_old_look_is_not_told_as_now() -> None:
    second = SecondLook(Script([_det("lamp")], [_det("lamp")]), threaded=False, every_s=1.0, paused=lambda: paused[0])
    paused = [False]
    second.look(FRAME, 0, [])
    assert second.look(FRAME, 1, [])
    paused[0] = True
    assert second.look(FRAME, 3, [])
    assert second.look(FRAME, 5, []) == []


def test_the_fast_detector_wins_when_both_see_the_same_thing() -> None:
    script = Script([_det("mug"), _det("lamp", (400, 0, 500, 100))], [_det("mug"), _det("lamp", (400, 0, 500, 100))])
    assert _run(script, [0, 1], core=[_det("cup", (102, 100, 200, 200))])[1] == ["lamp"]


def test_the_frame_loop_never_waits_for_it() -> None:
    go = threading.Event()
    second = SecondLook(lambda _f: go.wait(5) and [], every_s=0.0)
    for t in range(20):
        assert second.look(FRAME, t, []) == []
    go.set()


def test_a_failing_model_is_not_fatal() -> None:
    def broken(_f):
        raise RuntimeError("no")
    assert _run(broken, [0, 1]) == [[], []]


def test_boxes_are_mapped_back_from_the_padded_square() -> None:
    boxes = np.array([[208.0, 208.0, 65.0, 65.0], [208.0, 208.0, 60.0, 60.0], [100.0, 200.0, 50.0, 50.0]]).T[None]
    scores = np.array([[0.9, 0.8, 0.0], [0.0, 0.0, 0.3]])[None]
    out = boxes_from(boxes, scores, ["lamp", "door"], {"lamp": 0.5, "door": 0.5}, (480, 640), 416)
    assert len(out) == 1
    assert out[0]["class"] == "lamp" and out[0]["bbox"] == [270, 190, 370, 290]


def test_the_new_names_do_not_repeat_the_old_ones() -> None:
    assert not set(vocabulary.WIDE) & set(DETECTION_CLASSES)
    assert all(0.3 <= t <= 0.9 for t in vocabulary.WIDE.values())


def test_questions_know_the_new_names_only_while_the_model_runs(wide) -> None:
    assert resolve_classes("my glasses") == ["glasses"]
    assert not is_unsupported("glasses")
    assert resolve_classes("the tap") == ["faucet"]
    vocabulary.enable(())
    assert resolve_classes("my glasses") == [] and is_unsupported("glasses")
    assert resolve_classes("the tap") == []


def test_what_it_cannot_tell_apart_stays_unsupported(wide) -> None:
    assert is_unsupported("wallet") and "wallet" not in vocabulary.WIDE


def test_they_are_said_properly() -> None:
    assert sp.with_article("bread") == "some bread"
    assert sp.verb_be("headphones") == "are"
    assert sp.object_reference("glasses") == "your glasses"
    assert sp.object_reference("lamp") == "the lamp"


def test_what_changed_is_not_filled_with_them() -> None:
    assert without_wide({"lamp": {}, "chair": {}}) == {"chair": {}}


def test_a_trash_can_in_the_way_is_announced_but_a_lamp_is_not() -> None:
    near = (200, 100, 440, 470)
    assert HazardAnnouncer().update([_det("trash can", near)], 640, 480, 1.0)[0]["text"].startswith("Trash can ahead")
    assert HazardAnnouncer().update([_det("lamp", near)], 640, 480, 1.0) == []


def test_the_camera_adds_them_to_what_everyone_sees(monkeypatch) -> None:
    for name in ("detector", "spatial_graph", "keyframe_index", "safety_monitor"):
        monkeypatch.setattr(registry, name, None)
    monkeypatch.setattr(registry, "second_look", SecondLook(lambda _f: [_det("lamp")], threaded=False, every_s=1.0))
    cam = CameraStream(capture_factory=lambda _s: None)
    cam.process_frame(FRAME, 0.0)
    assert [d["class"] for d in cam.process_frame(FRAME, 1.0).detections] == ["lamp"]
