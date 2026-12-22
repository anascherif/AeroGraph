"""Whole spoken sentences, the way people say them on the phone."""
from __future__ import annotations

import json

import pytest

from backend.pipeline import understand as u
from backend.pipeline.intents import Intent


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    def offline(*_a, **_k):
        raise RuntimeError("offline")
    monkeypatch.setattr(u, "_ask_model", offline)


def _heard(text: str) -> list[tuple[str, str]]:
    return [(i.kind, i.arg) for i in u.understand(text)]


@pytest.mark.parametrize("text,want", [
    # Word for word from the first test with a real phone.
    ("This is my mouse. Can you, can you see it? It is, uh, it is on the desk, I think.", [("remember", "mouse")]),
    ("this is my mouse can you can you see it it is uh it is on the desk i think", [("remember", "mouse")]),
    ("This is my kitchen. This is my kitchen, can you see it?", [("set_place", "kitchen")]),
    ("this is my kitchen this is my kitchen can you see it", [("set_place", "kitchen")]),
    ("This is my mouse, remember it.", [("remember", "mouse")]),
    ("this is my mouse remember it", [("remember", "mouse")]),
    ("This is my bedroom and I'm going to the kitchen.", [("set_place", "bedroom"), ("going", "kitchen")]),
    ("this is my bedroom and i am going to the kitchen", [("set_place", "bedroom"), ("going", "kitchen")]),
    ("Guide me to my mouse", [("guide", "mouse")]),
    ("Can you guide me back to my mouse please?", [("guide", "mouse")]),
    ("Okay so um take me to to my mouse now", [("guide", "mouse")]),
])
def test_what_was_said_in_the_first_real_test(text, want) -> None:
    assert _heard(text) == want


@pytest.mark.parametrize("text,want", [
    ("this is the kitchen", [("set_place", "kitchen")]),
    ("I think I'm in the living room", [("set_place", "living room")]),
    ("now I'm in the bathroom", [("set_place", "bathroom")]),
    ("We are now in the kitchen", [("set_place", "kitchen")]),
    ("remember this as my bedroom", [("set_place", "bedroom")]),
    ("I'm in the pantry", [("set_place", "pantry")]),
    ("this room is my office", [("set_place", "office")]),
    ("I just got to the kitchen", [("set_place", "kitchen")]),
    ("I'm going to the kitchen", [("going", "kitchen")]),
    ("let's go to the living room", [("going", "living room")]),
    ("I'm here", [("arrived", "")]), ("okay I have arrived", [("arrived", "")]),
])
def test_rooms_are_places_not_things(text, want) -> None:
    assert _heard(text) == want


@pytest.mark.parametrize("text,want", [
    ("this is the remote", [("remember", "remote")]),
    ("remember my blue mug", [("remember", "blue mug")]),
    ("Can you remember this mouse?", [("remember", "mouse")]),
    ("I'm holding my wallet, remember it", [("remember", "wallet")]),
    ("here is my cup", [("remember", "cup")]),
    ("Remember this as my keys, okay?", [("remember", "keys")]),
    ("this is my cup and this is my phone", [("remember", "cup"), ("remember", "phone")]),
    ("remember this", [("remember", "")]),
    ("help me get to the chair", [("guide", "chair")]),
    ("take me back to my bag", [("guide", "bag")]),
    ("show me where my cup is", [("where", "cup")]),
    ("do you know where my keys are", [("where", "keys")]),
    ("I can't find my phone", [("where", "phone")]),
    ("I'm looking for my glasses", [("where", "glasses")]),
    ("can you see my cup", [("where", "cup")]),
    ("take me to it", [("guide", "it")]), ("okay take me there please", [("guide", "it")]),
    ("where is my cup? take me to it", [("where", "cup"), ("guide", "it")]),
    ("where is my cup on the table", [("where", "cup")]),
    ("uh what is what is around me", [("around", "")]),
    ("what did you hear", [("heard", "")]),
])
def test_everyday_wordings(text, want) -> None:
    assert _heard(text) == want


@pytest.mark.parametrize("text,want", [
    ("help help help", "help"), ("I've fallen and I can't get up", "help"),
    ("help me find my keys", "where"), ("help me, where are my keys", "where"),
    ("remind me to take my pills when I'm in the kitchen", "remind"),
    ("When I'm in the kitchen, remind me to turn off the stove", "remind"),
    ("Yes, forget everything", "forget_yes"), ("stop", "okay"),
])
def test_safety_and_reminders_are_not_split(text, want) -> None:
    assert [k for k, _ in _heard(text)] == [want]


@pytest.mark.parametrize("text", ["I'm in a hurry", "I'm in the middle of something", "this is the best day", "I'm in bed with a cold and it is boring", "I'm going to take a nap",
                                  "tell me what this is", "I want to forget everything about that day"])
def test_chatter_changes_nothing(text) -> None:
    assert [k for k, _ in _heard(text)] == ["question"]


def _model(monkeypatch, *steps) -> list[str]:
    asked = []

    def answer(text: str) -> str:
        asked.append(text)
        return "```json\n" + json.dumps({"steps": list(steps)}) + "\n```"
    monkeypatch.setattr(u, "_ask_model", answer)
    return asked


def test_the_model_is_asked_only_when_the_rules_do_not_know(monkeypatch) -> None:
    asked = _model(monkeypatch, {"do": "guide", "name": "mouse"})
    assert _heard("take me to my cup") == [("guide", "cup")] and asked == []
    assert _heard("my hand wants the mouse, bring it there") == [("guide", "mouse")] and len(asked) == 1


def test_the_model_cannot_invent_names_or_start_anything_dangerous(monkeypatch) -> None:
    said = "blah the thing over by there"
    for step in ({"do": "remember", "name": "wallet"}, {"do": "help"}, {"do": "forget_yes", "name": "everything"},
                 {"do": "forget", "name": "thing"}, {"do": "okay"}, "junk"):
        _model(monkeypatch, step)
        assert _heard(said) == [("question", said)], step


def test_words_that_mean_nothing_are_unclear_not_a_question(monkeypatch) -> None:
    _model(monkeypatch, {"do": "unclear"})
    assert _heard("the the bless you of no") == [("unclear", "the the bless you of no")]


def test_a_broken_answer_from_the_model_is_a_question(monkeypatch) -> None:
    monkeypatch.setattr(u, "_ask_model", lambda _t: "sorry?")
    assert u.understand("is the stove on") == [Intent("question", "is the stove on")]


@pytest.mark.parametrize("text,want", [
    ("Give me to my mouse.", [("guide", "mouse")]),
    ("I mean the kitchen.", [("set_place", "kitchen")]), ("Kitchen.", [("set_place", "kitchen")]),
])
def test_what_an_accent_does_to_commands(text, want) -> None:
    assert _heard(text) == want


def test_rules_say_when_they_do_not_know() -> None:
    assert u.by_rules("Amir") == [] and u.by_rules("What you saw how and move.") == []
    assert u.by_rules("where is my cup") == [Intent("where", "cup")]


@pytest.mark.parametrize("do", ["remember", "set_place", "going"])
def test_a_bare_name_never_saves_anything(monkeypatch, do: str) -> None:
    """ "Where am I?" was heard as "Royal honey." and that thing was then learned."""
    monkeypatch.setattr(u, "_ask_model", lambda text: json.dumps({"steps": [{"do": do, "name": "royal honey"}]}))
    assert [(i.kind, i.arg) for i in u.understand("Royal honey.")] == [("unclear", "Royal honey.")]
    assert u.understand("uh so that one there is royal honey yes")[0].kind == do
