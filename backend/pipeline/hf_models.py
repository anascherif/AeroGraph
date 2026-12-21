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

# Hold this from importing transformers or open_clip until the model is built.
# transformers imports its classes on first use, which breaks when two threads
# do it at once ("cannot import name ..."), and while it builds a model it
# makes torch create every new parameter empty, in all threads: a CLIP built
# at that moment has no weights ("Cannot copy out of meta tensor").
MODEL_LOCK = threading.RLock()


def from_transformers(*names: str) -> list[Any]:
    with MODEL_LOCK:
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
