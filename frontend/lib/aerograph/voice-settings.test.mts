import assert from "node:assert/strict"
import { test } from "node:test"
import { changeRate, RATES, rateFor } from "./voice-settings.ts"

test("faster and slower move one step and say so", () => {
  assert.deepEqual(changeRate(1, 1), { rate: 1.25, speech: "Faster." })
  assert.deepEqual(changeRate(1, -1), { rate: 0.8, speech: "Slower." })
})

test("the ends are said, not silently ignored", () => {
  assert.deepEqual(changeRate(RATES[RATES.length - 1], 1), { rate: 2, speech: "This is as fast as I speak." })
  assert.deepEqual(changeRate(RATES[0], -1), { rate: 0.8, speech: "This is as slow as I speak." })
})

test("a stored value that isn't a speed counts as normal", () => {
  assert.equal(changeRate(Number.NaN, 1).rate, 1.25)
  assert.equal(rateFor("answer", Number.NaN), 1)
})

test("safety messages and warnings are never rushed", () => {
  assert.equal(rateFor("answer", 2), 2)
  assert.equal(rateFor("hazard", 2), 1.25)
  assert.equal(rateFor("safety", 2), 1.25)
  assert.equal(rateFor("safety", 0.8), 0.8)
})
