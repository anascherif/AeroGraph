"""Live camera stream + detection loop for AeroGraph.

One :class:`CameraStream` is shared by every WebSocket subscriber (see
``registry.get_camera_stream()``) because there is only one physical camera.

Threads
-------
* **frame reader**: reads from ``cv2.VideoCapture`` as fast as the source
  delivers and keeps only the newest frame, so detection never works on a
  backlog of stale frames. It also reopens the capture with exponential
  backoff when an IP camera drops off the network.
* **detection loop**: takes the newest frame, runs YOLO, smooths the
  detections, feeds the spatial graph, keyframe index, safety monitor and
  frame observers, then broadcasts a :class:`FrameResult` to subscribers.

The loop runs while a session is recording (see :meth:`start_recording`).
Recording does not depend on a dashboard being open: the safety monitor and
the spatial memory keep seeing frames with nobody watching. A dashboard's
stream subscribes to one recording session (:meth:`subscribe_to_session`)
and is ended with a ``session_stopped`` error when that session stops, so
it can never keep the camera on by itself. Starting and stopping never block
the caller: a new loop waits for the previous one to release the camera
before opening it again.

A source that is a path to a video file (a demo or test recording) is played
in a loop at its own frame rate instead of being "reconnected" at its end.
"""

from __future__ import annotations

import base64
import dataclasses
import logging
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

import cv2
import numpy as np

from backend.config import (
    CAMERA_MAX_READ_FAILURES,
    CAMERA_REOPEN_BACKOFF_MAX_S,
    CAMERA_REOPEN_BACKOFF_MIN_S,
    CAMERA_SOURCE_PARSED,
    KEYFRAME_INTERVAL_S,
    STREAM_FPS,
    STREAM_JPEG_QUALITY,
)
from backend.pipeline.detection_smoother import DetectionSmoother

logger = logging.getLogger("aerograph.camera_stream")

# fn(detections, (frame_h, frame_w), timestamp) -> list of event dicts or None
FrameObserver = Callable[[list[dict], tuple[int, int], float], Optional[list[dict]]]

SUBSCRIBER_QUEUE_SIZE = 4

# A live snapshot older than this no longer describes what the camera sees.
LIVE_MAX_AGE_S = 5.0

# Camera states reported to stream clients.
CAMERA_STARTING = "starting"
CAMERA_CONNECTED = "connected"
CAMERA_RECONNECTING = "reconnecting"

# Events carried over from frames a slow client never received, at most.
_MAX_CARRIED_EVENTS = 32

# Seconds between full tracebacks for repeated per-frame errors.
_FRAME_ERROR_LOG_INTERVAL_S = 30.0

# Playback rate for a video file that does not report a usable frame rate.
_FILE_FALLBACK_FPS = 15.0
_FILE_MAX_FPS = 120.0


def is_file_source(source: int | str) -> bool:
    """True if ``source`` is a path to an existing video file (not a URL or index)."""
    return isinstance(source, str) and "://" not in source and os.path.isfile(source)


def file_playback_fps(cap: Any) -> float:
    """Native frame rate of an opened video file, or a sane fallback."""
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS))
    except Exception:
        return _FILE_FALLBACK_FPS
    if not (0.0 < fps <= _FILE_MAX_FPS):  # also rejects NaN
        return _FILE_FALLBACK_FPS
    return fps


@dataclass
class FrameResult:
    """One processed frame, as delivered to subscribers."""

    timestamp: float
    frame_shape: tuple[int, int]
    detections: list[dict]
    roll: int
    frame: np.ndarray = field(repr=False)
    events: list[dict] = field(default_factory=list)
    _jpeg_b64: Optional[str] = field(default=None, repr=False)
    _encode_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def to_message(self) -> dict[str, Any]:
        """JSON message for the stream WebSocket (without the image)."""
        msg: dict[str, Any] = {
            "type": "frame",
            "timestamp": self.timestamp,
            "frame_shape": list(self.frame_shape),
            "detections": self.detections,
            "roll": self.roll,
        }
        if self.events:
            msg["events"] = self.events
        return msg

    def jpeg_b64(self) -> str:
        """Base64 JPEG of *this* frame with its detections drawn on.

        CPU-bound; call it from a worker thread. Encoded once and shared by
        every subscriber that asked for frames.
        """
        with self._encode_lock:
            if self._jpeg_b64 is None:
                jpeg = CameraStream.encode_jpeg(self.frame, self.detections)
                self._jpeg_b64 = base64.b64encode(jpeg).decode("ascii")
            return self._jpeg_b64


