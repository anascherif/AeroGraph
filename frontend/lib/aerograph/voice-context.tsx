"use client"

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import { toast } from "sonner"
import { useAnnounce } from "./announcer"
import { ApiError, queryText, queryVoice, type VoiceAnswerResult } from "./client"
import { useOptionalSafety } from "./safety-provider"
import { useSession } from "./session-context"
import { speak, stopSpeaking, ttsAvailable } from "./tts"
import type { AnswerSource } from "./types"
import { useRecorder } from "./use-recorder"

export const MAX_RECORDING_SECONDS = 30

export interface AskEntry {
  id: number
  question: string
  answer: string
  voice: boolean
  spokenOnServer: boolean
  /** Where the answer came from, when the server says. */
  source?: AnswerSource
  askedAt: number
}

interface VoiceContextValue {
  log: AskEntry[]
  busy: boolean
  isRecording: boolean
  recordingSeconds: number
  voiceSupported: boolean
  /** Read answers aloud in this browser. On by default. */
  readAloud: boolean
  setReadAloud: (on: boolean) => void
  /** Ask the backend to speak voice answers on its own speaker instead. */
  serverSpeak: boolean
  setServerSpeak: (on: boolean) => void
  /** Optional location to scope questions to. */
  scopeLocation: string
  setScopeLocation: (location: string) => void
  ask: (question: string) => Promise<boolean>
  startVoice: () => Promise<void>
  finishVoice: () => Promise<void>
  cancelVoice: () => void
  toggleVoice: () => void
  /**
   * Hand ordinary recordings (not answers to a safety check) to ``fn``
   * instead of asking them as questions; null restores questions.
   */
  setAudioHandler: (fn: ((audio: Blob) => Promise<void>) | null) => void
}

const VoiceContext = createContext<VoiceContextValue | null>(null)

const READ_ALOUD_KEY = "aerograph:read-aloud"
const SERVER_SPEAK_KEY = "aerograph:server-speak"

function readFlag(key: string, fallback: boolean): boolean {
  try {
    const v = window.localStorage.getItem(key)
    return v == null ? fallback : v === "1"
  } catch {
    return fallback
  }
}

function writeFlag(key: string, on: boolean) {
  try {
    window.localStorage.setItem(key, on ? "1" : "0")
  } catch {
    // The preference just won't survive a reload.
  }
}

/** True when a key press would type into, or activate, the focused element. */
function focusUsesKey(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  if (target.closest("input, textarea, select, button, a[href], summary")) return true
  const role = target.closest("[role]")?.getAttribute("role")
  return (
    !!role &&
    [
      "button",
      "checkbox",
      "combobox",
      "listbox",
      "menuitem",
      "option",
      "radio",
      "slider",
      "switch",
      "tab",
      "textbox",
    ].includes(role)
  )
}

let nextEntryId = 1

/** What a recording is for, decided when it starts. */
interface RecordingRoute {
  /** The safety check that was asking when recording started. */
  checkIncident: string | null
  /** The alert whose follow-up could be requested when recording started. */
  followUpIncident: string | null
}

/**
 * Asking questions, by text or voice, from anywhere in the dashboard. The
 * log and settings live here so the header microphone and the Ask tab share
 * them, and so global shortcuts work on every tab:
 *   hold Space (when no control has focus)  push-to-talk
 *   Alt+V                                   start / stop and send
 *   Esc                                     stop speech, cancel recording
 * The voice shortcuts are left alone when the browser cannot record (for
 * example a page opened over plain http from another machine), so Space
 * still scrolls.
 *
 * Where a recording goes is decided by what was going on when it STARTED,
 * so a question begun just before a safety check is still a question:
 *   - started while "Are you okay?" was asking (and the same check is still
 *     open when it ends): the spoken answer to the check;
 *   - started after an alert, while "tell my contacts I'm okay" can be
 *     said: sent to the safety monitor first, and asked as a question if
 *     the words were not about the alert;
 *   - anything else: a question.
 * There is one recorder for the whole page; the safety banner's "Answer by
 * voice" button uses it too, so two recordings can never answer at once.
 */
