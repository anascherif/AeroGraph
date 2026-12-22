import assert from "node:assert/strict"
import { test } from "node:test"
import { inSentences, MAX_TRIES, readPage } from "./read-page.ts"

function setup(answers: { done: boolean; speech: string }[]) {
  const said: string[] = []
  const finals: boolean[] = []
  let cancelled = false
  return {
    said,
    finals,
    cancel: () => {
      cancelled = true
    },
    deps: {
      takePhoto: async () => new Blob(["x"]),
      send: async (_photo: Blob, final: boolean) => {
        finals.push(final)
        return answers[Math.min(finals.length, answers.length) - 1]
      },
      say: (text: string) => {
        said.push(text)
      },
      wait: async () => {},
      cancelled: () => cancelled,
    },
  }
}

test("follows the hints until the page is read", async () => {
  const s = setup([
    { done: false, speech: "Move closer." },
    { done: true, speech: "It says: Fire exit." },
  ])
  await readPage(s.deps)
  assert.deepEqual(s.said, ["Move closer.", "It says: Fire exit."])
  assert.deepEqual(s.finals, [false, false])
})

test("the last try is marked final, so it always ends with an answer", async () => {
  const s = setup([{ done: false, speech: "Hold still." }])
  await readPage(s.deps)
  assert.equal(s.finals.length, MAX_TRIES)
  assert.deepEqual(s.finals.slice(-2), [false, true])
})

test("stopping while a photo is being read says nothing more", async () => {
  const s = setup([{ done: true, speech: "secret letter" }])
  const send = s.deps.send
  await readPage({
    ...s.deps,
    send: async (p, f) => {
      s.cancel()
      return send(p, f)
    },
  })
  assert.deepEqual(s.said, [])
})

test("no camera is said, not ignored", async () => {
  const s = setup([])
  await readPage({ ...s.deps, takePhoto: async () => null })
  assert.deepEqual(s.said, ["I can't take a picture. Is the camera on?"])
})

test("long text is spoken in short pieces that lose nothing", () => {
  const text = `${"One two three. ".repeat(30)}${"word ".repeat(80)}end`
  const parts = inSentences(text)
  assert.ok(parts.every((p) => p.length <= 200))
  assert.equal(parts.join(" ").replace(/\s+/g, " "), text.replace(/\s+/g, " ").trim())
})

test("prices, dates and decimals are not cut in two", () => {
  assert.deepEqual(inSentences("Pay 48.50 dinars. Expires 08.2027."), ["Pay 48.50 dinars. Expires 08.2027."])
})
