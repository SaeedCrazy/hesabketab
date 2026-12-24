"""سرویس قواعد برای بقیهٔ ماژول‌ها و صفحهٔ «قواعد قانونی» (۰۷ §۵-۳، §۶-۱)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from datetime import date
from itertools import pairwise
from typing import Any, Literal, Self, cast
from uuid import UUID

from pydantic import AwareDatetime, Field
from sqlalchemy import Select

from hesabketab import __version__
from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.api.evaluator import (
    RuleEvaluator,
    RuleScope,
    RuleValue,
    SnapshotRef,
    evaluator_for,
    save_snapshot,
)
from hesabketab.rules.api.overrides import OverrideIn, OverrideOut, OverrideService
from hesabketab.rules.domain.evaluation import ParamValue
from hesabketab.rules.infra.base import RulesRepository

__all__ = [
    "Confidence",
    "EffectiveValueOut",
    "OfficialValueOut",
    "PackageDiffOut",
    "PackageStatus",
    "RulePackageOut",
    "RuleParamOut",
    "RulesService",
    "SnapshotOut",
    "ValueChange",
]

READ = "rules.package.read"
MAX_CHANGES = 1000

type Confidence = Literal["high", "medium", "low", "unverified"]
type PackageStatus = Literal["installing", "installed", "active", "superseded", "withdrawn", "rejected"]
type ValueType = Literal[
    "money", "decimal", "integer", "percent", "ratio", "boolean", "text", "enum", "date", "table", "json"
]


class RulePackageOut(Dto):
    id: UUID
    code: str
    jurisdiction: str
    version: str
    seq: int
    status: PackageStatus
    covers_from: IsoDate
    covers_to: IsoDate | None = Field(description="First day this package gives no value for.")
    min_engine_version: str
    signer_kid: str
    payload_sha256: str
    published_at: AwareDatetime
    authored_by: str
    approved_by: list[str]
    review_due_on: IsoDate | None
    changelog_fa: str
    installed_via: Literal["desired_state", "offline_file", "migration", "test_fixture"]
    installed_at: AwareDatetime
    activated_at: AwareDatetime | None
    superseded_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    end_reason: str | None
    engine_version: str = Field(description="Version of the running software.")
    golden_outcome: Literal["passed", "failed"] | None = Field(
        description="Last run of the signed tests of this package on the running software; null: not run yet."
    )
    golden_ran_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(
            **{name: row[name] for name in cls.model_fields if name != "engine_version"}, engine_version=__version__
        )


class RuleParamOut(Dto):
    key: str
    domain: str
    package_code: str
    value_type: ValueType
    unit: str | None
    enum_values: list[str] | None
    qualifier_kind: str
    override_policy: Literal["none", "any", "floor", "ceiling"]
    override_levels: list[str]
    description_key: str
    deprecated: bool

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class OfficialValueOut(Dto):
    id: UUID
    package_id: UUID
    qualifier: str
    effective_from: IsoDate
    effective_to: IsoDate | None
    value: dict[str, Any]
    approved_on: IsoDate | None
    source_ref: str
    source_url: str | None
    confidence: Confidence
    verified_official: bool
    note_fa: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class EffectiveValueOut(Dto):
    """مقدار مؤثر یک روز و اینکه از کجا آمده است: بستهٔ رسمی یا جایگزین ثبت‌شدهٔ کسب‌وکار."""

    key: str
    qualifier: str
    on: IsoDate
    source: Literal["official", "override"]
    value: dict[str, Any]
    effective_from: IsoDate
    effective_to: IsoDate | None
    value_id: UUID | None
    package_id: UUID | None
    override_id: UUID | None
    confidence: Confidence | None
    source_ref: str

    @classmethod
    def of(cls, found: RuleValue, on: date) -> Self:
        return cls(
            key=found.key, qualifier=found.qualifier, on=on, value=dict(found.value),
            source="official" if found.override_id is None else "override",
            effective_from=found.effective_from, effective_to=found.effective_to, value_id=found.value_id,
            package_id=found.package_id, override_id=found.override_id, source_ref=found.source_ref,
            confidence=cast("Confidence | None", found.confidence),
        )  # fmt: skip


class ValueChange(Dto):
    """بازه‌ای که مقدارش در دو بسته فرق دارد. `before` یا `after` خالی یعنی آن بسته برای این بازه مقداری ندارد."""

    key: str
    qualifier: str
    effective_from: IsoDate
    effective_to: IsoDate | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None


class PackageDiffOut(Dto):
    package_id: UUID
    against_id: UUID | None = Field(description="null: there is no earlier version, so every value is new.")
    total: int
    changes: list[ValueChange] = Field(description=f"The first {MAX_CHANGES} changes, by key and date.")


class SnapshotOut(Dto):
    """«چرا این رقم؟»: مقدارهایی که یک محاسبه خوانده و بسته‌هایی که از آن‌ها آمده‌اند."""

    id: UUID
    company_id: UUID | None
    calculator: str
    engine_version: str
    as_of_from: IsoDate
    as_of_to: IsoDate
    package_ids: list[UUID]
    value_ids: list[UUID]
    override_ids: list[UUID]
    content: dict[str, Any]
    min_confidence: Confidence
    created_at: AwareDatetime

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class RulesService:
    def __init__(self) -> None:
        self._rules = RulesRepository()
        self._overrides = OverrideService()

    # ------------------------------------------------------------ برای ماژول‌های محاسبه‌گر

    async def evaluator(self, uow: UnitOfWork) -> RuleEvaluator:
        """یک ارزیاب برای همهٔ محاسبهٔ همین تراکنش؛ دو ارزیاب جدا می‌توانند دو نسخهٔ یک بسته را ببینند."""
        return evaluator_for(uow)

    async def snapshot(
        self,
        uow: UnitOfWork,
        calc: str,
        used: Collection[RuleValue],
        *,
        company_id: UUID | None,
        on_from: date,
        on_to: date,
    ) -> SnapshotRef:
        """همهٔ مقدارهای مصرف‌شده را تغییرناپذیر ثبت می‌کند؛ محتوای یکسان همان ردیف پیشین است (INV-RUL-13)."""
        return await save_snapshot(self._rules, uow, calc, used, company_id=company_id, on_from=on_from, on_to=on_to)

    async def overrides(self, uow: UnitOfWork, *, scope: RuleScope) -> list[OverrideOut]:
        """جایگزین‌های فعالی که روی این دامنه اثر دارند: خود کارگاه، شرکتش و همهٔ کسب‌وکار."""
        c = self._rules.overrides(uow.tenant_id).selected_columns
        stmt = self._rules.overrides(uow.tenant_id).where(
            c.status == "active",
            c.company_id.is_(None)
            if scope.company_id is None
            else c.company_id.is_(None) | (c.company_id == scope.company_id),
            c.workshop_ref.is_(None)
            if scope.workshop_id is None
            else c.workshop_ref.is_(None) | (c.workshop_ref == scope.workshop_id),
        )
        rows = await uow.session.execute(stmt.order_by(c.key, c.qualifier, c.effective_from, c.id))
        return [OverrideOut.from_row(row) for row in rows.mappings()]

    async def create_override(self, uow: UnitOfWork, cmd: OverrideIn) -> OverrideOut:
        return await self._overrides.create(uow, cmd)

    async def approve_override(self, uow: UnitOfWork, override_id: UUID) -> OverrideOut:
        return await self._overrides.approve(uow, override_id)

    async def revoke_override(self, uow: UnitOfWork, override_id: UUID, reason: str) -> OverrideOut:
        return await self._overrides.revoke(uow, override_id, reason)

    # ------------------------------------------------------------ نمایش

    def list_packages(self) -> Select[Any]:
        return self._rules.packages(__version__)

    def list_params(self) -> Select[Any]:
        return self._rules.definitions()

    def list_overrides(self, uow: UnitOfWork) -> Select[Any]:
        return self._overrides.list_overrides(uow)

    def list_official_values(self, key: str) -> Select[Any]:
        return self._rules.official_values(key)

    async def package(self, uow: UnitOfWork, package_id: UUID) -> RulePackageOut:
        row = await self._rules.package(uow, package_id, __version__)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return RulePackageOut.from_row(row)

    async def param(self, uow: UnitOfWork, key: str) -> RuleParamOut:
        stmt = self._rules.definitions()
        row = (await uow.session.execute(stmt.where(stmt.selected_columns.key == key))).mappings().one_or_none()
        if row is None:  # کلید در نشانی است، پس نبودش «پیدا نشد» است نه خطای ورودی
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return RuleParamOut.from_row(row)

    async def effective(
        self, uow: UnitOfWork, key: str, on: date, *, qualifier: str, scope: RuleScope
    ) -> EffectiveValueOut:
        return EffectiveValueOut.of(await evaluator_for(uow).value(key, on, qualifier=qualifier, scope=scope), on)

    async def diff(self, uow: UnitOfWork, package_id: UUID, against: UUID | None) -> PackageDiffOut:
        package = await self.package(uow, package_id)
        if against is None:
            against = await self._rules.previous(uow, package.code, package.seq)
        elif (await self.package(uow, against)).code != package.code:
            raise ProblemError(ErrorCode.RULES_PACKAGE_NOT_ACCEPTED, params={"reason": "different_code"})
        before = await self._rules.values_of(uow, against) if against is not None else []
        changes = _changes(before, await self._rules.values_of(uow, package_id))
        return PackageDiffOut(
            package_id=package_id, against_id=against, total=len(changes), changes=changes[:MAX_CHANGES]
        )

    async def snapshot_by_id(self, uow: UnitOfWork, snapshot_id: UUID) -> SnapshotOut:
        """بیرون از دامنهٔ خواننده یعنی نبود، نه «اجازه نداری»."""
        row = await self._rules.snapshot(uow, snapshot_id)
        scope = ScopeRef(company_id=row["company_id"]) if row is not None else ScopeRef()
        if row is None or not await current_authorizer().holds(uow, READ, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return SnapshotOut.from_row(row)


def _changes(before: Iterable[ParamValue], after: Iterable[ParamValue]) -> list[ValueChange]:
    """اختلاف روزبه‌روز دو نسخه، به شکل بازه. شکستن یک بازه به دو بازه با همان مقدار تغییر نیست."""
    sides: defaultdict[tuple[str, str], tuple[list[ParamValue], list[ParamValue]]] = defaultdict(lambda: ([], []))
    for index, values in enumerate((before, after)):
        for value in values:
            sides[value.key, value.qualifier][index].append(value)
    changes: list[ValueChange] = []
    for (key, qualifier), (old, new) in sorted(sides.items()):
        edges = sorted({v.effective_from for v in [*old, *new]} | {v.effective_to or date.max for v in [*old, *new]})
        pieces: list[tuple[date, date, Any, Any]] = []
        for start, end in pairwise(edges):
            was, now = _on(old, start), _on(new, start)
            if pieces and pieces[-1][1] == start and pieces[-1][2:] == (was, now):
                pieces[-1] = (pieces[-1][0], end, was, now)
            else:
                pieces.append((start, end, was, now))
        changes += [
            ValueChange(
                key=key, qualifier=qualifier, effective_from=start, effective_to=None if end == date.max else end,
                before=was, after=now,
            )
            for start, end, was, now in pieces
            if was != now
        ]  # fmt: skip
    return changes


def _on(values: Iterable[ParamValue], day: date) -> dict[str, Any] | None:
    found = (v for v in values if v.effective_from <= day and (v.effective_to is None or day < v.effective_to))
    return next((dict(v.value) for v in found), None)
