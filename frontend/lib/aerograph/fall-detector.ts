/**
 * Fall detection from the phone's accelerometer.
 *
 * A fall is: the phone was being carried, then free fall, then an impact,
 * then lying still, turned over from how it was held. Every step is needed:
 * sitting down hard has no free fall, a jump keeps moving, and a phone
 * knocked off a table was not being carried, so none of those alarm.
 * Thresholds start from the fall-detection literature (free fall under
 * 0.4 g, impact over 2.5 g) and are tuned on recorded traces in fixtures/.
 */

export type MotionSample = { t: number; x: number; y: number; z: number }

export interface FallOptions {
  freeFallG: number
  freeFallMinMs: number
  impactG: number
  impactWithinMs: number
  stillMs: number
  stillToleranceG: number
  minTiltDeg: number
  carriedStdG: number
  carriedWindowMs: number
  /** After the impact the phone may roll for this long before it must lie still. */
  settleMs: number
}

export const DEFAULT_FALL_OPTIONS: FallOptions = {
  freeFallG: 0.4,
  freeFallMinMs: 80,
  impactG: 2.5,
  impactWithinMs: 1000,
  stillMs: 8000,
  stillToleranceG: 0.15,
  minTiltDeg: 45,
  carriedStdG: 0.05,
  carriedWindowMs: 5000,
  settleMs: 2000,
}

const G = 9.80665
const GRAVITY_WINDOW_MS = 1000
const MIN_CARRIED_HISTORY_MS = 1000

type Vec = [number, number, number]
type Phase = "idle" | "falling" | "landed"

function gOf(s: MotionSample): number {
  return Math.hypot(s.x, s.y, s.z) / G
}

function meanVec(samples: MotionSample[]): Vec | null {
  if (!samples.length) return null
  const sum: Vec = [0, 0, 0]
  for (const s of samples) {
    sum[0] += s.x
    sum[1] += s.y
    sum[2] += s.z
  }
  return [sum[0] / samples.length, sum[1] / samples.length, sum[2] / samples.length]
}

function angleDeg(a: Vec, b: Vec): number {
  const dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
  const n = Math.hypot(...a) * Math.hypot(...b)
  if (n === 0) return 0
  return (Math.acos(Math.max(-1, Math.min(1, dot / n))) * 180) / Math.PI
}

function stdG(samples: MotionSample[]): number {
  const gs = samples.map(gOf)
  const mean = gs.reduce((a, b) => a + b, 0) / gs.length
  return Math.sqrt(gs.reduce((a, g) => a + (g - mean) ** 2, 0) / gs.length)
}

export class FallDetector {
  private readonly o: FallOptions
  private phase: Phase = "idle"
  private history: MotionSample[] = []
  private lowStart: number | null = null
  private lowRejected = false
  private fallStart = 0
  private before: Vec | null = null
  private impactAt = 0
  private still: MotionSample[] = []

  constructor(opts: Partial<FallOptions> = {}) {
    this.o = { ...DEFAULT_FALL_OPTIONS, ...opts }
  }

  push(s: MotionSample): "fall" | null {
    const g = gOf(s)
    if (this.phase === "idle") {
      this.idle(s, g)
      return null
    }
    if (this.phase === "falling") {
      if (g >= this.o.impactG) {
        this.phase = "landed"
        this.impactAt = s.t
        this.still = []
      } else if (s.t - this.fallStart > this.o.impactWithinMs) {
        this.reset()
      }
      return null
    }
    return this.landed(s, g)
  }

  private idle(s: MotionSample, g: number): void {
    this.history.push(s)
    const keepFrom = s.t - this.o.carriedWindowMs - GRAVITY_WINDOW_MS
    while (this.history.length && this.history[0].t < keepFrom) this.history.shift()

    if (g >= this.o.freeFallG) {
      this.lowStart = null
      this.lowRejected = false
      return
    }
    if (this.lowStart === null) this.lowStart = s.t
    if (this.lowRejected || s.t - this.lowStart < this.o.freeFallMinMs) return

    const start = this.lowStart
    const window = this.history.filter((h) => h.t < start && h.t >= start - this.o.carriedWindowMs)
    const span = window.length ? window[window.length - 1].t - window[0].t : 0
    if (span < MIN_CARRIED_HISTORY_MS || stdG(window) < this.o.carriedStdG) {
      this.lowRejected = true
      return
    }
    this.phase = "falling"
    this.fallStart = start
    this.before = meanVec(window.filter((h) => h.t >= start - GRAVITY_WINDOW_MS))
  }

  private landed(s: MotionSample, g: number): "fall" | null {
    if (Math.abs(g - 1) > this.o.stillToleranceG) {
      this.still = []
      if (s.t - this.impactAt > this.o.settleMs) this.reset()
      return null
    }
    this.still.push(s)
    if (s.t - this.still[0].t < this.o.stillMs) return null
    const after = meanVec(this.still)
    const before = this.before
    this.reset()
    return before && after && angleDeg(before, after) >= this.o.minTiltDeg ? "fall" : null
  }

  private reset(): void {
    this.phase = "idle"
    this.history = []
    this.lowStart = null
    this.lowRejected = false
    this.before = null
    this.still = []
  }
}
