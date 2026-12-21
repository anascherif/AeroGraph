"use client"

import { Footprints, Loader2, Mic, Radar, Send, Square } from "lucide-react"
import Link from "next/link"
import { useEffect, useRef, useState } from "react"
import { AnnouncerProvider, useAnnounce } from "@/lib/aerograph/announcer"
import { ApiError, startSession, stopSession } from "@/lib/aerograph/client"
import { adoptLinkToken } from "@/lib/aerograph/config"
import { LiveStreamProvider, useLiveStatus } from "@/lib/aerograph/live-stream"
import { SafetyProvider } from "@/lib/aerograph/safety-provider"
import { SessionProvider, useSession } from "@/lib/aerograph/session-context"
import { type PhoneCameraState, usePhoneCamera } from "@/lib/aerograph/use-phone-camera"
import { VoiceProvider, useVoice } from "@/lib/aerograph/voice-context"
import { SafetyBanner } from "./safety-banner"

// The phone screen for the person walking: few, very large controls in the
// order a screen reader swipes through them, and every change spoken.

const PLACE_KEY = "aerograph:phone-place"
const AROUND_ME_QUESTION = "What is around me right now?"

const CAMERA_TEXT: Record<PhoneCameraState, string> = {
  off: "",
  starting: "Starting the camera.",
  streaming: "Camera on. Watching for obstacles.",
  denied: "The camera is blocked. Allow the camera for this site in Chrome's settings, then press Start walking again.",
  unsupported: "This page needs its secure https address to use the camera. Open the pairing link from the laptop.",
  "not-phone-source": "The laptop is set to use another camera, not this phone.",
  unauthorized: "The laptop refused this phone. Open the pairing link from the laptop again.",
  reconnecting: "Lost the laptop. Reconnecting.",
}

function buzz(pattern: number | number[]) {
  try {
    navigator.vibrate?.(pattern)
  } catch {
    // Not every browser lets a page vibrate.
  }
}

// Runs when the page's code loads, before any provider connects, so a
// pairing link's token is used from the first request.
if (typeof window !== "undefined") adoptLinkToken()

export function PhoneApp() {
  // Next's router, a parent, writes back the address it loaded with (token
  // included) in its own effect, which runs after this one: go a tick later.
  useEffect(() => {
    const timer = setTimeout(adoptLinkToken, 0)
    return () => clearTimeout(timer)
  }, [])
  return (
    <SessionProvider>
      <AnnouncerProvider>
        <SafetyProvider>
          <VoiceProvider>
            <LiveStreamProvider>
              <PhoneScreen />
            </LiveStreamProvider>
          </VoiceProvider>
        </SafetyProvider>
      </AnnouncerProvider>
    </SessionProvider>
  )
}

