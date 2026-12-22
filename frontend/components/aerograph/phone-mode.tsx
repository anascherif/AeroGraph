"use client"

import { BookOpenText, Loader2, Mic, Pause, Play, Radar, Send, Square } from "lucide-react"
import Link from "next/link"
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react"
import { AnnouncerProvider, useAnnounce } from "@/lib/aerograph/announcer"
import { ApiError, phoneCommand, phoneCommandText, readPhoto, requestHelp } from "@/lib/aerograph/client"
import { adoptLinkToken } from "@/lib/aerograph/config"
import { installAudioUnlock, panFor, playBeacon, playEarcon, playSonarTick } from "@/lib/aerograph/earcons"
import { HelpCountdown } from "@/lib/aerograph/help-countdown"
import { routePhoneEvent, type SpokenPriority, vibrationFor } from "@/lib/aerograph/phone-events"
import { inSentences, readPage } from "@/lib/aerograph/read-page"
import { SafetyProvider, useSafety } from "@/lib/aerograph/safety-provider"
import { SessionProvider } from "@/lib/aerograph/session-context"
import { beaconTarget, pickSonarTarget, Sonar } from "@/lib/aerograph/sonar"
import { pairingStore } from "@/lib/aerograph/pairing"
import { isSpeechBusy, setSpeechRate, type SpeechLevel, speak, stopSpeaking, ttsAvailable } from "@/lib/aerograph/tts"
import { type Cue, runTutorial } from "@/lib/aerograph/tutorial"
import type { CommandResult, PhoneEvent } from "@/lib/aerograph/types"
import { useFallDetection, useMotionRecording } from "@/lib/aerograph/use-fall-detection"
import { type PhoneCameraState, usePhoneCamera } from "@/lib/aerograph/use-phone-camera"
import { useVoice, VoiceProvider } from "@/lib/aerograph/voice-context"
import { changeRate } from "@/lib/aerograph/voice-settings"
import { SafetyBanner } from "./safety-banner"

// The phone screen for the person walking. The camera starts by itself and
// walks start and stop by themselves, so there is nothing to set up: one
// big Ask button, everything else said aloud, felt as vibration, or heard
// as a short sound on the side where it is.

const QUIET_KEY = "aerograph:phone-quiet"
const SONAR_KEY = "aerograph:phone-sonar"
const RATE_KEY = "aerograph:phone-speech-rate"
const BRIEF_KEY = "aerograph:phone-brief"
const GREETED_KEY = "aerograph:phone-greeted"
const LOST_AFTER_MS = 3000
// Time to hear "Point the camera at your cup" and do it.
const TEACH_DELAY_MS = 4000
const READ_DELAY_MS = 2500
const UNREACHABLE = "I couldn't reach the laptop. Check that it is on the same Wi-Fi."

const pause = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

const CAMERA_TEXT: Record<PhoneCameraState, string> = {
  off: "Camera paused.",
  starting: "Starting the camera.",
  streaming: "Camera on.",
  denied: "The camera is blocked. Allow the camera for this site in Chrome's settings, then reload the page.",
  unsupported: "This page needs its secure https address to use the camera. Open the pairing link from the laptop.",
  "not-phone-source": "The laptop is set to use another camera, not this phone.",
  unauthorized: "The laptop doesn't know this phone any more. Open a new pairing link from the laptop.",
  reconnecting: "Lost the laptop. Reconnecting.",
}

// The laptop sends several a second while guiding; silence means it is gone.
const GUIDE_SILENT_MS = 4000

const LEVELS: Record<SpokenPriority, SpeechLevel> = { high: "hazard", answer: "answer", normal: "normal" }

function buzz(pattern: number[] | null) {
  if (!pattern) return
  try {
    navigator.vibrate?.(pattern)
  } catch {
    // Not every browser lets a page vibrate.
  }
}

function readFlag(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === "1"
  } catch {
    return false
  }
}

function writeFlag(key: string, on: boolean) {
  try {
    window.localStorage.setItem(key, on ? "1" : "0")
  } catch {
    // Not remembered next time; harmless.
  }
}

function readRate(): number {
  try {
    return Number(window.localStorage.getItem(RATE_KEY) ?? 1)
  } catch {
    return 1
  }
}

function saveRate(rate: number) {
  setSpeechRate(rate)
  try {
    window.localStorage.setItem(RATE_KEY, String(rate))
  } catch {
    // Not remembered next time; harmless.
  }
}

