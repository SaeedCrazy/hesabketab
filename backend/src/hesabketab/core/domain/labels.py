"""نام و برچسبی که کاربر می‌نویسد: یک سطر متن فارسی یا لاتین، بی نویسهٔ کنترلی."""

from __future__ import annotations

from hesabketab.kernel.text.normalize import fa_normalize_text

__all__ = ["one_line"]

_JOINERS = "\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}"  # املای فارسی به هر دو نیاز دارد


def one_line(value: str) -> str:
    """متن نرمال‌شده؛ `ValueError` برای متن خالی، چندسطری یا دارای نویسه‌ای که دیده نمی‌شود."""
    text = fa_normalize_text(value)
    if not text or not all(c.isprintable() or c in _JOINERS for c in text):
        raise ValueError("a name is one line of visible text")
    return text
