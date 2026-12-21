"""Session management endpoints for AeroGraph.

POST /v1/session/start            begin a new capture session (starts the camera)
POST /v1/session/{id}/stop        finish a session (ends its live streams; stops the
                                  camera when no other session records)
GET  /v1/session/{id}/objects     list deduplicated objects seen
GET  /v1/session/{id}/scenes      list raw scenes
GET  /v1/sessions                 list every known session, newest first
DELETE /v1/session/{id}           delete a stopped session and its keyframes
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.pipeline import registry, retention
from backend.pipeline.spatial_graph import SessionIsRecording
from backend.security import validate_safe_id

router = APIRouter(prefix="/v1", tags=["session"])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------
class SessionStartRequest(BaseModel):
    location_name: str = Field(..., min_length=1, max_length=128)


class SessionStartResponse(BaseModel):
    session_id: str
    location_name: str
    started_at: float


class SessionStopResponse(BaseModel):
    session_id: str
    location_name: str
    object_count: int
    scene_count: int
    stopped_at: float


class ObjectListResponse(BaseModel):
    session_id: str
    location_name: str
    objects: list[dict]


class SceneListResponse(BaseModel):
    session_id: str
    scenes: list[dict]


class SessionListResponse(BaseModel):
    sessions: list[dict]


class SessionDeleteResponse(BaseModel):
    session_id: str
    deleted: bool
    keyframes_removed: int


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post("/session/start", response_model=SessionStartResponse)
def session_start(body: SessionStartRequest) -> SessionStartResponse:
    sg = registry.get_spatial_graph()
    manifest = sg.start_session(body.location_name)
    # The camera runs for as long as the session records, whether or not a
    # dashboard is watching: the safety monitor and the memory need frames.
    registry.get_camera_stream().start_recording(manifest["session_id"])
    memory = registry.object_memory
    if memory is not None:
        memory.begin_walk(manifest["session_id"], manifest["location_name"])
    return SessionStartResponse(
        session_id=manifest["session_id"],
        location_name=manifest["location_name"],
        started_at=manifest["started_at"],
    )


@router.post("/session/{session_id}/stop", response_model=SessionStopResponse)
def session_stop(session_id: str) -> SessionStopResponse:
    validate_safe_id(session_id, "session_id")
    sg = registry.get_spatial_graph()
    manifest = sg.stop_session(session_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    memory = registry.object_memory
    if memory is not None:
        memory.end_walk(session_id)
    cam = registry.camera_stream
    if cam is not None:
        # The graph session is stopped first, so a stream joining right now
        # is refused rather than bound to a session that is ending. Streams
        # already watching it (from any client) get "session_stopped".
        still_recording = sg.active_session_ids()
        cam.stop_recording(
            session_id, next_session_id=still_recording[0] if still_recording else ""
        )
    summary = sg.summary(manifest)
    return SessionStopResponse(
        session_id=summary["session_id"],
        location_name=summary["location_name"],
        object_count=summary["object_count"],
        scene_count=summary["scene_count"],
        stopped_at=manifest["stopped_at"],
    )


@router.get("/session/{session_id}/objects", response_model=ObjectListResponse)
def session_objects(session_id: str) -> ObjectListResponse:
    validate_safe_id(session_id, "session_id")
    sg = registry.get_spatial_graph()
    manifest = sg.get_manifest(session_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return ObjectListResponse(
        session_id=session_id,
        location_name=manifest["location_name"],
        objects=sg.get_objects(session_id),
    )


@router.get("/session/{session_id}/scenes", response_model=SceneListResponse)
def session_scenes(session_id: str) -> SceneListResponse:
    validate_safe_id(session_id, "session_id")
    sg = registry.get_spatial_graph()
    manifest = sg.get_manifest(session_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return SceneListResponse(
        session_id=session_id,
        scenes=sg.get_scenes(session_id),
    )


@router.get("/sessions", response_model=SessionListResponse)
def sessions_list() -> SessionListResponse:
    sg = registry.get_spatial_graph()
    return SessionListResponse(sessions=sg.list_sessions())


@router.delete("/session/{session_id}", response_model=SessionDeleteResponse)
def session_delete(session_id: str) -> SessionDeleteResponse:
    validate_safe_id(session_id, "session_id")
    try:
        result = retention.delete_session_data(session_id)
    except SessionIsRecording:
        raise HTTPException(
            status_code=409,
            detail="This session is still recording. Stop it before deleting it.",
        ) from None
    if result is None:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found.")
    return SessionDeleteResponse(
        session_id=session_id, deleted=True, keyframes_removed=result["keyframes_removed"]
    )
