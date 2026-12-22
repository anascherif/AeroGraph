// "Teach me": two minutes of speech and sounds, one step at a time.

export type Cue = "listening" | "done" | "warning" | "beacon" | "arrived" | "lost"

export interface Step {
  text: string
  cue?: Cue
}

export const STEPS: readonly Step[] = [
  { text: "Here is how I work. To stop this lesson, tap the Ask button and say stop." },
  { text: "Wear the phone on your chest, with the camera facing ahead. I start by myself." },
  { text: "The top half of the screen is one big Ask button. Tap it, wait for this sound, and speak.", cue: "listening" },
  { text: "Tap again when you are done. You will hear this.", cue: "done" },
  { text: "Try: what is around me? Or: where are my keys? Or: read this to me." },
  { text: "Say: take me to my cup, and I give you directions. This beep comes from the side it is on, and gets faster as you get closer.", cue: "beacon" },
  { text: "This means you have arrived.", cue: "arrived" },
  { text: "Then hold out your open hand, and I lead it to small things: a little right, reach forward." },
  { text: "This sound and buzz mean something is in your way. It comes from the side it is on.", cue: "warning" },
  { text: "I can miss glass, stairs and low things. When I say nothing, it does not mean there is nothing. Always use your cane or your dog." },
  { text: "To teach me your things, say: remember this as my keys. Then hold them up to the camera." },
  { text: "This means I lost the laptop, and I can't warn you until it is back.", cue: "lost" },
  { text: "If you need someone, tap Ask and say help. You have five seconds to cancel by tapping the screen. Then I message your emergency contacts. To try it without telling anyone, say: practice help." },
  { text: "You can also say: repeat, slower, faster, shorter answers, or be quiet. To hear this again, say: teach me. That's all." },
]

export interface TutorialDeps {
  say: (text: string) => void
  show: (cue: Cue) => void
  /** Resolves when the last words have been spoken. */
  finished: () => Promise<void>
  cancelled: () => boolean
}

/** True when it reached the end. */
export async function runTutorial({ say, show, finished, cancelled }: TutorialDeps): Promise<boolean> {
  for (const step of STEPS) {
    if (cancelled()) return false
    say(step.text)
    await finished()
    if (cancelled()) return false
    if (step.cue) {
      show(step.cue)
      await finished()
    }
  }
  return true
}
