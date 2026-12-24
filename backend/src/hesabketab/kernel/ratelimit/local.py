"""سطل درون‌فرایند: On-prem بی Valkey و زمان قطعی آن. هر worker جدا می‌شمارد، پس سقف تقریبی است."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable

from hesabketab.kernel.ratelimit.exact import decide_exact
from hesabketab.kernel.ratelimit.gcra import SECOND, decide
from hesabketab.kernel.ratelimit.model import RateDecision, RateKey, RatePolicy

__all__ = ["LocalRateLimiter"]


def _monotonic_us() -> int:
    return time.monotonic_ns() // (1_000_000_000 // SECOND)


class LocalRateLimiter:
    """حافظه سقف دارد: با پر شدن آن قدیمی‌ترین کلید کنار می‌رود، نه این‌که فرایند بزرگ شود."""

    def __init__(self, *, max_keys: int = 50_000, now_us: Callable[[], int] = _monotonic_us) -> None:
        self._max_keys = max_keys
        self._now = now_us
        self._tats: OrderedDict[str, int] = OrderedDict()
        self._accepted: OrderedDict[str, tuple[int, ...]] = OrderedDict()

    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        name = f"{key.rate_class}:{key.digest(policy)}"
        if key.rate_class.exact:
            accepted, decision = decide_exact(self._accepted.get(name, ()), self._now(), policy)
            self._keep(self._accepted, name, accepted)
            return decision
        fresh, decision = decide(self._tats.get(name), self._now(), policy)
        if fresh is not None:
            self._keep(self._tats, name, fresh)
        return decision

    def _keep[T](self, store: OrderedDict[str, T], name: str, value: T) -> None:
        store[name] = value
        store.move_to_end(name)
        if len(store) > self._max_keys:
            store.popitem(last=False)
