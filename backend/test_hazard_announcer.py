"""Unit tests for HazardAnnouncer (pure, time is passed in)."""

from __future__ import annotations

from backend.pipeline.hazard_announcer import DEFAULT_CLASSES, HazardAnnouncer

W, H = 640, 480


def box(cls: str, cx: float, height: float, width: float | None = None) -> dict:
    """Detection centred at x=cx with the given box height in pixels."""
    width = width if width is not None else height * 0.6
    return {"class": cls, "bbox": [cx - width / 2, 240 - height / 2, cx + width / 2, 240 + height / 2],
            "confidence": 0.9}


# Chair heights for each band on a 480 px frame.
REACH = 300   # 62 %
NEAR = 200    # 42 %
STEPS = 100   # 21 %
FAR = 40      # 8 %


def test_default_classes_cover_hazards_and_obstacles() -> None:
    for cls in ("bottle", "backpack", "chair", "person", "car", "suitcase"):
        assert cls in DEFAULT_CLASSES
    for cls in ("tv", "cup", "laptop", "dining table"):
        assert cls not in DEFAULT_CLASSES


def test_announces_new_obstacle_once_while_it_stays_put() -> None:
    a = HazardAnnouncer()
    events = a.update([box("chair", 320, REACH)], W, H, now=0.0)
    assert events == [{
        "type": "announce", "priority": "high", "text": "Chair ahead, within reach",
        "class": "chair", "distance": "within_reach", "side": "ahead", "clock": 12,
        "timestamp": 0.0,
    }]
    for t in range(1, 40):
        assert a.update([box("chair", 320, REACH)], W, H, now=t * 0.5) == []


def test_ignores_non_obstacles_and_far_objects() -> None:
    a = HazardAnnouncer()
    assert a.update([box("tv", 320, REACH), box("cup", 320, REACH)], W, H, now=0.0) == []
    assert a.update([box("chair", 320, FAR)], W, H, now=1.0) == []
    assert a.update([{"class": "chair", "bbox": [1, 2, 3], "confidence": 0.9}], W, H, now=2.0) == []


def test_far_object_is_announced_when_it_comes_into_range() -> None:
    a = HazardAnnouncer()
    assert a.update([box("chair", 320, FAR)], W, H, now=0.0) == []
    events = a.update([box("chair", 100, STEPS)], W, H, now=0.5)
    assert len(events) == 1
    assert events[0]["text"] == "Chair on your left, a few steps away"
    assert events[0]["priority"] == "normal"


def test_proximity_escalation_bypasses_class_cooldown() -> None:
    a = HazardAnnouncer()
    first = a.update([box("chair", 320, STEPS)], W, H, now=0.0)
    assert first[0]["distance"] == "few_steps"
    # Same band: silent.
    assert a.update([box("chair", 320, STEPS)], W, H, now=3.0) == []
    # Closer, well inside the 8 s class cooldown: announced.
    closer = a.update([box("chair", 320, NEAR)], W, H, now=3.0 + 0.1)
    assert closer[0]["text"] == "Chair ahead, close by"
    assert closer[0]["priority"] == "high"  # close and straight ahead
    # Moving back out does not re-announce.
    assert a.update([box("chair", 320, STEPS)], W, H, now=7.0) == []


def test_escalation_still_respects_global_gap() -> None:
    a = HazardAnnouncer(min_gap_s=2.5)
    assert a.update([box("chair", 320, STEPS)], W, H, now=0.0)
    assert a.update([box("chair", 320, REACH)], W, H, now=1.0) == []  # too soon
    events = a.update([box("chair", 320, REACH)], W, H, now=2.6)
    assert events and events[0]["distance"] == "within_reach"


def test_per_class_cooldown_after_disappearing() -> None:
    a = HazardAnnouncer(cooldown_s=8.0, absent_reset_s=3.0)
    assert a.update([box("chair", 320, NEAR)], W, H, now=0.0)
    # Short flicker (< absent_reset_s) is ignored entirely.
    assert a.update([], W, H, now=1.0) == []
    assert a.update([box("chair", 320, NEAR)], W, H, now=2.0) == []
    # Gone for a while, then back before the cooldown ends: still quiet.
    assert a.update([], W, H, now=6.0) == []
    assert a.update([box("chair", 320, NEAR)], W, H, now=7.0) == []
    # Gone again and back after the cooldown: announced afresh.
    assert a.update([], W, H, now=11.0) == []
    assert a.update([box("chair", 320, NEAR)], W, H, now=12.0)


def test_global_rate_limit_queues_lower_priority() -> None:
    a = HazardAnnouncer(min_gap_s=2.5)
    frame = [box("bottle", 600, 60, 30), box("chair", 320, REACH)]
    first = a.update(frame, W, H, now=0.0)
    assert [e["class"] for e in first] == ["chair"]  # high priority wins
    assert a.update(frame, W, H, now=1.0) == []      # rate limited
    second = a.update(frame, W, H, now=2.6)          # the bottle's turn
    assert [e["class"] for e in second] == ["bottle"]
    assert second[0]["text"] == "Bottle on your right, close by"
    assert a.update(frame, W, H, now=6.0) == []


def test_closest_instance_of_a_class_is_used() -> None:
    a = HazardAnnouncer()
    events = a.update([box("chair", 60, FAR), box("chair", 600, REACH)], W, H, now=0.0)
    assert events[0]["text"] == "Chair on your right, within reach"
    assert events[0]["clock"] == 2


def test_people_and_vehicles() -> None:
    a = HazardAnnouncer(min_gap_s=0)
    person = a.update([box("person", 80, STEPS * 2, 60)], W, H, now=0.0)
    assert person[0]["text"] == "Someone on your left, close by"
    assert "your person" not in person[0]["text"].lower()
    car = a.update([box("car", 320, 80, 240)], W, H, now=0.1)
    assert car[0]["priority"] == "high"


def test_custom_classes_and_reset() -> None:
    a = HazardAnnouncer(classes={"tv"})
    assert a.update([box("chair", 320, REACH)], W, H, now=0.0) == []
    assert a.update([box("tv", 320, REACH)], W, H, now=0.0)
    a.reset()
    assert a.update([box("tv", 320, REACH)], W, H, now=0.1)
