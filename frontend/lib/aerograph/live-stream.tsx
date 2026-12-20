"use client"

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react"
import { useAnnounce } from "./announcer"
import { useSession } from "./session-context"
import type { StreamFrameMessage } from "./types"
import { type StreamState, useStream } from "./use-stream"

interface LiveStatus {
  state: StreamState
  retryInSeconds: number | null
  retry: () => void
  /** Whether frames carry the camera image (otherwise boxes only). */
  showCamera: boolean
  setShowCamera: (show: boolean) => void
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
 * backend stops the camera when its last subscriber leaves).
 */
export function LiveStreamProvider({ children }: { children: React.ReactNode }) {
  const { active } = useSession()
  const [showCamera, setShowCamera] = useState(false)
  const { state, frame, fps, retryInSeconds, retry } = useStream(
    active?.sessionId ?? null,
    showCamera,
    Boolean(active),
  )

  // Tell screen-reader users about connection changes once, not per frame.
  const announce = useAnnounce()
  const previous = useRef<StreamState>("idle")
  useEffect(() => {
    const before = previous.current
    previous.current = state
    if (state === before) return
    if (state === "open" && before !== "open") announce("Camera connected.")
    else if (state === "reconnecting" && before === "open")
      announce("Camera connection lost. Reconnecting.")
    else if (state === "not_found")
      announce("The server no longer has this session.", { assertive: true })
    else if (state === "unauthorized")
      announce("The server refused the access token.", { assertive: true })
  }, [state, announce])

  const status = useMemo(
    () => ({ state, retryInSeconds, retry, showCamera, setShowCamera }),
    [state, retryInSeconds, retry, showCamera],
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
