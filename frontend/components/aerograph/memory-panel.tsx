"use client"

import { AlertTriangle, Brain, KeyRound, MapPin } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import { useAnnounce } from "@/lib/aerograph/announcer"
import {
  ApiError,
  forgetMemoryObject,
  forgetPersonalItem,
  renameMemoryObject,
} from "@/lib/aerograph/client"
import { relativeTime } from "@/lib/aerograph/format"
import { useMemoryObjects, useMemoryPlaces, usePersonalItems } from "@/lib/aerograph/hooks"
import type { MemoryObject } from "@/lib/aerograph/types"
import { cn } from "@/lib/utils"
import { EmptyState } from "./empty-state"

function errorText(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback
}

export function MemoryPanel() {
  const places = useMemoryPlaces()
  const [chosen, setChosen] = useState<string | null>(null)
  const list = places.data?.places ?? []
  const place = chosen && list.some((p) => p.name === chosen) ? chosen : (list[0]?.name ?? null)

  if (places.isLoading) {
    return <Skeleton className="h-64 w-full rounded-2xl" aria-busy="true" aria-label="Loading the memory" />
  }
  if (places.error) {
    return (
      <EmptyState
        icon={AlertTriangle}
        tone="error"
        title="Couldn't load the memory"
        description={places.error.message ?? "The server returned an error."}
        action={<Button onClick={() => void places.mutate()}>Try again</Button>}
      />
    )
  }

  return (
    <div className="flex flex-col gap-10">
      {list.length === 0 ? (
        <EmptyState
          icon={Brain}
          title="Nothing remembered yet"
          description="Walk around with the phone. AeroGraph remembers the things it sees in each place, and where they usually are."
        />
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <nav aria-label="Places">
            <ul className="flex flex-col gap-2">
              {list.map((p) => (
                <li key={p.name}>
                  <button
                    type="button"
                    aria-pressed={p.name === place}
                    onClick={() => setChosen(p.name)}
                    className={cn(
                      "flex w-full items-center gap-3 rounded-2xl border-2 border-border bg-card px-4 py-3 text-left text-lg outline-none focus-visible:ring-4 focus-visible:ring-ring",
                      p.name === place && "border-primary",
                    )}
                  >
                    <MapPin className="size-5 shrink-0" aria-hidden />
                    <span className="flex-1 font-semibold">{p.name}</span>
                    <span className="text-muted-foreground">{p.objects} things</span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>
          {place && <PlaceObjects place={place} onChanged={() => void places.mutate()} />}
        </div>
      )}
      <PersonalItems />
    </div>
  )
}

function PlaceObjects({ place, onChanged }: { place: string; onChanged: () => void }) {
  const { data, error, isLoading, mutate } = useMemoryObjects(place)
  const objects = data?.objects ?? []

  return (
    <section aria-labelledby="memory-place-title" className="flex flex-col gap-4">
      <h3 id="memory-place-title" className="text-xl font-bold">
        Things in {place}
      </h3>
      {isLoading && <Skeleton className="h-40 w-full rounded-2xl" />}
      {error && (
        <p role="alert" className="text-danger">
          {errorText(error, "Couldn't load the things in this place.")}
        </p>
      )}
      {!isLoading && !error && objects.length === 0 && (
        <p className="text-muted-foreground">Nothing is remembered here any more.</p>
      )}
      <ul className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {objects.map((o) => (
          <li key={o.id}>
            <ObjectCard
              object={o}
              onChanged={() => {
                void mutate()
                onChanged()
              }}
            />
          </li>
        ))}
      </ul>
    </section>
  )
}

function ObjectCard({ object, onChanged }: { object: MemoryObject; onChanged: () => void }) {
  const announce = useAnnounce()
  const [name, setName] = useState(object.name ?? "")
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [problem, setProblem] = useState("")
  const inputId = `memory-name-${object.id}`
  const title = object.name ? `${object.name} (${object.label})` : object.label

  async function save() {
    setBusy(true)
    setProblem("")
    try {
      const saved = await renameMemoryObject(object.id, name)
      announce(saved.name ? `Named ${object.label} “${saved.name}”.` : `Removed the name of ${object.label}.`)
      onChanged()
    } catch (err) {
      setProblem(errorText(err, "Couldn't save the name."))
    } finally {
      setBusy(false)
    }
  }

  async function forget() {
    setBusy(true)
    setProblem("")
    try {
      await forgetMemoryObject(object.id)
      announce(`Forgot ${title}.`)
      onChanged()
    } catch (err) {
      setProblem(errorText(err, "Couldn't forget it."))
      setBusy(false)
    }
  }

  return (
    <article className="flex flex-col gap-3 rounded-2xl border-2 border-border bg-card p-4" aria-label={title}>
      <h4 className="text-lg font-semibold">{title}</h4>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-base">
        <dt className="text-muted-foreground">Usually</dt>
        <dd>{object.usual_anchor ?? "not known yet"}</dd>
        <dt className="text-muted-foreground">Last seen</dt>
        <dd>
          {relativeTime(object.last_seen)}
          {object.last_where ? `, ${object.last_where}` : ""}
        </dd>
      </dl>
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          void save()
        }}
      >
        <label htmlFor={inputId} className="flex min-w-40 flex-1 flex-col gap-1 text-base">
          Name it
          <Input
            id={inputId}
            value={name}
            maxLength={40}
            placeholder="for example: blue mug"
            onChange={(e) => setName(e.target.value)}
            autoComplete="off"
          />
        </label>
        <Button type="submit" disabled={busy || name.trim() === (object.name ?? "")}>
          Save name<span className="sr-only"> for {object.label}</span>
        </Button>
      </form>
      {confirming ? (
        <div className="flex flex-wrap gap-2" role="group" aria-label={`Forget ${title}?`}>
          <Button variant="destructive" disabled={busy} onClick={() => void forget()}>
            Yes, forget {title}
          </Button>
          <Button variant="outline" onClick={() => setConfirming(false)}>
            Keep it
          </Button>
        </div>
      ) : (
        <Button variant="outline" onClick={() => setConfirming(true)}>
          Forget<span className="sr-only"> {title}</span>
        </Button>
      )}
      {problem && (
        <p role="alert" className="text-danger">
          {problem}
        </p>
      )}
    </article>
  )
}

function PersonalItems() {
  const { data, error, mutate } = usePersonalItems()
  const announce = useAnnounce()
  const [problem, setProblem] = useState("")
  const items = data?.items ?? []

  async function forget(name: string) {
    setProblem("")
    try {
      await forgetPersonalItem(name)
      announce(`Forgot your ${name}.`)
      void mutate()
    } catch (err) {
      setProblem(errorText(err, "Couldn't forget it."))
    }
  }

  return (
    <section aria-labelledby="personal-title" className="flex flex-col gap-4">
      <h3 id="personal-title" className="text-xl font-bold">
        Taught by name
      </h3>
      <p className="text-muted-foreground">
        Things taught on the phone by holding them up and saying “remember this as my keys”.
      </p>
      {error && (
        <p role="alert" className="text-danger">
          {errorText(error, "Couldn't load the taught things.")}
        </p>
      )}
      {!error && items.length === 0 && <p className="text-muted-foreground">Nothing taught yet.</p>}
      <ul className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {items.map((item) => (
          <li
            key={item.name}
            className="flex flex-wrap items-center gap-3 rounded-2xl border-2 border-border bg-card p-4"
          >
            <KeyRound className="size-5 shrink-0" aria-hidden />
            <div className="flex-1">
              <p className="text-lg font-semibold">Your {item.name}</p>
              <p className="text-base text-muted-foreground">
                {item.last_seen === null
                  ? "Not seen since it was taught"
                  : `Seen ${relativeTime(item.last_seen)}${item.last_where ? `, ${item.last_where}` : ""}`}
              </p>
            </div>
            <Button variant="outline" onClick={() => void forget(item.name)}>
              Forget<span className="sr-only"> your {item.name}</span>
            </Button>
          </li>
        ))}
      </ul>
      {problem && (
        <p role="alert" className="text-danger">
          {problem}
        </p>
      )}
    </section>
  )
}
