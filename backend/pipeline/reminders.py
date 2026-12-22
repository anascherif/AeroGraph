"""'Remind me to take my pills when you see the kettle', or in a room, or at a time.

Rules, not a language model, and what was understood is always said back.
They come while the phone page is open: nothing can speak on a locked phone.
A time that passed while it was off is told late instead of dropped.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from backend.pipeline import spatial_phrasing as sp

HOW = ("When? Say, for example: remind me to take my pills at 8 PM, when you see the kettle, "
       "or when I'm in the kitchen.")
LATE_S = 300.0
_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_WORDS |= {"a": 1, "an": 1, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_WORDS |= {f"{tens} {one}": _WORDS[tens] + _WORDS[one] for tens in ("twenty", "thirty", "forty", "fifty")
           for one in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")}
_NUM = r"(?P<n>\d+|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + ")"
_YOURS = {"my": "your", "me": "you", "i": "you", "myself": "yourself", "mine": "yours", "am": "are"}

_SEE = re.compile(r"^(?P<task>.+?) (?:when|next time|the next time) you (?:next )?see (?:my |the |a |an )?(?P<x>.+)$")
_PLACE = re.compile(r"^(?P<task>.+?) when i (?:am (?:in|at)|get (?:in |in)?to|go (?:in |in)?to|enter|arrive (?:in|at)) "
                    r"(?:my |the )?(?P<x>.+)$")
_IN = re.compile(rf"^(?P<task>.+?) in (?:(?P<half>half an hour)|{_NUM} (?P<unit>minute|hour)s?)$")
_AT = re.compile(rf"^(?P<task>.+?) at (?:(?P<word>noon|midnight)|(?P<rel>half past |(?:a )?quarter past |(?:a )?quarter to )?"
                 rf"{_NUM}(?: (?P<min>\d\d))?(?: (?P<ap>[ap]) ?m)?)$")
_DAY = re.compile(r" (?:(?P<daily>every|each) (?P<d>day|morning|afternoon|evening|night)|(?P<every>daily)|(?P<tonight>tonight)"
                  r"|(?P<tomorrow>tomorrow)(?: (?P<t>morning|afternoon|evening|night))?"
                  r"|(?:in the|this) (?P<i>morning|afternoon|evening)|at (?P<n>night))\b")
_MINUTES = {"half past ": 30, "quarter past ": 15, "a quarter past ": 15, "quarter to ": -15, "a quarter to ": -15}


_STARTS_WITH_WHEN = re.compile(r"^(?:at|in|when|tomorrow|tonight|every|next time|the next time) ")


@dataclass(frozen=True)
class Reminder:
    task: str
    kind: str
    value: str = ""
    due: Optional[float] = None
    daily: bool = False
    id: int = 0


def _number(text: str) -> int:
    return int(text) if text.isdigit() else _WORDS[text]


def _day_at(now: float, days: int, hour: int, minute: int) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + days, hour, minute, 0, 0, 0, -1))


def _hours(hour: int, half: str, part: str) -> list[int]:
    """The hours of the day "eight" can mean, given am/pm or a part of the day."""
    if half:
        hours = [hour % 12 + (12 if half == "p" else 0)] if 1 <= hour <= 12 else []
        return [h for h in hours if not part or (h < 12) == (part == "morning") or (part == "night" and h < 6)]
    if part and 1 <= hour <= 12:
        after_noon = part != "morning" and not (part == "night" and (hour == 12 or hour < 6))
        return [hour % 12 + (12 if after_noon else 0)]
    return [hour, hour + 12] if 1 <= hour <= 11 else [hour] if hour <= 23 else []


def _due(m: re.Match[str], now: float, part: str, tomorrow: bool) -> Optional[float]:
    minute = _MINUTES[m["rel"]] if m["rel"] else int(m["min"] or 0)
    if m["word"]:
        hours = [12 if m["word"] == "noon" else 0]
    else:
        hours = _hours(_number(m["n"]), m["ap"] or "", part)
    if minute > 59 or not hours:
        return None
    if tomorrow:
        return _day_at(now, 1, hours[0], minute)
    return min(t for d in (0, 1) for h in hours if (t := _day_at(now, d, h, minute)) > now)


def parse(said: str, now: float) -> Optional[Reminder]:
    """``said`` is what follows "remind me to", normalised; None when it has no clear when."""
    said = re.sub(r"(\d)([ap]m)\b", r"\1 \2", re.sub(r" o ?clock\b", "", said))
    if _STARTS_WITH_WHEN.match(said):
        # "at 8 pm to eat": the task comes after one of the "to"s.
        parts = said.split(" to ")
        turned = (f"{' to '.join(parts[i:])} {' to '.join(parts[:i])}" for i in range(1, len(parts)))
        return next((r for t in turned if (r := _parse(t, now)) is not None), None)
    return _parse(said, now)


def _parse(said: str, now: float) -> Optional[Reminder]:
    for kind, pattern in (("see", _SEE), ("place", _PLACE)):
        m = pattern.match(said)
        if m:
            return Reminder(m["task"], kind, m["x"])
    # "Every morning" can stand before or after "at eight".
    day = _DAY.search(said)
    plain = said[:day.start()] + said[day.end():] if day else said
    daily = bool(day and (day["daily"] or day["every"]))
    part = ((day["d"] or day["t"] or day["i"] or day["n"] or ("night" if day["tonight"] else "")) if day else "")
    part = "" if part == "day" else part
    m = _IN.match(plain)
    if m and not day:
        seconds = 1800 if m["half"] else _number(m["n"]) * (60 if m["unit"] == "minute" else 3600)
        return Reminder(m["task"], "time", due=now + seconds)
    m = _AT.match(plain)
    due = _due(m, now, part, bool(day and day["tomorrow"])) if m else None
    return Reminder(m["task"], "time", due=due, daily=daily) if due is not None else None


def yours(task: str) -> str:
    return " ".join(_YOURS.get(w, w) for w in task.split())


def clock_text(ts: float) -> str:
    t = time.localtime(ts)
    minutes = f":{t.tm_min:02d}" if t.tm_min else ""
    return f"{t.tm_hour % 12 or 12}{minutes} {'PM' if t.tm_hour >= 12 else 'AM'}"


def when_text(r: Reminder, now: float, thing: str = "") -> str:
    if r.kind == "see":
        return f"When I next see {thing or 'the ' + r.value}"
    if r.kind == "place":
        return f"When you go into the {r.value}"
    if r.daily:
        return f"Every day at {clock_text(r.due)}"
    return f"{'At' if r.due < _day_at(now, 1, 0, 0) else 'Tomorrow at'} {clock_text(r.due)}"


class Reminders:
    def __init__(self, store: Any) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._place = ""
        # A thing already in view must first go out of it.
        self._armed: set[int] = set()

    def add(self, r: Reminder, now: float, classes: tuple[str, ...] = ()) -> None:
        self._store.add_reminder(r.task, r.kind, r.value, ",".join(classes) or r.value, r.due, r.daily, now)

    def all(self) -> list[Reminder]:
        return [r for r, _ in self._rows()]

    def _rows(self) -> list[tuple[Reminder, frozenset[str]]]:
        return [(Reminder(task, kind, value, due, bool(daily), rid), frozenset(matches.split(",")))
                for rid, task, kind, value, matches, due, daily in self._store.reminders()]

    def cancel(self, task: str = "") -> int:
        gone = [r for r in self.all() if not task or r.task == task]
        for r in gone:
            self._store.delete_reminder(r.id)
        return len(gone)

    def check(self, now: float, *, place: str, seen: frozenset[str], connected: bool) -> list[str]:
        """What to say now. ``seen`` holds classes and taught names in view."""
        with self._lock:
            place = place.strip().lower()
            entered = place if place and place != self._place else ""
            self._place = place or self._place
            out = []
            for r, matches in self._rows():
                asked = f"You asked me to remind you to {yours(r.task)}."
                if r.kind == "time":
                    if now < r.due or not connected:
                        continue
                    late = now - r.due > LATE_S
                    out.append(f"At {clock_text(r.due)}, while I was off, I should have reminded you to {yours(r.task)}."
                               if late else asked)
                    self._after(r, now)
                elif r.kind == "place":
                    if connected and entered == r.value.lower():
                        out.append(f"You're in the {r.value}. {asked}")
                        self._after(r, now)
                elif not matches & seen:
                    self._armed.add(r.id)
                elif connected and r.id in self._armed:
                    out.append(f"I see the {r.value}. {asked}")
                    self._after(r, now)
            return out

    def _after(self, r: Reminder, now: float) -> None:
        self._armed.discard(r.id)
        if not r.daily:
            self._store.delete_reminder(r.id)
            return
        t = time.localtime(r.due)
        self._store.move_reminder(
            r.id, min(d for n in (0, 1) if (d := _day_at(now, n, t.tm_hour, t.tm_min)) > now))


def list_text(items: list[Reminder], now: float) -> str:
    if not items:
        return "You have no reminders."
    told = " ".join(f"{when_text(r, now)}: {yours(r.task)}." for r in items)
    return f"You have {sp.count_phrase('reminder', len(items)).replace('a reminder', 'one reminder')}. {told}"
