"""Understanding the wearer's spoken answer to "Are you okay?".

A wrong "ok" cancels a real alert, so it is the worst mistake this module can
make. An "unclear" answer only re-asks, and the alert still goes out when the
confirmation window ends, so whenever in doubt the answer is ``UNCLEAR``.

The rules, in order:

1. Our own prompts picked up by the microphone are removed first (any run of
   three or more words from something we say). What is left is judged on its
   own; if nothing is left the answer is ``UNCLEAR``.
2. ``DISTRESS`` is any word of distress ("help", "fell", "call", "stop it",
   "aidez-moi", "3awenni"), a bare "no", or a negated affirmative ("I'm not
   okay", "yeah no", "manich labas"). The alert goes out at once.
3. ``OK`` needs the whole answer to be a short reassurance built from a
   closed vocabulary: an optional leading "no" or "yes", one or more
   affirmative phrases ("I'm okay", "all good", "ça va", "labas"), and
   optionally "thanks" or a reassurance such as "no need to call anyone".
   Any other word, a question, a hedge ("-ish", "kind of", "bof") or a
   dangling word that suggests the recording was cut off ("okay so", "I'm
   fine, I'm just") makes it ``UNCLEAR``. "I'm fine, I'm lying on the
   floor" is therefore never ``OK``, whatever words it uses.
4. Everything else is ``UNCLEAR``.

English, French and Tunisian Arabic written in Latin letters (as speech to
text produces it) are understood. The vocabularies are deliberately small;
change them only together with a test in test_safety_answers.py.
"""

from __future__ import annotations

import re
import unicodedata
from enum import Enum


class Response(str, Enum):
    OK = "ok"              # clear affirmative: cancel the alert
    DISTRESS = "distress"  # asks for help or negates being okay: escalate now
    UNCLEAR = "unclear"    # anything else (including our own prompts): keep waiting


# ---------------------------------------------------------------------------
# What the monitor says. Kept here so that an echo of it can be recognised.
# ---------------------------------------------------------------------------
CONFIRMATION_PROMPT = (
    "Are you okay? Say I'm okay, or press the I'm okay button. "
    "If I don't hear from you, I will alert your emergency contacts."
)
REPROMPT = "Sorry, I didn't catch that. Say I'm okay, or say help."
CANCELLED_SPEECH = "Okay, I've cancelled the alert. I'm glad you're alright."
ALERTING_SPEECH = "I'm alerting your emergency contacts now."
FOLLOW_UP_OFFER = (
    "I'm glad you're okay. Help is already on the way: your emergency "
    "contacts were alerted. To let them know, say: tell my contacts I'm okay. "
    "Or press the button on the dashboard."
)
FOLLOW_UP_UNAVAILABLE = (
    "I'm glad you're okay. Help is already on the way: your emergency "
    "contacts were alerted, and I can't send them an update. "
    "Please call them to say you're okay."
)

# What may be playing while the wearer answers the check. The outcome
# speeches ("please call for help if you can") are left out on purpose: the
# wearer may say those words themselves.
_CONFIRMING_ECHOES = (CONFIRMATION_PROMPT, REPROMPT, CANCELLED_SPEECH, ALERTING_SPEECH)
# What may be playing after an alert went out.
_AFTER_ALERT_ECHOES = _CONFIRMING_ECHOES + (FOLLOW_UP_OFFER, FOLLOW_UP_UNAVAILABLE)
_ECHO_MIN_WORDS = 3
# Two-word pieces of our prompts that a person would not say themselves.
_ECHO_PAIRS = {("okay", "button"), ("say", "help")}
# A command the wearer may say that also appears, word for word, inside the
# follow-up offer. Exactly this run is never treated as an echo.
_ECHO_PROTECTED = (("tell", "my", "contacts", "i'm", "okay"),)


def _rx(*alternatives: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(alternatives) + r")\b")


