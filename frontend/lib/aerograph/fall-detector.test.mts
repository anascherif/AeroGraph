// Fall detection from the phone's accelerometer. Run with:
//   node --experimental-strip-types --test lib/aerograph/fall-detector.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { FallDetector, type MotionSample } from "./fall-detector.ts"

const G = 9.80665
const STEP = 20

function noise(seed: number) {
  let s = seed
  return () => {
    s = (s * 1103515245 + 12345) % 2147483648
    return s / 2147483648 - 0.5
  }
}

class Trace {
  samples: MotionSample[] = []
  t = 0
  private rand = noise(7)

  private add(x: number, y: number, z: number) {
    this.samples.push({ t: this.t, x, y, z })
    this.t += STEP
  }

  /** Carried in a pocket, upright: gravity along y, steps at 2 Hz. */
  walk(ms: number) {
    for (let end = this.t + ms; this.t < end; ) {
      const bob = 2.5 * Math.sin((2 * Math.PI * 2 * this.t) / 1000)
      this.add(0.8 * this.rand(), G + bob, 0.8 * this.rand())
    }
    return this
  }

  /** Lying still with gravity along `axis`. */
  still(ms: number, axis: "x" | "y" | "z") {
    for (let end = this.t + ms; this.t < end; ) {
      const n = () => 0.05 * this.rand()
      this.add(axis === "x" ? G + n() : n(), axis === "y" ? G + n() : n(), axis === "z" ? G + n() : n())
    }
    return this
  }

  freeFall(ms: number) {
    for (let end = this.t + ms; this.t < end; ) this.add(0.2 * this.rand(), 0.4, 0.2 * this.rand())
    return this
  }

  impact() {
    for (let i = 0; i < 3; i++) this.add(12, 25, 18)
    return this
  }

  /** Rolling and settling after hitting the floor. */
  bounce(ms: number) {
    for (let end = this.t + ms; this.t < end; ) this.add(6 * this.rand(), 4 + 6 * this.rand(), 8 + 6 * this.rand())
    return this
  }
}

function run(trace: Trace, detector = new FallDetector()): number[] {
  const fired: number[] = []
  for (const s of trace.samples) if (detector.push(s) === "fall") fired.push(s.t)
  return fired
}

test("a real fall: walking, free fall, impact, then lying still on the floor", () => {
  const trace = new Trace().walk(6000).freeFall(300).impact().bounce(400).still(9000, "z")
  const fired = run(trace)
  assert.equal(fired.length, 1)
  assert.ok(fired[0] > 6000 + 300 + 400 + 8000 - 100, "only after 8 s of stillness")
})

test("sitting down hard is an impact without free fall", () => {
  const trace = new Trace().walk(6000).impact().bounce(200).still(10000, "y")
  assert.deepEqual(run(trace), [])
})

test("a jump lands and keeps walking", () => {
  const trace = new Trace().walk(6000).freeFall(250).impact().walk(10000)
  assert.deepEqual(run(trace), [])
})

test("a phone knocked off a table was not being carried", () => {
  const trace = new Trace().still(6000, "z").freeFall(300).impact().bounce(300).still(9000, "x")
  assert.deepEqual(run(trace), [])
})

test("a fall then picked up within 3 seconds raises nothing", () => {
  const trace = new Trace().walk(6000).freeFall(300).impact().bounce(400).still(2500, "z").walk(10000)
  assert.deepEqual(run(trace), [])
})

test("a short dip below the free-fall level is not a fall", () => {
  const trace = new Trace().walk(6000).freeFall(40).impact().bounce(400).still(9000, "z")
  assert.deepEqual(run(trace), [])
})

test("lying on the floor after a fall fires once, not again and again", () => {
  const trace = new Trace().walk(6000).freeFall(300).impact().bounce(400).still(30000, "z")
  assert.equal(run(trace).length, 1)
})

test("defaults can be overridden", () => {
  const trace = new Trace().walk(6000).freeFall(300).impact().bounce(400).still(4000, "z")
  assert.equal(run(trace, new FallDetector({ stillMs: 3000 })).length, 1)
  assert.equal(run(trace).length, 0)
})
