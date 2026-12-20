"use client"

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import { toast } from "sonner"
import { listSessions } from "./client"
import { useApiConfig } from "./config"

export interface ActiveSession {
  sessionId: string
  locationName: string
  startedAt: number
}

interface SessionContextValue {
  /** The walking session this browser started and has not ended. */
  active: ActiveSession | null
  setActive: (session: ActiveSession | null) => void
  /** Session currently selected for browsing (history, objects, compare). */
  selectedSessionId: string | null
  setSelectedSessionId: (id: string | null) => void
  /**
   * Re-check the active session against the server, and forget it if it has
   * stopped. Call it when the server reports that `sessionId` stopped, for
   * example when it was ended from another device while this page streamed.
   */
  confirmActive: (sessionId: string) => void
}

const SessionContext = createContext<SessionContextValue | null>(null)

const STORAGE_KEY = "aerograph:active-session"

function readStoredSession(): ActiveSession | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<ActiveSession>
    if (
      typeof parsed.sessionId === "string" &&
      typeof parsed.locationName === "string" &&
      typeof parsed.startedAt === "number"
    ) {
      return parsed as ActiveSession
    }
  } catch {
    // Corrupt or inaccessible storage: start without a session.
  }
  return null
}

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const { key: configKey } = useApiConfig()
  const [active, setActiveState] = useState<ActiveSession | null>(null)
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null)

  const setActive = useCallback((session: ActiveSession | null) => {
    setActiveState(session)
    try {
      if (session) window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session))
      else window.localStorage.removeItem(STORAGE_KEY)
    } catch {
      // Not persisting only means a reload forgets the session.
    }
  }, [])

  // Restore an in-progress session after a reload.
  useEffect(() => {
    const stored = readStoredSession()
    if (stored) {
      setActiveState(stored)
      setSelectedSessionId(stored.sessionId)
    }
  }, [])

  // Forget the active session if the server says it has stopped. If the
  // server is unreachable, keep it and let the live view show that.
  const activeRef = useRef(active)
  useEffect(() => {
    activeRef.current = active
  }, [active])
  const verify = useCallback(
    (
      sessionId: string,
      reason: "restored" | "stopped",
      isCancelled: () => boolean = () => false,
    ) => {
      listSessions()
        .then(({ sessions }) => {
          if (isCancelled() || activeRef.current?.sessionId !== sessionId) return
          const match = sessions.find((s) => s.session_id === sessionId)
          if (match && match.stopped_at == null) return
          setActive(null)
          if (!match) {
            toast.info("Your walking session is not on this server any more.")
          } else if (reason === "stopped") {
            toast.info("Your walking session was stopped, possibly from another device.")
          } else {
            toast.info("Your last walking session had already ended.")
          }
        })
        .catch(() => {})
    },
    [setActive],
  )

  // A remembered session may have been ended elsewhere, or belong to another
  // backend. Check it whenever it or the backend changes.
  const activeId = active?.sessionId
  useEffect(() => {
    if (!activeId) return
    let cancelled = false
    verify(activeId, "restored", () => cancelled)
    return () => {
      cancelled = true
    }
  }, [activeId, configKey, verify])

  const confirmActive = useCallback(
    (sessionId: string) => verify(sessionId, "stopped"),
    [verify],
  )

  const value = useMemo(
    () => ({ active, setActive, selectedSessionId, setSelectedSessionId, confirmActive }),
    [active, setActive, selectedSessionId, confirmActive],
  )

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}

export function useSession() {
  const ctx = useContext(SessionContext)
  if (!ctx) throw new Error("useSession must be used within SessionProvider")
  return ctx
}

/** The session context, or null outside a SessionProvider. */
export function useOptionalSession() {
  return useContext(SessionContext)
}
