"use client"

import { useEffect, useRef, useState } from "react"
import type { Detection } from "@/lib/aerograph/types"

// Distinct box colours that stay readable on the dark background.
const PALETTE = [
  "#f5b73d", // amber
  "#5cc8ff", // sky
  "#5fd6a0", // green
  "#ff8a5c", // orange
  "#ff6b6b", // red
  "#8ad6d0", // teal
  "#e6d15c", // yellow
]

export function colorForClass(name: string): string {
  let hash = 0
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) >>> 0
  }
  return PALETTE[hash % PALETTE.length]
}

interface Props {
  detections: Detection[]
  frameShape: [number, number] // [height, width]
  /** Text alternative describing what the boxes show. */
  label: string
}

/**
 * Abstract "radar" rendering of detections: boxes on a dark grid, scaled to
 * the camera frame. No camera imagery is shown.
 */
export function DetectionCanvas({ detections, frameShape, label }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [size, setSize] = useState({ w: 0, h: 0 })
  const [fh, fw] = frameShape

  // Redraw when the canvas is resized (window resize, layout changes).
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      setSize((s) => (s.w === width && s.h === height ? s : { w: width, h: height }))
    })
    observer.observe(canvas)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    const { w: W, h: H } = size
    if (!canvas || !fw || !fh || !W || !H) return
    const ctx = canvas.getContext("2d")
    if (!ctx) return

    const dpr = window.devicePixelRatio || 1
    canvas.width = Math.round(W * dpr)
    canvas.height = Math.round(H * dpr)
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, W, H)

    const sx = W / fw
    const sy = H / fh

    // Grid, with the left / ahead / right thirds the text descriptions use.
    ctx.strokeStyle = "rgba(255,255,255,0.06)"
    ctx.lineWidth = 1
    const step = W / 12
    for (let x = step; x < W; x += step) {
      ctx.beginPath()
      ctx.moveTo(x, 0)
      ctx.lineTo(x, H)
      ctx.stroke()
    }
    for (let y = step; y < H; y += step) {
      ctx.beginPath()
      ctx.moveTo(0, y)
      ctx.lineTo(W, y)
      ctx.stroke()
    }
    ctx.strokeStyle = "rgba(255,255,255,0.16)"
    ctx.setLineDash([6, 6])
    ctx.beginPath()
    ctx.moveTo(W * 0.36, 0)
    ctx.lineTo(W * 0.36, H)
    ctx.moveTo(W * 0.64, 0)
    ctx.lineTo(W * 0.64, H)
    ctx.stroke()
    ctx.setLineDash([])

    // Canvas fonts cannot use CSS variables, so resolve the page font.
    const family = getComputedStyle(canvas).fontFamily || "system-ui, sans-serif"
    ctx.font = `700 14px ${family}`
    ctx.textBaseline = "bottom"

    for (const d of detections) {
      const [x1, y1, x2, y2] = d.bbox
      const rx = x1 * sx
      const ry = y1 * sy
      const rw = (x2 - x1) * sx
      const rh = (y2 - y1) * sy
      const color = colorForClass(d.class)

      ctx.fillStyle = `${color}22`
      ctx.fillRect(rx, ry, rw, rh)
      ctx.strokeStyle = color
      ctx.lineWidth = 3
      ctx.strokeRect(rx, ry, rw, rh)

      const text = d.identity && d.identity_status === "confirmed" ? d.identity : d.class
      const padX = 6
      const labelH = 22
      const labelW = ctx.measureText(text).width + padX * 2
      const ly = ry > labelH ? ry : ry + rh + labelH
      const lx = Math.min(rx, W - labelW)
      ctx.fillStyle = color
      ctx.fillRect(lx, ly - labelH, labelW, labelH)
      ctx.fillStyle = "#141414"
      ctx.fillText(text, lx + padX, ly - 4)
    }
  }, [detections, fw, fh, size])

  return <canvas ref={canvasRef} className="size-full font-sans" role="img" aria-label={label} />
}
