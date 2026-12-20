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
okay", "call someone") escalate at once; silence escalates after
SAFETY_CONFIRMATION_S. ESCALATING always ends in COOLDOWN, even if a store or
notifier call raises.

``observe`` runs inline in the camera thread; the confirmation and
escalation run in one short-lived worker thread per incident.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import re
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
_NOTIFY_TIMEOUT_S = 90.0          # Telegram voice uploads alone may take 45s
_WORKER_POLL_S = 0.2

CONFIRMATION_PROMPT = (
    "Are you okay? Say I'm okay, or press the I'm okay button. "
    "If I don't hear from you, I will alert your emergency contacts."
)


# ---------------------------------------------------------------------------
# Understanding the wearer's answer
# ---------------------------------------------------------------------------
class Response(str, Enum):
    OK = "ok"              # clear affirmative: cancel the alert
    DISTRESS = "distress"  # asks for help or negates being okay: escalate now
    UNCLEAR = "unclear"    # anything else (including our own prompt): keep waiting


_AFFIRMATIVE_WORDS = {"okay", "ok", "fine", "alright", "good", "safe", "yes", "yeah", "yep"}
_DISMISS_PHRASES = ("false alarm", "cancel", "never mind", "nevermind", "all good", "stop the alarm")
_NEGATORS = {"not", "no", "never", "dont", "don't", "isnt", "isn't", "aint", "ain't",
             "cant", "can't", "cannot", "doesnt", "doesn't", "nothing"}
_DISTRESS_RE = re.compile(
    r"\b(?:help|hurt|hurts|hurting|pain|injured|bleeding|fell|fallen|falling|"
    r"dizzy|faint|ambulance|emergency|doctor|911|112|190|198|"
    r"can'?t|cannot|can not|call|calling|stuck|broke|broken|sos)\b"
)
# Bare "no"/"nope" (with nothing reassuring alongside) is an answer of "no"
# to "Are you okay?".
_BARE_NO_RE = re.compile(r"^(?:no+|nope|nah)(?:\s+(?:no+|nope))*$")
# The prompt itself can be picked up by the microphone; never treat it as an answer.
_ECHO_RE = re.compile(r"\bare you okay\b|\bsay i'?m okay\b|\bpress the\b")


