# AeroGraph API Reference

**Base URL:** `http://localhost:8000`  
**Prefix:** All endpoints under `/v1` unless noted.

### Authentication

Set `AEROGRAPH_AUTH_TOKEN` in `.env` whenever the backend is reachable from another device (for example a phone on the same Wi-Fi). When it is set:

- every `/v1` HTTP endpoint requires `Authorization: Bearer <token>` and answers `401` without it;
- every WebSocket (`/v1/session/{id}/stream`, `/v1/safety/events`) must offer two subprotocols, `aerograph` and `auth.<token>`, for example `new WebSocket(url, ["aerograph", "auth." + token])`. The server accepts with `aerograph`, so the token is never echoed back. A missing or wrong token is accepted and then closed with code **4401**, so the client can tell a bad token from a network error;
- the token is never read from the URL: a `?token=` query parameter is ignored.

`GET /health` and `GET /` stay open and return no secrets. When a token is set, `/docs`, `/redoc` and `/openapi.json` answer `404`.

When the token is empty, nothing is checked and anyone who can reach the server can read the wearer's location and camera and control safety alerts; the server logs a warning at startup. Even on one computer, other programs and other users of it can reach `localhost`, so set a token whenever the dashboard is used for real.

Clients should always offer the `aerograph` subprotocol, token or not: a browser that offers subprotocols drops a connection the server accepts without one, and the server always picks `aerograph` when it is offered.

### CORS

Browser origins allowed to call the API come from `AEROGRAPH_CORS_ORIGINS` (comma separated, default `http://localhost:3000,http://127.0.0.1:3000`). Add the address you open the dashboard from, such as `http://192.168.1.20:3000`. Credentialed CORS is off: the API uses a bearer token, not cookies.

### Cross-origin protection

CORS only stops a page from *reading* responses; it does not stop it from *sending* requests. So, token or not:

