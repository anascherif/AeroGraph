"""'Take me to my cup': turn-by-turn directions from one camera."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from backend.pipeline import depth, guide
from backend.pipeline.guide import Clearance, Guide, GuideWorker, Sight, Target

CUP = Target(name="your cup", classes=("cup",))


def _run(g: Guide, sights, *, clear=None, start=0.0, gap=1.0):
    out = []
    for i, s in enumerate(sights):
        out.append(g.update(s, clear, start + i * gap))
    return out


def test_first_sight_says_where_and_how_far_in_steps() -> None:
    e = Guide(CUP).update(Sight(0.5, 0.5, 2.3), None, 0.0)
    assert e["text"] == "Your cup is straight ahead, about 3 steps."
    assert (e["type"], e["state"], e["pan"]) == ("guide", "guiding", 0.0)


@pytest.mark.parametrize("cx,words", [
    (0.30, "Turn a little left"), (0.05, "Turn left"), (0.70, "Turn a little right"), (0.95, "Turn right"),
])
def test_turns_toward_the_side_it_is_on(cx, words) -> None:
    e = Guide(CUP).update(Sight(cx, 0.5, 2.3), None, 0.0)
    assert words + ", about 3 steps." in e["text"]
    assert (e["pan"] < 0) == (cx < 0.5)


def test_does_not_repeat_itself_but_keeps_the_beacon_going() -> None:
    first, second = _run(Guide(CUP), [Sight(0.5, 0.5, 2.3)] * 2)
    assert first["text"] and second["text"] == ""
    assert second["band"] == "few_steps"


def test_counts_down_as_the_person_walks() -> None:
    events = _run(Guide(CUP), [Sight(0.5, 0.5, m) for m in (3.5, 3.5, 3.5, 2.3, 2.3, 2.3, 2.3)], gap=2.0)
    assert "Straight ahead, about 3 steps." in [e["text"] for e in events[1:]]


def test_arrival_needs_two_looks_and_says_where_to_reach() -> None:
    g = Guide(CUP)
    first, second = _run(g, [Sight(0.3, 0.8, 0.7), Sight(0.3, 0.8, 0.7)])
    assert first["state"] == "guiding"
    assert second["state"] == "arrived"
    assert second["text"] == "Stop. Your cup is within reach, a little to your left, low down."
    assert g.done


def test_without_depth_it_guides_by_size_and_never_counts_steps() -> None:
    g = Guide(CUP)
    e = g.update(Sight(0.5, 0.5, None, "few_steps"), None, 0.0)
    assert e["text"] == "Your cup is straight ahead, a few steps away."
    _run(g, [Sight(0.5, 0.5, None, "within_reach")] * 2, start=5.0)
    assert g.done


def test_lost_says_which_way_to_turn_and_is_silent_for_a_blink() -> None:
    g = Guide(CUP)
    g.update(Sight(0.1, 0.5, 3.0), None, 0.0)
    assert g.update(None, None, 1.0)["text"] == ""
    e = g.update(None, None, 3.0)
    assert e["state"] == "searching"
    assert e["text"] == "I can't see your cup now. It was on your left. Turn slowly that way."


def test_lost_when_close_means_it_dropped_out_of_the_picture() -> None:
    g = Guide(CUP)
    g.update(Sight(0.5, 0.9, 1.0), None, 0.0)
    e = g.update(None, None, 3.0)
    assert e["text"] == "I can't see your cup now, but it was very close, ahead of you. Reach out slowly."


def test_gives_up_after_a_while() -> None:
    g = Guide(CUP)
    e = None
    for t in range(0, 60):
        e = g.update(None, None, float(t))
        if g.done:
            break
    assert e["state"] == "stopped" and "stopped looking" in e["text"]


def test_warns_of_something_nameless_in_the_way_and_the_roomier_side() -> None:
    e = Guide(CUP).update(Sight(0.5, 0.5, 3.0), Clearance(0.8, 0.7, 2.5), 0.0)
    assert e["priority"] == "high"
    assert e["text"] == "Stop. Something is in the way. There is more room on your right."
    e = Guide(CUP).update(Sight(0.5, 0.5, 3.0), Clearance(0.8, 0.7, 0.9), 0.0)
    assert e["text"] == "Stop. Something is in the way."


def test_the_table_the_cup_stands_on_is_not_in_the_way() -> None:
    e = Guide(CUP).update(Sight(0.5, 0.5, 1.2), Clearance(0.8, 0.8, 0.8), 0.0)
    assert "in the way" not in e["text"]


def test_obstacles_are_watched_while_the_target_is_out_of_sight() -> None:
    e = Guide(CUP).update(None, Clearance(2.0, 0.6, 2.0), 0.0)
    assert e["text"].startswith("Stop. Something is in the way.")


def test_never_calls_the_way_clear() -> None:
    texts = " ".join(e["text"] for e in _run(Guide(CUP), [Sight(0.5, 0.5, 3.0)] * 5, clear=Clearance(9, 9, 9), gap=3))
    assert "clear" not in texts and "safe" not in texts


def test_clearance_reads_three_columns_and_ignores_the_floor() -> None:
    d = np.full((90, 90), 4.0, np.float32)
    d[20:60, 30:60] = 0.7
    d[80:, :] = 0.3
    c = depth.clearance(d)
    assert c.ahead == pytest.approx(0.7) and c.left == pytest.approx(4.0) and c.right == pytest.approx(4.0)


def test_distance_reads_the_middle_of_the_box() -> None:
    d = np.full((90, 90), 5.0, np.float32)
    d[30:60, 30:60] = 1.5
    assert depth.distance_in(d, [200, 200, 400, 400], 600, 600) == pytest.approx(1.5)
    assert depth.distance_in(d, [10, 10, 10, 10], 600, 600) is None


class Link:
    def __init__(self) -> None:
        self.events = []

    def publish(self, e) -> None:
        self.events.append(e)


def _worker(link, detections, *, ts=100.0, estimate=None, busy=lambda: False, box=lambda n: None):
    frame = np.zeros((600, 600, 3), np.uint8)
    cam = SimpleNamespace(
        latest_frame=lambda: frame,
        get_live_snapshot=lambda: {"frame_shape": [600, 600], "timestamp": ts, "detections": detections})
    return GuideWorker(cam, link, depth=lambda: estimate, clock=lambda: 100.0, busy=busy, personal_box=box, threaded=False)


def _det(cls, x1, x2, conf=0.9):
    return {"class": cls, "confidence": conf, "bbox": [x1, 250, x2, 350]}


def test_worker_publishes_directions_for_the_wanted_class_only() -> None:
    link = Link()
    w = _worker(link, [_det("chair", 0, 100), _det("cup", 480, 560)],
                estimate=lambda f: np.full((60, 60), 2.3, np.float32))
    w.start(CUP)
    w.step()
    assert "Turn right, about 3 steps." in link.events[-1]["text"]


def test_worker_ignores_an_old_picture() -> None:
    link = Link()
    w = _worker(link, [_det("cup", 250, 350)], ts=90.0)
    w.start(CUP)
    w.step()
    assert link.events[-1]["state"] == "searching"


def test_worker_follows_a_taught_thing() -> None:
    link = Link()
    w = _worker(link, [], box=lambda n: ([400, 200, 600, 400], 99.5) if n == "keys" else None)
    w.start(Target(name="your keys", personal="keys"))
    w.step()
    assert "right" in link.events[-1]["text"]


def test_a_depth_failure_does_not_stop_the_directions() -> None:
    def broken(_f):
        raise RuntimeError("no memory")

    link = Link()
    w = _worker(link, [_det("cup", 250, 350)], estimate=broken)
    w.start(CUP)
    w.step()
    assert "straight ahead" in link.events[-1]["text"]


def test_a_safety_check_ends_the_guiding() -> None:
    link = Link()
    w = _worker(link, [_det("cup", 250, 350)], busy=lambda: True)
    w.start(CUP)
    w.step()
    assert not w.active and link.events[-1] == {**link.events[-1], "state": "stopped", "text": ""}


def test_stop_tells_the_phone_to_silence_the_beacon() -> None:
    link = Link()
    w = _worker(link, [])
    assert w.stop() is False
    w.start(CUP)
    assert w.stop() is True
    assert link.events[-1]["state"] == "stopped" and not w.active


def test_the_loop_thread_runs_and_ends(monkeypatch) -> None:
    monkeypatch.setattr(guide, "STEP_GAP_S", 0.01)
    link = Link()
    w = _worker(link, [_det("cup", 250, 350)], estimate=lambda f: np.full((60, 60), 0.6, np.float32))
    w._threaded = True
    w.start(CUP)
    w._thread.join(3.0)
    assert not w.active and link.events[-1]["state"] == "arrived"


def test_blocked_leaves_room_for_a_slow_look() -> None:
    g = Guide(CUP)
    g.update(Sight(0.5, 0.5, 3.0), Clearance(1.0, 1.0, 1.0), 0.0)
    e = g.update(Sight(0.5, 0.5, 3.0), Clearance(1.0, 1.0, 1.0), 0.5)
    assert e["text"] == "Stop. Something is in the way."


def test_worker_tells_which_other_work_can_wait() -> None:
    w = _worker(Link(), [])
    assert not w.wants_quiet(personal=False) and not w.wants_quiet(personal=True)
    w.start(CUP)
    assert w.wants_quiet(personal=False) and w.wants_quiet(personal=True)
    w.start(Target(name="your keys", personal="keys"))
    assert w.wants_quiet(personal=False) and not w.wants_quiet(personal=True)


def _box(cls, x1, y1, x2, y2, conf=0.9):
    return {"class": cls, "confidence": conf, "bbox": [x1, y1, x2, y2]}


def test_a_seat_with_someone_or_something_on_it_is_not_free() -> None:
    empty, taken, bagged = (_box("chair", x, 200, x + 100, 400) for x in (0, 200, 400))
    others = [_box("person", 210, 100, 290, 390), _box("backpack", 420, 260, 480, 320)]
    assert guide.free_seats([empty, taken, bagged, *others]) == [empty]


def test_things_near_a_seat_do_not_take_it() -> None:
    chair = _box("chair", 200, 200, 300, 400)
    beside = [_box("person", 320, 50, 420, 400), _box("backpack", 150, 380, 205, 440), _box("dining table", 100, 200, 400, 400)]
    assert guide.free_seats([chair, *beside]) == [chair]


def test_the_worker_leads_to_the_free_seat_even_when_less_sure_of_it() -> None:
    link = Link()
    w = _worker(link, [_box("chair", 0, 200, 100, 400, 0.95), _box("person", 5, 100, 95, 390),
                       _box("chair", 480, 200, 580, 400, 0.6)], estimate=lambda f: np.full((60, 60), 2.3, np.float32))
    w.start(guide.SEAT)
    w.step()
    assert link.events[-1]["text"] == "I see an empty seat. Turn right, about 3 steps."


def test_arriving_at_a_seat_says_to_feel_it_first() -> None:
    _, second = _run(Guide(guide.SEAT), [Sight(0.5, 0.5, 0.7)] * 2)
    assert second["text"] == "Stop. An empty seat is within reach, ahead of you. Feel it before you sit."
