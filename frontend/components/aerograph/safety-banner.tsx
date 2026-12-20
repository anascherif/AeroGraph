"use client"

import { useCallback, useEffect, useId, useRef, useState } from "react"
import { CircleCheck, Loader2, Mic, Send, ShieldAlert, Square, TriangleAlert, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import { useAnnounce } from "@/lib/aerograph/announcer"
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
 * large "I'm okay" button. The button does not take focus by itself: a Space
 * or Enter meant for push-to-talk must never cancel a real alert. It is the
 * first control after the skip link and answers to Alt+O from anywhere.
 * Screen readers hear the question once, from the spoken prompt or, when the
 * page does not speak, from the assertive announcer. Afterwards the banner
 * reports whether contacts were alerted and, when possible, offers to tell
 * them the wearer is okay.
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
  // A press that came too late is answered, even while sending continues.
  if (activity?.kind === "too_late") {
    return <OutcomeBanner activity={activity} onDismiss={dismissActivity} />
  }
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

/** Keep keyboard focus where it was when a banner goes away under it. */
function useRestoreFocus(container: React.RefObject<HTMLElement | null>) {
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const root = container.current
    return () => {
      const active = document.activeElement
      const lost = !active || active === document.body || (root?.contains(active) ?? false)
      if (lost && previous && previous !== document.body && previous.isConnected) {
        previous.focus()
      }
    }
  }, [container])
}

function ConfirmingBanner() {
  const { deadline, isTest, sayOkay, answerByVoice, lastHeard, incidentId, speaksPrompts } =
    useSafety()
  const seconds = useCountdown(deadline)
  const rootRef = useRef<HTMLDivElement>(null)
  const promptId = useId()
  const announce = useAnnounce()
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

  useRestoreFocus(rootRef)

  // One channel per check for screen readers: the spoken prompt when this
  // page reads it aloud, otherwise the assertive announcer.
  useEffect(() => {
    if (speaksPrompts || !incidentId) return
    announce(
      "Safety check. Are you okay? Press Alt+O or the I'm okay button, or answer by voice.",
      { assertive: true },
    )
  }, [incidentId, speaksPrompts, announce])

  // A few spoken reminders instead of announcing every tick.
  useEffect(() => {
    if (seconds === 10 || seconds === 5) {
      setReminder(`${seconds} seconds left to answer.`)
    }
  }, [seconds])

  const onOkay = useCallback(async () => {
    setSending(true)
    setError("")
    try {
      await sayOkay()
    } catch {
      setError(
        "AeroGraph can't be reached, so the alert may still go out. Try the button again, " +
          "and call someone yourself if you need help.",
      )
    } finally {
      setSending(false)
    }
  }, [sayOkay])

  // Alt+O answers from anywhere on the page. It needs Alt, so a stray key
  // press cannot cancel an alert. e.code, not e.key: on macOS Option+O types "ø".
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.code === "KeyO") {
        e.preventDefault()
        if (!e.repeat) void onOkay()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [onOkay])

  return (
    <BannerShell tone="warning">
      <div
        ref={rootRef}
        className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between"
      >
        <div className="flex items-start gap-3">
          <ShieldAlert className="mt-1 size-8 shrink-0 text-warning" aria-hidden />
          <div className="space-y-1">
            <div id={promptId} className="space-y-1">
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
                Say “I'm okay” or press the button (Alt+O). If there is no answer, your
                emergency contacts will be alerted.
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
            onClick={() => void onOkay()}
            disabled={sending}
            aria-describedby={promptId}
            aria-keyshortcuts="Alt+O"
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
  const { followUp, sendAllClear } = useSafety()
  const rootRef = useRef<HTMLDivElement>(null)
  useRestoreFocus(rootRef)
  const [followUpState, setFollowUpState] = useState<"" | "sending" | "error">("")
  const canFollowUp =
    (activity.kind === "escalated" || activity.kind === "too_late") &&
    !!followUp?.available &&
    !followUp.sent &&
    (activity.incidentId === null || followUp.incident_id === activity.incidentId)

  const onFollowUp = async () => {
    setFollowUpState("sending")
    try {
      await sendAllClear()
    } catch {
      setFollowUpState("error")
    }
  }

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
      } else if (activity.outcome === "escalation_failed" && activity.timedOut > 0) {
        title = "Could not confirm that your contacts were alerted"
        detail =
          "Some messages timed out and may still arrive. Please call for help if you need it."
      } else {
        title = "Could not reach your emergency contacts"
        detail = "No message could be delivered. Please call for help if you need it."
      }
      break
    case "all_clear":
      tone = activity.delivered > 0 ? "success" : "danger"
      urgent = activity.delivered === 0
      title =
        activity.delivered > 0
          ? "Your contacts were told you're okay"
          : "Could not send the update"
      detail =
        activity.delivered > 0
          ? "They got a short message saying you're okay."
          : "Please call your contacts to tell them you're okay."
      break
    case "escalating":
      return null
  }

  const Icon = tone === "success" ? CircleCheck : TriangleAlert
  return (
    <BannerShell tone={tone}>
      <div ref={rootRef} className="flex items-start justify-between gap-4">
        <div className="flex flex-col gap-3">
          <div role={urgent ? "alert" : "status"} className="flex items-start gap-3">
            <Icon className="mt-0.5 size-6 shrink-0" aria-hidden />
            <div>
              <p className="text-lg font-semibold">{title}</p>
              <p className="text-sm">{detail}</p>
            </div>
          </div>
          {canFollowUp && (
            <div className="flex flex-col gap-1 sm:pl-9">
              <Button
                onClick={() => void onFollowUp()}
                disabled={followUpState === "sending" || followUp?.pending}
                className="h-11 w-full sm:w-auto"
              >
                {followUpState === "sending" ? (
                  <Loader2 className="size-4 animate-spin" aria-hidden />
                ) : (
                  <Send className="size-4" aria-hidden />
                )}
                Tell my contacts I'm okay
              </Button>
              <p role="status" className="text-sm">
                {followUpState === "sending"
                  ? "Sending the update…"
                  : followUpState === "error"
                    ? "Could not send the update. Please call your contacts."
                    : followUp?.pending
                      ? "Available as soon as the alert has gone out."
                      : ""}
              </p>
            </div>
          )}
        </div>
        <Button variant="ghost" size="icon" onClick={onDismiss} aria-label="Dismiss safety message">
          <X className="size-4" aria-hidden />
        </Button>
      </div>
    </BannerShell>
  )
}
