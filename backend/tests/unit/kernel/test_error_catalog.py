"""کاتالوگ خطا (R-ERR، ۰۱ §۵-۲۲-۲): قاعده‌ها، فقط‌افزودنی بودن (INV-API-05) و کدهای درست (INV-API-14)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import hesabketab
from hesabketab.kernel.http.error_catalog import (
    CATEGORIES,
    CODE_RE,
    ErrorCatalogError,
    ErrorDef,
    lint,
    load_defs,
    member_name,
    parse_file,
    released_violations,
)
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError, encode_params, render_detail

PACKAGE = Path(hesabketab.__file__).parent
RELEASED = PACKAGE.parents[2] / "tools" / "codegen" / "errors_released.json"

VALID = """
module: ledger
errors:
  - code: ledger.journal.unbalanced
    status: 422
    category: rule
    retryable: false
    title: {fa: "سند تراز نیست", en: "Journal is not balanced"}
    detail: {fa: "جمع بدهکار و بستانکار برابر نیست.", en: "Debits and credits differ."}
    since: "2026.12.0"
    db: {message_prefix: HK_LEDGER_UNBALANCED}
"""
SOURCE = "ledger/api/errors/posting.yaml"


def one(text: str = VALID, source: str = SOURCE) -> list[ErrorDef]:
    return parse_file(text, source)


@pytest.mark.inv("INV-API-14")
def test_codes_follow_r_err() -> None:
    defs = load_defs(PACKAGE)
    assert lint(defs) == []
    assert {c.value for c in ErrorCode} == {d.code for d in defs if d.alias_of is None}
    for code, definition in CATALOG.items():
        assert CODE_RE.fullmatch(code.value)
        assert definition.category in CATEGORIES
        is_internal = code.value.split(".")[1] == "internal"
        assert is_internal == (definition.status == 500) == (definition.category == "internal")
        assert code.name == member_name(code.value)


@pytest.mark.inv("INV-API-05")
def test_append_only_vs_previous_release() -> None:
    released: dict[str, dict[str, Any]] = json.loads(RELEASED.read_text(encoding="utf-8"))
    assert "core.validation.failed" in released
    assert released_violations(load_defs(PACKAGE), released) == []


@pytest.mark.inv("INV-API-05")
def test_removing_or_redefining_a_released_code_is_a_violation() -> None:
    released = {
        "ledger.journal.unbalanced": {"status": 409, "category": "rule", "retryable": False},
        "ledger.journal.gone": {"status": 404, "category": "not_found", "retryable": False},
    }
    problems = released_violations(one(), released)
    assert len(problems) == 2
    assert "was redefined: {'status': (409, 422)}" in problems[0]
    assert "ledger.journal.gone was removed" in problems[1]
    alias = one(f'{VALID}  - {{code: ledger.journal.gone, alias_of: ledger.journal.unbalanced, since: "2026.12.0"}}\n')
    assert len(released_violations(alias, released)) == 1  # نام کهنه با alias_of می‌ماند


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("ledger.journal.unbalanced", "ledger.unbalanced"), "[1]"),
        (("ledger.journal.unbalanced", "Ledger.journal.unbalanced"), "[1]"),
        (("code: ledger.", "code: tax."), "[2] tax.journal.unbalanced is not in the namespace"),
        (("module: ledger", "module: tax"), "[2]"),
        (("status: 422", "status: 500"), "[3]"),
        (("ledger.journal.unbalanced", "ledger.internal.unbalanced"), "[3]"),
        (("status: 422", "status: 200"), "[3]"),
        (("category: rule", "category: bug"), "[3]"),
        (("2026.12.0", "1.0"), "[1]"),
        (("HK_LEDGER_UNBALANCED", "ledger_unbalanced"), "[5]"),
        (("HK_LEDGER_UNBALANCED", "HK_L*_X"), "[5]"),
        (("HK_LEDGER_UNBALANCED", "HK_TENANT_READ_ONLY"), "[6]"),
        (("message_prefix: HK_LEDGER_UNBALANCED", 'sqlstate: "23505"'), "[6]"),
        (("message_prefix: HK_LEDGER_UNBALANCED", "message_prefix: HK_LEDGER_X, pointer: /amount"), "[3]"),
        (('en: "Journal is not balanced"', 'en: "سند تراز نیست"'), "[text]"),
        (('fa: "سند تراز نیست"', 'fa: "Not balanced"'), "[text]"),
        (('en: "Debits and credits differ."', 'en: " "'), "[text]"),
        (('en: "Debits and credits differ."', 'en: "Difference is {amount}."'), "[text]"),
        (("retryable: false", "retryable: false\n    params: {amount: money}"), "[params]"),
        (('fa: "سند تراز نیست"', 'fa: "جزئیات در errors آمده است"'), "technical names ['errors']"),
        (('fa: "سند تراز نیست"', 'fa: "سرآیند If-Match را بفرستید"'), "technical names ['If-Match']"),
        (('fa: "سند تراز نیست"', 'fa: "کارها در setup_tasks است"'), "technical names ['setup_tasks']"),
    ],
)
def test_lint_rejects(change: tuple[str, str], message: str) -> None:
    broken = VALID.replace(*change)
    assert broken != VALID
    assert any(message in p for p in lint(one(broken))), lint(one(broken))


def test_lint_rejects_duplicates_and_bad_aliases() -> None:
    second = one(VALID.replace("unbalanced", "not_balanced"), "ledger/api/errors/closing.yaml")
    assert any("[5] db 'HK_LEDGER_UNBALANCED' is defined 2 times" in p for p in lint([*one(), *second]))
    assert any("[5] code" in p for p in lint([*one(), *one()]))
    nested = one(VALID.replace("unbalanced", "unbalanced.by_currency").replace("HK_LEDGER_UN", "HK_LEDGER_X"))
    assert any("message tree would be ambiguous" in p for p in lint([*one(), *nested]))
    ghost = one(VALID + '  - {code: ledger.journal.old, alias_of: ledger.journal.ghost, since: "2026.12.0"}\n')
    assert any(p.startswith("[4]") for p in lint(ghost))


def test_only_the_kernel_catalogue_maps_a_sqlstate() -> None:
    kernel = (
        VALID.replace("module: ledger", "module: core")
        .replace("ledger.journal", "core.journal")
        .replace("message_prefix: HK_LEDGER_UNBALANCED", 'sqlstate: "23505", message_prefix: HK_TENANT_X')
    )
    assert lint(one(kernel, "kernel/errors.yaml")) == []


@pytest.mark.parametrize(
    "text",
    [
        "module: ledger\n",
        "module: ledger\nerrors: []\n",
        "module: ledger\nerrors: [x]\n",
        VALID.replace("    retryable: false\n", ""),
        VALID.replace("module: ledger", "module: [ledger"),
        VALID.replace("retryable: false", "retryable: maybe"),
        VALID.replace("status: 422", 'status: "422"'),
        VALID.replace("retryable: false", "retryable: false\n    colour: red"),
        VALID.replace(', en: "Journal is not balanced"', ""),
        VALID.replace("message_prefix:", "prefix:"),
        VALID.replace("message_prefix: HK_LEDGER_UNBALANCED", "message_prefix: []"),
        VALID.replace("message_prefix: HK_LEDGER_UNBALANCED", "pointer: amount"),
        VALID.replace("retryable: false", "retryable: false\n    params: [a]"),
        VALID + "  - {code: ledger.journal.old, alias_of: ledger.journal.unbalanced}\n",
    ],
)
def test_malformed_files_are_refused(text: str) -> None:
    with pytest.raises(ErrorCatalogError):
        one(text)


# ---------------------------------------------------------------- پارامترها


def test_params_are_checked_against_the_catalogue() -> None:
    with pytest.raises(ValueError, match="is not declared"):
        ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": "x", "extra": "x"})
    with pytest.raises(ValueError, match="must be string, not int"):
        ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": 3})


def test_every_text_renders_in_both_languages() -> None:
    """هر کد با مقدار نمونهٔ پارامترهایش متن کامل دارد؛ هیچ `{…}` به کاربر نمی‌رسد."""
    samples: dict[str, Any] = {
        "string": "نمونه",
        "integer": 12,
        "boolean": True,
        "amount": Decimal("1500000"),
        "date": date(2026, 3, 21),
        "datetime": datetime(2026, 3, 21, 9, 30, tzinfo=UTC),
        "uuid": UUID(int=7),
        "list": ["a", "b"],
        "object": {"a": 1},
    }
    for code, definition in CATALOG.items():
        params = encode_params(code, {n: samples[k] for n, k in definition.params.items()})
        json.dumps(params)
        for lang in ("fa", "en"):
            text = render_detail(code, lang, params)
            assert "{" not in text, code


def test_amounts_in_persian_text_use_persian_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = one(
        VALID.replace("retryable: false", "retryable: false\n    params: {amount: amount, count: integer}")
        .replace("جمع بدهکار و بستانکار برابر نیست.", "{count} سطر، اختلاف {amount}")
        .replace("Debits and credits differ.", "{count} lines, difference {amount}")
    )[0]
    monkeypatch.setitem(CATALOG, ErrorCode.INTERNAL_PORT_MISSING, definition)
    params = encode_params(ErrorCode.INTERNAL_PORT_MISSING, {"amount": Decimal("-1234567.5"), "count": 1500})
    assert params == {"amount": "-1234567.5", "count": 1500}
    assert render_detail(ErrorCode.INTERNAL_PORT_MISSING, "fa", params) == "۱۵۰۰ سطر، اختلاف -۱٬۲۳۴٬۵۶۷٫۵"
    assert render_detail(ErrorCode.INTERNAL_PORT_MISSING, "en", params) == "1500 lines, difference -1,234,567.5"
    with pytest.raises(ValueError, match="missing parameters"):
        encode_params(ErrorCode.INTERNAL_PORT_MISSING, {"amount": Decimal(1), "count": None})
    for wrong in ({"amount": 5}, {"amount": Decimal(1), "count": True}):
        with pytest.raises(ValueError, match="must be"):
            encode_params(ErrorCode.INTERNAL_PORT_MISSING, wrong)
