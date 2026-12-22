"""Deleting sessions on request and expiring old ones.

A session leaves data in three places: its JSON manifest (what was seen,
where and when), CLIP embeddings of its keyframes in ChromaDB when visual
search is on, and its sightings in the object memory; a fourth when walks
are filmed for tuning. All go together.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from backend import config
from backend.pipeline import registry, speech_log
from backend.pipeline.diary import day_start

logger = logging.getLogger(__name__)

_DAY_S = 86_400.0

__all__ = ["NotAllForgotten", "day_start", "delete_session_data", "forget_since", "purge_expired"]


class NotAllForgotten(Exception):
    """Something could not be deleted; the walks it belongs to are kept in the
    list, so asking again tries again."""


def _delete_traces(session_id: str) -> tuple[int, bool]:
    """Everything but the manifest: (keyframes removed, whether all of it went)."""
    removed, complete = 0, True
    index, store = registry.keyframe_index, registry.memory_store
    if index is not None:
        try:
            removed = index.delete_session(session_id)
        except Exception:
            complete = False
            logger.exception("Could not remove keyframes of deleted session %s", session_id)
    if store is not None:
        try:
            store.delete_session(session_id)
        except Exception:
            complete = False
            logger.exception("Could not remove the object memory of deleted session %s", session_id)
    try:
        (config.DATA_DIR / "recordings" / f"{session_id}.mp4").unlink(missing_ok=True)
    except OSError:
        complete = False
        logger.exception("Could not remove the video of deleted session %s", session_id)
    return removed, complete


def delete_session_data(session_id: str) -> Optional[dict]:
    """Delete a stopped session and its keyframes.

    Returns ``None`` if the session does not exist. Raises
    :class:`~backend.pipeline.spatial_graph.SessionIsRecording` while it records.
    """
    if not registry.get_spatial_graph().delete_session(session_id):
        return None
    removed, _ = _delete_traces(session_id)
    return {"session_id": session_id, "keyframes_removed": removed}


def forget_since(since: Optional[float]) -> int:
    """Delete every walk that lasted past ``since``, the one going on included;
    ``None`` deletes them all, and every remembered and taught thing.

    Returns how many walks were deleted. Raises :class:`NotAllForgotten` when
    anything is left.
    """
    graph, asked_at = registry.get_spatial_graph(), time.time()
    if registry.auto_walk is not None:
        registry.auto_walk.stop()
    deleted, failed = 0, []
    for walk in graph.list_sessions():
        sid = walk["session_id"]
        if walk["stopped_at"] is None:
            # The phone keeps sending pictures: a new walk may already be on.
            if (walk["started_at"] or 0) >= asked_at:
                continue
            graph.stop_session(sid)
            if registry.camera_stream is not None:
                registry.camera_stream.stop_recording(sid)
        elif since is not None and walk["stopped_at"] < since:
            continue
        try:
            complete = _delete_traces(sid)[1]
            if complete and graph.delete_session(sid):
                deleted += 1
            elif not complete:
                failed.append(sid)
        except Exception:
            logger.exception("Could not delete session %s", sid)
            failed.append(sid)
    if since is None:
        for what, wipe in ((registry.memory_store, "wipe"), (registry.keyframe_index, "clear")):
            try:
                if what is not None:
                    getattr(what, wipe)()
            except Exception:
                logger.exception("Could not clear %s", type(what).__name__)
                failed.append(type(what).__name__)
        try:
            speech_log.wipe()
        except OSError:
            logger.exception("Could not delete the kept recordings")
            failed.append("speech")
        # The scanner makes a new one; this one still remembers names.
        registry.personal_objects = None
    if failed:
        raise NotAllForgotten(failed)
    logger.info("Forgot %d walk(s) on request", deleted)
    return deleted


def purge_expired(max_age_days: float, now: Optional[float] = None) -> list[str]:
    """Delete stopped sessions that ended more than ``max_age_days`` ago.

    ``max_age_days <= 0`` keeps everything. Returns the deleted ids.
    """
    if max_age_days <= 0:
        return []
    cutoff = (now if now is not None else time.time()) - max_age_days * _DAY_S
    deleted = []
    for sid in registry.get_spatial_graph().expired_session_ids(older_than=cutoff):
        try:
            if delete_session_data(sid) is not None:
                deleted.append(sid)
        except Exception:
            logger.exception("Could not expire session %s", sid)
    if deleted:
        logger.info("Retention: deleted %d session(s) older than %g days", len(deleted), max_age_days)
    return deleted
