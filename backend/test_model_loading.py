"""Models load on several threads; transformers' lazy imports break when raced."""
from __future__ import annotations

import sys
import threading
import time
import types

from backend.pipeline import hf_models


def test_names_are_imported_from_transformers_one_thread_at_a_time(monkeypatch) -> None:
    inside, overlaps = [], []

    class Lazy(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            overlaps.append(bool(inside))
            inside.append(name)
            time.sleep(0.02)
            inside.pop()
            return name

    monkeypatch.setitem(sys.modules, "transformers", Lazy("transformers"))
    got = []
    threads = [threading.Thread(target=lambda n=n: got.append(hf_models.from_transformers(n, "AutoModel")))
               for n in ("A", "B", "C")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(got) == [["A", "AutoModel"], ["B", "AutoModel"], ["C", "AutoModel"]]
    assert not any(overlaps)


def test_models_are_built_one_at_a_time(monkeypatch) -> None:
    # Imported before the threads start: a slow first import would keep them
    # apart, and the test would pass without the lock.
    from huggingface_hub import get_token

    get_token()

    from backend.pipeline import depth, fingerprints

    inside, overlaps = [], []

    class Auto:
        @staticmethod
        def from_pretrained(name, **_kw):
            overlaps.append(bool(inside))
            inside.append(name)
            time.sleep(0.2)
            inside.pop()
            return types.SimpleNamespace(eval=lambda: None)

    fake = types.ModuleType("transformers")
    fake.AutoModelForDepthEstimation = fake.AutoImageProcessor = fake.AutoModel = Auto
    monkeypatch.setitem(sys.modules, "transformers", fake)
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))
    threads = [threading.Thread(target=depth.load_estimator),
               threading.Thread(target=fingerprints._load_hf, args=("m",))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(overlaps) == 3 and not any(overlaps)