# Items on a subscriber queue: processed frames, or control events such as
# {"type": "camera", "state": "reconnecting"} and {"type": "error", ...}.
# An "error" event is always the last item a subscriber receives.
StreamItem = Union[FrameResult, dict]

SESSION_STOPPED_CODE = "session_stopped"


def _session_stopped_event() -> dict[str, str]:
    return {
        "type": "error",
        "code": SESSION_STOPPED_CODE,
        "detail": "This session was stopped.",
    }


class SubscriberQueue(queue.Queue):
    """Bounded queue that always accepts the newest item.

    When full it drops the oldest *frame* rather than refusing the new item,
    so a slow client sees recent frames. Control events are dropped only
    when the queue holds nothing else. Events attached to a dropped frame
    (obstacle announcements) are carried over to the next frame the client
    does receive, so they are never lost.

    An ``error`` event ends the queue: it is never dropped and everything
    offered after it is ignored, so it is always the last item read.
    """

    def __init__(self, maxsize: int = SUBSCRIBER_QUEUE_SIZE) -> None:
        super().__init__(maxsize=maxsize)
        self._carried: list[dict] = []
        self._ended = False

    def offer(self, item: StreamItem) -> None:
        with self.mutex:
            if self._ended:
                return
            if isinstance(item, dict) and item.get("type") == "error":
                self._ended = True
            items = self.queue
            while self.maxsize > 0 and len(items) >= self.maxsize:
                self._drop_oldest_locked()
            if isinstance(item, FrameResult) and self._carried:
                item = _with_events(item, self._carried + item.events)
                self._carried = []
            items.append(item)
            self.unfinished_tasks += 1
            self.not_empty.notify()

    def _drop_oldest_locked(self) -> None:
        items = self.queue
        index = next((i for i, it in enumerate(items) if isinstance(it, FrameResult)), None)
        if index is None:
            items.popleft()  # only control events queued: drop the oldest
            return
        dropped = items[index]
        del items[index]
        if not dropped.events:
            return
        later = next(
            (i for i in range(index, len(items)) if isinstance(items[i], FrameResult)), None
        )
        if later is not None:
            items[later] = _with_events(items[later], dropped.events + items[later].events)
        else:
            self._carried = (self._carried + dropped.events)[-_MAX_CARRIED_EVENTS:]


def _with_events(result: FrameResult, events: list[dict]) -> FrameResult:
    """Copy of ``result`` with other events; the original is shared, so never mutated."""
    return dataclasses.replace(result, events=list(events))


def _reopen_with_backoff(
    reopen: Callable[[], Any],
    stop_event: threading.Event,
    backoff_min_s: float,
    backoff_max_s: float,
) -> Any:
    """Call ``reopen`` with exponential backoff until it returns a capture.

    Returns ``None`` if ``stop_event`` is set first.
    """
    backoff = backoff_min_s
    while not stop_event.wait(backoff):
        cap = reopen()
        if cap is not None:
            return cap
        backoff = min(backoff * 2, backoff_max_s)
    return None


