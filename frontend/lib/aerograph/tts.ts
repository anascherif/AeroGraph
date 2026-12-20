"use client"

import { useEffect, useState } from "react"
import {
  type SpeakResult,
  type SpeechLevel,
  SpeechQueue,
  type SpeechState,
} from "./speech-queue"

export type { SpeakResult, SpeechLevel, SpeechState } from "./speech-queue"

/**
 * How important an utterance is. The level names are preferred; the older
 * forms still work: `true` or "high" mean a hazard alert, `false` means
 * normal priority.
 */
export type SpeakPriority = SpeechLevel | "high" | boolean
export type SpeakOptions = { level?: SpeakPriority } | SpeakPriority

function toLevel(options: SpeakOptions | undefined): SpeechLevel {
  const value = typeof options === "object" && options !== null ? options.level : options
  if (value === true || value === "high") return "hazard"
  if (value === false) return "normal"
  return value ?? "answer"
}

export function ttsAvailable(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window
}

let queue: SpeechQueue | null = null

function browserQueue(): SpeechQueue | null {
  if (!ttsAvailable()) return null
  if (queue) return queue
  const synth = window.speechSynthesis
  queue = new SpeechQueue(
    {
      speak(text, done) {
        const utter = new SpeechSynthesisUtterance(text)
        utter.rate = 1
        utter.pitch = 1
        utter.onend = done
        utter.onerror = done
        synth.speak(utter)
      },
      cancel() {
        synth.cancel()
      },
    },
    {
      set: (fn, ms) => window.setTimeout(fn, ms),
      clear: (handle) => window.clearTimeout(handle as number),
    },
  )
  return queue
}

/**
 * Say `text` with the browser's voice through the shared queue. The default
 * level is "answer"; safety prompts use "safety", obstacle alerts "hazard"
 * or "normal". Returns "dropped" when nothing will be said.
 */
export function speak(text: string, options?: SpeakOptions): SpeakResult {
  return browserQueue()?.speak(text, toLevel(options)) ?? "dropped"
}

/**
 * Stop speech up to and including `upTo` (default "answer"), so Esc ends an
 * answer without silencing a safety prompt or an obstacle warning.
 */
export function stopSpeaking(upTo: SpeechLevel = "answer") {
  browserQueue()?.stop(upTo)
}

/**
 * Keep the browser quiet (for example while the microphone records) until
 * the returned function is called. Important speech waits and plays after.
 */
export function holdSpeech(): () => void {
  return browserQueue()?.hold() ?? (() => {})
}

/** True while the browser is speaking or has speech waiting. */
export function isSpeechBusy(): boolean {
  return browserQueue()?.isBusy() ?? false
}

const SILENT: SpeechState = { speaking: false, level: null, held: false }

/** Re-renders when the dashboard starts or stops speaking. */
export function useSpeechState(): SpeechState {
  const [state, setState] = useState<SpeechState>(SILENT)
  useEffect(() => {
    const q = browserQueue()
    if (!q) return
    setState(q.state())
    return q.subscribe(setState)
  }, [])
  return state
}

/**
 * ttsAvailable() for render code: false during server rendering and the
 * first client render, so the markup matches and hydration does not fail.
 */
export function useTtsAvailable(): boolean {
  const [available, setAvailable] = useState(false)
  useEffect(() => setAvailable(ttsAvailable()), [])
  return available
}
