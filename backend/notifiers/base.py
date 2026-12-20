"""Notifier contracts: the protocol every notifier implements.

Three notifiers ship:
  - TelegramNotifier  (primary)
  - WhatsAppNotifier  (via the local whatsapp-web.js bridge)
  - TwilioNotifier    (optional paid voice call, off unless configured)

The NotifierBus (notifier_bus.py) sends to every contact on every channel in
parallel, each send with its own time limit. A failure or a slow send on one
channel never aborts or delays the others.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


# Why the alert went out. Drives the wording family members see.
ALERT_KIND_NO_RESPONSE = "no_response"   # signals fired and nobody answered
ALERT_KIND_DISTRESS = "distress"         # the wearer said something like "help"
ALERT_KIND_ALL_CLEAR = "all_clear"       # follow-up: the wearer now says they're okay


@dataclass
class AlertPayload:
    """Bundled context for a single alert fan-out."""
    incident_id: str
    user_name: str
    location_name: str
    session_id: str
    started_at: float
    trigger: str
    keyframes_jpeg: list[bytes] = field(default_factory=list)
    kind: str = ALERT_KIND_NO_RESPONSE
    is_test: bool = False

    def who(self) -> str:
        return self.user_name.strip() or "Someone who listed you as an emergency contact"

    def when(self) -> str:
        return time.strftime("%H:%M on %a %d %b", time.localtime(self.started_at))

    def where(self) -> str:
        loc = self.location_name.strip()
        return f"{loc} (last known place)" if loc else "unknown location"

    def what(self) -> str:
        if self.kind == ALERT_KIND_DISTRESS:
            return "asked for help when AeroGraph checked on them"
        return "may have fallen or be unwell, and did not answer a check-in"

    @property
    def is_follow_up(self) -> bool:
        return self.kind == ALERT_KIND_ALL_CLEAR

    def summary_text(self) -> str:
        """The message family members receive (Telegram, WhatsApp)."""
        if self.is_follow_up:
            test = " (test)" if self.is_test else ""
            return (
                f"AeroGraph update{test}: {self.who()} now says they're okay.\n"
                f"This follows the alert from {self.when()}. "
                "A quick call to check on them is still a good idea.\n"
                f"Ref: {self.incident_id}"
            )
        if self.is_test:
            return (
                "AeroGraph test alert - no action needed.\n"
                f"This is a practice run of the safety check for {self.who()}. "
                f"Sent {self.when()} from {self.where()}.\n"
                f"Ref: {self.incident_id}"
            )
        return (
            f"AeroGraph safety alert: {self.who()} {self.what()}.\n"
            f"When: {self.when()}\n"
            f"Where: {self.where()}\n"
            "Please call or check on them now. If you cannot reach them, ask "
            "someone nearby to check or contact local emergency services.\n"
            f"Ref: {self.incident_id}"
        )

    def spoken_text(self) -> str:
        """Short version for voice notes and phone calls (about 10 seconds)."""
        if self.is_follow_up:
            return f"AeroGraph update. {self.who()} now says they're okay."
        if self.is_test:
            return f"This is an AeroGraph test alert for {self.who()}. No action is needed."
        return (
            f"AeroGraph safety alert. {self.who()} {self.what()}. "
            f"Last known place: {self.where()}, at "
            f"{time.strftime('%H:%M', time.localtime(self.started_at))}. "
            "Please call or check on them now."
        )


@dataclass
class Contact:
    id: str
    name: str
    phone: str = ""
    telegram_user_id: str = ""
    telegram_username: str = ""
    channels: list[str] = field(default_factory=list)
    notes: str = ""


@dataclass
class SendResult:
    """Outcome of one send to one contact over one channel.

    ``success`` means the message was actually handed to the provider.
    ``skipped`` marks channels that were never attempted (not configured,
    dry-run); they are neither a delivery nor a failure.
    """
    notifier: str          # "telegram" | "whatsapp" | "twilio"
    contact_id: str
    success: bool
    detail: str = ""       # short reason, never a phone number or token
    skipped: bool = False
    # The send ran out of time. It may still have arrived, so it is reported
    # as "unknown" rather than as a plain failure.
    timed_out: bool = False


def summarize_results(results: dict[str, list[SendResult]]) -> dict[str, dict]:
    """Per-channel counts for incident records and the dashboard."""
    out: dict[str, dict] = {}
    for channel, items in results.items():
        out[channel] = {
            "sent": sum(1 for r in items if r.success and not r.skipped),
            "failed": sum(1 for r in items if not r.success and not r.skipped),
            "skipped": sum(1 for r in items if r.skipped),
            "timed_out": sum(1 for r in items if r.timed_out),
            "details": [
                {
                    "contact_id": r.contact_id,
                    "ok": bool(r.success and not r.skipped),
                    "skipped": r.skipped,
                    "timed_out": r.timed_out,
                    "detail": r.detail[:200],
                }
                for r in items
            ],
        }
    return out


def delivered_count(results: dict[str, list[SendResult]]) -> int:
    return sum(
        1 for items in results.values() for r in items if r.success and not r.skipped
    )


def timed_out_count(results: dict[str, list[SendResult]]) -> int:
    return sum(1 for items in results.values() for r in items if r.timed_out)


def delivered_contact_ids(results: dict[str, list[SendResult]]) -> list[str]:
    """Ids of contacts that got the message on at least one channel, in order."""
    seen: dict[str, None] = {}
    for items in results.values():
        for r in items:
            if r.success and not r.skipped and r.contact_id:
                seen.setdefault(r.contact_id, None)
    return list(seen)


@runtime_checkable
class Notifier(Protocol):
    """A notifier sends one payload to one or more contacts over one channel.

    All implementations MUST be safe to call concurrently. Exceptions should
    be caught internally and surfaced as SendResult(success=False, detail=...).
    Returning a non-success result never aborts the bus.
    """

    name: str  # "telegram" | "whatsapp" | "twilio"

    # Optional: ``def follow_up_ready(self) -> bool`` returns True when the
    # channel is configured to send a short text update after an alert
    # (``ALERT_KIND_ALL_CLEAR``). Notifiers without it never get follow-ups.

    async def send(
        self,
        contacts: list[Contact],
        payload: AlertPayload,
    ) -> list[SendResult]:
        """Fan out within this notifier's own channel."""
        ...


def filter_contacts_for_channel(
    contacts: list[Contact], channel: str
) -> list[Contact]:
    """Return contacts whose `channels` list explicitly opts into `channel`,
    OR (when no channels selected for a contact) include them — we treat
    opt-in as the safe default to ensure contacts don't miss alerts by
    forgetting to configure channels.

    EXCEPTION: the ``"call"`` channel (Twilio outbound voice) does NOT
    participate in the empty-channels shorthand. A paid phone call to a
    landline or non-consenting number is a real-world consent violation
    (TCPA in the US, similar rules elsewhere), so a contact must explicitly
    list ``"call"`` in their channels to receive a phone call. This makes
    the safe-by-default behaviour narrower but more correct.
    """
    out = []
    for c in contacts:
        if not c.channels:
            # Empty channels = safe low-friction default. Telegram and
            # WhatsApp are reversible / no-cost. Twilio outbound calls are
            # excluded by this default — see the docstring above.
            if channel == "call":
                continue
            out.append(c)
            continue
        if channel in c.channels:
            out.append(c)
    return out
