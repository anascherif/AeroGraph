// How the live safety snapshot and the polled one combine. Run with:
//   node --experimental-strip-types --test lib/aerograph/safety-status.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import type { SafetyStatusSnapshot } from "./safety-events.ts"
import { mergeSafetyStatus } from "./safety-status.ts"

function snapshot(over: Partial<SafetyStatusSnapshot>): SafetyStatusSnapshot {
  return {
    state: "monitoring",
    state_since: 100,
    session_id: "",
    location_name: "",
    candidate_active: false,
    candidate_seconds: 0,
    confirmation_s: 30,
    confirmation_deadline: null,
    confirmation_remaining_s: 0,
    cooldown_remaining_s: 0,
    was_moving_recently: false,
    recent_motion_magnitude: 0,
    brightness_ema: 0,
    brightness_baseline: 0,
    current_incident_id: null,
    is_test: false,
    ...over,
  }
}

test("a session started after the socket connected shows its place", () => {
  const live = snapshot({ state: "monitoring" })
  const polled = snapshot({ session_id: "s1", location_name: "living room", was_moving_recently: true })
  const merged = mergeSafetyStatus(live, polled)
  assert.equal(merged?.location_name, "living room")
  assert.equal(merged?.session_id, "s1")
  assert.equal(merged?.was_moving_recently, true)
})

test("the alert state comes from the socket, which is never behind", () => {
  const live = snapshot({ state: "confirming", confirmation_remaining_s: 25, current_incident_id: "i1" })
  const polled = snapshot({ state: "monitoring" })
  const merged = mergeSafetyStatus(live, polled)
  assert.equal(merged?.state, "confirming")
  assert.equal(merged?.confirmation_remaining_s, 25)
  assert.equal(merged?.current_incident_id, "i1")
})

test("the follow-up offer comes from polling, falling back to the socket", () => {
  const offer = { pending: false, available: true, sent: false }
  assert.deepEqual(mergeSafetyStatus(snapshot({}), snapshot({ follow_up: offer }))?.follow_up, offer)
  assert.deepEqual(mergeSafetyStatus(snapshot({ follow_up: offer }), null)?.follow_up, offer)
})

test("without a socket snapshot the polled one is used as is", () => {
  const polled = snapshot({ location_name: "kitchen" })
  assert.equal(mergeSafetyStatus(null, polled), polled)
  assert.equal(mergeSafetyStatus(null, null), null)
})
