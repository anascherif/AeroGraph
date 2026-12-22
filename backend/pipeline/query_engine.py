"""Query engine — answers the user's questions about their surroundings.

Two paths:

* **Memory fast path.** "Where is my cup?", "where did I leave my phone?",
  "what's around me?" are answered straight from the spatial graph (and the
  live camera, when it is running) with fixed sentence templates. No LLM
  call, so the answer is quick and works offline. The fast path is taken
  only when the question names a thing the detector knows (or one it
  honestly can't see, like keys) or asks about the user's surroundings.
* **LLM path.** Anything else goes to the LLM with a compact context block
  ("cup: 2 o'clock, within reach, seen 40 s ago, near laptop"). If the LLM
  fails or is too slow, the engine falls back to the best memory answer
  instead of erroring.

:meth:`QueryEngine.answer_detailed` reports which path produced the answer
(``"memory"`` or ``"llm"``) so the UI can show it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable, Optional

# How long to wait for the LLM before answering from memory instead
# (AEROGRAPH_LLM_TIMEOUT_S, shared with the LLM client's own timeout).
from backend.config import DETECTION_CLASSES, LLM_TIMEOUT_S, object_category
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline import vocabulary
from backend.pipeline.llm_client import ask as llm_ask
from backend.pipeline.temporal_diff import TemporalDiff
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.query_engine")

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
_CAN_FIND = "I can find everyday things like cups, phones, bags, chairs and laptops."

# Shared worker so a hung LLM request never blocks the request thread for
# longer than LLM_TIMEOUT_S. Two workers is plenty for a single user.
_llm_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="llm")

# Running without an LLM key is normal (memory answers still work), so a
# failing LLM is reported once a minute at most, not on every question.
_LLM_WARNING_INTERVAL_S = 60.0
_llm_warning_lock = threading.Lock()
_last_llm_warning = float("-inf")
_monotonic = time.monotonic  # replaced in tests


def _warn_llm_unavailable(reason: str, exc: Optional[BaseException] = None) -> None:
    """Log why the LLM was skipped: briefly, and at most once per interval.

    The traceback is only logged at DEBUG level.
    """
    global _last_llm_warning
    if exc is not None:
        logger.debug("LLM call failed", exc_info=exc)
    now = _monotonic()
    with _llm_warning_lock:
        if now - _last_llm_warning < _LLM_WARNING_INTERVAL_S:
            return
        _last_llm_warning = now
    logger.warning(
        "LLM unavailable (%s); answering from memory. "
        "Repeats are logged at most once a minute.",
        reason,
    )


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

# Everyday things the detector cannot see. Asking for them gets an honest
# "I can't recognise ..." instead of a guess (glasses are not a drinking
# glass, a key is not a remote).
UNSUPPORTED_ITEMS: frozenset[str] = frozenset({
    "glasses", "sunglasses", "spectacles", "reading glasses", "specs",
    "key", "keys", "car keys", "house keys", "keyring",
    "wallet", "purse wallet", "card", "cards", "bank card", "id",
    "charger", "phone charger", "cable", "headphones", "earphones", "earbuds",
    "airpods", "hearing aid", "hearing aids",
    "watch", "ring", "pen", "pencil", "paper", "papers", "letter", "letters",
    "cane", "white cane", "stick", "walking stick",
    "shoe", "shoes", "slipper", "slippers", "jacket", "coat", "hat", "scarf",
    "medicine", "medication", "pills", "tablets", "inhaler",
    "door", "doors", "stairs", "steps", "window", "light switch", "lift", "elevator",
})

# Words that end the object part of a question: "the cup [on the table]",
# "my phone [yesterday]", "a chair [near me]", "the phone [I left]".
_PHRASE_STOPS: frozenset[str] = frozenset({
    # prepositions
    "on", "in", "inside", "into", "near", "nearby", "at", "by", "under", "underneath",
    "below", "beneath", "above", "over", "next", "behind", "beside", "besides",
    "between", "from", "with", "against", "across", "around", "outside", "close",
    "of", "for", "to", "up", "down", "off",
    # relative clauses and pronouns
    "that", "which", "who", "i", "you", "we", "he", "she", "they", "it",
    # time and filler
    "yesterday", "today", "tonight", "tomorrow", "now", "again", "earlier",
    "before", "last", "this", "ago", "then", "still", "anymore", "please",
    "here", "there", "anywhere", "somewhere", "right", "just", "lately",
})

# First words that show the "object" is really the rest of a sentence:
# "where [can I sit]", "where [should I put my bag]", "is there [to eat]".
_NOT_AN_OBJECT: frozenset[str] = frozenset({
    "can", "could", "should", "would", "will", "shall", "might", "must", "may",
    "do", "does", "did", "is", "are", "was", "were", "i", "we", "you", "to",
    "where", "what", "when", "why", "how", "it", "them", "that", "this",
    "those", "these", "one", "thing", "things", "stuff",
})

_LEADING_WORDS = frozenset({
    "my", "the", "a", "an", "our", "your", "his", "her", "their", "any", "some",
    "me",
})

# Questions about a thing: "where is <obj>", "have you seen <obj>", ...
_WHERE_RE = re.compile(
    r"""\b(?:
        where(?:'s|s|\s+is|\s+are|\s+was|\s+were|\s+do\s+i\s+find|\s+can\s+i\s+find
              |\s+did\s+i\s+(?:leave|put|place|drop|set)
              |\s+have\s+i\s+(?:left|put|placed|dropped)
              |\s+i\s+(?:left|put|placed|dropped|set))?
      | find | locate | look\s+for
      | have\s+you\s+seen | did\s+you\s+see | do\s+you\s+see | can\s+you\s+see
      | is\s+there | are\s+there
    )\s+(?P<obj>[a-z][a-z' ]*)$""",
    re.X,
)

# Where the user is, as opposed to where some other thing is.
_HERE = r"""(?:around(?:\s+(?:me|us|here))? | here | near(?:by|\s+(?:me|us))
    | close\s+(?:by|to\s+(?:me|us)) | in\s+front(?:\s+of\s+(?:me|us))?
    | ahead(?:\s+of\s+(?:me|us))? | in\s+(?:the|this)\s+room | in\s+my\s+way)"""

# Questions about the user's surroundings. Matched against the whole
# (normalised) question, so "what's in front of the TV" is not one.
_AROUND_RE = re.compile(
    rf"""^(?:(?:hey|ok|okay|so|please|can\s+you|could\s+you|would\s+you|tell\s+me)\s+)*
    (?:
        what(?:'s|s|\s+is|\s+are)?\s+(?:things\s+)?(?:there\s+)?{_HERE}
      | what\s+(?:do|can)\s+(?:you|i)\s+see(?:\s+{_HERE})?
      | describe\s+(?:the\s+room|(?:my\s+|the\s+)?surroundings|the\s+scene|what\s+you\s+see
                    |what(?:'s|\s+is)\s+{_HERE})
      | look\s+around
      | (?:is|are)\s+there\s+(?:anything|something|things)(?:\s+{_HERE})?
      | where\s+am\s+i
    )(?:\s+(?:now|right\s+now|please))*$""",
    re.X,
)

# Words that hint at classes when the LLM is unavailable ("where can I sit"),
# with the noun to use when none of them has been seen.
_SEATS = ("chair", "couch", "bench")
_FALLBACK_HINTS: dict[str, tuple[str, tuple[str, ...]]] = {
    "sit": ("seat", _SEATS),
    "sitting": ("seat", _SEATS),
}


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


def _normalise(text: str) -> str:
    text = text.lower().replace("’", "'")
    return " ".join(re.sub(r"[^a-z0-9' ]", " ", text).split())


def _tail_candidates(words: list[str]) -> list[str]:
    """The phrase, its last two words and its last word, each also singular."""
    out: list[str] = []
    for n in (len(words), 2, 1):
        if n <= 0 or n > len(words):
            continue
        tail = words[-n:]
        out.append(" ".join(tail))
        out.append(" ".join(tail[:-1] + [_singular(tail[-1])]))
    return out


def is_unsupported(phrase: str) -> bool:
    """True when ``phrase`` names an everyday thing the detector can't see."""
    if _wide_classes(phrase):
        return False
    words = _normalise(phrase).split()
    return any(
        " ".join(words[-n:]) in UNSUPPORTED_ITEMS
        for n in (len(words), 2, 1)
        if 0 < n <= len(words)
    )


def _wide_classes(phrase: str) -> list[str]:
    for cand in _tail_candidates(_normalise(phrase).split()):
        classes = vocabulary.WIDE_SYNONYMS.get(cand, (cand,))
        if classes[0] in vocabulary.active():
            return [c for c in classes if c in vocabulary.active() or c in _KNOWN_CLASSES]
    return []


def resolve_classes(phrase: str) -> list[str]:
    """Map a user's words for an object to detector class names.

    The last word is the head noun, so "my red coffee mugs" resolves to
    ``["cup"]`` while "car coming" and "phone charger" resolve to nothing.
    """
    wide = _wide_classes(phrase)
    if wide:
        return wide
    if is_unsupported(phrase):
        return []
    for cand in _tail_candidates(_normalise(phrase).split()):
        if cand in SYNONYMS:
            return list(SYNONYMS[cand])
        if cand in _KNOWN_CLASSES:
            return [cand]
    return []


def object_phrase(raw: str) -> str:
    """The noun phrase at the start of ``raw``, or "" if it isn't one.

    Drops leading determiners and cuts at the first preposition, pronoun or
    time word: "the cup on the table" -> "cup", "my phone yesterday" ->
    "phone", "can i sit" -> "".
    """
    words = _normalise(raw).replace("pair of ", "").split()
    while words and words[0] in _LEADING_WORDS:
        words.pop(0)
    if not words or words[0] in _NOT_AN_OBJECT:
        return ""
    kept: list[str] = []
    for word in words:
        if word in _PHRASE_STOPS:
            break
        kept.append(word)
    return " ".join(kept).strip(" '")


def parse_intent(question: str) -> tuple[Optional[str], str]:
    """Return ``(intent, object phrase)`` for the memory fast path.

    ``("around", "")`` for questions about the user's surroundings,
    ``("where", phrase)`` when the phrase names something the detector knows
    (or something it honestly can't see), and ``(None, "")`` for everything
    else, which goes to the LLM.
    """
    q = _normalise(question)
    if _AROUND_RE.match(q):
        return INTENT_AROUND, ""
    phrase = _where_phrase(q)
    if phrase and (resolve_classes(phrase) or is_unsupported(phrase)):
        return INTENT_WHERE, phrase
    return None, ""


def _where_phrase(q: str) -> str:
    """The object phrase of a where-style question (may not resolve)."""
    for start in range(len(q)):
        if start and q[start - 1] != " ":
            continue
        m = _WHERE_RE.match(q, start)
        if m:
            phrase = object_phrase(m.group("obj"))
            if phrase:
                return phrase
    return ""


def _mentioned_classes(question: str) -> tuple[list[str], str]:
    """Classes named anywhere in a free-form question, and the words naming
    them (for the offline fallback). ``([], "")`` if none."""
    words = _normalise(question).split()
    for n in (2, 1):
        for i in range(len(words) - n + 1):
            chunk = " ".join(words[i:i + n])
            if is_unsupported(chunk):
                continue
            found = resolve_classes(chunk)
            if found:
                return found, chunk
    for word in words:
        if word in _FALLBACK_HINTS:
            noun, classes = _FALLBACK_HINTS[word]
            return list(classes), noun
    return [], ""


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
            _warn_llm_unavailable("it returned an empty answer")
        except FutureTimeout:
            _warn_llm_unavailable(f"no answer within {self._llm_timeout_s:.1f}s")
        except Exception as exc:
            _warn_llm_unavailable(redact_secrets(str(exc)) or type(exc).__name__, exc)

        return self._memory(self._fallback_answer(question, session_id, location_name), None)

    # -- memory answers -----------------------------------------------------
    @staticmethod
    def _memory(answer: str, intent: Optional[str]) -> dict[str, Any]:
        return {"answer": answer, "source": SOURCE_MEMORY, "intent": intent}

    def _fallback_answer(self, question: str, session_id: str, location_name: str) -> str:
        """The best memory answer when the LLM is unavailable."""
        classes, phrase = _mentioned_classes(question)
        if classes:
            return _OFFLINE_PREFIX + self._locate_classes(
                classes, phrase, session_id, location_name)
        phrase = _where_phrase(_normalise(question))
        if phrase:
            # A where-question about something memory can't answer: say so
            # rather than describing the room as if that were the answer.
            return f"I'm offline right now and can't find the {phrase} from memory. " + _CAN_FIND
        return _OFFLINE_PREFIX + self.describe_surroundings(session_id)

    def locate(self, phrase: str, *, session_id: str, location_name: str = "") -> str:
        """Answer "where is <phrase>" from memory."""
        classes = resolve_classes(phrase)
        if not classes:
            return f"I can't recognise {phrase} yet. " + _CAN_FIND
        return self._locate_classes(classes, phrase, session_id, location_name)

    def find(
        self, phrase: str, *, session_id: str, location_name: str = "", include_past: bool = True,
    ) -> Optional[str]:
        """Like :meth:`locate`, but None when memory knows nothing about it,
        so the caller can try other sources."""
        classes = resolve_classes(phrase)
        if not classes or not session_id:
            return None
        return self._find_classes(classes, session_id, location_name, include_past)

    def _locate_classes(
        self,
        classes: list[str],
        phrase: str,
        session_id: str,
        location_name: str,
    ) -> str:
        found = self._find_classes(classes, session_id, location_name, include_past=True)
        if found is not None:
            return found
        if classes[0] == "person":
            return "I haven't seen anyone during this visit."
        noun = sp.spoken_name(classes[0]) if len(classes) == 1 else phrase
        return (
            f"I haven't seen {sp.with_article(noun)} yet. "
            "Try turning slowly so the camera can look around."
        )

    def _find_classes(
        self,
        classes: list[str],
        session_id: str,
        location_name: str,
        include_past: bool,
    ) -> Optional[str]:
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

        if classes[0] == "person" or not include_past:
            return None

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
        return None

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

    def describe_surroundings(self, session_id: str, limit: int = _AROUND_MAX_ITEMS) -> str:
        """Answer "what's around me": live view if fresh, else this visit's memory."""
        now = self._clock()
        live = self._fresh_live_snapshot(now, session_id)
        if live is not None and live["detections"]:
            return self._describe_live(live["detections"], limit)

        objects = self.spatial_graph.get_objects(session_id)
        if not objects:
            if live is not None:
                return "I don't see anything I recognise right now. Try turning slowly."
            return "I haven't recognised anything yet. Try turning slowly so the camera can look around."

        names = [sp.with_article(sp.spoken_name(o["class"])) for o in objects[:limit]]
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
    def _describe_live(detections: list[dict[str, Any]], limit: int = _AROUND_MAX_ITEMS) -> str:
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
        for _, _, cls, count, pos in items[:limit]:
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

        identities = self._identity_context(session_id, now)
        if identities:
            parts.append(identities)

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
    def _identity_context(session_id: str, now: float) -> str:
        """Objects of one kind told apart by appearance (pipeline.identity).
        Only confirmed ones, and only kinds with more than one: a single
        chair needs no number."""
        from backend.pipeline import registry

        worker = registry.identity_worker
        if worker is None:
            return ""
        try:
            confirmed = [i for i in worker.identities(session_id) if i.get("status") == "confirmed"]
        except Exception:
            logger.warning("Failed to read object identities", exc_info=True)
            return ""
        by_class: dict[str, list[dict[str, Any]]] = {}
        for ident in confirmed:
            by_class.setdefault(ident["class"], []).append(ident)
        lines = []
        for cls, items in by_class.items():
            if len(items) < 2:
                continue
            lines.append(f"{len(items)} different {sp.pluralize(sp.spoken_name(cls))}, told apart by how they look:")
            for ident in items:
                x = ident.get("last_center", [0.5, 0.5])[0]
                side = "on the left" if x < 1 / 3 else "on the right" if x > 2 / 3 else "ahead"
                line = (f"- {ident['label']}: {side}, seen "
                        f"{sp.seconds_label(now - ident['last_seen'])} ago")
                if ident.get("seen_with"):
                    line += f", near {', '.join(ident['seen_with'])}"
                lines.append(line)
        return "\n".join(lines)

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
