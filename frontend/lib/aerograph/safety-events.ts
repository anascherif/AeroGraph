"use client"

import { useEffect, useRef, useState } from "react"
import { openSocket, useApiConfig, WS_AUTH_CLOSE_CODES } from "./config"

// ---------------------------------------------------------------------------
// Contract with backend/pipeline/safety_monitor.py and backend/api/safety.py
// ---------------------------------------------------------------------------

export type SafetyMonitorState =
  | "monitoring"
  | "confirming"
  | "escalating"
  | "cooldown"
  | "disabled"

export type SafetyOutcome =
  | "in_progress"
  | "cancelled_by_voice"
  | "cancelled_by_ui"
  | "escalated_and_sent"
  | "escalation_failed"
  | "escalation_no_contacts"
  | "error"

export type AnswerClassification = "ok" | "distress" | "unclear"

export interface ChannelCounts {
  sent: number
  failed: number
  skipped: number
}

/** GET /v1/safety/status and the WebSocket snapshot. */
export interface SafetyStatusSnapshot {
  state: SafetyMonitorState
  state_since: number
  session_id: string
  location_name: string
  candidate_active: boolean
  candidate_seconds: number
  confirmation_s: number
  confirmation_deadline: number | null
  confirmation_remaining_s: number
  cooldown_remaining_s: number
  was_moving_recently: boolean
  recent_motion_magnitude: number
  brightness_ema: number
  brightness_baseline: number
  current_incident_id: string | null
  is_test: boolean
  /** Only when the monitor failed to start (state "disabled"). */
  detail?: string
}

export interface SafetyIncidentRecord {
  incident_id: string
  started_at: number
  resolved_at: number | null
  trigger: string
  location_name: string
  session_id: string
  outcome: SafetyOutcome | string
  is_test?: boolean
  note?: string
  channels?: Record<string, ChannelCounts>
}

interface EventBase {
  ts: number
}

export type SafetyEvent =
  | (EventBase & { type: "snapshot"; data: SafetyStatusSnapshot })
  | (EventBase & {
      type: "state"
      from: SafetyMonitorState
      to: SafetyMonitorState
      reason: string
      incident_id: string | null
    })
  | (EventBase & { type: "candidate_started"; flagged_signals: number })
  | (EventBase & { type: "candidate_reset"; reason: string })
  | (EventBase & {
      type: "confirming"
      incident_id: string
      deadline: number
      confirmation_s: number
      prompt: string
      is_test: boolean
    })
  | (EventBase & {
      type: "heard"
      incident_id: string
      text: string
      classification: AnswerClassification
    })
  | (EventBase & {
      type: "escalating"
      incident_id: string
      reason: string
      contacts_count: number
      keyframes_count: number
    })
  | (EventBase & {
      type: "escalated"
      incident_id: string
      outcome: SafetyOutcome
      delivered: number
      channels: Record<string, ChannelCounts>
    })
  | (EventBase & {
      type: "cancelled"
      incident_id: string
      outcome: SafetyOutcome
      heard_text: string
    })
  | (EventBase & { type: "ping" })

const EVENT_TYPES = new Set<SafetyEvent["type"]>([
  "snapshot",
  "state",
  "candidate_started",
  "candidate_reset",
  "confirming",
  "heard",
  "escalating",
  "escalated",
  "cancelled",
  "ping",
])

/** Parse one WebSocket message; returns null for anything unrecognised. */
export function parseSafetyEvent(raw: string): SafetyEvent | null {
  let value: unknown
  try {
    value = JSON.parse(raw)
  } catch {
    return null
  }
  if (typeof value !== "object" || value === null) return null
  const type = (value as { type?: unknown }).type
  if (typeof type !== "string" || !EVENT_TYPES.has(type as SafetyEvent["type"])) {
    return null
  }
  if (type === "snapshot") {
    const data = (value as { data?: unknown }).data
    if (typeof data !== "object" || data === null) return null
  }
  return value as SafetyEvent
}

