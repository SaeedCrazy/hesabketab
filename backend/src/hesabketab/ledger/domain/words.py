"""نام و کدی که کاربر در دادهٔ پایهٔ دفتر کل می‌نویسد."""

from __future__ import annotations

from hesabketab.kernel.text import fa_normalize_text, to_latin_digits

__all__ = ["code_text", "one_line", "reason_text"]

_JOINERS = "\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}"  # املای فارسی به هر دو نیاز دارد
_MIN_REASON = 5  # همان سقف پایین نگهبان‌های پایگاه داده (HK_LEDGER_REASON_REQUIRED)


def one_line(value: str) -> str:
    """نام نرمال‌شده؛ `ValueError` برای متن خالی، چندسطری یا دارای نویسه‌ای که دیده نمی‌شود."""
    text = fa_normalize_text(value)
    if not text or not all(c.isprintable() or c in _JOINERS for c in text):
        raise ValueError("a name is one line of visible text")
    return text


def code_text(value: object) -> object:
    """کد با رقم لاتین: «۱۲۰۱» و «1201» یک کدند. شکل کد را `pattern` خود فیلد می‌سنجد."""
    return to_latin_digits(value).strip() if isinstance(value, str) else value


def reason_text(value: str) -> str:
    """دلیل یک تغییر: پس از نرمال‌سازی دست‌کم پنج نویسه، پس چند فاصله دلیل نیست."""
    text = fa_normalize_text(value)
    if len(text) < _MIN_REASON:
        raise ValueError("a reason has at least five characters")
    return text
