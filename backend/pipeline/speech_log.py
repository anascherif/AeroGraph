"""What was heard, understood and said, for finding out what went wrong.

Off unless AEROGRAPH_LOG_SPEECH=1: it keeps recordings of the person's voice.
They stay in data/speech/ on this computer; "forget everything" deletes them.
"""

from __future__ import annotations

import json
import logging
import shutil
import time

from backend.config import DATA_DIR, LOG_SPEECH
from backend.pipeline.stt_engine import audio_filename

logger = logging.getLogger("aerograph.speech_log")

DIR = DATA_DIR / "speech"
ENABLED = LOG_SPEECH


def keep(heard: str, understood: list[str], said: str, audio: bytes = b"", mime: str = "") -> None:
    if not ENABLED:
        return
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000:06d}"
        name = f"{stamp}-{audio_filename(mime)}" if audio else ""
        if audio:
            (DIR / name).write_bytes(audio)
        entry = {"at": stamp, "heard": heard, "understood": understood, "said": said, "audio": name}
        with (DIR / "log.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("Could not keep what was said", exc_info=True)


def wipe() -> None:
    if DIR.exists():
        shutil.rmtree(DIR)
