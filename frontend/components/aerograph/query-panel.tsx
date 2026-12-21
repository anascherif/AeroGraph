"use client"

import {
  Brain,
  History,
  Keyboard,
  Loader2,
  MessagesSquare,
  Mic,
  Send,
  Server,
  Volume2,
} from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { formatTime } from "@/lib/aerograph/format"
import { useSession } from "@/lib/aerograph/session-context"
import { speak, useTtsAvailable } from "@/lib/aerograph/tts"
import { useVoice } from "@/lib/aerograph/voice-context"
import { EmptyState } from "./empty-state"
import { VoiceButton } from "./voice-button"

const SUGGESTIONS = [
  "What's in front of me?",
  "Is there anything on the table?",
  "Where did I leave my cup?",
  "Is anything in my way?",
]

export function QueryPanel() {
  const { active } = useSession()
  const {
    log,
    busy,
    isRecording,
    recordingSeconds,
    ask,
    readAloud,
    setReadAloud,
    serverSpeak,
    setServerSpeak,
    scopeLocation,
    setScopeLocation,
    voiceSupported,
  } = useVoice()
  const [question, setQuestion] = useState("")
  const canSpeak = useTtsAvailable()

  async function submit(text: string) {
    if (busy) return
    const ok = await ask(text)
    if (ok) setQuestion("")
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_22rem]">
      <div className="flex flex-col gap-6">
        <section
          aria-labelledby="ask-form-title"
          className="rounded-2xl border border-border bg-card p-5"
        >
          <h3 id="ask-form-title" className="sr-only">
            Your question
          </h3>
          <form
            aria-busy={busy}
            onSubmit={(e) => {
              e.preventDefault()
              void submit(question)
            }}
          >
            <Label htmlFor="question" className="mb-2 block text-base font-semibold">
              Type a question
            </Label>
            <div className="flex flex-col gap-2 sm:flex-row">
              <Input
                id="question"
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="What's on my left?"
                autoComplete="off"
                readOnly={busy}
                className="flex-1"
              />
              <div className="flex gap-2">
                <Button
                  type="submit"
                  className="flex-1 sm:flex-none"
                  disabled={busy || !question.trim()}
                  focusableWhenDisabled
                >
                  {busy && !isRecording ? (
                    <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden />
                  ) : (
                    <Send aria-hidden />
                  )}
                  Ask
                </Button>
                <VoiceButton />
              </div>
            </div>
          </form>

          <p className="mt-3 text-sm text-muted-foreground" aria-hidden={isRecording}>
            {isRecording ? (
              <span className="font-semibold text-danger">
                Listening… {recordingSeconds}s. Press the button again, or release Space, to send.
              </span>
            ) : voiceSupported ? (
              <>
                <Keyboard className="mr-1 inline size-4 align-text-bottom" aria-hidden />
                Or hold Space, or press Alt+V, to ask by voice from any tab.
              </>
            ) : (
              "Voice questions need the dashboard to be opened over https or on this computer (localhost)."
            )}
          </p>

          <div className="mt-4 flex flex-wrap gap-2" role="group" aria-label="Example questions">
            {SUGGESTIONS.map((s) => (
              <Button
                key={s}
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void submit(s)}
                disabled={busy}
                focusableWhenDisabled
                className="rounded-full font-medium"
              >
                {s}
              </Button>
            ))}
          </div>
        </section>

        <section aria-labelledby="answers-title" className="flex flex-col gap-3">
          <h3 id="answers-title" className="text-lg font-bold">
            Answers
          </h3>
          {log.length === 0 ? (
            <EmptyState
              icon={MessagesSquare}
              title="No questions yet"
              level={4}
              compact
              description="Ask something above, or try one of the examples. Answers are read aloud when that setting is on."
            />
          ) : (
            <ol className="flex flex-col gap-3">
              {log.map((e) => (
                <li key={e.id} className="rounded-2xl border border-border bg-card p-5">
                  <p className="flex items-center gap-2 text-base font-semibold text-muted-foreground">
                    {e.voice ? (
                      <Mic className="size-4 shrink-0" aria-hidden />
                    ) : (
                      <Keyboard className="size-4 shrink-0" aria-hidden />
                    )}
                    <span className="sr-only">{e.voice ? "You said:" : "You asked:"}</span>
                    <span>{e.question || "(couldn't make out the question)"}</span>
                    <span className="ml-auto shrink-0 text-sm font-normal">
                      {formatTime(e.askedAt)}
                    </span>
                  </p>
                  <p className="mt-2 text-pretty text-xl leading-relaxed">{e.answer}</p>
                  <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2">
                    {e.source && (
                      <span className="inline-flex items-center gap-1.5 text-sm text-muted-foreground">
                        {e.source === "memory" ? (
                          <History className="size-4" aria-hidden />
                        ) : (
                          <Brain className="size-4" aria-hidden />
                        )}
                        {e.source === "memory" ? "From memory" : "From the language model"}
                      </span>
                    )}
                    {e.spokenOnServer && (
                      <span className="inline-flex items-center gap-1.5 text-sm text-muted-foreground">
                        <Server className="size-4" aria-hidden />
                        Spoken on the AeroGraph computer
                      </span>
                    )}
                    {canSpeak && (
                      <Button variant="ghost" size="sm" onClick={() => speak(e.answer, { level: "answer" })}>
                        <Volume2 aria-hidden />
                        Read aloud
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>

      <aside
        aria-labelledby="ask-settings-title"
        className="flex h-fit flex-col gap-5 rounded-2xl border border-border bg-card p-5"
      >
        <h3 id="ask-settings-title" className="text-lg font-bold">
          Settings
        </h3>

        <div className="flex flex-col gap-2">
          <p className="text-base font-semibold">Answers come from</p>
          <p className="rounded-xl bg-secondary/60 p-3 text-base">
            {active ? (
              <>
                The session at <span className="font-semibold">{active.locationName}</span> that
                is recording now.
              </>
            ) : (
              <span className="text-muted-foreground">
                Everything remembered so far. Name a place below to narrow it down.
              </span>
            )}
          </p>
          <Label htmlFor="scope-location" className="mt-1">
            Only this place (optional)
          </Label>
          <Input
            id="scope-location"
            value={scopeLocation}
            onChange={(e) => setScopeLocation(e.target.value)}
            placeholder="Kitchen"
            autoComplete="off"
          />
        </div>

        <div className="flex flex-col gap-4 border-t border-border pt-4">
          <div className="flex items-start justify-between gap-3">
            <Label htmlFor="read-aloud" className="block cursor-pointer text-base">
              Read answers aloud
              <span className="mt-1 block text-sm font-normal text-muted-foreground">
                {canSpeak
                  ? "Answers and obstacle alerts, in this device's voice. Esc stops it."
                  : "This browser can't speak."}
              </span>
            </Label>
            <Switch
              id="read-aloud"
              checked={readAloud && canSpeak}
              disabled={!canSpeak}
              onCheckedChange={setReadAloud}
            />
          </div>
          <div className="flex items-start justify-between gap-3">
            <Label htmlFor="server-speak" className="block cursor-pointer text-base">
              Speak on the AeroGraph computer
              <span className="mt-1 block text-sm font-normal text-muted-foreground">
                For voice questions, play the answer on the computer&apos;s speaker instead.
              </span>
            </Label>
            <Switch id="server-speak" checked={serverSpeak} onCheckedChange={setServerSpeak} />
          </div>
        </div>
      </aside>
    </div>
  )
}
