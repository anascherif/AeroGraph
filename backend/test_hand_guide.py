"""After "within reach": the hand is led to the thing, and danger is said first."""
from __future__ import annotations

import numpy as np
import pytest

from backend.pipeline.guide import GuideWorker, Target
from backend.pipeline.hand_guide import HandGuide, HandSight, Thing, can_lead_hand, caution
from backend.pipeline.hands import Hand, anchors, hands_from

CUP = Target(name="your cup", classes=("cup",))


def _thing(cx=0.5, cy=0.5, size=0.1, metres=0.6):
    return Thing((cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2), metres)


def _guide(target=CUP):
    return HandGuide(target, started=0.0)


def test_left_and_right_come_first() -> None:
    g = _guide()
    assert g.update(HandSight(0.9, 0.9, 0.4), _thing(), 0.0)["text"] == "Move your hand left."
    assert _guide().update(HandSight(0.35, 0.9, 0.4), _thing(), 0.0)["text"] == "Move your hand a little right."


def test_reaching_over_a_table_is_forward_not_up() -> None:
    assert _guide().update(HandSight(0.5, 0.8, 0.35), _thing(), 0.0)["text"] == "Straight ahead. Reach forward."


def test_higher_and_lower_at_the_same_distance() -> None:
    assert _guide().update(HandSight(0.5, 0.85, 0.6), _thing(), 0.0)["text"] == "Now up."
    assert _guide().update(HandSight(0.5, 0.15, 0.6), _thing(), 0.0)["text"] == "Now down."


def test_without_depth_it_says_up_not_forward() -> None:
    assert _guide().update(HandSight(0.5, 0.85, None), _thing(metres=None), 0.0)["text"] == "Now up."


def test_touching_needs_two_looks_and_the_same_distance() -> None:
    g = _guide()
    first = g.update(HandSight(0.5, 0.5, 0.6), _thing(), 0.0)
    assert first["state"] == "guiding" and not g.done
    last = g.update(HandSight(0.5, 0.5, 0.6), _thing(), 0.5)
    assert last["state"] == "arrived" and g.done
    assert last["text"] == "Your hand should be at your cup. Close it gently."


def test_in_front_of_it_but_not_yet_there_is_forward() -> None:
    g = _guide()
    for t in range(3):
        e = g.update(HandSight(0.5, 0.5, 0.3), _thing(metres=0.7), t * 3.0)
        assert "forward" in e["text"].lower()
    assert not g.done


def test_a_hand_that_covers_the_thing_counts_as_there() -> None:
    g = _guide()
    g.update(HandSight(0.6, 0.6, 0.5), _thing(), 0.0)
    g.update(HandSight(0.52, 0.52, 0.6), None, 0.6)
    assert g.update(HandSight(0.52, 0.52, 0.6), None, 1.2)["state"] == "arrived"


def test_no_hand_asks_for_it_and_does_not_nag() -> None:
    g = _guide()
    said = [g.update(None, _thing(), t)["text"] for t in (0.0, 1.0, 4.0, 5.0, 13.0)]
    assert said == ["", "", "I can't see your hand. Hold it out in front of the camera.", "",
                    "I can't see your hand. Hold it out in front of the camera."]


def test_it_does_not_chatter() -> None:
    g = _guide()
    assert g.update(HandSight(0.9, 0.5, 0.6), _thing(), 0.0)["text"]
    assert g.update(HandSight(0.2, 0.5, 0.6), _thing(), 0.5)["text"] == ""
    assert g.update(HandSight(0.2, 0.5, 0.6), _thing(), 1.6)["text"] == "Move your hand right."


def test_it_gives_up_in_the_end() -> None:
    g = _guide()
    g.update(None, None, 0.0)
    e = g.update(None, None, 60.0)
    assert e["state"] == "stopped" and g.done and "stopped" in e["text"]


def test_the_beep_comes_from_the_side_to_move_to() -> None:
    e = _guide().update(HandSight(0.9, 0.5, 0.6), _thing(cx=0.3), 0.0)
    assert e["pan"] < 0 and e["band"] == "few_steps"
    assert _guide().update(HandSight(0.52, 0.55, 0.3), _thing(), 0.0)["band"] == "within_reach"


@pytest.mark.parametrize("cls,word", [("knife", "sharp"), ("scissors", "sharp"), ("kettle", "hot"), ("frying pan", "hot"),
                                      ("cup", "")])
def test_sharp_and_hot_things_are_said_first(cls, word) -> None:
    text = caution(Target(name=cls, classes=(cls,)))
    assert (word in text) if word else text == ""


@pytest.mark.parametrize("cls,ok", [("cup", True), ("glasses", True), ("stove", False), ("oven", False), ("chair", False),
                                    ("person", False), ("dog", False), ("door handle", True)])
