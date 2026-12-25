"""هر گزارش به شکل یک برگهٔ اکسل: سر برگه، ستون‌ها و ردیف‌ها، تکه به تکه.

عددها همان عددهای صفحه‌اند چون از همان سرویس می‌آیند. سر برگه می‌گوید گزارش مال کدام شرکت، بازه و لحظه است و هر یادداشتی که
معنی عددها را عوض می‌کند همان‌جا نوشته می‌شود؛ فایلی که دست‌به‌دست می‌شود هم باید خودش را توضیح دهد.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.ledger.api.account_ledger import AccountLedgerAsk, AccountLedgerQuery, Card, RunningBalance
from hesabketab.ledger.api.books import BookQuery
from hesabketab.ledger.api.reporting import ReportBasis, ReportRange, branch_names, dimension_filter, open_frame
from hesabketab.ledger.api.statements import StatementService
from hesabketab.ledger.api.trial_balance import (
    BalanceQuery,
    Breakdown,
    DebitCredit,
    ReportDimension,
    TrialBalanceAsk,
    TrialBalanceQuery,
    TrialBalanceTotals,
    accounts_below,
    split_column,
)
from hesabketab.ledger.domain.report_texts import sheet_day, sheet_moment, text_of
from hesabketab.ledger.infra.reports import ReportRepository

__all__ = ["ReportCode", "ReportExportIn"]  # بقیه فقط برای کار ساخت فایل است

type ReportCode = Literal[
    "trial-balance", "account-ledger", "journal-book", "general-ledger-book", "statement", "abnormal-balances",
    "control-reconciliation",
]  # fmt: skip
type Cell = str | int | Decimal | None
type Cells = list[Cell]

_reports = ReportRepository()
_trial = TrialBalanceQuery()
_cards = AccountLedgerQuery()
_books = BookQuery()
_balances = BalanceQuery()
_statements = StatementService()


class ReportExportIn(Dto):
    """The same choices as the page of the report. A choice that the report does not have is refused."""

    company_id: UUID
    from_date: IsoDate | None = Field(default=None, description="Default: the start of the fiscal year of `to_date`.")
    to_date: IsoDate | None = Field(default=None, description="Default: today.")
    permanent_only: StrictBool = False
    include_closing: StrictBool | None = Field(default=None, description="Default: the same as the page.")
    include_voided: StrictBool = False
    columns: Literal[2, 4, 6, 8] = 4
    level: StrictInt | None = Field(default=None, ge=1, le=10)
    opening_as: Literal["net", "gross"] = "net"
    breakdown: Breakdown = "none"
    dimension_type_id: UUID | None = None
    account_ids: list[UUID] = Field(default_factory=list, max_length=100)
    dimension_value_ids: list[UUID] = Field(default_factory=list, max_length=100)
    branch_ids: list[UUID] = Field(default_factory=list, max_length=100)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    kind: Literal["legal", "operational"] = "legal"
    template_code: str | None = Field(default=None, min_length=1, max_length=64, description="Only for a statement.")
    template_version: StrictInt | None = Field(default=None, ge=1)
    comparative: StrictBool = True


_LINES: Final = frozenset({"account_ids", "dimension_value_ids", "branch_ids", "currency", "include_closing",
                           "include_voided", "permanent_only"})  # fmt: skip
_USED: Final[dict[ReportCode, frozenset[str]]] = {
    "trial-balance": _LINES | {"columns", "level", "opening_as", "breakdown", "dimension_type_id"},
    "account-ledger": _LINES,
    "journal-book": frozenset({"kind", "level"}),
    "general-ledger-book": frozenset({"account_ids"}),
    "statement": frozenset({"template_code", "template_version", "comparative", "include_closing", "permanent_only"}),
    "abnormal-balances": frozenset({"include_closing", "permanent_only"}),
    "control-reconciliation": frozenset(),
}
_COMMON: Final = frozenset({"company_id", "from_date", "to_date"})
_WHOLE: Final = frozenset({"journal-book", "general-ledger-book", "statement", "control-reconciliation"})


@dataclass(frozen=True, slots=True)
class SheetHead:
    """آغاز برگه. `widths` پهنای ستون‌ها به نویسه است."""

    title: str
    notes: list[Cells]
    columns: list[str]
    widths: list[int]


@dataclass(frozen=True, slots=True)
class SheetRows:
    rows: list[Cells]
    bold: bool = False
    done: tuple[int, int] | None = None  # پیشرفت: انجام‌شده از کل


type SheetPart = SheetHead | SheetRows


def check_choices(report: ReportCode, body: ReportExportIn) -> None:
    """انتخابی که این گزارش ندارد خطاست، تا کسی فایلی نگیرد که با آنچه خواسته فرق دارد."""
    unused = body.model_fields_set - _COMMON - _USED[report]
    errors = [FieldError(pointer=f"/{name}", code=ErrorCode.VALIDATION_EXTRA_FORBIDDEN) for name in sorted(unused)]
    if report == "statement" and body.template_code is None:
        errors.append(FieldError(pointer="/template_code", code=ErrorCode.VALIDATION_MISSING))
    if report == "general-ledger-book" and len(body.account_ids) > 1:
        errors.append(FieldError(pointer="/account_ids", code=ErrorCode.VALIDATION_TOO_LONG))
    if errors:
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)


async def probe(uow: UnitOfWork, report: ReportCode, body: ReportExportIn) -> tuple[date, date]:
    """همان سنجش‌های صفحه (دسترسی، بازه، صافی) پیش از ساختن کار؛ خطا همان لحظه دیده می‌شود، نه پس از صف. بازهٔ قطعی را
    می‌دهد."""
    frame = await open_frame(uow, _range(body, closing=False), whole=report in _WHOLE)
    if body.account_ids:
        accounts_below(await _reports.chart(uow, body.company_id), body.account_ids)
    await dimension_filter(uow, body.dimension_value_ids)
    if report == "trial-balance":
        await split_column(uow, _trial_ask(body))
    elif report == "account-ledger" and not (body.account_ids or body.dimension_value_ids):
        raise ProblemError(ErrorCode.LEDGER_REPORT_ACCOUNT_OR_DIMENSION_REQUIRED)
    elif report == "statement":
        await _statements.template(uow, body.template_code or "", body.template_version)
    return frame.since, frame.to


def sheet_of(uow: UnitOfWork, report: ReportCode, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    """نخستین تکه `SheetHead` است و بقیه `SheetRows`. همه در یک تراکنش REPORT خوانده می‌شوند."""
    return _SHEETS[report](uow, body)


# -------------------------------------------------------------------- پایهٔ مشترک


def _range(body: ReportExportIn, *, closing: bool) -> ReportRange:
    return ReportRange(
        company_id=body.company_id,
        since=body.from_date,
        to=body.to_date,
        permanent_only=body.permanent_only,
        include_closing=closing if body.include_closing is None else body.include_closing,
        include_voided=body.include_voided,
        exporting=True,
    )


def _trial_ask(body: ReportExportIn) -> TrialBalanceAsk:
    return TrialBalanceAsk(
        range=_range(body, closing=False),
        columns=body.columns,
        level=body.level,
        opening_as=body.opening_as,
        breakdown=body.breakdown,
        dimension_type_id=body.dimension_type_id,
        accounts=body.account_ids,
        dimensions=body.dimension_value_ids,
        branches=body.branch_ids,
        currency=body.currency,
    )


def _card_ask(body: ReportExportIn) -> AccountLedgerAsk:
    return AccountLedgerAsk(
        range=_range(body, closing=True),
        accounts=body.account_ids,
        dimensions=body.dimension_value_ids,
        branches=body.branch_ids,
        currency=body.currency,
    )


async def _filters(uow: UnitOfWork, body: ReportExportIn) -> list[tuple[str, str]]:
    """آنچه گزارش را به بخشی از دفتر محدود کرده است؛ جمع برگه بی آن فهمیده نمی‌شود."""
    found: list[tuple[str, str]] = []
    if body.account_ids:
        chart = await _reports.chart(uow, body.company_id)
        found.append(("accounts", "، ".join(f"{n.code} {n.name}" for n in map(chart.__getitem__, body.account_ids))))
    if body.dimension_value_ids:
        names = await _reports.values(uow, body.dimension_value_ids)
        found.append(("details", "، ".join(f"{row['code']} {row['name']}" for row in names.values())))
    if body.branch_ids:
        branches = await branch_names(uow, body.company_id)
        found.append(("branches", "، ".join(branches[i].name for i in body.branch_ids if i in branches)))
    if body.currency:
        found.append(("currency_filter", body.currency))
    return found


@dataclass(frozen=True, slots=True)
class _Column:
    name: str
    width: int = 18


_AMOUNT: Final = 20
_WIDE: Final = 36


def _head(
    uow: UnitOfWork,
    title: str,
    basis: ReportBasis,
    columns: Sequence[_Column],
    filters: Iterable[tuple[str, str]] = (),
) -> SheetHead:
    def say(name: str) -> str:
        return text_of(name, uow.ctx.locale)

    span = say("from_to").format(since=sheet_day(basis.from_date), to=sheet_day(basis.to_date))
    notes: list[Cells] = [
        [title],
        [say("company"), basis.company_name],
        [say("fiscal_year"), basis.fiscal_year_code],
        [say("range"), span],
        [say("as_of"), sheet_moment(basis.as_of)],
        [say("unit"), basis.currency],
    ]
    notes += ([say(name), value] for name, value in filters)
    notes += ([say(notice.severity), notice.message] for notice in basis.notices)
    return SheetHead(
        title=title, notes=notes, columns=[say(c.name) for c in columns], widths=[c.width for c in columns]
    )


def _batches(rows: Sequence[Cells], size: int = 1000) -> Iterable[SheetRows]:
    for start in range(0, len(rows), size):
        some = list(rows[start : start + size])
        yield SheetRows(some, done=(start + len(some), len(rows)))


def _pair(sides: DebitCredit | None) -> Cells:
    return [] if sides is None else [sides.debit, sides.credit]


def _detail(value: ReportDimension | None) -> Cells:
    return [None, None] if value is None else [value.code, value.name]


# -------------------------------------------------------------------- گزارش‌ها


async def _trial_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    ask = _trial_ask(body)
    frame = await open_frame(uow, ask.range)
    rows, totals, memo = await _trial.table(uow, frame, ask)
    split = {
        "none": (),
        "dimension": ("detail_code", "detail_name"),
        "branch": ("branch_code", "branch_name"),
        "currency": ("currency",),
    }[ask.breakdown]
    shown = ("closing", "turnover", "opening", "cumulative")[: ask.columns // 2]
    groups = [name for name in ("opening", "turnover", "cumulative", "closing") if name in shown]
    amounts = [f"{group}_{side}" for group in groups for side in ("debit", "credit")]
    if in_currency := ask.breakdown == "currency" or ask.currency is not None:
        amounts += ["currency_debit", "currency_credit"]
    columns = [
        _Column("code", 14),
        _Column("name", _WIDE),
        *(_Column(name, _WIDE if name.endswith("_name") else 14) for name in split),
        *(_Column(name, _AMOUNT) for name in amounts),
    ]
    yield _head(uow, text_of("trial-balance", uow.ctx.locale), frame.basis(), columns, await _filters(uow, body))
    table: list[Cells] = []
    for row in rows:
        place: Cells = []
        if ask.breakdown == "dimension":
            place = _detail(row.dimension)
        elif ask.breakdown == "branch":
            place = [row.branch.code, row.branch.name] if row.branch else [None, None]
        elif ask.breakdown == "currency":
            place = [row.currency]
        numbers = [cell for group in groups for cell in _pair(getattr(row, group))]
        table.append(
            [row.account_code, row.account_name, *place, *numbers]
            + (_pair(row.closing_in_currency) if in_currency else [])
        )
    for batch in _batches(table):
        yield batch

    def total(name: str, of: TrialBalanceTotals) -> Cells:
        numbers = [cell for group in groups for cell in _pair(getattr(of, group))]
        return [text_of(name, uow.ctx.locale), None, *(None for _ in split), *numbers]

    lines = [total("total", totals)] + ([total("memo_total", memo)] if memo is not None else [])
    yield SheetRows(lines, bold=True)


def _balance(balance: RunningBalance, locale: str) -> Cells:
    return [balance.amount, text_of(f"side.{balance.side}", locale) if balance.side else None]


async def _card_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    ask, locale = _card_ask(body), uow.ctx.locale
    card = await _cards.open(uow, ask)
    foreign = ask.currency is not None
    names = ["date", "reference_no", "permanent_no", "description", "code", "name", "details", "branches", "currency"]
    widths = {"description": 48, "name": _WIDE, "details": _WIDE, "branches": 20, "currency": 8}
    columns = [
        *(_Column(name, widths.get(name, 14)) for name in names),
        _Column("rate", 14),
        _Column("line_currency_debit", _AMOUNT),
        _Column("line_currency_credit", _AMOUNT),
        _Column("debit", _AMOUNT),
        _Column("credit", _AMOUNT),
        _Column("balance", _AMOUNT),
        _Column("side", 8),
    ]
    yield _head(uow, text_of("account-ledger", locale), card.frame.basis(), columns, await _filters(uow, body))
    base, txn = card.before()
    blank: Cells = [None] * (len(names) + 3 - 1)
    opening = RunningBalance.of(base, txn)
    yield SheetRows([[text_of("opening_balance", locale), *blank, None, None, *_balance(opening, locale)]], bold=True)
    async for rows in _cards.stream(uow, card):
        table: list[Cells] = []
        for row in rows:
            own = row.currency != card.frame.currency or foreign
            table.append(
                [
                    sheet_day(row.journal_date),
                    row.reference_no,
                    row.permanent_no,
                    row.description or row.journal_description,
                    row.account.code,
                    row.account.name,
                    "، ".join(f"{d.code} {d.name}" for d in row.dimensions) or None,
                    row.branch.name if row.branch else None,
                    row.currency,
                    row.exchange_rate if own else None,
                    row.debit_in_currency if own else None,
                    row.credit_in_currency if own else None,
                    row.debit,
                    row.credit,
                    *_balance(row.balance, locale),
                ]
            )
        yield SheetRows(table, done=_days(card, rows[-1].journal_date))
    during, closing = card.base.during, RunningBalance.of(card.base.cumulative, None)
    yield SheetRows(
        [
            [text_of("range_total", locale), *blank, during.debit, during.credit],
            [text_of("closing_balance", locale), *blank, None, None, *_balance(closing, locale)],
        ],
        bold=True,
    )


def _days(card: Card, reached: date) -> tuple[int, int]:
    """پیشرفت کارت با روز سنجیده می‌شود؛ شمردن سطرهای یک حساب پرگردش خودش به اندازهٔ گزارش زمان می‌برد."""
    since = card.sel.since
    return (reached - since).days + 1, max((card.sel.to - since).days + 1, 1)


async def _journal_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    legal, locale = body.kind == "legal", uow.ctx.locale
    book = await _books.open(uow, _range(body, closing=True), legal=legal, level=body.level)
    columns = [
        _Column("permanent_no" if legal else "reference_no", 14),
        _Column("date", 14),
        _Column("code", 14),
        _Column("name", _WIDE),
        _Column("debit", _AMOUNT),
        _Column("credit", _AMOUNT),
        _Column("description", 48),
    ]
    title = text_of("journal-book" if legal else "journal-book.operational", locale)
    yield _head(uow, title, book.frame.basis(), columns)
    since, debit, credit = book.sel.since, Decimal(0), Decimal(0)
    whole = max((book.sel.to - since).days + 1, 1)
    async for vouchers in _books.stream_journal(uow, book):
        table: list[Cells] = []
        for voucher in vouchers:
            for entry in voucher.entries:
                debit, credit = debit + entry.debit, credit + entry.credit
                table.append(
                    [
                        voucher.permanent_no if legal else voucher.reference_no,
                        sheet_day(voucher.journal_date),
                        entry.account.code,
                        entry.account.name,
                        entry.debit,
                        entry.credit,
                        voucher.description,
                    ]
                )
        yield SheetRows(table, done=((vouchers[-1].journal_date - since).days + 1, whole))
    yield SheetRows([[text_of("total", locale), None, None, None, debit, credit]], bold=True)


async def _general_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    locale = uow.ctx.locale
    book = await _books.open(uow, _range(body, closing=True), legal=True)
    accounts = await _books.accounts(uow, book, body.account_ids[0] if body.account_ids else None)
    columns = [
        _Column("code", 14),
        _Column("name", _WIDE),
        _Column("date", 14),
        _Column("permanent_no", 14),
        _Column("description", 48),
        _Column("debit", _AMOUNT),
        _Column("credit", _AMOUNT),
        _Column("balance", _AMOUNT),
        _Column("side", 8),
    ]
    yield _head(uow, text_of("general-ledger-book", locale), book.frame.basis(), columns, await _filters(uow, body))
    for index, account in enumerate(accounts, start=1):
        node = account.node
        if account.opening:
            opening = _balance(RunningBalance.of(account.opening, None), locale)
            label = text_of("opening_balance", locale)
            yield SheetRows([[node.code, node.name, None, None, label, None, None, *opening]])
        async for rows in _books.stream_account(uow, book, account):
            yield SheetRows(
                [
                    [
                        node.code,
                        node.name,
                        sheet_day(row.journal_date),
                        row.permanent_no,
                        row.description,
                        row.debit,
                        row.credit,
                        *_balance(row.balance, locale),
                    ]
                    for row in rows
                ],
                done=(index - 1, len(accounts)),
            )
        closing = _balance(RunningBalance.of(account.opening + account.turnover, None), locale)
        turnover = account.turnover
        yield SheetRows(
            [[node.code, node.name, None, None, text_of("total", locale), turnover.debit, turnover.credit, *closing]],
            bold=True,
            done=(index, len(accounts)),
        )


async def _statement_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    locale = uow.ctx.locale
    found = await _statements.evaluate(
        uow,
        body.template_code or "",
        _range(body, closing=False),
        version=body.template_version,
        comparative=body.comparative,
    )
    previous = found.previous
    columns = [_Column("title", 60), _Column("this_year", _AMOUNT)]
    if previous is not None:
        columns.append(_Column("previous_year", _AMOUNT))
    template = found.template
    head = _head(uow, template.name, found.basis, columns, [("template", f"{template.code} {template.version}")])
    if previous is not None:
        head.columns[-1] += f" ({previous.fiscal_year_code})"
    yield head
    for row in found.rows:
        cells: Cells = ["    " * row.indent + row.label, row.value]
        if previous is not None:
            cells.append(row.previous)
        yield SheetRows([cells], bold=row.row_type != "accounts")
    if missing := [item for item in found.unplaced if item.has_balance]:
        yield SheetRows([[]])
        yield SheetRows(
            [
                [f"{text_of(f'unplaced.{item.problem}', locale)}: {item.account.code} {item.account.name}"]
                for item in missing
            ]
        )


async def _abnormal_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    locale = uow.ctx.locale
    found = await _balances.abnormal(uow, _range(body, closing=False))
    columns = [
        _Column("code", 14),
        _Column("name", _WIDE),
        _Column("nature", 14),
        _Column("closing_debit", _AMOUNT),
        _Column("closing_credit", _AMOUNT),
    ]
    yield _head(uow, text_of("abnormal-balances", locale), found.basis, columns)
    rows: list[Cells] = [
        [r.account_code, r.account_name, text_of(r.nature, locale), r.balance.debit, r.balance.credit]
        for r in found.data
    ]
    for batch in _batches(rows):
        yield batch


async def _control_sheet(uow: UnitOfWork, body: ReportExportIn) -> AsyncIterator[SheetPart]:
    locale = uow.ctx.locale
    found = await _statements.reconcile(uow, _range(body, closing=False))
    columns = [
        _Column("code", 14),
        _Column("name", _WIDE),
        _Column("state", 14),
        _Column("detail_code", 14),
        _Column("detail_name", _WIDE),
        _Column("currency", 8),
        *(_Column(n, _AMOUNT) for n in ("ledger", "subledger", "ledger_in_currency", "subledger_in_currency")),
    ]
    yield _head(uow, text_of("control-reconciliation", locale), found.basis, columns)
    rows: list[Cells] = []
    for control in found.data:
        account: Cells = [control.account.code, control.account.name, text_of(f"state.{control.state}", locale)]
        rows.append([*account, None, None, None, control.balance])
        rows += (
            [
                *account,
                *_detail(d.dimension),
                d.currency,
                d.ledger,
                d.subledger,
                d.ledger_in_currency,
                d.subledger_in_currency,
            ]
            for d in control.differences
        )
    for batch in _batches(rows):
        yield batch


_SHEETS: Final[dict[ReportCode, Callable[[UnitOfWork, ReportExportIn], AsyncIterator[SheetPart]]]] = {
    "trial-balance": _trial_sheet,
    "account-ledger": _card_sheet,
    "journal-book": _journal_sheet,
    "general-ledger-book": _general_sheet,
    "statement": _statement_sheet,
    "abnormal-balances": _abnormal_sheet,
    "control-reconciliation": _control_sheet,
}
