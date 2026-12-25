"""ردیف‌های دفاتر تجاری الکترونیکی از روی سندهای دائم (۰۳ §۵-۱۲، D-L20؛ INV-LED-42). فقط حساب، بی پایگاه داده.

عنوان و ترتیب ستون‌ها، قالب تاریخ، نوع فایل، واحد مبلغ، شمارهٔ سند افتتاحیه و سقف‌ها همه از `FormatSpec` می‌آیند که بستهٔ
قواعد می‌دهد. کد فقط دو چیدمان را می‌شناسد: گردش روزانه و سند به سند.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Final, Literal, NamedTuple, Protocol
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.time.jalali import to_jalali
from hesabketab.ledger.domain.reporting import Chart

__all__ = [
    "EXPORTERS",
    "BookEntry",
    "ColumnField",
    "Detail",
    "ELedgerExporter",
    "ELedgerRow",
    "FormatSpec",
    "Heading",
    "Places",
    "Tally",
    "UnplacedAccountError",
    "cells_of",
]

ZERO: Final = Decimal(0)

type Layout = Literal["turnover", "document"]
type ColumnField = Literal[
    "document_no", "date", "description", "kol_code", "kol_title", "moein_code", "moein_title",
    "detail_code", "detail_title", "debit", "credit",
]  # fmt: skip


class ColumnSpec(Dto):
    field: ColumnField
    title: str = Field(min_length=1)


class FormatSpec(Dto):
    """مقدار پارامتر `tax.eledger.format`. کلید ناشناخته خطاست: قالبی که این نسخه کامل نمی‌فهمد نیمه‌کاره ساخته نمی‌شود."""

    layout: Layout
    file_type: Literal["xlsx"]
    date_format: Literal["YYYY/MM/DD", "DD/MM/YYYY"]
    amount_unit: str
    requires_books_registration_code: StrictBool
    opening_document_no: str | None = None
    columns: tuple[ColumnSpec, ...] = Field(min_length=1)
    max_rows: int | None = Field(default=None, ge=1)
    max_description_length: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _complete(self) -> FormatSpec:
        fields = [column.field for column in self.columns]
        if len(set(fields)) != len(fields) or not {"debit", "credit", "date"} <= set(fields):
            raise ValueError("the columns must be distinct and hold the amounts and the date")
        return self


class Heading(NamedTuple):
    code: str
    title: str


@dataclass(frozen=True, slots=True)
class BookEntry:
    """جمع یک طرفِ یک حساب، در یک سند (چیدمان سند به سند) یا در یک روز (چیدمان گردش)."""

    day: date
    account_id: UUID
    debit: Decimal
    credit: Decimal
    detail: UUID | None = None
    document_no: int | None = None
    is_opening: bool = False
    description: str = ""


@dataclass(frozen=True, slots=True)
class ELedgerRow:
    day: date
    kol: Heading
    moein: Heading
    debit: Decimal
    credit: Decimal
    detail: Heading | None = None
    document_no: str | None = None
    description: str = ""


class Detail(Protocol):
    def __call__(self, account_id: UUID, dimension: UUID | None) -> Heading | None: ...


class UnplacedAccountError(Exception):
    """حسابی که در سطح کل یا معین نیایی ندارد."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Places:
    """جای هر حساب در دفتر: نیای سطح کل و معین آن، و تفصیلی‌اش طبق تنظیم شرکت."""

    chart: Chart
    kol_level: int
    moein_level: int
    detail_level: int | None = None
    dimensions: Mapping[UUID, Heading] | None = None

    def of(self, account_id: UUID) -> tuple[Heading, Heading]:
        kol, moein = (self._ancestor(account_id, level) for level in (self.kol_level, self.moein_level))
        if kol is None or moein is None:
            raise UnplacedAccountError(self.chart[account_id].code)
        return kol, moein

    def detail(self, account_id: UUID, dimension: UUID | None) -> Heading | None:
        if self.detail_level is not None:
            return self._ancestor(account_id, self.detail_level)
        return (self.dimensions or {}).get(dimension) if dimension else None

    def _ancestor(self, account_id: UUID, level: int) -> Heading | None:
        node = self.chart[account_id]
        if node.level < level:
            return None
        found = self.chart.at_level(account_id, level)
        return Heading(found.code, found.name) if found.level == level else None


class ELedgerExporter(Protocol):
    """یک چیدمان. `entries` به ترتیب دفتر می‌آید و حافظه فقط به اندازهٔ یک سند یا یک روز لازم است."""

    layout: Layout

    def rows(self, entries: Iterable[BookEntry], places: Places, spec: FormatSpec) -> Iterator[ELedgerRow]: ...


