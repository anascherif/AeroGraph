"use client"

import { AlertTriangle, ArrowRight, Clock, Loader2, MapPin, ScanSearch } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { ApiError, visualSearch } from "@/lib/aerograph/client"
import { formatDateTime } from "@/lib/aerograph/format"
import { useHealth, useSessions } from "@/lib/aerograph/hooks"
import { useDashboardNav } from "@/lib/aerograph/nav-context"
import { useSession } from "@/lib/aerograph/session-context"
import type { VisualSearchResponse, VisualSearchResult } from "@/lib/aerograph/types"
import { EmptyState } from "./empty-state"

/**
 * Plain-language strength for a cosine distance from the memory store.
 * Text-to-image similarity from CLIP rarely goes above ~0.35, so the cut-offs
 * sit much lower than for text-to-text matching.
 */
function matchStrength(distance: number | null): { label: string; className: string } {
  const similarity = distance == null ? 0 : 1 - distance
  if (similarity >= 0.28) return { label: "Strong match", className: "bg-success/15 text-success" }
  if (similarity >= 0.22) return { label: "Good match", className: "bg-primary/15 text-primary" }
  return { label: "Possible match", className: "bg-secondary text-foreground" }
}

export function SearchPanel() {
  const { health } = useHealth()
  const { data: sessionsData } = useSessions()
  const { setSelectedSessionId } = useSession()
  const { goTo } = useDashboardNav()
  const announce = useAnnounce()
  const [query, setQuery] = useState("")
  const [location, setLocation] = useState("")
  const [nResults, setNResults] = useState(6)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<VisualSearchResponse | null>(null)

  const knownSessions = new Set((sessionsData?.sessions ?? []).map((s) => s.session_id))

  async function run() {
    const q = query.trim()
    if (!q || busy) return
    setBusy(true)
    setError(null)
    try {
      const res = await visualSearch(q, {
        location_name: location.trim() || undefined,
        n_results: nResults,
      })
      setResult(res)
      const n = res.results.length
      announce(n ? `${n} moment${n === 1 ? "" : "s"} found.` : "No matching moments.")
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : "Search failed."
      // The error panel below is an alert, so screen readers hear it once.
      setError(msg)
    } finally {
      setBusy(false)
    }
  }

  function openSession(r: VisualSearchResult) {
    setSelectedSessionId(r.metadata.session_id)
    goTo("sessions")
  }

  // "ready", or the reason scene search can't run yet.
  const searchStatus = health?.visual_search_status ?? "ready"
  const loading = searchStatus.includes("loading")

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="search-form-title" className="rounded-2xl border border-border bg-card p-5">
        <h3 id="search-form-title" className="sr-only">
          Search
        </h3>
        <form
          aria-busy={busy}
          onSubmit={(e) => {
            e.preventDefault()
            void run()
          }}
        >
          <Label htmlFor="visual-query" className="mb-2 block text-base font-semibold">
            Describe what you remember
          </Label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input
              id="visual-query"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="A cluttered desk with a mug"
              autoComplete="off"
              readOnly={busy}
              className="flex-1"
            />
            <Button type="submit" disabled={busy || !query.trim()} focusableWhenDisabled>
              {busy ? (
                <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
              ) : (
                <ScanSearch aria-hidden />
              )}
              Search
            </Button>
          </div>

          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="search-location">Only this place (optional)</Label>
              <Input
                id="search-location"
                value={location}
                onChange={(e) => setLocation(e.target.value)}
                placeholder="Any place"
                autoComplete="off"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="n-results">Show up to {nResults} moments</Label>
              <input
                id="n-results"
                type="range"
                min={1}
                max={20}
                value={nResults}
                onChange={(e) => setNResults(Number(e.target.value))}
                aria-valuetext={`${nResults} moments`}
                className="mt-3 h-6 accent-[var(--primary)]"
              />
            </div>
          </div>
        </form>

        {health && searchStatus !== "ready" && (
          <p className="mt-4 flex items-start gap-2 rounded-xl bg-warning/15 p-3 text-base text-foreground">
            <AlertTriangle className="mt-0.5 size-5 shrink-0 text-warning" aria-hidden />
            {loading
              ? "The scene matcher is still loading on the server. Try again in a minute."
              : `Scene search is not available on this server (${searchStatus}).`}
          </p>
        )}
      </section>

      {error ? (
        <EmptyState
          icon={AlertTriangle}
          tone="error"
          title="Search didn't work"
          description={error}
          action={<Button onClick={() => void run()}>Try again</Button>}
        />
      ) : !result ? (
        <EmptyState
          icon={ScanSearch}
          title="Find a past moment"
          description="Search every session by what a place looked like, for example “keys on a wooden shelf”."
          action={
            <Button variant="outline" onClick={() => document.getElementById("visual-query")?.focus()}>
              Start typing
            </Button>
          }
        />
      ) : result.results.length === 0 ? (
        <EmptyState
          icon={ScanSearch}
          title="No matching moments"
          description={
            result.error
              ? result.error
              : `Nothing looked like “${result.query}”. Try fewer or broader words.`
          }
        />
      ) : (
        <section aria-labelledby="search-results-title" className="flex flex-col gap-3">
          <h3 id="search-results-title" className="text-lg font-bold">
            {result.results.length} moment{result.results.length === 1 ? "" : "s"} like “
            {result.query}”
          </h3>
          <ul className="grid gap-3 sm:grid-cols-2">
            {result.results.map((r) => {
              const objects = r.metadata.objects
                ? r.metadata.objects.split(",").map((o) => o.trim()).filter(Boolean)
                : []
              const strength = matchStrength(r.distance)
              const canOpen = knownSessions.has(r.metadata.session_id)
              return (
                <li
                  key={r.id}
                  className="flex flex-col gap-3 rounded-2xl border border-border bg-card p-5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="flex items-center gap-1.5 text-lg font-bold">
                      <MapPin className="size-5 text-primary" aria-hidden />
                      {r.metadata.location_name}
                    </p>
                    <span className={`rounded-full px-2.5 py-0.5 text-sm font-semibold ${strength.className}`}>
                      {strength.label}
                    </span>
                  </div>
                  <p className="flex items-center gap-1.5 text-base text-muted-foreground">
                    <Clock className="size-4" aria-hidden />
                    {formatDateTime(r.metadata.timestamp)}
                  </p>
                  <p className="text-base">
                    {objects.length ? (
                      <>
                        <span className="text-muted-foreground">Seen: </span>
                        <span className="capitalize">{objects.join(", ")}</span>
                      </>
                    ) : (
                      <span className="text-muted-foreground">No objects noted</span>
                    )}
                  </p>
                  {canOpen && (
                    <Button
                      variant="outline"
                      size="sm"
                      className="mt-auto self-start"
                      onClick={() => openSession(r)}
                    >
                      Open session
                      <span className="sr-only">
                        {" "}
                        at {r.metadata.location_name}, {formatDateTime(r.metadata.timestamp)}
                      </span>
                      <ArrowRight aria-hidden />
                    </Button>
                  )}
                </li>
              )
            })}
          </ul>
        </section>
      )}
    </div>
  )
}