- a `POST`, `PUT`, `PATCH` or `DELETE` whose `Origin` header is not in `AEROGRAPH_CORS_ORIGINS` (and is not the backend's own address, see below) is refused with `403 {"detail": "Origin not allowed"}`;
- a WebSocket handshake with such an `Origin` is accepted and closed with code **4403**.

The backend's own address (`Origin` equal to `scheme://Host`) only counts when the `Host` cannot be re-pointed by DNS: `localhost` (or `*.localhost`), a literal IP address such as `192.168.1.20:8000`, or a name listed in `AEROGRAPH_ALLOWED_HOSTS` (comma separated, e.g. `laptop.local`). Otherwise a page at `http://evil.example:8000` whose name is switched to `127.0.0.1` after it loads (DNS rebinding) would pass as same-origin. This guard covers writes and WebSockets; without a token, reads remain open to such a page, so set `AEROGRAPH_AUTH_TOKEN` whenever the backend is reachable by anything but you.

Requests without an `Origin` header (curl, scripts, the phone app) are not affected.

### Request size

Request bodies larger than `AEROGRAPH_MAX_BODY_BYTES` (default 12 MB) are refused with `413` before they are read, whether they declare a `Content-Length` or are sent in chunks. Individual endpoints have smaller limits on top (2 MB for a spoken safety answer).

### Invalid ids

Session ids are generated as `session_<12 hex>`. Any id in a path or body that is not 1-64 letters, digits, `_` or `-` (starting with a letter or digit) is rejected with `400 {"detail": "Invalid session_id."}` before it can reach the file system.

---

## 1. Health

### `GET /health`

Service health check. Returns the status of each pipeline component. Open without a token; it reports readiness flags only (no paths, names, ids or secrets).

**Response 200:**
```json
{
  "status": "ok",
  "yolo_loaded": true,
  "chroma_ready": true,
  "clip_loaded": false,
  "visual_search_status": "still loading, try again in a minute",
  "spatial_graph_ready": true,
  "camera_streaming": false,
  "safety_monitor_ready": true,
  "safety_server_speech": true,
  "notifier_bus_ready": true,
  "telegram_enabled": false,
  "whatsapp_enabled": true,
  "twilio_enabled": false,
  "auth_enabled": true
}
```

**Fields:**
| Field | Type | Meaning |
|-------|------|---------|
| `status` | string | Always `"ok"` if server responds |
| `yolo_loaded` | bool | YOLO11n detector loaded and ready |
| `chroma_ready` | bool | ChromaDB is open (visual search finished loading) |
| `clip_loaded` | bool | CLIP + ChromaDB finished loading. They load on a background thread at startup, so the API is usable before this flips to `true` |
| `visual_search_status` | string | `"ready"`, or why visual search is unavailable: `disabled by AEROGRAPH_VISUAL_SEARCH=0`, `missing packages: torch, open_clip`, `still loading, try again in a minute`, `failed to load, see the server log` |
| `spatial_graph_ready` | bool | SpatialGraph initialised (session manifests on disk) |
| `camera_streaming` | bool | Frames are arriving from the camera right now. `false` while no session records, and also while the loop waits for a camera that is not reachable |
| `safety_monitor_ready` | bool | SafetyMonitor initialised |
| `safety_server_speech` | bool | The backend's speaker says the safety prompts (`AEROGRAPH_SAFETY_SERVER_SPEECH`, default on). The dashboard says them itself when this is false or it runs on another machine |
| `notifier_bus_ready` | bool | NotifierBus (Telegram + WhatsApp + Twilio) constructed on startup |
| `telegram_enabled` | bool | `TELEGRAM_BOT_TOKEN` is set |
| `whatsapp_enabled` | bool | A loopback `WHATSAPP_BRIDGE_URL` and `WHATSAPP_BRIDGE_SECRET` are set. Whether the bridge is running and linked is reported per contact when an alert is sent |
| `twilio_enabled` | bool | `TWILIO_SID`, `TWILIO_TOKEN`, and `TWILIO_FROM` all set |
| `auth_enabled` | bool | `AEROGRAPH_AUTH_TOKEN` is set, so `/v1` requires the token |

---

## 2. Session Management

All endpoints under `/v1/session`.

### `POST /v1/session/start`

Begin a new capture session at a named location. **The camera starts now** and keeps running while the session records, whether or not a dashboard is connected, so the safety monitor, the obstacle announcer and the spatial memory always see frames. If the camera is not reachable yet (phone app not started), it keeps retrying with backoff until it is, or until the session stops.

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

**Errors:** 422 if `location_name` is empty or longer than 128 characters; 500 if SpatialGraph is not initialised.

---

### `POST /v1/session/{session_id}/stop`

Finish a session. Persists manifest + objects to disk. Every live stream watching this session, from any client, receives a `session_stopped` error and is closed with **4009**. If another session is still recording, the camera switches to it; otherwise the camera stops, even if dashboards are still open. Stopping a session that already stopped returns it unchanged (the first `stopped_at` is kept).

Sessions are saved when a scene closes and every few seconds while recording. Sessions still recording when the server shuts down are stopped and saved; sessions a killed server left recording are closed at the next start, with `stopped_at` set to the end of their last scene.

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

**Errors:** 400 for an invalid id, 404 if the session is not found.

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

### `DELETE /v1/session/{session_id}`

Delete a stopped session: its manifest on disk and, when visual search is
loaded, every keyframe embedding it added to ChromaDB. This cannot be undone.

**Response 200:**
```json
{ "session_id": "session_a1b2c3d4e5f6", "deleted": true, "keyframes_removed": 14 }
```

| Status | When |
|--------|------|
| 400 | `session_id` is not a valid id |
| 404 | No such session |
| 409 | The session is still recording; stop it first |

Sessions can also expire on their own: with `AEROGRAPH_RETENTION_DAYS` set,
stopped sessions that ended longer ago than that are deleted the same way at
startup and then once an hour.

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

**Errors:** 400 for an invalid `session_id`, 503 if the camera is not running or its latest frame is more than 5 s old (an old frame would describe the room as it was), 404 if no previous stopped session exists at that location.

In a live diff an object is only `moved` after the camera's own movement is taken out: the shift that most objects of the remembered scene agree on is treated as the camera turning, so pointing the phone another way does not report the whole room as moved. With too few of those objects in view, nothing is called moved.

All three diff endpoints answer 400 for an invalid session id.

---

## 4. Query

Endpoints under `/v1/query`. Natural-language questions about the environment.

### `POST /v1/query`

Answer a text question from spatial memory, using the LLM (glm-5.1 via NVIDIA NIM) only when needed.

- **Memory fast path (no LLM call):** "where is / where's / where did I leave / have you seen / find / is there <thing>" when `<thing>` names an object the detector knows, and questions about the user's own surroundings ("what's around me / in front of me / what do you see / describe the room / where am I"). The object is the noun phrase before any preposition, pronoun or time word ("the cup **on the table**", "my phone **yesterday**", "a chair **near me**"). Everyday words map to detector classes (`phone` → `cell phone`, `mug` → `cup`, `sofa` → `couch`, plurals too). Everyday things the detector cannot see (glasses, keys, wallet, charger, stairs, ...) get an honest `"I can't recognise keys yet. ..."`. Anything else ("where can I sit", "is there a car coming", "what's in front of the TV") goes to the LLM. Answers use clock positions relative to where the camera faced (12 o'clock is straight ahead, the frame spans about 10 to 2), coarse distances (`within reach`, `close by`, `a few steps away`, `across the room`) and recency (`40 seconds ago`). The live camera view is used when it is under 5 s old and bound to the session; otherwise this visit's memory, then earlier visits (same location first).
  - e.g. `"Your cup is at 2 o'clock, close by, near the laptop."`
  - e.g. `"I haven't seen your remote during this visit. I last saw it here about 10 minutes ago, near the couch."`
- **LLM path:** other questions. The context lists each object as `cup (personal): 2 o'clock, close by, seen 40 s ago, near laptop`, plus changes since the last visit when `location_name` is given.
- **Fallback:** if the LLM errors, returns nothing or takes longer than `AEROGRAPH_LLM_TIMEOUT_S` (default 10 s), the answer comes from memory, prefixed with `"I'm offline right now, so this is from memory. "`. A where-question about something memory cannot answer says so instead: `"I'm offline right now and can't find the dog from memory. ..."`.

Every answer says where it came from:

| Field | Values | Meaning |
|-------|--------|---------|
| `source` | `"memory"` \| `"llm"` | `memory`: answered from the spatial memory alone, works offline (fast path, fallback, or no session). `llm`: written by the language model from the memory context |
| `intent` | `"where"` \| `"around"` \| `null` | The fast-path question type, or `null` for everything else |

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
  "answer": "Your keys are at 2 o'clock, close by, near the coffee maker.",
  "source": "memory",
  "intent": "where",
  "session_id": "session_f6e5d4c3b2a1",
  "location_name": "kitchen"
}
```

**Notes:**
- An unavailable LLM (NVIDIA_API_KEY not set, NIM down, or no answer within `AEROGRAPH_LLM_TIMEOUT_S`) does not cause an error: the answer comes from memory instead, and `source` is `"memory"`.
- Returns 400 if no sessions exist or `session_id` is invalid, 503 if the spatial graph is not loaded.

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
  "answer": "Your keys are at 2 o'clock, close by.",
  "source": "memory",
  "intent": "where",
  "transcription": "where are my keys",
  "session_id": "session_f6e5d4c3b2a1"
}
```

