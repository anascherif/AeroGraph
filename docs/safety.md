# Safety monitor

The body-worn camera signature of a fall or distress event — sudden motion silence + downward tilt + brightness drop — is detected by three cheap orthogonal signals fused into a debounced candidate:

- **Motion energy** — `cv2.absdiff` + `cv2.mean` over a 60s rolling window.
- **Vertical tilt** — Farneback optical flow on an 80×80 subsampled frame (skipped every other frame for CPU budget).
- **Brightness drop** — exponential moving average of the grey-frame mean.

**Fusion rule:** ≥2 of 3 signals flagged for ≥8s, AND the user was moving within the last 60s → candidate fires. The "was moving" guard is the key anti-false-alarm measure: a user sitting still reading for 5 minutes is normal; a user who was walking a minute ago and is now motionless is not.

**State machine:**

```
MONITORING ──(candidate fires)──► CONFIRMING ──(no answer in 30s, or "help")──► ESCALATING ──► COOLDOWN ──(60s)──► MONITORING
                                       │                                                        ▲
                                       └──────── "I'm okay" (voice or button) ──────────────────┘
```

**Answers.** Cancelling a real alert by mistake is the worst outcome, so an answer cancels only when every word in it belongs to a short reassurance: "I'm okay", "no, I'm fine, thanks", "nope, all good", "I'm fine, no need to call anyone", "ça va", "je vais bien", "labas". Anything else keeps waiting, so "I'm fine, I'm lying on the floor", "it's okay, I'm trapped", "I'm okay-ish", "okay so…" (cut off), "am I okay" and "it's okay to feel sad, said the man on the radio" never cancel. "Stop", "cancel" and "never mind" do not cancel either, because "Stop it!" may be shouted at an attacker; "stop it", "get off me" and "leave me alone" escalate. Words of distress ("help", "I fell", "call my son", "I'm not okay", "yeah no") escalate at once, and once the wearer has asked for help in a check, a later "I'm okay" no longer cancels it. Our own prompt picked up by the microphone is ignored, but "help" said next to it still escalates. Unclear answers are asked again, and the alert goes out when the 30 seconds run out. English, French and Tunisian Arabic answers are understood; the full table of tested phrases is in `backend/test_safety_phrase_table.py`.

Once escalation has started it cannot be cancelled: messages may already be on their way. Every contact and channel is sent in parallel with its own time limit, and an alert only counts as sent when at least one message was actually delivered; a send that ran out of time is recorded as possibly delivered, not as failed. The wearer always hears how it ended. If they then say they're okay, they hear that help is on the way and, when a text channel reached someone, can say "tell my contacts I'm okay" (or press the dashboard button) to send those contacts a short update. Push-to-talk on the dashboard reaches the safety monitor for this too; words that are not about the alert are answered as an ordinary question.

**Who speaks.** The backend says the prompts on its own speaker (turn this off with `AEROGRAPH_SAFETY_SERVER_SPEECH=0`), and every prompt and outcome is also sent to the dashboard. The dashboard says them with the browser's voice when the backend's speaker is off or the dashboard runs on another machine, so one computer never says "Are you okay?" twice. A recording is routed by what was open when it started: a question begun just before a check is still a question.

The confirmation worker runs in a daemon thread and is wrapped in a try/finally watchdog so an unhandled exception recovers to COOLDOWN — the monitor never wedges in CONFIRMING.

State transitions are lock-guarded and source-state-validated: illegal transitions (e.g., ESCALATING → MONITORING) are rejected with a warning instead of silently wedging the state machine.
