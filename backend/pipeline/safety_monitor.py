"""Safety monitor — body-cam distress detection with voice-confirmed escalation.

The camera is body-worn (chest, head or neck), so the wearer is never in
frame and person tracking cannot see *their* fall. Instead we watch for the
camera-side signature of a fall using three cheap signals:

  1. Stillness   — mean absolute difference between consecutive grey frames
                   stays near zero.
  2. Sudden drop — a burst of downward camera motion, measured as signed
                   Farneback optical flow on an 80x80 thumbnail. A fall is a
                   short jolt followed by stillness, so a drop stays "recent"
                   for SAFETY_TILT_LATCH_S seconds.
  3. Darkness    — short-term brightness falls SAFETY_BRIGHTNESS_DROP_PCT
                   below a slow running baseline (camera face down or covered).

A check fires when at least SAFETY_MIN_SIGNALS of these hold together for
SAFETY_CANDIDATE_WINDOW_S seconds and the wearer was moving within the last
SAFETY_MOTION_HISTORY_S seconds (someone reading in a chair for an hour is
not an emergency; someone who was walking a minute ago and is now still on
the floor may be).

State machine (every transition is a compare-and-set under one lock):

  MONITORING -> CONFIRMING -> ESCALATING -> COOLDOWN -> MONITORING
                    |                          ^
                    +---- "I'm okay" / UI -----+

In CONFIRMING the wearer is asked "Are you okay?". A clear affirmative or the
dashboard's "I'm okay" button cancels; words of distress ("help", "I'm not
okay", "call someone") escalate at once; anything unclear keeps waiting, and
silence escalates after SAFETY_CONFIRMATION_S (see safety_answers.py).
ESCALATING always ends in COOLDOWN and always tells the wearer how it went,
even if a store or notifier call raises.

After contacts were alerted, a wearer who says they're okay is told that help
is already on the way and, where a text channel reached someone, offered a
follow-up: "tell my contacts I'm okay" (or the dashboard button) sends a short
update to the contacts who got the alert.

``observe`` runs inline in the camera thread; the confirmation and
escalation run in one short-lived worker thread per incident.
"""

from __future__ import annotations

import asyncio
import collections
import inspect
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional

import cv2
import numpy as np

from backend.config import (
    SAFETY_BRIGHTNESS_DROP_PCT,
    SAFETY_CANDIDATE_WINDOW_S,
    SAFETY_CONFIRMATION_S,
    SAFETY_COOLDOWN_S,
    SAFETY_MIN_SIGNALS,
    SAFETY_MOTION_HISTORY_S,
    SAFETY_TILT_LATCH_S,
    SAFETY_TILT_VERT_FLOW,
    SAFETY_USER_NAME,
    SAFETY_WAS_MOVING_THRESHOLD,
)
from backend.pipeline.safety_answers import (
    ALERTING_SPEECH,
    CANCELLED_SPEECH,
    CONFIRMATION_PROMPT,
    FOLLOW_UP_OFFER,
    FOLLOW_UP_UNAVAILABLE,
    REPROMPT,
    Response,
    classify_response,
    is_all_clear_request,
)

__all__ = [
    "CONFIRMATION_PROMPT", "EventBus", "Response", "SafetyMonitor", "SafetyState",
    "SpeechToTextUnavailable", "FollowUpUnavailable", "classify_response",
]

logger = logging.getLogger("aerograph.safety")


# ---------------------------------------------------------------------------
# Tunables that are implementation details rather than user settings
# ---------------------------------------------------------------------------
_MOTION_SILENCE_THRESHOLD = 1.0   # mean abs diff below ~1 grey level is sensor noise
_SILENCE_MIN_S = 1.0              # stillness must last this long to count
_DARK_MIN_S = 3.0                 # darkness must last this long to count
_FLOW_INTERVAL_S = 0.2            # optical flow at most 5x per second
_FLOW_SIZE = (80, 80)
_BRIGHTNESS_FAST_ALPHA = 0.3      # short-term brightness (about 3 frames)
_BRIGHTNESS_BASELINE_ALPHA = 0.02 # running baseline (tens of seconds)
_BRIGHTNESS_MIN_BASELINE = 20.0   # in a dark room a relative drop means nothing
_DEFAULT_SEND_LIMIT_S = 90.0      # when the bus does not say how long it may take
_SEND_MARGIN_S = 15.0             # on top of the bus's own per-send limits
_WORKER_POLL_S = 0.2
_REPROMPT_INTERVAL_S = 8.0        # at most one "I didn't catch that" this often
_OFFER_INTERVAL_S = 15.0          # same for the post-alert follow-up offer
_FOLLOW_UP_WINDOW_S = 30 * 60.0   # a "they're okay" update makes sense this long



class SpeechToTextUnavailable(RuntimeError):
    """No speech-to-text backend could transcribe the answer."""


class FollowUpUnavailable(RuntimeError):
    """There is no alert to follow up, or no channel that can carry it."""


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
class SafetyState(str, Enum):
    MONITORING = "monitoring"
    CONFIRMING = "confirming"
    ESCALATING = "escalating"
    COOLDOWN = "cooldown"
    DISABLED = "disabled"


_VALID_TRANSITIONS: dict[SafetyState, set[SafetyState]] = {
    SafetyState.MONITORING: {SafetyState.CONFIRMING},
    SafetyState.CONFIRMING: {SafetyState.ESCALATING, SafetyState.COOLDOWN},
    SafetyState.ESCALATING: {SafetyState.COOLDOWN},
    SafetyState.COOLDOWN: {SafetyState.MONITORING},
    SafetyState.DISABLED: set(),
}

