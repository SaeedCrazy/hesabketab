"""سیاست‌های تأیید: کدام سند، از چه مبلغی، به تأیید چه کسانی نیاز دارد (۰۲ §۵.۴؛ ADR 0016)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from typing import Any, Final, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, model_validator
from sqlalchemy import Row, RowMapping, Select

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.approvals import MANAGE, SubjectType, approval_handler
from hesabketab.core.api.authz import ScopeColumns, ScopedQuery, begin_access_change
from hesabketab.core.api.authz_sod import PermissionCode
from hesabketab.core.domain.approvals import DECIDE, ApproverKind, Step
from hesabketab.core.domain.authz import EffectivePermissions
from hesabketab.core.domain.identity_names import ShortName
from hesabketab.core.infra.approvals import insert_policy, lowest_workspace_priority, policy_listing, replace_steps
from hesabketab.core.infra.authz import load_catalog
from hesabketab.core.infra.authz_roles import find_roles, known_companies, member_grants
from hesabketab.core.infra.identity_members import active_users
from hesabketab.core.infra.tables_approvals import APPROVAL_POLICY
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.money import Amount

__all__ = ["ApprovalPolicyIn", "ApprovalPolicyOut", "ApprovalPolicyPatch", "ApprovalPolicyService", "PolicyStep"]

_POLICIES: Final = ScopedQuery(MANAGE, ScopeColumns(company_id=APPROVAL_POLICY.c.company_id))
_HOUR: Final = timedelta(hours=1)


class PolicyStep(Dto):
    approver_kind: ApproverKind
    role_id: UUID | None = None
    user_id: UUID | None = None
    permission: PermissionCode | None = None
    min_approvals: StrictInt = Field(default=1, ge=1, le=10)

    @model_validator(mode="after")
    def _one_approver(self) -> Self:
        named = {"role": self.role_id, "user": self.user_id, "permission": self.permission}
        if named.pop(self.approver_kind) is None or any(v is not None for v in named.values()):
            raise ValueError("give exactly the approver that approver_kind names")
        if self.approver_kind == "user" and self.min_approvals != 1:
            raise ValueError("one person approves once")
        return self


def _check_range(low: Amount | None, high: Amount | None) -> None:
    if (low is not None and low < 0) or (high is not None and high <= (low or 0)):
        raise ValueError("min_amount is zero or more and max_amount is above it")


class ApprovalPolicyIn(Dto):
    """A document that matches needs these approvals, step after step, before it becomes final."""

    subject_type: SubjectType = Field(description="Kind of document, such as `ledger.journal`.")
    company_id: UUID | None = Field(default=None, description="Only in this company. Leave out for all of them.")
    name: ShortName
    priority: StrictInt = Field(default=100, ge=0, le=10_000, description="The highest matching one is used.")
    min_amount: Amount | None = Field(default=None, description="From this amount on, in the base currency.")
    max_amount: Amount | None = Field(default=None, description="Below this amount, in the base currency.")
    enforce_sod: StrictBool = Field(default=True, description="Requester and creator may not decide.")
    distinct_approvers: StrictBool = Field(default=True, description="Nobody approves two steps of one request.")
    expires_after_hours: StrictInt | None = Field(default=None, ge=1, le=8_760)
    steps: list[PolicyStep] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def _amounts(self) -> Self:
        _check_range(self.min_amount, self.max_amount)
        return self


class ApprovalPolicyPatch(Dto):
    """Only the given fields change. `null` takes a limit or the deadline away. Open requests keep their old rules."""

    name: ShortName | None = None
    priority: StrictInt | None = Field(default=None, ge=0, le=10_000)
    min_amount: Amount | None = None
    max_amount: Amount | None = None
    enforce_sod: StrictBool | None = None
    distinct_approvers: StrictBool | None = None
    expires_after_hours: StrictInt | None = Field(default=None, ge=1, le=8_760)
    is_active: StrictBool | None = None
    steps: list[PolicyStep] | None = Field(default=None, min_length=1, max_length=10)


class ApprovalPolicyOut(Dto):
    id: UUID
    subject_type: str
    company_id: UUID | None
    name: str
    priority: int
    min_amount: Amount | None
    max_amount: Amount | None
    enforce_sod: bool
    distinct_approvers: bool
    expires_after_hours: int | None
    is_active: bool
    version: int = Field(description="Goes up with every change of what the policy asks for.")
    steps: list[PolicyStep]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping | Row[Any]) -> Self:
        values: Any = row
        plain = cls.model_fields.keys() - {"expires_after_hours", "steps"}
        deadline = values["expires_after"]
        return cls(
            **{name: values[name] for name in plain},
            expires_after_hours=None if deadline is None else deadline // _HOUR,
            steps=[PolicyStep(**step) for step in values["steps"] or ()],
        )


_NULLABLE: Final = frozenset({"min_amount", "max_amount", "expires_after_hours"})
_LABELS: Final = frozenset({"name", "is_active"})  # آنچه خواستهٔ سیاست را عوض نمی‌کند


class ApprovalPolicyService:
    async def policies(self, uow: UnitOfWork) -> Select[Any]:
        """مدیر یک شرکت فقط سیاست‌های همان شرکت را می‌بیند و عوض می‌کند، نه سیاست همهٔ کسب‌وکار را."""
        return await _POLICIES.apply(uow, policy_listing(uow.tenant_id))

    async def get(self, uow: UnitOfWork, policy_id: UUID) -> ApprovalPolicyOut:
        stmt = (await self.policies(uow)).where(APPROVAL_POLICY.c.id == policy_id)
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return ApprovalPolicyOut.from_row(row)

    async def create(self, uow: UnitOfWork, body: ApprovalPolicyIn) -> ApprovalPolicyOut:
        await begin_access_change(uow, None)
        await current_authorizer().require(uow, MANAGE, ScopeRef(company_id=body.company_id))
        errors = await _step_problems(uow, body.steps, body.company_id)
        if not _has_owner(body.subject_type):
            errors.append(FieldError(pointer="/subject_type", code=ErrorCode.REFERENCE_NOT_FOUND))
        if body.company_id is not None and not await known_companies(uow, [body.company_id]):
            errors.append(FieldError(pointer="/company_id", code=ErrorCode.REFERENCE_NOT_FOUND))
        if errors:
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
        await self._require_below_workspace(uow, body.model_dump() | {"is_active": True})
        policy_id = await insert_policy(uow, _columns(body.model_dump(exclude={"steps"})))
        await replace_steps(uow, policy_id, _step_rows(body.steps))
        created = await self.get(uow, policy_id)
        _record(uow, created, "created", {"policy": _plain(created)})
        return created

    async def update(
        self, uow: UnitOfWork, policy_id: UUID, body: ApprovalPolicyPatch, *, expected_version: int
    ) -> ApprovalPolicyOut:
        """درخواست‌های باز همان سیاستی را دنبال می‌کنند که با آن ساخته شدند؛ سیاست تازه برای درخواست‌های بعدی است."""
        await begin_access_change(uow, None)
        before = await self.get(uow, policy_id)
        given = body.model_dump(exclude_unset=True, exclude={"steps"})
        changes = {name: value for name, value in given.items() if value is not None or name in _NULLABLE}
        if not changes and body.steps is None:
            raise ProblemError(ErrorCode.VALIDATION_FAILED)
        try:
            _check_range(*(changes.get(name, getattr(before, name)) for name in ("min_amount", "max_amount")))
        except ValueError:
            error = FieldError(pointer="/max_amount", code=ErrorCode.VALIDATION_INVALID)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error]) from None
        if body.steps is not None and (errors := await _step_problems(uow, body.steps, before.company_id)):
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
        if body.steps is not None or changes.keys() - {"name"}:
            await self._require_below_workspace(uow, before.model_dump() | changes)
        values = _columns(changes)
        if body.steps is not None or changes.keys() - _LABELS:
            values["version"] = APPROVAL_POLICY.c.version + 1
        await update_versioned(uow, APPROVAL_POLICY, id=policy_id, expected_version=expected_version, values=values)
        if body.steps is not None:
            await replace_steps(uow, policy_id, _step_rows(body.steps))
        after = await self.get(uow, policy_id)
        old, new = _plain(before), _plain(after)
        _record(
            uow, after, "updated", {"changes": {name: [old[name], new[name]] for name in new if old[name] != new[name]}}
        )
        return after

    @staticmethod
    async def _require_below_workspace(uow: UnitOfWork, policy: Mapping[str, Any]) -> None:
        """مدیر سیاست‌های یک شرکت از سیاست همهٔ کسب‌وکار جلو نمی‌زند و تفکیک وظیفه را خاموش نمی‌کند.

        تقدم برابر هم جلو زدن است، چون سیاست خود شرکت پیش از سیاست همه می‌آید. سیاست خاموش جلوی چیزی را نمی‌گیرد.
        """
        if not policy["is_active"] or await current_authorizer().holds(uow, MANAGE, ScopeRef()):
            return
        reason = None if policy["enforce_sod"] else "enforce_sod"
        lowest = await lowest_workspace_priority(uow, policy["subject_type"])
        if lowest is not None and policy["priority"] >= lowest:
            reason = "priority"
        if reason is None:
            return
        details = {"reason": reason, "subject_type": policy["subject_type"], "priority": policy["priority"]}
        uow.record_audit(AuditEntry(action=MANAGE, outcome="denied", company_id=policy["company_id"], details=details))
        raise ProblemError(ErrorCode.APPROVAL_POLICY_EXCEEDS_SCOPE)


def _has_owner(subject_type: str) -> bool:
    """آیا ماژولی این نوع سند را به تأیید می‌فرستد؟ سیاستی با نام اشتباه بی‌صدا هیچ سندی را نگه نمی‌داشت."""
    try:
        approval_handler.get(subject_type)
    except ProblemError:
        return False
    return True


async def _step_problems(uow: UnitOfWork, steps: Sequence[PolicyStep], company_id: UUID | None) -> list[FieldError]:
    """تأییدکننده‌ای که نیست، یا هست ولی هیچ راهی به تصمیم ندارد. چنین سیاستی برای هر سندی بن‌بست بود و این تازه هنگام
    فرستادن سند گفته می‌شد."""
    roles = {r.id: r for r in await find_roles(uow, {s.role_id for s in steps if s.role_id is not None}) if r.is_active}
    users = await active_users(uow, {s.user_id for s in steps if s.user_id is not None})
    catalog = await load_catalog(uow, fresh=True)
    # نقشی که خودش مجوز تصمیم می‌دهد شاید هنوز دارنده‌ای ندارد. نقش دیگر فقط وقتی به کار می‌آید که کسی هر دو را داشته باشد
    ready = {r.id for r in roles.values() if r.grants_all or DECIDE in r.permissions}
    people = [
        EffectivePermissions(uow.tenant_id, m.user_id, m.grants, catalog)
        for m in (await member_grants(uow) if users or roles.keys() - ready else ())
        if not m.is_service
    ]
    errors = []

    def judge(name: str, chosen: UUID, known: Collection[UUID], step: PolicyStep) -> None:
        if chosen not in known:
            errors.append(FieldError(pointer=f"/steps/{index}/{name}", code=ErrorCode.REFERENCE_NOT_FOUND))
        elif chosen not in ready and not any(_decides(person, step, company_id) for person in people):
            errors.append(FieldError(pointer=f"/steps/{index}/{name}", code=ErrorCode.APPROVAL_CANNOT_DECIDE))

    for index, step in enumerate(steps):
        if step.role_id is not None:
            judge("role_id", step.role_id, roles, step)
        if step.user_id is not None:
            judge("user_id", step.user_id, users, step)
        if step.permission is not None and step.permission not in catalog.permissions:
            errors.append(FieldError(pointer=f"/steps/{index}/permission", code=ErrorCode.ROLE_UNKNOWN_PERMISSION))
    return errors


def _decides(person: EffectivePermissions, step: PolicyStep, company_id: UUID | None) -> bool:
    """آیا این شخص این گام را تأیید می‌کند؛ در شرکت سیاست، یا برای سیاست همهٔ کسب‌وکار دست‌کم در یک جا؟"""
    if company_id is not None:
        return Step(1, step.approver_kind, role_id=step.role_id, user_id=step.user_id).accepts(person, company_id)
    if step.approver_kind == "user":
        named = person.user_id == step.user_id
    else:
        named = any(g.role_id == step.role_id for g in person.grants)
    return named and person.holds(DECIDE)


def _step_rows(steps: Sequence[PolicyStep]) -> list[dict[str, Any]]:
    return [{**s.model_dump(exclude={"permission"}), "permission_code": s.permission} for s in steps]


def _columns(fields: Mapping[str, Any]) -> dict[str, Any]:
    values = dict(fields)
    if "expires_after_hours" in values:
        hours = values.pop("expires_after_hours")
        values["expires_after"] = None if hours is None else hours * _HOUR
    return values


def _plain(policy: ApprovalPolicyOut) -> dict[str, Any]:
    return policy.model_dump(mode="json", exclude={"id", "version", "created_at", "updated_at", "row_version"})


def _record(uow: UnitOfWork, policy: ApprovalPolicyOut, action: str, details: dict[str, Any]) -> None:
    uow.record_audit(
        AuditEntry(
            action=f"core.approval_policy.{action}",
            resource_type="core.approval_policy",
            resource_id=policy.id,
            company_id=policy.company_id,
            details=details,
        )
    )
