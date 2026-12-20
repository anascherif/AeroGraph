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
  postSafety,
  type VoiceAnswerResult,
} from "./client"
import { getApiBase, useApiConfig } from "./config"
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
import { dropSpeech, speak, useTtsAvailable } from "./tts"

/** The backend's prompt, for when a check is known only from polling. */
const CONFIRMATION_PROMPT =
  "Are you okay? Say I'm okay, or press the I'm okay button. " +
  "If I don't hear from you, I will alert your emergency contacts."

function isLoopbackHost(host: string): boolean {
  const h = host.toLowerCase().replace(/^\[|\]$/g, "")
  return h === "localhost" || h.endsWith(".localhost") || h === "::1" || /^127\./.test(h)
}

/**
 * True when this page and the backend run on the same machine (both
 * addresses are loopback), so the backend's speaker is heard here.
 */
function sameMachineAsBackend(): boolean {
  if (typeof window === "undefined") return false
  try {
    return (
      isLoopbackHost(window.location.hostname) && isLoopbackHost(new URL(getApiBase()).hostname)
    )
  } catch {
    return false
  }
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
  /**
   * True when the safety prompts are heard aloud where this page is: said
   * by this page, or by the backend's speaker on the same machine.
   */
  speaksPrompts: boolean
  /** After an alert, while "tell my contacts I'm okay" can still be said. */
  followUpOpen: boolean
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
  /**
   * Say the safety prompts and outcomes with the browser's voice when the
   * backend's speaker is off or on another machine.
   */
  speakPrompts?: boolean
}) {
  const [wsStatus, setWsStatus] = useState<SafetyStatusSnapshot | null>(null)
  const [deadline, setDeadline] = useState<number | null>(null)
  const [activity, setActivity] = useState<SafetyActivity | null>(null)
  const [lastHeard, setLastHeard] =
    useState<SafetyContextValue["lastHeard"]>(null)
  const [refreshTick, setRefreshTick] = useState(0)

  // Whether this page should say what the monitor says: only where the
  // backend's own speaker is off or out of earshot, so one machine never
  // hears "Are you okay?" twice. The stable event handler reads it through
  // a ref.
  const ttsReady = useTtsAvailable()
  const { key: configKey } = useApiConfig()
  const [sameMachine, setSameMachine] = useState(false)
  useEffect(() => setSameMachine(sameMachineAsBackend()), [configKey])
  const voice = useRef({ enabled: false, sameMachine: false })
  useEffect(() => {
    voice.current = { enabled: speakPrompts && ttsReady, sameMachine }
  }, [speakPrompts, ttsReady, sameMachine])
  const promptSaidFor = useRef<string | null>(null)

  const pageShouldSpeak = useCallback((serverSpeaks: boolean | undefined) => {
    const { enabled, sameMachine } = voice.current
    // A backend that does not say whether it speaks always did.
    return enabled && !((serverSpeaks ?? true) && sameMachine)
  }, [])

  // The prompt is said once per incident, whichever source noticed it first.
  const sayPrompt = useCallback(
    (incident: string | null, text: string, serverSpeaks: boolean | undefined) => {
      if (!incident || promptSaidFor.current === incident) return
      promptSaidFor.current = incident
      if (pageShouldSpeak(serverSpeaks)) speak(text, { level: "safety" })
    },
    [pageShouldSpeak],
  )

  const handleEvent = useCallback((evt: SafetyEvent) => {
    switch (evt.type) {
      case "snapshot":
        setWsStatus(evt.data)
        setDeadline(
          evt.data.state === "confirming"
            ? Date.now() + evt.data.confirmation_remaining_s * 1000
            : null,
        )
        // Opened (or reconnected) in the middle of a check.
        if (evt.data.state === "confirming") {
          sayPrompt(evt.data.current_incident_id, CONFIRMATION_PROMPT, evt.data.server_speech)
        }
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
        // The check is over: a prompt still playing or queued (for example
        // held back while the microphone recorded) is no longer true. Done
        // here, in event order, so the outcome said right after survives.
        if (evt.from === "confirming") dropSpeech("safety")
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
      case "speech":
        if (evt.kind === "prompt") {
          sayPrompt(evt.incident_id, evt.text, evt.server_spoken)
        } else if (pageShouldSpeak(evt.server_spoken)) {
          speak(evt.text, { level: "safety" })
        }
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
  }, [pageShouldSpeak, sayPrompt])

  const { connection, connected } = useSafetyEvents(handleEvent)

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
  const followUpOpen = !!followUp && followUp.available && !followUp.sent
  const serverSpeaks = status?.server_speech ?? true
  const speaksPrompts = (serverSpeaks && sameMachine) || (speakPrompts && ttsReady)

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

  // Without the WebSocket there are no speech events: say the prompt when
  // polling notices a check, and drop it once polling sees the check end.
  const wasConfirming = useRef(false)
  useEffect(() => {
    if (!connected && state === "confirming") {
      sayPrompt(incidentId, CONFIRMATION_PROMPT, polledStatus?.server_speech)
    }
    if (!connected && wasConfirming.current && state !== "confirming") dropSpeech("safety")
    wasConfirming.current = state === "confirming"
  }, [connected, state, incidentId, polledStatus, sayPrompt])

  const sayOkay = useCallback(async () => {
    // Name the check the button was shown for, so a late press can never
    // cancel the next one.
    const target = state === "confirming" || state === "escalating" ? incidentId : null
    let result: CancelResult
    try {
      result = await postSafety<CancelResult>("cancel", target ? { incident_id: target } : {})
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
    await postSafety("all_clear", followUp ? { incident_id: followUp.incident_id } : {})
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
    await postSafety("test_alert", {})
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
      followUpOpen,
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
      followUpOpen,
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
