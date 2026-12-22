import type { SpeechLevel } from "./speech-queue"

export const RATES = [0.8, 1, 1.25, 1.5, 1.75, 2] as const
/** A warning has to be understood the first time. */
const MAX_WARNING_RATE = 1.25

const valid = (rate: number) => ((RATES as readonly number[]).includes(rate) ? rate : 1)

export function changeRate(rate: number, by: 1 | -1): { rate: number; speech: string } {
  const at = (RATES as readonly number[]).indexOf(valid(rate))
  const next = RATES[at + by]
  if (next === undefined) return { rate: RATES[at], speech: `This is as ${by > 0 ? "fast" : "slow"} as I speak.` }
  return { rate: next, speech: by > 0 ? "Faster." : "Slower." }
}

export function rateFor(level: SpeechLevel, rate: number): number {
  const r = valid(rate)
  return level === "safety" || level === "hazard" ? Math.min(r, MAX_WARNING_RATE) : r
}
