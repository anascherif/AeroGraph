"""Turn raw detection geometry into short phrases a blind user can act on.

Everything here is pure (no I/O, no globals that change) so it can be used
from the query engine, the diff engine and the live hazard announcer alike.

Honesty rules
-------------
The camera is a single phone lens worn on the chest, with no depth sensor
and no pose tracking. So:

* Directions are relative to where the camera was pointing *when the
  object was seen* (the user faces 12 o'clock). A phone lens covers roughly
  a third of the clock face, so the frame spans about 10 to 2 o'clock.
* Distances are coarse bands from apparent size, never metres.
* Movement between visits is phrased qualitatively ("about a step"),
  because pixel shifts cannot be converted to real distance reliably.
"""

from __future__ import annotations

import math
import time
from typing import Iterable, Optional, Sequence

# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

# Friendlier spoken names for COCO class labels.
_SPOKEN_NAMES: dict[str, str] = {
    "dining table": "table",
    "cell phone": "phone",
    "tv": "TV",
    "potted plant": "plant",
}

_IRREGULAR_PLURALS: dict[str, str] = {
    "person": "people",
    "knife": "knives",
    "mouse": "mice",
    "scissors": "scissors",
    "TV": "TVs",
    "shelf": "shelves",
    "child": "children",
}

# Nouns that are grammatically plural even when there is one of them.
_PLURAL_ONLY: frozenset[str] = frozenset({"scissors", "glasses", "keys", "headphones"})

# "Some bread", never "a bread".
_MASS: frozenset[str] = frozenset({"bread", "toilet paper"})

# Words starting with a vowel letter but a consonant sound, and vice versa.
_AN_EXCEPTIONS: frozenset[str] = frozenset({"hour", "honest", "heir"})
_A_PREFIXES: tuple[str, ...] = ("uni", "use", "user", "one", "eu")

# Items the user is likely to own, so "your cup" reads naturally. Furniture
# and people get "the" instead (never "your person").
_PERSONAL_ITEMS: frozenset[str] = frozenset({
    "backpack", "umbrella", "handbag", "tie", "suitcase", "bottle", "cup",
    "laptop", "mouse", "remote", "keyboard", "cell phone", "book", "clock",
    "scissors", "teddy bear", "fork", "knife", "spoon", "bowl", "vase",
    "glasses", "watch", "hat", "shoe", "slipper", "headphones", "pen",
})


def spoken_name(cls: str) -> str:
    """Return the name to say out loud for a detector class label."""
    return _SPOKEN_NAMES.get(cls, cls)


def pluralize(noun: str) -> str:
    """Plural form of a (possibly multi-word) noun, e.g. 'dining table'."""
    if not noun:
        return noun
    if noun in _IRREGULAR_PLURALS:
        return _IRREGULAR_PLURALS[noun]
    head, sep, last = noun.rpartition(" ")
    if last in _IRREGULAR_PLURALS:
        return f"{head}{sep}{_IRREGULAR_PLURALS[last]}"
    if last in _PLURAL_ONLY:
        return noun
    lower = last.lower()
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        plural = last + "es"
    elif lower.endswith("y") and len(lower) > 1 and lower[-2] not in "aeiou":
        plural = last[:-1] + "ies"
    else:
        plural = last + "s"
    return f"{head}{sep}{plural}"


def is_plural_noun(noun: str) -> bool:
    """True for nouns like 'scissors' that take 'are' even when singular."""
    return noun.rpartition(" ")[2] in _PLURAL_ONLY


def indefinite_article(noun: str) -> str:
    """'a' or 'an' for a noun, by how it is said rather than spelled."""
    first = noun.split(" ", 1)[0]
    word = first.lower()
    if not word:
        return "a"
    if word in _AN_EXCEPTIONS:
        return "an"
    if len(first) > 1 and first.isupper():
        # Acronyms: "a TV", "an MRI" — decide on the letter name.
        return "an" if word[0] in "aefhilmnorsx" else "a"
    if word.startswith(_A_PREFIXES):
        return "a"
    return "an" if word[0] in "aeiou" else "a"


