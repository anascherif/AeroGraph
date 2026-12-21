"""How far things are, from the phone's single camera.

Depth Anything V2 (Small, indoor metric; Apache-2.0) estimates a distance in
metres for every pixel of one ordinary picture: no LiDAR, no second lens.
It is an estimate: lenses differ and glass or mirrors fool it, so callers
speak in steps and "about", and never say that a way is clear.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

import cv2
import numpy as np

logger = logging.getLogger("aerograph.depth")

MODEL_ID = "depth-anything/Depth-Anything-V2-Metric-Indoor-Small-hf"
# Short side in pixels, a multiple of the model's 14 px patch. Beside the
# detector on a 4-core laptop: 0.4 s, against 0.85 s at 308. The model's own
# 518 takes 1.7 s even alone, too late to say "stop".
SHORT_SIDE = 224
PATCH = 14
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)

Estimate = Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class Clearance:
    """Metres to the nearest thing on the left, ahead and on the right."""

    left: float
    ahead: float
    right: float


def load_estimator(scale: float = 1.0) -> Estimate:
    """``estimate(frame_rgb) -> metres`` (smaller than the frame)."""
    import torch

    from backend.pipeline.hf_models import MODEL_LOCK, from_transformers, load_public_model

    with MODEL_LOCK:
        [AutoModelForDepthEstimation] = from_transformers("AutoModelForDepthEstimation")
        model = load_public_model(
            lambda: AutoModelForDepthEstimation.from_pretrained(MODEL_ID), "the depth model"
        )
    model.eval()

    def estimate(frame_rgb: np.ndarray) -> np.ndarray:
        h, w = frame_rgb.shape[:2]
        k = SHORT_SIDE / min(h, w)
        size = (round(w * k / PATCH) * PATCH, round(h * k / PATCH) * PATCH)
        x = cv2.resize(frame_rgb, size, interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        x = ((x - _MEAN) / _STD).transpose(2, 0, 1)
        with torch.inference_mode():
            out = model(torch.from_numpy(x)[None]).predicted_depth[0]
        return out.float().cpu().numpy() * scale

    return estimate


def distance_in(depth: np.ndarray, bbox: Sequence[float], frame_w: float, frame_h: float) -> Optional[float]:
    """Metres to what fills the middle half of the box, away from its background edges."""
    h, w = depth.shape[:2]
    x1, y1, x2, y2 = (float(v) for v in bbox)
    if x2 <= x1 or y2 <= y1:
        return None
    dx, dy = (x2 - x1) / 4, (y2 - y1) / 4
    c1, c2 = int((x1 + dx) / frame_w * w), int(np.ceil((x2 - dx) / frame_w * w))
    r1, r2 = int((y1 + dy) / frame_h * h), int(np.ceil((y2 - dy) / frame_h * h))
    patch = depth[max(0, r1):max(r2, r1 + 1), max(0, c1):max(c2, c1 + 1)]
    return float(np.median(patch)) if patch.size else None


def clearance(depth: np.ndarray) -> Clearance:
    """Nearest thing in each third of the view. The bottom quarter is left
    out: with the phone on the chest it shows the floor just ahead."""
    h, w = depth.shape[:2]
    rows = depth[int(h * 0.15): int(h * 0.75)]
    thirds = (rows[:, : w // 3], rows[:, w // 3: w - w // 3], rows[:, w - w // 3:])
    return Clearance(*(float(np.percentile(t, 10)) for t in thirds))
