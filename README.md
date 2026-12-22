<p align="center">
  <img src="docs/header-banner.svg" alt="AeroGraph — Spatial memory engine for visually impaired users" width="100%">
</p>

# AeroGraph

[![CI](https://github.com/anascherif/AeroGraph/actions/workflows/ci.yml/badge.svg)](https://github.com/anascherif/AeroGraph/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**A spoken memory of the places you live in, for blind and low-vision people.**

Point a phone camera (or a webcam) ahead of you and AeroGraph remembers what it
sees and where. Ask "where did I leave my phone?" and hear "Your phone is at
2 o'clock, close by, near the laptop." Walk into a room and hear what changed
since last time, hazards first. While you walk, it warns you about obstacles.
If the body-worn camera shows the signature of a fall and you don't answer
"Are you okay?", it alerts your family on Telegram or WhatsApp.

It runs on your own computer, on a CPU, for free. Nothing leaves your machine
unless you turn on an optional cloud service.

> AeroGraph is assistive software, not a medical device. Don't rely on it as
> your only way to call for help.

---

## Who it's for

- **The person using it** talks to it. Everything works by voice: push-to-talk,
  answers read aloud, obstacle alerts, the safety check.
- **Family and helpers** use the companion dashboard to see the live view, set
  up emergency contacts, check the incident log and manage what is remembered.
- **Developers and researchers** in assistive tech get a tested, documented
  base to build on: object memory, spatial phrasing, change detection and a
  conservative safety state machine.

## Features

**For the person using it**

- **Just a phone, nothing to start.** In [phone mode](docs/phone.md) the
  phone's browser is the camera, microphone and speaker. Open the page and
  walk: the camera starts by itself, walks start and stop by themselves, and
  one big Ask button takes every command by voice. No app to install; the
  laptop on the same Wi-Fi does the work.
- **A camera with a memory.** It remembers each thing it sees across days
  and recognises the room you walk into. On arrival it says what changed
  since your last visit: "Your mug moved from the desk to the shelf." Teach
  it your own things ("remember this as my keys") and ask for them in any
  room.
- **"Take me to my cup."** Turn-by-turn directions to a thing, in steps, with
  a beep from its side, until it is within reach. One ordinary camera is
  enough: a depth model estimates distance, and also warns of things in the
  way that have no name. It adds to a cane or guide dog, never replaces one.
- **Falls and help from the phone.** The phone's motion sensor notices a
  fall and asks "Are you okay?"; saying "help" alerts your contacts after 5
  seconds to cancel.
- **Sound that points.** Warnings come from the side the obstacle is on,
  short tones say what happened, and an optional sonar ticks faster as
  things get closer.
- **Obstacle alerts while walking.** "Chair ahead, within reach." "Someone on
  your left, close by." Only when something appears or comes closer, never more
  than one every 2.5 seconds. Urgent alerts interrupt whatever is being read.
- **"Where is my...?" with directions.** Clock positions, rough distances and
  how long ago it was seen. Things the detector can't recognise yet (keys,
  glasses) get an honest "I can't recognise keys yet" instead of a guess.
- **Your voice stays at home.** Questions are transcribed on the laptop by
  Parakeet V2, the offline model of [Handy](https://github.com/cjpais/handy);
  the cloud is only a fallback.
- **Which chair is which.** Objects of one kind are told apart and recognised
  when they come back, after [REMIND](https://github.com/cvar-vision-dl/remind-reid-tracker),
  with Meta's DINOv3. People are never stored or identified.
- **Works offline for the important questions.** "Where is..." and "what's
  around me?" are answered from local memory. Open questions go to a language
  model when one is configured; if it's slow or missing, the answer still
  comes from memory and says so.
- **What changed since last time.** Hazards first: new obstacles, then moved
  and missing objects. Things that are just out of view are not called missing.
- **Safety check.** After a fall signature, AeroGraph asks "Are you okay?" and
  waits 30 seconds for a spoken answer or a press of the large "I'm okay"
  button. If nobody answers, or the answer asks for help, contacts are alerted.
  Answers are understood in English, French and Tunisian Arabic, and only a
  clear "I'm okay" cancels. [How it decides](docs/safety.md).

**For family and helpers (dashboard)**

- Live view with detection boxes and spoken alerts; camera drops and
  reconnects are announced.
- Safety status, countdown, contacts and incident log.
- Sessions, Compare and Search tabs to browse visits, diff two of them and find
  moments by description.
- **Delete what's remembered**, per session, or automatically after a number
  of days.
- Installable on a phone's home screen. Large targets, AA contrast, screen
  reader announcements, keyboard shortcuts (hold Space to talk, Alt+O for
  "I'm okay", Esc to stop speech).

## Quick start

**Phone mode** (the person walking uses their Android phone):

```bash
pip install -r backend/requirements.txt -r backend/requirements-visual.txt -r backend/requirements-phone.txt
python scripts/phone_mode.py   # prints a QR code: scan it with the phone
```

See [docs/phone.md](docs/phone.md). The other ways to run it:

### With Docker (recommended for a home server)

```bash
git clone https://github.com/anascherif/AeroGraph.git
cd AeroGraph
cp .env.example .env
# In .env: set AEROGRAPH_AUTH_TOKEN (generate one below) and CAMERA_SOURCE
python -c "import secrets; print(secrets.token_hex(24))"
docker compose up --build -d
```

Open <http://localhost:3000>, paste the token into **Connection settings**,
type a place name and start a session. The first start takes a minute or two
while the YOLO model is downloaded and exported.

To use it from a phone on your Wi-Fi, see [docs/deployment.md](docs/deployment.md#using-it-from-a-phone).

### Native install (development, or to use this computer's speaker)

Prerequisites: Python 3.10+, Node.js 22.6+, and pnpm (`corepack enable`).

```bash
python -m venv .venv
source .venv/bin/activate                         # Windows: .venv\Scripts\activate
pip install -r backend/requirements-visual.txt    # CPU torch first
pip install -r backend/requirements.txt
cp .env.example .env                               # then edit it
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

```bash
cd frontend
pnpm install
pnpm dev                                           # http://localhost:3000
```

**Camera.** `CAMERA_SOURCE` takes a webcam index (`0`), a phone IP camera URL
(for example `http://192.168.1.20:8080/video`), or a video file path, which
plays in a loop so you can try AeroGraph without a camera. The camera runs
exactly while a session records.

### Alert channels (optional)

| Channel | Cost | Set up |
|---------|------|--------|
| Telegram | Free | Create a bot with @BotFather, set `TELEGRAM_BOT_TOKEN`. Each contact presses Start in a chat with the bot once and gives you their numeric chat id. |
| WhatsApp | Free | Set `WHATSAPP_BRIDGE_SECRET`, then `cd notifier-whatsapp && npm install && node index.js` and scan `qr.png` from WhatsApp > Linked devices. Native install only for now. |
| Twilio voice call | Paid | Set `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM`. Calls need explicit opt-in per contact. Not available for Tunisian (+216) numbers. |

## Configuration

All settings are environment variables, documented in [.env.example](.env.example).
The ones you're most likely to change:

| Variable | Default | What it does |
|----------|---------|--------------|
| `CAMERA_SOURCE` | `0` | Webcam index, IP camera URL or video file |
| `AEROGRAPH_AUTH_TOKEN` | empty | Token for every `/v1` endpoint and WebSocket. **Set it.** |
| `AEROGRAPH_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Dashboard addresses allowed to call the API |
| `AEROGRAPH_RETENTION_DAYS` | `0` | Delete stopped sessions older than this; `0` keeps them |
| `AEROGRAPH_USER_NAME` | empty | Name used in alerts ("Sami may need help") |
| `NVIDIA_API_KEY` | empty | Free key for open questions (NVIDIA NIM). Without it, answers come from memory |
| `GROQ_API_KEY` | empty | Free key for speech-to-text. Without it, local faster-whisper if installed |
| `AEROGRAPH_VISUAL_SEARCH` | `1` | `0` skips CLIP + ChromaDB to save about 300 MB of RAM |
| `AEROGRAPH_SAFETY_SERVER_SPEECH` | `1` | `0` keeps the backend's speaker quiet; the dashboard reads prompts instead |

## Privacy

| Data | Where it goes |
|------|---------------|
| Camera frames | Memory only. The latest frame is attached to a safety alert when one is sent. |
| What was seen, where and when | `data/sessions/` on your machine. Delete per session or with `AEROGRAPH_RETENTION_DAYS`. |
| Keyframe embeddings (not images) | `data/chroma/` on your machine, deleted with their session. |
| Emergency contacts, incident log | `data/safety/` on your machine. |
| Your spoken questions | To Groq for transcription if `GROQ_API_KEY` is set; otherwise transcribed locally. |
| Open questions and nearby objects | To NVIDIA NIM if `NVIDIA_API_KEY` is set. "Where is" questions never leave the machine. |
| Alert text and photo | To the contacts you added, through the channels you set up. |

Logs leave out transcripts, answers, tokens and phone numbers. See
[SECURITY.md](SECURITY.md) for the threat model.

## How it works

```
Phone camera / webcam ─▶ camera loop ─▶ YOLO11n (ONNX, CPU) ─▶ spatial memory (JSON per session)
                              │                │                     ├─▶ "where is…" answers, LLM fallback
                              │                └─▶ obstacle alerts    └─▶ what changed since last visit
                              ├─▶ safety monitor ─▶ "Are you okay?" ─▶ Telegram / WhatsApp / Twilio
                              └─▶ CLIP keyframes ─▶ ChromaDB (visual search)
```

The backend is FastAPI (REST and WebSockets under `/v1`), the dashboard is
Next.js 16 with React 19, and the optional WhatsApp bridge is a small Node.js
service. [docs/architecture.md](docs/architecture.md) explains the modules,
threads and design decisions.

## Documentation

| Document | What's in it |
|----------|--------------|
| [docs/deployment.md](docs/deployment.md) | Docker, native install, phone access, upgrades |
| [docs/architecture.md](docs/architecture.md) | Components, data flow, where data lives |
| [docs/safety.md](docs/safety.md) | Distress signals, the state machine, which answers cancel |
| [backend/API_REFERENCE.md](backend/API_REFERENCE.md) | Every endpoint, event and error |
| [docs/ROADMAP.md](docs/ROADMAP.md) | What's next |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |

With the backend running and no token set, interactive API docs are at
<http://localhost:8000/docs>.

## Project layout

```
AeroGraph/
├── backend/               FastAPI app
│   ├── api/               session, stream, diff, query and safety routers
│   ├── pipeline/          camera, detection, memory, phrasing, diff, query, safety
│   ├── notifiers/         Telegram, WhatsApp bridge client, Twilio
│   └── test_*.py          pytest suite (no GPU, models or API keys needed)
├── frontend/              Next.js dashboard
├── notifier-whatsapp/     WhatsApp Web bridge (Node.js)
├── docker/                Dockerfiles for the backend and dashboard
├── docs/                  Architecture, deployment, safety, roadmap
│   └── hackathon/         Original pitch deck, demo script and Devpost story
└── docker-compose.yml
```

## Development

```bash
pip install -r backend/requirements-dev.txt
ruff check backend && python -m pytest          # backend
cd frontend && pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

The backend suite fakes the camera, detector and model clients and runs in
under a minute. CI runs all of the above on every pull request, and builds the
Docker images.

## Contributing

Contributions are welcome, especially from people who use screen readers or
assistive tech every day. Read [CONTRIBUTING.md](CONTRIBUTING.md) to get set
up, and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems
privately as described in [SECURITY.md](SECURITY.md).

## Acknowledgements

AeroGraph started as an entry to the Assistive Innovation Challenge 2026. The
original pitch and demo material is in [docs/hackathon/](docs/hackathon/).
It builds on [Ultralytics YOLO](https://github.com/ultralytics/ultralytics),
[OpenCLIP](https://github.com/mlfoundations/open_clip),
[ChromaDB](https://www.trychroma.com/), [FastAPI](https://fastapi.tiangolo.com/),
[Next.js](https://nextjs.org/) and [whatsapp-web.js](https://wwebjs.dev/).
Offline speech-to-text uses Parakeet V2 as chosen by
[Handy](https://github.com/cjpais/handy) (MIT), run with
[onnx-asr](https://github.com/istupakov/onnx-asr). Object identities and
the lasting memory follow the method of
[REMIND](https://github.com/cvar-vision-dl/remind-reid-tracker) (MIT;
Diaz-Pereda et al., 2026), on Meta's
[DINOv3](https://github.com/facebookresearch/dinov3) (released under its own
DINOv3 License, which each user accepts on Hugging Face) or, without it,
[DINOv2](https://github.com/facebookresearch/dinov2) (Apache-2.0).

## License

AeroGraph's own code is [MIT](LICENSE). The detector it downloads and runs,
Ultralytics YOLO, is **AGPL-3.0**: running AeroGraph for yourself asks nothing
of you, but if you distribute it with YOLO (a Docker image, for example) or
let others use a modified version over a network, you must offer its complete
source. A closed-source product needs an Ultralytics Enterprise licence or
another detector. All parts and models are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
