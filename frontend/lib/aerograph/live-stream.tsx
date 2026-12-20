"use client"

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import { useAnnounce } from "./announcer"
import { ORIGIN_NOT_ALLOWED_MESSAGE } from "./config"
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
 * above the tabs so that switching tabs does not close the socket, and so
 * obstacle alerts keep arriving whichever tab is open. The camera itself
 * runs while the session records, with or without this subscription.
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

  // Obstacle alerts follow the "Read answers aloud" setting and go through
  // the shared speech queue, which keeps them quiet while the microphone
  // records and plays the important ones right after. While a safety check
  // asks "Are you okay?", only high-priority warnings are said.
  const { readAloud, isRecording } = useVoice()
  const confirming = useOptionalSafety()?.state === "confirming"
  const canSpeak = useTtsAvailable()
  const speakAlerts = readAloud && canSpeak
  const alerts = useAnnouncements(frame, { speak: speakAlerts, hazardsOnly: confirming })

  // Screen readers get every warning this page did not say aloud, and
  // normal alerts only when the page is not speaking them itself, so
  // nothing routine is heard twice or recorded into a question. While the
  // microphone records nothing is announced either (a screen reader would
  // be picked up too): a warning the page will say after the recording is
  // left to the page, and any other urgent one is announced once the
  // recording ends.
  const latestAlert = alerts[0]
  const handledAlert = useRef(0)
  const deferred = useRef<string[]>([])
  useEffect(() => {
    if (!latestAlert || latestAlert.id === handledAlert.current) return
    handledAlert.current = latestAlert.id
    if (latestAlert.spoken) return
    if (latestAlert.priority === "high") {
      if (!isRecording) announce(latestAlert.text, { assertive: true })
      else if (!speakAlerts) deferred.current = [...deferred.current.slice(-2), latestAlert.text]
    } else if (!speakAlerts && !isRecording && !confirming) {
      announce(latestAlert.text)
    }
  }, [latestAlert, speakAlerts, isRecording, confirming, announce])

  useEffect(() => {
    if (isRecording || deferred.current.length === 0) return
    const waiting = deferred.current
    deferred.current = []
    announce(waiting.join(" "), { assertive: true })
  }, [isRecording, announce])

  // Tell screen-reader users about connection changes once, not per frame
  // or per retry. "Healthy" means frames are flowing: the server accepts
  // the socket before it tries the camera, so an open socket alone is not.
  const healthy = state === "open" && camera === "connected"
  const wasHealthy = useRef(false)
  const reportedProblem = useRef<StreamState | null>(null)
  const previousCamera = useRef<CameraState>(null)
  useEffect(() => {
    if (healthy) {
      // A phone camera coming back has its own message below.
      if (!wasHealthy.current && previousCamera.current !== "reconnecting")
        announce("Camera connected.")
      wasHealthy.current = true
      reportedProblem.current = null
      return
    }
    const lost = wasHealthy.current
    wasHealthy.current = false
    if (state === reportedProblem.current) return
    if (state === "reconnecting" && lost) {
      announce("Camera connection lost. Reconnecting.")
    } else if (state === "camera_error" && reportedProblem.current !== "camera_error") {
      announce("The camera could not be opened. Retrying.", { assertive: true })
    } else if (state === "not_found") {
      announce("The server no longer has this session.", { assertive: true })
    } else if (state === "not_recording") {
      announce("This session is no longer recording.", { assertive: true })
    } else if (state === "unauthorized") {
      announce("Access denied. Check the access token in Connection settings.", {
        assertive: true,
      })
    } else if (state === "forbidden_origin") {
      announce(ORIGIN_NOT_ALLOWED_MESSAGE, { assertive: true })
    } else {
      return
    }
    reportedProblem.current = state
  }, [healthy, state, announce])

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
