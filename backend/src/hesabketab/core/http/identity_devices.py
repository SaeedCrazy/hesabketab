"""مسیرهای دستگاه (۰۲ §۶)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from hesabketab.core.api.identity_devices import (
    DeviceCreate,
    DeviceCreated,
    DeviceEnroll,
    DeviceOut,
    DeviceRevoke,
    DeviceService,
)
from hesabketab.core.http.identity_auth import Call
from hesabketab.core.infra.tables_identity import DEVICE
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_devices = DeviceService()

DEVICES = KeysetQuery(
    SortSpec({"created_at": DEVICE.c.created_at, "name": DEVICE.c.name}, id=DEVICE.c.id, default="-created_at"),
    FilterSpec(
        {
            "status": choice(DEVICE.c.status, str),
            "kind": choice(DEVICE.c.kind, str),
            "company_id": choice(DEVICE.c.company_id, UUID),
            "branch_id": choice(DEVICE.c.branch_id, UUID, nullable=True),
        }
    ),
)


@router.get("/core/devices", operation_id="core_device_list")
@hk_route(permission="core.device.manage", tx=TxMode.READ)
async def list_devices(uow: Uow, req: Annotated[ListRequest, Depends(DEVICES.request)]) -> Page[DeviceOut]:
    """Devices of the companies and branches you manage."""
    return await DEVICES.page(uow, await _devices.visible(uow), req, DeviceOut)


@router.post("/core/devices", operation_id="core_device_create", status_code=status.HTTP_201_CREATED)
@hk_route(
    permission="core.device.manage",
    tx=TxMode.WRITE,
    idempotency=Idem.REQUIRED,
    returns_secret=True,
    replay_fields=set(DeviceOut.model_fields),
)
async def create_device(uow: Uow, body: DeviceCreate) -> DeviceCreated:
    """Register a device. Its one-time enrolment code is shown once and works for 24 hours."""
    return await _devices.create(uow, body)


@router.post("/core/devices/{id}/enroll", operation_id="core_device_enroll")
@hk_route(permission=None, tx=TxMode.READ, public=True)
async def enroll_device(call: Call, id: UUID, body: DeviceEnroll) -> DeviceOut:
    """The device itself: give the code and the public key of a key pair that stays on the device. A wrong, used or
    expired code and an unknown device get the same answer. The code works once: a device that did not get the answer
    keeps its key and tries `/auth/device/challenge` and `/auth/device/token` before it asks for a new code."""
    async with unit_of_work(call.as_device(id), TxMode.WRITE) as uow:
        return await _devices.enroll(uow, id, body)


@router.post("/core/devices/{id}/revoke", operation_id="core_device_revoke")
@hk_route(permission="core.device.manage", tx=TxMode.WRITE)
async def revoke_device(uow: Uow, id: UUID, body: DeviceRevoke) -> DeviceOut:
    """Revoke a device or report it lost. Its sessions and tokens end at once, and it never comes back."""
    close = _devices.mark_lost if body.status == "lost" else _devices.revoke
    return await close(uow, id, body.reason)
