"""ضریب رسمی حذف صفر پول ملی از موتور قواعد. تا وقتی رسماً معین نشده، هیچ عددی جای آن نمی‌نشیند."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date
from decimal import Decimal
from typing import Final

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.api import evaluator_for

__all__ = ["redenomination_factor", "redenomination_factors"]

FACTOR: Final = "currency.redenomination.factor"


async def redenomination_factors(uow: UnitOfWork, days: Collection[date]) -> dict[date, Decimal | None]:
    """چند ریال یک واحد پول تازه است، در هر روز؛ None یعنی این قاعده هنوز منتشر نشده است. بستهٔ قواعد یک بار خوانده می‌شود."""
    evaluator = evaluator_for(uow)
    factors: dict[date, Decimal | None] = {}
    for day in days:
        try:
            found = await evaluator.statutory(FACTOR, day)
        except ProblemError as exc:
            if exc.code is not ErrorCode.RULES_PARAMETER_UNAVAILABLE:
                raise
            factors[day] = None
        else:
            factors[day] = Decimal(found.value["v"])
    return factors


async def redenomination_factor(uow: UnitOfWork, on: date) -> Decimal | None:
    return (await redenomination_factors(uow, [on]))[on]
