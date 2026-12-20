"""Query engine — answers the user's questions about their surroundings.

Two paths:

* **Memory fast path.** "Where is my cup?", "where did I leave my phone?",
  "what's around me?" are answered straight from the spatial graph (and the
  live camera, when it is running) with fixed sentence templates. No LLM
  call, so the answer is quick and works offline.
* **LLM path.** Anything else goes to the LLM with a compact context block
  ("cup: 2 o'clock, within reach, seen 40 s ago, near laptop"). If the LLM
  fails or is too slow, the engine falls back to the best memory answer
  instead of erroring.

:meth:`QueryEngine.answer_detailed` reports which path produced the answer
(``"memory"`` or ``"llm"``) so the UI can show it.
"""

from __future__ import annotations

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable, Optional

from backend.config import DETECTION_CLASSES, object_category
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.llm_client import ask as llm_ask
from backend.pipeline.temporal_diff import TemporalDiff

logger = logging.getLogger("aerograph.query_engine")

# How long to wait for the LLM before answering from memory instead. Voice
# users are waiting in silence, so this is deliberately short.
LLM_TIMEOUT_S: float = float(os.getenv("AEROGRAPH_LLM_TIMEOUT_S", "8"))

# A live camera snapshot older than this is not "what I see right now".
LIVE_MAX_AGE_S = 5.0

# Things listed in a "what's around me" answer before saying "and N more".
_AROUND_MAX_ITEMS = 4

SOURCE_MEMORY = "memory"
SOURCE_LLM = "llm"

INTENT_WHERE = "where"
INTENT_AROUND = "around"

_NO_SESSION = "No active session. Please start a session first."
_OFFLINE_PREFIX = "I'm offline right now, so this is from memory. "

# Shared worker so a hung LLM request never blocks the request thread for
# longer than LLM_TIMEOUT_S. Two workers is plenty for a single user.
_llm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="llm")


# ---------------------------------------------------------------------------
# Question understanding
# ---------------------------------------------------------------------------

# Everyday words mapped to detector class names. A word may map to several
# classes ("bag"); the most recently seen one wins.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "phone": ("cell phone",), "mobile": ("cell phone",), "cellphone": ("cell phone",),
    "smartphone": ("cell phone",), "iphone": ("cell phone",), "mobile phone": ("cell phone",),
    "table": ("dining table",), "kitchen table": ("dining table",), "desk": ("dining table",),
    "sofa": ("couch",), "settee": ("couch",),
    "television": ("tv",), "telly": ("tv",), "tv": ("tv",),
    "fridge": ("refrigerator",),
    "mug": ("cup",), "coffee cup": ("cup",), "glass": ("cup",), "coffee": ("cup",),
    "tea": ("cup",),
    "bag": ("handbag", "backpack", "suitcase"), "purse": ("handbag",),
    "rucksack": ("backpack",), "school bag": ("backpack",), "luggage": ("suitcase",),
    "computer": ("laptop",), "notebook": ("laptop",), "macbook": ("laptop",),
    "remote control": ("remote",), "tv remote": ("remote",), "controller": ("remote",),
    "plant": ("potted plant",), "flower pot": ("potted plant",), "flowers": ("potted plant", "vase"),
    "bike": ("bicycle",), "motorbike": ("motorcycle",),
    "seat": ("chair", "bench", "couch"),
    "water": ("bottle",), "water bottle": ("bottle",),
    "toilet": ("toilet",), "loo": ("toilet",), "bathroom": ("toilet",),
    "teddy": ("teddy bear",), "toy": ("teddy bear",),
    "someone": ("person",), "somebody": ("person",), "anyone": ("person",),
    "anybody": ("person",), "man": ("person",), "woman": ("person",),
    "people": ("person",), "child": ("person",), "kid": ("person",),
}

_PRONOUNS = frozenset({"it", "them", "that", "this", "those", "these", "one", "thing", "stuff"})

_LEADING_WORDS = re.compile(
    r"^(?:(?:my|the|a|an|our|your|his|her|their|any|some|that|this)\s+)+", re.I
)
_TRAILING_WORDS = re.compile(
    r"(?:\s+(?:now|right now|again|today|please|at|then|last|anywhere|around here|here))+$",
    re.I,
)

