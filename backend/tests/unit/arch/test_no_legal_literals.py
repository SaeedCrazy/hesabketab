"""INV-CMP-03: هیچ نرخ، سقف، مهلت یا قالب قانونی در کد نیست؛ همه از `RuleEvaluator` می‌آید.

سه نگهبان: (۱) در ماژول‌های مالیات، حقوق و دارایی هر عددی جز ثابت‌های حساب باید نام داشته باشد و نامش قانونی نباشد؛
(۲) در همهٔ کد، ثابت یا پیش‌فرضی با نام قانونی مقدار عددی نمی‌گیرد؛ (۳) جدول‌های مقدار قواعد را فقط خود `rules` می‌خواند، پس
راهی جز ارزیاب (و خطای «مقدار ندارد» آن) نیست.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

import pytest
from tests.support.source import PACKAGE, Source, sources

CALCULATING = ("tax/", "payroll/", "assets/")
# صفر و یک، علامت، درصد و تعداد رقم ارز؛ ماه و هفته و روز هم کار `kernel/time` است نه این ماژول‌ها
ARITHMETIC = {0, 1, -1, 2, 10, 100}
LEGAL_NAME = re.compile(
    r"(?:^|_)(?:vat|tax|levy|ssi|insurance|insured|wage|salary|payroll|overtime|severance|eidi|seniority|depreciation|"
    r"retention|statutory|moadian|eledger|redenomination|penalty|exemption)(?:_|$)",
    re.IGNORECASE,
)
# نامی که مقدارش قانون نیست: اندازهٔ دسته، مهلت شبکه، طول شناسه و مانند آن
TECHNICAL_NAME = re.compile(
    r"(?:^|_)(?:batch|timeout|retries|attempts|bytes|length|len|digits|width|size|limit|priority|port|version|lock|space|layer)"
    r"(?:_|$)",
    re.IGNORECASE,
)
RULE_TABLES = re.compile(r"\brules\.(?:param_value|package|golden_test|param_override)\b(?!\.)")


def number(node: ast.AST | None) -> bool:
    """عدد نوشته‌شده در کد، تنها یا درون `Decimal("9")` و مانند آن."""
    if isinstance(node, ast.UnaryOp):
        return number(node.operand)
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int) and not isinstance(node.value, bool)
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) in {"Decimal", "Fraction", "date"}:
        return any(isinstance(a, ast.Constant) for a in node.args)
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return any(number(item) for item in node.elts)
    return isinstance(node, ast.Dict) and any(number(item) for item in node.values)


def name_of(target: ast.AST) -> str:
    return str(getattr(target, "id", None) or getattr(target, "attr", ""))


def named_values(tree: ast.Module) -> Iterator[tuple[str, ast.AST, int]]:
    """نام و مقدار هر انتساب، پیش‌فرض آرگومان و آرگومان نام‌دار فراخوانی."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield name_of(target), node.value, node.lineno
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            yield name_of(node.target), node.value, node.lineno
        elif isinstance(node, ast.arguments):
            positional = [*node.posonlyargs, *node.args]
            for arg, default in zip(reversed(positional), reversed(node.defaults), strict=False):
                yield arg.arg, default, default.lineno
            for arg, given in zip(node.kwonlyargs, node.kw_defaults, strict=True):
                if given is not None:
                    yield arg.arg, given, given.lineno
        elif isinstance(node, ast.keyword) and node.arg is not None:
            yield node.arg, node.value, node.value.lineno


def legal_constants(source: Source) -> list[str]:
    return [
        f"{source.name}:{line} {name}"
        for name, value, line in named_values(source.tree)
        if LEGAL_NAME.search(name) and not TECHNICAL_NAME.search(name) and number(value)
    ]


def bare_numbers(source: Source) -> list[str]:
    """عدد بی‌نام در ماژول محاسبه‌گر: `gross * 7 / 30` همان پارامتر قانونی است که نامش پنهان مانده."""
    if not source.name.startswith(CALCULATING):
        return []
    allowed = {id(value) for name, value, _ in named_values(source.tree) if TECHNICAL_NAME.search(name)}
    found = []
    for node in ast.walk(source.tree):
        if id(node) in allowed or not isinstance(node, ast.Constant) or isinstance(node.value, bool):
            continue
        text = node.value if isinstance(node.value, str) else ""
        is_number = isinstance(node.value, int) and node.value not in ARITHMETIC
        if is_number or re.fullmatch(r"[0-9]+\.[0-9]+|[0-9]{2,}", text):
            found.append(f"{source.name}:{node.lineno} {node.value!r}")
    return found


def rule_table_readers(source: Source) -> list[str]:
    if source.name.startswith("rules/"):
        return []
    return [f"{source.name}:{line}" for line, text in source.strings if RULE_TABLES.search(text)]


@pytest.mark.inv("INV-CMP-03")
def test_no_legal_number_in_code() -> None:
    assert [p for s in sources() for p in (*legal_constants(s), *bare_numbers(s), *rule_table_readers(s))] == []


def probe(name: str, code: str) -> list[str]:
    source = Source(PACKAGE / name, code)
    return [*legal_constants(source), *bare_numbers(source), *rule_table_readers(source)]


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("sales/domain/x.py", "VAT_RATE = Decimal('9')"),
        ("sales/domain/x.py", "def total(net, *, vat_percent=9): ..."),
        ("ledger/domain/x.py", "RETENTION_YEARS: int = 10"),
        ("core/x.py", "check(min_wage=Decimal('2388728'))"),
        ("core/x.py", "SALARY_BRACKETS = {'first': 240000000}"),
        ("payroll/domain/x.py", "eidi = min(gross * 60, cap)"),
        ("payroll/domain/x.py", "share = gross * Decimal('0.07')"),
        ("tax/domain/x.py", "deadline = sold_on + timedelta(days=30)"),
        ("assets/api/x.py", "db.execute('SELECT value FROM rules.param_value WHERE key = :k')"),
        ("ledger/infra/x.py", "text('SELECT 1 FROM rules.package')"),
    ],
)
def test_the_scan_catches_legal_numbers(name: str, code: str) -> None:
    assert probe(name, code) != []


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("sales/domain/x.py", "vat = await rules.value('tax.vat.general_rate', on)"),
        ("tax/domain/x.py", "amount = base * rate / 100"),
        ("tax/jobs/x.py", "MOADIAN_BATCH_SIZE = 500"),
        ("payroll/domain/x.py", "worked = sum(days) if days else 0"),
        ("rules/infra/x.py", "text('SELECT 1 FROM rules.package')"),
        ("core/x.py", "page_size = 50"),
    ],
)
def test_the_scan_leaves_ordinary_code_alone(name: str, code: str) -> None:
    assert probe(name, code) == []
