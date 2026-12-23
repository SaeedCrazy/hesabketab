"""حساب مبلغ (۰۱ D-29): بردار مشترک گرد کردن، دقت کامل در ۲۰ رقم، تومان و ریال جدید."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from typing import Any, get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st
from tests.support.problems import raises_problem
from tests.support.vectors import vectors

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.money.amount import (
    AmountUnitConverter,
    MoneyError,
    RoundingMode,
    multiply,
    round_amount,
    sum_amounts,
)
from hesabketab.kernel.money.money import CurrencyRef, Money

GOLDEN = vectors("money/rounding.json")
RIAL, DOLLAR = CurrencyRef("IRR", 0), CurrencyRef("USD", 2)
MODES: tuple[RoundingMode, ...] = get_args(RoundingMode)
amounts = st.decimals(min_value=Decimal(10) ** 20 * -1 + 1, max_value=Decimal(10) ** 20 - 1, places=4)
rates = st.decimals(min_value=Decimal(-(10**12)), max_value=Decimal(10**12), places=12)


@pytest.mark.parametrize("row", GOLDEN["rounding"], ids=lambda r: f"{r['value']}/{r['minor_unit']}/{r['mode']}")
def test_rounding_vectors(row: dict[str, Any]) -> None:
    assert round_amount(Decimal(row["value"]), row["minor_unit"], row["mode"]) == Decimal(row["expected"])


@pytest.mark.parametrize("row", GOLDEN["products"], ids=lambda r: f"{r['value']}*{r['factor']}/{r['mode']}")
def test_product_vectors(row: dict[str, Any]) -> None:
    result = multiply(Decimal(row["value"]), Decimal(row["factor"]), row["minor_unit"], row["mode"])
    assert result == Decimal(row["expected"])


@pytest.mark.parametrize("row", GOLDEN["units"], ids=lambda r: f"{r['value']}{r['from']}-{r['to']}/{r['factor']}")
def test_unit_vectors(row: dict[str, Any]) -> None:
    """تبدیل ورودی فقط به ارز پایه است؛ مقصد تومان حالت نمایشی TypeScript است."""
    if row["to"] == "IRT":
        return
    converter = AmountUnitConverter(new_rial_currency="IRN")
    base = "IRN" if row["to"] == "IRR_NEW" else "IRR"
    factor = Decimal(row["factor"]) if row["factor"] else None
    if row["expected"] is None:
        with pytest.raises(MoneyError, match="not exactly representable"):
            converter.to_currency(Decimal(row["value"]), row["from"], base, factor)
    else:
        assert converter.to_currency(Decimal(row["value"]), row["from"], base, factor) == Decimal(row["expected"])


@given(value=amounts, minor=st.integers(0, 4), mode=st.sampled_from(MODES))
def test_property_rounding_is_close_symmetric_and_stable(value: Decimal, minor: int, mode: RoundingMode) -> None:
    rounded = round_amount(value, minor, mode)
    unit = Fraction(1, 10**minor)
    distance = abs(Fraction(rounded) - Fraction(value))
    assert distance < unit if mode == "truncate" else distance <= unit / 2
    assert Fraction(rounded) % unit == 0
    assert round_amount(-value, minor, mode) == -rounded
    assert round_amount(rounded, minor, mode) == rounded
    assert not rounded.is_signed() or rounded < 0  # «-0» وجود ندارد


@given(value=amounts, rate=rates, mode=st.sampled_from(MODES))
def test_property_multiply_is_exact_before_rounding(value: Decimal, rate: Decimal, mode: RoundingMode) -> None:
    exact = Fraction(value) * Fraction(rate)
    distance = abs(Fraction(multiply(value, rate, 4, mode)) - exact)
    assert distance < Fraction(1, 10**4) if mode == "truncate" else distance <= Fraction(1, 2 * 10**4)


@given(st.lists(amounts, max_size=50))
def test_property_sum_is_exact(values: list[Decimal]) -> None:
    assert Fraction(sum_amounts(values)) == sum((Fraction(v) for v in values), Fraction(0))


def test_default_precision_would_lose_money() -> None:
    """دلیل MONEY_CONTEXT: دقت ۲۸ رقمی پیش‌فرض همین حاصل‌ضرب را بی‌صدا گرد می‌کند."""
    value, rate = Decimal("99999999999999999999.9999"), Decimal("1234567.123456789012")
    assert Fraction(value * rate) != Fraction(value) * Fraction(rate)
    assert multiply(value, rate, 4) == Decimal("123456712345678901199999876.5433")


@pytest.mark.parametrize(
    ("value", "minor", "mode"), [("1", 5, "half_up"), ("1", -1, "half_up"), ("NaN", 0, "half_up"), ("1", 0, "ceil")]
)
def test_rounding_rejects(value: str, minor: int, mode: Any) -> None:
    with pytest.raises(MoneyError):
        round_amount(Decimal(value), minor, mode)


@pytest.mark.parametrize(
    ("unit", "base", "factor", "message"),
    [
        ("IRT", "USD", None, "apply only to a rial"),
        ("IRR_NEW", "IRR", None, "factor of the date"),
        ("IRR", "IRN", None, "factor of the date"),
        ("IRR", "IRN", Decimal(0), "factor of the date"),
        ("IRR", "IRN", Decimal("Infinity"), "factor of the date"),
    ],
)
def test_unit_conversion_needs_a_known_factor(unit: Any, base: str, factor: Decimal | None, message: str) -> None:
    with pytest.raises(MoneyError, match=message):
        AmountUnitConverter(new_rial_currency="IRN").to_currency(Decimal(10), unit, base, factor)


def test_units_without_a_new_rial() -> None:
    converter = AmountUnitConverter()
    assert converter.to_currency(Decimal(10), "IRT", "IRR", None) == 100
    with pytest.raises(MoneyError, match="apply only to a rial"):
        converter.to_currency(Decimal(10), "IRR", "IRN", Decimal(10000))
    assert AmountUnitConverter("IRN").to_currency(Decimal("2.5"), "IRR_NEW", "IRN", None) == Decimal("2.5")


def test_money_never_rounds_the_input() -> None:
    assert Money.parse("12.50", DOLLAR) == Money(Decimal("12.5"), "USD")
    assert Money.parse(Decimal(1000), RIAL) == Money(Decimal(1000), "IRR")
    for value, currency, code in (
        ("12.5", RIAL, ErrorCode.VALIDATION_AMOUNT_PRECISION),
        ("12.505", DOLLAR, ErrorCode.VALIDATION_AMOUNT_PRECISION),
        ("1,000", RIAL, ErrorCode.VALIDATION_AMOUNT_FORMAT),
        ("۱۲", RIAL, ErrorCode.VALIDATION_AMOUNT_FORMAT),
        ("1" * 21, RIAL, ErrorCode.VALIDATION_AMOUNT_FORMAT),
    ):
        with raises_problem(ErrorCode.VALIDATION_FAILED) as caught:
            Money.parse(value, currency, pointer="/lines/0/debit")
        assert caught.value.errors is not None
        assert [(e.pointer, e.code) for e in caught.value.errors] == [("/lines/0/debit", code)]
