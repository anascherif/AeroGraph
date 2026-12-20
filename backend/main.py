"""FastAPI application entrypoint for AeroGraph.

Startup wires the pipeline singletons in :mod:`backend.pipeline.registry`:
spatial graph, YOLO detector, CLIP keyframe index (loaded in the background)
and the safety subsystem. Every component is optional: if one fails to load
the API still starts and ``/health`` reports what is missing.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import threading
import time
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from backend.api.diff import router as diff_router
from backend.api.query import router as query_router
from backend.api.safety import router as safety_router
from backend.api.session import router as session_router
from backend.api.stream import router as stream_router
from backend.config import (
    AEROGRAPH_AUTH_TOKEN,
    CHROMA_PATH,
    DETECTION_CLASSES,
    DETECTION_CONFIDENCE,
    MODELS_DIR,
    SESSIONS_DIR,
    VISUAL_SEARCH_ENABLED,
    ensure_dirs,
    runtime,
)
from backend.pipeline import registry

logger = logging.getLogger("aerograph")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(name)s: %(message)s",
)


# ---------------------------------------------------------------------------
# Component initialisation
# ---------------------------------------------------------------------------
def _init_spatial_graph() -> None:
    try:
        from backend.pipeline.spatial_graph import SpatialGraph

        registry.spatial_graph = SpatialGraph(sessions_dir=SESSIONS_DIR)
        runtime.spatial_graph_ready = True
    except Exception:
        logger.exception("Failed to init SpatialGraph; session API will be degraded.")
        runtime.spatial_graph_ready = False


def _init_detector() -> None:
    if importlib.util.find_spec("ultralytics") is None:
        logger.warning("ultralytics is not installed; live detection is disabled.")
        runtime.yolo_loaded = False
        return
    t0 = time.perf_counter()
    try:
        from backend.pipeline.detector import Detector
        from backend.pipeline.export_model import ensure_onnx_model

        onnx_path = ensure_onnx_model("yolo11n.pt")
        registry.detector = Detector(
            model_path=str(onnx_path),
            allowed_classes=DETECTION_CLASSES,
            confidence=DETECTION_CONFIDENCE,
        )
        runtime.yolo_loaded = True
        logger.info(
            "Detector ready in %.2fs (%d allowed classes)",
            time.perf_counter() - t0,
            len(DETECTION_CLASSES),
        )
    except Exception:
        logger.exception("Failed to load YOLO detector; pipeline will be degraded.")
        runtime.yolo_loaded = False


def _start_keyframe_index_loader() -> None:
    """Load CLIP + ChromaDB on a background thread so startup stays fast."""
    from backend.pipeline.keyframe_index import KeyframeIndex, missing_dependencies

    if not VISUAL_SEARCH_ENABLED:
        registry.keyframe_index_status = "disabled by AEROGRAPH_VISUAL_SEARCH=0"
        return
    missing = missing_dependencies()
    if missing:
        registry.keyframe_index_status = f"missing packages: {', '.join(missing)}"
        logger.info("Visual search disabled (%s).", registry.keyframe_index_status)
        return

    registry.keyframe_index_status = "still loading, try again in a minute"

    def load() -> None:
        t0 = time.perf_counter()
        try:
            registry.keyframe_index = KeyframeIndex(chroma_path=CHROMA_PATH)
        except Exception as exc:
            logger.exception("Failed to load CLIP keyframe index.")
            registry.keyframe_index_status = f"failed to load ({exc})"
            return
        registry.keyframe_index_status = ""
        runtime.clip_loaded = True
        logger.info("CLIP + ChromaDB ready in %.2fs", time.perf_counter() - t0)

    threading.Thread(target=load, name="clip-loader", daemon=True).start()


def _active_session_id() -> str:
    cam = registry.camera_stream
    return cam.session_id if cam is not None else ""


def _active_location() -> str:
    sid = _active_session_id()
    sg = registry.spatial_graph
    if not sid or sg is None:
        return ""
    return sg.get_location_name(sid)


def _latest_frames() -> list[np.ndarray]:
    """Frames attached to a safety alert: the most recent camera frame.

    The keyframe index stores embeddings, not images, so the live frame is
    the only picture available.
    """
    cam = registry.camera_stream
    frame = cam.latest_frame() if cam is not None else None
    return [frame] if frame is not None else []


def _stt_transcribe(audio_bytes: bytes, mime_type: str = "audio/webm") -> str:
    from backend.pipeline.stt_engine import transcribe_audio_bytes

    try:
        return transcribe_audio_bytes(audio_bytes, mime_type=mime_type)
    except Exception:
        logger.warning("safety: speech-to-text failed", exc_info=True)
        return ""


def _tts_speak(text: str) -> None:
    from backend.pipeline.tts_engine import speak_async

    try:
        # Safety prompts must be heard now, not after a queued answer.
        speak_async(text, priority=True)
    except Exception:
        logger.exception("safety: TTS failed")


def _init_safety() -> None:
    try:
        from backend.config import (
            SAFETY_DIR,
            TELEGRAM_BOT_TOKEN,
            TWILIO_FROM,
            TWILIO_SID,
            TWILIO_TOKEN,
        )
        from backend.notifiers.notifier_bus import NotifierBus
        from backend.pipeline.safety_monitor import SafetyMonitor
        from backend.pipeline.safety_store import SafetyStore

        store = SafetyStore(safety_dir=SAFETY_DIR)
        registry.safety_store = store

        bus = NotifierBus()
        registry.notifier_bus = bus
        runtime.notifier_bus_ready = True
        runtime.telegram_enabled = bool(TELEGRAM_BOT_TOKEN)
        runtime.twilio_enabled = bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM)
        # The WhatsApp bridge reports per contact at escalation time; pinging
        # it here would slow startup.
        runtime.whatsapp_enabled = True

        registry.safety_monitor = SafetyMonitor(
            store=store,
            notifier_bus=bus,
            tts_speak=_tts_speak,
            stt_transcribe=_stt_transcribe,
            get_keyframes=_latest_frames,
            active_location=_active_location,
            active_session_id=_active_session_id,
            user_name="user",
        )
        runtime.safety_monitor_ready = True
        logger.info("Safety monitor ready (state=monitoring)")
    except Exception:
        logger.exception("Failed to init safety subsystem; safety API will be degraded.")
        runtime.safety_monitor_ready = False


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_dirs()
    logger.info("Data dir: %s | models: %s | sessions: %s", CHROMA_PATH, MODELS_DIR, SESSIONS_DIR)
    runtime.chroma_ready = CHROMA_PATH.exists()
    runtime.auth_enabled = bool(AEROGRAPH_AUTH_TOKEN)

    _init_spatial_graph()
    await run_in_threadpool(_init_detector)
    _start_keyframe_index_loader()
    _init_safety()
    if registry.safety_monitor is not None:
        # The monitor's confirmation worker schedules notifier coroutines here.
        registry.safety_monitor.set_event_loop(asyncio.get_running_loop())

    yield

    cam = registry.camera_stream
    if cam is not None:
        await run_in_threadpool(cam.shutdown)


app = FastAPI(
    title="AeroGraph",
    description="Spatial memory engine for visually impaired users.",
    version="0.2.0",
    lifespan=lifespan,
)

# Explicit local origins only: the dashboard runs on :3000, and a wildcard
# would let any page the user visits drive the API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8765",
        "http://127.0.0.1:8765",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(session_router)
app.include_router(diff_router)
app.include_router(query_router)
app.include_router(stream_router)
app.include_router(safety_router)


@app.get("/health")
def health() -> dict[str, object]:
    """Service health check."""
    return {
        "status": "ok",
        "yolo_loaded": runtime.yolo_loaded,
        "chroma_ready": runtime.chroma_ready,
        "clip_loaded": runtime.clip_loaded,
        "visual_search_status": registry.keyframe_index_status or "ready",
        "spatial_graph_ready": runtime.spatial_graph_ready,
        "camera_streaming": runtime.camera_streaming,
        "safety_monitor_ready": runtime.safety_monitor_ready,
        "notifier_bus_ready": runtime.notifier_bus_ready,
        "telegram_enabled": runtime.telegram_enabled,
        "whatsapp_enabled": runtime.whatsapp_enabled,
        "twilio_enabled": runtime.twilio_enabled,
        "auth_enabled": runtime.auth_enabled,
    }


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "AeroGraph", "docs": "/docs", "health": "/health"}
