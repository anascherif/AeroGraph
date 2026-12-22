"""Keyframe index for AeroGraph: CLIP embeddings stored in ChromaDB.

Captures visual snapshots ("keyframes"), encodes them with CLIP, and stores
them in a vector database so the query layer can retrieve visually similar
past scenes.

The heavy dependencies (torch, open_clip, chromadb, Pillow) are imported in
the constructor so the rest of the backend can import this module, and
report *why* visual search is unavailable, on machines without them.

CLIP encoding costs 100-300 ms per frame on a laptop CPU, which is longer
than a whole detection-loop iteration. :meth:`KeyframeIndex.submit_keyframe`
therefore hands frames to a single background worker; the camera thread
never waits on CLIP.
"""

from __future__ import annotations

import importlib.util
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from backend.config import CHROMA_PATH
from backend.pipeline.hf_models import MODEL_LOCK, load_public_model

logger = logging.getLogger("aerograph.keyframe_index")

COLLECTION_NAME = "keyframes"
CLIP_MODEL_NAME = "RN50"

_REQUIRED_MODULES = ("torch", "open_clip", "chromadb", "PIL")


def missing_dependencies() -> list[str]:
    """Return the import names of the visual-search deps that are not installed."""
    return [m for m in _REQUIRED_MODULES if importlib.util.find_spec(m) is None]


