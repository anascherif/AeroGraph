"""POST /v1/phone/command(_text): what each spoken command does."""
from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import phone
from backend.pipeline import phone_camera, phone_commands, registry
from backend.pipeline.memory_store import PersonalSighting
from backend.pipeline.safety_answers import CANCELLED_SPEECH
from backend.pipeline.safety_monitor import SafetyState

NOW = 1_000_000.0


class FakeEngine:
    def __init__(self, found=None) -> None:
        self.found = found or {}
        self.calls = []

    def describe_surroundings(self, sid, limit=4):
        return f"around {sid}, {limit} things"

    def answer_detailed(self, q, *, session_id, location_name):
        self.calls.append((q, session_id, location_name))
        return {"answer": f"answer to {q}", "source": "memory", "intent": None}

    def find(self, phrase, *, session_id, location_name="", include_past=True):
        return self.found.get((phrase, include_past))


class FakeWalk:
    def __init__(self, sid="s1", place="kitchen") -> None:
        self.session_id, self.place = sid, place
        self.told = []

    def what_changed(self):
        return "Since yesterday: Your cup moved."

    def set_place(self, name, *, how="told"):
        self.told.append((name, how))
        self.place = name


class FakePersonal:
    def __init__(self, sightings=None) -> None:
        self.sightings = sightings or {}
        self.taught = []
        self.forgotten = []

    def names(self):
        return sorted(self.sightings)

    def last_seen(self, name):
        return self.sightings.get(name)

    def teach(self, name, frames):
        self.taught.append((name, frames))
        return len(frames)

    def forget(self, name):
        self.forgotten.append(name)
        return name in self.sightings


@pytest.fixture()
def env(monkeypatch):
    engine = FakeEngine()
    walk = FakeWalk()
    personal = FakePersonal()
    for name, value in (("auto_walk", walk), ("personal_objects", personal), ("object_memory", None),
                        ("keyframe_index", None), ("safety_monitor", None), ("spatial_graph", None),
                        ("camera_stream", None)):
        monkeypatch.setattr(registry, name, value)
    monkeypatch.setattr(phone_commands, "_engine", lambda: engine)
    monkeypatch.setattr(phone_commands, "clock", lambda: NOW)
    app = FastAPI()
    app.include_router(phone.router)
    return SimpleNamespace(client=TestClient(app), engine=engine, walk=walk, personal=personal)


