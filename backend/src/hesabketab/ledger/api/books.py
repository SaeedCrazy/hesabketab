"""دفتر روزنامه (قانونی و عملیاتی) و دفتر کل قانونی (۰۳ §۵-۱۱).

دفتر قانونی فقط سند قطعی دارد، به ترتیب شمارهٔ دائم و بی جاافتادگی؛ حساب‌های انتظامی هم در آن هستند، چون نبودشان شمارهٔ
سندی را خالی می‌گذاشت. سطرهای هر سند در سطح `legal_book_level` شرکت جمع می‌شوند، بدهکار و بستانکار جدا. جمع «نقل از صفحهٔ
پیش» از خود دفتر حساب می‌شود، نه از cursor.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from pydantic import Field
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.page import PageInfo
from hesabketab.kernel.money import Amount
from hesabketab.ledger.api.account_ledger import ReportAccount, RunningBalance
from hesabketab.ledger.api.reporting import Frame, PageRequest, ReportBasis, ReportRange, open_frame
from hesabketab.ledger.api.trial_balance import DebitCredit
from hesabketab.ledger.domain.reporting import AccountNode, Chart, Sides
from hesabketab.ledger.infra.balances import Selection, movements
from hesabketab.ledger.infra.books import BookRepository, EntryPosition, VoucherPosition
from hesabketab.ledger.infra.company import config_of
from hesabketab.ledger.infra.reports import ReportRepository

__all__ = [
    "BookQuery",
    "GeneralLedgerBook",
    "GeneralLedgerRow",
    "GeneralLedgerSection",
    "JournalBook",
    "JournalBookEntry",
    "JournalBookVoucher",
]

_ONE_DAY: Final = timedelta(days=1)
_reports = ReportRepository()
_books = BookRepository()


class JournalBookEntry(Dto):
    account: ReportAccount
    is_memo: bool
    debit: Amount
    credit: Amount


class JournalBookVoucher(Dto):
    journal_id: UUID
    permanent_no: int | None = Field(description="Only a voucher that is not permanent yet has no number.")
    daily_no: int | None
    reference_no: int
    journal_date: date
    description: str
    entries: list[JournalBookEntry] = Field(description="Debits first; one entry for an account and a side.")


class JournalBook(Dto):
    basis: ReportBasis
    legal: bool = Field(description="The statutory book: only permanent vouchers, in the order of their numbers.")
    level: int = Field(description="Chart level at which lines are added up.")
    carried: DebitCredit = Field(description="Total of the vouchers of the range before this page.")
    vouchers: list[JournalBookVoucher]
    carried_forward: DebitCredit = Field(description="`carried` plus this page.")
    page: PageInfo


class GeneralLedgerRow(Dto):
    account_id: UUID
    journal_id: UUID
    permanent_no: int
    journal_date: date
    description: str
    debit: Amount
    credit: Amount
    balance: RunningBalance = Field(description="Of this account after this row.")


class GeneralLedgerSection(Dto):
    """An account that has rows on this page."""

    account: ReportAccount
    is_memo: bool
    carried: RunningBalance = Field(description="Before the first row of this account on this page.")
    turnover: DebitCredit = Field(description="Of the whole range.")
    closing: RunningBalance


class GeneralLedgerBook(Dto):
    basis: ReportBasis
    level: int
    sections: list[GeneralLedgerSection]
    rows: list[GeneralLedgerRow]
    page: PageInfo


@dataclass(frozen=True, slots=True)
class Book:
    frame: Frame
    chart: Chart
    level: int
    sel: Selection
    legal: bool


class BookQuery:
    async def open(self, uow: UnitOfWork, asked: ReportRange, *, legal: bool, level: int | None = None) -> Book:
        """دفتر قانونی سطح خودش را دارد؛ دفتر عملیاتی در هر سطحی باز می‌شود. هر دو همهٔ شرکت را می‌خواهند."""
        frame = await open_frame(uow, replace(asked, permanent_only=legal, include_closing=True), whole=True)
        config = await config_of(uow, frame.company_id)
        if config is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        chart = await _reports.chart(uow, frame.company_id)
        # سند افتتاحیه در دفتر سند شمارهٔ یک است، نه ماندهٔ ابتدا
        sel = frame.selection(opening_first=False)
        return Book(frame, chart, config["legal_book_level"] if legal or level is None else level, sel, legal)

    # ------------------------------------------------------------ دفتر روزنامه

    async def journal(
        self, uow: UnitOfWork, asked: ReportRange, page: PageRequest, *, legal: bool = True, level: int | None = None
    ) -> JournalBook:
        book = await self.open(uow, asked, legal=legal, level=level)
        at = None if page.at is None else VoucherPosition(*page.at)
        found = await _books.vouchers(uow, book.sel, legal=legal, at=at, limit=page.limit + 1)
        rows, more = found[: page.limit], len(found) > page.limit
        vouchers = await self.vouchers(uow, book, rows)
        carried = await self._carried(uow, book, VoucherPosition.of(rows[0]) if rows else None, at)
        here = sum((Sides(e.debit, e.credit) for v in vouchers for e in v.entries), Sides())
        return JournalBook(
            basis=book.frame.basis(),
            legal=legal,
            level=book.level,
            carried=DebitCredit.of(carried),
            vouchers=vouchers,
            carried_forward=DebitCredit.of(carried + here),
            page=_page(page, more, tuple(VoucherPosition.of(rows[-1])) if rows else None),
        )

    async def stream_journal(
        self, uow: UnitOfWork, book: Book, *, chunk: int = 500
    ) -> AsyncIterator[list[JournalBookVoucher]]:
        """همهٔ دفتر روزنامه برای خروجی اکسل، تکه به تکه و به همان ترتیب صفحه‌ها."""
        at: VoucherPosition | None = None
        while rows := await _books.vouchers(uow, book.sel, legal=book.legal, at=at, limit=chunk):
            yield await self.vouchers(uow, book, rows)
            at = VoucherPosition.of(rows[-1])

    async def vouchers(self, uow: UnitOfWork, book: Book, rows: Sequence[RowMapping]) -> list[JournalBookVoucher]:
        """سندها با سطرهای جمع‌شده در سطح دفتر."""
        entries: dict[UUID, dict[tuple[int, UUID], Decimal]] = {row["id"]: {} for row in rows}
        for part in await _books.entries(uow, list(entries)):
            account = book.chart.at_level(part["account_id"], book.level)
            sums = entries[part["journal_id"]]
            key = (part["is_credit"], account.id)
            sums[key] = sums.get(key, Decimal(0)) + (part["credit"] if part["is_credit"] else part["debit"])
        return [
            JournalBookVoucher(
                journal_id=row["id"],
                permanent_no=row["permanent_no"],
                daily_no=row["daily_no"],
                reference_no=row["reference_no"],
                journal_date=row["journal_date"],
                description=row["description"],
                entries=[
                    JournalBookEntry(
                        account=_ref(node := book.chart[account_id]),
                        is_memo=node.is_memo,
                        debit=Decimal(0) if is_credit else amount,
                        credit=amount if is_credit else Decimal(0),
                    )
                    for (is_credit, account_id), amount in sorted(
                        entries[row["id"]].items(), key=lambda item: (item[0][0], book.chart.path(item[0][1]))
                    )
                ],
            )
            for row in rows
        ]

    async def _carried(
        self, uow: UnitOfWork, book: Book, first: VoucherPosition | None, at: VoucherPosition | None
    ) -> Sides:
        """جمع سندهای بازه پیش از این صفحه."""
        if at is None:
            return Sides()
        if first is None:  # پس از آخرین سند
            return await self._turnover(uow, book, book.sel.to)
        same_day = await _books.same_day(uow, book.sel, first, legal=book.legal)
        return same_day + await self._turnover(uow, book, first.day - _ONE_DAY)

    async def _turnover(self, uow: UnitOfWork, book: Book, to: date) -> Sides:
        if to < book.sel.since:
            return Sides()
        found = await movements(uow, replace(book.sel, to=to), book.frame.periods)
        return sum((m.base.during for m in found), Sides())

    # ------------------------------------------------------------ دفتر کل

    async def general_ledger(
        self, uow: UnitOfWork, asked: ReportRange, page: PageRequest, *, account_id: UUID | None = None
    ) -> GeneralLedgerBook:
        """حساب به حساب با ترتیب کدینگ. `page.at`: (روز، شمارهٔ دائم، طرف، شناسهٔ حساب)."""
        book = await self.open(uow, asked, legal=True)
        accounts = await self.accounts(uow, book, account_id)
        at: EntryPosition | None = None
        if page.at is not None:
            *place, last_account = page.at
            order = [a.node.id for a in accounts]
            if last_account not in order:  # حساب دیگر در این دفتر نیست؛ جای دیگری از دفتر نشان داده نمی‌شود
                raise ProblemError(ErrorCode.PAGINATION_CURSOR_INVALID)
            accounts, at = accounts[order.index(last_account) :], EntryPosition(*place)
        rows: list[GeneralLedgerRow] = []
        sections: list[GeneralLedgerSection] = []
        wanted = page.limit + 1
        place_of: list[tuple[Any, ...]] = []
        for account in accounts:
            entries = await _books.account_entries(uow, book.sel, account.leaves, at, wanted - len(rows))
            if entries:
                carried = await self.carried(uow, book, account, _entry(entries[0]), at)
                sections.append(account.section(carried))
                rows += account.rows(entries, carried)
                place_of += [(*_entry(e), account.node.id) for e in entries]
            at = None
            if len(rows) >= wanted:
                break
        more = len(rows) > page.limit
        if more:
            rows.pop()
            if all(row.account_id != sections[-1].account.id for row in rows):
                sections.pop()
        return GeneralLedgerBook(
            basis=book.frame.basis(),
            level=book.level,
            sections=sections,
            rows=rows,
            page=_page(page, more, place_of[len(rows) - 1] if rows else None),
        )

    async def stream_account(
        self, uow: UnitOfWork, book: Book, account: BookAccount, *, chunk: int = 1000
    ) -> AsyncIterator[list[GeneralLedgerRow]]:
        """همهٔ قلم‌های یک حساب دفتر کل با ماندهٔ جاری پیوسته."""
        at, balance = None, account.opening
        while entries := await _books.account_entries(uow, book.sel, account.leaves, at, chunk):
            rows = account.rows(entries, balance)
            yield rows
            balance += sum((Sides(r.debit, r.credit) for r in rows), Sides())
            at = _entry(entries[-1])

    async def accounts(self, uow: UnitOfWork, book: Book, account_id: UUID | None) -> list[BookAccount]:
        """حساب‌های سطح دفتر که در این بازه مانده یا گردش دارند، به ترتیب کدینگ."""
        chart = book.chart
        if account_id is not None:
            if account_id not in chart.nodes:
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
            account_id = chart.at_level(account_id, book.level).id
        found: dict[UUID, BookAccount] = {}
        for movement in await movements(uow, book.sel, book.frame.periods):
            node = chart.at_level(movement.account_id, book.level)
            if account_id is not None and node.id != account_id:
                continue
            account = found.setdefault(node.id, BookAccount(node, []))
            account.leaves.append(movement.account_id)
            account.opening += movement.base.before
            account.turnover += movement.base.during
        used = (a for a in found.values() if a.opening or a.turnover)
        return sorted(used, key=lambda a: (chart.path(a.node.id), a.node.id))

    async def carried(
        self, uow: UnitOfWork, book: Book, account: BookAccount, first: EntryPosition, at: EntryPosition | None
    ) -> Sides:
        """ماندهٔ حساب پیش از نخستین قلمش در این صفحه."""
        if at is None:
            return account.opening
        base = account.opening + await _books.account_same_day(uow, book.sel, account.leaves, first)
        if first.day > book.sel.since:
            sel = replace(book.sel, accounts=account.leaves, to=first.day - _ONE_DAY)
            base += sum((m.base.during for m in await movements(uow, sel, book.frame.periods)), Sides())
        return base


@dataclass(slots=True)
class BookAccount:
    """یک حساب دفتر کل با حساب‌های سندپذیر زیر آن که گردش دارند."""

    node: AccountNode
    leaves: list[UUID]
    opening: Sides = Sides()  # noqa: RUF009 — مقدار تغییرناپذیر
    turnover: Sides = Sides()  # noqa: RUF009

    def section(self, carried: Sides) -> GeneralLedgerSection:
        return GeneralLedgerSection(
            account=_ref(self.node),
            is_memo=self.node.is_memo,
            carried=RunningBalance.of(carried, None),
            turnover=DebitCredit.of(self.turnover),
            closing=RunningBalance.of(self.opening + self.turnover, None),
        )

    def rows(self, entries: Sequence[RowMapping], balance: Sides) -> list[GeneralLedgerRow]:
        shown = []
        for entry in entries:
            balance += Sides(entry["debit"], entry["credit"])
            shown.append(
                GeneralLedgerRow(
                    account_id=self.node.id,
                    journal_id=entry["id"],
                    permanent_no=entry["permanent_no"],
                    journal_date=entry["journal_date"],
                    description=entry["description"],
                    debit=entry["debit"],
                    credit=entry["credit"],
                    balance=RunningBalance.of(balance, None),
                )
            )
        return shown


def _entry(row: RowMapping) -> EntryPosition:
    return EntryPosition(row["journal_date"], row["permanent_no"], row["is_credit"])


def _ref(node: AccountNode) -> ReportAccount:
    return ReportAccount(id=node.id, code=node.code, name=node.name)


def _page(page: PageRequest, more: bool, last: tuple[Any, ...] | None) -> PageInfo:
    cursor = page.seal(last, backward=False) if more and last is not None and page.seal is not None else None
    return PageInfo(next_cursor=cursor, has_more=more, limit=page.limit)
