import type { Bbox } from "./types"

// Backend timestamps are Unix epoch, usually float seconds; accept ms too.
export function toMs(ts: number): number {
  return ts < 1e12 ? ts * 1000 : ts
}

export function formatTime(ts: number | null | undefined): string {
  if (ts == null) return "—"
  return new Date(toMs(ts)).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  })
}

export function formatDateTime(ts: number | null | undefined): string {
  if (ts == null) return "—"
  return new Date(toMs(ts)).toLocaleString([], {
    weekday: "short",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  })
}

/** "2 min 5 s" style, for durations people read or hear. */
export function formatSeconds(totalSeconds: number): string {
  const seconds = Math.max(0, Math.round(totalSeconds))
  if (seconds < 60) return `${seconds} s`
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = seconds % 60
  if (h > 0) return `${h} h ${m} min`
  return s ? `${m} min ${s} s` : `${m} min`
}

export function formatDuration(
  start: number | null | undefined,
  end: number | null | undefined,
): string {
  if (start == null || end == null) return "—"
  return formatSeconds((toMs(end) - toMs(start)) / 1000)
}

/** Stopwatch style "04:07" (or "1:04:07"), for a running timer. */
export function formatClock(totalSeconds: number): string {
  const seconds = Math.max(0, Math.floor(totalSeconds))
  const h = Math.floor(seconds / 3600)
  const mm = String(Math.floor((seconds % 3600) / 60)).padStart(2, "0")
  const ss = String(seconds % 60).padStart(2, "0")
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}

export function relativeTime(ts: number | null | undefined): string {
  if (ts == null) return "—"
  const sec = Math.round((Date.now() - toMs(ts)) / 1000)
  if (sec < 45) return "just now"
  const min = Math.round(sec / 60)
  if (min < 60) return `${min} min ago`
  const hr = Math.round(min / 60)
  if (hr < 24) return `${hr} h ago`
  const d = Math.round(hr / 24)
  if (d === 1) return "yesterday"
  return `${d} days ago`
}

export function formatConfidence(c: number): string {
  return `${Math.round(c * 100)}%`
}

export type Side = "left" | "ahead" | "right"
export type Distance = "near" | "mid" | "far"

/**
 * Coarse direction of a box in a body-worn camera frame: the left third of
 * the image is to the wearer's left.
 */
export function sideOf(bbox: Bbox, frameW: number): Side {
  if (!frameW) return "ahead"
  const cx = (bbox[0] + bbox[2]) / 2 / frameW
  if (cx < 0.36) return "left"
  if (cx > 0.64) return "right"
  return "ahead"
}

/**
 * Rough distance from how much of the frame a box fills. Only a hint: a
 * large far object and a small near one look the same.
 */
export function distanceOf(bbox: Bbox, frameW: number, frameH: number): Distance {
  if (!frameW || !frameH) return "mid"
  const area = ((bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) / (frameW * frameH)
  if (area >= 0.12) return "near"
  if (area <= 0.02) return "far"
  return "mid"
}

const SIDE_TEXT: Record<Side, string> = {
  left: "to your left",
  ahead: "ahead",
  right: "to your right",
}

const DISTANCE_TEXT: Record<Distance, string> = {
  near: "close",
  mid: "",
  far: "further away",
}

/** "to your left, close" / "ahead" / "to your right, further away". */
export function describePosition(bbox: Bbox, frameW: number, frameH: number): string {
  const side = SIDE_TEXT[sideOf(bbox, frameW)]
  const dist = DISTANCE_TEXT[distanceOf(bbox, frameW, frameH)]
  return dist ? `${side}, ${dist}` : side
}

// Detector (COCO) class names whose plural the simple rules get wrong.
const IRREGULAR_PLURALS: Record<string, string> = {
  person: "people",
  mouse: "mice",
  knife: "knives",
  sheep: "sheep",
  skis: "skis",
  scissors: "scissors",
}

/** "a chair" / "2 chairs" — English count phrase for a detector class name. */
export function countNoun(name: string, n: number): string {
  if (n === 1) {
    // "skis" and "scissors" read naturally without an article.
    if (name.endsWith("s") && IRREGULAR_PLURALS[name] === name) return name
    return `${/^[aeiou]/i.test(name) ? "an" : "a"} ${name}`
  }
  const plural = IRREGULAR_PLURALS[name] ?? (/(s|x|ch|sh)$/i.test(name)
    ? `${name}es`
    : /[^aeiou]y$/i.test(name)
      ? `${name.slice(0, -1)}ies`
      : `${name}s`)
  return `${n} ${plural}`
}

/** "a, b and c" */
export function joinList(items: string[]): string {
  if (items.length <= 1) return items.join("")
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`
}
