"""سطرهای کارت حساب و کارت تفصیلی، صفحه به صفحه در هر دو جهت (۰۳ §۵-۱۱).

ترتیب همان ترتیبی است که شمارهٔ دائم با آن داده می‌شود (`ledger.finalize_through`): تاریخ، ردهٔ سند، شمارهٔ دائم پیشین،
شمارهٔ عطف و شمارهٔ سطر. پس کارت با قطعی شدن سندها جابه‌جا نمی‌شود و cursor معتبر می‌ماند.

حسابی که میلیون‌ها سطر دارد نباید برای یک صفحه مرتب شود: نخست تاریخی پیدا می‌شود که تا آن دست‌کم یک صفحه سطر هست، سپس
فقط سطرهای همان چند روز خوانده و مرتب می‌شوند.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final, NamedTuple
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Date,
    Integer,
    RowMapping,
    Select,
    SmallInteger,
    Uuid,
    and_,
    column,
    func,
    literal,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import TypeEngine

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.domain.reporting import Sides
from hesabketab.ledger.infra.balances import Selection, among, narrowed
from hesabketab.ledger.infra.journals import VOUCHERS, JournalRepository
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL, JOURNAL_LINE

__all__ = ["AccountLedgerRepository", "LinePosition"]

_L, _J = JOURNAL_LINE.c, JOURNAL.c
_LAST_LEGACY: Final = 2_147_483_647
_LEGACY = func.coalesce(_J.legacy_permanent_no, _LAST_LEGACY)
_ORDER: Final = (_L.journal_date, _J.class_rank, _LEGACY, _J.reference_no, _L.line_no)
_KINDS: Final[tuple[TypeEngine[Any], ...]] = (Date(), SmallInteger(), Integer(), BigInteger(), Integer())
_FROM = JOURNAL_LINE.join(JOURNAL, and_(_J.tenant_id == _L.tenant_id, _J.id == _L.journal_id))
_COLUMNS = (
    _L.id,
    _L.journal_id,
    _L.journal_date,
    _L.line_no,
    _L.account_id,
    _L.branch_id,
    *(_L[name] for name in DIMS),
    _L.currency,
    _L.exchange_rate,
    _L.debit_base,
    _L.credit_base,
    _L.debit_txn,
    _L.credit_txn,
    _L.description,
    _J.class_rank,
    _LEGACY.label("legacy"),
    _J.reference_no,
    _J.reference_text,
    _J.permanent_no,
    _J.journal_type,
    _J.status,
    _J.description.label("journal_description"),
    _J.source_module,
    _J.source_doc_type,
    _J.source_doc_id,
    _J.source_doc_no,
)


class LinePosition(NamedTuple):
    """جای یک سطر در کارت؛ همین پنج مقدار در cursor است."""

    day: date
    class_rank: int
    legacy: int
    reference_no: int
    line_no: int

    @classmethod
    def of(cls, row: RowMapping) -> LinePosition:
        return cls(row["journal_date"], row["class_rank"], row["legacy"], row["reference_no"], row["line_no"])


class AccountLedgerRepository:
    async def rows(
        self, uow: UnitOfWork, sel: Selection, *, at: LinePosition | None, backward: bool, limit: int
    ) -> list[RowMapping]:
        """دست‌بالا `limit` سطر پس از `at` (یا با `backward` پیش از آن)، در ترتیب خواندن همان جهت."""
        wanted = await self._wanted(uow, sel)
        first, last = sel.during
        if at is not None:
            first, last = (first, at.day) if backward else (at.day, last)
        if first > last:
            return []
        edge = await self._edge(uow, sel, wanted, first, last, at, backward=backward, limit=limit)
        if edge is not None:
            first, last = (edge, last) if backward else (first, edge)
        order = [part.desc() if backward else part for part in _ORDER]
        stmt = select(*_COLUMNS).select_from(_FROM).where(*wanted, _L.journal_date.between(first, last))
        if at is not None:
            here, there = tuple_(*_ORDER), tuple_(*(literal(v, kind) for v, kind in zip(at, _KINDS, strict=True)))
            stmt = stmt.where(here < there if backward else here > there)
        return list((await uow.session.execute(stmt.order_by(*order).limit(limit))).mappings())

    async def same_day(self, uow: UnitOfWork, sel: Selection, at: LinePosition) -> tuple[Sides, Sides]:
        """جمع سطرهای همان روز پیش از `at`: به ارز پایه و به ارز خود سطرها."""
        amounts = (_L.debit_base, _L.credit_base, _L.debit_txn, _L.credit_txn)
        stmt = (
            select(*(func.coalesce(func.sum(amount), 0) for amount in amounts))
            .select_from(_FROM)
            .where(
                *await self._wanted(uow, sel),
                _L.journal_date == at.day,
                tuple_(*_ORDER) < tuple_(*(literal(v, kind) for v, kind in zip(at, _KINDS, strict=True))),
            )
        )
        debit, credit, debit_txn, credit_txn = (Decimal(v) for v in (await uow.session.execute(stmt)).one())
        return Sides(debit, credit), Sides(debit_txn, credit_txn)

    async def visible(self, uow: UnitOfWork, journal_ids: Sequence[UUID], scope: Any) -> set[UUID]:
        """سندهایی که خودشان برای کاربر باز می‌شوند. سندی با یک سطر در شعبهٔ دیگر باز نمی‌شود، هرچند این سطرش پیداست."""
        hidden = JournalRepository.hidden(scope)
        ids = list(dict.fromkeys(journal_ids))
        if hidden is None or not ids:
            return set(ids)
        stmt = select(VOUCHERS.c.id).where(VOUCHERS.c.id == among(ids), ~hidden)
        return set(await uow.session.scalars(stmt))

    async def _wanted(self, uow: UnitOfWork, sel: Selection) -> list[ColumnElement[bool]]:
        found = await narrowed(uow, JOURNAL_LINE, sel)
        if sel.opening_first:
            found.append(_L.entry_class != "opening")
        if not sel.include_voided:
            found.append(_J.status != "voided")
        return found

    async def _edge(
        self,
        uow: UnitOfWork,
        sel: Selection,
        wanted: Sequence[ColumnElement[bool]],
        first: date,
        last: date,
        at: LinePosition | None,
        *,
        backward: bool,
        limit: int,
    ) -> date | None:
        """روزی که تا آن دست‌کم `limit` سطر هست؛ None یعنی کل بازه از این کمتر دارد.

        برای هر حساب (یا هر تفصیلی خواسته‌شده) جدا، فقط از ایندکس. سطرهای روز خود cursor شمرده نمی‌شوند، چون بخشی از آن‌ها
        پیش از cursor است.
        """
        by, members = next(iter(sel.dims.items())) if sel.dims else ("account_id", sel.accounts)
        if not members:
            return None
        asked = (
            func.unnest(literal(list(members), ARRAY(Uuid())))
            .table_valued(column("member", Uuid()))
            .render_derived("asked")
        )
        day = _L.journal_date
        reached: Select[Any] = (
            select(day.label("day"))
            .select_from(_FROM)
            .where(*wanted, _L[by] == asked.c.member, day.between(first, last))
            .order_by(day.desc() if backward else day)
            .offset(limit - 1)
            .limit(1)
        )
        if at is not None:
            reached = reached.where(day < at.day if backward else day > at.day)
        each = reached.correlate(asked).lateral("reached")
        found = func.max(each.c.day) if backward else func.min(each.c.day)
        stmt = select(found).select_from(asked.join(each, true()))
        edge: date | None = await uow.session.scalar(stmt)
        return edge
