"""ارقام فارسی، عربی و لاتین. ورودی کاربر با هر سه می‌آید؛ API و پایگاه داده فقط رقم لاتین دارند."""

from __future__ import annotations

__all__ = ["ARABIC_INDIC_DIGITS", "PERSIAN_DIGITS", "group_digits", "to_latin_digits", "to_persian_digits"]

PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
ARABIC_INDIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_LATIN = "0123456789"
_TO_LATIN = str.maketrans(PERSIAN_DIGITS + ARABIC_INDIC_DIGITS, _LATIN * 2)
_TO_PERSIAN = str.maketrans(_LATIN + ARABIC_INDIC_DIGITS, PERSIAN_DIGITS * 2)


def to_latin_digits(value: str) -> str:
    return value.translate(_TO_LATIN)


def to_persian_digits(value: str) -> str:
    return value.translate(_TO_PERSIAN)


def group_digits(value: str) -> str:
    """رشتهٔ دهدهی با جداکنندهٔ هزارگان لاتین: `-1234567.5` ← `-1,234,567.5`."""
    sign, digits = ("-", value[1:]) if value.startswith("-") else ("", value)
    integer, point, fraction = digits.partition(".")
    head = len(integer) % 3
    groups = [integer[:head], *(integer[i : i + 3] for i in range(head, len(integer), 3))]
    return sign + ",".join(g for g in groups if g) + point + fraction
