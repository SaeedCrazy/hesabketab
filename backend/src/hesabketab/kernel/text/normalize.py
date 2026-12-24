"""نرمال‌سازی فارسی `fa-norm-v1` (۰۲ §۵.۱۴): همتای `core.fa_normalize_text`، `fa_normalize_ident` و `fa_search_key`.

بردارهای مشترک SQL، پایتون و TypeScript در `testdata/text/fa_norm_v1.json` هستند. از نخستین انتشار هر تغییر رفتار یعنی
نسخهٔ تازهٔ نرمال‌ساز و بازتولید ستون‌های تولیدی پایگاه داده؛ این جدول‌ها هرگز درجا عوض نمی‌شوند.

پس از هر نگاشتی که نویسه حذف یا عوض می‌کند NFC دوباره اجرا می‌شود: حذف کشیده یا نیم‌فاصله دو اعراب را کنار هم می‌آورد و کوچک
شدن حرف لاتین ترکیب تازه می‌سازد. بی آن خروجی خودتوان نیست و `CHECK (name = core.fa_normalize_text(name))` نامی را که خود
برنامه نرمال کرده رد می‌کند (INV-TXT-02).
"""

from __future__ import annotations

import re
import unicodedata
from typing import overload

__all__ = ["NORMALIZER_VERSION", "fa_normalize_ident", "fa_normalize_text", "fa_search_key"]

NORMALIZER_VERSION = "fa-norm-v1"
ZWNJ = "\N{ZERO WIDTH NON-JOINER}"


def _chars(*code_points: int) -> str:
    return "".join(map(chr, code_points))


def _span(first: int, last: int) -> str:
    return _chars(*range(first, last + 1))


# حرف و رقم توخالی یونیکد ۱۶. جدول NFKC پایتون ۳٫۱۳ (یونیکد ۱۵٫۱) این‌ها را نمی‌شناسد ولی PostgreSQL 18 می‌شناسد؛ بی این
# سطر، نامی که برنامه «نرمال» خوانده بود با CHECK پایگاه داده رد می‌شد. پایتون ۳٫۱۴ آن را بی‌اثر می‌کند
_OUTLINED = _span(0x1CCD6, 0x1CCF9)
_TEXT_FROM = (
    _OUTLINED
    + _chars(0x064A, 0x0649, 0x0643, 0x06C1)  # ي ى ك ہ
    + _span(0x0660, 0x0669)  # ارقام عربی-هندی
    + _chars(0x09, 0x0B, 0x0C, 0xA0, 0x1680)
    + _span(0x2000, 0x200A)
    + _chars(0x202F, 0x205F, 0x3000)
    + _chars(0x0D, 0x85, 0x2028, 0x2029)
)
_TEXT_TO = (
    _span(0x41, 0x5A)
    + "0123456789"
    + _chars(0x06CC, 0x06CC, 0x06A9, 0x0647)
    + _span(0x06F0, 0x06F9)
    + " " * 19
    + "\n" * 4
)
_TEXT_DELETE = (
    _chars(0x0640, 0x061C, 0x200B, 0x200E, 0x200F)
    + _span(0x202A, 0x202E)
    + _span(0x2066, 0x2069)
    + _chars(0xFEFF, 0xAD)
)
_TEXT_TABLE = str.maketrans(_TEXT_FROM, _TEXT_TO, _TEXT_DELETE)
_IDENT_TABLE = str.maketrans(_span(0x06F0, 0x06F9) + "\n", "0123456789 ", ZWNJ)
_DIACRITICS = (
    _span(0x064B, 0x065F) + chr(0x0670) + _span(0x06D6, 0x06DC) + _span(0x06DF, 0x06E8) + _span(0x06EA, 0x06ED)
)
_SEARCH_TABLE = str.maketrans(
    _chars(0x0622, 0x0623, 0x0625, 0x0671, 0x0624, 0x0626, 0x06C0, 0x0629) + _span(0x41, 0x5A),
    _chars(0x0627, 0x0627, 0x0627, 0x0627, 0x0648, 0x06CC, 0x0647, 0x0647) + _span(0x61, 0x7A),
    _DIACRITICS,
)
_ZWNJ_RUN = re.compile(ZWNJ + "{2,}")
_ZWNJ_EDGE = re.compile(ZWNJ + "*([ \n])" + ZWNJ + "*")
_SPACES = re.compile(" {2,}")
_SPACE_AROUND_LF = re.compile(" ?\n ?")
_BLANK_LINES = re.compile("\n{3,}")


def _mapped(value: str, table: dict[int, int | None]) -> str:
    """نگاشت نویسه‌ها و بازگرداندن متن به شکل متعارف یونیکد."""
    return unicodedata.normalize("NFC", value.translate(table))


def _text(value: str) -> str:
    value = _mapped(unicodedata.normalize("NFKC", value).replace("\r\n", "\n"), _TEXT_TABLE)
    value = _ZWNJ_EDGE.sub(r"\1", _ZWNJ_RUN.sub(ZWNJ, value))
    value = _SPACE_AROUND_LF.sub("\n", _SPACES.sub(" ", value))
    return _BLANK_LINES.sub("\n\n", value).strip(" \n" + ZWNJ)


def _ident(value: str) -> str:
    return _SPACES.sub(" ", _mapped(_text(value), _IDENT_TABLE)).strip(" ")


@overload
def fa_normalize_text(value: str) -> str: ...
@overload
def fa_normalize_text(value: None) -> None: ...
def fa_normalize_text(value: str | None) -> str | None:
    """متن قابل نمایش: نویسه‌های عربی به فارسی، فاصله و نیم‌فاصلهٔ درست، بی نویسهٔ پنهان."""
    return None if value is None else _text(value)


@overload
def fa_normalize_ident(value: str) -> str: ...
@overload
def fa_normalize_ident(value: None) -> None: ...
def fa_normalize_ident(value: str | None) -> str | None:
    """شناسه (کد، شماره، موبایل): ارقام ASCII، یک سطر، بی نیم‌فاصله."""
    return None if value is None else _ident(value)


@overload
def fa_search_key(value: str) -> str: ...
@overload
def fa_search_key(value: None) -> None: ...
def fa_search_key(value: str | None) -> str | None:
    """کلید جست‌وجو و یکتایی نام: بی اعراب، شکل‌های الف و همزه یکی، لاتین کوچک."""
    if value is None:
        return None
    return _SPACES.sub(" ", _mapped(_ident(value), _SEARCH_TABLE)).strip(" ")
