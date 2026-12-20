"use client"

// Spoken output helpers: fetch the backend's short "what changed" summary
// and read text aloud with the browser's speech synthesis.

import { diffLive, diffLocation } from "./client"
import type { DiffResponse } from "./types"
import { speak, ttsAvailable } from "./tts"

export type SpeechPriority = "high" | "normal"

/** Diff response including the fields added for spoken output. */
export type SpokenDiffResponse = DiffResponse & {
  /** Hazards-first summary written for text-to-speech. */
  spoken?: string
  /** Remembered objects that are simply outside the live camera view. */
  not_in_view?: string[]
}

const SPOKEN_STATUSES = new Set(["moved", "new", "missing"])

/**
 * The sentence(s) to read aloud for a diff. Uses the server's `spoken`
 * summary and, for older backends without it, joins the first few notes.
 */
export function spokenText(diff: SpokenDiffResponse, maxItems = 3): string {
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

/** Fetch the spoken summary of the live camera vs the last visit. */
export async function fetchSpokenLiveDiff(
  locationName: string,
  sessionId = "",
): Promise<string> {
  const diff = (await diffLive(locationName, sessionId)) as SpokenDiffResponse
  return spokenText(diff)
}

/** Fetch the spoken summary of a session vs the previous visit here. */
export async function fetchSpokenLocationDiff(
  locationName: string,
  currentSessionId: string,
): Promise<string> {
  const diff = (await diffLocation(locationName, currentSessionId)) as SpokenDiffResponse
  return spokenText(diff)
}

/** Fetch and read aloud "what changed" for the live view. Returns the text. */
export async function speakLiveDiff(
  locationName: string,
  sessionId = "",
): Promise<string> {
  const text = await fetchSpokenLiveDiff(locationName, sessionId)
  speakText(text, "high")
  return text
}
