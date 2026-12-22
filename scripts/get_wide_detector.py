"""Make the second detector: about 60 more kinds of things (docs/phone.md).

    python scripts/get_wide_detector.py

Downloads YOLOE-11S (28 MB, AGPL-3.0 like YOLO11n) and exports it with the
names in scripts/wide_vocabulary.npz to backend/models/wide_416.onnx. The
export needs a newer ultralytics than the server runs on, so that is put in a
temporary folder and your environment is not changed. Restart the server after.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ULTRALYTICS = "ultralytics==8.3.253"
WEIGHTS = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yoloe-11s-seg.pt"
VOCABULARY = ROOT / "scripts" / "wide_vocabulary.npz"
SIZE = 416


def without_outlines(source: Path, target: Path) -> None:
    """Keep the boxes and scores; the outlines cost time and nothing uses them."""
    import onnx
    import onnx.shape_inference
    from onnx import TensorProto, helper

    model = onnx.shape_inference.infer_shapes(onnx.load(str(source)))
    graph = model.graph
    last = next(n for n in graph.node if graph.output[0].name in n.output)
    boxes, scores = last.input[:2]
    shapes = {v.name: [d.dim_value or 1 for d in v.type.tensor_type.shape.dim] for v in graph.value_info}
    maker = {o: i for i, n in enumerate(graph.node) for o in n.output}
    keep: set[int] = set()
    todo = [boxes, scores]
    while todo:
        i = maker.get(todo.pop())
        if i is not None and i not in keep:
            keep.add(i)
            todo += list(graph.node[i].input)
    nodes = [n for i, n in enumerate(graph.node) if i in keep]
    needed = {name for n in nodes for name in n.input}
    weights = [w for w in graph.initializer if w.name in needed]
    outputs = [helper.make_tensor_value_info(name, TensorProto.FLOAT, shapes[name]) for name in (boxes, scores)]
    for field, values in ((graph.node, nodes), (graph.initializer, weights), (graph.output, outputs)):
        del field[:]
        field.extend(values)
    onnx.checker.check_model(model)
    onnx.save(model, str(target))


EXPORT = """
import sys
import numpy as np, torch
from ultralytics import YOLOE
data = np.load(sys.argv[1])
model = YOLOE(sys.argv[2])
model.set_classes([str(n) for n in data["names"]], torch.from_numpy(data["embeddings"].astype("float32")))
model.export(format="onnx", imgsz=int(sys.argv[3]), simplify=False, opset=17, device="cpu")
"""


def main() -> None:
    from backend.config import WIDE_DETECTOR_PATH

    if WIDE_DETECTOR_PATH.exists():
        print(f"Already there: {WIDE_DETECTOR_PATH}")
        return
    WIDE_DETECTOR_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        print("Fetching the exporter and YOLOE-11S ...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps",
                        "--target", str(work / "lib"), ULTRALYTICS], check=True)
        urllib.request.urlretrieve(WEIGHTS, work / "yoloe-11s-seg.pt")
        print("Exporting (about a minute) ...")
        # Without YOLO_AUTOINSTALL=false the exporter upgrades packages here.
        env = {**os.environ, "PYTHONPATH": str(work / "lib"), "YOLO_AUTOINSTALL": "false",
               "YOLO_CONFIG_DIR": str(work)}
        subprocess.run([sys.executable, "-c", EXPORT, str(VOCABULARY), "yoloe-11s-seg.pt", str(SIZE)],
                       check=True, cwd=work, env=env)
        part = WIDE_DETECTOR_PATH.with_suffix(".part")
        without_outlines(work / "yoloe-11s-seg.onnx", part)
        part.replace(WIDE_DETECTOR_PATH)
    print(f"Ready: {WIDE_DETECTOR_PATH}. Restart the server to use it.")


if __name__ == "__main__":
    main()