**Errors** (all `{"detail": "..."}`):
| Status | When |
|--------|------|
| 400 | Empty audio, no session exists, or invalid `session_id` |
| 413 | Audio larger than 10 MB |
| 422 | No speech recognised |
| 503 | Speech-to-text unavailable (no Groq key and no local model). Secrets are removed from the detail |

The upload is read in chunks and refused with 413 as soon as it passes 10 MB, the same limit as `/v1/safety/voice_audio`. LLM failures fall back to a memory answer, as for `/v1/query`. Transcripts and answers are only logged at DEBUG level.

---

### `POST /v1/query/speak`

Upload audio → transcribe → answer → speak aloud on the server (non-blocking). The answer interrupts ordinary speech but never an obstacle alert or the safety check.

Server speech has four levels, highest first: `safety` (the "are you okay?" check), `hazard` (obstacle alerts with `AEROGRAPH_SERVER_SPEECH=1`), `answer` (this endpoint) and `normal`. New speech interrupts only a strictly lower level and drops queued lower-level speech; speech of the same or a higher level finishes first.

**Request:** Same as `/voice` (`multipart/form-data`).

**Response 200:**
```json
{
  "answer": "Your keys are at 2 o'clock, close by.",
  "source": "memory",
  "intent": "where",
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
- CLIP + ChromaDB load in the background at server start when `torch`, `open_clip` and `chromadb` are installed (disable with `AEROGRAPH_VISUAL_SEARCH=0`). Until then the response is `{"results": [], "total": 0, "error": "Visual search is not available: <reason>."}`, where the reason is e.g. `missing packages: torch, open_clip`, `still loading, try again in a minute` or `failed to load, see the server log`. The same reason is in `/health` as `visual_search_status`.
- Returns 503 if the search itself fails.
- Does not require `session_id`; searches across all locations or filtered by `location_name`.

---

## 5. Live Stream

Endpoints under `/v1/session/{session_id}/`.

### `WS /v1/session/{session_id}/stream`

WebSocket. Taps into the live camera + detection loop of a recording session. The camera is already running (it starts with the session); this socket only lets a client watch it. Auth: subprotocols `["aerograph", "auth.<token>"]`, see [Authentication](#authentication).

**Query params:**
| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `include_frame` | boolean | `false` | If true, each frame message includes a base64 JPEG (`frame_b64`) of that exact frame with boxes drawn |

**Connection:**
- The server accepts (with subprotocol `aerograph` when offered), then closes with **4401** for a missing or wrong token, **4004** if the session does not exist or **4009** if it exists but is no longer recording. Only a recording session can take over the camera, so an old dashboard tab cannot redirect detections into a stopped session.
- The shared camera is bound to the session; if several recording sessions are streamed, the most recent connection wins.
- When the session is stopped (by this client or any other), the socket receives a `session_stopped` error and is closed with **4009**. A stream never keeps the camera on after recording ends.
- Sends a status ack, then one message per processed frame (up to `AEROGRAPH_STREAM_FPS`, default 8).
- A slow client skips frames rather than falling behind: it always receives the newest ones. Obstacle alerts (`events`) of skipped frames are moved to the next frame it receives, so none is lost.

**Messages (server → client):**

Status ack (first message):
```json
{
  "type": "status",
  "session_id": "session_a1b2c3d4e5f6",
  "streaming": true,
  "include_frame": false,
  "camera": "connected"
}
```
`camera` is the camera state when the client joined: `starting` (opening the camera), `connected` (frames are arriving) or `reconnecting` (the camera dropped or is not reachable yet). Later changes arrive as `camera` messages.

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
  "events": [
    {
      "type": "announce",
      "priority": "high",
      "text": "Chair ahead, within reach",
      "class": "chair",
      "distance": "within_reach",
      "side": "ahead",
      "clock": 12,
      "timestamp": 1721308850.123
    }
  ],
  "frame_b64": "/9j/4AAQSkZJRgABAQ..."
}
```
- `roll`: frame counter since the server started (increases by one per processed frame).
- `events`: present only when a frame observer produced events for this frame (see below).
- `frame_b64`: only with `include_frame=true`.

