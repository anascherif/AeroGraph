"use client"

import { useEffect, useRef, useState } from "react"
import { CircleCheck, Loader2, Mic, ShieldAlert, Square, TriangleAlert, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import { useRecorder } from "@/lib/aerograph/use-recorder"
import {
  SafetyProvider,
  useCountdown,
  useOptionalSafety,
  useSafety,
  type SafetyActivity,
} from "@/lib/aerograph/safety-provider"

/**
 * Safety banner for the top of any dashboard tab.
 *
 * While the monitor is asking "Are you okay?" it shows a countdown and a very
 * large "I'm okay" button that takes keyboard focus, and announces itself to
 * screen readers. Afterwards it reports whether contacts were alerted.
 *
 * Uses the nearest SafetyProvider; outside one it starts its own.
 */
export function SafetyBanner() {
  const ctx = useOptionalSafety()
  if (!ctx) {
    return (
      <SafetyProvider>
        <SafetyBannerView />
      </SafetyProvider>
    )
  }
  return <SafetyBannerView />
}

const CANCELLED_VISIBLE_MS = 10000
const MAX_ANSWER_RECORDING_S = 6

function SafetyBannerView() {
  const { state, activity, dismissActivity } = useSafety()

  // A cancellation is good news: show it briefly, then get out of the way.
  useEffect(() => {
    if (activity?.kind !== "cancelled") return
    const id = window.setTimeout(dismissActivity, CANCELLED_VISIBLE_MS)
    return () => window.clearTimeout(id)
  }, [activity, dismissActivity])

  if (state === "confirming") return <ConfirmingBanner />
  if (state === "escalating" || activity?.kind === "escalating") {
    return (
      <BannerShell tone="danger">
        <div role="alert" className="flex items-center gap-3">
          <Loader2 className="size-6 shrink-0 animate-spin" aria-hidden />
          <p className="text-lg font-semibold">Alerting your emergency contacts now…</p>
        </div>
      </BannerShell>
    )
  }
  if (activity) return <OutcomeBanner activity={activity} onDismiss={dismissActivity} />
  return null
}

function BannerShell({
  tone,
  children,
}: {
  tone: "danger" | "warning" | "success"
  children: React.ReactNode
}) {
  return (
    <section
      aria-label="Safety check"
      className={cn(
        "w-full rounded-xl border-2 p-4 sm:p-6",
        tone === "danger" && "border-danger bg-danger/10 text-foreground",
        tone === "warning" && "border-warning bg-warning/15 text-foreground",
        tone === "success" && "border-success bg-success/10 text-foreground",
      )}
    >
      {children}
    </section>
  )
}

function ConfirmingBanner() {
  const { deadline, isTest, sayOkay, answerByVoice, lastHeard } = useSafety()
  const seconds = useCountdown(deadline)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState("")
  const [reminder, setReminder] = useState("")
  const recorder = useRecorder()
  const [voiceNote, setVoiceNote] = useState("")

  const finishRecording = async () => {
    const blob = await recorder.stop()
    if (!blob) return
    setVoiceNote("Listening to your answer…")
    try {
      const result = await answerByVoice(blob)
      setVoiceNote(
        result.classification === "unclear"
          ? `Heard “${result.transcription || "nothing"}”. Please say “I'm okay” or press the button.`
          : "",
      )
    } catch (e) {
      setVoiceNote(e instanceof Error ? e.message : "Could not send your answer.")
    }
  }

  const toggleRecording = async () => {
    setVoiceNote("")
    if (recorder.isRecording) {
      await finishRecording()
      return
    }
    try {
      await recorder.start()
    } catch {
      setVoiceNote("Microphone not available. Press “I'm okay” instead.")
    }
  }

  // Stop on its own after a few seconds; a short answer is all we need.
  useEffect(() => {
    if (recorder.isRecording && recorder.seconds >= MAX_ANSWER_RECORDING_S) {
      void finishRecording()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recorder.isRecording, recorder.seconds])

  // Release the microphone if the check ends while recording.
  useEffect(() => () => recorder.cancel(), [recorder.cancel])

  // Move focus to the button so Enter or Space answers at once.
  useEffect(() => {
    buttonRef.current?.focus()
  }, [])

  // A few spoken reminders instead of announcing every tick.
  useEffect(() => {
    if (seconds === 10 || seconds === 5) {
      setReminder(`${seconds} seconds left to answer.`)
    }
  }, [seconds])

  const onOkay = async () => {
    setSending(true)
    setError("")
    try {
      await sayOkay()
    } catch {
      setError(
        "Could not reach AeroGraph. Say “I'm okay” out loud, or call someone if you need help.",
      )
    } finally {
      setSending(false)
    }
  }

  return (
    <BannerShell tone="warning">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex items-start gap-3">
          <ShieldAlert className="mt-1 size-8 shrink-0 text-warning-foreground" aria-hidden />
          <div className="space-y-1">
            <div role="alert" className="space-y-1">
              <h2 className="text-2xl font-bold tracking-tight">
                Are you okay?
                {isTest && (
                  <Badge variant="outline" className="ml-2 align-middle">
                    Test
                  </Badge>
                )}
              </h2>
              <p className="text-base">
                {isTest ? "This is a test of the safety check. " : "A possible fall was detected. "}
                Say “I'm okay” or press the button. If there is no answer, your emergency
                contacts will be alerted.
              </p>
            </div>
            <p className="text-base">
              Time left:{" "}
              <span role="timer" aria-live="off" className="font-mono text-xl font-bold tabular-nums">
                {seconds ?? "…"}
              </span>
              {seconds !== null && <span> seconds</span>}
            </p>
            {lastHeard && lastHeard.classification === "unclear" && (
              <p className="text-sm text-muted-foreground">
                Heard “{lastHeard.text}”, which did not sound like an answer.
              </p>
            )}
            <p aria-live="polite" className="sr-only">
              {reminder}
            </p>
            {error && (
              <p role="alert" className="text-sm font-medium text-danger">
                {error}
              </p>
            )}
            {voiceNote && (
              <p role="status" className="text-sm">
                {voiceNote}
              </p>
            )}
          </div>
        </div>
        <div className="flex flex-col gap-2 lg:items-end">
          <Button
            ref={buttonRef}
            onClick={onOkay}
            disabled={sending}
            className="h-24 w-full min-w-64 rounded-2xl bg-success text-3xl font-bold text-success-foreground hover:bg-success/90 focus-visible:ring-4 lg:w-auto"
          >
            {sending ? (
              <Loader2 className="size-8 animate-spin" aria-hidden />
            ) : (
              <CircleCheck className="size-8" aria-hidden />
            )}
            I'm okay
          </Button>
          {recorder.supported && (
            <Button
              variant="outline"
              onClick={toggleRecording}
              aria-pressed={recorder.isRecording}
              className="h-11 w-full lg:w-auto"
            >
              {recorder.isRecording ? (
                <Square className="size-4" aria-hidden />
              ) : (
                <Mic className="size-4" aria-hidden />
              )}
              {recorder.isRecording ? "Stop and send answer" : "Answer by voice"}
            </Button>
          )}
        </div>
      </div>
    </BannerShell>
  )
}

function OutcomeBanner({
  activity,
  onDismiss,
}: {
  activity: SafetyActivity
  onDismiss: () => void
}) {
  let tone: "danger" | "warning" | "success" = "danger"
  let title = ""
  let detail = ""
  let urgent = true

  switch (activity.kind) {
    case "cancelled":
      tone = "success"
      urgent = false
      title = "Alert cancelled"
      detail = "Glad you're okay. Nobody was contacted."
      break
    case "too_late":
      title = "Too late to cancel"
      detail =
        "Your emergency contacts are already being alerted. Let them know you're okay if you can."
      break
    case "escalated":
      if (activity.outcome === "escalated_and_sent") {
        tone = "warning"
        title = "Your emergency contacts were alerted"
        detail =
          activity.delivered === 1
            ? "1 message was delivered."
            : `${activity.delivered} messages were delivered.`
      } else if (activity.outcome === "escalation_no_contacts") {
        title = "Nobody could be alerted"
        detail =
          "No emergency contacts are set up. Please call for help if you need it, and add contacts on the Safety tab."
      } else {
        title = "Could not reach your emergency contacts"
        detail = "No message could be delivered. Please call for help if you need it."
      }
      break
    case "escalating":
      return null
  }

  const Icon = tone === "success" ? CircleCheck : TriangleAlert
  return (
    <BannerShell tone={tone}>
      <div className="flex items-start justify-between gap-4">
        <div role={urgent ? "alert" : "status"} className="flex items-start gap-3">
          <Icon className="mt-0.5 size-6 shrink-0" aria-hidden />
          <div>
            <p className="text-lg font-semibold">{title}</p>
            <p className="text-sm">{detail}</p>
          </div>
        </div>
        <Button variant="ghost" size="icon" onClick={onDismiss} aria-label="Dismiss safety message">
          <X className="size-4" aria-hidden />
        </Button>
      </div>
    </BannerShell>
  )
}
