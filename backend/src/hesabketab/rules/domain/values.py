"""شکل مقدار یک کلید قواعد؛ همتای `rules.value_valid`، `rules.value_fields_ok` و `rules.value_numeric` (INV-RUL-04، ۱۸).

پایگاه داده همین قاعده‌ها را در تریگر دارد. این‌جا برای پیام روشن پیش از نوشتن و برای ارزیاب پایتونی تکرار شده و
`tests/property/rules` هر دو را روی یک ورودی می‌سنجد. پول و نرخ رشتهٔ دهدهی است؛ عدد دودویی در هیچ مقداری پذیرفته نیست.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping
from datetime import date
from decimal import Decimal
from numbers import Real
from typing import Any

from hesabketab.kernel.money import AmountUnitConverter

__all__ = [
    "CONFIDENCE",
    "REDENOMINATION_KEY",
    "binary_numbers",
    "fields_problem",
    "needs_factor",
    "numeric",
    "oversized",
    "value_valid",
]

CONFIDENCE = ("unverified", "low", "medium", "high")  # از کم به زیاد؛ همان ترتیب `rules.confidence_rank`
REDENOMINATION_KEY = "currency.redenomination.factor"
MONEY_UNITS = frozenset({"IRR", "IRT", "IRR_NEW"})
_AMOUNT = re.compile(r"[0-9]+(\.[0-9]{1,4})?")
_DECIMAL = re.compile(r"-?[0-9]+(\.[0-9]{1,12})?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MAX_TEXT = 2000
_MAX_DIGITS = 18  # بخش صحیح مبلغ و عدد؛ بیش از هر مبلغ ریالی واقعی و کمتر از گنجایش هر ستون مبلغ
_MAX_DOCUMENT = 16 * 1024  # بایت JSON؛ جدول پلکان مالیات با ده پله کمتر از یک کیلوبایت است
_PERCENT = Decimal(100)
_JSON_TYPES: Mapping[str, type | tuple[type, ...]] = {
    "boolean": bool,
    "number": (int, Decimal),
    "string": str,
    "object": Mapping,
    "array": list,
}


def value_valid(value_type: str, enum_values: Collection[str] | None, value: object) -> bool:  # noqa: PLR0911
    """آیا `value` شکل درست این نوع را دارد؟ مقدار ناقص «نامعتبر» است، نه «نامعلوم»."""
    if not isinstance(value, Mapping):
        return False
    if value_type == "money":
        amount = value.get("amount")
        return isinstance(amount, str) and _AMOUNT.fullmatch(amount) is not None and value.get("unit") in MONEY_UNITS
    if value_type == "table":
        rows = value.get("rows")
        return isinstance(rows, list) and len(rows) >= 1
    v = value.get("v")
    match value_type:
        case "decimal" | "percent" | "ratio":
            return isinstance(v, str) and _DECIMAL.fullmatch(v) is not None and _in_range(value_type, Decimal(v))
        case "integer":
            return isinstance(v, int) and not isinstance(v, bool)
        case "boolean":
            return isinstance(v, bool)
        case "text":
            return isinstance(v, str) and 1 <= len(v) <= _MAX_TEXT
        case "enum":
            return isinstance(v, str) and v in (enum_values or ())
        case "date":
            return isinstance(v, str) and _is_date(v)
        case "json":
            return isinstance(v, Mapping | list)
    return False


def oversized(value_type: str, value: Mapping[str, Any]) -> str | None:
    """نشانی جایی که مقدار یک جایگزین از اندازه بیرون زده است، یا `None`: فیلد ناشناخته یا سند بزرگ (خود مقدار) و رقم
    بیش از اندازه (همان فیلد).

    `value_valid` شکل را می‌سنجد، نه اندازه را: بستهٔ امضاشده را دو نفر بازبینی کرده‌اند، ولی جایگزین ورودی عضو کسب‌وکار
    است و هر محاسبه و snapshot رونوشتش را نگه می‌دارد.
    """
    allowed = {"money": {"amount", "unit"}, "table": {"rows"}}.get(value_type, {"v"})
    if value.keys() - allowed:
        return ""
    if value_type == "money":
        return "/amount" if _digits(value["amount"]) > _MAX_DIGITS else None
    if value_type in {"decimal", "percent", "ratio", "integer"}:
        return "/v" if _digits(str(value["v"])) > _MAX_DIGITS else None
    return "" if len(json.dumps(value, ensure_ascii=False).encode()) > _MAX_DOCUMENT else None


def _digits(number: str) -> int:
    return len(number.lstrip("-").partition(".")[0])


def _in_range(value_type: str, number: Decimal) -> bool:
    if value_type == "percent":
        return 0 <= number <= _PERCENT
    return value_type != "ratio" or number >= 0


def _is_date(text: str) -> bool:
    if _DATE.fullmatch(text) is None:
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def fields_problem(fields: Mapping[str, str] | None, value: Mapping[str, Any]) -> str | None:
    """نام نخستین فیلد اجباری `param_def.value_fields` که در مقدار JSON نیست یا نوع دیگری دارد."""
    if fields is None:
        return None
    v = value.get("v")
    for name, kind in sorted(fields.items()):
        found = v.get(name) if isinstance(v, Mapping) else None
        if (
            found is None
            or not isinstance(found, _JSON_TYPES[kind])
            or (isinstance(found, bool) != (kind == "boolean"))
        ):
            return name
    return None


def binary_numbers(value: object, path: str = "") -> Iterator[str]:
    """نشانی هر عدد اعشاری دودویی در یک سند JSON."""
    if not isinstance(value, int) and isinstance(value, Real):
        yield path or "/"
    elif isinstance(value, Mapping):
        for name, child in value.items():
            yield from binary_numbers(child, f"{path}/{name}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from binary_numbers(child, f"{path}/{index}")


def needs_factor(value: Mapping[str, Any]) -> bool:
    """مبلغ به ریال جدید فقط با ضریب همان تاریخ با ریال مقایسه می‌شود."""
    return value.get("unit") == "IRR_NEW"


def numeric(value_type: str, value: Mapping[str, Any], factor: Decimal | None = None) -> Decimal | None:
    """عدد قابل‌مقایسه؛ پول به ریال. `None` برای نوع غیرعددی: هیچ فراخوانی آن را «بی‌کنترل» تعبیر نمی‌کند (RV-CMP-03)."""
    match value_type:
        case "money":
            return AmountUnitConverter().to_currency(Decimal(value["amount"]), value["unit"], "IRR", factor)
        case "decimal" | "percent" | "ratio" | "integer":
            return Decimal(value["v"])
    return None
