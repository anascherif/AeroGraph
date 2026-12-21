"""WhatsApp notifier — free, works in Tunisia.

Talks to the local whatsapp-web.js bridge in ``notifier-whatsapp/`` (a small
Node.js service that drives WhatsApp Web in headless Chromium). Contract:

  POST {WHATSAPP_BRIDGE_URL}/send
    headers: X-Bridge-Secret: <WHATSAPP_BRIDGE_SECRET>
    body:    {"phone": "<digits>", "text": "...", "images_base64": ["...", ...]}
    reply:   {"ok": bool, "detail": str}

The bridge must run on this machine: a non-loopback ``WHATSAPP_BRIDGE_URL``
is refused so a mis-set environment variable cannot turn alerts (which carry
camera frames) into requests to an arbitrary host. An unreachable bridge
fails fast and is reported per contact; it never blocks the other channels.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Optional

import httpx

from backend import config
from backend.notifiers.base import (
    AlertPayload,
    Contact,
    SendResult,
    filter_contacts_for_channel,
)
from backend.security import check_outbound_url, redact_secrets

logger = logging.getLogger("aerograph.notifier.whatsapp")

_TIMEOUT = httpx.Timeout(connect=3.0, read=20.0, write=10.0, pool=2.0)


def bridge_url() -> Optional[str]:
    """The validated bridge base URL, or None if unset or not loopback."""
    raw = config.WHATSAPP_BRIDGE_URL
    if not raw:
        return None
    try:
        return check_outbound_url(raw, require_loopback=True)
    except ValueError as e:
        logger.error("WHATSAPP_BRIDGE_URL rejected (%s); WhatsApp alerts disabled", e)
        return None


def _headers() -> dict[str, str]:
    return {"X-Bridge-Secret": config.WHATSAPP_BRIDGE_SECRET}


class WhatsAppNotifier:
    name = "whatsapp"

    def follow_up_ready(self) -> bool:
        return bridge_url() is not None and bool(config.WHATSAPP_BRIDGE_SECRET)

    async def send(
        self,
        contacts: list[Contact],
        payload: AlertPayload,
    ) -> list[SendResult]:
        targets = filter_contacts_for_channel(contacts, "whatsapp")
        base = bridge_url()
        if base is None or not config.WHATSAPP_BRIDGE_SECRET:
            return [
                SendResult(
                    notifier=self.name, contact_id=c.id, success=False,
                    skipped=True,
                    detail="WhatsApp bridge not configured (URL and shared secret)",
                )
                for c in targets
            ]
        images = [] if payload.is_follow_up else [
            base64.b64encode(jpeg).decode("ascii")
            for jpeg in payload.keyframes_jpeg[:3]
        ]
        text = payload.summary_text()
        async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_headers()) as client:
            # Contacts are sent in parallel so three family members do not
            # wait on each other's bridge round-trips.
            return list(await asyncio.gather(
                *(self._send_one(client, base, c, text, images) for c in targets)
            ))

    async def _send_one(
        self,
        client: httpx.AsyncClient,
        base: str,
        contact: Contact,
        text: str,
        images: list[str],
    ) -> SendResult:
        digits = "".join(ch for ch in contact.phone if ch.isdigit())
        if not digits:
            return SendResult(
                notifier=self.name, contact_id=contact.id,
                success=False, detail="contact has no phone number",
            )
        body = {"phone": digits, "text": text, "images_base64": images}
        try:
            r = await client.post(f"{base}/send", json=body)
        except Exception as e:
            logger.warning(
                "WhatsApp: bridge unreachable for %s: %s",
                contact.id, redact_secrets(f"{type(e).__name__}: {e}"),
            )
            return SendResult(
                notifier=self.name, contact_id=contact.id, success=False,
                detail=f"bridge unreachable ({type(e).__name__})",
            )
        try:
            data = r.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if r.status_code == 200 and data.get("ok") is True:
            return SendResult(
                notifier=self.name, contact_id=contact.id, success=True, detail="sent",
            )
        if r.status_code == 401:
            detail = "bridge rejected the shared secret (check WHATSAPP_BRIDGE_SECRET)"
        else:
            detail = str(data.get("detail") or f"bridge returned HTTP {r.status_code}")
        logger.warning("WhatsApp: send to %s failed: %s", contact.id, detail)
        return SendResult(
            notifier=self.name, contact_id=contact.id, success=False,
            detail=redact_secrets(detail)[:200],
        )
