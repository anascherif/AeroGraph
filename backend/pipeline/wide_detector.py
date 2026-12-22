"""A second pair of eyes: about a hundred more kinds of things, more slowly.

YOLO11n looks at every frame, because obstacles can't wait. This one (YOLOE,
with the names in pipeline.vocabulary fixed when it is exported) takes three
to four times as long, so it looks once a second on its own thread and the
frame loop only picks up its last answer. A thing counts once it was seen in
two of the last three looks.

The model is optional: scripts/get_wide_detector.py makes it.
"""

from __future__ import annotations

import ast
import collections
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

logger = logging.getLogger("aerograph.wide_detector")

HISTORY = 3
NEEDED = 2
MAX_AGE_S = 2.5
HURRY_S = 0.3
SAME_THING_IOU = 0.6
NMS_IOU = 0.45
THREADS = 2


def boxes_from(boxes: np.ndarray, scores: np.ndarray, names: Sequence[str], least: Mapping[str, float],
               shape: tuple[int, int], size: int) -> list[dict[str, Any]]:
    """The model's (1, 4, N) centre boxes and (1, C, N) scores as detections."""
    h, w = shape
    scale = size / max(h, w)
    pad_x, pad_y = (size - round(w * scale)) // 2, (size - round(h * scale)) // 2
    best = scores[0].argmax(axis=0)
    score = scores[0].max(axis=0)
    limit = np.array([least.get(n, np.inf) for n in names])
    keep = np.flatnonzero(score >= limit[best])
    if keep.size == 0:
        return []
    cx, cy, bw, bh = boxes[0][:, keep]
    xywh = np.stack([(cx - bw / 2 - pad_x) / scale, (cy - bh / 2 - pad_y) / scale, bw / scale, bh / scale], axis=1)
    chosen = cv2.dnn.NMSBoxesBatched(xywh.tolist(), score[keep].tolist(), best[keep].tolist(), 0.0, NMS_IOU)
    out = []
    for i in chosen:
        x, y, bw_, bh_ = xywh[i]
        x1, y1, x2, y2 = max(0, round(x)), max(0, round(y)), min(w, round(x + bw_)), min(h, round(y + bh_))
        out.append({"class": names[best[keep[i]]], "bbox": [int(x1), int(y1), int(x2), int(y2)],
                    "centroid": [int((x1 + x2) / 2), int((y1 + y2) / 2)],
                    "confidence": round(float(score[keep[i]]), 3)})
    return out


class WideDetector:
    def __init__(self, path: Path, least: Mapping[str, float]) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        self._session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        known = ast.literal_eval(self._session.get_modelmeta().custom_metadata_map["names"])
        self._names = [known[i] for i in range(len(known))]
        self._least = least
        self._input = self._session.get_inputs()[0].name
        self._size = int(self._session.get_inputs()[0].shape[-1])

    @property
    def names(self) -> list[str]:
        return [n for n in self._names if n in self._least]

    def detect(self, frame: np.ndarray) -> list[dict[str, Any]]:
        h, w = frame.shape[:2]
        size = self._size
        scale = size / max(h, w)
        nw, nh = round(w * scale), round(h * scale)
        square = np.full((size, size, 3), 114, np.uint8)
        left, top = (size - nw) // 2, (size - nh) // 2
        square[top:top + nh, left:left + nw] = cv2.resize(frame, (nw, nh))
        blob = square[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        boxes, scores = self._session.run(None, {self._input: blob})
        return boxes_from(boxes, scores, self._names, self._least, (h, w), size)


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    both = w * h
    return both / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - both)


class SecondLook:
    def __init__(
        self,
        detect: Callable[[np.ndarray], list[dict[str, Any]]],
        *,
        every_s: float = 1.0,
        paused: Callable[[], bool] = lambda: False,
        hurry: Callable[[], bool] = lambda: False,
        threaded: bool = True,
    ) -> None:
        self._detect = detect
        self._every_s = every_s
        self._paused = paused
        self._hurry = hurry
        self._threaded = threaded
        self._lock = threading.Lock()
        self._busy = False
        self._started = float("-inf")
        self._history: collections.deque[frozenset[str]] = collections.deque(maxlen=HISTORY)
        self._latest: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def detect(self, frame: np.ndarray, confidence: float | None = None) -> list[dict[str, Any]]:
        """This one picture, now. Each kind keeps its own measured threshold."""
        return self._detect(frame)

    def look(self, frame: np.ndarray, ts: float, core: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What it is sure of now, without the things ``core`` already names."""
        self._maybe_start(frame, ts)
        with self._lock:
            seen = collections.Counter(c for look in self._history for c in look)
            sure = [d for cls, (at, boxes) in self._latest.items()
                    if seen[cls] >= NEEDED and ts - at <= MAX_AGE_S for d in boxes]
        return [d for d in sure if all(_iou(d["bbox"], c["bbox"]) < SAME_THING_IOU for c in core)]

    def _maybe_start(self, frame: np.ndarray, ts: float) -> None:
        if self._paused():
            return
        every_s = HURRY_S if self._hurry() else self._every_s
        with self._lock:
            if self._busy or ts - self._started < every_s:
                return
            self._busy = True
            self._started = ts
        if self._threaded:
            threading.Thread(target=self._run, args=(frame, ts), name="second-look", daemon=True).start()
        else:
            self._run(frame, ts)

    def _run(self, frame: np.ndarray, ts: float) -> None:
        found: list[dict[str, Any]] = []
        try:
            found = self._detect(frame)
        except Exception:
            logger.exception("The second detector failed on this frame")
        finally:
            with self._lock:
                self._history.append(frozenset(d["class"] for d in found))
                for cls in self._history[-1]:
                    self._latest[cls] = (ts, [d for d in found if d["class"] == cls])
                self._busy = False
