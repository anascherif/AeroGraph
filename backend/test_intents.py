"""What a spoken command means: the phone's voice commands."""
from __future__ import annotations

import pytest

from backend.pipeline.intents import Intent, classify

CASES = [
    ("What's around me?", "around", ""),
    ("what do you see", "around", ""),
    ("What is in front of me", "around", ""),
    ("Describe the room", "around", ""),
    ("What changed?", "changed", ""),
    ("what's different", "changed", ""),
    ("Anything new?", "changed", ""),
    ("What has changed since yesterday", "changed", ""),
    ("Where are my keys?", "where", "keys"),
    ("where is the door", "where", "door"),
    ("Where's my phone", "where", "phone"),
    ("Have you seen my wallet?", "where", "wallet"),
    ("Find my glasses", "where", "glasses"),
    ("help me find my keys", "where", "keys"),
    ("take me to my cup", "guide", "cup"),
    ("Can you guide me to the chair please", "guide", "chair"),
    ("lead me to my keys", "guide", "keys"),
    ("how do I get to the couch", "guide", "couch"),
    ("take me there", "guide", "it"),
    ("stop guiding me", "guide_stop", ""),
    ("Can you help me find the remote please", "where", "remote"),
    ("Where did I leave my bag", "where", "bag"),
    ("When did I last see my keys?", "story", "keys"),
    ("where do I usually leave my keys", "story", "keys"),
    ("Where do I usually keep the remote", "story", "remote"),
    ("where do i usually put my mug", "story", "mug"),
    ("Remember this as my keys", "remember", "keys"),
    ("remember this as my blue mug", "remember", "blue mug"),
    ("This is my wallet", "remember", "wallet"),
    ("Forget my keys", "forget", "keys"),
    ("forget the wallet", "forget", "wallet"),
    ("Where am I?", "where_am_i", ""),
    ("I'm in the kitchen", "set_place", "kitchen"),
    ("I am in my bedroom", "set_place", "bedroom"),
    ("this is the kitchen", "set_place", "kitchen"),
    ("Sonar on", "sonar_on", ""),
    ("start sonar", "sonar_on", ""),
    ("Sonar off", "sonar_off", ""),
    ("turn off the sonar", "sonar_off", ""),
    ("Be quiet", "quieter", ""),
    ("quieter please", "quieter", ""),
    ("less talking", "quieter", ""),
    ("Talk more", "louder", ""),
    ("Help!", "help", ""),
    ("help me", "help", ""),
    ("Call for help", "help", ""),
    ("I need help", "help", ""),
    ("get help", "help", ""),
    ("Emergency!", "help", ""),
    ("I'm okay", "okay", ""),
    ("I am fine", "okay", ""),
    ("stop", "okay", ""),
    ("Cancel", "okay", ""),
    ("can you help", "question", "can you help"),
    ("Is the stove on?", "question", "Is the stove on?"),
    ("", "question", ""),
]


@pytest.mark.parametrize(("text", "kind", "arg"), CASES)
def test_classify(text: str, kind: str, arg: str) -> None:
    assert classify(text) == Intent(kind, arg)


def test_there_are_at_least_forty_cases() -> None:
    assert len(CASES) >= 40


@pytest.mark.parametrize("text,kind", [
    ("Read this to me", "read"), ("read this", "read"), ("Can you read it for me?", "read"),
    ("What does this say?", "read"), ("read the letter", "read"), ("read my mail please", "read"),
    ("read the medicine box", "read"), ("what's written here", "read"),
    ("Read everything", "read_all"), ("read all of it", "read_all"), ("read it again", "read_all"),
    ("spell that", "spell"), ("spell the name", "spell"),
    ("where is my reading lamp", "where"), ("already", "question"),
])
def test_reading_commands(text, kind) -> None:
    assert classify(text).kind == kind


