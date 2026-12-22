// Types for the AeroGraph backend API (see backend/API_REFERENCE.md).

export type Bbox = [number, number, number, number] // [x1, y1, x2, y2]
export type Centroid = [number, number] // [cx, cy]

export interface Health {
  status: string
  yolo_loaded: boolean
  chroma_ready: boolean
  clip_loaded: boolean
  /** "ready", or why visual search is unavailable ("still loading", ...). */
  visual_search_status: string
  spatial_graph_ready: boolean
  camera_streaming: boolean
  safety_monitor_ready: boolean
  notifier_bus_ready: boolean
  telegram_enabled: boolean
  whatsapp_enabled: boolean
  twilio_enabled: boolean
  /** The server requires an access token. */
  auth_enabled?: boolean
  safety_server_speech?: boolean
}

export interface SessionStart {
  session_id: string
  location_name: string
  started_at: number
}

export interface SessionStop {
  session_id: string
  location_name: string
  object_count: number
  scene_count: number
  stopped_at: number
}

export interface SessionDelete {
  session_id: string
  deleted: boolean
  keyframes_removed: number
}

export interface SessionSummary {
  session_id: string
  location_name: string
  started_at: number
  stopped_at: number | null
  object_count: number
  scene_count: number
}

export interface SessionsResponse {
  sessions: SessionSummary[]
}

export interface TrackedObject {
  class: string
  total_frames: number
  first_seen: number
  last_seen: number
  last_bbox: Bbox
  last_centroid: Centroid
  /** Null when the frame size was not recorded (older sessions). */
  frame_w: number | null
  frame_h: number | null
  avg_confidence: number
  co_occurred_with: string[]
}

export interface ObjectsResponse {
  session_id: string
  location_name: string
  objects: TrackedObject[]
}

export interface Sighting {
  class?: string
  first_seen: number
  last_seen: number
  frame_count: number
  first_bbox?: Bbox
  last_bbox: Bbox
  first_centroid?: Centroid
  last_centroid: Centroid
  avg_confidence: number
  frame_w: number
  frame_h: number
}

export interface Scene {
  index: number
  start: number
  end: number
  sightings: Record<string, Sighting>
  persist_counter?: number
}

export interface ScenesResponse {
  session_id: string
  scenes: Scene[]
}

export type DiffStatus =
  | "new"
  | "missing"
  | "moved"
  | "context_changed"
  | "unchanged"

export type DiffCategory = "anchor" | "hazard" | "personal"

export type DiffDirection =
  | "left"
  | "right"
  | "closer"
  | "further"
  | "in_place"

/** Where an object is now, relative to the camera (live diff only). */
export interface DiffWhere {
  /** Clock hour, 12 = straight ahead. */
  clock: number
  side: string
  distance: string
  /** e.g. "ahead of you, a few steps away". */
  phrase: string
}

export interface DiffChange {
  object: string
  status: DiffStatus
  category: DiffCategory
  /** Always null: a single moving camera cannot measure metres. */
  displacement_m?: number | null
  direction?: DiffDirection
  /** Moved objects: e.g. "a little to your left". */
  movement?: string
  /** Live diff, every status except missing. */
  where?: DiffWhere
  gained_neighbors?: string[]
  lost_neighbors?: string[]
  co_occurrence_before: string[]
  co_occurrence_after: string[]
  note: string
}

export interface DiffSummary {
  new: number
  missing: number
  moved: number
  context_changed: number
  unchanged: number
  not_in_view?: number
}

export interface DiffResponse {
  reference_session: Record<string, unknown>
  current_session: Record<string, unknown>
  location_name: string | null
  changes: DiffChange[]
  summary: DiffSummary
  live?: boolean | null
  /** Remembered objects outside the live camera view. Never spoken. */
  not_in_view?: string[]
  /** Hazards-first summary written for text-to-speech. */
  spoken?: string
}

/** "memory": answered from what the camera saw; "llm": by the language model. */
export type AnswerSource = "memory" | "llm"

export interface QueryResponse {
  answer: string
  session_id: string
  location_name: string
  source?: AnswerSource
  intent?: string | null
}

export interface VoiceQueryResponse {
  answer: string
  transcription: string
  session_id: string
  /** Only from /v1/query/speak. */
  spoken?: boolean
  source?: AnswerSource
  intent?: string | null
}

