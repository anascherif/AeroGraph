"""Understanding the wearer's spoken answer to "Are you okay?".

A wrong "ok" cancels a real alert, so it is the worst mistake this module can
make. The rules are therefore asymmetric:

* ``OK`` needs a clear affirmative ("I'm okay", "yes", "ça va", "labas") and
  nothing anywhere in the sentence that negates or hedges it ("not", "n't",
  "never", "hardly", "far from", "sort of", "?", "but", ...).
* ``DISTRESS`` is any word of distress ("help", "fell", "call", "aidez-moi",
  "3awenni") or a negated affirmative ("I'm not okay", "I don't think I'm
  fine", "yeah no", "manich labas"). The alert goes out at once.
* Everything else is ``UNCLEAR``: the monitor keeps waiting and escalates if
  the confirmation window runs out.

Two kinds of phrases are recognised before those rules run, so that a
reassurance is not mistaken for distress:

* negated distress, such as "no need to call" or "don't call anyone", is
  removed from the sentence; it never counts as an answer on its own, so
  "I'm okay, no need to call" is ``OK`` but "don't call anyone" alone is
  ``UNCLEAR``;
* stand-alone reassurances, such as "I don't need help" or "nothing's
  wrong", are removed and count as an affirmative.

English, French and Tunisian Arabic written in Latin letters (as speech to
text produces it) are understood. The word lists are deliberately small; add
to them only together with a test.
"""

from __future__ import annotations

import re
import unicodedata
from enum import Enum


class Response(str, Enum):
    OK = "ok"              # clear affirmative: cancel the alert
    DISTRESS = "distress"  # asks for help or negates being okay: escalate now
    UNCLEAR = "unclear"    # anything else (including our own prompts): keep waiting


def _rx(*alternatives: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(alternatives) + r")\b")


# Words that mean "help me" in any language we understand. Matched on the
# normalised text (lower case, no accents, hyphens as spaces).
_DISTRESS_RE = _rx(
    # English
    r"help", r"hurt", r"hurts", r"hurting", r"pain", r"painful", r"injured", r"bleeding",
    r"fell", r"fallen", r"falling", r"dizzy", r"faint", r"fainted", r"ambulance",
    r"emergency", r"doctor", r"sos", r"911", r"112", r"190", r"198",
    r"can'?t", r"cannot", r"can not", r"call", r"calling", r"stuck", r"broke", r"broken",
    r"unwell", r"sick", r"scared", r"don'?t cancel", r"do not cancel",
    # French
    r"aidez", r"aide moi", r"a l'aide", r"au secours", r"secours", r"j'ai mal",
    r"mal", r"tombe", r"tombee", r"blesse", r"blessee", r"appelle", r"appelez",
    r"urgence", r"saigne",
    # Tunisian Arabic (Latin script)
    r"aawenni", r"3awenni", r"awenni", r"3awnouni", r"awnouni", r"n9ader ch",
    r"n9adarch", r"n9darch", r"nejjemch", r"najjemch", r"ninjamch", r"tihit",
    r"t7it", r"wja3ni", r"yuja3ni",
)

# Reassurances that contain a distress word but negate it. They are removed
# before anything else; they are not an answer on their own.
_NEGATED_DISTRESS_RE = re.compile(
    r"\bno need (?:for (?:help|an ambulance|a doctor|anyone)|to (?:call|alert|text|"
    r"message|contact|send|worry)(?: (?:anyone|anybody|someone|them|my \w+))?)\b"
    r"|\b(?:don'?t|do not|please don'?t) (?:call|alert|text|message|contact)"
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
    r"|\bpas (?:de|d') ?(?:probleme|soucis?)\b|\bpas besoin d'aide\b"
    r"|\bne (?:t'|vous )inquiete(?:z)? pas\b"
    r"|\bma ?fama (?:chay|chey|chai|shay)\b"
)

# A clear "I'm okay" said as an answer, anywhere in the sentence.
_AFFIRMATIVE_PHRASE_RE = re.compile(
    r"\b(?:i'?m|i am|im|i feel|i'?m feeling|feeling|i'?m doing|doing|it'?s|it is|"
    r"everything'?s|everything is|all is|i'?m all|we'?re|we are)"
    r"(?: (?:really|totally|completely|perfectly|absolutely|quite|very|just|all))?"
    r" (?:okay|ok|fine|alright|all right|good|safe|well)\b"
    r"|\b(?:je vais bien|je suis bien|tout va bien|ca va(?: bien)?|c'est bon|je vais ok)\b"
    r"|\b(?:ena|ani|rani)? ?(?:labas|labes|labess|behi|mriguel)\b"
)

# Words that, alone or together with fillers, are an affirmative answer.
_AFFIRMATIVE_WORDS = {
    "okay", "ok", "fine", "alright", "yes", "yeah", "yep", "yup", "safe",
    "oui", "labas", "labes", "labess", "behi", "mriguel", "hamdoulah",
    "hamdullah", "lhamdoulah", "hamdoulilah", "ey", "ih", "aye",
}
_FILLER_WORDS = {
    "i'm", "im", "i", "am", "all", "really", "totally", "just", "thanks",
    "thank", "you", "so", "well", "oh", "um", "uh", "hey", "it's", "its", "now",
    "good", "very", "perfectly", "completely", "absolutely", "promise", "sorry",
    "merci", "ca", "va", "je", "vais", "bien", "suis", "tout", "ena", "ani", "rani",
    "nchalah", "inchallah", "nchallah", "inshallah", "el", "yes", "yeah",
}
# Whole-utterance dismissals of the alarm.
_DISMISS_RE = re.compile(
    r"^(?:stop|stop it|stop the (?:alarm|alert)|cancel|cancel it|cancel the (?:alarm|alert)|"
    r"false alarm|it'?s a false alarm|fausse alerte|annule|annuler|never ?mind|"
    r"all good|all fine|tout est bon)$"
)

