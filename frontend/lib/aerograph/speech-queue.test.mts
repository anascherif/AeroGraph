// Rules of the shared speech queue. Run with:
//   node --experimental-strip-types --test lib/aerograph/speech-queue.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { SpeechQueue, type SpeechLevel } from "./speech-queue.ts"

function setup() {
  const said: string[] = []
  const cancelled: string[] = []
  let finish: (() => void) | null = null
  let saying: string | null = null
  const q = new SpeechQueue(
    {
      speak(text, done) {
        said.push(text)
        saying = text
        finish = done
      },
      cancel() {
        if (saying) cancelled.push(saying)
        saying = null
        finish = null
      },
    },
    { set: () => 0, clear: () => {} },
  )
  const end = () => {
    const f = finish
    saying = null
    finish = null
    f?.()
  }
  const pending = () => q.pending().map((p) => `${p.level}:${p.text}`)
  return { q, said, cancelled, end, pending }
}

test("higher levels interrupt lower ones, equal levels wait", () => {
  const { q, said, cancelled, pending } = setup()
  q.speak("answer", "answer")
  q.speak("hazard", "hazard")
  assert.deepEqual(said, ["answer", "hazard"])
  assert.deepEqual(cancelled, ["answer"])
  q.speak("hazard 2", "hazard")
  assert.deepEqual(pending(), ["hazard:hazard 2"])
})

test("a safety prompt cut by the microphone is said again after it", () => {
  const { q, said, cancelled, pending } = setup()
  q.speak("Are you okay?", "safety")
  const release = q.hold()
  assert.deepEqual(cancelled, ["Are you okay?"])
  assert.deepEqual(pending(), ["safety:Are you okay?"])
  release()
  assert.deepEqual(said, ["Are you okay?", "Are you okay?"])
})

test("a hazard cut by the microphone is said again, an answer is not", () => {
  const { q, pending } = setup()
  q.speak("Step ahead", "hazard")
  q.hold()
  assert.deepEqual(pending(), ["hazard:Step ahead"])

  const other = setup()
  other.q.speak("The mug is on the table", "answer")
  other.q.hold()
  assert.deepEqual(other.pending(), [])
})

test("a cut safety prompt goes ahead of queued hazards", () => {
  const { q, pending } = setup()
  q.speak("Are you okay?", "safety")
  q.speak("Step ahead", "hazard")
  q.hold()
  assert.deepEqual(pending(), ["safety:Are you okay?", "hazard:Step ahead"])
})

test("nothing is spoken while held; normal chatter is dropped", () => {
  const { q, said } = setup()
  const release = q.hold()
  assert.equal(q.speak("chair", "normal"), "dropped")
  assert.equal(q.speak("Step ahead", "hazard"), "queued")
  assert.deepEqual(said, [])
  release()
  assert.deepEqual(said, ["Step ahead"])
})

test("drop removes only its own level", () => {
  const { q, said, end, pending } = setup()
  q.speak("Are you okay?", "safety")
  q.speak("Sorry, I didn't catch that.", "safety")
  q.speak("Step ahead", "hazard")
  q.speak("The mug is on the table", "answer")
  q.drop("safety")
  // The hazard plays at once; the answer still waits behind it.
  assert.deepEqual(said, ["Are you okay?", "Step ahead"])
  assert.deepEqual(pending(), ["answer:The mug is on the table"])
  end()
  assert.deepEqual(said, ["Are you okay?", "Step ahead", "The mug is on the table"])
})

test("stop keeps levels above its limit", () => {
  const { q, pending } = setup()
  q.speak("Are you okay?", "safety")
  q.speak("Step ahead", "hazard")
  q.speak("answer", "answer")
  q.stop("hazard")
  assert.deepEqual(pending(), [])
  assert.equal(q.state().level, "safety" as SpeechLevel)
})

test("the same line is not queued twice", () => {
  const { q, pending } = setup()
  q.speak("Are you okay?", "safety")
  q.hold()
  q.speak("Are you okay?", "safety")
  assert.deepEqual(pending(), ["safety:Are you okay?"])
})
