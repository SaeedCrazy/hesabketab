"""متن فارسی: نرمال‌سازی `fa-norm-v1` و ارقام (۰۲ §۵.۱۴)."""

from hesabketab.kernel.text.digits import group_digits, to_latin_digits, to_persian_digits
from hesabketab.kernel.text.normalize import NORMALIZER_VERSION, fa_normalize_ident, fa_normalize_text, fa_search_key

__all__ = [
    "NORMALIZER_VERSION",
    "fa_normalize_ident",
    "fa_normalize_text",
    "fa_search_key",
    "group_digits",
    "to_latin_digits",
    "to_persian_digits",
]
