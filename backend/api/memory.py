"""The lasting memory, for a sighted helper on the dashboard.

  GET    /v1/memory/places                 places with how many things each has
  GET    /v1/memory/objects?place=         the things remembered at a place
  PATCH  /v1/memory/objects/{id}           give one a name ("blue mug"); "" clears it
  DELETE /v1/memory/objects/{id}           forget one, with its fingerprints and sightings
  GET    /v1/memory/personal               the person's taught things and where they were seen
  DELETE /v1/memory/personal/{name}        forget a taught thing

People are never stored, so they never appear. Auth is the router-level
``require_auth``.
"""

from __future__ import annotations

from collections import Counter
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.pipeline import registry
from backend.pipeline.memory_store import MemoryStore
from backend.pipeline.object_memory import describe_stored, place_phrase, side_phrase
from backend.pipeline.personal_objects import normalise_name

router = APIRouter(prefix="/v1/memory", tags=["memory"])


class RenameRequest(BaseModel):
    name: str = Field(..., max_length=40)


def _store() -> MemoryStore:
    store = registry.memory_store
    if store is None:
        raise HTTPException(status_code=503, detail="The memory is not ready yet.")
    return store


@router.get("/places")
def places() -> dict:
    store = _store()
    return {"places": [{"name": p, "objects": len(store.objects(p))} for p in store.places()]}


def _object_view(store: MemoryStore, obj, counts: Optional[Counter] = None) -> dict:
    where, usual = describe_stored(store, obj, counts)
    return {"id": obj.id, "label": obj.label, "name": obj.name, "cls": obj.cls,
            "usual_anchor": usual, "last_seen": obj.last_seen, "last_where": where}


@router.get("/objects")
def objects(place: str) -> dict:
    store = _store()
    found = store.objects(place)
    counts = Counter(o.cls for o in found)
    found.sort(key=lambda o: o.last_seen, reverse=True)
    return {"objects": [_object_view(store, o, counts) for o in found]}


def _existing(store: MemoryStore, object_id: int):
    obj = store.get(object_id)
    if obj is None:
        raise HTTPException(status_code=404, detail="I don't remember that thing.")
    return obj


@router.patch("/objects/{object_id}")
def rename(object_id: int, req: RenameRequest) -> dict:
    store = _store()
    _existing(store, object_id)
    store.rename(object_id, normalise_name(req.name) or None)
    return _object_view(store, store.get(object_id))


@router.delete("/objects/{object_id}")
def forget_object(object_id: int) -> dict:
    store = _store()
    obj = _existing(store, object_id)
    store.delete_object(object_id)
    return {"deleted": True, "label": obj.name or obj.label}


@router.get("/personal")
def personal() -> dict:
    store = _store()
    items = []
    for name in store.personal_names():
        seen = store.last_personal_sighting(name)
        where = ""
        if seen is not None:
            where = " ".join(p for p in (side_phrase(seen.side), place_phrase(seen.place)) if p)
        items.append({"name": name, "last_seen": seen.ts if seen else None, "last_where": where})
    return {"items": items}


@router.delete("/personal/{name}")
def forget_personal(name: str) -> dict:
    store = _store()
    key = normalise_name(name)
    personal_objects = registry.personal_objects
    removed = personal_objects.forget(key) if personal_objects is not None else store.delete_personal(key)
    if not removed:
        raise HTTPException(status_code=404, detail=f"I don't know anything called your {key}.")
    return {"deleted": True, "name": key}
