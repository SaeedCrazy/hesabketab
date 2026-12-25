"""خروجی اکسل گزارش‌ها: درخواست در پس‌زمینه، فهرست فایل‌های خود کاربر و دانلود (ADR 0022)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import StreamingResponse

from hesabketab.core.api import AttachmentService, DownloadTicket, JobOut, JobService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.kernel.http.state import request_context
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.ledger.api.report_export import ReportExportService, ReportFilesOut
from hesabketab.ledger.api.report_sheets import ReportCode, ReportExportIn
from hesabketab.ledger.infra.balances import REPORT_EXPORT
from hesabketab.ledger.jobs.report_export import XLSX, export_report

__all__ = ["BINARY", "file_response", "router"]

router = APIRouter(tags=["ledger"])
_service = ReportExportService()
_jobs = JobService()
BINARY: dict[int | str, dict[str, Any]] = {200: {"content": {XLSX: {"schema": {"type": "string", "format": "binary"}}}}}


@router.post(
    "/ledger/reports/{report}/export", operation_id="ledger_report_export", status_code=status.HTTP_202_ACCEPTED
)
@hk_route(permission=REPORT_EXPORT, tx=TxMode.WRITE, idempotency=Idem.REQUIRED, rate_class=RateClass.REPORT)
async def request_export(uow: Uow, report: ReportCode, body: ReportExportIn, response: Response) -> JobOut:
    """Make an Excel file of a report in the background. It needs a recent second factor.

    The file has the numbers that you see on the page and nothing of a branch that you do not see. The `result` of the
    job has `file_id`, `file_name`, `size_bytes` and `rows`. The file belongs to you alone and is deleted later.
    """
    job = await _jobs.get(uow, await export_report(uow, report, body))
    response.headers["Location"] = f"/api/v1/core/jobs/{job.id}"
    return job


@router.get("/ledger/reports/exports", operation_id="ledger_report_export_list")
@hk_route(permission=REPORT_EXPORT, tx=TxMode.READ)
async def list_exports(uow: Uow) -> ReportFilesOut:
    """The files that you asked for and that are not deleted yet."""
    return await _service.files(uow)


@router.get(
    "/ledger/reports/exports/{id}/download",
    operation_id="ledger_report_export_download",
    response_class=StreamingResponse,
    responses=BINARY,
)
@hk_route(permission=REPORT_EXPORT, tx=TxMode.READ)
async def download_export(request: Request, id: UUID) -> StreamingResponse:
    """One of your own files. It needs a recent second factor, and each download is recorded."""
    context = request_context(request)
    async with unit_of_work(context, TxMode.READ) as uow:
        ticket = await _service.open(uow, id)
    return await file_response(ticket, lambda: _service.record_download(context, ticket))


async def file_response(ticket: DownloadTicket, record: Callable[[], Awaitable[None]]) -> StreamingResponse:
    """محتوا بیرون از تراکنش. تکهٔ نخست پیش از پاسخ خوانده می‌شود تا شیء گم‌شده یا دست‌خورده خطا باشد، نه فایل خالی؛ ممیزی
    هم پیش از نخستین بایت می‌نشیند. نام فایل را خودمان ساخته‌ایم و همیشه ASCII است."""
    content = AttachmentService.content(ticket)
    first = await anext(content)
    await record()
    headers = {
        "Content-Disposition": f'attachment; filename="{ticket.file_name}"',
        "Content-Length": str(ticket.size),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-store",
        "Accept-Ranges": "none",
    }
    return StreamingResponse(_rest(first, content), media_type=XLSX, headers=headers)


async def _rest(first: bytes, content: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for chunk in content:
        yield chunk
