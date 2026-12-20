"use client"

import { useEffect, useRef, useState } from "react"
import { getWsBase } from "./config"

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

/** localStorage key holding the optional shared API token (also read by client.ts). */
export const AUTH_TOKEN_KEY = "aerograph:auth-token"

const WS_SUBPROTOCOL = "aerograph"
const BACKOFF_START_MS = 1000
const BACKOFF_MAX_MS = 30000

export type SafetyConnection = "connecting" | "open" | "closed"

export interface UseSafetyEventsResult {
  connection: SafetyConnection
  connected: boolean
  /** Number of consecutive failed attempts since the last successful open. */
  retries: number
}

function readToken(): string {
  try {
    return window.localStorage.getItem(AUTH_TOKEN_KEY)?.trim() ?? ""
  } catch {
    return ""
  }
}

/**
 * Subscribe to WS /v1/safety/events with automatic reconnect.
 *
 * The token (if any) travels as a WebSocket subprotocol rather than in the
 * URL, so it does not end up in server access logs. Reconnects back off
 * exponentially (1 s doubling to 30 s, with jitter), retry at once when the
 * tab becomes visible or the network returns, and restart when the backend
 * URL changes in settings.
 */
export function useSafetyEvents(
  onEvent?: (evt: SafetyEvent) => void,
): UseSafetyEventsResult {
  const [connection, setConnection] = useState<SafetyConnection>("connecting")
  const [retries, setRetries] = useState(0)
  const onEventRef = useRef(onEvent)
  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    let ws: WebSocket | null = null
    let timer: number | null = null
    let attempt = 0
    let disposed = false

    const clearTimer = () => {
      if (timer !== null) {
        window.clearTimeout(timer)
        timer = null
      }
    }

    const connect = () => {
      clearTimer()
      if (disposed) return
      setConnection("connecting")
      const token = readToken()
      try {
        ws = token
          ? new WebSocket(`${getWsBase()}/v1/safety/events`, [WS_SUBPROTOCOL, `auth.${token}`])
          : new WebSocket(`${getWsBase()}/v1/safety/events`)
      } catch {
        scheduleReconnect()
        return
      }
      const socket = ws
      socket.onopen = () => {
        attempt = 0
        setRetries(0)
        setConnection("open")
      }
      socket.onmessage = (msg) => {
        if (typeof msg.data !== "string") return
        const evt = parseSafetyEvent(msg.data)
        if (evt && evt.type !== "ping") onEventRef.current?.(evt)
      }
      socket.onclose = () => {
        if (ws !== socket) return
        ws = null
        setConnection("closed")
        scheduleReconnect()
      }
    }

    const scheduleReconnect = () => {
      if (disposed) return
      clearTimer()
      const base = Math.min(BACKOFF_MAX_MS, BACKOFF_START_MS * 2 ** attempt)
      attempt += 1
      setRetries(attempt)
      timer = window.setTimeout(connect, base / 2 + Math.random() * (base / 2))
    }

    const reconnectNow = () => {
      if (disposed) return
      if (ws && ws.readyState <= WebSocket.OPEN) return
      attempt = 0
      connect()
    }

    const restart = () => {
      const old = ws
      ws = null
      old?.close(1000)
      attempt = 0
      connect()
    }

    const onVisibility = () => {
      if (document.visibilityState === "visible") reconnectNow()
    }

    connect()
    window.addEventListener("online", reconnectNow)
    window.addEventListener("aerograph:base-url-changed", restart)
    document.addEventListener("visibilitychange", onVisibility)

    return () => {
      disposed = true
      clearTimer()
      window.removeEventListener("online", reconnectNow)
      window.removeEventListener("aerograph:base-url-changed", restart)
      document.removeEventListener("visibilitychange", onVisibility)
      const old = ws
      ws = null
      old?.close(1000)
    }
  }, [])

  return { connection, connected: connection === "open", retries }
}
