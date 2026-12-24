"""کارهای پیوست (۰۲ §۵.۱۱): اسکن ضدویروس پس از بارگذاری، و پاک‌سازی روزانهٔ ذخیره‌ساز.

اسکن هرگز بی‌نتیجه نمی‌ماند: اسکنر خاموش، شیء گم‌شده یا دست‌خورده همه `scan_failed` می‌شوند، نه «سالم». کار روزانه همان‌ها را
دوباره به صف می‌گذارد، پس با راه افتادن اسکنر فایل‌های پیشین هم خودبه‌خود بررسی می‌شوند.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import func

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import AttachmentScanned
from hesabketab.core.api.notifications import NotificationService, Recipient, ResourceRef
from hesabketab.core.domain.attachments import FileDamagedError
from hesabketab.core.infra.attachments import AttachmentRepository, AttachmentRow
from hesabketab.core.infra.attachments_content import ScannerUnavailableError
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobQueue, JobResult, JobSpec, QueueName
from hesabketab.kernel.jobs.schedules import ScheduleService
from hesabketab.kernel.security.keys import KeyManagerError
from hesabketab.kernel.sse import SseEvent, current_sse_hub
from hesabketab.kernel.storage import ObjectStoreError, tenant_key
from hesabketab.kernel.time.clock import SystemClock

__all__ = [
    "ATTACHMENT_CLEANUP",
    "ATTACHMENT_SCAN",
    "SSE_TOPIC",
    "CleanupJob",
    "ScanIn",
    "ScanJob",
    "ask_for_scan",
    "ensure_attachment_schedules",
]

log = structlog.get_logger(__name__)
SSE_TOPIC = "attachment"
_NO_ENGINE = "none"
_ORPHAN_AGE = timedelta(hours=24)  # هیچ تراکنشی تا این مدت باز نمی‌ماند
_RESCAN_AFTER = timedelta(hours=1)
_BATCH = 5_000


class ScanIn(Dto):
    attachment_id: UUID


@dataclass(frozen=True, slots=True)
class _Target:
    tenant_id: UUID
    attachment_id: UUID
    object_key: str
    key_ref: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Finding:
    status: Literal["clean", "infected", "scan_failed"]
    engine: str
    signature_version: str | None = None
    result: str | None = None


class ScanJob:
    """`TwoPhaseJob`: خواندن فایل و گفت‌وگو با اسکنر بیرون از تراکنش است."""

    def __init__(self) -> None:
        self._rows = AttachmentRepository()

    async def prepare(self, uow: UnitOfWork, payload: ScanIn, job: JobContext) -> _Target | None:
        row = await self._rows.get(uow, payload.attachment_id, lock=True)
        if row is None or row.status not in {"uploaded", "scan_failed", "scanning"}:
            return None
        if row.status != "scanning":  # «scanning» یعنی اجرای پیشین همین کار کشته شده است
            await self._rows.update(uow, row.id, {"status": "scanning"})
        return _Target(uow.tenant_id, row.id, row.object_key, row.encryption_key_ref)

    async def call(self, prepared: _Target, job: JobContext) -> _Finding:
        runtime = service_runtime()
        if runtime.scanner is None:
            return _Finding("scan_failed", _NO_ENGINE, result="no_scanner")
        content = _Watched(
            runtime.vault.open(
                prepared.object_key,
                prepared.key_ref,
                tenant_id=prepared.tenant_id,
                attachment_id=prepared.attachment_id,
            )
        )
        try:
            verdict = await runtime.scanner.scan(content.read())
        except ScannerUnavailableError:
            return _Finding("scan_failed", _NO_ENGINE, result="scanner_unavailable")
        except (FileDamagedError, KeyManagerError, ObjectStoreError) as exc:
            log.error("attachment_unreadable", attachment_id=str(prepared.attachment_id), reason=type(exc).__name__)
            return _Finding("scan_failed", _NO_ENGINE, result="unreadable")
        except Exception as exc:  # noqa: BLE001 — خطای پیش‌بینی‌نشدهٔ اسکنر هم «بی جواب» است، نه فایلی که در «scanning» بماند
            log.error("attachment_scan_fault", attachment_id=str(prepared.attachment_id), reason=type(exc).__name__)
            return _Finding("scan_failed", _NO_ENGINE, result="scanner_fault")
        if verdict.status == "clean" and not content.finished:
            return _Finding("scan_failed", verdict.engine, verdict.signature_version, "incomplete")
        return _Finding(verdict.status, verdict.engine, verdict.signature_version, verdict.finding)

    async def finish(
        self, uow: UnitOfWork, payload: ScanIn, prepared: _Target, result: _Finding, job: JobContext
    ) -> JobResult:
        row = await self._rows.get(uow, prepared.attachment_id, lock=True)
        if row is None or row.status != "scanning":
            return {"status": "superseded"}
        await self._rows.update(
            uow,
            row.id,
            {
                "status": result.status,
                "av_engine": result.engine,
                "av_signature_version": result.signature_version,
                "av_result": result.result,
                "scanned_at": func.now(),
            },
        )
        uow.record_event(
            AttachmentScanned(attachment_id=row.id, status=result.status),
            aggregate_type="core.attachment",
            aggregate_id=row.id,
            company_id=row.company_id,
        )
        if row.uploaded_by is not None:
            _announce(uow, row.id, row.uploaded_by)
        if result.status == "infected":
            await self._warn(uow, row)
        return {"status": result.status}

    async def _warn(self, uow: UnitOfWork, row: AttachmentRow) -> None:
        """فرستنده باید فایل سالم بیاورد و مالک باید بداند که فایل آلوده به کسب‌وکار رسیده است."""
        notices = NotificationService()
        about: dict[str, Any] = {
            "category": "core.security",
            "template_code": "core.attachment_infected",
            "params": {"file": row.file_name},
            "resource": ResourceRef("core.attachment", row.id),
            "dedupe_key": f"core.attachment_infected:{row.id}",
        }
        await notices.notify_owners(uow, **about)
        if row.uploaded_by is not None:
            await notices.notify(uow, recipients=[Recipient(user_id=row.uploaded_by)], **about)


class _Watched:
    """اسکنری که فایل را نیمه‌کاره رها کند نباید آن را «سالم» بگوید."""

    def __init__(self, content: AsyncIterator[bytes]) -> None:
        self._content = content
        self.finished = False

    async def read(self) -> AsyncIterator[bytes]:
        async for chunk in self._content:
            yield chunk
        self.finished = True


def _announce(uow: UnitOfWork, attachment_id: UUID, user_id: UUID) -> None:
    """فقط به صفحه‌های باز فرستنده؛ آن‌ها وضعیت تازه را از API می‌خوانند."""
    tenant_id = uow.tenant_id

    async def publish() -> None:
        await current_sse_hub().publish(tenant_id, SSE_TOPIC, SseEvent(key=str(attachment_id), user_id=user_id))

    uow.run_after_commit(publish)


ATTACHMENT_SCAN = JobSpec(kind="core.attachment.scan", queue=QueueName.DEFAULT, payload_model=ScanIn, handler=ScanJob())


async def ask_for_scan(uow: UnitOfWork, attachment_id: UUID) -> None:
    """یک اسکن زنده برای هر پیوست؛ درخواست دوم همان است."""
    await JobQueue().enqueue(
        uow, ATTACHMENT_SCAN, ScanIn(attachment_id=attachment_id), dedupe_key=f"att:{attachment_id}"
    )


# ---------------------------------------------------------------- پاک‌سازی روزانه


class CleanupIn(Dto):
    """بی ورودی."""


@dataclass(frozen=True, slots=True)
class _Plan:
    tenant_id: UUID
    deleted: list[str]


@dataclass(frozen=True, slots=True)
class _Swept:
    old: dict[UUID, str]  # شیءهای کهنه‌تر از یک روز در ماه جاری و ماه پیش


class CleanupJob:
    """شیء بی‌ردیف (فرایندی که میان نوشتن فایل و COMMIT کشته شد) و شیء پیوست حذف‌شده را پاک می‌کند، و پیوست‌های
    بررسی‌نشده را دوباره به صف اسکن می‌دهد."""

    def __init__(self) -> None:
        self._rows = AttachmentRepository()

    async def prepare(self, uow: UnitOfWork, payload: CleanupIn, job: JobContext) -> _Plan | None:
        return _Plan(uow.tenant_id, await self._rows.lately_deleted(uow, timedelta(days=35), _BATCH))

    async def call(self, prepared: _Plan, job: JobContext) -> _Swept:
        store = service_runtime().store()
        for object_key in prepared.deleted:
            await store.delete(object_key)
        now, old = SystemClock().now(), {}
        for prefix in _months(prepared.tenant_id, now):
            async for found in store.listing(prefix):
                name = found.key.rpartition("/")[2]
                if found.modified_at < now - _ORPHAN_AGE and (id_ := _uuid(name)) is not None:
                    old[id_] = found.key
        return _Swept(old)

    async def finish(
        self, uow: UnitOfWork, payload: CleanupIn, prepared: _Plan, result: _Swept, job: JobContext
    ) -> dict[str, Any]:
        ids = list(result.old)
        orphans: list[str] = []
        for start in range(0, len(ids), _BATCH):
            batch = ids[start : start + _BATCH]
            known = await self._rows.known(uow, batch)
            orphans += [result.old[id_] for id_ in batch if id_ not in known]

        async def discard() -> None:
            store = service_runtime().store()
            for object_key in orphans:
                await store.delete(object_key)

        if orphans:
            log.warning("attachment_orphans", tenant_id=str(uow.tenant_id), count=len(orphans))
            uow.run_after_commit(discard)
        waiting = await self._rows.unscanned(uow, _RESCAN_AFTER, _BATCH) if service_runtime().scanner else []
        for attachment_id in waiting:
            await ask_for_scan(uow, attachment_id)
        return {"orphans": len(orphans), "rescans": len(waiting)}


def _months(tenant_id: UUID, now: datetime) -> list[str]:
    """پیشوند ماه جاری و ماه پیش؛ این کار هر روز اجرا می‌شود و کهنه‌تر از آن چیزی نمانده است."""
    this = now.astimezone(UTC).replace(day=1)
    months = (this, this - timedelta(days=1))
    return [tenant_key(tenant_id, f"{month:%Y}", f"{month:%m}") for month in months]


def _uuid(name: str) -> UUID | None:
    try:
        return UUID(name)
    except ValueError:
        return None


ATTACHMENT_CLEANUP = JobSpec(
    kind="core.attachment.cleanup", queue=QueueName.MAINTENANCE, payload_model=CleanupIn, handler=CleanupJob()
)


async def ensure_attachment_schedules(uow: UnitOfWork) -> None:
    """زمان‌بندی سامانه‌ای هر مستأجر. ساخت مستأجر آن را صدا می‌زند؛ تکرارش بی‌اثر است."""
    await ScheduleService().ensure(
        uow, code="core.attachment.cleanup", kind=ATTACHMENT_CLEANUP.kind, cron="40 4 * * *", payload={},
        is_system=True,
    )  # fmt: skip
