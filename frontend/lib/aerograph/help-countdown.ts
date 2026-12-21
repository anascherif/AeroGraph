/**
 * "Help" on the phone: five seconds to cancel, then the alert goes. A tap
 * or "stop" in those seconds cancels it, so a misheard word never alerts
 * anyone, and a real call for help needs nothing more.
 */

export interface CountdownTimers {
  set(fn: () => void, ms: number): unknown
  clear(handle: unknown): void
}

const browserTimers: CountdownTimers = {
  set: (fn, ms) => setTimeout(fn, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
}

export const HELP_COUNTDOWN_FROM = 5

export class HelpCountdown {
  private timer: unknown = null
  private readonly timers: CountdownTimers

  constructor(timers: CountdownTimers = browserTimers) {
    this.timers = timers
  }

  get running(): boolean {
    return this.timer !== null
  }

  start(onTick: (n: number) => void, onSend: () => void): void {
    if (this.running) return
    let n = HELP_COUNTDOWN_FROM
    const step = () => {
      n -= 1
      if (n > 0) {
        onTick(n)
        this.timer = this.timers.set(step, 1000)
      } else {
        this.timer = null
        onSend()
      }
    }
    onTick(n)
    this.timer = this.timers.set(step, 1000)
  }

  /** True if a countdown was stopped. */
  cancel(): boolean {
    if (this.timer === null) return false
    this.timers.clear(this.timer)
    this.timer = null
    return true
  }
}
