"use client"

// Speaks live obstacle alerts ("Chair ahead, within reach") that the
// backend sends on the camera stream, and keeps the last few for display.

import { useCallback, useEffect, useRef, useState } from "react"
import { isSpeechBusy, speakText, type SpeechPriority } from "./spoken"
import { stopSpeaking, ttsAvailable } from "./tts"

/** One alert as sent by the backend's hazard announcer. */
export interface Announcement {
  type: "announce"
  priority: SpeechPriority
  text: string
  class: string
  distance?: string
  side?: string
  clock?: number
  timestamp?: number
}

export interface ReceivedAnnouncement extends Announcement {
  id: number
  receivedAt: number
  /** False when it was throttled, muted or speech is unavailable. */
  spoken: boolean
}

export interface UseAnnouncementsOptions {
  /** Stop processing new alerts entirely. Default true. */
  enabled?: boolean
  /** Minimum gap between two normal-priority alerts. Default 2500 ms. */
  minGapMs?: number
  /** How many recent alerts to keep. Default 5. */
  historySize?: number
}

export interface UseAnnouncementsResult {
  /** Newest first. */
  recent: ReceivedAnnouncement[]
  latest: ReceivedAnnouncement | null
  /**
   * Text for an aria-live region. It is empty while alerts are being read
   * aloud, so screen-reader users do not hear every alert twice.
   */
  liveText: string
  /** "assertive" for high-priority alerts, otherwise "polite". */
  livePoliteness: "assertive" | "polite"
  muted: boolean
  setMuted: (muted: boolean) => void
  clear: () => void
}

function isAnnouncement(value: unknown): value is Announcement {
  if (!value || typeof value !== "object") return false
  const v = value as Record<string, unknown>
  return v.type === "announce" && typeof v.text === "string" && v.text.trim() !== ""
}

/**
 * Pull alerts out of a stream message. Accepts a single alert
 * (`{type: "announce", ...}`), a message carrying an `announcements`
 * array (e.g. a frame message), or a plain array of alerts.
 */
export function extractAnnouncements(message: unknown): Announcement[] {
  if (!message) return []
  if (Array.isArray(message)) return message.filter(isAnnouncement)
  if (isAnnouncement(message)) return [message]
  const list = (message as { announcements?: unknown }).announcements
  return Array.isArray(list) ? list.filter(isAnnouncement) : []
}

/**
 * Speak alerts from stream messages. Pass each new message (or the latest
 * frame) as `source`; every distinct object is processed once.
 *
 * High-priority alerts interrupt current speech. Normal ones are dropped
 * when another alert was spoken less than `minGapMs` ago or speech is still
 * busy, so alerts never pile up behind each other.
 */
export function useAnnouncements(
  source: unknown,
  options: UseAnnouncementsOptions = {},
): UseAnnouncementsResult {
  const { enabled = true, minGapMs = 2500, historySize = 5 } = options

  const [recent, setRecent] = useState<ReceivedAnnouncement[]>([])
  const [muted, setMutedState] = useState(false)
  const mutedRef = useRef(false)
  const lastSpokenAt = useRef(Number.NEGATIVE_INFINITY)
  const seenKeys = useRef<string[]>([])
  const nextId = useRef(1)

  const setMuted = useCallback((value: boolean) => {
    mutedRef.current = value
    setMutedState(value)
    if (value) stopSpeaking()
  }, [])

  const clear = useCallback(() => setRecent([]), [])

  useEffect(() => {
    if (!enabled) return
    const incoming = extractAnnouncements(source)
    if (incoming.length === 0) return

    const now = Date.now()
    const received: ReceivedAnnouncement[] = []
    for (const a of incoming) {
      // The same alert can arrive on more than one message; say it once.
      const key = `${a.timestamp ?? ""}|${a.text}`
      if (seenKeys.current.includes(key)) continue
      seenKeys.current = [key, ...seenKeys.current].slice(0, 50)

      let spoken = false
      if (!mutedRef.current && ttsAvailable()) {
        if (a.priority === "high") {
          spoken = speakText(a.text, "high")
        } else if (now - lastSpokenAt.current >= minGapMs && !isSpeechBusy()) {
          spoken = speakText(a.text, "normal")
        }
      }
      if (spoken) lastSpokenAt.current = now
      received.push({ ...a, id: nextId.current++, receivedAt: now, spoken })
    }
    if (received.length === 0) return
    setRecent((prev) => [...received.reverse(), ...prev].slice(0, historySize))
  }, [source, enabled, minGapMs, historySize])

  const latest = recent[0] ?? null
  const speaking = !muted && ttsAvailable()
  return {
    recent,
    latest,
    liveText: latest && !speaking ? latest.text : "",
    livePoliteness: latest?.priority === "high" ? "assertive" : "polite",
    muted,
    setMuted,
    clear,
  }
}