function PhoneScreen() {
  const { active, setActive } = useSession()
  const voice = useVoice()
  const { alerts } = useLiveStatus()
  const camera = usePhoneCamera(Boolean(active))
  const announce = useAnnounce()
  const [place, setPlace] = useState("Home")
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(PLACE_KEY)
      if (saved) setPlace(saved)
    } catch {
      // Storage unavailable: start from "Home" every time.
    }
  }, [])

  const cameraText = CAMERA_TEXT[camera.state]
  const saidCamera = useRef("")
  useEffect(() => {
    if (!cameraText || cameraText === saidCamera.current) return
    saidCamera.current = cameraText
    const trouble = !["starting", "streaming"].includes(camera.state)
    announce(cameraText, { assertive: trouble })
    if (trouble) buzz([80, 60, 80, 60, 80])
  }, [cameraText, camera.state, announce])

  // Speech says the warning; a long double buzz says it even in a loud street.
  const lastAlert = alerts[0]
  const buzzedFor = useRef(0)
  useEffect(() => {
    if (!lastAlert || lastAlert.id === buzzedFor.current) return
    buzzedFor.current = lastAlert.id
    buzz(lastAlert.priority === "high" ? [300, 120, 300] : 60)
  }, [lastAlert])

  async function toggleWalking() {
    if (busy) return
    setBusy(true)
    setProblem(null)
    try {
      if (active) {
        const res = await stopSession(active.sessionId)
        setActive(null)
        buzz(60)
        announce(`Stopped. I remember ${res.object_count} things at ${res.location_name}.`)
      } else {
        const name = place.trim() || "Home"
        const res = await startSession(name)
        try {
          window.localStorage.setItem(PLACE_KEY, name)
        } catch {
          // Not remembered next time; harmless.
        }
        setActive({ sessionId: res.session_id, locationName: res.location_name, startedAt: res.started_at })
        buzz(60)
        announce(`Walking at ${res.location_name}. Starting the camera.`)
      }
    } catch (err) {
      if (active && err instanceof ApiError && err.status === 404) {
        setActive(null)
      } else {
        const text = err instanceof ApiError ? err.message : "The laptop did not answer. Check that it is on the same Wi-Fi."
        setProblem(text)
        announce(text, { assertive: true })
        buzz([80, 60, 80, 60, 80])
      }
    } finally {
      setBusy(false)
    }
  }

  function talk() {
    buzz(voice.isRecording ? [40, 40, 40] : 40)
    voice.toggleVoice()
  }

  const latest = voice.log[0]
  const talkLabel = voice.isRecording
    ? `Send question, ${voice.recordingSeconds} seconds`
    : voice.busy
      ? "Thinking"
      : "Ask a question"

  return (
    <main className="mx-auto flex min-h-dvh max-w-xl flex-col gap-4 px-4 pb-8 pt-4">
      <SafetyBanner />

      <header>
        <h1 className="text-2xl font-bold">AeroGraph</h1>
        <p className="mt-1 text-lg" aria-live="off">
          {active ? `Walking at ${active.locationName}. ${cameraText}` : "Not walking. Press Start walking."}
        </p>
        {active && camera.state === "streaming" && (
          <p className="text-base text-muted-foreground">{camera.fps} pictures a second</p>
        )}
      </header>

      <button
        type="button"
        onClick={talk}
        disabled={!voice.voiceSupported || (voice.busy && !voice.isRecording)}
        className="flex min-h-40 items-center justify-center gap-4 rounded-3xl bg-primary px-6 text-3xl font-bold text-primary-foreground outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60 data-[recording=true]:bg-danger data-[recording=true]:text-white"
        data-recording={voice.isRecording}
        aria-describedby="talk-hint"
      >
        {voice.isRecording ? (
          <Send className="size-10" aria-hidden />
        ) : voice.busy ? (
          <Loader2 className="size-10 animate-spin motion-reduce:animate-none" aria-hidden />
        ) : (
          <Mic className="size-10" aria-hidden />
        )}
        {talkLabel}
      </button>
      <p id="talk-hint" className="-mt-2 text-base text-muted-foreground">
        {voice.voiceSupported
          ? "Tap, ask, then tap again. For example: where are my keys?"
          : "The microphone needs the secure https address. Open the pairing link from the laptop."}
      </p>

      <button
        type="button"
        onClick={() => void voice.ask(AROUND_ME_QUESTION)}
        disabled={voice.busy}
        className="flex min-h-28 items-center justify-center gap-4 rounded-3xl border-2 border-border bg-card px-6 text-2xl font-bold outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60"
      >
        <Radar className="size-8" aria-hidden />
        What is around me?
      </button>

      {latest && (
        <section aria-labelledby="answer-title" className="rounded-3xl bg-card p-5">
          <h2 id="answer-title" className="text-base text-muted-foreground">
            {latest.question}
          </h2>
          <p className="mt-2 text-2xl leading-snug">{latest.answer || "Thinking…"}</p>
        </section>
      )}

      <section aria-label="Walking" className="mt-auto flex flex-col gap-3">
        {!active && (
          <label className="flex flex-col gap-2 text-lg">
            Where are you?
            <input
              value={place}
              onChange={(e) => setPlace(e.target.value)}
              autoComplete="off"
              enterKeyHint="go"
              onKeyDown={(e) => {
                if (e.key === "Enter") void toggleWalking()
              }}
              className="min-h-14 rounded-2xl border-2 border-border bg-background px-4 text-xl outline-none focus-visible:ring-4 focus-visible:ring-ring"
            />
          </label>
        )}
        <button
          type="button"
          onClick={() => void toggleWalking()}
          disabled={busy}
          className="flex min-h-24 items-center justify-center gap-4 rounded-3xl border-2 border-border bg-card px-6 text-2xl font-bold outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60 data-[active=true]:border-danger data-[active=true]:text-danger"
          data-active={Boolean(active)}
        >
          {active ? <Square className="size-8" aria-hidden /> : <Footprints className="size-8" aria-hidden />}
          {busy ? "One moment" : active ? "Stop walking" : "Start walking"}
        </button>
        {problem && (
          <p role="alert" className="text-lg text-danger">
            {problem}
          </p>
        )}
        <Link href="/" className="py-3 text-center text-base text-muted-foreground underline">
          Open the full dashboard
        </Link>
      </section>
    </main>
  )
}
