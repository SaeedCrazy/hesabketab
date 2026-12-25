"""دسترسی قطعی‌کردن و بستن سال: شمارش موانع، بُرش قطعی و سندهای پایان سال.

شمارش موانع فقط می‌خواند. سندهای پایان سال را پایگاه داده از سطرهای خود دفتر می‌سازد (`year_end_lines`)؛ صدهزار سطر هیچ‌گاه به
برنامه نمی‌آید.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import NoneType
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, Date, RowMapping, Text, Uuid, and_, exists, func, insert, or_, select, update

from hesabketab.core.api import NumberedWrite
from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.tables_closing import FX_REVALUATION_RUN, RECURRING_JOURNAL, YEAR_CLOSE_RUN
from hesabketab.ledger.infra.tables_master import ACCOUNT, FISCAL_YEAR, SUBLEDGER_SOURCE
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL, JOURNAL_DRAFT, JOURNAL_LINE

__all__ = [
    "AccountBalance",
    "ClosingRepository",
    "ControlProblem",
    "Found",
    "RevaluationNeed",
    "YearEndTotals",
    "YearProblem",
]


@dataclass(frozen=True, slots=True)
class Found:
    """چند سند یا پیش‌نویس، با یکی از آن‌ها برای نشان دادن به کاربر."""

    count: int
    id: UUID
    on: date
    text: str


@dataclass(frozen=True, slots=True)
class AccountBalance:
    account_id: UUID
    code: str
    name: str
    role: str | None
    balance: Decimal


@dataclass(frozen=True, slots=True)
class ControlProblem:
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
class RevaluationNeed:
    """یک کلید ارزی که ماندهٔ پایه‌اش با نرخ روز نمی‌خواند."""

    account_id: UUID
    branch_id: UUID | None
    dim1_id: UUID | None
    dim2_id: UUID | None
    dim3_id: UUID | None
    dim4_id: UUID | None
    dim5_id: UUID | None
    dim6_id: UUID | None
    currency: str
    balance_txn: Decimal
    balance_base: Decimal
    rate: Decimal
    target_base: Decimal
    delta_base: Decimal

    @property
    def dims(self) -> tuple[UUID | None, ...]:
        return (self.dim1_id, self.dim2_id, self.dim3_id, self.dim4_id, self.dim5_id, self.dim6_id)


@dataclass(frozen=True, slots=True)
class YearEndTotals:
    """جمع‌های یک سند پایان سال؛ صفر سطر یعنی این مرحله سندی ندارد."""

    line_count: int
    total_debit_base: Decimal
    total_credit_base: Decimal
    memo_debit_base: Decimal
    memo_credit_base: Decimal
    counter_base: Decimal  # بدهکار منهای بستانکار سطر حساب مقابل


@dataclass(frozen=True, slots=True)
class YearProblem:
    problem: str
    account_id: UUID | None
    amount: Decimal | None


FINALIZE_THROUGH = DbFn("ledger.finalize_through", {"p_fiscal_year_id": Uuid(), "p_through": Date()}, returns=int)
FX_PREVIEW = DbFn(
    "ledger.fx_revaluation_preview",
    {"p_company_id": Uuid(), "p_as_of": Date(), "p_rate_type_id": Uuid(), "p_exclude_journal_id": Uuid()},
    returns=RevaluationNeed,
    many=True,
)
CHECK_CONTROL_ACCOUNTS = DbFn(
    "ledger.check_control_accounts", {"p_company_id": Uuid(), "p_as_of": Date()}, returns=ControlProblem, many=True
)
CHECK_YEAR_CLOSE = DbFn("ledger.check_year_close", {"p_fiscal_year_id": Uuid()}, returns=YearProblem, many=True)
_YEAR_END = {"p_run_id": Uuid(), "p_step": Text(), "p_rate_type_id": Uuid(), "p_counter": Text()}
YEAR_END_TOTALS = DbFn("ledger.year_end_totals", _YEAR_END, returns=YearEndTotals)
INSERT_YEAR_END_VOUCHER = DbFn(
    "ledger.insert_year_end_voucher",
    {
        "p_header": Text(),
        "p_run_id": Uuid(),
        "p_rate_type_id": Uuid(),
        "p_counter": Text(),
        "p_reference_no": BigInteger(),
        "p_reference_text": Text(),
        "p_number_issued_id": Uuid(),
    },
    returns=NoneType,
)

_J, _L, _D = JOURNAL.c, JOURNAL_LINE.c, JOURNAL_DRAFT.c
_A, _Y, _R = ACCOUNT.c, FISCAL_YEAR.c, YEAR_CLOSE_RUN.c
_FX, _P = FX_REVALUATION_RUN.c, RECURRING_JOURNAL.c
_BALANCE = func.sum(_L.debit_base - _L.credit_base)
_TXN = func.sum(_L.debit_txn - _L.credit_txn)
_ACCOUNT_OF_LINE = and_(_A.tenant_id == _L.tenant_id, _A.id == _L.account_id)


class ClosingRepository:
    # ------------------------------------------------------------ موانع

    async def drafts(
        self, uow: UnitOfWork, company_id: UUID, first: date, last: date, *, waiting: bool
    ) -> Found | None:
        """پیش‌نویس‌های این بازه: منتظر تأیید (`waiting`) یا هنوز ارسال‌نشده."""
        status = _D.status == "pending_approval" if waiting else _D.status != "pending_approval"
        where = and_(_D.company_id == company_id, _D.journal_date.between(first, last), status)
        stmt = (
            select(func.count().over().label("count"), _D.id, _D.journal_date, _D.description)
            .where(where)
            .order_by(_D.journal_date, _D.id)
            .limit(1)
        )
        return await self._one(uow, stmt)

    async def unreviewed(self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, last: date) -> Found | None:
        stmt = (
            select(func.count().over().label("count"), _J.id, _J.journal_date, _J.reference_text)
            .where(
                _J.company_id == company_id,
                _J.fiscal_year_id == fiscal_year_id,
                _J.status == "temporary",
                _J.journal_date <= last,
                _J.reviewed_at.is_(None),
            )
            .order_by(_J.journal_date, _J.reference_no)
            .limit(1)
        )
        return await self._one(uow, stmt)

    @staticmethod
    async def _one(uow: UnitOfWork, stmt: Any) -> Found | None:
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else Found(*row)

    async def temporary_by_day(
        self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, last: date
    ) -> list[tuple[date, int]]:
        """شمار سندهای موقت هر روز تا `last`، از قدیم به جدید."""
        stmt = (
            select(_J.journal_date, func.count())
            .where(
                _J.company_id == company_id,
                _J.fiscal_year_id == fiscal_year_id,
                _J.status == "temporary",
                _J.journal_date <= last,
            )
            .group_by(_J.journal_date)
            .order_by(_J.journal_date)
        )
        return [(row[0], row[1]) for row in await uow.session.execute(stmt)]

    async def due_reversals(self, uow: UnitOfWork, company_id: UUID, last: date) -> list[RowMapping]:
        """تسعیرهایی که روز برگشتشان تا `last` رسیده و هنوز برنگشته‌اند."""
        stmt = (
            select(_FX.id, _FX.period_id, _FX.as_of_date, _FX.reversal_date)
            .where(
                _FX.company_id == company_id,
                _FX.status == "posted",
                _FX.reversal_journal_id.is_(None),
                _FX.reversal_date <= last,
            )
            .order_by(_FX.reversal_date)
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def due_patterns(self, uow: UnitOfWork, company_id: UUID, last: date) -> tuple[int, str] | None:
        """(شمار، نام یکی) از الگوهای فعالی که موعدشان تا `last` رسیده است."""
        stmt = (
            select(func.count().over(), _P.name)
            .where(_P.company_id == company_id, _P.status == "active", _P.next_run_date <= last)
            .order_by(_P.next_run_date, _P.id)
            .limit(1)
        )
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else (row[0], row[1])

    async def role_balances(
        self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, last: date, roles: Collection[str]
    ) -> list[AccountBalance]:
        """حساب‌های این نقش‌ها که تا `last` مانده دارند."""
        return await self._balances(uow, fiscal_year_id, company_id, last, _A.role.in_(sorted(roles)))

    async def inactive_balances(
        self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, last: date
    ) -> list[AccountBalance]:
        permanent = _A.account_type.not_in(("income", "expense"))
        return await self._balances(uow, fiscal_year_id, company_id, last, and_(_A.is_active.is_(False), permanent))

    @staticmethod
    async def _balances(
        uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, last: date, chosen: Any
    ) -> list[AccountBalance]:
        stmt = (
            select(_A.id, _A.code, _A.name, _A.role, _BALANCE)
            .select_from(ACCOUNT.join(JOURNAL_LINE, _ACCOUNT_OF_LINE))
            .where(
                _A.company_id == company_id,
                chosen,
                _L.company_id == company_id,
                _L.fiscal_year_id == fiscal_year_id,
                _L.journal_date <= last,
                _L.entry_class != "closing",
            )
            .group_by(_A.id, _A.code, _A.name, _A.role)
            .having(_BALANCE != 0)
            .order_by(_A.code)
        )
        return [AccountBalance(*row) for row in await uow.session.execute(stmt)]

    async def opening_balance(self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID, key: str) -> Decimal:
        """ماندهٔ حساب تراز افتتاحیه در سندهای افتتاحیه؛ همان جمعی که نگهبان سال می‌سنجد."""
        cleared = (
            select(_L.account_id)
            .select_from(JOURNAL_LINE.join(ACCOUNT, _ACCOUNT_OF_LINE))
            .where(
                _L.company_id == company_id,
                _L.fiscal_year_id == fiscal_year_id,
                _L.entry_class == "opening",
                or_(_A.role == "OPENING_BALANCE_CLEARING", _L.posting_key == key),
            )
        )
        stmt = select(func.coalesce(_BALANCE, 0)).where(
            _L.company_id == company_id,
            _L.fiscal_year_id == fiscal_year_id,
            _L.entry_class == "opening",
            _L.account_id.in_(cleared),
        )
        return Decimal(await uow.session.scalar(stmt) or 0)

    async def opening_vouchers(self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID) -> list[RowMapping]:
        """سندهای افتتاحیهٔ معتبر سال، به ترتیب شمارهٔ عطف."""
        stmt = (
            select(_J.id, _J.source_module, _J.reference_text, _J.journal_type)
            .where(
                _J.company_id == company_id,
                _J.fiscal_year_id == fiscal_year_id,
                _J.entry_class == "opening",
                _J.status != "voided",
            )
            .order_by(_J.reference_no)
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def result_of(self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID) -> Decimal:
        """سود سال تا این لحظه؛ منفی یعنی زیان. سندهای بستن سال در آن نیست."""
        stmt = (
            select(func.coalesce(func.sum(_L.credit_base - _L.debit_base), 0))
            .select_from(JOURNAL_LINE.join(ACCOUNT, _ACCOUNT_OF_LINE))
            .where(
                _L.company_id == company_id,
                _L.fiscal_year_id == fiscal_year_id,
                _L.entry_class != "closing",
                _A.account_type.in_(("income", "expense")),
            )
        )
        return Decimal(await uow.session.scalar(stmt) or 0)

    async def has_permanent_balance(self, uow: UnitOfWork, fiscal_year_id: UUID, company_id: UUID) -> bool:
        """آیا دست‌کم یک حساب دائمی یا انتظامی مانده‌ای برای سال بعد دارد؟"""
        found = (
            select(_L.account_id)
            .select_from(JOURNAL_LINE.join(ACCOUNT, _ACCOUNT_OF_LINE))
            .where(
                _L.company_id == company_id,
                _L.fiscal_year_id == fiscal_year_id,
                _A.account_type.not_in(("income", "expense")),
            )
            .group_by(_L.account_id, _L.branch_id, *(_L[name] for name in DIMS), _L.currency)
            .having(or_(_BALANCE != 0, _TXN != 0))
        )
        return bool(await uow.session.scalar(select(exists(found))))

    async def control_problems(self, uow: UnitOfWork, company_id: UUID, as_of: date) -> list[ControlProblem]:
        return await call_many(uow, CHECK_CONTROL_ACCOUNTS, p_company_id=company_id, p_as_of=as_of)

    async def subledger_owners(self, uow: UnitOfWork) -> dict[str, str]:
        """نوع زیردفتر ← ماژولی که ریز آن را نگه می‌دارد."""
        stmt = select(SUBLEDGER_SOURCE.c.subledger_kind, SUBLEDGER_SOURCE.c.owner_module)
        return {row[0]: row[1] for row in await uow.session.execute(stmt)}

    async def accounts(self, uow: UnitOfWork, account_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        stmt = select(_A.id, _A.code, _A.name, _A.subledger_kind).where(_A.id.in_(account_ids))
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def revaluation_needs(
        self, uow: UnitOfWork, company_id: UUID, as_of: date, rate_type_id: UUID, *, without: UUID | None = None
    ) -> list[RevaluationNeed]:
        """کلیدهایی که ماندهٔ پایه‌شان با نرخ روز نمی‌خواند؛ `without` سندی است که انگار ثبت نشده."""
        return await call_many(
            uow,
            FX_PREVIEW,
            p_company_id=company_id,
            p_as_of=as_of,
            p_rate_type_id=rate_type_id,
            p_exclude_journal_id=without,
        )

    # ------------------------------------------------------------ قطعی‌کردن

    async def finalize_through(self, uow: UnitOfWork, fiscal_year_id: UUID, through: date) -> int:
        return await call_one(uow, FINALIZE_THROUGH, p_fiscal_year_id=fiscal_year_id, p_through=through)

    # ------------------------------------------------------------ بستن سال

    async def next_year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping | None:
        stmt = select(FISCAL_YEAR).where(_Y.previous_year_id == fiscal_year_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def lock_year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping:
        """قفل کامل سال: منتظر ثبت‌های در جریان می‌ماند و ثبت‌های بعدی پشت آن می‌مانند، پیش از گرفتن شمارهٔ عطف."""
        stmt = select(FISCAL_YEAR).where(_Y.id == fiscal_year_id).with_for_update()
        return (await uow.session.execute(stmt)).mappings().one()

    async def insert_run(self, uow: UnitOfWork, values: Mapping[str, Any]) -> UUID:
        stmt = insert(YEAR_CLOSE_RUN).values(tenant_id=uow.tenant_id, **values).returning(_R.id)
        found: UUID = (await uow.session.execute(stmt)).scalar_one()
        return found

    async def update_run(self, uow: UnitOfWork, run_id: UUID, values: Mapping[str, Any]) -> None:
        await uow.session.execute(update(YEAR_CLOSE_RUN).where(_R.id == run_id).values(**values))

    async def runs(self, uow: UnitOfWork, fiscal_year_id: UUID) -> list[RowMapping]:
        """اجراهای بستن این سال، از تازه به قدیم."""
        stmt = select(YEAR_CLOSE_RUN).where(_R.fiscal_year_id == fiscal_year_id).order_by(_R.started_at.desc(), _R.id)
        return list((await uow.session.execute(stmt)).mappings())

    async def run(self, uow: UnitOfWork, run_id: UUID) -> RowMapping | None:
        return (await uow.session.execute(select(YEAR_CLOSE_RUN).where(_R.id == run_id))).mappings().one_or_none()

    async def year_end_totals(
        self, uow: UnitOfWork, run_id: UUID, step: str, rate_type_id: UUID | None, counter: Mapping[str, Any]
    ) -> YearEndTotals:
        return await call_one(
            uow,
            YEAR_END_TOTALS,
            p_run_id=run_id,
            p_step=step,
            p_rate_type_id=rate_type_id,
            p_counter=_document(counter),
        )

    @staticmethod
    def year_end_write(
        header: Mapping[str, Any], run_id: UUID, rate_type_id: UUID | None, counter: Mapping[str, Any]
    ) -> NumberedWrite:
        """نوشتن سرسند و همهٔ سطرهای یک سند پایان سال، همراه شمارهٔ عطف."""
        return NumberedWrite(
            INSERT_YEAR_END_VOUCHER,
            {
                "p_header": _document(header),
                "p_run_id": run_id,
                "p_rate_type_id": rate_type_id,
                "p_counter": _document(counter),
            },
        )

    async def year_problems(self, uow: UnitOfWork, fiscal_year_id: UUID) -> list[YearProblem]:
        return await call_many(uow, CHECK_YEAR_CLOSE, p_fiscal_year_id=fiscal_year_id)


def _document(value: object) -> str:
    """JSON با مبلغ رشته‌ای؛ عدد اعشاری JSON دقت را از بین می‌برد."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
