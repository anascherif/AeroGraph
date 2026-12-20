"""Notifier contracts — the protocol every notifier implements.

Three notifiers ship in this release:
  - TelegramNotifier  (primary)
  - WhatsAppNotifier  (via local whatsapp-web.js bridge)
  - TwilioNotifier    (env-guarded, dry-run by default)

The NotifierBus (notifier_bus.py) fans out to all enabled notifiers in
parallel via asyncio.gather(..., return_exceptions=True). The failure of
any single notifier does NOT abort the others — that's a hard contract here.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


# Why the alert went out. Drives the wording family members see.
ALERT_KIND_NO_RESPONSE = "no_response"   # signals fired and nobody answered
ALERT_KIND_DISTRESS = "distress"         # the wearer said something like "help"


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

    def summary_text(self) -> str:
        """The message family members receive (Telegram, WhatsApp)."""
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


def summarize_results(results: dict[str, list[SendResult]]) -> dict[str, dict]:
    """Per-channel counts for incident records and the dashboard."""
    out: dict[str, dict] = {}
    for channel, items in results.items():
        out[channel] = {
            "sent": sum(1 for r in items if r.success and not r.skipped),
            "failed": sum(1 for r in items if not r.success and not r.skipped),
            "skipped": sum(1 for r in items if r.skipped),
            "details": [
                {
                    "contact_id": r.contact_id,
                    "ok": bool(r.success and not r.skipped),
                    "skipped": r.skipped,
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


@runtime_checkable
class Notifier(Protocol):
    """A notifier sends one payload to one or more contacts over one channel.

    All implementations MUST be safe to call concurrently. Exceptions should
    be caught internally and surfaced as SendResult(success=False, detail=...).
    Returning a non-success result never aborts the bus.
    """

    name: str  # "telegram" | "whatsapp" | "twilio"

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
