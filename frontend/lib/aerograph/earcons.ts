/**
 * Short sounds that say what happened faster than words: ready, listening,
 * done, lost, back, alert, and the sonar tick. Each is under 300 ms and can
 * be panned left or right. Speech can't be panned in the browser, so an
 * obstacle warning is preceded by the alert earcon on the obstacle's side.
 */
export { panFor } from "./phone-events"

export type EarconName = "ready" | "listening" | "done" | "lost" | "back" | "alert" | "arrived"

type Note = { freq: number; ms: number; type?: OscillatorType }

const EARCONS: Record<EarconName, Note[]> = {
  ready: [{ freq: 523, ms: 110 }, { freq: 784, ms: 140 }],
  listening: [{ freq: 880, ms: 90 }],
  done: [{ freq: 784, ms: 110 }, { freq: 523, ms: 140 }],
  lost: [{ freq: 392, ms: 120 }, { freq: 294, ms: 160 }],
  back: [{ freq: 440, ms: 100 }, { freq: 660, ms: 120 }],
  arrived: [{ freq: 523, ms: 90 }, { freq: 659, ms: 90 }, { freq: 784, ms: 110 }],
  alert: [{ freq: 1047, ms: 120, type: "square" }, { freq: 1047, ms: 120, type: "square" }],
}

let context: AudioContext | null = null
let unlockInstalled = false

function audio(): AudioContext | null {
  if (typeof window === "undefined") return null
  if (!context) {
    const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!Ctor) return null
    context = new Ctor()
  }
  return context
}

/** Browsers start audio suspended until the first tap or key press. */
export function installAudioUnlock(): void {
  if (unlockInstalled || typeof window === "undefined") return
  unlockInstalled = true
  const resume = () => {
    void audio()?.resume()
  }
  for (const type of ["pointerdown", "keydown", "touchstart"]) {
    window.addEventListener(type, resume, { passive: true })
  }
}

function playNotes(notes: Note[], pan: number, volume: number): void {
  const ctx = audio()
  if (!ctx) return
  if (ctx.state === "suspended") void ctx.resume()
  const panner = ctx.createStereoPanner ? ctx.createStereoPanner() : null
  if (panner) {
    panner.pan.value = Math.max(-1, Math.min(1, pan))
    panner.connect(ctx.destination)
  }
  let at = ctx.currentTime
  for (const note of notes) {
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = note.type ?? "sine"
    osc.frequency.value = note.freq
    const end = at + note.ms / 1000
    gain.gain.setValueAtTime(0.0001, at)
    gain.gain.exponentialRampToValueAtTime(volume, at + 0.01)
    gain.gain.exponentialRampToValueAtTime(0.0001, end)
    osc.connect(gain)
    gain.connect(panner ?? ctx.destination)
    osc.start(at)
    osc.stop(end + 0.02)
    at = end
  }
}

export function playEarcon(name: EarconName, opts: { pan?: number } = {}): void {
  try {
    playNotes(EARCONS[name], opts.pan ?? 0, name === "alert" ? 0.35 : 0.25)
  } catch {
    // Sound is a help, never a requirement: speech still carries the message.
  }
}

export function playSonarTick(pan: number): void {
  try {
    playNotes([{ freq: 1568, ms: 30, type: "triangle" }], pan, 0.3)
  } catch {
    // As above.
  }
}

/** Softer and lower than the obstacle tick: this one means "come here". */
export function playBeacon(pan: number): void {
  try {
    playNotes([{ freq: 660, ms: 70 }], pan, 0.25)
  } catch {
    // As above.
  }
}
