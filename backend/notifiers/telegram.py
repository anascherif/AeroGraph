"""Telegram notifier — primary, free, no Tunisia restriction.

Uses python-telegram-bot to send a text message, then up to 3 camera frames
(sendMediaGroup) and a synthesized voice note (sendVoice) to each contact
opted into Telegram. The text is the alert; the extras are best effort and
time-boxed. A follow-up ("they're okay") is text only.

Auth: TELEGRAM_BOT_TOKEN env var. Created once via @BotFather (5 minutes, free).
Each contact's chat target is resolved (in priority order) from:
  1. contact.telegram_user_id (numeric chat id, e.g. "123456789"). The
     contact must have pressed Start in a chat with the bot once; a bot
     cannot open a conversation with a person by itself.
  2. contact.telegram_username. The Bot API only accepts "@name" targets for
     public channels and groups, not for people, so this is a fallback for
     a family group channel.

If neither is set the contact gets a failed SendResult explaining that no
Telegram route exists for them.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import tempfile
from typing import Any

from backend.config import TELEGRAM_BOT_TOKEN
from backend.notifiers.base import (
    AlertPayload,
    Contact,
    SendResult,
    filter_contacts_for_channel,
)
from backend.security import redact_secrets

logger = logging.getLogger("aerograph.notifier.telegram")


# Lazy bot singleton — initialised on first use with double-checked locking
# via _bot_lock (asyncio.Lock created at import time, which is safe on Py3.10+
# because asyncio.Lock() no longer needs a running loop to be constructed).
_bot: Any = None
_bot_lock: asyncio.Lock | None = None


def _ensure_lock() -> asyncio.Lock:
    """Create _bot_lock lazily, so we never bind it to a closed/missing loop.

    asyncio.Lock on Python 3.10+ can be created without a running loop and
    will adopt the loop it's first used in. We still create it on demand to
    avoid any chance of binding to a transient event loop at import time.
    """
    global _bot_lock
    if _bot_lock is None:
        _bot_lock = asyncio.Lock()
    return _bot_lock


async def _get_bot() -> Any:
    """Lazily initialize the Telegram Bot client. Returns None if no token.

    Two concurrent calls (e.g. escalate fires while a manual /test_alert is
    in flight on a second asyncio task) could both pass the fast-path check
    and both import+create the Bot. _bot_lock serialises the slow path;
    inside the lock we re-check _bot to avoid double-initialisation.
    """
    global _bot
    if _bot is not None:
        return _bot
    if not TELEGRAM_BOT_TOKEN:
        return None
    lock = _ensure_lock()
    async with lock:
        # Double-check inside the lock — another task might have initialised
        # while we were waiting.
        if _bot is not None:
            return _bot
        try:
            from telegram import Bot
            _bot = Bot(token=TELEGRAM_BOT_TOKEN)
        except Exception as e:
            # Not logger.exception: the traceback can include the token.
            logger.error(
                "TelegramNotifier: failed to init Bot: %s",
                redact_secrets(f"{type(e).__name__}: {e}"),
            )
            return None
        return _bot


# Per-request limits for the alert text, so a stalled connection is noticed
# long before the bus gives up on this contact.
_TEXT_TIMEOUTS = {"connect_timeout": 10, "read_timeout": 15, "write_timeout": 15}
# Photos and the voice note are extras: after this long they are abandoned
# and the alert still counts as delivered.
_EXTRAS_BUDGET_S = 35.0


class TelegramNotifier:
    name = "telegram"

    def follow_up_ready(self) -> bool:
        return bool(TELEGRAM_BOT_TOKEN)

    async def send(
        self,
        contacts: list[Contact],
        payload: AlertPayload,
    ) -> list[SendResult]:
        targets = filter_contacts_for_channel(contacts, "telegram")
        bot = await _get_bot()
        if bot is None:
            detail = (
                "TELEGRAM_BOT_TOKEN not set" if not TELEGRAM_BOT_TOKEN
                else "Telegram client unavailable"
            )
            return [
                SendResult(
                    notifier=self.name, contact_id=c.id, success=False,
                    skipped=not TELEGRAM_BOT_TOKEN, detail=detail,
                )
                for c in targets
            ]

        # Contacts are sent in parallel so one slow upload does not delay
        # the message to the next family member.
        return list(await asyncio.gather(
            *(self._send_one(bot, c, payload) for c in targets)
        ))

    async def _send_one(
        self, bot: Any, contact: Contact, payload: AlertPayload,
    ) -> SendResult:
        chat_id = self._resolve_chat_id(contact)
        if chat_id is None:
            return SendResult(
                notifier=self.name,
                contact_id=contact.id,
                success=False,
                detail="contact has neither telegram_user_id nor telegram_username",
            )

        try:
            # The text is the alert. Once it is accepted the contact has been
            # told, whatever happens to the photos and voice note after it.
            await bot.send_message(
                chat_id=chat_id, text=payload.summary_text(), **_TEXT_TIMEOUTS,
            )
        except Exception as e:
            message = redact_secrets(f"{type(e).__name__}: {e}")
            logger.warning("TelegramNotifier: send failed for %s: %s", contact.id, message)
            return SendResult(
                notifier=self.name, contact_id=contact.id, success=False,
                detail=message[:200],
            )

        if payload.is_follow_up:
            return SendResult(notifier=self.name, contact_id=contact.id, success=True,
                              detail="sent")
        try:
            missing = await asyncio.wait_for(
                self._send_extras(bot, chat_id, contact, payload), timeout=_EXTRAS_BUDGET_S,
            )
        except asyncio.TimeoutError:
            logger.warning("TelegramNotifier: photos/voice note for %s timed out", contact.id)
            missing = ["photos or voice note timed out"]
        detail = "sent" if not missing else f"sent; {', '.join(missing)}"
        return SendResult(
            notifier=self.name, contact_id=contact.id, success=True, detail=detail[:200],
        )

    async def _send_extras(
        self, bot: Any, chat_id: str, contact: Contact, payload: AlertPayload,
    ) -> list[str]:
        """Camera frames and a spoken voice note. Returns what did not arrive."""
        missing: list[str] = []
        kfs = payload.keyframes_jpeg[:3]
        if kfs:
            try:
                from telegram import InputMediaPhoto

                group = [
                    InputMediaPhoto(
                        media=_bytes_io(jpeg, f"frame_{i}.jpg"),
                        caption="Recent camera frames" if i == 0 else None,
                    )
                    for i, jpeg in enumerate(kfs)
                ]
                await bot.send_media_group(chat_id=chat_id, media=group)
            except Exception as e:
                # The failed call consumed its buffers, so the fallback needs
                # a fresh one or it would send an empty image.
                logger.warning(
                    "Telegram: send_media_group failed (%s); sending the first frame only",
                    redact_secrets(str(e)),
                )
                try:
                    await bot.send_photo(chat_id=chat_id, photo=_bytes_io(kfs[0]))
                except Exception as e2:
                    logger.warning("Telegram: send_photo failed: %s", redact_secrets(str(e2)))
                    missing.append("photos failed")

        # Rendered off the event loop; the upload gets a longer timeout than
        # the client's default.
        voice_path = await asyncio.to_thread(self._render_voice, payload.spoken_text())
        if voice_path is None:
            missing.append("no voice note")
            return missing
        try:
            with open(voice_path, "rb") as f:
                await bot.send_voice(
                    chat_id=chat_id, voice=f, read_timeout=30, write_timeout=30,
                )
        except Exception as e:
            logger.warning(
                "TelegramNotifier: send_voice failed for %s: %s",
                contact.id, redact_secrets(f"{type(e).__name__}: {e}"),
            )
            missing.append("voice note failed")
        finally:
            try:
                os.remove(voice_path)
            except OSError:
                pass
        return missing

    @staticmethod
    def _resolve_chat_id(contact: Contact) -> str | None:
        if contact.telegram_user_id:
            return contact.telegram_user_id
        if contact.telegram_username:
            # The username must include @ — the bot API accepts either form.
            u = contact.telegram_username
            return u if u.startswith("@") else f"@{u}"
        return None

    @staticmethod
    def _render_voice(text: str) -> str | None:
        """Render TTS to a temp .wav file. Returns the path or None."""
        try:
            from backend.pipeline.tts_engine import save_to_file
        except Exception:
            logger.exception("TelegramNotifier: tts_engine import failed")
            return None
        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            save_to_file(text, path, timeout=20.0)
            return path
        except Exception:
            logger.exception("TelegramNotifier: save_to_file failed")
            try:
                os.remove(path)
            except OSError:
                pass
            return None


def _bytes_io(data: bytes, name: str | None = None) -> io.BytesIO:
    """Wrap raw bytes in a fresh BytesIO stream.

    Centralising this so we never fall into the bug where a BytesIO is passed
    to two different API calls — the cursor is advanced by the first reader
    and the second receives an EOF stream.
    """
    buf = io.BytesIO(data)
    if name:
        buf.name = name
    return buf