export function VoiceProvider({ children }: { children: React.ReactNode }) {
  const { active } = useSession()
  const safety = useOptionalSafety()
  const announce = useAnnounce()
  const [log, setLog] = useState<AskEntry[]>([])
  const [busy, setBusy] = useState(false)
  const [readAloud, setReadAloudState] = useState(true)
  const [serverSpeak, setServerSpeakState] = useState(false)
  const [scopeLocation, setScopeLocation] = useState("")

  useEffect(() => {
    setReadAloudState(readFlag(READ_ALOUD_KEY, true))
    setServerSpeakState(readFlag(SERVER_SPEAK_KEY, false))
  }, [])

  const setReadAloud = useCallback((on: boolean) => {
    setReadAloudState(on)
    writeFlag(READ_ALOUD_KEY, on)
    // Obstacle warnings follow this setting too.
    if (!on) stopSpeaking("hazard")
  }, [])

  const setServerSpeak = useCallback((on: boolean) => {
    setServerSpeakState(on)
    writeFlag(SERVER_SPEAK_KEY, on)
  }, [])

  // Latest values for the stable callbacks below.
  const stateRef = useRef({ active, scopeLocation, readAloud, serverSpeak, safety })
  useEffect(() => {
    stateRef.current = { active, scopeLocation, readAloud, serverSpeak, safety }
  }, [active, scopeLocation, readAloud, serverSpeak, safety])

  const scope = useCallback(() => {
    const { active, scopeLocation } = stateRef.current
    const opts: { session_id?: string; location_name?: string } = {}
    if (active) opts.session_id = active.sessionId
    if (scopeLocation.trim()) opts.location_name = scopeLocation.trim()
    return opts
  }, [])

  const deliver = useCallback(
    (entry: AskEntry) => {
      setLog((l) => [entry, ...l])
      const { readAloud } = stateRef.current
      if (entry.spokenOnServer) {
        announce(`Answer: ${entry.answer}`)
      } else if (readAloud && ttsAvailable()) {
        // Spoken by the browser; a second, screen-reader copy would overlap.
        speak(entry.answer, { level: "answer" })
      } else {
        announce(`Answer: ${entry.answer}`)
      }
    },
    [announce],
  )

  const fail = useCallback(
    (err: unknown, fallback: string) => {
      const msg = err instanceof ApiError ? err.message : fallback
      toast.error(msg)
      announce(msg, { assertive: true })
    },
    [announce],
  )

  const ask = useCallback(
    async (question: string) => {
      const text = question.trim()
      if (!text) return false
      setBusy(true)
      announce("Thinking…")
      try {
        const res = await queryText(text, scope())
        deliver({
          id: nextEntryId++,
          question: text,
          answer: res.answer,
          voice: false,
          spokenOnServer: false,
          source: res.source,
          askedAt: Date.now(),
        })
        return true
      } catch (err) {
        fail(err, "Couldn't get an answer.")
        return false
      } finally {
        setBusy(false)
      }
    },
    [announce, deliver, fail, scope],
  )

  const askHeard = useCallback(
    async (question: string) => {
      const res = await queryText(question, scope())
      deliver({
        id: nextEntryId++,
        question,
        answer: res.answer,
        voice: true,
        spokenOnServer: false,
        source: res.source,
        askedAt: Date.now(),
      })
    },
    [deliver, scope],
  )

  const answerSafetyCheck = useCallback(
    async (blob: Blob, answerByVoice: (audio: Blob) => Promise<VoiceAnswerResult>) => {
      announce("Sending your answer to the safety check", { assertive: true })
      setBusy(true)
      try {
        const result = await answerByVoice(blob)
        if (result.classification === "unclear") {
          announce(
            `Heard “${result.transcription || "nothing"}”. Say “I'm okay”, or press the I'm okay button.`,
            { assertive: true },
          )
        } else if (result.classification === "distress") {
          announce("Heard a call for help. Sending the alert now.", { assertive: true })
        }
        // "ok" ends the check; the safety banner says so.
      } catch (err) {
        fail(err, "Couldn't send your answer. Press the I'm okay button instead.")
      } finally {
        setBusy(false)
      }
    },
    [announce, fail],
  )

  /**
   * After an alert: send the recording to the safety monitor. Returns false
   * when it should be asked as a question instead (the follow-up closed in
   * the meantime); words that were not about the alert are asked here.
   */
  const answerFollowUp = useCallback(
    async (blob: Blob, answerByVoice: (audio: Blob) => Promise<VoiceAnswerResult>) => {
      setBusy(true)
      try {
        const result = await answerByVoice(blob)
        if (!result.handled && result.transcription) {
          announce("Thinking…")
          await askHeard(result.transcription)
        }
        return true
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) return false
        fail(err, "Couldn't send what you said. Use the button on the safety banner instead.")
        return true
      } finally {
        setBusy(false)
      }
    },
    [announce, askHeard, fail],
  )

  const audioHandler = useRef<((audio: Blob) => Promise<void>) | null>(null)
  const setAudioHandler = useCallback((fn: ((audio: Blob) => Promise<void>) | null) => {
    audioHandler.current = fn
  }, [])

  const finishRef = useRef<() => Promise<void>>(async () => {})
  const {
    isRecording,
    seconds: recordingSeconds,
    supported: voiceSupported,
    start: startRecorder,
    stop: stopRecorder,
    cancel: cancelRecorder,
  } = useRecorder({
    maxSeconds: MAX_RECORDING_SECONDS,
    onMaxDuration: () => void finishRef.current(),
  })

  // Tracks intent rather than React state, so that releasing Space while
  // the browser is still asking for microphone permission is not lost.
  const wantRecording = useRef(false)
  const recording = useRef(false)
  const route = useRef<RecordingRoute>({ checkIncident: null, followUpIncident: null })

  const startVoice = useCallback(async () => {
    if (wantRecording.current || recording.current) return
    wantRecording.current = true
    const { safety } = stateRef.current
    route.current = {
      checkIncident: safety?.state === "confirming" ? safety.incidentId : null,
      followUpIncident: safety?.followUpOpen ? (safety.followUp?.incident_id ?? null) : null,
    }
    try {
      await startRecorder()
    } catch (err) {
      wantRecording.current = false
      const denied = err instanceof DOMException && err.name === "NotAllowedError"
      const msg = denied
        ? "Microphone access was blocked. Allow it in the browser's site settings."
        : "Couldn't start the microphone."
      toast.error(msg)
      announce(msg, { assertive: true })
      return
    }
    if (!wantRecording.current) {
      // Released or cancelled before the microphone was ready.
      cancelRecorder()
      return
    }
    recording.current = true
    announce("Listening", { assertive: true })
  }, [announce, cancelRecorder, startRecorder])

  const finishVoice = useCallback(async () => {
    wantRecording.current = false
    if (!recording.current) return
    recording.current = false
    const blob = await stopRecorder()
    if (!blob) {
      announce("Nothing was recorded.", { assertive: true })
      return
    }
    // "Help" or "I'm okay" must reach the safety check that asked, and a
    // question begun before a check must not answer it.
    const { safety } = stateRef.current
    const { checkIncident, followUpIncident } = route.current
    if (safety && checkIncident) {
      if (safety.state === "confirming" && safety.incidentId === checkIncident) {
        await answerSafetyCheck(blob, safety.answerByVoice)
        return
      }
      // The check ended while recording. If it alerted the contacts, "I'm
      // okay" still means something there; it is never a question.
      if (safety.followUpOpen && safety.followUp?.incident_id === checkIncident) {
        if (await answerFollowUp(blob, safety.answerByVoice)) return
      }
      announce("The safety check had already ended.", { assertive: true })
      return
    }
    if (
      safety &&
      followUpIncident &&
      safety.followUpOpen &&
      safety.followUp?.incident_id === followUpIncident &&
      (await answerFollowUp(blob, safety.answerByVoice))
    ) {
      return
    }
    const handler = audioHandler.current
    if (handler) {
      setBusy(true)
      try {
        await handler(blob)
      } catch (err) {
        fail(err, "I couldn't reach the laptop. Try again.")
      } finally {
        setBusy(false)
      }
      return
    }
    announce("Sending your question")
    setBusy(true)
    try {
      const { serverSpeak } = stateRef.current
      const res = await queryVoice(blob, { ...scope(), speak: serverSpeak })
      deliver({
        id: nextEntryId++,
        question: res.transcription,
        answer: res.answer,
        voice: true,
        spokenOnServer: Boolean(res.spoken),
        source: res.source,
        askedAt: Date.now(),
      })
    } catch (err) {
      fail(err, "Couldn't answer the voice question.")
    } finally {
      setBusy(false)
    }
  }, [announce, answerFollowUp, answerSafetyCheck, deliver, fail, scope, stopRecorder])

  useEffect(() => {
    finishRef.current = finishVoice
  }, [finishVoice])

  const cancelVoice = useCallback(() => {
    wantRecording.current = false
    if (!recording.current) return
    recording.current = false
    cancelRecorder()
    announce("Recording cancelled", { assertive: true })
  }, [announce, cancelRecorder])

  const toggleVoice = useCallback(() => {
    if (wantRecording.current || recording.current) void finishVoice()
    else void startVoice()
  }, [finishVoice, startVoice])

  // Global keyboard shortcuts.
  const handlersRef = useRef({
    startVoice,
    finishVoice,
    cancelVoice,
    toggleVoice,
    voiceSupported,
  })
  useEffect(() => {
    handlersRef.current = { startVoice, finishVoice, cancelVoice, toggleVoice, voiceSupported }
  }, [startVoice, finishVoice, cancelVoice, toggleVoice, voiceSupported])

  useEffect(() => {
    let spaceHeld = false
    const onKeyDown = (e: KeyboardEvent) => {
      const h = handlersRef.current
      if (e.key === "Escape") {
        stopSpeaking()
        h.cancelVoice()
      } else if (!h.voiceSupported) {
        // Leave Space and Alt+V to the browser when there is no microphone.
        return
      } else if (e.altKey && !e.ctrlKey && !e.metaKey && e.code === "KeyV") {
        // e.code, not e.key: on macOS Option+V types "√".
        e.preventDefault()
        if (!e.repeat) h.toggleVoice()
      } else if (
        e.code === "Space" &&
        !e.altKey &&
        !e.ctrlKey &&
        !e.metaKey &&
        !focusUsesKey(e.target)
      ) {
        e.preventDefault() // don't scroll the page
        if (!e.repeat && !spaceHeld) {
          spaceHeld = true
          void h.startVoice()
        }
      }
    }
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === "Space" && spaceHeld) {
        spaceHeld = false
        e.preventDefault()
        void handlersRef.current.finishVoice()
      }
    }
    // Releasing Space in another window would otherwise leave the mic on.
    const onBlur = () => {
      if (spaceHeld) {
        spaceHeld = false
        void handlersRef.current.finishVoice()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    window.addEventListener("keyup", onKeyUp)
    window.addEventListener("blur", onBlur)
    return () => {
      window.removeEventListener("keydown", onKeyDown)
      window.removeEventListener("keyup", onKeyUp)
      window.removeEventListener("blur", onBlur)
    }
  }, [])

  const value = useMemo<VoiceContextValue>(
    () => ({
      log,
      busy,
      isRecording,
      recordingSeconds,
      voiceSupported,
      readAloud,
      setReadAloud,
      serverSpeak,
      setServerSpeak,
      scopeLocation,
      setScopeLocation,
      ask,
      startVoice,
      finishVoice,
      cancelVoice,
      toggleVoice,
      setAudioHandler,
    }),
    [
      log,
      busy,
      isRecording,
      recordingSeconds,
      voiceSupported,
      readAloud,
      setReadAloud,
      serverSpeak,
      setServerSpeak,
      scopeLocation,
      ask,
      startVoice,
      finishVoice,
      cancelVoice,
      toggleVoice,
      setAudioHandler,
    ],
  )

  return <VoiceContext.Provider value={value}>{children}</VoiceContext.Provider>
}

/** Voice state from the nearest VoiceProvider, or null outside one. */
export function useOptionalVoice(): VoiceContextValue | null {
  return useContext(VoiceContext)
}

export function useVoice(): VoiceContextValue {
  const ctx = useContext(VoiceContext)
  if (!ctx) throw new Error("useVoice must be used within VoiceProvider")
  return ctx
}
