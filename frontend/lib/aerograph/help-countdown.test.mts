// "Help": five seconds to cancel, then the alert goes. Run with:
//   node --experimental-strip-types --test lib/aerograph/help-countdown.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { HelpCountdown, type CountdownTimers } from "./help-countdown.ts"

function fakeTimers() {
  let now = 0
  let next = 1
  const timers = new Map<number, { at: number; fn: () => void }>()
  const api: CountdownTimers = {
    set(fn, ms) {
      const id = next++
      timers.set(id, { at: now + ms, fn })
      return id
    },
    clear(id) {
      timers.delete(id as number)
    },
  }
  function advance(ms: number) {
    const end = now + ms
    for (;;) {
      const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0]
      if (!due) break
      timers.delete(due[0])
      now = due[1].at
      due[1].fn()
    }
    now = end
  }
  return { api, advance }
}

test("counts 5 to 1 a second apart, then sends once", () => {
  const t = fakeTimers()
  const ticks: number[] = []
  let sent = 0
  const c = new HelpCountdown(t.api)
  c.start((n) => ticks.push(n), () => sent++)
  assert.deepEqual(ticks, [5])
  t.advance(4000)
  assert.deepEqual(ticks, [5, 4, 3, 2, 1])
  assert.equal(sent, 0)
  assert.equal(c.running, true)
  t.advance(1000)
  assert.equal(sent, 1)
  assert.equal(c.running, false)
  t.advance(10000)
  assert.equal(sent, 1)
})

test("cancel at 3 never sends", () => {
  const t = fakeTimers()
  const ticks: number[] = []
  let sent = 0
  const c = new HelpCountdown(t.api)
  c.start((n) => ticks.push(n), () => sent++)
  t.advance(2000)
  assert.deepEqual(ticks, [5, 4, 3])
  assert.equal(c.cancel(), true)
  t.advance(10000)
  assert.equal(sent, 0)
  assert.deepEqual(ticks, [5, 4, 3])
  assert.equal(c.cancel(), false, "nothing left to cancel")
})

test("a second start while counting does not double the alert", () => {
  const t = fakeTimers()
  let sent = 0
  const c = new HelpCountdown(t.api)
  c.start(() => {}, () => sent++)
  t.advance(2500)
  c.start(() => {}, () => sent++)
  t.advance(10000)
  assert.equal(sent, 1)
})
