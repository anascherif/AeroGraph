"use client"

// Speaks live obstacle alerts ("Chair ahead, within reach") that the
// backend attaches to camera frames, and keeps the last few for display.

import { useEffect, useRef, useState } from "react"
import { isSpeechBusy, speakText } from "./spoken"
import { ttsAvailable } from "./tts"
import type { AnnounceEvent } from "./types"

export interface ReceivedAnnouncement extends AnnounceEvent {
  id: number
  receivedAt: number
  /** False when it was throttled, or speech was off or unavailable. */
  spoken: boolean
}

export interface UseAnnouncementsOptions {
  /** Read alerts aloud with the browser's voice. Default true. */
  speak?: boolean
  /** Minimum gap between two normal-priority alerts. Default 2500 ms. */
  minGapMs?: number
  /** How many recent alerts to keep. Default 5. */
  historySize?: number
}

function isAnnouncement(value: unknown): value is AnnounceEvent {
  if (!value || typeof value !== "object") return false
  const v = value as Record<string, unknown>
  return v.type === "announce" && typeof v.text === "string" && v.text.trim() !== ""
}

/**
 * Pull alerts out of a stream message: a frame's `events` list (or an
 * `announcements` list), a single alert, or a plain array of alerts.
 */
export function extractAnnouncements(message: unknown): AnnounceEvent[] {
  if (!message) return []
  if (Array.isArray(message)) return message.filter(isAnnouncement)
  if (isAnnouncement(message)) return [message]
  const { events, announcements } = message as { events?: unknown; announcements?: unknown }
  return [events, announcements].flatMap((list) =>
    Array.isArray(list) ? list.filter(isAnnouncement) : [],
  )
}

/**
 * Speak alerts from stream messages. Pass each new message (or the latest
 * frame) as `source`; every distinct alert is processed once.
 *
 * High-priority alerts interrupt current speech. Normal ones are dropped
 * when another alert was spoken less than `minGapMs` ago or speech is still
 * busy, so alerts never pile up behind each other. Returns the most recent
 * alerts, newest first.
 */
export function useAnnouncements(
  source: unknown,
  options: UseAnnouncementsOptions = {},
): ReceivedAnnouncement[] {
  const { speak = true, minGapMs = 2500, historySize = 5 } = options

  const [recent, setRecent] = useState<ReceivedAnnouncement[]>([])
  const lastSpokenAt = useRef(Number.NEGATIVE_INFINITY)
  const seenKeys = useRef<string[]>([])
  const nextId = useRef(1)
  // Read at processing time, so turning speech on or off never replays
  // alerts that were already handled.
  const speakRef = useRef(speak)
  useEffect(() => {
    speakRef.current = speak
  }, [speak])

  useEffect(() => {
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
      if (speakRef.current && ttsAvailable()) {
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
  }, [source, minGapMs, historySize])

  return recent
}
