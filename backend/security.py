"""Small, dependency-free security helpers shared by the API routers.

Everything here is deliberately boring:

* ``require_auth`` / ``websocket_authorized`` — optional shared-token auth.
  When ``AEROGRAPH_AUTH_TOKEN`` is empty (local development) every request
  is allowed; when it is set, the token is compared in constant time.
* ``validate_safe_id`` / ``SAFE_ID_PATTERN`` / ``safe_join`` — keep ids that
  end up in file paths from escaping their directory.
* ``read_upload_limited`` — read an ``UploadFile`` without letting a client
  stream an unbounded body into memory.
* ``RateLimiter`` — tiny per-key sliding window limiter.
* ``mask_phone`` / ``redact_secrets`` — keep phone numbers and API tokens
  out of logs and stored incident notes.
* ``check_outbound_url`` — refuse non-http(s) URLs and flag non-loopback
  targets for bridges that are meant to stay on this machine.
* ``install_request_guards`` — ASGI middleware that refuses cross-origin
  writes and WebSockets and oversized request bodies before they are read,
  and adds the browser security headers.
"""

from __future__ import annotations

import collections
import hmac
import ipaddress
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, UploadFile, WebSocket, WebSocketException
from starlette.requests import HTTPConnection

from backend import config

logger = logging.getLogger("aerograph.security")


# ---------------------------------------------------------------------------
# Shared-token auth
# ---------------------------------------------------------------------------
# Browsers cannot set headers on a WebSocket handshake. Instead of putting the
# token in the query string (which ends up in access logs), the frontend
# offers two subprotocols: ``aerograph`` and ``auth.<token>``. The server
# reads the token from the second one and accepts the connection with the
# first, so the token itself is never echoed back.
WS_SUBPROTOCOL = "aerograph"
WS_AUTH_PREFIX = "auth."
# Close code for a missing or wrong token (mirrors HTTP 401). The socket is
# accepted first so the browser sees this code instead of a failed handshake.
WS_UNAUTHORIZED = 4401


def configured_token() -> str:
    """The shared API token, read at call time so tests can monkeypatch it."""
    return config.AEROGRAPH_AUTH_TOKEN or ""


def tokens_match(supplied: Optional[str], expected: str) -> bool:
    """Constant-time comparison of two tokens (False if either is empty)."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def token_accepted(supplied: Optional[str]) -> bool:
    """The laptop's own token, or the key of a paired phone."""
    from backend.devices import devices

    return tokens_match(supplied, configured_token()) or devices.accepts(supplied or "")


async def require_owner(conn: HTTPConnection) -> None:
    """Only the laptop's own token, not a paired phone's."""
    await require_auth(conn)
    expected = configured_token()
    if expected and not tokens_match(bearer_token(conn.headers.get("Authorization", "")), expected):
        raise HTTPException(status_code=403, detail="Only the laptop's own token may do this.")


def bearer_token(authorization: str) -> Optional[str]:
    """Extract the token from an ``Authorization: Bearer <token>`` header."""
    scheme, _, value = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def is_weak_token(token: str) -> bool:
    """Short or repetitive enough to guess ("" means no token at all)."""
    return bool(token) and (len(token) < 16 or len(set(token)) < 8)


class FailedTokens:
    """Reports guessing in the log. The right token is never locked out: that
    could also stop the wearer's phone from calling for help. A long token,
    not a lockout, is what makes guessing hopeless."""

    REPORT_AT = 5
    WINDOW_S = 60.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[float, int]] = {}

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()

    def note(self, address: str) -> None:
        now = time.monotonic()
        with self._lock:
            since, count = self._seen.get(address, (now, 0))
            if now - since > self.WINDOW_S:
                since, count = now, 0
            if address not in self._seen and len(self._seen) >= 1024:
                self._seen.clear()
            self._seen[address] = (since, count + 1)
        if count + 1 == self.REPORT_AT:
            logger.warning("%s keeps sending a wrong token. If it is not your phone with an old pairing "
                           "link, someone on this network may be guessing.", address)