**Obstacle announcements (`events[].type == "announce"`).** The server's hazard announcer watches every frame and emits at most one alert per frame for obstacles in the user's way (hazard-category objects, furniture you can walk into, people and vehicles):

| Field | Values |
|-------|--------|
| `priority` | `"high"` (vehicles, anything within reach, or close by straight ahead) or `"normal"` |
| `text` | Sentence to read aloud, e.g. `"Someone on your left, close by"` |
| `class` | Detector class |
| `distance` | `"within_reach"`, `"close"` (close by) or `"few_steps"` (a few steps away). Objects across the room (`"far"`) are not announced |
| `side` | `"left"`, `"ahead"` or `"right"` |
| `clock` | Clock direction, 12 is straight ahead (the frame spans about 10 to 2) |
| `timestamp` | Frame time, Unix seconds |

An object is announced when it appears or first comes within a few steps, and again only if it comes closer or leaves for a while and returns after an 8 s per-class cooldown. There are at least 2.5 s between any two alerts, and the announcer forgets what it said whenever the camera loop restarts. The dashboard reads the `text` aloud (high priority interrupts). Set `AEROGRAPH_SERVER_SPEECH=1` to also speak high-priority alerts on the computer running the backend; it is off by default so the two do not talk over each other.

Camera state (sent when frames start arriving, when an IP camera drops and comes back, or when a recording session is waiting for a camera that is not reachable yet). `connected` means frames are actually arriving, not just that the connection opened:
```json
{ "type": "camera", "state": "reconnecting" }
{ "type": "camera", "state": "connected" }
```
After `CAMERA_MAX_READ_FAILURES` empty reads (default 20) the capture is reopened with backoff from 0.5 s up to 8 s. A camera that is not reachable is retried the same way for as long as the session records, so a missing camera shows as `reconnecting`, not as an error. A video file source is played in a loop at its own frame rate and never reports `reconnecting` at its end.

Error (always the last message; the server then closes the socket):
```json
{
  "type": "error",
  "code": "session_stopped",
  "detail": "This session was stopped."
}
```
| `code` | Close code | When |
|--------|------------|------|
| `session_stopped` | 4009 | The session was stopped, by this client or another one |
| `pipeline_error` | 1011 | The detection loop failed and could not restart |

A frame that fails to process is skipped, and a detection loop that fails while the session records restarts by itself.

**Close codes:**
| Code | Reason |
|------|--------|
| 1000 | Normal closure (client disconnected) |
| 1011 | The pipeline failed (a `pipeline_error` message precedes it) |
| 4401 | Missing or wrong auth token (only when `AEROGRAPH_AUTH_TOKEN` is set) |
| 4004 | Session not found |
| 4009 | Session is not recording: stopped before the client connected (or the server restarted since it started), or stopped while connected (a `session_stopped` message precedes it) |

**Notes:**
- One `CameraStream` is shared by all connections. The camera runs exactly while a session is recording: opening or closing the dashboard never starts, pauses or extends recording or the safety monitor.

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
- `cam.add_start_listener(fn)` calls `fn()` on the detection thread each time a loop starts, before its first frame; use it to reset per-stream state. The obstacle announcer is wired this way in `backend/main.py`.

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
| `chroma_ready` | ChromaDB opened by the visual search loader | Still loading, disabled, or missing packages |
| `clip_loaded` | CLIP + ChromaDB finished loading in the background | Still loading, disabled, or missing packages (see `visual_search_status`) |
| `spatial_graph_ready` | SpatialGraph initialised | Initialisation failed |
| `camera_streaming` | Frames arriving from the camera | No session recording, or the camera is not reachable |
| `auth_enabled` | `AEROGRAPH_AUTH_TOKEN` set | Open API (local only) |

---

## 7. Common Error Shapes

**404 Not Found:**
```json
{ "detail": "Session 'session_xxx' not found." }
```

**401 Unauthorized** (token set, header missing or wrong):
```json
{ "detail": "Missing or invalid Authorization header. Expected: Bearer <token>" }
```

