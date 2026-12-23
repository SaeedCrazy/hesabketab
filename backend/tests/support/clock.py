"""ساعت ثابت آزمون (پیاده‌سازی `kernel.time.Clock`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hesabketab.kernel.time import to_utc


class FrozenClock:
    """زمان فقط با `advance` یا `set` جلو می‌رود. پیش‌فرض ظهر ۱ آذر ۱۴۰۵ تهران."""

    def __init__(self, instant: datetime = datetime(2026, 11, 22, 8, 30, tzinfo=UTC)) -> None:
        self._now = to_utc(instant)

    def now(self) -> datetime:
        return self._now

    def set(self, instant: datetime) -> None:
        self._now = to_utc(instant)

    def advance(self, delta: timedelta) -> None:
        self._now += delta
