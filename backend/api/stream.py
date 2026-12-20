"""Live stream endpoints for AeroGraph.

WS  /v1/session/{session_id}/stream    live detections for a recording session
GET /v1/session/{session_id}/snapshot  latest frame + detections

Query params (WebSocket):
    include_frame=true   also send a base64 JPEG of each processed frame

The camera itself runs while a session records (see the session API); a
WebSocket only taps into it. Auth for the WebSocket is the router-level
``require_auth`` dependency (``auth.<token>`` subprotocol).
"""

from __future__ import annotations

import asyncio
import logging
import queue

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from backend.pipeline import registry
from backend.pipeline.camera_stream import SESSION_STOPPED_CODE, FrameResult
from backend.security import websocket_subprotocol

logger = logging.getLogger("aerograph.api.stream")

router = APIRouter(prefix="/v1", tags=["stream"])

# Close codes (4000-4999 are application defined).
WS_SESSION_NOT_FOUND = 4004
WS_SESSION_NOT_RECORDING = 4009
WS_SERVER_ERROR = 1011

_POLL_INTERVAL_S = 0.02


@router.websocket("/session/{session_id}/stream")
async def session_stream(
    ws: WebSocket,
    session_id: str,
    include_frame: bool = Query(default=False),
) -> None:
    """Stream detections for a recording session.

    The camera is bound to ``session_id`` only if that session exists and is
    still recording; otherwise the socket is closed with 4004 (unknown) or
    4009 (stopped). The connection is accepted first so the browser receives
    the close code instead of a failed handshake.

    The first message is ``{"type": "status", ..., "camera": state}`` with
    the camera state (``starting``, ``connected`` or ``reconnecting``);
    changes follow as ``{"type": "camera", "state": ...}``. When the session
    is stopped (from any client) the socket gets
    ``{"type": "error", "code": "session_stopped", ...}`` and is closed
    with 4009.
    """
    await ws.accept(subprotocol=websocket_subprotocol(ws))

    sg = registry.spatial_graph
    if sg is None:
        await ws.close(code=WS_SERVER_ERROR, reason="Spatial graph not ready")
        return

    cam = registry.get_camera_stream()
    # Checks that the session still records, binds the camera to it and
    # registers the subscriber in one step: a stop racing this request either
    # refuses it here or ends it with a session_stopped error below.
    subscription = cam.subscribe_to_session(session_id)
    if subscription is None:
        if sg.get_manifest(session_id) is None:
            await ws.close(code=WS_SESSION_NOT_FOUND, reason="Session not found")
            return
        await ws.close(
            code=WS_SESSION_NOT_RECORDING,
            reason="Session is not recording. Start a new session.",
        )
        return

    sub_id, sub_queue = subscription
    logger.info(
        "WS subscriber %d connected for session %s (include_frame=%s)",
        sub_id, session_id, include_frame,
    )

    disconnected = asyncio.Event()
    watcher = asyncio.create_task(_watch_disconnect(ws, disconnected))
    try:
        # Read after subscribing: any later change arrives as a camera event.
        await ws.send_json({
            "type": "status",
            "session_id": session_id,
            "streaming": True,
            "include_frame": include_frame,
            "camera": cam.camera_state,
        })
        while not disconnected.is_set():
            item = await _next_item(sub_queue, disconnected)
            if item is None:
                break
            if isinstance(item, FrameResult):
                msg = item.to_message()
                if include_frame:
                    msg["frame_b64"] = await run_in_threadpool(item.jpeg_b64)
                await ws.send_json(msg)
                continue
            await ws.send_json(item)
            if item.get("type") == "error":
                # The error is the last item on the queue; end the socket.
                code = (
                    WS_SESSION_NOT_RECORDING
                    if item.get("code") == SESSION_STOPPED_CODE
                    else WS_SERVER_ERROR
                )
                await ws.close(code=code, reason=item.get("code", "error"))
                break
    except WebSocketDisconnect:
        logger.info("WS subscriber %d disconnected", sub_id)
    except Exception:
        logger.exception("WS loop error for subscriber %d", sub_id)
    finally:
        watcher.cancel()
        cam.unsubscribe(sub_id)
        logger.info(
            "WS subscriber %d cleaned up (remaining: %d)", sub_id, cam.subscriber_count
        )


async def _watch_disconnect(ws: WebSocket, disconnected: asyncio.Event) -> None:
    """Read (and ignore) client messages until the client goes away.

    Without a reader, a client that closes while no frames are flowing (for
    example during a camera reconnect) would never be noticed.
    """
    try:
        while True:
            message = await ws.receive()
            if message.get("type") == "websocket.disconnect":
                break
    except Exception:
        pass
    finally:
        disconnected.set()


async def _next_item(q: queue.Queue, disconnected: asyncio.Event):
    """Wait for the next stream item without blocking the event loop."""
    while not disconnected.is_set():
        try:
            return q.get_nowait()
        except queue.Empty:
            await asyncio.sleep(_POLL_INTERVAL_S)
    return None


@router.get("/session/{session_id}/snapshot")
def session_snapshot(
    session_id: str,
    include_frame: bool = Query(default=True),
) -> dict:
    """One-shot snapshot of the latest frame + detections.

    Runs in the threadpool because JPEG encoding is CPU-bound.
    """
    cam = registry.camera_stream
    if cam is None:
        return {"available": False, "detail": "Camera stream not active."}
    if not cam.is_running:
        detail = cam.last_error or "Detection loop not running."
        return {"available": False, "detail": detail}
    return cam.get_snapshot(include_frame=include_frame)
