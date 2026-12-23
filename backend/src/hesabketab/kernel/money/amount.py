"""پول، مقدار و نرخ دهدهی (۰۱ D-29؛ INV-API-06).

در پایتون `Decimal`، در پایگاه داده `core.amount` (۲۴٫۴)، `core.qty` (۲۴٫۶) و `core.rate` (۲۸٫۱۲) و در JSON همیشه
رشته. عدد JSON رد می‌شود، چون دریافت‌کننده‌ها آن را `float` می‌خوانند. `float` در این بسته، `ledger` و `rules` با آزمون
ایستا ممنوع است. هر ضرب با `MONEY_CONTEXT` انجام می‌شود: دقت پیش‌فرض ۲۸ رقمی پایتون برای حاصل‌ضرب مبلغ در نرخ (تا ۵۲ رقم)
بی‌صدا گرد می‌کند.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Context, Decimal, localcontext
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema
from pydantic_core import PydanticCustomError

from hesabketab.kernel.canonical import decimal_text

__all__ = [
    "AMOUNT_PATTERN",
    "MONEY_CONTEXT",
    "QTY_PATTERN",
    "RATE_PATTERN",
    "Amount",
    "AmountUnit",
    "AmountUnitConverter",
    "MoneyError",
    "Qty",
    "Rate",
    "RoundingMode",
    "multiply",
    "round_amount",
    "sum_amounts",
]

AMOUNT_PATTERN = r"^-?\d{1,20}(\.\d{1,4})?$"
QTY_PATTERN = r"^-?\d{1,18}(\.\d{1,6})?$"
RATE_PATTERN = r"^-?\d{1,16}(\.\d{1,12})?$"
AMOUNT_SCALE = 4
MONEY_CONTEXT = Context(prec=80)

RoundingMode = Literal["half_up", "half_even", "truncate"]
AmountUnit = Literal["IRR", "IRT", "IRR_NEW"]
_ROUNDING = {"half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN, "truncate": ROUND_DOWN}
_TOMAN = Decimal(10)
RIAL = "IRR"


class MoneyError(ValueError):
    """محاسبهٔ پولی ممکن نیست (واحد، ضریب یا دقت)."""


def _decimal_type(name: str, pattern: str) -> tuple[Any, ...]:
    # \d در پایتون رقم فارسی را هم می‌پذیرد؛ قرارداد API فقط رقم لاتین دارد
    regex = re.compile(pattern, re.ASCII)

    def parse(value: object) -> Decimal:
        if isinstance(value, Decimal):
            text = decimal_text(value) if value.is_finite() else str(value)
        elif isinstance(value, str):
            text = value
        else:
            raise PydanticCustomError("decimal_string", "must be a decimal string, never a JSON number")
        # fullmatch: $ در پایتون پیش از سطر تازهٔ پایانی هم می‌خواند
        if not regex.fullmatch(text):
            raise PydanticCustomError(f"{name}_format", "is not a valid decimal string for this field")
        number = Decimal(text)
        return number if number else abs(number)  # «-0» وجود ندارد

    return (
        BeforeValidator(parse, json_schema_input_type=str),
        PlainSerializer(decimal_text, return_type=str),
        WithJsonSchema({"type": "string", "format": "decimal", "pattern": pattern, "x-hk-type": name}),
    )


Amount = Annotated[Decimal, *_decimal_type("amount", AMOUNT_PATTERN)]
Qty = Annotated[Decimal, *_decimal_type("qty", QTY_PATTERN)]
Rate = Annotated[Decimal, *_decimal_type("rate", RATE_PATTERN)]


def round_amount(value: Decimal, minor_unit: int, mode: RoundingMode = "half_up") -> Decimal:
    """گرد کردن به رقم اعشار ارز؛ همان `ledger.round_amount` (نیمه از صفر دور می‌شود، نه به سوی بی‌نهایت)."""
    if not 0 <= minor_unit <= AMOUNT_SCALE:
        raise MoneyError(f"minor_unit must be 0..{AMOUNT_SCALE}: {minor_unit}")
    if mode not in _ROUNDING:
        raise MoneyError(f"unknown rounding mode {mode!r}")
    if not value.is_finite():
        raise MoneyError(f"not a finite amount: {value}")
    rounded = value.quantize(Decimal(1).scaleb(-minor_unit), rounding=_ROUNDING[mode], context=MONEY_CONTEXT)
    return rounded if rounded else abs(rounded)


def multiply(value: Decimal, factor: Decimal, minor_unit: int, mode: RoundingMode = "half_up") -> Decimal:
    """`value × factor` دقیق و سپس یک بار گرد (مبلغ × نرخ، مقدار × بها)."""
    return round_amount(MONEY_CONTEXT.multiply(value, factor), minor_unit, mode)


def sum_amounts(values: Iterable[Decimal]) -> Decimal:
    """جمع دقیق؛ `sum()` با دقت ۲۸ رقمی پیش‌فرض برای جمع‌های بزرگ کافی نیست."""
    with localcontext(MONEY_CONTEXT):
        return sum(values, Decimal(0))


@dataclass(frozen=True, slots=True)
class AmountUnitConverter:
    """تبدیل صریح مبلغ ورودی (ریال، تومان، ریال جدید) به ارز پایهٔ شرکت (۰۳ §۵-۹، D-32).

    تومان فقط واحد ورود و نمایش است و هرگز ذخیره نمی‌شود. `factor` ضریب حذف صفر (`currency.redenomination.factor`) است:
    هر ریال جدید چند ریال است. `new_rial_currency` کد ارز ریال جدید در `ref.currency` است و تا قطعی شدن کد رسمی وجود
    ندارد.
    """

    new_rial_currency: str | None = None

    def to_currency(self, value: Decimal, unit: AmountUnit, base: str, factor: Decimal | None) -> Decimal:
        if base != RIAL and (self.new_rial_currency is None or base != self.new_rial_currency):
            raise MoneyError(f"amount units apply only to a rial base currency, not {base}")
        to_new = base != RIAL
        if (unit == "IRR_NEW") != to_new and (factor is None or not factor.is_finite() or factor <= 0):
            raise MoneyError("the redenomination factor of the date is required")
        rials = {"IRR": Decimal(1), "IRT": _TOMAN, "IRR_NEW": factor or Decimal(1)}[unit]
        if unit == "IRR_NEW" and to_new:
            return value
        with localcontext(MONEY_CONTEXT):
            result = value * rials
            if to_new and factor is not None:
                quotient = result / factor
                if quotient * factor != result or quotient != round_amount(quotient, AMOUNT_SCALE):
                    raise MoneyError(f"{value} {unit} is not exactly representable in {base}")
                result = quotient
        return result
