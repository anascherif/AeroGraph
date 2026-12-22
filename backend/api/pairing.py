"""Pairing phones.

POST /v1/pair hands in a one-time code for a key of the phone's own; it is the
only /v1 route open without one. GET /v1/devices, POST /v1/devices/code and
DELETE /v1/devices/{id} are for the laptop's own token only.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from backend import devices
from backend.security import WS_UNAUTHORIZED, RateLimiter, client_key, require_owner

router = APIRouter(prefix="/v1", tags=["pairing"])
limiter = RateLimiter(max_requests=10, window_s=60.0)


class PairRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=200)
    name: str = Field("Phone", min_length=1, max_length=60)


@router.post("/pair")
def pair(req: PairRequest, request: Request) -> dict:
    limiter.check(client_key(request))
    token = devices.devices.redeem(req.code, req.name)
    if token is None:
        raise HTTPException(status_code=403, detail="This pairing link was already used or is too old. "
                                                    "Make a new one on the laptop.")
    return {"token": token}


@router.post("/devices/code", dependencies=[Depends(require_owner)])
def new_code() -> dict:
    return {"code": devices.devices.new_code(), "lasts_s": int(devices.CODE_LASTS_S)}


@router.get("/devices", dependencies=[Depends(require_owner)])
def list_devices() -> dict:
    return {"devices": devices.devices.all()}


@router.delete("/devices/{device_id}", dependencies=[Depends(require_owner)])
def remove_device(device_id: str) -> dict:
    if not devices.devices.remove(device_id, WS_UNAUTHORIZED):
        raise HTTPException(status_code=404, detail="No such phone.")
    return {"removed": device_id}
