"""The exported detector ends up in the models folder, wherever that is."""
from __future__ import annotations

import errno
import os
import sys
import types

from backend.pipeline import export_model


def test_the_export_is_moved_to_a_models_folder_on_another_disk(tmp_path, monkeypatch) -> None:
    """In Docker the models folder is a volume, and a rename can't cross disks."""
    class Yolo:
        def __init__(self, _name) -> None: ...

        def export(self, **_kw) -> None:
            (tmp_path / "work" / "yolo11n.onnx").write_bytes(b"model")

    def rename(src, dst, *a, **kw):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setitem(sys.modules, "ultralytics", types.SimpleNamespace(YOLO=Yolo))
    monkeypatch.setattr(export_model, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(os, "replace", rename)
    monkeypatch.setattr(os, "rename", rename)
    assert export_model.ensure_onnx_model("yolo11n.pt").read_bytes() == b"model"
