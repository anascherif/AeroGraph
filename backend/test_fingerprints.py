import logging

import numpy as np
import pytest

from backend.pipeline import fingerprints as fp


class _Refused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.response = type("R", (), {"status_code": status})()


def _forward_returning(vec):
    def forward(crops):
        return np.array([vec for _ in crops], dtype=np.float32)
    return forward


def _loader(available: dict):
    calls = []

    def load(model_id):
        calls.append(model_id)
        outcome = available.get(model_id)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is None:
            raise RuntimeError(f"no fake for {model_id}")
        return outcome

    load.calls = calls
    return load


def _crop(size=32):
    return np.zeros((size, size, 3), dtype=np.uint8)


def test_auto_prefers_dinov3():
    load = _loader({fp.DINOV3_ID: _forward_returning([1, 0]),
                    fp.DINOV2_ID: _forward_returning([0, 1])})
    f = fp.load_fingerprinter("auto", loader=load)
    assert f is not None and f.model_name == fp.DINOV3_ID
    assert load.calls == [fp.DINOV3_ID]


@pytest.mark.parametrize("status", [401, 403])
def test_falls_back_to_dinov2_when_gated(status, caplog):
    load = _loader({fp.DINOV3_ID: _Refused(status),
                    fp.DINOV2_ID: _forward_returning([0, 1])})
    with caplog.at_level(logging.WARNING, logger="aerograph.fingerprints"):
        f = fp.load_fingerprinter("auto", loader=load)
    assert f is not None and f.model_name == fp.DINOV2_ID
    assert "licence" in caplog.text


def test_embed_normalises_and_rejects_tiny_crops():
    f = fp.load_fingerprinter("dinov3", loader=_loader({fp.DINOV3_ID: _forward_returning([3, 4])}))
    out = f.embed([_crop(), _crop()])
    assert len(out) == 2
    np.testing.assert_allclose(out[0], [0.6, 0.8], rtol=1e-6)
    assert out[0].dtype == np.float32
    assert f.embed([_crop(), _crop(5)]) == []
    assert f.embed([]) == []


def test_clip_preference_returns_none():
    load = _loader({})
    assert fp.load_fingerprinter("clip", loader=load) is None
    assert load.calls == []


def test_dinov2_preference_skips_dinov3():
    load = _loader({fp.DINOV3_ID: _forward_returning([1, 0]),
                    fp.DINOV2_ID: _forward_returning([0, 1])})
    f = fp.load_fingerprinter("dinov2", loader=load)
    assert f.model_name == fp.DINOV2_ID and load.calls == [fp.DINOV2_ID]


def test_nothing_loads_returns_none():
    load = _loader({fp.DINOV3_ID: RuntimeError("no transformers"),
                    fp.DINOV2_ID: RuntimeError("no transformers")})
    assert fp.load_fingerprinter("auto", loader=load) is None


def test_threshold_defaults_per_model(monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "_REID_NEW_THRESHOLD_ENV", "")
    assert config.reid_new_threshold(fp.DINOV3_ID) == 0.65
    assert config.reid_new_threshold("clip") == 0.80
    monkeypatch.setattr(config, "_REID_NEW_THRESHOLD_ENV", "0.7")
    assert config.reid_new_threshold(fp.DINOV2_ID) == 0.7