@pytest.mark.parametrize("text,kind,arg", [
    ("What did I do today?", "day", "0"), ("where have I been today", "day", "0"),
    ("what did I do yesterday", "day", "1"), ("where was I yesterday", "day", "1"),
    ("Where are my things?", "things", ""), ("did I leave anything behind", "left_behind", ""),
    ("forget today", "forget_all", "today"), ("Forget everything.", "forget_all", "everything"),
    ("forget everything you know", "forget_all", "everything"),
    ("Yes, forget everything", "forget_yes", "everything"), ("yes forget today", "forget_yes", "today"),
    ("forget my keys", "forget", "keys"), ("where are my keys", "where", "keys"),
])
def test_diary_and_forgetting_commands(text, kind, arg) -> None:
    assert classify(text) == Intent(kind, arg)


@pytest.mark.parametrize("text,kind", [
    ("Repeat", "repeat"), ("say that again please", "repeat"), ("what did you say?", "repeat"),
    ("slower", "slower"), ("Speak more slowly", "slower"), ("slow down", "slower"),
    ("faster", "faster"), ("can you speak faster", "faster"), ("speed up", "faster"),
    ("Teach me", "tutorial"), ("how do I use this?", "tutorial"), ("what can I say", "tutorial"),
    ("what can you do", "tutorial"), ("what can you see", "around"), ("be quiet", "quieter"),
])
def test_voice_controls(text, kind) -> None:
    assert classify(text).kind == kind


@pytest.mark.parametrize("text,kind,arg", [
    ("Find me a seat", "seat", ""), ("find an empty chair", "seat", ""), ("where can I sit?", "seat", ""),
    ("is there a free seat", "seat", ""), ("take me to an empty seat", "seat", ""), ("I need to sit down", "seat", ""),
    ("take me to the chair", "guide", "chair"), ("find the chair", "where", "chair"), ("find me my keys", "where", "keys"),
])
def test_finding_a_seat(text, kind, arg) -> None:
    assert classify(text) == Intent(kind, arg)


@pytest.mark.parametrize("text,kind", [
    ("Did I leave anything behind?", "left_behind"), ("have I forgotten something", "left_behind"),
    ("where are my things", "things"),
    ("practice help", "practice_help"), ("practise calling for help", "practice_help"),
    ("help", "help"), ("help me", "help"),
    ("shorter answers", "shorter"), ("shorter", "shorter"), ("longer answers", "longer"), ("full answers", "longer"),
    ("tell me more", "more"), ("say more", "more"), ("more detail", "more"), ("talk more", "louder"),
])
def test_lengths_practice_and_left_behind(text, kind) -> None:
    assert classify(text).kind == kind


@pytest.mark.parametrize("text", [
    "I've fallen", "I have fallen down", "I fell", "I've fallen and I can't get up", "Help, I've fallen", "I can't get up",
    "I'm hurt", "I'm in pain", "I'm in danger", "I'm in trouble", "Call an ambulance", "I had a fall", "Somebody help me",
])
def test_trouble_in_other_words_calls_for_help(text) -> None:
    assert classify(text) == Intent("help")


@pytest.mark.parametrize("text", ["Did I fall?", "What if I fall", "I fell asleep", "My keys have fallen", "I'm in the kitchen",
                                  "Where is the ambulance", "I haven't fallen"])
def test_talk_about_falling_is_not_a_call_for_help(text) -> None:
    assert classify(text).kind != "help"


@pytest.mark.parametrize("text,kind,arg", [
    ("What time is it?", "time", ""), ("what's the time", "time", ""), ("tell me the time please", "time", ""),
    ("What day is it today?", "date", ""), ("what's the date", "date", ""),
    ("never mind", "okay", ""), ("you can talk again", "louder", ""), ("give me more detail", "more", ""),
    ("speak shorter", "shorter", ""), ("am I forgetting anything", "left_behind", ""),
    ("delete everything", "forget_all", "everything"), ("these are my keys", "remember", "keys"),
    ("I want to go to the door", "guide", "door"), ("I need to get to my bed", "guide", "bed"),
])
def test_other_ways_of_saying_it(text, kind, arg) -> None:
    assert classify(text) == Intent(kind, arg)
