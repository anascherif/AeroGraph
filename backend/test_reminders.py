"""'Remind me to take my pills when you see the kettle': by thing, room or time."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from backend.pipeline import phone_commands, registry, reminders
from backend.pipeline.intents import Intent, classify
from backend.pipeline.memory_store import MemoryStore
from backend.pipeline.reminders import Reminders, parse


def _at(hour: int, minute: int = 0, day: int = 22) -> float:
    return time.mktime((2026, 12, day, hour, minute, 0, 0, 0, -1))


NOW = _at(14, 30)


@pytest.fixture()
def store(tmp_path):
    return MemoryStore(tmp_path / "m.sqlite3")


@pytest.mark.parametrize("said,task,kind,value", [
    ("take my pills when you see the kettle", "take my pills", "see", "kettle"),
    ("call mum when i am in the kitchen", "call mum", "place", "kitchen"),
    ("water the plants when i get to the balcony", "water the plants", "place", "balcony"),
    ("lock up when i go into my bedroom", "lock up", "place", "bedroom"),
])
def test_things_and_rooms(said, task, kind, value) -> None:
    r = parse(said, NOW)
    assert (r.task, r.kind, r.value, r.daily) == (task, kind, value, False)


@pytest.mark.parametrize("said,due,daily", [
    ("eat at 8 pm", _at(20), False), ("eat at 8 p m", _at(20), False), ("eat at 8 30 pm", _at(20, 30), False),
    ("eat at eight", _at(20), False), ("eat at 3", _at(15), False), ("eat at 9 am", _at(9, day=23), False),
    ("eat at 12 pm", _at(12, day=23), False), ("eat at midnight", _at(0, day=23), False),
    ("eat at 15 00", _at(15), False), ("eat tomorrow at 3 pm", _at(15, day=23), False),
    ("eat at half past 4", _at(16, 30), False),
    ("eat every day at 8 am", _at(8, day=23), True), ("eat at 8 am every day", _at(8, day=23), True),
    ("eat in 20 minutes", NOW + 1200, False), ("eat in an hour", NOW + 3600, False),
    ("eat in half an hour", NOW + 1800, False), ("eat in two hours", NOW + 7200, False),
])
def test_times(said, due, daily) -> None:
    r = parse(said, NOW)
    assert (r.task, r.kind, r.due, r.daily) == ("eat", "time", due, daily)


@pytest.mark.parametrize("said", ["take my pills", "eat at 25 pm", "eat at 13 am", "when you see the cup"])
def test_what_it_cannot_place_is_not_guessed(said) -> None:
    assert parse(said, NOW) is None


@pytest.mark.parametrize("text,kind,arg", [
    ("Remind me to take my pills at 8 p.m.", "remind", "take my pills at 8 p m"),
    ("please remind me to call mum when I'm in the kitchen", "remind", "call mum when i am in the kitchen"),
    ("What are my reminders?", "reminders", ""), ("do I have any reminders", "reminders", ""),
    ("cancel my reminders", "reminders_off", ""), ("delete all reminders", "reminders_off", ""),
    ("cancel the reminder to call mum", "reminders_off", "call mum"),
])
def test_commands(text, kind, arg) -> None:
    assert classify(text) == Intent(kind, arg)


def _tick(r, now, *, place="", classes=(), personal=(), connected=True):
    return r.check(now, place=place, seen=frozenset(classes) | frozenset(personal), connected=connected)


def test_a_time_comes_once(store) -> None:
    r = Reminders(store)
    r.add(parse("eat at 3 pm", NOW), NOW)
    assert _tick(r, _at(14, 59)) == []
    assert _tick(r, _at(15)) == ["You asked me to remind you to eat."]
    assert _tick(r, _at(15, 1)) == [] and r.all() == []


def test_every_day_comes_back_tomorrow(store) -> None:
    r = Reminders(store)
    r.add(parse("take my pills every day at 3 pm", NOW), NOW)
    assert _tick(r, _at(15)) == ["You asked me to remind you to take your pills."]
    assert _tick(r, _at(16)) == []
    assert r.all()[0].due == _at(15, day=23)


def test_a_missed_time_is_told_late_when_the_phone_is_back(store) -> None:
    r = Reminders(store)
    r.add(parse("eat at 3 pm", NOW), NOW)
    assert _tick(r, _at(15), connected=False) == []
    assert _tick(r, _at(16, 30)) == ["At 3 PM, while I was off, I should have reminded you to eat."]


def test_a_restart_keeps_them(store) -> None:
    Reminders(store).add(parse("eat at 3 pm", NOW), NOW)
    assert _tick(Reminders(store), _at(15))


def test_seeing_the_thing_reminds_but_not_when_it_was_in_view_all_along(store) -> None:
    r = Reminders(store)
    r.add(parse("take my pills when you see the kettle", NOW), NOW, classes=("kettle",))
    assert _tick(r, NOW + 1, classes=["kettle"]) == []
    assert _tick(r, NOW + 60, classes=["cup"]) == []
    assert _tick(r, NOW + 90, classes=["kettle"]) == ["I see the kettle. You asked me to remind you to take your pills."]
    assert _tick(r, NOW + 91, classes=["kettle"]) == []


def test_entering_the_room_reminds_but_not_when_already_there(store) -> None:
    r = Reminders(store)
    _tick(r, NOW, place="kitchen")
    r.add(parse("call mum when i am in the kitchen", NOW), NOW)
    assert _tick(r, NOW + 5, place="kitchen") == []
    _tick(r, NOW + 60, place="hall")
    assert _tick(r, NOW + 90, place="Kitchen") == ["You're in the kitchen. You asked me to remind you to call mum."]


def test_forget_everything_takes_them_too(store) -> None:
    r = Reminders(store)
    r.add(parse("eat at 3 pm", NOW), NOW)
    store.wipe()
    assert r.all() == [] and _tick(r, _at(15)) == []


@pytest.fixture()
def say(store, monkeypatch):
    for name in ("auto_walk", "guide", "personal_objects", "spatial_graph"):
        monkeypatch.setattr(registry, name, None)
    monkeypatch.setattr(registry, "reminders", Reminders(store))
    monkeypatch.setattr(phone_commands, "clock", lambda: NOW)
    return lambda t: phone_commands.run_command(t)["speech"]


def test_it_repeats_what_it_understood(say) -> None:
    assert say("remind me to take my pills at 8") == "Okay. At 8 PM I'll remind you to take your pills."
    assert say("remind me to eat every day at 8 am") == "Okay. Every day at 8 AM I'll remind you to eat."
    assert say("remind me to eat at 9 am") == "Okay. Tomorrow at 9 AM I'll remind you to eat."
    assert say("remind me to call mum when I'm in the kitchen") == (
        "Okay. When you go into the kitchen I'll remind you to call mum.")
    assert say("remind me to wash it when you see the cup") == "Okay. When I next see your cup I'll remind you to wash it."


def test_a_thing_it_does_not_know_is_refused_with_a_way_out(say) -> None:
    text = say("remind me to pay when you see the unicorn")
    assert "don't know what the unicorn looks like" in text and "remember this as my unicorn" in text
    assert say("what are my reminders") == "You have no reminders."


def test_a_taught_thing_works(say, monkeypatch) -> None:
    monkeypatch.setattr(registry, "personal_objects", SimpleNamespace(names=lambda: ["keys"]))
    assert say("remind me to lock up when you see my keys") == "Okay. When I next see your keys I'll remind you to lock up."


def test_unclear_asks_when(say) -> None:
    assert say("remind me to eat") == reminders.HOW


def test_listing_and_cancelling(say) -> None:
    say("remind me to eat at 8 pm")
    say("remind me to call mum when I'm in the kitchen")
    assert say("what are my reminders") == (
        "You have 2 reminders. At 8 PM: eat. When you go into the kitchen: call mum.")
    assert say("cancel the reminder to call mum") == "Okay, I've cancelled the reminder to call mum."
    assert say("cancel the reminder to fly") == "I have no reminder to fly."
    assert say("cancel my reminders") == "Okay, I've cancelled your reminder."
    assert say("what are my reminders") == "You have no reminders."


def _heard(text, now=NOW):
    intent = classify(text)
    assert intent.kind == "remind", intent
    return parse(intent.arg, now)


@pytest.mark.parametrize("said,due,daily", [
    ("Remind me at 8 PM to eat", _at(20), False), ("At 8 PM, remind me to eat", _at(20), False),
    ("remind me to eat at 8pm", _at(20), False), ("remind me to eat at 8:30pm", _at(20, 30), False),
    ("remind me to eat every evening at 8", _at(20), True),
    ("remind me to eat every morning at 8", _at(8, day=23), True),
    ("remind me every morning at 8 to eat", _at(8, day=23), True),
    ("remind me to eat at 8 every night", _at(20), True),
    ("remind me to eat tonight at 8", _at(20), False), ("remind me to eat at 8 tonight", _at(20), False),
    ("remind me to eat at 8 in the evening", _at(20), False),
    ("remind me to eat at 8 in the morning", _at(8, day=23), False),
    ("remind me to eat tomorrow morning at 8", _at(8, day=23), False),
    ("remind me to eat tomorrow evening at 8", _at(20, day=23), False),
    ("remind me tomorrow at 9 am to eat", _at(9, day=23), False),
    ("remind me to eat at 9 am tomorrow", _at(9, day=23), False),
    ("In 20 minutes, remind me to eat", NOW + 1200, False), ("remind me in 20 minutes to eat", NOW + 1200, False),
    ("remind me to eat in twenty five minutes", NOW + 1500, False),
    ("remind me to eat at quarter past 8 pm", _at(20, 15), False),
    ("remind me to eat at a quarter to 8 pm", _at(19, 45), False),
    ("remind me to eat at 8 o'clock", _at(20), False), ("remind me to eat at 12 at night", _at(0, day=23), False),
])
def test_the_ways_people_say_times(said, due, daily) -> None:
    r = _heard(said)
    assert (r.task, r.kind, r.due, r.daily) == ("eat", "time", due, daily)


def test_morning_and_evening_hold_whatever_the_time_is_now() -> None:
    late = _at(21, 30)
    assert _heard("remind me to eat every evening at 8", late).due == _at(20, day=23)
    assert _heard("remind me to eat every morning at 8", late).due == _at(8, day=23)


@pytest.mark.parametrize("said,kind,value", [
    ("When you see the kettle, remind me to eat", "see", "kettle"),
    ("remind me when you see the kettle to eat", "see", "kettle"),
    ("when I'm in the kitchen remind me to eat", "place", "kitchen"),
    ("remind me when I get to the kitchen to eat", "place", "kitchen"),
])
def test_the_thing_or_room_may_come_first(said, kind, value) -> None:
    r = _heard(said)
    assert (r.task, r.kind, r.value) == ("eat", kind, value)


@pytest.mark.parametrize("said", ["remind me to eat at 8 am and 8 pm", "remind me to eat tomorrow",
                                  "remind me to eat every morning", "remind me to eat tonight at 8 am",
                                  "remind me to look at two paintings"])
def test_half_a_time_is_asked_about(said) -> None:
    assert _heard(said) is None
