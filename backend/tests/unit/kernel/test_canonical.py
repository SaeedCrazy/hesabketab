"""JSON متعارف: متن ممیزی و بایت‌های RFC 8785 (۰۲ §۵.۶، INV-API-06)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.canonical import canonical_json, decimal_text, jcs, json_ready
from hesabketab.kernel.money.amount import Amount

TEHRAN = timezone(timedelta(hours=3, minutes=30))


class Colour(StrEnum):
    RED = "red"


class Line(Dto):
    amount: Amount


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", "0"), ("-0.00", "0"), ("1E+3", "1000"), ("12.500", "12.5"), ("100", "100"), ("-7.10", "-7.1"),
        ("99999999999999999999.9999", "99999999999999999999.9999"), ("1E-12", "0.000000000001"),
    ],
)  # fmt: skip
def test_decimal_text(value: str, expected: str) -> None:
    assert decimal_text(Decimal(value)) == expected


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_decimal_text_refuses_non_numbers(value: str) -> None:
    with pytest.raises(ValueError, match="finite"):
        decimal_text(Decimal(value))


def test_json_ready_covers_domain_types() -> None:
    value = {
        Colour.RED: Decimal("10.50"),
        "at": datetime(2026, 12, 1, 0, 30, tzinfo=TEHRAN),
        "on": date(2026, 12, 1),
        "id": UUID(int=1),
        "line": Line(amount=Decimal(5)),
        "set": {"b", "a"},
        "tuple": (1, None, True),
    }
    assert json_ready(value) == {
        "red": "10.5",
        "at": "2026-11-30T21:00:00Z",
        "on": "2026-12-01",
        "id": str(UUID(int=1)),
        "line": {"amount": "5"},
        "set": ["a", "b"],
        "tuple": [1, None, True],
    }


@pytest.mark.parametrize("value", [1.5, float("nan"), b"x", object(), {"a": [1.0]}, {None: 1}, {1: 2}])
def test_values_without_a_canonical_form_are_refused(value: object) -> None:
    with pytest.raises(TypeError):
        json_ready(value)


def test_canonical_json_is_readable_and_stable() -> None:
    assert canonical_json({"ب": 1, "a": {"z": "علی", "b": []}}) == '{"a":{"b":[],"z":"علی"},"ب":1}'


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"b": 1, "a": "é"}, '{"a":"é","b":1}'),
        # RFC 8785 §۳.۲.۳: ترتیب واحدهای UTF-16، پس U+1F600 پیش از U+FB33 است
        (
            {"\u20ac": 1, "\r": 2, "\ufb33": 3, "1": 4, "\U0001f600": 5},
            '{"\\r":2,"1":4,"\u20ac":1,"\U0001f600":5,"\ufb33":3}',
        ),
        (["\u0007", "</script>"], '["\\u0007","</script>"]'),
    ],
)
def test_jcs_follows_rfc_8785(value: object, expected: str) -> None:
    assert jcs(value).decode() == expected


def test_jcs_refuses_integers_javascript_would_round() -> None:
    assert jcs(2**53 - 1) == b"9007199254740991"
    with pytest.raises(ValueError, match="9007199254740992"):
        jcs(2**53)


@given(st.dictionaries(st.text(st.characters(exclude_categories=["Cs"])), st.integers(-(2**53) + 1, 2**53 - 1)))
def test_property_key_order_never_matters(value: dict[str, int]) -> None:
    shuffled = dict(reversed(value.items()))
    assert canonical_json(value) == canonical_json(shuffled)
    assert jcs(value) == jcs(shuffled)
    assert json.loads(jcs(value)) == json.loads(canonical_json(value)) == value


def test_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match=r"aware|timezone|naive"):
        json_ready(datetime(2026, 1, 1))  # noqa: DTZ001
    assert json_ready(datetime(2026, 1, 1, tzinfo=UTC)) == "2026-01-01T00:00:00Z"
