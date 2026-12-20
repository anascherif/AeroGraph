"""Unit tests for backend.pipeline.spatial_phrasing (pure functions)."""

from __future__ import annotations

import time

import pytest

from backend.pipeline import spatial_phrasing as sp


# --- names / grammar -------------------------------------------------------

@pytest.mark.parametrize("noun,plural", [
    ("chair", "chairs"),
    ("dining table", "dining tables"),
    ("couch", "couches"),
    ("bus", "buses"),
    ("box", "boxes"),
    ("sandwich", "sandwiches"),
    ("person", "people"),
    ("knife", "knives"),
    ("mouse", "mice"),
    ("scissors", "scissors"),
    ("cell phone", "cell phones"),
    ("TV", "TVs"),
    ("toy", "toys"),
    ("berry", "berries"),
])
def test_pluralize(noun: str, plural: str) -> None:
    assert sp.pluralize(noun) == plural


@pytest.mark.parametrize("noun,expected", [
    ("chair", "a chair"),
    ("apple", "an apple"),
    ("umbrella", "an umbrella"),
    ("orange", "an orange"),
    ("TV", "a TV"),
    ("hour", "an hour"),
    ("university", "a university"),
    ("scissors", "a pair of scissors"),
])
def test_with_article(noun: str, expected: str) -> None:
    assert sp.with_article(noun) == expected


def test_count_phrase() -> None:
    assert sp.count_phrase("chair", 1) == "a chair"
    assert sp.count_phrase("chair", 2) == "2 chairs"
    assert sp.count_phrase("person", 3) == "3 people"
    assert sp.count_phrase("change", 0) == "no changes"


def test_object_reference_is_person_safe() -> None:
    assert sp.object_reference("cup") == "your cup"
    assert sp.object_reference("cell phone") == "your phone"
    assert sp.object_reference("chair") == "the chair"
    assert sp.object_reference("dining table") == "the table"
    assert sp.object_reference("person") == "the person"
    assert sp.object_reference("person", definite=False) == "someone"
    assert sp.object_reference("apple", definite=False) == "an apple"
    for cls in ("person", "chair", "cup", "bottle"):
        assert "your person" not in sp.object_reference(cls)
        assert "your person" not in sp.object_reference(cls, definite=False)


def test_verb_agreement_and_join() -> None:
    assert sp.verb_be("cup") == "is"
    assert sp.verb_be("scissors") == "are"
    assert sp.join_and([]) == ""
    assert sp.join_and(["a"]) == "a"
    assert sp.join_and(["a", "b"]) == "a and b"
    assert sp.join_and(["a", "b", "c"]) == "a, b and c"
    assert sp.names_list(["dining table", "cup", "dining table"]) == ["table", "cup"]


# --- direction -------------------------------------------------------------

@pytest.mark.parametrize("cx,hour", [
    (0.0, 10), (0.1, 10), (0.2, 11), (0.3, 11), (0.5, 12),
    (0.6, 12), (0.7, 1), (0.8, 1), (0.95, 2), (1.0, 2),
    (-0.5, 10), (1.5, 2),  # out-of-range values clamp
])
def test_clock_hour(cx: float, hour: int) -> None:
    assert sp.clock_hour(cx) == hour


def test_clock_and_side_phrases() -> None:
    assert sp.clock_phrase(0.5) == "12 o'clock"
    assert sp.side_phrase(0.1) == "on your left"
    assert sp.side_phrase(0.5) == "ahead of you"
    assert sp.side_phrase(0.9) == "on your right"
    assert sp.side_word(0.5) == "ahead"
    assert sp.side_word(0.9) == "on your right"


def test_normalized_x_handles_missing_width() -> None:
    assert sp.normalized_x([320, 0], 640) == pytest.approx(0.5)
    assert sp.normalized_x([320, 0], None) == pytest.approx(0.5)
    assert sp.normalized_x([320, 0], 0) == pytest.approx(0.5)


# --- distance --------------------------------------------------------------

def test_distance_bands_for_furniture() -> None:
    # Chair filling most of the frame height: within reach.
    assert sp.distance_band([100, 40, 400, 470], 640, 480, "chair") == sp.REACH
    # Chair about 40 % of the frame: close by.
    assert sp.distance_band([200, 200, 330, 400], 640, 480, "chair") == sp.NEAR
    # Chair about 20 % of the frame: a few steps away.
    assert sp.distance_band([300, 200, 360, 300], 640, 480, "chair") == sp.STEPS
    # Tiny chair: across the room.
    assert sp.distance_band([300, 200, 320, 230], 640, 480, "chair") == sp.FAR


def test_small_objects_are_scaled_up() -> None:
    box = [300, 300, 360, 380]  # ~17 % of frame height
    assert sp.distance_band(box, 640, 480, "chair") == sp.STEPS
    assert sp.distance_band(box, 640, 480, "cup") == sp.NEAR


