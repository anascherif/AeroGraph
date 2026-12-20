"use client"

// Spoken output helpers shared by live alerts and the diff summary.

import type { DiffResponse } from "./types"
import { type SpeakResult, speak } from "./tts"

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

/**
 * Read an obstacle alert aloud through the shared speech queue. High
 * priority is a hazard: it interrupts answers and waits only for a safety
 * prompt. Normal priority is said only when nothing else is.
 */
export function speakText(text: string, priority: SpeechPriority = "normal"): SpeakResult {
  return speak(text, { level: priority === "high" ? "hazard" : "normal" })
}
