"use client"

import { getApiBase, getAuthToken, ORIGIN_NOT_ALLOWED_MESSAGE } from "./config"
import type {
  DiffResponse,
  Health,
  ObjectsResponse,
  QueryResponse,
  ScenesResponse,
  SessionsResponse,
  SessionStart,
  SessionDelete,
  SessionStop,
  VisualSearchResponse,
  VoiceQueryResponse,
  SafetyContact,
  CommandResult,
  MemoryObject,
  MemoryPlace,
  PersonalItem,
} from "./types"
import type {
  AnswerClassification,
  SafetyIncidentRecord,
  SafetyMonitorState,
  SafetyStatusSnapshot,
} from "./safety-events"

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
    this.name = "ApiError"
  }
}

/** One entry of a FastAPI validation error (`detail` on a 422). */
interface ValidationIssue {
  loc?: (string | number)[]
  msg?: string
}

const FIELD_NAMES: Record<string, string> = {
  question: "Question",
  query_text: "Search text",
  location_name: "Place",
  session_id: "Session",
  name: "Name",
  phone: "Phone number",
  telegram_user_id: "Telegram chat id",
  channels: "Alert channels",
  audio: "Recording",
  text: "Text",
}

function describeIssue(issue: ValidationIssue): string {
  const field = [...(issue.loc ?? [])]
    .reverse()
    .find((part): part is string => typeof part === "string" && part !== "body")
  const msg = (issue.msg ?? "is not valid").replace(/^Value error,\s*/i, "")
  if (!field) return msg
  const label = FIELD_NAMES[field] ?? field.replace(/_/g, " ")
  return `${label}: ${msg.charAt(0).toLowerCase()}${msg.slice(1)}`
}

/** Readable text for an error response's `detail`. */
function describeErrorDetail(status: number, detail: unknown): string {
  // The size limit is the only 413 a client can hit, and its own text
  // ("file is too large") does not say what to do about it.
  if (status === 413) return "Recording too long. Try a shorter one."
  // The server only accepts changes from pages at the addresses it lists.
  if (status === 403 && detail === "Origin not allowed") return ORIGIN_NOT_ALLOWED_MESSAGE
  if (typeof detail === "string" && detail.trim()) return detail
  if (Array.isArray(detail) && detail.length > 0) {
    const text = (detail as ValidationIssue[]).map(describeIssue).join(". ")
    return text.endsWith(".") ? text : `${text}.`
  }
  switch (status) {
    case 401:
    case 403:
      return "Access denied. Check the access token in Connection settings."
    case 404:
      return "Not found on the server."
    case 422:
      return "The server couldn't use that input."
    case 429:
      return "Too many requests. Wait a moment and try again."
    case 503:
      return "That part of AeroGraph isn't available right now. Try again in a moment."
    default:
      return `The server had a problem (error ${status}).`
  }
}

async function errorFromResponse(res: Response): Promise<ApiError> {
  let detail: unknown = null
  try {
    detail = ((await res.json()) as { detail?: unknown })?.detail
  } catch {
    // Not JSON (e.g. a proxy error page); fall back to the status text.
  }
  return new ApiError(res.status, describeErrorDetail(res.status, detail))
}

function unreachableError(base: string = getApiBase()): ApiError {
  return new ApiError(0, `Cannot reach the AeroGraph backend at ${base}. Is it running?`)
}

// Requests that change something send a JSON body (which a page on another
// site can't send without a CORS preflight) or a multipart upload. Either
// way the server refuses changes from origins it doesn't list.
/**
 * Fetch `path` from the backend with the access token, and turn any failure
 * into an ApiError with a readable message.
 */
export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const base = getApiBase()
  let res: Response
  try {
    res = await fetch(`${base}${path}`, {
      ...init,
      headers: {
        ...(init?.body && !(init.body instanceof FormData)
          ? { "Content-Type": "application/json" }
          : {}),
        ...getAuthHeaders(),
        ...init?.headers,
      },
    })
  } catch {
    throw unreachableError(base)
  }
  if (!res.ok) throw await errorFromResponse(res)
  return res.json() as Promise<T>
}