# ---------------------------------------------------------------------------
# Distress
# ---------------------------------------------------------------------------
# Matched on the normalised text (lower case, no accents, hyphens as spaces).
_DISTRESS_RE = _rx(
    # English
    r"help", r"hurt", r"hurts", r"hurting", r"pain", r"painful", r"injured", r"bleeding",
    r"bleed", r"blood", r"fell", r"fallen", r"falling", r"dizzy", r"faint", r"fainted",
    r"ambulance", r"emergency", r"doctor", r"sos", r"911", r"112", r"190", r"198",
    r"can'?t", r"cannot", r"can not", r"call", r"calling", r"stuck", r"trapped",
    r"broke", r"broken", r"unwell", r"sick", r"scared", r"afraid", r"terrified",
    r"panicking", r"attack", r"attacked", r"attacking", r"chest",
    r"breathe", r"breathing", r"drowning", r"fire", r"on the (?:floor|ground)",
    # Shouted at an attacker: never a reason to cancel
    r"stop it", r"get off(?: me)?", r"leave me(?: alone)?", r"let (?:me )?go",
    r"don'?t touch me", r"get away from me",
    r"send (?:someone|somebody|help|an ambulance)", r"get (?:someone|somebody)",
    r"come (?:get|quick|quickly|help|now|here)", r"please come",
    r"don'?t cancel", r"do not cancel",
    # French
    r"aidez", r"aide moi", r"a l'aide", r"au secours", r"secours", r"j'ai mal",
    r"mal", r"tombe", r"tombee", r"blesse", r"blessee", r"appelle", r"appelez",
    r"urgence", r"saigne", r"par terre", r"envoyez", r"envoie", r"peur",
    r"lache moi", r"arrete",
    # Tunisian Arabic (Latin script)
    r"aawenni", r"3awenni", r"awenni", r"3awnouni", r"awnouni", r"n9ader ch",
    r"n9adarch", r"n9darch", r"nejjemch", r"najjemch", r"ninjamch", r"tihit",
    r"t7it", r"ti7it", r"t7ait", r"tiht", r"wja3ni", r"yuja3ni", r"tbib", r"jibouli",
    r"khayef", r"khayfa",
)

# Reassurances that contain a distress word but negate it. They are removed
# before anything else; they are not an answer on their own.
_NEGATED_DISTRESS_RE = re.compile(
    r"\bno need (?:for (?:help|an ambulance|a doctor|anyone)|to (?:call|alert|text|"
    r"message|contact|send|worry)(?: (?:anyone|anybody|someone|them|my \w+))?)\b"
    r"|\b(?:please )?(?:don'?t|do not) (?:call|alert|text|message|contact)"
    r"(?: (?:anyone|anybody|someone|them|for help|my \w+))?\b"
    r"|\b(?:i )?(?:don'?t|do not) need (?:an ambulance|a doctor)\b"
    r"|\b(?:i'?m |i am )?not (?:hurt|injured|bleeding|in pain)\b"
    r"|\bpas besoin d'appeler\b|\bn'appelle(?:z)? personne\b"
    r"|\bpas mal\b"
)

# Stand-alone reassurances: removed, and they count as an affirmative.
_REASSURANCE_RE = re.compile(
    r"\b(?:i )?(?:don'?t|do not) need (?:any )?help\b"
    r"|\bno help (?:needed|required)\b"
    r"|\b(?:don'?t|do not) worry(?: about me)?\b|\bno worries\b"
    r"|\bnothing(?:'?s| is)? wrong\b"
    r"|\b(?:it'?s |it is )?(?:a )?false alarm\b|\bfausse alerte\b"
    r"|\bpas (?:de|d') ?(?:probleme|soucis?)\b|\bpas besoin d'aide\b"
    r"|\bne (?:t'|vous )inquiete(?:z)? pas\b"
    r"|\bma ?fama (?:chay|chey|chai|shay)\b"
)

# ---------------------------------------------------------------------------
# Negation, hedges, questions
# ---------------------------------------------------------------------------
_NEGATION_WORDS = {
    "not", "no", "nope", "nah", "never", "nothing", "none", "neither", "nor",
    "hardly", "barely", "scarcely", "dont", "cant", "wont", "isnt", "aint", "doesnt",
    "didnt", "wouldnt", "couldnt", "shouldnt", "arent", "wasnt", "werent", "havent",
    "hasnt", "cannot",
    # French
    "pas", "ne", "non", "jamais", "aucun", "aucune", "rien",
    # Tunisian
    "mouch", "moch", "mich", "mech", "mesh", "mush", "manich", "menich", "manish",
    "mahouch", "mahich",
}
_NEGATION_PHRASE_RE = re.compile(
    r"\b(?:far from|anything but|less than|no longer|not at all|wouldn'?t say)\b"
)
_NO = r"(?:no+|nope|nah|non|la)"
# Bare "no" (with nothing reassuring alongside) answers "Are you okay?".
_BARE_NO_RE = re.compile(rf"^{_NO}(?: {_NO})*$")
# A leading "no" answers "do you need help?": "no, I'm fine", "la la labas".
_LEADING_NO_RE = re.compile(rf"^(?:{_NO} )+")

