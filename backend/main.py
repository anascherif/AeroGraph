"""FastAPI application entrypoint for AeroGraph.

Startup wires the pipeline singletons in :mod:`backend.pipeline.registry`:
spatial graph, YOLO detector, CLIP keyframe index (loaded in the background),
the safety subsystem and the live obstacle announcer. Every component is
optional: if one fails to load the API still starts and ``/health`` reports
what is missing.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

import numpy as np
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from backend.api.diff import router as diff_router
from backend.api.memory import router as memory_router
from backend.api.pairing import router as pairing_router
from backend.api.phone import router as phone_router
from backend.api.query import router as query_router
from backend.api.safety import router as safety_router
from backend.api.session import router as session_router
from backend.api.stream import router as stream_router
from backend.config import (
    AEROGRAPH_AUTH_TOKEN,
    CHROMA_PATH,
    CORS_ORIGINS,
    DASHBOARD_DIR,
    DATA_DIR,
    DEPTH_ENABLED,
    DEPTH_SCALE,
    DETECTION_CLASSES,
    DETECTION_CONFIDENCE,
    MEMORY_DB_PATH,
    MODELS_DIR,
    PERSONAL_MATCH_SIM,
    PHONE_CAMERA_FALLS,
    PHONE_HAZARD_COOLDOWN_S,
    PLACE_MARGIN,
    PLACE_MIN_SIM,
    RECORD_WALK,
    REID_ENABLED,
    REID_INTERVAL_S,
    RETENTION_CHECK_INTERVAL_S,
    RETENTION_DAYS,
    SERVER_SPEECH,
    SESSIONS_DIR,
    VISUAL_SEARCH_ENABLED,
    WIDE_DETECTOR,
    WIDE_DETECTOR_PATH,
    ensure_dirs,
    reid_new_threshold,
    runtime,
)
from backend.pipeline import phone_camera, phone_link, registry, retention
from backend.pipeline.personal_objects import PersonalObjects
from backend.security import (
    ServerErrorMiddleware,
    install_request_guards,
    redact_secrets,
    require_auth,
)

NEARBY_INTERVAL_S = 0.5
REMINDER_FRESH_S = 3.0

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

        sg = SpatialGraph(sessions_dir=SESSIONS_DIR)
        # A previous run that was killed left its sessions "recording".
        sg.close_abandoned_sessions()
        registry.spatial_graph = sg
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
        if phone_camera.phone_source_configured():
            _add_tall_detector()
        runtime.yolo_loaded = True
        logger.info(
            "Detector ready in %.2fs (%d allowed classes)",
            time.perf_counter() - t0,
            len(DETECTION_CLASSES),
        )
    except Exception:
        logger.exception("Failed to load YOLO detector; pipeline will be degraded.")
        runtime.yolo_loaded = False


def _add_tall_detector() -> None:
    try:
        from backend.pipeline import tall_detector as tall

        registry.detector = tall.ByShape(tall.TallDetector(tall.ensure_model(), DETECTION_CLASSES), registry.detector)
        logger.info("Tall pictures get their own detector")
    except Exception:
        logger.warning("No detector for tall pictures; the usual one sees less in them.", exc_info=True)


def _init_second_look() -> None:
    if not WIDE_DETECTOR or not WIDE_DETECTOR_PATH.exists():
        logger.info("Second detector off; scripts/get_wide_detector.py adds about 60 more kinds of things.")
        return
    from backend.pipeline import vocabulary
    from backend.pipeline.wide_detector import SecondLook, WideDetector

    def leading_to() -> tuple[str, ...]:
        return registry.guide.classes if registry.guide is not None else ()

    def guiding_elsewhere() -> bool:
        guide = registry.guide
        return guide is not None and guide.active and not vocabulary.active().intersection(leading_to())

    try:
        detector = WideDetector(WIDE_DETECTOR_PATH, vocabulary.WIDE)
    except Exception:
        logger.exception("The second detector did not load; going on without it.")
        return
    vocabulary.enable(detector.names)
    registry.second_look = SecondLook(
        detector.detect, paused=guiding_elsewhere,
        hurry=lambda: bool(vocabulary.active().intersection(leading_to())))
    logger.info("Second detector ready (%d kinds of things)", len(detector.names))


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
        except Exception:
            logger.exception("Failed to load CLIP keyframe index.")
            # /health is public, so the details stay in the server log.
            registry.keyframe_index_status = "failed to load, see the server log"
            return
        registry.keyframe_index_status = ""
        runtime.clip_loaded = True
        runtime.chroma_ready = True
        logger.info("CLIP + ChromaDB ready in %.2fs", time.perf_counter() - t0)

    threading.Thread(target=load, name="clip-loader", daemon=True).start()


def _start_speech_model_loader() -> None:
    """Load the offline speech model in the background: the first load takes
    seconds, and the first download minutes."""
    from backend.pipeline.stt_engine import preload

    def load() -> None:
        preload()
        if phone_camera.phone_source_configured():
            from backend.pipeline import reader

            reader.preload()

    threading.Thread(target=load, name="speech-model-loader", daemon=True).start()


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


def _stt_transcribe(
    audio_bytes: bytes, mime_type: str = "audio/webm", language: str | None = None,
) -> str:
    """Speech-to-text for safety answers. ``language=None`` auto-detects, so
    "ça va" or "labas" are heard as well as "I'm okay". Raises when no
    speech-to-text backend is available, which the API reports as 503."""
    from backend.pipeline.stt_engine import transcribe_audio_bytes

    try:
        return transcribe_audio_bytes(audio_bytes, mime_type=mime_type, language=language)
    except Exception as exc:
        logger.warning("safety: speech-to-text failed: %s", redact_secrets(str(exc)))
        raise


def _tts_speak(text: str) -> None:
    from backend.pipeline.tts_engine import speak_async

    try:
        # The "safety" level is never cut off by obstacle alerts or answers.
        speak_async(text, priority="safety")
    except Exception:
        logger.exception("safety: TTS failed")


def _safety_server_speech() -> bool:
    """AEROGRAPH_SAFETY_SERVER_SPEECH (default on): whether the backend's own
    speaker says the safety prompts. Turn it off when the backend runs on a
    machine the wearer cannot hear; the dashboard then says them."""
    raw = os.getenv("AEROGRAPH_SAFETY_SERVER_SPEECH", "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _init_safety() -> None:
    try:
        from backend.config import SAFETY_DIR
        from backend.notifiers import channel_config
        from backend.notifiers.notifier_bus import NotifierBus
        from backend.pipeline.safety_monitor import SafetyMonitor
        from backend.pipeline.safety_store import SafetyStore

        store = SafetyStore(safety_dir=SAFETY_DIR)
        registry.safety_store = store

        bus = NotifierBus()
        registry.notifier_bus = bus
        runtime.notifier_bus_ready = True
        # Configuration only: whether the WhatsApp bridge is actually running
        # and linked is reported per contact when an alert is sent.
        channels = channel_config()
        runtime.telegram_enabled = channels["telegram"]
        runtime.whatsapp_enabled = channels["whatsapp"]
        runtime.twilio_enabled = channels["twilio"]

        registry.safety_monitor = SafetyMonitor(
            store=store,
            notifier_bus=bus,
            tts_speak=_tts_speak,
            stt_transcribe=_stt_transcribe,
            get_keyframes=_latest_frames,
            active_location=_active_location,
            active_session_id=_active_session_id,
            server_speech=_safety_server_speech(),
            # A phone held still looks like a fall to a camera; it reports
            # falls from its own motion sensor.
            camera_falls=not phone_camera.phone_source_configured() or PHONE_CAMERA_FALLS,
        )
        runtime.safety_monitor_ready = True
        logger.info("Safety monitor ready (state=monitoring)")
    except Exception:
        logger.exception("Failed to init safety subsystem; safety API will be degraded.")
        runtime.safety_monitor_ready = False


def _attach_hazard_announcer(cam) -> Callable[[], None]:
    """Announce obstacles in the user's way on every frame of ``cam``.

    Alerts go to stream clients in each frame's ``events`` field; the
    dashboard reads them aloud. With AEROGRAPH_SERVER_SPEECH=1 urgent ones
    are also spoken on this computer. The announcer forgets what it said
    whenever the camera loop restarts. Returns a function that detaches it.
    """
    from backend.pipeline.hazard_announcer import WALK_INTO_CLASSES, HazardAnnouncer
    from backend.pipeline.hazard_check import HazardCheck

    on_phone = phone_camera.phone_source_configured()
    announcer = (HazardAnnouncer(classes=WALK_INTO_CLASSES, cooldown_s=PHONE_HAZARD_COOLDOWN_S, worn=True) if on_phone
                 else HazardAnnouncer())
    check = HazardCheck(lambda: registry.depth_estimate, cam.latest_frame,
                        lambda event: phone_link.phone_link.publish(event), announcer.withdraw)

    def observe(
        detections: list[dict], frame_shape: tuple[int, int], ts: float
    ) -> list[dict]:
        frame_h, frame_w = frame_shape
        events = announcer.update(detections, frame_w, frame_h, ts)
        if events and phone_camera.phone_source_configured():
            for event in events:
                check.submit(event, frame_shape)
        if SERVER_SPEECH:
            for event in events:
                if event.get("priority") == "high":
                    _speak_now(event["text"])
        return events

    unregister = cam.register_observer(observe)
    # On the phone a new recording is only another room; what was said still counts.
    remove_listener = (lambda: None) if on_phone else cam.add_start_listener(announcer.reset)

    def detach() -> None:
        unregister()
        remove_listener()

    return detach


def _attach_phone_link(cam) -> Callable[[], None]:
    """Send the phone what is nearby, twice a second, for its sonar."""
    last = {"ts": float("-inf")}

    def observe(detections: list[dict], frame_shape: tuple[int, int], ts: float) -> list[dict]:
        if ts - last["ts"] < NEARBY_INTERVAL_S or not phone_camera.phone_source_configured():
            return []
        last["ts"] = ts
        frame_h, frame_w = frame_shape
        phone_link.phone_link.publish(
            {"type": "nearby", "items": phone_link.nearby_items(detections, frame_w, frame_h), "ts": ts}
        )
        return []

    return cam.register_observer(observe)


def _start_auto_walks(cam) -> Callable[[], None]:
    """With the phone as the camera, walks start and stop by themselves."""
    from backend.pipeline.auto_walk import AutoWalk

    if not phone_camera.phone_source_configured() or registry.spatial_graph is None:
        return lambda: None
    def place_scores(frames_bgr):
        index = registry.keyframe_index
        if index is None:
            return None
        import cv2

        embeddings = [index.encode_image(cv2.cvtColor(f, cv2.COLOR_BGR2RGB)) for f in frames_bgr]
        return index.place_scores(embeddings)

    def relabel(session_id: str, place: str) -> None:
        index = registry.keyframe_index
        if index is not None:
            index.relabel_session(session_id, place)

    def changes_for(session_id: str, place: str, max_items: int):
        from backend.pipeline.camera_stream import LIVE_MAX_AGE_S
        from backend.pipeline.temporal_diff import TemporalDiff
        from backend.pipeline.what_changed import changes_text

        snapshot = cam.get_live_snapshot()
        if snapshot is not None and time.time() - float(snapshot.get("timestamp") or 0.0) > LIVE_MAX_AGE_S:
            snapshot = None
        return changes_text(registry.object_memory, TemporalDiff(registry.spatial_graph),
                            snapshot, session_id, place, max_items)

    walk = AutoWalk(
        registry.spatial_graph, cam, lambda: registry.object_memory, phone_link.phone_link,
        changes_text=changes_for,
        record_dir=DATA_DIR / "recordings" if RECORD_WALK else None,
        place_scores=place_scores, relabel=relabel,
        place_min_sim=PLACE_MIN_SIM, place_margin=PLACE_MARGIN,
    )
    registry.auto_walk = walk

    def look(detections: list[dict], frame_shape: tuple[int, int], ts: float) -> list[dict]:
        walk.on_detections(detections, frame_shape, ts)
        return []

    unregister = cam.register_observer(look)
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(1.0):
            try:
                walk.tick()
            except Exception:
                logger.exception("Automatic walk check failed")

    threading.Thread(target=run, name="auto-walk", daemon=True).start()

    def detach() -> None:
        stop.set()
        unregister()
        walk.stop()
        registry.auto_walk = None

    return detach


def _start_reminders(cam) -> Callable[[], None]:
    from backend.pipeline.reminders import Reminders
    from backend.pipeline.safety_monitor import SafetyState

    store = registry.memory_store
    if store is None or not phone_camera.phone_source_configured():
        return lambda: None
    items = registry.reminders = Reminders(store)
    stop = threading.Event()

    def step() -> None:
        monitor = registry.safety_monitor
        if monitor is not None and monitor.state in (SafetyState.CONFIRMING, SafetyState.ESCALATING):
            return
        now = time.time()
        seen: set[str] = set()
        snapshot = cam.get_live_snapshot()
        if snapshot is not None and now - float(snapshot.get("timestamp") or 0.0) < REMINDER_FRESH_S:
            seen.update(d["class"] for d in snapshot["detections"])
        personal = registry.personal_objects
        for name in personal.names() if personal is not None else ():
            box = personal.last_box(name)
            if box is not None and now - box[1] < REMINDER_FRESH_S:
                seen.add(name)
        walk = registry.auto_walk
        link = phone_link.phone_link
        for text in items.check(now, place=walk.place if walk is not None else "", seen=frozenset(seen),
                                connected=link.connected):
            link.publish({"type": "reminder", "text": text})

    def run() -> None:
        while not stop.wait(1.0):
            try:
                step()
            except Exception:
                logger.exception("Checking the reminders failed")

    threading.Thread(target=run, name="reminders", daemon=True).start()

    def detach() -> None:
        stop.set()
        registry.reminders = None

    return detach


def _guide_first(*, personal: bool) -> bool:
    guide = registry.guide
    return guide is not None and guide.wants_quiet(personal=personal)


def _start_personal_scanner(cam, interval_s: float = 1.0) -> Callable[[], None]:
    """Look for the person's taught things ("my keys") once a second while a
    walk records; CLIP comes from visual search."""
    from backend.pipeline.auto_walk import UNKNOWN_PLACE

    stop = threading.Event()

    def step() -> None:
        index, store, sg = registry.keyframe_index, registry.memory_store, registry.spatial_graph
        if index is None or store is None or sg is None:
            return
        if _guide_first(personal=True):
            return
        if registry.personal_objects is None:
            registry.personal_objects = PersonalObjects(store, index.encode_crops, PERSONAL_MATCH_SIM)
        sid = cam.session_id
        place = sg.get_location_name(sid) if sid else ""
        if not sid:
            return
        if place == UNKNOWN_PLACE:
            place = ""
        frame = cam.latest_frame()
        if frame is None:
            return
        snapshot = cam.get_live_snapshot() or {}
        registry.personal_objects.scan(
            frame[:, :, ::-1].copy(), snapshot.get("detections", []), sid, place, time.time()
        )

    def run() -> None:
        while not stop.wait(interval_s):
            try:
                step()
            except Exception:
                logger.exception("Looking for taught things failed")

    threading.Thread(target=run, name="personal-objects", daemon=True).start()

    def detach() -> None:
        stop.set()
        registry.personal_objects = None

    return detach


def _start_guide(cam) -> Callable[[], None]:
    """"Take me to my cup" on the phone. The depth model loads in the
    background; until then, and without it, distance comes from size."""
    from backend.pipeline.guide import GuideWorker
    from backend.pipeline.safety_monitor import SafetyState

    if not phone_camera.phone_source_configured():
        return lambda: None
    loaded: dict[str, Callable] = {}

    def load() -> None:
        from backend.pipeline.depth import load_estimator

        t0 = time.perf_counter()
        try:
            loaded["estimate"] = registry.depth_estimate = load_estimator(DEPTH_SCALE)
            logger.info("Depth model ready in %.2fs", time.perf_counter() - t0)
        except Exception:
            logger.warning("No depth model: guiding by apparent size only.", exc_info=True)

    def load_hands() -> None:
        from backend.pipeline.hands import load_hand_finder

        try:
            loaded["hand"] = load_hand_finder()
        except Exception:
            logger.warning("No hand model: guiding ends within reach.", exc_info=True)

    def personal_box(name: str):
        personal = registry.personal_objects
        return personal.last_box(name) if personal is not None else None

    def busy() -> bool:
        monitor = registry.safety_monitor
        return monitor is not None and monitor.state in (SafetyState.CONFIRMING, SafetyState.ESCALATING)

    if DEPTH_ENABLED:
        threading.Thread(target=load, name="depth-loader", daemon=True).start()
    guide = GuideWorker(cam, phone_link.phone_link, depth=lambda: loaded.get("estimate"),
                        personal_box=personal_box, busy=busy, find_hand=lambda: loaded.get("hand"))
    threading.Thread(target=load_hands, name="hand-loader", daemon=True).start()
    registry.guide = guide

    def detach() -> None:
        guide.stop()
        registry.guide = None
        registry.depth_estimate = None

    return detach


def _load_identity_model():
    from backend.pipeline.fingerprints import load_fingerprinter

    return load_fingerprinter()


def _identity_embedder(stop: threading.Event, wait_s: float = 600.0):
    """(model name, embed) from DINOv3/DINOv2, else CLIP once visual search loads."""
    try:
        fingerprints = _load_identity_model()
    except Exception:
        logger.exception("Could not load a fingerprint model for object identities")
        fingerprints = None
    if fingerprints is not None:
        return fingerprints.model_name, fingerprints.embed
    deadline = time.monotonic() + wait_s
    while not stop.is_set() and time.monotonic() < deadline:
        index = registry.keyframe_index
        if index is not None:
            return "clip-rn50", index.encode_crops
        stop.wait(2.0)
    return None


def _attach_identity_worker(cam) -> Callable[[], None]:
    """Object identities and the lasting memory (pipeline.identity and
    pipeline.object_memory), started in the background once a fingerprint
    model is ready. Until then walks are recorded without identities."""
    from backend.pipeline.identity import IdentityTracker, IdentityWorker
    from backend.pipeline.memory_store import MemoryStore
    from backend.pipeline.object_memory import ObjectMemory

    if not REID_ENABLED:
        return lambda: None

    store = MemoryStore(MEMORY_DB_PATH)
    registry.memory_store = store
    stop = threading.Event()
    undo: list[Callable[[], None]] = []
    lock = threading.Lock()

    def install() -> None:
        found = _identity_embedder(stop)
        if found is None:
            logger.warning("No fingerprint model: objects will not be told apart or remembered.")
            return
        model, embed = found
        threshold = reid_new_threshold(model)

        def tracker_factory() -> IdentityTracker:
            return IdentityTracker(new_threshold=threshold)

        memory = ObjectMemory(store, model, tracker_factory=tracker_factory)
        worker = IdentityWorker(
            embed=embed,
            latest_frame=cam.latest_frame,
            session_id=lambda: cam.session_id,
            interval_s=REID_INTERVAL_S,
            tracker_factory=tracker_factory,
            memory=memory,
            paused=lambda: _guide_first(personal=False),
        )
        with lock:
            if stop.is_set():
                return
            registry.object_memory = memory
            registry.identity_worker = worker
            sg = registry.spatial_graph
            for sid in sg.active_session_ids() if sg is not None else []:
                memory.begin_walk(sid, sg.get_location_name(sid))
            undo.append(cam.register_observer(worker.observe))
        logger.info("Object memory ready (%s, new-object threshold %.2f)", model, threshold)

    threading.Thread(target=install, name="identity-loader", daemon=True).start()

    def detach() -> None:
        with lock:
            stop.set()
            for fn in undo:
                fn()
            registry.identity_worker = None
            registry.object_memory = None
            registry.memory_store = None

    return detach


def _speak_now(text: str) -> None:
    from backend.pipeline.tts_engine import speak_async

    try:
        speak_async(text, priority="hazard")
    except Exception:
        logger.exception("TTS failed for an obstacle alert")


async def _retention_loop() -> None:
    while True:
        try:
            await run_in_threadpool(retention.purge_expired, RETENTION_DAYS)
        except Exception:
            logger.exception("Retention check failed")
        await asyncio.sleep(RETENTION_CHECK_INTERVAL_S)


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_dirs()
    logger.info(
        "Data dir: %s | sessions: %s | models: %s | chroma: %s",
        DATA_DIR, SESSIONS_DIR, MODELS_DIR, CHROMA_PATH,
    )
    # True once the keyframe index has actually opened ChromaDB.
    runtime.chroma_ready = False
    runtime.auth_enabled = bool(AEROGRAPH_AUTH_TOKEN)

    _init_spatial_graph()
    await run_in_threadpool(_init_detector)
    await run_in_threadpool(_init_second_look)
    _start_keyframe_index_loader()
    _start_speech_model_loader()
    _init_safety()
    if registry.safety_monitor is not None:
        # The monitor's confirmation worker schedules notifier coroutines here.
        registry.safety_monitor.set_event_loop(asyncio.get_running_loop())
    # Creating the stream does not open the camera; that happens when a
    # session starts recording or a client subscribes.
    cam = registry.get_camera_stream()
    detach_announcer = _attach_hazard_announcer(cam)
    detach_identities = _attach_identity_worker(cam)
    detach_phone_link = _attach_phone_link(cam)
    stop_auto_walks = _start_auto_walks(cam)
    stop_personal = _start_personal_scanner(cam)
    stop_guide = _start_guide(cam)
    stop_reminders = _start_reminders(cam)
    retention_task = (
        asyncio.create_task(_retention_loop())
        if RETENTION_DAYS > 0 and registry.spatial_graph is not None
        else None
    )

    yield

    if retention_task is not None:
        retention_task.cancel()
    stop_reminders()
    stop_guide()
    stop_personal()
    stop_auto_walks()
    detach_phone_link()
    detach_announcer()
    detach_identities()
    await run_in_threadpool(cam.shutdown)
    if registry.spatial_graph is not None:
        # Save what the camera saw since the last write, and do not leave
        # sessions "recording" for the next run.
        await run_in_threadpool(registry.spatial_graph.stop_all)


app = FastAPI(
    title="AeroGraph",
    description="Spatial memory engine for visually impaired users.",
    version="0.3.0",
    lifespan=lifespan,
)

# Inside CORS, so a 500 still carries the CORS headers.
app.add_middleware(ServerErrorMiddleware)
# Explicit origins only (AEROGRAPH_CORS_ORIGINS): a wildcard would let any
# page the user visits drive the API. Auth is a bearer token, not a cookie,
# so credentialed CORS is not needed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Outermost: refuse cross-origin writes and WebSockets, oversized bodies
# before they are read, and the API docs when a token is set.
install_request_guards(app)

# Every /v1 route requires the shared token when AEROGRAPH_AUTH_TOKEN is set;
# WebSockets present it as an "auth.<token>" subprotocol.
_protected = [Depends(require_auth)]
app.include_router(pairing_router)  # open for one-time codes, else the laptop only
app.include_router(session_router, dependencies=_protected)
app.include_router(diff_router, dependencies=_protected)
app.include_router(query_router, dependencies=_protected)
app.include_router(stream_router, dependencies=_protected)
app.include_router(phone_router, dependencies=_protected)
app.include_router(memory_router, dependencies=_protected)
app.include_router(safety_router)  # protects itself, including its WebSocket


@app.get("/health")
def health() -> dict[str, object]:
    """Service health check. Open without a token, so it reports only
    readiness flags: no paths, ids, names or secrets."""
    cam = registry.camera_stream
    return {
        "status": "ok",
        "yolo_loaded": runtime.yolo_loaded,
        "chroma_ready": runtime.chroma_ready,
        "clip_loaded": runtime.clip_loaded,
        "visual_search_status": registry.keyframe_index_status or "ready",
        "spatial_graph_ready": runtime.spatial_graph_ready,
        # True only while frames actually arrive, not merely while the
        # loop waits for a camera that is not there.
        "camera_streaming": cam is not None and cam.frames_flowing,
        "safety_monitor_ready": runtime.safety_monitor_ready,
        # Whether the backend's speaker says the safety prompts; when it
        # does not, or the dashboard is on another machine, the dashboard
        # says them itself.
        "safety_server_speech": (
            sm.server_speech if (sm := registry.safety_monitor) is not None
            else _safety_server_speech()
        ),
        "notifier_bus_ready": runtime.notifier_bus_ready,
        "telegram_enabled": runtime.telegram_enabled,
        "whatsapp_enabled": runtime.whatsapp_enabled,
        "twilio_enabled": runtime.twilio_enabled,
        "auth_enabled": runtime.auth_enabled,
    }


def mount_dashboard(target: FastAPI, directory: Path | None) -> bool:
    """Serve the exported dashboard (``pnpm build:static``) at ``/``.

    Mounted after every route, so ``/v1``, ``/health`` and ``/docs`` still
    reach the API. On one HTTPS address the phone's browser allows the
    camera and microphone, and needs no cross-origin requests.
    """
    if directory is None or not (Path(directory) / "index.html").is_file():
        return False
    from fastapi.staticfiles import StaticFiles

    target.mount("/", StaticFiles(directory=str(directory), html=True), name="dashboard")
    return True


if not mount_dashboard(app, DASHBOARD_DIR):
    @app.get("/")
    def root() -> dict[str, str]:
        return {"service": "AeroGraph", "docs": "/docs", "health": "/health"}
    if DASHBOARD_DIR is not None:
        logger.warning("AEROGRAPH_DASHBOARD_DIR has no index.html: %s (run pnpm build:static)", DASHBOARD_DIR)
