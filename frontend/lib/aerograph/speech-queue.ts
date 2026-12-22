// One queue for everything the dashboard says aloud. Kept free of browser
// APIs (the engine and timers are injected) so the rules can be tested.
//
// Levels, highest first: safety > hazard > answer > normal.
// - A new utterance interrupts only speech of a strictly lower level.
//   Equal or higher speech in progress is never cut; the new one waits.
// - The queue plays the highest level first. Queued normal-priority items
//   are dropped as soon as anything more important arrives (they would be
//   stale by the time it ends); queued answers and hazard alerts wait.
// - While held (the microphone is recording), nothing is spoken. Safety
//   prompts, hazard alerts and answers wait and play after the release;
//   normal-priority chatter is dropped because it would be stale. A safety
//   prompt or hazard alert cut short by the hold is said again afterwards.

export type SpeechLevel = "safety" | "hazard" | "answer" | "normal"

export const SPEECH_LEVELS: readonly SpeechLevel[] = ["normal", "answer", "hazard", "safety"]

export function levelRank(level: SpeechLevel): number {
  return SPEECH_LEVELS.indexOf(level)
}

/**
 * How callers say how important an utterance is. The level names are
 * preferred; older forms still work: `true` or "high" mean a hazard alert,
 * `false` means normal priority, and nothing means an answer.
 */
export type SpeakPriority = SpeechLevel | "high" | boolean
export type SpeakOptions = { level?: SpeakPriority } | SpeakPriority

export function toSpeechLevel(options?: SpeakOptions | null): SpeechLevel {
  const value = typeof options === "object" && options !== null ? options.level : options
  if (value === true || value === "high") return "hazard"
  if (value === false) return "normal"
  return value ?? "answer"
}

export interface SpeechEngine {
  /** Start speaking; call `done` once when the utterance ends or fails. */
  speak(text: string, done: () => void, level: SpeechLevel): void
  /** Stop whatever the engine is saying, without calling `done`. */
  cancel(): void
}

export interface SpeechTimers {
  set(fn: () => void, ms: number): unknown
  clear(handle: unknown): void
}

export interface SpeechState {
  speaking: boolean
  /** Level of the utterance being spoken, or null when silent. */
  level: SpeechLevel | null
  held: boolean
}

export type SpeakResult = "spoken" | "queued" | "dropped"

interface Item {
  id: number
  text: string
  level: SpeechLevel
}

/** Queued hazard alerts kept at most; older ones are dropped first. */
const MAX_QUEUED_HAZARDS = 3
/** A queued normal item is replaced by a newer one instead of piling up. */
const MAX_QUEUED_NORMAL = 1

export class SpeechQueue {
  private current: Item | null = null
  private queue: Item[] = []
  private holds = 0
  private nextId = 1
  private watchdog: unknown = null
  private listeners = new Set<(state: SpeechState) => void>()
  private readonly engine: SpeechEngine
  private readonly timers: SpeechTimers

  constructor(engine: SpeechEngine, timers: SpeechTimers) {
    this.engine = engine
    this.timers = timers
  }

  speak(text: string, level: SpeechLevel): SpeakResult {
    const line = text.trim()
    if (!line) return "dropped"
    const rank = levelRank(level)

    // Saying the same thing twice in a row helps nobody.
    if (this.current?.text === line && this.current.level === level) return "spoken"
    if (this.queue.some((q) => q.text === line && q.level === level)) return "queued"

    if (level !== "normal") this.queue = this.queue.filter((q) => q.level !== "normal")
    const item: Item = { id: this.nextId++, text: line, level }

    if (this.holds > 0) {
      if (level === "normal") return "dropped"
      this.enqueue(item)
      this.emit()
      return "queued"
    }

    if (this.current && levelRank(this.current.level) >= rank) {
      this.enqueue(item)
      this.emit()
      return "queued"
    }

    if (this.current) this.interrupt()
    this.start(item)
    return "spoken"
  }

