"use client"

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react"
import { openSocket, useApiConfig, WS_AUTH_CLOSE_CODES } from "./config"
import { parsePushMessage } from "./phone-events"
import type { PhoneEvent } from "./types"

// Sends this phone's back camera to the server (CAMERA_SOURCE=phone), so a
// phone in a chest pocket or on a lanyard is the camera, with no extra app.

export type PhoneCameraState =
  | "off"
  | "starting"
  | "streaming"
  | "denied"
  | "unsupported"
  | "not-phone-source"
  | "unauthorized"
  | "reconnecting"

const FRAME_WIDTH = 640
const PHOTO_SIDE = 2000
const PHOTO_TIMEOUT_MS = 4000
const JPEG_QUALITY = 0.7
const MAX_FPS = 6
const RECONNECT_MS = 2000
// Matches backend/api/phone.py.
const WS_NOT_PHONE_SOURCE = 4409

const noSubscribe = () => () => {}
const cameraApi = () => Boolean(navigator.mediaDevices?.getUserMedia)
// The prerender can't know; assuming support keeps its text the same as the
// phone's first render, and React switches after hydration if needed.
const cameraApiOnServer = () => true

export interface PhoneCamera {
  state: PhoneCameraState
  /** Frames the server accepted in the last second. */
  fps: number
  /** One full-resolution photo for reading print, or null without a camera. */
  takePhoto: () => Promise<Blob | null>
}

type StillCamera = { takePhoto: () => Promise<Blob> }

/** A still has several times the video's detail; not every phone gives one. */
async function stillOf(video: HTMLVideoElement): Promise<CanvasImageSource & { width: number; height: number }> {
  const track = (video.srcObject as MediaStream | null)?.getVideoTracks()[0]
  const Still = (window as unknown as { ImageCapture?: new (t: MediaStreamTrack) => StillCamera }).ImageCapture
  if (track && Still) {
    try {
      const late = new Promise<never>((_, reject) => setTimeout(() => reject(new Error("slow camera")), PHOTO_TIMEOUT_MS))
      return await createImageBitmap(await Promise.race([new Still(track).takePhoto(), late]))
    } catch {
      // Falls through to the video picture.
    }
  }
  return createImageBitmap(video)
}

async function photoFrom(video: HTMLVideoElement): Promise<Blob | null> {
  if (!video.videoWidth) return null
  const still = await stillOf(video)
  const scale = Math.min(1, PHOTO_SIDE / Math.max(still.width, still.height))
  const canvas = document.createElement("canvas")
  canvas.width = Math.round(still.width * scale)
  canvas.height = Math.round(still.height * scale)
  canvas.getContext("2d")?.drawImage(still, 0, 0, canvas.width, canvas.height)
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88))
}

