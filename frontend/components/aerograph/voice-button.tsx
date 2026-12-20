"use client"

import { Loader2, Mic, MicOff, Square } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MAX_RECORDING_SECONDS, useVoice } from "@/lib/aerograph/voice-context"
import { cn } from "@/lib/utils"

/**
 * Push-to-talk available from every tab. The accessible name stays the same
 * and aria-pressed carries the state, so screen readers say
 * "Ask by voice, toggle button, pressed" while recording.
 */
export function VoiceButton({ className }: { className?: string }) {
  const { voiceSupported, isRecording, recordingSeconds, busy, toggleVoice } = useVoice()

  if (!voiceSupported) {
    return (
      <Button
        variant="outline"
        size="icon"
        className={className}
        disabled
        aria-label="Voice questions unavailable: the browser blocks the microphone on this connection"
        title="Microphone needs https or localhost"
      >
        <MicOff aria-hidden />
      </Button>
    )
  }

  const remaining = MAX_RECORDING_SECONDS - recordingSeconds

  return (
    <Button
      variant={isRecording ? "destructive" : "default"}
      onClick={toggleVoice}
      aria-pressed={isRecording}
      aria-keyshortcuts="Alt+V"
      aria-label="Ask by voice"
      className={cn("min-w-11 px-3 sm:px-4", className)}
    >
      {isRecording ? (
        <Square className="size-4 fill-current" aria-hidden />
      ) : busy ? (
        <Loader2 className="size-5 animate-spin motion-reduce:animate-none" aria-hidden />
      ) : (
        <Mic className="size-5" aria-hidden />
      )}
      <span className="hidden sm:inline">Ask by voice</span>
      {isRecording && (
        <span
          className="rounded-md bg-danger-foreground/15 px-1.5 font-mono text-sm tabular-nums"
          aria-hidden
        >
          {remaining}s
        </span>
      )}
    </Button>
  )
}
