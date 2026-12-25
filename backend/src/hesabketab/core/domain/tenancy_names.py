"""نام، کد و شناسه‌های قانونی شرکت و شعبه، پیش از رسیدن به پایگاه داده."""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Final

from pydantic import AfterValidator, Field

from hesabketab.kernel.observability.pii import national_id_valid
from hesabketab.kernel.text import fa_normalize_text, to_latin_digits

__all__ = [
    "CompanyCode",
    "EconomicCode",
    "NationalId",
    "VisibleName",
    "VisibleText",
    "has_visible_text",
    "legal_id_valid",
    "valid_national_id",
    "visible_text",
]

# حرف و نماد به حساب می‌آیند ولی چیزی دیده نمی‌شود: پرکنندهٔ هانگول و خانهٔ خالی بریل. `fa_normalize_text` به آن‌ها کاری
# ندارد، چون در متن آزاد جای درست خودشان را دارند
_BLANK: Final = frozenset("\u115f\u1160\u2800\u3164\uffa0")
_NAME_LENGTH: Final = 200
_LEGAL_ID, _NATURAL_ID = 11, 10
_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_SEPARATORS = re.compile(r"[\s\u200c-]+")


def has_visible_text(value: str) -> bool:
    """دست‌کم یک حرف، رقم، نشانه یا نماد که جوهر دارد؛ فاصله، نویسهٔ کنترلی و نشانهٔ ترکیبی تنها نام نمی‌سازد."""
    return any(unicodedata.category(c)[0] in "LNPS" and c not in _BLANK for c in value)


def _name(value: str) -> str:
    name = fa_normalize_text(value).strip()
    if not 1 <= len(name) <= _NAME_LENGTH or not has_visible_text(name):
        raise ValueError("a name has 1 to 200 characters and at least one of them is visible")
    return name


def _code(value: str) -> str:
    code = to_latin_digits(value.strip())
    if _CODE_RE.fullmatch(code) is None:
        raise ValueError("a code has 1 to 32 Latin letters, digits, `-` or `_` and starts with a letter or digit")
    return code


def _digits(value: str, lengths: frozenset[int]) -> str:
    digits = _SEPARATORS.sub("", to_latin_digits(value))
    if not (digits.isascii() and digits.isdigit()) or len(digits) not in lengths:
        raise ValueError(f"expected {' or '.join(map(str, sorted(lengths)))} digits")
    return digits


def _national_id(value: str) -> str:
    return _digits(value, frozenset({_NATURAL_ID, _LEGAL_ID}))


def _economic_code(value: str) -> str:
    return _digits(value, frozenset({11, 14}))


def valid_national_id(entity_type: str, value: str) -> bool:
    """شخص حقوقی شناسهٔ ملی ۱۱ رقمی و شخص حقیقی کد ملی ۱۰ رقمی با رقم کنترلی دارد."""
    if entity_type == "legal":
        return len(value) == _LEGAL_ID and legal_id_valid([int(c) for c in value])
    return len(value) == _NATURAL_ID and national_id_valid([int(c) for c in value])


def legal_id_valid(digits: list[int]) -> bool:
    """همان قاعدهٔ `parties` (۰۴ D-M02): ضریب‌های ۲۹، ۲۷، ۲۳، ۱۹ و ۱۷ دو بار، دهگان به‌علاوهٔ ۲ به هر رقم، ماندهٔ ۱۱."""
    if len(set(digits)) == 1 or not any(digits[3:9]):
        return False
    shift = digits[9] + 2
    total = sum((d + shift) * w for d, w in zip(digits[:10], (29, 27, 23, 19, 17) * 2, strict=True))
    return digits[10] == total % 11 % 10


def visible_text(value: str) -> str:
    content = fa_normalize_text(value).strip()
    if not has_visible_text(content):
        raise ValueError("the text has at least one visible character")
    return content


VisibleText = Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(visible_text)]
VisibleName = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_name)]
CompanyCode = Annotated[str, Field(min_length=1, max_length=32), AfterValidator(_code)]
NationalId = Annotated[str, Field(min_length=1, max_length=20), AfterValidator(_national_id)]
EconomicCode = Annotated[str, Field(min_length=1, max_length=24), AfterValidator(_economic_code)]
