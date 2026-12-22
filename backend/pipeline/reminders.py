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
_WORDS |= {"a": 1, "an": 1, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "fifty": 50}
_NUM = r"(?P<n>\d+|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + ")"
_YOURS = {"my": "your", "me": "you", "i": "you", "myself": "yourself", "mine": "yours", "am": "are"}

_SEE = re.compile(r"^(?P<task>.+?) (?:when|next time|the next time) you (?:next )?see (?:my |the |a |an )?(?P<x>.+)$")
_PLACE = re.compile(r"^(?P<task>.+?) when i (?:am (?:in|at)|get (?:in |in)?to|go (?:in |in)?to|enter|arrive (?:in|at)) "
                    r"(?:my |the )?(?P<x>.+)$")
_IN = re.compile(rf"^(?P<task>.+?) in (?:(?P<half>half an hour)|{_NUM} (?P<unit>minute|hour)s?)$")
_AT = re.compile(rf"^(?P<task>.+?)(?P<tomorrow> tomorrow)? at (?:(?P<word>noon|midnight)|(?P<past>half past )?{_NUM}"
                 r"(?: (?P<min>\d\d))?(?: (?P<ap>[ap]) ?m)?)$")
_DAILY = re.compile(r" (?:every day|daily|each day|every morning|every evening)\b")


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


def _due(m: re.Match[str], now: float) -> Optional[float]:
    minute = 30 if m["past"] else int(m["min"] or 0)
    if m["word"]:
        hours = [12 if m["word"] == "noon" else 0]
    else:
        hour = _number(m["n"])
        if m["ap"]:
            if not 1 <= hour <= 12:
                return None
            hours = [hour % 12 + (12 if m["ap"] == "p" else 0)]
        else:
            # "At eight" is whichever eight comes next.
            hours = [hour, hour + 12] if 1 <= hour <= 11 else [hour]
    if minute > 59 or max(hours) > 23:
        return None
    if m["tomorrow"]:
        return _day_at(now, 1, hours[0], minute)
    return min(t for d in (0, 1) for h in hours if (t := _day_at(now, d, h, minute)) > now)


def parse(said: str, now: float) -> Optional[Reminder]:
    """``said`` is what follows "remind me to", normalised; None when it has no clear when."""
    for kind, pattern in (("see", _SEE), ("place", _PLACE)):
        m = pattern.match(said)
        if m:
            return Reminder(m["task"], kind, m["x"])
    plain = _DAILY.sub("", said)
    daily = plain != said
    m = _IN.match(plain)
    if m and not daily:
        seconds = 1800 if m["half"] else _number(m["n"]) * (60 if m["unit"] == "minute" else 3600)
        return Reminder(m["task"], "time", due=now + seconds)
    m = _AT.match(plain)
    due = _due(m, now) if m else None
    return Reminder(m["task"], "time", due=due, daily=daily) if due is not None else None


def yours(task: str) -> str:
    return " ".join(_YOURS.get(w, w) for w in task.split())


def _clock(ts: float) -> str:
    t = time.localtime(ts)
    minutes = f":{t.tm_min:02d}" if t.tm_min else ""
    return f"{t.tm_hour % 12 or 12}{minutes} {'PM' if t.tm_hour >= 12 else 'AM'}"


def when_text(r: Reminder, now: float, thing: str = "") -> str:
    if r.kind == "see":
        return f"When I next see {thing or 'the ' + r.value}"
    if r.kind == "place":
        return f"When you go into the {r.value}"
    if r.daily:
        return f"Every day at {_clock(r.due)}"
    return f"{'At' if r.due < _day_at(now, 1, 0, 0) else 'Tomorrow at'} {_clock(r.due)}"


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
                    out.append(f"At {_clock(r.due)}, while I was off, I should have reminded you to {yours(r.task)}."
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