def with_article(noun: str) -> str:
    """'a chair', 'an apple', 'a pair of scissors'."""
    if is_plural_noun(noun):
        return f"a pair of {noun}" if noun == "scissors" else f"some {noun}"
    if noun in _MASS:
        return f"some {noun}"
    return f"{indefinite_article(noun)} {noun}"


def count_phrase(noun: str, n: int) -> str:
    """'a chair' for one, '2 chairs' for more, 'no chairs' for zero."""
    if n <= 0:
        return f"no {pluralize(noun)}"
    if n == 1:
        return with_article(noun)
    return f"{n} {pluralize(noun)}"


def object_reference(cls: str, *, definite: bool = True) -> str:
    """How to refer to a known object in a sentence (lower case).

    Personal items read as "your cup"; furniture as "the chair"; people are
    always "someone" / "the person", never "your person".
    """
    name = spoken_name(cls)
    if cls == "person":
        return "the person" if definite else "someone"
    if not definite:
        return with_article(name)
    if cls in _PERSONAL_ITEMS:
        return f"your {name}"
    return f"the {name}"


def verb_be(cls: str) -> str:
    """'is' or 'are' to agree with the spoken name."""
    return "are" if is_plural_noun(spoken_name(cls)) else "is"


def capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def join_and(items: Sequence[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


# ---------------------------------------------------------------------------
# Direction
# ---------------------------------------------------------------------------

LEFT = "left"
AHEAD = "ahead"
RIGHT = "right"

_SIDE_PHRASES = {LEFT: "on your left", AHEAD: "ahead of you", RIGHT: "on your right"}


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else 1.0 if v > 1.0 else v


def normalized_x(centroid: Sequence[float], frame_w: Optional[float]) -> float:
    """Centroid x as a 0..1 fraction of the frame width (640 if unknown)."""
    w = float(frame_w or 640)
    return _clamp01(float(centroid[0]) / w) if w > 0 else 0.5


def clock_hour(cx_norm: float) -> int:
    """Clock-face direction for a normalised x (0 = left edge, 1 = right).

    The user faces 12 o'clock. The frame spans about 10 to 2 o'clock, so
    each hour is a quarter of the frame width, centred on 12.
    """
    offset = round((_clamp01(cx_norm) - 0.5) * 4)  # -2 .. +2
    hour = (12 + offset) % 12
    return 12 if hour == 0 else hour


def clock_phrase(cx_norm: float) -> str:
    """'12 o'clock', '2 o'clock'."""
    return f"{clock_hour(cx_norm)} o'clock"


def side(cx_norm: float) -> str:
    """Coarse direction: LEFT, AHEAD or RIGHT (middle third is ahead)."""
    cx = _clamp01(cx_norm)
    if cx < 1 / 3:
        return LEFT
    if cx > 2 / 3:
        return RIGHT
    return AHEAD


def side_phrase(cx_norm: float) -> str:
    """'on your left', 'ahead of you', 'on your right'."""
    return _SIDE_PHRASES[side(cx_norm)]


def side_word(cx_norm: float) -> str:
    """Terse form for live alerts: 'on your left', 'ahead', 'on your right'."""
    s = side(cx_norm)
    return "ahead" if s == AHEAD else _SIDE_PHRASES[s]


# ---------------------------------------------------------------------------
# Distance
# ---------------------------------------------------------------------------

REACH = "within_reach"
NEAR = "close"
STEPS = "few_steps"
FAR = "far"

# Ordered closest first; the index is used to compare bands.
DISTANCE_BANDS: tuple[str, ...] = (REACH, NEAR, STEPS, FAR)

_DISTANCE_PHRASES = {
    REACH: "within reach",
    NEAR: "close by",
    STEPS: "a few steps away",
    FAR: "across the room",
}

# Small things look small even when they are within reach, so their apparent
# size is scaled up before banding. Factors are rough typical-size ratios to
# a chair, not calibrated measurements.
_SIZE_SCALE: dict[str, float] = {
    **{c: 3.0 for c in (
        "cup", "cell phone", "remote", "mouse", "fork", "knife", "spoon",
        "scissors", "apple", "orange", "banana", "donut", "clock", "book",
        "bottle", "carrot", "hot dog", "sandwich", "tie",
        "glasses", "watch", "shoe", "slipper", "pen", "ball", "egg", "tomato", "lemon", "faucet",
        "toilet paper", "door handle", "power outlet", "soap dispenser", "headphones",
    )},
    **{c: 2.0 for c in (
        "bowl", "vase", "laptop", "keyboard", "handbag", "teddy bear",
        "cake", "pizza", "broccoli", "umbrella", "backpack",
        "hat", "kettle", "toaster", "coffee machine", "blender", "frying pan", "cooking pot", "plate",
        "cutting board", "box", "bucket", "lamp", "pillow", "towel", "bread", "tissue box", "speaker",
        "fire extinguisher",
    )},
    **{c: 0.7 for c in (
        "couch", "bed", "dining table", "refrigerator", "car", "bus",
        "truck", "door", "desk", "cabinet", "bathtub", "curtain", "window",
    )},
}

def is_hand_sized(cls: str) -> bool:
    """Something a hand can take hold of, so not furniture, people or animals."""
    return _SIZE_SCALE.get(cls, 1.0) >= 2.0


# Apparent-size thresholds (fraction of the frame) for each band.
_REACH_MIN = 0.55
_NEAR_MIN = 0.35
_STEPS_MIN = 0.15


def apparent_size(
    bbox: Sequence[float],
    frame_w: Optional[float],
    frame_h: Optional[float],
) -> float:
    """How much of the frame the box fills, 0..1.

    Uses the larger of the height ratio and the square root of the area
    ratio, so tall-thin and wide-flat objects are both handled.
    """
    w = float(frame_w or 640)
    h = float(frame_h or 480)
    if w <= 0 or h <= 0 or len(bbox) != 4:
        return 0.0
    x1, y1, x2, y2 = (float(v) for v in bbox)
    bw = max(0.0, x2 - x1) / w
    bh = max(0.0, y2 - y1) / h
    return _clamp01(max(bh, math.sqrt(bw * bh)))


def distance_band(
    bbox: Sequence[float],
    frame_w: Optional[float],
    frame_h: Optional[float],
    cls: str = "",
) -> str:
    """Coarse distance band (one of :data:`DISTANCE_BANDS`)."""
    size = apparent_size(bbox, frame_w, frame_h) * _SIZE_SCALE.get(cls, 1.0)
    if size >= _REACH_MIN:
        return REACH
    if size >= _NEAR_MIN:
        return NEAR
    if size >= _STEPS_MIN:
        return STEPS
    return FAR


def distance_phrase(band: str) -> str:
    """'within reach', 'close by', 'a few steps away', 'across the room'."""
    return _DISTANCE_PHRASES.get(band, _DISTANCE_PHRASES[FAR])


def band_rank(band: str) -> int:
    """0 for the closest band, higher is farther."""
    try:
        return DISTANCE_BANDS.index(band)
    except ValueError:
        return len(DISTANCE_BANDS)


def position_of(obj: dict, *, cls: str = "") -> dict:
    """Describe where an object/detection is in its frame.

    Accepts a spatial-graph object (``last_bbox``/``last_centroid``) or a
    detector output (``bbox``/``centroid``). Returns a small dict with the
    clock hour, side, distance band and a ready-made phrase.
    """
    bbox = obj.get("last_bbox") or obj.get("bbox") or [0, 0, 0, 0]
    centroid = obj.get("last_centroid") or obj.get("centroid")
    if centroid is None and len(bbox) == 4:
        centroid = [(bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0]
    frame_w = obj.get("frame_w") or 640
    frame_h = obj.get("frame_h") or 480
    cls = cls or obj.get("class", "")
    cx = normalized_x(centroid or [frame_w / 2, 0], frame_w)
    band = distance_band(bbox, frame_w, frame_h, cls)
    return {
        "clock": clock_hour(cx),
        "side": side(cx),
        "distance": band,
        "phrase": f"{side_phrase(cx)}, {distance_phrase(band)}",
    }


# ---------------------------------------------------------------------------
# Movement between two sightings
# ---------------------------------------------------------------------------

def movement_phrase(
    ref_norm: Sequence[float],
    cur_norm: Sequence[float],
) -> str:
    """Qualitative movement between two normalised centroids.

    Returns e.g. 'a little to your left', 'about a step closer to you',
    'across the room to your right'. Horizontal shifts read as left/right;
    vertical shifts read as closer (lower in frame) or farther.
    """
    dx = float(cur_norm[0]) - float(ref_norm[0])
    dy = float(cur_norm[1]) - float(ref_norm[1])
    shift = math.hypot(dx, dy)
    if shift < 0.2:
        amount = "a little"
    elif shift < 0.45:
        amount = "about a step"
    else:
        amount = "across the room"
    if abs(dx) >= abs(dy):
        direction = "to your right" if dx > 0 else "to your left"
    else:
        direction = "closer to you" if dy > 0 else "farther away"
    if amount == "across the room":
        return f"across the room, {direction}"
    return f"{amount} {direction}"


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def _round_to(value: float, step: int) -> int:
    return int(step * round(value / step))


def recency_phrase(last_seen: float, now: Optional[float] = None) -> str:
    """'just now', '40 seconds ago', 'about 5 minutes ago', 'earlier today'."""
    now = time.time() if now is None else now
    age = max(0.0, now - float(last_seen))
    if age < 10:
        return "just now"
    if age < 55:
        return f"{max(10, _round_to(age, 10))} seconds ago"
    if age < 90:
        return "about a minute ago"
    minutes = age / 60
    if minutes < 55:
        return f"about {max(2, round(minutes))} minutes ago"
    hours = minutes / 60
    if hours < 1.5:
        return "about an hour ago"
    seen = time.localtime(last_seen)
    today = time.localtime(now)
    if seen.tm_yday == today.tm_yday and seen.tm_year == today.tm_year:
        if hours < 4:
            return f"about {round(hours)} hours ago"
        return "earlier today"
    days = _calendar_days_between(last_seen, now)
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    return "over a week ago"


def _calendar_days_between(earlier: float, later: float) -> int:
    a = time.localtime(earlier)
    b = time.localtime(later)
    da = time.mktime((a.tm_year, a.tm_mon, a.tm_mday, 12, 0, 0, 0, 0, -1))
    db = time.mktime((b.tm_year, b.tm_mon, b.tm_mday, 12, 0, 0, 0, 0, -1))
    return max(0, round((db - da) / 86400))


def since_phrase(reference_ts: float, now: Optional[float] = None) -> str:
    """How to name the reference visit: 'since this morning', 'since yesterday'."""
    now = time.time() if now is None else now
    days = _calendar_days_between(reference_ts, now)
    if days == 0:
        if now - reference_ts < 3600:
            return "in the last hour"
        hour = time.localtime(reference_ts).tm_hour
        if hour < 12:
            return "since this morning"
        if hour < 18:
            return "since this afternoon"
        return "since this evening"
    if days == 1:
        return "since yesterday"
    if days < 7:
        return f"since {time.strftime('%A', time.localtime(reference_ts))}"
    return "since your last visit"


def seconds_label(age: float) -> str:
    """Compact age for LLM context lines: '40 s', '5 min', '2 h', '3 d'."""
    age = max(0.0, age)
    if age < 60:
        return f"{round(age)} s"
    if age < 3600:
        return f"{int(age // 60)} min"
    if age < 86400:
        return f"{int(age // 3600)} h"
    return f"{int(age // 86400)} d"


def names_list(classes: Iterable[str]) -> list[str]:
    """Spoken names for a list of classes, de-duplicated, order kept."""
    seen: set[str] = set()
    out: list[str] = []
    for c in classes:
        n = spoken_name(c)
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out