  /**
   * Stop speech at or below `upTo` (default "answer"): the current
   * utterance if it qualifies, and every queued item that does. Higher
   * levels keep playing, so Esc never silences a safety prompt.
   */
  stop(upTo: SpeechLevel = "answer"): void {
    const max = levelRank(upTo)
    this.queue = this.queue.filter((q) => levelRank(q.level) > max)
    if (this.current && levelRank(this.current.level) <= max) {
      this.interrupt()
      this.next()
    } else {
      this.emit()
    }
  }

  /**
   * Remove speech of exactly `level`, queued or in progress, and leave
   * every other level alone. Used when a safety check ends: its prompt is
   * no longer true, but obstacle alerts waiting behind it still are.
   */
  drop(level: SpeechLevel): void {
    this.queue = this.queue.filter((q) => q.level !== level)
    if (this.current?.level === level) {
      this.interrupt()
      this.next()
    } else {
      this.emit()
    }
  }

  /**
   * Keep quiet until the returned release function is called (it is safe
   * to call more than once). Speech in progress is cut so the microphone
   * does not record it; a safety prompt or hazard alert that was cut is
   * said again after the release, anything else is dropped.
   */
  hold(): () => void {
    this.holds++
    if (this.current) {
      const cut = this.current
      this.interrupt()
      if (cut.level === "safety" || cut.level === "hazard") this.requeueFirst(cut)
    }
    this.queue = this.queue.filter((q) => q.level !== "normal")
    this.emit()
    let released = false
    return () => {
      if (released) return
      released = true
      this.holds--
      if (this.holds === 0 && !this.current) this.next()
      else this.emit()
    }
  }

  isBusy(): boolean {
    return this.current !== null || this.queue.length > 0
  }

  isHeld(): boolean {
    return this.holds > 0
  }

  state(): SpeechState {
    return {
      speaking: this.current !== null,
      level: this.current?.level ?? null,
      held: this.holds > 0,
    }
  }

  /** Texts waiting to be spoken, in the order they will play. */
  pending(): { text: string; level: SpeechLevel }[] {
    return this.queue.map(({ text, level }) => ({ text, level }))
  }

  subscribe(listener: (state: SpeechState) => void): () => void {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  /** Put `item` back at the head of its level, ahead of newer items. */
  private requeueFirst(item: Item) {
    if (this.queue.some((q) => q.text === item.text && q.level === item.level)) return
    const rank = levelRank(item.level)
    const at = this.queue.findIndex((q) => levelRank(q.level) <= rank)
    if (at === -1) this.queue.push(item)
    else this.queue.splice(at, 0, item)
  }

  private enqueue(item: Item) {
    // Highest level first; first in, first out within a level.
    const rank = levelRank(item.level)
    const at = this.queue.findIndex((q) => levelRank(q.level) < rank)
    if (at === -1) this.queue.push(item)
    else this.queue.splice(at, 0, item)
    this.trim("hazard", MAX_QUEUED_HAZARDS)
    this.trim("normal", MAX_QUEUED_NORMAL)
  }

  private trim(level: SpeechLevel, max: number) {
    const same = this.queue.filter((q) => q.level === level)
    if (same.length <= max) return
    const drop = new Set(same.slice(0, same.length - max).map((q) => q.id))
    this.queue = this.queue.filter((q) => !drop.has(q.id))
  }

  private start(item: Item) {
    this.current = item
    const id = item.id
    const finish = () => {
      // Engines report the end of a cancelled utterance late; ignore it.
      if (this.current?.id !== id) return
      this.clearWatchdog()
      this.current = null
      this.next()
    }
    // Some engines never report the end of an utterance. Without this the
    // queue would stay busy forever and every later alert would wait.
    this.watchdog = this.timers.set(finish, 4000 + item.text.length * 120)
    this.emit()
    this.engine.speak(item.text, finish, item.level)
  }

  private interrupt() {
    this.clearWatchdog()
    this.current = null
    this.engine.cancel()
  }

  private next() {
    if (this.holds > 0 || this.current) {
      this.emit()
      return
    }
    const item = this.queue.shift()
    if (item) this.start(item)
    else this.emit()
  }

  private clearWatchdog() {
    if (this.watchdog !== null) this.timers.clear(this.watchdog)
    this.watchdog = null
  }

  private emit() {
    const state = this.state()
    this.listeners.forEach((l) => l(state))
  }
}
