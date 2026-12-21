"""Twilio notifier — optional outbound voice call.

This is the only paid channel and it is off by default. It is used only when
TWILIO_SID, TWILIO_TOKEN and TWILIO_FROM are all set. Otherwise each opted-in
contact gets a ``skipped`` SendResult: it is not a delivery (so an incident
is never marked as sent because of it) and not a failure either.

When enabled, for each opted-in contact it places a real voice call that
reads a TTS message to the callee using the TwiML <Say> verb. The call
simply announces the alert and hangs up — no <Gather> DTMF callback is
used because AeroGraph does not advertise a public HTTPS callback URL
(the hack runs locally).

Tunisia note: Twilio does not currently support outbound voice calls to
Tunisian numbers (last checked). Even with creds set, calling a +216 number
will fail. The notifier records the failure and lets the other notifiers
(Telegram, WhatsApp) carry the alert.
"""

from __future__ import annotations

import asyncio
import logging
from xml.sax.saxutils import escape

from backend.config import TWILIO_FROM, TWILIO_SID, TWILIO_TOKEN
from backend.notifiers.base import (
    AlertPayload,
    Contact,
    SendResult,
    filter_contacts_for_channel,
)
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.notifier.twilio")


def _is_configured() -> bool:
    return bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM)


class TwilioNotifier:
    """Stateless outbound-voice notifier.

    Each ``send()`` call constructs a fresh :class:`twilio.rest.Client` per
    contact inside ``asyncio.to_thread`` because ``requests.Session`` (the
    HTTP transport the twilio client uses internally) is NOT thread-safe
    for concurrent use across threads. Sharing one client across contacts
    would corrupt the auth-header / cookie jar — so we don't.
    """

    name = "twilio"

    def follow_up_ready(self) -> bool:
        return False

    async def send(
        self,
        contacts: list[Contact],
        payload: AlertPayload,
    ) -> list[SendResult]:
        targets = filter_contacts_for_channel(contacts, "call")

        if payload.is_follow_up:
            # A second phone call to say "never mind" would alarm more than
            # it reassures; text channels carry the update.
            return [
                SendResult(
                    notifier=self.name, contact_id=c.id, success=False,
                    skipped=True, detail="no follow-up calls",
                )
                for c in targets
            ]

        if not _is_configured():
            if targets:
                logger.info(
                    "TwilioNotifier: not configured; skipping %d call(s) for %s",
                    len(targets), payload.incident_id,
                )
            return [
                SendResult(
                    notifier=self.name, contact_id=c.id, success=False,
                    skipped=True, detail="voice calls not configured",
                )
                for c in targets
            ]

        # Pre-flight: twilio.rest must be importable in this process. Fail
        # fast for all contacts if the dependency is missing.
        try:
            from twilio.rest import Client  # noqa: F401
        except Exception:
            logger.warning("TwilioNotifier: twilio package not installed")
            return [
                SendResult(
                    notifier=self.name, contact_id=c.id,
                    success=False,
                    detail="twilio package not installed",
                )
                for c in targets
            ]

        twiml = self._build_twiml(payload)

        async def _call_one(c: Contact) -> SendResult:
            if not c.phone:
                return SendResult(
                    notifier=self.name, contact_id=c.id,
                    success=False, detail="contact has no phone number",
                )
            try:
                # Fresh Client per call — requests.Session inside twilio
                # is not thread-safe; constructing a Client is cheap.
                client = Client(TWILIO_SID, TWILIO_TOKEN)
                call = await asyncio.to_thread(
                    client.calls.create,
                    to=c.phone,
                    from_=TWILIO_FROM,
                    twiml=twiml,
                    timeout=20,
                )
                return SendResult(
                    notifier=self.name, contact_id=c.id,
                    success=bool(call.sid),
                    detail=f"call_sid={call.sid}" if call.sid else "no sid returned",
                )
            except Exception as e:
                message = redact_secrets(f"{type(e).__name__}: {e}")
                logger.warning("TwilioNotifier: call failed for %s: %s", c.id, message)
                return SendResult(
                    notifier=self.name, contact_id=c.id,
                    success=False, detail=message[:200],
                )

        return list(await asyncio.gather(*(_call_one(c) for c in targets)))

    @staticmethod
    def _build_twiml(payload: AlertPayload) -> str:
        """TwiML that reads the alert twice and hangs up.

        There is no <Gather>: AeroGraph runs locally and exposes no public
        callback URL, so the call can only inform, not take input.
        """
        msg = escape(payload.spoken_text())
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Say voice="Polly.Joanna">{msg}</Say>'
            '<Pause length="1"/>'
            f'<Say voice="Polly.Joanna">Again: {msg}</Say>'
            "</Response>"
        )
