"""'Read this to me': print in a photo, read by an offline model and said aloud.

A blind person cannot check what they are told, so anything that matters (a
dose, an expiry date) is said only when the model is sure of it, and what was
looked for and not found is said too. Text is kept in memory only.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import statistics
import threading
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

SURE = 0.9
LEGIBLE = 0.75
EDGE = 0.015
MIN_LINE_HEIGHT = 0.013
SHORT_WORDS = 25
OPENING_WORDS = 40
THREADS = 4

MORE = "Say read everything to hear all of it."
UNSURE_EXPIRY = "I can't read the expiry date clearly."
CHECK = "I can misread, so check before you take it."
NO_TEXT = "I can't see any writing. Hold it flat, about a hand's length and a half from the phone."


@dataclass(frozen=True)
class Line:
    text: str
    score: float
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class Reading:
    kind: str
    speech: str
    full: str
    spell: str


_engine: Any = None
_engine_lock = threading.Lock()


def read_lines(frame_bgr: np.ndarray) -> list[Line]:
    """Lines of print, with boxes as 0..1 of the picture."""
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr import RapidOCR

            _engine = RapidOCR(params={
                "Global.log_level": "warning",
                "EngineConfig.onnxruntime.intra_op_num_threads": THREADS,
            })
        found = _engine(frame_bgr)
    if found.boxes is None or found.txts is None:
        return []
    h, w = frame_bgr.shape[:2]
    lines = []
    for quad, text, score in zip(found.boxes, found.txts, found.scores, strict=True):
        x, y = np.clip(quad[:, 0] / w, 0, 1), np.clip(quad[:, 1] / h, 0, 1)
        if text.strip():
            lines.append(Line(text.strip(), float(score),
                              (float(x.min()), float(y.min()), float(x.max()), float(y.max()))))
    return in_reading_order(lines)


def preload() -> None:
    """Load the model and run it once: the first reading is several times slower."""
    try:
        page = np.full((640, 480, 3), 255, np.uint8)
        page[300:320, 100:380] = 0
        read_lines(page)
    except Exception:
        logger.warning("The text reader could not be loaded", exc_info=True)


def in_reading_order(lines: list[Line]) -> list[Line]:
    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda ln: (ln.box[1] + ln.box[3]) / 2):
        middle = (line.box[1] + line.box[3]) / 2
        if rows and rows[-1][0].box[1] <= middle <= rows[-1][0].box[3]:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [ln for row in rows for ln in sorted(row, key=lambda ln: ln.box[0])]


def framing(lines: list[Line]) -> Optional[str]:
    """How to move the phone for a better picture, or None when it is good."""
    if not lines:
        return NO_TEXT
    left = min(ln.box[0] for ln in lines) <= EDGE
    top = min(ln.box[1] for ln in lines) <= EDGE
    right = max(ln.box[2] for ln in lines) >= 1 - EDGE
    bottom = max(ln.box[3] for ln in lines) >= 1 - EDGE
    if (left and right) or (top and bottom):
        return "It's too close. Move the phone back."
    for cut, side, move in ((left, "left side", "left"), (right, "right side", "right"),
                            (top, "top", "up"), (bottom, "bottom", "down")):
        if cut:
            return f"The {side} is cut off. Move the phone {move}."
    if statistics.median(ln.box[3] - ln.box[1] for ln in lines) < MIN_LINE_HEIGHT:
        return "It's too far away. Move closer."
    if statistics.median(ln.score for ln in lines) < LEGIBLE:
        return "It's blurry. Hold still."
    return None


_STRENGTH = re.compile(r"\d+(?:[.,]\d+)?\s?(?:mg|mcg|µg|μg|ml|iu|ui|g|%)(?:\s?/\s?\d*\s?(?:ml|dose))?(?![a-z])", re.I)
_DRUG_UNIT = re.compile(r"\d\s?(?:mg|mcg|µg|μg|iu|ui)(?![a-z])", re.I)
_DRUG_WORD = re.compile(
    r"\b(?:tablets?|capsules?|caplets?|syrup|ointment|suppositor\w+|drops|comprim[ée]s?|g[ée]lules?|sirop"
    r"|pommade|suppositoires?|gouttes|sachets?|paracetamol|ibuprofen|medicines?|m[ée]dicaments?)\b", re.I)
_EXPIRY_WORD = re.compile(r"\b(?:exp(?:iry|ires?|iration)?|use by|per|p[ée]remption)\b", re.I)
_DATE = re.compile(r"\b(?:\d{1,2}[/.\- ])?\d{1,2}[/.\- ](?:20)?\d{2}\b|\b20\d{2}[/.\-]\d{1,2}(?:[/.\-]\d{1,2})?\b")
_GREETING = re.compile(r"^(?:dear|hello|hi|to whom)\b", re.I)
_CLOSING = re.compile(r"\b(?:yours (?:sincerely|faithfully|truly)|sincerely|kind regards|best regards)\b", re.I)
_MATTERS = re.compile(
    r"\b(?:pay|due|before|deadline|appointment|must|please|overdue|amount|total|cancel\w*|urgent|final notice)\b"
    r"|\d+[.,]\d{2}\b", re.I)


def _month_end(printed: str) -> Optional[dt.date]:
    """The last day a printed month (or day) covers; None when it isn't a date."""
    parts = [int(p) for p in re.split(r"[/.\- ]", printed) if p]
    if len(parts) == 2:
        year, month = parts if parts[0] > 99 else reversed(parts)
    elif parts[0] > 99:
        year, month = parts[:2]
    else:
        _, month, year = parts
    if not 1 <= month <= 12:
        return None
    year = year if year > 99 else 2000 + year
    return dt.date(year + month // 12, month % 12 + 1, 1) - dt.timedelta(days=1)


def _expiry(lines: list[Line], today: dt.date) -> str:
    heading = False
    for i, line in enumerate(lines):
        word = _EXPIRY_WORD.search(line.text)
        if word is None:
            continue
        source, date = line, _DATE.search(line.text, word.end())
        if date is None and i + 1 < len(lines):
            source, date = lines[i + 1], _DATE.search(lines[i + 1].text)
        if date is None:
            heading = heading or word.group().lower() != "per"
            continue
        if min(line.score, source.score) < SURE:
            return UNSURE_EXPIRY
        ends = _month_end(date.group())
        past = " That date has passed." if ends is not None and ends < today else ""
        return f"Expires {date.group()}.{past}"
    return UNSURE_EXPIRY if heading else "I couldn't find an expiry date."


def _strength(lines: list[Line]) -> str:
    found, unsure = [], False
    for line in lines:
        for m in _STRENGTH.finditer(line.text):
            unsure = unsure or line.score < SURE
            if m.group().strip() not in found:
                found.append(m.group().strip())
    if unsure:
        return "I can't read the strength clearly."
    return f"Strength: {', '.join(found)}." if found else "I couldn't find the strength."


def _medicine(lines: list[Line], today: dt.date) -> str:
    names = [ln.text for ln in lines if ln.score >= LEGIBLE and not re.search(r"\d", ln.text)
             and not _EXPIRY_WORD.search(ln.text) and not re.fullmatch(_DRUG_WORD, ln.text)][:2]
    name = f"{', '.join(names)}. " if names else "I can't read the name clearly. "
    return f"It looks like medicine. {name}{_strength(lines)} {_expiry(lines, today)} {CHECK}"


def _sentence(text: str) -> str:
    return text if text[-1] in ".!?:," else text + "."


def _letter(lines: list[Line], greeting: Optional[int]) -> str:
    sender = f", from {lines[0].text.rstrip('.,')}" if greeting != 0 and lines[0].score >= LEGIBLE else ""
    body = [ln for ln in lines[(greeting + 1) if greeting is not None else 1:] if ln.score >= LEGIBLE]
    points = [ln.text for ln in body if _MATTERS.search(ln.text)][:3] or [ln.text for ln in body[:2]]
    return " ".join([f"It looks like a letter{sender}.", *map(_sentence, points), MORE])


def summarise(lines: list[Line], today: Optional[dt.date] = None) -> Reading:
    today = today or dt.date.today()
    full = " ".join(_sentence(ln.text if ln.score >= LEGIBLE else f"unclear: {ln.text}") for ln in lines)
    text = " ".join(ln.text for ln in lines)
    tallest = max(lines, key=lambda ln: (ln.score >= LEGIBLE, round(ln.box[3] - ln.box[1], 2)))
    greeting = next((i for i, ln in enumerate(lines) if _GREETING.search(ln.text)), None)
    words = len(text.split())

    if _DRUG_WORD.search(text) and (_DRUG_UNIT.search(text) or _EXPIRY_WORD.search(text)):
        return Reading("medicine", _medicine(lines, today), full, tallest.text)
    if greeting is not None or (_CLOSING.search(text) and words > SHORT_WORDS):
        return Reading("letter", _letter(lines, greeting), full, lines[0].text)

    unclear = " Some of it is unclear." if any(ln.score < LEGIBLE for ln in lines) else ""
    if words <= SHORT_WORDS:
        return Reading("text", f"It says: {full}{unclear}", full, tallest.text)
    opening: list[str] = []
    for line in lines:
        if sum(len(t.split()) for t in opening) >= OPENING_WORDS:
            break
        opening.append(_sentence(line.text))
    return Reading("text", f"It says: {' '.join(opening)}{unclear} {MORE}", full, tallest.text)
