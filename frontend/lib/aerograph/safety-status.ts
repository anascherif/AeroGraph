import type { SafetyStatusSnapshot } from "./safety-events"

// The socket sends a full snapshot only when it connects, then just state
// changes. Where the wearer is and whether they moved change without an
// event, so those come from polling.
const CONTEXT_FIELDS = [
  "session_id",
  "location_name",
  "candidate_active",
  "candidate_seconds",
  "was_moving_recently",
  "recent_motion_magnitude",
  "brightness_ema",
  "brightness_baseline",
] as const

export function mergeSafetyStatus(
  live: SafetyStatusSnapshot | null,
  polled: SafetyStatusSnapshot | null,
): SafetyStatusSnapshot | null {
  if (!live) return polled
  const merged: SafetyStatusSnapshot = { ...live, follow_up: polled?.follow_up ?? live.follow_up ?? null }
  if (polled) {
    for (const key of CONTEXT_FIELDS) (merged as unknown as Record<string, unknown>)[key] = polled[key]
  }
  return merged
}
