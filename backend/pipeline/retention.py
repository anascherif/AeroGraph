"""Deleting sessions on request and expiring old ones.

A session leaves data in three places: its JSON manifest (what was seen,
where and when), CLIP embeddings of its keyframes in ChromaDB when visual
search is on, and its sightings in the object memory. All go together.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from backend.pipeline import registry

logger = logging.getLogger(__name__)

_DAY_S = 86_400.0


def delete_session_data(session_id: str) -> Optional[dict]:
    """Delete a stopped session and its keyframes.

    Returns ``None`` if the session does not exist. Raises
    :class:`~backend.pipeline.spatial_graph.SessionIsRecording` while it records.
    """
    if not registry.get_spatial_graph().delete_session(session_id):
        return None
    removed = 0
    index = registry.keyframe_index
    if index is not None:
        try:
            removed = index.delete_session(session_id)
        except Exception:
            logger.exception("Could not remove keyframes of deleted session %s", session_id)
    store = registry.memory_store
    if store is not None:
        try:
            store.delete_session(session_id)
        except Exception:
            logger.exception("Could not remove the object memory of deleted session %s", session_id)
    return {"session_id": session_id, "keyframes_removed": removed}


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
