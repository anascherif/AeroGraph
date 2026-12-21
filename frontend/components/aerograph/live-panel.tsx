"use client"

import {
  CameraOff,
  KeyRound,
  Play,
  Radar,
  RefreshCw,
  ShieldAlert,
  TriangleAlert,
  VideoOff,
  WifiOff,
  X,
} from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { ORIGIN_NOT_ALLOWED_MESSAGE } from "@/lib/aerograph/config"
import {
  countNoun,
  describePosition,
  formatTime,
  type Side,
  sideOf,
  joinList,
} from "@/lib/aerograph/format"
import { useLiveFrame, useLiveStatus } from "@/lib/aerograph/live-stream"
import { useSession } from "@/lib/aerograph/session-context"
import type { Detection } from "@/lib/aerograph/types"
import type { ReceivedAnnouncement } from "@/lib/aerograph/use-announcements"
import { cn } from "@/lib/utils"
import { colorForClass, DetectionCanvas } from "./detection-canvas"
import { EmptyState } from "./empty-state"
import { STREAM_TEXT, STREAM_TONE, TONE_CLASSES } from "./status-pills"

// Matches the backend's default capture size until the first frame arrives.
const DEFAULT_FRAME: [number, number] = [480, 640]
const ANNOUNCE_KEY = "aerograph:announce-live"

interface ObjectGroup {
  name: string
  count: number
  /** Position of the most confident instance. */
  where: string
  side: Side
}

function groupDetections(detections: Detection[], frame: [number, number]): ObjectGroup[] {
  const [fh, fw] = frame
  const best = new Map<string, { d: Detection; count: number }>()
  for (const d of detections) {
    const cur = best.get(d.class)
    if (!cur) best.set(d.class, { d, count: 1 })
    else {
      cur.count += 1
      if (d.confidence > cur.d.confidence) cur.d = d
    }
  }
  const order: Record<Side, number> = { left: 0, ahead: 1, right: 2 }
  return [...best.entries()]
    .map(([name, { d, count }]) => ({
      name,
      count,
      where: describePosition(d.bbox, fw, fh),
      side: sideOf(d.bbox, fw),
    }))
    .sort((a, b) => order[a.side] - order[b.side] || b.count - a.count)
}

function describeScene(groups: ObjectGroup[]): string {
  if (groups.length === 0) return "Nothing recognised in view."
  return `In view: ${joinList(groups.map((g) => `${countNoun(g.name, g.count)} ${g.where}`))}.`
}

const WINDOW_MS = 1500
const ANNOUNCE_EVERY_MS = 3000

/**
 * Announces objects that came into or left view, at most every few seconds.
 * An object counts as present when it was detected in at least half of the
 * frames of the last 1.5 s, so a single missed detection is not reported
 * as "gone" and then "new" again.
 */
function useChangeAnnouncements(
  detections: Detection[],
  frame: [number, number],
  hasFrame: boolean,
  enabled: boolean,
) {
  const announce = useAnnounce()
  const history = useRef<{ t: number; classes: Set<string> }[]>([])
  const announced = useRef<Set<string> | null>(null)
  const latest = useRef({ detections, frame })

  useEffect(() => {
    latest.current = { detections, frame }
    if (!hasFrame) {
      history.current = []
      return
    }
    const now = performance.now()
    history.current.push({ t: now, classes: new Set(detections.map((d) => d.class)) })
    while (history.current.length && now - history.current[0].t > WINDOW_MS) {
      history.current.shift()
    }
  }, [detections, frame, hasFrame])

  useEffect(() => {
    if (!enabled) {
      announced.current = null
      return
    }
    const id = setInterval(() => {
      const h = history.current
      if (h.length === 0) return
      const seen = new Map<string, number>()
      for (const entry of h) for (const c of entry.classes) seen.set(c, (seen.get(c) ?? 0) + 1)
      const stable = new Set([...seen].filter(([, n]) => n * 2 >= h.length).map(([c]) => c))

      const groups = groupDetections(latest.current.detections, latest.current.frame)
      const previous = announced.current
      announced.current = stable
      if (previous === null) {
        // First report after opening the tab: a summary rather than a diff.
        if (stable.size) announce(describeScene(groups.filter((g) => stable.has(g.name))))
        return
      }
      const added = groups.filter((g) => stable.has(g.name) && !previous.has(g.name))
      const gone = [...previous].filter((c) => !stable.has(c))
      const parts: string[] = []
      if (added.length)
        parts.push(`New: ${joinList(added.map((g) => `${countNoun(g.name, g.count)} ${g.where}`))}.`)
      if (gone.length) parts.push(`Gone: ${joinList(gone)}.`)
      if (parts.length) announce(parts.join(" "))
    }, ANNOUNCE_EVERY_MS)
    return () => clearInterval(id)
  }, [enabled, announce])
}

