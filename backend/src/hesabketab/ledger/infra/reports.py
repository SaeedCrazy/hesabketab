"""خواندنی‌های مشترک همهٔ گزارش‌ها: درخت حساب، تفصیلی، شعبه، سند موقت و نتیجهٔ آخرین راستی‌آزمایی."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import RowMapping, exists, func, literal, or_, select, text

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.domain.reporting import AccountNode, Chart
from hesabketab.ledger.infra.balances import among
from hesabketab.ledger.infra.tables_master import ACCOUNT, DIMENSION_TYPE, DIMENSION_VALUE
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL
from hesabketab.ledger.infra.tables_reporting import INTEGRITY_RUN

__all__ = ["COST_CENTER", "DimensionFamily", "ReportRepository"]

COST_CENTER: Final = "cost_center"
_A, _DT, _DV, _J, _R = ACCOUNT.c, DIMENSION_TYPE.c, DIMENSION_VALUE.c, JOURNAL.c, INTEGRITY_RUN.c
_NOW: Final = text("SELECT now()")


@dataclass(frozen=True, slots=True)
class DimensionFamily:
    """یک تفصیلی با همهٔ آن‌هایی که در آن ادغام شده‌اند؛ گزارش آن تاریخچهٔ هر دو را دارد."""

    slot: str
    members: list[UUID]


class ReportRepository:
    async def now(self, uow: UnitOfWork) -> datetime:
        """لحظهٔ تراکنش. تراکنش گزارش REPEATABLE READ است، پس همهٔ عددهایش مال همین یک لحظه‌اند."""
        found: datetime = (await uow.session.execute(_NOW)).scalar_one()
        return found

    async def chart(self, uow: UnitOfWork, company_id: UUID) -> Chart:
        stmt = select(_A.id, _A.parent_id, _A.level, _A.code, _A.name, _A.kind, _A.account_type, _A.nature, _A.role)
        rows = await uow.session.execute(stmt.where(_A.company_id == company_id))
        return Chart(AccountNode(**row) for row in rows.mappings())

    async def controls(self, uow: UnitOfWork, company_id: UUID) -> list[RowMapping]:
        """حساب‌های کنترلی: ریزشان را ماژول دیگری نگه می‌دارد."""
        stmt = select(_A.id, _A.code, _A.name, _A.subledger_kind).where(
            _A.company_id == company_id, _A.kind == "posting", _A.subledger_kind.is_not(None)
        )
        return list((await uow.session.execute(stmt.order_by(_A.code))).mappings())

    async def dimension_types(self, uow: UnitOfWork) -> dict[UUID, RowMapping]:
        rows = (await uow.session.execute(select(DIMENSION_TYPE).order_by(_DT.slot))).mappings()
        return {row["id"]: row for row in rows}

    async def families(self, uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[UUID, DimensionFamily]:
        """هر مقدار خواسته‌شده با ادغام‌شده‌هایش. مقدار ادغام‌شده همان گزارش مقدار مقصد را می‌گیرد."""
        if not value_ids:
            return {}
        asked = select(_DV.id, _DV.slot, func.coalesce(_DV.merged_into_id, _DV.id).label("target")).where(
            _DV.id == among(value_ids)
        )
        targets = {row.id: row for row in await uow.session.execute(asked)}
        kin = {row.target for row in targets.values()}
        stmt = select(_DV.id, func.coalesce(_DV.merged_into_id, _DV.id).label("target")).where(
            or_(_DV.id == among(kin), _DV.merged_into_id == among(kin))
        )
        members: dict[UUID, list[UUID]] = {}
        for row in await uow.session.execute(stmt):
            members.setdefault(row.target, []).append(row.id)
        return {
            asked_id: DimensionFamily(DIMS[row.slot - 1], sorted(members[row.target]))
            for asked_id, row in targets.items()
        }

    async def values(self, uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        """هر تفصیلی با مقداری که امروز به‌جای آن است: خودش، یا مقصد ادغام."""
        if not value_ids:
            return {}
        target = DIMENSION_VALUE.alias("target")
        stmt = (
            select(_DV.id, target.c.id.label("target_id"), target.c.code, target.c.name, _DT.code.label("type_code"))
            .select_from(
                DIMENSION_VALUE.join(DIMENSION_TYPE, _DT.id == _DV.dimension_type_id).join(
                    target, target.c.id == func.coalesce(_DV.merged_into_id, _DV.id)
                )
            )
            .where(_DV.id == among(value_ids))
        )
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def has_temporary(self, uow: UnitOfWork, company_id: UUID, year_id: UUID, to: date) -> bool:
        """سند موقتی تا این روز هست؟ از ایندکس سندهای موقت."""
        stmt = select(
            exists(
                select(literal(1)).where(
                    _J.company_id == company_id,
                    _J.fiscal_year_id == year_id,
                    _J.status == "temporary",
                    _J.journal_date <= to,
                )
            )
        )
        return bool(await uow.session.scalar(stmt))

    async def last_check(self, uow: UnitOfWork, year_id: UUID, check_code: str) -> RowMapping | None:
        """آخرین نتیجهٔ یک راستی‌آزمایی این سال. اجرایی که خودش شکست خورده (`error`) نتیجه نیست."""
        stmt = (
            select(INTEGRITY_RUN)
            .where(_R.fiscal_year_id == year_id, _R.check_code == check_code, _R.status.in_(("ok", "violation")))
            .order_by(_R.started_at.desc(), _R.id.desc())
            .limit(1)
        )
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def cost_center_slot(self, uow: UnitOfWork) -> str | None:
        """ستونی که مرکز هزینه رویش است؛ دامنهٔ مجوز کاربر مرکز هزینه با همین ستون سنجیده می‌شود."""
        slot: Any = await uow.session.scalar(select(_DT.slot).where(_DT.code == COST_CENTER))
        return DIMS[slot - 1] if slot else None
