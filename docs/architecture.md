# Architecture

AeroGraph is three programs that run on the user's own machine:

| Program | Folder | Language | Job |
|---------|--------|----------|-----|
| Backend | `backend/` | Python, FastAPI | Camera, detection, memory, answers, safety monitor, alerts |
| Dashboard | `frontend/` | TypeScript, Next.js | Companion view for family and helpers; push-to-talk and read-aloud |
| WhatsApp bridge | `notifier-whatsapp/` | Node.js | Sends WhatsApp alerts through WhatsApp Web (optional) |

The wearer can do everything by voice. The dashboard is a second screen, not
a requirement: the camera, memory, obstacle alerts and safety monitor keep
running while a session records, with or without it.

## Data flow

```mermaid
flowchart TD
    cam[Phone IP camera / webcam / video file] --> loop[Camera loop<br/>newest frame only, reconnects]
    loop --> det[YOLO11n ONNX on CPU<br/>+ flicker smoother]
    det --> mem[Spatial memory<br/>JSON manifest per session]
    det --> haz[Hazard announcer<br/>obstacle alerts]
    loop --> safety[Safety monitor<br/>motion, tilt, brightness]
    loop --> kf[CLIP keyframes<br/>ChromaDB]
    mem --> q[Query engine<br/>memory fast path, LLM fallback]
    mem --> diff[Temporal diff<br/>last visit vs now]
    haz --> ws[(WebSocket<br/>frame events)]
    safety --> confirm{"Are you okay?"<br/>30 s}
    confirm -- "help / no answer" --> bus[Notifier bus]
    bus --> tg[Telegram]
    bus --> wa[WhatsApp bridge]
    bus --> tw[Twilio call]
    ws --> dash[Dashboard]
    q --> dash
    diff --> dash
```

## Backend modules

`backend/main.py` wires the app: it loads components at startup, attaches the
routers, and starts background jobs (CLIP loading, session retention).
Components are process-wide singletons in `backend/pipeline/registry.py`, so
routers and pipeline stages share loaded models.

| Module | Responsibility |
|--------|----------------|
| `pipeline/camera_stream.py` | One capture at a time; runs while a session records; feeds frame observers |
| `pipeline/detector.py`, `detection_smoother.py` | YOLO inference and a per-class rolling filter against flicker |
| `pipeline/spatial_graph.py` | Per-session memory: scenes, sightings, atomic background saves, deletion |
| `pipeline/spatial_phrasing.py` | Clock directions, distance bands and recency in words |
| `pipeline/query_engine.py` | "Where is X" and "what's around me" from memory; other questions to the LLM |
| `pipeline/temporal_diff.py` | Moved, new, missing and not-in-view objects; hazards first |
| `pipeline/hazard_announcer.py` | Obstacle alerts with cooldowns and a rate limit |
| `pipeline/keyframe_index.py` | CLIP embeddings in ChromaDB for visual search |
| `pipeline/phone_camera.py`, `phone_link.py`, `api/phone.py` | Frames pushed by the phone; events (walk, place, changes, announce, nearby) sent back on the same socket |
| `pipeline/auto_walk.py` | Starts a walk on the first frame and ends it after 120 s without one; recognises the place and says what changed on arrival |
| `pipeline/place_recognition.py` | Naming the room from CLIP keyframe similarity, or asking |
| `pipeline/fingerprints.py`, `identity.py` | DINOv3/DINOv2 fingerprints and REMIND-style identities ("chair 1") |
| `pipeline/memory_store.py`, `object_memory.py` | The lasting memory in SQLite: objects, fingerprints, sightings, usual places, taught things; spoken changes |
| `pipeline/what_changed.py` | Arrival and "what changed?" text, from the lasting memory or else the walk's own diff |
| `pipeline/personal_objects.py` | Teaching and spotting "my keys" |
| `pipeline/depth.py`, `guide.py` | Distance from one camera (Depth Anything V2); directions to a thing until it is within reach |
| `pipeline/intents.py`, `phone_commands.py` | Voice commands: what was said to what to do and say |
| `pipeline/retention.py` | Deleting a session's data everywhere; expiring old sessions |
| `pipeline/safety_monitor.py`, `safety_answers.py`, `safety_store.py` | Distress detection, the confirmation state machine, answer judging, contacts and incidents |
| `notifiers/` | Telegram, WhatsApp bridge client, Twilio; parallel sends with time limits |
| `security.py` | Token auth, origin and host guards, safe ids, size limits, log redaction |

Heavy packages (torch, ultralytics, open_clip, chromadb) are imported lazily.
Without them the backend still starts, answers from memory, and reports what
is missing in `GET /health`.

## Where data lives

Everything is under `DATA_DIR` (default `data/`):

| Path | Contents | Removed by |
|------|----------|------------|
| `data/sessions/session_*.json` | What was seen, where in the frame, and when | Deleting the session, or retention |
| `data/chroma/` | CLIP embeddings of keyframes (no images) | Deleting the session, or retention |
| `data/memory.sqlite3` | Remembered things (fingerprints, not pictures), their sightings and usual places, taught things | The Memory tab; deleting a session removes its sightings |
| `data/safety/` | Contacts and the incident log | The Safety tab |
| `backend/models/` | The exported YOLO model | Delete the file to re-export |

Camera frames are kept in memory only. The latest frame is attached to a
safety alert when one goes out.

## Threads and timing

- The camera loop runs in its own thread and never waits on disk or network:
  session saves go through a background writer, CLIP encoding through a
  one-slot queue that keeps only the newest frame.
- Speech-to-text and LLM calls run in the thread pool, with a timeout (10 s
  for the LLM by default), and fall back to memory answers.
- The safety monitor's state machine changes state under one lock with
  compare-and-set. The confirmation worker always ends in cooldown, even if it
  crashes, and every alert send has its own time limit.

## Dashboard

Next.js App Router with client components. State that several tabs need (live
stream, session, voice, safety) lives in React context providers under
`frontend/lib/aerograph/`. One speech queue orders what is read aloud (safety
before hazards before answers). Two ARIA live regions, polite and assertive,
announce changes only. SWR fetches and caches REST data.

## Design decisions

- **JSON manifests, not a database, for memory.** A session is small, written
  by one process, and must survive a crash mid-write; atomic file replaces do
  that without a server.
- **Local first.** The only network services are optional free tiers (NVIDIA
  NIM, Groq) and the alert channels. Without keys, the important questions are
  still answered from memory.
- **Closed vocabulary for "I'm okay".** Cancelling a real alert by mistake is
  the worst outcome, so only answers made entirely of known reassurance words
  cancel; anything unclear waits or escalates.
