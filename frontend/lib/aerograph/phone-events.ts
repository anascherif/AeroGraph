/**
 * What the phone does with each event the server pushes on the camera
 * socket. Pure, so what gets said can be tested without a browser.
 */
import type { AnnounceEvent, GuideEvent, NearbyItem, PhoneEvent } from "./types"

export type SpokenPriority = "normal" | "answer" | "high"

export interface Spoken {
  text: string
  priority: SpokenPriority
  /** Stereo position of the earcon played before the words: -1 left .. 1 right. */
  pan: number
}

export interface PhoneEventHandlers {
  onWalk?: (e: { state: "started" | "ended"; session_id?: string }) => void
  onPlace?: (e: { name: string; how: "told" | "recognised" | "seen" }) => void
  onNearby?: (e: { items: NearbyItem[] }) => void
  onGuide?: (e: GuideEvent) => void
  onAnnounce?: (e: AnnounceEvent) => void
  onSpoken?: (s: Spoken, e: PhoneEvent) => void
}

const PANS: Record<string, number> = { left: -0.8, ahead: 0, right: 0.8 }

export function panFor(side: string | undefined): number {
  return (side && PANS[side]) || 0
}

export const PLACE_UNKNOWN_SPEECH = "Where are you? Tap Ask and say, for example, I'm in the kitchen."

export function spokenFor(e: PhoneEvent): Spoken | null {
  switch (e.type) {
    case "place":
      // A place the person said is already confirmed by the command's answer.
      if (e.how === "seen") return { text: e.text ?? `This looks like the ${e.name}.`, priority: "answer", pan: 0 }
      return e.how === "recognised" ? { text: `You're in the ${e.name}.`, priority: "normal", pan: 0 } : null
    case "place_unknown":
      return { text: PLACE_UNKNOWN_SPEECH, priority: "answer", pan: 0 }
    case "changes":
    case "reminder":
      return e.text ? { text: e.text, priority: "answer", pan: 0 } : null
    case "announce":
      return e.text ? { text: e.text, priority: e.priority === "high" ? "high" : "normal", pan: panFor(e.side) } : null
    case "guide":
      return e.text ? { text: e.text, priority: e.priority === "high" ? "high" : "answer", pan: 0 } : null
    default:
      return null
  }
}

export function routePhoneEvent(e: PhoneEvent, handlers: PhoneEventHandlers): void {
  switch (e.type) {
    case "walk":
      handlers.onWalk?.(e)
      break
    case "place":
      handlers.onPlace?.(e)
      break
    case "nearby":
      handlers.onNearby?.(e)
      break
    case "announce":
      handlers.onAnnounce?.(e)
      break
    case "guide":
      handlers.onGuide?.(e)
      break
    case "place_unknown":
    case "changes":
    case "reminder":
      break
    default:
      return
  }
  const spoken = spokenFor(e)
  if (spoken) handlers.onSpoken?.(spoken, e)
}

const VIBRATIONS = {
  normal: [60],
  high: [80, 60, 80],
  confirming: [400, 200, 400, 200, 400],
  tick: [100],
  arrived: [60, 60, 60, 60, 300],
}

/** How the phone buzzes: a short pulse for a warning, a long pattern for a safety check. */
export function vibrationFor(e: PhoneEvent | "confirming" | "tick"): number[] | null {
  if (e === "confirming" || e === "tick") return VIBRATIONS[e]
  if (e.type === "announce") return e.priority === "high" ? VIBRATIONS.high : VIBRATIONS.normal
  if (e.type === "reminder") return VIBRATIONS.normal
  if (e.type === "guide") {
    if (e.state === "arrived") return VIBRATIONS.arrived
    return e.text && e.priority === "high" ? VIBRATIONS.high : null
  }
  return null
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v)
}

/** A text message from the camera push socket: an ack, a known event, or null. */
export function parsePushMessage(raw: string): PhoneEvent | { type: "ack"; ok: boolean } | null {
  let msg: unknown
  try {
    msg = JSON.parse(raw)
  } catch {
    return null
  }
  if (!isRecord(msg) || typeof msg.type !== "string") return null
  const str = (k: string) => typeof msg[k] === "string"
  switch (msg.type) {
    case "ack":
      return { type: "ack", ok: msg.ok === true }
    case "walk":
      return msg.state === "started" || msg.state === "ended" ? (msg as PhoneEvent) : null
    case "place":
      return str("name") && (msg.how === "told" || msg.how === "recognised" || msg.how === "seen") ? (msg as PhoneEvent) : null
    case "place_unknown":
      return { type: "place_unknown" }
    case "changes":
    case "reminder":
      return str("text") ? (msg as PhoneEvent) : null
    case "nearby":
      return Array.isArray(msg.items) ? (msg as PhoneEvent) : null
    case "guide":
      return str("text") && str("state") && str("band") && typeof msg.pan === "number" ? (msg as PhoneEvent) : null
    case "announce":
      return str("text") ? (msg as PhoneEvent) : null
    default:
      return null
  }
}
