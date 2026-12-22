"""The spoken diary: only what was recorded, with honest times."""
from __future__ import annotations

import time

from backend.pipeline import diary
from backend.pipeline.memory_store import PersonalSighting


def _at(hour: int, minute: int = 0, day: int = 22) -> float:
    return time.mktime((2026, 12, day, hour, minute, 0, 0, 0, -1))


NOW = _at(18)


def _walk(place, start, end):
    return {"location_name": place, "started_at": start, "stopped_at": end}


def _seen(name, place, ts):
    return PersonalSighting(name, "s", place, ts, "left", "near")


def test_today_in_order_with_times_and_things() -> None:
    walks = [_walk("bedroom", _at(10, 30), _at(10, 50)), _walk("kitchen", _at(9, 5), _at(9, 40)),
             _walk("office", _at(8, 0, 21), _at(9, 0, 21))]
    text = diary.day_text(walks, [_seen("keys", "kitchen", _at(9, 10)), _seen("keys", "bedroom", _at(10, 31))], NOW, 0)
    assert text == ("Today you were in the kitchen from 9:05 AM to 9:40 AM, then in the bedroom from 10:30 AM "
                    "to 10:50 AM. I last saw your keys in the bedroom at 10:31 AM.")


def test_yesterday() -> None:
    text = diary.day_text([_walk("office", _at(8, 0, 21), _at(9, 0, 21))], [], NOW, 1)
    assert text == "Yesterday you were in the office from 8:00 AM to 9:00 AM."


def test_a_short_pause_in_the_same_room_is_one_stay() -> None:
    walks = [_walk("kitchen", _at(9), _at(9, 20)), _walk("kitchen", _at(9, 30), _at(10))]
    assert diary.day_text(walks, [], NOW, 0) == "Today you were in the kitchen from 9:00 AM to 10:00 AM."


def test_the_walk_going_on_now_and_a_very_short_one() -> None:
    walks = [_walk("hall", _at(17), _at(17) + 20), _walk("kitchen", _at(17, 30), None)]
    assert diary.day_text(walks, [], NOW, 0) == (
        "Today you were in the hall at 5:00 PM, then in the kitchen since 5:30 PM.")


def test_a_room_it_did_not_know_is_not_named() -> None:
    walks = [_walk("Unknown place", _at(9), _at(9, 20))]
    assert diary.day_text(walks, [], NOW, 0) == "Today you were somewhere I didn't recognise from 9:00 AM to 9:20 AM."


def test_a_busy_day_says_the_latest_stays_and_how_many_there_were() -> None:
    walks = [_walk(f"room {i}", _at(8 + i), _at(8 + i, 30)) for i in range(9)]
    text = diary.day_text(walks, [], NOW, 0)
    assert text.startswith("Today I have 9 stays. The last 5: in the room 4 from")
    assert "room 3" not in text


def test_nothing_recorded_is_not_you_did_nothing() -> None:
    assert diary.day_text([], [], NOW, 0) == "I have nothing from today. I only remember while the camera is on."


def test_my_things() -> None:
    last = {"keys": _seen("keys", "kitchen", NOW - 3600), "wallet": None}
    assert diary.things_text(last, NOW) == (
        "I last saw your keys in the kitchen, about an hour ago. "
        "I haven't seen your wallet since you showed it to me.")
    assert "Hold your keys up and say, remember this as my keys." in diary.things_text({}, NOW)


def test_left_behind_names_only_what_was_seen_today_in_another_room() -> None:
    last = {"keys": _seen("keys", "kitchen", _at(17)), "phone": _seen("phone", "hall", _at(17, 30)),
            "wallet": _seen("wallet", "office", _at(9, 0, 21)), "bag": None}
    assert diary.left_behind_text(last, "hall", NOW) == (
        "I last saw your keys in the kitchen, about an hour ago. I can't tell if you took them with you.")


def test_nothing_seen_elsewhere_is_not_a_promise() -> None:
    last = {"phone": _seen("phone", "hall", _at(17, 30))}
    text = diary.left_behind_text(last, "hall", NOW)
    assert text == "I haven't seen any of your things in another room today. I only notice what the camera sees."
    assert "Hold your keys up" in diary.left_behind_text({}, "hall", NOW)


def test_left_behind_two_things_and_an_unknown_room() -> None:
    last = {"keys": _seen("keys", "kitchen", _at(17)), "cup": _seen("cup", "Unknown place", _at(17))}
    text = diary.left_behind_text(last, "", NOW)
    assert "your keys in the kitchen" in text and "somewhere I didn't recognise" in text
    assert text.endswith("I can't tell if you took them with you.")
