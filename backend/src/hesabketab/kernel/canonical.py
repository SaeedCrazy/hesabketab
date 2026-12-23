"""JSON متعارف (۰۲ §۵.۶).

`canonical_json` متن خوانای یکتای `core.audit_log.details` است (کلیدها مرتب، بی فاصله، متن فارسی بی escape). `jcs`
بایت‌های RFC 8785 برای درهم‌سازی درخواست (idempotency) و امضاست. در هر دو، پول رشتهٔ دهدهی است و `float` پذیرفته نیست:
عدد اعشاری دودویی نه در سند و نه در امضا بازتولیدپذیر نیست.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

import rfc8785
from pydantic import BaseModel

from hesabketab.kernel.time.clock import utc_iso

__all__ = ["canonical_json", "decimal_text", "jcs", "json_ready"]


def decimal_text(value: Decimal) -> str:
    """`Decimal` بی نمایش علمی و بی صفر پایانی: `1E+3` ← «1000»، `12.500` ← «12.5»، `-0.00` ← «0»."""
    if not value.is_finite():
        raise ValueError(f"not a finite decimal: {value}")
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def json_ready(value: Any) -> Any:  # noqa: PLR0911 — یک شاخه برای هر نوع JSON
    """مقدار پایتونی به شکل JSON: Decimal و UUID رشته، زمان UTC با «Z»، تاریخ ISO، Enum مقدارش."""
    match value:
        case Enum():
            return json_ready(value.value)
        case None | bool() | str():
            return value
        case int():
            return value
        case Decimal():
            return decimal_text(value)
        case UUID():
            return str(value)
        case datetime():
            return utc_iso(value)
        case date():
            return value.isoformat()
        case BaseModel():
            return json_ready(value.model_dump(mode="python"))
        case Mapping():
            return {_key(k): json_ready(v) for k, v in value.items()}
        case list() | tuple():
            return [json_ready(v) for v in value]
        case set() | frozenset():
            return sorted((json_ready(v) for v in value), key=canonical_json)
        case _:
            raise TypeError(f"{type(value).__name__} has no canonical JSON form")


def _key(key: object) -> str:
    text = json_ready(key)
    if not isinstance(text, str):
        raise TypeError(f"JSON object key must be a string, not {type(key).__name__}")
    return text


def canonical_json(obj: Any) -> str:
    return json.dumps(json_ready(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def jcs(obj: Any) -> bytes:
    """RFC 8785. عدد صحیح بیرون از بازهٔ امن JSON (۲^۵۳−۱) خطاست، چون دریافت‌کنندهٔ JavaScript آن را گرد می‌کند."""
    try:
        return rfc8785.dumps(json_ready(obj))
    except rfc8785.CanonicalizationError as exc:
        raise ValueError(str(exc)) from exc
