"use client"

import { Loader2, MapPin, Play, Square } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { ApiError, startSession, stopSession } from "@/lib/aerograph/client"
import { formatClock, formatSeconds } from "@/lib/aerograph/format"
import { useRefreshSessions, useSessions } from "@/lib/aerograph/hooks"
import { useSession } from "@/lib/aerograph/session-context"
import { useElapsedSeconds } from "./status-pills"

export function SessionControl() {
  const { active, setActive, setSelectedSessionId } = useSession()
  const refreshSessions = useRefreshSessions()
  const announce = useAnnounce()
  const { data } = useSessions()
  const [location, setLocation] = useState("")
  const [busy, setBusy] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const activeHeadingRef = useRef<HTMLHeadingElement>(null)
  // After starting or ending a session the focused control disappears;
  // move focus to whatever replaced it instead of losing it to <body>.
  const focusAfterChange = useRef(false)

  const recentLocations = useMemo(() => {
    const sorted = [...(data?.sessions ?? [])].sort((a, b) => b.started_at - a.started_at)
    return [...new Set(sorted.map((s) => s.location_name))].slice(0, 4)
  }, [data])

  useEffect(() => {
    if (!focusAfterChange.current) return
    focusAfterChange.current = false
    if (active) activeHeadingRef.current?.focus()
    else inputRef.current?.focus()
  }, [active])

  async function handleStart(name = location.trim()) {
    if (busy) return
    if (!name) {
      inputRef.current?.focus()
      toast.error("Say where you are first, for example Kitchen.")
      return
    }
    setBusy(true)
    try {
      const res = await startSession(name)
      focusAfterChange.current = true
      setActive({
        sessionId: res.session_id,
        locationName: res.location_name,
        startedAt: res.started_at,
      })
      setSelectedSessionId(res.session_id)
      setLocation("")
      refreshSessions()
      announce(`Recording started at ${res.location_name}. The camera is starting.`)
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "Couldn't start the session.")
    } finally {
      setBusy(false)
    }
  }

  async function handleStop() {
    if (!active || busy) return
    setBusy(true)
    try {
      const res = await stopSession(active.sessionId)
      focusAfterChange.current = true
      setActive(null)
      refreshSessions()
      toast.success(`Session at ${res.location_name} saved`, {
        description: `${res.object_count} objects remembered across ${res.scene_count} moments.`,
      })
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        // The server no longer knows this session (restarted, or ended
        // elsewhere). Keeping it would leave the dashboard stuck.
        focusAfterChange.current = true
        setActive(null)
        refreshSessions()
        toast.info("That session had already ended on the server.")
      } else {
        toast.error(err instanceof ApiError ? err.message : "Couldn't end the session.")
      }
    } finally {
      setBusy(false)
    }
  }

  if (active) {
    return (
      <ActiveSessionCard
        headingRef={activeHeadingRef}
        locationName={active.locationName}
        startedAt={active.startedAt}
        busy={busy}
        onStop={handleStop}
      />
    )
  }

  return (
    <section
      aria-labelledby="session-start-title"
      className="rounded-2xl border border-border bg-card p-5 sm:p-6"
    >
      <h2 id="session-start-title" className="text-xl font-bold">
        Start a walking session
      </h2>
      <p className="mt-1 text-base text-muted-foreground">
        Name the place you are in. AeroGraph remembers what the camera sees there.
      </p>
      <form
        className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-end"
        aria-busy={busy}
        onSubmit={(e) => {
          e.preventDefault()
          void handleStart()
        }}
      >
        <div className="flex-1">
          <label htmlFor="location-name" className="mb-1.5 block text-base font-semibold">
            Where are you?
          </label>
          <Input
            id="location-name"
            ref={inputRef}
            value={location}
            onChange={(e) => setLocation(e.target.value)}
            placeholder="Kitchen, office, front hallway…"
            autoComplete="off"
            readOnly={busy}
          />
        </div>
        <Button type="submit" size="lg" disabled={busy} focusableWhenDisabled>
          {busy ? (
            <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
          ) : (
            <Play className="fill-current" aria-hidden />
          )}
          Start session
        </Button>
      </form>
      {recentLocations.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <span className="text-sm text-muted-foreground" id="recent-locations-label">
            Start again at:
          </span>
          <ul className="flex flex-wrap gap-2" aria-labelledby="recent-locations-label">
            {recentLocations.map((name) => (
              <li key={name}>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => void handleStart(name)}
                  disabled={busy} focusableWhenDisabled
                >
                  <MapPin className="size-4" aria-hidden />
                  {name}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}

function ActiveSessionCard({
  headingRef,
  locationName,
  startedAt,
  busy,
  onStop,
}: {
  headingRef: React.Ref<HTMLHeadingElement>
  locationName: string
  startedAt: number
  busy: boolean
  onStop: () => void
}) {
  const elapsed = useElapsedSeconds(startedAt)
  return (
    <section
      aria-labelledby="session-active-title"
      className="flex flex-col gap-4 rounded-2xl border border-success/40 bg-card p-5 sm:flex-row sm:items-center sm:justify-between sm:p-6"
    >
      <div className="flex items-center gap-4">
        <span className="relative flex size-12 shrink-0 items-center justify-center rounded-full bg-success/15 text-success" aria-hidden>
          <span className="absolute inline-flex size-full animate-ping rounded-full bg-success/20 motion-reduce:hidden" />
          <MapPin className="size-6" />
        </span>
        <div>
          <p className="text-sm font-semibold uppercase tracking-wide text-success">Recording</p>
          <h2
            id="session-active-title"
            ref={headingRef}
            tabIndex={-1}
            className="text-2xl font-bold leading-tight outline-none"
          >
            {locationName}
          </h2>
        </div>
      </div>
      <div className="flex items-center justify-between gap-6 sm:justify-end">
        <p className="text-right">
          <span className="block text-sm text-muted-foreground">Time</span>
          <span className="font-mono text-2xl font-bold tabular-nums" aria-hidden>
            {formatClock(elapsed)}
          </span>
          <span className="sr-only">{formatSeconds(elapsed)}</span>
        </p>
        <Button variant="destructive" size="lg" onClick={onStop} disabled={busy} focusableWhenDisabled>
          {busy ? (
            <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
          ) : (
            <Square className="fill-current" aria-hidden />
          )}
          End session
        </Button>
      </div>
    </section>
  )
}
