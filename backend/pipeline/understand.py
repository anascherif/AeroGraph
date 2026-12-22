"""From a whole spoken sentence to what to do.

People don't speak in commands: "this is my mouse, can you, can you see it?
It is, uh, on the desk I think" holds one instruction and a lot of talk. The
exact rules in intents.py are tried on the whole sentence, then on each part
of it. Only when no rule knows any part is the language model asked, and it
can only pick from a short list of harmless actions, with names that were
really said: it can never call for help, stop a check or delete anything.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from backend.pipeline.intents import Intent, classify, normalise
from backend.pipeline.query_engine import parse_intent, resolve_classes

logger = logging.getLogger("aerograph.understand")

MAX_NAME_WORDS = 4
MODEL_TIMEOUT_S = 4.0

ROOMS = frozenset({
    "kitchen", "bedroom", "bathroom", "toilet", "restroom", "washroom", "lounge", "hall", "hallway", "corridor",
    "entrance", "office", "study", "garage", "garden", "balcony", "terrace", "room", "house", "home", "apartment",
    "flat", "classroom", "lab", "laboratory", "library", "basement", "attic", "yard", "street",
    "shop", "store", "supermarket", "pharmacy", "market", "mosque", "church", "school", "university", "cafe",
    "restaurant", "station", "hospital", "clinic", "gym", "workshop",
})

_FILLER = re.compile(r"\b(?:u+m+|u+h+|e+r+m*|h+m+|a+h+|(?<!do )you know|i mean|basically|actually)\b")
_STUTTER = re.compile(r"\b(\w+(?: \w+){0,5})(?: \1\b)+")
# Where a new thought starts when speech-to-text gives no punctuation.
_NEW_THOUGHT = re.compile(
    r" (?:and |but |then |so |because )*(?="
    r"(?:this|that) is |these are |here is |i am |we are |i just |i think |i will |i cant |lets go |it is |it has |is it |"
    r"can you |could you |do you |please |remember |take me |guide me |where is |where are |what is )")
_SPLITTABLE = re.compile(r"\b(?:remind me|remember where|forget|delete|erase)\b")
_LEAD = re.compile(r"^(?:(?:hey|hi|hello|okay|ok|so|now|and|but|then|well|yes|yeah|please|just|aerograph|can you|could you"
                   r"|will you|would you|i want you to) )+")
_TAIL = re.compile(r"(?: (?:please|okay|ok|now|for me|thanks|thank you|right|again))+$")
_DET = r"(?:(?:to |at )?(?:my|the|a|an|our|this|that) )*"
_ROOM_FIRST = (
    re.compile(r"^(?:this|that)(?: room| place)? is " + _DET + r"(?P<x>.+)$"),
    re.compile(r"^(?:i am|we are)(?: now| here| back)? (?:in|at|inside) " + _DET + r"(?P<x>.+)$"),
    re.compile(r"^(?:i|we)(?: have)?(?: just)? (?:got|came|come|went|arrived|walked|entered)(?: back)?(?: to| in| into| at| inside)? "
               + _DET + r"(?P<x>.+)$"),
    re.compile(r"^(?:remember|save)(?: this| that| it)?(?: room| place)? as " + _DET + r"(?P<x>.+)$"),
)
# Any words can follow "this is the": only a kind of thing it knows is a thing shown.
_THIS_IS_THE = re.compile(r"^(?:this|that|here) is (?:the|a|an) (?P<x>.+)$")
_IN_THE = re.compile(r"^(?:i am|we are) (?:in|at) (?:the|my|our) (?P<x>.+)$")
_NOT_PLACES = frozenset({"middle", "way", "mood", "dark", "sun", "rain", "end", "moment", "front", "back", "process", "morning",
                         "evening", "afternoon", "same", "right", "wrong", "bed", "limit", "door", "chair", "table"})
_GOING = re.compile(r"^(?:(?:i am|we are|i will be) (?:going|heading|walking|moving)|(?:i|we) (?:will|want to) go|lets go|i go)"
                    r"(?: back)? (?:to|into|in) " + _DET + r"(?P<x>.+)$")
_JUST_A_ROOM = re.compile(r"^(?:in |at )?" + _DET + r"(?P<x>\w+(?: \w+)?)$")
_ARRIVED = re.compile(r"^(?:(?:i am|we are) (?:here|there)|(?:i|we)(?: have| am)? (?:just )?(?:arrived|got here|got there))$")
_HEARD = re.compile(r"^what (?:did|do) you (?:hear|understand)$")
_REMEMBER_IT = re.compile(r"^(?:remember|save|learn)(?: (?:this|that|it|them))?$")
_MORE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("remember", re.compile(r"^(?:this|that|here) is (?:my|our) (?P<x>.+)$")),
    ("remember", re.compile(r"^(?:these|those|here) are (?:my|our) (?P<x>.+)$")),
    ("remember", re.compile(r"^(?:remember|save|learn) (?:this |that |it )?(?:as )?" + _DET + r"(?P<x>.+)$")),
    ("remember", re.compile(r"^(?:i am )?(?:holding|showing you) (?:my|the|a|an) (?P<x>.+)$")),
    ("guide", re.compile(r"^(?:(?:take|guide|lead|bring|walk|direct)(?: me)?(?: back| over)?(?: to)?|give me to) " + _DET + r"(?P<x>.+)$")),
    ("guide", re.compile(r"^help me (?:to )?(?:get to|go to|reach) " + _DET + r"(?P<x>.+)$")),
    ("guide", re.compile(r"^(?:i want to go|i want to get|go|lets go)(?: back)? to " + _DET + r"(?P<x>.+)$")),
    ("where", re.compile(r"^(?:show me |tell me |do you know |do you remember |remember )?where (?:is |are )?" + _DET
                         + r"(?P<x>.+?)(?: is| are| was)?$")),
    ("where", re.compile(r"^(?:do you |can you )?see " + _DET + r"(?P<x>.+)$")),
    ("where", re.compile(r"^i (?:cant find|can not find|cannot find|lost|have lost|am looking for|am searching for) "
                         + _DET + r"(?P<x>.+)$")),
    ("where", re.compile(r"^look for " + _DET + r"(?P<x>.+)$")),
)
_NAME_ENDS = frozenset({
    "can", "could", "it", "and", "but", "remember", "please", "is", "are", "was", "you", "i", "do", "does", "did", "that",
    "this", "so", "now", "here", "there", "on", "in", "at", "near", "under", "next", "behind", "beside", "which", "who",
    "where", "when", "okay", "ok", "because", "to", "for", "from", "with", "of", "as", "like", "if", "or", "not", "my",
})
_NOT_THINGS = frozenset({"hand", "hands", "arm", "finger", "best", "way", "problem", "fault", "turn", "idea", "name"})
_NAMED = frozenset({"remember", "guide", "where"})
# Free text that the rules must keep whole, or whose words are exact by design.
_WHOLE = frozenset({"help", "okay", "remind", "reminders", "reminders_off", "forget_all", "forget_yes", "guide_stop"})

_ONLY_FIRST_HEARD = frozenset({"help", "forget", "forget_all", "forget_yes", "reminders_off", "question"})

_MODEL_ACTIONS = frozenset({"set_place", "going", "arrived", "remember", "guide", "where", "around", "read", "seat",
                            "time", "date", "changed", "things", "where_am_i", "repeat", "tutorial"})
_NEEDS_NAME = frozenset({"set_place", "going", "remember", "guide", "where"})
_SYSTEM = """\
You turn what a blind person said to their phone into steps. The words come from
speech recognition and can hold mistakes, repeats and small talk. Answer with JSON only:
{"steps":[{"do":"...","name":"..."}]}
"do" is one of:
set_place (they say which room or place they are in; name = the room)
going (they are leaving for a room; name = the room)
arrived (they reached where they were going)
remember (they show a thing of theirs to be learned; name = the thing)
guide (they want to be led to a thing; name = the thing)
where (they ask where a thing is; name = the thing)
around (what is around them) read (read a text to them) seat (find a seat)
time, date, changed (what changed here), things (where all their things are),
where_am_i, repeat, tutorial (how to use this)
question (any other real question)
unclear (the words make no sense)
"name" is one to three words copied from what they said, without "my" or "the".
A room is never a thing. Leave out small talk. Use question when unsure."""


_SAVES = {"remember", "set_place", "going"}


def _ask_model(text: str) -> str:
    from backend.pipeline import llm_client

    return llm_client.ask(text, system=_SYSTEM, max_tokens=200, temperature=0.0, timeout=MODEL_TIMEOUT_S)


def _tidy(t: str) -> str:
    return _STUTTER.sub(r"\1", " ".join(_FILLER.sub(" ", t).split()))


def _name(raw: str) -> str:
    kept: list[str] = []
    for word in raw.split():
        if word in _NAME_ENDS:
            break
        kept.append(word)
    return " ".join(kept) if len(kept) <= MAX_NAME_WORDS and kept[-1:] and kept[-1] not in _NOT_THINGS else ""


def _room(raw: str) -> str:
    name = _name(raw)
    return name if name and name.split()[-1] in ROOMS else ""


def is_room(name: str) -> bool:
    return bool(_room(normalise(name)))


def _parts(text: str) -> list[str]:
    sentences = [_tidy(normalise(s)) for s in re.split(r"[.?!;,]+", text)]
    return [p.strip() for s in sentences for p in _NEW_THOUGHT.split(s) if p and p.strip()]


def _one(part: str) -> Intent | None:
    """What one part of a sentence asks for; None when it is only talk."""
    bare = _TAIL.sub("", _LEAD.sub("", part)).strip()
    if not bare:
        return None
    if _HEARD.match(bare):
        return Intent("heard")
    if _ARRIVED.match(bare):
        return Intent("arrived")
    m = _GOING.match(bare)
    if m and _room(m.group("x")):
        return Intent("going", _room(m.group("x")))
    for pattern in _ROOM_FIRST:
        m = pattern.match(bare)
        if m and _room(m.group("x")):
            return Intent("set_place", _room(m.group("x")))
    alone = _JUST_A_ROOM.match(bare)
    if alone and _room(alone.group("x")):
        return Intent("set_place", _room(alone.group("x")))
    if _REMEMBER_IT.match(bare):
        return Intent("remember")
    found = classify(bare)
    if found.kind == "set_place":
        place = _other_place(bare)
        if place:
            return Intent("set_place", place)
        found = Intent("question")
    if found.kind not in _NAMED and found.kind != "question":
        return None if found.kind in _WHOLE else found
    if found.kind in ("guide", "where") and found.arg == "it":
        return found
    if found.kind in _NAMED and _name(found.arg):
        return Intent(found.kind, _name(found.arg))
    m = _THIS_IS_THE.match(bare)
    if m and resolve_classes(_name(m.group("x"))):
        return Intent("remember", _name(m.group("x")))
    for kind, pattern in _MORE:
        m = pattern.match(bare)
        if m and _name(m.group("x")):
            return Intent(kind, _name(m.group("x")))
    return None


def _other_place(bare: str) -> str:
    """"I'm in the pantry": a place this file has no word for."""
    m = _IN_THE.match(bare)
    name = _name(m.group("x")) if m else ""
    return name if name and len(name.split()) <= 2 and not _NOT_PLACES & set(name.split()) else ""


def _join(found: list[Intent]) -> list[Intent]:
    """Repeats said once; "remember it" after "this is my mouse" adds nothing."""
    out: list[Intent] = []
    for i in found:
        if i in out or (i == Intent("remember") and any(o.kind == "remember" for o in out)):
            continue
        out.append(i)
    if len(out) > 1:
        out = [i for i in out if i != Intent("remember")] or out
    return out


def _from_model(text: str) -> list[Intent]:
    try:
        answer = _ask_model(text)
        steps: Any = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])["steps"]
    except Exception:
        logger.debug("The language model gave no steps", exc_info=True)
        return []
    said = set(normalise(text).split())
    out: list[Intent] = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        do, name = str(step.get("do", "")), normalise(str(step.get("name") or ""))
        if do == "unclear" and len(steps) == 1:
            return [Intent("unclear", text.strip())]
        if do not in _MODEL_ACTIONS:
            continue
        if do in _NEEDS_NAME:
            if not name or len(name.split()) > MAX_NAME_WORDS or not set(name.split()) <= said:
                continue
            # Misheard words are often two nouns, and the model then guesses "remember".
            if do in _SAVES and set(_tidy(normalise(text)).split()) <= set(name.split()):
                return [Intent("unclear", text.strip())]
            out.append(Intent(do, name))
        else:
            out.append(Intent(do))
    return _join(out)


def by_rules(text: str) -> list[Intent]:
    """The steps the rules find in what was said; [] when they know none."""
    tidy = _tidy(normalise(text))
    whole = classify(text)
    if whole.kind in ("question", "set_place") or whole.kind in _NAMED:
        again = classify(tidy)
        if again.kind in _WHOLE:
            whole = again
    if whole.kind in _WHOLE or _SPLITTABLE.search(tidy):
        if whole.kind != "question":
            return [whole]
    else:
        found = _join([i for i in map(_one, _parts(text)) if i is not None])
        if found:
            return found
        if whole.kind not in ("question", "set_place") and whole.kind not in _NAMED:
            return [whole]
    if parse_intent(text)[0] is not None:
        return [Intent("question", text.strip())]
    return []


def understand(text: str) -> list[Intent]:
    """The steps in what was said, in order; always at least one."""
    found = by_rules(text)
    if not found and text.strip():
        found = _from_model(text)
    return found or [Intent("question", text.strip())]


def better_heard(first: str, second: str) -> str:
    """Of two hearings of the same words, the one that makes sense. A second
    hearing is a guess with a hint, so it can't start or delete anything serious."""
    if not second or by_rules(first):
        return first
    steps = by_rules(second)
    if not steps or any(s.kind in _ONLY_FIRST_HEARD for s in steps):
        return first
    return second
