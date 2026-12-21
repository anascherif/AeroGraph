"""Temporal diff endpoints for AeroGraph.

POST /v1/diff/compare    — diff two explicit sessions
POST /v1/diff/location   — diff by location (auto-finds the previous session)
POST /v1/diff/live       — diff the live camera snapshot vs the last visit
                            at the same location (or an explicit location)

Every response carries ``spoken``: a short, hazards-first summary ready to
be read aloud.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.pipeline import registry
from backend.pipeline.camera_stream import LIVE_MAX_AGE_S
from backend.pipeline.temporal_diff import TemporalDiff
from backend.security import validate_safe_id

router = APIRouter(prefix="/v1", tags=["diff"])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------
# Session ids become file names in the spatial graph, so each endpoint
# rejects anything other than a generated id with a 400.
class DiffCompareRequest(BaseModel):
    reference_session_id: str = Field(..., min_length=1)
    current_session_id: str = Field(..., min_length=1)


class DiffLocationRequest(BaseModel):
    location_name: str = Field(..., min_length=1, max_length=128)
    current_session_id: str = Field(..., min_length=1)


class DiffLiveRequest(BaseModel):
    location_name: str = Field(..., min_length=1, max_length=128)
    # Empty means the session the camera is recording.
    session_id: str = Field(default="")


class DiffResponse(BaseModel):
    reference_session: dict
    current_session: dict
    location_name: str | None
    changes: list[dict]
    summary: dict
    live: bool | None = None
    # Remembered objects outside the current camera view (live diff only).
    # They are neither missing nor spoken.
    not_in_view: list[str] = Field(default_factory=list)
    # Short summary for text-to-speech, hazards first.
    spoken: str = ""


def _get_diff() -> TemporalDiff:
    return TemporalDiff(registry.get_spatial_graph())


@router.post("/diff/compare", response_model=DiffResponse)
def diff_compare(body: DiffCompareRequest) -> DiffResponse:
    validate_safe_id(body.reference_session_id, "reference_session_id")
    validate_safe_id(body.current_session_id, "current_session_id")
    diff = _get_diff()
    result = diff.compare(body.reference_session_id, body.current_session_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"Could not find one or both sessions: "
                   f"{body.reference_session_id}, {body.current_session_id}",
        )
    return DiffResponse(**result)


@router.post("/diff/location", response_model=DiffResponse)
def diff_location(body: DiffLocationRequest) -> DiffResponse:
    validate_safe_id(body.current_session_id, "current_session_id")
    diff = _get_diff()
    result = diff.compare_by_location(body.location_name, body.current_session_id)
    if result is None:
        # The dashboard shows this text, and screen readers read it out:
        # plain words, no session ids.
        if diff.sg.get_manifest(body.current_session_id) is None:
            detail = "That session no longer exists. Choose another one."
        else:
            detail = (
                f"This is the only visit to {body.location_name} so far, so there is "
                "nothing earlier to compare it with. Record another visit, or compare "
                "with the live camera."
            )
        raise HTTPException(status_code=404, detail=detail)
    return DiffResponse(**result)


@router.post("/diff/live", response_model=DiffResponse)
def diff_live(body: DiffLiveRequest) -> DiffResponse:
    """Compare the live camera snapshot against the last visit at
    ``location_name``.

    Requires:
      * the camera is running and produced a frame in the last few seconds
        (503 otherwise)
      * at least one previous *stopped* session exists at ``location_name``
    """
    if body.session_id:
        validate_safe_id(body.session_id, "session_id")
    cam = registry.camera_stream
    snap = cam.get_live_snapshot() if cam is not None and cam.is_running else None
    if snap is None or time.time() - float(snap.get("timestamp") or 0.0) > LIVE_MAX_AGE_S:
        # An old frame would describe the room as it was, not as it is.
        raise HTTPException(
            status_code=503,
            detail="The camera is not sending frames right now. "
                   "Start a session and let the camera run for a moment.",
        )

    # If no explicit session_id provided, use the one the camera is bound to.
    live_sid = body.session_id or snap.get("session_id", "")

    diff = _get_diff()
    result = diff.compare_live_to_location(body.location_name, snap, live_sid)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"No previous session at '{body.location_name}' found. "
                   f"Start a session at this location, stop it, then come back "
                   f"and try again.",
        )
    return DiffResponse(**result)