/** ``onEvent`` gets what the server pushes back: walk, place, changes, warnings, nearby things. */
export function usePhoneCamera(enabled: boolean, onEvent?: (e: PhoneEvent) => void): PhoneCamera {
  const [state, setState] = useState<PhoneCameraState>("starting")
  const [fps, setFps] = useState(0)
  const { key } = useApiConfig()
  const sent = useRef<number[]>([])
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const takePhoto = useCallback(async () => (videoRef.current ? photoFrom(videoRef.current) : null), [])
  const supported = useSyncExternalStore(noSubscribe, cameraApi, cameraApiOnServer)
  const onEventRef = useRef(onEvent)
  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    // Plain http:// on a LAN address: the browser hides the camera.
    if (!enabled || !navigator.mediaDevices?.getUserMedia) return

    let stopped = false
    let stream: MediaStream | null = null
    let socket: WebSocket | null = null
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined
    let frameTimer: ReturnType<typeof setTimeout> | undefined
    let lastSent = 0
    const video = document.createElement("video")
    video.muted = true
    video.playsInline = true
    const canvas = document.createElement("canvas")

    const sendFrame = () => {
      if (stopped || !socket || socket.readyState !== WebSocket.OPEN) return
      const w = video.videoWidth
      const h = video.videoHeight
      if (!w || !h) {
        frameTimer = setTimeout(sendFrame, 100)
        return
      }
      const scale = Math.min(1, FRAME_WIDTH / w)
      canvas.width = Math.round(w * scale)
      canvas.height = Math.round(h * scale)
      canvas.getContext("2d")?.drawImage(video, 0, 0, canvas.width, canvas.height)
      canvas.toBlob(
        (blob) => {
          if (stopped || !blob || socket?.readyState !== WebSocket.OPEN) return
          lastSent = performance.now()
          socket.send(blob)
        },
        "image/jpeg",
        JPEG_QUALITY,
      )
    }

    // The next frame goes after the server acknowledged the last one, so a
    // slow link sends fewer, fresher frames instead of a growing backlog.
    const onMessage = (event: MessageEvent) => {
      const msg = parsePushMessage(String(event.data))
      if (!msg) return
      if (msg.type !== "ack") {
        onEventRef.current?.(msg)
        return
      }
      if (msg.ok) {
        const now = performance.now()
        sent.current = [...sent.current.filter((t) => now - t < 1000), now]
        setState("streaming")
      }
      const wait = Math.max(0, 1000 / MAX_FPS - (performance.now() - lastSent))
      frameTimer = setTimeout(sendFrame, wait)
    }

    const connect = () => {
      if (stopped) return
      try {
        socket = openSocket("/v1/camera/push")
      } catch {
        setState("unauthorized")
        return
      }
      socket.onopen = () => sendFrame()
      socket.onmessage = onMessage
      socket.onclose = (event) => {
        if (stopped) return
        if (event.code === WS_NOT_PHONE_SOURCE) return setState("not-phone-source")
        if (WS_AUTH_CLOSE_CODES.has(event.code)) return setState("unauthorized")
        setState("reconnecting")
        reconnectTimer = setTimeout(connect, RECONNECT_MS)
      }
    }

    // A screen that turns off stops the camera; keep it on while walking.
    let wakeLock: { release: () => Promise<void> } | null = null
    const keepAwake = async () => {
      try {
        const nav = navigator as Navigator & {
          wakeLock?: { request: (type: "screen") => Promise<{ release: () => Promise<void> }> }
        }
        if (document.visibilityState === "visible" && nav.wakeLock) {
          wakeLock = await nav.wakeLock.request("screen")
        }
      } catch {
        // Battery saver can refuse; the camera then stops with the screen.
      }
    }
    document.addEventListener("visibilitychange", keepAwake)

    navigator.mediaDevices
      .getUserMedia({
        video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      })
      .then(async (media) => {
        if (stopped) {
          media.getTracks().forEach((t) => t.stop())
          return
        }
        stream = media
        video.srcObject = media
        await video.play().catch(() => undefined)
        videoRef.current = video
        void keepAwake()
        connect()
      })
      .catch(() => {
        if (!stopped) setState("denied")
      })

    const fpsTimer = setInterval(() => {
      const now = performance.now()
      sent.current = sent.current.filter((t) => now - t < 1000)
      setFps(sent.current.length)
    }, 1000)

    return () => {
      stopped = true
      videoRef.current = null
      // The next walk starts from "starting".
      setState("starting")
      setFps(0)
      clearTimeout(reconnectTimer)
      clearTimeout(frameTimer)
      clearInterval(fpsTimer)
      document.removeEventListener("visibilitychange", keepAwake)
      void wakeLock?.release().catch(() => undefined)
      socket?.close()
      stream?.getTracks().forEach((t) => t.stop())
      video.srcObject = null
    }
  }, [enabled, key])

  if (!enabled) return { state: "off", fps: 0, takePhoto }
  if (!supported) return { state: "unsupported", fps: 0, takePhoto }
  return { state, fps, takePhoto }
}
