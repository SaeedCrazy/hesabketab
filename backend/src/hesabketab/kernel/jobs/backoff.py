"""فاصلهٔ تکرار کار و تحویل: نمایی با سقف و لرزش (۰۱ §۵-۶)."""

from __future__ import annotations

import secrets
from datetime import timedelta

__all__ = ["DELIVERY_BASE_S", "DELIVERY_CAP_S", "retry_delay"]

DELIVERY_BASE_S = 15
DELIVERY_CAP_S = 21600
_MAX_DOUBLINGS = 20  # ۲^۲۰ از هر سقفی گذشته است؛ عدد بزرگ‌تر فقط حساب را کند می‌کند
_STEPS = 4001


def retry_delay(attempt: int, *, base_s: int, cap_s: int) -> timedelta:
    """`min(cap, base × 2^(attempt−1)) × U(0.8, 1.2)`. لرزش مانع برگشت هم‌زمان همهٔ کارهای یک قطعی است."""
    seconds = min(cap_s, base_s * 2 ** min(max(attempt, 1) - 1, _MAX_DOUBLINGS))
    jitter_ten_thousandths = 8000 + secrets.randbelow(_STEPS)
    return timedelta(milliseconds=seconds * jitter_ten_thousandths // 10)
