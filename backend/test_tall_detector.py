"""Phone pictures are tall: they get a detector of their own shape."""
from __future__ import annotations

import numpy as np

from backend.pipeline.tall_detector import ByShape, boxes_from


def _raw(*rows):
    out = np.zeros((4 + 3, len(rows)), np.float32)
    for i, (cx, cy, w, h, cls, score) in enumerate(rows):
        out[:4, i] = cx, cy, w, h
        out[4 + cls, i] = score
    return out


NAMES = {0: "cup", 1: "mouse", 2: "zebra"}


def test_boxes_come_back_in_picture_pixels() -> None:
    # 640x1138 shown at half size, with 32 grey pixels left of it.
    got = boxes_from(_raw((132, 220, 100, 40, 1, 0.8)), NAMES, {"cup", "mouse"}, 0.5, 0.5, (32, 20), (1138, 640))
    assert got == [{"class": "mouse", "bbox": [100, 360, 300, 440], "centroid": [200, 400], "confidence": 0.8}]


def test_weak_unknown_and_double_boxes_are_left_out() -> None:
    raw = _raw((50, 50, 20, 20, 0, 0.9), (51, 50, 20, 20, 0, 0.6), (50, 50, 20, 20, 2, 0.9), (90, 90, 9, 9, 1, 0.3))
    got = boxes_from(raw, NAMES, {"cup", "mouse"}, 0.5, 1.0, (0, 0), (100, 100))
    assert [(d["class"], d["confidence"]) for d in got] == [("cup", 0.9)]


def test_boxes_stay_inside_the_picture() -> None:
    got = boxes_from(_raw((5, 98, 30, 30, 0, 0.9)), NAMES, {"cup"}, 0.5, 1.0, (0, 0), (100, 100))
    assert got[0]["bbox"] == [0, 83, 20, 100]


class _Fake:
    def __init__(self, name, fails=False):
        self.name, self.fails = name, fails

    def detect(self, _frame, confidence=None):
        if self.fails:
            raise RuntimeError("no")
        return [(self.name, confidence)]


def test_the_shape_of_the_picture_chooses_and_a_failure_falls_back() -> None:
    tall, wide = np.zeros((1138, 640, 3), np.uint8), np.zeros((480, 640, 3), np.uint8)
    both = ByShape(_Fake("tall"), _Fake("square"))
    assert both.detect(tall, 0.3) == [("tall", 0.3)] and both.detect(wide) == [("square", None)]
    assert ByShape(_Fake("tall", fails=True), _Fake("square")).detect(tall) == [("square", None)]