def _say(env, text):
    r = env.client.post("/v1/phone/command_text", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def test_help_alone_starts_the_countdown(env) -> None:
    body = _say(env, "Help!")
    assert (body["intent"], body["client_action"]) == ("help", "help_countdown")
    assert "cancel" in body["speech"].lower()


def test_help_me_find_my_keys_is_a_search_from_personal_objects(env) -> None:
    env.personal.sightings["keys"] = PersonalSighting("keys", "s0", "kitchen", NOW - 600, "left", "")
    body = _say(env, "help me find my keys")
    assert (body["intent"], body["arg"], body["client_action"]) == ("where", "keys", None)
    assert body["speech"] == "I think I saw your keys on your left in the kitchen, about 10 minutes ago."


def test_where_uses_this_walk_before_the_lasting_memory(env, monkeypatch) -> None:
    env.engine.found[("cup", False)] = "Your cup is at 2 o'clock, within reach."
    monkeypatch.setattr(registry, "object_memory", SimpleNamespace(last_seen_text=lambda t, now: "memory"))
    assert _say(env, "where is my cup")["speech"] == "Your cup is at 2 o'clock, within reach."


def test_where_falls_back_to_the_lasting_memory_then_past_walks(env, monkeypatch) -> None:
    monkeypatch.setattr(registry, "object_memory", SimpleNamespace(
        last_seen_text=lambda t, now: "I last saw your cup near the desk in the bedroom, yesterday." if t == "cup" else None))
    assert _say(env, "where is my cup")["speech"] == "I last saw your cup near the desk in the bedroom, yesterday."
    env.engine.found[("remote", True)] = "I last saw it here yesterday."
    assert _say(env, "where is the remote")["speech"] == "I last saw it here yesterday."


def test_where_falls_back_to_visual_search(env, monkeypatch) -> None:
    hits = [{"id": "kf", "distance": 0.70, "metadata": {"location_name": "kitchen", "timestamp": NOW - 3600}}]
    monkeypatch.setattr(registry, "keyframe_index", SimpleNamespace(search_by_text=lambda t, n_results: hits))
    assert _say(env, "where is my umbrella")["speech"] == (
        "I may have seen something like that in the kitchen, about an hour ago.")
    hits[0]["distance"] = 0.9
    assert _say(env, "where is my umbrella")["speech"].startswith("I haven't seen an umbrella yet.")
    assert _say(env, "where are my keys")["speech"] == (
        "I haven't seen your keys yet. If you show me, I'll look out for them: "
        "hold them up and say, remember this as my keys.")


def test_where_for_something_taught_but_never_seen(env) -> None:
    env.personal.sightings["wallet"] = None
    assert _say(env, "find my wallet")["speech"] == "I haven't seen your wallet since you showed it to me."


def test_what_changed_needs_no_session_buttons(env) -> None:
    body = _say(env, "what changed?")
    assert (body["intent"], body["speech"]) == ("changed", "Since yesterday: Your cup moved.")


def test_remember_teaches_from_live_frames_in_rgb(env, monkeypatch) -> None:
    bgr = np.zeros((4, 4, 3), dtype=np.uint8)
    bgr[..., 0] = 255
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    monkeypatch.setattr(phone_camera.phone_frames, "capture_frames", lambda n, over_s: [bgr] * n)
    body = _say(env, "remember this as my wallet")
    assert body["speech"] == "Got it. I'll remember your wallet."
    name, frames = env.personal.taught[0]
    assert name == "wallet" and len(frames) == 5 and frames[0][0, 0, 2] == 255


def test_remember_with_no_picture(env, monkeypatch) -> None:
    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    monkeypatch.setattr(phone_camera.phone_frames, "capture_frames", lambda n, over_s: [])
    assert _say(env, "this is my wallet")["speech"] == "I can't see anything. Is the camera on?"
    assert env.personal.taught == []


def test_forget(env) -> None:
    env.personal.sightings["keys"] = None
    assert _say(env, "forget my keys")["speech"] == "Okay, I've forgotten your keys."
    assert _say(env, "forget my hat")["speech"] == "I don't know anything called your hat."


def test_set_place_and_where_am_i(env) -> None:
    env.walk.place = ""
    body = _say(env, "where am I")
    assert body["client_action"] == "ask_place"
    assert _say(env, "I'm in the bedroom")["speech"] == "Okay, you're in the bedroom."
    assert env.walk.told == [("bedroom", "told")]
    assert _say(env, "where am I")["speech"] == "You're in the bedroom."


def test_im_okay_cancels_a_pending_check(env, monkeypatch) -> None:
    cancelled = []
    monitor = SimpleNamespace(state=SafetyState.CONFIRMING, cancel_external=lambda: cancelled.append(1) or True)
    monkeypatch.setattr(registry, "safety_monitor", monitor)
    assert _say(env, "I'm okay")["speech"] == CANCELLED_SPEECH and cancelled == [1]
    monitor.state = SafetyState.MONITORING
    body = _say(env, "stop")
    assert (body["intent"], body["speech"]) == ("okay", "")


def test_around_and_questions_without_a_walk_never_say_start_a_session(env, monkeypatch) -> None:
    monkeypatch.setattr(registry, "auto_walk", None)
    for text in ("what's around me", "is the stove on"):
        speech = _say(env, text)["speech"]
        assert "session" not in speech.lower() and "camera" in speech.lower()


def test_around_and_questions_with_a_walk(env) -> None:
    assert _say(env, "what do you see")["speech"] == "around s1, 4 things"
    assert _say(env, "is the stove on")["speech"] == "answer to is the stove on"
    assert env.engine.calls == [("is the stove on", "s1", "kitchen")]


def test_client_actions(env) -> None:
    assert _say(env, "sonar on")["client_action"] == "sonar_on"
    assert _say(env, "sonar off")["client_action"] == "sonar_off"
    assert _say(env, "be quiet")["client_action"] == "quieter"
    assert _say(env, "talk more")["client_action"] == "louder"


def test_audio_command_is_transcribed_first(env, monkeypatch) -> None:
    monkeypatch.setattr(phone, "_transcribe", lambda data, mime: "sonar on")
    r = env.client.post("/v1/phone/command", files={"audio": ("a.webm", b"abc", "audio/webm")})
    assert r.status_code == 200
    assert r.json()["transcription"] == "sonar on" and r.json()["client_action"] == "sonar_on"
    r = env.client.post("/v1/phone/command", files={"audio": ("a.webm", b"", "audio/webm")})
    assert r.status_code == 400


def test_story_last_seen_and_usual_place(env, monkeypatch) -> None:
    env.personal.sightings["keys"] = PersonalSighting("keys", "s0", "kitchen", NOW - 600, "right", "")
    assert _say(env, "when did I last see my keys")["speech"] == (
        "I last saw your keys on your right in the kitchen, about 10 minutes ago.")
    monkeypatch.setattr(registry, "object_memory", SimpleNamespace(
        usual_place=lambda t: "near the desk in the bedroom" if t == "cup" else None,
        last_seen_text=lambda t, now: None))
    assert _say(env, "where do I usually leave my cup")["speech"] == "Usually near the desk in the bedroom."
    assert _say(env, "where do I usually keep my keys")["speech"] == (
        "I haven't seen your keys on enough walks yet to know where they usually are.")
    assert _say(env, "when did I last see my hat")["speech"] == "I don't remember seeing your hat."


def test_spoken_remember_asks_to_hold_it_up_before_teaching(env, monkeypatch) -> None:
    monkeypatch.setattr(phone, "_transcribe", lambda data, mime: "remember this as my keys")
    r = env.client.post("/v1/phone/command", files={"audio": ("a.webm", b"abc", "audio/webm")})
    body = r.json()
    assert (body["intent"], body["arg"], body["client_action"]) == ("remember", "keys", "teach")
    assert body["speech"] == "Point the camera at your keys, about an arm's length away."
    assert env.personal.taught == []


class FakeGuide:
    def __init__(self, visible=False) -> None:
        self.targets, self.active, self._visible = [], False, visible

    def start(self, target):
        self.targets.append(target)
        self.active = True

    def stop(self):
        was, self.active = self.active, False
        return was

    def visible(self, target):
        return self._visible


@pytest.fixture()
def guide(monkeypatch):
    g = FakeGuide()
    monkeypatch.setattr(registry, "guide", g)
    return g


def test_take_me_to_something_in_view(env, guide) -> None:
    guide._visible = True
    body = _say(env, "take me to my cup")
    assert (body["intent"], body["arg"]) == ("guide", "cup")
    assert body["speech"] == "Okay, let's go to your cup. Walk slowly and keep using your cane."
    assert guide.targets[0].classes == ("cup",) and guide.targets[0].name == "your cup"


def test_take_me_to_something_out_of_view_says_where_it_was(env, guide) -> None:
    env.engine.found[("cup", True)] = "I last saw your cup here yesterday."
    assert _say(env, "guide me to the cup")["speech"] == (
        "I last saw your cup here yesterday. Turn slowly, and I'll tell you when I see it.")
    assert guide.active


def test_take_me_to_a_taught_thing(env, guide) -> None:
    env.personal.sightings["keys"] = None
    _say(env, "take me to my keys")
    assert guide.targets[0].personal == "keys"


def test_take_me_to_something_unknown_offers_to_learn_it(env, guide) -> None:
    assert "remember this as my wallet" in _say(env, "take me to my wallet")["speech"]
    assert not guide.active


def test_take_me_to_it_uses_the_last_thing_asked_about(env, guide) -> None:
    _say(env, "where is my cup")
    _say(env, "take me to it")
    assert guide.targets[0].classes == ("cup",)


def test_stop_ends_the_guiding(env, guide) -> None:
    guide.active = True
    assert _say(env, "stop")["speech"] == "Okay, stopped."
    guide.active = True
    assert _say(env, "stop guiding me")["speech"] == "Okay, stopped."


def test_stop_during_a_safety_check_answers_the_check_first(env, guide, monkeypatch) -> None:
    guide.active = True
    monkeypatch.setattr(registry, "safety_monitor", SimpleNamespace(
        state=SafetyState.CONFIRMING, cancel_external=lambda: True))
    assert _say(env, "stop")["speech"] == CANCELLED_SPEECH


def test_guiding_needs_the_camera(env, guide) -> None:
    env.walk.session_id = ""
    assert "Hold the phone up" in _say(env, "take me to my cup")["speech"]
    assert not guide.active


@pytest.fixture()
def pages(monkeypatch):
    from backend.pipeline import reader

    shown = []
    monkeypatch.setattr(reader, "read_lines", lambda _frame: shown[-1])
    monkeypatch.setattr(phone_commands, "_reading", None)
    return shown


def _photo(env, final=False):
    import cv2

    ok, jpg = cv2.imencode(".jpg", np.zeros((40, 60, 3), np.uint8))
    assert ok
    return env.client.post("/v1/phone/read", files={"image": ("p.jpg", jpg.tobytes(), "image/jpeg")},
                           data={"final": "true" if final else "false"})


def _line(text, x0=0.2, x1=0.8, y=0.3, score=0.99):
    from backend.pipeline.reader import Line

    return Line(text, score, (x0, y, x1, y + 0.05))


def test_read_this_asks_the_phone_for_a_sharp_picture(env) -> None:
    res = _say(env, "read this to me")
    assert res["client_action"] == "read" and "in front of the camera" in res["speech"]


def test_a_badly_framed_page_gets_a_hint_then_is_read(env, pages) -> None:
    pages.append([_line("Fire exit", x0=0.0)])
    assert _photo(env).json() == {"done": False, "speech": "The left side is cut off. Move the phone left."}
    pages.append([_line("Fire exit")])
    assert _photo(env).json() == {"done": True, "speech": "It says: Fire exit."}


def test_the_last_try_reads_what_it_can_and_admits_it(env, pages) -> None:
    pages.append([_line("Fire exit", x0=0.0)])
    res = _photo(env, final=True).json()
    assert res["done"] and res["speech"] == "I could only see part of it. It says: Fire exit."
    pages.append([])
    assert _photo(env, final=True).json() == {
        "done": True, "speech": "I couldn't find any writing. Try more light, then ask me again."}


def test_read_everything_and_spell_use_the_last_page(env, pages) -> None:
    assert "haven't read anything" in _say(env, "read everything")["speech"]
    assert "haven't read anything" in _say(env, "spell that")["speech"]
    pages.append([_line("Exit 4B")])
    _photo(env)
    assert _say(env, "read everything")["speech"] == "Exit 4B."
    assert _say(env, "spell that")["speech"] == "E, X, I, T, space, 4, B."


def test_something_that_is_not_a_picture_is_refused(env, pages) -> None:
    res = env.client.post("/v1/phone/read", files={"image": ("p.jpg", b"not a jpeg", "image/jpeg")})
    assert res.status_code == 400


@pytest.fixture()
def forgetting(monkeypatch):
    from backend.pipeline import retention

    calls = []
    monkeypatch.setattr(retention, "forget_since", lambda since: calls.append(since) or 2)
    monkeypatch.setattr(phone_commands, "_to_forget", None)
    monkeypatch.setattr(registry, "spatial_graph", object())
    return calls


def test_forget_everything_needs_a_spoken_yes(env, forgetting) -> None:
    res = _say(env, "forget everything")
    assert "say: yes, forget everything" in res["speech"] and "emergency contacts stay" in res["speech"]
    assert forgetting == []
    assert _say(env, "yes, forget everything")["speech"].startswith("Done.")
    assert forgetting == [None]
    _say(env, "yes, forget everything")
    assert forgetting == [None]


def test_a_yes_to_something_else_or_too_late_deletes_nothing(env, forgetting, monkeypatch) -> None:
    _say(env, "forget today")
    _say(env, "yes, forget everything")
    assert forgetting == []
    _say(env, "forget everything")
    _say(env, "where am I")
    _say(env, "yes, forget everything")
    assert forgetting == []
    monkeypatch.setattr(phone_commands, "clock", lambda: NOW)
    _say(env, "forget everything")
    monkeypatch.setattr(phone_commands, "clock", lambda: NOW + 61)
    _say(env, "yes, forget everything")
    assert forgetting == []


def test_a_failed_forget_is_admitted(env, forgetting, monkeypatch) -> None:
    from backend.pipeline import retention

    def broken(_since):
        raise retention.NotAllForgotten(["s1"])

    monkeypatch.setattr(retention, "forget_since", broken)
    _say(env, "forget today")
    assert "couldn't delete all of it" in _say(env, "yes, forget today")["speech"]


def test_diary_and_things(env, monkeypatch) -> None:
    graph = SimpleNamespace(list_sessions=lambda: [], default_session_id=lambda: "", get_location_name=lambda _s: "")
    monkeypatch.setattr(registry, "spatial_graph", graph)
    assert "nothing from today" in _say(env, "what did I do today")["speech"]
    env.personal.sightings["keys"] = PersonalSighting("keys", "s", "kitchen", NOW - 3600, "left", "near")
    assert _say(env, "where are my things")["speech"] == "I last saw your keys in the kitchen, about an hour ago."


@pytest.mark.parametrize("text,action", [
    ("say that again", "repeat"), ("slower", "slower"), ("faster", "faster"), ("teach me", "tutorial")])
def test_voice_controls_are_done_by_the_phone(env, text, action) -> None:
    res = _say(env, text)
    assert (res["speech"], res["client_action"]) == ("", action)


def test_find_me_a_seat(env, guide) -> None:
    from backend.pipeline.guide import SEAT

    body = _say(env, "find me a seat")
    assert guide.targets == [SEAT]
    assert body["speech"] == "I can't see an empty seat yet. Turn slowly, and I'll tell you when I see one."
    guide._visible = True
    assert _say(env, "find me a seat")["speech"] == (
        "I see a seat that looks empty. Let's go. Walk slowly and keep using your cane.")


def _brief(env, text):
    return env.client.post("/v1/phone/command_text", json={"text": text, "brief": True}).json()


def test_short_answers_keep_the_first_sentence_and_more_gives_the_rest(env, monkeypatch) -> None:
    long = "Today you were in the kitchen. I last saw your keys in the hall. Your bag is in the car."
    monkeypatch.setattr(phone_commands, "_day", lambda *_a: long)
    assert _brief(env, "what did I do today")["speech"] == "Today you were in the kitchen."
    assert _brief(env, "tell me more")["speech"] == long
    assert _say(env, "what did I do today")["speech"] == long


def test_short_around_names_the_two_closest(env) -> None:
    assert _brief(env, "what is around me")["speech"] == "around s1, 2 things"
    assert _say(env, "tell me more")["speech"] == "around s1, 4 things"


def test_more_after_a_full_answer_has_nothing_to_add(env) -> None:
    _say(env, "what is around me")
    assert _say(env, "tell me more")["speech"] == "That was all of it."


def test_a_confirmation_or_a_warning_is_never_shortened(env) -> None:
    assert "yes, forget everything" in _brief(env, "forget everything")["speech"]
    assert _brief(env, "help")["speech"] == phone_commands.HELP_SPEECH


def test_practice_help_is_its_own_action(env) -> None:
    res = _say(env, "practice help")
    assert res["client_action"] == "practice_help" and "nobody" in res["speech"].lower()


def test_answer_length_is_kept_by_the_phone(env) -> None:
    assert _say(env, "shorter answers")["client_action"] == "shorter"
    assert _say(env, "longer answers")["client_action"] == "longer"


def test_the_time_and_the_day(monkeypatch) -> None:
    noon = time.mktime((2026, 12, 22, 14, 5, 0, 0, 0, -1))
    monkeypatch.setattr(phone_commands, "clock", lambda: noon)
    assert phone_commands.run_command("What time is it?")["speech"] == "It's 2:05 PM."
    assert phone_commands.run_command("What day is it?")["speech"] == "It's Tuesday, December 22."
