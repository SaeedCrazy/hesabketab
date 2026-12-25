"""تراز آزمایشی ۲، ۴، ۶ و ۸ ستونی در هر سطح، به تفکیک تفصیلی، شعبه یا ارز، و ماندهٔ یک شخص (۰۳ §۵-۱۱؛ INV-LED-32).

تراز از سطل‌های مانده ساخته می‌شود و حساب‌ها با درخت امروز جمع می‌شوند. هر ستون تراز از همان چهار عدد هر حساب
می‌آید (`domain/reporting.py`)، پس ۲، ۴، ۶ و ۸ ستونی همیشه با هم می‌خوانند.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Final, Literal, NamedTuple, TypedDict
from uuid import UUID

from pydantic import Field, computed_field
from sqlalchemy import RowMapping, select

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money import Amount
from hesabketab.ledger.api.reporting import (
    Frame,
    ReportBasis,
    ReportRange,
    branch_names,
    dimension_filter,
    open_frame,
)
from hesabketab.ledger.domain.reporting import AccountNode, Chart, Sides, Turnover
from hesabketab.ledger.infra.balances import Movement, Selection, movements
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.reports import ReportRepository
from hesabketab.ledger.infra.tables_master import DIMENSION_VALUE
from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = [
    "AbnormalBalance",
    "AbnormalBalances",
    "BalanceQuery",
    "Breakdown",
    "DebitCredit",
    "PartyBalance",
    "ReportBranch",
    "ReportDimension",
    "TrialBalance",
    "TrialBalanceAsk",
    "TrialBalanceQuery",
    "TrialBalanceRow",
]

type Breakdown = Literal["none", "dimension", "branch", "currency"]
type ColumnCount = Literal[2, 4, 6, 8]
MAX_ROWS: Final = 5000
_reports = ReportRepository()
_calendar = CalendarRepository()


class DebitCredit(Dto):
    debit: Amount
    credit: Amount

    @classmethod
    def of(cls, sides: Sides) -> DebitCredit:
        return cls(debit=sides.debit, credit=sides.credit)


class ReportDimension(Dto):
    id: UUID = Field(description="The value that stands today; a merged value is shown as the value it went into.")
    type_code: str
    code: str
    name: str


class ReportBranch(Dto):
    id: UUID
    code: str
    name: str


class TrialBalanceRow(Dto):
    account_id: UUID
    account_code: str
    account_name: str
    level: int
    is_group: bool
    is_memo: bool = Field(description="A memo account. It has its own totals.")
    dimension: ReportDimension | None = Field(description="Null when the line has no value of the asked type.")
    branch: ReportBranch | None
    currency: str | None = Field(description="Only with `breakdown=currency`.")
    opening: DebitCredit | None = Field(description="With 6 or 8 columns.")
    turnover: DebitCredit | None = Field(description="With 4, 6 or 8 columns.")
    cumulative: DebitCredit | None = Field(description="Turnover from the start of the year. With 8 columns.")
    closing: DebitCredit
    closing_in_currency: DebitCredit | None = Field(description="Closing balance in the currency of the row.")
    against_nature: bool = Field(description="The balance is on the wrong side for this account.")


class TrialBalanceTotals(Dto):
    opening: DebitCredit | None
    turnover: DebitCredit | None
    cumulative: DebitCredit | None
    closing: DebitCredit

    @computed_field  # type: ignore[prop-decorator]
    @property
    def balanced(self) -> bool:
        pairs = (self.opening, self.turnover, self.cumulative, self.closing)
        return all(pair.debit == pair.credit for pair in pairs if pair is not None)


class TrialBalance(Dto):
    basis: ReportBasis
    columns: ColumnCount
    level: int | None
    breakdown: Breakdown
    rows: list[TrialBalanceRow]
    row_count: int = Field(description="All rows. More than the rows here when the report was cut.")
    totals: TrialBalanceTotals = Field(description="Of all rows except memo accounts.")
    memo_totals: TrialBalanceTotals | None = Field(description="Of memo accounts; null when none has turnover.")


@dataclass(frozen=True, slots=True)
class TrialBalanceAsk:
    range: ReportRange
    columns: ColumnCount = 4
    level: int | None = None  # None: خود حساب‌های سندپذیر
    opening_as: Literal["net", "gross"] = "net"
    breakdown: Breakdown = "none"
    dimension_type_id: UUID | None = None
    accounts: Sequence[UUID] = ()  # حساب گروه یعنی همهٔ زیرحساب‌هایش
    dimensions: Sequence[UUID] = ()
    branches: Sequence[UUID] = ()
    currency: str | None = None


@dataclass(slots=True)
class Line:
    """یک ردیف تراز پیش از ستون‌بندی."""

    account: AccountNode
    key: UUID | str | None
    base: Turnover = field(default_factory=Turnover)
    txn: Turnover = field(default_factory=Turnover)


class TrialBalanceQuery:
    async def get(self, uow: UnitOfWork, ask: TrialBalanceAsk) -> TrialBalance:
        """پاسخ صفحه: دست‌بالا ۵۰۰۰ ردیف، با جمع همهٔ ردیف‌ها و یادداشت بریده شدن."""
        frame = await open_frame(uow, ask.range)
        rows, totals, memo = await self.table(uow, frame, ask)
        if len(rows) > MAX_ROWS:
            frame.note("rows_truncated", rows=len(rows), shown=MAX_ROWS)
        return TrialBalance(
            basis=frame.basis(),
            columns=ask.columns,
            level=ask.level,
            breakdown=ask.breakdown,
            rows=rows[:MAX_ROWS],
            row_count=len(rows),
            totals=totals,
            memo_totals=memo,
        )

    async def table(
        self, uow: UnitOfWork, frame: Frame, ask: TrialBalanceAsk
    ) -> tuple[list[TrialBalanceRow], TrialBalanceTotals, TrialBalanceTotals | None]:
        """همهٔ ردیف‌ها و جمع‌ها؛ خروجی اکسل هم از همین‌جاست."""
        chart = await _reports.chart(uow, frame.company_id)
        lines = await self._lines(uow, frame, chart, ask)
        shown = await self._rows(uow, frame, chart, ask, lines)
        plain = [line for line in lines if not line.account.is_memo]
        memo = [line for line in lines if line.account.is_memo]
        return shown, _totals(plain, ask), _totals(memo, ask) if memo else None

    async def _lines(self, uow: UnitOfWork, frame: Frame, chart: Chart, ask: TrialBalanceAsk) -> list[Line]:
        by = await split_column(uow, ask)
        sel = frame.selection(
            accounts=accounts_below(chart, ask.accounts),
            dims=await dimension_filter(uow, ask.dimensions),
            branches=list(ask.branches) or None,
            currency=ask.currency,
        )
        currencies = by == "currency" or ask.currency is not None
        found = await movements(uow, sel, frame.periods, (by,) if by else (), currencies=currencies)
        today = await _reports.values(uow, {m.by[0] for m in found if m.by[0]}) if ask.breakdown == "dimension" else {}
        lines: dict[tuple[UUID, Any], Line] = {}
        for movement in found:
            account = chart.at_level(movement.account_id, ask.level)
            key = movement.by[0] if by else None
            if key in today:
                key = today[key]["target_id"]
            line = lines.setdefault((account.id, key), Line(account, key))
            line.base += movement.base
            line.txn += movement.txn
        return [line for line in lines.values() if line.base or line.txn]

    async def _rows(
        self, uow: UnitOfWork, frame: Frame, chart: Chart, ask: TrialBalanceAsk, lines: list[Line]
    ) -> list[TrialBalanceRow]:
        keys = {line.key for line in lines if line.key is not None}
        dims: dict[UUID, ReportDimension] = {}
        branches: dict[UUID, ReportBranch] = {}
        if ask.breakdown == "dimension":
            dims = {
                i: ReportDimension(id=row["target_id"], type_code=row["type_code"], code=row["code"], name=row["name"])
                for i, row in (await _reports.values(uow, [k for k in keys if isinstance(k, UUID)])).items()
            }
        elif ask.breakdown == "branch":
            names = await branch_names(uow, frame.company_id)
            branches = {i: ReportBranch(id=i, code=b.code, name=b.name) for i, b in names.items()}
        rows = [_row(line, ask, dims, branches) for line in lines]

        def place(row: TrialBalanceRow) -> tuple[Any, ...]:
            split = row.dimension or row.branch
            return *chart.path(row.account_id), row.is_group, split.code if split else "", row.currency or ""

        return sorted(rows, key=lambda row: (place(row), row.account_id))


class AbnormalBalance(Dto):
    account_id: UUID
    account_code: str
    account_name: str
    nature: str = Field(description="The side where the balance of this account should be: `debit` or `credit`.")
    balance: DebitCredit


class AbnormalBalances(Dto):
    basis: ReportBasis
    data: list[AbnormalBalance] = Field(description="Only a warning: nothing is stopped because of it.")


class PartyBalance(Dto):
    """ماندهٔ یک شخص در یک حساب و یک ارز."""

    account_id: UUID
    account_code: str
    account_name: str
    account_role: str | None
    currency: str
    balance: Amount = Field(description="In the base currency. Positive means that the party owes you.")
    balance_in_currency: Amount


class BalanceQuery:
    async def abnormal(self, uow: UnitOfWork, asked: ReportRange) -> AbnormalBalances:
        """حساب‌هایی که ماندهٔ پایان بازه‌شان خلاف ماهیتشان است: صندوق بستانکار، فروش بدهکار و مانند آن."""
        frame = await open_frame(uow, asked)
        chart = await _reports.chart(uow, frame.company_id)
        found = await movements(uow, frame.selection(), frame.periods)
        rows = [
            AbnormalBalance(
                account_id=node.id,
                account_code=node.code,
                account_name=node.name,
                nature=node.nature,
                balance=DebitCredit.of(movement.base.closing),
            )
            for movement in found
            if movement.base.against((node := chart[movement.account_id]).nature)
        ]
        return AbnormalBalances(basis=frame.basis(), data=sorted(rows, key=lambda row: row.account_code))

    async def party_balance(
        self, uow: UnitOfWork, company_id: UUID, party_id: UUID, *, as_of: date, account_role: str | None = None
    ) -> list[PartyBalance]:
        """ماندهٔ یک شخص در هر حساب و ارز تا پایان `as_of`، از همهٔ شعبه‌ها.

        برای ماژول‌های دیگر است (سقف اعتبار مشتری، تسویه)، پس مجوز را فراخوان می‌سنجد: صندوق‌داری که مجوز گزارش ندارد هم
        باید بداند مشتری از سقف گذشته است. سالی که افتتاحیه‌اش هنوز ثبت نشده ماندهٔ سال پیش را هم می‌گیرد؛ وگرنه بدهی
        مشتری روز اول فروردین صفر دیده می‌شد.
        """
        year = await _calendar.year_of_date(uow, company_id, as_of)
        if year is None:
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE)
        stmt = select(DIMENSION_VALUE.c.id).where(
            DIMENSION_VALUE.c.source_module == "parties", DIMENSION_VALUE.c.source_entity_id == party_id
        )
        values = list(await uow.session.scalars(stmt))
        if not values:
            return []
        chart = await _reports.chart(uow, company_id)
        start = year["start_date"]
        sel = Selection(
            company_id=company_id,
            year_id=year["id"],
            year_start=start,
            since=start,
            to=as_of,
            dims=await dimension_filter(uow, values),
            accounts=None if account_role is None else [n.id for n in chart.nodes.values() if n.role == account_role],
            everyone=True,
        )
        total: dict[tuple[UUID, str], Line] = {}
        for movement in await self._since_opening(uow, year, sel):
            key = (movement.account_id, movement.by[0])
            line = total.setdefault(key, Line(chart[movement.account_id], movement.by[0]))
            line.base += movement.base
            line.txn += movement.txn
        rows = [
            PartyBalance(
                account_id=line.account.id,
                account_code=line.account.code,
                account_name=line.account.name,
                account_role=line.account.role,
                currency=str(line.key),
                balance=line.base.cumulative.net,
                balance_in_currency=line.txn.cumulative.net,
            )
            for line in total.values()
            if line.base.cumulative.net or line.txn.cumulative.net
        ]
        return sorted(rows, key=lambda row: (row.account_code, row.currency))

    async def _since_opening(self, uow: UnitOfWork, year: RowMapping, sel: Selection) -> list[Movement]:
        periods = await _calendar.periods(uow, [year["id"]])
        found = await movements(uow, sel, periods, ("currency",), currencies=True)
        while year["opening_state"] == "pending" and year["previous_year_id"] is not None:
            before = await _calendar.year(uow, year["previous_year_id"])
            if before is None:
                break
            year = before
            earlier = replace(
                sel, year_id=year["id"], year_start=year["start_date"], since=year["start_date"], to=year["end_date"]
            )
            periods = await _calendar.periods(uow, [year["id"]])
            found += await movements(uow, earlier, periods, ("currency",), currencies=True)
        return found


def accounts_below(chart: Chart, accounts: Iterable[UUID]) -> list[UUID] | None:
    """حساب‌های سندپذیر زیر حساب‌های خواسته‌شده؛ None یعنی همه. حسابی که مال این شرکت نیست ۴۰۴ است."""
    wanted = list(accounts)
    if not wanted:
        return None
    if any(account not in chart.nodes for account in wanted):
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return sorted({leaf for account in wanted for leaf in chart.posting_below(account)})


class _Shown(TypedDict):
    opening: DebitCredit | None
    turnover: DebitCredit | None
    cumulative: DebitCredit | None
    closing: DebitCredit


async def split_column(uow: UnitOfWork, ask: TrialBalanceAsk) -> str | None:
    if ask.breakdown == "none":
        return None
    if ask.breakdown != "dimension":
        return "branch_id" if ask.breakdown == "branch" else "currency"
    types = await _reports.dimension_types(uow)
    if ask.dimension_type_id is None:
        raise ProblemError(ErrorCode.LEDGER_REPORT_DIMENSION_TYPE_REQUIRED)
    if ask.dimension_type_id not in types:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    slot: int = types[ask.dimension_type_id]["slot"]
    return DIMS[slot - 1]


class _Columns(NamedTuple):
    """جفت‌های بدهکار و بستانکار یک ردیف. `None`: این تعداد ستون آن را ندارد."""

    closing: Sides
    turnover: Sides | None
    opening: Sides | None
    cumulative: Sides | None

    @classmethod
    def of(cls, turnover: Turnover, ask: TrialBalanceAsk) -> _Columns:
        """دو ستون: فقط ماندهٔ پایان؛ چهار: با گردش؛ شش: با ابتدا؛ هشت: با گردش از آغاز سال."""
        opening = turnover.before if ask.opening_as == "gross" else turnover.opening
        rest = (turnover.during, opening, turnover.cumulative)
        wanted = ask.columns // 2 - 1
        return cls(turnover.closing, *(sides if at < wanted else None for at, sides in enumerate(rest)))

    def plus(self, other: _Columns) -> _Columns:
        def add(name: str) -> Sides | None:
            a, b = getattr(self, name), getattr(other, name)
            return None if a is None or b is None else a + b

        return _Columns(self.closing + other.closing, add("turnover"), add("opening"), add("cumulative"))

    def shown(self) -> _Shown:
        opening, turnover, cumulative = (
            None if s is None else DebitCredit.of(s) for s in (self.opening, self.turnover, self.cumulative)
        )
        return _Shown(opening=opening, turnover=turnover, cumulative=cumulative, closing=DebitCredit.of(self.closing))


def _row(
    line: Line, ask: TrialBalanceAsk, dims: dict[UUID, ReportDimension], branches: dict[UUID, ReportBranch]
) -> TrialBalanceRow:
    node = line.account
    key = line.key if isinstance(line.key, UUID) else None
    currency = ask.breakdown == "currency" or ask.currency is not None
    return TrialBalanceRow(
        account_id=node.id,
        account_code=node.code,
        account_name=node.name,
        level=node.level,
        is_group=node.kind == "group",
        is_memo=node.is_memo,
        dimension=dims.get(key) if key else None,
        branch=branches.get(key) if key else None,
        currency=(str(line.key) if ask.breakdown == "currency" else ask.currency) if currency else None,
        **_Columns.of(line.base, ask).shown(),
        closing_in_currency=DebitCredit.of(line.txn.closing) if currency else None,
        against_nature=line.base.against(node.nature),
    )


def _totals(lines: Iterable[Line], ask: TrialBalanceAsk) -> TrialBalanceTotals:
    """جمع همان عددهایی که در ردیف‌ها آمده است."""
    total = _Columns.of(Turnover(), ask)
    for line in lines:
        total = total.plus(_Columns.of(line.base, ask))
    return TrialBalanceTotals(**total.shown())
