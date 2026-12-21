// Sonar rules: which obstacle it ticks for and how fast. Run with:
//   node --experimental-strip-types --test lib/aerograph/sonar.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { beaconTarget, Sonar, pickSonarTarget, sonarIntervalMs, type SonarScheduler } from "./sonar.ts"

test("closer means faster ticks; far or unknown means none", () => {
  assert.equal(sonarIntervalMs("within_reach"), 250)
  assert.equal(sonarIntervalMs("close"), 500)
  assert.equal(sonarIntervalMs("few_steps"), 900)
  assert.equal(sonarIntervalMs("far"), null)
  assert.equal(sonarIntervalMs("nonsense"), null)
})

test("ahead is preferred, people are ignored, sides count only when close", () => {
  assert.deepEqual(
    pickSonarTarget([
      { class: "chair", side: "left", distance: "within_reach" },
      { class: "dining table", side: "ahead", distance: "few_steps" },
    ]),
    { side: "ahead", band: "few_steps" },
  )
  assert.deepEqual(
    pickSonarTarget([
      { class: "chair", side: "left", distance: "close" },
      { class: "couch", side: "right", distance: "within_reach" },
    ]),
    { side: "right", band: "within_reach" },
  )
  assert.equal(pickSonarTarget([{ class: "chair", side: "left", distance: "few_steps" }]), null)
  assert.equal(pickSonarTarget([{ class: "person", side: "ahead", distance: "within_reach" }]), null)
  assert.equal(pickSonarTarget([{ class: "tv", side: "ahead", distance: "far" }]), null)
  assert.equal(pickSonarTarget([]), null)
})

function fakeScheduler() {
  let now = 0
  let next = 1
  const timers = new Map<number, { at: number; fn: () => void }>()
  const scheduler: SonarScheduler = {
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
  return { scheduler, advance, now: () => now }
}

test("ticks are spaced by distance, follow changes and stop", () => {
  const clock = fakeScheduler()
  const ticks: string[] = []
  const sonar = new Sonar((t) => ticks.push(`${clock.now()}:${t.side}`), clock.scheduler)
  sonar.update({ side: "ahead", band: "close" })
  clock.advance(1000)
  assert.deepEqual(ticks, [], "nothing before start")

  sonar.start()
  clock.advance(1000)
  assert.deepEqual(ticks, ["1000:ahead", "1500:ahead", "2000:ahead"])

  ticks.length = 0
  sonar.update({ side: "left", band: "within_reach" })
  clock.advance(500)
  assert.deepEqual(ticks, ["2250:left", "2500:left"], "a closer band takes effect at once")

  ticks.length = 0
  sonar.update(null)
  clock.advance(2000)
  assert.deepEqual(ticks, [])

  sonar.update({ side: "ahead", band: "few_steps" })
  clock.advance(900)
  assert.equal(ticks.length, 2)
  sonar.stop()
  ticks.length = 0
  clock.advance(5000)
  assert.deepEqual(ticks, [])
})

test("the beacon points at the target only while it is in view", () => {
  const e = { type: "guide", state: "guiding", text: "", priority: "answer", pan: -0.6, band: "close" } as const
  assert.deepEqual(beaconTarget(e), { side: "left", pan: -0.6, band: "close" })
  assert.equal(beaconTarget({ ...e, band: "far" })?.band, "few_steps")
  for (const state of ["searching", "arrived", "stopped"] as const) assert.equal(beaconTarget({ ...e, state }), null)
})
