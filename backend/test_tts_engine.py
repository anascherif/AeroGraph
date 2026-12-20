"""TTS worker: ordering, priority interruption and graceful fallback."""

from __future__ import annotations

import threading
import time

import pytest

from backend.pipeline import tts_engine
from backend.pipeline.tts_engine import _Job, _SpeechWorker


class FakeBackend:
    name = "fake"

    def __init__(self, duration: float = 0.2) -> None:
        self.duration = duration
        self.spoken: list[str] = []
        self.cut_short: list[str] = []
        self.threads: set[int] = set()
        self.started = threading.Event()

    def speak(self, text, should_stop) -> None:
        self.threads.add(threading.get_ident())
        self.started.set()
        deadline = time.monotonic() + self.duration
        while time.monotonic() < deadline:
            if should_stop():
                self.cut_short.append(text)
                return
            time.sleep(0.005)
        self.spoken.append(text)

    def save(self, text, path) -> None:
        self.threads.add(threading.get_ident())
        with open(path, "w") as f:
            f.write(text)

    def interrupt(self) -> None:
        pass


def _wait(job: _Job) -> None:
    assert job.done.wait(3.0)


def test_utterances_play_in_order_on_one_thread() -> None:
    backend = FakeBackend(duration=0.01)
    worker = _SpeechWorker(backend_factory=lambda: backend)
    jobs = [worker.submit(_Job(text=f"m{i}")) for i in range(5)]
    for job in jobs:
        _wait(job)
    assert backend.spoken == [f"m{i}" for i in range(5)]
    assert len(backend.threads) == 1


def test_priority_interrupts_and_drops_stale_messages() -> None:
    backend = FakeBackend(duration=0.5)
    worker = _SpeechWorker(backend_factory=lambda: backend)
    first = worker.submit(_Job(text="long description"))
    assert backend.started.wait(2.0)
    stale = worker.submit(_Job(text="stale"))
    urgent = worker.submit(_Job(text="Are you okay?"), priority=True)
    for job in (first, stale, urgent):
        _wait(job)
    assert backend.cut_short == ["long description"]
    assert "stale" not in backend.spoken
    assert backend.spoken == ["Are you okay?"]


def test_file_render_is_never_dropped(tmp_path) -> None:
    backend = FakeBackend(duration=0.2)
    worker = _SpeechWorker(backend_factory=lambda: backend)
    worker.submit(_Job(text="talking"))
    path = tmp_path / "out.wav"
    render = worker.submit(_Job(text="voice note", path=str(path)))
    worker.submit(_Job(text="urgent"), priority=True)
    _wait(render)
    assert render.error is None
    assert path.read_text() == "voice note"


def test_silent_backend_used_when_no_engine(monkeypatch, tmp_path) -> None:
    def unavailable():
        raise ImportError("no engine")

    monkeypatch.setattr(tts_engine._SapiBackend, "__init__", lambda self: unavailable())
    monkeypatch.setattr(tts_engine._Pyttsx3Backend, "__init__", lambda self: unavailable())
    backend = tts_engine._create_backend()
    assert backend.name == "silent"

    worker = _SpeechWorker(backend_factory=tts_engine._create_backend)
    monkeypatch.setattr(tts_engine, "_worker", worker)
    tts_engine.speak("hello")  # must not raise
    with pytest.raises(RuntimeError):
        tts_engine.save_to_file("hello", tmp_path / "x.wav")


def test_speak_async_returns_immediately(monkeypatch) -> None:
    backend = FakeBackend(duration=0.3)
    monkeypatch.setattr(tts_engine, "_worker", _SpeechWorker(backend_factory=lambda: backend))
    t0 = time.perf_counter()
    tts_engine.speak_async("a sentence")
    assert time.perf_counter() - t0 < 0.05
    tts_engine.speak_async("   ")  # blank text is ignored
