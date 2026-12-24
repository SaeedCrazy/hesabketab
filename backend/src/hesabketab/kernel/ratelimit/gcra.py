"""GCRA: یک عدد برای هر کلید («زمان نظری رسیدن بعدی») به‌جای پنجره و شمارنده.

همین محاسبه در `valkey.py` با Lua نوشته شده است و `integration/http/test_valkey_limiter.py` برابری آن دو را روی سرور
واقعی می‌سنجد. زمان به میکروثانیه و عدد صحیح است تا دو پیاده‌سازی دقیقاً یک پاسخ بدهند.
"""

from __future__ import annotations

from hesabketab.kernel.ratelimit.model import RateDecision, RatePolicy

__all__ = ["SECOND", "ceil_seconds", "decide"]

SECOND = 1_000_000


def decide(tat: int | None, now: int, policy: RatePolicy) -> tuple[int | None, RateDecision]:
    """(مقدار تازهٔ TAT یا None اگر رد شد، تصمیم). `tat` و `now` میکروثانیه‌اند."""
    interval = policy.window_s * SECOND // policy.quota
    burst = interval * policy.quota
    base = max(tat if tat is not None else now, now)
    fresh = base + interval
    wait = fresh - burst - now
    if wait > 0:
        return None, RateDecision(
            allowed=False, remaining=0, reset_s=ceil_seconds(base - now), retry_after_s=max(1, ceil_seconds(wait))
        )
    return fresh, RateDecision(
        allowed=True, remaining=-wait // interval, reset_s=ceil_seconds(fresh - now), retry_after_s=0
    )


def ceil_seconds(micros: int) -> int:
    return -(-micros // SECOND)
