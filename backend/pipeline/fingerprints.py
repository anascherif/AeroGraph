"""Appearance fingerprints for telling individual objects apart.

DINOv3 ViT-S/16, as REMIND uses, when the user's Hugging Face account has
accepted its licence; otherwise DINOv2-small (Apache-2.0). Returns None for
the "clip" preference or when neither loads, and callers fall back to CLIP.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional, Protocol

import numpy as np

from backend import config

logger = logging.getLogger("aerograph.fingerprints")

DINOV3_ID = "facebook/dinov3-vits16-pretrain-lvd1689m"
DINOV2_ID = "facebook/dinov2-small"
MIN_CROP_PX = 8

Forward = Callable[[list[np.ndarray]], np.ndarray]


class Fingerprinter(Protocol):
    model_name: str

    def embed(self, crops_rgb: list[np.ndarray]) -> list[np.ndarray]: ...


class _ModelFingerprinter:
    def __init__(self, model_name: str, forward: Forward) -> None:
        self.model_name = model_name
        self._forward = forward

    def embed(self, crops_rgb: list[np.ndarray]) -> list[np.ndarray]:
        if not crops_rgb or any(min(c.shape[:2]) < MIN_CROP_PX for c in crops_rgb):
            return []
        vecs = np.asarray(self._forward(crops_rgb), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        vecs = vecs / np.maximum(norms, 1e-12)
        return [v for v in vecs]


def _load_hf(model_id: str) -> Forward:
    import torch
    from huggingface_hub import get_token

    from backend.pipeline.hf_models import MODEL_LOCK, from_transformers


    # Passed explicitly: hf_models may have turned off the implicit token
    # after a public download failed, and DINOv3 is gated.
    token = get_token()
    with MODEL_LOCK:
        AutoImageProcessor, AutoModel = from_transformers("AutoImageProcessor", "AutoModel")
        processor = AutoImageProcessor.from_pretrained(model_id, token=token)
        model = AutoModel.from_pretrained(model_id, token=token)
    model.eval()

    def forward(crops: list[np.ndarray]) -> np.ndarray:
        inputs = processor(images=list(crops), return_tensors="pt")
        with torch.inference_mode():
            out = model(**inputs)
        return out.pooler_output.float().cpu().numpy()

    return forward


def _status_code(exc: BaseException) -> Optional[int]:
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(getattr(cur, "response", None), "status_code", None)
        if isinstance(code, int):
            return code
        cur = cur.__cause__ or cur.__context__
    return None


def load_fingerprinter(
    preference: str = config.REID_MODEL,
    *,
    loader: Callable[[str], Forward] = _load_hf,
) -> Optional[Fingerprinter]:
    preference = (preference or "auto").lower()
    if preference == "clip":
        return None
    candidates = {"dinov3": [DINOV3_ID], "dinov2": [DINOV2_ID]}.get(
        preference, [DINOV3_ID, DINOV2_ID]
    )
    for model_id in candidates:
        try:
            forward = loader(model_id)
        except Exception as exc:
            if model_id == DINOV3_ID and _status_code(exc) in (401, 403):
                logger.warning(
                    "DINOv3 is gated and this Hugging Face login has no access: accept "
                    "its licence on huggingface.co and run `hf auth login`. Using DINOv2."
                )
            else:
                logger.warning("Could not load %s (%s).", model_id, exc)
            continue
        logger.info("Re-identification fingerprints: %s", model_id)
        return _ModelFingerprinter(model_id, forward)
    return None