failed_tokens = FailedTokens()


async def require_auth(conn: HTTPConnection) -> None:
    """FastAPI dependency: enforce the shared token when one is configured.

    Works for HTTP routes (``Authorization: Bearer``) and, when attached at
    router level, for WebSocket routes too (``auth.<token>`` subprotocol, see
    ``websocket_authorized``). A rejected WebSocket is accepted and then
    closed with ``WS_UNAUTHORIZED`` so the client can tell a bad token from
    a network failure.
    """
    expected = configured_token()
    if not expected:
        return
    if conn.scope.get("type") == "websocket":
        if not websocket_authorized(conn):
            failed_tokens.note(client_key(conn))
            ws: WebSocket = conn  # type: ignore[assignment]
            await ws.accept(subprotocol=websocket_subprotocol(ws))
            raise WebSocketException(code=WS_UNAUTHORIZED, reason="unauthorized")
        return
    supplied = bearer_token(conn.headers.get("Authorization", ""))
    if supplied is None:
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization header. Expected: Bearer <token>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not token_accepted(supplied):
        failed_tokens.note(client_key(conn))
        raise HTTPException(
            status_code=401,
            detail="Invalid auth token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _offered_subprotocols(ws: HTTPConnection) -> list[str]:
    raw = ws.headers.get("sec-websocket-protocol", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def websocket_subprotocol(ws: HTTPConnection) -> Optional[str]:
    """The subprotocol to accept with, if the client offered ours.

    A browser that offered subprotocols drops the connection if the server
    accepts without picking one, so every WebSocket accept goes through this.
    """
    return WS_SUBPROTOCOL if WS_SUBPROTOCOL in _offered_subprotocols(ws) else None


def websocket_authorized(ws: HTTPConnection) -> bool:
    """True if the WebSocket handshake carries a valid token (or none is needed).

    The token only travels as an ``auth.<token>`` subprotocol, never in the
    URL, where it would end up in access logs and browser history.
    """
    if not configured_token():
        return True
    from backend.devices import devices

    for proto in _offered_subprotocols(ws):
        if proto.startswith(WS_AUTH_PREFIX):
            token = proto[len(WS_AUTH_PREFIX):]
            if token_accepted(token):
                devices.track(token, ws)
                return True
    return False


# ---------------------------------------------------------------------------
# Ids that become file names
# ---------------------------------------------------------------------------
SAFE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
_SAFE_ID_RE = re.compile(SAFE_ID_PATTERN)


def is_safe_id(value: object) -> bool:
    return isinstance(value, str) and bool(_SAFE_ID_RE.fullmatch(value))


def validate_safe_id(value: str, what: str = "id") -> str:
    """Return ``value`` unchanged or raise HTTP 400.

    Session, contact and incident ids are generated server-side as
    ``<prefix>_<hex>``; anything with dots, slashes or other punctuation is
    either a bug or a path-traversal attempt.
    """
    if not is_safe_id(value):
        raise HTTPException(status_code=400, detail=f"Invalid {what}.")
    return value


def safe_join(base: Path, name: str) -> Path:
    """Join ``name`` onto ``base`` and refuse anything that escapes ``base``."""
    base_resolved = Path(base).resolve()
    candidate = (base_resolved / name).resolve()
    if candidate != base_resolved and base_resolved not in candidate.parents:
        raise ValueError(f"path {name!r} escapes {base_resolved}")
    return candidate


# ---------------------------------------------------------------------------
# Upload size limits
# ---------------------------------------------------------------------------
# A few seconds of speech is ~50-200 KB of webm/opus; a minute of WAV at
# 16 kHz is ~2 MB. 10 MB leaves plenty of room without letting a client
# park hundreds of megabytes in memory per request.
DEFAULT_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_READ_CHUNK = 64 * 1024


async def read_upload_limited(
    upload: UploadFile, max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
) -> bytes:
    """Read an upload in chunks, raising HTTP 413 past ``max_bytes``."""
    size_hint = getattr(upload, "size", None)
    if isinstance(size_hint, int) and size_hint > max_bytes:
        raise HTTPException(status_code=413, detail=_too_large(max_bytes))
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail=_too_large(max_bytes))
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large(max_bytes: int) -> str:
    return f"Upload too large (limit {max_bytes // 1024} KB)."


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
class RateLimiter:
    """Per-key sliding-window limiter (in memory, single process)."""

    def __init__(
        self, max_requests: int = 20, window_s: float = 60.0, max_keys: int = 4096
    ) -> None:
        self._max = max_requests
        self._window_s = window_s
        self._max_keys = max_keys
        self._hits: dict[str, collections.deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_s
        with self._lock:
            if key not in self._hits and len(self._hits) >= self._max_keys:
                self._evict_idle(cutoff)
            dq = self._hits.setdefault(key, collections.deque())
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= self._max:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Too many requests: at most {self._max} per "
                        f"{self._window_s:.0f}s."
                    ),
                )
            dq.append(now)

    def _evict_idle(self, cutoff: float) -> None:
        idle = [k for k, dq in self._hits.items() if not dq or dq[-1] < cutoff]
        for k in idle:
            del self._hits[k]
        if len(self._hits) >= self._max_keys:
            # Every key is busy; drop the oldest rather than grow without bound.
            oldest = min(self._hits, key=lambda k: self._hits[k][-1])
            del self._hits[oldest]


