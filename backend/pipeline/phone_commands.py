"""What the phone's voice commands do.

No command needs a session: the phone's camera starts a walk by itself, and
without one the answer says to point the camera, never to press a button.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, Optional

from backend.config import VISUAL_SEARCH_MIN_SIM
from backend.pipeline import (
    diary,
    phone_camera,
    reader,
    registry,
    reminders,
    retention,
    speech_log,
    vocabulary,
)
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.auto_walk import UNKNOWN_PLACE
from backend.pipeline.guide import SEAT, Target
from backend.pipeline.intents import Intent, normalise
from backend.pipeline.object_memory import place_phrase
from backend.pipeline.personal_objects import normalise_name
from backend.pipeline.query_engine import QueryEngine, resolve_classes
from backend.pipeline.safety_answers import CANCELLED_SPEECH
from backend.pipeline.safety_monitor import SafetyState
from backend.pipeline.understand import is_room, understand

logger = logging.getLogger(__name__)

clock: Callable[[], float] = time.time

NO_VIEW = "I can't see anything yet. Hold the phone up with the camera facing ahead, then ask again."
NOT_READY = "I'm still starting up. Try again in a minute."
HELP_SPEECH = "Calling for help in 5 seconds. Tap the screen or say stop to cancel."
PRACTICE_SPEECH = ("This is only practice, and nobody is told. A real call counts down like this. "
                   "Tap the screen or say stop to cancel.")
TEACH_FRAMES = 5
TEACH_OVER_S = 2.0

_SIDES = {sp.LEFT: "on your left", sp.AHEAD: "ahead of you", sp.RIGHT: "on your right"}
_CLIENT_ONLY = {
    "sonar_on": "Sonar on.",
    "sonar_off": "Sonar off.",
    "quieter": "Okay, I'll say less.",
    "louder": "Okay, I'll tell you more.",
    # The phone knows what it last said, and how fast.
    "repeat": "",
    "slower": "",
    "faster": "",
    "tutorial": "",
    "shorter": "Okay, short answers. Say, tell me more, for the rest.",
    "longer": "Okay, full answers.",
    "practice_help": PRACTICE_SPEECH,
}

# What "it" means in "where is my cup?", "take me to it".
_last_asked = ""

# The last words heard, for "what did you hear?".
_heard = ""

# A thing of a known kind it could not see when it was shown, until when asking
# again means: learn it anyway.
_not_seen: tuple[str, float] = ("", 0.0)
TEACH_CONFIDENCE = 0.25

# The last page read, for "read everything" and "spell that". Never stored.
_reading: Optional[reader.Reading] = None

# Kinds whose first sentence can stand alone, and the full text of the last one cut.
_SHORTENED = frozenset({"day", "things", "story", "where", "changed", "question"})
_BRIEF_AROUND = 2
_more = ""

CONFIRM_S = 60.0
# What was asked to be forgotten, until when a "yes" counts.
_to_forget: Optional[tuple[str, float]] = None

_query_engine: Optional[QueryEngine] = None


def _engine() -> QueryEngine:
    global _query_engine
    if _query_engine is None:
        _query_engine = QueryEngine()
    return _query_engine


def _context() -> tuple[str, str]:
    """(session id, place) of the walk going on now; place is '' when unknown."""
    walk = registry.auto_walk
    sg = registry.spatial_graph
    if walk is not None:
        sid, place = walk.session_id, walk.place
    else:
        sid = sg.default_session_id() if sg is not None else ""
        place = sg.get_location_name(sid) if sg is not None and sid else ""
    return sid or "", "" if place == UNKNOWN_PLACE else (place or "")


def _them(name: str) -> str:
    return "them" if name.endswith("s") and not name.endswith("ss") else "it"


def _in_place(place: str) -> str:
    return "" if not place or place == UNKNOWN_PLACE else " " + place_phrase(place)


def _personal_sentence(name: str, start: str, now: float) -> Optional[str]:
    personal = registry.personal_objects
    if personal is None or name not in personal.names():
        return None
    seen = personal.last_seen(name)
    if seen is None:
        return ""
    side = _SIDES.get(seen.side, "")
    where = (f" {side}" if side else "") + _in_place(seen.place)
    return f"{start} your {name}{where}, {sp.recency_phrase(seen.ts, now)}."


def _visual_search(phrase: str, now: float) -> Optional[str]:
    index = registry.keyframe_index
    if index is None:
        return None
    try:
        hits = index.search_by_text(phrase, n_results=1)
    except Exception:
        logger.warning("Visual search failed", exc_info=True)
        return None
    if not hits or hits[0].get("distance") is None:
        return None
    if 1.0 - float(hits[0]["distance"]) < VISUAL_SEARCH_MIN_SIM:
        return None
    meta = hits[0].get("metadata") or {}
    where = _in_place(meta.get("location_name", ""))
    when = sp.recency_phrase(float(meta.get("timestamp") or now), now)
    return f"I may have seen something like that{where}, {when}."


def _where(arg: str, sid: str, place: str, now: float) -> str:
    name = normalise_name(arg)
    personal = _personal_sentence(name, "I think I saw", now)
    if personal:
        return personal
    engine = _engine()
    found = engine.find(arg, session_id=sid, location_name=place, include_past=False) if sid else None
    memory = registry.object_memory
    if found is None and memory is not None:
        found = memory.last_seen_text(arg, now)
    if found is None and sid:
        found = engine.find(arg, session_id=sid, location_name=place, include_past=True)
    if found is None:
        found = _visual_search(arg, now)
    if found is not None:
        return found
    if personal == "":
        return f"I haven't seen your {name} since you showed {_them(name)} to me."
    if resolve_classes(arg):
        return f"I haven't seen {sp.with_article(arg)} yet. Try turning slowly so the camera can look around."
    return _show_me(name)


def _show_me(name: str) -> str:
    return (f"I haven't seen your {name} yet. If you show me, I'll look out for {_them(name)}: "
            f"hold {_them(name)} up and say, remember this as my {name}.")


def _room_not_thing(place: str) -> str:
    here = f" You're {place_phrase(place)} now." if place else ""
    return f"I can't lead you to another room yet, only to things in the room you're in.{here}"


def _guide(arg: str, sid: str, place: str, now: float) -> str:
    guide = registry.guide
    if guide is None:
        return NOT_READY
    if arg == "it":
        arg = _last_asked
        if not arg:
            return "Take you to what? Say, for example, take me to my cup."
    if is_room(arg):
        return _room_not_thing(place)
    name = normalise_name(arg)
    personal = registry.personal_objects
    classes = resolve_classes(arg)
    if personal is not None and name in personal.names():
        target = Target(name=f"your {name}", personal=name, classes=tuple(classes))
    elif classes:
        target = Target(name=sp.object_reference(classes[0]), classes=tuple(classes))
    else:
        return _show_me(name)
    in_view = guide.visible(target)
    guide.start(target)
    if in_view:
        return f"Okay, let's go to {target.name}. Walk slowly and keep using your cane."
    known = _personal_sentence(name, "I last saw", now) if target.personal else None
    memory = registry.object_memory
    if not known and target.classes:
        known = memory.last_seen_text(arg, now) if memory is not None else None
        known = known or _engine().find(arg, session_id=sid, location_name=place, include_past=True)
    known = known or f"I can't see {target.name} yet."
    return f"{known} Turn slowly, and I'll tell you when I see {_them(name)}."


def _seat() -> str:
    guide = registry.guide
    if guide is None:
        return NOT_READY
    in_view = guide.visible(SEAT)
    guide.start(SEAT)
    if in_view:
        return "I see a seat that looks empty. Let's go. Walk slowly and keep using your cane."
    return "I can't see an empty seat yet. Turn slowly, and I'll tell you when I see one."


def _story(text: str, arg: str, sid: str, place: str, now: float) -> str:
    memory = registry.object_memory
    name = normalise_name(arg)
    if "usually" in normalise(text):
        where = memory.usual_place(arg) if memory is not None else None
        if where:
            return f"Usually {where}."
        they = "they usually are" if _them(name) == "them" else "it usually is"
        return f"I haven't seen your {name} on enough walks yet to know where {they}."
    found = _personal_sentence(name, "I last saw", now) or None
    if found is None and memory is not None:
        found = memory.last_seen_text(arg, now)
    if found is None and sid:
        found = _engine().find(arg, session_id=sid, location_name=place)
    return found or f"I don't remember seeing your {name}."


def _capture_frames() -> list:
    if phone_camera.phone_source_configured():
        return phone_camera.phone_frames.capture_frames(n=TEACH_FRAMES, over_s=TEACH_OVER_S)
    cam = registry.camera_stream
    frame = cam.latest_frame() if cam is not None else None
    return [] if frame is None else [frame]


def _boxes_of(name: str, frames: list) -> Optional[list]:
    """Where the thing is in each picture; None when no detector knows its kind."""
    classes = set(resolve_classes(name))
    finder = registry.second_look if classes & vocabulary.active() else registry.detector
    if not classes or finder is None:
        return None
    boxes: list = []
    for frame in frames:
        hits = [d for d in finder.detect(frame, confidence=TEACH_CONFIDENCE) if d["class"] in classes]
        boxes.append(max(hits, key=lambda d: d["confidence"])["bbox"] if hits else None)
    return boxes


def _remember(arg: str) -> str:
    global _not_seen
    personal = registry.personal_objects
    if personal is None:
        return NOT_READY
    name = normalise_name(arg)
    frames = _capture_frames()
    if not frames:
        return "I can't see anything. Is the camera on?"
    rgb = [f[:, :, ::-1].copy() for f in frames]
    boxes = _boxes_of(name, frames)
    if boxes is None:
        learned = personal.teach(name, rgb)
    elif any(boxes):
        seen = [(f, b) for f, b in zip(rgb, boxes, strict=True) if b]
        learned = personal.teach(name, [f for f, _ in seen], boxes=[b for _, b in seen])
    elif _not_seen[0] == name and clock() < _not_seen[1]:
        learned = personal.teach(name, rgb)
    else:
        _not_seen = (name, clock() + CONFIRM_S)
        return (f"I can't see your {name} in the picture. Hold the camera about an arm's length away, "
                f"pointing at {_them(name)}, and say again: this is my {name}.")
    _not_seen = ("", 0.0)
    if learned == 0:
        return "I couldn't get a good look. Try again, holding it a little closer."
    return f"Got it. I'll remember your {name}."


def _forget(arg: str) -> str:
    personal = registry.personal_objects
    if personal is None:
        return NOT_READY
    name = normalise_name(arg)
    if personal.forget(name):
        return f"Okay, I've forgotten your {name}."
    return f"I don't know anything called your {name}."


_FORGET_PROMPT = {
    "today": ("That deletes today's walks: where you were and what I saw. The things you taught me stay. "
              "To go ahead, say: yes, forget today."),
    "everything": ("That deletes everything I remember: every walk, every room, and the things you taught me, and your reminders. "
                   "Your emergency contacts stay. To go ahead, say: yes, forget everything."),
}


def _forget_all(what: str, now: float) -> str:
    global _to_forget
    _to_forget = (what, now + CONFIRM_S)
    return _FORGET_PROMPT[what]


def _forget_confirmed(what: str, asked: Optional[tuple[str, float]], now: float) -> str:
    global _reading, _last_asked, _more
    if asked is None or asked[0] != what or now > asked[1]:
        return f"I haven't deleted anything. To delete, first say: forget {what}."
    if registry.spatial_graph is None:
        return NOT_READY
    _stop_guide()
    _reading, _last_asked, _more = None, "", ""
    try:
        retention.forget_since(diary.day_start(now) if what == "today" else None)
    except retention.NotAllForgotten:
        return f"I couldn't delete all of it. Say forget {what} to try again."
    return "Done. I've forgotten today." if what == "today" else "Done. I've forgotten everything."


def _day(days_ago: int, now: float) -> str:
    graph, store = registry.spatial_graph, registry.memory_store
    if graph is None:
        return NOT_READY
    start, end = diary.day_start(now, days_ago), diary.day_start(now, days_ago - 1)
    seen = store.personal_sightings_between(start, end) if store is not None else []
    return diary.day_text(graph.list_sessions(), seen, now, days_ago)


def _things(now: float) -> str:
    personal = registry.personal_objects
    if personal is None:
        return NOT_READY
    return diary.things_text({n: personal.last_seen(n) for n in personal.names()}, now)


def _left_behind(here: str, now: float) -> str:
    personal = registry.personal_objects
    if personal is None:
        return NOT_READY
    return diary.left_behind_text({n: personal.last_seen(n) for n in personal.names()}, here, now)


def _remind(arg: str, now: float) -> str:
    if registry.reminders is None:
        return NOT_READY
    r = reminders.parse(arg, now)
    if r is None:
        return reminders.HOW
    thing, classes = "", ()
    if r.kind == "see":
        name = normalise_name(r.value)
        personal = registry.personal_objects
        if personal is not None and name in personal.names():
            thing, classes = f"your {name}", (name,)
        else:
            classes = tuple(resolve_classes(r.value))
            if not classes:
                return (f"I don't know what the {name} looks like. Hold {_them(name)} up and say, remember this as my "
                        f"{name}, then ask me again. Or give me a time.")
            thing = sp.object_reference(classes[0])
    registry.reminders.add(r, now, classes=classes)
    return f"Okay. {reminders.when_text(r, now, thing)} I'll remind you to {reminders.yours(r.task)}."


def _cancel_reminders(task: str) -> str:
    if registry.reminders is None:
        return NOT_READY
    n = registry.reminders.cancel(task)
    if task:
        return (f"Okay, I've cancelled the reminder to {reminders.yours(task)}." if n
                else f"I have no reminder to {reminders.yours(task)}.")
    return f"Okay, I've cancelled your reminder{'' if n == 1 else 's'}." if n else "You have no reminders."


def _set_place(arg: str, sid: str) -> str:
    walk = registry.auto_walk
    sg = registry.spatial_graph
    if walk is not None:
        walk.set_place(arg, how="told")
    elif sg is not None and sid:
        sg.rename_session(sid, arg)
    else:
        return NO_VIEW
    return f"Okay, you're {place_phrase(arg)}."


def _going(room: str) -> str:
    walk = registry.auto_walk
    if walk is None:
        return NO_VIEW
    walk.leave_for(room)
    return f"When you get there, say: I'm {place_phrase(room)}."


def _okay() -> str:
    monitor = registry.safety_monitor
    if monitor is not None and monitor.state is SafetyState.CONFIRMING and monitor.cancel_external():
        return CANCELLED_SPEECH
    return _stop_guide() or ""


def _stop_guide() -> Optional[str]:
    guide = registry.guide
    return "Okay, stopped." if guide is not None and guide.stop() else None


def read_page(frame_bgr: Any, *, final: bool) -> dict[str, Any]:
    """One photo of something to read: its text, or how to take a better one."""
    global _reading
    lines = reader.read_lines(frame_bgr)
    hint = reader.framing(lines)
    if hint and not final:
        return {"done": False, "speech": hint}
    if not lines:
        return {"done": True, "speech": "I couldn't find any writing. Try more light, then ask me again."}
    _reading = reader.summarise(lines)
    return {"done": True, "speech": f"{'I could only see part of it. ' if hint else ''}{_reading.speech}"}


def _spell(text: str) -> str:
    return ", ".join("space" if c.isspace() else c.upper() for c in text) + "."




def _speech(intent: Intent, text: str, now: float, spoken: bool = False) -> tuple[str, Optional[str]]:
    global _last_asked, _to_forget
    kind, arg = intent.kind, intent.arg
    asked, _to_forget = _to_forget, None
    if kind == "forget_all":
        return _forget_all(arg, now), None
    if kind == "forget_yes":
        return _forget_confirmed(arg, asked, now), None
    if kind == "day":
        return _day(int(arg), now), None
    if kind == "time":
        return f"It's {reminders.clock_text(now)}.", None
    if kind == "date":
        t = time.localtime(now)
        return f"It's {time.strftime('%A, %B', t)} {t.tm_mday}.", None
    if kind == "remind":
        return _remind(arg, now), None
    if kind == "reminders":
        items = registry.reminders.all() if registry.reminders is not None else []
        return reminders.list_text(items, now), None
    if kind == "reminders_off":
        return _cancel_reminders(arg), None
    if kind == "things":
        return _things(now), None
    if kind == "help":
        return HELP_SPEECH, "help_countdown"
    if kind in _CLIENT_ONLY:
        return _CLIENT_ONLY[kind], kind
    if kind == "okay":
        return _okay(), None
    if kind == "read":
        return "Hold it flat in front of the camera.", "read"
    if kind in ("read_all", "spell"):
        if _reading is None:
            return "I haven't read anything yet. Say, read this to me.", None
        return (_reading.full if kind == "read_all" else _spell(_reading.spell)), None
    if kind == "guide_stop":
        return _stop_guide() or "I'm not guiding you anywhere right now.", None
    if kind == "heard":
        return (f"I heard: {_heard}." if _heard else "I haven't heard anything yet."), None
    if kind == "unclear":
        return (f"I heard: {arg}. I didn't understand that. "
                "Try, for example: this is my cup. Or: take me to my cup."), None
    if kind == "remember" and not arg:
        return "What is it? Say, for example: this is my cup.", None
    if kind == "remember":
        # Said aloud, the object may not be in view yet: the phone gives time
        # to show it, then sends the typed command that takes the pictures.
        name = normalise_name(arg)
        show = f"Point the camera at your {name}, about an arm's length away."
        return (show, "teach") if spoken else (_remember(arg), None)
    if kind == "forget":
        return _forget(arg), None
    sid, place = _context()
    if kind == "left_behind":
        return _left_behind(place, now), None
    if kind == "where_am_i":
        if place:
            return f"You're {place_phrase(place)}.", None
        return "I'm not sure yet. Where are you? Say, for example, I'm in the kitchen.", "ask_place"
    if kind == "set_place":
        return _set_place(arg, sid), None
    if kind == "going":
        return _going(arg), None
    if kind == "arrived":
        walk = registry.auto_walk
        room = walk.arrive() if walk is not None else ""
        if room:
            return f"Okay, you're {place_phrase(room)}.", None
        return "Where are you? Say, for example, I'm in the kitchen.", "ask_place"
    if kind == "where" and is_room(arg):
        return _room_not_thing(place), None
    if kind in ("where", "story"):
        _last_asked = arg
    if kind == "where":
        return _where(arg, sid, place, now), None
    if kind == "story":
        return _story(text, arg, sid, place, now), None
    if kind == "changed":
        walk = registry.auto_walk
        return (walk.what_changed() if walk is not None else NO_VIEW), None
    if not sid:
        return NO_VIEW, None
    if kind == "guide":
        return _guide(arg, sid, place, now), None
    if kind == "seat":
        return _seat(), None
    if kind == "around":
        return _engine().describe_surroundings(sid), None
    return _engine().answer_detailed(text, session_id=sid, location_name=place)["answer"], None


def _in_brief(kind: str, speech: str) -> str:
    """The short answer; what it leaves out waits for "tell me more"."""
    global _more
    if kind == "around":
        sid = _context()[0]
        if not sid:
            return speech
        short = _engine().describe_surroundings(sid, limit=_BRIEF_AROUND)
    elif kind in _SHORTENED:
        short = re.split(r"(?<=[.!?])\s+", speech, maxsplit=1)[0]
    else:
        return speech
    _more = speech if short != speech else ""
    return short


def run_command(text: str, *, spoken: bool = False, brief: bool = False,
                audio: bytes = b"", mime: str = "") -> dict[str, Any]:
    global _more, _heard
    steps = understand(text)
    first = steps[0]
    if first.kind != "heard":
        _heard = text.strip().rstrip(".")
    if first.kind == "more":
        speech, action = _more or "That was all of it.", None
        _more = ""
    else:
        speech, action, first = _run(steps, text, spoken)
        _more = ""
        if brief and len(steps) == 1:
            speech = _in_brief(first.kind, speech)
    if spoken:
        speech_log.keep(text, [f"{s.kind} {s.arg}".strip() for s in steps], speech, audio, mime)
    return {"transcription": text, "intent": first.kind, "arg": first.arg,
            "speech": speech, "client_action": action}


def _run(steps: list[Intent], text: str, spoken: bool) -> tuple[str, Optional[str], Intent]:
    """Every step in order. The phone does one thing at a time, so whatever
    comes after the first step it must act on is asked for again."""
    said: list[str] = []
    action, main, later = None, steps[0], []
    for step in steps:
        if action is not None:
            later.append(step)
            continue
        speech, action = _speech(step, text if len(steps) == 1 else f"{step.kind} {step.arg}", clock(), spoken)
        if speech:
            said.append(speech)
        if action is not None:
            main = step
    if later:
        what = f"about your {later[0].arg}" if later[0].kind == "remember" else "the rest"
        said.append(f"After that, tell me {what} again.")
    return " ".join(said), action, main
