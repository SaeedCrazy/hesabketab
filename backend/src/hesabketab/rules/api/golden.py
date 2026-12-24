"""درگاه ماشین‌حساب‌های آزمون طلایی: هر ماژولی که با مقدار قانونی حساب می‌کند ماشین‌حساب واقعی خودش را این‌جا می‌گذارد.

```python
class LedgerCalculators:                      # ledger/api/golden.py
    module = "ledger"
    calculators = (EledgerFormat(),)          # code = "ledger.eledger_format"

FRAGMENT = SpecFragment(provides={"golden_calculators": "hesabketab.ledger.api.golden:LedgerCalculators"})
```
"""

from __future__ import annotations

from collections.abc import Sequence

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ports import Port, declare_port
from hesabketab.rules.domain.golden import (
    GoldenCalculator,
    GoldenCalculatorSource,
    LookupCalculator,
    UnknownCalculatorError,
)

__all__ = [
    "GoldenCalculator",
    "GoldenCalculatorSource",
    "RulesCalculators",
    "UnknownCalculatorError",
    "find_calculator",
    "golden_calculators",
]

golden_calculators: Port[GoldenCalculatorSource] = declare_port("golden_calculators", key="module")


class RulesCalculators:
    module = "rules"
    calculators: Sequence[GoldenCalculator] = (LookupCalculator(),)


def find_calculator(code: str) -> GoldenCalculator:
    module = code.partition(".")[0]
    try:
        offered = golden_calculators.get(module).calculators
    except ProblemError as exc:
        if exc.code is not ErrorCode.INTERNAL_PORT_MISSING:
            raise
        offered = ()
    found = next((calculator for calculator in offered if calculator.code == code), None)
    if found is None:
        raise UnknownCalculatorError(f"this engine has no calculator {code}")
    return found
