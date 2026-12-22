"""How often is the second detector right? One line per name, on LVIS photos.

    python scripts/check_wide_detector.py FOLDER [--photos 560]

Downloads the LVIS v1 validation labels (192 MB) and the photos it needs into
FOLDER. LVIS says, for each photo, which names were checked and found absent,
so a wrong name can be told from an unlabelled one. The scores in
backend/pipeline/vocabulary.py come from this. The photos are COCO's, some of
which may be in the model's training data, so real homes will do a bit worse.
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

LABELS = "https://dl.fbaipublicfiles.com/LVIS/lvis_v1_val.json.zip"
SCORES = (0.25, 0.35, 0.45, 0.55, 0.65)
PER_NAME = 7
OVERLAP = 0.4


def overlap(a: list[float], xywh: list[float]) -> float:
    x, y, bw, bh = xywh
    w = min(a[2], x + bw) - max(a[0], x)
    h = min(a[3], y + bh) - max(a[1], y)
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / ((a[2] - a[0]) * (a[3] - a[1]) + bw * bh - w * h)


def fetch(url: str, path: Path) -> None:
    if not path.exists():
        part = path.with_suffix(".part")
        urllib.request.urlretrieve(url, part)
        part.replace(path)


def main() -> None:
    from backend.config import WIDE_DETECTOR_PATH
    from backend.pipeline import vocabulary
    from backend.pipeline.wide_detector import WideDetector

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--photos", type=int, default=560)
    args = parser.parse_args()
    (args.folder / "photos").mkdir(parents=True, exist_ok=True)

    fetch(LABELS, args.folder / "labels.zip")
    with zipfile.ZipFile(args.folder / "labels.zip") as z:
        data = json.loads(z.read("lvis_v1_val.json"))
    ids: dict[str, set[int]] = collections.defaultdict(set)
    for c in data["categories"]:
        for synonym in c["synonyms"]:
            ids[synonym.lower().replace("_", " ")].add(c["id"])
    labels = collections.defaultdict(list)
    for a in data["annotations"]:
        labels[a["image_id"]].append(a)
    photos = {i["id"]: i for i in data["images"]}

    chance = random.Random(2)
    wanted: set[int] = set()
    for name in vocabulary.WIDE:
        having = sorted(i for i, found in labels.items() if any(a["category_id"] in ids[name] for a in found))
        wanted.update(chance.sample(having, min(PER_NAME, len(having))))
    chosen = sorted(wanted)[: args.photos]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: fetch(photos[i]["coco_url"], args.folder / "photos" / f"{i}.jpg"), chosen))

    detector = WideDetector(WIDE_DETECTOR_PATH, dict.fromkeys(vocabulary.WIDE, SCORES[0]))
    seen = {i: detector.detect(cv2.imread(str(args.folder / "photos" / f"{i}.jpg"))) for i in chosen}

    print(f"{'name':20s} photos  " + "  ".join(f"right at {s:.2f}" for s in SCORES))
    for name in vocabulary.WIDE:
        if not ids[name]:
            print(f"{name:20s} not labelled in LVIS")
            continue
        cells, having = [], 0
        for score in SCORES:
            right = total = having = 0
            for i in chosen:
                true = [a["bbox"] for a in labels[i] if a["category_id"] in ids[name]]
                having += bool(true)
                if not true and not ids[name] & set(photos[i]["neg_category_ids"]):
                    continue
                for d in seen[i]:
                    if d["class"] == name and d["confidence"] >= score:
                        total += 1
                        right += any(overlap(d["bbox"], b) >= OVERLAP for b in true)
            cells.append(f"{right:4d}/{total:<8d}")
        print(f"{name:20s} {having:6d}  " + "  ".join(cells))


if __name__ == "__main__":
    main()
