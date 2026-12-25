"""قرارداد ثبت در دفتر کل و محاسبهٔ خالص آن: مبلغ پایه، ادغام، تراز و سطر گرد کردن (۰۳ §۵-۲ و §۵-۴).

همهٔ ماژول‌ها با همین `PostingRequest` سند می‌زنند. این فایل پایگاه داده را نمی‌شناسد. مبلغ و نرخ `Decimal` است و هیچ
اختلافی بی‌صدا گرد نمی‌شود: یا سطر گرد کردن آشکار دارد یا سند رد می‌شود.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, JsonValue, StrictBool, StrictInt, model_validator

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.money import (
    MONEY_CONTEXT,
    Amount,
    AmountUnit,
    Qty,
    Rate,
    RoundingMode,
    multiply,
    round_amount,
    sum_amounts,
)
from hesabketab.ledger.domain.fields import Currency, Identifier, ModuleName
from hesabketab.ledger.domain.mapping import CONDITION_KEY

__all__ = [
    "MAX_EVENT",
    "MAX_LINES",
    "ROUNDING_KEY",
    "AccountRef",
    "Balance",
    "DimensionRef",
    "PostedLine",
    "PostingLine",
    "PostingRequest",
    "PostingResult",
    "ProblemItem",
    "Side",
    "VoucherLine",
    "aggregate",
    "balance_of",
    "base_of",
    "fits_amount",
    "has_precision",
    "request_hash",
    "rounding_difference",
]

# شمارهٔ عطف از گرفتن تا COMMIT قفل است و همهٔ ثبت‌های همان سال پشت آن می‌مانند، هر کدام حداکثر پنج ثانیه. بیست هزار سطر
# کمتر از سه ثانیه قفل می‌ماند و پنجاه هزار سطر پنج ثانیه (ADR 0020)؛ سند بلندتر را ماژول به چند سند تکه می‌کند.
MAX_LINES: Final = 20_000
ROUNDING_KEY: Final = "ledger.rounding"
MAX_EVENT: Final = 61  # نویسه؛ همان سقف الگوی source_event
_MAX_AMOUNT: Final = Decimal(10) ** 20  # ۲۰ رقم صحیح در core.amount
_MAX_QTY: Final = Decimal(10) ** 18  # ۱۸ رقم صحیح در core.qty
_ZERO: Final = Decimal(0)

Side = Literal["debit", "credit"]
# کلیدها همان کلیدهای شرط قاعدهٔ نگاشت‌اند. کلید بی پیشوند با هیچ شرطی جور نمی‌شد و سند بی‌خبر به حساب پیش‌فرض می‌رفت.
_AttributeName = Annotated[str, Field(max_length=70, pattern=f"^(?:{CONDITION_KEY.pattern})$")]
Attributes = Annotated[dict[_AttributeName, Annotated[str, Field(max_length=200)]], Field(max_length=50)]


# ---------------------------------------------------------------- قرارداد (۰۳ §۵-۲)


class AccountRef(Dto):
    """حساب سطر: شناسهٔ حساب، یا کلید نگاشت که در تاریخ سند به حساب شرکت می‌رسد. دقیقاً یکی."""

    account_id: UUID | None = None
    posting_key: str | None = Field(default=None, max_length=160, pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,4}$")

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.account_id is None) == (self.posting_key is None):
            raise ValueError("exactly one of account_id and posting_key")
        return self


class DimensionRef(Dto):
    """تفصیلی سطر: مقدار بُعد دفتر کل، یا شناسهٔ همان رکورد در ماژول صاحبش (مثل شخص). دقیقاً یکی."""

    type_code: Identifier
    value_id: UUID | None = None
    entity_id: UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.value_id is None) == (self.entity_id is None):
            raise ValueError("exactly one of value_id and entity_id")
        return self


class PostingLine(Dto):
    """یک سطر سند. `amount` به ارز معامله است و فقط برای `base_adjustment` صفر می‌شود."""

    account: AccountRef
    side: Side
    amount: Amount = Field(ge=0)
    currency: Currency | None = None  # خالی: ارز پایهٔ سال
    exchange_rate: Rate | None = Field(default=None, gt=0)  # خالی: نرخ همان روز
    rate_type: Identifier | None = None  # خالی: نوع نرخ پیش‌فرض شرکت
    amount_base: Amount | None = Field(default=None, ge=0)  # اگر بیاید باید با گرد کردن شرکت برابر باشد
    line_kind: Literal["normal", "base_adjustment"] = "normal"
    branch_id: UUID | None = None
    dimensions: tuple[DimensionRef, ...] = Field(default=(), max_length=6)
    quantity: Qty | None = Field(default=None, ge=0)
    description: str | None = Field(default=None, max_length=500)
    source_line_ref: str | None = Field(default=None, max_length=120)
    attributes: Attributes = Field(default_factory=dict)  # ویژگی نگاشت همین سطر؛ بر ویژگی درخواست مقدم است


class PostingRequest(Dto):
    """یک سند کامل از ماژول مبدأ. همان مبدأ و رویداد با همان محتوا، پاسخ بار اول را می‌گیرد."""

    company_id: UUID
    source_module: ModuleName
    source_doc_type: str = Field(max_length=120, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    source_doc_id: UUID
    source_doc_no: str | None = Field(default=None, max_length=100)
    source_event: str = Field(default="post", pattern=r"^[a-z0-9][a-z0-9_:.-]{0,60}$")
    journal_type: Literal["module", "opening_import", "history_import", "fx_revaluation"] = "module"
    journal_date: IsoDate
    branch_id: UUID | None = None
    description: str = Field(default="", max_length=1000)
    lines: tuple[PostingLine, ...] = Field(min_length=2, max_length=MAX_LINES)
    attributes: Attributes = Field(default_factory=dict)
    input_amount_unit: AmountUnit | None = None  # برای هر *_import لازم است
    rounding: Literal["strict", "to_rounding_account"] = "to_rounding_account"
    aggregate_identical_lines: StrictBool = False
    soft_close_override: StrictBool = False  # فقط با مجوز ledger.period.post_soft_closed
    adjusts_journal_id: UUID | None = None
    approval_request_id: UUID | None = None


class PostedLine(Dto):
    line_no: StrictInt
    account_id: UUID
    posting_key: str | None
    posting_rule_id: UUID | None
    source_line_ref: str | None
    debit_base: Amount
    credit_base: Amount


class PostingResult(Dto):
    """سند ثبت‌شده. `replayed` یعنی همین مبدأ با همین محتوا پیش‌تر ثبت شده بود و چیزی دوباره نوشته نشد.

    در بازپخش، `status` وضعیت کنونی همان سند است و `reversed_by_journal_id` سند برگشت فعالش: سندی که برگشت خورده در دفتر
    اثری ندارد و اصلاح آن رویداد مبدأ تازه‌ای می‌خواهد.
    """

    journal_id: UUID
    reference_no: StrictInt
    reference_text: str
    fiscal_year_id: UUID
    period_id: UUID
    status: Literal["temporary", "permanent", "voided"] = "temporary"
    replayed: StrictBool = False
    reversed_by_journal_id: UUID | None = None
    lines: tuple[PostedLine, ...]


class ProblemItem(Dto):
    """یک ایراد سند پیش از ثبت؛ `pointer` جای آن در بدنهٔ درخواست است (`/lines/3/amount`)."""

    pointer: str
    code: str
    params: dict[str, JsonValue] = Field(default_factory=dict)


def request_hash(req: PostingRequest) -> bytes:
    """درهم کل درخواست. فیلدی که مقدار پیش‌فرض دارد در محاسبه نمی‌آید.

    نوشتن پیش‌فرض یا ننوشتن آن یک درخواست است، و فیلد اختیاری تازه‌ای که نسخهٔ بعد می‌افزاید درهم سندهای پیشین را عوض
    نمی‌کند؛ وگرنه کار ماندهٔ صف پس از ارتقا به‌جای بازپخش ۴۰۹ می‌گرفت.
    """
    return hashlib.sha256(jcs(req.model_dump(exclude_defaults=True))).digest()


# ---------------------------------------------------------------- سطر آمادهٔ درج


@dataclass(frozen=True, slots=True)
class VoucherLine:
    """سطری که حساب، تفصیلی، نرخ و مبلغ پایه‌اش معلوم است. `source` جای سطر در درخواست است؛ سطر گرد کردن ندارد."""

    source: int | None
    account_id: UUID
    side: Side
    currency: str
    rate: Decimal
    txn: Decimal
    base: Decimal
    kind: Literal["normal", "rounding", "base_adjustment"] = "normal"
    is_memo: bool = False
    branch_id: UUID | None = None
    dims: tuple[UUID | None, ...] = (None,) * 6
    rate_type_id: UUID | None = None
    quantity: Decimal | None = None
    description: str | None = None
    posting_key: str | None = None
    posting_rule_id: UUID | None = None
    source_line_ref: str | None = None

    @property
    def debit_base(self) -> Decimal:
        return self.base if self.side == "debit" else _ZERO

    @property
    def credit_base(self) -> Decimal:
        return self.base if self.side == "credit" else _ZERO

    @property
    def debit_txn(self) -> Decimal:
        return self.txn if self.side == "debit" else _ZERO

    @property
    def credit_txn(self) -> Decimal:
        return self.txn if self.side == "credit" else _ZERO


@dataclass(frozen=True, slots=True)
class Balance:
    """جمع‌های سند به ارز پایه؛ `memo` فقط حساب‌های انتظامی است."""

    debit: Decimal
    credit: Decimal
    memo_debit: Decimal = field(default=_ZERO)
    memo_credit: Decimal = field(default=_ZERO)


def fits_amount(value: Decimal) -> bool:
    return abs(value) < _MAX_AMOUNT


def has_precision(value: Decimal, minor_unit: int) -> bool:
    """آیا مبلغ رقمی ریزتر از رقم اعشار ارز ندارد؟"""
    return round_amount(value, minor_unit) == value


def base_of(txn: Decimal, rate: Decimal, minor_unit: int, mode: RoundingMode) -> Decimal:
    """مبلغ پایه = `round(txn × rate)`؛ ضرب دقیق و فقط یک بار گرد."""
    return multiply(txn, rate, minor_unit, mode)


def aggregate(lines: Iterable[VoucherLine], minor_unit: int, mode: RoundingMode) -> list[VoucherLine]:
    """سطرهای هم‌حساب، هم‌تفصیلی، هم‌شعبه، هم‌ارز، هم‌نرخ، هم‌طرف و هم‌شرح یک سطر می‌شوند، در جای نخستین‌شان.

    مبلغ پایهٔ هر سطر دفتر باید `round(txn × rate)` باشد. گروهی که پایهٔ سطر ادغام‌شده‌اش با جمع پایه‌های خودش نخواند، یا در
    ستونش جا نشود، ادغام نمی‌شود: ادغام فقط سند را کوتاه می‌کند و هرگز جمع آن را عوض نمی‌کند. کلید نگاشت و مرجع سطر مبدأ
    فقط وقتی می‌ماند که همهٔ سطرهای ادغام‌شده یکی داشته باشند.
    """
    groups: dict[tuple[Any, ...], list[tuple[int, VoucherLine]]] = {}
    for place, line in enumerate(lines):
        key = (
            line.account_id,
            line.dims,
            line.branch_id,
            line.currency,
            line.rate,
            line.rate_type_id,
            line.side,
            line.description,
            line.kind,
        )
        groups.setdefault(key, []).append((place, line))
    result: list[tuple[int, VoucherLine]] = []
    for group in groups.values():
        merged = _merged([line for _, line in group], minor_unit, mode) if len(group) > 1 else None
        result += group if merged is None else [(group[0][0], merged)]
    return [line for _, line in sorted(result, key=lambda item: item[0])]


def _merged(group: Sequence[VoucherLine], minor_unit: int, mode: RoundingMode) -> VoucherLine | None:
    """یک سطر به جای همه؛ None یعنی این گروه بی عوض شدن جمع سند یک سطر نمی‌شود."""
    first = group[0]
    txn, base = sum_amounts(line.txn for line in group), sum_amounts(line.base for line in group)
    quantities = [line.quantity for line in group if line.quantity is not None]
    if first.kind == "normal" and base != base_of(txn, first.rate, minor_unit, mode):
        return None
    if not (fits_amount(txn) and fits_amount(base) and sum_amounts(quantities) < _MAX_QTY):
        return None
    same_key = all(line.posting_key == first.posting_key for line in group)
    return replace(
        first,
        txn=txn,
        base=base,
        quantity=sum_amounts(quantities) if len(quantities) == len(group) else None,
        posting_key=first.posting_key if same_key else None,
        posting_rule_id=first.posting_rule_id
        if same_key and all(line.posting_rule_id == first.posting_rule_id for line in group)
        else None,
        source_line_ref=None,
    )


def balance_of(lines: Iterable[VoucherLine]) -> Balance:
    listed = list(lines)
    memo = [line for line in listed if line.is_memo]
    return Balance(
        debit=sum_amounts(line.debit_base for line in listed),
        credit=sum_amounts(line.credit_base for line in listed),
        memo_debit=sum_amounts(line.debit_base for line in memo),
        memo_credit=sum_amounts(line.credit_base for line in memo),
    )


def rounding_difference(
    lines: Sequence[VoucherLine], total: Balance, base_currency: str, minor_unit: int
) -> tuple[Side, Decimal] | None:
    """طرف و مبلغ سطر گرد کردن؛ None یعنی اختلاف از گرد کردن نیامده است و سند باید رد شود.

    سقف: برای هر سطر ارزی یک واحد کوچک ارز پایه. سندی که سطر ارزی ندارد هیچ اختلافی نمی‌پذیرد و سطر انتظامی سهمی
    ندارد، چون سطر گرد کردن در حساب عادی می‌نشیند.
    """
    foreign = sum(1 for line in lines if line.kind == "normal" and line.currency != base_currency and not line.is_memo)
    difference = MONEY_CONTEXT.subtract(total.debit, total.credit)
    if not difference or abs(difference) > foreign * Decimal(1).scaleb(-minor_unit):
        return None
    return ("credit" if difference > 0 else "debit"), abs(difference)