def client_key(request: HTTPConnection) -> str:
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------
# Log hygiene
# ---------------------------------------------------------------------------
def mask_phone(phone: str) -> str:
    """``+216 25 123 456`` -> ``+*******456``. Keeps enough to tell numbers apart."""
    digits = "".join(c for c in phone or "" if c.isdigit())
    if not digits:
        return ""
    visible = digits[-3:] if len(digits) > 3 else ""
    prefix = "+" if (phone or "").strip().startswith("+") else ""
    return f"{prefix}{'*' * (len(digits) - len(visible))}{visible}"


# Telegram bot tokens look like 123456789:AA...; they also appear inside the
# Bot API URL (``/bot<token>/sendMessage``) that HTTP client errors print.
_TELEGRAM_TOKEN_RE = re.compile(r"(?<![0-9])\d{6,12}:[A-Za-z0-9_-]{30,}")


def _secret_values() -> Iterable[str]:
    for name in (
        "AEROGRAPH_AUTH_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TWILIO_TOKEN",
        "TWILIO_SID",
        "WHATSAPP_BRIDGE_SECRET",
        "NVIDIA_API_KEY",
        "GROQ_API_KEY",
    ):
        value = getattr(config, name, "") or ""
        if len(value) >= 8:
            yield value


def redact_secrets(text: str) -> str:
    """Replace configured secrets and token-shaped strings with ``[redacted]``."""
    if not text:
        return text
    for value in _secret_values():
        text = text.replace(value, "[redacted]")
    return _TELEGRAM_TOKEN_RE.sub("[redacted]", text)


# ---------------------------------------------------------------------------
# Outbound URLs (SSRF guard for configurable endpoints)
# ---------------------------------------------------------------------------
def is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_outbound_url(url: str, *, require_loopback: bool = False) -> str:
    """Validate a configured service URL and return it without a trailing slash.

    Raises ValueError for anything that is not plain http(s) with a host, or
    (with ``require_loopback``) for a host other than this machine.
    """
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("URL must be http(s)://host[:port]")
    if parts.username or parts.password:
        raise ValueError("URL must not embed credentials")
    if require_loopback and not is_loopback_url(url):
        raise ValueError("URL must point at localhost / 127.0.0.1")
    return url.rstrip("/")


