"""مقدار قانونی مؤثر و snapshot محاسبه (۰۷ §۵-۳؛ INV-RUL-09، ۱۲، ۱۳، ۱۹)؛ ADR 0015 §۱.

```python
rules = await RulesService().evaluator(uow)
rate = await rules.value("tax.vat.general_rate", on)                 # تکی
await rules.preload(["payroll.wage.min_daily"], first, last)          # دسته‌ای: یک بار خواندن
table = rules.table(RuleScope(company_id=company))                    # سپس همگام و بی پایگاه داده
```

یک ارزیاب برای یک تراکنش است. نسخهٔ هر بسته را در نخستین نیاز می‌خواند و تا پایان همان را نگه می‌دارد؛ اگر همان لحظه بستهٔ
تازه فعال شود، `snapshot` با `rules.snapshot.stale` رد می‌شود و درخواست دوباره اجرا می‌شود.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from hesabketab import __version__
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.domain.evaluation import (
    NotLoadedError,
    RuleData,
    RuleScope,
    RuleTable,
    RuleValue,
)
from hesabketab.rules.domain.values import CONFIDENCE, REDENOMINATION_KEY
from hesabketab.rules.infra.base import RulesRepository, load_definitions, load_values

__all__ = [
    "NotLoadedError",
    "RuleEvaluator",
    "RuleScope",
    "RuleTable",
    "RuleValue",
    "SnapshotRef",
    "TenantRuleEvaluator",
    "evaluator_for",
    "save_snapshot",
]

_ANYWHERE = RuleScope()


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    snapshot_id: UUID
    engine_version: str
    min_confidence: str


class RuleEvaluator(Protocol):
    async def value(self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE) -> RuleValue:
        """مقدار مؤثر در یک روز؛ نبودنش خطاست، هرگز مقدار نسخهٔ پیشین."""

    async def statutory(self, key: str, on: date, *, qualifier: str = "") -> RuleValue:
        """مقدار رسمی، بی جایگزین‌ها. همهٔ مبلغ‌های مشتق قانونی فقط از همین خوانده می‌شوند."""

    async def values(
        self, keys: Iterable[str], on_from: date, on_to: date, *, scope: RuleScope = _ANYWHERE
    ) -> list[RuleValue]:
        """همهٔ مقدارهای بازهٔ بستهٔ `[on_from, on_to]`، به ترتیب کلید و زمان؛ جای خالی در میان بازه خطاست."""

    async def money(
        self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE, currency: str = "IRR"
    ) -> Decimal:
        """مبلغ قانونی به ارز پایهٔ شرکت، با تبدیل صریح تومان و ریال جدید."""

    async def rows(self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE) -> list[Any]:
        """ردیف‌های یک کلید جدولی."""

    async def preload(self, keys: Collection[str], on_from: date, on_to: date) -> None:
        """همهٔ qualifierهای این کلیدها را در بازه یک‌جا می‌خواند."""

    def table(self, scope: RuleScope = _ANYWHERE) -> RuleTable:
        """نمای همگام آنچه `preload` آورده؛ پرسیدن چیز دیگر `NotLoadedError` است."""


class TenantRuleEvaluator:
    """`RuleEvaluator` برای مستأجر همین تراکنش."""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow
        self._data = RuleData()

    async def value(self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE) -> RuleValue:
        await self._one(key, qualifier)
        return self.table(scope).value(key, on, qualifier)

    async def statutory(self, key: str, on: date, *, qualifier: str = "") -> RuleValue:
        await self._one(key, qualifier)
        return self.table().statutory(key, on, qualifier)

    async def values(
        self, keys: Iterable[str], on_from: date, on_to: date, *, scope: RuleScope = _ANYWHERE
    ) -> list[RuleValue]:
        wanted = sorted(set(keys))
        await self.preload(wanted, on_from, on_to)
        return self.table(scope).ranges(wanted, on_from, on_to)

    async def money(
        self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE, currency: str = "IRR"
    ) -> Decimal:
        found = await self.value(key, on, qualifier=qualifier, scope=scope)
        if currency != "IRR":
            await self._one(REDENOMINATION_KEY, "")
        return self.table(scope).amount(found, on, currency)

    async def rows(self, key: str, on: date, *, qualifier: str = "", scope: RuleScope = _ANYWHERE) -> list[Any]:
        await self._one(key, qualifier)
        return self.table(scope).rows(key, on, qualifier)

    async def preload(self, keys: Collection[str], on_from: date, on_to: date) -> None:
        await self._load(keys, None, on_from, on_to)

    def table(self, scope: RuleScope = _ANYWHERE) -> RuleTable:
        return RuleTable(self._data, scope)

    async def _one(self, key: str, qualifier: str) -> None:
        await self._load([key], qualifier, date.min, date.max)

    async def _load(self, keys: Collection[str], qualifier: str | None, first: date, last: date) -> None:
        session, data = self._uow.session, self._data
        missing = [key for key in keys if not data.holds(key, qualifier, first, last)]
        if not missing:
            return
        await load_definitions(session, data, missing)
        await load_values(
            session, data, missing, qualifier=qualifier, first=first, last=last, tenant_id=self._uow.tenant_id
        )
        if data.in_new_rial(missing) and not data.holds(REDENOMINATION_KEY, "", first, last):
            await self._load([REDENOMINATION_KEY], "", date.min, date.max)


def evaluator_for(uow: UnitOfWork) -> RuleEvaluator:
    return TenantRuleEvaluator(uow)


async def save_snapshot(
    repository: RulesRepository,
    uow: UnitOfWork,
    calculator: str,
    used: Collection[RuleValue],
    *,
    company_id: UUID | None,
    on_from: date,
    on_to: date,
) -> SnapshotRef:
    """`used` همان خروجی ارزیاب است. مقدار رسمی‌ای که جایگزین جایش نشسته هم ثبت می‌شود و در کمینهٔ اطمینان می‌آید:
    پایگاه داده پوشش رسمی همهٔ روزهای دوره را می‌سنجد."""
    official = [*used, *(value for v in used for value in v.replaced)]
    values = {v.value_id: v for v in official if v.value_id is not None}
    if not values:  # هیچ کلید این محاسبه در هیچ بستهٔ فعالی مقداری ندارد
        raise ProblemError(ErrorCode.RULES_SNAPSHOT_STALE, params={"reason": "no_official_value"})
    lowest = min((v.confidence or CONFIDENCE[0] for v in values.values()), key=CONFIDENCE.index)
    snapshot_id = await repository.insert_snapshot(
        uow,
        {
            "company_id": company_id,
            "calculator": calculator,
            "engine_version": __version__,
            "as_of_from": on_from,
            "as_of_to": on_to,
            "package_ids": sorted({v.package_id for v in values.values() if v.package_id is not None}),
            "value_ids": sorted(values),
            "override_ids": sorted({v.override_id for v in used if v.override_id is not None}),
            "min_confidence": lowest,
        },
    )
    return SnapshotRef(snapshot_id, __version__, lowest)
