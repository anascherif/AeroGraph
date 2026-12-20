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
      "co_occurred_with": ["obj_3", "obj_7"]
    }
  ]
}
```

**Errors:** 404 if session not found.

---

### `GET /v1/session/{session_id}/scenes`

List raw scenes (3-second windows) with frame-level detections.

**Response 200:**
```json
{
  "session_id": "session_a1b2c3d4e5f6",
  "scenes": [
    {
      "index": 0,
      "start": 1721308800.123,
      "end": 1721308845.789,
      "sightings": {
        "cup": {
          "first_seen": 1721308800.123,
          "last_seen": 1721308845.789,
          "frame_count": 15,
          "first_bbox": [300, 220, 340, 260],
          "last_bbox": [305, 225, 345, 265],
          "first_centroid": [320, 240],
          "last_centroid": [325, 245],
          "avg_confidence": 0.92,
          "frame_w": 640,
          "frame_h": 480
        },
        "bottle": {
          "first_seen": 1721308810.0,
          "last_seen": 1721308840.0,
          "frame_count": 8,
          "first_bbox": [400, 180, 450, 250],
          "last_bbox": [405, 185, 455, 255],
          "first_centroid": [425, 215],
          "last_centroid": [430, 220],
          "avg_confidence": 0.87,
          "frame_w": 640,
          "frame_h": 480
        }
      },
      "persist_counter": 3
    }
  ]
}
```

**Errors:** 404 if session not found.

---

### `GET /v1/sessions`

List every known session across all locations.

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
      "object": "cup",
      "status": "moved",
      "category": "personal",
      "displacement_m": 0.42,
      "direction": "right",
      "co_occurrence_before": ["fridge"],
      "co_occurrence_after": ["fridge"],
      "note": "The cup moved about 0.42 meters to your right."
    },
    {
      "object": "keys",
      "status": "new",
      "category": "personal",
      "displacement_m": null,
      "co_occurrence_before": [],
      "co_occurrence_after": ["wallet"],
      "note": "The keys appeared in the current session."
    }
  ],
  "summary": {
    "new": 1,
    "missing": 0,
    "moved": 1,
    "context_changed": 0,
    "unchanged": 10
  }
}
```

**Status values:**
| Status | Meaning |
|--------|---------|
| `new` | Object only in current session |
| `missing` | Object only in reference session |
| `moved` | Same object_id, centroid shifted > threshold, **and** shares ≥1 neighbour with reference |
| `context_changed` | Object present but neighbour set changed significantly (anchors moved/removed) |
| `unchanged` | Same position, same neighbours |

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

## 4. Query

Endpoints under `/v1/query`. Natural-language questions about the environment.

### `POST /v1/query`

Answer a text question. Uses spatial graph + LLM (glm-5.1 via NVIDIA NIM).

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
| `session_id` | no | latest session | If empty, uses most recent session |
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
- Returns 503 if LLM unavailable (NVIDIA_API_KEY not set or NIM down).
- Returns 400 if no sessions exist.

---

### `POST /v1/query/voice`

Upload audio → transcribe (Groq Whisper → local faster-whisper fallback) → answer.

**Request:** `multipart/form-data`
| Field | Type | Required |
|-------|------|----------|
| `audio` | file | yes |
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

**Errors:** 400 empty audio, 422 transcription failed, 503 LLM/STT unavailable.

---

### `POST /v1/query/speak`

Upload audio → transcribe → answer → speak aloud (pyttsx3, non-blocking).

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

**Notes:** Audio plays on server machine (not streamed back). Returns immediately after queuing speech.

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
- Returns empty results + error message if CLIP not loaded yet (first query triggers ~2 min download).
- Does not require `session_id`; searches across all locations or filtered by `location_name`.

---

## 5. Live Stream

Endpoints under `/v1/session/{session_id}/`.

### `WS /v1/session/{session_id}/stream`

WebSocket. Subscribes to live camera + detection loop for a session.

**Query params:**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `include_frame` | boolean | `false` | If true, includes base64 JPEG (`frame_b64`) in each frame message |

**Connection:**
- Validates session exists (closes with code 4004 if not).
- Gets/creates shared `CameraStream` singleton, binds it to the session.
- Sends initial status ack, then one message per detection pass (~5 FPS).

**Messages (server → client):**

**Status ack (first message after accept):**
```json
{
  "type": "status",
  "session_id": "session_a1b2c3d4e5f6",
  "streaming": true,
  "include_frame": false
}
```

**Frame message (repeated):**
```json
{
  "type": "frame",
  "timestamp": 1721308850.123,
  "frame_shape": [480, 640],
  "detections": [
    { "class": "cup", "bbox": [300,220,340,260], "confidence": 0.91 },
    { "class": "bottle", "bbox": [400,180,450,250], "confidence": 0.85 }
  ],
  "roll": 0,
  "frame_b64": "/9j/4AAQSkZJRgABAQ..."  // only if include_frame=true
}
```

**Close codes:**
| Code | Reason |
|------|--------|
| 4004 | Session not found |
| 1000 | Normal closure (client disconnected) |

**Notes:**
- Single `CameraStream` instance shared across all WS connections (subscriber model).
- Camera auto-starts on first subscriber, auto-stops when last unsubscribes.
- `roll` field reserved for future IMU integration (currently 0.0).

---

### `GET /v1/session/{session_id}/snapshot`

One-shot REST snapshot of latest frame + detections.

**Query params:**
| Param | Type | Default |
|-------|------|---------|
| `include_frame` | boolean | `true` |

**Response 200:**
```json
{
  "available": true,
  "timestamp": 1721308850.123,
  "frame_shape": [480, 640],
  "detections": [
    { "class": "cup", "bbox": [300,220,340,260], "confidence": 0.91 }
  ],
  "roll": 0,
  "frame_b64": "/9j/4AAQSkZJRgABAQ..."
}
```

**Response if camera not running:**
```json
{
  "available": false,
  "detail": "Detection loop not running."
}
```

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
