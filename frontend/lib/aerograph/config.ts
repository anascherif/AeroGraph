"use client"

import { useSyncExternalStore } from "react"
import { hashWithoutToken, pairCodeFromHash, tokenFromHash } from "./link-token"

// Where the dashboard finds the AeroGraph backend. Defaults to the build-time
// env var or localhost, and can be overridden at runtime (persisted in
// localStorage) so the UI can point at a laptop on the LAN without a rebuild.

const BUILD_BASE = process.env.NEXT_PUBLIC_AEROGRAPH_API?.replace(/\/$/, "") || ""

// "same-origin": the backend serves this page (`pnpm build:static`), so the
// API is wherever the page came from, a LAN address included.
function defaultBase(): string {
  if (BUILD_BASE === "same-origin") {
    return typeof window === "undefined" ? "" : window.location.origin
  }
  return BUILD_BASE || "http://localhost:8000"
}

const BASE_KEY = "aerograph:base-url"
const TOKEN_KEY = "aerograph:auth-token"

/** Fired on window whenever the API base URL changes. */
const BASE_URL_CHANGED_EVENT = "aerograph:base-url-changed"
/** Fired on window whenever the auth token changes. */
const AUTH_TOKEN_CHANGED_EVENT = "aerograph:auth-token-changed"

function readStorage(key: string): string | null {
  if (typeof window === "undefined") return null
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeStorage(key: string, value: string | null) {
  try {
    if (value) window.localStorage.setItem(key, value)
    else window.localStorage.removeItem(key)
  } catch {
    // Storage can be unavailable (private mode, quota); the setting then
    // simply does not persist across reloads.
  }
}

export function getDefaultBase(): string {
  return defaultBase()
}

export function getApiBase(): string {
  return (readStorage(BASE_KEY) || defaultBase()).replace(/\/$/, "")
}

export function setApiBase(url: string) {
  if (typeof window === "undefined") return
  writeStorage(BASE_KEY, url.trim().replace(/\/$/, "") || null)
  window.dispatchEvent(new Event(BASE_URL_CHANGED_EVENT))
}

/** ws:// or wss:// origin matching the REST base, for WebSocket endpoints. */
function getWsBase(): string {
  return getApiBase().replace(/^http/, "ws")
}

export function getAuthToken(): string {
  return readStorage(TOKEN_KEY)?.trim() || ""
}

export function setAuthToken(token: string) {
  if (typeof window === "undefined") return
  writeStorage(TOKEN_KEY, token.trim() || null)
  window.dispatchEvent(new Event(AUTH_TOKEN_CHANGED_EVENT))
}

/**
 * Keep the access token from a pairing link (`#token=...`) and take it out
 * of the address bar, so it is not bookmarked or shown on screen.
 */
export function adoptLinkToken() {
  if (typeof window === "undefined") return
  const token = tokenFromHash(window.location.hash)
  const code = pairCodeFromHash(window.location.hash)
  if (!token && !code) return
  if (token && isValidAccessToken(token)) setAuthToken(token)
  const { pathname, search } = window.location
  // Keep the router's history state: without it Next treats this as a
  // navigation it did not make.
  window.history.replaceState(window.history.state, "", `${pathname}${search}${hashWithoutToken(window.location.hash)}`)
}

/** Build a WebSocket URL for `path` (e.g. "/v1/session/x/stream"). */
function buildWsUrl(
  path: string,
  params: Record<string, string | number | boolean> = {},
): string {
  const query = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) query.set(k, String(v))
  const qs = query.toString()
  return `${getWsBase()}${path}${qs ? `?${qs}` : ""}`
}

// A subprotocol must be an HTTP "token": visible ASCII without separators.
const WS_TOKEN_RE = /^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$/

/** True if `token` can be sent as a WebSocket subprotocol. */
export function isValidAccessToken(token: string): boolean {
  return token === "" || WS_TOKEN_RE.test(token)
}

/**
 * Subprotocols to offer when opening a WebSocket. Browsers cannot set
 * headers on the handshake, and a token in the URL ends up in access logs,
 * so the token travels as `auth.<token>` next to `aerograph`, which the
 * server echoes back.
 */
function wsProtocols(token: string = getAuthToken()): string[] | undefined {
  return token ? ["aerograph", `auth.${token}`] : undefined
}

/** Close codes the backend uses for a missing or wrong access token. */
export const WS_AUTH_CLOSE_CODES: ReadonlySet<number> = new Set([1008, 4401])

/** Close code for a page whose address is not in AEROGRAPH_CORS_ORIGINS. */
export const WS_ORIGIN_CLOSE_CODE = 4403

/** What to tell the user when the server refuses this page's origin. */
export const ORIGIN_NOT_ALLOWED_MESSAGE =
  "The server refused this dashboard's address. Add it to AEROGRAPH_CORS_ORIGINS on the server, then reload."

/**
 * Open a WebSocket to `path` with the current token. Throws synchronously
 * (SyntaxError) for a malformed base URL or a token that cannot be sent.
 */
export function openSocket(
  path: string,
  params: Record<string, string | number | boolean> = {},
): WebSocket {
  return new WebSocket(buildWsUrl(path, params), wsProtocols())
}

function subscribe(onChange: () => void) {
  const onStorage = (e: StorageEvent) => {
    if (e.key === BASE_KEY || e.key === TOKEN_KEY) onChange()
  }
  window.addEventListener(BASE_URL_CHANGED_EVENT, onChange)
  window.addEventListener(AUTH_TOKEN_CHANGED_EVENT, onChange)
  window.addEventListener("storage", onStorage)
  return () => {
    window.removeEventListener(BASE_URL_CHANGED_EVENT, onChange)
    window.removeEventListener(AUTH_TOKEN_CHANGED_EVENT, onChange)
    window.removeEventListener("storage", onStorage)
  }
}

// The snapshot is one string so useSyncExternalStore compares it by value.
// The token is part of it so data refetches after the token changes.
function getConfigSnapshot(): string {
  return `${getApiBase()}\n${getAuthToken()}`
}

function getServerSnapshot(): string {
  return `${defaultBase()}\n`
}

/**
 * Current backend connection settings. Anything keyed on `key` re-renders,
 * refetches or reconnects when the user changes the URL or the token.
 */
export function useApiConfig(): { base: string; token: string; key: string } {
  const key = useSyncExternalStore(subscribe, getConfigSnapshot, getServerSnapshot)
  const [base, token] = key.split("\n")
  return { base, token, key }
}
