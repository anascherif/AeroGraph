"use client"

import { Keyboard } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { MAX_RECORDING_SECONDS, useVoice } from "@/lib/aerograph/voice-context"

const SHORTCUTS: { keys: string[]; action: string; voice: boolean }[] = [
  {
    keys: ["Space"],
    action: "Hold to ask a question by voice, release to send. Works when no button or field has focus.",
    voice: true,
  },
  {
    keys: ["Alt", "V"],
    action: "Start a voice question, press again to send. Works anywhere.",
    voice: true,
  },
  {
    keys: ["Alt", "O"],
    action: "Answer \"I'm okay\" during a safety check.",
    voice: false,
  },
  {
    keys: ["Esc"],
    action: "Stop reading an answer aloud, or cancel a recording. Safety prompts keep playing.",
    voice: false,
  },
]

export function ShortcutsHelp() {
  const { voiceSupported } = useVoice()
  const shortcuts = voiceSupported ? SHORTCUTS : SHORTCUTS.filter((s) => !s.voice)
  return (
    <Popover>
      <PopoverTrigger
        render={<Button variant="outline" size="icon" aria-label="Keyboard shortcuts" />}
      >
        <Keyboard aria-hidden />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80" aria-labelledby="shortcuts-title">
        <h2 id="shortcuts-title" className="text-base font-bold">
          Keyboard shortcuts
        </h2>
        <dl className="flex flex-col gap-3">
          {shortcuts.map(({ keys, action }) => (
            <div key={action} className="flex flex-col gap-1">
              <dt className="flex items-center gap-1">
                {keys.map((k, i) => (
                  <span key={k} className="flex items-center gap-1">
                    {i > 0 && <span aria-hidden>+</span>}
                    <kbd className="rounded-md border border-border bg-secondary px-2 py-0.5 font-mono text-sm font-semibold">
                      {k}
                    </kbd>
                  </span>
                ))}
              </dt>
              <dd className="text-sm text-muted-foreground">{action}</dd>
            </div>
          ))}
        </dl>
        {voiceSupported ? (
          <p className="border-t border-border pt-3 text-sm text-muted-foreground">
            Voice questions stop by themselves after {MAX_RECORDING_SECONDS} seconds. While a
            safety check asks &ldquo;Are you okay?&rdquo;, what you say is sent as your answer.
          </p>
        ) : (
          <p className="border-t border-border pt-3 text-sm text-muted-foreground">
            Voice shortcuts are off because the browser can&apos;t use the microphone here.
            Voice needs https or localhost; a page opened over plain http from another device
            can&apos;t record.
          </p>
        )}
      </PopoverContent>
    </Popover>
  )
}
