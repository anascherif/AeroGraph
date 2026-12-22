"""A detector shaped like a phone held upright.

A 9:16 picture squeezed into the usual square uses about half of it: on 128
COCO pictures cut to 9:16 the square yolo11n found 31% of the things and 10% of
the small ones; yolo11s on 640x384 found 44% and 23%, with about the same share
of mistakes.
"""

from __future__ import annotations

import ast
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

import cv2
import numpy as np

from backend.config import MODELS_DIR

logger = logging.getLogger("aerograph.tall_detector")

HEIGHT, WIDTH = 640, 384
WEIGHTS = "yolo11s.pt"
WEIGHTS_URL = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt"
PATH = MODELS_DIR / f"yolo11s_{HEIGHT}x{WIDTH}.onnx"
CONFIDENCE = 0.50
NMS_IOU = 0.45
THREADS = 4
TALL = 1.2


def ensure_model() -> Path:
    if PATH.exists():
        return PATH
    from ultralytics import YOLO
    from ultralytics.utils.downloads import safe_download

    logger.info("Getting the detector for tall pictures (about 20 MB, once) ...")
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        safe_download(WEIGHTS_URL, dir=work)
        made = YOLO(str(Path(work) / WEIGHTS)).export(
            format="onnx", imgsz=(HEIGHT, WIDTH), opset=17, simplify=False, device="cpu")
        shutil.move(made, PATH)
    return PATH


def boxes_from(raw: np.ndarray, names: Mapping[int, str], allowed: set[str], least: float, scale: float,
               offset: tuple[int, int], shape: tuple[int, int]) -> list[dict[str, Any]]:
    """``raw`` is (4 + classes, candidates): centre, size and a score for each class."""
    kinds, scores = raw[4:].argmax(0), raw[4:].max(0)
    keep = [i for i in np.flatnonzero(scores >= least) if names[int(kinds[i])] in allowed]
    if not keep:
        return []
    cx, cy, w, h = raw[:4, keep]
    corners = np.stack([cx - w / 2 - offset[0], cy - h / 2 - offset[1], w, h], 1) / scale
    best = cv2.dnn.NMSBoxesBatched(corners.tolist(), scores[keep].tolist(), kinds[keep].tolist(), least, NMS_IOU)
    out = []
    for i in np.asarray(best).reshape(-1):
        x, y, bw, bh = (float(v) for v in corners[i])
        x1, y1 = max(0, round(x)), max(0, round(y))
        x2, y2 = min(shape[1], round(x + bw)), min(shape[0], round(y + bh))
        out.append({"class": names[int(kinds[keep[i]])], "bbox": [x1, y1, x2, y2],
                    "centroid": [(x1 + x2) // 2, (y1 + y2) // 2], "confidence": round(float(scores[keep[i]]), 3)})
    return out


class TallDetector:
    def __init__(self, path: Path, allowed: list[str], confidence: float = CONFIDENCE) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        self._session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self._names = ast.literal_eval(self._session.get_modelmeta().custom_metadata_map["names"])
        self._input = self._session.get_inputs()[0].name
        self._allowed = set(allowed)
        self._confidence = confidence

    def detect(self, frame: np.ndarray, confidence: Optional[float] = None) -> list[dict[str, Any]]:
        h, w = frame.shape[:2]
        scale = min(HEIGHT / h, WIDTH / w)
        nw, nh = round(w * scale), round(h * scale)
        left, top = (WIDTH - nw) // 2, (HEIGHT - nh) // 2
        page = np.full((HEIGHT, WIDTH, 3), 114, np.uint8)
        page[top:top + nh, left:left + nw] = cv2.resize(frame, (nw, nh))
        blob = page[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        raw = self._session.run(None, {self._input: blob})[0][0]
        least = self._confidence if confidence is None else confidence
        return boxes_from(raw, self._names, self._allowed, least, scale, (left, top), (h, w))


class ByShape:
    """The tall detector for tall pictures, the square one for the rest."""

    def __init__(self, tall: Any, square: Any) -> None:
        self._tall, self._square = tall, square

    def detect(self, frame: np.ndarray, confidence: Optional[float] = None) -> list[dict[str, Any]]:
        if frame.shape[0] >= TALL * frame.shape[1]:
            try:
                return self._tall.detect(frame, confidence)
            except Exception:
                logger.exception("The tall detector failed on this picture")
        return self._square.detect(frame, confidence)
