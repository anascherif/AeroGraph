"""Public model downloads survive an invalid Hugging Face token saved on the computer."""
from __future__ import annotations

import types

import pytest

from backend.pipeline import hf_models


class _HttpError(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"{status} Client Error")
        self.response = types.SimpleNamespace(status_code=status)


@pytest.fixture()
def hub(monkeypatch):
    from huggingface_hub import constants

    monkeypatch.setattr(constants, "HF_HUB_DISABLE_IMPLICIT_TOKEN", False)
    return constants


def _flaky(first_error: Exception):
    calls = []

    def load():
        calls.append(1)
        if len(calls) == 1:
            raise first_error
        return "model"

    return load, calls


def test_a_refused_saved_token_is_dropped_and_the_download_retried(hub, caplog) -> None:
    load, calls = _flaky(_HttpError(401))
    assert hf_models.load_public_model(load, "CLIP") == "model"
    assert len(calls) == 2
    assert hub.HF_HUB_DISABLE_IMPLICIT_TOKEN is True
    assert "hf auth logout" in caplog.text


def test_the_401_can_be_wrapped_by_the_model_library(hub) -> None:
    try:
        raise _HttpError(401)
    except _HttpError as inner:
        wrapped = RuntimeError("Failed to download weights")
        wrapped.__cause__ = inner
    load, calls = _flaky(wrapped)
    assert hf_models.load_public_model(load, "CLIP") == "model"
    assert len(calls) == 2


def test_other_errors_are_not_retried(hub) -> None:
    load, calls = _flaky(_HttpError(500))
    with pytest.raises(_HttpError):
        hf_models.load_public_model(load, "CLIP")
    assert len(calls) == 1
    assert hub.HF_HUB_DISABLE_IMPLICIT_TOKEN is False


def test_a_401_without_any_token_sent_is_not_retried(hub) -> None:
    hub.HF_HUB_DISABLE_IMPLICIT_TOKEN = True
    load, calls = _flaky(_HttpError(401))
    with pytest.raises(_HttpError):
        hf_models.load_public_model(load, "CLIP")
    assert len(calls) == 1
