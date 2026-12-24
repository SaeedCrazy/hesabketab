"""محاسبهٔ دو سقف نرخ: دقیق برای `auth.*` و GCRA برای بقیه.

سقف دقیق در هیچ پنجره‌ای شکسته نمی‌شود. GCRA پس از جهش تا `2 * quota - 1` درخواست در یک پنجره می‌پذیرد (ADR 0012 §۵).
در هر دو، درخواستی که مهلت اعلام‌شده را رعایت کند حتماً پذیرفته می‌شود.
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from hesabketab.kernel.ratelimit.exact import decide_exact
from hesabketab.kernel.ratelimit.gcra import SECOND, decide
from hesabketab.kernel.ratelimit.model import RatePolicy

policies = st.builds(RatePolicy, st.integers(1, 40), st.integers(1, 120))
gaps = st.lists(st.integers(0, 40 * SECOND), min_size=1, max_size=80)


@given(policy=policies, gaps=gaps, start=st.integers(0, 2**51))
def test_gcra_admits_less_than_twice_the_quota_in_a_window(policy: RatePolicy, gaps: list[int], start: int) -> None:
    tat: int | None = None
    now = start
    accepted: list[int] = []
    for gap in gaps:
        now += gap
        fresh, decision = decide(tat, now, policy)
        assert decision.allowed is (fresh is not None)
        assert 0 <= decision.remaining < policy.quota
        assert 0 <= decision.reset_s <= policy.window_s
        if fresh is None:
            assert 1 <= decision.retry_after_s <= policy.window_s
            assert decide(tat, now + decision.retry_after_s * SECOND, policy)[1].allowed
        else:
            tat = fresh
            accepted.append(now)
    window = policy.window_s * SECOND
    for i, first in enumerate(accepted):
        inside = [t for t in accepted[i:] if t < first + window]
        # جهش تا سقف، و پس از آن یکی در هر فاصله: هرگز بیش از دو برابر سقف در یک پنجره
        assert len(inside) <= 2 * policy.quota - 1
    if len(accepted) > 1 and accepted[-1] - accepted[0] == 0:
        assert len(accepted) <= policy.quota


@given(policy=policies, now=st.integers(0, 2**51))
def test_a_burst_gets_exactly_the_quota(policy: RatePolicy, now: int) -> None:
    tat: int | None = None
    remaining = []
    for _ in range(policy.quota):
        tat, decision = decide(tat, now, policy)
        assert decision.allowed
        remaining.append(decision.remaining)
    assert remaining == list(range(policy.quota - 1, -1, -1))
    assert not decide(tat, now, policy)[1].allowed


@given(policy=policies, gaps=gaps, start=st.integers(0, 2**51))
def test_an_exact_quota_holds_in_every_window(policy: RatePolicy, gaps: list[int], start: int) -> None:
    window = policy.window_s * SECOND
    live: tuple[int, ...] = ()
    now = start
    accepted: list[int] = []
    for gap in gaps:
        now += gap
        live, decision = decide_exact(live, now, policy)
        used = sum(1 for at in accepted if at > now - window)
        assert decision.allowed is (used < policy.quota)  # نه یکی بیشتر، نه یکی کمتر
        if decision.allowed:
            assert (decision.remaining, decision.retry_after_s) == (policy.quota - used - 1, 0)
            accepted.append(now)
        else:
            assert 1 <= decision.retry_after_s <= policy.window_s
            assert decision.retry_after_s <= decision.reset_s <= policy.window_s
            assert decide_exact(live, now + decision.retry_after_s * SECOND, policy)[1].allowed
            assert not decide_exact(live, now + (decision.retry_after_s - 1) * SECOND, policy)[1].allowed
        assert len(live) <= policy.quota
    for i, first in enumerate(accepted):
        assert sum(1 for at in accepted[i:] if at < first + window) <= policy.quota
