/**
 * Sonar: a tick that speeds up as the nearest obstacle gets closer, panned
 * to its side, so a person can feel the way without words. Pure and
 * scheduler-injected so the timing rules can be tested without a browser.
 */
import type { GuideEvent, NearbyItem } from "./types"

export interface SonarTarget {
  side: string
  band: string
  /** Exact stereo position, when known better than its side. */
  pan?: number
}

export interface SonarScheduler {
  set(fn: () => void, ms: number): unknown
  clear(handle: unknown): void
}

const INTERVALS: Record<string, number> = { within_reach: 250, close: 500, few_steps: 900 }
const BAND_ORDER = ["within_reach", "close", "few_steps", "far"]
const SIDE_BANDS = new Set(["within_reach", "close"])

export function sonarIntervalMs(band: string): number | null {
  return INTERVALS[band] ?? null
}

function rank(item: NearbyItem): number {
  const i = BAND_ORDER.indexOf(item.distance)
  return i < 0 ? BAND_ORDER.length : i
}

/** The obstacle to tick for: the nearest one ahead, else anything within reach or close. */
export function pickSonarTarget(items: NearbyItem[]): SonarTarget | null {
  const things = items.filter((i) => i.class !== "person").sort((a, b) => rank(a) - rank(b))
  const ahead = things.find((i) => i.side === "ahead" && sonarIntervalMs(i.distance) !== null)
  if (ahead) return { side: ahead.side, band: ahead.distance }
  const near = things.find((i) => SIDE_BANDS.has(i.distance))
  return near ? { side: near.side, band: near.distance } : null
}

/** The beacon that leads to what the person asked for; silent unless it is in view. */
export function beaconTarget(e: GuideEvent): SonarTarget | null {
  if (e.state !== "guiding") return null
  const side = e.pan < -0.24 ? "left" : e.pan > 0.24 ? "right" : "ahead"
  return { side, pan: e.pan, band: sonarIntervalMs(e.band) === null ? "few_steps" : e.band }
}

const browserScheduler: SonarScheduler = {
  set: (fn, ms) => setTimeout(fn, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
}

export class Sonar {
  private target: SonarTarget | null = null
  private running = false
  private timer: unknown = null
  private readonly onTick: (target: SonarTarget) => void
  private readonly scheduler: SonarScheduler

  constructor(onTick: (target: SonarTarget) => void, scheduler: SonarScheduler = browserScheduler) {
    this.onTick = onTick
    this.scheduler = scheduler
  }

  start(): void {
    if (this.running) return
    this.running = true
    this.arm(0)
  }

  stop(): void {
    this.running = false
    this.clear()
  }

  update(target: SonarTarget | null): void {
    const before = this.target
    this.target = target
    const ms = target ? sonarIntervalMs(target.band) : null
    if (ms === null) {
      this.clear()
    } else if (this.timer === null) {
      this.arm(0)
    } else if (before && before.band !== target!.band) {
      this.clear()
      this.arm(ms)
    }
  }

  private arm(ms: number): void {
    if (!this.running || this.timer !== null) return
    this.timer = this.scheduler.set(this.fire, ms)
  }

  private clear(): void {
    if (this.timer !== null) this.scheduler.clear(this.timer)
    this.timer = null
  }

  private readonly fire = (): void => {
    this.timer = null
    const target = this.target
    const ms = target ? sonarIntervalMs(target.band) : null
    if (!this.running || !target || ms === null) return
    this.onTick(target)
    this.arm(ms)
  }
}