function getAuthHeaders(): Record<string, string> {
  const token = getAuthToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

const AUDIO_EXTENSIONS: Record<string, string> = {
  "audio/webm": "webm",
  "audio/ogg": "ogg",
  "audio/mp4": "m4a",
  "audio/x-m4a": "m4a",
  "audio/aac": "aac",
  "audio/mpeg": "mp3",
  "audio/wav": "wav",
  "audio/x-wav": "wav",
}

/**
 * Speech-to-text services infer the container from the file extension, so
 * a Safari recording (audio/mp4) must not be uploaded as "recording.webm".
 */
export function audioFilename(mimeType: string): string {
  const base = mimeType.split(";")[0].trim().toLowerCase()
  return `recording.${AUDIO_EXTENSIONS[base] ?? "webm"}`
}

// ---- Health ----
export const getHealth = () => request<Health>("/health")

// ---- Sessions ----
export const listSessions = () =>
  request<SessionsResponse>("/v1/sessions")

export const startSession = (location_name: string) =>
  request<SessionStart>("/v1/session/start", {
    method: "POST",
    body: JSON.stringify({ location_name }),
  })

export const stopSession = (sessionId: string) =>
  request<SessionStop>(`/v1/session/${encodeURIComponent(sessionId)}/stop`, {
    method: "POST",
    body: "{}",
  })

export const deleteSession = (sessionId: string) =>
  request<SessionDelete>(`/v1/session/${encodeURIComponent(sessionId)}`, { method: "DELETE" })

export const getSessionObjects = (sessionId: string) =>
  request<ObjectsResponse>(`/v1/session/${encodeURIComponent(sessionId)}/objects`)

export const getSessionScenes = (sessionId: string) =>
  request<ScenesResponse>(`/v1/session/${encodeURIComponent(sessionId)}/scenes`)

// ---- Diff ----
export const diffCompare = (
  reference_session_id: string,
  current_session_id: string,
) =>
  request<DiffResponse>("/v1/diff/compare", {
    method: "POST",
    body: JSON.stringify({ reference_session_id, current_session_id }),
  })

export const diffLocation = (location_name: string, current_session_id: string) =>
  request<DiffResponse>("/v1/diff/location", {
    method: "POST",
    body: JSON.stringify({ location_name, current_session_id }),
  })

export const diffLive = (location_name: string, session_id: string = "") =>
  request<DiffResponse>("/v1/diff/live", {
    method: "POST",
    body: JSON.stringify({ location_name, session_id }),
  })

// ---- Query ----
export const queryText = (
  question: string,
  opts?: { session_id?: string; location_name?: string },
) =>
  request<QueryResponse>("/v1/query", {
    method: "POST",
    body: JSON.stringify({ question, ...opts }),
  })

export const queryVoice = (
  audio: Blob,
  opts?: { session_id?: string; location_name?: string; speak?: boolean },
) => {
  const form = new FormData()
  form.append("audio", audio, audioFilename(audio.type))
  if (opts?.session_id) form.append("session_id", opts.session_id)
  if (opts?.location_name) form.append("location_name", opts.location_name)
  const endpoint = opts?.speak ? "/v1/query/speak" : "/v1/query/voice"
  return request<VoiceQueryResponse>(endpoint, {
    method: "POST",
    body: form,
  })
}

export const visualSearch = (
  query_text: string,
  opts?: { location_name?: string; n_results?: number },
) =>
  request<VisualSearchResponse>("/v1/query/visual_search", {
    method: "POST",
    body: JSON.stringify({ query_text, ...opts }),
  })

// ---- Safety ----
export const getSafetyStatus = () =>
  request<SafetyStatusSnapshot>("/v1/safety/status")

export const getSafetyContacts = () =>
  request<{ contacts: SafetyContact[] }>("/v1/safety/contacts").then(
    (r) => r.contacts,
  )

export const createSafetyContact = (contact: Omit<SafetyContact, "id" | "created_at">) =>
  request<SafetyContact>("/v1/safety/contacts", {
    method: "POST",
    body: JSON.stringify(contact),
  })

export const deleteSafetyContact = (id: string) =>
  request<{ deleted: boolean; contact_id: string }>(
    `/v1/safety/contacts/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  )

export interface VoiceAnswerResult {
  transcription: string
  classification: AnswerClassification
  /** False when the words were about neither the check nor the alert. */
  handled: boolean
  state: SafetyMonitorState
}

/** POST a JSON body to the safety API. */
export const postSafety = <T>(path: string, body: Record<string, unknown>) =>
  request<T>(`/v1/safety/${path}`, { method: "POST", body: JSON.stringify(body) })

/** A fall seen by the phone (e.g. "phone-accelerometer"): the server asks "Are you okay?". */
export const reportFall = (source: string) =>
  postSafety<{ triggered: boolean; state: SafetyMonitorState; incident_id: string | null }>("fall", { source })

/** The wearer asked for help: the server alerts the emergency contacts now. */
export const requestHelp = (source: string) =>
  postSafety<{ requested: boolean; state: SafetyMonitorState; incident_id: string | null }>("help", { source })

/**
 * Send recorded words to the safety monitor: the answer to "Are you okay?",
 * or "tell my contacts I'm okay" after an alert. The server transcribes them.
 */
export const answerSafetyByVoice = (audio: Blob) => {
  const form = new FormData()
  form.append("audio", audio, audioFilename(audio.type))
  return request<VoiceAnswerResult>("/v1/safety/voice_audio", {
    method: "POST",
    body: form,
  })
}

export const getSafetyIncidents = (limit = 50) =>
  request<{ incidents: SafetyIncidentRecord[]; total_returned: number }>(
    `/v1/safety/incidents?limit=${limit}`,
  )

/** Swap a one-time pairing code for this phone's own key. */
export const pairPhone = (code: string, name: string) =>
  request<{ token: string }>("/v1/pair", { method: "POST", body: JSON.stringify({ code, name }) })

/** A spoken command from the phone; the server transcribes it and does it. */
export const phoneCommand = (audio: Blob, brief = false) => {
  const form = new FormData()
  form.append("brief", String(brief))
  form.append("audio", audio, audioFilename(audio.type))
  return request<CommandResult>("/v1/phone/command", { method: "POST", body: form })
}

export const phoneCommandText = (text: string, brief = false) =>
  request<CommandResult>("/v1/phone/command_text", { method: "POST", body: JSON.stringify({ text, brief }) })

/** One sharp photo of something to read; `final` asks for whatever can be read. */
export const readPhoto = (photo: Blob, final: boolean) => {
  const form = new FormData()
  form.append("image", photo, "page.jpg")
  form.append("final", String(final))
  return request<{ done: boolean; speech: string }>("/v1/phone/read", { method: "POST", body: form })
}

export const getMemoryPlaces = () => request<{ places: MemoryPlace[] }>("/v1/memory/places")

export const getMemoryObjects = (place: string) =>
  request<{ objects: MemoryObject[] }>(`/v1/memory/objects?place=${encodeURIComponent(place)}`)

/** Name a remembered thing so it can be asked for by name; "" clears the name. */
export const renameMemoryObject = (id: number, name: string) =>
  request<MemoryObject>(`/v1/memory/objects/${id}`, { method: "PATCH", body: JSON.stringify({ name }) })

export const forgetMemoryObject = (id: number) =>
  request<{ deleted: boolean; label: string }>(`/v1/memory/objects/${id}`, { method: "DELETE" })

export const getPersonalItems = () => request<{ items: PersonalItem[] }>("/v1/memory/personal")

export const forgetPersonalItem = (name: string) =>
  request<{ deleted: boolean; name: string }>(`/v1/memory/personal/${encodeURIComponent(name)}`, {
    method: "DELETE",
  })
