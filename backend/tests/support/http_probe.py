"""مسیرهای کاوشگر `hk_route`: هر کدام یک گوشهٔ قرارداد را نشان می‌دهد و رفتارش را آزمون می‌دهد (`Probe`)."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from tests.support.http_sample import PERMISSION, deposit, nothing

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.context import Isolation, TxMode
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.route import Idem, Uow, hk_route

PROBE = "/api/v1/core/probe"
RAW_LIMIT = 6 * 1024 * 1024


class ProbeOut(Dto):
    id: UUID
    pin: int


@dataclass
class Probe:
    calls: int = 0
    act: Callable[[UnitOfWork], Awaitable[None]] = nothing  # کار آزمون درون تراکنش، پس از نوشتن
    status: int | None = None  # وضعیتی که handler در پاسخ تزریقی می‌گذارد
    answer: Any = None  # آنچه مسیر `answer` برمی‌گرداند
    seen: list[Any] = field(default_factory=list)


def probe_router(probe: Probe) -> APIRouter:
    router = APIRouter()

    async def work(uow: UnitOfWork) -> None:
        probe.calls += 1
        await deposit(uow, Decimal(1))
        await probe.act(uow)

    @router.post("/core/probe/status", operation_id="core_probe_create", status_code=201)
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE)
    async def status(uow: Uow, response: Response) -> dict[str, bool]:
        response.headers[f"X-Attempt-{probe.calls + 1}"] = "1"
        if probe.status is not None:
            response.status_code = probe.status
        await work(uow)
        return {"ok": True}

    @router.post("/core/probe/answer", operation_id="core_probe_answer", response_model=None)
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE)
    async def answer(uow: Uow) -> Any:
        await work(uow)
        return probe.answer

    @router.post("/core/probe/invalid", operation_id="core_probe_break")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE)
    async def invalid(uow: Uow) -> ProbeOut:
        return cast("ProbeOut", {"id": str(uuid4()), "pin": "hunter2-is-the-pin"})

    @router.post("/core/probe/own", operation_id="core_probe_own")
    @hk_route(permission=None, tx=TxMode.WRITE)
    async def own(uow: Uow) -> dict[str, bool]:
        probe.calls += 1
        return {"ok": True}

    @router.post("/core/probe/own-keyed", operation_id="core_probe_claim")
    @hk_route(permission=None, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
    async def own_keyed(uow: Uow) -> dict[str, bool]:
        probe.calls += 1
        return {"ok": True}

    @router.post("/core/probe/pin", operation_id="core_probe_pin")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, idempotency=Idem.NONE)
    async def pin(uow: Uow) -> dict[str, bool]:
        probe.calls += 1
        return {"ok": True}

    @router.put("/core/probe/upload/{part}", operation_id="core_probe_upload")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, raw_body=RAW_LIMIT)
    async def upload(part: int, request: Request, uow: Uow) -> dict[str, Any]:
        digest, size = hashlib.sha256(), 0
        async for chunk in request.stream():
            digest.update(chunk)
            size += len(chunk)
        await work(uow)
        return {"part": part, "size": size, "sha256": digest.hexdigest()}

    @router.post("/core/probe/serial", operation_id="core_probe_serial")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, isolation=Isolation.SERIALIZABLE)
    async def serial(uow: Uow) -> dict[str, str]:
        level = str(await uow.session.scalar(text("SHOW transaction_isolation")))
        await work(uow)
        return {"isolation": level}

    # نام این مسیر (همان مسیر درخواست خروجی) در `core.tenant_write_allowlist` هست و نام بعدی نیست
    @router.post("/core/probe/listed", operation_id="core_export_request")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, allow_in_read_only_tenant=True)
    async def listed(uow: Uow) -> dict[str, bool]:
        await work(uow)
        return {"ok": True}

    @router.post("/core/probe/unlisted", operation_id="core_probe_unlisted")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, allow_in_read_only_tenant=True)
    async def unlisted(uow: Uow) -> dict[str, bool]:
        await work(uow)
        return {"ok": True}

    @router.post("/core/probe/once", operation_id="core_probe_once")
    @hk_route(permission=PERMISSION, tx=TxMode.WRITE, isolation=Isolation.SERIALIZABLE, retry_safe=False)
    async def once(uow: Uow) -> dict[str, bool]:
        await work(uow)
        return {"ok": True}

    return router