/** Resolves once nothing is being said, so a sound never covers the words. */
async function speechFinished(): Promise<void> {
  do await pause(250)
  while (isSpeechBusy())
}

function playCue(cue: Cue) {
  if (cue === "beacon") {
    playBeacon(0.8)
  } else if (cue === "warning") {
    playEarcon("alert", { pan: -0.8 })
    buzz([80, 60, 80])
  } else {
    playEarcon(cue)
  }
}

const FLAG_EVENT = "aerograph:phone-flag"
const noSubscribe = () => () => {}

function subscribeFlags(onChange: () => void) {
  window.addEventListener(FLAG_EVENT, onChange)
  window.addEventListener("storage", onChange)
  return () => {
    window.removeEventListener(FLAG_EVENT, onChange)
    window.removeEventListener("storage", onChange)
  }
}

/** A remembered on/off setting; off in the prerender, so hydration always matches. */
function useStoredFlag(key: string): [boolean, (on: boolean) => void] {
  const on = useSyncExternalStore(subscribeFlags, () => readFlag(key), () => false)
  const set = useCallback(
    (value: boolean) => {
      writeFlag(key, value)
      window.dispatchEvent(new Event(FLAG_EVENT))
    },
    [key],
  )
  return [on, set]
}

const wantsMotionRecording = () => new URLSearchParams(window.location.search).has("record-motion")

export function PhoneApp() {
  // Next's router, a parent, writes back the address it loaded with (token
  // included) in its own effect, which runs after this one: go a tick later.
  useEffect(() => {
    const timer = setTimeout(adoptLinkToken, 0)
    return () => clearTimeout(timer)
  }, [])
  const pairing = useSyncExternalStore(pairingStore.subscribe, pairingStore.get, pairingStore.prerendered)
  if (pairing.state !== "ready") {
    const failed = pairing.state === "failed"
    return (
      <main className="mx-auto flex min-h-dvh w-full max-w-xl flex-col justify-center px-4">
        <h1 className="sr-only">AeroGraph</h1>
        <p role={failed ? "alert" : "status"} className="text-2xl font-semibold leading-snug">
          {failed ? pairing.why : "Starting AeroGraph."}
        </p>
      </main>
    )
  }
  return (
    <SessionProvider>
      <AnnouncerProvider>
        <SafetyProvider>
          <VoiceProvider>
            <PhoneScreen />
          </VoiceProvider>
        </SafetyProvider>
      </AnnouncerProvider>
    </SessionProvider>
  )
}