# Incident outcomes stored in incidents.json and shown on the dashboard.
OUTCOME_IN_PROGRESS = "in_progress"
OUTCOME_CANCELLED_VOICE = "cancelled_by_voice"
OUTCOME_CANCELLED_UI = "cancelled_by_ui"
OUTCOME_SENT = "escalated_and_sent"
OUTCOME_FAILED = "escalation_failed"
OUTCOME_NO_CONTACTS = "escalation_no_contacts"
OUTCOME_ERROR = "error"


@dataclass
class _Incident:
    """Everything one confirmation/escalation cycle needs, owned by its worker."""
    incident_id: str
    trigger: str
    started_at: float
    is_test: bool
    cancel: threading.Event = field(default_factory=threading.Event)
    escalate_now: threading.Event = field(default_factory=threading.Event)
    distress_text: str = ""


@dataclass
class _FollowUp:
    """An alert that went out, for the "they say they're okay" update.

    ``pending`` while the alert is still being sent; ``contact_ids`` are the
    contacts it reached. Guarded by SafetyMonitor._lock.
    """
    incident_id: str
    started_at: float
    is_test: bool
    expires_at: float
    pending: bool = True
    contact_ids: list[str] = field(default_factory=list)
    requested: bool = False   # the wearer asked for it while the alert was sending
    sending: bool = False
    sent: bool = False


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------
class EventBus:
    """Thread-safe fan-out of safety events. Each subscriber gets a bounded
    deque; when a slow subscriber's deque is full its oldest event is dropped,
    so publishing never blocks the camera thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[int, collections.deque[dict]] = {}
        self._counter = 0

    def subscribe(self, maxsize: int = 64) -> tuple[int, collections.deque[dict]]:
        with self._lock:
            sid = self._counter
            self._counter += 1
            q: collections.deque[dict] = collections.deque(maxlen=maxsize)
            self._subs[sid] = q
            return sid, q

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subs.pop(sid, None)

    def publish(self, event: dict) -> None:
        with self._lock:
            subs = list(self._subs.values())
        for q in subs:
            q.append(event)


# ---------------------------------------------------------------------------
# SafetyMonitor
# ---------------------------------------------------------------------------
class SafetyMonitor:
    """Body-cam distress detector and escalation coordinator (one per server).

    Events published on ``self.events`` (all carry ``type`` and ``ts``):
      state               {from, to, reason, incident_id}
      candidate_started   {flagged_signals}
      candidate_reset     {reason}
      confirming          {incident_id, deadline, confirmation_s, prompt, is_test}
      heard               {incident_id, text, classification}
      escalating          {incident_id, reason, contacts_count, keyframes_count}
      escalated           {incident_id, outcome, delivered, timed_out, channels}
      cancelled           {incident_id, outcome, heard_text}
      follow_up_offered   {incident_id, available}
      all_clear           {incident_id, delivered, channels}
      speech              {incident_id, kind, text, server_spoken}

    Everything the monitor says is published as a ``speech`` event, so a
    dashboard on another machine (or one whose server speaker is off) can
    say it too. ``kind`` is prompt, reprompt, cancelled, alerting, outcome,
    offer or follow_up.
    """

    _HISTORY_CAP = 1200  # 60 s at up to 20 FPS

    def __init__(
        self,
        store: Any,
        notifier_bus: Any,
        tts_speak: Callable[[str], None],
        stt_transcribe: Callable[..., str],
        get_keyframes: Callable[[], list],
        active_location: Callable[[], str],
        active_session_id: Callable[[], str],
        user_name: str = "",
        loop: Optional[asyncio.AbstractEventLoop] = None,
        *,
        confirmation_s: float = SAFETY_CONFIRMATION_S,
        cooldown_s: float = SAFETY_COOLDOWN_S,
        server_speech: bool = True,
        camera_falls: bool = True,
    ) -> None:
        # camera_falls=False: falls come only from report_fall and request_help.
        self._camera_falls = camera_falls
        self._store = store
        self._notifier_bus = notifier_bus
        self._tts_speak = tts_speak
        self._server_speech = server_speech
        self._stt_transcribe = stt_transcribe
        self._stt_takes_language = _accepts_kwarg(stt_transcribe, "language")
        self._get_keyframes = get_keyframes
        self._active_location = active_location
        self._active_session_id = active_session_id
        # main.py historically passed the placeholder "user"; prefer the
        # configured name and otherwise let the message use a neutral phrase.
        name = (user_name or "").strip()
        self._user_name = SAFETY_USER_NAME or ("" if name.lower() == "user" else name)
        self._loop = loop
        self._confirmation_s = confirmation_s
        self._cooldown_s = cooldown_s

        self.events = EventBus()

        # _lock guards the state machine and the incident fields below.
        self._lock = threading.Lock()
        self._state: SafetyState = SafetyState.MONITORING
        self._state_since: float = time.time()
        self._cooldown_until: float = 0.0
        self._incident: Optional[_Incident] = None
        self._last_incident_id: Optional[str] = None
        self._confirmation_started_at: Optional[float] = None
        self._follow_up: Optional[_FollowUp] = None
        self._last_reprompt: float = 0.0
        self._last_offer: float = 0.0

        # Signal state. Written only by the camera thread; the motion windows
        # are also read by status(), so they are appended under _lock.
        self._motion_samples: collections.deque[float] = collections.deque(maxlen=self._HISTORY_CAP)
        self._ts_samples: collections.deque[float] = collections.deque(maxlen=self._HISTORY_CAP)
        self._prev_gray: Optional[np.ndarray] = None
        self._prev_small: Optional[np.ndarray] = None
        self._last_flow_ts: float = 0.0
        self._last_downward_flow: float = 0.0
        self._brightness_fast: Optional[float] = None
        self._brightness_baseline: Optional[float] = None

        self._motion_silent_since: Optional[float] = None
        self._last_drop_ts: Optional[float] = None
        self._dark_since: Optional[float] = None
        self._candidate_since: Optional[float] = None

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------
    @property
    def state(self) -> SafetyState:
        return self._state

    @property
    def current_incident_id(self) -> Optional[str]:
        with self._lock:
            return self._incident.incident_id if self._incident else self._last_incident_id

    def status(self) -> dict:
        """Snapshot for GET /v1/safety/status and the WebSocket greeting."""
        with self._lock:
            ts = time.time()
            state = self._state
            state_since = self._state_since
            cooldown_until = self._cooldown_until
            started = self._confirmation_started_at
            incident = self._incident
            last_incident_id = self._last_incident_id
            follow_up = self._follow_up_view_locked(ts)
            window_start = ts - SAFETY_MOTION_HISTORY_S
            recent = [m for m, t in zip(self._motion_samples, self._ts_samples, strict=False) if t >= window_start]
        candidate_since = self._candidate_since
        confirming = state is SafetyState.CONFIRMING and started is not None
        return {
            "state": state.value,
            "state_since": state_since,
            "session_id": self._safe_call(self._active_session_id),
            "location_name": self._safe_call(self._active_location),
            "candidate_active": candidate_since is not None,
            "candidate_seconds": ts - candidate_since if candidate_since else 0.0,
            "confirmation_s": self._confirmation_s,
            "confirmation_deadline": started + self._confirmation_s if confirming else None,
            "confirmation_remaining_s": (
                max(0.0, self._confirmation_s - (ts - started)) if confirming else 0.0
            ),
            "cooldown_remaining_s": max(0.0, cooldown_until - ts),
            "was_moving_recently": any(m > SAFETY_WAS_MOVING_THRESHOLD for m in recent),
            "recent_motion_magnitude": round(max(recent, default=0.0), 3),
            "brightness_ema": round(self._brightness_fast or 0.0, 2),
            "brightness_baseline": round(self._brightness_baseline or 0.0, 2),
            "current_incident_id": incident.incident_id if incident else last_incident_id,
            "is_test": bool(incident and incident.is_test),
            "follow_up": follow_up,
            "server_speech": self._server_speech,
        }

    def _follow_up_view_locked(self, now: float) -> Optional[dict]:
        fu = self._follow_up
        if fu is None or now >= fu.expires_at:
            return None
        return {
            "incident_id": fu.incident_id,
            "pending": fu.pending,
            "available": self._follow_up_available_locked(fu),
            "sent": fu.sent,
        }

    def _follow_up_available_locked(self, fu: _FollowUp) -> bool:
        """True if a follow-up can be sent now, or will be once sending ends."""
        if fu.sent or fu.sending:
            return False
        if not self._follow_up_channels():
            return False
        return fu.pending or bool(fu.contact_ids)

    def _follow_up_channels(self) -> set[str]:
        get = getattr(self._notifier_bus, "follow_up_channels", None)
        if not callable(get):
            return set()
        try:
            return set(get())
        except Exception:
            logger.exception("safety: follow_up_channels failed")
            return set()

    # ------------------------------------------------------------------
    # Frame ingestion (camera thread)
    # ------------------------------------------------------------------
    def observe(self, frame: np.ndarray, detections: list[dict], ts: float) -> None:
        """Feed one frame. Cheap enough to run inline after YOLO."""
        state = self._state
        if state is SafetyState.DISABLED:
            return
        if state is SafetyState.COOLDOWN:
            if ts < self._cooldown_until:
                return
            self._compare_and_set({SafetyState.COOLDOWN}, SafetyState.MONITORING, "cooldown elapsed")

        if not self._camera_falls:
            return
        self._compute_signals(frame, ts)
        if self._state is SafetyState.MONITORING:
            self._tick_monitoring(ts)

    def _compute_signals(self, frame: np.ndarray, ts: float) -> None:
        try:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        except Exception:
            logger.debug("safety: could not convert frame to grey", exc_info=True)
            return

        # 1. Motion energy.
        if self._prev_gray is not None and self._prev_gray.shape == gray.shape:
            motion = float(cv2.mean(cv2.absdiff(self._prev_gray, gray))[0])
        else:
            motion = 0.0
        self._prev_gray = gray
        with self._lock:
            self._motion_samples.append(motion)
            self._ts_samples.append(ts)

        if motion < _MOTION_SILENCE_THRESHOLD:
            if self._motion_silent_since is None:
                self._motion_silent_since = ts
        else:
            self._motion_silent_since = None

        # 2. Brightness: fast EMA against a slow baseline. The baseline is
        # frozen while the frame is noticeably darker than usual, otherwise a
        # camera lying face down would slowly become the new "normal".
        b = float(cv2.mean(gray)[0])
        if self._brightness_fast is None or self._brightness_baseline is None:
            self._brightness_fast = b
            self._brightness_baseline = b
        else:
            self._brightness_fast += _BRIGHTNESS_FAST_ALPHA * (b - self._brightness_fast)
            if self._brightness_fast >= 0.8 * self._brightness_baseline:
                self._brightness_baseline += _BRIGHTNESS_BASELINE_ALPHA * (
                    self._brightness_fast - self._brightness_baseline
                )
        dark = (
            self._brightness_baseline >= _BRIGHTNESS_MIN_BASELINE
            and self._brightness_fast
            < self._brightness_baseline * (1.0 - SAFETY_BRIGHTNESS_DROP_PCT)
        )
        if dark:
            if self._dark_since is None:
                self._dark_since = ts
        else:
            self._dark_since = None

        # 3. Downward camera motion. When the camera pitches or drops down,
        # the scene moves *up* in the image, i.e. negative vertical flow.
        # Only frames where flow is actually computed update this signal.
        if ts - self._last_flow_ts >= _FLOW_INTERVAL_S:
            small = cv2.resize(gray, _FLOW_SIZE)
            if self._prev_small is not None:
                try:
                    flow = cv2.calcOpticalFlowFarneback(
                        self._prev_small, small, None, 0.5, 1, 15, 1, 5, 1.2, 0,
                    )
                    downward = -float(np.mean(flow[..., 1]))
                    self._last_downward_flow = downward
                    if downward > SAFETY_TILT_VERT_FLOW:
                        self._last_drop_ts = ts
                except cv2.error:
                    logger.debug("safety: optical flow failed", exc_info=True)
            self._prev_small = small
            self._last_flow_ts = ts

    def _flagged_signals(self, ts: float) -> int:
        flagged = 0
        if self._motion_silent_since is not None and ts - self._motion_silent_since >= _SILENCE_MIN_S:
            flagged += 1
        if self._last_drop_ts is not None and ts - self._last_drop_ts <= SAFETY_TILT_LATCH_S:
            flagged += 1
        if self._dark_since is not None and ts - self._dark_since >= _DARK_MIN_S:
            flagged += 1
        return flagged

    def _tick_monitoring(self, ts: float) -> None:
        with self._lock:
            window_start = ts - SAFETY_MOTION_HISTORY_S
            was_moving = any(
                m > SAFETY_WAS_MOVING_THRESHOLD
                for m, t in zip(self._motion_samples, self._ts_samples, strict=False)
                if t >= window_start
            )
        if not was_moving:
            self._candidate_since = None
            return

        flagged = self._flagged_signals(ts)
        if flagged >= SAFETY_MIN_SIGNALS:
            if self._candidate_since is None:
                self._candidate_since = ts
                self._publish("candidate_started", {"flagged_signals": flagged})
            elif ts - self._candidate_since >= SAFETY_CANDIDATE_WINDOW_S:
                self._candidate_since = None
                self._begin_confirmation(f"{flagged} of 3 fall signals held", is_test=False)
        elif self._candidate_since is not None:
            self._candidate_since = None
            self._publish("candidate_reset", {"reason": "signals no longer sustained"})

    # ------------------------------------------------------------------
    # Public control
    # ------------------------------------------------------------------
    def trigger_test_alert(self) -> bool:
        """Start a confirmation without detection (dashboard test button).

        A cooldown whose deadline has passed is ended here, because without
        a camera ``observe`` never runs to do it.
        """
        now = time.time()
        with self._lock:
            if self._state is SafetyState.COOLDOWN and now >= self._cooldown_until:
                self._set_state_locked(SafetyState.MONITORING, now)
                expired = True
            else:
                expired = False
        if expired:
            self._publish_state(SafetyState.COOLDOWN, SafetyState.MONITORING,
                                "cooldown elapsed (test alert)", None)
        return self._begin_confirmation("test alert from the dashboard", is_test=True)

    def report_fall(self, source: str) -> bool:
        """A fall seen by another sensor (the phone's accelerometer): ask
        "Are you okay?" as for a fall the camera saw. False if not monitoring."""
        return self._begin_confirmation(f"fall reported by {source}", is_test=False)

    def request_help(self, source: str) -> bool:
        """The wearer asked for help: alert the contacts now, without asking.

        A pending check is escalated instead of starting a second incident.
        Unlike detection, an explicit request is never held back by the
        cooldown of an earlier alert.
        """
        for _ in range(3):
            now = time.time()
            with self._lock:
                state = self._state
                incident = self._incident if state is SafetyState.CONFIRMING else None
                if state is SafetyState.COOLDOWN:
                    self._set_state_locked(SafetyState.MONITORING, now)
            if incident is not None:
                incident.escalate_now.set()
                return True
            if state is SafetyState.ESCALATING:
                return True
            if state is SafetyState.COOLDOWN:
                self._publish_state(SafetyState.COOLDOWN, SafetyState.MONITORING,
                                    f"help requested by {source}", None)
            if self._begin_confirmation(f"help requested by {source}", is_test=False, ask=False):
                return True
        return False

    @property
    def active_incident_id(self) -> Optional[str]:
        """The incident being confirmed or escalated right now, if any."""
        with self._lock:
            return self._incident.incident_id if self._incident else None

    def cancel_external(self, incident_id: Optional[str] = None) -> bool:
        """The "I'm okay" button. True if a pending confirmation was cancelled.

        With ``incident_id`` only that incident is cancelled, so a press that
        arrives late can never cancel the next check. Returns False once
        escalation has started: messages may already be on their way.
        """
        return self._cancel(OUTCOME_CANCELLED_UI, heard_text="", incident_id=incident_id)

    @property
    def server_speech(self) -> bool:
        """Whether the backend's own speaker says the prompts."""
        return self._server_speech

    def accepts_speech(self) -> bool:
        """True while spoken words can change something: a check is waiting
        for an answer, or an alert went out and "tell my contacts I'm okay"
        can still be said."""
        now = time.time()
        with self._lock:
            if self._state is SafetyState.CONFIRMING:
                return True
            fu = self._follow_up
            return fu is not None and now < fu.expires_at and not fu.sent

    def push_heard_text(self, text: str) -> Response:
        """Handle transcribed speech from the wearer.

        While a confirmation is pending the answer decides the incident.
        After an alert went out, "I'm okay" gets the follow-up offer and
        "tell my contacts I'm okay" sends it. At any other time speech is
        ignored, so words heard earlier can never cancel a later incident.
        """
        return self.hear(text)[0]

    def hear(self, text: str) -> tuple[Response, bool]:
        """Like push_heard_text, and also say whether the words did anything.

        ``handled`` is false when nothing was listening for them, or when,
        after an alert, they were neither "I'm okay" nor "tell my contacts
        I'm okay"; the dashboard then treats them as an ordinary question.
        """
        now = time.time()
        with self._lock:
            state = self._state
            incident = self._incident if state is SafetyState.CONFIRMING else None
            fu = self._follow_up
            if fu is not None and now >= fu.expires_at:
                fu = None
        if incident is not None:
            response = classify_response(text)
            self._answer_confirmation(incident, text, response, now)
            return response, True
        if fu is not None:
            response = classify_response(text, after_alert=True)
            return response, self._answer_after_alert(fu, text, response, now)
        return classify_response(text), False

    def _answer_confirmation(
        self, incident: _Incident, text: str, response: Response, now: float,
    ) -> None:
        self._publish("heard", {
            "incident_id": incident.incident_id,
            "text": text[:200],
            "classification": response.value,
        })
        if response is Response.OK:
            # Refused if the wearer already asked for help in this check: a
            # later "I'm okay" (or one transcribed a moment after "help")
            # must not call the alert off.
            self._cancel(OUTCOME_CANCELLED_VOICE, heard_text=text,
                         incident_id=incident.incident_id, unless_distress=True)
        elif response is Response.DISTRESS:
            # Under the lock, so that _finish sees it before it lets a voice
            # cancel through.
            with self._lock:
                if not incident.distress_text:
                    incident.distress_text = text[:200]
                incident.escalate_now.set()
        else:
            with self._lock:
                if now - self._last_reprompt < _REPROMPT_INTERVAL_S:
                    return
                self._last_reprompt = now
            self._speak(REPROMPT, "reprompt", incident.incident_id)

    def _answer_after_alert(
        self, fu: _FollowUp, text: str, response: Response, now: float,
    ) -> bool:
        """Returns True if the words were about the alert."""
        if is_all_clear_request(text):
            self._publish("heard", {
                "incident_id": fu.incident_id, "text": text[:200],
                "classification": Response.OK.value,
            })
            try:
                self.send_all_clear(fu.incident_id, acknowledge=True)
            except FollowUpUnavailable as e:
                self._speak(f"{e} Please call your contacts to tell them you're okay.",
                            "follow_up", fu.incident_id)
            return True
        if response is not Response.OK:
            return False
        self._publish("heard", {
            "incident_id": fu.incident_id, "text": text[:200],
            "classification": response.value,
        })
        with self._lock:
            available = self._follow_up_available_locked(fu)
            if fu.sent or now - self._last_offer < _OFFER_INTERVAL_S:
                return True
            self._last_offer = now
        self._publish("follow_up_offered", {"incident_id": fu.incident_id, "available": available})
        self._speak(FOLLOW_UP_OFFER if available else FOLLOW_UP_UNAVAILABLE,
                    "offer", fu.incident_id)
        return True

    def send_all_clear(
        self, incident_id: Optional[str] = None, *, acknowledge: bool = False,
    ) -> dict:
        """Tell the contacts who got the alert that the wearer says they're okay.

        Raises FollowUpUnavailable when there is nothing to follow up or no
        channel to do it with. While the alert itself is still being sent the
        request is remembered and carried out as soon as sending ends.
        """
        now = time.time()
        with self._lock:
            fu = self._follow_up
            if fu is None or now >= fu.expires_at or (
                incident_id is not None and fu.incident_id != incident_id
            ):
                raise FollowUpUnavailable("There is no recent alert to follow up.")
            if fu.sent:
                raise FollowUpUnavailable("Your contacts have already been told you're okay.")
            if fu.sending:
                raise FollowUpUnavailable("Your contacts are being told you're okay right now.")
            if not self._follow_up_available_locked(fu):
                raise FollowUpUnavailable("None of your contacts can get an update message.")
            if fu.pending:
                fu.requested = True
                pending = True
            else:
                pending = False
                fu.sending = True
                contact_ids = list(fu.contact_ids)
        if pending:
            if acknowledge:
                self._speak(
                    "Okay. I'll tell your contacts you're okay as soon as the alert has gone out.",
                    "follow_up", fu.incident_id,
                )
            return {"queued": True, "sent": False, "delivered": 0}
        if acknowledge:
            self._speak("Okay, I'm telling your emergency contacts that you're okay.",
                        "follow_up", fu.incident_id)
        # Sending can take a minute; the result is spoken and published.
        threading.Thread(
            target=self._deliver_all_clear, args=(fu, contact_ids),
            name=f"safety-followup-{fu.incident_id}", daemon=True,
        ).start()
        return {"queued": True, "sent": False, "delivered": 0}

    def _deliver_all_clear(self, fu: _FollowUp, contact_ids: list[str]) -> dict:
        delivered = 0
        channels: dict[str, dict] = {}
        try:
            from backend.notifiers.base import (
                ALERT_KIND_ALL_CLEAR,
                AlertPayload,
                delivered_count,
                summarize_results,
            )

            wanted = set(contact_ids)
            contacts = [c for c in self._load_contacts() if c.id in wanted]
            if contacts:
                payload = AlertPayload(
                    incident_id=fu.incident_id,
                    user_name=self._user_name,
                    location_name=self._safe_call(self._active_location),
                    session_id=self._safe_call(self._active_session_id),
                    started_at=fu.started_at,
                    trigger="follow-up",
                    kind=ALERT_KIND_ALL_CLEAR,
                    is_test=fu.is_test,
                )
                results = self._send(contacts, payload)
                channels = summarize_results(results)
                delivered = delivered_count(results)
        except Exception:
            logger.exception("safety: follow-up for %s failed", fu.incident_id)
        finally:
            with self._lock:
                fu.sending = False
                fu.sent = delivered > 0
        self._store_call("record_follow_up", fu.incident_id, ts=time.time(),
                         delivered=delivered, channels=channels)
        self._publish("all_clear", {
            "incident_id": fu.incident_id,
            "delivered": delivered,
            "channels": _channel_counts(channels),
        })
        if delivered:
            self._speak("Done. I've told your emergency contacts that you're okay.",
                        "follow_up", fu.incident_id)
        else:
            self._speak(
                "I could not send the update. Please call your contacts to tell them you're okay.",
                "follow_up", fu.incident_id,
            )
        return {"queued": False, "sent": delivered > 0, "delivered": delivered}

    def transcribe(self, audio: bytes, mime_type: str = "audio/webm") -> str:
        """Transcribe a spoken answer with the configured STT hook.

        The answer may be in any language the wearer speaks, so the language
        is detected rather than assumed. Raises SpeechToTextUnavailable when
        no speech-to-text backend could run.
        """
        kwargs: dict[str, Any] = {"mime_type": mime_type}
        if self._stt_takes_language:
            kwargs["language"] = None
        try:
            return (self._stt_transcribe(audio, **kwargs) or "").strip()
        except Exception as exc:
            raise SpeechToTextUnavailable(str(exc) or "speech-to-text failed") from exc

    def handle_audio(self, audio: bytes, mime_type: str = "audio/webm") -> tuple[str, Response]:
        """Transcribe a spoken answer and handle it (see push_heard_text)."""
        text = self.transcribe(audio, mime_type)
        if not text:
            return "", Response.UNCLEAR
        return text, self.push_heard_text(text)

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Called on startup so the worker can run notifier coroutines on it."""
        self._loop = loop

    # ------------------------------------------------------------------
    # Confirmation and escalation
    # ------------------------------------------------------------------
    def _begin_confirmation(self, trigger: str, *, is_test: bool, ask: bool = True) -> bool:
        """Open an incident. With ``ask=False`` (a help request) it escalates
        at once, without the "Are you okay?" prompt."""
        now = time.time()
        incident = _Incident(
            incident_id=f"inc_{uuid.uuid4().hex[:12]}",
            trigger=trigger,
            started_at=now,
            is_test=is_test,
        )
        if not ask:
            incident.escalate_now.set()
        with self._lock:
            if self._state is not SafetyState.MONITORING:
                return False
            # A new check ends the follow-up of the previous alert, so that
            # "tell my contacts I'm okay" can never reach the wrong incident.
            self._follow_up = None
            self._incident = incident
            self._last_incident_id = incident.incident_id
            self._confirmation_started_at = now
            self._last_reprompt = now  # the prompt itself is the first ask
            self._set_state_locked(SafetyState.CONFIRMING, now)

        self._publish_state(SafetyState.MONITORING, SafetyState.CONFIRMING, trigger,
                            incident.incident_id)
        if ask:
            self._publish("confirming", {
                "incident_id": incident.incident_id,
                "deadline": now + self._confirmation_s,
                "confirmation_s": self._confirmation_s,
                "prompt": CONFIRMATION_PROMPT,
                "is_test": is_test,
            })
        self._store_call("append_incident", {
            "incident_id": incident.incident_id,
            "started_at": now,
            "trigger": trigger,
            "location_name": self._safe_call(self._active_location),
            "session_id": self._safe_call(self._active_session_id),
            "outcome": OUTCOME_IN_PROGRESS,
            "resolved_at": None,
            "is_test": is_test,
        })
        if ask:
            self._speak(CONFIRMATION_PROMPT, "prompt", incident.incident_id)

        threading.Thread(
            target=self._confirmation_worker,
            args=(incident,),
            name=f"safety-{incident.incident_id}",
            daemon=True,
        ).start()
        return True

    def _confirmation_worker(self, incident: _Incident) -> None:
        try:
            deadline = incident.started_at + self._confirmation_s
            while time.time() < deadline:
                if incident.cancel.is_set():
                    return
                if incident.escalate_now.wait(_WORKER_POLL_S):
                    break
            if incident.cancel.is_set():
                return
            if incident.escalate_now.is_set():
                reason = "the wearer asked for help"
            else:
                reason = "no answer within the confirmation window"
            self._escalate(incident, reason)
        except Exception:
            logger.exception("safety: confirmation worker crashed")
        finally:
            # Whatever happened above, never leave this incident pending. If
            # it already finished normally this is a no-op.
            if self._finish(incident, {SafetyState.CONFIRMING, SafetyState.ESCALATING},
                            OUTCOME_ERROR, "confirmation worker stopped unexpectedly"):
                self._speak(_ERROR_SPEECH, "outcome", incident.incident_id)

    def _escalate(self, incident: _Incident, reason: str) -> None:
        now = time.time()
        follow_up = _FollowUp(
            incident_id=incident.incident_id,
            started_at=incident.started_at,
            is_test=incident.is_test,
            expires_at=now + _FOLLOW_UP_WINDOW_S,
        )
        # The follow-up is installed in the same step as the state change:
        # from the moment the state reads "escalating", "tell my contacts
        # I'm okay" belongs to this incident and never to an older one.
        with self._lock:
            if self._state is not SafetyState.CONFIRMING or self._incident is not incident:
                return  # cancelled in the meantime: nothing to send
            self._set_state_locked(SafetyState.ESCALATING, now)
            self._follow_up = follow_up
            self._last_offer = 0.0
        self._publish_state(SafetyState.CONFIRMING, SafetyState.ESCALATING, reason,
                            incident.incident_id)

        outcome = OUTCOME_ERROR
        note = ""
        channels: dict[str, dict] = {}
        delivered = 0
        timed_out = 0
        final_speech = _ERROR_SPEECH
        try:
            from backend.notifiers.base import (
                ALERT_KIND_DISTRESS,
                ALERT_KIND_NO_RESPONSE,
                AlertPayload,
                delivered_contact_ids,
                delivered_count,
                summarize_results,
                timed_out_count,
            )

            contacts = self._load_contacts()
            keyframes = self._collect_keyframes()
            self._publish("escalating", {
                "incident_id": incident.incident_id,
                "reason": reason,
                "contacts_count": len(contacts),
                "keyframes_count": len(keyframes),
            })
            if not contacts:
                outcome = OUTCOME_NO_CONTACTS
                note = "no emergency contacts are configured"
                final_speech = (
                    "I could not alert anyone because no emergency contacts are set up. "
                    "Please call for help if you can."
                )
                return

            self._speak(ALERTING_SPEECH, "alerting", incident.incident_id)
            payload = AlertPayload(
                incident_id=incident.incident_id,
                user_name=self._user_name,
                location_name=self._safe_call(self._active_location),
                session_id=self._safe_call(self._active_session_id),
                started_at=incident.started_at,
                trigger=incident.trigger,
                keyframes_jpeg=keyframes,
                kind=ALERT_KIND_DISTRESS if incident.escalate_now.is_set() else ALERT_KIND_NO_RESPONSE,
                is_test=incident.is_test,
            )
            results = self._send(contacts, payload)
            channels = summarize_results(results)
            delivered = delivered_count(results)
            timed_out = timed_out_count(results)
            with self._lock:
                follow_up.contact_ids = delivered_contact_ids(results)
            if delivered:
                outcome = OUTCOME_SENT
                reached = len(follow_up.contact_ids)
                final_speech = (
                    "Your emergency contacts have been alerted."
                    if reached >= len(contacts)
                    else f"I reached {reached} of your {len(contacts)} emergency contacts. "
                         "Please call for help too if you can."
                )
                if timed_out:
                    note = f"{timed_out} send(s) timed out and may still arrive"
            elif timed_out:
                outcome = OUTCOME_FAILED
                note = (f"{timed_out} send(s) timed out; they may still arrive, "
                        "but none was confirmed")
                final_speech = (
                    "I could not confirm that your emergency contacts were alerted. "
                    "Please call for help if you can."
                )
            else:
                outcome = OUTCOME_FAILED
                note = "no message could be delivered on any channel"
                final_speech = (
                    "I could not reach any of your emergency contacts. "
                    "Please call for help if you can."
                )
        except Exception:
            logger.exception("safety: escalation failed for %s", incident.incident_id)
            outcome = OUTCOME_ERROR
            note = "escalation failed; see the server log"
            final_speech = _ERROR_SPEECH
        finally:
            if incident.distress_text:
                note = f"heard: {incident.distress_text!r}" + (f"; {note}" if note else "")
            with self._lock:
                follow_up.pending = False
                send_requested = follow_up.requested and bool(follow_up.contact_ids)
                if send_requested:
                    follow_up.sending = True
            self._publish("escalated", {
                "incident_id": incident.incident_id,
                "outcome": outcome,
                "delivered": delivered,
                "timed_out": timed_out,
                "channels": _channel_counts(channels),
            })
            self._finish(incident, {SafetyState.ESCALATING}, outcome,
                         "escalation finished", note=note, channels=channels)
            self._speak(final_speech, "outcome", incident.incident_id)
        if send_requested:
            self._deliver_all_clear(follow_up, list(follow_up.contact_ids))

    def _send(self, contacts: list, payload: Any) -> dict:
        """Run the bus on the server's event loop and wait for it.

        The bus bounds every send itself; the limit here only guards against
        a bus that never returns.
        """
        if self._notifier_bus is None:
            raise RuntimeError("no notifier bus configured")
        limit = getattr(self._notifier_bus, "max_duration_s", None)
        timeout = (limit if isinstance(limit, (int, float)) else _DEFAULT_SEND_LIMIT_S)
        timeout += _SEND_MARGIN_S
        coro = self._notifier_bus.send_all(contacts, payload)
        loop = self._loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return future.result(timeout=timeout)
            except Exception:
                future.cancel()
                raise
        # Not asyncio.run: its shutdown waits for executor threads, so a send
        # blocked in a thread would hold the wearer's outcome past the limit.
        # loop.close() shuts the executor down without waiting.
        private_loop = asyncio.new_event_loop()
        try:
            return private_loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout))
        finally:
            private_loop.run_until_complete(private_loop.shutdown_asyncgens())
            private_loop.close()

    def _cancel(
        self,
        outcome: str,
        heard_text: str,
        incident_id: Optional[str] = None,
        *,
        unless_distress: bool = False,
    ) -> bool:
        with self._lock:
            incident = self._incident
        if incident is None or (incident_id is not None and incident.incident_id != incident_id):
            return False
        # _finish is the compare-and-set: either this cancel wins and the
        # worker's CONFIRMING -> ESCALATING step fails, or escalation already
        # started and this returns False. Never both.
        if not self._finish(incident, {SafetyState.CONFIRMING}, outcome, "alert cancelled",
                            note=f"heard: {heard_text[:200]!r}" if heard_text else "",
                            unless_distress=unless_distress):
            return False
        incident.cancel.set()
        self._publish("cancelled", {
            "incident_id": incident.incident_id,
            "outcome": outcome,
            "heard_text": heard_text[:200],
        })
        self._speak(CANCELLED_SPEECH, "cancelled", incident.incident_id)
        return True

    def _finish(
        self,
        incident: _Incident,
        expected: set[SafetyState],
        outcome: str,
        reason: str,
        *,
        note: str = "",
        channels: Optional[dict] = None,
        unless_distress: bool = False,
    ) -> bool:
        """Move ``incident`` from one of ``expected`` to COOLDOWN and record it.

        Only the first caller wins, so the UI cancel, the voice cancel, the
        worker and the crash handler can all race here safely. With
        ``unless_distress`` nothing happens once the wearer asked for help.
        """
        now = time.time()
        with self._lock:
            if self._incident is not incident or self._state not in expected:
                return False
            if unless_distress and incident.escalate_now.is_set():
                return False
            old = self._state
            self._incident = None
            self._confirmation_started_at = None
            self._cooldown_until = now + self._cooldown_s
            self._set_state_locked(SafetyState.COOLDOWN, now)
        self._publish_state(old, SafetyState.COOLDOWN, reason, incident.incident_id)
        self._store_call(
            "resolve_incident", incident.incident_id, outcome=outcome, ts=now, note=note,
            **({"channels": channels} if channels is not None else {}),
        )
        return True

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def _set_state_locked(self, new_state: SafetyState, ts: float) -> None:
        self._state = new_state
        self._state_since = ts

    def _compare_and_set(
        self,
        expected: set[SafetyState],
        new_state: SafetyState,
        reason: str,
        incident: Optional[_Incident] = None,
    ) -> bool:
        """Atomically move to ``new_state`` if the current state is expected
        (and, when given, ``incident`` is still the active one)."""
        now = time.time()
        with self._lock:
            old = self._state
            if old not in expected or new_state not in _VALID_TRANSITIONS[old]:
                return False
            if incident is not None and self._incident is not incident:
                return False
            self._set_state_locked(new_state, now)
        self._publish_state(old, new_state, reason, incident.incident_id if incident else None)
        return True

    def _publish_state(
        self, old: SafetyState, new: SafetyState, reason: str, incident_id: Optional[str]
    ) -> None:
        logger.info("safety: %s -> %s (%s)", old.value, new.value, reason)
        self._publish("state", {
            "from": old.value, "to": new.value, "reason": reason, "incident_id": incident_id,
        })

    def _publish(self, event_type: str, data: dict) -> None:
        self.events.publish({"type": event_type, "ts": time.time(), **data})

    # ------------------------------------------------------------------
    # Side-effect helpers (never raise into the state machine)
    # ------------------------------------------------------------------
    def _speak(self, text: str, kind: str, incident_id: Optional[str]) -> None:
        """Say ``text`` on the server's speaker (when enabled) and publish it,
        so that a dashboard can say it where the wearer is."""
        self._publish("speech", {
            "incident_id": incident_id, "kind": kind, "text": text,
            "server_spoken": self._server_speech,
        })
        if not self._server_speech:
            return
        try:
            self._tts_speak(text)
        except Exception:
            logger.exception("safety: TTS failed")

    def _store_call(self, method: str, *args: Any, **kwargs: Any) -> None:
        try:
            getattr(self._store, method)(*args, **kwargs)
        except Exception:
            logger.exception("safety: store.%s failed", method)

    @staticmethod
    def _safe_call(fn: Callable[[], Any]) -> str:
        try:
            return fn() or ""
        except Exception:
            logger.debug("safety: context callback failed", exc_info=True)
            return ""

    def _load_contacts(self) -> list:
        from backend.notifiers.base import Contact

        return [
            Contact(
                id=c.get("id", ""),
                name=c.get("name", ""),
                phone=c.get("phone", ""),
                telegram_user_id=c.get("telegram_user_id", ""),
                telegram_username=c.get("telegram_username", ""),
                channels=list(c.get("channels") or []),
                notes=c.get("notes", ""),
            )
            for c in self._store.list_contacts()
        ]

    def _collect_keyframes(self) -> list[bytes]:
        frames: list[bytes] = []
        try:
            for kf in (self._get_keyframes() or [])[:3]:
                if isinstance(kf, np.ndarray):
                    ok, buf = cv2.imencode(".jpg", kf, [cv2.IMWRITE_JPEG_QUALITY, 70])
                    if ok:
                        frames.append(buf.tobytes())
                elif isinstance(kf, (bytes, bytearray)):
                    frames.append(bytes(kf))
        except Exception:
            logger.exception("safety: collecting keyframes failed")
        return frames


_ERROR_SPEECH = (
    "Something went wrong and I could not confirm that your emergency contacts "
    "were alerted. Please call for help if you can."
)


def _channel_counts(channels: dict[str, dict]) -> dict[str, dict]:
    """Per-channel counts without per-contact details, for events."""
    keys = ("sent", "failed", "skipped", "timed_out")
    return {name: {k: counts.get(k, 0) for k in keys} for name, counts in channels.items()}


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
