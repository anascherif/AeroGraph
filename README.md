<p align="center">
  <img src="docs/header-banner.svg" alt="AeroGraph — Spatial memory engine for visually impaired users" width="100%">
</p>

# AeroGraph

**A spatial memory engine for visually impaired users.**

AeroGraph gives visually impaired users a "photographic memory" of their physical environment. It detects objects, remembers where they were, notices what's changed since the last visit, and answers natural-language questions about recent visual history — all through voice interaction. A body-worn safety monitor watches for distress signatures and escalates to emergency contacts across Telegram, WhatsApp, and optional Twilio voice calls when the user doesn't respond to a voice check.

Built for the [Assistive Innovation Challenge 2026](https://devpost.com).

---

## Features

### For the person using it (voice first)

- **Obstacle alerts while walking.** Every frame is checked for things in the way: furniture, people, vehicles, hazards. AeroGraph speaks short alerts such as "Chair ahead, within reach" or "Someone on your left, close by", only when something appears or comes closer, never more than one every 2.5 seconds. Urgent alerts interrupt whatever is being read.
- **"Where is my...?" with directions.** Ask "where did I leave my phone?" and get "Your phone is at 2 o'clock, close by, near the laptop", using clock positions, rough distances and how long ago they were seen. Everyday words work: phone, mug, sofa. Things the detector can't see yet, like keys or glasses, get an honest "I can't recognise keys yet" instead of a guess.
- **Works offline for the important questions.** "Where is..." and "what's around me?" are answered straight from the local memory, with no cloud call. Open questions go to a language model; if it is slow or unreachable, the answer still comes from memory and says so.
- **What changed since last time.** Coming back to a room, AeroGraph compares what it sees with the last visit and reads out a short summary, hazards first: new obstacles, moved and missing objects. Objects that are simply out of view are not called missing.
- **Push-to-talk.** Hold Space (or press Alt+V) on any tab to ask a question; answers are read aloud by default and Esc stops speech.
- **Safety check.** If the body-worn camera shows the signature of a fall, AeroGraph asks "Are you okay?" and gives 30 seconds to answer by voice or with a large "I'm okay" button. If nobody answers, or the answer asks for help, emergency contacts are alerted on Telegram and WhatsApp (and optionally a Twilio call).

### For family and judges (companion dashboard)

- **Live view** with detection boxes, spoken alerts and a camera status that announces drops and reconnects.
- **Safety** view with the monitor's status, a countdown and a large "I'm okay" button during a check, alert channel status, contacts and the incident log.
- **Sessions, Compare and Search** tabs to browse past visits, diff two visits and search keyframes by description.

### Engineering

- **Recording does not need the dashboard.** The camera starts with a session and keeps running until it stops, so memory, obstacle alerts and the safety monitor work with the dashboard closed.
- **CPU only, zero budget.** YOLO11n (ONNX) for detection, CLIP + ChromaDB for visual search, all local. The only network services are free tiers: NVIDIA NIM for the language model and Groq for speech-to-text. Without either key the app still runs, answering from memory and transcribing with local faster-whisper if it is installed.
- **Locked down when shared.** One token (`AEROGRAPH_AUTH_TOKEN`) protects every endpoint and WebSocket, writes and WebSockets from other websites are refused, ids are validated before they touch the disk, oversized bodies are refused before they are read, CORS is limited to the dashboard's origins, and logs keep out transcripts, answers, tokens and phone numbers.

---

## Architecture

```
Phone IP camera / webcam
         │
         ▼
┌──────────────────────────────┐
│ Camera loop (runs while a    │  newest frame only, reconnects with backoff
│ session records)             │
└──────────────┬───────────────┘
               ▼
┌──────────────────────────────┐
│ Detection + smoothing        │  YOLO11n ONNX on CPU, flicker filter
└──┬─────────┬─────────┬───────┘
   │         │         │
   ▼         ▼         ▼
 Spatial   Hazard    Safety monitor        CLIP keyframes
 memory    announcer (motion, tilt,        → ChromaDB
 (JSON     → frame    brightness)          (visual search)
 per       events    → voice check
 session)  → speech  → Telegram/WhatsApp
   │
   ▼
 Query engine: memory fast path for where/around questions,
 LLM (NVIDIA NIM) for the rest, memory fallback when it fails.
 Temporal diff: last visit vs now, spoken hazards-first summary.
```

---

## Tech Stack

| Component | Tool | Runs |
|-----------|------|------|
| Object detection | YOLO11n (ONNX) | Locally, ~5–15 FPS on CPU |
| Spatial memory | JSON manifest per session | Locally |
| Visual search | CLIP + ChromaDB (embedded) | Locally, loads in the background |
| Language model | NVIDIA NIM (GLM 5.1), OpenAI-compatible | Free cloud API, optional |
| Speech-to-text | Groq Whisper, faster-whisper fallback | Free cloud API, or locally |
| Text-to-speech | Browser speech in the dashboard; pyttsx3 / SAPI5 / eSpeak on the server | Locally |
| Backend | FastAPI | REST + WebSocket, `/v1` prefix |
| Frontend | Next.js 16 + React 19 + shadcn/ui + SWR | Tailwind v4, TypeScript |
| WhatsApp bridge | `whatsapp-web.js` | Locally, HTTP on 127.0.0.1:7878 |
| Safety signals | OpenCV (`absdiff`, Farneback optical flow, EMA) | Locally |

---

## Getting Started

**Prerequisites:** Python 3.10+, Node.js 20+, pnpm, and a phone with an IP camera app (or a laptop webcam).

### 1. Backend

```bash
git clone https://github.com/anascherif/AeroGraph.git
cd AeroGraph

# CPU builds of torch (for YOLO and CLIP) come from the PyTorch index, so
# install them first; on macOS see the note in the file.
pip install -r backend/requirements-visual.txt
pip install -r backend/requirements.txt

cp .env.example .env
# Optional: add NVIDIA_API_KEY and GROQ_API_KEY (both free), set CAMERA_SOURCE.

uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

**Camera source.** `CAMERA_SOURCE` takes a webcam index (`0`), a phone IP camera URL (for example `http://192.168.1.20:8080/video` from an IP Webcam app on the same Wi-Fi), or a path to a video file. A video file is for demos and testing without a phone: it plays in a loop at its own frame rate, so a recorded walk-through can stand in for a live camera. The camera runs exactly while a session records; stopping the session (from any device) ends every live view watching it and turns the camera off.

API docs at `http://localhost:8000/docs` (hidden once a token is set); full reference in `backend/API_REFERENCE.md`. `GET /health` shows what loaded (detector, visual search, safety channels).

**Security: set an access token.** Without `AEROGRAPH_AUTH_TOKEN` the API trusts anyone who can reach it, and the server logs a warning at startup. That is not only other devices: other programs and other user accounts on the same computer can reach `localhost` too, and could read the wearer's location and camera or interfere with safety alerts. Writes and WebSockets coming from other websites in your browser are refused either way. Set a token before relying on the safety monitor:

1. Generate one: `python -c "import secrets; print(secrets.token_hex(24))"`.
2. Put it in `.env` as `AEROGRAPH_AUTH_TOKEN=<token>` and restart the backend.
3. Paste the same token in the dashboard's Connection settings.

**Using it from a phone or another computer.** Start uvicorn with `--host 0.0.0.0`, set the token as above, and add the dashboard's address to `AEROGRAPH_CORS_ORIGINS`, e.g. `http://192.168.1.20:3000`. Only listed origins may send writes or open WebSockets. A page served by the backend itself (its own address) is also allowed, but only at `localhost`, a literal IP address such as `192.168.1.20`, or a host name listed in `AEROGRAPH_ALLOWED_HOSTS`; any other name could be pointed at this computer by a malicious website (DNS rebinding). If you reach the backend by a name such as `laptop.local`, add that name to `AEROGRAPH_ALLOWED_HOSTS`. Reads without a token stay open to any page that rebinds a name to this computer, which is one more reason to set the token.

### 2. Frontend (companion dashboard)

```bash
cd frontend
pnpm install
pnpm dev
```

Open `http://localhost:3000`, start a session, and the camera starts. Point the dashboard at another backend address in its API settings, or build with `NEXT_PUBLIC_AEROGRAPH_API`.

### 3. WhatsApp alerts (optional, free)

```bash
# 1. Generate a shared secret and put it in .env as WHATSAPP_BRIDGE_SECRET
python -c "import secrets; print(secrets.token_hex(24))"

# 2. Start the bridge (it reads the same .env)
cd notifier-whatsapp
npm install
node index.js
```

Scan `notifier-whatsapp/qr.png` from WhatsApp > Linked devices on the phone that should send the alerts. The bridge only listens on this machine and refuses requests without the secret; `WHATSAPP_BRIDGE_URL` must stay a localhost address.

### 4. Telegram alerts (optional, free)

Create a bot with @BotFather and set `TELEGRAM_BOT_TOKEN`. Each contact presses Start in a chat with the bot once and gives you their numeric chat id.

### 5. Twilio calls (optional, paid)

Set `TWILIO_SID`, `TWILIO_TOKEN` and `TWILIO_FROM`. Without them the channel is skipped. Outbound calls to Tunisian (+216) numbers are not supported.

### New settings at a glance

| Variable | Default | What it does |
|----------|---------|--------------|
| `AEROGRAPH_AUTH_TOKEN` | empty | Token for every `/v1` endpoint and WebSocket |
| `AEROGRAPH_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Dashboard origins allowed to call the API, send writes and open WebSockets |
| `AEROGRAPH_ALLOWED_HOSTS` | empty | Host names (comma separated, e.g. `laptop.local`) at which a page from the backend's own address may send writes; `localhost` and IP addresses are always allowed |
| `AEROGRAPH_SAFETY_SERVER_SPEECH` | `1` | `0` keeps the backend computer quiet during a safety check; the dashboard then says the prompts and outcomes |
| `AEROGRAPH_MAX_BODY_BYTES` | `12582912` (12 MB) | Largest request body accepted; bigger ones are refused before they are read |
| `AEROGRAPH_SERVER_SPEECH` | `0` | `1` also speaks urgent obstacle alerts on the backend computer |
| `AEROGRAPH_USER_NAME` | empty | Name used in alerts to contacts |
| `AEROGRAPH_VISUAL_SEARCH` | `1` | `0` skips CLIP + ChromaDB to save RAM |
| `AEROGRAPH_LLM_TIMEOUT_S` | `10` | How long to wait for the LLM before answering from memory |
| `WHATSAPP_BRIDGE_SECRET` | empty | Shared secret between the backend and the WhatsApp bridge |

---

## API Overview

All endpoints are versioned under `/v1`. Full schema at `/docs` and in `backend/API_REFERENCE.md`.

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/v1/session/start` | POST | Start a session; the camera starts recording |
| `/v1/session/{id}/stop` | POST | Stop a session; its live streams end and the camera stops unless another session records |
| `/v1/sessions` | GET | All sessions, newest first |
| `/v1/session/{id}/objects` / `scenes` | GET | What a session remembers |
| `/v1/session/{id}/stream` | WS | Live detections and obstacle alerts (`events`) |
| `/v1/session/{id}/snapshot` | GET | Latest frame and detections |
| `/v1/diff/compare` / `location` / `live` | POST | What changed between visits, with a spoken summary |
| `/v1/query` | POST | Ask a question (text); answer with `source` and `intent` |
| `/v1/query/voice` | POST | Ask a question (audio upload) |
| `/v1/query/speak` | POST | Same, and speak the answer on the server |
| `/v1/query/visual_search` | POST | Search keyframes by description |
| `/v1/safety/*` | GET/POST/DELETE | Safety status, contacts, test alert, cancel, voice answers, incidents |
| `/v1/safety/events` | WS | Live safety events |
| `/health` | GET | Component status (open, no secrets) |

---

## Safety Monitor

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

---

## Frontend Dashboard

The dashboard is a secondary view for family and judges; the person using AeroGraph can do everything by voice.

1. **Live** — camera feed with boxes, spoken obstacle alerts, session controls
2. **Sessions** — past visits and what each remembers
3. **Compare** — what changed between two visits, read aloud
4. **Ask** — voice and text questions
5. **Search** — CLIP visual search
6. **Safety** — status, test alert, emergency contacts, incident log

---

## Project Structure

```
AeroGraph/
├── backend/
│   ├── main.py                  # App wiring: startup, auth, CORS, obstacle announcer
│   ├── config.py                # Settings from .env
│   ├── security.py              # Token auth, safe ids, upload limits, log redaction
│   ├── api/                     # session, stream, diff, query, safety routers
│   ├── pipeline/
│   │   ├── camera_stream.py     # Shared camera loop (runs while recording)
│   │   ├── detector.py          # YOLO11n ONNX
│   │   ├── detection_smoother.py
│   │   ├── hazard_announcer.py  # Spoken obstacle alerts
│   │   ├── spatial_graph.py     # Per-session memory (JSON)
│   │   ├── spatial_phrasing.py  # Clock positions, distances, recency in words
│   │   ├── temporal_diff.py     # Visit-to-visit changes and spoken summary
│   │   ├── query_engine.py      # Memory fast path, LLM, fallback
│   │   ├── keyframe_index.py    # CLIP + ChromaDB visual search
│   │   ├── llm_client.py / stt_engine.py / tts_engine.py
│   │   └── safety_monitor.py / safety_store.py
│   ├── notifiers/               # Telegram, WhatsApp bridge client, Twilio
│   ├── test_*.py                # pytest suite (runs without the heavy model packages)
│   ├── API_REFERENCE.md
│   └── requirements.txt / requirements-visual.txt
├── frontend/                    # Next.js dashboard
├── notifier-whatsapp/           # Local WhatsApp bridge (whatsapp-web.js)
├── .env.example
└── data/                        # Sessions, ChromaDB, safety data (gitignored)
```

---

## Tests

```bash
python -m pytest backend -q
```

The suite uses fake cameras, detectors and model clients, so it runs on a plain CPU laptop without torch, ultralytics, chromadb or API keys. It covers the camera lifecycle (recording without a dashboard, reconnects, never opening the camera twice), auth on every router and WebSocket, the obstacle announcer, the query fast path and LLM fallback, temporal diffs, the safety state machine and the API response shapes documented in `backend/API_REFERENCE.md`.

```bash
cd frontend && pnpm typecheck
```

---

## License

MIT
