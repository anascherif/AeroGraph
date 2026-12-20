# AeroGraph API Reference

**Base URL:** `http://localhost:8000`  
**Prefix:** All endpoints under `/v1` unless noted.

---

## 1. Health

### `GET /health`

Service health check. Returns status of each pipeline component.

**Response 200:**
```json
{
  "status": "ok",
  "yolo_loaded": true,
  "chroma_ready": true,
  "clip_loaded": false,
  "spatial_graph_ready": true,
  "camera_streaming": false,
  "safety_monitor_ready": true,
  "notifier_bus_ready": true,
  "telegram_enabled": false,
  "whatsapp_enabled": true,
  "twilio_enabled": false
}
```

**Fields:**
| Field | Type | Meaning |
|-------|------|---------|
| `status` | string | Always `"ok"` if server responds |
| `yolo_loaded` | bool | YOLO11n detector loaded and ready |
| `chroma_ready` | bool | ChromaDB directory exists |
| `clip_loaded` | bool | CLIP RN50 model loaded (lazy — flips to `true` on first query) |
| `spatial_graph_ready` | bool | SpatialGraph initialised (JSON manifest loaded) |
| `camera_streaming` | bool | At least one WebSocket subscriber connected to stream |
| `safety_monitor_ready` | bool | SafetyMonitor initialised and running in `monitoring` state |
| `notifier_bus_ready` | bool | NotifierBus (Telegram + WhatsApp + Twilio) constructed on startup |
| `telegram_enabled` | bool | `TELEGRAM_BOT_TOKEN` env var is set |
| `whatsapp_enabled` | bool | `WHATSAPP_BRIDGE_URL` points at a reachable Baileys bridge |
| `twilio_enabled` | bool | `TWILIO_SID`, `TWILIO_TOKEN`, and `TWILIO_FROM` all set |

---

## 2. Session Management

All endpoints under `/v1/session`.

### `POST /v1/session/start`

Begin a new capture session at a named location.

**Request:**
```json
{
  "location_name": "kitchen"
}
```

**Response 200:**
```json
{
  "session_id": "session_a1b2c3d4e5f6",
  "location_name": "kitchen",
  "started_at": 1721308800.123
}
```

**Errors:** 500 if SpatialGraph not initialised.

---

### `POST /v1/session/{session_id}/stop`

Finish a session. Persists manifest + objects to disk.

**Response 200:**
```json
{
  "session_id": "session_a1b2c3d4e5f6",
  "location_name": "kitchen",
  "object_count": 12,
  "scene_count": 8,
  "stopped_at": 1721308920.456
}
```

**Errors:** 404 if session not found.

---

### `GET /v1/session/{session_id}/objects`

List deduplicated objects for a session (one entry per physical object, with co-occurrence neighbour lists).

**Response 200:**
```json
{
  "session_id": "session_a1b2c3d4e5f6",
  "location_name": "kitchen",
  "objects": [
    {
      "class": "cup",
      "total_frames": 12,
      "first_seen": 1721308800.123,
      "last_seen": 1721308850.789,
      "last_bbox": [300, 220, 340, 260],
      "last_centroid": [320, 240],
      "frame_w": 640,
      "frame_h": 480,
      "avg_confidence": 0.92,
      "co_occurred_with": ["bottle", "dining table"]
    }
  ]
}
```

**Errors:** 404 if session not found.

---

### `GET /v1/session/{session_id}/scenes`

List raw scenes with per-class sightings. A scene closes after 3 s without detections or once it is 5 s long (`AEROGRAPH_SCENE_MAX_DURATION_S`), so `co_occurred_with` only links objects seen within a few seconds of each other.

**Response 200:**
```json
{
  "session_id": "session_a1b2c3d4e5f6",
  "scenes": [
    {
      "index": 0,
      "start": 1721308800.123,
      "end": 1721308804.9,
      "sightings": {
        "cup": {
          "class": "cup",
          "frame_count": 15,
          "first_seen": 1721308800.123,
          "last_seen": 1721308804.9,
          "last_bbox": [305, 225, 345, 265],
          "last_centroid": [325, 245],
          "avg_confidence": 0.92,
          "frame_w": 640,
          "frame_h": 480
        },
        "bottle": {
          "class": "bottle",
          "frame_count": 8,
          "first_seen": 1721308801.0,
          "last_seen": 1721308804.0,
          "last_bbox": [405, 185, 455, 255],
          "last_centroid": [430, 220],
          "avg_confidence": 0.87,
          "frame_w": 640,
          "frame_h": 480
        }
      }
    }
  ]
}
```

