"""Where the hand is in the picture, with MediaPipe's palm detector.

The model is OpenCV's ONNX copy (Apache-2.0, 4 MB, about 20 ms), downloaded on
first use. It marks the palm, the wrist and the base of each finger; the
fingertips are taken to be a finger's length further on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import cv2
import numpy as np

REPO = "opencv/palm_detection_mediapipe"
FILE = "palm_detection_mediapipe_2023feb.onnx"
# Fixed, so that a changed file on the Hub is never picked up silently.
REVISION = "233e619dcea1759bf6de707b9b904fe30881ea55"
SIZE = 192
LEAST = 0.6
# An open middle finger, in lengths of the palm.
FINGER = 0.8
_WRIST, _MIDDLE_BASE = 0, 2


@dataclass(frozen=True)
class Hand:
    """The palm's box in pixels, and the fingertips as 0..1 of the picture."""

    bbox: tuple[float, float, float, float]
    tip: tuple[float, float]
    score: float


FindHand = Callable[[np.ndarray], Optional[Hand]]


def anchors() -> np.ndarray:
    """Centres of the model's 2016 guesses: 2 per cell of a 24 grid, 6 per cell of a 12 grid."""
    out = []
    for cells, per_cell in ((24, 2), (12, 6)):
        y, x = np.mgrid[0:cells, 0:cells]
        centres = np.stack([(x + 0.5) / cells, (y + 0.5) / cells], axis=-1).reshape(-1, 2)
        out.append(np.repeat(centres, per_cell, axis=0))
    return np.concatenate(out).astype(np.float32)


_ANCHORS = anchors()


def hands_from(deltas: np.ndarray, scores: np.ndarray, shape: tuple[int, int]) -> list[Hand]:
    """The model's guesses above LEAST, best first."""
    h, w = shape
    side = max(h, w)
    pad = np.array([(side - w) / 2, (side - h) / 2])
    score = 1 / (1 + np.exp(-np.clip(scores[0, :, 0].astype(np.float64), -50, 50)))
    out = []
    for i in np.argsort(-score):
        if score[i] < LEAST:
            break
        raw = deltas[0, i]
        centre = (raw[:2] / SIZE + _ANCHORS[i]) * side - pad
        half = raw[2:4] / SIZE * side / 2
        points = (raw[4:].reshape(-1, 2) / SIZE + _ANCHORS[i]) * side - pad
        tip = points[_MIDDLE_BASE] + FINGER * (points[_MIDDLE_BASE] - points[_WRIST])
        x1, y1 = centre - half
        x2, y2 = centre + half
        out.append(Hand((float(x1), float(y1), float(x2), float(y2)),
                        (float(np.clip(tip[0] / w, 0, 1)), float(np.clip(tip[1] / h, 0, 1))), float(score[i])))
    return out


def load_hand_finder() -> FindHand:
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download

    from backend.pipeline.hf_models import load_public_model

    path = load_public_model(lambda: hf_hub_download(REPO, FILE, revision=REVISION), "the hand model")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    session = ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def find(frame_bgr: np.ndarray) -> Optional[Hand]:
        h, w = frame_bgr.shape[:2]
        side = max(h, w)
        square = np.zeros((side, side, 3), np.uint8)
        top, left = (side - h) // 2, (side - w) // 2
        square[top:top + h, left:left + w] = frame_bgr
        small = cv2.resize(square, (SIZE, SIZE), interpolation=cv2.INTER_AREA)
        deltas, scores = session.run(None, {name: small[None, :, :, ::-1].astype(np.float32) / 255})
        found = hands_from(deltas, scores, (h, w))
        return found[0] if found else None

    return find
