"""نرخ ارز: کهنگی و تبدیل (۰۳ §۵-۸؛ INV-LED-37). همهٔ محاسبه با `Decimal` و یک بار گرد کردن است."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from hesabketab.kernel.money import RoundingMode, multiply

__all__ = ["Converted", "RatePoint", "convert_at"]


@dataclass(frozen=True, slots=True)
class RatePoint:
    """نرخ یک روز: یک واحد ارز چند واحد ارز پایه است."""

    rate: Decimal
    rate_date: date

    def is_fresh(self, on: date, max_staleness_days: int) -> bool:
        """نرخی که از سقف کهنگی نوع نرخ گذشته مثل نرخ نبوده است. نرخ روز بعد هم به کار امروز نمی‌آید."""
        return 0 <= (on - self.rate_date).days <= max_staleness_days


@dataclass(frozen=True, slots=True)
class Converted:
    """نتیجهٔ تبدیل، با نرخ و تاریخی که در سند می‌نشیند."""

    base: Decimal
    rate: Decimal
    rate_date: date


def convert_at(amount: Decimal, point: RatePoint, minor_unit: int, mode: RoundingMode) -> Converted:
    """`amount × rate` دقیق، سپس یک بار گرد به رقم اعشار ارز پایه."""
    return Converted(multiply(amount, point.rate, minor_unit, mode), point.rate, point.rate_date)
