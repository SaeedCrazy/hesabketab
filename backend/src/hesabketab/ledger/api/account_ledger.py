"""کارت حساب و کارت تفصیلی: ماندهٔ ابتدا، سطرها با ماندهٔ جاری و ماندهٔ پایان (۰۳ §۵-۱۱).

ماندهٔ پیش از نخستین سطر هر صفحه از نو حساب می‌شود و در cursor نیست؛ پس هر صفحه، از هر جهت که به آن برسند، همان مانده را
نشان می‌دهد.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money import Amount, Rate
from hesabketab.ledger.api.journal_access import JOURNAL_READ
from hesabketab.ledger.api.reporting import (
    Frame,
    PageRequest,
    ReportBasis,
    ReportRange,
    TwoWayPage,
    branch_names,
    dimension_filter,
    open_frame,
)
from hesabketab.ledger.api.trial_balance import DebitCredit, ReportBranch, ReportDimension, accounts_below
from hesabketab.ledger.domain.reporting import Chart, Sides, Turnover
from hesabketab.ledger.infra.account_ledger import AccountLedgerRepository, LinePosition
from hesabketab.ledger.infra.balances import Selection, movements
from hesabketab.ledger.infra.reports import ReportRepository
from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = [
    "AccountLedger",
    "AccountLedgerAsk",
    "AccountLedgerQuery",
    "AccountLedgerRow",
    "ReportAccount",
    "RunningBalance",
]

_ONE_DAY: Final = timedelta(days=1)
_reports = ReportRepository()
_ledger = AccountLedgerRepository()


class ReportAccount(Dto):
    id: UUID
    code: str
    name: str


class RunningBalance(Dto):
    amount: Amount = Field(description="Always zero or more; `side` says which side it is on.")
    side: Literal["debit", "credit"] | None = Field(description="Null when the balance is zero.")
    in_currency: Amount | None = Field(description="Debit minus credit in the asked currency; only with `currency`.")

    @classmethod
    def of(cls, base: Sides, txn: Sides | None) -> RunningBalance:
        net = base.net
        side: Literal["debit", "credit"] | None = "debit" if net > 0 else "credit" if net < 0 else None
        return cls(amount=abs(net), side=side, in_currency=None if txn is None else txn.net)


class AccountLedgerRow(Dto):
    line_id: UUID
    journal_id: UUID
    journal_visible: bool = Field(
        description="False when the voucher has lines in a branch that you do not see, so it cannot be opened."
    )
    journal_date: date
    reference_no: int
    reference_text: str | None
    permanent_no: int | None
    journal_type: str
    status: str
    journal_description: str
    source_module: str
    source_doc_type: str | None
    source_doc_id: UUID | None
    source_doc_no: str | None
    line_no: int
    description: str | None
    account: ReportAccount
    dimensions: list[ReportDimension] = Field(
        description="As they stand today: a merged value shows the value it went into."
    )
    branch: ReportBranch | None
    currency: str
    exchange_rate: Rate
    debit: Amount
    credit: Amount
    debit_in_currency: Amount
    credit_in_currency: Amount
    balance: RunningBalance = Field(description="After this line.")


class AccountLedger(Dto):
    basis: ReportBasis
    accounts: list[ReportAccount] = Field(description="The asked accounts. Accounts below a group are included.")
    dimensions: list[ReportDimension] = Field(description="The asked values.")
    opening: RunningBalance = Field(description="Before `from_date`, opening voucher included.")
    turnover: DebitCredit = Field(description="Of the whole range, not of this page.")
    closing: RunningBalance
    carried: RunningBalance = Field(description="Before the first line of this page.")
    rows: list[AccountLedgerRow]
    page: TwoWayPage


@dataclass(frozen=True, slots=True)
class AccountLedgerAsk:
    range: ReportRange
    accounts: Sequence[UUID] = ()
    dimensions: Sequence[UUID] = ()
    branches: Sequence[UUID] = ()
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class Card:
    """کارت باز: صافی و جمع‌های کل بازه."""

    frame: Frame
    chart: Chart
    sel: Selection
    base: Turnover
    txn: Turnover | None

    def before(self) -> tuple[Sides, Sides | None]:
        return self.base.before, self.txn.before if self.txn else None


class AccountLedgerQuery:
    async def get(self, uow: UnitOfWork, ask: AccountLedgerAsk, page: PageRequest) -> AccountLedger:
        card = await self.open(uow, ask)
        at = None if page.at is None else LinePosition(*page.at)
        found = await _ledger.rows(uow, card.sel, at=at, backward=page.backward, limit=page.limit + 1)
        rows, two_way = page.two_way(found, LinePosition.of)
        base, txn = await self._carried(uow, card, rows, at, backward=page.backward)
        carried = RunningBalance.of(base, txn)
        shown = await self._shown(uow, card, rows, base, txn)
        if any(not row.journal_visible for row in shown):
            card.frame.note("hidden_vouchers")
        names = await _reports.values(uow, ask.dimensions)
        return AccountLedger(
            basis=card.frame.basis(),
            accounts=[
                ReportAccount(id=n.id, code=n.code, name=n.name)
                for n in map(card.chart.nodes.__getitem__, ask.accounts)
            ],
            dimensions=[_dimension(names[i]) for i in ask.dimensions],
            opening=RunningBalance.of(*card.before()),
            turnover=DebitCredit.of(card.base.during),
            closing=RunningBalance.of(card.base.cumulative, card.txn.cumulative if card.txn else None),
            carried=carried,
            rows=shown,
            page=two_way,
        )

    async def open(self, uow: UnitOfWork, ask: AccountLedgerAsk) -> Card:
        if not ask.accounts and not ask.dimensions:
            raise ProblemError(ErrorCode.LEDGER_REPORT_ACCOUNT_OR_DIMENSION_REQUIRED)
        frame = await open_frame(uow, ask.range)
        chart = await _reports.chart(uow, frame.company_id)
        sel = frame.selection(
            accounts=accounts_below(chart, ask.accounts),
            dims=await dimension_filter(uow, ask.dimensions),
            branches=list(ask.branches) or None,
            currency=ask.currency,
        )
        base, txn = await _total(uow, sel, frame)
        return Card(frame, chart, sel, base, txn if ask.currency is not None else None)

    async def stream(self, uow: UnitOfWork, card: Card, *, chunk: int = 1000) -> AsyncIterator[list[AccountLedgerRow]]:
        """همهٔ سطرها برای خروجی اکسل، تکه به تکه با ماندهٔ جاری پیوسته."""
        base, txn = card.before()
        at: LinePosition | None = None
        while True:
            rows = await _ledger.rows(uow, card.sel, at=at, backward=False, limit=chunk)
            if not rows:
                return
            yield await self._shown(uow, card, rows, base, txn)
            for row in rows:
                base, txn = _after(row, base, txn)
            at = LinePosition.of(rows[-1])

    async def _carried(
        self, uow: UnitOfWork, card: Card, rows: Sequence[RowMapping], at: LinePosition | None, *, backward: bool
    ) -> tuple[Sides, Sides | None]:
        """ماندهٔ پیش از نخستین سطر صفحه. صفحهٔ خالی در پایان کارت ماندهٔ پایان را دارد و در آغازش ماندهٔ ابتدا را."""
        opening = card.before()
        if at is None and not backward:
            return opening
        if not rows:
            if backward:
                return opening
            return card.base.cumulative, card.txn.cumulative if card.txn else None
        first = LinePosition.of(rows[0])
        base, txn = await _ledger.same_day(uow, card.sel, first)
        base, txn = base + opening[0], txn + (opening[1] or Sides())
        if first.day > card.sel.since:
            earlier = replace(card.sel, to=first.day - _ONE_DAY)
            until, until_txn = await _total(uow, earlier, card.frame)
            base, txn = base + until.during, txn + until_txn.during
        return base, txn if card.txn else None

    async def _shown(
        self, uow: UnitOfWork, card: Card, rows: Sequence[RowMapping], base: Sides, txn: Sides | None
    ) -> list[AccountLedgerRow]:
        scope = await _may_open(uow, card.frame.company_id)
        ids = [row["journal_id"] for row in rows]
        visible = await _ledger.visible(uow, ids, scope) if scope is not None else set()
        dims = await _reports.values(uow, {row[slot] for row in rows for slot in DIMS if row[slot]})
        branches = await branch_names(uow, card.frame.company_id) if any(row["branch_id"] for row in rows) else {}
        shown = []
        for row in rows:
            base, txn = _after(row, base, txn)
            node = card.chart[row["account_id"]]
            branch = branches.get(row["branch_id"])
            shown.append(
                AccountLedgerRow(
                    line_id=row["id"],
                    journal_visible=row["journal_id"] in visible,
                    account=ReportAccount(id=node.id, code=node.code, name=node.name),
                    dimensions=[_dimension(dims[row[slot]]) for slot in DIMS if row[slot]],
                    branch=ReportBranch(id=branch.id, code=branch.code, name=branch.name) if branch else None,
                    debit=row["debit_base"],
                    credit=row["credit_base"],
                    debit_in_currency=row["debit_txn"],
                    credit_in_currency=row["credit_txn"],
                    balance=RunningBalance.of(base, txn),
                    **{name: row[name] for name in _SAME},
                )
            )
        return shown


_SAME: Final = (
    "journal_id", "journal_date", "reference_no", "reference_text", "permanent_no", "journal_type", "status",
    "journal_description", "source_module", "source_doc_type", "source_doc_id", "source_doc_no", "line_no",
    "description", "currency", "exchange_rate",
)  # fmt: skip


async def _may_open(uow: UnitOfWork, company_id: UUID) -> ScopeFilter | None:
    """کسی که مجوز دیدن سند را در این شرکت ندارد کارت را می‌بیند ولی سندی برایش باز نمی‌شود."""
    if not await current_authorizer().holds(uow, JOURNAL_READ):
        return None
    scope = await current_authorizer().scope_filter(uow, JOURNAL_READ)
    here = any("company_id" not in grant or company_id in grant["company_id"] for grant in scope.grants)
    return scope if here or scope.is_unrestricted else None


async def _total(uow: UnitOfWork, sel: Selection, frame: Frame) -> tuple[Turnover, Turnover]:
    base, txn = Turnover(), Turnover()
    for movement in await movements(uow, sel, frame.periods, currencies=True):
        base, txn = base + movement.base, txn + movement.txn
    return base, txn


def _after(row: Any, base: Sides, txn: Sides | None) -> tuple[Sides, Sides | None]:
    base += Sides(Decimal(row["debit_base"]), Decimal(row["credit_base"]))
    return base, None if txn is None else txn + Sides(Decimal(row["debit_txn"]), Decimal(row["credit_txn"]))


def _dimension(row: RowMapping) -> ReportDimension:
    return ReportDimension(id=row["target_id"], type_code=row["type_code"], code=row["code"], name=row["name"])