# Hedges make an affirmative unreliable without negating it. The closed
# vocabulary rejects them anyway; they are listed so that the intent stays
# explicit if the vocabulary is ever widened.
_HEDGE_RE = re.compile(
    r"\b(?:sort of|sorta|kind of|kinda|maybe|perhaps|i guess|i think|i hope|hopefully|"
    r"probably|somewhat|more or less|a bit|a little|almost|mostly|not sure|unsure|"
    r"i don'?t know|idk|but|except|unless|however|although|though|actually|wait|"
    r"ish|ouch|ow|aie|whatever|"
    r"peut etre|un peu|je pense|je crois|mais|aller|moyen|bof|plus ou moins|"
    r"ba3d|yemken|chwaya|chweya|nchallah|nchalah|inchallah|inshallah|ama|amma)\b"
)
# "am I okay", "you okay", "is it okay": a question even without "?".
_QUESTION_LEAD_RE = re.compile(
    r"^(?:am i|are (?:you|we|they)|is (?:it|that|this|everything|he|she)|you|u|r u|"
    r"do (?:i|you)|did|does|was|were|should|could|would|will|can|have|has|how|what|"
    r"why|when|where|who|est ce|tu|vous)\b"
)

# ---------------------------------------------------------------------------
# The closed vocabulary of an "I'm okay" answer
# ---------------------------------------------------------------------------
_INTENSIFIERS = r"(?:really|totally|completely|perfectly|absolutely|quite|very|just|all)"
_ADJECTIVES = r"(?:okay|ok|fine|alright|good|safe|well)"
_THANK_GOD = r"(?:hamdoulah|hamdullah|lhamdoulah|hamdoulilah)"
# One affirmative phrase, matched at the start of what is left to read.
_PHRASE_RE = re.compile(
    r"(?:"
    r"(?:i'?m|i am|im|i feel|i'?m feeling|feeling|i'?m doing|doing|it'?s|it is|"
    r"everything'?s|everything is|all is|we'?re|we are)"
    rf"(?: {_INTENSIFIERS})* {_ADJECTIVES}"
    r"|all (?:good|fine|okay|ok|well)"
    r"|(?:je vais bien|je suis bien|tout va bien|ca va(?: bien)?|c'est bon)"
    rf"|(?:(?:ena|ani|rani|{_THANK_GOD}) )*(?:labas|labes|labess|behi|mriguel|{_THANK_GOD})"
    r")(?= |$)"
)
# A single word that answers on its own ("yes", "okay"), but only when it is
# the whole answer: "okay mom", "okay thanks" and "okay okay" are UNCLEAR.
_BARE_RE = re.compile(r"(?:okay|ok|fine|alright|yes|yeah|yep|yup|oui)(?= |$)")
# Words allowed before the answer: "no, I'm fine", "yes I'm okay", "la la labas".
_LEAD_RE = re.compile(rf"^(?:(?:{_NO}|yes|yeah|yep|yup|oui) )+")
# Words allowed after or between affirmative phrases.
_TAIL_RE = re.compile(
    r"(?:thanks(?: a lot)?|thank you(?: very much)?|merci(?: beaucoup)?|really|"
    r"honestly|i promise|promise|yes|yeah|oui)(?= |$)"
)
_MAX_ANSWER_WORDS = 12   # "I'm fine, no need to call anyone" is 7
# A transcript that trails off ("I'm ok—", "I'm fine...") was cut short.
_TRAILING_OFF_RE = re.compile(r"(?:\.\.\.|\u2026|[-\u2013\u2014])\s*$")


