"""تفکیک وظیفه (۰۲ §۵.۳؛ INV-SOD-03): قاعدهٔ ایستا هنگام دادن دسترسی و قاعدهٔ پویا هنگام انجام کار دوم روی همان سند."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Iterable
from contextlib import asynccontextmanager
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, StrictBool, model_validator
from sqlalchemy import Select

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.authz import begin_access_change
from hesabketab.core.domain.authz import Grant, StaticConflict
from hesabketab.core.domain.identity_names import ShortName
from hesabketab.core.infra.authz import load_catalog
from hesabketab.core.infra.authz_roles import (
    Role,
    actor_rule,
    find_rule,
    insert_rule,
    known_companies,
    member_grants,
    rule_listing,
    static_conflicts,
)
from hesabketab.core.infra.identity_members import is_active_owner
from hesabketab.core.infra.tables_authz import SOD_RULE
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

__all__ = [
    "PermissionCode",
    "SodConflictOut",
    "SodConflictsOut",
    "SodRuleIn",
    "SodRuleOut",
    "SodRulePatch",
    "SodService",
    "sod_warnings",
]

MANAGE: Final = "core.sod.manage"
MAX_CONFLICTS: Final = 200

PermissionCode = Annotated[str, Field(max_length=120, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){2,3}$")]
RuleCode = Annotated[str, Field(max_length=81, pattern=r"^[a-z][a-z0-9_.]{1,80}$")]
SubjectType = Annotated[str, Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
ActionName = Annotated[str, Field(max_length=60, pattern=r"^[a-z][a-z0-9_]*$")]
Enforcement = Literal["block", "warn"]
RuleKind = Literal["static_conflict", "distinct_actor"]


class SodRuleIn(Dto):
    """`static_conflict`: one person may not hold both permissions. `distinct_actor`: whoever does the first action on a
    document may not do the second one."""

    code: RuleCode | None = Field(
        default=None, description="Needed for `distinct_actor`: the name the program asks for. Otherwise made for you."
    )
    name: ShortName
    kind: RuleKind
    permission_a: PermissionCode | None = None
    permission_b: PermissionCode | None = None
    subject_type: SubjectType | None = None
    action_a: ActionName | None = None
    action_b: ActionName | None = None
    enforcement: Enforcement = "block"
    exempt_owner: StrictBool = Field(default=False, description="Owners may do both. For a one-person business.")
    company_id: UUID | None = Field(default=None, description="Only in this company. Leave out for all of them.")

    @model_validator(mode="after")
    def _shape(self) -> Self:
        static = (self.permission_a, self.permission_b)
        dynamic = (self.code, self.subject_type, self.action_a, self.action_b)
        if self.kind == "static_conflict":
            fits = None not in static and static[0] != static[1] and not any(dynamic[1:])
        else:
            fits = None not in dynamic and self.action_a != self.action_b and not any(static)
        if not fits:
            raise ValueError(
                "static_conflict needs two different permissions; "
                "distinct_actor needs a code, a subject type and two different actions"
            )
        return self


class SodRulePatch(Dto):
    """What a rule compares never changes, so that its past warnings and refusals stay readable. Make a new rule."""

    name: ShortName | None = None
    enforcement: Enforcement | None = None
    exempt_owner: StrictBool | None = None
    is_active: StrictBool | None = None


class SodRuleOut(Dto):
    id: UUID
    code: str
    name: str
    kind: RuleKind
    permission_a: str | None
    permission_b: str | None
    subject_type: str | None
    action_a: str | None
    action_b: str | None
    enforcement: Enforcement
    exempt_owner: bool
    company_id: UUID | None
    is_active: bool
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Any) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class SodConflictOut(Dto):
    membership_id: UUID | None = Field(description="Null for an invitation that nobody has accepted yet.")
    rule_id: UUID
    rule_code: str
    rule_name: str
    permission_a: str
    permission_b: str
    company_id: UUID | None
    enforcement: Enforcement


class SodConflictsOut(Dto):
    """بی `page`: صفحهٔ بعدی ندارد که کسی با cursor دنبالش برود؛ هر چه حل شود بقیه بالا می‌آیند."""

    data: list[SodConflictOut]
    truncated: bool = Field(description=f"There are more than {MAX_CONFLICTS}; settle these first.")


class SodService:
    # ------------------------------------------------------------ پویا

    async def check_actor(
        self,
        uow: UnitOfWork,
        rule_code: str,
        *,
        actor: UUID,
        previous_actor: UUID | None,
        company_id: UUID | None = None,
    ) -> None:
        """پیش از کار دوم روی یک سند صدا زده می‌شود. `previous_actor` انجام‌دهندهٔ کار اول است و `company_id` شرکت سند.

        کسب‌وکاری که این قاعده را نساخته یا خاموش کرده، محدودیتی ندارد. هشدار و معافیت مالک هم در ممیزی می‌مانند.
        """
        if previous_actor != actor:
            return
        rule = await actor_rule(uow, rule_code)
        if rule is None or (company_id is not None and rule.company_id not in {None, company_id}):
            return
        details = {"rule_id": rule.id, "actor_user_id": actor}
        if rule.exempt_owner and await is_active_owner(uow, actor):
            uow.record_audit(AuditEntry(action="core.sod.exempted", company_id=company_id, details=details))
        elif rule.enforcement == "warn":
            uow.record_audit(AuditEntry(action="core.sod.warned", company_id=company_id, details=details))
        else:
            uow.record_audit(
                AuditEntry(action="core.sod.violation", outcome="denied", company_id=company_id, details=details)
            )
            raise ProblemError(ErrorCode.SOD_VIOLATION)

    # ------------------------------------------------------------ ایستا

    async def conflicts(self, uow: UnitOfWork, membership_ids: Iterable[UUID] | None = None) -> list[SodConflictOut]:
        """ترکیب‌های ممنوعی که همین حالا نزد عضوها هست، با انتساب‌های آینده و عضوهای معلق."""
        rules = await static_conflicts(uow)
        if not rules:
            return []
        catalog = await load_catalog(uow, fresh=True)
        return [
            _conflict(rule, member.membership_id)
            for member in await member_grants(uow, membership_ids)
            for rule in rules
            if not (rule.exempt_owner and member.is_owner) and rule.broken_by(member.grants, catalog)
        ]

    async def conflicts_of_roles(self, uow: UnitOfWork, roles: Collection[Role]) -> list[SodConflictOut]:
        """ترکیبی که خود این نقش‌ها، بی محدودیت دامنه، با هم می‌سازند (دعوتی که هنوز عضو نشده)."""
        rules = await static_conflicts(uow)
        if not rules:
            return []
        catalog = await load_catalog(uow, fresh=True)
        grants = [Grant(None if role.grants_all else role.permissions) for role in roles]
        return [_conflict(rule, None) for rule in rules if rule.broken_by(grants, catalog)]

    @asynccontextmanager
    async def watch(
        self, uow: UnitOfWork, membership_ids: Collection[UUID], *, refuse: bool = True
    ) -> AsyncIterator[list[SodConflictOut]]:
        """دور نوشتنی که دسترسی این عضوها را عوض می‌کند. ترکیب ممنوع تازه ۴۰۹ می‌دهد و تراکنش برمی‌گردد؛ هشدارها در فهرستی
        که برمی‌گردد جمع می‌شوند. ترکیبی که از پیش بوده جلوی کار دیگری را نمی‌گیرد. `refuse=False` برای کاری که هیچ قاعده‌ای
        نباید جلویش را بگیرد: ترکیب ممنوع هم در همان فهرست می‌آید."""
        found: list[SodConflictOut] = []
        before = await self.conflicts(uow, membership_ids) if membership_ids else []
        yield found
        if membership_ids:
            found += [c for c in await self.conflicts(uow, membership_ids) if c not in before]
            if refuse:
                self.refuse_blocked(found)

    @staticmethod
    def refuse_blocked(conflicts: Collection[SodConflictOut]) -> None:
        blocked = next((c for c in conflicts if c.enforcement == "block"), None)
        if blocked is not None:
            raise ProblemError(ErrorCode.SOD_CONFLICT, params={"rule": blocked.rule_name})

    async def report(self, uow: UnitOfWork) -> SodConflictsOut:
        found = await self.conflicts(uow)
        return SodConflictsOut(data=found[:MAX_CONFLICTS], truncated=len(found) > MAX_CONFLICTS)

    # ------------------------------------------------------------ قاعده‌ها

    def rules(self, uow: UnitOfWork) -> Select[Any]:
        return rule_listing(uow.tenant_id)

    async def create_rule(self, uow: UnitOfWork, body: SodRuleIn) -> SodRuleOut:
        """قاعدهٔ تازه دسترسی کسی را نمی‌گیرد؛ ترکیب‌های موجود در `/core/sod-conflicts` دیده می‌شوند."""
        await begin_access_change(uow, MANAGE)
        known = (await load_catalog(uow, fresh=True)).permissions
        errors = [
            FieldError(pointer=f"/{name}", code=ErrorCode.ROLE_UNKNOWN_PERMISSION)
            for name in ("permission_a", "permission_b")
            if (code := getattr(body, name)) is not None and code not in known
        ]
        if body.company_id is not None and not await known_companies(uow, [body.company_id]):
            errors.append(FieldError(pointer="/company_id", code=ErrorCode.REFERENCE_NOT_FOUND))
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
        values = {**body.model_dump(), "code": body.code or f"rule_{uuid4().hex[:12]}"}
        row = await insert_rule(uow, values)
        if row is None:
            errors = [FieldError(pointer="/code", code=ErrorCode.CONFLICT_DUPLICATE)]
            raise ProblemError(ErrorCode.CONFLICT_DUPLICATE, errors=errors)
        _record(uow, row["id"], "created", {"code": row["code"], "kind": row["kind"]})
        return SodRuleOut.from_row(row)

    async def update_rule(
        self, uow: UnitOfWork, rule_id: UUID, body: SodRulePatch, *, expected_version: int
    ) -> SodRuleOut:
        await begin_access_change(uow, MANAGE)
        values = {name: value for name, value in body.model_dump(exclude_unset=True).items() if value is not None}
        if not values:
            raise ProblemError(ErrorCode.VALIDATION_FAILED)
        before = await find_rule(uow, rule_id)
        row = await update_versioned(uow, SOD_RULE, id=rule_id, expected_version=expected_version, values=values)
        _record(uow, rule_id, "updated", {"changes": {name: [before[name], row[name]] for name in values}})
        return SodRuleOut.from_row(row)


def sod_warnings(found: Collection[SodConflictOut]) -> dict[str, Any]:
    """جزئیات ممیزی کاری که ترکیبی ممنوع ساخت؛ بی ترکیب، چیزی نمی‌افزاید."""
    return {"sod_warnings": sorted({c.rule_code for c in found})} if found else {}


def _conflict(rule: StaticConflict, membership_id: UUID | None) -> SodConflictOut:
    return SodConflictOut(
        membership_id=membership_id,
        rule_id=rule.rule_id,
        rule_code=rule.code,
        rule_name=rule.name,
        permission_a=rule.permission_a,
        permission_b=rule.permission_b,
        company_id=rule.company_id,
        enforcement="block" if rule.blocks else "warn",
    )


def _record(uow: UnitOfWork, rule_id: UUID, action: str, details: dict[str, Any]) -> None:
    uow.record_audit(
        AuditEntry(
            action=f"core.sod_rule.{action}", resource_type="core.sod_rule", resource_id=rule_id, details=details
        )
    )
