"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { holdSpeech } from "./tts"

export interface UseRecorderOptions {
  /** Recording stops itself after this many seconds. */
  maxSeconds?: number
  /** Called once when the time limit is reached; usually calls stop(). */
  onMaxDuration?: () => void
}

export interface UseRecorderResult {
  isRecording: boolean
  seconds: number
  /** False when the browser has no MediaRecorder or no microphone API
   * (for example a page served over plain http from another machine). */
  supported: boolean
  start: () => Promise<void>
  stop: () => Promise<Blob | null>
  cancel: () => void
}

// Ordered by preference; the first one the browser can record is used.
const MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/ogg;codecs=opus",
  "audio/mp4",
]

function pickMimeType(): string | undefined {
  if (typeof MediaRecorder === "undefined" || !MediaRecorder.isTypeSupported) {
    return undefined
  }
  return MIME_CANDIDATES.find((t) => MediaRecorder.isTypeSupported(t))
}

export function useRecorder(options: UseRecorderOptions = {}): UseRecorderResult {
  const { maxSeconds = 30 } = options
  const [isRecording, setIsRecording] = useState(false)
  const [seconds, setSeconds] = useState(0)
  const [supported, setSupported] = useState(false)
  const recorderRef = useRef<MediaRecorder | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const streamRef = useRef<MediaStream | null>(null)
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  // The page keeps quiet while the microphone is open, so its own voice
  // does not end up in the recording; important speech plays afterwards.
  const releaseSpeechRef = useRef<(() => void) | null>(null)
  const startingRef = useRef(false)
  const mountedRef = useRef(true)
  const onMaxRef = useRef(options.onMaxDuration)
  useEffect(() => {
    onMaxRef.current = options.onMaxDuration
  }, [options.onMaxDuration])

  useEffect(() => {
    setSupported(
      typeof navigator !== "undefined" &&
        !!navigator.mediaDevices?.getUserMedia &&
        typeof window !== "undefined" &&
        "MediaRecorder" in window,
    )
  }, [])

  const releaseStream = useCallback(() => {
    if (timerRef.current) clearInterval(timerRef.current)
    timerRef.current = null
    streamRef.current?.getTracks().forEach((t) => t.stop())
    streamRef.current = null
    releaseSpeechRef.current?.()
    releaseSpeechRef.current = null
  }, [])

  const cancel = useCallback(() => {
    const recorder = recorderRef.current
    recorderRef.current = null
    if (recorder && recorder.state !== "inactive") {
      recorder.ondataavailable = null
      recorder.onstop = null
      recorder.stop()
    }
    releaseStream()
    chunksRef.current = []
    if (mountedRef.current) {
      setIsRecording(false)
      setSeconds(0)
    }
  }, [releaseStream])

  const start = useCallback(async () => {
    if (recorderRef.current || startingRef.current) return
    startingRef.current = true
    releaseSpeechRef.current?.()
    releaseSpeechRef.current = holdSpeech()
    try {
      let stream: MediaStream
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      } catch (err) {
        releaseStream()
        throw err
      }
      if (!mountedRef.current) {
        stream.getTracks().forEach((t) => t.stop())
        releaseStream()
        return
      }
      streamRef.current = stream
      let recorder: MediaRecorder
      try {
        const mimeType = pickMimeType()
        recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
        chunksRef.current = []
        recorder.ondataavailable = (e) => {
          if (e.data.size > 0) chunksRef.current.push(e.data)
        }
        recorder.start()
      } catch (err) {
        // Without this the microphone would stay on (and the browser's
        // recording indicator lit) after a failed start.
        releaseStream()
        throw err
      }
      recorderRef.current = recorder
      setIsRecording(true)
      setSeconds(0)
      const startedAt = Date.now()
      let limitReported = false
      timerRef.current = setInterval(() => {
        const elapsed = Math.floor((Date.now() - startedAt) / 1000)
        setSeconds(elapsed)
        if (elapsed >= maxSeconds && !limitReported) {
          limitReported = true
          if (onMaxRef.current) onMaxRef.current()
          else cancel()
        }
      }, 250)
    } finally {
      startingRef.current = false
    }
  }, [cancel, maxSeconds, releaseStream])

  const stop = useCallback((): Promise<Blob | null> => {
    const recorder = recorderRef.current
    if (!recorder || recorder.state === "inactive") return Promise.resolve(null)
    recorderRef.current = null
    return new Promise((resolve) => {
      recorder.onstop = () => {
        const blob = new Blob(chunksRef.current, {
          type: recorder.mimeType || "audio/webm",
        })
        chunksRef.current = []
        releaseStream()
        if (mountedRef.current) {
          setIsRecording(false)
          setSeconds(0)
        }
        resolve(blob.size > 0 ? blob : null)
      }
      recorder.stop()
    })
  }, [releaseStream])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      cancel()
    }
  }, [cancel])

  return { isRecording, seconds, supported, start, stop, cancel }
}