**403 Forbidden** (a write from a web page on another origin, see [Cross-origin protection](#cross-origin-protection)):
```json
{ "detail": "Origin not allowed" }
```

**413 Payload Too Large** (body over `AEROGRAPH_MAX_BODY_BYTES` or an endpoint's own limit):
```json
{ "detail": "Request body too large (limit 12 MB)." }
```

**503 Service Unavailable** (speech-to-text down; the LLM never causes a 503, its failures fall back to memory):
```json
{ "detail": "Speech-to-text is unavailable (GROQ_API_KEY is not set; local model: ...)." }
```

**400 Bad Request:**
```json
{ "detail": "No session yet. Start one first." }
```
```json
{ "detail": "Invalid session_id." }
```

**422 Unprocessable Entity:**
```json
{ "detail": "No speech recognised. Please try again." }
```

---

## 8. Environment Variables (`.env`)

See `.env.example` for every variable with comments. The main ones:

| Variable | Default | Description |
|----------|---------|-------------|
| `NVIDIA_API_KEY` | empty | NVIDIA NIM key (free) for open questions. Without it, answers come from memory |
| `GROQ_API_KEY` | empty | Groq key (free) for speech-to-text; falls back to local faster-whisper if installed |
| `CAMERA_SOURCE` | `0` | Camera index or IP camera URL |
| `AEROGRAPH_AUTH_TOKEN` | empty | Shared API token, see [Authentication](#authentication) |
| `AEROGRAPH_CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000` | Allowed dashboard origins (also the only origins allowed to write or open WebSockets) |
| `AEROGRAPH_ALLOWED_HOSTS` | empty | Host names at which a page from the backend's own address may write (see [Cross-origin protection](#cross-origin-protection)); `localhost` and IP addresses always may |
| `AEROGRAPH_SAFETY_SERVER_SPEECH` | `1` | `0` keeps the backend's speaker quiet during safety checks; the dashboard says the prompts instead |
| `AEROGRAPH_MAX_BODY_BYTES` | `12582912` (12 MB) | Largest request body accepted |
| `AEROGRAPH_SERVER_SPEECH` | `0` | `1` speaks high-priority obstacle alerts on the backend computer too |
| `AEROGRAPH_USER_NAME` | empty | Name used in safety alerts to contacts |
| `AEROGRAPH_VISUAL_SEARCH` | `1` | `0` skips loading CLIP + ChromaDB |
| `AEROGRAPH_LLM_TIMEOUT_S` | `10` | Seconds to wait for the LLM before answering from memory |
| `AEROGRAPH_STREAM_FPS` | `8` | Target detection rate |
| `AEROGRAPH_RETENTION_DAYS` | `0` | Delete stopped sessions (and their keyframes) older than this many days; `0` keeps everything |
| `TELEGRAM_BOT_TOKEN`, `WHATSAPP_BRIDGE_URL`, `WHATSAPP_BRIDGE_SECRET`, `TWILIO_*` | empty | Alert channels, see [Alert fan-out](#alert-fan-out) |

---

## 9. Quick curl Examples

With `AEROGRAPH_AUTH_TOKEN` set, add `-H "Authorization: Bearer $AEROGRAPH_AUTH_TOKEN"` to every `/v1` call.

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
import json
import os

import websockets

async def listen():
    uri = "ws://localhost:8000/v1/session/session_xxx/stream?include_frame=false"
    token = os.environ.get("AEROGRAPH_AUTH_TOKEN", "")
    protocols = ["aerograph"] + ([f"auth.{token}"] if token else [])
    async with websockets.connect(uri, subprotocols=protocols) as ws:
        print(await ws.recv())  # status ack
        async for msg in ws:
            data = json.loads(msg)
            if data["type"] == "frame":
                print(f"Frame {data['timestamp']}: {len(data['detections'])} detections")
                for event in data.get("events", []):
                    if event["type"] == "announce":
                        print("Say:", event["text"])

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
Once `escalating` has started the alert cannot be cancelled: messages may already be on their way. The wearer always hears how it ended: who was reached, that nobody could be reached, or that delivery could not be confirmed.

**Detection signals (at least 2 of 3 must hold together for 8 s):**
- Stillness — mean absolute difference between consecutive grey frames below ~1 grey level for 1 s.
- Sudden drop — mean *downward* Farneback optical flow on an 80×80 thumbnail above `SAFETY_TILT_VERT_FLOW` (4 px). A fall is a short jolt, so a drop counts as "recent" for `SAFETY_TILT_LATCH_S` (15 s).
- Darkness — short-term brightness at least `SAFETY_BRIGHTNESS_DROP_PCT` (60%) below a slow running baseline for 3 s (camera face down or covered). Ignored when the baseline itself is very dark.

**Anti-false-alarm guard:** a check only starts if the wearer was moving within the last 60 s. Someone sitting still for five minutes does not trigger an alert.

**Answers.** Cancelling a real alert by mistake is the worst outcome, so an answer cancels only when every word in it comes from a closed vocabulary: an optional leading "no"/"nope"/"yes", one or more affirmative phrases ("I'm okay", "I'm fine", "all good", "ça va", "je vais bien", "c'est bon", "labas", "hamdoulah"), and optionally "thanks", "really" or a reassurance ("no need to call anyone", "don't call anyone", "I don't need help", "nothing's wrong", "false alarm"). A bare "yes" or "okay" cancels only on its own ("okay mom", "okay thanks", "okay okay" do not). Answers longer than 12 words never cancel.

- Words of distress ("help", "I fell", "I can't get up", "call someone", "come get me", "I'm on the floor", "trapped", "stop it", "get off me", "aidez-moi", "au secours", "par terre", "3awenni", "tbib") and negated affirmatives ("I'm not okay", "I don't think I'm fine", "yeah no", "ça va pas", "manich labas", a bare "no") escalate immediately. Once the wearer asked for help in a check, a later "I'm okay" no longer cancels it.
- Anything else is unclear: other words ("I'm fine, where am I"), hedges ("I'm okay-ish", "kind of", "ça va aller", "bof ça va", "nchallah labas"), cut-off recordings ("okay so", "I'm fine, I'm just", a transcript ending in "—" or "..."), questions ("am I okay", "you okay", a question mark), "stop", "cancel", "never mind", emoji and background speech. The check keeps waiting, the wearer is asked once more, and silence escalates when the window ends.
- Our own prompts picked up by the microphone (any run of three or more of their words) are removed first and the rest is judged on its own: "Are you okay? Say I'm okay… help!" escalates; the prompt alone is unclear.

The full table of tested phrases is in `backend/test_safety_phrase_table.py`. Answers are transcribed with language detection, so English, French and Tunisian Arabic all work. Speech only counts while a check is pending or, after an alert, for the follow-up, so nothing said earlier can cancel a later alert.

**After an alert.** If the wearer says they are okay after contacts were alerted, they hear that help is already on the way. When at least one contact was reached on Telegram or WhatsApp, they are also offered a follow-up: saying "tell my contacts I'm okay" or pressing the dashboard button (`POST /all_clear`) sends a short text update ("... now says they're okay") to the contacts who got the alert. It is never sent from a plain "I'm okay", is never a phone call, and is recorded on the incident. The request has to stand on its own ("please tell my contacts I'm okay", "I'm okay, tell my contacts I'm okay", "send the all clear"); "did you tell them I'm okay", "send the all clear when I'm home" or "tell them I'm okay, come get me" do not send it. The offer stays open for 30 minutes, or until a new check starts.

**Speech.** Everything the monitor says is published as a `speech` event. The backend says it on its own speaker unless `AEROGRAPH_SAFETY_SERVER_SPEECH=0`; the dashboard says it with the browser's voice when the backend's speaker is off or the dashboard is not on the same machine as the backend (both addresses loopback), so one machine never hears it twice.

**The monitor sees frames whenever the camera loop runs**: while a session is recording, with or without a dashboard open. With no session recording, it is idle.

**Auth.** When `AEROGRAPH_AUTH_TOKEN` is set every endpoint below requires `Authorization: Bearer <token>`. Browsers cannot set headers on a WebSocket, so `WS /v1/safety/events` takes the token as a subprotocol: `new WebSocket(url, ["aerograph", "auth." + token])` (the server answers with `aerograph`). A missing or wrong token is accepted and closed with 4401; a `?token=` query parameter is not accepted. If the monitor failed to start, the socket is accepted and closed with 4005 (a final code: do not retry). Writes and the WebSocket are refused from web pages on other origins (see [Cross-origin protection](#cross-origin-protection)). Mutating endpoints allow 20 requests per minute per client, except `/cancel`, which is never rate limited.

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
  "is_test": false,
  "follow_up": null,
  "server_speech": true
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
| `follow_up` | object \| null | After an alert (for 30 min, or until the next check): `{incident_id, pending, available, sent}`. `pending` while the alert is still sending; `available` when a "they're okay" update can be sent (show the button only then); `sent` once it went out |
| `server_speech` | bool | The backend's own speaker says the prompts |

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
| `escalated` | `incident_id`, `outcome`, `delivered`, `timed_out`, `channels` (`{name: {sent, failed, skipped, timed_out}}`) | Sending finished |
| `cancelled` | `incident_id`, `outcome`, `heard_text` | The wearer said they are okay |
| `follow_up_offered` | `incident_id`, `available` | The wearer said "I'm okay" after the alert went out |
| `all_clear` | `incident_id`, `delivered`, `channels` | The "they're okay" update finished sending |
| `speech` | `incident_id`, `kind` (`prompt` \| `reprompt` \| `cancelled` \| `alerting` \| `outcome` \| `offer` \| `follow_up`), `text`, `server_spoken` | Something the monitor says to the wearer, published whether or not the backend's speaker says it |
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

**Request:** no body, or `{}` with `Content-Type: application/json`.

**Response 200:** `{"triggered": true, "state": "confirming", "incident_id": "inc_3f9a0c1d2e4b"}`

**Response 409:** the monitor is not in `monitoring` (already checking, escalating, or cooling down).

---

### `POST /v1/safety/cancel`

The "I'm okay" button. Cancels a pending check.

**Request:** `{"incident_id": "inc_3f9a0c1d2e4b"}` with `Content-Type: application/json`, naming the check the button was shown for, or `{}` when it is not known. With an id, the press can only cancel that check, so a late press never cancels the next one.

**Response 200:** `{"cancelled": true, "state": "cooldown"}`, or `{"cancelled": false, "state": "escalating"}` when escalation had already started (too late to cancel). Without an id, `{"cancelled": false, ...}` also means nothing was pending.

**Response 409:** `{"detail": "That safety check already ended"}`: the named check is no longer pending or escalating.

---

### `POST /v1/safety/all_clear`

After an alert went out: send the contacts who received it a short text update saying the wearer now says they're okay. Only offer it when `status.follow_up.available` is true. Sending runs in the background; the result arrives as an `all_clear` event and is spoken to the wearer.

**Request:** `{"incident_id": "inc_3f9a0c1d2e4b"}` or `{}` (JSON).

**Response 200:** `{"queued": true, "sent": false, "delivered": 0, "state": "cooldown"}`. While the alert itself is still sending, the update is queued and goes out right after it.

**Response 409:** no recent alert (or a different one), the update was already sent, or no contact can get one (only phone calls reached them).

---

### `POST /v1/safety/voice_heard`

Pass a transcript of what the wearer said (from any STT): the answer to "Are you okay?", or, after an alert, "tell my contacts I'm okay".

**Request:** `{"text": "I'm okay"}` (1–500 characters)

**Response 200:**
```json
{"accepted": true, "handled": true, "classification": "ok", "state": "cooldown"}
```
`accepted` is false when no check was pending and no follow-up was open (the text is then ignored). `handled` is false when the words did nothing: nothing was listening, or after an alert they were neither "I'm okay" nor a follow-up request. `classification` is `ok`, `distress` (escalation starts at once) or `unclear`.

---

### `POST /v1/safety/voice_audio`

Upload a short recording of what the wearer said; the backend transcribes it with its STT (Groq Whisper, local fallback) and handles it like `voice_heard`. Accepted while a check is pending and, after an alert, while the follow-up is open.

**Request:** `multipart/form-data` with field `audio` (webm/ogg/wav, at most 2 MB).

The language is detected, not assumed, so French and Tunisian answers are understood.

**Response 200:** `{"transcription": "I'm okay", "classification": "ok", "handled": true, "state": "cooldown"}` · **409** no check pending and no follow-up open · **413** too large · **503** speech-to-text is not available (no Groq key and no local model); press the button instead.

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
        "telegram": {"sent": 1, "failed": 0, "skipped": 0, "timed_out": 0,
                     "details": [{"contact_id": "c_840302774d74", "ok": true, "skipped": false, "timed_out": false, "detail": "sent"}]},
        "whatsapp": {"sent": 0, "failed": 1, "skipped": 0, "timed_out": 0,
                     "details": [{"contact_id": "c_840302774d74", "ok": false, "skipped": false, "timed_out": false, "detail": "bridge unreachable (ConnectError)"}]},
        "twilio": {"sent": 0, "failed": 0, "skipped": 0, "timed_out": 0, "details": []}
      },
      "follow_up": {"sent_at": 1721309000.0, "delivered": 1, "channels": {"telegram": {"sent": 1, "...": "..."}}}
    }
  ],
  "total_returned": 1
}
```

`outcome`: `in_progress` · `cancelled_by_voice` · `cancelled_by_ui` · `escalated_and_sent` (at least one message delivered) · `escalation_failed` (nothing confirmed delivered) · `escalation_no_contacts` · `error` (see the server log). A send counted as `timed_out` ran out of time and may still have arrived; `note` then says so. `note` is present when there is something to add (what was heard, why sending failed). `follow_up` is present once a "they're okay" update was sent. Details never contain phone numbers or tokens.

**Query params:** `limit` (1–500, default 50).

---

### Alert fan-out

On escalation every channel and every contact is sent in parallel, each with its own time limit (80 s), so a slow upload to one person never delays or hides a message already delivered to another. A channel that is not configured reports its contacts as `skipped`, which is neither a delivery nor a failure. For Telegram the text message is the alert; photos and the voice note follow within a fixed time budget and their failure does not make the alert a failure.

| Channel | Requirement | Content |
|---------|-------------|---------|
| **Telegram** | `TELEGRAM_BOT_TOKEN` | Text alert, up to 3 recent camera frames, short spoken voice note |
| **WhatsApp** | Bridge in `notifier-whatsapp/` on `WHATSAPP_BRIDGE_URL` (must be localhost) with the same `WHATSAPP_BRIDGE_SECRET` on both sides | Text alert and up to 3 frames |
| **Twilio** (optional, paid) | `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM` | Phone call reading the alert twice. Not available for Tunisian (+216) numbers. |

The message says who (`AEROGRAPH_USER_NAME`, or a neutral phrase), what happened (no answer, or asked for help), when, and the last known place, then asks the contact to call or check on the wearer. The optional follow-up is text only (Telegram, WhatsApp) and never a phone call.

---

### Client example

```javascript
const token = localStorage.getItem("aerograph:auth-token")
const ws = new WebSocket(
  "ws://localhost:8000/v1/safety/events",
  token ? ["aerograph", `auth.${token}`] : ["aerograph"],
)
ws.onmessage = (evt) => {
  const msg = JSON.parse(evt.data)
  if (msg.type === "snapshot") render(msg.data)
  else if (msg.type === "state") showState(msg.to, msg.reason)
  else if (msg.type === "confirming") startCountdown(msg.deadline)
  else if (msg.type === "escalated") showOutcome(msg.outcome, msg.channels)
}
```

---

## 12. Phone and memory

All routes here need the token like the rest of `/v1`.

### `WS /v1/camera/push`

Only when `CAMERA_SOURCE=phone`; otherwise closed with code `4409`. The phone
sends one JPEG per binary message and gets `{"type": "ack", "ok": bool}`
back before sending the next. The first frame starts a walk and 120 s
without frames ends it. The same socket carries events to the phone, as
JSON text messages after each ack and every 200 ms while idle:

| `type` | Fields | Meaning |
|---|---|---|
| `walk` | `state` (`started`/`ended`), `session_id` | a walk began or ended |
| `place` | `name`, `how` (`told`/`recognised`) | where the walk is |
| `place_unknown` | | the room wasn't recognised; the phone asks |
| `changes` | `text` | what changed since the last visit, said on arrival |
| `announce` | `text`, `priority`, `class`, `side`, `distance` | an obstacle warning |
| `nearby` | `items` [`{class, side, distance}`], `ts` | the closest things, twice a second, for the sonar |

While guiding ("take me to my cup") a `guide` event comes with every look,
about once a second: `state` (`guiding`, `searching`, `arrived`, `stopped`),
`text` (empty when there is nothing new to say), `priority` (`high` for
something in the way), `pan` (-1 far left to 1 far right) and `band`
(`within_reach`, `close`, `few_steps`, `far` or empty). For a thing a hand can
pick up, `guiding` goes on after the first `arrived`, now for the hand (`pan` is
where it has to move), and a second `arrived` ends it.

### `POST /v1/phone/command` and `POST /v1/phone/command_text`

A spoken command (multipart `audio`) or typed (`{"text": "..."}`). Response:

```json
{"transcription": "where are my keys", "intent": "where", "arg": "keys",
 "speech": "I think I saw your keys on your left in the kitchen, about 10 minutes ago.",
 "client_action": null}
```

`intent` is one of `around`, `changed`, `where`, `story`, `remember`,
`forget`, `where_am_i`, `set_place`, `sonar_on`, `sonar_off`, `quieter`,
`louder`, `help`, `okay`, `guide`, `guide_stop`, `read`, `read_all`, `spell`,
`seat`, `day`, `things`, `forget_all`, `forget_yes`,
`remind`, `reminders`, `reminders_off`, `left_behind`, `more`, `shorter`, `longer`, `practice_help`,
`repeat`, `slower`, `faster`, `tutorial` or `question`. Add `"brief": true` (a form
field with audio) for a short answer; the command "tell me more" gives the rest. `client_action` tells the phone what
to do itself: `sonar_on`, `sonar_off`, `quieter`, `louder`,
`repeat`, `slower`, `faster`, `tutorial` (all four with an empty `speech`), `read` (take a sharp photo, then `POST /v1/phone/read`),
`shorter`, `longer` (the phone keeps the choice), `practice_help` (the countdown, telling nobody),
`help_countdown` (5 s to cancel, then `POST /v1/safety/help`), `ask_place`,
or `teach` (a spoken "remember this as my X": the phone asks for it to be
held up, then sends the typed command, which takes the pictures). Only an
utterance that is wholly a call for help ("help", "call for help", "I need
help") is `help`; "help me find my keys" is a search.

### `POST /v1/phone/read`

Multipart `image` (JPEG or PNG, 8 MB at most) and `final` (`true` on the last
try). Response: `{"done": false, "speech": "Move closer."}` when a better
photo is needed, else `{"done": true, "speech": "It says: Fire exit."}`. With
`final` it always answers with what it could read. The photo is not stored;
the text stays in memory for "read everything" and "spell that".

### `POST /v1/safety/fall` and `POST /v1/safety/help`

Body `{"source": "phone-accelerometer"}` (lower case letters, digits and
`-`). `fall` starts the usual "Are you okay?" check (409 if one can't start
now); `help` alerts the emergency contacts at once without asking, escalates
a check already waiting, and is not held back by the cooldown of an earlier
alert. Both are rate limited like `test_alert`.

### `GET /v1/memory/places`

`{"places": [{"name": "bedroom", "objects": 12}]}`

### `GET /v1/memory/objects?place=bedroom`

```json
{"objects": [{"id": 3, "label": "cup 1", "name": "blue mug", "cls": "cup",
  "usual_anchor": "near the desk", "last_seen": 1766354400.0,
  "last_where": "near the desk in the bedroom"}]}
```

### `PATCH /v1/memory/objects/{id}`

`{"name": "blue mug"}` names a thing so it can be asked for by name; `""`
clears it. 404 for an unknown id.

### `DELETE /v1/memory/objects/{id}`

Forgets it, with its fingerprints and sightings. 404 for an unknown id.

### `GET /v1/memory/personal` and `DELETE /v1/memory/personal/{name}`

The things the person taught ("remember this as my keys"):
`{"items": [{"name": "keys", "last_seen": 1766354400.0, "last_where": "on your right in the kitchen"}]}`.
`last_seen` is null until one is spotted. Deleting forgets it (404 if unknown).

People are never stored in the memory, so they never appear here.

## Pairing phones

| Endpoint | Who | What |
|---|---|---|
| `POST /v1/pair` `{code, name}` | anyone with a code | `{token}`: the phone's own key. 403 if the code is wrong, used or older than ten minutes; 429 after 10 tries a minute. |
| `POST /v1/devices/code` | the laptop's token | `{code, lasts_s}` |
| `GET /v1/devices` | the laptop's token | `{devices: [{id, name, paired_at, last_seen}]}` |
| `DELETE /v1/devices/{id}` | the laptop's token | Removes the phone and closes its WebSockets (code 4401). 404 if unknown. |

A phone's key gets 403 on the last three.
