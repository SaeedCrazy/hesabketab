"""دسترسی به دادهٔ ناحیهٔ کار، و درگاه‌هایی که زمان اجرای کار از core می‌خواهد."""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, case, func, insert, literal, null, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.core.infra.tables_jobs import EVENT_SUBSCRIBER, JOB, JOB_SCHEDULE, TENANT
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs.registry import JobRegistry
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.sse import SseEvent, current_sse_hub

__all__ = ["JobRepository", "ScheduleRepository", "TenantReader", "announce_job", "installed_job_kinds"]


class TenantReader:
    """درگاه `tenant_directory` هسته، روی اتصال `hk_dispatcher`."""

    async def find(self, conn: AsyncConnection, tenant_id: UUID, *, cell_id: str) -> TenantRef | None:
        stmt = select(TENANT.c.id, TENANT.c.slug, TENANT.c.status).where(TENANT.c.id == tenant_id)
        row = (await conn.execute(stmt)).one_or_none()
        return TenantRef(row.id, row.slug, cell_id, TenantStatus(row.status)) if row is not None else None

    async def delivery_limits(self, conn: AsyncConnection) -> Mapping[str, int]:
        rows = await conn.execute(select(EVENT_SUBSCRIBER.c.subscriber, EVENT_SUBSCRIBER.c.max_attempts))
        return {row.subscriber: row.max_attempts for row in rows}


def installed_job_kinds() -> JobRegistry:
    """درگاه `job_kinds`: همهٔ کارهایی که worker همین نسخه اجرا می‌کند.

    شناسنامهٔ ماژول‌ها را ریشهٔ ترکیب می‌شناسد و core نباید به آن یال import داشته باشد؛ پس مثل خود ریشهٔ ترکیب، پویا
    بار می‌شود.
    """
    registry = importlib.import_module("hesabketab.registry")
    modules = [s for s in registry.load_specs() if s.plane is Plane.DATA and Role.WORKER in s.enabled_in_roles]
    return JobRegistry.from_modules(modules, registry.resolve_ref)


def announce_job(uow: UnitOfWork, job_id: UUID, creator: UUID | None) -> None:
    """پس از COMMIT به سازندهٔ کار می‌گوید وضعیت آن عوض شده است؛ کار زمان‌بندی‌شده و سیستمی شنونده ندارد."""
    if creator is None:
        return
    tenant_id = uow.tenant_id

    async def publish() -> None:
        await current_sse_hub().publish(tenant_id, "jobs", SseEvent(key=str(job_id), user_id=creator))

    uow.run_after_commit(publish)


# کار منتظر در مستأجر غیرفعال برداشته نمی‌شود؛ کاربر دلیلش را می‌بیند
_BLOCKED = case(
    (
        JOB.c.status == "queued",
        select(literal("tenant_").concat(TENANT.c.status))
        .where(TENANT.c.id == JOB.c.tenant_id, ~func.core.tenant_executor_allowed("job", JOB.c.kind, TENANT.c.status))
        .scalar_subquery(),
    ),
    else_=null(),
).label("blocked_reason")
_JOB_VIEW = (
    JOB.c.id,
    JOB.c.kind,
    JOB.c.queue,
    JOB.c.status,
    JOB.c.attempts,
    JOB.c.max_attempts,
    JOB.c.run_after,
    JOB.c.created_at,
    JOB.c.started_at,
    JOB.c.finished_at,
    JOB.c.created_by,
    JOB.c.schedule_id,
    JOB.c.last_error,
    JOB.c.result,
    JOB.c.progress,
    _BLOCKED,
)


class JobRepository:
    def select_visible(self, owner: UUID | None) -> Select[Any]:
        """`owner` کارهای همان کاربر است؛ None یعنی همهٔ کارهای مستأجر."""
        stmt = select(*_JOB_VIEW)
        return stmt if owner is None else stmt.where(JOB.c.created_by == owner)

    async def get(self, uow: UnitOfWork, job_id: UUID, owner: UUID | None) -> RowMapping | None:
        stmt = self.select_visible(owner).where(JOB.c.id == job_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def cancel(self, uow: UnitOfWork, job_id: UUID) -> bool:
        """کار در حال اجرا لغو نمی‌شود: handler آن شاید همین حالا اثرش را ثبت می‌کند."""
        stmt = (
            update(JOB)
            .where(JOB.c.id == job_id, JOB.c.status.in_(("queued", "failed", "dead")))
            .values(status="cancelled", finished_at=func.now())
            .returning(JOB.c.id)
        )
        return await uow.session.scalar(stmt) is not None

    async def requeue(self, uow: UnitOfWork, job_id: UUID) -> bool:
        stmt = (
            update(JOB)
            .where(JOB.c.id == job_id, JOB.c.status.in_(("failed", "dead")))
            .values(status="queued", attempts=0, run_after=func.now(), finished_at=None, progress=null())
            .returning(JOB.c.id)
        )
        return await uow.session.scalar(stmt) is not None

    async def creator(self, uow: UnitOfWork, job_id: UUID) -> UUID | None:
        creator: UUID | None = await uow.session.scalar(select(JOB.c.created_by).where(JOB.c.id == job_id))
        return creator


class ScheduleRepository:
    """زمان‌بندی‌های غیرسیستمی. زمان‌بندی سامانه این‌جا دیده نمی‌شود."""

    def select(self) -> Select[Any]:
        return select(JOB_SCHEDULE).where(~JOB_SCHEDULE.c.is_system)

    async def now(self, uow: UnitOfWork) -> datetime:
        """ساعت پایگاه داده؛ همان ساعتی که زمان‌بند با آن می‌سنجد."""
        moment: datetime | None = await uow.session.scalar(select(func.now()))
        if moment is None:
            raise RuntimeError("SELECT now() returned no row")
        return moment

    async def get_for_update(self, uow: UnitOfWork, schedule_id: UUID) -> RowMapping | None:
        stmt = self.select().where(JOB_SCHEDULE.c.id == schedule_id).with_for_update()
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def count_enabled(self, uow: UnitOfWork, *, besides: UUID | None = None) -> int:
        """شمار زمان‌بندی‌های روشن؛ قفل تا پایان تراکنش، دو ساختن هم‌زمان را پشت هم می‌کند تا هر دو از سقف نگذرند."""
        key = func.hashtextextended(f"core.schedule:{uow.tenant_id}", 0)
        await uow.session.execute(select(func.pg_advisory_xact_lock(key)))
        stmt = select(func.count()).where(~JOB_SCHEDULE.c.is_system, JOB_SCHEDULE.c.is_enabled)
        if besides is not None:
            stmt = stmt.where(JOB_SCHEDULE.c.id != besides)
        return int(await uow.session.scalar(stmt) or 0)

    async def insert(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = (
            insert(JOB_SCHEDULE)
            .values(tenant_id=uow.tenant_id, is_system=False, created_by=uow.ctx.principal.user_id, **values)
            .returning(*JOB_SCHEDULE.c)
        )
        return (await uow.session.execute(stmt)).mappings().one()
