"""ساعت و تاریخ کاری (۰۱ D-30).

زمان همیشه از یک `Clock` می‌آید تا آزمون بتواند آن را ثابت کند؛ `datetime.now()` و `date.today()` بیرون از `kernel/time`
با ruff ممنوع‌اند. «تاریخ کاری» تاریخ تقویمی تهران است: از ساعت ۰۰:۰۰ تهران روز تازه آغاز می‌شود، هرچند UTC هنوز روز
پیش است. زمان در API و ممیزی UTC با «Z» است.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo

__all__ = ["TEHRAN", "Clock", "SystemClock", "business_date", "to_utc", "utc_iso"]

TEHRAN = "Asia/Tehran"


class Clock(Protocol):
    def now(self) -> datetime:
        """اکنون با منطقهٔ زمانی UTC."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def to_utc(value: datetime) -> datetime:
    """زمان دارای منطقه به UTC. زمان بی‌منطقه خطاست، چون معلوم نیست تهران است یا UTC."""
    if value.tzinfo is None:
        raise ValueError("naive datetime: attach a time zone first")
    return value.astimezone(UTC)


def business_date(clock: Clock, tz: str = TEHRAN) -> date:
    """تاریخ امروز در منطقهٔ زمانی کسب‌وکار (پیش‌فرض تهران)."""
    return to_utc(clock.now()).astimezone(ZoneInfo(tz)).date()


def utc_iso(value: datetime) -> str:
    """`2026-03-20T20:30:00Z`؛ کسر ثانیه فقط وقتی صفر نیست."""
    return to_utc(value).isoformat().replace("+00:00", "Z")
