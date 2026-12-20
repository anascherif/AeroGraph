"""LLM client for AeroGraph.

Wraps the OpenAI-compatible NVIDIA NIM API with a spatial-memory system
prompt. Calls are blocking; API handlers run them in the threadpool.
"""

from __future__ import annotations

import logging
from typing import Optional

from openai import OpenAI

from backend.config import (
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_S,
    NVIDIA_API_KEY,
    NVIDIA_BASE_URL,
    NVIDIA_MODEL,
)

logger = logging.getLogger("aerograph.llm")

_SYSTEM_PROMPT = """\
You are AeroGraph, a voice assistant for visually impaired users.
You help them understand and navigate their surroundings by answering questions
about a spatial memory graph built from prior visits.

You receive:
- A spatial memory summary (objects, locations, change history).
- The user's question (transcribed from speech).

Rules:
- Answer in 1-3 short sentences.  Be direct and actionable.
- If describing changes, mention the object name, what changed, and direction.
- If the user asks about an object you don't have data for, say so clearly.
- Never guess positions.  Only report what the memory graph contains.
- Use natural, conversational tone — this will be read aloud via TTS.
"""

_client: Optional[OpenAI] = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        if not NVIDIA_API_KEY:
            raise RuntimeError("NVIDIA_API_KEY is not set — LLM queries will not work.")
        _client = OpenAI(
            api_key=NVIDIA_API_KEY,
            base_url=NVIDIA_BASE_URL,
            timeout=LLM_TIMEOUT_S,
            max_retries=LLM_MAX_RETRIES,
        )
    return _client


def _messages(user_message: str, context: str) -> list[dict[str, str]]:
    parts: list[str] = []
    if context:
        parts.append(f"--- Spatial Memory Context ---\n{context}")
    parts.append(f"--- User Question ---\n{user_message}")
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def ask(
    user_message: str,
    *,
    context: str = "",
    model: str = "",
    max_tokens: int = 256,
    temperature: float = 0.3,
) -> str:
    """Send a single-turn query and return the full response text.

    Parameters
    ----------
    user_message:
        The user's question (already transcribed from speech).
    context:
        Optional spatial-memory context block prepended to the user message.
    model:
        Override the default model from config.

    Raises
    ------
    RuntimeError
        If the key is missing or the request fails or times out, so the API
        layer can turn it into a 503.
    """
    client = _get_client()
    try:
        resp = client.chat.completions.create(
            model=model or NVIDIA_MODEL,
            messages=_messages(user_message, context),
            max_tokens=max_tokens,
            temperature=temperature,
        )
    except Exception as exc:
        logger.warning("LLM request failed: %s", exc)
        raise RuntimeError("The language model did not answer. Please try again.") from exc

    if not resp.choices:
        raise RuntimeError("The language model returned an empty answer. Please try again.")
    text = (resp.choices[0].message.content or "").strip()
    usage = getattr(resp, "usage", None)
    logger.info(
        "LLM response (%s tokens): %.100s",
        getattr(usage, "total_tokens", "?"),
        text,
    )
    return text


def ask_stream(
    user_message: str,
    *,
    context: str = "",
    model: str = "",
    max_tokens: int = 256,
    temperature: float = 0.3,
):
    """Yield response chunks as they arrive (for streaming TTS)."""
    client = _get_client()
    try:
        stream = client.chat.completions.create(
            model=model or NVIDIA_MODEL,
            messages=_messages(user_message, context),
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                yield delta.content
    except Exception:
        logger.exception("LLM stream failed")
        yield "Sorry, I couldn't process that right now."
