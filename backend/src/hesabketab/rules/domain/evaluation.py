"""ارزیابی یک کلید در یک روز؛ همتای پایتونی `rules.value_at` و `rules.effective_value` (INV-RUL-09، ۱۲، ۱۹).

هیچ راه پنهانی به مقدار کهنه نیست: کلید ناشناخته، نبود بستهٔ فعال، روزی پس از پوشش اعلام‌شدهٔ بسته و روز بی مقدار، هرکدام
خطای روشن خودش را دارد. `RuleTable` همگام است و فقط از `RuleData` درون حافظه می‌خواند؛ پرسیدن چیزی که بار نشده خطای
برنامه‌نویس است (`NotLoadedError`)، نه «مقداری نیست».
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.money import AmountUnitConverter, MoneyError
from hesabketab.rules.domain.values import REDENOMINATION_KEY, needs_factor, numeric

__all__ = [
    "NotLoadedError",
    "Override",
    "PackageRef",
    "ParamDef",
    "ParamValue",
    "RuleData",
    "RuleScope",
    "RuleTable",
    "RuleValue",
    "stale",
    "unavailable",
]

_RANK = {"workshop": 1, "company": 2, "tenant": 3}


class NotLoadedError(LookupError):
    """نمای همگام فقط آنچه را می‌داند که `preload` آورده است."""


@dataclass(frozen=True, slots=True)
class ParamDef:
    key: str
    package_code: str
    value_type: str
    unit: str | None
    enum_values: tuple[str, ...] | None
    qualifier_kind: str
    override_policy: str
    override_levels: frozenset[str]
    value_fields: Mapping[str, str] | None = None

    @property
    def bounded(self) -> bool:
        return self.override_policy in {"floor", "ceiling"}


@dataclass(frozen=True, slots=True)
class PackageRef:
    id: UUID
    code: str
    version: str
    seq: int
    covers_from: date
    covers_to: date | None


@dataclass(frozen=True, slots=True)
class ParamValue:
    id: UUID
    package_id: UUID
    key: str
    qualifier: str
    effective_from: date
    effective_to: date | None
    value: Mapping[str, Any]
    confidence: str
    source_ref: str


@dataclass(frozen=True, slots=True)
class Override:
    id: UUID
    scope_level: str
    company_id: UUID | None
    workshop_id: UUID | None
    key: str
    qualifier: str
    effective_from: date
    effective_to: date | None
    value: Mapping[str, Any]
    basis_kind: str
    basis_ref: str

    @property
    def below_floor_allowed(self) -> bool:
        """تنها راه پایین‌تر از کف قانونی: پیمان دسته‌جمعی ثبت‌شده برای همان کارگاه (D-CMP-03)."""
        return self.basis_kind == "collective_agreement" and self.scope_level == "workshop"

    def applies(self, scope: RuleScope) -> bool:
        match self.scope_level:
            case "workshop":
                return self.workshop_id == scope.workshop_id and self.company_id == scope.company_id
            case "company":
                return self.company_id == scope.company_id
        return True


@dataclass(frozen=True, slots=True)
class RuleScope:
    company_id: UUID | None = None
    workshop_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.workshop_id is not None and self.company_id is None:
            raise ValueError("a workshop belongs to a company; name both")  # وگرنه جایگزین کارگاه بی‌صدا نادیده می‌ماند


@dataclass(frozen=True, slots=True)
class RuleValue:
    """مقدار مؤثر و ردپایش. جایگزین مستأجر `override_id` دارد و `value_id`، `package_id` و `confidence` ندارد.

    `replaced` مقدارهای رسمی همان روزهاست که جایگزین جایشان نشسته: «چرا این رقم؟» بی آن‌ها پاسخ کامل ندارد و snapshot
    پوشش رسمی همهٔ دوره را می‌خواهد (INV-RUL-13).
    """

    key: str
    qualifier: str
    value: Mapping[str, Any]
    value_id: UUID | None
    package_id: UUID | None
    override_id: UUID | None
    effective_from: date
    effective_to: date | None
    confidence: str | None
    source_ref: str
    replaced: tuple[RuleValue, ...] = ()


def unavailable(key: str) -> ProblemError:
    return ProblemError(ErrorCode.RULES_PARAMETER_UNAVAILABLE, params={"key": key})


def stale() -> ProblemError:
    return ProblemError(ErrorCode.RULES_PACKAGE_STALE)


def _within(row: ParamValue | Override, on: date) -> bool:
    return row.effective_from <= on and (row.effective_to is None or on < row.effective_to)


@dataclass(slots=True)
class RuleData:
    """آنچه از پایگاه داده (یا از بسته‌ای که هنوز فعال نیست) در حافظه است.

    `spans` برای هر (کلید، qualifier) بازه‌ای است که کامل بار شده؛ qualifier برابر None یعنی همهٔ qualifierها.
    """

    defs: dict[str, ParamDef] = field(default_factory=dict)
    undefined: set[str] = field(default_factory=set)  # کلیدهایی که پرسیده شد و در فهرست نبود
    whole_catalog: bool = False  # همهٔ تعریف‌ها در `defs` است؛ پس کلید غایب یعنی ناشناخته
    packages: dict[str, PackageRef | None] = field(default_factory=dict)  # کد بسته ← بستهٔ فعال؛ None: فعال ندارد
    values: defaultdict[tuple[str, str], dict[UUID, ParamValue]] = field(default_factory=lambda: defaultdict(dict))
    overrides: defaultdict[tuple[str, str], dict[UUID, Override]] = field(default_factory=lambda: defaultdict(dict))
    spans: defaultdict[tuple[str, str | None], list[tuple[date, date]]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def add(self, values: Iterable[ParamValue], overrides: Iterable[Override] = ()) -> None:
        for value in values:
            self.values[value.key, value.qualifier][value.id] = value
        for override in overrides:
            self.overrides[override.key, override.qualifier][override.id] = override

    def loaded(self, key: str, qualifier: str | None = None, first: date = date.min, last: date = date.max) -> None:
        self.spans[key, qualifier].append((first, last))

    def holds(self, key: str, qualifier: str | None, first: date, last: date) -> bool:
        spans = [*self.spans[key, None], *(self.spans[key, qualifier] if qualifier is not None else ())]
        return any(start <= first and last <= end for start, end in spans)

    def in_new_rial(self, keys: Collection[str]) -> bool:
        """آیا مقداری از این کلیدها به ریال جدید است؟ آن‌گاه ضریب تبدیل هم باید بار شود."""
        stores: tuple[Mapping[tuple[str, str], Mapping[UUID, ParamValue | Override]], ...] = (
            self.values,
            self.overrides,
        )
        return any(
            needs_factor(row.value)
            for store in stores
            for (key, _), rows in store.items()
            if key in keys
            for row in rows.values()
        )

    def qualifiers(self, key: str) -> list[str]:
        named = {q for k, q in self.values if k == key and self.values[k, q]}
        return sorted(named | {q for k, q in self.overrides if k == key and self.overrides[k, q]})


class RuleTable:
    """نمای همگام برای ماشین‌حساب‌ها. مقدار رسمی از بستهٔ فعال هر کد؛ جایگزین‌ها فقط در دامنهٔ `scope`."""

    def __init__(self, data: RuleData, scope: RuleScope | None = None) -> None:
        self._data = data
        self._scope = scope or RuleScope()

    # ------------------------------------------------------------ یک روز

    def value(self, key: str, on: date, qualifier: str = "") -> RuleValue:
        """مقدار مؤثر: کارگاه، شرکت، مستأجر، سپس رسمی. کف و سقف با مقدار رسمی همان روز سنجیده می‌شود (RV-CMP-01)."""
        definition = self._definition(key)
        override = self._override(key, on, qualifier)
        if override is None:
            return self.statutory(key, on, qualifier)
        chosen = RuleValue(
            key, qualifier, override.value, None, None, override.id,
            override.effective_from, override.effective_to, None, override.basis_ref,
        )  # fmt: skip
        if not definition.bounded:
            try:
                return replace(chosen, replaced=(self.statutory(key, on, qualifier),))
            except ProblemError:  # کلیدی که قانون هنوز برایش مقداری ندارد هم جایگزین‌پذیر است
                return chosen
        official = self.statutory(key, on, qualifier)
        ours, floor = self._number(definition, override.value, on), self._number(definition, official.value, on)
        if definition.override_policy == "floor" and ours < floor and not override.below_floor_allowed:
            return official
        if definition.override_policy == "ceiling" and ours > floor:
            return official
        return replace(chosen, replaced=(official,))

    def statutory(self, key: str, on: date, qualifier: str = "") -> RuleValue:
        """مقدار رسمی، بی نگاه به جایگزین‌ها (`rules.value_at`)."""
        definition = self._definition(key)
        package = self._active(definition)
        if package is None:
            raise unavailable(key)
        if package.covers_to is not None and on >= package.covers_to:
            raise stale()
        self._check_loaded(key, qualifier, on, on)
        found = next((v for v in self._data.values[key, qualifier].values() if _within(v, on)), None)
        if found is None:
            raise unavailable(key)
        return RuleValue(
            key, qualifier, found.value, found.id, found.package_id, None,
            found.effective_from, found.effective_to, found.confidence, found.source_ref,
        )  # fmt: skip

    def rials(self, key: str, on: date, qualifier: str = "") -> Decimal:
        """مبلغ مؤثر به ریال، بی گرد کردن."""
        return self.amount(self.value(key, on, qualifier), on, "IRR")

    def rows(self, key: str, on: date, qualifier: str = "") -> list[Any]:
        if self._definition(key).value_type != "table":
            raise TypeError(f"{key} is not a table")
        return list(self.value(key, on, qualifier).value["rows"])

    def amount(
        self, value: RuleValue, on: date, currency: str, converter: AmountUnitConverter | None = None
    ) -> Decimal:
        """تبدیل صریح واحد مبلغ قانونی به ارز پایه؛ ریال جدید با ضریب رسمی همان روز."""
        if self._definition(value.key).value_type != "money":
            raise TypeError(f"{value.key} is not an amount of money")
        unit = value.value["unit"]
        factor = self._factor(on) if (unit == "IRR_NEW") != (currency != "IRR") else None
        try:
            return (converter or AmountUnitConverter()).to_currency(
                Decimal(value.value["amount"]), unit, currency, factor
            )
        except MoneyError as exc:
            raise ProblemError(ErrorCode.RULES_VALUE_UNIT_UNSUPPORTED) from exc

    # ------------------------------------------------------------ بازه

    def ranges(self, keys: Iterable[str], first: date, last: date) -> list[RuleValue]:
        """همهٔ مقدارهای مؤثری که دست‌کم یک روز از `[first, last]` را می‌پوشانند، به ترتیب کلید، qualifier و زمان.

        روزی بی مقدار در میان بازه خطاست: محاسبهٔ دوره‌ای نباید جای خالی قانون را نادیده بگیرد.
        """
        if last < first:
            raise ValueError("the range ends before it begins")
        found: list[RuleValue] = []
        for key in sorted(set(keys)):
            self._check_loaded(key, None, first, last)
            named = [q for q in self._data.qualifiers(key) if self._touches(key, q, first, last)]
            for qualifier in named or [""]:  # کلید بی هیچ مقدار، خطای «مقدار ندارد» خودش را می‌دهد
                found += self._pieces(key, qualifier, first, last)
        return found

    def _touches(self, key: str, qualifier: str, first: date, last: date) -> bool:
        rows: Iterator[ParamValue | Override] = iter(self._rows(key, qualifier))
        return any(r.effective_from <= last and (r.effective_to is None or r.effective_to > first) for r in rows)

    def _rows(self, key: str, qualifier: str) -> list[ParamValue | Override]:
        overrides = [o for o in self._data.overrides[key, qualifier].values() if o.applies(self._scope)]
        return [*self._data.values[key, qualifier].values(), *overrides]

    def _pieces(self, key: str, qualifier: str, first: date, last: date) -> list[RuleValue]:
        """هر مقدار یک بار، به ترتیب زمان؛ جایگزینی که از مرز دو مقدار رسمی می‌گذرد هر دو را در `replaced` دارد."""
        rows: Sequence[ParamValue | Override] = self._rows(key, qualifier)
        ends = [self._covered_to(key)]
        if any(needs_factor(row.value) for row in rows):  # تغییر ضریب می‌تواند برندهٔ کف و سقف را عوض کند
            rows = [*rows, *self._data.values[REDENOMINATION_KEY, ""].values()]
            ends.append(self._covered_to(REDENOMINATION_KEY))
        # پایان پوشش بسته هم مرز است: روز پس از آن مقدار رسمی ندارد، حتی اگر جایگزینی بعداً آغاز شود
        edges = [*ends, *(edge for row in rows for edge in (row.effective_from, row.effective_to))]
        starts = {first, *(edge for edge in edges if edge is not None and first < edge <= last)}
        pieces: list[RuleValue] = []
        whole = True  # هر روزی که جایگزین دارد مقدار رسمی هم دارد
        for start in sorted(starts):
            current = self.value(key, start, qualifier)
            whole = whole and (current.override_id is None or current.replaced != ())
            before = pieces[-1] if pieces else None
            if before is None or (before.value_id, before.override_id) != (current.value_id, current.override_id):
                pieces.append(current)
            elif current.override_id is not None:
                known = {v.value_id for v in before.replaced}
                fresh = tuple(v for v in current.replaced if v.value_id not in known)
                pieces[-1] = replace(before, replaced=before.replaced + fresh)
        # پوشش رسمی نیمه‌کاره در snapshot شکاف حساب می‌شود؛ پس یا همه‌اش می‌آید یا هیچ
        return pieces if whole else [replace(piece, replaced=()) for piece in pieces]

    # ------------------------------------------------------------ درونی

    def _definition(self, key: str) -> ParamDef:
        try:
            return self._data.defs[key]
        except KeyError:
            if not self._data.whole_catalog and key not in self._data.undefined:
                raise NotLoadedError(f"{key} was not preloaded") from None
            raise ProblemError(ErrorCode.RULES_PARAMETER_UNKNOWN, params={"key": key}) from None

    def _active(self, definition: ParamDef) -> PackageRef | None:
        try:
            return self._data.packages[definition.package_code]
        except KeyError:
            raise NotLoadedError(f"{definition.key} was not preloaded") from None

    def _covered_to(self, key: str) -> date | None:
        definition = self._data.defs.get(key)
        package = self._data.packages.get(definition.package_code) if definition else None
        return package.covers_to if package else None

    def _check_loaded(self, key: str, qualifier: str | None, first: date, last: date) -> None:
        if not self._data.holds(key, qualifier, first, last):
            raise NotLoadedError(f"{key}[{qualifier or ''}] was not preloaded for {first}..{last}")

    def _override(self, key: str, on: date, qualifier: str) -> Override | None:
        self._check_loaded(key, qualifier, on, on)
        found = [o for o in self._data.overrides[key, qualifier].values() if _within(o, on) and o.applies(self._scope)]
        return min(found, key=lambda o: _RANK[o.scope_level], default=None)

    def _factor(self, on: date) -> Decimal:
        return Decimal(self.statutory(REDENOMINATION_KEY, on).value["v"])

    def _number(self, definition: ParamDef, value: Mapping[str, Any], on: date) -> Decimal:
        number = numeric(definition.value_type, value, self._factor(on) if needs_factor(value) else None)
        if number is None:
            raise ProblemError(ErrorCode.RULES_VALUE_UNIT_UNSUPPORTED)
        return number
