"use client"

// Spoken output helpers shared by live alerts and the diff summary.

import type { DiffResponse } from "./types"
import { speak, ttsAvailable } from "./tts"

export type SpeechPriority = "high" | "normal"

const SPOKEN_STATUSES = new Set(["moved", "new", "missing"])

/**
 * The sentences to read aloud for a diff: the server's hazards-first
 * `spoken` summary, or for older backends the first few change notes.
 * Objects that are only out of view are never included.
 */
export function spokenText(diff: DiffResponse, maxItems = 3): string {
  if (diff.spoken && diff.spoken.trim()) return diff.spoken.trim()
  const notes = diff.changes
    .filter((c) => SPOKEN_STATUSES.has(c.status))
    .slice(0, maxItems)
    .map((c) => c.note)
  return notes.length > 0 ? notes.join(" ") : "Nothing has changed since last time."
}

/** Read text aloud. High priority interrupts whatever is being said;
 *  normal priority waits its turn. Returns false if nothing was spoken. */
export function speakText(text: string, priority: SpeechPriority = "normal"): boolean {
  const line = text.trim()
  if (!line || !ttsAvailable()) return false
  if (priority === "high") {
    speak(line)
    return true
  }
  const utter = new SpeechSynthesisUtterance(line)
  utter.rate = 1
  window.speechSynthesis.speak(utter)
  return true
}

/** True while the browser is speaking or has speech queued. */
export function isSpeechBusy(): boolean {
  if (!ttsAvailable()) return false
  const synth = window.speechSynthesis
  return synth.speaking || synth.pending
}
