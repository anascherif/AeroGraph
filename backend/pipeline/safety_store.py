"""SafetyStore — JSON-backed persistence for the safety subsystem.

Two files under ``data/safety/``:

  contacts.json   — list of family/emergency contacts.
                    [{
                       "id": "c_xxx",
                       "name": "Mom",
                       "phone": "+216...",
                       "telegram_user_id": "123456",
                       "telegram_username": "@mom",
                       "channels": ["telegram", "whatsapp", "call"],
                       "notes": "",
                       "created_at": 1721...
                    }, ...]

  incidents.json  — append-mostly incident log.
                    [{
                       "incident_id": "inc_xxx",
                       "started_at": float,
                       "resolved_at": float | None,
                       "trigger": "manual test_alert",
                       "location_name": "kitchen",
                       "session_id": "session_xxx",
                       "outcome": "in_progress" | "cancelled_by_voice"
                                  | "cancelled_by_ui" | "escalated_and_sent"
                                  | "escalation_failed" | "escalation_no_contacts"
                                  | "error",
                       "is_test": bool,
                       "note": "...",
                       "channels": {"telegram": {"sent": 1, "failed": 0, "skipped": 0,
                                                 "timed_out": 0, "details": [...]}},
                       "follow_up": {"sent_at": float, "delivered": int,
                                     "channels": {...}},   (only after an update)
                    }, ...]  (only the newest MAX_INCIDENTS are kept)

Thread-safe (a single lock guards all writes). Files are written atomically
and readable by the owner only, since contacts.json holds phone numbers.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("aerograph.safety_store")

MAX_INCIDENTS = 1000


def _atomic_write_private(path: Path, data: Any) -> None:
    """Write JSON to ``path`` via a temp file created with mode 0600."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


class SafetyStore:
    def __init__(self, safety_dir: Path) -> None:
        self._dir = Path(safety_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._contacts_path = self._dir / "contacts.json"
        self._incidents_path = self._dir / "incidents.json"
        self._lock = threading.Lock()
        self._contacts: list[dict[str, Any]] = self._load(self._contacts_path, default=[])
        self._incidents: list[dict[str, Any]] = self._load(self._incidents_path, default=[])
        logger.info(
            "SafetyStore ready (%d contacts, %d past incidents)",
            len(self._contacts), len(self._incidents),
        )

    @staticmethod
    def _load(path: Path, *, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, type(default)):
                raise ValueError(f"expected {type(default).__name__}")
            return data
        except Exception:
            # Keep the unreadable file aside: otherwise the next flush would
            # overwrite the only copy of the user's contacts with an empty list.
            backup = path.with_suffix(path.suffix + f".corrupt.{int(time.time())}")
            try:
                path.replace(backup)
                logger.warning(
                    "SafetyStore: moved corrupt %s to %s — using default",
                    path, backup,
                )
            except Exception:
                logger.exception(
                    "SafetyStore: failed to back up corrupt %s — using default "
                    "(the file remains in place)", path,
                )
            return default

    def _flush(self) -> None:
        """Persist both files. Caller must hold the lock."""
        try:
            _atomic_write_private(self._contacts_path, self._contacts)
        except Exception:
            logger.exception("SafetyStore: contacts flush failed")
        try:
            _atomic_write_private(self._incidents_path, self._incidents)
        except Exception:
            logger.exception("SafetyStore: incidents flush failed")

    # ------------------------------------------------------------------
    # Contacts CRUD
    # ------------------------------------------------------------------
    def list_contacts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(c) for c in self._contacts]

    def get_contact(self, contact_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for c in self._contacts:
                if c.get("id") == contact_id:
                    return dict(c)
        return None

    def add_contact(
        self,
        *,
        name: str,
        phone: str = "",
        telegram_user_id: str = "",
        telegram_username: str = "",
        channels: Optional[list[str]] = None,
        notes: str = "",
    ) -> dict[str, Any]:
        contact = {
            "id": f"c_{uuid.uuid4().hex[:12]}",
            "name": name,
            "phone": phone,
            "telegram_user_id": telegram_user_id,
            "telegram_username": telegram_username,
            "channels": channels if channels is not None else [],
            "notes": notes,
            "created_at": time.time(),
        }
        with self._lock:
            self._contacts.append(contact)
            self._flush()
        logger.info("SafetyStore: added contact %s", contact["id"])
        return contact

    def update_contact(self, contact_id: str, **fields) -> Optional[dict[str, Any]]:
        with self._lock:
            for c in self._contacts:
                if c.get("id") == contact_id:
                    for k, v in fields.items():
                        if k in ("name", "phone", "telegram_user_id",
                                 "telegram_username", "channels", "notes"):
                            c[k] = v
                    self._flush()
                    return dict(c)
            return None

    def delete_contact(self, contact_id: str) -> bool:
        with self._lock:
            before = len(self._contacts)
            self._contacts = [c for c in self._contacts if c.get("id") != contact_id]
            after = len(self._contacts)
            if before != after:
                self._flush()
                return True
            return False

    # ------------------------------------------------------------------
    # Incident log (append-mostly)
    # ------------------------------------------------------------------
    def append_incident(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._incidents.append(record)
            if len(self._incidents) > MAX_INCIDENTS:
                del self._incidents[: len(self._incidents) - MAX_INCIDENTS]
            self._flush()

    def resolve_incident(
        self,
        incident_id: str,
        *,
        outcome: str,
        ts: float,
        note: str = "",
        channels: Optional[dict[str, Any]] = None,
    ) -> None:
        """Record how an incident ended. ``channels`` holds per-channel send
        counts and per-contact results (contact ids only, no phone numbers)."""
        with self._lock:
            for inc in reversed(self._incidents):
                if inc.get("incident_id") == incident_id:
                    inc["outcome"] = outcome
                    inc["resolved_at"] = ts
                    if note:
                        inc["note"] = note
                    if channels is not None:
                        inc["channels"] = channels
                    self._flush()
                    return
            logger.warning("SafetyStore: incident %s not found for resolve", incident_id)

    def record_follow_up(
        self,
        incident_id: str,
        *,
        ts: float,
        delivered: int,
        channels: Optional[dict[str, Any]] = None,
    ) -> None:
        """Record the "they say they're okay" update sent after an alert."""
        with self._lock:
            for inc in reversed(self._incidents):
                if inc.get("incident_id") == incident_id:
                    inc["follow_up"] = {
                        "sent_at": ts,
                        "delivered": delivered,
                        "channels": channels or {},
                    }
                    self._flush()
                    return
            logger.warning("SafetyStore: incident %s not found for follow-up", incident_id)

    def list_incidents(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(i) for i in self._incidents[-limit:]]
