"use client"

import { Keyboard } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { MAX_RECORDING_SECONDS } from "@/lib/aerograph/voice-context"

const SHORTCUTS: { keys: string[]; action: string }[] = [
  {
    keys: ["Space"],
    action: "Hold to ask a question by voice, release to send. Works when no button or field has focus.",
  },
  { keys: ["Alt", "V"], action: "Start a voice question, press again to send. Works anywhere." },
  { keys: ["Esc"], action: "Stop reading aloud, or cancel a recording." },
]

export function ShortcutsHelp() {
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
          {SHORTCUTS.map(({ keys, action }) => (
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
        <p className="border-t border-border pt-3 text-sm text-muted-foreground">
          Voice questions stop by themselves after {MAX_RECORDING_SECONDS} seconds.
        </p>
      </PopoverContent>
    </Popover>
  )
}
