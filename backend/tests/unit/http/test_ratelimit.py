"""محدودیت نرخ: انتخاب شمارنده، قطع Valkey، سرآیندها و کلیدها (۰۱ §۵-۱۰؛ برنامهٔ فاز ۱ §۴.۱ ردیف ۱۱)."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from structlog.testing import capture_logs
from tests.support.problems import raises_problem

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ratelimit import (
    DEFAULT_POLICIES,
    FallbackRateLimiter,
    LocalRateLimiter,
    RateClass,
    RateDecision,
    RateKey,
    RateLimiterUnavailableError,
    RatePolicy,
    ValkeyRateLimiter,
    enforce,
    ip_subject,
)

KEY = RateKey(RateClass.READ, "ip:203.0.113.1")
LOGIN = RateKey(RateClass.AUTH_LOGIN, "ip:203.0.113.1")
POLICY = RatePolicy(2, 60)


class Counter:
    """شمارندهٔ ساختگی: پاسخ ثابت، یا «در دسترس نیست»."""

    def __init__(self, remaining: int | None = 1) -> None:
        self.remaining = remaining
        self.hits = 0

    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        self.hits += 1
        if self.remaining is None:
            raise RateLimiterUnavailableError("down")
        return RateDecision(allowed=True, remaining=self.remaining, reset_s=1, retry_after_s=0)


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def limiter(
    shared: Counter | None, clock: Callable[[], float] | None = None, *, strict: int | None = 1
) -> tuple[FallbackRateLimiter, Counter, Counter]:
    strict_counter, local = Counter(strict), Counter()
    chosen = FallbackRateLimiter(shared=shared, strict=strict_counter, local=local, clock=clock or Clock())
    return chosen, strict_counter, local


async def test_valkey_decides_while_it_answers() -> None:
    shared = Counter()
    chosen, strict, local = limiter(shared)
    for key in (KEY, LOGIN):
        await chosen.hit(key, POLICY)
    assert (shared.hits, strict.hits, local.hits, dict(chosen.degraded)) == (2, 0, 0, {})


async def test_a_failure_opens_the_breaker_for_five_seconds() -> None:
    shared, clock = Counter(None), Clock()
    chosen, strict, local = limiter(shared, clock)
    with capture_logs() as logs:
        for _ in range(3):
            await chosen.hit(KEY, POLICY)
            await chosen.hit(LOGIN, POLICY)
    assert (shared.hits, strict.hits, local.hits) == (1, 3, 3)
    assert dict(chosen.degraded) == {RateClass.READ: 3, RateClass.AUTH_LOGIN: 3}
    assert [entry["event"] for entry in logs] == ["rate_limiter_degraded"]
    clock.now, shared.remaining = 5.0, 1
    await chosen.hit(KEY, POLICY)
    assert (shared.hits, local.hits) == (2, 3)


async def test_only_login_stays_closed_without_any_counter() -> None:
    chosen, _, _ = limiter(None, strict=None)
    assert (await chosen.hit(KEY, POLICY)).allowed
    for rate_class in RateClass:
        key = RateKey(rate_class, "x")
        if rate_class.fail_closed:
            with raises_problem(ErrorCode.SERVICE_UNAVAILABLE), capture_logs():
                await chosen.hit(key, POLICY)
        else:
            await chosen.hit(key, POLICY)
    assert {c for c in RateClass if c.fail_closed} == {
        RateClass.AUTH_LOGIN,
        RateClass.AUTH_LOGIN_NAME,
        RateClass.AUTH_OTP_SEND,
        RateClass.AUTH_VERIFY,
    }
    assert not chosen.degraded  # نصبی که Valkey ندارد کاهش‌یافته نیست


async def test_an_unreachable_valkey_is_unavailable_not_an_error() -> None:
    valkey = ValkeyRateLimiter("valkey://127.0.0.1:1/0")
    with pytest.raises(RateLimiterUnavailableError):
        await valkey.hit(KEY, POLICY)
    assert not await valkey.ping()
    await valkey.aclose()


async def test_every_policy_of_a_class_applies() -> None:
    now = [0]
    local = LocalRateLimiter(now_us=lambda: now[0])
    policies = {RateClass.AUTH_LOGIN: (RatePolicy(3, 300), RatePolicy(2, 60))}
    first = await enforce(local, LOGIN, policies)
    assert first == {
        "RateLimit-Policy": '"auth.login";q=2;w=60, "auth.login";q=3;w=300',
        "RateLimit": '"auth.login";r=1;t=60',
    }
    assert first.remaining == 1
    now[0] = 20_000_000
    await enforce(local, LOGIN, policies)
    with pytest.raises(ProblemError) as caught:
        await enforce(local, LOGIN, policies)
    assert caught.value.code is ErrorCode.RATE_LIMIT_EXCEEDED
    assert (caught.value.headers or {})["Retry-After"] == "40"  # تا بیرون رفتن درخواست اول از پنجره
    now[0] = 60_000_000
    assert (await enforce(local, LOGIN, policies))["RateLimit"].startswith('"auth.login";r=0')
    with raises_problem(ErrorCode.RATE_LIMIT_EXCEEDED):  # اکنون سقف پنج‌دقیقه‌ای
        await enforce(local, LOGIN, policies)


async def test_the_local_counter_is_bounded() -> None:
    local = LocalRateLimiter(max_keys=2, now_us=lambda: 0)
    one = RatePolicy(1, 60)
    for name in ("a", "b", "c"):
        assert (await local.hit(RateKey(RateClass.READ, name), one)).allowed
    assert (await local.hit(RateKey(RateClass.READ, "a"), one)).allowed  # قدیمی‌ترین کنار رفته بود
    assert not (await local.hit(RateKey(RateClass.READ, "c"), one)).allowed


async def test_a_login_limit_is_exact_in_every_window() -> None:
    """GCRA پس از جهش تا دو برابر سقف را در یک پنجره می‌پذیرد؛ برای رمز و پیامک عدد سند باید درست باشد."""
    now, accepted = [0], 0
    local, policy = LocalRateLimiter(now_us=lambda: now[0]), RatePolicy(10, 60)
    for second in range(60):
        now[0] = second * 1_000_000
        for _ in range(3):
            accepted += (await local.hit(LOGIN, policy)).allowed
    assert accepted == 10


@pytest.mark.parametrize(
    ("ip", "subject"),
    [
        ("203.0.113.9", "ip:203.0.113.9"),
        ("2001:db8:1:2:3:4:5:6", "ip:2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "ip:2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "ip:2001:db8:1:3::/64"),
        (None, "ip:None"),
    ],
)
def test_an_ipv6_subscriber_is_one_subject(ip: str | None, subject: str) -> None:
    """هر مشترک IPv6 یک /64 دارد: با نشانی کامل، سقف ورود با ۲^۶۴ نشانی دور زده می‌شود."""
    assert ip_subject(ip) == subject


def test_keys_do_not_collide_and_hide_the_subject() -> None:
    a, b = UUID(int=1), UUID(int=2)
    digests = {
        RateKey(RateClass.READ, "x").digest(POLICY),
        RateKey(RateClass.READ, "x", a).digest(POLICY),
        RateKey(RateClass.READ, "x", b).digest(POLICY),
        RateKey(RateClass.READ, "y").digest(POLICY),
        RateKey(RateClass.READ, "x").digest(RatePolicy(3, 60)),
    }
    assert len(digests) == 5
    assert all(len(d) == 64 for d in digests)
    assert RateKey(RateClass.READ, "\ud800").digest(POLICY)  # سرآیند latin-1 یا متن شکسته فرایند را نمی‌اندازد


def test_the_documented_limits() -> None:
    assert set(DEFAULT_POLICIES) == set(RateClass)
    assert DEFAULT_POLICIES[RateClass.AUTH_LOGIN] == (RatePolicy(10, 60), RatePolicy(20, 300))
    assert DEFAULT_POLICIES[RateClass.AUTH_LOGIN_NAME] == (RatePolicy(10, 900),)
    assert [c for c in RateClass if c.per_tenant] == [RateClass.BULK, RateClass.REPORT]
    assert DEFAULT_POLICIES[RateClass.AUTH_OTP_SEND] == (RatePolicy(1, 60), RatePolicy(5, 3600))
    assert {c for c in RateClass if c.exact} == {c for c in RateClass if c.value.startswith("auth.")}
    for bad in ((0, 60), (1, 0), (-1, 60)):
        with pytest.raises(ValueError, match="positive"):
            RatePolicy(*bad)
