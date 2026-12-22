// The pairing link carries the access token in the fragment, which the
// browser never sends to a server or puts in its logs.

function parts(hash: string): string[] {
  return hash.replace(/^#/, "").split("&").filter(Boolean)
}

function valueFromHash(hash: string, key: string): string | null {
  for (const part of parts(hash)) {
    if (!part.startsWith(key)) continue
    const value = decodeURIComponent(part.slice(key.length)).trim()
    return value || null
  }
  return null
}

export const tokenFromHash = (hash: string) => valueFromHash(hash, "token=")

/** A code that works once; the phone swaps it for a key of its own. */
export const pairCodeFromHash = (hash: string) => valueFromHash(hash, "pair=")

export function hashWithoutToken(hash: string): string {
  const kept = parts(hash).filter((p) => !p.startsWith("token=") && !p.startsWith("pair="))
  return kept.length ? `#${kept.join("&")}` : ""
}
