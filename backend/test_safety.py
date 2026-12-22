"""Regression tests for the safety subsystem.

Runs without torch / ultralytics / chromadb: the monitor gets fake TTS, STT,
keyframe and notifier hooks, and the API tests swap in a fake registry.

Covers:
  1. SafetyStore persistence (contacts, incidents, corrupt files, permissions)
  2. Signal computation (stillness, relative darkness, signed downward flow)
  3. The state machine: confirmation, cancel by voice/UI, escalation outcomes,
     races between cancel and escalation, crash recovery
  4. Understanding the wearer's answer ("I'm not okay" must not cancel)
  5. Notifier contracts and alert wording
  6. The HTTP / WebSocket API (validation, auth, rate limits)
"""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pytest

from backend import config
from backend.config import SAFETY_CANDIDATE_WINDOW_S, SAFETY_MOTION_HISTORY_S
from backend.notifiers.base import (
    AlertPayload,
    Contact,
    SendResult,
    filter_contacts_for_channel,
    summarize_results,
)
from backend.pipeline.safety_monitor import (
    OUTCOME_CANCELLED_UI,
    OUTCOME_CANCELLED_VOICE,
    OUTCOME_ERROR,
    OUTCOME_FAILED,
    OUTCOME_NO_CONTACTS,
    OUTCOME_SENT,
    Response,
    SafetyMonitor,
    SafetyState,
)
from backend.pipeline.safety_store import MAX_INCIDENTS, SafetyStore


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class FakeBus:
    """Notifier bus double. ``outcome`` decides what every send returns."""

    def __init__(self, outcome: str = "ok", gate: threading.Event | None = None) -> None:
        self.outcome = outcome
        self.gate = gate
        self.calls: list[tuple[list[Contact], AlertPayload]] = []
        self.started = threading.Event()

    async def send_all(self, contacts: list[Contact], payload: AlertPayload) -> dict:
        self.calls.append((contacts, payload))
        self.started.set()
        if self.gate is not None:
            await asyncio.to_thread(self.gate.wait, 5.0)
        if self.outcome == "raise":
            raise RuntimeError("bus exploded")
        ok = self.outcome == "ok"
        skipped = self.outcome == "skipped"
        return {
            "telegram": [
                SendResult(notifier="telegram", contact_id=c.id, success=ok,
                           skipped=skipped, detail="sent" if ok else "nope")
                for c in contacts
            ],
            "whatsapp": [
                SendResult(notifier="whatsapp", contact_id=c.id, success=False,
                           skipped=True, detail="not configured")
                for c in contacts
            ],
        }


class Hooks:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.transcript = ""

    def tts(self, text: str) -> None:
        self.spoken.append(text)

    def stt(self, audio: bytes, mime_type: str = "audio/webm") -> str:
        return self.transcript

    @staticmethod
    def keyframes() -> list:
        return [np.full((120, 160, 3), 200, dtype=np.uint8)]


def make_monitor(
    tmp_path: Path,
    bus: Any = None,
    *,
    contacts: int = 1,
    confirmation_s: float = 30.0,
    hooks: Hooks | None = None,
) -> tuple[SafetyMonitor, SafetyStore, Hooks]:
    store = SafetyStore(safety_dir=tmp_path)
    for i in range(contacts):
        store.add_contact(name=f"Contact {i}", phone="+21612345678",
                          telegram_user_id=str(1000 + i), channels=["telegram"])
    h = hooks or Hooks()
    sm = SafetyMonitor(
        store=store,
        notifier_bus=bus,
        tts_speak=h.tts,
        stt_transcribe=h.stt,
        get_keyframes=h.keyframes,
        active_location=lambda: "kitchen",
        active_session_id=lambda: "session_test",
        user_name="Sami",
        confirmation_s=confirmation_s,
        cooldown_s=60.0,
    )
    return sm, store, h