def _normalise(text: str) -> str:
    text = (text or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def classify_response(text: str) -> Response:
    """Decide what a transcribed answer to "Are you okay?" means.

    Errs towards escalation: anything that mentions distress, or negates
    being okay, escalates even if it also contains "okay" or "stop".
    """
    t = _normalise(text)
    if not t or _ECHO_RE.search(t):
        return Response.UNCLEAR
    if _DISTRESS_RE.search(t) or _BARE_NO_RE.fullmatch(t):
        return Response.DISTRESS

    tokens = t.split()
    affirmed = False
    for i, tok in enumerate(tokens):
        if tok in _AFFIRMATIVE_WORDS:
            before = tokens[i - 1] if i >= 1 else ""
            two_before = tokens[i - 2] if i >= 2 else ""
            # "not okay", "never fine", and one word further for
            # "not feeling okay" / "don't feel fine". A plain "no" two words
            # back ("no, I'm fine") is not a negation of the affirmative.
            if (
                before in _NEGATORS or before.endswith("n't")
                or two_before == "not" or two_before.endswith("n't")
            ):
                return Response.DISTRESS
            affirmed = True
    if affirmed or any(p in t for p in _DISMISS_PHRASES) or t == "stop":
        return Response.OK
    return Response.UNCLEAR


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
      escalated           {incident_id, outcome, delivered, channels}
      cancelled           {incident_id, outcome, heard_text}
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
    ) -> None:
        self._store = store
        self._notifier_bus = notifier_bus
        self._tts_speak = tts_speak
        self._stt_transcribe = stt_transcribe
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
            window_start = ts - SAFETY_MOTION_HISTORY_S
            recent = [m for m, t in zip(self._motion_samples, self._ts_samples) if t >= window_start]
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
        }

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
                for m, t in zip(self._motion_samples, self._ts_samples)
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

    def cancel_external(self) -> bool:
        """The "I'm okay" button. True if a pending confirmation was cancelled.

        Returns False once escalation has started: messages may already be on
        their way and cannot be recalled.
        """
        return self._cancel(OUTCOME_CANCELLED_UI, heard_text="")

    def push_heard_text(self, text: str) -> Response:
        """Handle transcribed speech from the wearer.

        Speech only counts while a confirmation is pending, so words heard
        earlier can never cancel a later incident.
        """
        response = classify_response(text)
        with self._lock:
            incident = self._incident if self._state is SafetyState.CONFIRMING else None
        if incident is None:
            return response
        self._publish("heard", {
            "incident_id": incident.incident_id,
            "text": text[:200],
            "classification": response.value,
        })
        if response is Response.OK:
            self._cancel(OUTCOME_CANCELLED_VOICE, heard_text=text, incident_id=incident.incident_id)
        elif response is Response.DISTRESS:
            incident.distress_text = text[:200]
            incident.escalate_now.set()
        return response

    def handle_audio(self, audio: bytes, mime_type: str = "audio/webm") -> tuple[str, Response]:
        """Transcribe a spoken answer with the configured STT hook and handle it."""
        text = (self._stt_transcribe(audio, mime_type=mime_type) or "").strip()
        if not text:
            return "", Response.UNCLEAR
        return text, self.push_heard_text(text)

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Called on startup so the worker can run notifier coroutines on it."""
        self._loop = loop

    # ------------------------------------------------------------------
    # Confirmation and escalation
    # ------------------------------------------------------------------
    def _begin_confirmation(self, trigger: str, *, is_test: bool) -> bool:
        now = time.time()
        incident = _Incident(
            incident_id=f"inc_{uuid.uuid4().hex[:12]}",
            trigger=trigger,
            started_at=now,
            is_test=is_test,
        )
        with self._lock:
            if self._state is not SafetyState.MONITORING:
                return False
            self._incident = incident
            self._last_incident_id = incident.incident_id
            self._confirmation_started_at = now
            self._set_state_locked(SafetyState.CONFIRMING, now)

        self._publish_state(SafetyState.MONITORING, SafetyState.CONFIRMING, trigger,
                            incident.incident_id)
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
        self._speak(CONFIRMATION_PROMPT)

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
            self._finish(incident, {SafetyState.CONFIRMING, SafetyState.ESCALATING},
                         OUTCOME_ERROR, "confirmation worker stopped unexpectedly")

    def _escalate(self, incident: _Incident, reason: str) -> None:
        if not self._compare_and_set(
            {SafetyState.CONFIRMING}, SafetyState.ESCALATING, reason, incident
        ):
            return  # cancelled in the meantime: nothing to send

        outcome = OUTCOME_ERROR
        note = ""
        channels: dict[str, dict] = {}
        delivered = 0
        try:
            from backend.notifiers.base import (
                ALERT_KIND_DISTRESS, ALERT_KIND_NO_RESPONSE, AlertPayload,
                delivered_count, summarize_results,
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
                self._speak(
                    "I could not alert anyone because no emergency contacts are set up. "
                    "Please call for help if you can."
                )
                return

            self._speak("I'm alerting your emergency contacts now.")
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
            if delivered:
                outcome = OUTCOME_SENT
                self._speak("Your emergency contacts have been alerted.")
            else:
                outcome = OUTCOME_FAILED
                note = "no message could be delivered on any channel"
                self._speak(
                    "I could not reach any of your emergency contacts. "
                    "Please call for help if you can."
                )
        except Exception:
            logger.exception("safety: escalation failed for %s", incident.incident_id)
            outcome = OUTCOME_ERROR
            note = "escalation crashed; see server log"
        finally:
            if incident.distress_text:
                note = f"heard: {incident.distress_text!r}" + (f"; {note}" if note else "")
            self._publish("escalated", {
                "incident_id": incident.incident_id,
                "outcome": outcome,
                "delivered": delivered,
                "channels": {k: {kk: v[kk] for kk in ("sent", "failed", "skipped")}
                             for k, v in channels.items()},
            })
            self._finish(incident, {SafetyState.ESCALATING}, outcome,
                         "escalation finished", note=note, channels=channels)

    def _send(self, contacts: list, payload: Any) -> dict:
        if self._notifier_bus is None:
            raise RuntimeError("no notifier bus configured")
        coro = self._notifier_bus.send_all(contacts, payload)
        loop = self._loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return future.result(timeout=_NOTIFY_TIMEOUT_S)
            except Exception:
                future.cancel()
                raise
        return asyncio.run(asyncio.wait_for(coro, timeout=_NOTIFY_TIMEOUT_S))

    def _cancel(self, outcome: str, heard_text: str, incident_id: Optional[str] = None) -> bool:
        with self._lock:
            incident = self._incident
        if incident is None or (incident_id is not None and incident.incident_id != incident_id):
            return False
        # _finish is the compare-and-set: either this cancel wins and the
        # worker's CONFIRMING -> ESCALATING step fails, or escalation already
        # started and this returns False. Never both.
        if not self._finish(incident, {SafetyState.CONFIRMING}, outcome, "alert cancelled",
                            note=f"heard: {heard_text[:200]!r}" if heard_text else ""):
            return False
        incident.cancel.set()
        self._publish("cancelled", {
            "incident_id": incident.incident_id,
            "outcome": outcome,
            "heard_text": heard_text[:200],
        })
        self._speak("Okay, I've cancelled the alert. I'm glad you're alright.")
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
    ) -> bool:
        """Move ``incident`` from one of ``expected`` to COOLDOWN and record it.

        Only the first caller wins, so the UI cancel, the voice cancel, the
        worker and the crash handler can all race here safely.
        """
        now = time.time()
        with self._lock:
            if self._incident is not incident or self._state not in expected:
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
    def _speak(self, text: str) -> None:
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
