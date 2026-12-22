"""What a spoken command means.

Rules, not a language model: the phone needs an answer in well under a
second, offline, and the same words must always do the same thing. Help is
matched only when the whole utterance is a call for help, so "help me find
my keys" is a search and can never start an alert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CONTRACTIONS = {
    "what's": "what is", "where's": "where is", "i'm": "i am", "it's": "it is",
    "i've": "i have", "that's": "that is", "who's": "who is", "there's": "there is",
}
_HELP = frozenset({
    "help", "help me", "call for help", "i need help", "get help", "emergency",
    "please help", "help please", "help me please", "please help me",
})
# Being hurt, as the whole utterance: "I fell asleep" must not start an alert.
_HURT = re.compile(r"^(?:(?:please )?help(?: me)? )?(?:i (?:have )?(?:fallen|fell)(?: (?:down|over))?(?: and i (?:cant|can not|cannot) get up)?"
                   r"|i (?:have )?had a fall|i (?:cant|can not|cannot) get up|i am (?:hurt|injured|in (?:pain|danger|trouble))"
                   r"|(?:please )?call (?:an ambulance|for an ambulance)|(?:somebody|someone|anybody) help(?: me)?)(?: please)?$")
_OKAY = frozenset({
    "i am okay", "i am ok", "i am fine", "i am alright", "i am all right",
    "stop", "cancel", "okay", "ok", "never mind", "nevermind",
})
_SONAR_ON = frozenset({"sonar on", "start sonar", "turn on sonar", "turn on the sonar",
                       "turn sonar on", "turn the sonar on", "sonar"})
_SONAR_OFF = frozenset({"sonar off", "stop sonar", "stop the sonar", "turn off sonar",
                        "turn off the sonar", "turn sonar off", "turn the sonar off", "no sonar"})
_QUIETER = ("be quiet", "quieter", "less talking", "talk less", "stop talking")
_LOUDER = ("talk more", "you can talk", "talk again", "start talking")
_CHANGED = ("what changed", "what has changed", "what is different", "anything new",
            "anything changed", "what is new", "has anything changed")
_AROUND = ("what is around me", "what is around", "what do you see", "what can you see",
           "what is in front of me", "what is ahead", "look around", "describe")
_WHERE_AM_I = frozenset({"where am i", "where am i now", "what room is this",
                         "which room am i in", "what room am i in"})

_GUIDE_STOP = frozenset({"stop guiding", "stop guiding me", "stop the guide", "stop directions"})

_SEAT = re.compile(
    r"^(?:(?:find|show|take|guide|lead|bring|walk)(?: me)?(?: to)?|is there|are there|i need|look for) "
    r"(?:(?:a|an|the|any|some) )?(?:(?:empty|free) (?:seats?|chairs?)|seats?|(?:place|somewhere) to sit(?: down)?)"
    r"(?: here| free| empty)?$"
    r"|^where can i sit(?: down)?$|^i (?:need|want) to sit(?: down)?$")

_VOICE = {
    "repeat": frozenset({"repeat", "repeat that", "say that again", "say it again", "again", "what did you say", "pardon"}),
    "slower": frozenset({"slower", "speak slower", "speak more slowly", "speak slowly", "slow down", "talk slower"}),
    "faster": frozenset({"faster", "speak faster", "talk faster", "speed up", "speak more quickly"}),
    "shorter": frozenset({"shorter", "shorter answers", "short answers", "give me short answers", "less detail",
                          "speak shorter", "be brief"}),
    "longer": frozenset({"longer", "longer answers", "full answers", "give me full answers"}),
    "more": frozenset({"more", "more detail", "say more", "tell me more", "tell me the rest",
                       "give me more detail", "more details"}),
    "practice_help": frozenset({"practice help", "practise help", "practice calling for help",
                                "practise calling for help"}),
    "time": frozenset({"what time is it", "what is the time", "tell me the time"}),
    "date": frozenset({"what day is it", "what day is it today", "what is the date", "what is the date today",
                       "what is today", "what is todays date"}),
    "tutorial": frozenset({"teach me", "teach me how to use this", "tutorial", "start the tutorial", "how do i use this",
                           "how do i use you", "how does this work", "how do you work", "what can i say",
                           "what can i ask", "what can you do"}),
}

_DAY = re.compile(r"^(?:what did i do|where (?:have i been|was i|did i go)|how was my day)(?: (?P<day>today|yesterday))?$")
_THINGS = re.compile(r"^where (?:are|is) (?:all )?my (?:things|stuff|belongings)$")
_LEFT_BEHIND = re.compile(r"^(?:did|have|am) i (?:leave|left|leaving|forget|forgotten|forgetting) (?:anything|something)"
                          r"(?: behind)?$")
_FORGET_ALL = re.compile(r"^(?P<yes>yes )?(?:forget|delete|erase) (?:about )?(?P<x>today|everything)(?: you know)?$")

_REMIND = re.compile(r"^remind me (?:to |about )?(?P<x>.+)$")
_WHEN_FIRST = re.compile(r"^(?P<when>(?:at|in|when|tomorrow|tonight|every|next time|the next time) .+?),? remind me "
                         r"(?:to |about )?(?P<x>.+)$")
_REMINDERS = re.compile(r"^(?:what are my reminders|(?:do i have|are there) any reminders|(?:list|tell me|read) my reminders"
                        r"|my reminders)$")
_REMINDERS_OFF = re.compile(r"^(?:cancel|delete|forget|remove|clear) (?:(?:all )?(?:of )?(?:my |the )?reminders?"
                            r"|(?:my |the )?reminder to (?P<x>.+))$")

_READ_ALL = frozenset({"read everything", "read it all", "read all of it", "read the whole thing",
                       "read the rest", "read it again", "read that again"})
_READ = re.compile(
    r"^(?:read (?:this|it|that)(?: to me)?"
    r"|read (?:me )?(?:this|the|my) (?:\w+ )?(?:letter|mail|page|paper|label|box|bottle|packet|sign|menu|text|bill|book)"
    r"|what (?:does (?:this|it|that) say|is written(?: here| on (?:this|it))?))$")
_SPELL = re.compile(r"^spell (?:that|it|the name|this)$")

_OBJ = r"(?:my |the |a |an |our )?(?P<x>.+)"
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("remember", re.compile(r"^remember (?:this|that|it) as " + _OBJ + "$")),
    ("remember", re.compile(r"^(?:this|that) is my (?P<x>.+)$")),
    ("remember", re.compile(r"^these are my (?P<x>.+)$")),
    ("forget", re.compile(r"^forget (?:about )?" + _OBJ + "$")),
    ("guide", re.compile(r"^(?:take|guide|lead|bring|walk) me (?:over )?to " + _OBJ + "$")),
    ("guide", re.compile(r"^i (?:want|need) to (?:go|get) to (?:my|the) (?P<x>.+)$")),
    ("guide", re.compile(r"^how do i get to " + _OBJ + "$")),
    ("guide", re.compile(r"^(?:take|guide|lead|bring|walk) me (?P<x>there)$")),
    ("story", re.compile(r"^when did i (?:last )?see " + _OBJ + "$")),
    ("story", re.compile(r"^when was " + _OBJ + r" last seen$")),
    ("story", re.compile(r"^where do i usually (?:leave|keep|put) " + _OBJ + "$")),
    ("set_place", re.compile(r"^(?:i am|we are) (?:in|at) " + _OBJ + "$")),
    ("set_place", re.compile(r"^this is the (?P<x>.+)$")),
    ("where", re.compile(r"^where (?:is|are) " + _OBJ + "$")),
    ("where", re.compile(r"^where did i (?:leave|put) " + _OBJ + "$")),
    ("where", re.compile(r"^have you seen " + _OBJ + "$")),
    ("where", re.compile(r"^(?:can you )?(?:help me )?(?:find|locate) (?:me )?" + _OBJ + "$")),
]
_TRAILING = re.compile(r"(?: please| for me| now)+$")
_LEADING = re.compile(r"^(?:hey |okay |ok |so |please |can you |could you )+")


@dataclass(frozen=True)
class Intent:
    kind: str
    arg: str = ""


def normalise(text: str) -> str:
    t = text.lower().replace("\u2019", "'")
    t = re.sub(r"[^\w\s']", " ", t)
    words = [_CONTRACTIONS.get(w, w) for w in t.split()]
    return " ".join(words).replace("'", "")


def _strip_fillers(t: str) -> str:
    return _TRAILING.sub("", _LEADING.sub("", t)).strip()


def classify(text: str) -> Intent:
    t = normalise(text)
    if t in _HELP or _HURT.match(t):
        return Intent("help")
    if t in _OKAY:
        return Intent("okay")
    bare = _strip_fillers(t)
    if bare in _SONAR_OFF:
        return Intent("sonar_off")
    if bare in _SONAR_ON:
        return Intent("sonar_on")
    if bare in _GUIDE_STOP:
        return Intent("guide_stop")
    if bare in _WHERE_AM_I:
        return Intent("where_am_i")
    for kind, phrases in _VOICE.items():
        if bare in phrases or t in phrases:
            return Intent(kind)
    m = _FORGET_ALL.match(t) or _FORGET_ALL.match(bare)
    if m:
        return Intent("forget_yes" if m.group("yes") else "forget_all", m.group("x"))
    if _SEAT.match(bare):
        return Intent("seat")
    m = _DAY.match(bare)
    if m:
        return Intent("day", "1" if m.group("day") == "yesterday" else "0")
    if _THINGS.match(bare):
        return Intent("things")
    m = _REMIND.match(bare)
    if m:
        return Intent("remind", m.group("x"))
    m = _WHEN_FIRST.match(bare)
    if m:
        return Intent("remind", f"{m.group('x')} {m.group('when')}")
    if _REMINDERS.match(bare):
        return Intent("reminders")
    m = _REMINDERS_OFF.match(bare)
    if m:
        return Intent("reminders_off", m.group("x") or "")
    if _LEFT_BEHIND.match(bare):
        return Intent("left_behind")
    if bare in _READ_ALL:
        return Intent("read_all")
    if _READ.match(bare):
        return Intent("read")
    if _SPELL.match(bare):
        return Intent("spell")
    if any(bare.startswith(p) for p in _QUIETER):
        return Intent("quieter")
    if any(bare.startswith(p) for p in _LOUDER):
        return Intent("louder")
    for kind, pattern in _PATTERNS:
        m = pattern.match(bare) or pattern.match(t)
        if m:
            arg = _strip_fillers(m.group("x"))
            if kind == "guide" and arg in ("there", "them"):
                arg = "it"
            if arg:
                return Intent(kind, arg)
    if any(p in bare for p in _CHANGED):
        return Intent("changed")
    if any(bare.startswith(p) for p in _AROUND):
        return Intent("around")
    return Intent("question", text.strip())