def wait_for(pred: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def last_incident(store: SafetyStore) -> dict:
    return store.list_incidents()[-1]


def resolved(store: SafetyStore) -> Callable[[], bool]:
    return lambda: bool(store.list_incidents()) and last_incident(store)["outcome"] != "in_progress"


# ===========================================================================
# 1. SafetyStore
# ===========================================================================
def test_store_contacts_crud_and_persistence(tmp_path: Path) -> None:
    store = SafetyStore(safety_dir=tmp_path)
    assert store.list_contacts() == []
    c1 = store.add_contact(name="Mom", phone="+21612345678",
                           channels=["telegram", "whatsapp"], notes="primary")
    assert c1["id"].startswith("c_")
    assert store.get_contact(c1["id"])["name"] == "Mom"
    assert SafetyStore(safety_dir=tmp_path).list_contacts()[0]["id"] == c1["id"]
    assert store.delete_contact(c1["id"]) is True
    assert store.delete_contact(c1["id"]) is False
    assert SafetyStore(safety_dir=tmp_path).list_contacts() == []


def test_store_incident_log_resolve_and_channels(tmp_path: Path) -> None:
    store = SafetyStore(safety_dir=tmp_path)
    store.append_incident({"incident_id": "inc_1", "started_at": 1.0, "outcome": "in_progress",
                           "resolved_at": None})
    store.resolve_incident("inc_1", outcome=OUTCOME_SENT, ts=5.0, note="n",
                           channels={"telegram": {"sent": 1}})
    inc = store.list_incidents()[0]
    assert (inc["outcome"], inc["resolved_at"], inc["note"]) == (OUTCOME_SENT, 5.0, "n")
    assert inc["channels"] == {"telegram": {"sent": 1}}
    store.resolve_incident("inc_missing", outcome="x", ts=2.0)  # no crash


def test_store_caps_incident_history(tmp_path: Path) -> None:
    store = SafetyStore(safety_dir=tmp_path)
    for i in range(MAX_INCIDENTS + 5):
        store._incidents.append({"incident_id": f"inc_{i}"})
    store.append_incident({"incident_id": "inc_last"})
    assert len(store._incidents) == MAX_INCIDENTS
    assert store._incidents[-1]["incident_id"] == "inc_last"


def test_store_backs_up_corrupt_file_instead_of_overwriting(tmp_path: Path) -> None:
    (tmp_path / "contacts.json").write_text("{ broken json", encoding="utf-8")
    store = SafetyStore(safety_dir=tmp_path)
    assert store.list_contacts() == []
    store.add_contact(name="Mom", phone="+216")
    backups = list(tmp_path.glob("contacts.json.corrupt.*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{ broken json"
    assert "Mom" in (tmp_path / "contacts.json").read_text(encoding="utf-8")


def test_store_rejects_wrong_json_shape(tmp_path: Path) -> None:
    (tmp_path / "contacts.json").write_text('{"not": "a list"}', encoding="utf-8")
    assert SafetyStore(safety_dir=tmp_path).list_contacts() == []
    assert list(tmp_path.glob("contacts.json.corrupt.*"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_store_files_are_private(tmp_path: Path) -> None:
    store = SafetyStore(safety_dir=tmp_path)
    store.add_contact(name="Mom", phone="+21612345678")
    mode = stat.S_IMODE((tmp_path / "contacts.json").stat().st_mode)
    assert mode == 0o600


# ===========================================================================
# 2. Signals
# ===========================================================================
def _texture(h: int = 480, w: int = 160, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, size=(h // 8, w // 8), dtype=np.uint8)
    big = np.kron(small, np.ones((8, 8), dtype=np.uint8))
    return np.dstack([big] * 3)


def test_motion_history_and_brightness_tracking(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    bright = np.full((120, 160, 3), 200, dtype=np.uint8)
    for i in range(10):
        sm.observe(bright, [], ts=1_000.0 + i)
    assert list(sm._motion_samples) == [0.0] * 10
    assert 190.0 < sm._brightness_fast < 210.0
    assert 190.0 < sm._brightness_baseline < 210.0


def test_brightness_drop_is_relative_to_baseline(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    for i in range(30):
        sm.observe(np.full((120, 160, 3), 200, np.uint8), [], ts=1_000.0 + i * 0.125)
    assert sm._dark_since is None
    for i in range(30, 60):
        sm.observe(np.full((120, 160, 3), 40, np.uint8), [], ts=1_000.0 + i * 0.125)
    assert sm._dark_since is not None, "an 80% drop below baseline should count as dark"
    # The baseline must not have chased the dark frames.
    assert sm._brightness_baseline > 150.0


def test_dim_room_is_not_dark_and_small_drops_do_not_count(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    # A dim room: absolute values below the old fixed threshold of 40.
    for i in range(40):
        sm.observe(np.full((120, 160, 3), 35, np.uint8), [], ts=2_000.0 + i * 0.125)
    assert sm._dark_since is None
    # A 30% dip is a cloud, not a covered camera.
    for i in range(40, 80):
        sm.observe(np.full((120, 160, 3), 25, np.uint8), [], ts=2_000.0 + i * 0.125)
    assert sm._dark_since is None


def _feed_vertical_motion(sm: SafetyMonitor, start_ts: float, step_px: int, frames: int) -> float:
    """Slide a window over a tall texture. A positive step moves the window
    down the source, so the scene moves *up* in the image: the camera is
    pitching or dropping downward."""
    tex = _texture()
    y = 160
    ts = start_ts
    for _ in range(frames):
        sm.observe(np.ascontiguousarray(tex[y:y + 120]), [], ts=ts)
        y += step_px
        ts += 0.25
    return ts


def test_downward_motion_sets_drop_signal(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    _feed_vertical_motion(sm, 3_000.0, step_px=8, frames=6)
    assert sm._last_drop_ts is not None
    assert sm._last_downward_flow > 0


def test_upward_motion_does_not_set_drop_signal(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    _feed_vertical_motion(sm, 3_000.0, step_px=-8, frames=6)
    assert sm._last_drop_ts is None
    assert sm._last_downward_flow < 0


def test_frames_without_flow_do_not_reset_drop_signal(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    ts = _feed_vertical_motion(sm, 3_000.0, step_px=8, frames=6)
    dropped_at = sm._last_drop_ts
    assert dropped_at is not None
    # Frames arriving faster than the flow interval must not touch the signal.
    frame = np.ascontiguousarray(_texture()[0:120])
    sm.observe(frame, [], ts=ts + 0.01)
    sm.observe(frame, [], ts=ts + 0.02)
    assert sm._last_drop_ts == dropped_at


def test_no_candidate_when_wearer_was_not_moving(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    still = np.full((120, 160, 3), 100, dtype=np.uint8)
    for i in range(int(SAFETY_MOTION_HISTORY_S) + 20):
        sm.observe(still, [], ts=1_700_000_000.0 + i)
    assert sm.state is SafetyState.MONITORING
    assert sm._candidate_since is None


def test_walk_then_fall_then_stillness_asks_for_confirmation(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path)
    rng = np.random.default_rng(1)
    ts = 10_000.0
    for _ in range(16):  # walking: large frame-to-frame differences
        sm.observe(rng.integers(0, 255, (120, 160, 3), dtype=np.uint8), [], ts=ts)
        ts += 0.125
    ts = _feed_vertical_motion(sm, ts, step_px=10, frames=4)  # the fall
    still = np.ascontiguousarray(_texture()[200:320])
    while ts < 10_000.0 + 4 + SAFETY_CANDIDATE_WINDOW_S + 4 and sm.state is SafetyState.MONITORING:
        sm.observe(still, [], ts=ts)
        ts += 0.125
    assert sm.state is SafetyState.CONFIRMING
    assert any("Are you okay" in s for s in hooks.spoken)
    assert last_incident(store)["is_test"] is False
    sm.cancel_external()


# ===========================================================================
# 3. State machine
# ===========================================================================
def test_voice_ok_cancels_and_logs(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus())
    assert sm.trigger_test_alert() is True
    assert sm.state is SafetyState.CONFIRMING
    assert sm.push_heard_text("I'm okay, thanks") is Response.OK
    assert sm.state is SafetyState.COOLDOWN
    inc = last_incident(store)
    assert inc["outcome"] == OUTCOME_CANCELLED_VOICE
    assert "okay" in inc["note"]
    assert inc["is_test"] is True


def test_not_okay_escalates_immediately(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, _ = make_monitor(tmp_path, bus, confirmation_s=30.0)
    sub_id, events = sm.events.subscribe(maxsize=256)
    sm.trigger_test_alert()
    started = time.time()
    assert sm.push_heard_text("I'm not okay") is Response.DISTRESS
    assert wait_for(resolved(store), timeout=5.0)
    assert time.time() - started < 5.0, "distress must not wait for the 30 s window"
    assert last_incident(store)["outcome"] == OUTCOME_SENT
    assert bus.calls and bus.calls[0][1].kind == "distress"
    assert any(e["type"] == "escalated" for e in events)
    sm.events.unsubscribe(sub_id)


@pytest.mark.parametrize("phrase", ["help, I'm not fine", "stop, call someone", "no"])
def test_distress_phrases_never_cancel(tmp_path: Path, phrase: str) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus("ok"))
    sm.trigger_test_alert()
    sm.push_heard_text(phrase)
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_speech_outside_confirmation_cannot_cancel_a_later_incident(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus())
    sm.push_heard_text("I'm okay")  # heard while monitoring: ignored
    sm.push_heard_text("cancel")
    assert sm.trigger_test_alert() is True
    time.sleep(0.5)
    assert sm.state is SafetyState.CONFIRMING
    assert last_incident(store)["outcome"] == "in_progress"
    sm.cancel_external()


def test_timeout_escalates_and_records_channels(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, hooks = make_monitor(tmp_path, bus, confirmation_s=0.3)
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    inc = last_incident(store)
    assert inc["outcome"] == OUTCOME_SENT
    assert inc["channels"]["telegram"]["sent"] == 1
    assert inc["channels"]["whatsapp"]["skipped"] == 1
    assert sm.state is SafetyState.COOLDOWN
    assert bus.calls[0][1].is_test is True
    assert any("have been alerted" in s for s in hooks.spoken)


@pytest.mark.parametrize("outcome", ["fail", "skipped"])
def test_failed_or_skipped_sends_are_not_marked_sent(tmp_path: Path, outcome: str) -> None:
    sm, store, hooks = make_monitor(tmp_path, FakeBus(outcome), confirmation_s=0.3)
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    inc = last_incident(store)
    assert inc["outcome"] == OUTCOME_FAILED
    assert inc["channels"]["telegram"]["sent"] == 0
    assert any("could not reach" in s for s in hooks.spoken)


def test_no_contacts_is_reported(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, hooks = make_monitor(tmp_path, bus, contacts=0, confirmation_s=0.3)
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_NO_CONTACTS
    assert bus.calls == []
    assert sm.state is SafetyState.COOLDOWN


def test_bus_exception_still_reaches_cooldown(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus("raise"), confirmation_s=0.3)
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_ERROR
    assert sm.state is SafetyState.COOLDOWN


def test_exception_loading_contacts_still_reaches_cooldown(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus("ok"), confirmation_s=0.3)

    def boom() -> list:
        raise OSError("disk gone")

    store.list_contacts = boom  # type: ignore[method-assign]
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_ERROR
    assert sm.state is SafetyState.COOLDOWN


def test_worker_crash_recovers_to_cooldown(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus("ok"), confirmation_s=0.2)

    def explode(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("simulated crash")

    sm._escalate = explode  # type: ignore[method-assign]
    sm.trigger_test_alert()
    assert wait_for(resolved(store))
    assert sm.state is SafetyState.COOLDOWN
    assert last_incident(store)["outcome"] == OUTCOME_ERROR


def test_cancel_during_escalation_is_refused_and_not_recorded(tmp_path: Path) -> None:
    gate = threading.Event()
    bus = FakeBus("ok", gate=gate)
    sm, store, _ = make_monitor(tmp_path, bus, confirmation_s=0.2)
    sm.trigger_test_alert()
    assert bus.started.wait(5.0)
    assert sm.state is SafetyState.ESCALATING
    assert sm.cancel_external() is False
    assert sm.push_heard_text("I'm okay") is Response.OK
    gate.set()
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_cancel_before_escalation_prevents_any_send(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, _ = make_monitor(tmp_path, bus, confirmation_s=0.3)
    sm.trigger_test_alert()
    assert sm.cancel_external() is True
    time.sleep(0.8)
    assert bus.calls == []
    assert last_incident(store)["outcome"] == OUTCOME_CANCELLED_UI
    assert sm.state is SafetyState.COOLDOWN


def test_cancel_and_escalation_race_has_exactly_one_winner(tmp_path: Path) -> None:
    for i in range(20):
        bus = FakeBus("ok")
        sm, store, _ = make_monitor(tmp_path / str(i), bus, confirmation_s=0.05)
        sm.trigger_test_alert()
        time.sleep(0.05)
        cancelled = sm.cancel_external()
        assert wait_for(resolved(store))
        outcome = last_incident(store)["outcome"]
        if cancelled:
            assert outcome == OUTCOME_CANCELLED_UI and bus.calls == []
        else:
            assert outcome == OUTCOME_SENT and len(bus.calls) == 1


def test_concurrent_triggers_start_one_incident(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, FakeBus())
    barrier = threading.Barrier(10)
    results: list[bool] = []

    def go() -> None:
        barrier.wait()
        results.append(sm.trigger_test_alert())

    threads = [threading.Thread(target=go) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1
    assert len(store.list_incidents()) == 1
    sm.cancel_external()


def test_test_alert_rearms_after_expired_cooldown(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    sm._state = SafetyState.COOLDOWN
    sm._cooldown_until = time.time() - 1
    assert sm.trigger_test_alert() is True
    assert sm.state is SafetyState.CONFIRMING
    sm.cancel_external()


def test_test_alert_refused_while_escalating_or_cooling_down(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    sm._state = SafetyState.ESCALATING
    assert sm.trigger_test_alert() is False
    sm._state = SafetyState.COOLDOWN
    sm._cooldown_until = time.time() + 30
    assert sm.trigger_test_alert() is False


def test_cancel_external_only_when_confirming(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    assert sm.cancel_external() is False
    sm.trigger_test_alert()
    assert sm.cancel_external() is True
    assert sm.state is SafetyState.COOLDOWN
    assert sm.cancel_external() is False


def test_invalid_transitions_are_rejected(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path)
    sm._state = SafetyState.ESCALATING
    assert not sm._compare_and_set({SafetyState.ESCALATING}, SafetyState.MONITORING, "x")
    sm._state = SafetyState.MONITORING
    assert not sm._compare_and_set({SafetyState.MONITORING}, SafetyState.COOLDOWN, "x")
    assert not sm._compare_and_set({SafetyState.CONFIRMING}, SafetyState.ESCALATING, "x")
    assert sm.state is SafetyState.MONITORING


def test_incident_ids_are_random(tmp_path: Path) -> None:
    import re

    sm, _, _ = make_monitor(tmp_path)
    sm.trigger_test_alert()
    assert re.fullmatch(r"inc_[0-9a-f]{12}", sm.current_incident_id or "")
    sm.cancel_external()


def test_status_exposes_countdown(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path, confirmation_s=30.0)
    sm.trigger_test_alert()
    st = sm.status()
    assert st["state"] == "confirming"
    assert 25.0 < st["confirmation_remaining_s"] <= 30.0
    assert st["confirmation_deadline"] > time.time()
    assert st["is_test"] is True
    sm.cancel_external()
    assert sm.status()["confirmation_remaining_s"] == 0.0


def test_handle_audio_uses_stt_hook(tmp_path: Path) -> None:
    hooks = Hooks()
    sm, store, _ = make_monitor(tmp_path, FakeBus(), hooks=hooks)
    sm.trigger_test_alert()
    hooks.transcript = "yes I'm fine"
    text, response = sm.handle_audio(b"\x00" * 10)
    assert (text, response) == ("yes I'm fine", Response.OK)
    assert last_incident(store)["outcome"] == OUTCOME_CANCELLED_VOICE


# ===========================================================================
# 4. Understanding answers: see test_safety_answers.py
# ===========================================================================


# ===========================================================================
# 5. Notifier contracts and wording
# ===========================================================================
def test_filter_contacts_for_channel() -> None:
    contacts = [
        Contact(id="c1", name="A", channels=[]),
        Contact(id="c2", name="B", channels=["telegram"]),
        Contact(id="c3", name="C", channels=["whatsapp", "call"]),
    ]
    assert {c.id for c in filter_contacts_for_channel(contacts, "telegram")} == {"c1", "c2"}
    assert {c.id for c in filter_contacts_for_channel(contacts, "whatsapp")} == {"c1", "c3"}
    # Paid phone calls need an explicit opt-in.
    assert {c.id for c in filter_contacts_for_channel(contacts, "call")} == {"c3"}


def test_summarize_results_counts_per_channel() -> None:
    out = summarize_results({
        "telegram": [SendResult("telegram", "c1", True, "sent"),
                     SendResult("telegram", "c2", False, "boom")],
        "twilio": [SendResult("twilio", "c1", False, "off", skipped=True)],
    })
    assert out["telegram"]["sent"] == 1 and out["telegram"]["failed"] == 1
    assert out["twilio"] == {"sent": 0, "failed": 0, "skipped": 1, "timed_out": 0,
                             "details": [{"contact_id": "c1", "ok": False, "skipped": True,
                                          "timed_out": False, "detail": "off"}]}


def _payload(**kw: Any) -> AlertPayload:
    base = dict(incident_id="inc_x", user_name="Sarah", location_name="kitchen",
                session_id="s1", started_at=1_700_000_000.0, trigger="t")
    base.update(kw)
    return AlertPayload(**base)


def test_alert_text_has_who_when_where_and_next_step() -> None:
    text = _payload().summary_text()
    assert "Sarah" in text and "kitchen" in text and "inc_x" in text
    assert time.strftime("%H:%M", time.localtime(1_700_000_000.0)) in text
    assert "Please call or check on them" in text
    assert len(text) < 500
    neutral = _payload(user_name="", location_name="").summary_text()
    assert "unknown location" in neutral.lower()
    assert "emergency contact" in neutral


def test_distress_and_test_alerts_are_worded_differently() -> None:
    assert "asked for help" in _payload(kind="distress").summary_text()
    test_text = _payload(is_test=True).summary_text()
    assert test_text.startswith("AeroGraph test alert") and "no action needed" in test_text
    assert "test alert" in _payload(is_test=True).spoken_text().lower()


def test_twilio_twiml_escapes_user_text() -> None:
    from backend.notifiers.twilio import TwilioNotifier

    xml = TwilioNotifier._build_twiml(_payload(user_name="<Sami & co>"))
    assert "<Sami" not in xml and "&lt;Sami &amp; co&gt;" in xml


def test_unconfigured_channels_report_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.notifiers import twilio, whatsapp

    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_SECRET", "")
    monkeypatch.setattr(twilio, "TWILIO_SID", "")
    contacts = [Contact(id="c1", name="A", phone="+21612345678", channels=["whatsapp", "call"])]
    wa = asyncio.run(whatsapp.WhatsAppNotifier().send(contacts, _payload()))
    tw = asyncio.run(twilio.TwilioNotifier().send(contacts, _payload()))
    assert [(r.success, r.skipped) for r in wa + tw] == [(False, True), (False, True)]


def test_whatsapp_bridge_url_must_be_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.notifiers.whatsapp import bridge_url

    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_URL", "http://169.254.169.254:80")
    assert bridge_url() is None
    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_URL", "http://127.0.0.1:7878/")
    assert bridge_url() == "http://127.0.0.1:7878"


def test_whatsapp_sends_shared_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from backend.notifiers import whatsapp

    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["secret"] = request.headers.get("X-Bridge-Secret")
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"ok": True, "detail": "sent to 21612345678"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        whatsapp.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_URL", "http://127.0.0.1:7878")
    monkeypatch.setattr(config, "WHATSAPP_BRIDGE_SECRET", "s" * 32)
    res = asyncio.run(whatsapp.WhatsAppNotifier().send(
        [Contact(id="c1", name="A", phone="+216 12 345 678", channels=["whatsapp"])], _payload(),
    ))
    assert res[0].success and res[0].detail == "sent"  # no phone number echoed
    assert seen == {"secret": "s" * 32, "url": "http://127.0.0.1:7878/send"}


# ===========================================================================
# 6. API
# ===========================================================================
def test_contact_validation() -> None:
    from pydantic import ValidationError

    from backend.api.safety import ContactCreateRequest

    ok = ContactCreateRequest(name=" Mom ", phone="+216 71 234 5678", channels=["whatsapp"])
    assert (ok.name, ok.phone) == ("Mom", "+216 71 234 5678")
    tg = ContactCreateRequest(name="Dad", telegram_user_id="123456",
                              channels=["telegram", "email", "telegram"])
    assert tg.channels == ["telegram"]
    bad = [
        dict(name="X", phone="call+21612345678", channels=["whatsapp"]),
        dict(name="X", phone="+12", channels=["whatsapp"]),
        dict(name="X", phone="+" + "1" * 20, channels=["whatsapp"]),
        dict(name="X", phone="+216; rm -rf /", channels=["whatsapp"]),
        dict(name="X", phone="+21612345678", channels=[]),
        dict(name="X", phone="+21612345678", channels=["evil"]),
        dict(name="X", phone="+21612345678", channels=["telegram"]),  # no chat id
        dict(name="X", telegram_user_id="123", channels=["whatsapp"]),  # no phone
        dict(name="X", telegram_user_id="12ab", channels=["telegram"]),
        dict(name="X\x00", phone="+21612345678", channels=["whatsapp"]),
        dict(name="   ", phone="+21612345678", channels=["whatsapp"]),
    ]
    for fields in bad:
        with pytest.raises(ValidationError):
            ContactCreateRequest(**fields)


@pytest.fixture()
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """FastAPI app with only the safety router and a fake registry."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import backend.pipeline as pipeline_pkg
    from backend.api import safety as safety_api

    sm, store, _ = make_monitor(tmp_path, FakeBus())
    fake_registry = types.SimpleNamespace(safety_monitor=sm, safety_store=store)
    monkeypatch.setitem(sys.modules, "backend.pipeline.registry", fake_registry)
    monkeypatch.setattr(pipeline_pkg, "registry", fake_registry, raising=False)
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "")
    monkeypatch.setattr(safety_api, "_limiter", safety_api.RateLimiter(max_requests=6))
    app = FastAPI()
    app.include_router(safety_api.router)
    client = TestClient(app)
    yield client, sm, store
    sm.cancel_external()


def test_api_requires_token_everywhere_when_configured(api, monkeypatch) -> None:
    from starlette.websockets import WebSocketDisconnect

    client, _, _ = api
    monkeypatch.setattr(config, "AEROGRAPH_AUTH_TOKEN", "t" * 32)
    for method, path in [("get", "/v1/safety/status"), ("get", "/v1/safety/incidents"),
                         ("get", "/v1/safety/contacts"), ("post", "/v1/safety/cancel"),
                         ("post", "/v1/safety/test_alert")]:
        assert getattr(client, method)(path).status_code == 401, path
    auth = {"Authorization": "Bearer " + "t" * 32}
    assert client.get("/v1/safety/status", headers=auth).status_code == 200

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/v1/safety/events") as ws:
            ws.receive_json()
    assert exc.value.code == 4401
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            "/v1/safety/events", subprotocols=["aerograph", "auth.wrong"]
        ) as ws:
            ws.receive_json()
    assert exc.value.code == 4401
    with client.websocket_connect(
        "/v1/safety/events", subprotocols=["aerograph", "auth." + "t" * 32]
    ) as ws:
        assert ws.accepted_subprotocol == "aerograph"
        assert ws.receive_json()["type"] == "snapshot"


def test_api_alert_cycle_and_events(api) -> None:
    client, sm, store = api
    with client.websocket_connect("/v1/safety/events") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and snap["data"]["state"] == "monitoring"
        r = client.post("/v1/safety/test_alert")
        assert r.status_code == 200 and r.json()["incident_id"].startswith("inc_")
        state = ws.receive_json()
        assert state == {**state, "type": "state", "from": "monitoring", "to": "confirming"}
        assert ws.receive_json()["type"] == "confirming"
        assert client.post("/v1/safety/test_alert").status_code == 409
        r = client.post("/v1/safety/voice_heard", json={"text": "I'm not okay"})
        assert r.json()["classification"] == "distress"
        types_seen = set()
        while "escalated" not in types_seen:
            types_seen.add(ws.receive_json()["type"])
        assert {"heard", "escalating"} <= types_seen
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_api_cancel_is_never_rate_limited(api) -> None:
    client, sm, _ = api
    for _ in range(10):
        assert client.post("/v1/safety/cancel").status_code == 200
    for _ in range(6):
        client.post("/v1/safety/voice_heard", json={"text": "hello"})
    assert client.post("/v1/safety/voice_heard", json={"text": "hello"}).status_code == 429


def test_api_contacts_crud_and_id_validation(api) -> None:
    client, _, _ = api
    r = client.post("/v1/safety/contacts", json={
        "name": "Mom", "phone": "+21612345678", "channels": ["whatsapp"],
    })
    assert r.status_code == 200
    cid = r.json()["id"]
    assert client.post("/v1/safety/contacts", json={"name": "X", "channels": []}).status_code == 422
    assert client.delete("/v1/safety/contacts/bad.id").status_code == 400
    assert client.delete("/v1/safety/contacts/c_doesnotexist").status_code == 404
    assert client.delete(f"/v1/safety/contacts/{cid}").status_code == 200


def test_api_voice_audio(api, monkeypatch) -> None:
    client, sm, store = api
    files = {"audio": ("a.webm", b"\x1a" * 100, "audio/webm")}
    assert client.post("/v1/safety/voice_audio", files=files).status_code == 409
    sm.trigger_test_alert()
    monkeypatch.setattr(sm, "_stt_transcribe", lambda audio, mime_type="": "I'm okay")
    r = client.post("/v1/safety/voice_audio", files=files)
    assert r.status_code == 200
    assert r.json()["classification"] == "ok" and r.json()["state"] == "cooldown"
    sm._state = SafetyState.CONFIRMING  # size limit is checked while confirming
    big = {"audio": ("a.webm", b"\x00" * (2 * 1024 * 1024 + 1), "audio/webm")}
    assert client.post("/v1/safety/voice_audio", files=big).status_code == 413
    sm._state = SafetyState.COOLDOWN


def test_api_voice_audio_reaches_the_follow_up_after_an_alert(api, monkeypatch) -> None:
    client, sm, store = api
    files = {"audio": ("a.webm", b"\x1a" * 100, "audio/webm")}
    monkeypatch.setattr(sm._notifier_bus, "follow_up_channels", lambda: {"telegram"},
                        raising=False)
    sm.trigger_test_alert()
    sm.push_heard_text("help")
    assert wait_for(resolved(store))
    assert sm.state is SafetyState.COOLDOWN
    monkeypatch.setattr(sm, "_stt_transcribe",
                        lambda audio, mime_type="": "tell my contacts I'm okay")
    r = client.post("/v1/safety/voice_audio", files=files)
    assert r.status_code == 200
    assert wait_for(lambda: "follow_up" in last_incident(store))
    # Nothing left to say once the update went out.
    assert client.post("/v1/safety/voice_audio", files=files).status_code == 409
    r = client.post("/v1/safety/voice_heard", json={"text": "I'm okay"})
    assert r.json()["accepted"] is False


def test_api_voice_audio_after_an_alert_says_when_words_were_not_for_it(api, monkeypatch) -> None:
    client, sm, store = api
    files = {"audio": ("a.webm", b"\x1a" * 100, "audio/webm")}
    monkeypatch.setattr(sm._notifier_bus, "follow_up_channels", lambda: {"telegram"},
                        raising=False)
    sm.trigger_test_alert()
    sm.push_heard_text("help")
    assert wait_for(resolved(store))
    monkeypatch.setattr(sm, "_stt_transcribe", lambda audio, mime_type="": "where is my mug")
    r = client.post("/v1/safety/voice_audio", files=files).json()
    assert r["handled"] is False and r["transcription"] == "where is my mug"
    monkeypatch.setattr(sm, "_stt_transcribe", lambda audio, mime_type="": "I'm okay")
    assert client.post("/v1/safety/voice_audio", files=files).json()["handled"] is True


# Falls and help requests from the phone
# ===========================================================================
def test_fall_report_starts_the_usual_check(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, FakeBus())
    sub_id, events = sm.events.subscribe(maxsize=64)
    assert sm.report_fall("phone-accelerometer") is True
    assert sm.state is SafetyState.CONFIRMING
    assert any(e["type"] == "confirming" for e in events)
    incident = last_incident(store)
    assert incident["trigger"] == "fall reported by phone-accelerometer" and incident["is_test"] is False
    assert sm.report_fall("phone-accelerometer") is False
    sm.cancel_external()
    sm.events.unsubscribe(sub_id)


def test_help_request_alerts_now_without_asking(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, hooks = make_monitor(tmp_path, bus, confirmation_s=30.0)
    sub_id, events = sm.events.subscribe(maxsize=64)
    started = time.time()
    assert sm.request_help("phone-voice") is True
    assert wait_for(resolved(store), timeout=5.0)
    assert time.time() - started < 5.0, "a help request must not wait for the confirmation window"
    incident = last_incident(store)
    assert incident["outcome"] == OUTCOME_SENT and incident["trigger"] == "help requested by phone-voice"
    payload = bus.calls[0][1]
    assert payload.kind == "distress" and payload.is_test is False
    assert not [e for e in events if e["type"] == "confirming"]
    assert "Are you okay" not in " ".join(hooks.spoken)
    sm.events.unsubscribe(sub_id)


def test_help_during_a_pending_check_escalates_that_check(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, _ = make_monitor(tmp_path, bus)
    assert sm.report_fall("phone-accelerometer")
    assert sm.request_help("phone-voice") is True
    assert wait_for(resolved(store))
    assert len(store.list_incidents()) == 1 and len(bus.calls) == 1
    assert bus.calls[0][1].kind == "distress"


def test_help_is_not_blocked_by_the_cooldown_of_an_earlier_alert(tmp_path: Path) -> None:
    bus = FakeBus("ok")
    sm, store, _ = make_monitor(tmp_path, bus)
    assert sm.request_help("phone-voice")
    assert wait_for(lambda: sm.state is SafetyState.COOLDOWN)
    assert sm.report_fall("phone-accelerometer") is False
    assert sm.request_help("phone-voice") is True
    assert wait_for(lambda: len(bus.calls) == 2)


def test_api_fall_and_help(api) -> None:
    client, sm, store = api
    r = client.post("/v1/safety/fall", json={"source": "phone-accelerometer"})
    assert r.status_code == 200 and r.json()["state"] == "confirming"
    assert client.post("/v1/safety/fall", json={"source": "phone-accelerometer"}).status_code == 409
    assert client.post("/v1/safety/help", json={"source": "phone voice!"}).status_code == 422
    r = client.post("/v1/safety/help", json={"source": "phone-voice"})
    assert r.status_code == 200 and r.json()["requested"] is True
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT
    codes = [client.post("/v1/safety/fall", json={"source": "x"}).status_code for _ in range(35)]
    assert 429 in codes
