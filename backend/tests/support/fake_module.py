"""ماژول مبدأ ساختگی: نمونهٔ قرارداد ثبت در دفتر کل، که هر ماژول بعدی آزمون خودش را از روی آن می‌نویسد.

سه چیز را نشان می‌دهد: سند با کلید نگاشت و نه با کد حساب ساخته می‌شود؛ شناسهٔ سند مبدأ و رویدادش یکتاست، پس تکرار فرمان سند
دوم نمی‌سازد؛ و لغو سند مبدأ با همان ماژول انجام می‌شود، نه از صفحهٔ دفتر کل.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import UUID

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.ids import uuid7
from hesabketab.ledger.api.posting import (
    AccountRef,
    DimensionRef,
    LedgerPostingService,
    PostingLine,
    PostingRequest,
    PostingResult,
)

__all__ = ["DOC_TYPE", "MODULE", "SETTLE", "FakeInvoice", "FakeInvoiceModule", "keyed", "line", "request"]

MODULE = "fake"
DOC_TYPE = "fake.invoice"
SETTLE = "settle"  # رویداد دوم همان فاکتور، با سند خودش
_LEDGER = LedgerPostingService()


@dataclass(frozen=True, slots=True)
class FakeInvoice:
    """فاکتور فروش نقدی: خالص و مالیات بستانکار، جمع آن‌ها بدهکار یک حساب واسط."""

    company_id: UUID
    on: date
    net: Decimal
    vat: Decimal
    clearing_account: UUID
    id: UUID = field(default_factory=uuid7)
    no: str = "F-1"
    branch_id: UUID | None = None


class FakeInvoiceModule:
    """فرمان‌های ماژول؛ همه درون تراکنش فراخوان‌اند."""

    def posting(self, invoice: FakeInvoice) -> PostingRequest:
        return PostingRequest(
            company_id=invoice.company_id,
            source_module=MODULE,
            source_doc_type=DOC_TYPE,
            source_doc_id=invoice.id,
            source_doc_no=invoice.no,
            journal_date=invoice.on,
            branch_id=invoice.branch_id,
            description=f"فروش {invoice.no}",
            lines=(
                line(invoice.clearing_account, debit=invoice.net + invoice.vat, source_line_ref="total"),
                keyed("sales.revenue", credit=invoice.net, source_line_ref="net"),
                keyed("tax.vat_payable", credit=invoice.vat, source_line_ref="vat"),
            ),
        )

    async def confirm(self, uow: UnitOfWork, invoice: FakeInvoice) -> PostingResult:
        return await _LEDGER.post(uow, self.posting(invoice))

    async def settle(self, uow: UnitOfWork, invoice: FakeInvoice, cash: UUID) -> PostingResult:
        """دریافت پول همان فاکتور: سند دوم همان سند مبدأ، با رویداد جدا."""
        paid = invoice.net + invoice.vat
        entries = (line(cash, debit=paid), line(invoice.clearing_account, credit=paid))
        return await _LEDGER.post(
            uow, self.posting(invoice).model_copy(update={"source_event": SETTLE, "lines": entries})
        )

    async def cancel(
        self, uow: UnitOfWork, invoice: FakeInvoice, on: date, original_event: str = "post"
    ) -> PostingResult:
        return await _LEDGER.reverse_by_source(
            uow,
            company_id=invoice.company_id,
            source_module=MODULE,
            source_doc_type=DOC_TYPE,
            source_doc_id=invoice.id,
            original_event=original_event,
            on=on,
        )


def line(
    account: UUID, *, debit: Decimal | int | None = None, credit: Decimal | int | None = None, **more: object
) -> PostingLine:
    return _line(AccountRef(account_id=account), debit, credit, more)


def keyed(
    posting_key: str, *, debit: Decimal | int | None = None, credit: Decimal | int | None = None, **more: object
) -> PostingLine:
    return _line(AccountRef(posting_key=posting_key), debit, credit, more)


def _line(
    account: AccountRef, debit: Decimal | int | None, credit: Decimal | int | None, more: dict[str, object]
) -> PostingLine:
    side, amount = ("debit", debit) if debit is not None else ("credit", credit)
    return PostingLine.model_validate({"account": account, "side": side, "amount": Decimal(amount or 0), **more})


def request(company_id: UUID, on: date, lines: Sequence[PostingLine], **more: object) -> PostingRequest:
    """درخواست یک سند ساختگی با شناسهٔ تازه؛ `more` هر فیلد دیگری را عوض می‌کند."""
    base = {
        "company_id": company_id,
        "source_module": MODULE,
        "source_doc_type": DOC_TYPE,
        "source_doc_id": uuid7(),
        "journal_date": on,
        "lines": tuple(lines),
    }
    return PostingRequest.model_validate(base | more)


def entity(type_code: str, entity_id: UUID) -> DimensionRef:
    return DimensionRef(type_code=type_code, entity_id=entity_id)


def value(type_code: str, value_id: UUID) -> DimensionRef:
    return DimensionRef(type_code=type_code, value_id=value_id)
