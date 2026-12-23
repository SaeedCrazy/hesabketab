"""INV-API-06 و D-29: `float` در پول، دفتر کل و قواعد وجود ندارد.

ruff نام داخلی پایتون را ممنوع نمی‌کند، پس دروازه این آزمون است.
"""

from __future__ import annotations

import ast

import pytest
from tests.support.source import PACKAGE, Source, sources

GUARDED = ("kernel/money/", "ledger/", "rules/")


def floats(source: Source) -> list[str]:
    found = []
    for node in ast.walk(source.tree):
        is_name = isinstance(node, ast.Name) and node.id == "float"
        is_literal = isinstance(node, ast.Constant) and isinstance(node.value, float)
        is_type = isinstance(node, ast.Attribute | ast.alias) and "float" in (
            node.attr if isinstance(node, ast.Attribute) else node.name
        )
        if is_name or is_literal or is_type:
            found.append(f"{source.name}:{getattr(node, 'lineno', 0)}")
    return found


@pytest.mark.inv("INV-API-06")
def test_no_float_in_money_code() -> None:
    guarded = [s for s in sources() if s.name.startswith(GUARDED)]
    assert len(guarded) >= 6
    assert [p for s in guarded for p in floats(s)] == []


@pytest.mark.parametrize(
    ("code", "count"),
    [
        ("x = float(y)", 1),
        ("def f(rate: float) -> None: ...", 1),
        ("x = 0.1", 1),
        ("x = 1e3", 1),
        ("import numpy; numpy.float64(1)", 1),
        ("x = Decimal('0.1'); y = 'float'", 0),
    ],
)
def test_the_scan_catches_floats(code: str, count: int) -> None:
    assert len(floats(Source(PACKAGE / "ledger" / "domain" / "x.py", code))) == count
