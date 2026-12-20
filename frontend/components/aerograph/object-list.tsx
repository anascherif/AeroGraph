"use client"

import { AlertTriangle, Boxes } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { describePosition, formatSeconds, formatTime, toMs } from "@/lib/aerograph/format"
import { useSessionObjects } from "@/lib/aerograph/hooks"
import { EmptyState } from "./empty-state"

export function ObjectList({ sessionId, live = false }: { sessionId: string; live?: boolean }) {
  const { data, error, isLoading, mutate } = useSessionObjects(sessionId, live)

  if (isLoading) {
    return (
      <div className="flex flex-col gap-3" aria-busy="true" aria-label="Loading objects">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-24 w-full rounded-2xl" />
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
        title="Couldn't load the objects"
        description={error.message ?? "The server returned an error."}
        action={<Button onClick={() => void mutate()}>Try again</Button>}
      />
    )
  }

  const objects = data?.objects ?? []
  if (objects.length === 0) {
    return (
      <EmptyState
        icon={Boxes}
        level={4}
        title="No objects remembered"
        description="Nothing was recognised steadily enough during this session. Objects appear once they have been seen for a few moments."
      />
    )
  }

  const sorted = [...objects].sort((a, b) => b.total_frames - a.total_frames)

  return (
    <ul className="flex flex-col gap-3">
      {sorted.map((obj, i) => {
        const seenFor = (toMs(obj.last_seen) - toMs(obj.first_seen)) / 1000
        return (
          <li key={`${obj.class}-${i}`} className="rounded-2xl border border-border bg-card p-4">
            <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
              <div>
                <h4 className="text-lg font-bold capitalize leading-tight">{obj.class}</h4>
                {/* Without the frame size the position would be a guess. */}
                {obj.frame_w && obj.frame_h ? (
                  <p className="mt-1 text-base">
                    Last seen {describePosition(obj.last_bbox, obj.frame_w, obj.frame_h)}
                  </p>
                ) : null}
              </div>
              <p className="text-right text-sm text-muted-foreground">
                {formatTime(obj.first_seen)} to {formatTime(obj.last_seen)}
                <br />
                in view for {formatSeconds(seenFor)}
              </p>
            </div>
            {obj.co_occurred_with.length > 0 && (
              <p className="mt-3 border-t border-border pt-3 text-base">
                <span className="text-muted-foreground">Often near: </span>
                <span className="capitalize">{obj.co_occurred_with.join(", ")}</span>
              </p>
            )}
          </li>
        )
      })}
    </ul>
  )
}
