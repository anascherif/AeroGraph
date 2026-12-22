"""What went wrong the first time a person used the phone (2026-12-22)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend.pipeline import phone_commands, registry, speech_log
from backend.pipeline.auto_walk import UNKNOWN_PLACE
from backend.pipeline.guide import GuideWorker, Target
from backend.pipeline.hazard_announcer import HazardAnnouncer
from backend.pipeline.phone_link import PhoneLink
from backend.test_auto_walk import FakeMemory, _types, _walk
from backend.test_personal_objects import RED, _frame, _personal
from backend.test_phone_command import _say, env, guide  # noqa: F401


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    from backend.pipeline import understand

    def offline(*_a, **_k):
        raise RuntimeError("offline")
    monkeypatch.setattr(understand, "_ask_model", offline)


def _hear(env, monkeypatch, text):  # noqa: F811
    from backend.api import phone
    monkeypatch.setattr(phone, "_transcribe", lambda data, mime: text)
    r = env.client.post("/v1/phone/command", files={"audio": ("a.webm", b"abc", "audio/webm")})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_mouse_with_small_talk_is_a_mouse(env, monkeypatch) -> None:  # noqa: F811
    body = _hear(env, monkeypatch, "This is my mouse. Can you, can you see it? It is, uh, it is on the desk, I think.")
    assert (body["intent"], body["arg"], body["client_action"]) == ("remember", "mouse", "teach")


def test_a_room_and_where_next_in_one_breath(env, monkeypatch) -> None:  # noqa: F811
    env.walk.heading = []
    env.walk.leave_for = env.walk.heading.append
    body = _hear(env, monkeypatch, "This is my bedroom and I'm going to the kitchen")
    assert env.walk.told == [("bedroom", "told")] and env.walk.heading == ["kitchen"]
    assert body["speech"] == "Okay, you're in the bedroom. When you get there, say: I'm in the kitchen."


def test_my_kitchen_is_a_place(env) -> None:  # noqa: F811
    _say(env, "This is my kitchen. This is my kitchen, can you see it?")
    assert env.walk.told == [("kitchen", "told")] and env.personal.taught == []


def test_two_things_at_once_are_learned_one_at_a_time(env, monkeypatch) -> None:  # noqa: F811
    body = _hear(env, monkeypatch, "this is my cup and this is my phone")
    assert (body["arg"], body["client_action"]) == ("cup", "teach")
    assert "phone" in body["speech"]


def test_words_without_sense_are_said_back(env, monkeypatch) -> None:  # noqa: F811
    from backend.pipeline import understand
    monkeypatch.setattr(understand, "_ask_model", lambda _t: '{"steps":[{"do":"unclear"}]}')
    speech = _say(env, "blue of the and very")["speech"]
    assert "blue of the and very" in speech and env.engine.calls == []
    assert "blue of the and very" in _say(env, "what did you hear")["speech"]


def test_rooms_are_not_something_to_hold_up(env, guide) -> None:  # noqa: F811
    for text in ("take me to the kitchen", "where is the bathroom"):
        speech = _say(env, text)["speech"]
        assert "hold" not in speech and "room" in speech
    assert not guide.active


def test_remember_this_without_a_name_asks_for_one(env, monkeypatch) -> None:  # noqa: F811
    body = _hear(env, monkeypatch, "remember this")
    assert body["client_action"] is None and "this is my" in body["speech"]


def _seen(cls, box):
    return SimpleNamespace(detect=lambda _f, confidence=None: [{"class": cls, "bbox": box, "confidence": 0.4}])


def test_a_known_thing_is_learned_from_its_box_not_the_middle(env, monkeypatch) -> None:  # noqa: F811
    got = {}
    env.personal.teach = lambda name, frames, boxes=None: got.update(name=name, boxes=boxes) or len(frames)
    monkeypatch.setattr(phone_commands, "_capture_frames", lambda: [np.zeros((90, 90, 3), np.uint8)] * 2)
    monkeypatch.setattr(registry, "detector", _seen("mouse", [0, 30, 30, 60]))
    monkeypatch.setattr(registry, "second_look", None)
    assert _say(env, "remember this as my mouse")["speech"] == "Got it. I'll remember your mouse."
    assert got == {"name": "mouse", "boxes": [[0, 30, 30, 60]] * 2}


def test_a_known_thing_out_of_the_picture_is_not_learned_blindly(env, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(phone_commands, "_capture_frames", lambda: [np.zeros((90, 90, 3), np.uint8)])
    monkeypatch.setattr(registry, "detector", _seen("chair", [0, 0, 9, 9]))
    monkeypatch.setattr(registry, "second_look", None)
    assert "can't see" in _say(env, "remember this as my mouse")["speech"] and env.personal.taught == []
    # Its mouse may just look unusual: asked again, it learns what is in the middle.
    assert "Got it" in _say(env, "remember this as my mouse")["speech"] and len(env.personal.taught) == 1


def test_teaching_from_a_box_finds_the_thing_not_the_desk(tmp_path: Path) -> None:
    p = _personal(tmp_path)
    assert p.teach("mouse", [_frame(square_at=(0, 30))], boxes=[[0, 30, 30, 60]]) == 1
    desk, moved = _frame(), _frame(square_at=(60, 60))
    for ts in (1.0, 2.0):
        assert p.scan(desk, [], "s", "", ts) == []
    p.scan(moved, [], "s", "", 3.0)
    assert p.scan(moved, [], "s", "", 4.0) == ["mouse"] and RED


def test_a_taught_mouse_is_also_found_as_a_mouse(env, guide) -> None:  # noqa: F811
    env.personal.sightings["mouse"] = None
    _say(env, "take me to my mouse")
    assert (guide.targets[0].personal, guide.targets[0].classes) == ("mouse", ("mouse",))


def test_the_guide_uses_the_kind_when_the_look_does_not_match() -> None:
    snap = {"timestamp": 10.0, "frame_shape": (100, 100),
            "detections": [{"class": "mouse", "bbox": [1, 2, 3, 4], "confidence": 0.9}]}
    cam = SimpleNamespace(get_live_snapshot=lambda: snap, latest_frame=lambda: None)
    worker = GuideWorker(cam, PhoneLink(), depth=lambda: None, clock=lambda: 10.0, threaded=False)
    assert worker.visible(Target("your mouse", classes=("mouse",), personal="mouse"))
    assert not worker.visible(Target("your keys", personal="keys"))


def test_things_are_remembered_before_the_room_is_known(tmp_path: Path) -> None:
    memory = FakeMemory()
    walk, *_ = _walk(tmp_path, memory)
    walk.on_frame(0.0)
    walk.tick(1.0)
    assert memory.walks == {walk.session_id: UNKNOWN_PLACE}


def test_another_room_is_another_walk(tmp_path: Path) -> None:
    walk, sg, _, link, _ = _walk(tmp_path, FakeMemory())
    walk.on_frame(0.0)
    walk.set_place("bedroom")
    first = walk.session_id
    link.drain()
    walk.set_place("kitchen")
    assert walk.session_id != first
    assert [sg.get_location_name(s) for s in (first, walk.session_id)] == ["bedroom", "kitchen"]
    assert _types(link.drain()) == [("walk", "ended"), ("walk", "started"), ("place", "kitchen")]


def test_a_wrongly_recognised_room_is_corrected_not_split(tmp_path: Path) -> None:
    walk, sg, *_ = _walk(tmp_path, FakeMemory())
    walk.on_frame(0.0)
    walk.set_place("bedroom", how="recognised")
    first = walk.session_id
    walk.set_place("kitchen")
    assert walk.session_id == first and sg.get_location_name(first) == "kitchen"


def test_on_the_way_the_old_room_is_left_and_here_is_the_new_one(tmp_path: Path) -> None:
    walk, sg, *_ = _walk(tmp_path, FakeMemory())
    walk.on_frame(0.0)
    walk.set_place("bedroom")
    first = walk.session_id
    walk.leave_for("kitchen")
    assert walk.place == "" and walk.session_id != first
    assert walk.arrive() == "kitchen" and walk.place == "kitchen"
    assert sg.get_location_name(first) == "bedroom" and walk.arrive() == ""


def _chair(size: int):
    return [{"class": "chair", "bbox": [0, 0, size, size], "confidence": 0.9}]


def test_the_same_chair_is_not_announced_again_and_again() -> None:
    a = HazardAnnouncer(cooldown_s=30.0)
    said = []
    for t in range(0, 28):
        said += a.update(_chair(400) if t % 7 < 2 else [], 640, 1138, float(t))
    assert len(said) == 1


def test_a_chair_that_came_closer_is_announced_even_so() -> None:
    a = HazardAnnouncer(cooldown_s=30.0)
    far = a.update([{"class": "chair", "bbox": [250, 400, 390, 620], "confidence": 0.9}], 640, 1138, 0.0)
    a.update([], 640, 1138, 4.0)
    near = a.update([{"class": "chair", "bbox": [0, 100, 640, 1138], "confidence": 0.9}], 640, 1138, 8.0)
    assert len(near) == 1 and (not far or far[0]["distance"] != near[0]["distance"])


def test_a_phone_held_still_is_not_a_fall(monkeypatch) -> None:
    from backend.pipeline.safety_monitor import SafetyMonitor, SafetyState

    def run(camera_falls: bool):
        m = SafetyMonitor(store=None, notifier_bus=None, tts_speak=lambda _t: None, stt_transcribe=lambda *_a: "",
                          get_keyframes=list, active_location=str, active_session_id=str, camera_falls=camera_falls)
        begun = []
        monkeypatch.setattr(m, "_begin_confirmation", lambda why, **k: begun.append(why) or True)
        monkeypatch.setattr(m, "_flagged_signals", lambda _ts: 2)
        rng = np.random.default_rng(0)
        for i in range(400):
            m.observe(rng.integers(0, 255, (48, 64, 3), dtype=np.uint8), [], 100.0 + i * 0.2)
        assert m.state is SafetyState.MONITORING
        return list(begun), m.report_fall("phone")
    assert run(True)[0]
    assert run(False) == ([], True)


def test_speech_is_only_kept_when_asked_for(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(speech_log, "DIR", tmp_path / "speech")
    monkeypatch.setattr(speech_log, "ENABLED", False)
    speech_log.keep("hello", [], "hi", b"abc", "audio/webm")
    assert not (tmp_path / "speech").exists()
    monkeypatch.setattr(speech_log, "ENABLED", True)
    speech_log.keep("hello", ["where cup"], "hi", b"abc", "audio/webm")
    assert len(list((tmp_path / "speech").iterdir())) == 2
    speech_log.wipe()
    assert not (tmp_path / "speech").exists()


def _two_engines(monkeypatch, first, second):
    from backend.api import phone
    from backend.pipeline import stt_engine
    asked = []
    monkeypatch.setattr(phone, "_transcribe", lambda data, mime: first)
    monkeypatch.setattr(stt_engine, "second_opinion", lambda data, mime: asked.append(1) or second)
    return asked


def _hear_audio(env):  # noqa: F811
    return env.client.post("/v1/phone/command", files={"audio": ("a.webm", b"abc", "audio/webm")}).json()


def test_a_misheard_command_gets_a_second_opinion(env, guide, monkeypatch) -> None:  # noqa: F811
    asked = _two_engines(monkeypatch, "Tech me to make up.", "Take me to my cup.")
    body = _hear_audio(env)
    assert (body["intent"], body["arg"], body["transcription"], len(asked)) == ("guide", "cup", "Take me to my cup.", 1)


def test_a_clear_command_and_a_useless_second_opinion_keep_the_first(env, monkeypatch) -> None:  # noqa: F811
    asked = _two_engines(monkeypatch, "what time is it", "x")
    assert _hear_audio(env)["intent"] == "time" and asked == []
    for useless in ("", "bananas in the wind"):
        asked = _two_engines(monkeypatch, "is the stove on", useless)
        assert _hear_audio(env)["transcription"] == "is the stove on" and len(asked) == 1


def test_a_second_opinion_never_calls_for_help_or_deletes(env, monkeypatch) -> None:  # noqa: F811
    for risky in ("Help", "yes forget everything", "forget my keys"):
        _two_engines(monkeypatch, "elf in the wind", risky)
        assert _hear_audio(env)["transcription"] == "elf in the wind"


def test_a_bottle_on_the_desk_is_not_an_obstacle_but_a_chair_is(monkeypatch) -> None:
    from backend import main
    from backend.pipeline import phone_camera, phone_link

    monkeypatch.setattr(phone_camera, "phone_source_configured", lambda: True)
    link = PhoneLink()
    monkeypatch.setattr(phone_link, "phone_link", link)
    observers, restarted = [], []
    cam = SimpleNamespace(latest_frame=lambda: None,
                          register_observer=lambda fn: observers.append(fn) or (lambda: None),
                          add_start_listener=lambda fn: restarted.append(fn) or (lambda: None))
    main._attach_hazard_announcer(cam)
    near = [200, 300, 440, 1100]
    for cls in ("bottle", "bowl", "vase", "teddy bear", "knife"):
        assert observers[0]([{"class": cls, "bbox": near, "confidence": 0.9}], (1138, 640), 1.0) == []
    chair = [{"class": "chair", "bbox": near, "confidence": 0.9}]
    assert len(observers[0](chair, (1138, 640), 5.0)) == 1
    # Another room is another recording: the same chair is not news.
    for fn in restarted:
        fn()
    assert observers[0](chair, (1138, 640), 9.0) == []
