"""Central configuration for AeroGraph backend.

Loads environment variables from .env (if present) and exposes typed settings
to the rest of the application.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# Resolve project root: backend/config.py -> backend/ -> project root
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

# Load .env from project root if it exists
_env_file = PROJECT_ROOT / ".env"
if _env_file.exists():
    load_dotenv(_env_file)


# --- NVIDIA NIM (LLM) ---
NVIDIA_API_KEY: str = os.getenv("NVIDIA_API_KEY", "")
NVIDIA_BASE_URL: str = os.getenv(
    "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
)
NVIDIA_MODEL: str = os.getenv("NVIDIA_MODEL", "glm-5.1")
# A voice user waits in silence while the LLM answers, so fail fast and let
# the client say "try again" instead of hanging on the SDK's 10-minute
# default timeout with two silent retries.
LLM_TIMEOUT_S: float = float(os.getenv("AEROGRAPH_LLM_TIMEOUT_S", "10"))
LLM_MAX_RETRIES: int = int(os.getenv("AEROGRAPH_LLM_MAX_RETRIES", "1"))

# --- Groq (speech-to-text, and the language model when NVIDIA is not usable) ---
GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
GROQ_STT_MODEL: str = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")
GROQ_BASE_URL: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_LLM_MODEL: str = os.getenv("GROQ_LLM_MODEL", "openai/gpt-oss-120b")

# Speech-to-text order. "auto": Handy's offline Parakeet V3 model, then Groq,
# then faster-whisper ("Are you okay?" answers, which can be Arabic, try Groq
# first). "groq": Groq first. "local": never send audio to the cloud.
# Keeps recordings of the voice in data/speech/, to find out what went wrong.
LOG_SPEECH: bool = os.getenv("AEROGRAPH_LOG_SPEECH", "0").strip().lower() in ("1", "true", "yes", "on")
STT_ENGINE: str = os.getenv("AEROGRAPH_STT_ENGINE", "auto").strip().lower() or "auto"
PARAKEET_MODEL: str = os.getenv("AEROGRAPH_PARAKEET_MODEL", "nemo-parakeet-tdt-0.6b-v2")

# "auto" asks NVIDIA, then Groq, with whichever keys are set; "nvidia" or
# "groq" uses only that one.
LLM_PROVIDER: str = os.getenv("AEROGRAPH_LLM_PROVIDER", "auto").strip().lower() or "auto"

# --- Camera ---
# "0" for default webcam, or an HTTP URL for an IP-camera app
CAMERA_SOURCE: str = os.getenv("CAMERA_SOURCE", "0")


def _resolve_camera_source(source: str) -> int | str:
    """Return an int for webcam indices or the original string for URLs."""
    if source.isdigit():
        return int(source)
    return source


CAMERA_SOURCE_PARSED: int | str = _resolve_camera_source(CAMERA_SOURCE)

# Consecutive failed reads before the capture is closed and reopened. Phone
# IP-camera apps drop the connection when the screen locks or Wi-Fi blips.
CAMERA_MAX_READ_FAILURES: int = int(os.getenv("AEROGRAPH_CAMERA_MAX_READ_FAILURES", "20"))
# Reopen backoff: starts at the minimum and doubles up to the maximum.
CAMERA_REOPEN_BACKOFF_MIN_S: float = 0.5
CAMERA_REOPEN_BACKOFF_MAX_S: float = 8.0


# --- Paths ---
DATA_DIR: Path = PROJECT_ROOT / os.getenv("DATA_DIR", "data")
MODELS_DIR: Path = PROJECT_ROOT / os.getenv("MODELS_DIR", "backend/models")
# The exported dashboard (frontend/out after `pnpm build:static`), served by
# the backend at "/" so a phone reaches page and API at one HTTPS address.
_dashboard_dir = os.getenv("AEROGRAPH_DASHBOARD_DIR", "").strip()
DASHBOARD_DIR: Path | None = (PROJECT_ROOT / _dashboard_dir) if _dashboard_dir else None
# Follows DATA_DIR unless set explicitly, so one variable moves all data.
CHROMA_PATH: Path = PROJECT_ROOT / os.getenv("CHROMA_PATH", str(DATA_DIR / "chroma"))
MEMORY_DB_PATH: Path = DATA_DIR / "memory.sqlite3"
# Naming the room from earlier visits (CLIP image similarity): the best place
# must reach PLACE_MIN_SIM and beat the second by PLACE_MARGIN, else it asks.
PLACE_MIN_SIM: float = float(os.getenv("AEROGRAPH_PLACE_MIN_SIM", "0.80"))
PLACE_MARGIN: float = float(os.getenv("AEROGRAPH_PLACE_MARGIN", "0.03"))

# With the phone as the camera: how long the same obstacle stays unannounced
# unless it comes closer, and whether pictures alone may report a fall (the
# phone's motion sensor does either way).
PHONE_HAZARD_COOLDOWN_S: float = float(os.getenv("AEROGRAPH_PHONE_HAZARD_COOLDOWN_S", "30"))
PHONE_CAMERA_FALLS: bool = os.getenv("AEROGRAPH_PHONE_CAMERA_FALLS", "0").strip().lower() in ("1", "true", "yes", "on")
# CLIP similarity for spotting a taught object ("my keys") in a tile or box.
PERSONAL_MATCH_SIM: float = float(os.getenv("AEROGRAPH_PERSONAL_MATCH_SIM", "0.80"))
# CLIP text-to-image similarity for "I may have seen something like that";
# text-image scores run far lower than image-image ones.
VISUAL_SEARCH_MIN_SIM: float = float(os.getenv("AEROGRAPH_VISUAL_SEARCH_MIN_SIM", "0.25"))
# Distance from the single camera (pipeline.depth), for "take me to my cup".
DEPTH_ENABLED: bool = os.getenv("AEROGRAPH_DEPTH", "1").strip().lower() not in ("0", "false", "no", "off")
DEPTH_SCALE: float = float(os.getenv("AEROGRAPH_DEPTH_SCALE", "1.0") or 1.0)
# Debug only, privacy-sensitive: save the phone's frames of each walk as a
# video in DATA_DIR/recordings, to tune thresholds on real footage.
RECORD_WALK: bool = os.getenv("AEROGRAPH_RECORD_WALK", "0").strip().lower() in ("1", "true", "yes", "on")
SAFETY_DIR: Path = DATA_DIR / "safety"


# --- Detection pipeline constants ---

# YOLO11n COCO classes relevant for spatial navigation & memory.
# Full COCO list: https://docs.ultralytics.com/datasets/detect/coco/
# We keep a focused subset per the brief ("not everything — just what matters
# for navigation and memory").
DETECTION_CLASSES: list[str] = [
    # People
    "person",
    # Vehicles (outdoor navigation / hazards)
    "bicycle",
    "car",
    "motorcycle",
    "bus",
    "truck",
    # Furniture / structural anchors
    "bench",
    "chair",
    "couch",
    "bed",
    "dining table",
    "toilet",
    "potted plant",
    # Electronics / appliances
    "tv",
    "laptop",
    "mouse",
    "remote",
    "keyboard",
    "cell phone",
    "microwave",
    "oven",
    "sink",
    "refrigerator",
    # Personal items / portable hazards
    "backpack",
    "umbrella",
    "handbag",
    "tie",
    "suitcase",
    # Kitchenware / small objects
    "bottle",
    "cup",
    "fork",
    "knife",
    "spoon",
    "bowl",
    # Food (common on tables)
    "banana",
    "apple",
    "sandwich",
    "orange",
    "broccoli",
    "carrot",
    "hot dog",
    "pizza",
    "donut",
    "cake",
    # Misc decor / small items
    "book",
    "clock",
    "vase",
    "scissors",
    "teddy bear",
]

# Confidence threshold for keeping a detection.
# Raised from 0.35 → 0.55 to suppress single-frame YOLO hallucinations
# (e.g. small metal objects briefly classified as "person" at conf ~0.45).
# YOLO11n is well-calibrated; 0.55 keeps genuine detections with negligible
# recall loss for clearly-visible objects in demo conditions.
DETECTION_CONFIDENCE: float = float(os.getenv("AEROGRAPH_DET_CONF", "0.55"))

# The second detector (scripts/get_wide_detector.py) is used when its file is there.
WIDE_DETECTOR: bool = os.getenv("AEROGRAPH_WIDE_DETECTOR", "1").strip().lower() not in ("0", "false", "no", "off")
WIDE_DETECTOR_PATH: Path = MODELS_DIR / "wide_416.onnx"

# YOLO input image size (square). Smaller = faster inference, slightly worse
# small-object recall. 416 is the sweet spot for CPU-only real-time; override
# to 640 with the env var if you need maximum small-object sensitivity.
YOLO_IMGSZ: int = int(os.getenv("AEROGRAPH_YOLO_IMGSZ", "416"))

# --- Live-stream detection smoother ---
#
# Per-class rolling-window smoothing applied between YOLO and the spatial
# graph / WebSocket broadcast. Eliminates single-frame flicker and
# hallucinations by requiring a class to appear in ≥ MIN_HITS of the last
# WINDOW frames before it is emitted, and holding it for COOLDOWN_S after
# the last genuine sighting so a 1-2 frame occlusion doesn't make it vanish.
DETECTION_SMOOTHER_WINDOW: int = 5        # remember the last 5 frames
DETECTION_SMOOTHER_MIN_HITS: int = 3     # need 3-of-5 to keep a class
DETECTION_SMOOTHER_COOLDOWN_S: float = 1.5  # hold for 1.5s after last sighting

# Seconds between keyframe captures for the CLIP index
KEYFRAME_INTERVAL_S: float = 3.0

# CLIP visual search loads in the background at startup when torch,
# open_clip and chromadb are installed. Set to 0 to skip it and save ~300 MB
# of RAM on small laptops.
VISUAL_SEARCH_ENABLED: bool = os.getenv("AEROGRAPH_VISUAL_SEARCH", "1").strip().lower() not in (
    "0", "false", "no", "off",
)

# Object identities ("chair 1", "chair 2"), after REMIND; uses the CLIP model
# visual search loads, about one frame a second. Set to 0 to save CPU.
REID_ENABLED: bool = os.getenv("AEROGRAPH_REID", "1").strip().lower() not in ("0", "false", "no", "off")
REID_INTERVAL_S: float = float(os.getenv("AEROGRAPH_REID_INTERVAL_S", "1.0"))
# Fingerprint model for telling objects apart: auto (DINOv3, else DINOv2),
# dinov3, dinov2, or clip (the visual search model, weakest at this).
REID_MODEL: str = os.getenv("AEROGRAPH_REID_MODEL", "auto").strip().lower() or "auto"
_REID_NEW_THRESHOLD_ENV = os.getenv("AEROGRAPH_REID_NEW_THRESHOLD", "").strip()
# Provisional DINO value, from published DINOv2/v3 instance-retrieval
# similarities; to be replaced by scripts/calibrate_reid.py on recorded walks.
_REID_DEFAULT_THRESHOLDS = {"clip": 0.80, "dino": 0.65}


def reid_new_threshold(model_name: str) -> float:
    """Similarity under which an object counts as a new one, per fingerprint model."""
    if _REID_NEW_THRESHOLD_ENV:
        return float(_REID_NEW_THRESHOLD_ENV)
    return _REID_DEFAULT_THRESHOLDS["dino" if "dino" in model_name.lower() else "clip"]


REID_NEW_THRESHOLD: float = reid_new_threshold("clip")

# --- Live stream settings ---

# Target frame rate for the detection loop.  On CPU-only with YOLO11n @
# imgsz=416, inference is ~60-90ms, so 8 FPS (125ms interval) leaves
# comfortable headroom for the WebSocket + graph ingestion + smoother work.
# The actual rate adapts: if inference takes longer than the interval, the
# loop simply continues without sleeping.
STREAM_FPS: int = int(os.getenv("AEROGRAPH_STREAM_FPS", "8"))

# JPEG quality (0–100) for the optional frame preview sent over the WebSocket.
# Lower = smaller message, faster transfer. 70 gives a clear-ish image at
# ~30 KB per frame on 640×480.
STREAM_JPEG_QUALITY: int = 70

# Optional SAPI5 voice ID override. Leave empty to auto-detect the first
# English voice on the system (the default). Set to a specific voice ID
# (run `python -c "import pyttsx3; e=pyttsx3.init(); print([v.id for v in e.getProperty('voices')])"`)
# if auto-detection picks the wrong one.
TTS_VOICE_ID: str = os.getenv("AEROGRAPH_TTS_VOICE_ID", "")


# --- Safety monitor (body-cam distress detection) ---
#
# The camera is assumed to be body-worn (chest/head/neck), so the *wearer* is
# never in frame. We detect the camera-side signature of a fall/distress event
# using three orthogonal cheap signals (motion energy, downward tilt from
# optical flow, and brightness drop), fused into a debounced candidate.

SAFETY_MOTION_HISTORY_S: float = 60.0       # rolling window used for "was the wearer moving recently?"
SAFETY_WAS_MOVING_THRESHOLD: float = 5.0    # mean abs frame difference (grey levels) that counts as moving
SAFETY_CONFIRMATION_S: float = 30.0         # time the wearer has to answer "are you okay?" before contacts are alerted
SAFETY_CANDIDATE_WINDOW_S: float = 8.0      # how long the fused signals must hold before asking
SAFETY_BRIGHTNESS_DROP_PCT: float = 0.6     # "dark" = short-term brightness at least 60% below the running baseline
SAFETY_TILT_VERT_FLOW: float = 4.0          # mean downward optical flow (px at 80x80) that counts as a sudden drop
SAFETY_TILT_LATCH_S: float = 15.0           # a sudden drop stays "recent" this long (a fall is a jolt, then stillness)
SAFETY_COOLDOWN_S: float = 60.0             # pause after any alert cycle before re-arming
SAFETY_MIN_SIGNALS: int = 2                 # how many of the three signals must agree

# Name used in alert messages ("Sami may need help"). Empty = a neutral phrase.
SAFETY_USER_NAME: str = os.getenv("AEROGRAPH_USER_NAME", "")

# --- Notifiers (all env-guarded; absent env = disabled / dry-run) ---

TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")  # optional group fallback
# The WhatsApp bridge only ever runs on this machine; the notifier refuses
# any non-loopback URL. Both sides must share WHATSAPP_BRIDGE_SECRET.
WHATSAPP_BRIDGE_URL: str = os.getenv("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:7878")
WHATSAPP_BRIDGE_SECRET: str = os.getenv("WHATSAPP_BRIDGE_SECRET", "")
TWILIO_SID: str = os.getenv("TWILIO_SID", "")
TWILIO_TOKEN: str = os.getenv("TWILIO_TOKEN", "")
TWILIO_FROM: str = os.getenv("TWILIO_FROM", "")

# --- Auth and browser access ---
# If set, every /v1 endpoint requires "Authorization: Bearer <token>" and the
# WebSockets require the "auth.<token>" subprotocol. If empty, auth is
# skipped, which is only safe while the backend is reachable from this
# computer alone.
AEROGRAPH_AUTH_TOKEN: str = os.getenv("AEROGRAPH_AUTH_TOKEN", "")


def _csv_env(name: str, default: str) -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


# Browser origins allowed to call the API (the dashboard). Comma separated.
CORS_ORIGINS: list[str] = _csv_env(
    "AEROGRAPH_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
)

# Speak urgent obstacle alerts on the computer running the backend. Off by
# default: the dashboard on the phone or browser reads alerts aloud, and
# speaking on both would talk over each other.
SERVER_SPEECH: bool = os.getenv("AEROGRAPH_SERVER_SPEECH", "0").strip().lower() in (
    "1", "true", "yes", "on",
)


# --- Spatial graph / session settings ---

# Where per-session manifests are persisted (one JSON file per session).
SESSIONS_DIR: Path = DATA_DIR / "sessions"
# Stopped sessions older than this many days are deleted, with their visual
# search keyframes. 0 keeps everything.
RETENTION_DAYS: float = float(os.getenv("AEROGRAPH_RETENTION_DAYS", "0"))
RETENTION_CHECK_INTERVAL_S: float = 3600.0

# Time window (seconds) used to group detections into "scenes".
# Detections closer together than this in time are assumed to come from
# roughly the same camera viewpoint.
SCENE_WINDOW_S: float = 3.0

# Upper bound on a single scene's length. Without it a scene grows for as
# long as detections keep arriving, so a walk through the whole flat ends up
# as one scene and every object "co-occurs" with every other one.
SCENE_MAX_DURATION_S: float = float(os.getenv("AEROGRAPH_SCENE_MAX_DURATION_S", "5"))

# Minimum number of frames an object must appear in to be considered a
# "stable" entry in the scene (filters out flickering / single-frame noise).
MIN_FRAMES_FOR_STABLE: int = 2

# Pixel distance (in normalised centroid coords, 0-1) that a centroid must
# shift between two sessions for the object to be flagged as "moved".
CENTROID_SHIFT_THRESHOLD: float = 0.12


# --- Object categories for temporal diff ---
# Used by the diff engine to classify the *importance* of a change.
# "hazard" classes are the most important for navigation warnings.

OBJECT_CATEGORIES: dict[str, str] = {
    **{c: "anchor" for c in [
        "bench", "chair", "couch", "bed", "dining table", "toilet",
        "potted plant", "tv", "sink", "refrigerator", "oven", "microwave",
    ]},
    **{c: "hazard" for c in [
        "bottle", "backpack", "handbag", "suitcase", "umbrella", "box",
        "scissors", "knife", "bowl", "vase", "teddy bear",
    ]},
    **{c: "personal" for c in [
        "cell phone", "laptop", "mouse", "remote", "keyboard", "book",
        "cup", "fork", "spoon", "clock", "tie", "person",
    ]},
}


def object_category(class_name: str) -> str:
    """Return the category for a class, defaulting to ``"personal"``."""
    return OBJECT_CATEGORIES.get(class_name, "personal")


def ensure_dirs() -> None:
    """Create the data / models / sessions / safety directories if missing."""
    for p in (DATA_DIR, MODELS_DIR, CHROMA_PATH, SESSIONS_DIR, SAFETY_DIR):
        p.mkdir(parents=True, exist_ok=True)


# --- Runtime status (populated on startup) ---
class RuntimeState:
    """Mutable holder for cross-module runtime info (loaded models, etc.)."""

    yolo_loaded: bool = False
    chroma_ready: bool = False
    clip_loaded: bool = False
    spatial_graph_ready: bool = False
    safety_monitor_ready: bool = False
    notifier_bus_ready: bool = False
    telegram_enabled: bool = False
    whatsapp_enabled: bool = False
    twilio_enabled: bool = False
    auth_enabled: bool = False


runtime = RuntimeState()
