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
  const timers = useRef<ReturnType<typeof setTimeout>[]>([])

  const announce = useCallback<Announce>((message, options) => {
    const set = options?.assertive ? setAssertive : setPolite
    // Clearing first makes screen readers repeat a message identical to the
    // previous one (e.g. "Listening" twice in a row).
    set("")
    timers.current.push(setTimeout(() => set(message), 60))
  }, [])

  useEffect(() => {
    const pending = timers.current
    return () => pending.forEach(clearTimeout)
  }, [])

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

export function useAnnounce(): Announce {
  return useContext(AnnouncerContext)
}
