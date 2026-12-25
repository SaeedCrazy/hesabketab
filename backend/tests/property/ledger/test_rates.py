"""نرخ ارز: آخرین نرخ همان روز یا پیش از آن، و تبدیل دقیق با یک بار گرد کردن (INV-LED-37)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from tests.support.ledger import Books

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money import RoundingMode
from hesabketab.ledger.api.rates import FxRateService
from hesabketab.ledger.domain.rates import RatePoint, convert_at

BASE = date(2026, 6, 1)
RATES = FxRateService()
MODES: dict[RoundingMode, str] = {
    "half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN, "truncate": ROUND_DOWN,
}  # fmt: skip
amounts = st.decimals(min_value=Decimal("-1e12"), max_value=Decimal("1e12"), places=2)
rate_values = st.decimals(min_value=Decimal("0.00000001"), max_value=Decimal("9999999"), places=8)


@pytest.mark.inv("INV-LED-37")
@given(amount=amounts, rate=rate_values, minor_unit=st.integers(0, 4), mode=st.sampled_from(sorted(MODES)))
def test_inv_led_37_conversion_rounds_the_exact_product_once(
    amount: Decimal, rate: Decimal, minor_unit: int, mode: RoundingMode
) -> None:
    """داور: ضرب بی گرد با دقت ۶۰ رقم، سپس یک بار گرد. قرینهٔ مبلغ قرینهٔ همان عدد را می‌دهد."""
    with localcontext(prec=60):
        judge = (amount * rate).quantize(Decimal(1).scaleb(-minor_unit), rounding=MODES[mode])
    converted = convert_at(amount, RatePoint(rate, BASE), minor_unit, mode)
    assert converted.base == judge
    assert (converted.rate, converted.rate_date) == (rate, BASE)
    assert convert_at(-amount, RatePoint(rate, BASE), minor_unit, mode).base == -judge


@pytest.mark.inv("INV-LED-37")
@given(age=st.integers(-400, 400), limit=st.integers(0, 366))
def test_a_rate_of_tomorrow_or_a_stale_rate_does_not_count(age: int, limit: int) -> None:
    point = RatePoint(Decimal(1), BASE)
    assert point.is_fresh(BASE + timedelta(days=age), limit) == (0 <= age <= limit)


@pytest.mark.db
@pytest.mark.inv("INV-LED-37")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(
    known=st.dictionaries(st.integers(-20, 5), st.integers(1, 10**7), max_size=8),
    on=st.integers(-25, 10),
    amount=st.integers(1, 10**6),
)
async def test_inv_led_37_latest_rate_on_or_before(books: Books, known: dict[int, int], on: int, amount: int) -> None:
    """نرخ پیش‌فرض قالب هفت روز اعتبار دارد؛ نبود نرخ و نرخ کهنه یک خطا با تاریخ آخرین نرخ‌اند، نه نرخ حدسی."""
    async with books.discard() as uow:
        for day, rate in known.items():
            await RATES.set_rate(uow, "official", "USD", BASE + timedelta(days=day), Decimal(rate))
        earlier = [day for day in known if day <= on]
        when = BASE + timedelta(days=on)
        if earlier and on - max(earlier) <= 7:
            event("converted")
            found = await RATES.convert(uow, books.company_id, Decimal(amount), "USD", when, "official")
            best = max(earlier)
            assert (found.rate, found.rate_date) == (Decimal(known[best]), BASE + timedelta(days=best))
            assert found.base == Decimal(amount) * known[best]
            return
        event("refused")
        with pytest.raises(ProblemError) as caught:
            await RATES.convert(uow, books.company_id, Decimal(amount), "USD", when, "official")
        assert caught.value.code is ErrorCode.LEDGER_FX_RATE_MISSING
        last = (BASE + timedelta(days=max(earlier))).isoformat() if earlier else None
        assert caught.value.params == {"currency": "USD", "last_rate_date": last}
