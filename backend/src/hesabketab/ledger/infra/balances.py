"""گردش حساب‌ها در یک بازه از یک سال مالی: سطل‌های مانده برای دوره‌های کامل و سطر سند برای دورهٔ نیمه (۰۳ §۵-۴).

`ledger.trial_balance` همین کار را برای کل شرکت می‌کند. این‌جا همان عدد با صافی شعبه، بُعد، ارز و دامنهٔ کاربر هم می‌آید و
برای بازه‌ای که از وسط دوره شروع می‌شود، سطرهای هر حساب را از ایندکس خودش می‌خواند (ADR 0022).
`tests/property/ledger/test_trial_balance.py` این دو و جمع مستقیم سطرها را با هم برابر می‌گیرد.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Date,
    RowMapping,
    Select,
    Uuid,
    and_,
    any_,
    bindparam,
    false,
    func,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import TypeEngine

from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.domain.reporting import ZERO, Sides, Turnover
from hesabketab.ledger.infra.tables_master import ACCOUNT
from hesabketab.ledger.infra.tables_posting import JOURNAL, JOURNAL_LINE
from hesabketab.ledger.infra.tables_reporting import BUCKET

__all__ = [
    "REPORT_EXPORT",
    "REPORT_READ",
    "Movement",
    "Selection",
    "among",
    "bounds",
    "in_reach",
    "movements",
    "narrowed",
]

REPORT_READ: Final = "ledger.report.read"
REPORT_EXPORT: Final = "ledger.report.export"
_ONE_DAY = timedelta(days=1)
_SIDES = ("debit", "credit")
_SUMS = tuple(f"{part}_{unit}_{side}" for unit in ("base", "txn") for part in ("before", "during") for side in _SIDES)


@dataclass(frozen=True, slots=True)
class Selection:
    """آنچه یک گزارش می‌شمارد. `to` پیش از این با `finalized_through` بریده شده و می‌تواند پیش از `since` باشد."""

    company_id: UUID
    year_id: UUID
    year_start: date
    since: date
    to: date
    include_closing: bool = False
    include_voided: bool = False
    opening_first: bool = True  # سند افتتاحیه ماندهٔ ابتداست، نه گردش نخستین روز
    accounts: Sequence[UUID] | None = None
    dims: Mapping[str, Sequence[UUID]] = field(default_factory=dict)  # ستون بُعد ← خود مقدار و ادغام‌شده‌هایش
    branches: Sequence[UUID] | None = None
    currency: str | None = None
    cost_center: str | None = None  # ستونی که دامنهٔ مرکز هزینهٔ کاربر رویش است
    from_lines: bool = False  # سطل‌ها نادرست‌اند؛ همه‌چیز از سطر سند
    permissions: tuple[str, ...] = (REPORT_READ,)  # فایل خروجی فقط چیزی را دارد که هر دو مجوز می‌دهند
    everyone: bool = False  # بی دامنهٔ کاربر: فراخوان مجوز خودش را سنجیده و عدد کل شرکت را می‌خواهد

    @property
    def before(self) -> tuple[date, date]:
        return self.year_start, min(self.to, self.since - _ONE_DAY)

    @property
    def during(self) -> tuple[date, date]:
        return self.since, self.to


@dataclass(frozen=True, slots=True)
class Movement:
    """گردش یک حساب و، اگر خواسته شده، یک مقدار از هر ستون تفکیک. `txn` به ارز خود سطرهاست."""

    account_id: UUID
    by: tuple[Any, ...]
    base: Turnover
    txn: Turnover


def among(values: Collection[Any], kind: TypeEngine[Any] | None = None) -> ColumnElement[Any]:
    """`= ANY(آرایه)` با یک پارامتر؛ هزار حساب، هزار پارامتر نیست."""
    return any_(bindparam(None, list(values), type_=ARRAY(kind or Uuid()), unique=True))


def _tally(debit: ColumnElement[Any], credit: ColumnElement[Any], early: ColumnElement[bool]) -> list[Any]:
    """چهار جمع گردش یک منبع: ابتدا و دوره، بدهکار و بستانکار."""
    return [
        func.coalesce(func.sum(amount).filter(when), 0)
        for when in (early, ~early)
        for amount in (debit, credit)
    ]  # fmt: skip


async def in_reach(uow: UnitOfWork, sel: Selection, table: Any) -> ColumnElement[bool]:
    """دامنهٔ کاربر روی تک‌تک سطرها: کاربر یک شعبه، از سند چندشعبه‌ای فقط سطرهای خودش را می‌شمارد."""
    if sel.everyone:
        return true()
    columns = ScopeColumns(
        company_id=table.c.company_id,
        branch_id=table.c.branch_id,
        cost_center_id=table.c[sel.cost_center] if sel.cost_center else None,
    )
    found = select(table.c.company_id)
    for permission in sel.permissions:
        found = await ScopedQuery(permission, columns).apply(uow, found)
    return true() if found.whereclause is None else found.whereclause


async def narrowed(uow: UnitOfWork, table: Any, sel: Selection) -> list[ColumnElement[bool]]:
    """شرط‌هایی که سطل و سطر هر دو دارند، با دامنهٔ کاربر."""
    found = [
        table.c.company_id == sel.company_id,
        table.c.fiscal_year_id == sel.year_id,
        await in_reach(uow, sel, table),
    ]
    if sel.accounts is not None:
        found.append(table.c.account_id == among(sel.accounts))
    if sel.branches is not None:
        found.append(table.c.branch_id == among(sel.branches))
    if sel.currency is not None:
        found.append(table.c.currency == sel.currency)
    found += [table.c[slot] == among(family) for slot, family in sel.dims.items()]
    if not sel.include_closing:
        found.append(table.c.entry_class != "closing")
    return found


def bounds(period: Mapping[Any, Any], span: tuple[date, date]) -> tuple[date, date] | None:
    """بخشی از دوره که در بازه است."""
    first, last = max(period["start_date"], span[0]), min(period["end_date"], span[1])
    return (first, last) if first <= last else None


async def movements(
    uow: UnitOfWork, sel: Selection, periods: Sequence[RowMapping], by: Sequence[str] = (), *, currencies: bool = False
) -> list[Movement]:
    """گردش هر حساب به تفکیک ستون‌های `by` (ستون بُعد، `branch_id` یا `currency`).

    `currencies`: جمع به ارز خود سطرها هم لازم است؛ فقط وقتی معنا دارد که یک ارز صافی یا ستون تفکیک باشد.
    """
    sources = list(_sources(sel, periods, by, {t: await narrowed(uow, t, sel) for t in (BUCKET, JOURNAL_LINE)}))
    if not sources:
        return []
    every = union_all(*sources).subquery("s")
    keys = [every.c.account_id, *(every.c[name] for name in by)]
    stmt = select(*keys, *(func.sum(every.c[name]).label(name) for name in _SUMS)).group_by(*keys)
    return [_movement(row, by, currencies) for row in (await uow.session.execute(stmt)).mappings()]


def _movement(row: RowMapping, by: Sequence[str], currencies: bool) -> Movement:
    def turnover(unit: str) -> Turnover:
        before, during = (
            Sides(*(Decimal(row[f"{part}_{unit}_{side}"]) for side in _SIDES)) for part in ("before", "during")
        )
        return Turnover(before, during)

    return Movement(
        account_id=row["account_id"],
        by=tuple(row[name] for name in by),
        base=turnover("base"),
        txn=turnover("txn") if currencies else Turnover(Sides(ZERO, ZERO), Sides(ZERO, ZERO)),
    )


def _sources(
    sel: Selection,
    periods: Sequence[RowMapping],
    by: Sequence[str],
    wanted: Mapping[Any, Sequence[ColumnElement[bool]]],
) -> Iterator[Select[Any]]:
    whole: dict[bool, list[UUID]] = {True: [], False: []}
    pieces: list[tuple[date, date, bool]] = []
    for early, span in ((True, sel.before), (False, sel.during)):
        if sel.from_lines:
            pieces += [(*span, early)] if span[0] <= span[1] else []
            continue
        for period in periods:
            part = bounds(period, span)
            if part == (period["start_date"], period["end_date"]):
                whole[early].append(period["id"])
            elif part is not None:
                pieces.append((*part, early))
    if whole[True] or whole[False]:
        yield _from_buckets(sel, whole, by, wanted[BUCKET])
    for piece in pieces:
        yield _from_lines(sel, piece, by, wanted[JOURNAL_LINE])
    if not sel.include_voided:
        yield _less_voided(sel, by, wanted[JOURNAL_LINE])


def _early(table: Any, sel: Selection, early: ColumnElement[bool]) -> ColumnElement[bool]:
    return or_(early, table.c.entry_class == "opening") if sel.opening_first else early


def _sums(debit: Any, credit: Any, debit_txn: Any, credit_txn: Any, early: ColumnElement[bool]) -> list[Any]:
    base, txn = _tally(debit, credit, early), _tally(debit_txn, credit_txn, early)
    return [column.label(name) for column, name in zip([*base, *txn], _SUMS, strict=True)]


def _from_buckets(
    sel: Selection, whole: Mapping[bool, Sequence[UUID]], by: Sequence[str], wanted: Sequence[ColumnElement[bool]]
) -> Select[Any]:
    b = BUCKET.c
    keys = [b.account_id, *(b[name] for name in by)]
    early = _early(BUCKET, sel, b.period_id == among(whole[True]))
    return (
        select(*keys, *_sums(b.debit_base, b.credit_base, b.debit_txn, b.credit_txn, early))
        .where(*wanted, b.period_id == among([*whole[True], *whole[False]]))
        .group_by(*keys)
    )


def _from_lines(
    sel: Selection, piece: tuple[date, date, bool], by: Sequence[str], conditions: Sequence[ColumnElement[bool]]
) -> Select[Any]:
    l = JOURNAL_LINE.c  # noqa: E741
    first, last, early = piece
    wanted = and_(*conditions, l.journal_date.between(first, last))
    keys: list[Any] = [l.account_id, *(l[name] for name in by)]
    sums = _sums(l.debit_base, l.credit_base, l.debit_txn, l.credit_txn, _early(JOURNAL_LINE, sel, _constant(early)))
    stmt = select(*keys, *sums).where(wanted).group_by(*keys)
    if sel.accounts is not None or sel.dims:
        return stmt
    # بی صافی حساب و بُعد، هر حساب از ایندکس (شرکت، حساب، تاریخ) خودش خوانده می‌شود، نه همهٔ سطرهای سال
    mine = ACCOUNT.alias("mine")
    picked = select(JOURNAL_LINE).where(wanted, l.account_id == mine.c.id).correlate(mine).lateral("line")
    p = picked.c
    keys = [p.account_id, *(p[name] for name in by)]
    sums = _sums(p.debit_base, p.credit_base, p.debit_txn, p.credit_txn, _early(picked, sel, _constant(early)))
    return (
        select(*keys, *sums)
        .select_from(mine.join(picked, true()))
        .where(mine.c.company_id == sel.company_id, mine.c.kind == "posting")
        .group_by(*keys)
    )


def _constant(value: bool) -> ColumnElement[bool]:
    return true() if value else false()


def _less_voided(sel: Selection, by: Sequence[str], wanted: Sequence[ColumnElement[bool]]) -> Select[Any]:
    """سند باطل و قرینه‌اش هر دو در دفترند و ماندهٔ هم را صفر می‌کنند؛ گردش هر دو از هر دو ستون کم می‌شود.

    قرینه همان تاریخ، دوره، شعبه و بُعدها را دارد و فقط طرفش برعکس است، پس خواندن سطرهای قرینه بس است.
    """
    l, j = JOURNAL_LINE.c, JOURNAL.c  # noqa: E741
    keys = [l.account_id, *(l[name] for name in by)]
    base, txn = -(l.debit_base + l.credit_base), -(l.debit_txn + l.credit_txn)
    early = _early(JOURNAL_LINE, sel, l.journal_date < bindparam(None, sel.since, type_=Date(), unique=True))
    return (
        select(*keys, *_sums(base, base, txn, txn, early))
        .select_from(JOURNAL.join(JOURNAL_LINE, l.journal_id == j.id))
        .where(
            j.void_of_journal_id.is_not(None),
            j.company_id == sel.company_id,
            j.fiscal_year_id == sel.year_id,
            j.journal_date.between(sel.year_start, sel.to),
            *wanted,
        )
        .group_by(*keys)
    )
