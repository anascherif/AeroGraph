"use client"

import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Check,
  GitCompareArrows,
  Loader2,
  MapPin,
  Minus,
  MoveRight,
  Plus,
  Shuffle,
  Video,
  Volume2,
} from "lucide-react"
import { useEffect, useId, useMemo, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { ApiError, diffCompare, diffLive, diffLocation } from "@/lib/aerograph/client"
import { formatDateTime } from "@/lib/aerograph/format"
import { useSessions } from "@/lib/aerograph/hooks"
import { useSession } from "@/lib/aerograph/session-context"
import { spokenText } from "@/lib/aerograph/spoken"
import { speak, useTtsAvailable } from "@/lib/aerograph/tts"
import type {
  DiffCategory,
  DiffChange,
  DiffResponse,
  DiffStatus,
  SessionSummary,
} from "@/lib/aerograph/types"
import { useVoice } from "@/lib/aerograph/voice-context"
import { cn } from "@/lib/utils"
import { EmptyState } from "./empty-state"

const STATUS_META: Record<
  DiffStatus,
  { label: string; plural: string; className: string; icon: typeof Plus }
> = {
  missing: { label: "Missing", plural: "missing", className: "bg-danger/15 text-danger", icon: Minus },
  moved: { label: "Moved", plural: "moved", className: "bg-warning/15 text-warning", icon: MoveRight },
  new: { label: "New", plural: "new", className: "bg-info/15 text-info", icon: Plus },
  context_changed: {
    label: "Surroundings changed",
    plural: "with changed surroundings",
    className: "bg-context/15 text-context",
    icon: Shuffle,
  },
  unchanged: { label: "Unchanged", plural: "unchanged", className: "bg-success/15 text-success", icon: Check },
}

const STATUS_ORDER: DiffStatus[] = ["missing", "moved", "new", "context_changed", "unchanged"]

const CATEGORY_LABEL: Record<DiffCategory, string> = {
  anchor: "Landmark",
  hazard: "Hazard",
  personal: "Personal item",
}

const DIRECTION_META = {
  left: { icon: ArrowLeft, label: "to the left" },
  right: { icon: ArrowRight, label: "to the right" },
  closer: { icon: ArrowDown, label: "closer" },
  further: { icon: ArrowUp, label: "further away" },
  in_place: { icon: MoveRight, label: "a little" },
}

type Mode = "location" | "sessions" | "live"

const MODES: { value: Mode; label: string; hint: string }[] = [
  { value: "location", label: "Last visit", hint: "Compare a session with the previous visit to the same place." },
  { value: "sessions", label: "Two sessions", hint: "Pick any two sessions of the same place." },
  { value: "live", label: "Live camera", hint: "Compare what the camera sees right now with the last visit." },
]

/** One line of counts for the screen, e.g. "At kitchen: 1 moved, 2 new." */
function summarize(result: DiffResponse): string {
  const parts = STATUS_ORDER.filter((s) => s !== "unchanged" && result.summary[s] > 0).map(
    (s) => `${result.summary[s]} ${STATUS_META[s].plural}`,
  )
  const place = result.location_name
  if (parts.length === 0) return place ? `Nothing changed at ${place}.` : "Nothing changed."
  return place ? `At ${place}: ${parts.join(", ")}.` : `${parts.join(", ")}.`
}

export function DiffPanel() {
  const { data } = useSessions()
  const { active, selectedSessionId } = useSession()
  const { readAloud } = useVoice()
  const canSpeak = useTtsAvailable()
  const announce = useAnnounce()
  const sessions = useMemo(
    () => [...(data?.sessions ?? [])].sort((a, b) => b.started_at - a.started_at),
    [data],
  )
  const locations = useMemo(() => [...new Set(sessions.map((s) => s.location_name))], [sessions])

  const [mode, setMode] = useState<Mode>("location")
  const [current, setCurrent] = useState<string | null>(null)
  const [reference, setReference] = useState<string | null>(null)
  const [location, setLocation] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<DiffResponse | null>(null)

  // Preselect the session being recorded (or the one last opened under
  // Sessions) and its place, so the common case is one press of
  // "Find changes". Re-applied only when that preferred session changes.
  const preferredId = active?.sessionId ?? selectedSessionId ?? sessions[0]?.session_id ?? null
  const preferred = sessions.find((x) => x.session_id === preferredId)
  const appliedFor = useRef<string | null>(null)
  useEffect(() => {
    if (!preferredId || appliedFor.current === preferredId) return
    const place = active?.sessionId === preferredId ? active.locationName : preferred?.location_name
    if (!place) return // wait for the session list
    appliedFor.current = preferredId
    setCurrent(preferredId)
    setLocation(place)
    const earlier = sessions.find(
      (x) =>
        x.location_name === place &&
        x.session_id !== preferredId &&
        (!preferred || x.started_at < preferred.started_at),
    )
    setReference(earlier?.session_id ?? null)
  }, [preferredId, preferred, sessions, active])

  // A new place needs sessions from that place: otherwise "Find changes"
  // would compare a walk elsewhere against this place's last visit.
  function chooseLocation(place: string | null) {
    setLocation(place)
    setError(null)
    if (!place) return
    const atPlace = sessions.filter((x) => x.location_name === place)
    const keepCurrent = atPlace.some((x) => x.session_id === current)
    const newest = keepCurrent ? current : (atPlace[0]?.session_id ?? null)
    setCurrent(newest)
    const newestStart = atPlace.find((x) => x.session_id === newest)?.started_at
    setReference(
      atPlace.find(
        (x) => x.session_id !== newest && (newestStart == null || x.started_at < newestStart),
      )?.session_id ?? null,
    )
  }

  // "Last visit" needs two visits to the place; say so before the press.
  const onlyVisit =
    mode === "location" &&
    !!location &&
    sessions.filter((x) => x.location_name === location).length < 2

  async function run() {
    if (busy || onlyVisit) return
    let request: () => Promise<DiffResponse>
    if (mode === "location") {
      if (!location || !current) return setError("Choose a place and a session to compare.")
      request = () => diffLocation(location, current)
    } else if (mode === "live") {
      if (!location) return setError("Choose the place the camera is in.")
      request = () => diffLive(location, active?.sessionId ?? "")
    } else {
      if (!reference || !current) return setError("Choose both sessions.")
      if (reference === current) return setError("Choose two different sessions.")
      request = () => diffCompare(reference, current)
    }
    setBusy(true)
    setError(null)
    try {
      const res = await request()
      setResult(res)
      // The server's spoken summary puts hazards first and leaves out
      // objects that are only out of view.
      const summary = spokenText(res)
      if (readAloud && canSpeak) speak(summary, { level: "answer" })
      else announce(summary)
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : "The comparison didn't work."
      setError(msg)
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  const modeHint = MODES.find((m) => m.value === mode)?.hint

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="compare-form-title" className="rounded-2xl border border-border bg-card p-5">
        <h3 id="compare-form-title" className="sr-only">
          Choose what to compare
        </h3>
        <div
          role="group"
          aria-label="Compare with"
          className="inline-flex flex-wrap gap-1 rounded-xl border border-border p-1"
        >
          {MODES.map((m) => (
            <button
              key={m.value}
              type="button"
              aria-pressed={mode === m.value}
              onClick={() => {
                setMode(m.value)
                setError(null)
              }}
              className={cn(
                "inline-flex min-h-11 items-center gap-2 rounded-lg px-4 text-base font-semibold transition-colors",
                mode === m.value
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              {m.value === "live" && <Video className="size-4" aria-hidden />}
              {m.label}
            </button>
          ))}
        </div>
        <p className="mt-2 text-base text-muted-foreground">{modeHint}</p>

        <form
          className="mt-4"
          aria-busy={busy}
          onSubmit={(e) => {
            e.preventDefault()
            void run()
          }}
        >
          <div className="grid gap-4 sm:grid-cols-2">
            {mode === "sessions" ? (
              <>
                <SessionField
                  label="Earlier session"
                  sessions={sessions}
                  value={reference}
                  onChange={setReference}
                />
                <SessionField
                  label="Later session"
                  sessions={sessions}
                  value={current}
                  onChange={setCurrent}
                />
              </>
            ) : (
              <>
                <LocationField locations={locations} value={location} onChange={chooseLocation} />
                {mode === "location" && (
                  <SessionField
                    label="Session to check"
                    sessions={sessions.filter((s) => !location || s.location_name === location)}
                    value={current}
                    onChange={setCurrent}
                  />
                )}
              </>
            )}
          </div>

          {error && (
            <p role="alert" className="mt-4 flex items-center gap-2 text-base text-danger">
              <AlertTriangle className="size-5 shrink-0" aria-hidden />
              {error}
            </p>
          )}

          {onlyVisit && (
            <p id="compare-only-visit" className="mt-4 text-base text-muted-foreground">
              This is the only visit to {location} so far, so there is nothing earlier to
              compare it with. Record another visit, or choose Live camera.
            </p>
          )}

          <Button
            type="submit"
            size="lg"
            className="mt-5"
            disabled={busy || onlyVisit}
            focusableWhenDisabled
            aria-describedby={onlyVisit ? "compare-only-visit" : undefined}
          >
            {busy ? (
              <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
            ) : (
              <GitCompareArrows aria-hidden />
            )}
            {busy ? "Comparing…" : "Find changes"}
          </Button>
        </form>
      </section>

      {result ? (
        <DiffResult result={result} />
      ) : sessions.length === 0 ? (
        <EmptyState
          icon={GitCompareArrows}
          title="Nothing to compare yet"
          description="Record at least one walking session. Comparing needs an earlier visit to the same place."
        />
      ) : (
        <EmptyState
          icon={mode === "live" ? Video : GitCompareArrows}
          title="See what changed"
          description="You'll get a list of what is new, missing or moved, written to be read aloud."
        />
      )}
    </div>
  )
}

function DiffResult({ result }: { result: DiffResponse }) {
  const canSpeak = useTtsAvailable()
  const changes = [...result.changes].sort(
    (a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status),
  )
  const notable = changes.filter((c) => c.status !== "unchanged")
  const unchanged = changes.filter((c) => c.status === "unchanged")
  const notInView = result.not_in_view ?? []

  return (
    <section aria-labelledby="diff-result-title" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id="diff-result-title" className="flex items-center gap-2 text-xl font-bold">
          {result.location_name ? (
            <>
              Changes at <span className="text-primary">{result.location_name}</span>
            </>
          ) : (
            "Changes"
          )}
          {result.live && (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-info/15 px-2.5 py-0.5 text-sm font-semibold text-info">
              <Video className="size-4" aria-hidden />
              Live
            </span>
          )}
        </h3>
        {canSpeak && (
          <Button variant="outline" onClick={() => speak(spokenText(result), { level: "answer" })}>
            <Volume2 aria-hidden />
            Read summary aloud
          </Button>
        )}
      </div>

      <p className="text-lg">{summarize(result)}</p>
      {notInView.length > 0 && (
        <p className="-mt-2 text-base text-muted-foreground">
          Out of view right now, so not counted as missing:{" "}
          <span className="capitalize">{notInView.join(", ")}</span>.
        </p>
      )}

      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {STATUS_ORDER.map((key) => {
          const value = result.summary[key]
          const meta = STATUS_META[key]
          return (
            <div
              key={key}
              className={cn(
                "flex flex-col-reverse items-center rounded-xl border border-border p-3 text-center",
                value > 0 ? meta.className : "text-muted-foreground",
              )}
            >
              <dt className="text-sm font-semibold">{meta.label}</dt>
              <dd className="text-3xl font-bold tabular-nums">{value}</dd>
            </div>
          )
        })}
      </dl>

      {notable.length > 0 && (
        <ul className="flex flex-col gap-2" aria-label="Changes">
          {notable.map((c, i) => (
            <ChangeRow key={i} change={c} canSpeak={canSpeak} />
          ))}
        </ul>
      )}

      {unchanged.length > 0 && (
        <details className="rounded-2xl border border-border bg-card p-4">
          <summary className="cursor-pointer text-base font-semibold">
            {unchanged.length} unchanged
          </summary>
          <p className="mt-2 text-base capitalize text-muted-foreground">
            {unchanged.map((c) => c.object).join(", ")}
          </p>
        </details>
      )}
    </section>
  )
}

function ChangeRow({ change, canSpeak }: { change: DiffChange; canSpeak: boolean }) {
  const meta = STATUS_META[change.status]
  const Icon = meta.icon
  const dir = change.direction ? DIRECTION_META[change.direction] : null
  // The server's phrase ("a little to your left") says more than the
  // direction alone; older servers only send the direction.
  const movement = change.status === "moved" ? (change.movement ?? dir?.label) : undefined
  return (
    <li className="flex items-start gap-4 rounded-2xl border border-border bg-card p-4">
      <span
        className={cn("flex size-10 shrink-0 items-center justify-center rounded-xl", meta.className)}
        aria-hidden
      >
        <Icon className="size-5" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-lg font-bold capitalize">{change.object}</span>
          <span className={cn("rounded-full px-2.5 py-0.5 text-sm font-semibold", meta.className)}>
            {meta.label}
          </span>
          <span className="text-sm text-muted-foreground">{CATEGORY_LABEL[change.category]}</span>
        </p>
        <p className="mt-1 text-pretty text-base">{change.note}</p>
        {(movement || change.where) && (
          <p className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
            {movement && (
              <span className="flex items-center gap-1">
                {dir ? <dir.icon className="size-4" aria-hidden /> : null}
                Moved {movement}
              </span>
            )}
            {change.where && (
              <span className="flex items-center gap-1">
                <MapPin className="size-4" aria-hidden />
                Now {change.where.phrase}
              </span>
            )}
          </p>
        )}
      </div>
      {canSpeak && (
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Read aloud: ${change.object}`}
          onClick={() => speak(change.note, { level: "answer" })}
        >
          <Volume2 aria-hidden />
        </Button>
      )}
    </li>
  )
}

function FieldShell({
  label,
  children,
}: {
  label: string
  children: (labelId: string) => React.ReactNode
}) {
  const labelId = useId()
  return (
    <div className="flex flex-col gap-1.5">
      {/* Base UI's Select trigger is a button, so a <label for> would not
          name it; aria-labelledby does. */}
      <span id={labelId} className="text-base font-semibold">
        {label}
      </span>
      {children(labelId)}
    </div>
  )
}

function LocationField({
  locations,
  value,
  onChange,
}: {
  locations: string[]
  value: string | null
  onChange: (v: string | null) => void
}) {
  return (
    <FieldShell label="Place">
      {(labelId) => (
        <Select value={value} onValueChange={(v) => onChange(v as string | null)}>
          <SelectTrigger aria-labelledby={labelId} className="w-full">
            <SelectValue placeholder="Choose a place" />
          </SelectTrigger>
          <SelectContent>
            {locations.map((l) => (
              <SelectItem key={l} value={l}>
                {l}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </FieldShell>
  )
}

function SessionField({
  label,
  sessions,
  value,
  onChange,
}: {
  label: string
  sessions: SessionSummary[]
  value: string | null
  onChange: (v: string | null) => void
}) {
  const items = sessions.map((s) => ({
    value: s.session_id,
    label: `${s.location_name} · ${formatDateTime(s.started_at)}`,
  }))
  return (
    <FieldShell label={label}>
      {(labelId) => (
        <Select items={items} value={value} onValueChange={(v) => onChange(v as string | null)}>
          <SelectTrigger aria-labelledby={labelId} className="w-full">
            <SelectValue placeholder="Choose a session" />
          </SelectTrigger>
          <SelectContent>
            {items.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </FieldShell>
  )
}
