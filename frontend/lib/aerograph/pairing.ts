import { ApiError, pairPhone } from "./client"
import { adoptLinkToken, getAuthToken, setAuthToken } from "./config"
import { pairCodeFromHash } from "./link-token"

// Runs once when the page's code loads, before anything connects, so the key
// from a pairing link is used from the first request.

export type Pairing = { state: "ready" | "waiting" } | { state: "failed"; why: string }

const WAITING: Pairing = { state: "waiting" }
let pairing: Pairing = { state: "ready" }
const listeners = new Set<() => void>()

function become(next: Pairing) {
  pairing = next
  listeners.forEach((fn) => fn())
}

async function pair(code: string) {
  become(WAITING)
  const name = /Android/.test(navigator.userAgent) ? "Android phone" : /iPhone/.test(navigator.userAgent) ? "iPhone" : "Browser"
  try {
    setAuthToken((await pairPhone(code, name)).token)
    become({ state: "ready" })
  } catch (err) {
    // The same link opened twice: this phone already has its key.
    if (getAuthToken()) return become({ state: "ready" })
    const why = err instanceof ApiError ? err.message : "I couldn't reach the laptop. Check that it is on the same Wi-Fi."
    become({ state: "failed", why })
  }
}

if (typeof window !== "undefined") {
  const code = pairCodeFromHash(window.location.hash)
  adoptLinkToken()
  if (code) void pair(code)
}

export const pairingStore = {
  subscribe: (fn: () => void) => {
    listeners.add(fn)
    return () => {
      listeners.delete(fn)
    }
  },
  get: () => pairing,
  prerendered: () => WAITING,
}
