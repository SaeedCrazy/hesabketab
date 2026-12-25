"""کار روزانهٔ `core.retention.purge`: پاک‌سازی هر کلاس غیرقانونی با قلاب ماژول‌ها (۰۲ §۵.۱۶؛ INV-RET-02، INV-RET-04).

دادهٔ گذرای سلول (کار، صندوق خروجی، کلید idempotency) را کار سیستمی `core.purge_ephemeral` پاک می‌کند. کلاس قانونی این‌جا
هرگز پاک نمی‌شود؛ آرشیو و حذف سند مالی مسیر جدای خودش را می‌خواهد.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final
from uuid import UUID

import structlog

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.retention_hooks import RetentionHook
from hesabketab.core.infra.export import ExportRepository
from hesabketab.core.infra.export_files import EXPORTS
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.infra.retention import HoldRepository, RetentionRepository
from hesabketab.core.jobs.export import close_abandoned
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.installed import installed_modules
from hesabketab.kernel.jobs import JobContext, JobQueue, JobResult, JobSpec, QueueName
from hesabketab.kernel.jobs.schedules import ScheduleService
from hesabketab.kernel.storage import tenant_key
from hesabketab.kernel.time.clock import SystemClock

__all__ = ["BATCH", "RETENTION_PURGE", "PurgeIn", "PurgeJob", "ensure_retention_schedules"]

log = structlog.get_logger(__name__)

BATCH: Final = 1_000  # ردیف هر کلاس در یک تراکنش؛ توقیف تازه تا پایان همین اندازه منتظر می‌ماند
_CONTINUE: Final = timedelta(seconds=5)
_ORPHAN_AGE: Final = timedelta(hours=24)


class PurgeIn(Dto):
    """بی پارامتر: همهٔ کلاس‌های غیرقانونی."""


class PurgeJob:
    def __init__(self, *, batch: int = BATCH) -> None:
        self._batch = batch
        self._periods = RetentionRepository()
        self._holds = HoldRepository()

    async def __call__(self, uow: UnitOfWork, payload: PurgeIn, job: JobContext) -> JobResult:
        await close_abandoned(uow)
        if await self._holds.lock_for_purge(uow):
            log.info("retention_purge_on_hold", tenant_id=str(uow.tenant_id))
            return {"status": "on_hold"}
        purged: dict[str, int] = {}
        for hook in _hooks():
            for code in sorted(set(hook.classes().values())):
                if await self._periods.legal(uow, code):
                    continue
                cutoff = await self._periods.cutoff(uow, code)
                done = await hook.purge_expired(uow, cls=code, cutoff=cutoff, limit=self._batch)
                purged[f"{hook.module}.{code}"] = done
        if any(done >= self._batch for done in purged.values()):
            again = SystemClock().now() + _CONTINUE
            await JobQueue().enqueue(uow, RETENTION_PURGE, PurgeIn(), run_after=again)
        await self._sweep(uow)
        return {"status": "done", "purged": purged}

    @staticmethod
    async def _sweep(uow: UnitOfWork) -> None:
        """شیء صدوری که کارگرش میان ساخت و ثبت کشته شده است."""
        tenant_id, alive = uow.tenant_id, await ExportRepository().alive(uow)

        async def discard() -> None:
            store, oldest = service_runtime().store(), SystemClock().now() - _ORPHAN_AGE
            async for found in store.listing(tenant_key(tenant_id, EXPORTS)):
                name = found.key.rpartition("/")[2].removesuffix(".hkx")
                if found.modified_at < oldest and _export_id(name) not in alive:
                    await store.delete(found.key)

        uow.run_after_commit(discard)


def _export_id(name: str) -> UUID | None:
    try:
        return UUID(name)
    except ValueError:
        return None


def _hooks() -> list[RetentionHook]:
    modules = installed_modules()
    return [modules.resolve(ref)() for spec in modules for ref in spec.retention]


RETENTION_PURGE = JobSpec(
    kind="core.retention.purge", queue=QueueName.MAINTENANCE, payload_model=PurgeIn, handler=PurgeJob()
)


async def ensure_retention_schedules(uow: UnitOfWork) -> None:
    """زمان‌بندی سامانه‌ای هر مستأجر. ساخت مستأجر آن را صدا می‌زند؛ تکرارش بی‌اثر است."""
    await ScheduleService().ensure(
        uow, code="core.retention.purge", kind=RETENTION_PURGE.kind, cron="20 3 * * *", payload={}, is_system=True
    )
