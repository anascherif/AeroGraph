"use client"

import { AlertTriangle, Clapperboard } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { formatDuration, formatTime } from "@/lib/aerograph/format"
import { useSessionScenes } from "@/lib/aerograph/hooks"
import { EmptyState } from "./empty-state"

export function ScenesTimeline({ sessionId, live = false }: { sessionId: string; live?: boolean }) {
  const { data, error, isLoading, mutate } = useSessionScenes(sessionId, live)

  if (isLoading) {
    return (
      <div className="flex flex-col gap-3" aria-busy="true" aria-label="Loading moments">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-28 w-full rounded-2xl" />
        ))}
      </div>
    )
  }

  if (error) {
    return (
      <EmptyState
        icon={AlertTriangle}
        tone="error"
        level={4}
        title="Couldn't load the moments"
        description={error.message ?? "The server returned an error."}
        action={<Button onClick={() => void mutate()}>Try again</Button>}
      />
    )
  }

  const scenes = data?.scenes ?? []
  if (scenes.length === 0) {
    return (
      <EmptyState
        icon={Clapperboard}
        level={4}
        title="No moments yet"
        description="A moment is a few seconds of walking and what was seen during it. They appear as the session goes on."
      />
    )
  }

  return (
    <ol className="relative flex flex-col gap-4 pl-7">
      <span className="absolute bottom-3 left-2.5 top-3 w-0.5 rounded bg-border" aria-hidden />
      {scenes.map((scene, i) => {
        const entries = Object.entries(scene.sightings).sort(
          (a, b) => b[1].frame_count - a[1].frame_count,
        )
        return (
          <li key={scene.index} className="relative">
            <span
              className="absolute -left-[1.4rem] top-5 size-3.5 rounded-full border-2 border-background bg-primary"
              aria-hidden
            />
            <div className="rounded-2xl border border-border bg-card p-4">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h4 className="text-lg font-bold">
                  {formatTime(scene.start)}
                  <span className="sr-only">, moment {i + 1}</span>
                </h4>
                <span className="text-sm text-muted-foreground">
                  {formatDuration(scene.start, scene.end)}
                </span>
              </div>
              <p className="mt-2 text-base">
                {entries.length === 0 ? (
                  <span className="text-muted-foreground">Nothing recognised.</span>
                ) : (
                  <span className="capitalize">{entries.map(([cls]) => cls).join(", ")}</span>
                )}
              </p>
            </div>
          </li>
        )
      })}
    </ol>
  )
}
