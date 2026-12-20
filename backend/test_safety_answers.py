"""Table-driven tests for understanding answers to "Are you okay?".

A wrong "ok" cancels a real alert, so every phrase that hedges, negates or
is not an answer at all must come out as anything but OK.
"""

from __future__ import annotations

import pytest

from backend.pipeline.safety_answers import (
    Response,
    classify_response,
    is_all_clear_request,
    normalise,
)

OK, DISTRESS, UNCLEAR = Response.OK, Response.DISTRESS, Response.UNCLEAR

CASES: list[tuple[str, Response]] = [
    # --- Negated or hedged "okay" that used to cancel a real alert --------
    ("I don't think I'm okay", DISTRESS),
    ("I'm not sure I'm okay", DISTRESS),
    ("I'm far from okay", DISTRESS),
    ("I wouldn't say I'm fine", DISTRESS),
    ("I'm not doing so good", DISTRESS),
    ("I don't feel very good", DISTRESS),
    ("I don't feel too good", DISTRESS),
    ("I'm hardly okay", DISTRESS),
    ("barely okay", DISTRESS),
    ("yeah no", DISTRESS),
    ("am I okay? no", DISTRESS),
    ("I'm okay... not", DISTRESS),
    ("I'm less than fine", DISTRESS),
    # --- Not answers at all, which also used to cancel --------------------
    ("good morning", UNCLEAR),
    ("OK Google", UNCLEAR),
    ("okay what", UNCLEAR),
    ("yeah right", UNCLEAR),
    # --- Reassurances that mention calling or help ------------------------
    ("I'm okay, no need to call", OK),
    ("don't call anyone I'm fine", OK),
    ("I don't need help", OK),
    ("I'm fine, don't call my son", OK),
    ("don't worry, I'm alright", OK),
    ("no worries, I'm good", OK),
    ("I'm fine, I'm not hurt", OK),
    ("nothing's wrong", OK),
    # ...but a negated distress word alone is not an answer
    ("don't call anyone", UNCLEAR),
    ("I'm not hurt", UNCLEAR),
    ("no, don't call", UNCLEAR),
    # ...and a reassurance does not hide distress next to it
    ("I don't need help, I need an ambulance", DISTRESS),
    ("don't call anyone, I'm not okay", DISTRESS),
    # --- Clear affirmatives -----------------------------------------------
    ("I'm okay", OK),
    ("i am ok", OK),
    ("Yes", OK),
    ("yep", OK),
    ("okay", OK),
    ("I'm fine thanks", OK),
    ("I\u2019m OK!", OK),
    ("No, I'm fine", OK),
    ("no no I'm okay", OK),
    ("yes I'm fine", OK),
    ("I'm good", OK),
    ("I'm all right", OK),
    ("everything is fine", OK),
    ("it's okay", OK),
    ("I'm perfectly fine thank you", OK),
    ("all good", OK),
    ("false alarm", OK),
    ("cancel", OK),
    ("stop", OK),
    # --- Distress ---------------------------------------------------------
    ("I'm not okay", DISTRESS),
    ("help", DISTRESS),
    ("help, I'm not fine", DISTRESS),
    ("stop, call someone", DISTRESS),
    ("no", DISTRESS),
    ("nope", DISTRESS),
    ("I fell", DISTRESS),
    ("I can't get up", DISTRESS),
    ("it hurts", DISTRESS),
    ("call my son", DISTRESS),
    ("okay call an ambulance", DISTRESS),
    ("I'm okay but my leg hurts", DISTRESS),
    ("I'm not feeling okay", DISTRESS),
    ("not really fine", DISTRESS),
    ("I'm not well", DISTRESS),
    ("not good", DISTRESS),
    ("don't cancel", DISTRESS),
    ("please call someone", DISTRESS),
    ("I'm dizzy", DISTRESS),
    # --- Hedges and questions: keep waiting --------------------------------
    ("I'm sort of okay", UNCLEAR),
    ("kind of fine", UNCLEAR),
    ("I think I'm okay", UNCLEAR),
    ("maybe", UNCLEAR),
    ("I'm okay?", UNCLEAR),
    ("I'm okay but shaken", UNCLEAR),
    ("I don't know", UNCLEAR),
    ("what", UNCLEAR),
    ("I was okay", UNCLEAR),
    ("good good", UNCLEAR),
    ("", UNCLEAR),
    ("Oklahoma is nice", UNCLEAR),
    ("yesterday was fun", UNCLEAR),
    ("stopping now", UNCLEAR),
    # --- Our own prompts picked up by the microphone -----------------------
    ("Are you okay? Say I'm okay, or press the I'm okay button.", UNCLEAR),
    ("Sorry, I didn't catch that. Say I'm okay, or say help.", UNCLEAR),
    ("Okay, I've cancelled the alert. I'm glad you're alright.", UNCLEAR),
    ("If I don't hear from you, I will alert your emergency contacts.", UNCLEAR),
    ("I'm alerting your emergency contacts now.", UNCLEAR),
    # --- French -----------------------------------------------------------
    ("ça va", OK),
    ("oui ça va", OK),
    ("non, ça va", OK),
    ("je vais bien", OK),
    ("tout va bien", OK),
    ("pas de problème", OK),
    ("ça va pas", DISTRESS),
    ("je ne vais pas bien", DISTRESS),
    ("aidez-moi", DISTRESS),
    ("au secours", DISTRESS),
    ("je suis tombé", DISTRESS),
    ("ça va?", UNCLEAR),
    ("pas mal", UNCLEAR),
    # --- Tunisian Arabic in Latin letters ---------------------------------
    ("labas", OK),
    ("nchalah labas", OK),
    ("ena labes", OK),
    ("hamdoulah labas", OK),
    ("ma fama chay", OK),
    ("manich labas", DISTRESS),
    ("mouch labas", DISTRESS),
    ("aawenni", DISTRESS),
    ("3awenni", DISTRESS),
    ("n9ader ch", DISTRESS),
    ("la", DISTRESS),
]


@pytest.mark.parametrize(("text", "expected"), CASES, ids=[c[0] or "<empty>" for c in CASES])
def test_classify_response(text: str, expected: Response) -> None:
    assert classify_response(text) is expected


def test_table_is_large_and_has_no_duplicates() -> None:
    texts = [t for t, _ in CASES]
    assert len(texts) == len(set(texts))
    assert len(texts) >= 60


def test_normalise_strips_accents_and_keeps_question_marks() -> None:
    assert normalise("Ça  va ?") == "ca va ?"
    assert normalise("I\u2019m TOMBÉ!") == "i'm tombe"
    assert normalise("aidez-moi") == "aidez moi"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("tell my contacts I'm okay", True),
        ("please tell them I'm fine", True),
        ("send the all clear", True),
        ("let my family know I'm safe", True),
        ("don't tell my contacts I'm okay", False),
        ("tell them I'm not okay", False),
        ("I'm okay", False),
        # The spoken offer itself must never trigger it.
        ("To let them know, say: tell my contacts I'm okay. Or press the button", False),
    ],
)
def test_all_clear_request(text: str, expected: bool) -> None:
    assert is_all_clear_request(text) is expected
