"""Multi-channel alert notifiers for the AeroGraph safety subsystem.

Notifiers are constructed once at FastAPI startup (via ``NotifierBus``) and
sent an :class:`AlertPayload` on escalation. Every notifier implements the
:class:`Notifier` Protocol defined in ``base.py``.

Channels shipped:
    - TelegramNotifier   (``telegram.py``)   — primary, free
    - WhatsAppNotifier   (``whatsapp.py``)   — via the local whatsapp-web.js bridge
    - TwilioNotifier     (``twilio.py``)     — optional paid voice call, off unless configured
"""

from backend.notifiers.base import (
    AlertPayload,
    Contact,
    Notifier,
    SendResult,
    delivered_count,
    filter_contacts_for_channel,
    summarize_results,
)

__all__ = [
    "AlertPayload",
    "Contact",
    "Notifier",
    "SendResult",
    "channel_config",
    "delivered_count",
    "filter_contacts_for_channel",
    "summarize_results",
]


def channel_config() -> dict[str, bool]:
    """Which alert channels are configured, for /health and the dashboard.

    This only reflects configuration; whether the WhatsApp bridge is
    actually running and linked is reported per send.
    """
    from backend import config
    from backend.notifiers.whatsapp import bridge_url

    return {
        "telegram": bool(config.TELEGRAM_BOT_TOKEN),
        "whatsapp": bridge_url() is not None and bool(config.WHATSAPP_BRIDGE_SECRET),
        "twilio": bool(config.TWILIO_SID and config.TWILIO_TOKEN and config.TWILIO_FROM),
    }
