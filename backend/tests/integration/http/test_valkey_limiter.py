"""سقف نرخ روی سرور واقعی Valkey: همان پاسخ محاسبهٔ Python، اتمی در هم‌زمانی و قطع و وصل سرور (۰۱ §۵-۱۰)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
import valkey
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.valkey_server import ENV, ValkeyServer, local_server, server_binary, valkey_url

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ratelimit.exact import decide_exact
from hesabketab.kernel.ratelimit.gcra import SECOND, decide
from hesabketab.kernel.ratelimit.limiter import FallbackRateLimiter, enforce
from hesabketab.kernel.ratelimit.local import LocalRateLimiter
from hesabketab.kernel.ratelimit.model import RateClass, RateDecision, RateKey, RateLimiterUnavailableError, RatePolicy
from hesabketab.kernel.ratelimit.valkey import EXACT_LUA, GCRA_LUA, ValkeyRateLimiter

# ساعت سرور جای خود را به ساعت آزمون می‌دهد؛ بقیهٔ اسکریپت همان است که در تولید اجرا می‌شود
SERVER_CLOCK = """local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
"""
TEST_CLOCK = "local now = tonumber(ARGV[3])\n"
NOW = 1_800_000_000 * SECOND  # ساعت واقعی به میکروثانیه: نزدیک ۲^۵۱، جایی که گردکردن Lua دیده می‌شود


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with valkey_url() as found:
        if found is None:
            pytest.skip(f"no valkey-server or redis-server on this machine and {ENV} is not set")
        yield found


@pytest.fixture
def server() -> Iterator[ValkeyServer]:
    if server_binary() is None:
        pytest.skip("this test stops and starts its own server; none is installed")
    with local_server() as running:
        yield running


def key(rate_class: RateClass = RateClass.WRITE) -> RateKey:
    return RateKey(rate_class=rate_class, subject=str(uuid4()), tenant_id=uuid4())


def test_the_script_and_the_python_code_give_the_same_answer(url: str) -> None:
    assert SERVER_CLOCK in GCRA_LUA
    client = valkey.Valkey.from_url(url)
    script = client.register_script(GCRA_LUA.replace(SERVER_CLOCK, TEST_CLOCK))

    @settings(suppress_health_check=[HealthCheck.too_slow])
    @given(
        policy=st.builds(RatePolicy, st.integers(1, 700), st.integers(1, 3600)),
        start=st.integers(NOW, NOW + 10**15),
        gaps=st.lists(st.integers(0, 3) | st.integers(0, 90 * SECOND), min_size=1, max_size=25),
    )
    def run(policy: RatePolicy, start: int, gaps: list[int]) -> None:
        name, now, tat = f"test:{uuid4()}", start, None
        for gap in gaps:
            now += gap
            fresh, expected = decide(tat, now, policy)
            allowed, remaining, reset, retry = script(keys=[name], args=[policy.quota, policy.window_s, now])
            assert RateDecision(allowed == 1, remaining, reset, retry) == expected
            if fresh is not None:
                tat = fresh
                assert client.get(name) == str(fresh).encode()
        client.delete(name)

    with client:
        run()


def test_the_exact_script_and_the_python_code_give_the_same_answer(url: str) -> None:
    assert SERVER_CLOCK in EXACT_LUA
    client = valkey.Valkey.from_url(url)
    script = client.register_script(EXACT_LUA.replace(SERVER_CLOCK, TEST_CLOCK))

    @settings(suppress_health_check=[HealthCheck.too_slow])
    @given(
        policy=st.builds(RatePolicy, st.integers(1, 12), st.integers(1, 900)),
        start=st.integers(NOW, NOW + 10**15),
        # None: درست یک پنجره؛ همان میکروثانیه‌ای که درخواست پیشین دیگر شمرده نمی‌شود
        gaps=st.lists(st.none() | st.integers(0, 3) | st.integers(0, 90 * SECOND), min_size=1, max_size=30),
    )
    def run(policy: RatePolicy, start: int, gaps: list[int | None]) -> None:
        name, now = f"test:{uuid4()}", start
        live: tuple[int, ...] = ()
        for gap in gaps:
            now += policy.window_s * SECOND if gap is None else gap
            live, expected = decide_exact(live, now, policy)
            allowed, remaining, reset, retry = script(keys=[name], args=[policy.quota, policy.window_s, now])
            assert RateDecision(allowed == 1, remaining, reset, retry) == expected
            assert client.lrange(name, 0, -1) == [str(at).encode() for at in live]
            left = client.pttl(name)
            assert isinstance(left, int)
            assert 0 < left <= policy.window_s * 1000 + 1000
        client.delete(name)

    with client:
        run()


@pytest.fixture
def patient(monkeypatch: pytest.MonkeyPatch) -> None:
    """این آزمون‌ها درستی شمارش را می‌سنجند، نه تأخیر را: ۶۰ اتصال تازه روی ماشین شلوغ CI از مهلت ۲۵۰ میلی‌ثانیه می‌گذرد."""
    monkeypatch.setattr("hesabketab.kernel.ratelimit.valkey._TIMEOUT_S", 10.0)


@pytest.mark.usefixtures("patient")
async def test_a_burst_from_many_connections_gets_exactly_the_quota(url: str) -> None:
    """چهار فرایند (چهار pool) با هم: شمارنده مشترک و اتمی است."""
    limiters = [ValkeyRateLimiter(url) for _ in range(4)]
    policy, shared = RatePolicy(20, 3600), key()
    try:
        assert all([await limiter.ping() for limiter in limiters])
        answers = await asyncio.gather(*(limiters[i % 4].hit(shared, policy) for i in range(60)))
        assert sum(a.allowed for a in answers) == 20
        assert sorted(a.remaining for a in answers if a.allowed) == list(range(20))
        assert {a.remaining for a in answers if not a.allowed} == {0}
        assert all(170 <= a.retry_after_s <= 180 for a in answers if not a.allowed)
        assert (await limiters[0].hit(key(), policy)).remaining == 19  # کلید دیگر مستقل است
    finally:
        for limiter in limiters:
            await limiter.aclose()


@pytest.mark.usefixtures("patient")
async def test_a_login_burst_from_many_connections_gets_exactly_the_quota(url: str) -> None:
    limiters = [ValkeyRateLimiter(url) for _ in range(4)]
    policy, shared = RatePolicy(20, 3600), key(RateClass.AUTH_LOGIN_NAME)
    try:
        answers = await asyncio.gather(*(limiters[i % 4].hit(shared, policy) for i in range(60)))
        assert sorted(a.remaining for a in answers if a.allowed) == list(range(20))
        assert all(3590 <= a.retry_after_s <= 3600 for a in answers if not a.allowed)
    finally:
        for limiter in limiters:
            await limiter.aclose()


@pytest.mark.parametrize("rate_class", [RateClass.WRITE, RateClass.AUTH_LOGIN])
async def test_the_quota_comes_back_after_retry_after_and_the_key_expires(url: str, rate_class: RateClass) -> None:
    limiter, policy, one = ValkeyRateLimiter(url), RatePolicy(1, 1), key(rate_class)
    try:
        assert (await limiter.hit(one, policy)).allowed
        refused = await limiter.hit(one, policy)
        assert (refused.allowed, refused.retry_after_s) == (False, 1)
        with valkey.Valkey.from_url(url) as client:
            (name,) = list(client.scan_iter(f"rl:{one.tenant_id}:*"))
            assert one.subject.encode() not in name  # شناسهٔ کاربر، IP یا نام ورود در Valkey خوانا نیست
            assert 0 < int(client.pttl(name)) <= 2000
        await asyncio.sleep(refused.retry_after_s)
        assert (await limiter.hit(one, policy)).allowed
    finally:
        await limiter.aclose()


async def test_a_stopped_server_degrades_and_a_started_one_is_used_again(server: ValkeyServer) -> None:
    """قطع Valkey: خواندن و نوشتن با شمارندهٔ درون‌فرایند ادامه می‌یابد و ورود بسته می‌ماند."""

    class NoStore:
        async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
            raise RateLimiterUnavailableError("no store")

    now = [0.0]
    shared = ValkeyRateLimiter(server.url)
    limiter = FallbackRateLimiter(shared=shared, strict=NoStore(), local=LocalRateLimiter(), clock=lambda: now[0])
    try:
        assert (await limiter.hit(key(), RatePolicy(5, 60))).remaining == 4
        assert not limiter.degraded
        server.stop()
        started = time.monotonic()
        assert (await enforce(limiter, key()))["RateLimit"].startswith('"write"')
        assert time.monotonic() - started < 2
        with pytest.raises(ProblemError) as closed:
            await enforce(limiter, key(RateClass.AUTH_LOGIN))
        assert closed.value.code is ErrorCode.SERVICE_UNAVAILABLE
        assert not await shared.ping()
        assert limiter.degraded[RateClass.WRITE] >= 1
        assert limiter.degraded[RateClass.AUTH_LOGIN] == 1

        before = limiter.degraded.total()
        server.start()
        now[0] += 5.0
        assert (await enforce(limiter, key(RateClass.AUTH_LOGIN)))["RateLimit"].startswith('"auth.login"')
        assert limiter.degraded.total() == before
    finally:
        await shared.aclose()
