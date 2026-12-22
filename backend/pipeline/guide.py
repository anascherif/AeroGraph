"""'Take me to my cup': directions, step by step, until it is within reach.

Guide holds the rules and does no I/O: give it each look at the target and
it returns what to say and where the phone's beacon should sound from.
GuideWorker feeds it from the camera while guiding, as fast as the CPU allows.

It describes, and never promises: a camera misses glass, stairs and low
things, so it never says that a way is clear.
"""

from __future__ import annotations

import collections
import logging
import math
import statistics
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import depth as dp
from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.depth import Clearance
from backend.pipeline.hand_guide import INVITE, HandGuide, HandSight, Thing, can_lead_hand, caution
from backend.pipeline.hands import FindHand, Hand

logger = logging.getLogger("aerograph.guide")

STEP_M = 0.6
ARM_M = 0.5
ARRIVE_M = 0.8
ARRIVE_LOOKS = 2
CLOSE_M = 1.3
# Nearer than a bare floor looks to a phone 1.3 m up and tilted 50 degrees
# down (1.4 m). Cutting the floor out of the picture hid real obstacles.
BLOCKED_M = 1.1
BLOCKED_MARGIN_M = 0.6
MORE_ROOM_M = 1.5
STRAIGHT = 0.12
SLIGHT = 0.30
LOST_AFTER_S = 2.0
REPEAT_S = 8.0
OBSTACLE_REPEAT_S = 4.0
# One look can be wrong; nearer than this there is no time for a second one.
VERY_NEAR_M = 0.9
CLOSE_LOOKS = 2
SPEAK_GAP_S = 2.5
GIVE_UP_S = 45.0
STEP_GAP_S = 0.15
SLOW_DEPTH_S = 1.0
SNAPSHOT_MAX_AGE_S = 1.5
PERSONAL_MAX_AGE_S = 2.5
# The hand is not looked for until the arrival has been said.
ARRIVAL_SPEECH_S = 6.0


@dataclass(frozen=True)
class Target:
    name: str
    classes: tuple[str, ...] = ()
    personal: str = ""
    must_be_free: bool = False
    on_arrival: str = ""


SEAT = Target(name="an empty seat", classes=("chair", "couch", "bench"), must_be_free=True,
              on_arrival="Feel it before you sit.")
_SITTERS = frozenset({"person", "cat", "dog"})
_LEFT_ON_SEATS = frozenset({"backpack", "handbag", "suitcase", "laptop", "book", "teddy bear", "umbrella", "bowl",
                            "cup", "bottle", "keyboard", "remote", "cell phone"})
SITTER_OVERLAP = 0.3


def _share_inside(inner: list[float], outer: list[float]) -> float:
    w = min(inner[2], outer[2]) - max(inner[0], outer[0])
    h = min(inner[3], outer[3]) - max(inner[1], outer[1])
    area = (inner[2] - inner[0]) * (inner[3] - inner[1])
    return max(0.0, w) * max(0.0, h) / area if area > 0 else 0.0