# Words that negate whatever they touch. Checked anywhere in the sentence.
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
# Bare "no" (with nothing reassuring alongside) answers "Are you okay?".
_BARE_NO_RE = re.compile(r"^(?:no+|nope|nah|non|la)(?: (?:no+|nope|nah|non|la))*$")
_LEADING_NO_RE = re.compile(r"^(?:(?:no+|non) )+")

# Hedges make an affirmative unreliable without negating it.
_HEDGE_RE = re.compile(
    r"\b(?:sort of|sorta|kind of|kinda|maybe|perhaps|i guess|i think|i hope|hopefully|"
    r"probably|somewhat|more or less|a bit|a little|almost|mostly|not sure|unsure|"
    r"i don'?t know|idk|but|except|unless|"
    r"peut etre|un peu|je pense|je crois|mais|ba3d|yemken|chwaya|chweya)\b"
)

# Our own prompts, picked up by the microphone, are never an answer.
_ECHO_RE = re.compile(
    r"\bare you okay\b|\bsay i'?m okay\b|\bpress the\b|\bdidn'?t catch that\b|"
    r"\bglad you'?re alright\b|\bhelp is (?:already )?on the way\b|"
    r"\byour emergency contacts\b|\bif i don'?t hear from you\b|"
    r"\btell my contacts\b.*\bbutton\b"
)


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


def _has_affirmative_word(tokens: list[str]) -> bool:
    return any(
        t in _AFFIRMATIVE_WORDS or t in {"good", "well", "bien", "va", "better", "great"}
        for t in tokens
    )


def classify_response(text: str) -> Response:
    """Decide what a transcribed answer to "Are you okay?" means."""
    t = normalise(text)
    if not t or _ECHO_RE.search(t):
        return Response.UNCLEAR

    reassured = bool(_REASSURANCE_RE.search(t))
    stripped = _REASSURANCE_RE.sub(" ", t)
    stripped_distress = bool(_NEGATED_DISTRESS_RE.search(stripped))
    stripped = _NEGATED_DISTRESS_RE.sub(" ", stripped)
    rest = re.sub(r"\s+", " ", stripped).strip()

    if _DISTRESS_RE.search(rest):
        return Response.DISTRESS
    if _BARE_NO_RE.fullmatch(rest):
        # "No." is an answer; "no, don't call anyone" is not distress.
        return Response.UNCLEAR if (reassured or stripped_distress) else Response.DISTRESS

    # "No, I'm fine" / "no no I'm okay": a leading "no" answers "do you need
    # help?". Any other "no" counts as a negation below ("yeah no").
    rest = _LEADING_NO_RE.sub("", rest)
    tokens = [tok for tok in rest.split() if tok]

    negated = _negated(tokens, rest)
    if negated and (_has_affirmative_word(tokens) or _AFFIRMATIVE_PHRASE_RE.search(rest)):
        return Response.DISTRESS
    if negated or "?" in tokens or _HEDGE_RE.search(rest):
        return Response.UNCLEAR

    if (
        _AFFIRMATIVE_PHRASE_RE.search(rest)
        or _DISMISS_RE.fullmatch(rest)
        or (tokens and any(tok in _AFFIRMATIVE_WORDS for tok in tokens)
            and all(tok in _AFFIRMATIVE_WORDS or tok in _FILLER_WORDS for tok in tokens))
        or (reassured and all(tok in _FILLER_WORDS or tok in _AFFIRMATIVE_WORDS
                              for tok in tokens))
    ):
        return Response.OK
    return Response.UNCLEAR


# Explicit request to send the "they say they're okay" update after contacts
# were already alerted. Needs its own words so that a stray "okay" after an
# alert never tells the family to stand down.
_ALL_CLEAR_RE = re.compile(
    r"\b(?:tell|text|message|let) (?:my contacts|them|everyone|my family|my \w+)"
    r"(?: know)?(?: that)? (?:i'?m|i am) (?:okay|ok|fine|alright|safe)\b"
    r"|\bsend (?:the )?all clear\b"
)


_OFFER_ECHO_RE = re.compile(r"\b(?:say|press|button|dashboard|you can|on the way)\b")


def is_all_clear_request(text: str) -> bool:
    """True for "tell my contacts I'm okay" and similar, when nothing in the
    sentence contradicts it."""
    t = normalise(text)
    # The spoken offer itself contains the phrase; never act on its echo.
    if not _ALL_CLEAR_RE.search(t) or _OFFER_ECHO_RE.search(t):
        return False
    rest = _ALL_CLEAR_RE.sub(" ", t)
    return classify_response(rest) is not Response.DISTRESS and not _negated(rest.split(), rest)