# ---------------------------------------------------------------------------
# Request guards (ASGI middleware)
# ---------------------------------------------------------------------------
# Without a token, the API trusts whoever can reach it. A web page the user
# happens to visit can still reach a server on localhost, so state-changing
# requests and every WebSocket (which carry live location and camera frames)
# are refused when they come from a page on another origin. Browsers always
# send ``Origin`` with those; native clients, curl and the phone app send none
# and are allowed.
#
# A page is also allowed when its origin is this server's own address, but
# only when that address cannot be re-pointed by DNS: a loopback name, a
# literal IP address (as used for a phone on the LAN) or a host listed in
# AEROGRAPH_ALLOWED_HOSTS. Otherwise a page at http://evil.example:8000 whose
# DNS name is switched to 127.0.0.1 after it loads (DNS rebinding) would
# count as "same origin".
WS_ORIGIN_REFUSED = 4403
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
DEFAULT_MAX_BODY_BYTES = 12 * 1024 * 1024


def max_body_bytes() -> int:
    """AEROGRAPH_MAX_BODY_BYTES, read at call time (default 12 MB)."""
    raw = os.getenv("AEROGRAPH_MAX_BODY_BYTES", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_BODY_BYTES
    except ValueError:
        logger.warning("AEROGRAPH_MAX_BODY_BYTES=%r is not a number; using %d",
                       raw, DEFAULT_MAX_BODY_BYTES)
        return DEFAULT_MAX_BODY_BYTES
    return value if value > 0 else DEFAULT_MAX_BODY_BYTES


def _normalise_origin(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def _header(scope: dict, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or ():
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def allowed_hosts() -> set[str]:
    """AEROGRAPH_ALLOWED_HOSTS (comma separated host names), read at call time."""
    raw = os.getenv("AEROGRAPH_ALLOWED_HOSTS", "")
    return {_hostname(h) for h in raw.split(",") if h.strip()}


def _hostname(host: str) -> str:
    """The name part of a Host header value: no port, no IPv6 brackets."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:host.find("]")] if "]" in host else host[1:]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_is_trusted(host: str) -> bool:
    """True for a Host that DNS rebinding cannot fake: localhost, a literal
    IP address, or a name listed in AEROGRAPH_ALLOWED_HOSTS."""
    name = _hostname(host)
    if not name:
        return False
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return name in allowed_hosts()


def origin_allowed(origin: str, scope: dict, allowed: Iterable[str]) -> bool:
    """True if ``origin`` is configured, or is this server's own address at a
    host name that cannot be rebound (see host_is_trusted)."""
    origin = _normalise_origin(origin)
    if not origin or origin == "null":
        return False
    if origin in {_normalise_origin(o) for o in allowed}:
        return True
    host = _header(scope, b"host")
    if not host or not host_is_trusted(host):
        return False
    scheme = scope.get("scheme", "http")
    scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
    return origin == _normalise_origin(f"{scheme}://{host}")


async def _send_json(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"connection", b"close"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class OriginGuardMiddleware:
    """Refuse cross-origin writes and WebSockets, and hide the API docs when
    a token is set (they map every endpoint, and the browser page cannot
    send the token anyway)."""

    def __init__(self, app, allowed_origins: Optional[Iterable[str]] = None) -> None:
        self.app = app
        self._allowed = list(allowed_origins) if allowed_origins is not None else None

    def _allowed_origins(self) -> list[str]:
        return self._allowed if self._allowed is not None else list(config.CORS_ORIGINS)

    async def __call__(self, scope, receive, send) -> None:
        kind = scope.get("type")
        if kind == "http":
            if configured_token() and scope.get("path") in _DOCS_PATHS:
                await _send_json(send, 404, "Not Found")
                return
            origin = _header(scope, b"origin")
            if (
                origin is not None
                and scope.get("method", "GET").upper() not in _SAFE_METHODS
                and not origin_allowed(origin, scope, self._allowed_origins())
            ):
                logger.warning("Refused %s %s from origin %r",
                               scope.get("method"), scope.get("path"), origin)
                await _send_json(send, 403, "Origin not allowed")
                return
        elif kind == "websocket":
            origin = _header(scope, b"origin")
            if origin is not None and not origin_allowed(origin, scope, self._allowed_origins()):
                logger.warning("Refused WebSocket %s from origin %r", scope.get("path"), origin)
                message = await receive()
                if message.get("type") == "websocket.connect":
                    # Accept, then close, so the client sees why.
                    await send({"type": "websocket.accept"})
                    await send({"type": "websocket.close", "code": WS_ORIGIN_REFUSED,
                                "reason": "origin not allowed"})
                return
        await self.app(scope, receive, send)


class _BodyTooLarge(HTTPException):
    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=_body_too_large(limit))


def _body_too_large(limit: int) -> str:
    size = f"{limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"{limit // 1024} KB"
    return f"Request body too large (limit {size})."


class BodySizeLimitMiddleware:
    """Reject request bodies over AEROGRAPH_MAX_BODY_BYTES before they are read.

    A declared Content-Length over the limit gets 413 at once. A chunked body
    is counted as it streams and cut off at the limit, so an upload is never
    parsed or spooled to disk past it.
    """

    def __init__(self, app, max_bytes: Optional[int] = None) -> None:
        self.app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        limit = self._max_bytes if self._max_bytes is not None else max_body_bytes()
        declared = _header(scope, b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                await _send_json(send, 400, "Invalid Content-Length header.")
                return
            if too_big:
                await _send_json(send, 413, _body_too_large(limit))
                return

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge(limit)
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                raise
            await _send_json(send, 413, _body_too_large(limit))


class ServerErrorMiddleware:
    """Turn an unhandled exception into a plain JSON 500.

    Starlette's own handler sits outside every middleware, so its 500 has no
    CORS headers and the browser reports a CORS failure instead. Added inside
    CORSMiddleware, this answer gets them. Details stay in the server log.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            logger.exception("Unhandled error on %s %s", scope.get("method"), scope.get("path"))
            if started:
                raise
            await _send_json(send, 500, "Something went wrong on the server. Please try again.")


# Scripts must allow 'unsafe-inline': the exported Next.js page starts with
# inline scripts. Connections stay on this server, so a script that got in
# could not send the camera or the token elsewhere.
_CSP = "; ".join((
    "default-src 'self'", "script-src 'self' 'unsafe-inline'", "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:", "media-src 'self' data: blob:", "font-src 'self' data:",
    "connect-src 'self'", "worker-src 'self' blob:", "object-src 'none'", "base-uri 'none'",
    "form-action 'self'", "frame-ancestors 'none'",
))
_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(self), microphone=(self), geolocation=(), payment=(), usb=()"),
)


class SecurityHeadersMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        extra = list(_HEADERS)
        # The API docs load their page from a CDN; they are off with a token.
        if path not in _DOCS_PATHS:
            extra.append((b"content-security-policy", _CSP.encode("ascii")))
        if path.startswith("/v1/"):
            extra.append((b"cache-control", b"no-store"))

        async def with_headers(message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", ()), *extra]}
            await send(message)

        await self.app(scope, receive, with_headers)


def install_request_guards(app) -> None:
    """Add the origin and body-size guards (outermost) and warn when the API
    is open to anyone who can reach it."""
    app.add_middleware(OriginGuardMiddleware)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    if is_weak_token(configured_token()):
        logger.warning("AEROGRAPH_AUTH_TOKEN is easy to guess: use at least 16 random characters, "
                       "or leave it empty and scripts/phone_mode.py makes one.")
    if not configured_token():
        logger.warning(
            "AEROGRAPH_AUTH_TOKEN is not set: anyone who can reach this server can "
            "read the wearer's location, camera and safety contacts and control "
            "alerts. Set AEROGRAPH_AUTH_TOKEN in .env (see README, Security)."
        )
