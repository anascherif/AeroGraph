"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { reportFall } from "./client"
import { FallDetector, type MotionSample } from "./fall-detector"

function sampleOf(e: DeviceMotionEvent): MotionSample | null {
  const a = e.accelerationIncludingGravity
  if (!a || a.x == null || a.y == null || a.z == null) return null
  return { t: e.timeStamp || performance.now(), x: a.x, y: a.y, z: a.z }
}

/**
 * Watch the phone's accelerometer and tell the server about a fall. The
 * server then asks "Are you okay?". ``onFall`` hears whether it got through,
 * so the page can sound the alarm itself when the laptop is unreachable.
 */
export function useFallDetection(enabled: boolean, onFall: (reported: boolean) => void): void {
  const onFallRef = useRef(onFall)
  useEffect(() => {
    onFallRef.current = onFall
  }, [onFall])

  useEffect(() => {
    if (!enabled || typeof window === "undefined" || !("DeviceMotionEvent" in window)) return
    const detector = new FallDetector()
    const handle = (e: DeviceMotionEvent) => {
      const sample = sampleOf(e)
      if (!sample || detector.push(sample) !== "fall") return
      reportFall("phone-accelerometer").then(
        () => onFallRef.current(true),
        () => onFallRef.current(false),
      )
    }
    window.addEventListener("devicemotion", handle)
    return () => window.removeEventListener("devicemotion", handle)
  }, [enabled])
}

/** iOS asks before giving motion data; Android doesn't. Call from a tap. */
export async function requestMotionPermission(): Promise<boolean> {
  const Motion = (typeof window !== "undefined" ? window.DeviceMotionEvent : undefined) as
    | (typeof DeviceMotionEvent & { requestPermission?: () => Promise<"granted" | "denied"> })
    | undefined
  if (!Motion) return false
  if (typeof Motion.requestPermission !== "function") return true
  try {
    return (await Motion.requestPermission()) === "granted"
  } catch {
    return false
  }
}

/** With ?record-motion=1: keep the samples so a sighted helper can save them as a test fixture. */
export function useMotionRecording(enabled: boolean): { count: number; save: (label: string) => void } {
  const samples = useRef<MotionSample[]>([])
  const [count, setCount] = useState(0)

  useEffect(() => {
    if (!enabled || typeof window === "undefined") return
    samples.current = []
    const handle = (e: DeviceMotionEvent) => {
      const sample = sampleOf(e)
      if (!sample) return
      samples.current.push(sample)
      if (samples.current.length % 50 === 0) setCount(samples.current.length)
    }
    window.addEventListener("devicemotion", handle)
    return () => window.removeEventListener("devicemotion", handle)
  }, [enabled])

  const save = useCallback((label: string) => {
    const t0 = samples.current[0]?.t ?? 0
    const body = {
      label,
      expected: null,
      samples: samples.current.map((s) => ({ ...s, t: Math.round(s.t - t0) })),
    }
    const url = URL.createObjectURL(new Blob([JSON.stringify(body)], { type: "application/json" }))
    const a = document.createElement("a")
    a.href = url
    a.download = `motion-${label || "trace"}-${Date.now()}.json`
    a.click()
    URL.revokeObjectURL(url)
    samples.current = []
    setCount(0)
  }, [])

  return { count, save }
}