_WHERE_RE = re.compile(
    r"""(?:^|\b)(?:
        where(?:'s|s|\s+is|\s+are|\s+was|\s+were|\s+do\s+i\s+find|\s+can\s+i\s+find
              |\s+did\s+i\s+(?:leave|put|place|drop|set)
              |\s+have\s+i\s+(?:left|put|placed|dropped))?
      | find | locate | look\s+for
      | have\s+you\s+seen | did\s+you\s+see | do\s+you\s+see | can\s+you\s+see
      | is\s+there
    )\s+(?P<obj>[a-z][a-z' -]*?)\s*[?.!]*$""",
    re.I | re.X,
)

_AROUND_RE = re.compile(
    r"""\b(?:
        what(?:'s|s|\s+is|\s+are)?\s+(?:things\s+)?(?:around|near|nearby|in\s+front\s+of|ahead\s+of|close\s+to)\s+(?:me|us)
      | what(?:'s|s|\s+is)\s+(?:around|nearby|here|in\s+(?:the|this)\s+room|in\s+front)
      | what\s+(?:do|can)\s+you\s+see
      | what\s+(?:do|can)\s+i\s+see
      | describe\s+(?:the\s+room|my\s+surroundings|the\s+scene|what\s+you\s+see|what's\s+around)
      | look\s+around
      | is\s+there\s+(?:anything|something)
      | where\s+am\s+i
    )\b""",
    re.I | re.X,
)


_KNOWN_CLASSES = frozenset(DETECTION_CLASSES)


def _singular(word: str) -> str:
    irregular = {"people": "person", "knives": "knife", "mice": "mouse", "children": "child"}
    if word in irregular:
        return irregular[word]
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "xes", "sses", "uses")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def resolve_classes(phrase: str) -> list[str]:
    """Map a user's words for an object to detector class names.

    Tries the whole phrase, its singular, then its last two words and last
    word, so "my red coffee mugs" resolves to ``["cup"]``.
    """
    classes = _KNOWN_CLASSES
    words = re.sub(r"[^a-z' -]", " ", phrase.lower()).split()
    candidates: list[str] = []
    for n in (len(words), 2, 1):
        if n <= 0 or n > len(words):
            continue
        tail = words[-n:]
        candidates.append(" ".join(tail))
        candidates.append(" ".join(tail[:-1] + [_singular(tail[-1])]))
    for cand in candidates:
        if cand in SYNONYMS:
            return list(SYNONYMS[cand])
        if cand in classes:
            return [cand]
    return []


def parse_intent(question: str) -> tuple[Optional[str], str]:
    """Return ``(intent, object phrase)`` for the fast path, or ``(None, "")``."""
    q = " ".join(question.strip().lower().replace("’", "'").split())
    if _AROUND_RE.search(q):
        return INTENT_AROUND, ""
    m = _WHERE_RE.search(q)
    if m:
        obj = _TRAILING_WORDS.sub("", _LEADING_WORDS.sub("", m.group("obj").strip()))
        obj = obj.strip(" '-")
        # Long phrases that name no known object are usually not "where is
        # <thing>" questions at all; leave those to the LLM.
        if obj and obj not in _PRONOUNS and (resolve_classes(obj) or len(obj.split()) <= 3):
            return INTENT_WHERE, obj
    return None, ""


