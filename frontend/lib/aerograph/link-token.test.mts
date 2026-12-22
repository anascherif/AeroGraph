// Pairing link: the phone opens https://<laptop>:8443/phone/#token=<token>.
// Run with: node --experimental-strip-types --test lib/aerograph/link-token.test.mts
import assert from "node:assert/strict"
import { test } from "node:test"
import { hashWithoutToken, pairCodeFromHash, tokenFromHash } from "./link-token.ts"

test("the token is read from the link's fragment", () => {
  assert.equal(tokenFromHash("#token=abc-123_x"), "abc-123_x")
  assert.equal(tokenFromHash("#live&token=abc"), "abc")
  assert.equal(tokenFromHash("#token=a%2Bb"), "a+b")
})

test("links without a token change nothing", () => {
  assert.equal(tokenFromHash(""), null)
  assert.equal(tokenFromHash("#live"), null)
  assert.equal(tokenFromHash("#token="), null)
})

test("the token is removed from the address, other parts stay", () => {
  assert.equal(hashWithoutToken("#token=abc"), "")
  assert.equal(hashWithoutToken("#live&token=abc"), "#live")
  assert.equal(hashWithoutToken("#token=abc&live"), "#live")
})

test("a pairing code is read and removed the same way, and is not a token", () => {
  assert.equal(pairCodeFromHash("#pair=one-time_1"), "one-time_1")
  assert.equal(tokenFromHash("#pair=one-time_1"), null)
  assert.equal(pairCodeFromHash("#token=abc"), null)
  assert.equal(hashWithoutToken("#pair=abc&live"), "#live")
})
