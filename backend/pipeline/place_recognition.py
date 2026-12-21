"""Which known place the camera is in, from CLIP keyframes of earlier visits.

Only a clear winner is named: the best place must be similar enough and
ahead of the second by a margin. Otherwise the phone asks "Where are you?",
because naming the wrong room would make every later answer wrong.
"""

from __future__ import annotations

from typing import Optional

NOT_PLACES = frozenset({"", "unknown place"})


def recognise(scores: dict[str, float], *, min_sim: float, margin: float) -> Optional[str]:
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    if not ranked:
        return None
    best_name, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if best >= min_sim and best - second >= margin:
        return best_name
    return None
