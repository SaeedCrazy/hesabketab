"""تقویم جلالی (۰۱ D-30): فقط تبدیل در لبه؛ ذخیره و API میلادی ISO هستند.

الگوریتم محاسباتی Borkowski (معتبر برای سال −۶۱ تا ۳۱۷۷)؛ همان پیاده‌سازی `@hk/jalali` در TypeScript. برابری دو زبان با
`testdata/jalali/vectors.json` و درستی این ماژول روز به روز با jdatetime آزموده می‌شود. jdatetime فقط داور آزمون است:
وابستگی آن (jalali-core) مجوز LGPL دارد و وارد محصول نمی‌شود (ADR 0010).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import NamedTuple

__all__ = [
    "MONTH_NAMES_FA",
    "JalaliDate",
    "PeriodKeys",
    "add_months",
    "from_jalali",
    "is_leap",
    "month_bounds",
    "month_length",
    "period_keys",
    "to_jalali",
    "year_bounds",
]

MONTH_NAMES_FA = (
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
)  # fmt: skip
_BREAKS = (
    -61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178,
)  # fmt: skip
_CYCLE = 33  # چرخهٔ ۳۳ ساله: ۸ کبیسه
_LONG_MONTHS = 6  # فروردین تا شهریور ۳۱ روزه‌اند
_MONTHS = 12
_FIRST_HALF_DAYS = 186


class JalaliDate(NamedTuple):
    year: int
    month: int
    day: int

    def isoformat(self) -> str:
        """`1405-07-12` با رقم لاتین؛ جداکننده و رقم نمایشی کار لایهٔ نمایش است."""
        return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"


class PeriodKeys(NamedTuple):
    """کلید دورهٔ شماره‌گذاری و گزارش (۰۲ §۵.۸)."""

    year: str  # jy:1405
    month: str  # jm:1405-07


def _year_info(jy: int) -> tuple[bool, date]:
    """(کبیسه است؟، تاریخ میلادی ۱ فروردین)."""
    if not _BREAKS[0] <= jy < _BREAKS[-1]:
        raise ValueError(f"Jalali year out of range: {jy}")
    leap_j, previous, jump = -14, _BREAKS[0], 0
    for current in _BREAKS[1:]:
        jump = current - previous
        if jy < current:
            break
        leap_j += jump // _CYCLE * 8 + jump % _CYCLE // 4
        previous = current
    n = jy - previous
    leap_j += n // _CYCLE * 8 + (n % _CYCLE + 3) // 4
    if jump % _CYCLE == 4 and jump - n == 4:  # noqa: PLR2004 — ثابت‌های الگوریتم
        leap_j += 1
    gy = jy + 621
    leap_g = gy // 4 - (gy // 100 + 1) * 3 // 4 - 150
    march = 20 + leap_j - leap_g
    if jump - n < 6:  # noqa: PLR2004
        n = n - jump + (jump + 4) // _CYCLE * _CYCLE
    position = (n + 1) % _CYCLE - 1
    leap = position >= 0 and position % 4 == 0
    return leap, date(gy, 3, 1) + timedelta(days=march - 1)


def is_leap(jy: int) -> bool:
    return _year_info(jy)[0]


def month_length(jy: int, jm: int) -> int:
    if not 1 <= jm <= _MONTHS:
        raise ValueError(f"Jalali month out of range: {jm}")
    if jm <= _LONG_MONTHS:
        return 31
    return 30 if jm < _MONTHS or is_leap(jy) else 29


def from_jalali(jy: int, jm: int, jd: int) -> date:
    if not 1 <= jd <= month_length(jy, jm):
        raise ValueError(f"no such Jalali date: {jy:04d}-{jm:02d}-{jd:02d}")
    before = (jm - 1) * 31 if jm <= _LONG_MONTHS else _FIRST_HALF_DAYS + (jm - 7) * 30
    return _year_info(jy)[1] + timedelta(days=before + jd - 1)


def to_jalali(value: date) -> JalaliDate:
    jy = value.year - 621
    start = _year_info(jy)[1]
    if value < start:
        jy -= 1
        start = _year_info(jy)[1]
    index = (value - start).days
    if index < _FIRST_HALF_DAYS:
        return JalaliDate(jy, index // 31 + 1, index % 31 + 1)
    index -= _FIRST_HALF_DAYS
    return JalaliDate(jy, index // 30 + 7, index % 30 + 1)


def month_bounds(jy: int, jm: int) -> tuple[date, date]:
    """نخستین و واپسین روز ماه جلالی به میلادی (هر دو درون ماه)."""
    return from_jalali(jy, jm, 1), from_jalali(jy, jm, month_length(jy, jm))


def year_bounds(jy: int) -> tuple[date, date]:
    """۱ فروردین و واپسین روز اسفند به میلادی."""
    return from_jalali(jy, 1, 1), from_jalali(jy, _MONTHS, month_length(jy, _MONTHS))


def add_months(value: date, months: int) -> date:
    """همان روز در `months` ماه جلالی بعد (یا قبل)؛ روزی که در ماه مقصد نیست به آخر همان ماه می‌رود."""
    jy, jm, jd = to_jalali(value)
    index = jy * _MONTHS + jm - 1 + months
    year, month = index // _MONTHS, index % _MONTHS + 1
    return from_jalali(year, month, min(jd, month_length(year, month)))


def period_keys(d: date) -> PeriodKeys:
    jy, jm, _ = to_jalali(d)
    return PeriodKeys(year=f"jy:{jy:04d}", month=f"jm:{jy:04d}-{jm:02d}")