function PhoneScreen() {
  const voice = useVoice()
  const safety = useSafety()
  const announce = useAnnounce()
  const [paused, setPaused] = useState(false)
  const [quiet, setQuietMode] = useStoredFlag(QUIET_KEY)
  const [sonarOn, setSonarMode] = useStoredFlag(SONAR_KEY)
  const recordMotion = useSyncExternalStore(noSubscribe, wantsMotionRecording, () => false)
  const [place, setPlace] = useState("")
  const [lastSaid, setLastSaid] = useState("")
  const [helpN, setHelpN] = useState<number | null>(null)
  const [aroundBusy, setAroundBusy] = useState(false)
  const quietRef = useRef(quiet)
  const [sonar] = useState(() => new Sonar((t) => playSonarTick(panFor(t.side))))
  const [beacon] = useState(() => new Sonar((t) => playBeacon(t.pan ?? panFor(t.side))))
  const beaconTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const [help] = useState(() => new HelpCountdown())
  const [practice] = useState(() => new HelpCountdown())
  const [practising, setPractising] = useState(false)

  useEffect(() => {
    installAudioUnlock()
    setSpeechRate(readRate())
  }, [])

  useEffect(() => {
    quietRef.current = quiet
  }, [quiet])

  const lastAnswer = useRef("")
  const say = useCallback(
    (text: string, level: SpeechLevel) => {
      if (!text) return
      if (level === "answer") lastAnswer.current = text
      setLastSaid(text)
      if (ttsAvailable()) for (const part of inSentences(text)) speak(part, { level })
      else announce(text, { assertive: level === "safety" || level === "hazard" })
    },
    [announce],
  )

  const onEvent = useCallback(
    (e: PhoneEvent) => {
      routePhoneEvent(e, {
        onWalk: (w) => {
          if (w.state === "started") setPlace("")
        },
        onPlace: (p) => setPlace(p.name),
        onNearby: (n) => sonar.update(pickSonarTarget(n.items)),
        onGuide: (g) => {
          clearTimeout(beaconTimer.current)
          beacon.update(beaconTarget(g))
          if (g.state === "arrived") playEarcon("arrived", { pan: g.pan })
          beaconTimer.current = setTimeout(() => beacon.update(null), GUIDE_SILENT_MS)
        },
        onSpoken: (s, ev) => {
          buzz(vibrationFor(ev))
          if (s.priority === "normal" && quietRef.current) return
          if (ev.type === "announce") playEarcon("alert", { pan: s.pan })
          say(s.text, LEVELS[s.priority])
        },
      })
    },
    [beacon, say, sonar],
  )

  const camera = usePhoneCamera(!paused, onEvent)
  const running = !paused && camera.state === "streaming"
  const { takePhoto } = camera

  // Each reading gets a number; a newer number, or stopping, ends the older one.
  const readId = useRef(0)
  const [reading, setReading] = useState(false)
  const stopReading = useCallback(() => {
    readId.current++
    setReading(false)
  }, [])
  const startReading = useCallback(async () => {
    const id = ++readId.current
    setReading(true)
    try {
      await pause(READ_DELAY_MS)
      await readPage({
        takePhoto: () => {
          playEarcon("listening")
          return takePhoto()
        },
        send: readPhoto,
        say: (text) => say(text, "answer"),
        wait: pause,
        cancelled: () => readId.current !== id,
      })
    } catch (err) {
      if (readId.current === id) say(err instanceof ApiError ? err.message : UNREACHABLE, "answer")
    } finally {
      if (readId.current === id) setReading(false)
    }
  }, [say, takePhoto])
  useEffect(() => stopReading, [stopReading])

  const lessonId = useRef(0)
  const stopLesson = useCallback(() => {
    lessonId.current++
  }, [])
  const startLesson = useCallback(async () => {
    const id = ++lessonId.current
    await runTutorial({
      say: (text) => say(text, "answer"),
      show: playCue,
      finished: speechFinished,
      cancelled: () => lessonId.current !== id,
    })
  }, [say])
  useEffect(() => stopLesson, [stopLesson])

  // Ticks would be recorded along with the question.
  const mayTick = running && !voice.isRecording
  useEffect(() => {
    if (sonarOn && mayTick) sonar.start()
    else sonar.stop()
    return () => sonar.stop()
  }, [sonar, sonarOn, mayTick])

  useEffect(() => {
    if (mayTick) beacon.start()
    else beacon.stop()
    return () => beacon.stop()
  }, [beacon, mayTick])

  const cameraText = CAMERA_TEXT[camera.state]
  const saidCamera = useRef("")
  const greeted = useRef(false)
  useEffect(() => {
    if (!cameraText || cameraText === saidCamera.current) return
    saidCamera.current = cameraText
    const trouble = !["starting", "streaming", "off", "reconnecting"].includes(camera.state)
    // In use, the phone is worn and maybe without TalkBack: it has to speak.
    if (trouble && greeted.current) {
      playEarcon("lost")
      say(cameraText, "answer")
    } else announce(cameraText, { assertive: trouble })
    if (trouble) buzz([80, 60, 80, 60, 80])
  }, [cameraText, camera.state, announce, say])

  const lost = useRef(false)
  useEffect(() => {
    if (camera.state === "streaming") {
      if (!greeted.current) {
        greeted.current = true
        playEarcon("ready")
        const first = !readFlag(GREETED_KEY)
        writeFlag(GREETED_KEY, true)
        const lesson = first ? " To learn how I work, tap Ask and say, teach me." : ""
        say(`AeroGraph ready.${lesson}`, first ? "answer" : "normal")
      } else if (lost.current) {
        lost.current = false
        playEarcon("back")
        say("Connected.", "answer")
      }
      return
    }
    if (camera.state !== "reconnecting") return
    const timer = setTimeout(() => {
      lost.current = true
      playEarcon("lost")
      say("Lost the laptop.", "answer")
    }, LOST_AFTER_MS)
    return () => clearTimeout(timer)
  }, [camera.state, say])

  useEffect(() => {
    if (safety.state !== "confirming") return
    const pattern = vibrationFor("confirming")
    buzz(pattern)
    const timer = setInterval(() => buzz(pattern), 3000)
    return () => clearInterval(timer)
  }, [safety.state])

  const onFall = useCallback(
    (reported: boolean) => {
      if (reported) return
      playEarcon("alert")
      say("I think you fell, but I can't reach the laptop. If you need help, call someone now.", "safety")
    },
    [say],
  )
  useFallDetection(running, onFall)
  const motion = useMotionRecording(recordMotion)

  const cancelHelp = useCallback(() => {
    if (!help.cancel() && !practice.cancel()) return
    setHelpN(null)
    say("Cancelled.", "safety")
  }, [help, practice, say])

  const startPractice = useCallback(() => {
    if (help.running) return
    setPractising(true)
    practice.start(
      (n) => {
        setHelpN(n)
        buzz(vibrationFor("tick"))
      },
      () => {
        setHelpN(null)
        say("That was practice. Nobody was told. For a real call, say help.", "answer")
      },
    )
  }, [help, practice, say])

  const startHelp = useCallback(() => {
    practice.cancel()
    setPractising(false)
    help.start(
      (n) => {
        setHelpN(n)
        buzz(vibrationFor("tick"))
      },
      () => {
        setHelpN(null)
        requestHelp("phone-voice").then(
          () => say("Calling for help now.", "safety"),
          () => say("I couldn't reach the laptop to call for help. Call someone with your phone now.", "safety"),
        )
      },
    )
  }, [help, practice, say])

  // While counting down, any tap anywhere cancels.
  const counting = helpN !== null
  useEffect(() => {
    if (!counting) return
    const onTap = () => cancelHelp()
    window.addEventListener("pointerdown", onTap, { capture: true })
    return () => window.removeEventListener("pointerdown", onTap, { capture: true })
  }, [counting, cancelHelp])

  const runResult = useCallback(
    async (res: CommandResult): Promise<void> => {
      if (res.intent === "okay") {
        cancelHelp()
        stopReading()
        if (!res.speech) stopSpeaking("hazard")
      }
      const before = lastAnswer.current
      say(res.speech, res.client_action === "help_countdown" ? "safety" : "answer")
      switch (res.client_action) {
        case "sonar_on":
          return setSonarMode(true)
        case "sonar_off":
          return setSonarMode(false)
        case "quieter":
          return setQuietMode(true)
        case "louder":
          return setQuietMode(false)
        case "help_countdown":
          return startHelp()
        case "teach": {
          await pause(TEACH_DELAY_MS)
          playEarcon("listening")
          const taught = await phoneCommandText(`remember this as my ${res.arg}`)
          playEarcon("done")
          return say(taught.speech, "answer")
        }
        case "repeat":
          return say(before || "I haven't said anything yet.", "answer")
        case "slower":
        case "faster": {
          const next = changeRate(readRate(), res.client_action === "faster" ? 1 : -1)
          saveRate(next.rate)
          say(next.speech, "answer")
          lastAnswer.current = before
          return
        }
        case "shorter":
          return writeFlag(BRIEF_KEY, true)
        case "longer":
          return writeFlag(BRIEF_KEY, false)
        case "practice_help":
          await speechFinished()
          return startPractice()
        case "tutorial":
          return void startLesson()
        case "read":
          return void startReading()
        default:
          return
      }
    },
    [cancelHelp, say, setQuietMode, setSonarMode, startHelp, startLesson, startPractice, startReading, stopReading],
  )

  const { setAudioHandler } = voice
  useEffect(() => {
    setAudioHandler(async (audio) => runResult(await phoneCommand(audio, readFlag(BRIEF_KEY))))
    return () => setAudioHandler(null)
  }, [setAudioHandler, runResult])

  const wasRecording = useRef(false)
  useEffect(() => {
    if (voice.isRecording && !wasRecording.current) {
      stopReading()
      stopLesson()
      playEarcon("listening")
    }
    if (!voice.isRecording && wasRecording.current) playEarcon("done")
    wasRecording.current = voice.isRecording
  }, [voice.isRecording, stopLesson, stopReading])

  function toggleReading() {
    if (reading) {
      stopReading()
      stopSpeaking("answer")
      return say("Stopped.", "answer")
    }
    say("Hold it flat in front of the camera.", "answer")
    void startReading()
  }

  async function aroundMe() {
    if (aroundBusy) return
    setAroundBusy(true)
    try {
      await runResult(await phoneCommandText("what is around me", readFlag(BRIEF_KEY)))
    } catch (err) {
      say(
        err instanceof ApiError ? err.message : UNREACHABLE,
        "answer",
      )
    } finally {
      setAroundBusy(false)
    }
  }

  function togglePause() {
    const next = !paused
    setPaused(next)
    stopReading()
    buzz([60])
    say(next ? "Camera paused. Nothing is being sent." : "Camera on.", "answer")
  }

  const askLabel = voice.isRecording
    ? `Send, ${voice.recordingSeconds} seconds`
    : voice.busy
      ? "Thinking"
      : "Ask"

  const status = [
    paused ? CAMERA_TEXT.off : cameraText,
    place && `Place: ${place}.`,
    quiet && "Quiet.",
    sonarOn && "Sonar on.",
  ]
    .filter(Boolean)
    .join(" ")

  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-xl flex-col gap-4 overflow-x-hidden px-4 pb-8 pt-4">
      <h1 className="sr-only">AeroGraph</h1>
      <p className="text-lg font-semibold" aria-live="off">
        {status}
      </p>

      {counting && (
        <button
          type="button"
          onClick={cancelHelp}
          className="flex min-h-32 items-center justify-center rounded-3xl bg-danger px-6 text-3xl font-bold text-white outline-none focus-visible:ring-4 focus-visible:ring-ring"
        >
          {practising ? "Practice" : "Calling for help"} in {helpN}. Tap to cancel.
        </button>
      )}

      <button
        type="button"
        onClick={() => voice.toggleVoice()}
        disabled={!voice.voiceSupported || (voice.busy && !voice.isRecording)}
        className="flex min-h-[45dvh] flex-col items-center justify-center gap-4 rounded-3xl bg-primary px-6 text-5xl font-bold text-primary-foreground outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60 data-[recording=true]:bg-danger data-[recording=true]:text-white"
        data-recording={voice.isRecording}
        aria-describedby="ask-hint"
      >
        {voice.isRecording ? (
          <Send className="size-16" aria-hidden />
        ) : voice.busy ? (
          <Loader2 className="size-16 animate-spin motion-reduce:animate-none" aria-hidden />
        ) : (
          <Mic className="size-16" aria-hidden />
        )}
        {askLabel}
      </button>
      <p id="ask-hint" className="-mt-2 text-base text-muted-foreground">
        {voice.voiceSupported
          ? "Tap, speak, tap again. Speak normally. Try: this is my kitchen. This is my cup. Take me to my cup. Where are my keys? Read this to me. Teach me. Help."
          : "The microphone needs the secure https address. Open the pairing link from the laptop."}
      </p>

      {lastSaid && (
        <p className="rounded-3xl bg-card p-5 text-2xl leading-snug" aria-live="off">
          {lastSaid}
        </p>
      )}

      <button
        type="button"
        onClick={() => void aroundMe()}
        disabled={aroundBusy}
        className="flex min-h-24 items-center justify-center gap-4 rounded-3xl border-2 border-border bg-card px-6 text-2xl font-bold outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60"
      >
        <Radar className="size-8" aria-hidden />
        What is around me?
      </button>

      <button
        type="button"
        onClick={toggleReading}
        disabled={!running}
        className="flex min-h-24 items-center justify-center gap-4 rounded-3xl border-2 border-border bg-card px-6 text-2xl font-bold outline-none focus-visible:ring-4 focus-visible:ring-ring disabled:opacity-60"
      >
        {reading ? <Square className="size-8" aria-hidden /> : <BookOpenText className="size-8" aria-hidden />}
        {reading ? "Stop reading" : "Read this to me"}
      </button>

      <button
        type="button"
        onClick={togglePause}
        aria-pressed={paused}
        className="flex min-h-20 items-center justify-center gap-4 rounded-3xl border-2 border-border bg-card px-6 text-xl font-bold outline-none focus-visible:ring-4 focus-visible:ring-ring"
      >
        {paused ? <Play className="size-7" aria-hidden /> : <Pause className="size-7" aria-hidden />}
        {paused ? "Resume camera" : "Pause camera"}
      </button>

      <SafetyBanner />

      {recordMotion && (
        <button
          type="button"
          onClick={() => motion.save(window.prompt("What was this? (fall, sit, walk, drop)") ?? "")}
          className="min-h-14 rounded-2xl border-2 border-border px-4 text-lg"
        >
          Save motion ({motion.count} samples)
        </button>
      )}

      <Link href="/" className="mt-auto py-3 text-center text-base text-muted-foreground underline">
        Open the full dashboard
      </Link>
    </main>
  )
}