def test_distance_band_degenerate_inputs() -> None:
    assert sp.distance_band([0, 0, 0, 0], 640, 480) == sp.FAR
    assert sp.distance_band([10, 10, 5, 5], 640, 480) == sp.FAR  # inverted box
    assert sp.distance_band([1, 2, 3], 640, 480) == sp.FAR
    assert sp.apparent_size([0, 0, 640, 480], None, None) == pytest.approx(1.0)


def test_distance_phrase_and_rank() -> None:
    assert sp.distance_phrase(sp.REACH) == "within reach"
    assert sp.distance_phrase(sp.STEPS) == "a few steps away"
    assert sp.distance_phrase("bogus") == "across the room"
    assert sp.band_rank(sp.REACH) < sp.band_rank(sp.NEAR) < sp.band_rank(sp.FAR)
    assert sp.band_rank("bogus") > sp.band_rank(sp.FAR)


def test_position_of_accepts_graph_and_detector_shapes() -> None:
    graph_obj = {
        "class": "cup", "last_bbox": [560, 300, 620, 380],
        "last_centroid": [590, 340], "frame_w": 640, "frame_h": 480,
    }
    pos = sp.position_of(graph_obj)
    assert pos["clock"] == 2
    assert pos["side"] == sp.RIGHT
    assert pos["distance"] == sp.NEAR
    assert pos["phrase"] == "on your right, close by"

    det = {"class": "chair", "bbox": [280, 40, 360, 470], "confidence": 0.9}
    pos = sp.position_of(det)  # centroid derived from bbox, default frame
    assert pos["clock"] == 12
    assert pos["distance"] == sp.REACH


# --- movement --------------------------------------------------------------

def test_movement_phrase() -> None:
    assert sp.movement_phrase([0.5, 0.5], [0.4, 0.5]) == "a little to your left"
    assert sp.movement_phrase([0.3, 0.5], [0.6, 0.5]) == "about a step to your right"
    assert sp.movement_phrase([0.5, 0.3], [0.5, 0.6]) == "about a step closer to you"
    assert sp.movement_phrase([0.5, 0.6], [0.5, 0.45]) == "a little farther away"
    assert sp.movement_phrase([0.1, 0.5], [0.9, 0.5]) == "across the room, to your right"


# --- time ------------------------------------------------------------------

def _local_ts(hour: int, minute: int = 0, day_offset: int = 0) -> float:
    base = time.localtime()
    return time.mktime((base.tm_year, base.tm_mon, base.tm_mday + day_offset,
                        hour, minute, 0, 0, 0, -1))


@pytest.mark.parametrize("age,phrase", [
    (0, "just now"),
    (9, "just now"),
    (12, "10 seconds ago"),
    (38, "40 seconds ago"),
    (60, "about a minute ago"),
    (5 * 60 + 10, "about 5 minutes ago"),
    (70 * 60, "about an hour ago"),
])
def test_recency_phrase_short_ages(age: float, phrase: str) -> None:
    now = _local_ts(20)
    assert sp.recency_phrase(now - age, now) == phrase


def test_recency_phrase_long_ages() -> None:
    now = _local_ts(20)
    assert sp.recency_phrase(_local_ts(17), now) == "about 3 hours ago"
    assert sp.recency_phrase(_local_ts(8), now) == "earlier today"
    assert sp.recency_phrase(_local_ts(20, day_offset=-1), now) == "yesterday"
    assert sp.recency_phrase(_local_ts(20, day_offset=-3), now) == "3 days ago"
    assert sp.recency_phrase(_local_ts(20, day_offset=-10), now) == "over a week ago"
    # Clock skew (future timestamps) is treated as "just now".
    assert sp.recency_phrase(now + 30, now) == "just now"


def test_since_phrase() -> None:
    now = _local_ts(20)
    assert sp.since_phrase(now - 600, now) == "in the last hour"
    assert sp.since_phrase(_local_ts(9), now) == "since this morning"
    assert sp.since_phrase(_local_ts(14), now) == "since this afternoon"
    assert sp.since_phrase(_local_ts(18, 30), now) == "since this evening"
    assert sp.since_phrase(_local_ts(9, day_offset=-1), now) == "since yesterday"
    assert sp.since_phrase(_local_ts(9, day_offset=-30), now) == "since your last visit"
    assert sp.since_phrase(_local_ts(9, day_offset=-3), now).startswith("since ")


def test_seconds_label() -> None:
    assert sp.seconds_label(40) == "40 s"
    assert sp.seconds_label(300) == "5 min"
    assert sp.seconds_label(7200) == "2 h"
    assert sp.seconds_label(3 * 86400) == "3 d"
