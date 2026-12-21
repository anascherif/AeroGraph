"""The spoken "what changed" for a walk: the object memory when it knows an
earlier walk at this place, else the live comparison with the last visit."""

from __future__ import annotations

import time
from typing import Any, Optional

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.object_memory import spoken_memory_changes
from backend.pipeline.temporal_diff import has_spoken_changes, spoken_summary


def changes_text(
    memory: Any,
    temporal_diff: Any,
    live_snapshot: Optional[dict[str, Any]],
    session_id: str,
    place: str,
    max_items: int,
    *,
    now: Optional[float] = None,
) -> Optional[tuple[str, bool]]:
    """(text, anything changed), or None when there is no earlier visit to compare with."""
    now = time.time() if now is None else now
    previous = memory.previous_walk_ts(session_id) if memory is not None else None
    if previous is not None:
        when = sp.since_phrase(previous, now)
        changes = memory.changes(session_id)
        if changes:
            return spoken_memory_changes(changes, max_items=max_items, when=when), True
        return f"Nothing has changed {when} in what I can see.", False
    if temporal_diff is None or live_snapshot is None or not place:
        return None
    result = temporal_diff.compare_live_to_location(place, live_snapshot, session_id)
    if result is None:
        return None
    return spoken_summary(result, max_items=max_items, now=now), has_spoken_changes(result)
