"""Walks that start and stop by themselves (CAMERA_SOURCE=phone).

The first frame from the phone starts a walk; two minutes without frames end
it. A short drop (Wi-Fi, screen briefly off) continues the same walk. The
person never starts or names a "session": the place is recognised or told
("I'm in the kitchen") and the walk is renamed then.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

from backend.pipeline import spatial_phrasing as sp
from backend.pipeline.phone_link import PhoneLink
from backend.pipeline.place_recognition import recognise
from backend.pipeline.room_signs import SIGNS, RoomSigns

logger = logging.getLogger("aerograph.auto_walk")

UNKNOWN_PLACE = "Unknown place"
RECORDING_FPS = 6.0
PLACE_AFTER_S = 3.0
PLACE_MIN_FRAMES = 3
PLACE_FRAMES = 5
PLACE_FRAME_GAP_S = 0.5
PLACE_GIVE_UP_S = 15.0
PLACE_RETRY_S = 20.0
# A room told this soon after a guess corrects the guess; later it is another room.
CORRECTION_S = 30.0
ROOM_ITEMS = 3
ARRIVAL_DELAY_S = 8.0
ARRIVAL_MAX_ITEMS = 3
REQUEST_MAX_ITEMS = 6


def _arrival_text(detections: list[dict[str, Any]], shape: tuple[int, int], room: str) -> str:
    h, w = shape
    signs = SIGNS.get(room, {})
    seen: dict[str, str] = {}
    for d in sorted(detections, key=lambda d: (d["class"] not in signs, -sp.apparent_size(d["bbox"], w, h))):
        if d["class"] != "person" and d["class"] not in seen:
            side = sp.side_phrase((d["bbox"][0] + d["bbox"][2]) / 2 / w)
            seen[d["class"]] = f"{sp.with_article(sp.spoken_name(d['class']))} {side}"
    things = f" I can see {sp.join_and(list(seen.values())[:ROOM_ITEMS])}." if seen else ""
    return f"This looks like the {room}.{things}"


class AutoWalk:
    def __init__(
        self,
        spatial_graph: Any,
        camera: Any,
        object_memory: Callable[[], Any],
        link: PhoneLink,
        *,
        idle_stop_s: float = 120.0,
        clock: Callable[[], float] = time.time,
        record_dir: Optional[Path] = None,
        place_scores: Optional[Callable[[list[np.ndarray]], Optional[dict[str, float]]]] = None,
        relabel: Optional[Callable[[str, str], None]] = None,
        place_min_sim: float = 0.80,
        place_margin: float = 0.03,
        changes_text: Optional[Callable[[str, str, int], Optional[tuple[str, bool]]]] = None,
    ) -> None:
        # place_scores returns None while visual search is still loading.
        self._sg = spatial_graph
        self._camera = camera
        self._memory = object_memory
        self._link = link
        self._idle_stop_s = idle_stop_s
        self._clock = clock
        self._record_dir = record_dir
        self._writer: Any = None
        self._lock = threading.RLock()
        self._session_id = ""
        self._place = ""
        self._place_how = ""
        self._heading = ""
        self._pending_place = ""
        self._last_frame = 0.0
        self._started_at = 0.0
        self._place_scores = place_scores
        self._relabel = relabel
        self._place_min_sim = place_min_sim
        self._place_margin = place_margin
        self._place_frames: list[np.ndarray] = []
        self._last_place_frame = float("-inf")
        self._place_settled = False
        self._retry_at = float("inf")
        self._asked = False
        self._signs = RoomSigns()
        self._changes_text = changes_text
        self._place_known_at: Optional[float] = None
        self._arrival_done = False

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def place(self) -> str:
        with self._lock:
            return self._place

    def on_frame(self, ts: float, frame: Optional[np.ndarray] = None) -> None:
        with self._lock:
            self._last_frame = ts
            if not self._session_id:
                self._start(ts)
            if frame is not None and self._record_dir is not None:
                self._record(frame)
            if (frame is not None and not self._place_settled
                    and len(self._place_frames) < PLACE_FRAMES
                    and ts - self._last_place_frame >= PLACE_FRAME_GAP_S):
                self._place_frames.append(frame.copy())
                self._last_place_frame = ts

    def _start(self, ts: float) -> None:
        place = self._pending_place
        self._pending_place = ""
        manifest = self._sg.start_session(place or UNKNOWN_PLACE)
        self._session_id = manifest["session_id"]
        self._place = place
        self._place_how = "told" if place else ""
        self._started_at = ts
        self._place_frames = []
        self._last_place_frame = float("-inf")
        self._place_settled = bool(place) or self._place_scores is None
        self._retry_at = float("inf")
        self._asked = False
        self._place_known_at = ts if place else None
        self._arrival_done = False
        self._camera.start_recording(self._session_id)
        self._link.publish({"type": "walk", "state": "started", "session_id": self._session_id})
        self._begin_memory()
        logger.info("Walk started: %s", self._session_id)

    def tick(self, now: Optional[float] = None) -> None:
        now = self._clock() if now is None else now
        with self._lock:
            if not self._session_id:
                return
            if now - self._last_frame > self._idle_stop_s:
                self._end()
                return
            self._begin_memory()
            frames = self._place_frames_due(now)
            arrival = self._arrival_due(now)
        if frames is not None:
            self._recognise_place(frames, now)
        if arrival is not None:
            self._say_arrival_changes(*arrival)

    def _arrival_due(self, now: float) -> Optional[tuple[str, str]]:
        if (self._arrival_done or self._changes_text is None or self._place_known_at is None
                or now - self._place_known_at < ARRIVAL_DELAY_S):
            return None
        self._arrival_done = True
        return self._session_id, self._place

    def _say_arrival_changes(self, session_id: str, place: str) -> None:
        try:
            found = self._changes_text(session_id, place, ARRIVAL_MAX_ITEMS)
        except Exception:
            logger.exception("Could not compare with the last visit")
            return
        if found is not None and found[1] and found[0]:
            self._link.publish({"type": "changes", "text": found[0]})

    def what_changed(self) -> str:
        with self._lock:
            sid, place = self._session_id, self._place
        if not sid or not place:
            return "I don't know where you are yet. Say, for example, I'm in the kitchen."
        found = self._changes_text(sid, place, REQUEST_MAX_ITEMS) if self._changes_text else None
        if found is None:
            return "This is my first visit here, so I have nothing to compare with yet."
        return found[0]

    def _place_frames_due(self, now: float) -> Optional[list[np.ndarray]]:
        if self._place_settled and not self._place and now >= self._retry_at:
            self._place_settled = False
            self._retry_at = float("inf")
        if self._place_settled or now - self._started_at < PLACE_AFTER_S:
            return None
        if len(self._place_frames) < PLACE_MIN_FRAMES:
            return None
        return list(self._place_frames)

    def _recognise_place(self, frames: list[np.ndarray], now: float) -> None:
        try:
            scores = self._place_scores(frames)
        except Exception:
            logger.exception("Place recognition failed")
            scores = {}
        name = None
        if scores is not None:
            name = recognise(scores, min_sim=self._place_min_sim, margin=self._place_margin)
        elif now - self._started_at < PLACE_GIVE_UP_S:
            return
        with self._lock:
            if self._place_settled:
                return
            self._place_settled = True
            self._place_frames = []
            self._retry_at = now + PLACE_RETRY_S
            asked, self._asked = self._asked, True
        if name:
            self.set_place(name, how="recognised")
        elif not asked:
            self._link.publish({"type": "place_unknown"})

    def _begin_memory(self) -> None:
        memory = self._memory()
        if memory is not None and not memory.is_walking(self._session_id):
            memory.begin_walk(self._session_id, self._place or UNKNOWN_PLACE)

    def _end(self) -> None:
        sid = self._session_id
        self._sg.stop_session(sid)
        others = [s for s in self._sg.active_session_ids() if s != sid]
        self._camera.stop_recording(sid, next_session_id=others[0] if others else "")
        memory = self._memory()
        if memory is not None:
            memory.end_walk(sid)
        if self._writer is not None:
            self._writer.release()
            self._writer = None
        self._session_id = ""
        self._place = ""
        self._link.publish({"type": "walk", "state": "ended", "session_id": sid})
        logger.info("Walk ended after no frames: %s", sid)

    def on_detections(self, detections: list[dict[str, Any]], shape: tuple[int, int], ts: float) -> None:
        room = self._signs.update(detections, shape, ts)
        if room:
            self.saw(detections, shape, room)

    def saw(self, detections: list[dict[str, Any]], shape: tuple[int, int], room: str) -> None:
        """The things in view belong to ``room``: say so when that is news."""
        with self._lock:
            if not self._session_id or room == self._place.removeprefix("the ").removeprefix("my "):
                return
            self.set_place(room, how="seen", text=_arrival_text(detections, shape, room))

    def set_place(self, name: str, *, how: str = "told", text: str = "") -> None:
        name = name.strip()
        if not name:
            return
        with self._lock:
            if not self._session_id:
                self._pending_place = name
                return
            self._heading = ""
            if name == self._place:
                return
            known_for = self._last_frame - self._place_known_at if self._place_known_at is not None else 0.0
            if self._place and (self._place_how == "told" or how == "seen" or known_for > CORRECTION_S):
                self._next_walk()
            if how == "told":
                self._signs.told(self._last_frame)
            self._place_settled = True
            self._place_frames = []
            self._sg.rename_session(self._session_id, name)
            if self._relabel is not None:
                try:
                    self._relabel(self._session_id, name)
                except Exception:
                    logger.exception("Could not rename the walk's keyframes")
            memory = self._memory()
            if memory is not None and memory.is_walking(self._session_id):
                memory.end_walk(self._session_id)
            self._place = name
            self._place_how = how
            if self._place_known_at is None:
                self._place_known_at = self._last_frame
            self._begin_memory()
        event = {"type": "place", "name": name, "how": how}
        self._link.publish({**event, "text": text} if text else event)

    def _next_walk(self) -> None:
        """Another room: what was seen in the last one stays there."""
        self._end()
        self._start(self._last_frame)

    def leave_for(self, room: str) -> None:
        """On the way to ``room``: nowhere known until arrive() or set_place()."""
        with self._lock:
            if self._session_id and self._place:
                self._next_walk()
            # The pictures now are still of the old room.
            self._place_settled = True
            self._place_frames = []
            self._retry_at = self._last_frame + PLACE_RETRY_S
            self._asked = True
            self._heading = room

    def arrive(self) -> str:
        """The room that was being walked to, now the place; "" when none was."""
        with self._lock:
            room = self._heading
        if room:
            self.set_place(room)
        return room

    def stop(self) -> None:
        with self._lock:
            if self._session_id:
                self._end()

    def _record(self, frame: np.ndarray) -> None:
        import cv2

        if self._writer is None:
            self._record_dir.mkdir(parents=True, exist_ok=True)
            h, w = frame.shape[:2]
            path = self._record_dir / f"{self._session_id}.mp4"
            self._writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), RECORDING_FPS, (w, h))
            logger.warning("Recording this walk's frames to %s (AEROGRAPH_RECORD_WALK=1)", path)
        self._writer.write(frame)
