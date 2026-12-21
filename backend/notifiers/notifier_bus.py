"""NotifierBus: sends one AlertPayload to every contact on every channel.

    results = await bus.send_all(contacts, payload)   # {"telegram": [SendResult, ...], ...}

Each (channel, contact) pair is its own task with its own time limit, so a
slow Telegram voice-note upload to one person never delays, cancels or hides
the message already delivered to another. A send that runs out of time is
reported with ``timed_out=True``: it may still arrive, so callers must not
call it a failure without saying so. A notifier that raises becomes a failed
result for that contact; it never aborts the others.

A channel that is not configured reports its contacts as ``skipped``, so the
bus always asks every notifier and lets each decide.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Iterable

from backend.notifiers.base import (
    AlertPayload,
    Contact,
    Notifier,
    SendResult,
)
from backend.notifiers.telegram import TelegramNotifier
from backend.notifiers.twilio import TwilioNotifier
from backend.notifiers.whatsapp import WhatsAppNotifier
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.notifier_bus")

# Telegram's text goes out within ~40 s at worst and its photos and voice
# note get a bounded budget after that (see telegram.py); WhatsApp and
# Twilio finish well inside this.
DEFAULT_SEND_TIMEOUT_S = 80.0


class NotifierBus:
    def __init__(
        self,
        notifiers: Iterable[Notifier] | None = None,
        *,
        send_timeout_s: float = DEFAULT_SEND_TIMEOUT_S,
    ) -> None:
        if notifiers is None:
            notifiers = [TelegramNotifier(), WhatsAppNotifier(), TwilioNotifier()]
        self._notifiers: list[Notifier] = list(notifiers)
        self.send_timeout_s = send_timeout_s
        logger.info("NotifierBus ready: %s", ", ".join(n.name for n in self._notifiers))

    @property
    def max_duration_s(self) -> float:
        """Upper bound on one ``send_all``: every send runs in parallel."""
        return self.send_timeout_s

    def follow_up_channels(self) -> set[str]:
        """Channels that can send a short "they're okay" update right now."""
        ready: set[str] = set()
        for n in self._notifiers:
            check = getattr(n, "follow_up_ready", None)
            try:
                if callable(check) and check():
                    ready.add(n.name)
            except Exception:
                logger.exception("NotifierBus: %s.follow_up_ready failed", n.name)
        return ready

    async def send_all(
        self,
        contacts: list[Contact],
        payload: AlertPayload,
    ) -> dict[str, list[SendResult]]:
        """Send to every contact on every channel in parallel."""
        if not contacts:
            logger.warning("NotifierBus.send_all called with no contacts; nothing sent")
            return {n.name: [] for n in self._notifiers}

        pairs = [(n, c) for n in self._notifiers for c in contacts]
        results = await asyncio.gather(
            *(self._send_one(n, c, payload) for n, c in pairs)
        )
        out: dict[str, list[SendResult]] = {n.name: [] for n in self._notifiers}
        for (notifier, _contact), items in zip(pairs, results, strict=False):
            out[notifier.name].extend(items)
        for name, items in out.items():
            sent = sum(1 for r in items if r.success and not r.skipped)
            skipped = sum(1 for r in items if r.skipped)
            timed_out = sum(1 for r in items if r.timed_out)
            logger.info(
                "NotifierBus: %s sent=%d failed=%d skipped=%d timed_out=%d",
                name, sent, len(items) - sent - skipped, skipped, timed_out,
            )
        return out

    async def _send_one(
        self, notifier: Notifier, contact: Contact, payload: AlertPayload,
    ) -> list[SendResult]:
        """One channel, one contact, bounded in time. Never raises except
        when the caller itself is cancelled."""
        try:
            res = await asyncio.wait_for(
                notifier.send([contact], payload), timeout=self.send_timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "NotifierBus: %s send to %s timed out after %.0fs",
                notifier.name, contact.id, self.send_timeout_s,
            )
            return [SendResult(
                notifier=notifier.name, contact_id=contact.id, success=False,
                timed_out=True,
                detail=f"timed out after {self.send_timeout_s:.0f}s; it may still arrive",
            )]
        except asyncio.CancelledError:
            raise
        except Exception as e:
            message = redact_secrets(f"{type(e).__name__}: {e}")
            logger.error("NotifierBus: %s crashed: %s", notifier.name, message)
            return [SendResult(
                notifier=notifier.name, contact_id=contact.id, success=False,
                detail=f"notifier crashed: {message}"[:200],
            )]
        if not isinstance(res, list):
            return [SendResult(
                notifier=notifier.name, contact_id=contact.id, success=False,
                detail=f"notifier returned {type(res).__name__}",
            )]
        return res
