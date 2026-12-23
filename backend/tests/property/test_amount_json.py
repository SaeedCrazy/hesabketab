"""INV-API-06: مبلغ، مقدار و نرخ در JSON همیشه رشتهٔ دهدهی‌اند و رفت و برگشتشان دقیق است."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.money.amount import AMOUNT_PATTERN, Amount, Qty, Rate

pytestmark = pytest.mark.inv("INV-API-06")


class Line(Dto):
    amount: Amount
    qty: Qty = Decimal(1)
    rate: Rate = Decimal(1)


def decimal_strings(integer: int, fraction: int) -> st.SearchStrategy[str]:
    return st.from_regex(rf"\A-?[0-9]{{1,{integer}}}(\.[0-9]{{1,{fraction}}})?\Z")


@given(amount=decimal_strings(20, 4), qty=decimal_strings(18, 6), rate=decimal_strings(16, 12))
def test_property_roundtrip(amount: str, qty: str, rate: str) -> None:
    line = Line.model_validate_json(json.dumps({"amount": amount, "qty": qty, "rate": rate}))
    assert (line.amount, line.qty, line.rate) == (Decimal(amount), Decimal(qty), Decimal(rate))
    sent = json.loads(line.model_dump_json())
    assert all(isinstance(v, str) for v in sent.values())
    assert Line.model_validate(sent) == line
    assert sent["amount"] != "-0"
    assert "e" not in line.model_dump_json().replace("rate", "").lower()


@pytest.mark.parametrize("raw", ["12", "12.5", "-0.0001", "9" * 20 + ".9999"])
def test_a_json_number_is_rejected(raw: str) -> None:
    with pytest.raises(ValidationError, match="never a JSON number"):
        Line.model_validate_json(f'{{"amount": {raw}}}')


@pytest.mark.parametrize(
    "value",
    [
        "",
        " 1",
        "1 ",
        "1\n",
        "+1",
        "1.",
        ".5",
        "1e3",
        "NaN",
        "Infinity",
        "۱۲",
        "1,000",
        "1.00001",
        "1" * 21,
        True,
        None,
        [1],
    ],
)
def test_other_forms_are_rejected(value: Any) -> None:
    with pytest.raises(ValidationError):
        Line.model_validate({"amount": value})


def test_python_code_may_pass_decimals_but_not_floats() -> None:
    assert Line(amount=Decimal("1E+3")).model_dump(mode="json")["amount"] == "1000"
    assert Line(amount=Decimal("-0.00")).model_dump(mode="json")["amount"] == "0"
    for wrong in (0.1, Decimal("NaN"), Decimal("0.00001")):
        with pytest.raises(ValidationError):
            Line(amount=wrong)  # type: ignore[arg-type]


def test_the_contract_describes_a_string() -> None:
    for mode in ("validation", "serialization"):
        schema = Line.model_json_schema(mode=mode)["properties"]["amount"]
        assert (schema["type"], schema["format"], schema["pattern"]) == ("string", "decimal", AMOUNT_PATTERN)


def test_dto_is_frozen_and_rejects_unknown_fields() -> None:
    line = Line(amount=Decimal(1))
    with pytest.raises(ValidationError, match="frozen"):
        line.amount = Decimal(2)  # type: ignore[misc]
    with pytest.raises(ValidationError, match="Extra inputs"):
        Line.model_validate({"amount": "1", "tenant_id": "x"})