def _mentioned_classes(question: str) -> list[str]:
    """Classes named anywhere in a free-form question (for offline fallback)."""
    words = re.sub(r"[^a-z' -]", " ", question.lower()).split()
    for n in (2, 1):
        for i in range(len(words) - n + 1):
            found = resolve_classes(" ".join(words[i:i + n]))
            if found:
                return found
    return []


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class QueryEngine:
    """Answer questions from spatial memory, with the LLM for open questions."""

    def __init__(
        self,
        spatial_graph: Any = None,
        *,
        live_snapshot: Optional[Callable[[], Optional[dict]]] = None,
        llm_timeout_s: float = LLM_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """All arguments are optional; defaults use the shared registry.

        ``live_snapshot`` returns the latest camera snapshot (the shape of
        ``CameraStream.get_live_snapshot()``) or ``None``.
        """
        self._sg = spatial_graph
        self._live_snapshot = live_snapshot
        self._llm_timeout_s = llm_timeout_s
        self._clock = clock
        self._diff_engine: Optional[TemporalDiff] = None

    # -- dependencies -------------------------------------------------------
    @property
    def spatial_graph(self) -> Any:
        if self._sg is not None:
            return self._sg
        from backend.pipeline import registry

        return registry.spatial_graph

    @property
    def diff_engine(self) -> TemporalDiff:
        if self._diff_engine is None:
            self._diff_engine = TemporalDiff(self.spatial_graph)
        return self._diff_engine

    def _get_live_snapshot(self) -> Optional[dict]:
        try:
            if self._live_snapshot is not None:
                return self._live_snapshot()
            from backend.pipeline import registry

            cam = registry.camera_stream
            return cam.get_live_snapshot() if cam is not None else None
        except Exception:
            logger.debug("Live snapshot unavailable", exc_info=True)
            return None

    # -- public API ---------------------------------------------------------
    def answer(
        self,
        question: str,
        *,
        session_id: str = "",
        location_name: str = "",
    ) -> str:
        """Answer a text question and return the sentence to speak."""
        return self.answer_detailed(
            question, session_id=session_id, location_name=location_name
        )["answer"]

    def answer_detailed(
        self,
        question: str,
        *,
        session_id: str = "",
        location_name: str = "",
    ) -> dict[str, Any]:
        """Answer a question and report how.

        Returns ``{"answer": str, "source": "memory" | "llm",
        "intent": "where" | "around" | None}``.
        """
        if not session_id:
            return {"answer": _NO_SESSION, "source": SOURCE_MEMORY, "intent": None}

        intent, obj = parse_intent(question)
        if intent == INTENT_AROUND:
            return self._memory(self.describe_surroundings(session_id), intent)
        if intent == INTENT_WHERE:
            return self._memory(
                self.locate(obj, session_id=session_id, location_name=location_name),
                intent,
            )

        context = self._build_context(session_id, location_name, question)
        logger.debug("Query context:\n%s", context[:500])
        try:
            future = _llm_pool.submit(llm_ask, question, context=context)
            text = (future.result(timeout=self._llm_timeout_s) or "").strip()
            if text:
                return {"answer": text, "source": SOURCE_LLM, "intent": None}
            logger.warning("LLM returned an empty answer; answering from memory")
        except FutureTimeout:
            logger.warning("LLM timed out after %.1fs; answering from memory", self._llm_timeout_s)
        except Exception:
            logger.warning("LLM failed; answering from memory", exc_info=True)

        return self._memory(
            _OFFLINE_PREFIX + self._fallback_answer(question, session_id, location_name),
            None,
        )

    # -- memory answers -----------------------------------------------------
    @staticmethod
    def _memory(answer: str, intent: Optional[str]) -> dict[str, Any]:
        return {"answer": answer, "source": SOURCE_MEMORY, "intent": intent}

    def _fallback_answer(self, question: str, session_id: str, location_name: str) -> str:
        classes = _mentioned_classes(question)
        if classes:
            return self._locate_classes(classes, classes[0], session_id, location_name)
        return self.describe_surroundings(session_id)

    def locate(self, phrase: str, *, session_id: str, location_name: str = "") -> str:
        """Answer "where is <phrase>" from memory."""
        classes = resolve_classes(phrase)
        if not classes:
            return (
                f"I can't recognise {phrase} yet. I can find everyday things "
                "like cups, phones, bags, chairs and laptops."
            )
        return self._locate_classes(classes, phrase, session_id, location_name)

    def _locate_classes(
        self,
        classes: list[str],
        phrase: str,
        session_id: str,
        location_name: str,
    ) -> str:
        now = self._clock()
        sg = self.spatial_graph

        live = self._fresh_live_snapshot(now, session_id)
        if live is not None:
            hits = [d for d in live["detections"] if d.get("class") in classes]
            if hits:
                best = max(hits, key=lambda d: sp.apparent_size(
                    d.get("bbox", [0, 0, 0, 0]), d.get("frame_w"), d.get("frame_h")))
                pos = sp.position_of(best)
                subject = self._subject(best["class"])
                return sp.capitalize_first(
                    f"{subject} {sp.verb_be(best['class'])} at {pos['clock']} o'clock, "
                    f"{sp.distance_phrase(pos['distance'])}."
                )

        objects = [o for o in sg.get_objects(session_id) if o.get("class") in classes]
        if objects:
            obj = max(objects, key=lambda o: o.get("last_seen", 0.0))
            return self._describe_sighting(obj, now)

        if classes[0] == "person":
            return "I haven't seen anyone during this visit."

        earlier = self._find_in_past_sessions(classes, session_id, location_name)
        if earlier is not None:
            summary, obj = earlier
            cls = obj["class"]
            when = sp.recency_phrase(obj.get("last_seen", summary.get("started_at", now)), now)
            place = summary.get("location_name")
            here = bool(location_name) and place == location_name
            where = "here" if here or not place else f"in the {place}"
            text = (
                f"I haven't seen {self._subject(cls)} during this visit. "
                f"I last saw it {where} {when}"
            )
            near = self._near_phrase(obj)
            if near:
                text += f", {near}"
            return text + "."

        noun = sp.spoken_name(classes[0]) if len(classes) == 1 else phrase
        return (
            f"I haven't seen {sp.with_article(noun)} yet. "
            "Try turning slowly so the camera can look around."
        )

    def _describe_sighting(self, obj: dict[str, Any], now: float) -> str:
        cls = obj["class"]
        pos = sp.position_of(obj)
        where = f"at {pos['clock']} o'clock, {sp.distance_phrase(pos['distance'])}"
        near = self._near_phrase(obj)
        age = now - obj.get("last_seen", now)
        subject = self._subject(cls)
        if age < 10:
            text = f"{subject} {sp.verb_be(cls)} {where}"
            if near:
                text += f", {near}"
            return sp.capitalize_first(text + ".")
        when = sp.recency_phrase(obj["last_seen"], now)
        text = f"I saw {subject} {when}"
        if near:
            text += f", {near}"
        text += f". It was {where}"
        if age >= 120:
            text += ", from where you were facing then"
        return text + "."

    def _find_in_past_sessions(
        self,
        classes: list[str],
        session_id: str,
        location_name: str,
        limit: int = 20,
    ) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
        """Most recent earlier session (same location first) that saw one of ``classes``."""
        sg = self.spatial_graph
        sessions = [s for s in sg.list_sessions() if s["session_id"] != session_id]
        sessions.sort(
            key=lambda s: (
                bool(location_name) and s.get("location_name") == location_name,
                s.get("started_at", 0.0),
            ),
            reverse=True,
        )
        for summary in sessions[:limit]:
            objs = [o for o in sg.get_objects(summary["session_id"]) if o.get("class") in classes]
            if objs:
                return summary, max(objs, key=lambda o: o.get("last_seen", 0.0))
        return None

    def describe_surroundings(self, session_id: str) -> str:
        """Answer "what's around me": live view if fresh, else this visit's memory."""
        now = self._clock()
        live = self._fresh_live_snapshot(now, session_id)
        if live is not None and live["detections"]:
            return self._describe_live(live["detections"])

        objects = self.spatial_graph.get_objects(session_id)
        if not objects:
            if live is not None:
                return "I don't see anything I recognise right now. Try turning slowly."
            return "I haven't recognised anything yet. Try turning slowly so the camera can look around."

        names = [sp.with_article(sp.spoken_name(o["class"])) for o in objects[:_AROUND_MAX_ITEMS]]
        rest = len(objects) - len(names)
        if rest > 0:
            names.append(f"{rest} other {'thing' if rest == 1 else 'things'}")
        lead = "I don't have a live view right now. " if live is None else "I don't see anything right now. "
        latest = objects[0]
        return (
            f"{lead}During this visit I've seen {sp.join_and(names)}. "
            f"The most recent was the {sp.spoken_name(latest['class'])}, "
            f"{sp.recency_phrase(latest['last_seen'], now)}."
        )

    @staticmethod
    def _describe_live(detections: list[dict[str, Any]]) -> str:
        groups: dict[str, list[dict[str, Any]]] = {}
        for d in detections:
            groups.setdefault(d["class"], []).append(d)
        items = []
        for cls, dets in groups.items():
            closest = max(dets, key=lambda d: sp.apparent_size(
                d.get("bbox", [0, 0, 0, 0]), d.get("frame_w"), d.get("frame_h")))
            pos = sp.position_of(closest)
            left_to_right = (pos["clock"] + 2) % 12 - 2  # 10 o'clock -> -2 ... 2 -> +2
            items.append((sp.band_rank(pos["distance"]), left_to_right, cls, len(dets), pos))
        # Closest first, then left to right.
        items.sort(key=lambda it: (it[0], it[1]))
        phrases = []
        for _, _, cls, count, pos in items[:_AROUND_MAX_ITEMS]:
            what = "someone" if cls == "person" and count == 1 else sp.count_phrase(sp.spoken_name(cls), count)
            phrases.append(f"{what} {pos['phrase']}")
        rest = len(items) - len(phrases)
        if rest > 0:
            phrases.append(f"{rest} other {'thing' if rest == 1 else 'things'}")
        return f"I can see {sp.join_and(phrases)}."

    def _fresh_live_snapshot(self, now: float, session_id: str) -> Optional[dict]:
        """The live snapshot if it is recent and belongs to this session."""
        snap = self._get_live_snapshot()
        if not snap:
            return None
        if now - float(snap.get("timestamp") or 0.0) > LIVE_MAX_AGE_S:
            return None
        bound = snap.get("session_id") or ""
        if bound and bound != session_id:
            return None
        frame_h, frame_w = (snap.get("frame_shape") or [480, 640])[:2]
        dets = [
            {**d, "frame_w": d.get("frame_w") or frame_w, "frame_h": d.get("frame_h") or frame_h}
            for d in snap.get("detections") or []
            if d.get("class")
        ]
        return {**snap, "detections": dets}

    @staticmethod
    def _subject(cls: str) -> str:
        return "someone" if cls == "person" else sp.object_reference(cls)

    @staticmethod
    def _near_phrase(obj: dict[str, Any]) -> str:
        neighbours = [c for c in obj.get("co_occurred_with", []) if c != "person"][:2]
        if not neighbours:
            return ""
        return f"near the {sp.join_and(sp.names_list(neighbours))}"

    # -- LLM context --------------------------------------------------------
    def _build_context(
        self,
        session_id: str,
        location_name: str = "",
        question: str = "",
    ) -> str:
        """Gather the spatial memory relevant to a question for the LLM."""
        sg = self.spatial_graph
        now = self._clock()
        parts: list[str] = []

        current = sg.get_manifest(session_id)
        objects = sg.get_objects(session_id) if current else []
        if objects:
            lines = [self.context_line(o, now) for o in objects]
            parts.append(
                "Objects seen this visit (directions are clock positions relative "
                "to where the camera faced when the object was last seen; distances "
                "are rough):\n" + "\n".join(lines)
            )

        if location_name:
            try:
                result = self.diff_engine.compare_by_location(location_name, session_id)
                if result:
                    changed = [c for c in result["changes"] if c["status"] != "unchanged"]
                    if changed:
                        parts.append(
                            "Changes since last visit:\n"
                            + "\n".join(f"- {c['object']} ({c['status']}): {c['note']}" for c in changed)
                        )
                    still = [c["object"] for c in result["changes"] if c["status"] == "unchanged"]
                    if still:
                        parts.append("Objects that haven't moved: " + ", ".join(still))
            except Exception:
                logger.warning("Failed to build diff context", exc_info=True)

        if current:
            start = current.get("started_at", "")
            if isinstance(start, (int, float)):
                start = time.strftime("%H:%M", time.localtime(start))
            location = location_name or current.get("location_name", "unknown")
            parts.append(f"Current session started at {start}, location: {location}")

        return "\n\n".join(parts) if parts else "No spatial memory data available yet."

    @staticmethod
    def context_line(obj: dict[str, Any], now: float) -> str:
        """e.g. "cup (personal): 2 o'clock, within reach, seen 40 s ago, near laptop"."""
        cls = obj["class"]
        pos = sp.position_of(obj)
        age = sp.seconds_label(now - obj.get("last_seen", now))
        line = (
            f"- {cls} ({object_category(cls)}): {pos['clock']} o'clock, "
            f"{sp.distance_phrase(pos['distance'])}, seen {age} ago"
        )
        near = obj.get("co_occurred_with") or []
        if near:
            line += f", near {', '.join(near)}"
        return line
