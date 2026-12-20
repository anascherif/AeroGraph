"use client"

import { Camera, CameraOff, MapPin } from "lucide-react"
import { useEffect, useState } from "react"
import { formatClock, formatSeconds, toMs } from "@/lib/aerograph/format"
import { useLiveStatus } from "@/lib/aerograph/live-stream"
import { useSession } from "@/lib/aerograph/session-context"
import type { StreamState } from "@/lib/aerograph/use-stream"
import { cn } from "@/lib/utils"

export type Tone = "ok" | "warn" | "bad" | "off"

export const TONE_CLASSES: Record<Tone, { pill: string; dot: string }> = {
  ok: { pill: "border-success/40 text-success", dot: "bg-success" },
  warn: { pill: "border-warning/40 text-warning", dot: "bg-warning" },
  bad: { pill: "border-danger/50 text-danger", dot: "bg-danger" },
  off: { pill: "border-border text-muted-foreground", dot: "bg-muted-foreground" },
}

/** Small labelled status chip used in the header. Colour is never the only
 * cue: every pill also states its status in words. */
export function StatusPill({
  tone,
  icon: Icon,
  label,
  value,
  className,
}: {
  tone: Tone
  icon: typeof Camera
  label: string
  value: React.ReactNode
  className?: string
}) {
  return (
    <span
      className={cn(
        "inline-flex min-h-11 items-center gap-2 rounded-full border bg-card px-3 text-sm",
        TONE_CLASSES[tone].pill,
        className,
      )}
    >
      <Icon className="size-4 shrink-0" aria-hidden />
      <span className="text-muted-foreground">{label}</span>
      <span className="font-semibold text-foreground">{value}</span>
    </span>
  )
}

/** Seconds since `startedAt`, ticking once a second. */
export function useElapsedSeconds(startedAt: number | null): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (startedAt == null) return
    setNow(Date.now())
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [startedAt])
  return startedAt == null ? 0 : Math.max(0, (now - toMs(startedAt)) / 1000)
}

export function SessionStatus() {
  const { active } = useSession()
  const elapsed = useElapsedSeconds(active?.startedAt ?? null)
  if (!active) {
    return <StatusPill tone="off" icon={MapPin} label="Session" value="Not recording" />
  }
  return (
    <StatusPill
      tone="ok"
      icon={MapPin}
      label="Recording"
      value={
        <>
          <span className="max-w-[12rem] truncate">{active.locationName}</span>
          <span className="ml-1.5 font-mono tabular-nums text-muted-foreground" aria-hidden>
            {formatClock(elapsed)}
          </span>
          <span className="sr-only">, for {formatSeconds(elapsed)}</span>
        </>
      }
    />
  )
}

export const STREAM_TEXT: Record<StreamState, string> = {
  idle: "Off",
  connecting: "Connecting…",
  open: "Live",
  reconnecting: "Reconnecting…",
  camera_error: "Camera unavailable",
  not_found: "Session missing",
  not_recording: "Session ended",
  unauthorized: "Access denied",
  forbidden_origin: "Address not allowed",
}

export const STREAM_TONE: Record<StreamState, Tone> = {
  idle: "off",
  connecting: "warn",
  open: "ok",
  reconnecting: "warn",
  camera_error: "bad",
  not_found: "bad",
  not_recording: "bad",
  unauthorized: "bad",
  forbidden_origin: "bad",
}

export function CameraStatus() {
  const { state, camera } = useLiveStatus()
  // The socket can be open while the server is still opening the camera or
  // re-opening a dropped phone camera.
  const waiting =
    state === "open" && (camera === "reconnecting" || camera === "starting") ? camera : null
  return (
    <StatusPill
      tone={waiting ? "warn" : STREAM_TONE[state]}
      icon={state === "open" && !waiting ? Camera : CameraOff}
      label="Camera"
      value={
        waiting === "reconnecting"
          ? "Phone camera reconnecting…"
          : waiting === "starting"
            ? "Camera starting…"
            : STREAM_TEXT[state]
      }
    />
  )
}
