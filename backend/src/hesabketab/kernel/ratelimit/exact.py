"""سقف دقیق برای `auth.*`: زمان هر درخواست پذیرفته‌شده می‌ماند تا از پنجره بیرون برود.

GCRA پس از جهش تا `2 * quota - 1` درخواست را در یک پنجره می‌پذیرد؛ برای حدس رمز و پیامک همان عدد سند باید درست باشد.
هزینه‌اش حداکثر `quota` عدد برای هر کلید است و سقف‌های این کلاس‌ها کوچک‌اند.

همین محاسبه در `valkey.py` با Lua و در `postgres.py` با SQL نوشته شده است و آزمون‌ها برابری هر سه را می‌سنجند.
"""

from __future__ import annotations

from collections.abc import Sequence

from hesabketab.kernel.ratelimit.gcra import SECOND, ceil_seconds
from hesabketab.kernel.ratelimit.model import RateDecision, RatePolicy

__all__ = ["decide_exact"]


def decide_exact(accepted: Sequence[int], now: int, policy: RatePolicy) -> tuple[tuple[int, ...], RateDecision]:
    """(زمان‌هایی که هنوز در پنجره‌اند، با همین درخواست اگر پذیرفته شد؛ تصمیم). زمان‌ها میکروثانیه و صعودی‌اند."""
    window = policy.window_s * SECOND
    live = tuple(at for at in accepted if at > now - window)
    if len(live) >= policy.quota:
        return live, RateDecision(
            allowed=False,
            remaining=0,
            reset_s=ceil_seconds(live[-1] + window - now),
            retry_after_s=max(1, ceil_seconds(live[0] + window - now)),
        )
    return (*live, now), RateDecision(
        allowed=True, remaining=policy.quota - len(live) - 1, reset_s=policy.window_s, retry_after_s=0
    )
