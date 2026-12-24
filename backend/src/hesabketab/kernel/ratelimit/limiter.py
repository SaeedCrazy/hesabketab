"""انتخاب شمارنده و اجرای سقف‌ها (۰۱ §۵-۱۰، «وقتی Valkey در دسترس نیست»)."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence

import structlog

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ratelimit.model import (
    DEFAULT_POLICIES,
    RateClass,
    RateDecision,
    RateKey,
    RateLimiter,
    RateLimiterUnavailableError,
    RatePolicy,
)

__all__ = ["FallbackRateLimiter", "RateHeaders", "enforce"]

_BREAK_S = 5.0  # پس از یک شکست، این مدت از Valkey پرسیده نمی‌شود تا هر درخواست مهلت اتصال را نپردازد
log = structlog.get_logger("hesabketab.ratelimit")


class FallbackRateLimiter:
    """Valkey، سپس PostgreSQL برای `auth.*` (بسته می‌ماند) و سطل درون‌فرایند برای بقیه (باز می‌ماند).

    `degraded` شمار تصمیم‌هایی است که بی Valkey گرفته شده‌اند. هنوز صادر نمی‌شود: متریک `hk_rate_limit_degraded_total` با
    شنوندهٔ متریک می‌آید (ADR 0012 §۵)؛ تا آن وقت نشانهٔ کاهش لاگ `rate_limiter_degraded` است.
    """

    def __init__(
        self,
        *,
        shared: RateLimiter | None,
        strict: RateLimiter,
        local: RateLimiter,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._shared = shared
        self._strict = strict
        self._local = local
        self._clock = clock
        self._broken_until = 0.0
        self.degraded: Counter[RateClass] = Counter()

    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        if self._shared is not None and self._clock() >= self._broken_until:
            try:
                return await self._shared.hit(key, policy)
            except RateLimiterUnavailableError as exc:
                self._broken_until = self._clock() + _BREAK_S
                log.warning("rate_limiter_degraded", reason=str(exc), rate_class=key.rate_class.value)
        if self._shared is not None:
            self.degraded[key.rate_class] += 1
        if not key.rate_class.fail_closed:
            return await self._local.hit(key, policy)
        try:
            return await self._strict.hit(key, policy)
        except RateLimiterUnavailableError as exc:
            log.error("rate_limiter_unavailable", reason=str(exc), rate_class=key.rate_class.value)
            raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE, headers={"Retry-After": "5"}) from exc


class RateHeaders(dict[str, str]):
    """سرآیندهای `RateLimit` و `RateLimit-Policy` یک سقف؛ `remaining` برای یافتن تنگ‌ترین سقف یک درخواست است."""

    def __init__(self, headers: Mapping[str, str], remaining: int) -> None:
        super().__init__(headers)
        self.remaining = remaining


async def enforce(
    limiter: RateLimiter,
    key: RateKey,
    policies: Mapping[RateClass, Sequence[RatePolicy]] = DEFAULT_POLICIES,
) -> RateHeaders:
    """همهٔ سقف‌های کلاس را می‌شمارد. رد ← `429 core.rate_limit.exceeded`؛ وگرنه سرآیندهای پاسخ (httpapi-ratelimit).

    سقف کوتاه‌تر نخست سنجیده می‌شود و پس از نخستین رد، سقف‌های دیگر شمرده نمی‌شوند.
    """
    name = key.rate_class.value
    chosen = sorted(policies[key.rate_class], key=lambda p: p.window_s)
    advertised = ", ".join(f'"{name}";q={p.quota};w={p.window_s}' for p in chosen)
    tightest: RateDecision | None = None
    for policy in chosen:
        decision = await limiter.hit(key, policy)
        if not decision.allowed:
            headers = {**_headers(name, advertised, decision), "Retry-After": str(decision.retry_after_s)}
            raise ProblemError(ErrorCode.RATE_LIMIT_EXCEEDED, headers=headers)
        if tightest is None or decision.remaining < tightest.remaining:
            tightest = decision
    assert tightest is not None  # noqa: S101 — هر کلاس دست‌کم یک سیاست دارد
    return _headers(name, advertised, tightest)


def _headers(name: str, policy: str, decision: RateDecision) -> RateHeaders:
    limit = f'"{name}";r={decision.remaining};t={decision.reset_s}'
    return RateHeaders({"RateLimit-Policy": policy, "RateLimit": limit}, decision.remaining)
