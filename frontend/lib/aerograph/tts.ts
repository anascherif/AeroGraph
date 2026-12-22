"use client"

import { useEffect, useState } from "react"
import { rateFor } from "./voice-settings"
import {
  type SpeakOptions,
  type SpeakResult,
  type SpeechLevel,
  SpeechQueue,
  type SpeechState,
  toSpeechLevel,
} from "./speech-queue"

export type { SpeakOptions, SpeakResult, SpeechLevel, SpeechState } from "./speech-queue"

export function ttsAvailable(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window
}

let queue: SpeechQueue | null = null
let rate = 1

/** How fast answers are spoken; warnings are capped (see voice-settings). */
export function setSpeechRate(value: number) {
  rate = value
}

function browserQueue(): SpeechQueue | null {
  if (!ttsAvailable()) return null
  if (queue) return queue
  const synth = window.speechSynthesis
  queue = new SpeechQueue(
    {
      speak(text, done, level) {
        const utter = new SpeechSynthesisUtterance(text)
        utter.rate = rateFor(level, rate)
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
  return browserQueue()?.speak(text, toSpeechLevel(options)) ?? "dropped"
}

/**
 * Stop speech up to and including `upTo` (default "answer"), so Esc ends an
 * answer without silencing a safety prompt or an obstacle warning.
 */
export function stopSpeaking(upTo: SpeechLevel = "answer") {
  browserQueue()?.stop(upTo)
}

/**
 * Drop speech of exactly `level`, queued or in progress; other levels keep
 * playing (so ending a safety check never drops a waiting obstacle alert).
 */
export function dropSpeech(level: SpeechLevel) {
  browserQueue()?.drop(level)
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
