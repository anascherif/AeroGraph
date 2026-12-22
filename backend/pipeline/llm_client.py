"""LLM client for AeroGraph.

Asks an OpenAI-compatible chat API with a spatial-memory system prompt:
NVIDIA NIM and Groq, in that order, with whichever keys are set
(AEROGRAPH_LLM_PROVIDER limits it to one). A provider that refuses the key
or the model is skipped for the rest of the run, so a dead key costs one
round trip, not one per question. Calls are blocking; API handlers run them
in the threadpool.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, NamedTuple

from openai import OpenAI

from backend.config import (
    GROQ_API_KEY,
    GROQ_BASE_URL,
    GROQ_LLM_MODEL,
    LLM_MAX_RETRIES,
    LLM_PROVIDER,
    LLM_TIMEOUT_S,
    NVIDIA_API_KEY,
    NVIDIA_BASE_URL,
    NVIDIA_MODEL,
)
from backend.security import redact_secrets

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
- Never say a path is safe, clear or free of obstacles: the memory can be out
  of date and the camera misses things.  Say what was seen and where, and
  remind them to check with their cane or guide.
- Use natural, conversational tone — this will be read aloud via TTS.
"""

# A refused key or a retired model: asking again will not help.
_REFUSED_STATUSES = {401, 403, 404, 410}


class _Provider(NamedTuple):
    name: str
    api_key: str
    base_url: str
    model: str
    extra: dict[str, Any] = {}


_clients: dict[str, OpenAI] = {}
_refused: dict[str, str] = {}
_lock = threading.Lock()


def _providers() -> list[_Provider]:
    candidates = [
        _Provider("nvidia", NVIDIA_API_KEY, NVIDIA_BASE_URL, NVIDIA_MODEL),
        # gpt-oss models reason before answering; "low" keeps a spoken answer
        # under a second.
        _Provider(
            "groq", GROQ_API_KEY, GROQ_BASE_URL, GROQ_LLM_MODEL,
            {"reasoning_effort": "low"} if GROQ_LLM_MODEL.startswith("openai/gpt-oss") else {},
        ),
    ]
    wanted = LLM_PROVIDER if LLM_PROVIDER in {"nvidia", "groq"} else None
    return [
        p for p in candidates
        if p.api_key and (wanted is None or p.name == wanted) and p.name not in _refused
    ]


def _client_for(provider: _Provider) -> OpenAI:
    with _lock:
        client = _clients.get(provider.name)
        if client is None:
            client = OpenAI(
                api_key=provider.api_key,
                base_url=provider.base_url,
                timeout=LLM_TIMEOUT_S,
                max_retries=LLM_MAX_RETRIES,
            )
            _clients[provider.name] = client
        return client


def _messages(user_message: str, context: str, system: str) -> list[dict[str, str]]:
    if system:
        return [{"role": "system", "content": system}, {"role": "user", "content": user_message}]
    parts: list[str] = []
    if context:
        parts.append(f"--- Spatial Memory Context ---\n{context}")
    parts.append(f"--- User Question ---\n{user_message}")
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _ask_one(provider: _Provider, user_message: str, context: str, model: str,
             max_tokens: int, temperature: float, system: str, timeout: float | None) -> str:
    client = _client_for(provider)
    if timeout is not None:
        client = client.with_options(timeout=timeout, max_retries=0)
    resp = client.chat.completions.create(
        model=model or provider.model,
        messages=_messages(user_message, context, system),
        # Reasoning models spend part of the budget thinking.
        max_tokens=max(max_tokens, 1024) if provider.extra else max_tokens,
        temperature=temperature,
        **provider.extra,
    )
    if not resp.choices:
        raise RuntimeError("empty answer")
    text = (resp.choices[0].message.content or "").strip()
    if not text:
        raise RuntimeError("empty answer")
    usage = getattr(resp, "usage", None)
    # The answer can say where the user is and what is around them.
    logger.info("LLM answered via %s (%s tokens)", provider.name, getattr(usage, "total_tokens", "?"))
    logger.debug("LLM answer: %s", text)
    return text


def ask(
    user_message: str,
    *,
    context: str = "",
    model: str = "",
    max_tokens: int = 256,
    temperature: float = 0.3,
    system: str = "",
    timeout: float | None = None,
) -> str:
    """Send a single-turn query and return the full response text.

    ``model`` overrides the provider's configured model. ``system`` replaces the
    assistant's instructions; ``timeout`` also turns retries off.

    Raises
    ------
    RuntimeError
        If no provider is configured, or every one fails or times out; the
        query engine then answers from memory instead.
    """
    providers = _providers()
    if not providers:
        raise RuntimeError(
            "No language model is available: set GROQ_API_KEY or NVIDIA_API_KEY."
        )
    last_error: Exception | None = None
    for provider in providers:
        try:
            return _ask_one(provider, user_message, context, model, max_tokens, temperature, system, timeout)
        except Exception as exc:
            last_error = exc
            status = getattr(exc, "status_code", None)
            if status in _REFUSED_STATUSES:
                _refused[provider.name] = f"HTTP {status}"
                logger.warning(
                    "The %s language model refused the request (HTTP %s); skipping it "
                    "until restart. Check its API key and model name in .env.",
                    provider.name, status,
                )
            else:
                # The query engine reports the fallback (rate-limited), so keep this quiet.
                logger.debug("LLM request to %s failed: %s", provider.name, redact_secrets(str(exc)))
    raise RuntimeError("The language model did not answer. Please try again.") from last_error


def refused_providers() -> dict[str, str]:
    """Providers skipped since they refused a request, for /health."""
    return dict(_refused)
