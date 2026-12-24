"""نوبت‌های زمان‌بند: cron پنج‌بخشی در منطقهٔ زمانی و پالایهٔ تقویم جلالی (۰۱ §۵-۶، ۰۲ §۵.۱۲).

cron ماه جلالی را نمی‌شناسد؛ «آخر ماه» یعنی cron روزانه با `jalali_filter = month_end`. offset ثابت هیچ‌جا نیست: ساعت
تابستانی تهران تا ۱۴۰۱ هست و قاعده‌اش از پایگاه منطقه‌ها می‌آید.

پایگاه منطقه‌ها مال میزبان است؛ نامی که دیروز پذیرفته شده ممکن است امروز در آن نباشد (تصویر تازه، بازیابی پشتیبان).
پس هر جا منطقهٔ ناشناس `CronError` است، نه خطایی که زمان‌بند را بکشد.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import cache
from typing import Literal, get_args
from zoneinfo import ZoneInfo, available_timezones

from cronsim import CronSim, CronSimError

from hesabketab.kernel.time.clock import to_utc
from hesabketab.kernel.time.jalali import to_jalali

__all__ = ["CronError", "JalaliFilter", "cron_next", "due_turn", "fires_too_often", "matches_jalali"]

JalaliFilter = Literal["month_start", "month_end", "year_start", "year_end"]
_FIELDS = 5
_HOST_ZONES = {"localtime", "posixrules", "Factory"}  # معنایشان به تنظیم همان میزبان بسته است


class CronError(ValueError):
    """عبارت cron یا منطقهٔ زمانی نادرست است، یا عبارت هرگز نوبتی ندارد (۳۱ شهریور میلادی)."""


@cache
def _zones() -> frozenset[str]:
    return frozenset(available_timezones() - _HOST_ZONES)


def _zone(name: str) -> ZoneInfo:
    if name not in _zones():
        raise CronError(f"unknown time zone {name!r}")
    try:
        return ZoneInfo(name)
    except (LookupError, ValueError, OSError) as exc:
        raise CronError(f"unknown time zone {name!r}") from exc


def cron_next(expression: str, timezone: str, after: datetime) -> datetime:
    """نخستین نوبت پس از `after` (نه خود آن)، به UTC."""
    if len(expression.split()) != _FIELDS:
        raise CronError(f"a schedule has {_FIELDS} cron fields: {expression!r}")
    local = to_utc(after).astimezone(_zone(timezone))
    try:
        return to_utc(next(CronSim(expression, local)))
    except (CronSimError, StopIteration, ValueError, OverflowError) as exc:
        raise CronError(f"cron expression {expression!r} has no next time") from exc


def fires_too_often(expression: str, timezone: str, after: datetime, *, minimum: timedelta) -> bool:
    """آیا دو نوبت پشت هم نزدیک‌تر از `minimum` هستند؟

    دقیقه و ساعت در همهٔ روزهای جور یکی است؛ پس نخستین روز نوبت‌دار و مرز نیمه‌شب پس از آن همهٔ فاصله‌ها را نشان می‌دهد.
    """
    zone = _zone(timezone)
    first = cron_next(expression, timezone, after)
    midnight = datetime.combine(first.astimezone(zone).date(), time.min, zone)
    turn = cron_next(expression, timezone, midnight - timedelta(seconds=1))
    while turn < first + timedelta(days=2):
        try:
            following = cron_next(expression, timezone, turn)
        except CronError:  # نوبت دیگری نیست
            return False
        if following - turn < minimum:
            return True
        turn = following
    return False


def matches_jalali(moment: datetime, timezone: str, rule: JalaliFilter | None) -> bool:
    """آیا روز محلی نوبت با پالایه می‌خواند؟"""
    return rule is None or _is_filtered_day(to_utc(moment).astimezone(_zone(timezone)).date(), rule)


def _is_filtered_day(day: date, rule: JalaliFilter) -> bool:
    """آخر ماه یعنی فردا روز یکم است؛ پس ماه ۲۹، ۳۰ و ۳۱ روزه یک قاعده دارند."""
    if rule not in get_args(JalaliFilter):
        raise CronError(f"unknown jalali filter {rule!r}")
    jalali = to_jalali(day if rule.endswith("_start") else day + timedelta(days=1))
    return jalali.day == 1 and (rule.startswith("month_") or jalali.month == 1)


def due_turn(
    expression: str, timezone: str, rule: JalaliFilter | None, *, fire_at: datetime, now: datetime
) -> datetime | None:
    """نوبتی که اکنون باید اجرا شود: نخستین نوبت جور با پالایه از `fire_at` تا `now`.

    بی پالایه همان `fire_at` است. با پالایه، زمان‌بندی که روز آخر ماه خاموش بوده آن ماه را از دست نمی‌دهد: فقط روزهای
    جور گشته می‌شوند، نه تک‌تک نوبت‌ها.
    """
    if rule is None:
        return fire_at
    zone = _zone(timezone)
    first, last = (to_utc(t).astimezone(zone).date() for t in (fire_at, now))
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if not _is_filtered_day(day, rule):
            continue
        midnight = datetime.combine(day, time.min, zone)
        turn = max(cron_next(expression, timezone, midnight - timedelta(seconds=1)), fire_at)
        if to_utc(turn).astimezone(zone).date() == day and turn <= now:
            return turn
    return None
