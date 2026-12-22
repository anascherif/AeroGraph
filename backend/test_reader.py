"""Reading print aloud: what is said, and above all what is admitted."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from backend.pipeline import reader
from backend.pipeline.reader import Line

TODAY = dt.date(2026, 12, 22)


def _lines(*items, height=0.05, x0=0.2, x1=0.8):
    out = []
    for i, item in enumerate(items):
        text, score = item if isinstance(item, tuple) else (item, 0.99)
        y = 0.1 + i * 0.08
        out.append(Line(text, score, (x0, y, x1, y + height)))
    return out


def test_medicine_says_name_dose_and_expiry_as_printed() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "Paracétamol", "500 mg", "16 comprimés", "LOT 4B221 EXP 08/2027"), TODAY)
    assert r.kind == "medicine"
    assert r.speech == ("It looks like medicine. DOLIPRANE, Paracétamol. Strength: 500 mg. "
                        "Expires 08/2027. I can misread, so check before you take it.")
    assert r.spell == "DOLIPRANE"


def test_medicine_without_a_readable_expiry_says_so() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "16 tablets"), TODAY)
    assert "I couldn't find an expiry date." in r.speech


def test_an_unsure_dose_is_never_stated_as_fact() -> None:
    r = reader.summarise(_lines("DOLIPRANE", ("500 mg", 0.7), "16 tablets", "EXP 08/2027"), TODAY)
    assert "Strength: 500 mg." not in r.speech
    assert "I can't read the strength clearly." in r.speech


def test_an_unsure_expiry_is_never_stated_as_fact() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "16 tablets", ("EXP 08/2027", 0.6)), TODAY)
    assert "08/2027" not in r.speech
    assert "I can't read the expiry date clearly." in r.speech


@pytest.mark.parametrize("printed,past", [
    ("EXP 11/2026", True), ("EXP 12/2026", False), ("EXP: 11/26", True), ("EXP 01 2027", False),
    ("Use by 2026-11", True), ("PER 11/2026", True), ("EXP 05/11/2026", True), ("EXP 05/01/2027", False),
])
def test_an_expired_box_is_called_out(printed, past) -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "16 tablets", printed), TODAY)
    assert ("That date has passed." in r.speech) is past


def test_all_the_strengths_on_the_box_are_said() -> None:
    r = reader.summarise(_lines("AUGMENTIN", "500 mg / 62.5 mg", "12 tablets", "EXP 08/2027"), TODAY)
    assert "Strength: 500 mg, 62.5 mg." in r.speech


def test_the_manufacturing_date_is_not_the_expiry() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "tablets", "MFG 08/2024 EXP 08/2027"), TODAY)
    assert "Expires 08/2027." in r.speech and "08/2024" not in r.speech


def test_expiry_on_the_line_below_its_heading() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "tablets", "EXP", "08/2027"), TODAY)
    assert "Expires 08/2027." in r.speech


def test_letter_says_who_it_is_from_then_what_it_asks() -> None:
    r = reader.summarise(_lines(
        "City Water Company", "12 Harbour Street", "Dear customer,",
        "Your bill for November is 48.50 dinars.", "Please pay before 15 January 2027.",
        "If you have already paid, ignore this letter.", "Customer service"), TODAY)
    assert r.kind == "letter"
    assert r.speech.startswith("It looks like a letter, from City Water Company. ")
    assert "Your bill for November is 48.50 dinars." in r.speech
    assert "Please pay before 15 January 2027." in r.speech
    assert "12 Harbour Street" not in r.speech
    assert r.speech.endswith("Say read everything to hear all of it.")
    assert "12 Harbour Street" in r.full


def test_a_short_label_is_read_whole() -> None:
    r = reader.summarise(_lines("Push", "Fire exit"), TODAY)
    assert (r.kind, r.speech) == ("text", "It says: Push. Fire exit.")


def test_a_long_page_starts_with_its_beginning_and_offers_the_rest() -> None:
    r = reader.summarise(_lines(*[f"line {i} has quite a few words in it" for i in range(12)]), TODAY)
    assert r.speech.startswith("It says: line 0 has")
    assert "line 11" not in r.speech and "Say read everything" in r.speech
    assert "line 11" in r.full


def test_unclear_lines_are_marked_in_the_full_text() -> None:
    r = reader.summarise(_lines("Push", ("Flre exlt", 0.55)), TODAY)
    assert "unclear: Flre exlt" in r.full
    assert "Some of it is unclear." in r.speech


def test_an_ordinary_weight_is_not_medicine() -> None:
    assert reader.summarise(_lines("Pasta", "500 g", "Best before 08/2027"), TODAY).kind == "text"


def test_lines_are_read_top_to_bottom_and_left_to_right() -> None:
    lines = [Line("world", 1, (0.6, 0.11, 0.8, 0.15)), Line("below", 1, (0.2, 0.3, 0.4, 0.34)),
             Line("hello", 1, (0.2, 0.10, 0.4, 0.14))]
    assert [ln.text for ln in reader.in_reading_order(lines)] == ["hello", "world", "below"]


@pytest.mark.parametrize("box,hint", [
    ((0.0, 0.2, 0.6, 0.25), "The left side is cut off. Move the phone left."),
    ((0.4, 0.2, 1.0, 0.25), "The right side is cut off. Move the phone right."),
    ((0.0, 0.2, 1.0, 0.25), "It's too close. Move the phone back."),
])
def test_framing_says_which_way_to_move(box, hint) -> None:
    assert reader.framing([Line("abc def", 0.9, box)] * 2) == hint


def test_framing_top_and_bottom() -> None:
    assert reader.framing([Line("abc", 0.9, (0.3, 0.0, 0.7, 0.05))]) == "The top is cut off. Move the phone up."
    assert reader.framing([Line("abc", 0.9, (0.3, 0.95, 0.7, 1.0))]) == "The bottom is cut off. Move the phone down."


def test_framing_small_or_blurred_print() -> None:
    assert reader.framing(_lines("abc", "def", height=0.008)) == "It's too far away. Move closer."
    assert reader.framing(_lines(("abc", 0.5), ("def", 0.5))) == "It's blurry. Hold still."


def test_framing_nothing_to_read_and_good() -> None:
    assert reader.framing([]).startswith("I can't see any writing.")
    assert reader.framing(_lines("abc", "def")) is None


def test_the_real_model_reads_a_label() -> None:
    cv2 = pytest.importorskip("cv2")
    img = np.full((400, 900, 3), 255, np.uint8)
    cv2.putText(img, "ASPIRIN 100 mg", (80, 200), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (0, 0, 0), 5)
    lines = reader.read_lines(img)
    assert " ".join(ln.text for ln in lines).replace(" ", "") == "ASPIRIN100mg"
    x0, y0, x1, y1 = lines[0].box
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1


def test_preload_makes_the_model_ready(monkeypatch) -> None:
    monkeypatch.setattr(reader, "_engine", None)
    reader.preload()
    assert reader._engine is not None


def test_the_real_model_on_an_empty_picture() -> None:
    assert reader.read_lines(np.full((300, 400, 3), 200, np.uint8)) == []


def test_two_per_day_does_not_hide_the_expiry_date() -> None:
    r = reader.summarise(_lines("DOLIPRANE", "500 mg", "2 tablets per day", "Keep dry", "EXP 08/2027"), TODAY)
    assert "Expires 08/2027." in r.speech
