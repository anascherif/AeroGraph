"""The app must import and start without the heavy model packages."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_app_starts_and_reports_health(tmp_path, monkeypatch) -> None:
    from backend import main
    from backend.pipeline import registry

    monkeypatch.setattr(main, "ensure_dirs", lambda: None)
    monkeypatch.setattr(main, "SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(main, "_init_safety", lambda: None)
    monkeypatch.setattr(main, "VISUAL_SEARCH_ENABLED", False)
    for name in ("spatial_graph", "detector", "keyframe_index", "camera_stream", "safety_monitor"):
        monkeypatch.setattr(registry, name, None)

    with TestClient(main.app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["spatial_graph_ready"] is True
        assert body["visual_search_status"].startswith("disabled")

        started = client.post("/v1/session/start", json={"location_name": "kitchen"})
        assert started.status_code == 200
        sessions = client.get("/v1/sessions").json()["sessions"]
        assert sessions[0]["session_id"] == started.json()["session_id"]
