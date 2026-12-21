"""Escalation honesty, notifier time limits and the post-alert follow-up.

Runs without python-telegram-bot or Twilio: notifiers are fakes, and the
Telegram notifier gets a fake bot.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from backend.notifiers.base import AlertPayload, Contact, SendResult
from backend.notifiers.notifier_bus import NotifierBus
from backend.pipeline.safety_monitor import (
    OUTCOME_ERROR,
    OUTCOME_FAILED,
    OUTCOME_SENT,
    FollowUpUnavailable,
    SafetyState,
    SpeechToTextUnavailable,
)
from backend.test_safety import FakeBus, Hooks, last_incident, make_monitor, resolved, wait_for


def _payload(**kw: Any) -> AlertPayload:
    base = dict(incident_id="inc_x", user_name="Sami", location_name="kitchen",
                session_id="s1", started_at=1_700_000_000.0, trigger="t")
    base.update(kw)
    return AlertPayload(**base)


class ScriptedNotifier:
    """Returns success for each contact after ``delay`` seconds (per contact)."""

    def __init__(self, name: str, delays: dict[str, float] | None = None,
                 raise_for: set[str] | None = None, follow_up: bool = True) -> None:
        self.name = name
        self.delays = delays or {}
        self.raise_for = raise_for or set()
        self.follow_up = follow_up
        self.payloads: list[tuple[str, AlertPayload]] = []

    def follow_up_ready(self) -> bool:
        return self.follow_up

    async def send(self, contacts: list[Contact], payload: AlertPayload) -> list[SendResult]:
        out = []
        for c in contacts:
            if c.id in self.raise_for:
                raise RuntimeError("boom 123456789:" + "A" * 35)
            await asyncio.sleep(self.delays.get(c.id, 0.0))
            self.payloads.append((c.id, payload))
            out.append(SendResult(self.name, c.id, True, "sent"))
        return out


CONTACTS = [Contact(id="c1", name="A"), Contact(id="c2", name="B")]


# ===========================================================================
# NotifierBus
# ===========================================================================
def test_bus_times_out_each_send_and_keeps_the_others() -> None:
    slow = ScriptedNotifier("telegram", delays={"c2": 5.0})
    fast = ScriptedNotifier("whatsapp")
    bus = NotifierBus([slow, fast], send_timeout_s=0.2)
    out = asyncio.run(bus.send_all(CONTACTS, _payload()))
    tg = {r.contact_id: r for r in out["telegram"]}
    assert tg["c1"].success and not tg["c1"].timed_out
    assert not tg["c2"].success and tg["c2"].timed_out and "may still arrive" in tg["c2"].detail
    assert all(r.success for r in out["whatsapp"])


def test_bus_turns_a_crash_into_a_failed_result_without_secrets() -> None:
    bus = NotifierBus([ScriptedNotifier("telegram", raise_for={"c1"})], send_timeout_s=1.0)
    out = asyncio.run(bus.send_all(CONTACTS, _payload()))
    by_id = {r.contact_id: r for r in out["telegram"]}
    assert not by_id["c1"].success and "crashed" in by_id["c1"].detail
    assert "AAAAAAAA" not in by_id["c1"].detail
    assert by_id["c2"].success


def test_bus_reports_follow_up_channels() -> None:
    bus = NotifierBus([ScriptedNotifier("telegram"), ScriptedNotifier("twilio", follow_up=False),
                       types.SimpleNamespace(name="legacy")])
    assert bus.follow_up_channels() == {"telegram"}


# ===========================================================================
# Telegram: the text is the alert; photos and voice are time-boxed extras
# ===========================================================================
class FakeBot:
    def __init__(self, *, fail_text: bool = False, slow_extras: float = 0.0) -> None:
        self.fail_text = fail_text
        self.slow_extras = slow_extras
        self.calls: list[str] = []
        self.text_kwargs: dict[str, Any] = {}

    async def send_message(self, chat_id: str, text: str, **kw: Any) -> None:
        if self.fail_text:
            raise RuntimeError("network down")
        self.calls.append("text")
        self.text_kwargs = kw

    async def send_media_group(self, chat_id: str, media: list) -> None:
        await asyncio.sleep(self.slow_extras)
        self.calls.append("photos")

    async def send_photo(self, chat_id: str, photo: Any) -> None:
        self.calls.append("photo")

    async def send_voice(self, chat_id: str, voice: Any, **kw: Any) -> None:
        self.calls.append("voice")


@pytest.fixture()
def telegram_env(monkeypatch: pytest.MonkeyPatch):
    from backend.notifiers import telegram

    fake_module = types.SimpleNamespace(InputMediaPhoto=lambda media, caption=None: media)
    monkeypatch.setitem(sys.modules, "telegram", fake_module)
    monkeypatch.setattr(telegram, "TELEGRAM_BOT_TOKEN", "1:" + "x" * 30)
    monkeypatch.setattr(telegram.TelegramNotifier, "_render_voice", staticmethod(lambda text: None))

    def use(bot: FakeBot) -> Any:
        monkeypatch.setattr(telegram, "_bot", bot)
        return telegram.TelegramNotifier()

    return telegram, use


def test_telegram_text_counts_even_when_extras_time_out(telegram_env, monkeypatch) -> None:
    telegram, use = telegram_env
    monkeypatch.setattr(telegram, "_EXTRAS_BUDGET_S", 0.1)
    bot = FakeBot(slow_extras=2.0)
    res = asyncio.run(use(bot).send(
        [Contact(id="c1", name="A", telegram_user_id="42", channels=["telegram"])],
        _payload(keyframes_jpeg=[b"jpg"]),
    ))
    assert res[0].success and "timed out" in res[0].detail
    assert bot.calls == ["text"]
    assert bot.text_kwargs.get("read_timeout")  # the text has its own limits


def test_telegram_failed_text_is_a_failure(telegram_env) -> None:
    _, use = telegram_env
    res = asyncio.run(use(FakeBot(fail_text=True)).send(
        [Contact(id="c1", name="A", telegram_user_id="42", channels=["telegram"])], _payload(),
    ))
    assert not res[0].success and "network down" in res[0].detail


def test_telegram_follow_up_is_text_only(telegram_env) -> None:
    _, use = telegram_env
    bot = FakeBot()
    notifier = use(bot)
    res = asyncio.run(notifier.send(
        [Contact(id="c1", name="A", telegram_user_id="42", channels=["telegram"])],
        _payload(kind="all_clear", keyframes_jpeg=[b"jpg"]),
    ))
    assert res[0].success and bot.calls == ["text"]
    assert notifier.follow_up_ready()


def test_follow_up_wording_and_twilio_skips_it(monkeypatch) -> None:
    from backend.notifiers import twilio

    p = _payload(kind="all_clear")
    assert "now says they're okay" in p.summary_text() and "Ref: inc_x" in p.summary_text()
    assert "okay" in p.spoken_text()
    monkeypatch.setattr(twilio, "TWILIO_SID", "AC" + "1" * 32)
    res = asyncio.run(twilio.TwilioNotifier().send(
        [Contact(id="c1", name="A", phone="+15550001111", channels=["call"])], p,
    ))
    assert res[0].skipped and not twilio.TwilioNotifier().follow_up_ready()


# ===========================================================================
# Escalation outcomes are honest, and the wearer always hears one
# ===========================================================================
class ResultsBus:
    """Returns canned results; ``follow_up`` lists channels for updates."""

    def __init__(self, results: dict[str, list[SendResult]] | None = None,
                 follow_up: set[str] | None = None, raise_exc: bool = False) -> None:
        self.results = results
        self.follow_up = follow_up if follow_up is not None else {"telegram"}
        self.raise_exc = raise_exc
        self.calls: list[tuple[list[Contact], AlertPayload]] = []
        self.max_duration_s = 1.0

    def follow_up_channels(self) -> set[str]:
        return set(self.follow_up)

    async def send_all(self, contacts: list[Contact], payload: AlertPayload) -> dict:
        self.calls.append((contacts, payload))
        if self.raise_exc:
            raise RuntimeError("bus exploded")
        if self.results is not None and payload.kind != "all_clear":
            return self.results
        return {"telegram": [SendResult("telegram", c.id, True, "sent") for c in contacts]}


def _escalate_now(sm) -> None:
    assert sm.trigger_test_alert()
    sm.push_heard_text("help")


def test_timed_out_sends_are_reported_as_unknown(tmp_path: Path) -> None:
    bus = ResultsBus({"telegram": [SendResult("telegram", "x", False, "timed out",
                                              timed_out=True)]})
    sm, store, hooks = make_monitor(tmp_path, bus)
    events: list[dict] = []
    sid, q = sm.events.subscribe()
    _escalate_now(sm)
    assert wait_for(resolved(store))
    inc = last_incident(store)
    assert inc["outcome"] == OUTCOME_FAILED and "may still arrive" in inc["note"]
    assert inc["channels"]["telegram"]["timed_out"] == 1
    assert wait_for(lambda: any("could not confirm" in s for s in hooks.spoken))
    events.extend(q)
    escalated = next(e for e in events if e["type"] == "escalated")
    assert escalated["timed_out"] == 1 and escalated["channels"]["telegram"]["timed_out"] == 1


def test_partial_delivery_counts_as_sent_and_says_who_was_reached(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus(), contacts=2)
    ids = [c["id"] for c in store.list_contacts()]
    sm._notifier_bus.results = {"telegram": [
        SendResult("telegram", ids[0], True, "sent"),
        SendResult("telegram", ids[1], False, "timed out", timed_out=True),
    ]}
    _escalate_now(sm)
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT
    assert wait_for(lambda: any("I reached 1 of your 2" in s for s in hooks.spoken))


def test_bus_crash_is_recorded_and_spoken(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus(raise_exc=True))
    _escalate_now(sm)
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_ERROR
    assert wait_for(lambda: any("Please call for help" in s for s in hooks.spoken))
    assert sm.state is SafetyState.COOLDOWN


def test_hung_bus_is_cut_off_by_the_monitor_and_spoken(tmp_path: Path, monkeypatch) -> None:
    from backend.pipeline import safety_monitor

    gate = threading.Event()
    bus = FakeBus(gate=gate)
    bus.max_duration_s = 0.1  # type: ignore[attr-defined]
    monkeypatch.setattr(safety_monitor, "_SEND_MARGIN_S", 0.1)
    sm, store, hooks = make_monitor(tmp_path, bus)
    _escalate_now(sm)
    assert wait_for(resolved(store), timeout=5.0)
    gate.set()
    assert last_incident(store)["outcome"] == OUTCOME_ERROR
    assert any("Please call for help" in s for s in hooks.spoken)


def test_send_without_server_loop_gives_up_at_its_limit(tmp_path: Path, monkeypatch) -> None:
    from backend.pipeline import safety_monitor

    release = threading.Event()

    class ThreadBlockingBus:
        max_duration_s = 0.1

        async def send_all(self, contacts: list, payload: Any) -> dict:
            await asyncio.to_thread(release.wait, 3.0)
            return {}

    monkeypatch.setattr(safety_monitor, "_SEND_MARGIN_S", 0.1)
    sm, _, _ = make_monitor(tmp_path, ThreadBlockingBus())
    t0 = time.monotonic()
    try:
        with pytest.raises((TimeoutError, asyncio.TimeoutError)):
            sm._send([], None)
        elapsed = time.monotonic() - t0
    finally:
        release.set()
    assert elapsed < 1.5, f"_send waited {elapsed:.1f}s for a thread it had given up on"


def test_worker_crash_is_spoken(tmp_path: Path, monkeypatch) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus())

    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("worker bug")

    monkeypatch.setattr(sm, "_escalate", boom)
    _escalate_now(sm)
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_ERROR
    assert wait_for(lambda: any("Please call for help" in s for s in hooks.spoken))


def test_unclear_answer_gets_one_reprompt(tmp_path: Path) -> None:
    sm, _, hooks = make_monitor(tmp_path, ResultsBus())
    sm.trigger_test_alert()
    sm._last_reprompt = 0.0
    sm.push_heard_text("what")
    sm.push_heard_text("huh")
    assert sum("didn't catch that" in s for s in hooks.spoken) == 1
    sm.cancel_external()


# ===========================================================================
# After an alert: "I'm okay" is told help is on the way, and can follow up
# ===========================================================================
def _alerted(tmp_path: Path, bus: ResultsBus | None = None):
    sm, store, hooks = make_monitor(tmp_path, bus or ResultsBus())
    _escalate_now(sm)
    assert wait_for(resolved(store))
    return sm, store, hooks


def test_okay_after_alert_offers_follow_up_but_sends_nothing(tmp_path: Path) -> None:
    sm, store, hooks = _alerted(tmp_path)
    bus = sm._notifier_bus
    sid, q = sm.events.subscribe()
    sm.push_heard_text("I'm okay")
    assert len(bus.calls) == 1  # only the alert itself
    assert any("Help is already on the way" in s and "tell my contacts" in s
               for s in hooks.spoken)
    offered = [e for e in q if e["type"] == "follow_up_offered"]
    assert offered and offered[0]["available"] is True
    assert sm.status()["follow_up"]["available"] is True


def test_follow_up_not_offered_when_no_channel_can_send_it(tmp_path: Path) -> None:
    sm, _, hooks = _alerted(tmp_path, ResultsBus(follow_up=set()))
    sm.push_heard_text("I'm fine")
    assert any("can't send them an update" in s for s in hooks.spoken)
    assert sm.status()["follow_up"]["available"] is False
    with pytest.raises(FollowUpUnavailable):
        sm.send_all_clear()


def test_tell_my_contacts_sends_update_to_reached_contacts_and_records_it(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus(), contacts=2)
    ids = [c["id"] for c in store.list_contacts()]
    sm._notifier_bus.results = {"telegram": [
        SendResult("telegram", ids[0], True, "sent"),
        SendResult("telegram", ids[1], False, "blocked"),
    ]}
    _escalate_now(sm)
    assert wait_for(resolved(store))
    sm.push_heard_text("tell my contacts I'm okay")
    assert wait_for(lambda: "follow_up" in last_incident(store))
    contacts, payload = sm._notifier_bus.calls[-1]
    assert [c.id for c in contacts] == [ids[0]] and payload.kind == "all_clear"
    assert last_incident(store)["follow_up"]["delivered"] == 1
    assert wait_for(lambda: any("told your emergency contacts" in s for s in hooks.spoken))
    assert sm.status()["follow_up"]["sent"] is True
    with pytest.raises(FollowUpUnavailable):
        sm.send_all_clear()


def test_follow_up_requested_while_sending_goes_out_afterwards(tmp_path: Path) -> None:
    gate = threading.Event()

    class SlowBus(ResultsBus):
        async def send_all(self, contacts, payload):
            if payload.kind != "all_clear":
                await asyncio.to_thread(gate.wait, 5.0)
            return await super().send_all(contacts, payload)

    sm, store, _ = make_monitor(tmp_path, SlowBus())
    _escalate_now(sm)
    assert wait_for(lambda: sm.state is SafetyState.ESCALATING)
    assert sm.send_all_clear()["queued"] is True
    gate.set()
    assert wait_for(lambda: "follow_up" in last_incident(store))
    assert [p.kind for _, p in sm._notifier_bus.calls] == ["distress", "all_clear"]


def test_speech_without_an_alert_does_nothing(tmp_path: Path) -> None:
    sm, _, hooks = make_monitor(tmp_path, ResultsBus())
    sm.push_heard_text("tell my contacts I'm okay")
    assert hooks.spoken == [] and sm._notifier_bus.calls == []
    with pytest.raises(FollowUpUnavailable):
        sm.send_all_clear()


# ===========================================================================
# Speech-to-text for answers
# ===========================================================================
def test_handle_audio_asks_for_language_detection(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def stt(audio: bytes, mime_type: str = "", language: str | None = "en") -> str:
        seen["language"] = language
        return "ça va"

    hooks = Hooks()
    sm, _, _ = make_monitor(tmp_path, ResultsBus(), hooks=hooks)
    sm._stt_transcribe = stt
    sm._stt_takes_language = True
    sm.trigger_test_alert()
    assert sm.handle_audio(b"x")[1].value == "ok"
    assert seen == {"language": None}


def test_handle_audio_raises_when_stt_is_unavailable(tmp_path: Path) -> None:
    sm, _, _ = make_monitor(tmp_path, ResultsBus())

    def stt(audio: bytes, mime_type: str = "") -> str:
        raise RuntimeError("Speech-to-text is unavailable")

    sm._stt_transcribe = stt
    sm._stt_takes_language = False
    with pytest.raises(SpeechToTextUnavailable):
        sm.handle_audio(b"x")


# ===========================================================================
# Answers that must not be lost or misdirected
# ===========================================================================
def test_ok_after_help_in_the_same_check_does_not_cancel(tmp_path: Path, monkeypatch) -> None:
    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    # No worker: the "I'm okay" lands while the check is still pending.
    monkeypatch.setattr(sm, "_confirmation_worker", lambda incident: None)
    assert sm.trigger_test_alert()
    with sm._lock:
        incident = sm._incident
    assert incident is not None
    assert sm.push_heard_text("help").value == "distress"
    assert sm.push_heard_text("I'm okay").value == "ok"
    assert sm.state is SafetyState.CONFIRMING
    assert last_incident(store)["outcome"] == "in_progress"
    sm._escalate(incident, "the wearer asked for help")
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_help_then_okay_escalates(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    assert sm.trigger_test_alert()
    sm.push_heard_text("help")
    sm.push_heard_text("I'm okay")
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_prompt_echo_next_to_a_call_for_help_escalates(tmp_path: Path) -> None:
    from backend.pipeline.safety_answers import CONFIRMATION_PROMPT

    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    assert sm.trigger_test_alert()
    assert sm.push_heard_text(CONFIRMATION_PROMPT + " I fell, call my son").value == "distress"
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_stop_it_never_cancels(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    assert sm.trigger_test_alert()
    sm.push_heard_text("stop")
    assert sm.state is SafetyState.CONFIRMING
    sm.push_heard_text("Stop it!")
    assert wait_for(resolved(store))
    assert last_incident(store)["outcome"] == OUTCOME_SENT


def test_new_check_drops_the_previous_follow_up(tmp_path: Path) -> None:
    sm, store, _ = _alerted(tmp_path)
    first = sm.status()["follow_up"]["incident_id"]
    sm._cooldown_until = 0.0
    assert sm.trigger_test_alert()
    assert sm.status()["follow_up"] is None
    with pytest.raises(FollowUpUnavailable):
        sm.send_all_clear(first)
    # Said during the new check, the request is an answer, not an all-clear.
    assert sm.push_heard_text("tell my contacts I'm okay").value != "ok"
    assert [p.kind for _, p in sm._notifier_bus.calls] == ["distress"]
    sm.cancel_external()


def test_follow_up_belongs_to_the_incident_as_soon_as_it_escalates(tmp_path: Path) -> None:
    gate = threading.Event()

    class SlowBus(ResultsBus):
        async def send_all(self, contacts, payload):
            await asyncio.to_thread(gate.wait, 5.0)
            return await super().send_all(contacts, payload)

    sm, store, _ = _alerted(tmp_path)
    sm._notifier_bus = SlowBus()
    sm._cooldown_until = 0.0
    assert sm.trigger_test_alert()
    current = sm.current_incident_id
    sm.push_heard_text("help")
    assert wait_for(lambda: sm.state is SafetyState.ESCALATING)
    assert sm.status()["follow_up"]["incident_id"] == current
    gate.set()
    assert wait_for(resolved(store))


def test_accepts_speech_while_confirming_and_while_a_follow_up_is_open(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    assert not sm.accepts_speech()
    _escalate_now(sm)
    assert sm.accepts_speech()
    assert wait_for(resolved(store))
    assert sm.accepts_speech()
    sm.push_heard_text("tell my contacts I'm okay")
    assert wait_for(lambda: "follow_up" in last_incident(store))
    assert not sm.accepts_speech()


def test_everything_said_is_published_as_speech(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus())
    sid, q = sm.events.subscribe(maxsize=256)
    _escalate_now(sm)
    assert wait_for(resolved(store))
    assert wait_for(lambda: len([e for e in q if e["type"] == "speech"]) >= 3)
    speech = [e for e in q if e["type"] == "speech"]
    assert [e["kind"] for e in speech][:3] == ["prompt", "alerting", "outcome"]
    assert all(e["server_spoken"] is True for e in speech)
    assert [e["text"] for e in speech] == hooks.spoken
    sm.events.unsubscribe(sid)


def test_server_speech_off_publishes_but_does_not_speak(tmp_path: Path) -> None:
    sm, store, hooks = make_monitor(tmp_path, ResultsBus())
    sm._server_speech = False
    sid, q = sm.events.subscribe(maxsize=256)
    assert sm.trigger_test_alert()
    sm.push_heard_text("I'm okay")
    assert hooks.spoken == []
    kinds = [e["kind"] for e in q if e["type"] == "speech"]
    assert kinds == ["prompt", "cancelled"]
    assert all(e["server_spoken"] is False for e in q if e["type"] == "speech")
    assert sm.server_speech is False


def test_all_clear_works_after_a_help_request(tmp_path: Path) -> None:
    sm, store, _ = make_monitor(tmp_path, ResultsBus())
    assert sm.request_help("phone-voice")
    assert wait_for(resolved(store))
    sm.send_all_clear()
    assert wait_for(lambda: "follow_up" in last_incident(store))
    assert sm._notifier_bus.calls[-1][1].kind == "all_clear"
