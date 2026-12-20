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
import { ApiError, cancelSafetyAlert, getSafetyStatus, testSafetyAlert } from "./client"
import { getApiBase } from "./config"
import {
  AUTH_TOKEN_KEY,
  useSafetyEvents,
  type AnswerClassification,
  type ChannelCounts,
  type SafetyConnection,
  type SafetyEvent,
  type SafetyMonitorState,
  type SafetyOutcome,
  type SafetyStatusSnapshot,
} from "./safety-events"
import { speak } from "./tts"

export const SPOKEN_PROMPT = "Are you okay? Say I'm okay, or press the button."

export type SafetyActivity =
  | { kind: "escalating"; incidentId: string; contactsCount: number }
  | {
      kind: "escalated"
      incidentId: string
      outcome: SafetyOutcome
      delivered: number
      channels: Record<string, ChannelCounts>
    }
  | { kind: "cancelled"; incidentId: string; outcome: SafetyOutcome; heardText: string }
  | { kind: "too_late"; incidentId: string | null }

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
  sayOkay: () => Promise<boolean>
  /** Send a recorded spoken answer; the backend transcribes and classifies it. */
  answerByVoice: (audio: Blob) => Promise<VoiceAnswerResult>
  triggerTest: () => Promise<void>
  dismissActivity: () => void
}

export interface VoiceAnswerResult {
  transcription: string
  classification: AnswerClassification
  state: SafetyMonitorState
}

async function postVoiceAnswer(audio: Blob): Promise<VoiceAnswerResult> {
  const form = new FormData()
  form.append("audio", audio, "answer.webm")
  const token = window.localStorage.getItem(AUTH_TOKEN_KEY)?.trim()
  let res: Response
  try {
    res = await fetch(`${getApiBase()}/v1/safety/voice_audio`, {
      method: "POST",
      body: form,
      headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    })
  } catch {
    throw new ApiError(0, "Cannot reach the AeroGraph backend.")
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`
    try {
      const body = await res.json()
      if (typeof body?.detail === "string") detail = body.detail
    } catch {
      // keep the generic message
    }
    throw new ApiError(res.status, detail)
  }
  return (await res.json()) as VoiceAnswerResult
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
      case "escalated":
        setActivity({
          kind: "escalated",
          incidentId: evt.incident_id,
          outcome: evt.outcome,
          delivered: evt.delivered,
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
    }
  }, [])

  const { connection, connected } = useSafetyEvents(handleEvent)

  const { data: polled, error: pollError, mutate } = useSWR(
    "safety-status",
    getSafetyStatus,
    {
      refreshInterval: connected ? POLL_WHILE_LIVE_MS : POLL_FALLBACK_MS,
      dedupingInterval: 1000,
      shouldRetryOnError: true,
    },
  )
  const polledStatus = (polled as unknown as SafetyStatusSnapshot | undefined) ?? null

  const status = connected && wsStatus ? wsStatus : polledStatus
  const state: SafetyContextValue["state"] = status?.state ?? "unknown"
  const incidentId = status?.current_incident_id ?? null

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
    speak(SPOKEN_PROMPT)
  }, [speakPrompts, state, incidentId])

  const sayOkay = useCallback(async () => {
    const result = await cancelSafetyAlert()
    if (result.cancelled) {
      setActivity({
        kind: "cancelled",
        incidentId: incidentId ?? "",
        outcome: "cancelled_by_ui",
        heardText: "",
      })
    } else if (result.state === "escalating") {
      setActivity({ kind: "too_late", incidentId })
    }
    void mutate()
    return result.cancelled
  }, [incidentId, mutate])

  const answerByVoice = useCallback(
    async (audio: Blob) => {
      const result = await postVoiceAnswer(audio)
      void mutate()
      return result
    },
    [mutate],
  )

  const triggerTest = useCallback(async () => {
    await testSafetyAlert()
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
      sayOkay,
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
      sayOkay,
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