export const OUTCOME_LABELS: Record<SafetyOutcome, string> = {
  in_progress: "In progress",
  cancelled_by_voice: "Cancelled by voice",
  cancelled_by_ui: "Cancelled with the button",
  escalated_and_sent: "Contacts alerted",
  escalation_failed: "Could not reach contacts",
  escalation_no_contacts: "No contacts set up",
  error: "Error while alerting",
}

export function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome as SafetyOutcome] ?? outcome
}

export function outcomeTone(outcome: string): "good" | "bad" | "neutral" {
  if (outcome === "cancelled_by_voice" || outcome === "cancelled_by_ui") return "good"
  if (outcome === "escalated_and_sent" || outcome === "in_progress") return "neutral"
  return "bad"
}

// ---------------------------------------------------------------------------
// WebSocket connection
// ---------------------------------------------------------------------------

const BACKOFF_START_MS = 1000
const BACKOFF_MAX_MS = 30000

/** "unauthorized": the server refused the token; no retry until it changes. */
export type SafetyConnection = "connecting" | "open" | "closed" | "unauthorized"

export interface UseSafetyEventsResult {
  connection: SafetyConnection
  connected: boolean
}

/**
 * Subscribe to WS /v1/safety/events with automatic reconnect.
 *
 * Reconnects back off exponentially (1 s doubling to 30 s, with jitter),
 * retry at once when the tab becomes visible or the network returns, and
 * start over when the backend URL or access token changes. A refused token
 * stops the retries until the token changes.
 */
export function useSafetyEvents(
  onEvent?: (evt: SafetyEvent) => void,
): UseSafetyEventsResult {
  const { key: configKey } = useApiConfig()
  const [connection, setConnection] = useState<SafetyConnection>("connecting")
  const onEventRef = useRef(onEvent)
  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    let ws: WebSocket | null = null
    let timer: number | null = null
    let attempt = 0
    let disposed = false
    let refused = false

    const clearTimer = () => {
      if (timer !== null) {
        window.clearTimeout(timer)
        timer = null
      }
    }

    const connect = () => {
      clearTimer()
      if (disposed || refused) return
      setConnection("connecting")
      let socket: WebSocket
      try {
        socket = openSocket("/v1/safety/events")
      } catch {
        // A malformed address or a token that cannot be sent; the user has
        // to fix the settings, which restarts this effect.
        refused = true
        setConnection("unauthorized")
        return
      }
      ws = socket
      socket.onopen = () => {
        if (ws !== socket) return
        attempt = 0
        setConnection("open")
      }
      socket.onmessage = (msg) => {
        if (ws !== socket || typeof msg.data !== "string") return
        const evt = parseSafetyEvent(msg.data)
        if (evt && evt.type !== "ping") onEventRef.current?.(evt)
      }
      socket.onclose = (event) => {
        if (ws !== socket) return
        ws = null
        if (WS_AUTH_CLOSE_CODES.has(event.code)) {
          refused = true
          setConnection("unauthorized")
          return
        }
        setConnection("closed")
        scheduleReconnect()
      }
    }

    const scheduleReconnect = () => {
      if (disposed) return
      clearTimer()
      const base = Math.min(BACKOFF_MAX_MS, BACKOFF_START_MS * 2 ** attempt)
      attempt += 1
      timer = window.setTimeout(connect, base / 2 + Math.random() * (base / 2))
    }

    const reconnectNow = () => {
      if (disposed || refused) return
      if (ws && ws.readyState <= WebSocket.OPEN) return
      attempt = 0
      connect()
    }

    const onVisibility = () => {
      if (document.visibilityState === "visible") reconnectNow()
    }

    connect()
    window.addEventListener("online", reconnectNow)
    document.addEventListener("visibilitychange", onVisibility)

    return () => {
      disposed = true
      clearTimer()
      window.removeEventListener("online", reconnectNow)
      document.removeEventListener("visibilitychange", onVisibility)
      const old = ws
      ws = null
      old?.close(1000)
    }
  }, [configKey])

  return { connection, connected: connection === "open" }
}
