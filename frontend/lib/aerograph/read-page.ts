// "Read this to me": photo, hint, photo, until the page is read. Free of
// browser APIs so the rules can be tested.

export const MAX_TRIES = 6
/** Time to hear a hint and move the phone. */
const MOVE_MS = 2800
const MAX_PART = 200

export interface ReadResult {
  done: boolean
  speech: string
}

export interface ReadDeps {
  takePhoto: () => Promise<Blob | null>
  send: (photo: Blob, final: boolean) => Promise<ReadResult>
  say: (text: string) => void
  wait: (ms: number) => Promise<void>
  cancelled: () => boolean
}

export async function readPage({ takePhoto, send, say, wait, cancelled }: ReadDeps): Promise<void> {
  for (let left = MAX_TRIES - 1; left >= 0 && !cancelled(); left--) {
    const photo = await takePhoto()
    if (cancelled()) return
    if (!photo) return say("I can't take a picture. Is the camera on?")
    const res = await send(photo, left === 0)
    if (cancelled()) return
    say(res.speech)
    if (res.done) return
    await wait(MOVE_MS)
  }
}

/**
 * Split long text for the speech queue: Chrome on Android goes silent partway
 * through a long utterance, and a warning can then cut in between pieces.
 */
export function inSentences(text: string): string[] {
  const parts: string[] = []
  let part = ""
  for (const word of text.split(/\s+/).filter(Boolean)) {
    if (part && part.length + 1 + word.length > MAX_PART) {
      const end = Math.max(...[". ", "! ", "? "].map((s) => part.lastIndexOf(s)))
      const cut = end > 0 ? end + 1 : part.length
      parts.push(part.slice(0, cut))
      part = part.slice(cut).trim()
    }
    part = part ? `${part} ${word}` : word
  }
  if (part) parts.push(part)
  return parts
}
