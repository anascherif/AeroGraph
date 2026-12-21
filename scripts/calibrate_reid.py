"""Measure how similar fingerprints of the same object and of different
objects are, to choose AEROGRAPH_REID_NEW_THRESHOLD.

    python scripts/calibrate_reid.py VIDEO [--model auto|dinov3|dinov2|clip] [--stride 2]

"Same" pairs: one class, boxes overlapping (IoU >= 0.5) in consecutive
sampled frames. "Different" pairs: one class, two separate boxes in one
frame. The suggested threshold is the midpoint between the 5th percentile of
"same" and the 95th percentile of "different". Videos with one object per
class give no "different" pairs; record a room with two similar chairs or
cups for a useful number.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import DETECTION_CLASSES, DETECTION_CONFIDENCE  # noqa: E402
from backend.pipeline.identity import EXCLUDED_CLASSES  # noqa: E402


def iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def crop(frame, bbox):
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = bbox
    px, py = 0.1 * (x2 - x1), 0.1 * (y2 - y1)
    return frame[int(max(0, y1 - py)):int(min(h, y2 + py)),
                 int(max(0, x1 - px)):int(min(w, x2 + px)), ::-1].copy()


def embedder(model: str):
    from backend.pipeline.fingerprints import load_fingerprinter

    f = load_fingerprinter(model)
    if f is not None:
        return f.model_name, f.embed
    from backend.pipeline.keyframe_index import KeyframeIndex

    return "clip", KeyframeIndex().encode_crops


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--model", default="auto")
    ap.add_argument("--stride", type=int, default=2)
    args = ap.parse_args()

    from backend.pipeline.detector import Detector
    from backend.pipeline.export_model import ensure_onnx_model

    detector = Detector(str(ensure_onnx_model("yolo11n.pt")), DETECTION_CLASSES, DETECTION_CONFIDENCE)
    name, embed = embedder(args.model)

    cap = cv2.VideoCapture(args.video)
    same: list[float] = []
    different: list[float] = []
    prev: list[tuple[str, list[float], np.ndarray]] = []
    index = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        index += 1
        if index % args.stride:
            continue
        dets = [d for d in detector.detect(frame) if d["class"] not in EXCLUDED_CLASSES]
        crops = [crop(frame, d["bbox"]) for d in dets]
        vecs = embed(crops) if crops else []
        if len(vecs) != len(dets):
            prev = []
            continue
        cur = [(d["class"], d["bbox"], v) for d, v in zip(dets, vecs, strict=True)]
        for cls, box, v in cur:
            for pcls, pbox, pv in prev:
                if pcls == cls and iou(box, pbox) >= 0.5:
                    same.append(float(np.dot(v, pv)))
        for i in range(len(cur)):
            for j in range(i + 1, len(cur)):
                if cur[i][0] == cur[j][0] and iou(cur[i][1], cur[j][1]) < 0.1:
                    different.append(float(np.dot(cur[i][2], cur[j][2])))
        prev = cur

    print(f"model: {name}")
    print(f"same-object pairs: {len(same)}   different-object pairs: {len(different)}")
    if same:
        print(f"same:      p5={np.percentile(same, 5):.3f}  median={np.median(same):.3f}")
    if different:
        print(f"different: p95={np.percentile(different, 95):.3f}  median={np.median(different):.3f}")
    if same and different:
        mid = (np.percentile(same, 5) + np.percentile(different, 95)) / 2
        print(f"suggested AEROGRAPH_REID_NEW_THRESHOLD={mid:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