class DocumentExporter:
    """برای هر سند دائم و هر (کل، معین، طرف) یک ردیف؛ شماره همان شمارهٔ دائم، و سند افتتاحیه طبق قالب."""

    layout: Layout = "document"

    def rows(self, entries: Iterable[BookEntry], places: Places, spec: FormatSpec) -> Iterator[ELedgerRow]:
        for _, some in groupby(entries, key=lambda e: e.document_no):
            voucher = list(some)
            head = voucher[0]
            number = str(head.document_no)
            if head.is_opening and spec.opening_document_no is not None:
                number = spec.opening_document_no
            text = head.description
            if spec.max_description_length is not None:
                text = text[: spec.max_description_length]
            for row in _merged(voucher, places, lambda _: None):
                yield replace(row, document_no=number, description=text)


class TurnoverExporter:
    """برای هر (تاریخ، کل، معین، تفصیلی، طرف) جمع همان روز."""

    layout: Layout = "turnover"

    def rows(self, entries: Iterable[BookEntry], places: Places, spec: FormatSpec) -> Iterator[ELedgerRow]:
        for _, some in groupby(entries, key=lambda e: e.day):
            yield from _merged(list(some), places, lambda e: places.detail(e.account_id, e.detail))


EXPORTERS: Final[Mapping[Layout, ELedgerExporter]] = {
    exporter.layout: exporter for exporter in (TurnoverExporter(), DocumentExporter())
}


def _merged(
    entries: Sequence[BookEntry], places: Places, detail: Callable[[BookEntry], Heading | None]
) -> Iterator[ELedgerRow]:
    """قلم‌های یک سند یا یک روز. هر ردیف یک طرف دارد: بدهکارها اول، سپس به ترتیب کد. مبلغ صفر ردیف نمی‌شود."""
    sums: dict[tuple[bool, Heading, Heading, Heading], Decimal] = {}
    for entry in entries:
        kol, moein = places.of(entry.account_id)
        below = detail(entry) or Heading("", "")
        for is_credit, amount in ((False, entry.debit), (True, entry.credit)):
            if amount:
                key = (is_credit, kol, moein, below)
                sums[key] = sums.get(key, ZERO) + amount
    for (is_credit, kol, moein, below), amount in sorted(sums.items()):
        yield ELedgerRow(
            day=entries[0].day,
            kol=kol,
            moein=moein,
            detail=below if below.code else None,
            debit=ZERO if is_credit else amount,
            credit=amount if is_credit else ZERO,
        )


@dataclass(slots=True)
class Tally:
    """بررسی پایانی خود فایل، جدا از راهی که ردیف‌ها ساخته شد: بازه، یک‌طرفه بودن و برابری دو جمع."""

    since: date
    to: date
    count: int = 0
    debit: Decimal = ZERO
    credit: Decimal = ZERO

    def take(self, row: ELedgerRow) -> None:
        if not self.since <= row.day <= self.to:
            raise ValueError("a row is outside the range of the file")
        if min(row.debit, row.credit) != ZERO or max(row.debit, row.credit) <= ZERO:
            raise ValueError("a row of the electronic book must have exactly one side")
        self.count += 1
        self.debit += row.debit
        self.credit += row.credit


def cells_of(row: ELedgerRow, spec: FormatSpec) -> list[str | Decimal | None]:
    """خانه‌های یک ردیف به ترتیب ستون‌های قالب. مبلغ عدد خالص است، بی جداکننده؛ طرف دیگر صفر نوشته می‌شود."""
    return [_VALUES[column.field](row, spec) for column in spec.columns]


def _day(row: ELedgerRow, spec: FormatSpec) -> str:
    jy, jm, jd = to_jalali(row.day)
    return f"{jy:04}/{jm:02}/{jd:02}" if spec.date_format == "YYYY/MM/DD" else f"{jd:02}/{jm:02}/{jy:04}"


def _number(row: ELedgerRow, _: FormatSpec) -> str | Decimal | None:
    text = row.document_no
    return Decimal(text) if text is not None and text.isascii() and text.isdigit() else text


_VALUES: Final[Mapping[ColumnField, Callable[[ELedgerRow, FormatSpec], str | Decimal | None]]] = {
    "document_no": _number,
    "date": _day,
    "description": lambda row, _: row.description,
    "kol_code": lambda row, _: row.kol.code,
    "kol_title": lambda row, _: row.kol.title,
    "moein_code": lambda row, _: row.moein.code,
    "moein_title": lambda row, _: row.moein.title,
    "detail_code": lambda row, _: row.detail.code if row.detail else None,
    "detail_title": lambda row, _: row.detail.title if row.detail else None,
    "debit": lambda row, _: row.debit,
    "credit": lambda row, _: row.credit,
}
