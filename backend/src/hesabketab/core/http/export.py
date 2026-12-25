"""مسیرهای خروجی کامل (۰۲ §۶). درون‌ریزی مسیر HTTP ندارد؛ فقط `hk hkx import`."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import APIRouter, Request, status
from fastapi.responses import StreamingResponse

from hesabketab.core.api.export import DOWNLOAD, ExportIn, ExportOut, ExportService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.route import Uow, hk_route
from hesabketab.kernel.http.state import request_context

__all__ = ["router"]

router = APIRouter(tags=["core"])
_service = ExportService()
_MEDIA_TYPE = "application/vnd.hesabketab.hkx"


# نام عملیات همان ردیف `core.export.request` در `core.tenant_write_allowlist` است: کسب‌وکار فقط‌خواندنی هم خروجی می‌گیرد
@router.post("/core/exports", operation_id="core_export_request", status_code=status.HTTP_202_ACCEPTED)
@hk_route(permission="core.export.create", tx=TxMode.WRITE, allow_in_read_only_tenant=True)
async def request_export(uow: Uow, body: ExportIn) -> ExportOut:
    """Ask for a package of everything in this business. It is built in the background, is signed and contains no
    passwords, keys or other secrets. One export runs at a time."""
    return await _service.request(uow, body)


@router.get("/core/exports/{id}", operation_id="core_export_get")
@hk_route(permission=DOWNLOAD, tx=TxMode.READ)
async def get_export(uow: Uow, id: UUID) -> ExportOut:
    """One export and its state. The progress is on its background job."""
    return await _service.get(uow, id)


@router.get(
    "/core/exports/{id}/download",
    operation_id="core_export_download",
    response_class=StreamingResponse,
    responses={200: {"content": {_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
)
@hk_route(permission=DOWNLOAD, tx=TxMode.READ)
async def download_export(request: Request, id: UUID) -> StreamingResponse:
    """The signed package. It needs a recent second factor, and each download is recorded. A package that was made with
    secrets for another installation cannot be downloaded here."""
    context = request_context(request)
    async with unit_of_work(context, TxMode.READ) as uow:
        ticket = await _service.open(uow, id)
    content = _service.content(ticket)
    first = await anext(content)  # شیء گم‌شده یا دست‌خورده خطاست، نه یک پروندهٔ خالی موفق
    await _service.record_download(context, ticket)
    headers = {
        "Content-Disposition": f'attachment; filename="{ticket.file_name}"',
        "Content-Length": str(ticket.size),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-store",
        "Accept-Ranges": "none",
    }
    return StreamingResponse(_rest(first, content), media_type=_MEDIA_TYPE, headers=headers)


async def _rest(first: bytes, content: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for chunk in content:
        yield chunk
