"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { buildWsUrl, useApiConfig } from "./config"
import type { StreamFrameMessage, StreamMessage } from "./types"

export type StreamState =
  | "idle" // no session, nothing to connect to
  | "connecting" // socket opening, no message received yet
  | "open" // receiving messages
  | "reconnecting" // dropped; waiting to retry
  | "not_found" // backend closed with 4004: the session does not exist
  | "unauthorized" // backend rejected the token

export interface UseStreamResult {
  state: StreamState
  frame: StreamFrameMessage | null
  fps: number
  /** Seconds until the next reconnect attempt while reconnecting. */
  retryInSeconds: number | null
  /** Reconnect immediately, skipping any pending backoff. */
  retry: () => void
}

const BASE_DELAY_MS = 1000
const MAX_DELAY_MS = 15000

// Close codes the backend uses (or may use) for a rejected token.
const AUTH_CLOSE_CODES = new Set([1008, 4001, 4401, 4403])

function backoffDelay(attempt: number): number {
  const exp = Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** attempt)
  // Jitter keeps several tabs from reconnecting in lockstep.
  return Math.round(exp * (0.75 + Math.random() * 0.5))
}

/**
 * Subscribes to WS /v1/session/{id}/stream and keeps the subscription alive
 * with exponential-backoff reconnects. The backend runs the camera only
 * while at least one subscriber is connected, so callers should keep this
 * hook mounted for the whole session rather than per view.
 */
export function useStream(
  sessionId: string | null,
  includeFrame: boolean,
  enabled: boolean,
): UseStreamResult {
  const { key: configKey } = useApiConfig()
  const [state, setState] = useState<StreamState>("idle")
  const [frame, setFrame] = useState<StreamFrameMessage | null>(null)
  const [fps, setFps] = useState(0)
  const [retryAt, setRetryAt] = useState<number | null>(null)
  const [retryInSeconds, setRetryInSeconds] = useState<number | null>(null)
  const [retryNonce, setRetryNonce] = useState(0)
  const frameTimes = useRef<number[]>([])

  useEffect(() => {
    if (!enabled || !sessionId) {
      setState("idle")
      setFrame(null)
      setFps(0)
      setRetryAt(null)
      return
    }

    // Everything below is scoped to this effect run. A socket only touches
    // React state while it is still `current`, so a late close event from a
    // previous socket can never overwrite the state of its replacement.
    let disposed = false
    let current: WebSocket | null = null
    let attempt = 0
    let timer: ReturnType<typeof setTimeout> | null = null

    const scheduleReconnect = () => {
      const delay = backoffDelay(attempt)
      attempt += 1
      setState("reconnecting")
      setRetryAt(Date.now() + delay)
      timer = setTimeout(connect, delay)
    }

    function connect() {
      if (disposed) return
      timer = null
      setRetryAt(null)
      setState((s) => (s === "open" ? s : "connecting"))
      frameTimes.current = []

      let ws: WebSocket
      try {
        ws = new WebSocket(
          buildWsUrl(`/v1/session/${encodeURIComponent(sessionId as string)}/stream`, {
            include_frame: includeFrame,
          }),
        )
      } catch {
        // An invalid URL (e.g. a malformed base URL setting) throws
        // synchronously; treat it like a dropped connection.
        scheduleReconnect()
        return
      }
      current = ws

      ws.onmessage = (event) => {
        if (disposed || ws !== current) return
        let msg: StreamMessage
        try {
          msg = JSON.parse(event.data as string) as StreamMessage
        } catch {
          return
        }
        // The server accepts the socket before validating the session, so
        // the first message, not onopen, is what proves the stream is live.
        attempt = 0
        setState("open")
        if (msg.type === "frame") {
          setFrame(msg)
          const now = performance.now()
          const times = frameTimes.current
          times.push(now)
          while (times.length > 0 && now - times[0] > 1000) times.shift()
          setFps(times.length)
        }
      }

      ws.onclose = (event) => {
        if (disposed || ws !== current) return
        current = null
        setFps(0)
        if (event.code === 4004) {
          setState("not_found")
        } else if (AUTH_CLOSE_CODES.has(event.code)) {
          setState("unauthorized")
        } else {
          scheduleReconnect()
        }
      }
      // onerror is always followed by onclose, which decides what to do.
    }

    setFrame(null)
    setFps(0)
    connect()

    return () => {
      disposed = true
      if (timer) clearTimeout(timer)
      const old = current
      current = null
      // Close the old socket a moment after its replacement opens (e.g. when
      // toggling the camera image), so the subscriber count never drops to
      // zero and the backend does not stop and restart the camera.
      if (old) setTimeout(() => old.close(1000), 750)
    }
  }, [sessionId, includeFrame, enabled, configKey, retryNonce])

  // Countdown shown while waiting to reconnect.
  useEffect(() => {
    if (retryAt == null) {
      setRetryInSeconds(null)
      return
    }
    const tick = () =>
      setRetryInSeconds(Math.max(0, Math.ceil((retryAt - Date.now()) / 1000)))
    tick()
    const id = setInterval(tick, 500)
    return () => clearInterval(id)
  }, [retryAt])

  const retry = useCallback(() => setRetryNonce((n) => n + 1), [])

  return { state, frame, fps, retryInSeconds, retry }
}
