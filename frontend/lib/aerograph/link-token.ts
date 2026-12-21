// The pairing link carries the access token in the fragment, which the
// browser never sends to a server or puts in its logs.

function parts(hash: string): string[] {
  return hash.replace(/^#/, "").split("&").filter(Boolean)
}

export function tokenFromHash(hash: string): string | null {
  for (const part of parts(hash)) {
    if (!part.startsWith("token=")) continue
    const value = decodeURIComponent(part.slice("token=".length)).trim()
    return value || null
  }
  return null
}

export function hashWithoutToken(hash: string): string {
  const kept = parts(hash).filter((p) => !p.startsWith("token="))
  return kept.length ? `#${kept.join("&")}` : ""
}
