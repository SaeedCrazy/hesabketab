"""تقسیم سال مالی به دوره و گذارهای دوره (۰۳ §۵-۵؛ INV-LED-17، ۱۸، ۲۰). خالص؛ تقویم از kernel.time است."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

from hesabketab.kernel.text import to_persian_digits
from hesabketab.kernel.time.jalali import MONTH_NAMES_FA, month_bounds, to_jalali, year_bounds

__all__ = [
    "EARLIEST",
    "LATEST",
    "MAX_PERIODS",
    "MAX_YEAR_DAYS",
    "PeriodPlan",
    "PeriodScheme",
    "PeriodStatus",
    "Transition",
    "jalali_year",
    "partition_problem",
    "split_periods",
    "transition",
]

PeriodScheme = Literal["jalali_month", "jalali_quarter", "custom"]
PeriodStatus = Literal["open", "soft_closed", "closed", "locked"]
MAX_PERIODS: Final = 24
MAX_YEAR_DAYS: Final = 551  # CHECK جدول: end_date - start_date <= 550
# سال ۱۳۰۰ تا ۱۵۰۰ شمسی؛ تاریخ بیرون از آن اشتباه تایپی است و تقویم شمسی هم آن را نمی‌شناسد
EARLIEST: Final = year_bounds(1300)[0]
LATEST: Final = year_bounds(1500)[1]
_SEASONS: Final = ("بهار", "تابستان", "پاییز", "زمستان")
_DAY: Final = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class PeriodPlan:
    """یک دورهٔ سالی که هنوز ساخته نشده است."""

    name: str
    start: date
    end: date


def jalali_year(jy: int) -> tuple[date, date]:
    """اول فروردین تا آخر اسفند؛ ۳۶۵ یا ۳۶۶ روز."""
    return year_bounds(jy)


def split_periods(start: date, end: date, scheme: Literal["jalali_month", "jalali_quarter"]) -> tuple[PeriodPlan, ...]:
    """دوره‌های پیوسته از `start` تا `end` روی مرز ماه یا فصل شمسی.

    سالی که وسط ماه یا فصل شروع یا تمام شود دورهٔ اول یا آخرش کوتاه است؛ چون اظهارنامه و گزارش فصلی همان مرز شمسی را
    دارند، دوره هرگز از ماه یا فصل بعد روز نمی‌گیرد. نام سال فقط وقتی می‌آید که سال مالی دو سال شمسی را در بر بگیرد.
    """
    if end < start or (end - start).days >= MAX_YEAR_DAYS:
        raise ValueError("a fiscal year has 1 to 551 days")
    crosses = to_jalali(start).year != to_jalali(end).year
    plans = []
    current = start
    while current <= end:
        year, month, _ = to_jalali(current)
        if scheme == "jalali_month":
            name, last = MONTH_NAMES_FA[month - 1], month_bounds(year, month)[1]
        else:
            season = (month - 1) // 3
            name, last = _SEASONS[season], month_bounds(year, season * 3 + 3)[1]
        plans.append(PeriodPlan(f"{name} {to_persian_digits(str(year))}" if crosses else name, current, min(last, end)))
        current = last + _DAY
    return tuple(plans)


def partition_problem(plans: Sequence[PeriodPlan], start: date, end: date) -> int | None:
    """شمارهٔ نخستین دوره‌ای که سال را درست نمی‌پوشاند (از صفر)، یا None. دورهٔ آخری که زود تمام شود هم خطای همان است."""
    expected = start
    for index, plan in enumerate(plans):
        if plan.start != expected or plan.end < plan.start or plan.end > end:
            return index
        expected = plan.end + _DAY
    return None if plans and expected == end + _DAY else max(len(plans) - 1, 0)


@dataclass(frozen=True, slots=True)
class Transition:
    """یک گذار مجاز دوره و آنچه پیش از آن لازم است."""

    permission: str
    asks_hooks: bool = False  # بستن: ماژول‌ها می‌گویند کار ناتمامی در این دوره دارند یا نه
    needs_reason: bool = False
    needs_approval: bool = False  # دلیل همان است که تأییدکننده در درخواست خوانده است


_CLOSE: Final = Transition("ledger.period.close", asks_hooks=True)
_REOPEN: Final = Transition("ledger.period.reopen", needs_reason=True)
# برگرداندن بستن، حتی بستن نیمه، کار مدیر است؛ حسابدار می‌بندد ولی باز نمی‌کند (برنامه ۴.۳، پرسش ۳)
_TRANSITIONS: Final[Mapping[tuple[PeriodStatus, PeriodStatus], Transition]] = {
    ("open", "soft_closed"): _CLOSE,
    ("open", "closed"): _CLOSE,
    ("soft_closed", "closed"): _CLOSE,
    ("soft_closed", "open"): _REOPEN,
    ("closed", "open"): _REOPEN,
    ("closed", "soft_closed"): _REOPEN,
    ("closed", "locked"): Transition("ledger.period.lock"),
    ("locked", "closed"): Transition("ledger.period.unlock", needs_approval=True),
}


def transition(source: PeriodStatus, target: PeriodStatus) -> Transition | None:
    """شرط‌های این گذار، یا None اگر در ماشین حالت نیست (از جمله ماندن در همان وضعیت)."""
    return _TRANSITIONS.get((source, target))
