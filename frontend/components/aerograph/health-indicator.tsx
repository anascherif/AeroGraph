"use client"

import { AlertTriangle, CircleCheck, CircleDashed, Server } from "lucide-react"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useHealth } from "@/lib/aerograph/hooks"
import type { Health } from "@/lib/aerograph/types"
import { cn } from "@/lib/utils"
import { TONE_CLASSES, type Tone } from "./status-pills"

interface Item {
  key: keyof Health
  label: string
  hint: string
  /** Wording when the flag is false. */
  off: string
}

const GROUPS: { title: string; items: Item[] }[] = [
  {
    title: "Seeing and remembering",
    items: [
      { key: "yolo_loaded", label: "Object detector", hint: "Recognises things in view", off: "Not loaded" },
      { key: "chroma_ready", label: "Memory store", hint: "Keeps past scenes", off: "Not ready" },
      {
        key: "clip_loaded",
        label: "Scene search",
        hint: "Loads on the first search, which can take about two minutes",
        off: "Loads on first use",
      },
      { key: "spatial_graph_ready", label: "Spatial map", hint: "Where things are relative to each other", off: "Not ready" },
      { key: "camera_streaming", label: "Camera", hint: "Runs while a session is open", off: "Off" },
    ],
  },
  {
    title: "Safety",
    items: [
      { key: "safety_monitor_ready", label: "Fall and distress monitor", hint: "Watches for falls and calls for help", off: "Unavailable" },
      { key: "notifier_bus_ready", label: "Alert sender", hint: "Sends alerts to your contacts", off: "Unavailable" },
    ],
  },
  {
    title: "How contacts are alerted",
    items: [
      { key: "telegram_enabled", label: "Telegram", hint: "Message to family on Telegram", off: "Not set up" },
      { key: "whatsapp_enabled", label: "WhatsApp", hint: "Message to family on WhatsApp", off: "Not set up" },
      { key: "twilio_enabled", label: "Phone call", hint: "Automated voice call", off: "Not set up" },
    ],
  },
]

export function HealthIndicator() {
  const { health, isLoading, reachable } = useHealth()

  // Check loading first: before the first response there is no data, which
  // would otherwise read as "offline" on every page load.
  const state: "loading" | "online" | "offline" =
    isLoading && !health ? "loading" : reachable ? "online" : "offline"
  const tone: Tone = state === "online" ? "ok" : state === "loading" ? "warn" : "bad"
  const text = state === "online" ? "Online" : state === "loading" ? "Checking…" : "Offline"

  return (
    <Popover>
      <PopoverTrigger
        className={cn(
          "inline-flex min-h-9 items-center gap-2 rounded-full border bg-card px-3 text-sm transition-colors hover:bg-accent",
          TONE_CLASSES[tone].pill,
        )}
        aria-label={`Backend ${text}. Show details`}
      >
        <Server className="size-4 shrink-0" aria-hidden />
        <span className="text-muted-foreground">Backend</span>
        <span className="font-semibold text-foreground">{text}</span>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80" aria-labelledby="health-title">
        <h2 id="health-title" className="text-base font-bold">
          Backend status
        </h2>
        {state === "offline" ? (
          <div className="flex items-start gap-2 rounded-lg bg-danger/15 p-3 text-sm text-foreground">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-danger" aria-hidden />
            <p>
              Can&apos;t reach the AeroGraph server. Check that it is running and that the
              address under Connection settings is right.
            </p>
          </div>
        ) : state === "loading" ? (
          <p className="text-sm text-muted-foreground">Checking the server…</p>
        ) : (
          GROUPS.map((group) => (
            <section key={group.title} aria-label={group.title} className="flex flex-col gap-1">
              <h3 className="text-sm font-semibold text-muted-foreground">{group.title}</h3>
              <ul className="flex flex-col">
                {group.items.map(({ key, label, hint, off }) => {
                  const ok = Boolean(health?.[key])
                  return (
                    <li key={key} className="flex items-start justify-between gap-3 py-1.5">
                      <span className="flex flex-col">
                        <span className="font-medium">{label}</span>
                        <span className="text-sm text-muted-foreground">{hint}</span>
                      </span>
                      <span
                        className={cn(
                          "flex shrink-0 items-center gap-1 text-sm font-semibold",
                          ok ? "text-success" : "text-muted-foreground",
                        )}
                      >
                        {ok ? (
                          <CircleCheck className="size-4" aria-hidden />
                        ) : (
                          <CircleDashed className="size-4" aria-hidden />
                        )}
                        {ok ? "Ready" : off}
                      </span>
                    </li>
                  )
                })}
              </ul>
            </section>
          ))
        )}
      </PopoverContent>
    </Popover>
  )
}
