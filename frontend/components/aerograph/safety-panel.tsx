"use client"

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react"
import {
  CircleCheck,
  History,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  UserPlus,
  Zap,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { cn } from "@/lib/utils"
import {
  ApiError,
  createSafetyContact,
  deleteSafetyContact,
  getSafetyContacts,
  getSafetyIncidents,
} from "@/lib/aerograph/client"
import { useAnnounce } from "@/lib/aerograph/announcer"
import { formatDateTime, relativeTime } from "@/lib/aerograph/format"
import { useHealth } from "@/lib/aerograph/hooks"
import {
  outcomeLabel,
  outcomeTone,
  type SafetyIncidentRecord,
} from "@/lib/aerograph/safety-events"
import {
  SafetyProvider,
  useCountdown,
  useOptionalSafety,
  useSafety,
  type SafetyContextValue,
} from "@/lib/aerograph/safety-provider"
import type { SafetyChannel, SafetyContact } from "@/lib/aerograph/types"
import { EmptyState } from "./empty-state"

function errorMessage(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message
  return String(e)
}

/** Card title as an h3, under the panel's h2. */
function CardHeading({ children, className }: { children: React.ReactNode; className?: string }) {
  return <h3 className={cn("text-lg font-bold leading-snug", className)}>{children}</h3>
}

function Spinner({ label }: { label: string }) {
  return (
    <Loader2
      className="mx-auto size-6 animate-spin text-muted-foreground motion-reduce:animate-none"
      role="img"
      aria-label={label}
    />
  )
}

// ---------------------------------------------------------------------------
// Status
// ---------------------------------------------------------------------------
const STATE_COPY: Record<
  SafetyContextValue["state"],
  { title: string; description: string; tone: "good" | "warn" | "bad" | "muted" }
> = {
  monitoring: {
    title: "Watching for falls",
    description:
      "If a fall is detected, you will be asked “Are you okay?” before anyone is contacted.",
    tone: "good",
  },
  confirming: {
    title: "Asking if you're okay",
    description: "Waiting for “I'm okay” or a button press before alerting contacts.",
    tone: "warn",
  },
  escalating: {
    title: "Alerting contacts",
    description: "Messages are being sent to your emergency contacts.",
    tone: "bad",
  },
  cooldown: {
    title: "Resting after an alert",
    description: "Detection pauses briefly after every check, then re-arms on its own.",
    tone: "muted",
  },
  disabled: {
    title: "Not running",
    description: "The safety monitor did not start. Check the backend log.",
    tone: "bad",
  },
  unknown: {
    title: "Status unknown",
    description: "The AeroGraph backend cannot be reached right now.",
    tone: "muted",
  },
}

const TONE_CLASS = {
  good: "text-success",
  warn: "text-warning",
  bad: "text-danger",
  muted: "text-muted-foreground",
} as const

function StatusTab() {
  const safety = useSafety()
  const { health } = useHealth()
  const { state, status, live, reachable, deadline, connection } = safety
  const seconds = useCountdown(deadline)
  const copy = STATE_COPY[state]
  const [busy, setBusy] = useState<"" | "test" | "okay">("")
  const [message, setMessage] = useState("")
  const announce = useAnnounce()

  const report = (text: string) => {
    setMessage(text)
    announce(text)
  }

  const run = async (kind: "test" | "okay") => {
    setBusy(kind)
    setMessage("")
    try {
      if (kind === "test") {
        await safety.triggerTest()
        setMessage("Test started. Answer within the countdown to cancel it.")
      } else {
        const cancelled = await safety.sayOkay()
        report(cancelled ? "Alert cancelled." : "There was nothing to cancel.")
      }
    } catch (e) {
      report(errorMessage(e))
    } finally {
      setBusy("")
    }
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-2">
            <CardHeading>Safety monitor</CardHeading>
            <span
              className={cn(
                "text-sm",
                live ? "text-success" : reachable ? "text-muted-foreground" : "text-danger",
              )}
            >
              {live
                ? "Live"
                : connection === "unauthorized"
                  ? "Access denied"
                  : connection === "unavailable"
                    ? "Safety monitor not running"
                    : reachable
                    ? "Updating every 2 s"
                    : "Offline"}
            </span>
          </div>
          <CardDescription>
            Detects a likely fall from the body camera and checks in before alerting family.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {/* Not a live region: the safety banner announces checks. */}
          <div>
            <p className={cn("text-2xl font-bold", TONE_CLASS[copy.tone])}>
              {state === "monitoring" ? (
                <ShieldCheck className="mr-2 inline size-6 align-[-4px]" aria-hidden />
              ) : (
                <ShieldAlert className="mr-2 inline size-6 align-[-4px]" aria-hidden />
              )}
              {copy.title}
            </p>
            <p className="mt-1 text-sm text-muted-foreground">{copy.description}</p>
          </div>

          {state === "confirming" && seconds !== null && (
            <p className="text-sm">
              Contacts will be alerted in <strong>{seconds} s</strong> unless you answer.
            </p>
          )}
          {state === "cooldown" && status && status.cooldown_remaining_s > 0 && (
            <p className="text-sm">
              Re-arms in <strong>{Math.ceil(status.cooldown_remaining_s)} s</strong>.
            </p>
          )}
          {health && !health.camera_streaming && state === "monitoring" && (
            <p className="rounded-md border border-warning/50 bg-warning/10 px-3 py-2 text-sm">
              The live camera is not streaming, so fall detection is paused. Start a session
              and open the live view to resume it.
            </p>
          )}

          {status && (
            <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
              <dt className="text-muted-foreground">Location</dt>
              <dd>{status.location_name || "No active session"}</dd>
              <dt className="text-muted-foreground">Moving in the last minute</dt>
              <dd>{status.was_moving_recently ? "Yes" : "No"}</dd>
              <dt className="text-muted-foreground">Fall signals</dt>
              <dd>
                {status.candidate_active
                  ? `Holding for ${Math.round(status.candidate_seconds)} s`
                  : "None"}
              </dd>
              <dt className="text-muted-foreground">In this state since</dt>
              <dd>{relativeTime(status.state_since)}</dd>
            </dl>
          )}
        </CardContent>
      </Card>

      <div className="space-y-4">
        <Card>
          <CardHeader>
            <CardHeading>Try it</CardHeading>
            <CardDescription>
              Runs the real check without waiting for a fall. If nobody answers, contacts get a
              message clearly marked as a test.
            </CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <Button
              onClick={() => run("test")}
              disabled={busy !== "" || state !== "monitoring"}
              className="w-full"
            >
              {busy === "test" ? (
                <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
              ) : (
                <Zap className="size-4" aria-hidden />
              )}
              Run a test alert
            </Button>
            <Button
              onClick={() => run("okay")}
              disabled={busy !== "" || state !== "confirming"}
              variant="outline"
              className="w-full"
            >
              <CircleCheck className="size-4" aria-hidden />
              I&apos;m okay
            </Button>
            <p className="min-h-5 text-sm text-muted-foreground">
              {message}
            </p>
          </CardContent>
        </Card>
        <ChannelsCard />
      </div>
    </div>
  )
}

function ChannelsCard() {
  const { health, reachable } = useHealth()
  const channels = [
    {
      name: "Telegram",
      ready: health?.telegram_enabled,
      hint: "Free. Set TELEGRAM_BOT_TOKEN in .env; each contact presses Start in a chat with the bot once.",
    },
    {
      name: "WhatsApp",
      ready: health?.whatsapp_enabled,
      hint: "Free. Run the bridge in notifier-whatsapp/ and set WHATSAPP_BRIDGE_SECRET on both sides.",
    },
    {
      name: "Phone call (Twilio)",
      ready: health?.twilio_enabled,
      hint: "Optional and paid. Not needed for alerts; not available for Tunisian numbers.",
    },
  ]
  return (
    <Card>
      <CardHeader>
        <CardHeading>Alert channels</CardHeading>
        <CardDescription>
          An alert only counts as sent when at least one message is delivered.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="space-y-2">
          {channels.map((ch) => (
            <li
              key={ch.name}
              className="flex items-start justify-between gap-3 rounded-md border px-3 py-2"
            >
              <div className="flex flex-col">
                <span className="font-medium">{ch.name}</span>
                <span className="text-xs text-muted-foreground">{ch.hint}</span>
              </div>
              <span
                className={cn(
                  "shrink-0 text-xs font-semibold",
                  !reachable || ch.ready === undefined
                    ? "text-muted-foreground"
                    : ch.ready
                      ? "text-success"
                      : "text-muted-foreground",
                )}
              >
                {!reachable || ch.ready === undefined ? "Unknown" : ch.ready ? "Set up" : "Not set up"}
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Contacts
// ---------------------------------------------------------------------------
const CHANNEL_OPTIONS: { id: SafetyChannel; label: string; hint: string }[] = [
  { id: "telegram", label: "Telegram", hint: "Needs their Telegram chat id" },
  { id: "whatsapp", label: "WhatsApp", hint: "Needs their phone number" },
  { id: "call", label: "Phone call (Twilio, paid)", hint: "Optional; needs their phone number" },
]

const CHANNEL_NAMES: Record<SafetyChannel, string> = {
  telegram: "Telegram",
  whatsapp: "WhatsApp",
  call: "Phone call",
}

function validateContact(
  name: string,
  phone: string,
  telegramId: string,
  channels: Set<SafetyChannel>,
): string {
  if (!name.trim()) return "Enter a name."
  if (channels.size === 0) return "Choose at least one way to reach this person."
  if (channels.has("telegram") && !/^-?\d{1,20}$/.test(telegramId.trim())) {
    return "Telegram needs the contact's numeric chat id."
  }
  if ((channels.has("whatsapp") || channels.has("call")) && !phone.trim()) {
    return "WhatsApp and phone calls need a phone number."
  }
  if (phone.trim()) {
    const digits = phone.replace(/\D/g, "").length
    if (!/^\+?[\d\s\-().]+$/.test(phone.trim()) || digits < 5 || digits > 15) {
      return "Enter the phone number with country code, e.g. +216 12 345 678."
    }
  }
  return ""
}

function ContactsTab() {
  const [contacts, setContacts] = useState<SafetyContact[]>([])
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState("")
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null)
  const announce = useAnnounce()
  const listRef = useRef<HTMLDivElement>(null)
  // Where keyboard focus goes once the list re-renders: the remove button of
  // a contact, or the name field when the last contact is gone. Without
  // this, focus falls back to the page body when the pressed button unmounts.
  const focusNext = useRef<{ contactId: string } | "name-field" | null>(null)

  const [name, setName] = useState("")
  const [phone, setPhone] = useState("")
  const [telegramId, setTelegramId] = useState("")
  const [channels, setChannels] = useState<Set<SafetyChannel>>(new Set())
  const [formError, setFormError] = useState("")
  const [saving, setSaving] = useState(false)
  const formId = useId()

  const load = useCallback(async () => {
    setLoading(true)
    setListError("")
    try {
      setContacts(await getSafetyContacts())
    } catch (e) {
      setListError(errorMessage(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const toggleChannel = (ch: SafetyChannel) => {
    setChannels((prev) => {
      const next = new Set(prev)
      if (next.has(ch)) next.delete(ch)
      else next.add(ch)
      return next
    })
  }

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const problem = validateContact(name, phone, telegramId, channels)
    setFormError(problem)
    if (problem) return
    setSaving(true)
    try {
      const created = await createSafetyContact({
        name: name.trim(),
        phone: phone.trim(),
        telegram_user_id: telegramId.trim(),
        telegram_username: "",
        channels: CHANNEL_OPTIONS.map((o) => o.id).filter((id) => channels.has(id)),
        notes: "",
      })
      setContacts((prev) => [...prev, created])
      setName("")
      setPhone("")
      setTelegramId("")
      setChannels(new Set())
    } catch (err) {
      setFormError(errorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  const onDelete = async (contact: SafetyContact) => {
    const index = contacts.findIndex((c) => c.id === contact.id)
    try {
      await deleteSafetyContact(contact.id)
      const rest = contacts.filter((c) => c.id !== contact.id)
      setContacts(rest)
      const neighbour = rest[Math.min(index, rest.length - 1)]
      focusNext.current = neighbour ? { contactId: neighbour.id } : "name-field"
      announce(`Removed ${contact.name}.`)
    } catch (e) {
      setListError(errorMessage(e))
      focusNext.current = { contactId: contact.id }
    } finally {
      setConfirmingDelete(null)
    }
  }

  const keep = (id: string) => {
    focusNext.current = { contactId: id }
    setConfirmingDelete(null)
  }

  useEffect(() => {
    const target = focusNext.current
    if (!target || confirmingDelete) return
    focusNext.current = null
    if (target === "name-field") {
      document.getElementById(`${formId}-name`)?.focus()
    } else {
      listRef.current
        ?.querySelector<HTMLElement>(`[data-remove-contact="${CSS.escape(target.contactId)}"]`)
        ?.focus()
    }
  }, [contacts, confirmingDelete, formId])

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader>
          <CardHeading>Emergency contacts</CardHeading>
          <CardDescription>
            These people are messaged if you do not answer a safety check, or ask for help.
          </CardDescription>
        </CardHeader>
        <CardContent ref={listRef} className="space-y-3">
          {loading ? (
            <Spinner label="Loading contacts" />
          ) : contacts.length === 0 && !listError ? (
            <EmptyState
              icon={UserPlus}
              title="No contacts yet"
              level={4}
              compact
              description="Until you add one, an alert cannot reach anybody."
            />
          ) : (
            <ul className="space-y-2">
              {contacts.map((c) => (
                <li key={c.id} className="rounded-md border px-3 py-2 text-sm">
                  <div className="flex items-start justify-between gap-2">
                    <div className="space-y-1">
                      <p className="font-medium">{c.name}</p>
                      <p className="text-muted-foreground">
                        {[c.phone, c.telegram_user_id && `Telegram ${c.telegram_user_id}`]
                          .filter(Boolean)
                          .join(" · ") || "No contact details"}
                      </p>
                      <div className="flex flex-wrap gap-1">
                        {c.channels.map((ch) => (
                          <Badge key={ch} variant="secondary">
                            {CHANNEL_NAMES[ch] ?? ch}
                          </Badge>
                        ))}
                      </div>
                    </div>
                    {confirmingDelete === c.id ? (
                      <div className="flex shrink-0 items-center gap-1">
                        <Button
                          variant="destructive"
                          size="sm"
                          onClick={() => void onDelete(c)}
                          autoFocus
                        >
                          Remove {c.name}
                        </Button>
                        <Button variant="ghost" size="sm" onClick={() => keep(c.id)}>
                          Keep
                        </Button>
                      </div>
                    ) : (
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={() => setConfirmingDelete(c.id)}
                        aria-label={`Remove ${c.name}`}
                        data-remove-contact={c.id}
                      >
                        <Trash2 className="size-4 text-danger" aria-hidden />
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {listError && (
            <p role="alert" className="text-sm text-danger">
              {listError}{" "}
              <Button variant="link" size="sm" onClick={() => void load()}>
                Try again
              </Button>
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardHeading>Add a contact</CardHeading>
          <CardDescription>Choose how to reach them, then fill in what that needs.</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={onSubmit} noValidate className="grid gap-3" aria-describedby={`${formId}-error`}>
            <div className="grid gap-1.5">
              <Label htmlFor={`${formId}-name`}>Name</Label>
              <Input
                id={`${formId}-name`}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Mom"
                autoComplete="off"
                maxLength={128}
              />
            </div>
            <fieldset className="grid gap-2">
              <legend className="mb-1 text-sm font-medium">Alert by</legend>
              {CHANNEL_OPTIONS.map((opt) => (
                <label
                  key={opt.id}
                  className="flex cursor-pointer items-center gap-3 rounded-md border px-3 py-2 text-sm hover:bg-accent"
                >
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={channels.has(opt.id)}
                    onChange={() => toggleChannel(opt.id)}
                  />
                  <span className="flex flex-col">
                    <span>{opt.label}</span>
                    <span className="text-xs text-muted-foreground">{opt.hint}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <div className="grid gap-1.5">
              <Label htmlFor={`${formId}-phone`}>Phone number (WhatsApp, calls)</Label>
              <Input
                id={`${formId}-phone`}
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                placeholder="+216 12 345 678"
                inputMode="tel"
                autoComplete="off"
                maxLength={24}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor={`${formId}-telegram`}>Telegram chat id</Label>
              <Input
                id={`${formId}-telegram`}
                value={telegramId}
                onChange={(e) => setTelegramId(e.target.value)}
                placeholder="123456789"
                inputMode="numeric"
                autoComplete="off"
                aria-describedby={`${formId}-telegram-hint`}
                maxLength={24}
              />
              <p id={`${formId}-telegram-hint`} className="text-xs text-muted-foreground">
                The contact presses Start in a chat with your bot, then gets their numeric id
                from a bot such as @userinfobot.
              </p>
            </div>
            <p id={`${formId}-error`} role="alert" className="min-h-5 text-sm text-danger">
              {formError}
            </p>
            <Button type="submit" disabled={saving}>
              {saving ? (
                <Loader2 className="size-4 animate-spin motion-reduce:animate-none" aria-hidden />
              ) : (
                <Plus className="size-4" aria-hidden />
              )}
              Add contact
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Incidents
// ---------------------------------------------------------------------------
function channelSummary(inc: SafetyIncidentRecord): string {
  if (!inc.channels) return ""
  return Object.entries(inc.channels)
    .filter(([, c]) => c.sent + c.failed > 0)
    .map(([name, c]) => `${name}: ${c.sent} sent${c.failed ? `, ${c.failed} failed` : ""}`)
    .join(" · ")
}

function IncidentsTab() {
  const [incidents, setIncidents] = useState<SafetyIncidentRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const { activity } = useSafety()

  const load = useCallback(async () => {
    setLoading(true)
    setError("")
    try {
      const data = await getSafetyIncidents(50)
      // The server lists oldest first.
      setIncidents([...data.incidents].reverse())
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setLoading(false)
    }
  }, [])

  // Reload when an alert finishes so the log shows the outcome.
  useEffect(() => {
    void load()
  }, [load, activity])

  return (
    <Card>
      <CardHeader>
        <div className="flex items-center justify-between gap-2">
          <CardHeading>Incident log</CardHeading>
          <Button variant="ghost" size="sm" onClick={() => void load()} disabled={loading}>
            <RefreshCw
              className={cn("size-4", loading && "animate-spin motion-reduce:animate-none")}
              aria-hidden
            />
            Refresh
          </Button>
        </div>
        <CardDescription>Every safety check, newest first, and how it ended.</CardDescription>
      </CardHeader>
      <CardContent>
        {error ? (
          <EmptyState
            icon={ShieldAlert}
            tone="error"
            title="Couldn't load the incident log"
            level={4}
            compact
            description={error}
            action={
              <Button variant="outline" onClick={() => void load()}>
                <RefreshCw aria-hidden /> Try again
              </Button>
            }
          />
        ) : loading && incidents.length === 0 ? (
          <Spinner label="Loading incidents" />
        ) : incidents.length === 0 ? (
          <EmptyState
            icon={History}
            title="No safety checks yet"
            level={4}
            compact
            description="Every check, real or test, is listed here with how it ended."
          />
        ) : (
          <ul className="space-y-2">
            {incidents.map((inc) => {
              const tone = outcomeTone(inc.outcome)
              const summary = channelSummary(inc)
              return (
                <li key={inc.incident_id} className="rounded-md border px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium">
                      {formatDateTime(inc.started_at)}
                      <span className="ml-2 text-xs font-normal text-muted-foreground">
                        {relativeTime(inc.started_at)}
                      </span>
                      {inc.is_test && (
                        <Badge variant="outline" className="ml-2">
                          Test
                        </Badge>
                      )}
                    </span>
                    <span
                      className={cn(
                        "text-xs font-semibold",
                        tone === "good" && "text-success",
                        tone === "bad" && "text-danger",
                        tone === "neutral" && "text-foreground",
                      )}
                    >
                      {outcomeLabel(inc.outcome)}
                    </span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {[inc.location_name, inc.trigger].filter(Boolean).join(" · ")}
                  </p>
                  {summary && <p className="text-xs text-muted-foreground">{summary}</p>}
                  {inc.note && <p className="text-xs text-muted-foreground">{inc.note}</p>}
                </li>
              )
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Panel
// ---------------------------------------------------------------------------
function SafetyTabs() {
  return (
    // Panels stay mounted so a half-typed contact survives switching tabs.
    <Tabs defaultValue="status">
      <TabsList>
        <TabsTrigger value="status">Status</TabsTrigger>
        <TabsTrigger value="contacts">Contacts</TabsTrigger>
        <TabsTrigger value="incidents">Incidents</TabsTrigger>
      </TabsList>
      <TabsContent value="status" keepMounted className="mt-4">
        <StatusTab />
      </TabsContent>
      <TabsContent value="contacts" keepMounted className="mt-4">
        <ContactsTab />
      </TabsContent>
      <TabsContent value="incidents" keepMounted className="mt-4">
        <IncidentsTab />
      </TabsContent>
    </Tabs>
  )
}

export function SafetyPanel() {
  const ctx = useOptionalSafety()
  if (ctx) return <SafetyTabs />
  // Standalone use: the dashboard-level SafetyProvider (with the banner)
  // is the one that speaks prompts, so this fallback stays quiet.
  return (
    <SafetyProvider speakPrompts={false}>
      <SafetyTabs />
    </SafetyProvider>
  )
}