**Errors:** 404 if session not found.

---

### `GET /v1/sessions`

List every known session across all locations, newest `started_at` first.

**Response 200:**
```json
{
  "sessions": [
    {
      "session_id": "session_a1b2c3d4e5f6",
      "location_name": "kitchen",
      "started_at": 1721308800.123,
      "stopped_at": 1721308920.456,
      "object_count": 12,
      "scene_count": 8
    }
  ]
}
```

---

## 3. Temporal Diff

Endpoints under `/v1/diff`. Compare two sessions and surface changes.

### `POST /v1/diff/compare`

Diff two explicit sessions.

**Request:**
```json
{
  "reference_session_id": "session_a1b2c3d4e5f6",
  "current_session_id": "session_f6e5d4c3b2a1"
}
```

**Response 200:**
```json
{
  "reference_session": { "session_id": "...", "location_name": "kitchen", ... },
  "current_session": { "session_id": "...", "location_name": "kitchen", ... },
  "location_name": "kitchen",
  "changes": [
    {
      "object": "bottle",
      "status": "new",
      "category": "hazard",
      "co_occurrence_before": [],
      "co_occurrence_after": ["dining table"],
      "note": "A bottle appeared near the table. Possible hazard, watch your step."
    },
    {
      "object": "cup",
      "status": "moved",
      "category": "personal",
      "displacement_m": null,
      "direction": "right",
      "movement": "about a step to your right",
      "co_occurrence_before": ["dining table"],
      "co_occurrence_after": ["dining table"],
      "note": "Your cup moved about a step to your right."
    }
  ],
  "summary": {
    "new": 1,
    "missing": 0,
    "moved": 1,
    "context_changed": 0,
    "unchanged": 10,
    "not_in_view": 0
  },
  "not_in_view": [],
  "spoken": "2 changes since this morning. Careful, a bottle is new, near the table. Your cup moved about a step to your right."
}
```

**Change fields:**
| Field | Present on | Notes |
|-------|-----------|-------|
| `object`, `status`, `category`, `note` | all | `note` is one sentence, safe to read aloud |
| `co_occurrence_before` / `co_occurrence_after` | all | neighbour classes in the reference / current visit |
| `movement` | `moved` | qualitative phrase, e.g. `"a little to your left"`, `"across the room, to your right"` |
| `direction` | `moved` | `left`, `right`, `closer`, `further` or `in_place` |
| `displacement_m` | `moved` | always `null`; kept for compatibility. A single moving camera cannot measure metres, so none are reported |
| `gained_neighbors` / `lost_neighbors` | `context_changed` | |
| `where` | live diff only, every status except `missing` | `{ "clock": 12, "side": "ahead", "distance": "few_steps", "phrase": "ahead of you, a few steps away" }`, relative to where the camera faces now |

**Ordering:** hazards that are `new` or `moved` first, then `moved`, `new`, `missing`, `context_changed`, `unchanged` (alphabetical within a group).

**`spoken`:** a few short sentences for text-to-speech: the number of moved/new/missing objects and the first three of them, hazards first (`"Careful, ..."`). Objects in `not_in_view` are never mentioned. With no changes it reads e.g. `"Nothing has changed since this morning."`

**Status values:**
| Status | Meaning |
|--------|---------|
| `new` | Object only in current visit |
| `missing` | Object only in reference visit (live diff: and it should be inside the current frame) |
| `moved` | Same class, centroid shifted > threshold, **and** shares ≥1 neighbour with reference |
| `context_changed` | Object present but neighbour set changed (anchors moved/removed) |
| `unchanged` | Same position, same neighbours |

`not_in_view` (top-level list and `summary.not_in_view` count) holds remembered objects that are simply outside the live camera frame; it is always empty for stored-vs-stored diffs.

**Errors:** 404 if either session not found.

---

### `POST /v1/diff/location`

Auto-find the previous session at a location and diff against current.

**Request:**
```json
{
  "location_name": "kitchen",
  "current_session_id": "session_f6e5d4c3b2a1"
}
```

