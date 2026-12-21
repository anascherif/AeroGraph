"use client"

import { AlertTriangle, Boxes, Clapperboard, GitCompareArrows, History, MapPin } from "lucide-react"
import { useEffect, useMemo } from "react"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { formatDateTime, formatDuration, relativeTime } from "@/lib/aerograph/format"
import { useSessions } from "@/lib/aerograph/hooks"
import { useDashboardNav } from "@/lib/aerograph/nav-context"
import { useSession } from "@/lib/aerograph/session-context"
import { cn } from "@/lib/utils"
import { DeleteSession } from "./delete-session"
import { EmptyState } from "./empty-state"
import { ObjectList } from "./object-list"
import { ScenesTimeline } from "./scenes-timeline"

export function SessionsPanel() {
  const { data, error, isLoading, mutate } = useSessions()
  const { selectedSessionId, setSelectedSessionId, active } = useSession()
  const { goTo } = useDashboardNav()

  const sorted = useMemo(
    () => [...(data?.sessions ?? [])].sort((a, b) => b.started_at - a.started_at),
    [data],
  )
  const selected = sorted.find((s) => s.session_id === selectedSessionId)

  const onDeleted = (sessionId: string) => {
    const index = sorted.findIndex((s) => s.session_id === sessionId)
    const rest = sorted.filter((s) => s.session_id !== sessionId)
    const next = rest[Math.min(index, rest.length - 1)]
    setSelectedSessionId(next?.session_id ?? null)
    void mutate({ sessions: rest }, { revalidate: true })
    // The detail pane re-renders for the next session; land on its heading.
    requestAnimationFrame(() => document.getElementById("history-title")?.focus())
  }

  // Show the newest session rather than an empty detail pane.
  useEffect(() => {
    if (!selectedSessionId && sorted.length > 0) setSelectedSessionId(sorted[0].session_id)
  }, [selectedSessionId, sorted, setSelectedSessionId])

  if (isLoading) {
    return (
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]" aria-busy="true" aria-label="Loading sessions">
        <div className="flex flex-col gap-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-24 w-full rounded-2xl" />
          ))}
        </div>
        <Skeleton className="h-64 w-full rounded-2xl" />
      </div>
    )
  }

  if (error) {
    return (
      <EmptyState
        icon={AlertTriangle}
        tone="error"
        title="Couldn't load your sessions"
        description={error.message ?? "The server returned an error."}
        action={<Button onClick={() => void mutate()}>Try again</Button>}
      />
    )
  }

  if (sorted.length === 0) {
    return (
      <EmptyState
        icon={History}
        title="No sessions yet"
        description="Each walking session builds a memory of one place. Your first one will show up here."
        action={
          <Button onClick={() => document.getElementById("location-name")?.focus()}>
            Start your first session
          </Button>
        }
      />
    )
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
      <section aria-labelledby="history-title" className="flex flex-col gap-3">
        <h3
          id="history-title"
          tabIndex={-1}
          className="flex items-center justify-between text-lg font-bold focus:outline-none"
        >
          History
          <span className="text-sm font-normal text-muted-foreground">
            {sorted.length} session{sorted.length === 1 ? "" : "s"}
          </span>
        </h3>
        <ul className="flex flex-col gap-2 lg:max-h-[70vh] lg:overflow-y-auto lg:pr-1">
          {sorted.map((s) => {
            const isActive = active?.sessionId === s.session_id
            const isSelected = selectedSessionId === s.session_id
            return (
              <li key={s.session_id}>
                <button
                  type="button"
                  onClick={() => setSelectedSessionId(s.session_id)}
                  aria-current={isSelected ? "true" : undefined}
                  className={cn(
                    "w-full rounded-2xl border p-4 text-left transition-colors",
                    isSelected
                      ? "border-primary bg-primary/10"
                      : "border-border bg-card hover:bg-accent",
                  )}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-2 text-lg font-bold">
                      <MapPin className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                      <span className="truncate">{s.location_name}</span>
                    </span>
                    {isActive ? (
                      <span className="shrink-0 rounded-full bg-success/15 px-2.5 py-0.5 text-sm font-semibold text-success">
                        Recording
                      </span>
                    ) : (
                      <span className="shrink-0 text-sm text-muted-foreground">
                        {relativeTime(s.started_at)}
                      </span>
                    )}
                  </span>
                  <span className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
                    <span>{s.object_count} objects</span>
                    <span>{s.scene_count} moments</span>
                    {s.stopped_at != null && <span>{formatDuration(s.started_at, s.stopped_at)}</span>}
                  </span>
                </button>
              </li>
            )
          })}
        </ul>
      </section>

      {/* The heading only exists once a session is chosen. */}
      <section
        aria-labelledby={selected ? "session-detail-title" : undefined}
        aria-label={selected ? undefined : "Session details"}
        className="min-w-0"
      >
        {!selected ? (
          <EmptyState
            icon={History}
            title="Choose a session"
            description="Pick a session from the list to see what it remembers."
          />
        ) : (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-start justify-between gap-4 rounded-2xl border border-border bg-card p-5">
              <div>
                <h3 id="session-detail-title" className="flex items-center gap-2 text-2xl font-bold">
                  <MapPin className="size-6 text-primary" aria-hidden />
                  {selected.location_name}
                </h3>
                <p className="mt-1 text-base text-muted-foreground">
                  {formatDateTime(selected.started_at)}
                  {" · "}
                  {selected.stopped_at != null
                    ? formatDuration(selected.started_at, selected.stopped_at)
                    : "still recording"}
                </p>
              </div>
              <div className="flex flex-wrap items-start gap-2">
                <Button variant="outline" onClick={() => goTo("compare")}>
                  <GitCompareArrows aria-hidden />
                  What changed?
                </Button>
                <DeleteSession
                  key={selected.session_id}
                  session={selected}
                  recording={active?.sessionId === selected.session_id || selected.stopped_at == null}
                  onDeleted={onDeleted}
                />
              </div>
            </div>

            <Tabs defaultValue="objects">
              <TabsList variant="line" aria-label="Session details">
                <TabsTrigger value="objects">
                  <Boxes aria-hidden />
                  Objects ({selected.object_count})
                </TabsTrigger>
                <TabsTrigger value="scenes">
                  <Clapperboard aria-hidden />
                  Moments ({selected.scene_count})
                </TabsTrigger>
              </TabsList>
              <TabsContent value="objects" className="mt-4">
                <ObjectList
                  sessionId={selected.session_id}
                  live={active?.sessionId === selected.session_id}
                />
              </TabsContent>
              <TabsContent value="scenes" className="mt-4">
                <ScenesTimeline
                  sessionId={selected.session_id}
                  live={active?.sessionId === selected.session_id}
                />
              </TabsContent>
            </Tabs>
          </div>
        )}
      </section>
    </div>
  )
}
