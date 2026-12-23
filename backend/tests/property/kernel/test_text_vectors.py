"""INV-TXT-01: `fa-norm-v1` در پایتون همان خروجی SQL و TypeScript را می‌دهد (۰۲ §۵.۱۴)."""

from __future__ import annotations

from typing import Any

import pytest
from tests.support.vectors import vectors

from hesabketab.kernel.text.digits import group_digits, to_latin_digits, to_persian_digits
from hesabketab.kernel.text.normalize import (
    NORMALIZER_VERSION,
    fa_normalize_ident,
    fa_normalize_text,
    fa_search_key,
)

GOLDEN = vectors("text/fa_norm_v1.json")


@pytest.mark.inv("INV-TXT-01")
@pytest.mark.parametrize("vector", GOLDEN["vectors"], ids=lambda v: v["id"])
def test_fa_norm_vectors(vector: dict[str, Any]) -> None:
    assert GOLDEN["normalizer"] == NORMALIZER_VERSION
    assert fa_normalize_text(vector["input"]) == vector["text"]
    assert fa_normalize_ident(vector["input"]) == vector["ident"]
    assert fa_search_key(vector["input"]) == vector["search"]


def test_null_stays_null() -> None:
    assert (fa_normalize_text(None), fa_normalize_ident(None), fa_search_key(None)) == (None, None, None)


@pytest.mark.parametrize(
    ("value", "latin", "persian"),
    [("۱۲۳", "123", "۱۲۳"), ("١٢٣", "123", "۱۲۳"), ("کد 9۹٩", "کد 999", "کد ۹۹۹"), ("", "", "")],
)
def test_digits(value: str, latin: str, persian: str) -> None:
    assert to_latin_digits(value) == latin
    assert to_persian_digits(value) == persian


@pytest.mark.parametrize(
    ("value", "grouped"),
    [("0", "0"), ("999", "999"), ("1000", "1,000"), ("-1234567.5", "-1,234,567.5"), ("-100", "-100")],
)
def test_group_digits(value: str, grouped: str) -> None:
    assert group_digits(value) == grouped