export function LivePanel({ visible }: { visible: boolean }) {
  const { active, setActive } = useSession()
  const { state, camera, errorDetail, retryInSeconds, retry, showCamera, setShowCamera, alerts } =
    useLiveStatus()
  const { frame, fps } = useLiveFrame()
  const [announceChanges, setAnnounceChanges] = useState(true)

  useEffect(() => {
    try {
      setAnnounceChanges(window.localStorage.getItem(ANNOUNCE_KEY) !== "0")
    } catch {
      // keep the default
    }
  }, [])

  const updateAnnounce = (on: boolean) => {
    setAnnounceChanges(on)
    try {
      window.localStorage.setItem(ANNOUNCE_KEY, on ? "1" : "0")
    } catch {
      // not persisted
    }
  }

  const detections = useMemo(() => frame?.detections ?? [], [frame])
  const frameShape = frame?.frame_shape ?? DEFAULT_FRAME
  const groups = useMemo(() => groupDetections(detections, frameShape), [detections, frameShape])

  useChangeAnnouncements(
    detections,
    frameShape,
    state === "open" && frame != null,
    visible && announceChanges && state === "open",
  )

  if (!active) {
    return (
      <EmptyState
        icon={Radar}
        title="No session running"
        description="Start a walking session above. The camera turns on and what it sees appears here."
        action={
          <Button onClick={() => document.getElementById("location-name")?.focus()}>
            Name your location
          </Button>
        }
      />
    )
  }

  const tone = STREAM_TONE[state]
  const [fh, fw] = frameShape

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
      <section aria-labelledby="live-view-title" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 id="live-view-title" className="sr-only">
            Camera view
          </h3>
          <div className="flex items-center gap-3">
            <span
              className={cn(
                "inline-flex min-h-9 items-center gap-2 rounded-full border bg-card px-3 text-sm font-semibold",
                TONE_CLASSES[tone].pill,
              )}
            >
              <span
                className={cn(
                  "size-2.5 rounded-full",
                  TONE_CLASSES[tone].dot,
                  state === "open" && "animate-pulse motion-reduce:animate-none",
                )}
                aria-hidden
              />
              {STREAM_TEXT[state]}
              {state === "reconnecting" && retryInSeconds != null && (
                <span className="font-normal text-muted-foreground">in {retryInSeconds}s</span>
              )}
            </span>
            {state === "open" && (
              <span className="text-sm text-muted-foreground tabular-nums">
                {fps} updates a second
              </span>
            )}
          </div>
          <div className="flex items-center gap-3">
            <Switch id="show-camera" checked={showCamera} onCheckedChange={setShowCamera} />
            <Label htmlFor="show-camera" className="cursor-pointer text-base">
              Show camera image
            </Label>
          </div>
        </div>

        <div
          className="relative mx-auto min-h-72 w-full max-h-[70vh] overflow-hidden rounded-2xl border border-border bg-[oklch(0.13_0.012_248)]"
          style={{ aspectRatio: `${fw} / ${fh}` }}
        >
          {state === "forbidden_origin" ? (
            <StreamProblem
              icon={ShieldAlert}
              title="The server refused this dashboard's address"
              description={ORIGIN_NOT_ALLOWED_MESSAGE}
            >
              <Button variant="outline" onClick={retry}>
                <RefreshCw aria-hidden /> Try again
              </Button>
            </StreamProblem>
          ) : state === "unauthorized" ? (
            <StreamProblem
              icon={KeyRound}
              title="Access denied"
              description="Check the access token in Connection settings, then try again."
            >
              <Button variant="outline" onClick={retry}>
                <RefreshCw aria-hidden /> Try again
              </Button>
            </StreamProblem>
          ) : state === "not_found" || state === "not_recording" ? (
            <StreamProblem
              icon={state === "not_found" ? WifiOff : VideoOff}
              title={
                state === "not_found"
                  ? "The server no longer has this session"
                  : "This session is no longer recording"
              }
              description={
                state === "not_found"
                  ? "It may have restarted, or the session was ended from another device."
                  : "It was stopped, or the server restarted since it began. Start a new session to use the camera again."
              }
            >
              <Button
                onClick={() => {
                  setActive(null)
                  // The location field renders once the session is cleared.
                  setTimeout(() => document.getElementById("location-name")?.focus(), 0)
                }}
              >
                {state === "not_found" ? <X aria-hidden /> : <Play aria-hidden />}
                {state === "not_found" ? "Forget this session" : "Start a new session"}
              </Button>
              {state === "not_found" && (
                <Button variant="outline" onClick={retry}>
                  <RefreshCw aria-hidden /> Try again
                </Button>
              )}
            </StreamProblem>
          ) : state === "camera_error" ? (
            <StreamProblem
              icon={CameraOff}
              title="The camera could not be opened"
              description={`${errorDetail ?? "Check that the phone camera app is running."}${
                retryInSeconds != null ? ` Trying again in ${retryInSeconds}s.` : ""
              }`}
            >
              <Button variant="outline" onClick={retry}>
                <RefreshCw aria-hidden /> Retry now
              </Button>
            </StreamProblem>
          ) : state === "reconnecting" ? (
            <StreamProblem
              icon={WifiOff}
              title="Lost the connection to the camera"
              description="Retrying automatically. Check that the server is running."
            >
              <Button variant="outline" onClick={retry}>
                <RefreshCw aria-hidden /> Retry now
              </Button>
            </StreamProblem>
          ) : showCamera ? (
            frame?.frame_b64 ? (
              // A new base64 frame arrives several times a second; next/image has nothing to optimise.
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={`data:image/jpeg;base64,${frame.frame_b64}`}
                alt={describeScene(groups)}
                className="size-full object-contain"
              />
            ) : (
              <div className="flex size-full flex-col items-center justify-center gap-2 text-muted-foreground">
                <CameraOff className="size-8" aria-hidden />
                <p>Waiting for the camera image…</p>
              </div>
            )
          ) : (
            <DetectionCanvas
              detections={detections}
              frameShape={frameShape}
              label={`Map of detected objects. ${describeScene(groups)}`}
            />
          )}
        </div>
        <p className="text-sm text-muted-foreground">
          {state === "open" && camera === "reconnecting"
            ? "The phone camera dropped. The server is reconnecting to it."
            : state === "open" && camera === "starting"
              ? "The server is opening the camera. Objects appear once frames arrive."
              : "Dashed lines split the view into left, ahead and right."}
        </p>
      </section>

      <section
        aria-labelledby="in-view-title"
        className="flex h-fit flex-col gap-4 rounded-2xl border border-border bg-card p-5"
      >
        <div className="flex items-center justify-between gap-2">
          <h3 id="in-view-title" className="text-lg font-bold">
            In view now
          </h3>
          <span className="text-sm text-muted-foreground">
            {groups.length === 0 ? "Nothing" : `${groups.length} kind${groups.length === 1 ? "" : "s"}`}
          </span>
        </div>

        {groups.length === 0 ? (
          <p className="py-6 text-center text-base text-muted-foreground">
            {state === "open" ? "Nothing recognised right now." : "Waiting for the camera…"}
          </p>
        ) : (
          <ul className="flex max-h-[26rem] flex-col gap-2 overflow-y-auto">
            {groups.map((g) => (
              <li
                key={g.name}
                className="flex items-center gap-3 rounded-xl bg-secondary/60 px-3 py-2.5"
              >
                <span
                  className="size-3 shrink-0 rounded-full"
                  style={{ backgroundColor: colorForClass(g.name) }}
                  aria-hidden
                />
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold capitalize">
                    {g.count > 1 ? countNoun(g.name, g.count) : g.name}
                  </span>
                  <span className="block text-sm text-muted-foreground">{g.where}</span>
                </span>
              </li>
            ))}
          </ul>
        )}

        <AlertList alerts={alerts} />

        <div className="flex items-start justify-between gap-3 border-t border-border pt-4">
          <Label htmlFor="announce-changes" className="block cursor-pointer text-base">
            Announce changes
            <span className="mt-1 block text-sm font-normal text-muted-foreground">
              Screen readers hear what appears or leaves, every few seconds.
            </span>
          </Label>
          <Switch
            id="announce-changes"
            checked={announceChanges}
            onCheckedChange={updateAnnounce}
          />
        </div>
      </section>
    </div>
  )
}

