"use client"

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import useSWR from "swr"
import {
  ApiError,
  answerSafetyByVoice,
  getSafetyStatus,
  type VoiceAnswerResult,
} from "./client"
import { getApiBase, getAuthToken, useApiConfig } from "./config"
import {
  useSafetyEvents,
  type AnswerClassification,
  type ChannelCounts,
  type SafetyConnection,
  type SafetyEvent,
  type SafetyFollowUp,
  type SafetyMonitorState,
  type SafetyOutcome,
  type SafetyStatusSnapshot,
} from "./safety-events"
import { speak, stopSpeaking, useTtsAvailable } from "./tts"

const SPOKEN_PROMPT = "Are you okay? Say I'm okay, or press the button."

/**
 * POST to a safety endpoint with a JSON body, as the API contract asks
 * (/cancel names the check it is for; /test_alert and /all_clear take a
 * JSON object too).
 */
async function postSafety<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const base = getApiBase()
  const token = getAuthToken()
  let res: Response
  try {
    res = await fetch(`${base}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, `Cannot reach the AeroGraph backend at ${base}. Is it running?`)
  }
  if (!res.ok) {
    let detail: unknown = null
    try {
      detail = ((await res.json()) as { detail?: unknown })?.detail
    } catch {
      // Not JSON (a proxy error page): fall back to a generic message.
    }
    throw new ApiError(
      res.status,
      typeof detail === "string" && detail.trim()
        ? detail
        : `The server had a problem (error ${res.status}).`,
    )
  }
  return res.json() as Promise<T>
}

interface CancelResult {
  cancelled: boolean
  state: SafetyMonitorState
}

export type SafetyActivity =
  | { kind: "escalating"; incidentId: string; contactsCount: number }
  | {
      kind: "escalated"
      incidentId: string
      outcome: SafetyOutcome
      delivered: number
      /** Sends that ran out of time and may still arrive. */
      timedOut: number
      channels: Record<string, ChannelCounts>
    }
  | { kind: "cancelled"; incidentId: string; outcome: SafetyOutcome; heardText: string }
  | { kind: "too_late"; incidentId: string | null }
  | { kind: "all_clear"; incidentId: string; delivered: number }

export interface SafetyContextValue {
  status: SafetyStatusSnapshot | null
  state: SafetyMonitorState | "unknown"
  /** Live WebSocket connection; when false the status comes from polling. */
  connection: SafetyConnection
  live: boolean
  reachable: boolean
  /** Local clock (ms) at which the current confirmation window closes. */
  deadline: number | null
  incidentId: string | null
  isTest: boolean
  /** The latest escalation or cancellation, until dismissed or a new check starts. */
  activity: SafetyActivity | null
  lastHeard: { text: string; classification: AnswerClassification } | null
  /** After an alert: whether a "they're okay" update can be sent. */
  followUp: SafetyFollowUp | null
  /** True when this provider reads the "Are you okay?" prompt aloud itself. */
  speaksPrompts: boolean
  /** The "I'm okay" button: false if there was nothing (any more) to cancel. */
  sayOkay: () => Promise<boolean>
  /** Tell the contacts who got the alert that the wearer is okay. */
  sendAllClear: () => Promise<void>
  /** Send a recorded spoken answer; the backend transcribes and classifies it. */
  answerByVoice: (audio: Blob) => Promise<VoiceAnswerResult>
  triggerTest: () => Promise<void>
  dismissActivity: () => void
}

const SafetyContext = createContext<SafetyContextValue | null>(null)

const POLL_FALLBACK_MS = 2000
const POLL_WHILE_LIVE_MS = 15000

export function SafetyProvider({
  children,
  speakPrompts = true,
}: {
  children: ReactNode
  /** Read the "Are you okay?" prompt aloud with the browser's speech synthesis. */
  speakPrompts?: boolean
}) {
  const [wsStatus, setWsStatus] = useState<SafetyStatusSnapshot | null>(null)
  const [deadline, setDeadline] = useState<number | null>(null)
  const [activity, setActivity] = useState<SafetyActivity | null>(null)
  const [lastHeard, setLastHeard] =
    useState<SafetyContextValue["lastHeard"]>(null)
  const [refreshTick, setRefreshTick] = useState(0)

  const handleEvent = useCallback((evt: SafetyEvent) => {
    switch (evt.type) {
      case "snapshot":
        setWsStatus(evt.data)
        setDeadline(
          evt.data.state === "confirming"
            ? Date.now() + evt.data.confirmation_remaining_s * 1000
            : null,
        )
        break
      case "state":
        setWsStatus((prev) =>
          prev
            ? {
                ...prev,
                state: evt.to,
                state_since: evt.ts,
                current_incident_id: evt.incident_id ?? prev.current_incident_id,
              }
            : prev,
        )
        if (evt.to !== "confirming") setDeadline(null)
        if (evt.to === "confirming") {
          setActivity(null)
          setLastHeard(null)
        }
        break
      case "confirming":
        // Use the server's own clock difference so browser/server clock
        // skew does not shorten or lengthen the countdown.
        setDeadline(Date.now() + Math.max(0, evt.deadline - evt.ts) * 1000)
        setWsStatus((prev) =>
          prev
            ? {
                ...prev,
                state: "confirming",
                current_incident_id: evt.incident_id,
                is_test: evt.is_test,
                confirmation_s: evt.confirmation_s,
              }
            : prev,
        )
        break
      case "heard":
        setLastHeard({ text: evt.text, classification: evt.classification })
        break
      case "escalating":
        setActivity({
          kind: "escalating",
          incidentId: evt.incident_id,
          contactsCount: evt.contacts_count,
        })
        break
      case "follow_up_offered":
        setRefreshTick((n) => n + 1)
        break
      case "escalated":
        setRefreshTick((n) => n + 1)
        setActivity({
          kind: "escalated",
          incidentId: evt.incident_id,
          outcome: evt.outcome,
          delivered: evt.delivered,
          timedOut: evt.timed_out ?? 0,
          channels: evt.channels,
        })
        break
      case "cancelled":
        setActivity({
          kind: "cancelled",
          incidentId: evt.incident_id,
          outcome: evt.outcome,
          heardText: evt.heard_text,
        })
        break
      case "all_clear":
        setActivity({ kind: "all_clear", incidentId: evt.incident_id, delivered: evt.delivered })
        setWsStatus((prev) =>
          prev?.follow_up
            ? {
                ...prev,
                follow_up: { ...prev.follow_up, available: false, sent: evt.delivered > 0 },
              }
            : prev,
        )
        break
    }
  }, [])

  const { connection, connected } = useSafetyEvents(handleEvent)

  const { key: configKey } = useApiConfig()
  const { data: polled, error: pollError, mutate } = useSWR(
    ["safety-status", configKey],
    getSafetyStatus,
    {
      refreshInterval: connected ? POLL_WHILE_LIVE_MS : POLL_FALLBACK_MS,
      dedupingInterval: 1000,
      shouldRetryOnError: true,
    },
  )
  const polledStatus = polled ?? null

  // The snapshot only arrives on connect, so newer fields (the follow-up
  // offer) come from polling even while the socket is live.
  const status = useMemo(
    () =>
      connected && wsStatus
        ? { ...wsStatus, follow_up: polledStatus?.follow_up ?? wsStatus.follow_up ?? null }
        : polledStatus,
    [connected, wsStatus, polledStatus],
  )
  const state: SafetyContextValue["state"] = status?.state ?? "unknown"
  const incidentId = status?.current_incident_id ?? null
  const followUp = status?.follow_up ?? null
  const ttsReady = useTtsAvailable()
  const speaksPrompts = speakPrompts && ttsReady

  // The follow-up offer is only in the status, so fetch it as soon as an
  // alert finishes or the wearer says they're okay afterwards.
  useEffect(() => {
    if (refreshTick > 0) void mutate()
  }, [refreshTick, mutate])

  // Without the WebSocket, derive the countdown from the polled status.
  useEffect(() => {
    if (connected) return
    if (polledStatus?.state === "confirming") {
      setDeadline(Date.now() + polledStatus.confirmation_remaining_s * 1000)
    } else {
      setDeadline(null)
    }
  }, [connected, polledStatus])

  // Speak the prompt once per incident, whichever source noticed it first.
  const spokenFor = useRef<string | null>(null)
  useEffect(() => {
    if (!speakPrompts || state !== "confirming" || !incidentId) return
    if (spokenFor.current === incidentId) return
    spokenFor.current = incidentId
    speak(SPOKEN_PROMPT, { level: "safety" })
  }, [speakPrompts, state, incidentId])

  // Once the check is over, drop a prompt that is still queued (for example
  // one held back while the microphone was recording).
  const wasConfirming = useRef(false)
  useEffect(() => {
    if (wasConfirming.current && state !== "confirming") stopSpeaking("safety")
    wasConfirming.current = state === "confirming"
  }, [state])

  const sayOkay = useCallback(async () => {
    // Name the check the button was shown for, so a late press can never
    // cancel the next one.
    const target = state === "confirming" || state === "escalating" ? incidentId : null
    let result: CancelResult
    try {
      result = await postSafety<CancelResult>(
        "/v1/safety/cancel",
        target ? { incident_id: target } : {},
      )
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        void mutate()
        return false // that check already ended
      }
      throw e
    }
    if (result.cancelled) {
      setActivity({
        kind: "cancelled",
        incidentId: target ?? "",
        outcome: "cancelled_by_ui",
        heardText: "",
      })
    } else if (result.state === "escalating") {
      setActivity({ kind: "too_late", incidentId: target })
    }
    void mutate()
    return result.cancelled
  }, [state, incidentId, mutate])

  const sendAllClear = useCallback(async () => {
    await postSafety("/v1/safety/all_clear", followUp ? { incident_id: followUp.incident_id } : {})
    void mutate()
  }, [followUp, mutate])

  const answerByVoice = useCallback(
    async (audio: Blob) => {
      const result = await answerSafetyByVoice(audio)
      void mutate()
      return result
    },
    [mutate],
  )

  const triggerTest = useCallback(async () => {
    await postSafety("/v1/safety/test_alert", {})
    setActivity(null)
    void mutate()
  }, [mutate])

  const dismissActivity = useCallback(() => setActivity(null), [])

  const value = useMemo<SafetyContextValue>(
    () => ({
      status,
      state,
      connection,
      live: connected,
      reachable: connected || (!!polledStatus && !pollError),
      deadline,
      incidentId,
      isTest: !!status?.is_test,
      activity,
      lastHeard,
      followUp,
      speaksPrompts,
      sayOkay,
      sendAllClear,
      answerByVoice,
      triggerTest,
      dismissActivity,
    }),
    [
      status,
      state,
      connection,
      connected,
      polledStatus,
      pollError,
      deadline,
      incidentId,
      activity,
      lastHeard,
      followUp,
      speaksPrompts,
      sayOkay,
      sendAllClear,
      answerByVoice,
      triggerTest,
      dismissActivity,
    ],
  )

  return <SafetyContext.Provider value={value}>{children}</SafetyContext.Provider>
}

/** Safety state from the nearest SafetyProvider, or null outside one. */
export function useOptionalSafety(): SafetyContextValue | null {
  return useContext(SafetyContext)
}

export function useSafety(): SafetyContextValue {
  const ctx = useContext(SafetyContext)
  if (!ctx) throw new Error("useSafety must be used inside <SafetyProvider>")
  return ctx
}

/** Whole seconds left until ``deadline`` (ms), re-rendering 4x a second. */
export function useCountdown(deadline: number | null): number | null {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (deadline === null) return
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), 250)
    return () => window.clearInterval(id)
  }, [deadline])
  if (deadline === null) return null
  return Math.max(0, Math.ceil((deadline - now) / 1000))
}
