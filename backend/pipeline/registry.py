"""Shared runtime singletons for AeroGraph pipeline components.

These are initialised on FastAPI startup (or on first use) and held for the
lifetime of the process so that API routers and pipeline stages can reach
the loaded models without re-initialising them on every request.

Heavy model classes are only imported for type checking so that importing
this module never pulls in ultralytics, torch, open_clip or chromadb.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from backend.pipeline.camera_stream import CameraStream
    from backend.pipeline.detector import Detector
    from backend.pipeline.keyframe_index import KeyframeIndex
    from backend.pipeline.spatial_graph import SpatialGraph


detector: Optional["Detector"] = None
# More kinds of things, more slowly (pipeline.wide_detector.SecondLook).
second_look: Any = None
spatial_graph: Optional["SpatialGraph"] = None
keyframe_index: Optional["KeyframeIndex"] = None
# Why the keyframe index is not available (missing deps, load error, still
# loading). Empty once it has loaded.
keyframe_index_status: str = "not started"
camera_stream: Optional["CameraStream"] = None
safety_store: Any = None
safety_monitor: Any = None
# Object identities (pipeline.identity.IdentityWorker); needs CLIP.
identity_worker: Any = None
memory_store: Any = None
object_memory: Any = None
auto_walk: Any = None
personal_objects: Any = None
depth_estimate: Any = None
reminders: Any = None
guide: Any = None
notifier_bus: Any = None

_camera_lock = threading.Lock()


def get_spatial_graph() -> "SpatialGraph":
    """Return the shared :class:`SpatialGraph`, raising if it is not loaded."""
    if spatial_graph is None:
        raise RuntimeError("SpatialGraph has not been initialised yet.")
    return spatial_graph


def get_camera_stream() -> "CameraStream":
    """Return the shared :class:`CameraStream`, creating it on first call."""
    global camera_stream
    with _camera_lock:
        if camera_stream is None:
            from backend.pipeline.camera_stream import CameraStream

            camera_stream = CameraStream()
        return camera_stream