def free_seats(detections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Seats with nobody and nothing seen on them. Someone standing in front
    counts as on it: a wrong "taken" costs a step, a wrong "free" a collision."""
    def taken(seat: list[float]) -> bool:
        for d in detections:
            if d["class"] in _SITTERS and _share_inside(d["bbox"], seat) >= SITTER_OVERLAP:
                return True
            if d["class"] in _LEFT_ON_SEATS and _share_inside(d["bbox"], seat) >= 0.5:
                return True
        return False

    return [d for d in detections if d["class"] in SEAT.classes and not taken(d["bbox"])]


@dataclass(frozen=True)
class Sight:
    """The target in one picture: its centre as 0..1, and metres or a size band."""

    cx: float
    cy: float
    metres: Optional[float]
    band: str = ""


def _steps(metres: float) -> int:
    return max(1, round((metres - ARM_M) / STEP_M))


def steps_phrase(metres: float) -> str:
    n = _steps(metres)
    return f"about {n} step{'' if n == 1 else 's'}"


def _band(metres: float) -> str:
    if metres <= ARRIVE_M:
        return sp.REACH
    return sp.NEAR if metres <= 1.6 else sp.STEPS


def _where(cx: float) -> str:
    off = cx - 0.5
    if abs(off) <= STRAIGHT:
        return "ahead of you"
    side = "left" if off < 0 else "right"
    return f"a little to your {side}" if abs(off) <= SLIGHT else f"on your {side}"


class Guide:
    def __init__(self, target: Target) -> None:
        self.target = target
        self.done = False
        self._be = "are" if sp.is_plural_noun(target.personal or target.name) else "is"
        self._metres: collections.deque[float] = collections.deque(maxlen=3)
        self._last: Optional[Sight] = None
        self._last_seen: Optional[float] = None
        self._started: Optional[float] = None
        self._looks_in_reach = 0
        self._searching = False
        self._said = ""
        self._spoke_at = -math.inf
        self._warned_at = -math.inf
        self._close_looks = 0

    def _event(self, state: str, text: str = "", *, priority: str = "answer", band: str = "") -> dict[str, Any]:
        cx = self._last.cx if self._last else 0.5
        return {"type": "guide", "state": state, "text": sp.capitalize_first(text), "priority": priority,
                "pan": round((cx - 0.5) * 2, 2), "band": band}

    def update(self, sight: Optional[Sight], clear: Optional[Clearance], now: float) -> dict[str, Any]:
        if self._started is None:
            self._started = now
        warning = self._in_the_way(sight, clear, now)
        if sight is None:
            return self._unseen(now, warning)

        if sight.metres is not None:
            self._metres.append(sight.metres)
        metres = statistics.median(self._metres) if sight.metres is not None else None
        first = self._last_seen is None or self._searching
        self._last, self._last_seen, self._searching = Sight(sight.cx, sight.cy, metres, sight.band), now, False
        band = _band(metres) if metres is not None else sight.band

        self._looks_in_reach = self._looks_in_reach + 1 if band == sp.REACH else 0
        if self._looks_in_reach >= ARRIVE_LOOKS:
            self.done = True
            return self._event("arrived", self._arrival(sight), band=band)
        if warning:
            return self._event("guiding", warning, priority="high", band=band)

        text = self._direction(sight.cx, metres, band, first)
        if not first and (text == self._said or now - self._spoke_at < SPEAK_GAP_S):
            return self._event("guiding", band=band)
        self._said = self._direction(sight.cx, metres, band, False)
        self._spoke_at = now
        return self._event("guiding", text, band=band)

    def _direction(self, cx: float, metres: Optional[float], band: str, first: bool) -> str:
        if metres is not None:
            far = steps_phrase(metres)
        else:
            far = sp.distance_phrase(band)
        off = cx - 0.5
        name = self.target.name
        if abs(off) <= STRAIGHT:
            return f"{name} {self._be} straight ahead, {far}." if first else f"Straight ahead, {far}."
        turn = f"Turn {'a little ' if abs(off) <= SLIGHT else ''}{'left' if off < 0 else 'right'}, {far}."
        return f"I see {name}. {turn}" if first else turn

    def _arrival(self, sight: Sight) -> str:
        height = ", low down" if sight.cy >= 0.7 else ", high up" if sight.cy <= 0.3 else ""
        return f"Stop. {sp.capitalize_first(self.target.name)} {self._be} within reach, {_where(sight.cx)}{height}. {self.target.on_arrival}{caution(self.target)}".rstrip()

    def _unseen(self, now: float, warning: str) -> dict[str, Any]:
        since = self._last_seen if self._last_seen is not None else self._started
        self._looks_in_reach = 0
        if now - since >= GIVE_UP_S:
            self.done = True
            return self._event("stopped", f"I can't find {self.target.name}, so I've stopped looking. Ask me again any time.")
        if warning:
            return self._event("searching", warning, priority="high")
        # Not found yet: the command's answer already said to turn slowly.
        if self._last is None or now - since < LOST_AFTER_S:
            return self._event("searching")
        if self._searching and now - self._spoke_at < REPEAT_S:
            return self._event("searching")
        self._searching = True
        self._spoke_at = now
        self._metres.clear()
        return self._event("searching", self._lost_text(self._last))

    def _lost_text(self, last: Sight) -> str:
        name, them = self.target.name, "They were" if self._be == "are" else "It was"
        close = last.metres <= CLOSE_M if last.metres is not None else last.band in (sp.REACH, sp.NEAR)
        if close:
            return f"I can't see {name} now, but {them.lower()} very close, {_where(last.cx)}. Reach out slowly."
        where = _where(last.cx)
        turn = "Turn slowly that way." if where != "ahead of you" else "Turn slowly left, then right."
        return f"I can't see {name} now. {them} {where}. {turn}"

    def _in_the_way(self, sight: Optional[Sight], clear: Optional[Clearance], now: float) -> str:
        """Close to the target, what it stands on is not an obstacle."""
        if clear is None:
            return ""
        limit = BLOCKED_M
        if sight is not None:
            if sight.metres is None or sight.metres <= CLOSE_M:
                self._close_looks = 0
                return ""
            limit = min(BLOCKED_M, sight.metres - BLOCKED_MARGIN_M)
        if clear.ahead >= limit:
            self._close_looks = 0
            return ""
        self._close_looks += 1
        if ((self._close_looks < CLOSE_LOOKS and clear.ahead > VERY_NEAR_M)
                or now - self._warned_at < OBSTACLE_REPEAT_S):
            return ""
        self._warned_at = now
        side, room = max((("left", clear.left), ("right", clear.right)), key=lambda s: s[1])
        more = f" There is more room on your {side}." if room >= MORE_ROOM_M else ""
        return f"Stop. Something is in the way.{more}"


class GuideWorker:
    def __init__(
        self,
        camera: Any,
        link: Any,
        *,
        depth: Callable[[], Optional[dp.Estimate]],
        personal_box: Callable[[str], Optional[tuple[list[float], float]]] = lambda _n: None,
        busy: Callable[[], bool] = lambda: False,
        clock: Callable[[], float] = time.time,
        threaded: bool = True,
        find_hand: Callable[[], Optional[FindHand]] = lambda: None,
    ) -> None:
        # depth() is None until the model has loaded; busy() is True during a
        # safety check, when nothing else may talk.
        self._camera = camera
        self._link = link
        self._depth = depth
        self._personal_box = personal_box
        self._busy = busy
        self._clock = clock
        self._threaded = threaded
        self._find_hand = find_hand
        self._hand: Optional[HandGuide] = None
        self._depth_took = 0.0
        self._lock = threading.Lock()
        self._guide: Optional[Guide] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._guide is not None

    @property
    def classes(self) -> tuple[str, ...]:
        with self._lock:
            return self._guide.target.classes if self._guide is not None else ()

    def wants_quiet(self, *, personal: bool) -> bool:
        """True while other models should wait, so that directions come in
        time. The search for taught things goes on when one is the target."""
        with self._lock:
            return self._guide is not None and not (personal and self._guide.target.personal)

    def start(self, target: Target) -> None:
        guide = Guide(target)
        with self._lock:
            self._guide = guide
            self._hand = None
        if self._threaded:
            self._thread = threading.Thread(target=self._run, args=(guide,), name="guide", daemon=True)
            self._thread.start()

    def stop(self) -> bool:
        with self._lock:
            if self._guide is None:
                return False
            self._guide = None
            self._publish_stopped()
        return True

    def _publish_stopped(self) -> None:
        self._link.publish({"type": "guide", "state": "stopped", "text": "", "priority": "answer", "pan": 0, "band": ""})

    def visible(self, target: Target) -> bool:
        return self._find(target, None)[0] is not None

    def _run(self, guide: Guide) -> None:
        while True:
            with self._lock:
                if self._guide is not guide:
                    return
            try:
                self.step()
            except Exception:
                logger.exception("Guiding failed")
                self.stop()
                return
            time.sleep(STEP_GAP_S)

    def step(self) -> None:
        with self._lock:
            guide = self._guide
        if guide is None:
            return
        if self._busy():
            self.stop()
            return
        now = self._clock()
        bbox, shape, frame = self._find(guide.target, guide._last)
        leading = self._hand
        if leading is not None:
            found = self._hand_in(frame)
            # Depth takes over a second on a laptop: too slow to steer a hand sideways.
            wanted = found is not None and leading.lined_up(
                HandSight(*found.tip, None), self._thing(bbox, shape, None) if bbox is not None else None)
            if wanted and self._depth_took > SLOW_DEPTH_S:
                self._publish(guide, leading.reach(now), False)
            metres_map = self._estimate(frame) if wanted else None
            hand = self._hand_sight(found, shape, metres_map)
            thing = self._thing(bbox, shape, metres_map) if bbox is not None else None
            self._publish(guide, leading.update(hand, thing, now), leading.done)
            return
        metres_map = self._estimate(frame)
        sight = None
        if bbox is not None:
            h, w = shape
            metres = dp.distance_in(metres_map, bbox, w, h) if metres_map is not None else None
            band = sp.distance_band(bbox, w, h, guide.target.classes[0]) if guide.target.classes else ""
            sight = Sight((bbox[0] + bbox[2]) / 2 / w, (bbox[1] + bbox[3]) / 2 / h, metres, band)
        event = guide.update(sight, dp.clearance(metres_map) if metres_map is not None else None, now)
        finished = guide.done
        if event["state"] == "arrived" and self._find_hand() is not None and can_lead_hand(
                guide.target, self._thing(bbox, shape, metres_map)):
            event["text"] = f"{event['text']} {INVITE}"
            with self._lock:
                if self._guide is guide:
                    self._hand = HandGuide(guide.target, started=now + ARRIVAL_SPEECH_S)
            finished = False
        self._publish(guide, event, finished)

    def _publish(self, guide: Guide, event: dict[str, Any], finished: bool) -> None:
        # Published under the lock, so nothing follows a "stopped".
        with self._lock:
            if self._guide is not guide:
                return
            self._link.publish(event)
            if finished:
                self._guide = None

    @staticmethod
    def _thing(bbox: list[float], shape: tuple[int, int], metres_map: Optional[np.ndarray]) -> Thing:
        h, w = shape
        x1, y1, x2, y2 = bbox
        metres = dp.distance_in(metres_map, bbox, w, h) if metres_map is not None else None
        return Thing((x1 / w, y1 / h, x2 / w, y2 / h), metres)

    def _hand_in(self, frame: Optional[np.ndarray]) -> Optional[Hand]:
        find = self._find_hand()
        return find(frame) if find is not None and frame is not None else None

    @staticmethod
    def _hand_sight(hand: Optional[Hand], shape: tuple[int, int],
                    metres_map: Optional[np.ndarray]) -> Optional[HandSight]:
        if hand is None:
            return None
        h, w = shape
        metres = dp.distance_in(metres_map, hand.bbox, w, h) if metres_map is not None else None
        return HandSight(hand.tip[0], hand.tip[1], metres)

    def _estimate(self, frame: Optional[np.ndarray]) -> Optional[np.ndarray]:
        estimate = self._depth()
        if estimate is None or frame is None:
            return None
        began = time.monotonic()
        try:
            return estimate(frame[:, :, ::-1])
        except Exception:
            logger.warning("Depth estimation failed; guiding by size only", exc_info=True)
            return None
        finally:
            self._depth_took = time.monotonic() - began

    def _find(self, target: Target, last: Optional[Sight]):
        snap = self._camera.get_live_snapshot()
        now = self._clock()
        if snap is None or now - float(snap.get("timestamp") or 0.0) > SNAPSHOT_MAX_AGE_S:
            return None, (1, 1), None
        shape = tuple(snap["frame_shape"])
        frame = self._camera.latest_frame()
        if target.personal:
            found = self._personal_box(target.personal)
            fresh = found is not None and now - found[1] <= PERSONAL_MAX_AGE_S
            if fresh or not target.classes:
                return (list(found[0]) if fresh else None), shape, frame
        seen = free_seats(snap["detections"]) if target.must_be_free else snap["detections"]
        hits = [d for d in seen if d["class"] in target.classes]
        if not hits:
            return None, shape, frame
        # Two cups: stay with the one already being followed.
        if last is not None:
            best = min(hits, key=lambda d: abs((d["bbox"][0] + d["bbox"][2]) / 2 / shape[1] - last.cx))
        else:
            best = max(hits, key=lambda d: d["confidence"])
        return list(best["bbox"]), shape, frame
