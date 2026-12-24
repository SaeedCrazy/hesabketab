"""شکل مقدار قانونی: پایتون همان می‌گوید که پایگاه داده (INV-RUL-04، INV-RUL-05، INV-RUL-18)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from tests.support.database import Database
from tests.support.rules import SOURCE, content, irr, rule

from hesabketab.rules.domain.evaluation import ParamDef
from hesabketab.rules.domain.package import PackageRefusal, PackageRefusedError, check_content, parse_content
from hesabketab.rules.domain.values import binary_numbers, fields_problem, numeric, value_valid

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
TYPES = ["money", "decimal", "percent", "ratio", "integer", "boolean", "text", "enum", "date", "table", "json"]
TEXTS = st.sampled_from(
    ["", "0", "-1", "7.33", "100", "100.0000001", "1e3", "۱۲", " 5", "1.2345", "1.23456", "IRR", "yes", "no", "٪",
     "2026-02-29", "2024-02-29", "2026-2-1", "0001-01-01", "true", "1.", ".5", "+1", "5\n"]
)  # fmt: skip
ATOMS = st.one_of(st.none(), st.booleans(), st.integers(-(2**40), 2**40), TEXTS)
SHAPES = st.one_of(
    ATOMS,
    st.lists(ATOMS, max_size=2),
    st.dictionaries(st.sampled_from(["v", "rows", "amount", "unit", "x"]),
                    st.one_of(ATOMS, st.lists(ATOMS, max_size=2)), max_size=4),
    st.fixed_dictionaries({"amount": st.one_of(TEXTS, st.integers(0, 9)),
                           "unit": st.sampled_from(["IRR", "IRT", "IRR_NEW", "USD", None])}),
    st.builds(lambda v: {"v": v}, st.one_of(ATOMS, st.dictionaries(st.sampled_from(["a", "b"]), ATOMS))),
    st.builds(lambda v: {"rows": v}, st.lists(ATOMS, max_size=2)),
)  # fmt: skip


@pytest.mark.inv("INV-RUL-04")
@given(kind=st.sampled_from(TYPES), value=SHAPES)
@example(kind="money", value={"amount": "1.0", "unit": None})
@example(kind="date", value={"v": "2023-02-29"})
@example(kind="decimal", value={"v": "5\n"})
@example(kind="integer", value={"v": True})
@example(kind="json", value={"v": []})
@example(kind="unknown", value={"v": "1"})
@SHARED
def test_both_sides_accept_the_same_shapes(db: Database, kind: str, value: Any) -> None:
    choices = ["yes", "no"]
    with db.admin() as conn:
        row = conn.execute(
            "SELECT rules.value_valid(%s, %s::text[], %s::jsonb)", (kind, choices, json.dumps(value))
        ).fetchone()
    assert row == (value_valid(kind, choices, value),), (kind, value)


@pytest.mark.inv("INV-RUL-18")
@given(
    fields=st.dictionaries(
        st.sampled_from(["a", "b"]), st.sampled_from(["boolean", "number", "string", "object", "array"]), min_size=1
    ),
    value=st.one_of(
        st.dictionaries(st.sampled_from(["a", "b", "c"]), st.one_of(ATOMS, st.just([]), st.just({}))),
        st.lists(ATOMS, max_size=1),
    ),
)
@SHARED
def test_both_sides_need_the_same_fields(db: Database, fields: dict[str, str], value: Any) -> None:
    body = {"v": value}
    with db.admin() as conn:
        row = conn.execute(
            "SELECT rules.value_fields_ok(%s::jsonb, %s::jsonb)", (json.dumps(fields), json.dumps(body))
        ).fetchone()
    assert row == (fields_problem(fields, body) is None,)


@pytest.mark.inv("INV-RUL-04")
@given(amount=st.decimals(0, 10**15, places=4, allow_nan=False), unit=st.sampled_from(["IRR", "IRT"]))
@SHARED
def test_money_is_compared_in_rials(db: Database, amount: Decimal, unit: str) -> None:
    value = irr(format(amount, "f"), unit)
    with db.admin() as conn:
        row = conn.execute("SELECT rules.value_numeric('money', %s::jsonb)", (json.dumps(value),)).fetchone()
    assert row == (numeric("money", value),)


def definition(key: str, kind: str = "money", **changes: Any) -> ParamDef:
    base: dict[str, Any] = {
        "key": key, "package_code": "ir.payroll", "value_type": kind, "unit": None, "enum_values": None,
        "qualifier_kind": "none", "override_policy": "none", "override_levels": frozenset(),
    }  # fmt: skip
    return ParamDef(**(base | changes))


RANGES = st.lists(st.tuples(st.integers(0, 30), st.one_of(st.none(), st.integers(1, 15))), min_size=1, max_size=5)


@pytest.mark.inv("INV-RUL-05")
@given(ranges=RANGES)
@example(ranges=[(0, 5), (5, None)])
@example(ranges=[(0, None), (29, 1)])
def test_a_day_with_two_values_is_refused(ranges: list[tuple[int, int | None]]) -> None:
    """بازه‌ها پایان انحصاری دارند: پایان یکی می‌تواند آغاز دیگری باشد. مرجع: شمردن مقدارهای هر روز."""
    start, key = date(2026, 3, 1), "payroll.wage.min_daily"
    values = [
        rule(
            key,
            irr("1"),
            effective_from=str(start + timedelta(first)),
            effective_to=None if days is None else str(start + timedelta(first + days)),
        )
        for first, days in ranges
    ]
    crowded = any(
        sum(first <= n and (length is None or n < first + length) for first, length in ranges) > 1 for n in range(60)
    )
    document = parse_content(json.dumps(content(values=values)).encode(), "2026.11.0")
    if crowded:
        with pytest.raises(PackageRefusedError) as caught:
            check_content(document, {key: definition(key)}, ())
        assert caught.value.reason is PackageRefusal.VALUE_INVALID
    else:
        check_content(document, {key: definition(key)}, ())


@given(
    value=st.recursive(st.one_of(ATOMS, st.floats(allow_nan=False)), lambda x: st.lists(x) | st.dictionaries(TEXTS, x))
)
def test_no_binary_fraction_hides_in_a_document(value: Any) -> None:
    def count(node: Any) -> int:
        if isinstance(node, dict):
            return sum(map(count, node.values()))
        return sum(map(count, node)) if isinstance(node, list) else int(isinstance(node, float))

    assert len(list(binary_numbers(value))) == count(value)
    if count(value):
        document = content(values=[rule("payroll.x.y", {"v": value}, source_ref=SOURCE)])
        with pytest.raises(PackageRefusedError):
            parse_content(json.dumps(document).encode(), "2026.11.0")
