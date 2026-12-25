"""دسترسی تسعیر: اجراها، ارزهای مانده‌دار و نام آنچه در پیش‌نمایش نشان داده می‌شود."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, Text, and_, cast, func, insert, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.tables_closing import FX_REVALUATION_RUN
from hesabketab.ledger.infra.tables_master import ACCOUNT, DIMENSION_TYPE, DIMENSION_VALUE
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL, JOURNAL_LINE

__all__ = ["FxRevaluationRepository"]

_R = FX_REVALUATION_RUN.c
_L = JOURNAL_LINE.c
_A = ACCOUNT.c


class FxRevaluationRepository:
    async def currencies(self, uow: UnitOfWork, company_id: UUID, fiscal_year_id: UUID, as_of: date) -> list[str]:
        """ارزهای خارجی که تا این روز روی حساب‌های تسعیرپذیر مانده دارند."""
        balances = (
            select(_L.currency)
            .select_from(
                JOURNAL_LINE.join(ACCOUNT, and_(_A.tenant_id == _L.tenant_id, _A.id == _L.account_id)).join(
                    JOURNAL, and_(JOURNAL.c.tenant_id == _L.tenant_id, JOURNAL.c.id == _L.journal_id)
                )
            )
            .where(
                _L.company_id == company_id,
                _L.fiscal_year_id == fiscal_year_id,
                _L.journal_date <= as_of,
                _L.entry_class != "closing",
                _A.revalue_fx,
                _L.currency != JOURNAL.c.base_currency,
            )
            .group_by(_L.currency, _L.account_id, _L.branch_id, *(_L[name] for name in DIMS))
            .having(
                or_(func.sum(_L.debit_txn - _L.credit_txn) != 0, func.sum(_L.debit_base - _L.credit_base) != 0)
            )
            .subquery()
        )
        stmt = select(balances.c.currency).distinct().order_by(balances.c.currency)
        return list(await uow.session.scalars(stmt))

    async def runs(self, uow: UnitOfWork, company_id: UUID, period_id: UUID) -> list[RowMapping]:
        """اجرای برقرار یک دوره، برای خواندن."""
        return list((await uow.session.execute(self._active(company_id, period_id))).mappings())

    @staticmethod
    def _active(company_id: UUID, period_id: UUID) -> Select[Any]:
        return (
            select(FX_REVALUATION_RUN)
            .where(_R.company_id == company_id, _R.period_id == period_id, _R.status == "posted")
            .order_by(_R.id)
        )

    async def active_runs(self, uow: UnitOfWork, company_id: UUID, period_id: UUID) -> list[RowMapping]:
        """همان، با قفل. سرویس در هر دوره یک اجرای برقرار نگه می‌دارد."""
        stmt = self._active(company_id, period_id).with_for_update()
        return list((await uow.session.execute(stmt)).mappings())

    async def due(self, uow: UnitOfWork, company_id: UUID, last: date) -> list[RowMapping]:
        """اجراهایی که روز برگشتشان تا `last` رسیده و برنگشته‌اند، از قدیم به جدید."""
        stmt = (
            select(FX_REVALUATION_RUN)
            .where(
                _R.company_id == company_id,
                _R.status == "posted",
                _R.reversal_journal_id.is_(None),
                _R.reversal_date <= last,
            )
            .order_by(_R.reversal_date, _R.id)
            .with_for_update()
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def companies_due(self, uow: UnitOfWork, last: date) -> list[UUID]:
        stmt = (
            select(_R.company_id)
            .where(_R.status == "posted", _R.reversal_journal_id.is_(None), _R.reversal_date <= last)
            .distinct()
            .order_by(_R.company_id)
        )
        return list(await uow.session.scalars(stmt))

    async def insert(self, uow: UnitOfWork, values: Mapping[str, Any], rates: Mapping[str, Decimal]) -> None:
        """نرخ‌ها عدد JSON هستند ولی از متن دهدهی ساخته می‌شوند، پس هیچ رقمی گم نمی‌شود."""
        text = "{" + ",".join(f"{json.dumps(code)}:{rate:f}" for code, rate in sorted(rates.items())) + "}"
        snapshot = cast(literal(text, Text), JSONB)
        stmt = insert(FX_REVALUATION_RUN).values(tenant_id=uow.tenant_id, rates_snapshot=snapshot, **values)
        await uow.session.execute(stmt)

    async def update(self, uow: UnitOfWork, run_id: UUID, values: Mapping[str, Any]) -> None:
        await uow.session.execute(update(FX_REVALUATION_RUN).where(_R.id == run_id).values(**values))

    async def reference_of(self, uow: UnitOfWork, journal_id: UUID) -> str | None:
        reference: str | None = await uow.session.scalar(
            select(JOURNAL.c.reference_text).where(JOURNAL.c.id == journal_id)
        )
        return reference

    async def accounts(self, uow: UnitOfWork, ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        stmt = select(_A.id, _A.code, _A.name).where(_A.id.in_(ids))
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def dimensions(self, uow: UnitOfWork, ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        """نوع و نام هر مقدار تفصیلی."""
        value, kind = DIMENSION_VALUE.c, DIMENSION_TYPE.c
        stmt = (
            select(value.id, kind.code.label("type_code"), value.code, value.name)
            .select_from(
                DIMENSION_VALUE.join(
                    DIMENSION_TYPE, and_(kind.tenant_id == value.tenant_id, kind.id == value.dimension_type_id)
                )
            )
            .where(value.id.in_(ids))
        )
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}
