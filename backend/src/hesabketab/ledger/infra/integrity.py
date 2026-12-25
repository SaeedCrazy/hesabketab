"""بررسی‌های درستی دفتر که در پایگاه داده‌اند، و نتیجهٔ هر اجرا (۰۳ §۵-۱۳؛ INV-LED-32 تا 34).

تابع‌ها فقط مغایرت برمی‌گردانند؛ نتیجهٔ خالی یعنی درست. `verify_balance_buckets` همهٔ سطرهای سال را می‌خواند و روی دفتر
بزرگ چند دقیقه طول می‌کشد، پس فقط در کار شبانه و پس از درون‌ریزی اجرا می‌شود.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Date, RowMapping, Select, Uuid, func, insert, select

from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.tables_master import FISCAL_YEAR, SUBLEDGER_SOURCE
from hesabketab.ledger.infra.tables_reporting import BUCKET, INTEGRITY_RUN

__all__ = ["BucketFault", "ChainFault", "ControlDifference", "IntegrityRepository", "TrialFault", "YearFault"]

_ENDED: Final = ("closed", "locked")
_R, _B, _Y = INTEGRITY_RUN.c, BUCKET.c, FISCAL_YEAR.c


@dataclass(frozen=True, slots=True)
class ControlDifference:
    subledger_kind: str
    account_id: UUID
    dim_value_id: UUID | None
    currency: str | None
    gl_base: Decimal | None
    sub_base: Decimal | None
    gl_txn: Decimal | None
    sub_txn: Decimal | None
    problem: str


@dataclass(frozen=True, slots=True)
class ChainFault:
    permanent_no: int | None
    problem: str


@dataclass(frozen=True, slots=True)
class YearFault:
    problem: str
    account_id: UUID | None
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class TrialFault:
    period_id: UUID | None
    source: str
    total_debit: Decimal
    total_credit: Decimal


@dataclass(frozen=True, slots=True)
class BucketFault:
    period_id: UUID
    account_id: UUID
    entry_class: str
    currency: str
    line_debit: Decimal | None
    bucket_debit: Decimal | None
    line_credit: Decimal | None
    bucket_credit: Decimal | None


_YEAR: Final = {"p_company_id": Uuid(), "p_fiscal_year_id": Uuid()}
CHECK_CONTROL_ACCOUNTS = DbFn(
    "ledger.check_control_accounts", {"p_company_id": Uuid(), "p_as_of": Date()}, returns=ControlDifference, many=True
)
CHECK_TRIAL_BALANCE = DbFn("ledger.check_trial_balance", _YEAR, returns=TrialFault, many=True)
VERIFY_BALANCE_BUCKETS = DbFn("ledger.verify_balance_buckets", _YEAR, returns=BucketFault, many=True)
VERIFY_PERMANENT_CHAIN = DbFn(
    "ledger.verify_permanent_chain", {"p_fiscal_year_id": Uuid()}, returns=ChainFault, many=True
)
CHECK_YEAR_CLOSE = DbFn("ledger.check_year_close", {"p_fiscal_year_id": Uuid()}, returns=YearFault, many=True)
COMPACT_BALANCE_BUCKETS = DbFn(
    "ledger.compact_balance_buckets", {"p_company_id": Uuid(), "p_period_id": Uuid()}, returns=int
)
REBUILD_BALANCE_BUCKETS = DbFn("ledger.rebuild_balance_buckets", _YEAR, returns=int)


class IntegrityRepository:
    # ------------------------------------------------------------ بررسی‌ها

    async def trial_balance(self, uow: UnitOfWork, company_id: UUID, year_id: UUID) -> list[TrialFault]:
        return await call_many(uow, CHECK_TRIAL_BALANCE, p_company_id=company_id, p_fiscal_year_id=year_id)

    async def buckets(self, uow: UnitOfWork, company_id: UUID, year_id: UUID) -> list[BucketFault]:
        return await call_many(uow, VERIFY_BALANCE_BUCKETS, p_company_id=company_id, p_fiscal_year_id=year_id)

    async def chain(self, uow: UnitOfWork, year_id: UUID) -> list[ChainFault]:
        return await call_many(uow, VERIFY_PERMANENT_CHAIN, p_fiscal_year_id=year_id)

    async def year_close(self, uow: UnitOfWork, year_id: UUID) -> list[YearFault]:
        return await call_many(uow, CHECK_YEAR_CLOSE, p_fiscal_year_id=year_id)

    async def control_accounts(self, uow: UnitOfWork, company_id: UUID, as_of: date) -> list[ControlDifference]:
        return await call_many(uow, CHECK_CONTROL_ACCOUNTS, p_company_id=company_id, p_as_of=as_of)

    async def subledger_owners(self, uow: UnitOfWork) -> dict[str, str]:
        """نوع زیردفتر ← ماژولی که ریز آن را نگه می‌دارد."""
        source = SUBLEDGER_SOURCE.c
        rows = await uow.session.execute(select(source.subledger_kind, source.owner_module))
        return {row[0]: row[1] for row in rows}

    # ------------------------------------------------------------ نتیجهٔ اجرا

    def runs(self, company_id: UUID) -> Select[Any]:
        return select(INTEGRITY_RUN).where(_R.company_id == company_id)

    async def add_run(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        """نتیجه فقط افزوده می‌شود؛ نه عوض می‌شود و نه پاک."""
        stmt = insert(INTEGRITY_RUN).values(tenant_id=uow.tenant_id, **values).returning(INTEGRITY_RUN)
        return (await uow.session.execute(stmt)).mappings().one()

    async def last_run(self, uow: UnitOfWork, company_id: UUID, year_id: UUID, check_code: str) -> RowMapping | None:
        stmt = (
            self.runs(company_id)
            .where(_R.fiscal_year_id == year_id, _R.check_code == check_code)
            .order_by(_R.started_at.desc(), _R.id.desc())
            .limit(1)
        )
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    # ------------------------------------------------------------ سطل‌ها

    async def loose_periods(self, uow: UnitOfWork, *, above: int) -> list[RowMapping]:
        """دوره‌هایی که بیش از `above` ردیف فشرده‌نشده دارند؛ پرتعدادترین اول."""
        loose = func.count().label("loose")
        stmt = (
            select(_B.company_id, _B.period_id, loose)
            .where(_B.is_compacted.is_(False))
            .group_by(_B.company_id, _B.period_id)
            .having(func.count() > above)
            .order_by(loose.desc(), _B.period_id)
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def compact(self, uow: UnitOfWork, company_id: UUID, period_id: UUID) -> int:
        """ردیف‌های یک دوره در یک دستور جمع می‌شوند. سندی که هم‌زمان ثبت می‌شود ردیف تازهٔ خودش را دارد و گم نمی‌شود."""
        return await call_one(uow, COMPACT_BALANCE_BUCKETS, p_company_id=company_id, p_period_id=period_id)

    async def rebuild(self, uow: UnitOfWork, company_id: UUID, year_id: UUID) -> int:
        """سطل‌های یک سال از نو از روی سطرهای سند."""
        return await call_one(uow, REBUILD_BALANCE_BUCKETS, p_company_id=company_id, p_fiscal_year_id=year_id)

    async def years(self, uow: UnitOfWork, company_ids: Collection[UUID] | None = None) -> list[RowMapping]:
        """سال‌هایی که هر شب بررسی می‌شوند: سال باز، سال در حال بستن و آخرین سال بسته‌شدهٔ هر شرکت."""
        closed = (
            select(_Y.id)
            .distinct(_Y.company_id)
            .where(_Y.status.in_(_ENDED))
            .order_by(_Y.company_id, _Y.end_date.desc())
            .scalar_subquery()
        )
        stmt = select(FISCAL_YEAR).where(_Y.status.not_in(_ENDED) | _Y.id.in_(closed))
        if company_ids is not None:
            stmt = stmt.where(_Y.company_id.in_(company_ids))
        return list((await uow.session.execute(stmt.order_by(_Y.company_id, _Y.start_date))).mappings())
