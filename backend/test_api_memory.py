"""/v1/memory: see and edit what AeroGraph remembers, from the dashboard."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import memory as memory_api
from backend.pipeline import registry
from backend.pipeline.memory_store import MemoryStore


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    store = MemoryStore(tmp_path / "m.sqlite3")
    monkeypatch.setattr(registry, "memory_store", store)
    app = FastAPI()
    app.include_router(memory_api.router)
    desk = store.add_object("bedroom", "desk", "desk 1", "dino", 100.0)
    cup = store.add_object("bedroom", "cup", "cup 1", "dino", 100.0)
    store.add_embeddings(cup, "dino", [np.ones(4, dtype=np.float32)])
    store.add_sighting(desk, "s1", 110.0, "ahead", "few_steps", [])
    store.add_sighting(cup, "s1", 120.0, "left", "close", ["desk 1"])
    store.set_usual_anchor(cup, "desk 1")
    store.add_object("kitchen", "refrigerator", "refrigerator 1", "dino", 50.0)
    pid = store.personal_id("keys", create=True)
    store.add_personal_embeddings(pid, [np.ones(4, dtype=np.float32)])
    store.add_personal_sighting(pid, "s1", "kitchen", 130.0, "right", "")
    store.personal_id("wallet", create=True)
    return TestClient(app), store, cup


def test_places_with_object_counts(env) -> None:
    client, _, _ = env
    assert client.get("/v1/memory/places").json() == {"places": [
        {"name": "bedroom", "objects": 2}, {"name": "kitchen", "objects": 1}]}


def test_objects_of_a_place(env) -> None:
    client, _, cup = env
    objects = client.get("/v1/memory/objects", params={"place": "bedroom"}).json()["objects"]
    by_label = {o["label"]: o for o in objects}
    assert set(by_label) == {"desk 1", "cup 1"}
    assert by_label["cup 1"] == {"id": cup, "label": "cup 1", "name": None, "cls": "cup",
                                 "usual_anchor": "near the desk", "last_seen": 120.0,
                                 "last_where": "near the desk in the bedroom"}
    assert by_label["desk 1"]["last_where"] == "in the bedroom"
    assert client.get("/v1/memory/objects", params={"place": "attic"}).json() == {"objects": []}


def test_rename_persists_and_clears(env) -> None:
    client, store, cup = env
    r = client.patch(f"/v1/memory/objects/{cup}", json={"name": "  Blue mug "})
    assert r.status_code == 200 and r.json()["name"] == "blue mug"
    assert store.get(cup).name == "blue mug"
    assert store.find("blue mug")[0].id == cup
    client.patch(f"/v1/memory/objects/{cup}", json={"name": ""})
    assert store.get(cup).name is None
    assert client.patch(f"/v1/memory/objects/{cup}", json={"name": "x" * 41}).status_code == 422


def test_unknown_object_is_404(env) -> None:
    client, _, _ = env
    assert client.patch("/v1/memory/objects/999", json={"name": "a"}).status_code == 404
    assert client.delete("/v1/memory/objects/999").status_code == 404


def test_delete_removes_embeddings_and_sightings(env) -> None:
    client, store, cup = env
    assert client.delete(f"/v1/memory/objects/{cup}").status_code == 200
    assert store.get(cup) is None
    assert store.embeddings(cup, "dino") == [] and store.sightings(cup) == []
    assert [o["label"] for o in client.get("/v1/memory/objects", params={"place": "bedroom"}).json()["objects"]] == ["desk 1"]


def test_personal_objects_list_and_forget(env) -> None:
    client, store, _ = env
    assert client.get("/v1/memory/personal").json() == {"items": [
        {"name": "keys", "last_seen": 130.0, "last_where": "on your right in the kitchen"},
        {"name": "wallet", "last_seen": None, "last_where": ""},
    ]}
    assert client.delete("/v1/memory/personal/Keys").status_code == 200
    assert store.personal_names() == ["wallet"]
    assert client.delete("/v1/memory/personal/keys").status_code == 404


def test_not_ready_is_503(monkeypatch) -> None:
    monkeypatch.setattr(registry, "memory_store", None)
    app = FastAPI()
    app.include_router(memory_api.router)
    assert TestClient(app).get("/v1/memory/places").status_code == 503
