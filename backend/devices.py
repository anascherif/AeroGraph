"""The phones that may connect, each with its own key.

A phone gets its key by handing in a pairing code (in the QR link) that works
once and for ten minutes. Only a hash of each key is kept, in
DATA_DIR/devices.json, so the file is no use to whoever copies it. The shared
AEROGRAPH_AUTH_TOKEN stays the laptop's own key: it alone can pair or remove
phones.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import weakref
from pathlib import Path
from typing import Any, Callable, Optional

from backend import config

logger = logging.getLogger("aerograph.devices")

# Long enough to get past Chrome's certificate warning the first time.
CODE_LASTS_S = 600.0
SEEN_EVERY_S = 3600.0


def _hash(secret: str) -> str:
    # The secrets are 192 random bits, so a plain fast hash can't be reversed.
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class Devices:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}
        self._sockets: dict[str, "weakref.WeakSet[Any]"] = {}
        self._known: list[dict[str, Any]] = []
        try:
            if path.exists():
                self._known = [d for d in json.loads(path.read_text(encoding="utf-8")) if d["hash"] and d["id"]]
        except (OSError, ValueError, TypeError, KeyError):
            logger.exception("Could not read %s: phones have to be paired again", path)

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        part = self._path.with_suffix(".part")
        part.write_text(json.dumps(self._known, indent=1), encoding="utf-8")
        os.replace(part, self._path)

    def expect(self, code: str) -> None:
        with self._lock:
            now = self._clock()
            self._codes = {h: until for h, until in self._codes.items() if until > now}
            self._codes[_hash(code)] = now + CODE_LASTS_S

    def new_code(self) -> str:
        code = secrets.token_urlsafe(24)
        self.expect(code)
        return code

    def redeem(self, code: str, name: str) -> Optional[str]:
        """The new phone's key, or None for a code that is wrong, used or too old."""
        now = self._clock()
        with self._lock:
            until = self._codes.pop(_hash(code), None)
            if until is None or until < now:
                return None
            token = secrets.token_urlsafe(24)
            self._known.append({"id": secrets.token_hex(4), "name": name, "hash": _hash(token),
                                "paired_at": now, "last_seen": now})
            self._save()
        logger.info("Paired a phone: %s", name)
        return token

    def _find(self, token: str) -> Optional[dict[str, Any]]:
        if not token:
            return None
        wanted = _hash(token)
        return next((d for d in self._known if hmac.compare_digest(d["hash"], wanted)), None)

    def accepts(self, token: str) -> bool:
        with self._lock:
            device = self._find(token)
            if device is None:
                return False
            now = self._clock()
            if now - device["last_seen"] > SEEN_EVERY_S:
                device["last_seen"] = now
                try:
                    self._save()
                except OSError:
                    logger.warning("Could not note when %s was last seen", device["name"])
            return True

    def track(self, token: str, ws: Any) -> None:
        """Remember an open WebSocket, so that removing its phone closes it."""
        with self._lock:
            device = self._find(token)
            if device is not None:
                ws.state.device_loop = asyncio.get_running_loop()
                self._sockets.setdefault(device["id"], weakref.WeakSet()).add(ws)

    def all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{k: d[k] for k in ("id", "name", "paired_at", "last_seen")} for d in self._known]

    def remove(self, device_id: str, close_code: int) -> bool:
        with self._lock:
            left = [d for d in self._known if d["id"] != device_id]
            if len(left) == len(self._known):
                return False
            self._known = left
            self._save()
            sockets = list(self._sockets.pop(device_id, ()))
        for ws in sockets:
            asyncio.run_coroutine_threadsafe(_close(ws, close_code), ws.state.device_loop)
        return True


async def _close(ws: Any, code: int) -> None:
    try:
        await ws.close(code=code, reason="unauthorized")
    except RuntimeError:
        pass  # already closed


devices = Devices(config.DATA_DIR / "devices.json")
if os.getenv("AEROGRAPH_PAIR_CODE"):
    # Taken out of the environment, which child processes would inherit.
    devices.expect(os.environ.pop("AEROGRAPH_PAIR_CODE"))