def normalise(text: str) -> str:
    """Lower case, no accents, curly quotes straightened, punctuation removed.

    A question mark is kept as a separate token because "I'm okay?" is not
    an answer.
    """
    text = (text or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("?", " ? ").replace("all right", "alright")
    text = re.sub(r"[^a-z0-9'? ]+", " ", text)
    text = re.sub(r"(?<![a-z])'|'(?![a-z])", " ", text)  # stray quotes, not "i'm"
    return re.sub(r"\s+", " ", text).strip()


def _has_unknown_symbols(text: str) -> bool:
    """Emoji, other scripts and similar characters that normalise() drops.

    "I'm fine 😭" is not a clean answer, even though only "I'm fine"
    survives normalisation.
    """
    for ch in unicodedata.normalize("NFKD", text or ""):
        if ch.isascii() or unicodedata.combining(ch):
            continue
        cat = unicodedata.category(ch)
        if cat[0] in "LS" or cat == "No":
            return True
    return False


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _words_of(texts: tuple[str, ...]) -> list[list[str]]:
    return [[w for w in normalise(t).split() if w != "?"] for t in texts]


_CONFIRMING_ECHO_WORDS = _words_of(_CONFIRMING_ECHOES)
_AFTER_ALERT_ECHO_WORDS = _words_of(_AFTER_ALERT_ECHOES)


def _longest_echo_at(words: list[str], i: int, sources: list[list[str]]) -> int:
    """Length of the longest run starting at ``words[i]`` that also appears,
    word for word, in one of ``sources``."""
    best = 0
    for src in sources:
        for j, w in enumerate(src):
            if w != words[i]:
                continue
            k = 0
            while i + k < len(words) and j + k < len(src) and words[i + k] == src[j + k]:
                k += 1
            best = max(best, k)
    return best


def strip_echo(text: str, *, after_alert: bool = False) -> tuple[str, bool]:
    """Remove pieces of our own prompts from normalised ``text``.

    Returns the remaining text and whether anything was removed. A run of
    prompt words counts when it is at least three words long (or one of a
    few distinctive pairs), so the prompt's own "I'm okay" goes with the
    words around it.
    """
    sources = _AFTER_ALERT_ECHO_WORDS if after_alert else _CONFIRMING_ECHO_WORDS
    words = text.split()
    if len(words) > 200:   # far longer than any answer; judged as it is
        return text, False
    kept: list[str] = []
    echoed = just_removed = False
    i = 0
    while i < len(words):
        if words[i] == "?":
            if not just_removed:   # "Are you okay?" goes with its question mark
                kept.append("?")
            i += 1
            continue
        n = _longest_echo_at(words, i, sources)
        run = tuple(words[i:i + n])
        if run in _ECHO_PROTECTED:
            kept.extend(run)   # the wearer's own command, kept whole
            just_removed = False
            i += n
        elif n >= _ECHO_MIN_WORDS or (n == 2 and run in _ECHO_PAIRS):
            echoed = just_removed = True
            i += n
        else:
            kept.append(words[i])
            just_removed = False
            i += 1
    return " ".join(kept), echoed


def _negated(tokens: list[str], text: str) -> bool:
    if _NEGATION_PHRASE_RE.search(text):
        return True
    for tok in tokens:
        bare = tok.replace("'", "")
        if bare in _NEGATION_WORDS or tok.endswith("n't") or tok.startswith("n'"):
            return True
        # Tunisian "ma ... ch" negation: "manajemch", "mafhemtch".
        if len(bare) >= 6 and bare.startswith("ma") and bare.endswith(("ch", "sh")):
            return True
    return False


_AFFIRMATIVE_HINTS = {
    "okay", "ok", "fine", "alright", "good", "well", "safe", "better", "great",
    "yes", "yeah", "yep", "yup", "oui", "bien", "va", "bon", "labas", "labes",
    "labess", "behi", "mriguel",
}


def _has_affirmative(tokens: list[str], text: str) -> bool:
    return any(t in _AFFIRMATIVE_HINTS for t in tokens) or bool(_PHRASE_RE.search(text))


def _is_clean_affirmative(text: str, reassured: bool) -> bool:
    """True when ``text`` is built only from the closed "I'm okay" vocabulary.

    ``reassured`` says that a stand-alone reassurance ("I don't need help")
    was already taken out of the text, which may then be empty.
    """
    lead = _LEAD_RE.match(text)
    lead_words = lead.group(0).split() if lead else []
    rest = text[lead.end():] if lead else text
    phrases = bare = 0
    while rest:
        m = _PHRASE_RE.match(rest)
        if m:
            phrases += 1
        else:
            m = _TAIL_RE.match(rest) if (phrases or reassured) else None
            if m is None:
                m = _BARE_RE.match(rest)
                if m is None:
                    return False
                bare += 1
        rest = rest[m.end():].lstrip()
    if phrases:
        return bare == 0
    if reassured:
        return bare <= 1
    # Single words only: exactly one "yes" or "okay", and nothing else.
    return bare == 1 and not lead_words


def classify_response(text: str, *, after_alert: bool = False) -> Response:
    """Decide what a transcribed answer to "Are you okay?" means.

    ``after_alert`` widens the prompts recognised as our own echo to what is
    said once contacts were alerted.
    """
    t = normalise(text)
    if not t:
        return Response.UNCLEAR
    t, echoed = strip_echo(t, after_alert=after_alert)
    if not t:
        return Response.UNCLEAR

    reassured = bool(_REASSURANCE_RE.search(t))
    stripped = _REASSURANCE_RE.sub(" ", t)
    stripped_distress = bool(_NEGATED_DISTRESS_RE.search(stripped))
    rest = _squash(_NEGATED_DISTRESS_RE.sub(" ", stripped))

    if _DISTRESS_RE.search(rest):
        return Response.DISTRESS
    if _BARE_NO_RE.fullmatch(rest):
        # "No." is an answer; "no, don't call anyone" is not distress.
        return Response.UNCLEAR if (reassured or stripped_distress) else Response.DISTRESS

    without_lead = _LEADING_NO_RE.sub("", rest)
    tokens = without_lead.split()
    negated = _negated(tokens, without_lead)
    if negated and _has_affirmative(tokens, without_lead):
        return Response.DISTRESS   # "I'm not okay", "yeah no", "ça va pas"
    if (
        negated
        or "?" in tokens
        or _HEDGE_RE.search(rest)
        or _QUESTION_LEAD_RE.match(rest)
        or _has_unknown_symbols(text)
        or _TRAILING_OFF_RE.search(text)
        or len(t.split()) > _MAX_ANSWER_WORDS
    ):
        return Response.UNCLEAR
    if _is_clean_affirmative(rest, reassured):
        return Response.OK
    return Response.UNCLEAR


# ---------------------------------------------------------------------------
# "Tell my contacts I'm okay"
# ---------------------------------------------------------------------------
# An explicit request to send the "they say they're okay" update after
# contacts were already alerted. It needs its own words so that a stray
# "okay" never tells the family to stand down, and like an answer it is a
# closed vocabulary: only polite openers before it and "please", "now" or
# "thanks" after it. "...when I'm home", "...come get me", "did you tell
# them I'm okay" and "should I tell them I'm okay" are not requests.
_ALL_CLEAR_RE = re.compile(
    r"(?:(?:please|okay|ok|yes|yeah|so) )*(?:(?:can|could|would|will) you (?:please )?)?"
    r"(?:"
    r"(?:tell|text|message|let) (?:my contacts|my emergency contacts|them|everyone|"
    r"everybody|my family|my \w+)(?: know)?(?: that)? (?:i'?m|i am) "
    r"(?:okay|ok|fine|alright|safe)"
    r"|send (?:the |an )?all clear"
    r")"
    r"(?: (?:please|now|right now|thanks|thank you|merci))*"
)
_ALL_CLEAR_START_RE = re.compile(r"\b(?:please|can|could|would|will|tell|text|message|let|send)\b")


def is_all_clear_request(text: str) -> bool:
    """True for "tell my contacts I'm okay" and similar, said on its own or
    after a clean "I'm okay"."""
    if _has_unknown_symbols(text) or _TRAILING_OFF_RE.search(text):
        return False
    t = normalise(text)
    if _ALL_CLEAR_RE.fullmatch(t):
        return True
    # The spoken offer contains the request itself; only act on what is
    # left once the offer is taken out.
    t, _ = strip_echo(t, after_alert=True)
    if not t or "?" in t.split():
        return False
    if _ALL_CLEAR_RE.fullmatch(t):
        return True
    # "I'm okay, tell my contacts I'm okay": a clean affirmative may come first.
    for m in _ALL_CLEAR_START_RE.finditer(t):
        head, tail = t[:m.start()].strip(), t[m.start():]
        if head and _ALL_CLEAR_RE.fullmatch(tail) and classify_response(head) is Response.OK:
            return True
    return False
