"""Downloads of public models from the Hugging Face Hub.

An expired or revoked token saved on the computer (``hf auth login``) makes
the Hub answer 401 even for public models, which otherwise need no token.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, TypeVar

logger = logging.getLogger("aerograph.models")

T = TypeVar("T")

# transformers imports its classes on first use, and that breaks ("cannot
# import name ...") when two model-loading threads do it at the same time.
IMPORT_LOCK = threading.Lock()


def from_transformers(*names: str) -> list[Any]:
    with IMPORT_LOCK:
        import transformers

        return [getattr(transformers, name) for name in names]


def _is_unauthorised(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        if getattr(response, "status_code", None) == 401:
            return True
        current = current.__cause__ or current.__context__
    return False


def load_public_model(load: Callable[[], T], what: str) -> T:
    """Run ``load``; if the Hub refused the saved token, retry once without it."""
    try:
        return load()
    except Exception as exc:
        from huggingface_hub import constants

        if constants.HF_HUB_DISABLE_IMPLICIT_TOKEN or not _is_unauthorised(exc):
            raise
        logger.warning(
            "Hugging Face refused the access token saved on this computer while "
            "downloading %s, so it is downloaded without it. Run `hf auth logout`, "
            "or `hf auth login` with a new token, to fix the saved token.",
            what,
        )
        # Read by huggingface_hub on every request, so this takes effect now.
        constants.HF_HUB_DISABLE_IMPLICIT_TOKEN = True
        return load()
