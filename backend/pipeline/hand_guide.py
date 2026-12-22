"""The last half metre: 'a little right, forward', until the hand is there.

Rules only, no I/O, like guide.Guide: give it each look at the hand and at the
thing. Sideways comes first, because one camera sees that best. Up and forward
look the same in a picture taken over a table; the depth model tells them
apart, and without it only up is said.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from backend.pipeline import spatial_phrasing as sp

if TYPE_CHECKING:
    from backend.pipeline.guide import Target

GIVE_UP_S = 45.0
NO_HAND_S = 3.0
NO_THING_S = 5.0
REPEAT_S = 8.0
SPEAK_GAP_S = 1.5
SAY_AGAIN_S = 3.0
TOUCH_LOOKS = 2
NEAR_EDGE = 0.04
A_LITTLE = 0.2
SAME_DEPTH_M = 0.15
# A taught thing found only as a ninth of the picture is too vague for a hand.
WIDEST_TAUGHT = 0.3

FORWARD = "Straight ahead. Reach forward."
INVITE = "Now hold out your open hand, and I'll lead it there."
_SHARP = frozenset({"knife", "scissors", "fork"})
_HOT = frozenset({"kettle", "toaster", "coffee machine", "frying pan", "cooking pot", "stove", "oven"})


@dataclass(frozen=True)
class HandSight:
    """The fingertips as 0..1 of the picture, and the hand's distance."""

    x: float
    y: float
    metres: Optional[float]


@dataclass(frozen=True)
class Thing:
    """The thing's box as 0..1 of the picture, and its distance."""

    box: tuple[float, float, float, float]
    metres: Optional[float]

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2


def caution(target: "Target") -> str:
    if _SHARP.intersection(target.classes):
        return "Careful, it may be sharp."
    return "Careful, it may be hot." if _HOT.intersection(target.classes) else ""


def can_lead_hand(target: "Target", thing: Thing) -> bool:
    if target.personal:
        return thing.box[2] - thing.box[0] <= WIDEST_TAUGHT
    return bool(target.classes) and all(sp.is_hand_sized(c) for c in target.classes)


def _beside(thing: Thing) -> float:
    return (thing.box[2] - thing.box[0]) / 2 + NEAR_EDGE


class HandGuide:
    def __init__(self, target: "Target", started: float) -> None:
        self.target = target
        self.done = False
        self._started = started
        self._hand_at = started
        self._thing: Optional[Thing] = None
        self._thing_at = started
        self._touching = 0
        self._said = ""
        self._spoke_at = -math.inf
        self._pan = 0.0
        self._band = ""

    def lined_up(self, hand: HandSight, thing: Optional[Thing]) -> bool:
        """Whether how far away things are matters yet, and not only left or right."""
        thing = thing or self._thing
        return thing is not None and abs(thing.cx - hand.x) <= _beside(thing)

    def _event(self, state: str, text: str = "") -> dict[str, Any]:
        return {"type": "guide", "state": state, "text": text, "priority": "answer",
                "pan": round(self._pan, 2), "band": self._band}

    def _say(self, text: str, now: float, again_s: float) -> dict[str, Any]:
        wait = again_s if text == self._said else SPEAK_GAP_S
        if now - self._spoke_at < wait:
            return self._event("guiding")
        self._said, self._spoke_at = text, now
        return self._event("guiding", text)

    def reach(self, now: float) -> dict[str, Any]:
        """What to say while a slow look at the distance is still going on."""
        return self._say(FORWARD, now, SAY_AGAIN_S)

    def update(self, hand: Optional[HandSight], thing: Optional[Thing], now: float) -> dict[str, Any]:
        if now - self._started >= GIVE_UP_S:
            self.done = True
            return self._event("stopped", "I've stopped leading your hand. Ask me again any time.")
        if thing is not None:
            self._thing, self._thing_at = thing, now
        if hand is None:
            self._touching, self._band = 0, ""
            if now - self._hand_at < NO_HAND_S:
                return self._event("guiding")
            return self._say("I can't see your hand. Hold it out in front of the camera.", now, REPEAT_S)
        self._hand_at = now
        target = self._thing
        # A hand often hides what it reaches for, so its last place still counts.
        if target is None or now - self._thing_at > NO_THING_S:
            self._touching, self._band = 0, ""
            return self._say(f"I can't see {self.target.name} now. Move your hand aside for a moment.", now, REPEAT_S)

        dx, dy = target.cx - hand.x, target.cy - hand.y
        self._pan = max(-1.0, min(1.0, dx * 2.5))
        off = math.hypot(dx, dy)
        self._band = sp.REACH if off < 0.12 else sp.NEAR if off < 0.3 else sp.STEPS
        gap = None
        if thing is not None and thing.metres is not None and hand.metres is not None:
            gap = thing.metres - hand.metres

        x1, y1, x2, y2 = target.box
        over = x1 - NEAR_EDGE <= hand.x <= x2 + NEAR_EDGE and y1 - NEAR_EDGE <= hand.y <= y2 + NEAR_EDGE
        if over and (gap is None or gap < SAME_DEPTH_M):
            self._touching += 1
            if self._touching >= TOUCH_LOOKS:
                self.done = True
                return self._event("arrived", f"Your hand should be at {self.target.name}. Close it gently.")
            return self._event("guiding")
        self._touching = 0
        return self._say(self._move(dx, dy, gap, _beside(target)), now, SAY_AGAIN_S)

    @staticmethod
    def _move(dx: float, dy: float, gap: Optional[float], beside: float) -> str:
        if abs(dx) > beside:
            return f"Move your hand {'a little ' if abs(dx) < A_LITTLE else ''}{'left' if dx < 0 else 'right'}."
        if gap is not None and gap >= SAME_DEPTH_M:
            return FORWARD
        return "Now up." if dy < 0 else "Now down."
