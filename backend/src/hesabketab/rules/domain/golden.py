"""آزمون طلایی بستهٔ قواعد (۰۷ §۵-۳؛ INV-RUL-07، INV-CMP-08).

هر آزمون یک ماشین‌حساب واقعی همین نسخهٔ موتور را روی مقدارهای همان بسته اجرا می‌کند و خروجی را با عددی می‌سنجد که حسابدار
امضا کرده است. مقایسه روی JSON متعارف است: `true` با `1` و «۱۰» با «10.0» یکی نیست.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from hesabketab.kernel.canonical import canonical_json, json_ready
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.domain.evaluation import RuleTable

__all__ = [
    "GoldenCalculator",
    "GoldenCalculatorSource",
    "GoldenReport",
    "GoldenTest",
    "LookupCalculator",
    "UnknownCalculatorError",
    "run_golden_tests",
]

MAX_FAILURES = 100  # گزارش برای خواندن آدم است؛ شمارش‌ها همیشه کامل‌اند


class GoldenCalculator(Protocol):
    code: str  # "<ماژول>.<نام>"، مثل "ledger.eledger_format"

    def run(self, values: RuleTable, as_of: date, input: dict[str, Any]) -> dict[str, Any]: ...


class GoldenCalculatorSource(Protocol):
    """ماشین‌حساب‌های یک ماژول برای درگاه `golden_calculators`؛ `module` پیشوند کد همهٔ آن‌هاست."""

    module: str
    calculators: Sequence[GoldenCalculator]


class UnknownCalculatorError(LookupError):
    """بسته ماشین‌حسابی می‌خواهد که این نسخهٔ موتور ندارد."""


@dataclass(frozen=True, slots=True)
class GoldenTest:
    code: str
    calculator: str
    as_of: date
    input: Mapping[str, Any]
    expected: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class GoldenReport:
    total: int
    failed: int
    failures: tuple[dict[str, Any], ...]

    @property
    def passed(self) -> int:
        return self.total - self.failed

    @property
    def ok(self) -> bool:
        return self.total > 0 and self.failed == 0


def run_golden_tests(
    tests: Sequence[GoldenTest], values: RuleTable, find: Callable[[str], GoldenCalculator]
) -> GoldenReport:
    """همهٔ آزمون‌ها، حتی پس از نخستین شکست. خطای خود ماشین‌حساب شکست همان آزمون است، نه پایان اجرا."""
    failures: list[dict[str, Any]] = []
    failed = 0
    for test in tests:
        problem = _problem(test, values, find)
        if problem is not None:
            failed += 1
            if len(failures) < MAX_FAILURES:
                failures.append({"code": test.code, "calculator": test.calculator, **problem})
    return GoldenReport(len(tests), failed, tuple(failures))


def _problem(test: GoldenTest, values: RuleTable, find: Callable[[str], GoldenCalculator]) -> dict[str, Any] | None:
    try:
        actual = json_ready(find(test.calculator).run(values, test.as_of, dict(test.input)))
        if canonical_json(actual) == canonical_json(test.expected):
            return None
    except Exception as exc:  # noqa: BLE001 — هر خطای ماشین‌حساب در گزارش همان آزمون می‌آید
        return {"error": type(exc).__name__}
    return {"expected": dict(test.expected), "actual": actual}


class LookupCalculator:
    """`rules.lookup`: مقدار رسمی یک کلید در یک روز. برای بسته‌هایی که محاسبه‌ای جز «همین عدد در همین روز» ندارند.

    ورودی `{"key", "qualifier"?}`؛ خروجی `{"value": …}` یا، وقتی ناشر می‌خواهد نبود مقدار را ثابت کند (لبهٔ بازه یا پایان
    پوشش)، `{"error": "<کد خطا>"}`.
    """

    code = "rules.lookup"
    _expected_errors = frozenset({ErrorCode.RULES_PARAMETER_UNAVAILABLE, ErrorCode.RULES_PACKAGE_STALE})

    def run(self, values: RuleTable, as_of: date, input: dict[str, Any]) -> dict[str, Any]:
        if not {"key"} <= input.keys() <= {"key", "qualifier"}:
            raise ValueError("rules.lookup takes key and qualifier")
        try:
            found = values.statutory(input["key"], as_of, input.get("qualifier", ""))
        except ProblemError as exc:
            if exc.code not in self._expected_errors:
                raise
            return {"error": exc.code.value}
        return {"value": dict(found.value)}
