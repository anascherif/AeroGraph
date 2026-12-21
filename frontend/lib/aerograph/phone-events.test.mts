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

import { parsePushMessage, vibrationFor } from "./phone-events.ts"

test("vibration patterns", () => {
  assert.deepEqual(vibrationFor({ type: "announce", priority: "normal", text: "t", class: "chair" }), [60])
  assert.deepEqual(vibrationFor({ type: "announce", priority: "high", text: "t", class: "chair" }), [80, 60, 80])
  assert.deepEqual(vibrationFor("confirming"), [400, 200, 400, 200, 400])
  assert.deepEqual(vibrationFor("tick"), [100])
  assert.equal(vibrationFor({ type: "changes", text: "x" }), null)
  assert.equal(vibrationFor({ type: "nearby", items: [] }), null)
})

test("push socket messages: acks, events, and junk", () => {
  assert.deepEqual(parsePushMessage('{"type":"ack","ok":true}'), { type: "ack", ok: true })
  assert.deepEqual(parsePushMessage('{"type":"ack","ok":false}'), { type: "ack", ok: false })
  assert.deepEqual(parsePushMessage('{"type":"place","name":"kitchen","how":"recognised"}'), {
    type: "place",
    name: "kitchen",
    how: "recognised",
  })
  assert.deepEqual(parsePushMessage('{"type":"walk","state":"started","session_id":"s1"}'), {
    type: "walk",
    state: "started",
    session_id: "s1",
  })
  assert.deepEqual(parsePushMessage('{"type":"place_unknown"}'), { type: "place_unknown" })
  const nearby = parsePushMessage('{"type":"nearby","items":[{"class":"chair","side":"ahead","distance":"close"}],"ts":1}')
  assert.equal(nearby && nearby.type, "nearby")
  assert.equal(parsePushMessage("not json"), null)
  assert.equal(parsePushMessage('{"type":"mystery"}'), null)
  assert.equal(parsePushMessage('{"type":"place"}'), null, "a place needs a name")
  assert.equal(parsePushMessage('{"type":"changes","text":5}'), null)
  assert.equal(parsePushMessage('{"type":"nearby","items":"no"}'), null)
  assert.equal(parsePushMessage("[1,2]"), null)
})
