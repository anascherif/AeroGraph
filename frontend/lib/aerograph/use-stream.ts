"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import {
  getAuthToken,
  isValidAccessToken,
  openSocket,
  useApiConfig,
  WS_AUTH_CLOSE_CODES,
  WS_ORIGIN_CLOSE_CODE,
} from "./config"
import { useOptionalSession } from "./session-context"
import type { StreamCameraState, StreamFrameMessage, StreamMessage } from "./types"

export type StreamState =
  | "idle" // no session, nothing to connect to
  | "connecting" // socket opening, no message received yet
  | "open" // receiving messages
  | "reconnecting" // dropped; waiting to retry
  | "camera_error" // the server could not open the camera; retrying
  | "not_found" // 4004: the session does not exist
  | "not_recording" // 4009: the session exists but was stopped
  | "unauthorized" // 4401/1008: the access token was refused
  | "forbidden_origin" // 4403: this dashboard's address is not an allowed origin

/** The server's camera, as reported on the stream; null before it says. */
export type CameraState = StreamCameraState | null

export interface UseStreamResult {
  state: StreamState
  frame: StreamFrameMessage | null
  fps: number
  /** "starting" while the server opens the camera, "reconnecting" while it
   * re-opens a dropped IP camera. */
  camera: CameraState
  /** The server's explanation for camera_error. */
  errorDetail: string | null
  /** Seconds until the next reconnect attempt, while one is scheduled. */
  retryInSeconds: number | null
  /** Reconnect immediately, skipping any pending backoff. */
  retry: () => void
}

const BASE_DELAY_MS = 1000
const MAX_DELAY_MS = 15000
// A camera that failed to open rarely comes back within a second or two.
const CAMERA_ERROR_MIN_DELAY_MS = 5000

const CLOSE_SESSION_NOT_FOUND = 4004
const CLOSE_SESSION_NOT_RECORDING = 4009
const CLOSE_SERVER_ERROR = 1011

function backoffDelay(attempt: number, min = 0): number {
  const exp = Math.min(MAX_DELAY_MS, Math.max(min, BASE_DELAY_MS * 2 ** attempt))
  // Jitter keeps several tabs from reconnecting in lockstep.
  return Math.round(exp * (0.75 + Math.random() * 0.5))
}

/**
 * Subscribes to WS /v1/session/{id}/stream and keeps the subscription alive
 * with exponential-backoff reconnects. The backend's camera runs while the
 * session records, whether or not anyone watches; this hook only watches it.
 * Keep it mounted for the whole session rather than per view, so obstacle
 * alerts keep arriving whichever view is open.
 *
 * When the server closes with 4009 (the session stopped, for example from
 * another device), the session context is asked to re-check and forget it.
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
  const [camera, setCamera] = useState<CameraState>(null)
  const [errorDetail, setErrorDetail] = useState<string | null>(null)
  const [retryAt, setRetryAt] = useState<number | null>(null)
  const [retryInSeconds, setRetryInSeconds] = useState<number | null>(null)
  const [retryNonce, setRetryNonce] = useState(0)
  const frameTimes = useRef<number[]>([])
  // Read through a ref so a new context value never reconnects the socket.
  const session = useOptionalSession()
  const confirmActive = useRef(session?.confirmActive)
  useEffect(() => {
    confirmActive.current = session?.confirmActive
  }, [session?.confirmActive])

  useEffect(() => {
    if (!enabled || !sessionId) {
      setState("idle")
      setFrame(null)
      setFps(0)
      setCamera(null)
      setErrorDetail(null)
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
    // Detail of an {type: "error"} message, shown once the close follows.
    let lastError: string | null = null

    const scheduleReconnect = (next: StreamState, minDelay = 0) => {
      const delay = backoffDelay(attempt, minDelay)
      attempt += 1
      setState(next)
      setRetryAt(Date.now() + delay)
      timer = setTimeout(connect, delay)
    }

    function connect() {
      if (disposed) return
      timer = null
      lastError = null
      setRetryAt(null)
      setState((s) => (s === "open" ? s : "connecting"))
      frameTimes.current = []

      let ws: WebSocket
      try {
        ws = openSocket(`/v1/session/${encodeURIComponent(sessionId as string)}/stream`, {
          include_frame: includeFrame,
        })
      } catch {
        // A token the browser cannot send can only be fixed in settings.
        if (!isValidAccessToken(getAuthToken())) {
          setState("unauthorized")
          return
        }
        // A malformed base URL throws too; treat it like a dropped connection.
        scheduleReconnect("reconnecting")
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
        if (msg.type === "error") {
          lastError = typeof msg.detail === "string" ? msg.detail : null
          return
        }
        // The server accepts the socket before validating the session, so
        // the first message, not onopen, is what proves the stream is live.
        attempt = 0
        setState("open")
        setErrorDetail(null)
        if (msg.type === "status") {
          // Lets a late subscriber know the camera is still opening or
          // re-opening, before any frame or camera message arrives.
          if (msg.camera) setCamera(msg.camera)
        } else if (msg.type === "camera") {
          setCamera(msg.state)
        } else if (msg.type === "frame") {
          setCamera("connected")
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
        setCamera(null)
        if (event.code === CLOSE_SESSION_NOT_FOUND) {
          setState("not_found")
        } else if (event.code === CLOSE_SESSION_NOT_RECORDING) {
          setState("not_recording")
          confirmActive.current?.(sessionId as string)
        } else if (WS_AUTH_CLOSE_CODES.has(event.code)) {
          setState("unauthorized")
        } else if (event.code === WS_ORIGIN_CLOSE_CODE) {
          // Retrying cannot help until the server's settings change.
          setState("forbidden_origin")
        } else if (event.code === CLOSE_SERVER_ERROR) {
          setErrorDetail(lastError || event.reason || "The camera could not be opened.")
          scheduleReconnect("camera_error", CAMERA_ERROR_MIN_DELAY_MS)
        } else {
          scheduleReconnect("reconnecting")
        }
      }
      // onerror is always followed by onclose, which decides what to do.
    }

    setFrame(null)
    setFps(0)
    setCamera(null)
    setErrorDetail(null)
    connect()

    return () => {
      disposed = true
      if (timer) clearTimeout(timer)
      // Watching does not keep the camera on, so the old socket can close
      // right away; `disposed` keeps its close event from touching state.
      current?.close(1000)
      current = null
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

  return { state, frame, fps, camera, errorDetail, retryInSeconds, retry }
}
