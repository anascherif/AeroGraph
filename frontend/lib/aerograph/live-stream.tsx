"use client"

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import { useAnnounce } from "./announcer"
import { useOptionalSafety } from "./safety-provider"
import { useSession } from "./session-context"
import { useTtsAvailable } from "./tts"
import type { StreamFrameMessage } from "./types"
import { type ReceivedAnnouncement, useAnnouncements } from "./use-announcements"
import { type CameraState, type StreamState, useStream } from "./use-stream"
import { useVoice } from "./voice-context"

interface LiveStatus {
  state: StreamState
  /** The server's camera; "reconnecting" while it re-opens a dropped phone camera. */
  camera: CameraState
  /** Why the server could not open the camera, while state is camera_error. */
  errorDetail: string | null
  retryInSeconds: number | null
  retry: () => void
  /** Whether frames carry the camera image (otherwise boxes only). */
  showCamera: boolean
  setShowCamera: (show: boolean) => void
  /** Recent obstacle alerts, newest first. */
  alerts: ReceivedAnnouncement[]
}

interface LiveFrame {
  frame: StreamFrameMessage | null
  fps: number
}

// Status and frames are separate contexts: frames change several times a
// second, and only the live view needs them, while the header only needs
// the connection status.
const LiveStatusContext = createContext<LiveStatus | null>(null)
const LiveFrameContext = createContext<LiveFrame | null>(null)

/**
 * Owns the camera stream subscription for the active session. It lives
 * above the tabs so that switching tabs does not close the socket (the
 * backend stops the camera when its last subscriber leaves), and so
 * obstacle alerts are spoken whichever tab is open.
 */
export function LiveStreamProvider({ children }: { children: React.ReactNode }) {
  const { active } = useSession()
  const [showCamera, setShowCamera] = useState(false)
  const { state, frame, fps, camera, errorDetail, retryInSeconds, retry } = useStream(
    active?.sessionId ?? null,
    showCamera,
    Boolean(active),
  )
  const announce = useAnnounce()

  // Obstacle alerts follow the "Read answers aloud" setting. They stay
  // silent while the microphone records (they would end up in the
  // question) and while a safety check is asking "Are you okay?".
  const { readAloud, isRecording } = useVoice()
  const safetyState = useOptionalSafety()?.state
  const canSpeak = useTtsAvailable()
  const holdSpeech = isRecording || safetyState === "confirming"
  const speakAlerts = readAloud && canSpeak && !holdSpeech
  const alerts = useAnnouncements(frame, { speak: speakAlerts })

  // Screen readers get the alerts that were not read aloud by this page,
  // so nothing is heard twice.
  const latestAlert = alerts[0]
  const handledAlert = useRef(0)
  useEffect(() => {
    if (!latestAlert || latestAlert.id === handledAlert.current) return
    handledAlert.current = latestAlert.id
    if (latestAlert.spoken || speakAlerts || holdSpeech) return
    announce(latestAlert.text, { assertive: latestAlert.priority === "high" })
  }, [latestAlert, speakAlerts, holdSpeech, announce])

  // Tell screen-reader users about connection changes once, not per frame.
  const previous = useRef<StreamState>("idle")
  useEffect(() => {
    const before = previous.current
    previous.current = state
    if (state === before) return
    if (state === "open" && before !== "open") announce("Camera connected.")
    else if (state === "reconnecting" && before === "open")
      announce("Camera connection lost. Reconnecting.")
    else if (state === "camera_error")
      announce("The camera could not be opened. Retrying.", { assertive: true })
    else if (state === "not_found")
      announce("The server no longer has this session.", { assertive: true })
    else if (state === "not_recording")
      announce("This session is no longer recording.", { assertive: true })
    else if (state === "unauthorized")
      announce("Access denied. Check the access token in Connection settings.", {
        assertive: true,
      })
  }, [state, announce])

  const previousCamera = useRef<CameraState>(null)
  useEffect(() => {
    const before = previousCamera.current
    previousCamera.current = camera
    if (camera === "reconnecting" && before !== "reconnecting")
      announce("The phone camera dropped. Reconnecting to it.")
    else if (camera === "connected" && before === "reconnecting")
      announce("The phone camera is back.")
  }, [camera, announce])

  const status = useMemo(
    () => ({
      state,
      camera,
      errorDetail,
      retryInSeconds,
      retry,
      showCamera,
      setShowCamera,
      alerts,
    }),
    [state, camera, errorDetail, retryInSeconds, retry, showCamera, alerts],
  )
  const frameValue = useMemo(() => ({ frame, fps }), [frame, fps])

  return (
    <LiveStatusContext.Provider value={status}>
      <LiveFrameContext.Provider value={frameValue}>{children}</LiveFrameContext.Provider>
    </LiveStatusContext.Provider>
  )
}

export function useLiveStatus(): LiveStatus {
  const ctx = useContext(LiveStatusContext)
  if (!ctx) throw new Error("useLiveStatus must be used within LiveStreamProvider")
  return ctx
}

export function useLiveFrame(): LiveFrame {
  const ctx = useContext(LiveFrameContext)
  if (!ctx) throw new Error("useLiveFrame must be used within LiveStreamProvider")
  return ctx
}
