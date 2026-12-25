"""دفتر روزنامه و دفتر کل قانونی: سندها به ترتیب شمارهٔ دائم، سطرها جمع‌شده در هر حساب و هر طرف (۰۳ §۵-۱۱).

جمع بر اساس حساب سندپذیر در پایگاه داده گرفته می‌شود و بردنش به سطل حساب کل با درخت امروز در سرویس است.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final, NamedTuple
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Date,
    Integer,
    RowMapping,
    SmallInteger,
    and_,
    case,
    func,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
)
from sqlalchemy.types import TypeEngine

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.domain.reporting import Sides
from hesabketab.ledger.infra.balances import Selection, among
from hesabketab.ledger.infra.tables_posting import JOURNAL, JOURNAL_LINE

__all__ = ["BookRepository", "EntryPosition", "VoucherPosition"]

_L, _J = JOURNAL_LINE.c, JOURNAL.c
_ONE_DAY: Final = timedelta(days=1)
_LEGACY = func.coalesce(_J.legacy_permanent_no, 2_147_483_647)
_ORDER: Final = (_J.journal_date, _J.class_rank, _LEGACY, _J.reference_no)
_KINDS: Final[tuple[TypeEngine[Any], ...]] = (Date(), SmallInteger(), Integer(), BigInteger())
_IS_CREDIT = case((_L.credit_base > 0, literal_column("1")), else_=literal_column("0")).label("is_credit")
_AMOUNTS = (func.sum(_L.debit_base).label("debit"), func.sum(_L.credit_base).label("credit"))
_HEADER = (
    _J.id,
    _J.journal_date,
    _J.class_rank,
    _LEGACY.label("legacy"),
    _J.reference_no,
    _J.reference_text,
    _J.permanent_no,
    _J.daily_no,
    _J.journal_type,
    _J.status,
    _J.description,
)


class VoucherPosition(NamedTuple):
    """جای سند در دفتر. این ترتیب همان ترتیب شمارهٔ دائم است، پس دفتر عملیاتی و قانونی یک ترتیب دارند."""

    day: date
    class_rank: int
    legacy: int
    reference_no: int

    @classmethod
    def of(cls, row: RowMapping) -> VoucherPosition:
        return cls(row["journal_date"], row["class_rank"], row["legacy"], row["reference_no"])


class EntryPosition(NamedTuple):
    """جای یک قلم دفتر کل درون یک حساب: شمارهٔ دائم سند و طرف آن."""

    day: date
    permanent_no: int
    is_credit: int


def _in_book(sel: Selection, *, legal: bool) -> list[ColumnElement[bool]]:
    """سندهای یک دفتر. باطل‌شده شمارهٔ دائم ندارد و قرینه‌اش هم همین‌طور؛ هیچ‌کدام در هیچ دفتری نیست."""
    return [
        _J.company_id == sel.company_id,
        _J.fiscal_year_id == sel.year_id,
        _J.status == "permanent" if legal else _J.status != "voided",
    ]


class BookRepository:
    async def vouchers(
        self, uow: UnitOfWork, sel: Selection, *, legal: bool, at: VoucherPosition | None, limit: int
    ) -> list[RowMapping]:
        """دست‌بالا `limit` سند پس از `at`.

        نخست روزی پیدا می‌شود که تا آن این تعداد سند هست، تا سندهای یک سال مرتب نشوند.
        """
        first, last = at.day if at else sel.since, sel.to
        wanted = _in_book(sel, legal=legal)
        after = _J.journal_date > at.day if at else _J.journal_date >= first
        edge = (
            select(_J.journal_date)
            .where(*wanted, after, _J.journal_date <= last)
            .order_by(_J.journal_date)
            .offset(limit - 1)
            .limit(1)
        )
        last = await uow.session.scalar(edge) or last
        stmt = select(*_HEADER).where(*wanted, _J.journal_date.between(first, last)).order_by(*_ORDER).limit(limit)
        if at is not None:
            stmt = stmt.where(tuple_(*_ORDER) > tuple_(*(literal(v, kind) for v, kind in zip(at, _KINDS, strict=True))))
        return list((await uow.session.execute(stmt)).mappings())

    async def entries(self, uow: UnitOfWork, journal_ids: Sequence[UUID]) -> list[RowMapping]:
        """جمع هر سند به تفکیک حساب و طرف. سطر بی مبلغ پایه (فقط ارزی) در دفتر ریالی جایی ندارد."""
        if not journal_ids:
            return []
        keys = (_L.journal_id, _L.account_id, _IS_CREDIT)
        stmt = (
            select(*keys, *_AMOUNTS)
            .where(_L.journal_id == among(journal_ids), or_(_L.debit_base > 0, _L.credit_base > 0))
            .group_by(*keys)
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def same_day(self, uow: UnitOfWork, sel: Selection, at: VoucherPosition, *, legal: bool) -> Sides:
        """جمع سندهای همان روز پیش از `at`."""
        stmt = (
            select(
                func.coalesce(func.sum(_J.total_debit_base + _J.memo_debit_base), 0),
                func.coalesce(func.sum(_J.total_credit_base + _J.memo_credit_base), 0),
            )
            .where(*_in_book(sel, legal=legal), _J.journal_date == at.day)
            .where(tuple_(*_ORDER) < tuple_(*(literal(v, kind) for v, kind in zip(at, _KINDS, strict=True))))
        )
        debit, credit = (Decimal(v) for v in (await uow.session.execute(stmt)).one())
        return Sides(debit, credit)

    async def account_entries(
        self, uow: UnitOfWork, sel: Selection, accounts: Sequence[UUID], at: EntryPosition | None, limit: int
    ) -> list[RowMapping]:
        """اقلام دفتر کل یک حساب پس از `at`: هر سند دائم و هر طرف یک قلم."""
        found: list[RowMapping] = []
        first = at.day if at else sel.since
        while len(found) < limit and first <= sel.to:
            # روزی که تا آن دست‌کم این تعداد سطر هست؛ چند سطر یک سند یک قلم می‌شوند، پس شاید باز هم لازم باشد
            edge = await uow.session.scalar(
                select(_L.journal_date)
                .where(*self._lines(sel, accounts), _L.journal_date.between(first, sel.to))
                .order_by(_L.journal_date)
                .offset(limit)
                .limit(1)
            )
            last = edge or sel.to
            keys = (_J.id, _J.journal_date, _J.permanent_no, _J.reference_no, _J.description, _IS_CREDIT)
            stmt = (
                select(*keys, *_AMOUNTS)
                .select_from(JOURNAL_LINE.join(JOURNAL, _joined()))
                .where(*self._lines(sel, accounts), *_in_book(sel, legal=True), _L.journal_date.between(first, last))
                .group_by(*keys)
                .order_by(_J.permanent_no, _IS_CREDIT)
                .limit(limit - len(found))
            )
            if at is not None:
                here = tuple_(_J.permanent_no, _IS_CREDIT.element)
                stmt = stmt.where(here > tuple_(literal(at.permanent_no, Integer()), literal(at.is_credit, Integer())))
            found += (await uow.session.execute(stmt)).mappings()
            first = last + _ONE_DAY
        return found

    async def account_same_day(
        self, uow: UnitOfWork, sel: Selection, accounts: Sequence[UUID], at: EntryPosition
    ) -> Sides:
        """جمع اقلام یک حساب در همان روز پیش از `at`."""
        here = tuple_(_J.permanent_no, _IS_CREDIT.element)
        stmt = (
            select(func.coalesce(func.sum(_L.debit_base), 0), func.coalesce(func.sum(_L.credit_base), 0))
            .select_from(JOURNAL_LINE.join(JOURNAL, _joined()))
            .where(*self._lines(sel, accounts), *_in_book(sel, legal=True), _L.journal_date == at.day)
            .where(here < tuple_(literal(at.permanent_no, Integer()), literal(at.is_credit, Integer())))
        )
        debit, credit = (Decimal(v) for v in (await uow.session.execute(stmt)).one())
        return Sides(debit, credit)

    @staticmethod
    def _lines(sel: Selection, accounts: Sequence[UUID]) -> list[ColumnElement[Any]]:
        return [
            _L.company_id == sel.company_id,
            _L.account_id == among(accounts),
            or_(_L.debit_base > 0, _L.credit_base > 0),
        ]


def _joined() -> ColumnElement[bool]:
    return and_(_J.tenant_id == _L.tenant_id, _J.id == _L.journal_id)