export interface VisualSearchResult {
  id: string
  metadata: {
    session_id: string
    timestamp: number
    location_name: string
    objects: string // comma-joined, NOT an array
  }
  distance: number | null
}

export interface VisualSearchResponse {
  query: string
  results: VisualSearchResult[]
  total: number
  error?: string
}

// WebSocket stream messages
export interface Detection {
  class: string
  bbox: Bbox
  centroid?: Centroid
  confidence: number
  /** "chair 2": which one of its kind (backend/pipeline/identity.py). */
  identity?: string
  identity_status?: "confirmed" | "provisional" | "ambiguous" | "excluded"
}

/** A spoken obstacle alert from the backend"s hazard announcer. */
export interface AnnounceEvent {
  type: "announce"
  priority: "high" | "normal"
  text: string
  class: string
  distance?: string
  side?: string
  clock?: number
  timestamp?: number
}

/** One of the closest objects, as the server sends it to the phone for the sonar. */
export interface NearbyItem {
  class: string
  side: string
  distance: string
}

/** One step of "take me to my cup"; `text` is empty when there is nothing new to say. */
export interface GuideEvent {
  type: "guide"
  state: "guiding" | "searching" | "arrived" | "stopped"
  text: string
  priority: "high" | "answer"
  /** Where the target is: -1 far left .. 1 far right. */
  pan: number
  band: string
}

/** Events the server pushes to the phone on its camera socket. */
export type PhoneEvent =
  | { type: "walk"; state: "started" | "ended"; session_id?: string }
  | { type: "place"; name: string; how: "told" | "recognised" | "seen"; text?: string }
  | { type: "place_unknown" }
  | { type: "changes"; text: string }
  | { type: "reminder"; text: string }
  | { type: "nearby"; items: NearbyItem[]; ts?: number }
  | GuideEvent
  | AnnounceEvent

/** POST /v1/phone/command(_text): what to say and what the phone should do. */
export interface CommandResult {
  transcription: string
  intent: string
  arg: string
  speech: string
  client_action: "sonar_on" | "sonar_off" | "quieter" | "louder" | "help_countdown" | "ask_place" | "teach" | "read" | "repeat" | "slower" | "faster" | "tutorial" | "shorter" | "longer" | "practice_help" | null
}

/** Events attached to a frame by server-side frame observers. */
export type StreamEvent = AnnounceEvent | { type: string; [key: string]: unknown }

/** The server's camera: opening, delivering frames, or re-opening after a drop. */
export type StreamCameraState = "starting" | "connected" | "reconnecting"

export interface StreamStatusMessage {
  type: "status"
  session_id: string
  streaming: boolean
  include_frame: boolean
  /** Missing from older backends. */
  camera?: StreamCameraState
}

export interface StreamFrameMessage {
  type: "frame"
  timestamp: number
  frame_shape: [number, number] // [height, width]
  detections: Detection[]
  roll: number
  events?: StreamEvent[]
  frame_b64?: string
}

/** Sent when an IP camera drops and comes back. */
export interface StreamCameraMessage {
  type: "camera"
  state: StreamCameraState
}

/** Last message before the server closes the stream with 1011. */
export interface StreamErrorMessage {
  type: "error"
  code: "camera_unavailable" | "pipeline_error" | "session_stopped" | string
  detail: string
}

export type StreamMessage =
  | StreamStatusMessage
  | StreamFrameMessage
  | StreamCameraMessage
  | StreamErrorMessage

// ---------------------------------------------------------------------------
// Safety contacts (status, events and incidents are typed in safety-events.ts)
// ---------------------------------------------------------------------------
export type SafetyChannel = "telegram" | "whatsapp" | "call"

export interface SafetyContact {
  id: string
  name: string
  phone: string
  telegram_user_id: string
  telegram_username: string
  channels: SafetyChannel[]
  notes: string
  created_at: number
}

/** GET /v1/memory/places */
export interface MemoryPlace {
  name: string
  objects: number
}

/** GET /v1/memory/objects?place= */
export interface MemoryObject {
  id: number
  label: string
  name: string | null
  cls: string
  usual_anchor: string | null
  last_seen: number
  last_where: string
}

/** GET /v1/memory/personal */
export interface PersonalItem {
  name: string
  last_seen: number | null
  last_where: string
}