def test_a_hand_is_never_led_to_a_stove_or_a_person(cls, ok) -> None:
    assert can_lead_hand(Target(name=cls, classes=(cls,)), _thing()) is ok


def test_a_taught_thing_needs_a_box_not_a_ninth_of_the_picture() -> None:
    keys = Target(name="your keys", personal="keys")
    assert can_lead_hand(keys, _thing(size=0.1)) and not can_lead_hand(keys, _thing(size=0.33))


def test_palm_boxes_come_back_in_picture_places() -> None:
    a = anchors()
    assert a.shape == (2016, 2)
    deltas, scores = np.zeros((1, 2016, 18), np.float32), np.full((1, 2016, 1), -9.0, np.float32)
    i = int(np.argmin(np.abs(a - 0.5).sum(axis=1)))
    scores[0, i, 0] = 4.0
    deltas[0, i, 2:4] = 40
    deltas[0, i, 4 + 1] = 20          # wrist, below
    deltas[0, i, 4 + 2 * 2 + 1] = -20  # base of the middle finger, above
    hand = hands_from(deltas, scores, (480, 640))[0]
    assert hand.score > 0.9
    assert abs(hand.tip[0] - 0.5) < 0.05 and hand.tip[1] < 0.4


class _Cam:
    def __init__(self) -> None:
        self.dets = [{"class": "cup", "bbox": [280, 200, 360, 300], "centroid": [320, 250], "confidence": 0.9}]

    def get_live_snapshot(self):
        return {"detections": self.dets, "frame_shape": (480, 640), "timestamp": NOW[0]}

    def latest_frame(self):
        return np.zeros((480, 640, 3), np.uint8)


NOW = [0.0]


def _worker(hands, target=CUP):
    said = []
    link = type("L", (), {"publish": lambda self, e: said.append(e)})()
    w = GuideWorker(_Cam(), link, depth=lambda: lambda _f: np.full((48, 64), 0.6), clock=lambda: NOW[0],
                    threaded=False, find_hand=lambda: hands)
    w.start(target)
    return w, said


def test_arriving_goes_on_with_the_hand() -> None:
    NOW[0] = 0.0
    w, said = _worker(lambda _f: Hand((300, 220, 340, 260), (0.5, 0.5), 0.9))
    for _ in range(6):
        w.step()
        NOW[0] += 1.0
    states = [e["state"] for e in said]
    assert states.count("arrived") == 2 and states[-1] == "arrived"
    first = next(e for e in said if e["state"] == "arrived")
    assert first["text"].endswith("Now hold out your open hand, and I'll lead it there.")
    assert "Your hand should be at your cup" in said[-1]["text"]
    assert not w.active


def test_without_the_hand_model_arriving_is_the_end() -> None:
    NOW[0] = 0.0
    w, said = _worker(None)
    for _ in range(4):
        w.step()
        NOW[0] += 1.0
    assert said[-1]["state"] == "arrived" and "hold out your open hand" not in said[-1]["text"] and not w.active


def test_a_kettle_is_called_hot_before_the_hand_goes_out() -> None:
    NOW[0] = 0.0
    w, said = _worker(lambda _f: None, Target(name="the kettle", classes=("cup",)))
    w._guide.target = Target(name="the kettle", classes=("kettle", "cup"))
    for _ in range(3):
        w.step()
        NOW[0] += 1.0
    text = next(e for e in said if e["state"] == "arrived")["text"]
    assert text.index("hot") < text.index("hold out your open hand")


def test_the_slow_depth_model_runs_only_once_the_hand_is_lined_up() -> None:
    NOW[0] = 0.0
    tip = [0.1]
    w, said = _worker(lambda _f: Hand((300, 220, 340, 260), (tip[0], 0.8), 0.9))
    looks = []
    w._depth = lambda: lambda _f: looks.append(1) or np.full((48, 64), 0.6)
    while not any(e["state"] == "arrived" for e in said):
        w.step()
        NOW[0] += 1.0
    looks.clear()
    w.step()
    assert said[-1]["text"] == "Move your hand right." and not looks
    tip[0] = 0.5
    w.step()
    assert looks


def test_a_busy_laptop_does_not_leave_the_hand_in_silence() -> None:
    NOW[0] = 0.0
    w, said = _worker(lambda _f: Hand((300, 220, 340, 260), (0.5, 0.5), 0.9))
    while not any(e["state"] == "arrived" for e in said):
        w.step()
        NOW[0] += 1.0
    before = []

    def slow(_f):
        before.append([e["text"] for e in said][-1])
        return np.full((48, 64), 0.6)

    w._depth, w._depth_took = lambda: slow, 4.0
    w.step()
    assert before == ["Straight ahead. Reach forward."]
