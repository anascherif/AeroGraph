import assert from "node:assert/strict"
import { test } from "node:test"
import { runTutorial, STEPS } from "./tutorial.ts"

function setup(stopAfter = Number.POSITIVE_INFINITY) {
  const log: string[] = []
  let said = 0
  return {
    log,
    deps: {
      say: (text: string) => {
        said++
        log.push(text)
      },
      show: (cue: string) => {
        log.push(`<${cue}>`)
      },
      finished: async () => {},
      cancelled: () => said >= stopAfter,
    },
  }
}

test("says every step, with its sound after the words that name it", async () => {
  const s = setup()
  assert.equal(await runTutorial(s.deps), true)
  assert.equal(s.log.filter((l) => !l.startsWith("<")).length, STEPS.length)
  const warn = s.log.findIndex((l) => l === "<warning>")
  assert.match(s.log[warn - 1], /in your way/)
})

test("stops at once when asked", async () => {
  const s = setup(2)
  assert.equal(await runTutorial(s.deps), false)
  assert.equal(s.log.filter((l) => !l.startsWith("<")).length, 2)
})

test("it tells how to stop first, and how to get help, and promises no safety", () => {
  const all = STEPS.map((s) => s.text).join(" ")
  assert.match(STEPS[0].text, /stop/i)
  assert.match(all, /say help/i)
  assert.match(all, /practice help/i)
  assert.match(all, /cane/i)
  assert.doesNotMatch(all, /\b(safe|clear) (path|way|to)\b/i)
})