**Response:** Same as `/diff/compare`.  
**Errors:** 404 if no previous session at that location, or current session not found.

---

### `POST /v1/diff/live`

Diff what the camera sees right now against the most recent stopped session at a location.

**Request:**
```json
{
  "location_name": "kitchen",
  "session_id": ""
}
```
`session_id` is optional; it defaults to the session the camera is bound to and is excluded from the reference candidates.

**Response:** Same as `/diff/compare`, plus `"live": true`. `current_session` is a synthetic summary with `"session_id": "live_camera"`. Each change except `missing` carries `where`. A remembered object counts as `missing` only when its last position, re-anchored on objects from the same scene that are visible now, falls inside the frame; otherwise it is listed in `not_in_view`.

**Errors:** 503 if the camera has produced no frame yet, 404 if no previous stopped session exists at that location.

---

## 4. Query

Endpoints under `/v1/query`. Natural-language questions about the environment.

### `POST /v1/query`

Answer a text question from spatial memory, using the LLM (glm-5.1 via NVIDIA NIM) only when needed.

- **Memory fast path (no LLM call):** "where is / where's / where did I leave / have you seen / find <thing>" and "what's around me / what do you see / describe the room". Everyday words map to detector classes (`phone` → `cell phone`, `mug` → `cup`, `sofa` → `couch`, plurals too). Answers use clock positions relative to where the camera faced (12 o'clock is straight ahead, the frame spans about 10 to 2), coarse distances (`within reach`, `close by`, `a few steps away`, `across the room`) and recency (`40 seconds ago`). The live camera view is used when it is under 5 s old and bound to the session; otherwise this visit's memory, then earlier visits (same location first).
  - e.g. `"Your cup is at 2 o'clock, close by, near the laptop."`
  - e.g. `"I haven't seen your remote during this visit. I last saw it here about 10 minutes ago, near the couch."`
- **LLM path:** other questions. The context lists each object as `cup (personal): 2 o'clock, close by, seen 40 s ago, near laptop`, plus changes since the last visit when `location_name` is given.
- **Fallback:** if the LLM errors, returns nothing or takes longer than `AEROGRAPH_LLM_TIMEOUT_S` (default 8 s), the answer comes from memory, prefixed with `"I'm offline right now, so this is from memory. "`.

**Request:**
```json
{
  "question": "Where are my keys?",
  "session_id": "session_f6e5d4c3b2a1",
  "location_name": "kitchen"
}
```

**Fields:**
| Field | Required | Default | Notes |
|-------|----------|---------|-------|
| `question` | yes | — | 1–500 chars |
| `session_id` | no | recording session | If empty, uses the session that is recording now, else the most recently started one |
| `location_name` | no | "" | Optional filter for visual search |

**Response 200:**
```json
{
  "answer": "Your keys are on the kitchen counter, next to the coffee maker.",
  "session_id": "session_f6e5d4c3b2a1",
  "location_name": "kitchen"
}
```

**Notes:**
- An unavailable LLM (NVIDIA_API_KEY not set, NIM down, or no answer within `AEROGRAPH_LLM_TIMEOUT_S`) does not cause an error: the answer comes from memory instead, and `source` is `"memory"`.
- Returns 400 if no sessions exist.

---

### `POST /v1/query/voice`

Upload audio → transcribe (Groq Whisper → local faster-whisper fallback) → answer. Transcription and the LLM call run in a worker thread, so live streams keep flowing while a question is answered.

**Request:** `multipart/form-data`
| Field | Type | Required |
|-------|------|----------|
| `audio` | file (max 10 MB; webm, ogg, mp4/m4a, mp3, wav, flac) | yes |
| `session_id` | string | no |
| `location_name` | string | no |

**Response 200:**
```json
{
  "answer": "Your keys are on the kitchen counter.",
  "transcription": "where are my keys",
  "session_id": "session_f6e5d4c3b2a1"
}
```

**Errors** (all `{"detail": "..."}`):
| Status | When |
|--------|------|
| 400 | Empty audio, or no session exists |
| 413 | Audio larger than 10 MB |
| 422 | No speech recognised |
| 503 | Speech-to-text unavailable (no Groq key and no local model) |

LLM failures fall back to a memory answer, as for `/v1/query`.

---

### `POST /v1/query/speak`

Upload audio → transcribe → answer → speak aloud on the server (non-blocking). The answer interrupts anything the server is still saying.

**Request:** Same as `/voice` (`multipart/form-data`).

**Response 200:**
```json
{
  "answer": "Your keys are on the kitchen counter.",
  "transcription": "where are my keys",
  "session_id": "session_f6e5d4c3b2a1",
  "spoken": true
}
```

**Errors:** same as `/voice`.

**Notes:** Audio plays on the server machine (not streamed back). Returns immediately after queuing speech. Uses SAPI5 on Windows, pyttsx3 elsewhere; with no engine installed the text is only logged and `spoken` is still `true`.

---

### `POST /v1/query/visual_search`

Search CLIP keyframe index by text description (e.g., "red mug on table").

**Request:**
```json
{
  "query_text": "red mug on table",
  "location_name": "kitchen",
  "n_results": 5
}
```

**Response 200:**
```json
{
  "query": "red mug on table",
  "results": [
    {
      "id": "kf_session_a1b2c3d4e5f6_1721308830000",
      "metadata": {
        "session_id": "session_a1b2c3d4e5f6",
        "timestamp": 1721308830.0,
        "location_name": "kitchen",
        "objects": "cup,bottle"
      },
      "distance": 0.23
    }
  ],
  "total": 1
}
```

**Notes:**
- CLIP + ChromaDB load in the background at server start when `torch`, `open_clip` and `chromadb` are installed (disable with `AEROGRAPH_VISUAL_SEARCH=0`). Until then the response is `{"results": [], "total": 0, "error": "Visual search is not available: <reason>."}`, where the reason is e.g. `missing packages: torch, open_clip`, `still loading, try again in a minute` or `failed to load (...)`. The same reason is in `/health` as `visual_search_status`.
- Returns 503 if the search itself fails.
- Does not require `session_id`; searches across all locations or filtered by `location_name`.

---

## 5. Live Stream

Endpoints under `/v1/session/{session_id}/`.

### `WS /v1/session/{session_id}/stream`

WebSocket. Subscribes to the live camera + detection loop and records detections into the session.

**Query params:**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `include_frame` | boolean | `false` | If true, each frame message includes a base64 JPEG (`frame_b64`) of that exact frame with boxes drawn |

**Connection:**
- The server accepts, then closes with **4004** if the session does not exist or **4009** if it exists but is no longer recording. Only a recording session can take over the camera, so an old dashboard tab cannot redirect detections into a stopped session.
- The shared camera is bound to the session; if several recording sessions are streamed, the most recent connection wins.
- Sends a status ack, then one message per processed frame (up to `AEROGRAPH_STREAM_FPS`, default 8).
- A slow client skips frames rather than falling behind: it always receives the newest ones.

**Messages (server → client):**

Status ack (first message):
```json
{
  "type": "status",
  "session_id": "session_a1b2c3d4e5f6",
  "streaming": true,
  "include_frame": false
}
```

Frame (repeated):
```json
{
  "type": "frame",
  "timestamp": 1721308850.123,
  "frame_shape": [480, 640],
  "detections": [
    { "class": "cup", "bbox": [300,220,340,260], "centroid": [320,240], "confidence": 0.91 }
  ],
  "roll": 1532,
  "events": [ { "type": "hazard", "...": "..." } ],
  "frame_b64": "/9j/4AAQSkZJRgABAQ..."
}
```
- `roll`: frame counter since the server started (increases by one per processed frame).
- `events`: present only when a frame observer produced events for this frame (see below).
- `frame_b64`: only with `include_frame=true`.

Camera state (sent when an IP camera drops and comes back):
```json
{ "type": "camera", "state": "reconnecting" }
{ "type": "camera", "state": "connected" }
```
After `CAMERA_MAX_READ_FAILURES` empty reads (default 20) the capture is reopened with backoff from 0.5 s up to 8 s.

Error (last message before the server closes with 1011):
```json
{
  "type": "error",
  "code": "camera_unavailable",
  "detail": "Could not open camera source 'http://192.168.1.20:8080/video'. Check CAMERA_SOURCE and that the phone camera app is running on the same network."
}
```
`code` is `camera_unavailable` or `pipeline_error`.

**Close codes:**
| Code | Reason |
|------|--------|
| 1000 | Normal closure (client disconnected) |
| 1011 | Camera could not be opened, or the pipeline failed (an `error` message precedes it) |
| 4004 | Session not found |
| 4009 | Session is not recording (stopped, or the server restarted since it started) |

**Notes:**
- One `CameraStream` is shared by all connections. The camera starts with the first subscriber and stops when the last one leaves.

#### Frame observers (server-side hook)

Other backend components can attach per-frame events to the stream without touching the WebSocket code:

```python
from backend.pipeline import registry

def hazard_observer(detections, frame_shape, ts):
    # detections: smoothed detections of this frame (same shape as above)
    # frame_shape: (height, width); ts: frame timestamp (epoch seconds)
    if any(d["class"] == "knife" for d in detections):
        return [{"type": "hazard", "class": "knife", "message": "Knife ahead"}]
    return None

unregister = registry.get_camera_stream().register_observer(hazard_observer)
```

- Observers run on the detection thread for every processed frame, in registration order. Keep them fast (well under 10 ms) and non-blocking; hand slow work (speech, network) to another thread.
- Return a list of JSON-serialisable dicts, or `None`. All observers' events for a frame are concatenated into that frame's `events` field.
- Exceptions are logged and ignored; they never stop the stream.
- Observers run whether or not anyone is connected, as long as the camera loop is running.

---

### `GET /v1/session/{session_id}/snapshot`

One-shot snapshot of the latest frame + detections.

**Query params:**
| Param | Type | Default |
|-------|------|---------|
| `include_frame` | boolean | `true` |

**Response 200:**
```json
{
  "available": true,
  "frame_shape": [480, 640],
  "detections": [
    { "class": "cup", "bbox": [300,220,340,260], "centroid": [320,240], "confidence": 0.91 }
  ],
  "frame_b64": "/9j/4AAQSkZJRgABAQ..."
}
```

**Response if the camera is not running:**
```json
{
  "available": false,
  "detail": "Detection loop not running."
}
```
`detail` carries the camera error instead when the camera could not be opened.

---

## 6. Runtime States (from `/health`)

| State | When `true` | When `false` |
|-------|-------------|--------------|
| `yolo_loaded` | YOLO ONNX loaded at startup | Model export/load failed |
| `chroma_ready` | ChromaDB path exists | First run, dir not created |
| `clip_loaded` | First query triggered CLIP load (lazy) | Not yet loaded (startup) |
| `spatial_graph_ready` | SpatialGraph initialised | JSON load failed |
| `camera_streaming` | ≥1 WS subscriber connected | No active subscribers |

---

## 7. Common Error Shapes

**404 Not Found:**
```json
{ "detail": "Session 'session_xxx' not found." }
```

**503 Service Unavailable:**
```json
{ "detail": "LLM not available. Check NVIDIA_API_KEY." }
```
```json
{ "detail": "CLIP model not available" }
```

**400 Bad Request:**
```json
{ "detail": "No active session. Start one first." }
```

**422 Unprocessable Entity:**
```json
{ "detail": "Could not transcribe the audio" }
```

---

## 8. Environment Variables (`.env`)

| Variable | Required | Description |
|----------|----------|-------------|
| `NVIDIA_API_KEY` | Yes (for LLM) | NVIDIA NIM API key for `glm-5.1` |
| `GROQ_API_KEY` | Yes (for STT) | Groq API key for Whisper transcription |
| `CAMERA_SOURCE` | No | Camera index or URL (default `0`) |

---

## 9. Quick curl Examples

```bash
# Health
curl http://localhost:8000/health

# Start session
curl -X POST http://localhost:8000/v1/session/start \
  -H "Content-Type: application/json" \
  -d '{"location_name": "kitchen"}'

# Query text
curl -X POST http://localhost:8000/v1/query \
  -H "Content-Type: application/json" \
  -d '{"question": "Where are my keys?", "session_id": "session_xxx"}'

# Diff by location
curl -X POST http://localhost:8000/v1/diff/location \
  -H "Content-Type: application/json" \
  -d '{"location_name": "kitchen", "current_session_id": "session_yyy"}'

# Snapshot
curl "http://localhost:8000/v1/session/session_xxx/snapshot?include_frame=true"
```

---

## 10. WebSocket Client Example (Python)

```python
import asyncio
import websockets
import json

async def listen():
    uri = "ws://localhost:8000/v1/session/session_xxx/stream?include_frame=false"
    async with websockets.connect(uri) as ws:
        print(await ws.recv())  # status ack
        async for msg in ws:
            data = json.loads(msg)
            if data["type"] == "frame":
                print(f"Frame {data['timestamp']}: {len(data['detections'])} detections")

asyncio.run(listen())
```

---

## 11. Safety Monitor

All endpoints under `/v1/safety`.

### Overview

The safety subsystem watches the body-worn camera for the signature of a fall, asks the wearer "Are you okay?" (server speech and dashboard banner), waits up to 30 seconds for an answer, and alerts emergency contacts (Telegram, WhatsApp, optional Twilio call) if none comes or if the wearer asks for help.

**State machine** (every transition is atomic; a cancel and an escalation can never both win):
```
MONITORING ─(fall signals held 8 s)→ CONFIRMING ─(no answer in 30 s, or "help")→ ESCALATING ─(sends finished)→ COOLDOWN ─(60 s)→ MONITORING
                                         │                                                        ↑
                                         └────────── "I'm okay" (voice) / I'm okay button ────────┘
```
Once `escalating` has started the alert cannot be cancelled: messages may already be on their way.

**Detection signals (at least 2 of 3 must hold together for 8 s):**
- Stillness — mean absolute difference between consecutive grey frames below ~1 grey level for 1 s.
- Sudden drop — mean *downward* Farneback optical flow on an 80×80 thumbnail above `SAFETY_TILT_VERT_FLOW` (4 px). A fall is a short jolt, so a drop counts as "recent" for `SAFETY_TILT_LATCH_S` (15 s).
- Darkness — short-term brightness at least `SAFETY_BRIGHTNESS_DROP_PCT` (60%) below a slow running baseline for 3 s (camera face down or covered). Ignored when the baseline itself is very dark.

**Anti-false-alarm guard:** a check only starts if the wearer was moving within the last 60 s. Someone sitting still for five minutes does not trigger an alert.

**Answers.** A clear affirmative ("I'm okay", "yes", "I'm fine", "false alarm", "cancel") cancels. Anything that asks for help or negates being okay ("help", "I'm not okay", "I fell", "I can't get up", "call someone", a bare "no") escalates immediately, even if it also contains "okay" or "stop". Other speech, including an echo of the prompt, is ignored. Speech only counts while a check is pending, so nothing said earlier can cancel a later alert.

**The monitor only sees frames while the camera loop runs**, which today means while at least one client is connected to `WS /v1/session/{id}/stream`.

**Auth.** When `AEROGRAPH_AUTH_TOKEN` is set every endpoint below requires `Authorization: Bearer <token>`. Browsers cannot set headers on a WebSocket, so `WS /v1/safety/events` accepts the token as a subprotocol: `new WebSocket(url, ["aerograph", "auth." + token])` (the server answers with `aerograph`); a `?token=` query parameter also works but ends up in access logs. Mutating endpoints allow 20 requests per minute per client, except `/cancel`, which is never rate limited.

**Storage.** Contacts live in `data/safety/contacts.json`, incidents (newest 1000) in `data/safety/incidents.json`; both are written atomically with owner-only permissions.

---

### `GET /v1/safety/status`

Current monitor state and live signal values. Safe to poll every 2–5 seconds; prefer the WebSocket for live updates.

**Response 200:**
```json
{
  "state": "confirming",
  "state_since": 1721308800.123,
  "session_id": "session_a1b2c3d4e5f6",
  "location_name": "kitchen",
  "candidate_active": false,
  "candidate_seconds": 0.0,
  "confirmation_s": 30.0,
  "confirmation_deadline": 1721308830.123,
  "confirmation_remaining_s": 21.4,
  "cooldown_remaining_s": 0.0,
  "was_moving_recently": true,
  "recent_motion_magnitude": 8.3,
  "brightness_ema": 142.5,
  "brightness_baseline": 150.1,
  "current_incident_id": "inc_3f9a0c1d2e4b",
  "is_test": false
}
```

| Field | Type | Meaning |
|-------|------|---------|
| `state` | string | `"monitoring"` \| `"confirming"` \| `"escalating"` \| `"cooldown"` \| `"disabled"` |
| `state_since` | float | Unix time the current state began |
| `session_id` / `location_name` | string | Active capture session and its place (empty if none) |
| `candidate_active` / `candidate_seconds` | bool / float | Fall signals are holding, and for how long |
| `confirmation_s` | float | Length of the answer window |
| `confirmation_deadline` | float \| null | Unix time the window closes (null unless confirming) |
| `confirmation_remaining_s` | float | Seconds left to answer (0 unless confirming) |
| `cooldown_remaining_s` | float | Seconds until the monitor re-arms |
| `was_moving_recently` | bool | Any motion sample above threshold in the last 60 s |
| `recent_motion_magnitude` | float | Peak motion energy in that window |
| `brightness_ema` / `brightness_baseline` | float | Short-term brightness and its running baseline (0–255) |
| `current_incident_id` | string \| null | Pending incident, or the most recent one |
| `is_test` | bool | The pending check was started from the dashboard test button |

If the monitor failed to start the response is `{"state": "disabled", "detail": "..."}`.

---

### `WS /v1/safety/events`

Live state transitions and alert lifecycle. On connect the server sends a snapshot (`data` has the same shape as `GET /status`), then one JSON message per event. Every message has `type` and `ts` (Unix seconds); fields are at the top level, not under `data`.

| `type` | Extra fields | When |
|--------|--------------|------|
| `snapshot` | `data` | Once, on connect |
| `state` | `from`, `to`, `reason`, `incident_id` | Every state change |
| `candidate_started` | `flagged_signals` | Fall signals started holding |
| `candidate_reset` | `reason` | They stopped before the 8 s debounce |
| `confirming` | `incident_id`, `deadline`, `confirmation_s`, `prompt`, `is_test` | The wearer is being asked |
| `heard` | `incident_id`, `text`, `classification` (`ok` \| `distress` \| `unclear`) | An answer arrived during a check |
| `escalating` | `incident_id`, `reason`, `contacts_count`, `keyframes_count` | Contacts are being alerted |
| `escalated` | `incident_id`, `outcome`, `delivered`, `channels` (`{name: {sent, failed, skipped}}`) | Sending finished |
| `cancelled` | `incident_id`, `outcome`, `heard_text` | The wearer said they are okay |
| `ping` | — | Keep-alive every 15 s when idle; ignore it |

```json
{"type": "state", "ts": 1721308900.0, "from": "confirming", "to": "cooldown", "reason": "alert cancelled", "incident_id": "inc_3f9a0c1d2e4b"}
```

---

### `GET /v1/safety/contacts`

**Response 200:**
```json
{
  "contacts": [
    {
      "id": "c_840302774d74",
      "name": "Mom",
      "phone": "+21612345678",
      "telegram_user_id": "123456789",
      "telegram_username": "",
      "channels": ["telegram", "whatsapp"],
      "notes": "primary contact",
      "created_at": 1721308800.0
    }
  ]
}
```

---

### `POST /v1/safety/contacts`

**Request:**
```json
{
  "name": "Mom",
  "phone": "+216 12 345 678",
  "telegram_user_id": "123456789",
  "telegram_username": "",
  "channels": ["telegram", "whatsapp"],
  "notes": "primary contact"
}
```

Rules (violations return **422** with a readable message):
- `channels` must contain at least one of `"telegram"`, `"whatsapp"`, `"call"`; unknown names are dropped.
- `telegram` needs `telegram_user_id` (the numeric chat id; the contact must press Start in a chat with the bot once). `telegram_username` only works for public channels and groups.
- `whatsapp` and `call` need `phone`: 5–15 digits, optionally with spaces, dashes, brackets and a leading `+`.
- `call` (Twilio) is paid and only used when `TWILIO_*` is configured.

**Response 200:** the created contact (shape as above).

---

### `DELETE /v1/safety/contacts/{contact_id}`

**Response 200:** `{"deleted": true, "contact_id": "c_840302774d74"}` · **400** malformed id · **404** not found.

---

### `POST /v1/safety/test_alert`

Starts a check immediately, skipping detection. The wearer is asked "Are you okay?" as in a real alert; if nobody answers, contacts receive a message clearly marked **"AeroGraph test alert - no action needed"**.

**Response 200:** `{"triggered": true, "state": "confirming", "incident_id": "inc_3f9a0c1d2e4b"}`

**Response 409:** the monitor is not in `monitoring` (already checking, escalating, or cooling down).

---

### `POST /v1/safety/cancel`

The "I'm okay" button. Cancels a pending check.

**Response 200:** `{"cancelled": true, "state": "cooldown"}`, or `{"cancelled": false, "state": "..."}` when nothing was pending or escalation had already started.

---

### `POST /v1/safety/voice_heard`

Pass a transcript of the wearer's answer (from any STT).

**Request:** `{"text": "I'm okay"}` (1–500 characters)

**Response 200:**
```json
{"accepted": true, "classification": "ok", "state": "cooldown"}
```
`accepted` is false when no check was pending (the text is then ignored). `classification` is `ok`, `distress` (escalation starts at once) or `unclear`.

---

### `POST /v1/safety/voice_audio`

Upload a short recording of the wearer's answer; the backend transcribes it with its STT (Groq Whisper, local fallback) and handles it like `voice_heard`.

**Request:** `multipart/form-data` with field `audio` (webm/ogg/wav, at most 2 MB).

**Response 200:** `{"transcription": "I'm okay", "classification": "ok", "state": "cooldown"}` · **409** no check pending · **413** too large.

---

### `GET /v1/safety/incidents?limit=50`

**Response 200:**
```json
{
  "incidents": [
    {
      "incident_id": "inc_3f9a0c1d2e4b",
      "started_at": 1721308800.0,
      "trigger": "2 of 3 fall signals held",
      "location_name": "kitchen",
      "session_id": "session_a1b2c3d4e5f6",
      "is_test": false,
      "outcome": "escalated_and_sent",
      "resolved_at": 1721308842.0,
      "channels": {
        "telegram": {"sent": 1, "failed": 0, "skipped": 0,
                     "details": [{"contact_id": "c_840302774d74", "ok": true, "skipped": false, "detail": "sent"}]},
        "whatsapp": {"sent": 0, "failed": 1, "skipped": 0,
                     "details": [{"contact_id": "c_840302774d74", "ok": false, "skipped": false, "detail": "bridge unreachable (ConnectError)"}]},
        "twilio": {"sent": 0, "failed": 0, "skipped": 0, "details": []}
      }
    }
  ],
  "total_returned": 1
}
```

`outcome`: `in_progress` · `cancelled_by_voice` · `cancelled_by_ui` · `escalated_and_sent` (at least one message delivered) · `escalation_failed` (nothing delivered) · `escalation_no_contacts` · `error` (see the server log). `note` is present when there is something to add (what was heard, why sending failed). Details never contain phone numbers or tokens.

**Query params:** `limit` (1–500, default 50).

---

### Alert fan-out

On escalation all channels are tried in parallel; one failing never blocks the others. A channel that is not configured reports its contacts as `skipped`, which is neither a delivery nor a failure.

| Channel | Requirement | Content |
|---------|-------------|---------|
| **Telegram** | `TELEGRAM_BOT_TOKEN` | Text alert, up to 3 recent camera frames, short spoken voice note |
| **WhatsApp** | Bridge in `notifier-whatsapp/` on `WHATSAPP_BRIDGE_URL` (must be localhost) with the same `WHATSAPP_BRIDGE_SECRET` on both sides | Text alert and up to 3 frames |
| **Twilio** (optional, paid) | `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM` | Phone call reading the alert twice. Not available for Tunisian (+216) numbers. |

The message says who (`AEROGRAPH_USER_NAME`, or a neutral phrase), what happened (no answer, or asked for help), when, and the last known place, then asks the contact to call or check on the wearer.

---

### Client example

```javascript
const token = localStorage.getItem("aerograph:auth-token")
const ws = new WebSocket(
  "ws://localhost:8000/v1/safety/events",
  token ? ["aerograph", `auth.${token}`] : undefined,
)
ws.onmessage = (evt) => {
  const msg = JSON.parse(evt.data)
  if (msg.type === "snapshot") render(msg.data)
  else if (msg.type === "state") showState(msg.to, msg.reason)
  else if (msg.type === "confirming") startCountdown(msg.deadline)
  else if (msg.type === "escalated") showOutcome(msg.outcome, msg.channels)
}
```
