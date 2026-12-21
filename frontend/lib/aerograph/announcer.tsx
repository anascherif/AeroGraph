"use client"

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react"

type Announce = (message: string, options?: { assertive?: boolean }) => void

const AnnouncerContext = createContext<Announce>(() => {})

/**
 * Two screen-reader live regions that stay mounted for the life of the app.
 * Regions that mount together with their text are often not announced, and
 * regions that change several times a second drown out everything else, so
 * all spoken status updates go through here instead of ad-hoc aria-live.
 */
export function AnnouncerProvider({ children }: { children: React.ReactNode }) {
  const [polite, setPolite] = useState("")
  const [assertive, setAssertive] = useState("")
  const politeRegion = useLiveRegion(setPolite)
  const assertiveRegion = useLiveRegion(setAssertive)

  const announce = useCallback<Announce>(
    (message, options) => (options?.assertive ? assertiveRegion : politeRegion)(message),
    [assertiveRegion, politeRegion],
  )

  return (
    <AnnouncerContext.Provider value={announce}>
      {children}
      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {polite}
      </div>
      <div className="sr-only" aria-live="assertive" aria-atomic="true">
        {assertive}
      </div>
    </AnnouncerContext.Provider>
  )
}

/** Gap between clearing a region and writing the next message into it. */
const CLEAR_MS = 60
/** How long a message stays before the next queued one replaces it. */
const SHOW_MS = 500
/** Messages kept waiting at most; older ones are dropped. */
const MAX_WAITING = 4

/**
 * Feeds one live region one message at a time. Writing a second message
 * before screen readers have picked up the first loses the first, so
 * messages that arrive close together wait their turn.
 */
function useLiveRegion(set: (text: string) => void): (message: string) => void {
  const waiting = useRef<string[]>([])
  const busy = useRef(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const next = useCallback(() => {
    const step = () => {
      const message = waiting.current.shift()
      if (message === undefined) {
        busy.current = false
        return
      }
      busy.current = true
      // Clearing first makes screen readers repeat a message identical to
      // the previous one (e.g. "Listening" twice in a row).
      set("")
      timer.current = setTimeout(() => {
        set(message)
        timer.current = setTimeout(step, SHOW_MS)
      }, CLEAR_MS)
    }
    step()
  }, [set])

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
      timer.current = null
      busy.current = false
    },
    [],
  )

  return useCallback(
    (message: string) => {
      const text = message.trim()
      if (!text) return
      waiting.current = [...waiting.current, text].slice(-MAX_WAITING)
      if (!busy.current) next()
    },
    [next],
  )
}

export function useAnnounce(): Announce {
  return useContext(AnnouncerContext)
}
