"""کار `ledger.journal.import_drafts`: خواندن فایل بیرون از تراکنش، و ساخت همهٔ پیش‌نویس‌ها همراه پایان کار.

تجزیهٔ فایل در فرایند جدا با سقف حافظه و پردازنده است (`infra/spreadsheet.py`).

فایل نادرست شکست کار نیست: کار با نتیجهٔ `rejected` و فهرست ایرادها تمام می‌شود. تلاش دوباره فقط برای خطای مخزن فایل و
پایگاه داده است، و چون پیش‌نویس‌ها با خود پایان کار ثبت می‌شوند، هیچ‌گاه دو بار ساخته نمی‌شوند.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from hesabketab.core.api import AttachmentService
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobQueue, JobResult, JobSpec, QueueName
from hesabketab.ledger.api.journal_import import DraftImportService, ImportDraftsIn, ImportRequest
from hesabketab.ledger.domain.journal_import import Columns, Faults, ImportedVoucher, SheetReader, read_columns
from hesabketab.ledger.infra.spreadsheet import MAX_FILE, read_sheet

__all__ = ["IMPORT_DRAFTS", "ImportDraftsJob", "import_drafts"]

_service = DraftImportService()


@dataclass(frozen=True, slots=True)
class _Prepared:
    request: ImportRequest
    dimension_names: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Parsed:
    columns: Columns | None
    vouchers: Sequence[ImportedVoucher]
    faults: Faults


class ImportDraftsJob:
    async def prepare(self, uow: UnitOfWork, payload: ImportRequest, job: JobContext) -> _Prepared:
        return _Prepared(payload, await _service.dimension_names(uow))

    async def call(self, prepared: _Prepared, job: JobContext) -> _Parsed:
        faults = Faults()
        try:
            sheet = await read_sheet(await self._content(prepared.request, job.tenant_id))
        except ProblemError as exc:
            if exc.code not in {ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE}:
                raise
            faults.add(None, None, exc.code, **exc.params)
            return _Parsed(None, (), faults)
        if sheet.head is None or not sheet.total:
            faults.add(None, None, ErrorCode.LEDGER_IMPORT_NO_ROWS)
            return _Parsed(None, (), faults)
        columns = read_columns(*sheet.head, prepared.dimension_names, faults)
        if faults.count:  # با ستون نادرست، ایراد ردیف‌ها معنی ندارد
            return _Parsed(columns, (), faults)
        reader, chunks = SheetReader(columns, faults), sheet.chunks()
        # باز کردن هر تکه و خواندن خانه‌هایش هر دو کار پردازنده است و در نخ جدا می‌ماند
        while (rows := await asyncio.to_thread(next, chunks, None)) is not None:
            await asyncio.to_thread(reader.read, rows)
            await job.report(reader.rows, sheet.total)
        return _Parsed(columns, tuple(reader.vouchers.values()), faults)

    async def finish(
        self, uow: UnitOfWork, payload: ImportRequest, prepared: _Prepared, result: _Parsed, job: JobContext
    ) -> JobResult:
        stored = await _service.store(uow, payload, result.columns, result.vouchers, result.faults)
        return stored.model_dump(mode="json")

    @staticmethod
    async def _content(request: ImportRequest, tenant_id: UUID) -> bytes:
        content = bytearray()
        async for chunk in AttachmentService.content(request.file.ticket(tenant_id)):
            content += chunk
            if len(content) > MAX_FILE:
                raise ProblemError(ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, params={"limit": f"{MAX_FILE >> 20} MiB"})
        return bytes(content)


IMPORT_DRAFTS = JobSpec(
    kind="ledger.journal.import_drafts",
    queue=QueueName.HEAVY,
    payload_model=ImportRequest,
    handler=ImportDraftsJob(),
    max_attempts=5,
    statement_timeout=timedelta(minutes=2),
)


async def import_drafts(uow: UnitOfWork, cmd: ImportDraftsIn) -> UUID:
    """شناسهٔ کار پس‌زمینه. مجوز و فایل همین حالا سنجیده می‌شود؛ یک فایل هم‌زمان دو بار وارد نمی‌شود."""
    request = await _service.accept(uow, cmd)
    job_id = await JobQueue().enqueue(
        uow, IMPORT_DRAFTS, request, dedupe_key=f"attachment:{cmd.attachment_id}", concurrency_key=str(cmd.company_id)
    )
    if job_id is None:
        raise ProblemError(ErrorCode.JOB_ALREADY_QUEUED)
    return job_id
