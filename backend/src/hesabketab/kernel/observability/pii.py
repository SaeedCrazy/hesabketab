"""پوشاندن الگوهای رقمی دادهٔ شخصی در متن لاگ (INV-SEC-02): شبا، شمارهٔ کارت، موبایل و کد ملی، با رقم لاتین، فارسی یا
عربی و هر جداکنندهٔ رایج.

کارت و کد ملی با رقم کنترلشان شناخته می‌شوند تا شناسه و مبلغ عادی کم‌تر پوشانده شود؛ پوشاندن اشتباهی یک عدد بی‌ضرر است و لو
رفتن کارت نه. از کارت و موبایل چهار رقم آخر می‌ماند (۰۱ §۵-۱۷). همهٔ الگوها طول کران‌دار دارند، پس زمان روی متن خصمانه
خطی است.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

__all__ = ["luhn_valid", "national_id_valid", "redact_pii", "sheba_valid"]

# فاصله (ساده، نشکن، باریک)، نیم‌فاصله، پرانتز و خط تیره‌ها میان هر دو گروه می‌آیند یا نمی‌آیند. نقطه، زیرخط و «/» در مبلغ و
# نرخ هم هست (912345.6789)؛ پس فقط وقتی جداکننده‌اند که همهٔ گروه‌ها جدا شده باشند یا شماره پیش‌شماره داشته باشد.
_SPACING = r" \t\u00a0\u202f\u200c()\u2010-\u2015-"
_LOOSE = f"[{_SPACING}]{{0,4}}"  # تا چهار نویسه: «(0912) - 345»
_SPLIT = f"[{_SPACING}._/]{{1,4}}"
_ANY = f"[{_SPACING}._/]{{0,4}}"


def _grouped(*groups: str) -> str:
    return f"(?:{_LOOSE.join(groups)}|{_SPLIT.join(groups)})"


# پیش‌نگر هم‌پوشان: اگر نامزد نخست رقم کنترل درست نداشت، نامزدی که از گروه بعدی آغاز می‌شود هم سنجیده می‌شود
_SHEBA = re.compile(rf"(?<![A-Za-z])(?=(IR{_ANY}(?:\d{_ANY}){{23}}\d)(?!\d))", re.IGNORECASE)
_BARE_SHEBA = re.compile(rf"(?<!\d)(?=((?:\d{_LOOSE}){{23}}\d)(?!\d))")
_CARD = re.compile(rf"(?<!\d)(?=({_grouped(*[r'\d{4}'] * 4)})(?!\d))")
# رقم ثابت در regex فقط لاتین است، پس صفر، هشت و نه به هر سه خط می‌آیند
_0, _8, _9 = "[0۰٠]", "[8۸٨]", "[9۹٩]"
_MOBILE = re.compile(
    rf"(?<!\d)(?=("
    rf"(?:(?:\+|{_0}{_0})?{_9}{_8}{_ANY}{_0}?|{_0}){_9}\d{{2}}{_ANY}\d{{3}}{_ANY}\d{{2}}{_ANY}\d{{2}}"
    rf"|{_grouped(_9 + r'\d{2}', r'\d{3}', r'\d{4}')}|{_SPLIT.join([_9 + r'\d{2}', r'\d{3}', r'\d{2}', r'\d{2}'])}"
    rf")(?!\d))"
)
_NATIONAL_ID = re.compile(rf"(?<!\d)(?=({_grouped(r'\d{3}', r'\d{6}', r'\d')})(?!\d))")


def luhn_valid(digits: Sequence[int]) -> bool:
    doubled = (d * 2 if (len(digits) - i) % 2 == 0 else d for i, d in enumerate(digits))
    return any(digits) and sum(sum(divmod(d, 10)) for d in doubled) % 10 == 0


def sheba_valid(digits: Sequence[int]) -> bool:
    """۲۴ رقم پس از `IR` (ISO 13616، باقی‌ماندهٔ ۹۷)."""
    number = "".join(map(str, digits))
    return int(f"{number[2:]}1827{number[:2]}") % 97 == 1  # I=18، R=27


def national_id_valid(digits: Sequence[int]) -> bool:
    if len(set(digits)) == 1:
        return False
    remainder = sum(d * (10 - i) for i, d in enumerate(digits[:9])) % 11
    return digits[9] == (remainder if remainder in {0, 1} else 11 - remainder)


def _always(_: Sequence[int]) -> bool:
    return True


def _last4(digits: Sequence[int]) -> str:
    return "****" + "".join(map(str, digits[-4:]))


def _hidden(_: Sequence[int]) -> str:
    return "[REDACTED]"


_RULES: tuple[tuple[re.Pattern[str], Callable[[Sequence[int]], bool], Callable[[Sequence[int]], str]], ...] = (
    (_SHEBA, _always, _hidden),
    (_BARE_SHEBA, sheba_valid, _hidden),
    (_CARD, luhn_valid, _last4),
    (_MOBILE, _always, _last4),
    (_NATIONAL_ID, national_id_valid, _hidden),
)


def redact_pii(text: str) -> str:
    for pattern, valid, mask in _RULES:
        parts: list[str] = []
        end = 0
        for match in pattern.finditer(text):
            start = match.start(1)
            digits = [int(c) for c in match[1] if c.isdecimal()]
            if start >= end and valid(digits):
                parts += [text[end:start], mask(digits)]
                end = match.end(1)
        if parts:
            text = "".join((*parts, text[end:]))
    return text
