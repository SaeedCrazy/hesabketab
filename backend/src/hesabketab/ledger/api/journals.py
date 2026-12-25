"""نمایش سند و پیش‌نویس (۰۳ §۶-۲).

پیش‌نویس و سندی که از آن ساخته می‌شود یک شناسه و یک شکل پاسخ دارند؛ `kind` و `status` می‌گوید کدام است. سندی که حتی یک سطرش
در شعبه‌ای بیرون از دامنهٔ کاربر است، نه در فهرست می‌آید و نه باز می‌شود (INV-LED-38).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field
from sqlalchemy import ColumnElement, RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.money import Amount, AmountUnit, Qty, Rate
from hesabketab.ledger.api.journal_access import JOURNAL_READ, sees_company, sees_voucher
from hesabketab.ledger.infra.company import base_currency_of
from hesabketab.ledger.infra.drafts import DraftRepository
from hesabketab.ledger.infra.journals import VOUCHERS, JournalRepository
from hesabketab.ledger.infra.tables_posting import DIMS, JOURNAL_LINE

__all__ = [
    "JournalLineOut",
    "JournalOut",
    "JournalQuery",
    "JournalRow",
    "JournalStatus",
    "LineDimensionOut",
]

type JournalStatus = Literal["editing", "pending_approval", "approved", "temporary", "permanent", "voided"]
SHOWN_LINES: Final = 2000  # سند بلندتر بقیهٔ سطرهایش را صفحه‌به‌صفحه می‌دهد

_V = VOUCHERS.c
_SCOPE: Final = ScopedQuery(JOURNAL_READ, ScopeColumns(company_id=_V.company_id, branch_id=_V.branch_id))
JOURNALS = KeysetQuery(
    SortSpec(
        {"journal_date": _V.journal_date, "recorded_at": _V.recorded_at},
        id=_V.id,
        default="-journal_date",
    ),
    FilterSpec(
        {
            "journal_date": ranged(_V.journal_date, date),
            "status": choice(_V.status, JournalStatus),
            "journal_type": choice(_V.journal_type, str),
            "reference_no": ranged(_V.reference_no, int, nullable=True),
            "permanent_no": ranged(_V.permanent_no, int, nullable=True),
            "source_module": choice(_V.source_module, str),
            "source_doc_type": choice(_V.source_doc_type, str, nullable=True),
            "source_doc_id": choice(_V.source_doc_id, UUID, nullable=True),
        }
    ),
)
LINES = KeysetQuery(SortSpec({"line_no": JOURNAL_LINE.c.line_no}, id=JOURNAL_LINE.c.id, default="line_no"))


class LineDimensionOut(Dto):
    type_code: str
    value_id: UUID
    code: str
    name: str


class JournalLineOut(Dto):
    line_no: int
    account_id: UUID | None = Field(description="null only on an unfinished draft line.")
    account_code: str | None
    account_name: str | None
    branch_id: UUID | None = Field(description="null: the branch of the voucher.")
    dimensions: list[LineDimensionOut]
    currency: str | None = Field(description="null on a draft: the base currency of the fiscal year.")
    exchange_rate: Rate | None = Field(description="null on a draft: the rate of the voucher date.")
    rate_type: str | None
    debit: Amount = Field(description="In the currency of the line.")
    credit: Amount
    debit_base: Amount | None = Field(description="In the base currency; null until the draft is posted.")
    credit_base: Amount | None
    line_kind: Literal["normal", "rounding", "base_adjustment"]
    is_memo: bool
    quantity: Qty | None
    description: str | None
    posting_key: str | None
    source_line_ref: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any], values: Mapping[UUID, RowMapping]) -> Self:
        found = [values[value_id] for name in DIMS if (value_id := row[name]) is not None]
        same = (name for name in cls.model_fields if name not in {"dimensions", "debit", "credit"})
        return cls(
            **{name: row[name] for name in same},
            debit=row["debit_txn"],
            credit=row["credit_txn"],
            dimensions=[
                LineDimensionOut(type_code=v["type_code"], value_id=v["id"], code=v["code"], name=v["name"])
                for v in found
            ],
        )


class JournalRow(Dto):
    """یک ردیف فهرست: سند ثبت‌شده یا پیش‌نویس."""

    id: UUID = Field(description="A draft keeps its id when it is posted.")
    kind: Literal["draft", "journal"]
    status: JournalStatus
    company_id: UUID
    branch_id: UUID | None
    journal_date: date
    journal_type: str
    reference_no: int | None = Field(description="Gapless in a fiscal year of the company; null for a draft.")
    reference_text: str | None
    permanent_no: int | None = Field(description="Given when the period is finalized.")
    daily_no: int | None
    description: str
    source_module: str
    source_doc_type: str | None
    source_doc_id: UUID | None
    source_doc_no: str | None
    base_currency: str | None
    total_debit_base: Amount | None = Field(description="Equal to the credit side; null for a draft.")
    line_count: int
    author_id: UUID | None = Field(description="Who posted the voucher, or who made the draft.")
    recorded_at: AwareDatetime
    reviewed_at: AwareDatetime | None
    legacy_ref: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class JournalOut(JournalRow):
    row_version: int
    fiscal_year_id: UUID | None = None
    period_id: UUID | None = None
    source_event: str | None = None
    soft_close_override: bool = False
    reversal_of_journal_id: UUID | None = None
    reversed_by_journal_id: UUID | None = None
    void_of_journal_id: UUID | None = None
    voided_by_journal_id: UUID | None = None
    void_reason: str | None = None
    adjusts_journal_id: UUID | None = None
    approval_request_id: UUID | None = None
    reviewed_by: UUID | None = None
    input_amount_unit: AmountUnit | None = None
    created_via: str | None = Field(default=None, description="Only for a draft: who or what made it.")
    edited_by: list[UUID] = Field(default_factory=list, description="Only for a draft: who changed it afterwards.")
    lines: list[JournalLineOut] = Field(
        description=f"The first {SHOWN_LINES} lines; read the rest from `/ledger/journals/{{id}}/lines`."
    )


type Lines = list[JournalLineOut]
_ROW = frozenset(JournalRow.model_fields)
_MORE = tuple(name for name in JournalOut.model_fields if name not in _ROW and name != "lines")


class JournalQuery:
    def __init__(self) -> None:
        self._journals = JournalRepository()
        self._drafts = DraftRepository()

    async def list(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        req: ListRequest,
        *,
        account_id: UUID | None = None,
        dimension_value_id: UUID | None = None,
    ) -> Page[JournalRow]:
        """سندها و پیش‌نویس‌های یک شرکت. حساب گروه یعنی همهٔ زیرحساب‌هایش."""
        stmt = await _SCOPE.apply(uow, self._journals.listing(uow, company_id))
        if await base_currency_of(uow, company_id) is None or not await sees_company(uow, company_id):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        conditions: list[ColumnElement[bool]] = []
        hidden = self._journals.hidden(await current_authorizer().scope_filter(uow, JOURNAL_READ))
        if hidden is not None:
            conditions.append(~hidden)
        if account_id is not None:
            conditions.append(await self._journals.with_account(uow, company_id, account_id))
        if dimension_value_id is not None:
            conditions.append(await self._journals.with_dimension(uow, company_id, dimension_value_id))
        return await JOURNALS.page(uow, stmt.where(*conditions), req, JournalRow.from_row)

    async def get(self, uow: UnitOfWork, voucher_id: UUID) -> JournalOut:
        """سند یا پیش‌نویس با سطرها؛ آنچه کنشگر نمی‌بیند با آنچه نیست یکی است."""
        return await self.shown(uow, await self.visible(uow, voucher_id))

    async def shown(self, uow: UnitOfWork, row: RowMapping) -> JournalOut:
        """همین ردیف با سرسند کامل و سطرها، بی سنجش دوبارهٔ دسترسی."""
        head = await self._head(uow, row)
        stmt = self._lines_of(row).order_by("line_no").limit(SHOWN_LINES)
        lines = list((await uow.session.execute(stmt)).mappings())
        return JournalOut(
            **{name: row[name] for name in _ROW},
            **{name: head[name] for name in _MORE if name in head},
            lines=await self._lines(uow, lines),
        )

    async def lines(self, uow: UnitOfWork, voucher_id: UUID, req: ListRequest) -> Page[JournalLineOut]:
        row = await self.visible(uow, voucher_id)
        if row["kind"] == "draft":  # پیش‌نویس همیشه یک‌جا در `get` می‌آید
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        page = await LINES.page(uow, self._journals.journal_lines(voucher_id), req, dict)
        return Page[JournalLineOut](data=await self._lines(uow, page.data), page=page.page)

    async def by_source(
        self, uow: UnitOfWork, company_id: UUID, source_module: str, source_doc_type: str, source_doc_id: UUID
    ) -> Sequence[JournalRow]:
        """سندهای یک سند مبدأ (فاکتور، دریافت، ...) با برگشت و ابطالشان، به ترتیب ثبت؛ فقط آن‌ها که کنشگر می‌بیند."""
        ids = await self._journals.ids_of_source(uow, company_id, source_module, source_doc_type, source_doc_id)
        rows = await self._journals.rows(uow, ids) if ids else {}
        seen = [
            rows[voucher_id]
            for voucher_id in ids
            if await sees_voucher(uow, company_id, await self._journals.branches(uow, voucher_id))
        ]
        return [JournalRow.from_row(row) for row in seen]

    async def visible(self, uow: UnitOfWork, voucher_id: UUID) -> RowMapping:
        row = (await self._journals.rows(uow, [voucher_id])).get(voucher_id)
        if row is None or not await sees_voucher(
            uow, row["company_id"], await self._journals.branches(uow, voucher_id)
        ):
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        return row

    async def _head(self, uow: UnitOfWork, row: RowMapping) -> RowMapping:
        found = (
            await self._drafts.get(uow, row["id"])
            if row["kind"] == "draft"
            else await self._journals.journal(uow, row["id"])
        )
        if found is None:  # همین حالا ثبت یا حذف شد
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        return found

    def _lines_of(self, row: RowMapping) -> Any:
        source = self._journals.draft_lines if row["kind"] == "draft" else self._journals.journal_lines
        return source(row["id"])

    async def _lines(self, uow: UnitOfWork, lines: Iterable[Mapping[Any, Any]]) -> Lines:
        listed = list(lines)
        ids = {row[name] for row in listed for name in DIMS if row[name] is not None}
        values = await self._journals.dimensions(uow, ids)
        return [JournalLineOut.from_row(row, values) for row in listed]
