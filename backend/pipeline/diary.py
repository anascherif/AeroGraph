"""'What did I do today?', told only from what the camera recorded."""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.auto_walk import UNKNOWN_PLACE
from backend.pipeline.memory_store import PersonalSighting
from backend.pipeline.object_memory import place_phrase

SAME_STAY_S = 30 * 60
MOMENT_S = 60
MAX_STAYS = 5
MAX_THINGS = 4
_DAYS = ("today", "yesterday")
NOTHING_TAUGHT = "You haven't shown me anything of yours yet. Hold your keys up and say, remember this as my keys."


def day_start(now: float, days_ago: int = 0) -> float:
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday - days_ago, 0, 0, 0, 0, 0, -1))


def _clock(ts: float) -> str:
    return time.strftime("%I:%M %p", time.localtime(ts)).lstrip("0")


def _in(place: str) -> str:
    return place_phrase(place) if place and place != UNKNOWN_PLACE else "somewhere I didn't recognise"


def _stays(walks: list[dict[str, Any]], start: float, end: float) -> list[list[Any]]:
    stays: list[list[Any]] = []
    for w in sorted(walks, key=lambda w: w["started_at"] or 0):
        began, ended = w["started_at"] or 0, w["stopped_at"]
        if began >= end or (ended or end) < start:
            continue
        last = stays[-1] if stays else None
        if last and last[0] == w["location_name"] and last[2] and began - last[2] <= SAME_STAY_S:
            last[2] = ended
        else:
            stays.append([w["location_name"], max(began, start), ended])
    return stays


def _stay(place: str, began: float, ended: Optional[float]) -> str:
    if ended is None:
        return f"{_in(place)} since {_clock(began)}"
    if ended - began < MOMENT_S:
        return f"{_in(place)} at {_clock(began)}"
    return f"{_in(place)} from {_clock(began)} to {_clock(ended)}"


def day_text(walks: list[dict[str, Any]], seen: list[PersonalSighting], now: float, days_ago: int) -> str:
    day = _DAYS[days_ago]
    start, end = day_start(now, days_ago), day_start(now, days_ago - 1)
    stays = _stays(walks, start, end)
    if not stays:
        return f"I have nothing from {day}. I only remember while the camera is on."
    told = ", then ".join(_stay(*s) for s in stays[-MAX_STAYS:])
    if len(stays) > MAX_STAYS:
        text = f"{day.capitalize()} I have {len(stays)} stays. The last {MAX_STAYS}: {told}."
    else:
        text = f"{day.capitalize()} you were {told}."
    latest = {s.name: s for s in sorted(seen, key=lambda s: s.ts) if start <= s.ts < end}
    things = sorted(latest.values(), key=lambda s: s.ts, reverse=True)[:MAX_THINGS]
    if things:
        text += f" I last saw {sp.join_and([f'your {s.name} {_in(s.place)} at {_clock(s.ts)}' for s in things])}."
    return text


def things_text(last_seen: Mapping[str, Optional[PersonalSighting]], now: float) -> str:
    if not last_seen:
        return NOTHING_TAUGHT
    lines = []
    for name, seen in last_seen.items():
        if seen is None:
            them = "them" if sp.is_plural_noun(name) else "it"
            lines.append(f"I haven't seen your {name} since you showed {them} to me.")
        else:
            lines.append(f"I last saw your {name} {_in(seen.place)}, {sp.recency_phrase(seen.ts, now)}.")
    return " ".join(lines)


def left_behind_text(last_seen: Mapping[str, Optional[PersonalSighting]], here: str, now: float) -> str:
    if not last_seen:
        return NOTHING_TAUGHT
    today = day_start(now)
    elsewhere = [s for s in last_seen.values() if s is not None and s.ts >= today and (not here or s.place != here)]
    if not elsewhere:
        return "I haven't seen any of your things in another room today. I only notice what the camera sees."
    said = [f"your {s.name} {_in(s.place)}, {sp.recency_phrase(s.ts, now)}"
            for s in sorted(elsewhere, key=lambda s: s.ts, reverse=True)]
    them = "them" if len(said) > 1 or sp.is_plural_noun(elsewhere[0].name) else "it"
    return f"I last saw {'; '.join(said)}. I can't tell if you took {them} with you."
