// What the phone says for each pushed event. Run with:
//   node --experimental-strip-types --test lib/aerograph/phone-events.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { panFor, routePhoneEvent, spokenFor } from "./phone-events.ts"
import type { PhoneEvent } from "./types.ts"

test("sides pan left, centre and right", () => {
  assert.equal(panFor("left"), -0.8)
  assert.equal(panFor("ahead"), 0)
  assert.equal(panFor("right"), 0.8)
  assert.equal(panFor("somewhere"), 0)
})

test("spoken text and priority for each event", () => {
  assert.deepEqual(spokenFor({ type: "place", name: "kitchen", how: "recognised" }), {
    text: "You're in the kitchen.",
    priority: "normal",
    pan: 0,
  })
  assert.equal(spokenFor({ type: "place", name: "kitchen", how: "told" }), null)
  assert.deepEqual(spokenFor({ type: "place_unknown" }), {
    text: "Where are you? Tap Ask and say, for example, I'm in the kitchen.",
    priority: "answer",
    pan: 0,
  })
  assert.deepEqual(spokenFor({ type: "changes", text: "Since yesterday: Your cup moved." }), {
    text: "Since yesterday: Your cup moved.",
    priority: "answer",
    pan: 0,
  })
  assert.deepEqual(
    spokenFor({ type: "announce", priority: "high", text: "Chair ahead, within reach.", class: "chair", side: "left" }),
    { text: "Chair ahead, within reach.", priority: "high", pan: -0.8 },
  )
  assert.deepEqual(
    spokenFor({ type: "announce", priority: "normal", text: "Table on your right.", class: "dining table", side: "right" }),
    { text: "Table on your right.", priority: "normal", pan: 0.8 },
  )
  assert.equal(spokenFor({ type: "walk", state: "started", session_id: "s1" }), null)
  assert.equal(spokenFor({ type: "nearby", items: [] }), null)
  assert.equal(spokenFor({ type: "changes", text: "" }), null)
})

test("events reach their handlers; unknown ones are ignored", () => {
  const seen: string[] = []
  const handlers = {
    onWalk: (e: { state: string }) => seen.push(`walk:${e.state}`),
    onNearby: (e: { items: unknown[] }) => seen.push(`nearby:${e.items.length}`),
    onSpoken: (s: { text: string }) => seen.push(`say:${s.text}`),
  }
  const events: PhoneEvent[] = [
    { type: "walk", state: "started", session_id: "s1" },
    { type: "nearby", items: [{ class: "chair", side: "ahead", distance: "close" }] },
    { type: "changes", text: "Your cup moved." },
  ]
  for (const e of events) routePhoneEvent(e, handlers)
  routePhoneEvent({ type: "mystery" } as unknown as PhoneEvent, handlers)
  assert.deepEqual(seen, ["walk:started", "nearby:1", "say:Your cup moved."])
})