class KeyframeIndex:
    """Thin wrapper around CLIP + ChromaDB for visual memory retrieval."""

    def __init__(self, chroma_path: Path = CHROMA_PATH) -> None:
        import chromadb

        with MODEL_LOCK:
            import open_clip  # imports transformers
        import torch

        self._torch = torch
        self._chroma_path = Path(chroma_path)
        self._chroma_path.mkdir(parents=True, exist_ok=True)

        # Telemetry off: nothing about the wearer's memories leaves the laptop.
        # chromadb 0.5 still calls posthog's old capture() signature, which
        # fails before sending anything and logs an ERROR each time.
        logging.getLogger("chromadb.telemetry.product.posthog").setLevel(logging.CRITICAL)
        self._client = chromadb.PersistentClient(
            path=str(self._chroma_path),
            settings=chromadb.Settings(anonymized_telemetry=False),
        )
        self._collection = self._client.get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )

        logger.info("Loading CLIP model (%s)...", CLIP_MODEL_NAME)
        t0 = time.perf_counter()
        self._device = "cpu"
        with MODEL_LOCK:
            self._model, _, self._preprocess = load_public_model(
                lambda: open_clip.create_model_and_transforms(
                    CLIP_MODEL_NAME, pretrained="openai", device=self._device
                ),
                "the CLIP model",
            )
        self._tokenizer = open_clip.get_tokenizer(CLIP_MODEL_NAME)
        self._model.eval()
        logger.info("CLIP model loaded in %.2fs", time.perf_counter() - t0)

        # One model shared by the keyframe worker and request threads.
        # Serialising calls keeps CPU usage predictable on a laptop.
        self._model_lock = threading.Lock()

        # Latest-wins hand-off from the camera thread to the CLIP worker.
        self._pending: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()
        # A picture can still be encoding while its walk is deleted.
        self._deleted_sessions: set[str] = set()
        self._delete_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Encoding
    # ------------------------------------------------------------------
    def encode_image(self, frame_rgb: np.ndarray) -> np.ndarray:
        """Encode a single RGB frame (H, W, 3 uint8) into a CLIP embedding."""
        from PIL import Image

        img = Image.fromarray(frame_rgb)
        with self._model_lock, self._torch.no_grad():
            tensor = self._preprocess(img).unsqueeze(0).to(self._device)
            emb = self._model.encode_image(tensor)
            emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy().flatten()

    def encode_crops(self, crops_rgb: list[np.ndarray]) -> list[np.ndarray]:
        """CLIP embeddings of object crops, one batch: object identities."""
        from PIL import Image

        crops = [c for c in crops_rgb if c.size and c.shape[0] >= 8 and c.shape[1] >= 8]
        if len(crops) != len(crops_rgb):
            return []
        with self._model_lock, self._torch.no_grad():
            batch = self._torch.stack([self._preprocess(Image.fromarray(c)) for c in crops]).to(self._device)
            emb = self._model.encode_image(batch)
            emb = emb / emb.norm(dim=-1, keepdim=True)
        return list(emb.cpu().numpy())

    def encode_text(self, text: str) -> np.ndarray:
        """Encode a text query into the CLIP embedding space."""
        with self._model_lock, self._torch.no_grad():
            tokens = self._tokenizer([text]).to(self._device)
            emb = self._model.encode_text(tokens)
            emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy().flatten()

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------
    def add_keyframe(
        self,
        frame_rgb: np.ndarray,
        *,
        session_id: str,
        location_name: str = "",
        objects: list[str] | None = None,
        timestamp: float | None = None,
    ) -> str:
        """Encode and store a keyframe synchronously. Returns the keyframe ID.

        Callers decide how often to capture; the camera stream throttles to
        one keyframe per ``KEYFRAME_INTERVAL_S``.
        """
        ts = timestamp if timestamp is not None else time.time()
        emb = self.encode_image(frame_rgb)

        kf_id = f"kf_{session_id}_{int(ts * 1000)}"
        meta = {
            "session_id": session_id,
            "location_name": location_name,
            "timestamp": ts,
            "objects": ",".join(objects or []),
        }
        with self._delete_lock:
            if session_id in self._deleted_sessions:
                return ""
            self._collection.add(
                ids=[kf_id],
                embeddings=[emb.tolist()],
                metadatas=[meta],
            )
        logger.debug("Keyframe stored: %s (objects=%s)", kf_id, objects)
        return kf_id

    def submit_keyframe(
        self,
        frame_rgb: np.ndarray,
        *,
        session_id: str,
        location_name: str = "",
        objects: list[str] | None = None,
        timestamp: float | None = None,
    ) -> None:
        """Queue a keyframe for background encoding and return immediately.

        If the worker is still busy with an earlier frame, that pending
        frame is replaced: only the newest view of the scene is worth the
        CPU time.
        """
        job = {
            "frame_rgb": frame_rgb,
            "session_id": session_id,
            "location_name": location_name,
            "objects": list(objects or []),
            "timestamp": timestamp,
        }
        self._ensure_worker()
        while True:
            try:
                self._pending.put_nowait(job)
                return
            except queue.Full:
                try:
                    self._pending.get_nowait()
                except queue.Empty:
                    pass

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._worker_loop, name="keyframe-encoder", daemon=True
                )
                self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            job = self._pending.get()
            try:
                self.add_keyframe(
                    job.pop("frame_rgb"),
                    session_id=job["session_id"],
                    location_name=job["location_name"],
                    objects=job["objects"],
                    timestamp=job["timestamp"],
                )
            except Exception:
                logger.warning("Keyframe encoding failed", exc_info=True)

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    def search_by_image(
        self,
        frame_rgb: np.ndarray,
        *,
        n_results: int = 5,
        location_name: str = "",
    ) -> list[dict]:
        """Find visually similar past keyframes."""
        return self._query(self.encode_image(frame_rgb), n_results, location_name)

    def search_by_text(
        self,
        text: str,
        *,
        n_results: int = 5,
        location_name: str = "",
    ) -> list[dict]:
        """Find keyframes matching a text description."""
        return self._query(self.encode_text(text), n_results, location_name)

    def get_recent_keyframes(self, session_id: str, n: int = 5) -> list[dict]:
        """Return metadata for the most recent keyframes of a session."""
        results = self._collection.get(
            where={"session_id": session_id},
            include=["metadatas"],
        )
        items = [
            {"id": kf_id, "metadata": results["metadatas"][i]}
            for i, kf_id in enumerate(results["ids"])
        ]
        items.sort(key=lambda x: x["metadata"].get("timestamp", 0), reverse=True)
        return items[:n]

    def delete_session(self, session_id: str) -> int:
        """Remove every keyframe of a session. Returns how many were removed."""
        with self._delete_lock:
            self._deleted_sessions.add(session_id)
            ids = self._collection.get(where={"session_id": session_id}, include=[])["ids"]
            if ids:
                self._collection.delete(ids=ids)
        return len(ids)

    def clear(self) -> None:
        with self._delete_lock:
            ids = self._collection.get(include=[])["ids"]
            if ids:
                self._collection.delete(ids=ids)

    def relabel_session(self, session_id: str, location_name: str) -> int:
        """Give a session's keyframes a new place name (the walk was renamed)."""
        found = self._collection.get(where={"session_id": session_id}, include=["metadatas"])
        ids = found["ids"]
        if ids:
            metas = [{**m, "location_name": location_name} for m in found["metadatas"]]
            self._collection.update(ids=ids, metadatas=metas)
        return len(ids)

    def place_scores(self, embeddings: list[np.ndarray], n_results: int = 200) -> dict[str, float]:
        """Per known place, the mean over the query frames of its best keyframe similarity."""
        from backend.pipeline.place_recognition import NOT_PLACES

        total = self._collection.count()
        if total == 0 or not embeddings:
            return {}
        results = self._collection.query(
            query_embeddings=[np.asarray(e).tolist() for e in embeddings],
            n_results=min(n_results, total),
            include=["metadatas", "distances"],
        )
        best_per_frame: list[dict[str, float]] = []
        for metas, dists in zip(results["metadatas"], results["distances"], strict=True):
            best: dict[str, float] = {}
            for meta, dist in zip(metas, dists, strict=True):
                place = (meta or {}).get("location_name", "") or ""
                if place.strip().lower() in NOT_PLACES:
                    continue
                best[place] = max(best.get(place, -1.0), 1.0 - float(dist))
            best_per_frame.append(best)
        places = {p for b in best_per_frame for p in b}
        n = len(best_per_frame)
        return {p: sum(b.get(p, 0.0) for b in best_per_frame) / n for p in places}

    def count(self) -> int:
        return self._collection.count()

    def _query(self, emb: np.ndarray, n_results: int, location_name: str) -> list[dict]:
        # Chroma raises if n_results exceeds the collection size.
        total = self._collection.count()
        if total == 0:
            return []
        results = self._collection.query(
            query_embeddings=[emb.tolist()],
            n_results=min(n_results, total),
            where={"location_name": location_name} if location_name else None,
        )
        return self._format_results(results)

    @staticmethod
    def _format_results(results: dict) -> list[dict]:
        if not results["ids"] or not results["ids"][0]:
            return []
        formatted = []
        for i, kf_id in enumerate(results["ids"][0]):
            meta = results["metadatas"][0][i] if results["metadatas"] else {}
            dist = results["distances"][0][i] if results.get("distances") else None
            formatted.append({"id": kf_id, "metadata": meta, "distance": dist})
        return formatted