class _LatestFrameReader(threading.Thread):
    """Reads frames continuously and keeps only the newest one.

    With ``loop_fps`` set the capture is a video file: it is read at that
    rate (a file would otherwise decode as fast as the CPU allows) and
    rewound at its end instead of being treated as a dropped camera.
    """

    def __init__(
        self,
        cap: Any,
        reopen: Callable[[], Any],
        stop_event: threading.Event,
        on_state: Callable[[str], None],
        *,
        max_failures: int = CAMERA_MAX_READ_FAILURES,
        backoff_min_s: float = CAMERA_REOPEN_BACKOFF_MIN_S,
        backoff_max_s: float = CAMERA_REOPEN_BACKOFF_MAX_S,
        loop_fps: Optional[float] = None,
    ) -> None:
        super().__init__(name="camera-reader", daemon=True)
        self._cap = cap
        self._reopen = reopen
        self._stop_event = stop_event
        self._on_state = on_state
        self._max_failures = max(1, max_failures)
        self._backoff_min_s = backoff_min_s
        self._backoff_max_s = backoff_max_s
        self._frame_interval = 1.0 / loop_fps if loop_fps else 0.0
        self._loop = loop_fps is not None

        self._cond = threading.Condition()
        self._frame: Optional[np.ndarray] = None
        self._seq = 0
        self.closed = False

    def wait_for_frame(
        self, after_seq: int, timeout: float
    ) -> Optional[tuple[int, np.ndarray]]:
        """Return ``(seq, frame)`` once a frame newer than ``after_seq`` exists."""
        with self._cond:
            self._cond.wait_for(
                lambda: self._seq > after_seq or self.closed, timeout=timeout
            )
            if self._seq > after_seq and self._frame is not None:
                return self._seq, self._frame
            return None

    def run(self) -> None:
        cap = self._cap
        failures = 0
        # "connected" is reported once frames actually flow, not when the
        # capture opens: an IP camera can accept the connection and still
        # send nothing.
        flowing = False
        # Frames read since the file was last rewound: rewinding a file that
        # yields nothing at all would spin forever, so that counts as failing.
        frames_this_pass = 0
        next_due = time.monotonic()
        try:
            while not self._stop_event.is_set():
                ok, frame = cap.read()
                if ok and frame is not None:
                    failures = 0
                    frames_this_pass += 1
                    if not flowing:
                        flowing = True
                        self._on_state(CAMERA_CONNECTED)
                    with self._cond:
                        self._frame = frame
                        self._seq += 1
                        self._cond.notify_all()
                    if self._frame_interval:
                        next_due = self._pace(next_due)
                    continue

                if self._loop and frames_this_pass:
                    frames_this_pass = 0
                    cap = self._rewind(cap)
                    if cap is None:
                        # The file went away: retry like a dropped camera.
                        self._on_state(CAMERA_RECONNECTING)
                        flowing = False
                        cap = self._reconnect()
                        if cap is None:
                            return  # stopped while waiting to reconnect
                    continue

                failures += 1
                if failures < self._max_failures:
                    self._stop_event.wait(0.05)
                    continue

                logger.warning(
                    "Camera returned %d empty frames in a row; reconnecting.", failures
                )
                self._on_state(CAMERA_RECONNECTING)
                flowing = False
                cap.release()
                cap = self._reconnect()
                if cap is None:
                    return  # stopped while waiting to reconnect
                failures = 0
        finally:
            if cap is not None:
                cap.release()
            with self._cond:
                self.closed = True
                self._cond.notify_all()

    def _pace(self, next_due: float) -> float:
        """Wait until the next file frame is due; return when the one after is."""
        next_due += self._frame_interval
        now = time.monotonic()
        if next_due < now - self._frame_interval:
            next_due = now  # fell behind (slow disk, suspend): do not race to catch up
        else:
            self._stop_event.wait(max(0.0, next_due - now))
        return next_due

    def _rewind(self, cap: Any) -> Any:
        """Seek a video file back to its first frame, reopening it if seeking fails."""
        try:
            if cap.set(cv2.CAP_PROP_POS_FRAMES, 0):
                return cap
        except Exception:
            pass
        cap.release()
        return None if self._stop_event.is_set() else self._reopen()

    def _reconnect(self) -> Any:
        cap = _reopen_with_backoff(
            self._reopen, self._stop_event, self._backoff_min_s, self._backoff_max_s
        )
        if cap is not None:
            logger.info("Camera reconnected.")
        return cap


def _default_capture_factory(source: int | str) -> Callable[[int | str], Any]:
    if str(source).strip().lower() == "phone":
        from backend.pipeline import phone_camera

        return lambda _src: phone_camera.phone_frames
    return cv2.VideoCapture


