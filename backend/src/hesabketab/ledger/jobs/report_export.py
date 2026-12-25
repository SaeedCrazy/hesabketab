"""کار `ledger.report.export`: ساخت فایل اکسل یک گزارش.

گزارش در یک تراکنش REPORT با دسترسی خود درخواست‌دهنده و تکه به تکه خوانده می‌شود و هم‌زمان در فایل می‌نشیند؛ هیچ‌وقت همهٔ
آن در حافظه نیست. خواندن و نوشتن دو وظیفهٔ جدا با یک صف کوتاه‌اند: خبر پیشرفت تراکنش خودش را می‌خواهد و هر وظیفه یک تراکنش
دارد.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import IO, Final
from uuid import UUID

from hesabketab.core.api import AttachmentService, OwnerRef, require_live_actor
from hesabketab.kernel.context import Isolation, TenantRef, TxMode
from hesabketab.kernel.db.audit import AuditEntry
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobFailed, JobQueue, JobResult, JobSpec, QueueName, Retryable
from hesabketab.ledger.api.report_export import FILE_OWNER, FILE_PURPOSE, ReportExportOrder, ReportExportService
from hesabketab.ledger.api.report_sheets import ReportCode, ReportExportIn, SheetHead, SheetPart, sheet_of
from hesabketab.ledger.domain.report_texts import sheet_day
from hesabketab.ledger.infra.sheet_writer import SheetFullError, SheetWriter

__all__ = ["REPORT_EXPORT_JOB", "ReportExportJob", "export_report"]

XLSX: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_BLOCK: Final = 1 << 20
_PAUSED: Final = timedelta(hours=1)
_WAITING_PARTS: Final = 2  # تکه‌هایی که خوانده شده و هنوز نوشته نشده؛ بیشتر از این، خواننده صبر می‌کند
_files = AttachmentService()
_service = ReportExportService()


@dataclass(frozen=True, slots=True)
class _Prepared:
    order: ReportExportOrder
    tenant: TenantRef
    request_id: str
    size_limit: int


@dataclass(frozen=True, slots=True)
class _Built:
    file: IO[bytes]  # بی نام روی دیسک: با بسته شدن یا مرگ فرایند از میان می‌رود
    rows: int


class ReportExportJob:
    async def prepare(self, uow: UnitOfWork, payload: ReportExportOrder, job: JobContext) -> _Prepared:
        tenant = uow.ctx.tenant
        assert tenant is not None  # noqa: S101 — کار همیشه مستأجر دارد
        if not tenant.status.writable:  # فایل جایی برای نشستن ندارد؛ کار تا باز شدن دوبارهٔ کسب‌وکار می‌ماند
            raise Retryable(ErrorCode.TENANT_READ_ONLY.value, after=_PAUSED, counted=False)
        limit = await _files.size_limit(uow, payload.choices.company_id)
        return _Prepared(payload, tenant, uow.ctx.request_id, limit)

    async def call(self, prepared: _Prepared, job: JobContext) -> _Built:
        parts: asyncio.Queue[SheetPart | Exception | None] = asyncio.Queue(_WAITING_PARTS)
        reader = asyncio.create_task(_read(prepared, parts))
        file = tempfile.TemporaryFile()  # noqa: SIM115 — تا `finish` باز می‌ماند
        try:
            rows = await _write(file, parts, prepared.size_limit, job)
        except ProblemError as exc:
            file.close()
            if CATALOG[exc.code].retryable:
                raise
            params = {name: str(value) for name, value in exc.params.items()}
            raise JobFailed(exc.code.value, params) from exc
        except BaseException:
            file.close()
            raise
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        return _Built(file, rows)

    async def finish(
        self, uow: UnitOfWork, payload: ReportExportOrder, prepared: _Prepared, result: _Built, job: JobContext
    ) -> JobResult:
        choices = payload.choices
        assert choices.from_date is not None and choices.to_date is not None  # noqa: S101, PT018 — درخواست آن را ثابت کرد
        span = f"{sheet_day(choices.from_date)}-{sheet_day(choices.to_date)}".replace("/", "")
        result.file.seek(0)  # تراکنشی که تکرار می‌شود از نو می‌خواند
        stored = await _files.upload(
            uow,
            stream=blocks(result.file),
            file_name=f"{payload.report}-{span}.xlsx",
            declared_type=XLSX,
            company_id=choices.company_id,
            purpose=FILE_PURPOSE,
        )
        await _files.link(uow, stored.id, OwnerRef(FILE_OWNER, payload.requester.user_id), role="export")
        uow.record_audit(
            AuditEntry(
                action="ledger.report.exported",
                resource_type="core.attachment",
                resource_id=stored.id,
                company_id=choices.company_id,
                details={
                    "report": payload.report,
                    "requested_by": str(payload.requester.user_id),
                    "rows": result.rows,
                    "size": stored.size_bytes,
                },
            )
        )

        async def close() -> None:
            result.file.close()

        uow.run_after_commit(close)
        return {
            "file_id": str(stored.id),
            "file_name": stored.file_name,
            "size_bytes": stored.size_bytes,
            "rows": result.rows,
        }


async def _read(prepared: _Prepared, parts: asyncio.Queue[SheetPart | Exception | None]) -> None:
    """خوانندهٔ گزارش در تراکنش خودش. خطایش هم از صف می‌گذرد تا نویسنده منتظر تکه‌ای نماند که نمی‌آید."""
    order = prepared.order
    context = order.requester.context(prepared.tenant, prepared.request_id)
    try:
        async with unit_of_work(context, TxMode.REPORT, isolation=Isolation.REPEATABLE_READ) as uow:
            await require_live_actor(uow)
            async for part in sheet_of(uow, order.report, order.choices):
                await parts.put(part)
    except Exception as exc:  # noqa: BLE001 — در `_write` دوباره پرتاب می‌شود
        await parts.put(exc)
    else:
        await parts.put(None)


async def _write(
    file: IO[bytes], parts: asyncio.Queue[SheetPart | Exception | None], limit: int, job: JobContext
) -> int:
    writer: SheetWriter | None = None
    try:
        while (part := await parts.get()) is not None:
            if isinstance(part, Exception):
                raise part
            if isinstance(part, SheetHead):
                writer = await asyncio.to_thread(_open, file, part)
                continue
            assert writer is not None  # noqa: S101 — سر برگه همیشه نخستین تکه است
            await asyncio.to_thread(writer.add, part.rows, bold=part.bold)
            if file.tell() > limit:
                raise _too_large(limit)
            if part.done is not None:
                await job.report(*part.done)
        assert writer is not None  # noqa: S101
        await asyncio.to_thread(writer.close)
    except SheetFullError as exc:
        raise ProblemError(ErrorCode.LEDGER_REPORT_TOO_MANY_ROWS) from exc
    if file.tell() > limit:
        raise _too_large(limit)
    return writer.count


def _open(file: IO[bytes], head: SheetHead) -> SheetWriter:
    writer = SheetWriter(file, title=head.title, widths=head.widths, frozen=len(head.notes) + 2)
    writer.add([*head.notes, []])
    writer.add([head.columns], bold=True)
    return writer


def _too_large(limit: int) -> ProblemError:
    return ProblemError(ErrorCode.LEDGER_REPORT_FILE_TOO_LARGE, params={"limit": f"{limit >> 20} MiB"})


async def blocks(file: IO[bytes]) -> AsyncIterator[bytes]:
    while block := await asyncio.to_thread(file.read, _BLOCK):
        yield block


REPORT_EXPORT_JOB = JobSpec(
    kind="ledger.report.export",
    queue=QueueName.REPORT,
    payload_model=ReportExportOrder,
    handler=ReportExportJob(),
    max_attempts=4,
    read_only_tenant="read",
    statement_timeout=timedelta(minutes=2),
)


async def export_report(uow: UnitOfWork, report: ReportCode, body: ReportExportIn) -> UUID:
    """شناسهٔ کار ساخت فایل. هر درخواست یک فایل است؛ تکرار با همان کلید idempotency فایل دوم نمی‌سازد."""
    order = await _service.request(uow, report, body)
    job_id = await JobQueue().enqueue(uow, REPORT_EXPORT_JOB, order)
    assert job_id is not None  # noqa: S101 — بی dedupe_key همیشه ساخته می‌شود
    return job_id