const ALERTS_SHOWN = 3

/** The last few obstacle alerts. They are spoken (or announced) by the
 *  live stream provider on every tab; this list is only for reading back. */
function AlertList({ alerts }: { alerts: ReceivedAnnouncement[] }) {
  return (
    <div className="flex flex-col gap-2 border-t border-border pt-4">
      <h4 className="text-base font-bold">Recent alerts</h4>
      {alerts.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          Obstacles in your way are read aloud on every tab while &ldquo;Read answers aloud&rdquo; is on (Ask tab).
        </p>
      ) : (
        <ol className="flex flex-col gap-1.5">
          {alerts.slice(0, ALERTS_SHOWN).map((a) => (
            <li key={a.id} className="flex items-start gap-2 text-base">
              <TriangleAlert
                className={cn(
                  "mt-0.5 size-4 shrink-0",
                  a.priority === "high" ? "text-danger" : "text-warning",
                )}
                aria-hidden
              />
              <span className="min-w-0 flex-1">
                {a.priority === "high" && <span className="sr-only">Urgent: </span>}
                {a.text}
              </span>
              <span className="shrink-0 text-sm text-muted-foreground tabular-nums">
                {formatTime(a.receivedAt)}
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function StreamProblem({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: typeof WifiOff
  title: string
  description: string
  children: React.ReactNode
}) {
  return (
    <div className="flex size-full flex-col items-center justify-center gap-3 p-6 text-center">
      <Icon className="size-9 text-danger" aria-hidden />
      <p className="text-lg font-bold">{title}</p>
      <p className="max-w-sm text-muted-foreground">{description}</p>
      <div className="flex flex-wrap justify-center gap-2">{children}</div>
    </div>
  )
}
