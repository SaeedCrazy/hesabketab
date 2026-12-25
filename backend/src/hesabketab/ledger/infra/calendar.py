"""دسترسی به سال و دورهٔ مالی و قفل ماژولی."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.ledger.infra.tables_master import FISCAL_PERIOD, FISCAL_YEAR, PERIOD_MODULE_LOCK, PERIOD_STATUS_EVENT

__all__ = ["CalendarRepository"]

_Y = FISCAL_YEAR.c
_P = FISCAL_PERIOD.c
_L = PERIOD_MODULE_LOCK.c
_E = PERIOD_STATUS_EVENT.c


class CalendarRepository:
    # ------------------------------------------------------------ سال

    def years(self, company_id: UUID) -> Select[Any]:
        return select(FISCAL_YEAR).where(_Y.company_id == company_id)

    async def year(self, uow: UnitOfWork, year_id: UUID) -> RowMapping | None:
        return (await uow.session.execute(select(FISCAL_YEAR).where(_Y.id == year_id))).mappings().one_or_none()

    async def year_of_date(self, uow: UnitOfWork, company_id: UUID, on: date) -> RowMapping | None:
        stmt = self.years(company_id).where(_Y.start_date <= on, _Y.end_date >= on)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def last_year(self, uow: UnitOfWork, company_id: UUID) -> RowMapping | None:
        stmt = self.years(company_id).order_by(_Y.start_date.desc()).limit(1)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def insert_year(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(FISCAL_YEAR).values(tenant_id=uow.tenant_id, **values).returning(FISCAL_YEAR)
        return (await uow.session.execute(stmt)).mappings().one()

    async def update_year(
        self, uow: UnitOfWork, year_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(uow, FISCAL_YEAR, id=year_id, expected_version=expected_version, values=values)

    async def set_year(self, uow: UnitOfWork, year_id: UUID, values: Mapping[str, Any]) -> None:
        await uow.session.execute(update(FISCAL_YEAR).where(_Y.id == year_id).values(**values))

    # ------------------------------------------------------------ دوره

    async def insert_periods(self, uow: UnitOfWork, periods: Sequence[Mapping[str, Any]]) -> None:
        await uow.session.execute(insert(FISCAL_PERIOD), [{"tenant_id": uow.tenant_id} | dict(p) for p in periods])

    async def periods(self, uow: UnitOfWork, year_ids: Collection[UUID]) -> list[RowMapping]:
        stmt = select(FISCAL_PERIOD).where(_P.fiscal_year_id.in_(year_ids)).order_by(_P.start_date)
        return list((await uow.session.execute(stmt)).mappings())

    async def period(self, uow: UnitOfWork, period_id: UUID) -> RowMapping | None:
        return (await uow.session.execute(select(FISCAL_PERIOD).where(_P.id == period_id))).mappings().one_or_none()

    async def set_period_status(
        self, uow: UnitOfWork, period_id: UUID, status: str, reason: str | None, approval_ref: UUID | None
    ) -> RowMapping:
        """نگهبان پایگاه داده برای محدودتر شدن، منتظر ثبت‌های در جریان همین دوره می‌ماند و تاریخچه را خودش می‌نویسد."""
        stmt = (
            update(FISCAL_PERIOD)
            .where(_P.id == period_id)
            .values(status=status, status_reason=reason, status_approval_ref=approval_ref)
            .returning(FISCAL_PERIOD)
        )
        return (await uow.session.execute(stmt)).mappings().one()

    def history(self, period_id: UUID) -> Select[Any]:
        return select(PERIOD_STATUS_EVENT).where(_E.period_id == period_id)

    # ------------------------------------------------------------ قفل ماژولی

    async def module_locks(self, uow: UnitOfWork, period_ids: Collection[UUID]) -> list[RowMapping]:
        stmt = select(PERIOD_MODULE_LOCK).where(_L.period_id.in_(period_ids)).order_by(_L.period_id, _L.module)
        return list((await uow.session.execute(stmt)).mappings())

    async def lock_module(self, uow: UnitOfWork, period_id: UUID, module: str, reason: str) -> bool:
        """False یعنی از پیش قفل بود. تریگر، ردیف دوره را می‌گیرد و منتظر ثبت‌های در جریان همان دوره می‌ماند."""
        stmt = upsert(PERIOD_MODULE_LOCK).values(
            tenant_id=uow.tenant_id,
            period_id=period_id,
            module=module,
            reason=reason,
            locked_by=uow.ctx.principal.user_id,
        )
        done = await uow.session.execute(
            stmt.on_conflict_do_nothing(index_elements=["tenant_id", "period_id", "module"]).returning(_L.module)
        )
        return done.scalar_one_or_none() is not None

    async def unlock_module(self, uow: UnitOfWork, period_id: UUID, module: str) -> bool:
        stmt = delete(PERIOD_MODULE_LOCK).where(_L.period_id == period_id, _L.module == module).returning(_L.module)
        return await uow.session.scalar(stmt) is not None
