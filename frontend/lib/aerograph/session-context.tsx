"use client"

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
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

  // A remembered session may have been ended elsewhere, or belong to another
  // backend. Check it against the server whenever it or the backend changes;
  // if the server is unreachable, keep it and let the live view show that.
  const activeId = active?.sessionId
  useEffect(() => {
    if (!activeId) return
    let cancelled = false
    listSessions()
      .then(({ sessions }) => {
        if (cancelled) return
        const match = sessions.find((s) => s.session_id === activeId)
        if (!match || match.stopped_at != null) {
          setActive(null)
          toast.info(
            match
              ? "Your last walking session had already ended."
              : "Your last walking session is not on this server any more.",
          )
        }
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
  }, [activeId, configKey, setActive])

  const value = useMemo(
    () => ({ active, setActive, selectedSessionId, setSelectedSessionId }),
    [active, setActive, selectedSessionId],
  )

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}

export function useSession() {
  const ctx = useContext(SessionContext)
  if (!ctx) throw new Error("useSession must be used within SessionProvider")
  return ctx
}
