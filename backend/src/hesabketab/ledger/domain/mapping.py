"""شکل یکتای شرط‌های یک قاعدهٔ نگاشت (۰۳ §۵-۴؛ INV-LED-36)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Final

__all__ = ["CONDITION_KEY", "MAX_CONDITION_VALUES", "ROLE_OF_KEY", "Conditions", "canonical_conditions"]

type Conditions = Mapping[str, str | Sequence[str]]

CONDITION_KEY: Final = re.compile(r"branch|currency|dim:[a-z][a-z0-9_]{1,40}|attr:[a-z][a-z0-9_.]{1,60}", re.ASCII)
MAX_CONDITION_VALUES: Final = 200
# حساب این کلیدها را دفتر کل با نقش حساب می‌شناسد، نه با نگاشت: هنگام بستن افتتاحیه، حساب تراز افتتاحیه باید صفر باشد
ROLE_OF_KEY: Final[Mapping[str, str]] = {"ledger.opening_balance_clearing": "OPENING_BALANCE_CLEARING"}


def canonical_conditions(conditions: Conditions) -> dict[str, str | list[str]]:
    """همان شرط به یک شکل: فهرست بی تکرار و مرتب، و فهرست یک‌عضوی همان متن.

    قید یکتایی پایگاه داده متن شرط را می‌سنجد؛ بی این، `["USD"]` و `"USD"` دو قاعدهٔ هم‌زمان می‌شدند و سند بعدی با
    «دو قاعده با یک اولویت» می‌ایستاد. `ValueError` برای کلید ناشناخته یا مقدار خالی.
    """
    canonical: dict[str, str | list[str]] = {}
    for key in sorted(conditions):
        if CONDITION_KEY.fullmatch(key) is None:
            raise ValueError(f"unknown condition {key!r}")
        value = conditions[key]
        values = sorted({value} if isinstance(value, str) else set(value))
        if not 1 <= len(values) <= MAX_CONDITION_VALUES or not all(values):
            raise ValueError(f"condition {key!r} needs 1 to {MAX_CONDITION_VALUES} values")
        canonical[key] = values[0] if len(values) == 1 else values
    return canonical