class CameraStream:
    """Shared camera + detection loop with a subscriber fan-out.

    Subscribers call :meth:`subscribe` to get a queue of :data:`StreamItem`
    and :meth:`unsubscribe` when done. The session API calls
    :meth:`start_recording` / :meth:`stop_recording`. None of these block.
    """

    def __init__(
        self,
        source: int | str = CAMERA_SOURCE_PARSED,
        *,
        capture_factory: Callable[[int | str], Any] | None = None,
        fps: int = STREAM_FPS,
        max_read_failures: int = CAMERA_MAX_READ_FAILURES,
        reopen_backoff_s: tuple[float, float] = (
            CAMERA_REOPEN_BACKOFF_MIN_S,
            CAMERA_REOPEN_BACKOFF_MAX_S,
        ),
    ) -> None:
        self._source = source
        self._capture_factory = capture_factory or _default_capture_factory(source)
        self._fps_interval = 1.0 / fps if fps > 0 else 0.0
        self._reader_options = {
            "max_failures": max_read_failures,
            "backoff_min_s": reopen_backoff_s[0],
            "backoff_max_s": reopen_backoff_s[1],
        }

        # Guards subscribers, the loop thread and its stop event.
        self._lock = threading.Lock()
        self._subscribers: dict[int, SubscriberQueue] = {}
        # Session each subscriber watches; "" for a raw tap.
        self._subscriber_sessions: dict[int, str] = {}
        self._sub_counter = 0
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        self._session_id = ""
        # True while a session is recording: keeps the loop alive with no
        # subscribers and makes it retry a camera that is not reachable yet.
        self._recording = False
        self._last_error = ""
        self._camera_state = CAMERA_STARTING
        self._last_frame_error_log = 0.0

        self._frame_lock = threading.Lock()
        self._latest_frame: Optional[np.ndarray] = None
        self._latest_detections: list[dict] = []
        self._latest_ts = 0.0

        self._observers: list[FrameObserver] = []
        self._start_listeners: list[Callable[[], None]] = []
        self._observers_lock = threading.Lock()

        self._roll_counter = 0
        self._last_keyframe_ts = 0.0
        self._smoother = DetectionSmoother()

    # ------------------------------------------------------------------
    # Subscribers
    # ------------------------------------------------------------------
    def subscribe(self) -> tuple[int, SubscriberQueue]:
        """Register a raw tap on the camera and start the loop if needed.

        The camera runs for as long as a raw tap is registered, whether or
        not a session records (tools and tests use this). Dashboards use
        :meth:`subscribe_to_session` instead.

        Read :attr:`camera_state` *after* subscribing: later changes arrive
        on the queue as ``{"type": "camera", "state": ...}`` events.
        """
        with self._lock:
            sub_id, q, n = self._add_subscriber_locked("")
            self._ensure_running_locked()
        logger.info("Subscriber %d added (total: %d)", sub_id, n)
        return sub_id, q

    def subscribe_to_session(
        self, session_id: str
    ) -> Optional[tuple[int, SubscriberQueue]]:
        """Watch the camera on behalf of recording session ``session_id``.

        Returns ``None`` if that session is not recording. Otherwise binds
        the camera to it (detections fold into its memory from now on) and
        returns ``(sub_id, queue)``. When the session stops, the queue gets
        a final ``session_stopped`` error and the subscriber is dropped, so
        it never keeps the camera on after recording ends.

        The check, the binding and the registration happen under the stream
        lock, and the session API stops the graph session before calling
        :meth:`stop_recording`, so a stop racing this call either refuses it
        or ends it; it can never leave a subscriber on a stopped session.
        """
        with self._lock:
            if not self._is_active_session(session_id):
                return None
            self._session_id = session_id
            self._recording = True
            sub_id, q, n = self._add_subscriber_locked(session_id)
            self._ensure_running_locked()
        logger.info(
            "Subscriber %d added for session %s (total: %d)", sub_id, session_id, n
        )
        return sub_id, q

    def _add_subscriber_locked(self, session_id: str) -> tuple[int, SubscriberQueue, int]:
        sub_id = self._sub_counter
        self._sub_counter += 1
        q = SubscriberQueue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        self._subscribers[sub_id] = q
        self._subscriber_sessions[sub_id] = session_id
        return sub_id, q, len(self._subscribers)

    def unsubscribe(self, sub_id: int) -> None:
        """Remove a subscriber; stop the loop if nothing else needs it.

        Does not wait for the camera to be released. Removing a subscriber
        that was already dropped (its session stopped) is harmless.
        """
        with self._lock:
            self._subscribers.pop(sub_id, None)
            self._subscriber_sessions.pop(sub_id, None)
            n = len(self._subscribers)
            self._stop_if_idle_locked()
        logger.info("Subscriber %d removed (remaining: %d)", sub_id, n)

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def start_recording(self, session_id: str) -> bool:
        """Record ``session_id`` and keep the camera running until stopped.

        Returns ``False`` without recording if the session already stopped.
        """
        with self._lock:
            if not self._is_active_session(session_id):
                return False
            self._session_id = session_id
            self._recording = True
            self._ensure_running_locked()
        logger.info("Recording session %s", session_id)
        return True

    def stop_recording(self, session_id: str, *, next_session_id: str = "") -> None:
        """Stop recording ``session_id``.

        ``next_session_id`` is another session that is still recording, or
        ``""`` if none is. With one, the camera switches to it if it was
        bound to ``session_id``. Without one, recording ends and the camera
        stops unless a raw tap (:meth:`subscribe`) still needs it.

        Subscribers watching ``session_id`` (or, when nothing records any
        more, any session) get a final ``session_stopped`` error and are
        dropped at once, so they cannot keep the camera running.
        """
        with self._lock:
            ended = [
                sub_id
                for sub_id, sid in self._subscriber_sessions.items()
                if sid and (sid == session_id or not next_session_id)
            ]
            dropped = [self._subscribers.pop(sub_id) for sub_id in ended]
            for sub_id in ended:
                del self._subscriber_sessions[sub_id]
            if next_session_id:
                if self._session_id == session_id:
                    self._session_id = next_session_id
            else:
                self._session_id = ""
                self._recording = False
                self._stop_if_idle_locked()
        for q in dropped:
            q.offer(_session_stopped_event())
        logger.info(
            "Stopped recording %s%s (%d stream client(s) ended)",
            session_id,
            f"; now recording {next_session_id}" if next_session_id else "",
            len(dropped),
        )

    @property
    def recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    @property
    def last_error(self) -> str:
        """Why the camera could not be opened last time, or ``""``."""
        return self._last_error

    @property
    def camera_state(self) -> str:
        """``"starting"``, ``"connected"`` (frames flowing) or ``"reconnecting"``."""
        with self._lock:
            return self._camera_state

    @property
    def frames_flowing(self) -> bool:
        """True while the loop runs and the camera is delivering frames."""
        with self._lock:
            running = (
                self._thread is not None
                and self._thread.is_alive()
                and not self._stop_event.is_set()
            )
            return running and self._camera_state == CAMERA_CONNECTED

    @staticmethod
    def _is_active_session(session_id: str) -> bool:
        from backend.pipeline import registry

        sg = registry.spatial_graph
        return sg is None or sg.is_active(session_id)

    # ------------------------------------------------------------------
    # Frame observers
    # ------------------------------------------------------------------
    def register_observer(self, fn: FrameObserver) -> Callable[[], None]:
        """Call ``fn(detections, (h, w), ts)`` on every processed frame.

        ``detections`` are the smoothed detections broadcast to clients. If
        ``fn`` returns a list of JSON-serialisable dicts they are sent to
        stream subscribers in that frame's ``events`` field. ``fn`` runs on
        the detection thread, so it must be fast and must not block.
        Exceptions are logged and ignored.

        Returns a function that unregisters the observer.
        """
        with self._observers_lock:
            self._observers.append(fn)

        def unregister() -> None:
            with self._observers_lock:
                if fn in self._observers:
                    self._observers.remove(fn)

        return unregister

    def add_start_listener(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Call ``fn()`` each time a detection loop starts, before its first frame.

        Runs on the detection thread, so per-stream state used by observers
        (for example an announcer's memory of what it already said) can be
        reset without locking. Returns a function that removes the listener.
        """
        with self._observers_lock:
            self._start_listeners.append(fn)

        def remove() -> None:
            with self._observers_lock:
                if fn in self._start_listeners:
                    self._start_listeners.remove(fn)

        return remove

    # ------------------------------------------------------------------
    # Loop control
    # ------------------------------------------------------------------
    def _ensure_running_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive() or self._stop_event.is_set():
            self._start_locked()

    def _stop_if_idle_locked(self) -> None:
        # Session subscribers never count: they only exist while their
        # session records, and must not outlive it.
        raw_taps = any(not sid for sid in self._subscriber_sessions.values())
        if not self._recording and not raw_taps:
            self._stop_event.set()

    def _start_locked(self) -> None:
        """Launch a new detection loop. Caller holds ``self._lock``."""
        previous = self._thread
        self._stop_event.set()  # make sure a lingering loop winds down
        stop_event = threading.Event()
        self._stop_event = stop_event
        self._smoother = DetectionSmoother()
        self._camera_state = CAMERA_STARTING
        self._thread = threading.Thread(
            target=self._run,
            args=(stop_event, previous),
            name="camera-detection",
            daemon=True,
        )
        self._thread.start()

    def shutdown(self, timeout: float = 3.0) -> None:
        """Stop the loop and wait for the camera to be released (app shutdown)."""
        with self._lock:
            self._recording = False
            self._session_id = ""
            self._stop_event.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            if thread.is_alive():
                logger.warning("Camera loop did not stop within %.1fs", timeout)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return (
                self._thread is not None
                and self._thread.is_alive()
                and not self._stop_event.is_set()
            )

    def _open_capture(self) -> Any:
        """Open the configured source, or return ``None`` if it is unavailable."""
        try:
            cap = self._capture_factory(self._source)
        except Exception:
            logger.exception("VideoCapture(%r) raised", self._source)
            return None
        if not cap.isOpened():
            cap.release()
            return None
        try:
            # Keep at most one frame in the driver's buffer so reads are fresh.
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass
        return cap

    def _run(self, stop_event: threading.Event, previous: Optional[threading.Thread]) -> None:
        if previous is not None and previous.is_alive():
            # The previous loop still holds the camera; most webcams can only
            # be opened once.
            previous.join(timeout=5.0)

        if stop_event.is_set():
            return
        self._notify_start_listeners()

        cap = self._open_capture()
        if cap is None:
            self._last_error = (
                f"Could not open camera source {self._source!r}. Check CAMERA_SOURCE "
                "and that the phone camera app is running on the same network."
            )
            logger.error(self._last_error)
            if not self.recording:
                self._set_camera_state(CAMERA_RECONNECTING)
                self._broadcast(
                    {"type": "error", "code": "camera_unavailable", "detail": self._last_error}
                )
                self._finish_loop(stop_event, crashed=False)
                return
            # A session is recording, so the camera is needed even with
            # nobody watching: keep trying until it shows up or recording stops.
            self._on_camera_state(CAMERA_RECONNECTING)
            cap = _reopen_with_backoff(
                self._open_capture,
                stop_event,
                self._reader_options["backoff_min_s"],
                self._reader_options["backoff_max_s"],
            )
            if cap is None:
                self._finish_loop(stop_event, crashed=False)
                return

        self._last_error = ""
        logger.info("Camera opened (%r)", self._source)

        def on_reader_state(state: str) -> None:
            # A reader winding down must not overwrite a newer loop's state.
            if not stop_event.is_set():
                self._on_camera_state(state)

        loop_fps = file_playback_fps(cap) if is_file_source(self._source) else None
        if loop_fps is not None:
            logger.info("Playing video file %r in a loop at %.1f fps", self._source, loop_fps)
        reader = _LatestFrameReader(
            cap, self._open_capture, stop_event, on_reader_state,
            loop_fps=loop_fps, **self._reader_options,
        )
        reader.start()
        seq = 0
        crashed = False
        try:
            while not stop_event.is_set():
                t_start = time.perf_counter()
                got = reader.wait_for_frame(seq, timeout=0.5)
                if got is None:
                    if reader.closed:
                        break
                    continue
                seq, frame = got
                try:
                    self.process_frame(frame)
                except Exception:
                    # One bad frame must not end a recording.
                    self._log_frame_error()

                remaining = self._fps_interval - (time.perf_counter() - t_start)
                if remaining > 0:
                    stop_event.wait(remaining)
        except Exception:
            crashed = True
            logger.exception("Detection loop crashed")
        finally:
            stop_event.set()
            reader.join(timeout=3.0)
            logger.info("Camera released")
            self._finish_loop(stop_event, crashed=crashed)

    def _finish_loop(self, stop_event: threading.Event, *, crashed: bool) -> None:
        """Clean up after a loop ends; restart it if a recording needs it."""
        with self._lock:
            current = self._thread is threading.current_thread()
            restart = crashed and current and self._recording
            if not crashed and current:
                # The newest loop is gone: its last frame no longer shows
                # what the camera sees.
                with self._frame_lock:
                    self._latest_frame = None
                    self._latest_detections = []
                    self._latest_ts = 0.0
            if restart:
                logger.warning("Restarting the detection loop for the recording session.")
                self._start_locked()
        # An error ends every viewer's stream, so not when a newer loop, started
        # by a viewer who joined meanwhile, already serves them.
        if crashed and current and not restart:
            self._broadcast(
                {"type": "error", "code": "pipeline_error", "detail": "Detection loop crashed."}
            )

    def _log_frame_error(self) -> None:
        now = time.monotonic()
        if now - self._last_frame_error_log >= _FRAME_ERROR_LOG_INTERVAL_S:
            self._last_frame_error_log = now
            logger.exception("Frame processing failed; continuing with the next frame")
        else:
            logger.warning("Frame processing failed again; continuing")

    def _set_camera_state(self, state: str) -> None:
        with self._lock:
            self._camera_state = state

    def _on_camera_state(self, state: str) -> None:
        self._set_camera_state(state)
        self._broadcast({"type": "camera", "state": state})

    def _notify_start_listeners(self) -> None:
        with self._observers_lock:
            listeners = list(self._start_listeners)
        for fn in listeners:
            try:
                fn()
            except Exception:
                logger.exception("Stream start listener %r failed", fn)

    # ------------------------------------------------------------------
    # Per-frame pipeline
    # ------------------------------------------------------------------
    def process_frame(self, frame: np.ndarray, ts: float | None = None) -> FrameResult:
        """Run one frame through the pipeline and broadcast the result."""
        from backend.pipeline import registry

        ts = time.time() if ts is None else ts
        frame_h, frame_w = frame.shape[:2]

        raw_detections: list[dict] = []
        detector = registry.detector
        if detector is not None:
            try:
                raw_detections = detector.detect(frame)
            except Exception:
                logger.exception("Detection error on current frame")

        # The graph, keyframes, observers and clients see smoothed detections.
        # The safety monitor gets raw ones: it does its own signal processing
        # and must not lag behind the smoother's hit window.
        try:
            detections = self._smoother.smooth(raw_detections, ts)
        except Exception:
            logger.exception("Detection smoothing failed; using raw detections")
            detections = raw_detections
        if registry.second_look is not None:
            detections = detections + registry.second_look.look(frame, ts, detections)

        sid = self.session_id
        sg = registry.spatial_graph
        if sid and sg is not None:
            try:
                sg.add_detections(sid, detections, (frame_h, frame_w), timestamp=ts)
            except KeyError:
                pass  # session was stopped; keep streaming without recording
            except Exception:
                logger.exception("Spatial graph ingestion error")

        self._maybe_submit_keyframe(frame, sid, detections, ts)

        sm = registry.safety_monitor
        if sm is not None:
            try:
                sm.observe(frame, raw_detections, ts)
            except Exception:
                logger.exception("Safety monitor observe() error")

        with self._frame_lock:
            self._latest_frame = frame
            self._latest_detections = detections
            self._latest_ts = ts
            self._roll_counter += 1
            roll = self._roll_counter

        result = FrameResult(
            timestamp=ts,
            frame_shape=(frame_h, frame_w),
            detections=detections,
            roll=roll,
            frame=frame,
            events=self._run_observers(detections, (frame_h, frame_w), ts),
        )
        self._broadcast(result)
        return result

    def _run_observers(
        self, detections: list[dict], frame_shape: tuple[int, int], ts: float
    ) -> list[dict]:
        with self._observers_lock:
            observers = list(self._observers)
        events: list[dict] = []
        for fn in observers:
            try:
                out = fn(detections, frame_shape, ts)
            except Exception:
                logger.exception("Frame observer %r failed", fn)
                continue
            if out:
                events.extend(e for e in out if isinstance(e, dict))
        return events

    def _maybe_submit_keyframe(
        self, frame: np.ndarray, sid: str, detections: list[dict], ts: float
    ) -> None:
        """Hand a keyframe to the CLIP worker every KEYFRAME_INTERVAL_S."""
        from backend.pipeline import registry

        kfi = registry.keyframe_index
        if kfi is None or not sid:
            return
        if ts - self._last_keyframe_ts < KEYFRAME_INTERVAL_S:
            return
        self._last_keyframe_ts = ts

        try:
            sg = registry.spatial_graph
            location = sg.get_location_name(sid) if sg is not None else ""
            kfi.submit_keyframe(
                cv2.cvtColor(frame, cv2.COLOR_BGR2RGB),
                session_id=sid,
                location_name=location,
                objects=[d["class"] for d in detections],
                timestamp=ts,
            )
        except Exception:
            logger.debug("Keyframe submission failed", exc_info=True)

    def _broadcast(self, item: StreamItem) -> None:
        """Queue ``item`` for every subscriber (see :class:`SubscriberQueue`).

        A slow client always sees the most recent frame, never loses an
        announcement, and a final error event is never lost.
        """
        with self._lock:
            queues = list(self._subscribers.values())
        for q in queues:
            q.offer(item)

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------
    @staticmethod
    def encode_jpeg(
        frame: np.ndarray,
        detections: list[dict] | None = None,
        quality: int = STREAM_JPEG_QUALITY,
    ) -> bytes:
        """JPEG-encode a frame with bounding boxes drawn on a copy."""
        out = frame.copy()
        for d in detections or []:
            x1, y1, x2, y2 = (int(v) for v in d["bbox"])
            text = f"{d['class']} {d['confidence']:.2f}"
            cv2.rectangle(out, (x1, y1), (x2, y2), (0, 255, 0), 2)
            (tw, th), bl = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(out, (x1, y1 - th - bl), (x1 + tw, y1), (0, 255, 0), -1)
            cv2.putText(
                out, text, (x1, y1 - bl),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA,
            )
        ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, quality])
        return buf.tobytes() if ok else b""

    def latest_frame(self) -> Optional[np.ndarray]:
        """Copy of the most recent BGR frame, or ``None`` before the first one."""
        with self._frame_lock:
            return None if self._latest_frame is None else self._latest_frame.copy()

    def get_snapshot(self, include_frame: bool = False) -> dict:
        """Latest frame shape + detections, optionally with a base64 JPEG."""
        with self._frame_lock:
            frame = self._latest_frame
            detections = list(self._latest_detections)
        if frame is None:
            return {"available": False}

        out: dict[str, Any] = {
            "available": True,
            "frame_shape": [frame.shape[0], frame.shape[1]],
            "detections": detections,
        }
        if include_frame:
            jpeg = self.encode_jpeg(frame, detections)
            out["frame_b64"] = base64.b64encode(jpeg).decode("ascii")
        return out

    def get_live_snapshot(self) -> dict | None:
        """Latest detections shaped for the diff engine, or ``None``.

        Shape::

            {
              "frame_shape": [h, w],
              "detections": [{"class", "confidence", "bbox", "centroid",
                              "frame_w", "frame_h"}, ...],
              "timestamp": float,
              "session_id": str,
            }
        """
        with self._frame_lock:
            frame = self._latest_frame
            detections = list(self._latest_detections)
            ts = self._latest_ts
        if frame is None:
            return None
        h, w = frame.shape[:2]
        shaped: list[dict] = []
        for d in detections:
            x1, y1, x2, y2 = d["bbox"]
            shaped.append({
                "class": d["class"],
                "confidence": d.get("confidence", 0.0),
                "bbox": [x1, y1, x2, y2],
                "centroid": [(x1 + x2) / 2.0, (y1 + y2) / 2.0],
                "frame_w": w,
                "frame_h": h,
            })
        return {
            "frame_shape": [h, w],
            "detections": shaped,
            "timestamp": ts,
            "session_id": self.session_id,
        }
