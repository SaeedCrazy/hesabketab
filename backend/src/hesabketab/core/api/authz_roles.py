"""نقش‌ها، انتساب‌ها و مجوز مؤثر هر عضو (۰۲ §۵.۳؛ INV-AUTHZ-02 تا ۰۴، INV-IAM-08؛ ADR 0016).

سه قاعدهٔ این فایل: هیچ‌کس بیش از آنچه خودش دارد نمی‌دهد؛ هیچ‌کس به خودش نقش نمی‌دهد (جز مالک)؛ و نقش «همهٔ مجوزها» را
فقط مالک می‌دهد و می‌گیرد.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, StrictBool, model_validator
from sqlalchemy import Engine, RowMapping, Select, func, select, text, true

from hesabketab.contracts.dto import Dto, IsoTimestamp
from hesabketab.contracts.events.core import AuthzChanged
from hesabketab.core.api.authz import AuthzService, begin_access_change
from hesabketab.core.api.authz_sod import PermissionCode, SodConflictOut, SodConflictsOut, SodService, sod_warnings
from hesabketab.core.api.identity_sessions import actor_id
from hesabketab.core.domain.authz import DIMENSIONS, NO_LONGER, Caller, EffectivePermissions, Scopes
from hesabketab.core.domain.identity_names import ShortName
from hesabketab.core.domain.identity_policy import MembershipStatus
from hesabketab.core.infra.authz import as_scopes, forget_authz, load_catalog, load_grants, open_assignment
from hesabketab.core.infra.authz_roles import (
    Role,
    assignment_listing,
    branch_companies,
    find_assignment,
    find_role,
    find_roles,
    holders_of,
    insert_assignment,
    insert_role,
    is_assigned,
    known_companies,
    member_grants,
    owner_role,
    revoke_assignments,
    role_listing,
    set_role_permissions,
)
from hesabketab.core.infra.identity_members import find_member, is_active_owner, lock_member, read_member
from hesabketab.core.infra.tables_authz import ROLE, ROLE_ASSIGNMENT
from hesabketab.core.infra.tables_jobs import TENANT
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

__all__ = [
    "AssignmentScopes",
    "EffectivePermissionsOut",
    "PermissionLimits",
    "PermissionOut",
    "PermissionsOut",
    "RoleAssignmentCreated",
    "RoleAssignmentIn",
    "RoleAssignmentOut",
    "RoleIn",
    "RoleOut",
    "RolePatch",
    "RolePermissionsIn",
    "RoleService",
    "RoleSummary",
    "sync_system_roles",
]

MANAGE: Final = "core.role.manage"
ASSIGN: Final = "core.role.assign"
READ: Final = "core.role.read"
_EVERYWHERE: Final[Scopes] = {}
_MAX_NAMED: Final = 50  # مجوزهایی که یک ردیف ممیزی رد نام می‌برد؛ بقیه فقط شمرده می‌شوند

RoleCode = Annotated[str, Field(max_length=63, pattern=r"^[a-z][a-z0-9_]{1,62}$")]
Ids = Annotated[list[UUID], Field(default_factory=list, max_length=200)]


# ---------------------------------------------------------------- ورودی و خروجی


class PermissionOut(Dto):
    code: str
    module: str
    title_key: str = Field(description="Key of the display name in the translation catalogue.")
    risk: Literal["normal", "sensitive", "critical"]
    scope_dimensions: list[str] = Field(description="What an assignment can limit this permission to.")
    allow_service_account: bool


class PermissionsOut(Dto):
    data: list[PermissionOut] = Field(description="Always the whole catalogue.")


class RoleIn(Dto):
    name: ShortName
    description: str | None = Field(default=None, max_length=500)
    code: RoleCode | None = Field(default=None, description="A fixed technical name. Leave out to have one made.")
    permissions: list[PermissionCode] = Field(
        default_factory=list, max_length=1000, description="You need every one of them yourself, without a limit."
    )


class RolePatch(Dto):
    name: ShortName | None = None
    description: str | None = Field(default=None, max_length=500)
    is_active: StrictBool | None = Field(
        default=None, description="An inactive role gives nothing; its members get it back when it is active again."
    )


class RolePermissionsIn(Dto):
    permissions: list[PermissionCode] = Field(max_length=1000, description="The complete new set.")


class RoleSummary(Dto):
    id: UUID
    code: str
    name: str
    description: str | None
    is_system: bool = Field(description="Managed by the product. Its permissions change only with an update.")
    grants_all: bool = Field(description="Every permission, now and after updates. Only owners give or take it.")
    is_active: bool
    permission_count: int
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        return cls(**{name: row[name] for name in RoleSummary.model_fields})


class RoleOut(RoleSummary):
    permissions: list[str]
    warnings: list[SodConflictOut] = Field(
        default_factory=list, description="Separation-of-duties rules of kind `warn` that this change broke."
    )


class AssignmentScopes(Dto):
    """What the role is limited to. A kind that is empty here is not limited."""

    company_ids: Ids
    branch_ids: Ids
    warehouse_ids: Ids
    cash_box_ids: Ids
    pos_terminal_ids: Ids
    cost_center_ids: Ids
    project_ids: Ids

    @model_validator(mode="after")
    def _limits_something(self) -> Self:
        if not self.as_scopes():
            raise ValueError("an empty limit is not `everywhere`; send null for the whole workspace")
        return self

    def as_scopes(self) -> dict[str, frozenset[UUID]]:
        found = {dimension: frozenset(getattr(self, f"{dimension}_ids")) for dimension in DIMENSIONS}
        return {dimension: ids for dimension, ids in found.items() if ids}

    @classmethod
    def of(cls, scopes: Scopes) -> Self | None:
        return cls(**{f"{dimension}_ids": sorted(ids) for dimension, ids in scopes.items()}) if scopes else None


class RoleAssignmentIn(Dto):
    role_id: UUID
    scopes: AssignmentScopes | None = Field(
        description="Null means the whole workspace. A branch limit also limits the role to the company of the branch."
    )
    valid_from: IsoTimestamp | None = Field(default=None, description="Default: now.")
    valid_to: IsoTimestamp | None = Field(default=None, description="Default: until it is taken back.")


class RoleAssignmentOut(Dto):
    id: UUID
    role_id: UUID
    role_code: str
    role_name: str
    scopes: AssignmentScopes | None = Field(description="Null: the whole workspace.")
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None
    granted_by: UUID | None
    in_force: bool = Field(description="False when it has not started yet.")

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        limits = AssignmentScopes.of(as_scopes(row["scopes"]))
        return cls(**{name: row[name] for name in cls.model_fields if name != "scopes"}, scopes=limits)


class RoleAssignmentCreated(RoleAssignmentOut):
    warnings: list[SodConflictOut] = Field(description="Separation-of-duties rules of kind `warn` that this breaks.")


class PermissionLimits(Dto):
    permission: str
    limits: list[AssignmentScopes] | None = Field(description="Null: everywhere. Otherwise inside any one of these.")


class EffectivePermissionsOut(Dto):
    membership_id: UUID
    is_owner: bool
    assignments: list[RoleAssignmentOut] = Field(description="Current and planned roles.")
    permissions: list[PermissionLimits] = Field(description="What the member may do now; empty when not active.")


# ---------------------------------------------------------------- سرویس


@dataclass(frozen=True, slots=True)
class Given:
    """نقش‌هایی که عضو تازه گرفت، و آن‌هایی که با دعوت آمده بود ولی دیگر نمی‌شد داد."""

    assignment_ids: list[UUID]
    withheld_role_ids: list[UUID]


@dataclass(frozen=True, slots=True)
class _Attempt:
    """تلاش برای دادن دسترسی و آنچه ممیزی از رد شدنش می‌گوید. مجوزسنج رد مجوز خودش را می‌نویسد؛ «بیش از آنچه دارد» را
    مجوزسنج نمی‌بیند و همین‌جا نوشته می‌شود."""

    action: str
    details: Mapping[str, Any] = field(default_factory=dict)
    scopes: Scopes = field(default_factory=dict)
    membership_id: UUID | None = None  # عضوی که خودش موضوع کار است

    def refused(self, uow: UnitOfWork, reason: ErrorCode, missing: Collection[str] = ()) -> ProblemError:
        companies = self.scopes.get("company", frozenset())
        details = {**self.details, "reason": reason.value}
        if missing:
            details |= {"missing": sorted(missing)[:_MAX_NAMED], "missing_count": len(missing)}
        uow.record_audit(
            AuditEntry(
                action=self.action,
                outcome="denied",
                company_id=next(iter(companies)) if len(companies) == 1 else None,
                resource_type=None if self.membership_id is None else "core.member",
                resource_id=self.membership_id,
                details=details,
            )
        )
        return ProblemError(reason)


class RoleService:
    def __init__(self) -> None:
        self._authz = AuthzService()
        self._sod = SodService()

    # ------------------------------------------------------------ خواندن

    async def permissions(self, uow: UnitOfWork) -> PermissionsOut:
        known = (await load_catalog(uow)).permissions
        return PermissionsOut(
            data=[
                PermissionOut(
                    code=p.code,
                    module=p.module,
                    title_key=p.title_key,
                    risk=p.risk,
                    scope_dimensions=sorted(p.scope_dimensions),
                    allow_service_account=p.allow_service_account,
                )
                for _, p in sorted(known.items())
            ]
        )

    def roles(self, uow: UnitOfWork) -> Select[Any]:
        return role_listing(uow.tenant_id)

    async def get(self, uow: UnitOfWork, role_id: UUID, warnings: Collection[SodConflictOut] = ()) -> RoleOut:
        role = await find_role(uow, role_id)
        row = (await uow.session.execute(role_listing(uow.tenant_id).where(ROLE.c.id == role_id))).mappings().one()
        summary = RoleSummary.from_row(row).model_dump()
        return RoleOut(**summary, permissions=sorted(role.permissions), warnings=list(warnings))

    async def effective_for_member(self, uow: UnitOfWork, membership_id: UUID) -> EffectivePermissionsOut:
        """هر کس دسترسی خودش را می‌بیند؛ دیدن دسترسی دیگری `core.role.read` می‌خواهد. کلید API خود او نیست."""
        by = uow.ctx.principal
        member = await find_member(uow, membership_id)
        if by.user_id is None or member.user_id != by.user_id or by.api_key_id is not None:
            await current_authorizer().require(uow, READ, ScopeRef())
        kind = (await read_member(uow, membership_id))["kind"]
        effective = EffectivePermissions(
            tenant_id=uow.tenant_id,
            user_id=member.user_id,
            grants=await load_grants(uow, member.user_id),
            catalog=await load_catalog(uow),
            caller=Caller(service=kind == "service"),
        )
        found = [(code, effective.scope_filter(code)) for code in sorted(effective.catalog.permissions)]
        listing = assignment_listing(uow.tenant_id).where(
            ROLE_ASSIGNMENT.c.membership_id == membership_id, open_assignment(planned=True)
        )
        rows = (await uow.session.execute(listing.order_by(ROLE_ASSIGNMENT.c.id))).mappings()
        return EffectivePermissionsOut(
            membership_id=membership_id,
            is_owner=member.is_owner,
            assignments=[RoleAssignmentOut.from_row(row) for row in rows],
            permissions=[
                PermissionLimits(
                    permission=code,
                    limits=None if limits.is_unrestricted else [_limits(grant) for grant in limits.grants],
                )
                for code, limits in found
                if limits is not None
            ],
        )

    async def sod_conflicts(self, uow: UnitOfWork) -> SodConflictsOut:
        return await self._sod.report(uow)

    # ------------------------------------------------------------ نقش

    async def create(self, uow: UnitOfWork, body: RoleIn) -> RoleOut:
        await begin_access_change(uow, MANAGE)
        permissions = await self._givable(uow, body.permissions, _Attempt(MANAGE))
        code = body.code or f"role_{uuid4().hex[:12]}"
        role_id = await insert_role(uow, {"code": code, "name": body.name, "description": body.description})
        if role_id is None:
            error = FieldError(pointer="/code", code=ErrorCode.CONFLICT_DUPLICATE)
            raise ProblemError(ErrorCode.CONFLICT_DUPLICATE, errors=[error])
        await set_role_permissions(uow, role_id, add=permissions, remove=())
        self._role_changed(uow, role_id, "created", {"name": body.name, "permissions": sorted(permissions)})
        return await self.get(uow, role_id)

    async def update(self, uow: UnitOfWork, role_id: UUID, body: RolePatch, *, expected_version: int) -> RoleOut:
        await begin_access_change(uow, MANAGE)
        role = await self._own_role(uow, role_id)
        given = body.model_dump(exclude_unset=True)
        values = {name: value for name, value in given.items() if value is not None or name == "description"}
        if not values:
            raise ProblemError(ErrorCode.VALIDATION_FAILED)
        revived = values.get("is_active") is True and not role.is_active
        if revived:  # روشن کردن نقش یعنی دادن همهٔ مجوزهایش به کسانی که آن را دارند
            attempt = _Attempt(MANAGE, {"role_id": role_id})
            _require_covered(uow, await self._mine(uow), role.permissions, None, attempt)
        async with self._sod.watch(uow, await holders_of(uow, role_id) if revived else []) as warnings:
            await update_versioned(uow, ROLE, id=role_id, expected_version=expected_version, values=values)
        self._role_changed(uow, role_id, "updated", {"changes": values, **sod_warnings(warnings)})
        return await self.get(uow, role_id, warnings)

    async def set_permissions(
        self, uow: UnitOfWork, role_id: UUID, body: RolePermissionsIn, *, expected_version: int
    ) -> RoleOut:
        """مجوزهای نقش را کامل جایگزین می‌کند. فقط مجوزی که افزوده می‌شود باید در دست خود کنشگر باشد."""
        await begin_access_change(uow, MANAGE)
        role = await self._own_role(uow, role_id)
        wanted = set(body.permissions)
        added = await self._givable(uow, wanted - role.permissions, _Attempt(MANAGE, {"role_id": role_id}))
        removed = role.permissions - wanted
        async with self._sod.watch(uow, await holders_of(uow, role_id) if added else []) as warnings:
            # نسخهٔ نقش بالا می‌رود: کش مجوز همهٔ فرایندها با همین کلید است
            await update_versioned(
                uow, ROLE, id=role_id, expected_version=expected_version, values={"updated_at": func.now()}
            )
            await set_role_permissions(uow, role_id, add=added, remove=removed)
            forget_authz(uow, [role_id])
        details = {"added": sorted(added), "removed": sorted(removed), **sod_warnings(warnings)}
        self._role_changed(uow, role_id, "permissions_set", details)
        return await self.get(uow, role_id, warnings)

    async def delete(self, uow: UnitOfWork, role_id: UUID, *, expected_version: int) -> None:
        """نقش غیرفعال و از همهٔ عضوها گرفته می‌شود. ردیفش می‌ماند، چون ممیزی و گردش‌های تأیید به آن اشاره می‌کنند."""
        by = await begin_access_change(uow, MANAGE)
        await self._own_role(uow, role_id)
        await update_versioned(uow, ROLE, id=role_id, expected_version=expected_version, values={"is_active": False})
        ended = await revoke_assignments(uow, ROLE_ASSIGNMENT.c.role_id == role_id, by=by)
        self._role_changed(uow, role_id, "deleted", {"ended_role_assignment_ids": sorted(ended)})

    @staticmethod
    async def _own_role(uow: UnitOfWork, role_id: UUID) -> Role:
        role = await find_role(uow, role_id)
        if role.is_system:
            raise ProblemError(ErrorCode.ROLE_SYSTEM_LOCKED)
        return role

    async def _givable(self, uow: UnitOfWork, permissions: Collection[str], attempt: _Attempt) -> set[str]:
        mine = await self._mine(uow)
        known = mine.catalog.permissions
        if not known.keys() >= set(permissions):
            errors = [
                FieldError(pointer=f"/permissions/{i}", code=ErrorCode.ROLE_UNKNOWN_PERMISSION)
                for i, code in enumerate(permissions)
                if code not in known
            ]
            raise ProblemError(ErrorCode.ROLE_UNKNOWN_PERMISSION, errors=errors[:20])
        _require_covered(uow, mine, permissions, None, attempt)
        return set(permissions)

    @staticmethod
    def _role_changed(uow: UnitOfWork, role_id: UUID, action: str, details: Mapping[str, Any]) -> None:
        forget_authz(uow, [role_id])
        AuthzService.forget(uow)
        uow.record_audit(
            AuditEntry(
                action=f"core.role.{action}", resource_type="core.role", resource_id=role_id, details=dict(details)
            )
        )
        event = AuthzChanged(scope="role", ids=(role_id,))
        uow.record_event(event, aggregate_type="core.role", aggregate_id=role_id)

    # ------------------------------------------------------------ انتساب

    async def assign(self, uow: UnitOfWork, membership_id: UUID, body: RoleAssignmentIn) -> RoleAssignmentCreated:
        by = await begin_access_change(uow, None, beside=membership_id)
        member = await lock_member(uow, membership_id)
        if member.status is not MembershipStatus.ACTIVE:
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        scopes = await _checked_scopes(uow, body.scopes)
        valid_from, valid_to = await _period(uow, body)
        is_owner = await is_active_owner(uow, by)
        attempt = _Attempt(ASSIGN, {"membership_id": membership_id, "role_id": body.role_id}, scopes)
        if member.user_id == by and not is_owner:
            raise attempt.refused(uow, ErrorCode.ROLE_SELF_ASSIGNMENT)
        role = (await self._grantable(uow, [body.role_id], valid_to, attempt))[0]
        if await is_assigned(uow, membership_id, role.id, scopes, valid_from=valid_from, valid_to=valid_to):
            raise ProblemError(ErrorCode.ROLE_ALREADY_ASSIGNED)
        async with self._sod.watch(uow, [membership_id]) as warnings:
            assignment_id = await insert_assignment(
                uow, membership_id, role.id, scopes, granted_by=by, valid_from=valid_from, valid_to=valid_to
            )
        details = {
            "membership_id": membership_id,
            "role_id": role.id,
            "scopes": {dimension: sorted(ids) for dimension, ids in scopes.items()},
            "valid_to": valid_to,
            **sod_warnings(warnings),
        }
        self._assignment_changed(uow, assignment_id, "created", details)
        listing = assignment_listing(uow.tenant_id).where(ROLE_ASSIGNMENT.c.id == assignment_id)
        row = (await uow.session.execute(listing)).mappings().one()
        return RoleAssignmentCreated(**dict(RoleAssignmentOut.from_row(row)), warnings=warnings)

    async def unassign(self, uow: UnitOfWork, assignment_id: UUID) -> None:
        """پس گرفتن دوباره بی‌اثر است. نقشی که کنشگر نمی‌تواند بدهد، نمی‌تواند هم بگیرد؛ مگر نقش خودش را."""
        found = await find_assignment(uow, assignment_id)
        by = await begin_access_change(uow, None, beside=found.membership_id)
        found = await find_assignment(uow, assignment_id)
        about = {"assignment_id": assignment_id, "membership_id": found.membership_id, "role_id": found.role_id}
        attempt = _Attempt(ASSIGN, about, found.scopes)
        if found.user_id == by:
            _require_covered(uow, await self._mine(uow), [ASSIGN], NO_LONGER, attempt)
        else:
            await self._grantable(uow, [found.role_id], NO_LONGER, attempt, active=False)
        if found.revoked:
            return
        if found.is_owner and (await find_role(uow, found.role_id)).grants_all:
            raise ProblemError(ErrorCode.MEMBER_OWNER_PROTECTED)  # نقش مالک با خود مالکیت می‌آید و می‌رود
        await revoke_assignments(uow, ROLE_ASSIGNMENT.c.id == assignment_id, by=by)
        details = {"membership_id": found.membership_id, "role_id": found.role_id}
        self._assignment_changed(uow, assignment_id, "revoked", details)

    async def _grantable(
        self,
        uow: UnitOfWork,
        role_ids: Collection[UUID],
        valid_to: datetime | None,
        attempt: _Attempt,
        *,
        active: bool = True,
    ) -> list[Role]:
        """کنشگر می‌تواند همهٔ این نقش‌ها را با این دامنه و تا این زمان بدهد؛ وگرنه خطا. نقش‌ها برمی‌گردند."""
        mine = await self._mine(uow)
        _require_covered(uow, mine, [ASSIGN], valid_to, attempt)
        roles = await find_roles(uow, set(role_ids))
        if len(roles) != len(set(role_ids)) or (active and not all(role.is_active for role in roles)):
            raise ProblemError(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE)
        if any(role.grants_all for role in roles) and not await is_active_owner(uow, actor_id(uow)):
            raise attempt.refused(uow, ErrorCode.MEMBER_ROLE_NOT_GRANTABLE)
        _require_covered(uow, mine, {code for role in roles for code in role.permissions}, valid_to, attempt)
        return roles

    async def require_not_above(self, uow: UnitOfWork, membership_id: UUID) -> None:
        """کنشگر هر چه این عضو دارد خودش هم دارد، با انتساب‌های آینده و انتساب‌های عضو معلق.

        برای کارهایی که دسترسی آن عضو را به کس دیگری می‌رساند یا به خودش برمی‌گرداند: گذاشتن PIN او (دارندهٔ PIN به جای او
        وارد صندوق می‌شود) و فعال کردن دوباره‌اش. بی این، «مدیر اعضا» با PIN همکار قوی‌ترش کار او را می‌کرد.
        """
        mine = await self._mine(uow)
        missing: set[str] = set()
        for member in await member_grants(uow, [membership_id]):
            for grant in member.grants:
                if grant.permissions is None:
                    everything = await is_active_owner(uow, actor_id(uow))
                    missing |= set() if everything else mine.catalog.permissions.keys()
                else:
                    codes = grant.permissions - mine.catalog.retired
                    missing.update(mine.missing(codes, grant.scopes, grant.valid_to))
        if missing:
            attempt = _Attempt("core.member.manage", membership_id=membership_id)
            raise attempt.refused(uow, ErrorCode.ROLE_EXCEEDS_OWN_ACCESS, missing)

    async def check_new_member(self, uow: UnitOfWork, role_ids: Collection[UUID]) -> list[SodConflictOut]:
        """نقش‌های یک دعوت یا حساب سرویس تازه، بی محدودیت دامنه. هشدارهای تفکیک وظیفه برمی‌گردند."""
        attempt = _Attempt(ASSIGN, {"role_ids": sorted(set(role_ids))})
        found = await self.conflicts_between(uow, await self._grantable(uow, role_ids, None, attempt))
        self._sod.refuse_blocked(found)
        return found

    async def conflicts_between(self, uow: UnitOfWork, roles: Collection[Role]) -> list[SodConflictOut]:
        return await self._sod.conflicts_of_roles(uow, roles)

    async def give(
        self, uow: UnitOfWork, membership_id: UUID, role_ids: Collection[UUID], *, granted_by: UUID
    ) -> Given:
        """نقش‌های دعوتی که همین حالا پذیرفته شد، یا حساب سرویس تازه.

        از لحظهٔ دعوت چیزهایی عوض شده است: نقشی که غیرفعال شده، نقشی که دعوت‌کننده دیگر نمی‌تواند بدهد و نقش‌هایی که حالا
        با هم ممنوع‌اند داده نمی‌شوند. عضو بی آن‌ها وارد می‌شود و ممیزی می‌گوید کدام‌ها ماندند.
        """
        if not role_ids:
            return Given([], [])
        inviter = EffectivePermissions(
            tenant_id=uow.tenant_id,
            user_id=granted_by,
            grants=await load_grants(uow, granted_by, fresh=True),
            catalog=await load_catalog(uow, fresh=True),
        )
        by_owner = await is_active_owner(uow, granted_by)
        roles = [
            role
            for role in await find_roles(uow, set(role_ids))
            if role.is_active
            and (by_owner or not role.grants_all)
            and not inviter.missing({ASSIGN, *role.permissions} - inviter.catalog.retired, _EVERYWHERE, None)
        ]
        if any(c.enforcement == "block" for c in await self._sod.conflicts_of_roles(uow, roles)):
            roles = []
        given = [
            await insert_assignment(uow, membership_id, role.id, _EVERYWHERE, granted_by=granted_by) for role in roles
        ]
        return Given(given, sorted(set(role_ids) - {role.id for role in roles}))

    async def follow_ownership(self, uow: UnitOfWork, membership_id: UUID, *, owner: bool, by: UUID) -> list[UUID]:
        """مالک همیشه نقش «همهٔ مجوزها» را دارد و با پایان مالکیت آن را از دست می‌دهد.

        مجوز مؤثر فقط از انتساب‌ها ساخته می‌شود؛ بی این، مالک تازه هیچ دری را باز نمی‌کرد و مالک پیشین همه را باز نگه
        می‌داشت.
        """
        a = ROLE_ASSIGNMENT.c
        grants_all = a.role_id.in_(select(ROLE.c.id).where(ROLE.c.tenant_id == uow.tenant_id, ROLE.c.grants_all))
        ended = await revoke_assignments(uow, (a.membership_id == membership_id) & grants_all, by=by)
        if not owner:
            return ended
        return [await insert_assignment(uow, membership_id, await owner_role(uow), _EVERYWHERE, granted_by=by)]

    async def _mine(self, uow: UnitOfWork) -> EffectivePermissions:
        """مجوز مؤثر کنشگر برای سنجیدن آنچه می‌دهد. نقش‌ها و کاتالوگ هر دو از پایگاه داده خوانده می‌شوند."""
        mine = await self._authz.effective(uow, fresh=True)
        return replace(mine, catalog=await load_catalog(uow, fresh=True))

    @staticmethod
    def _assignment_changed(uow: UnitOfWork, assignment_id: UUID, action: str, details: Mapping[str, Any]) -> None:
        AuthzService.forget(uow)
        uow.record_audit(
            AuditEntry(
                action=f"core.role_assignment.{action}",
                resource_type="core.role_assignment",
                resource_id=assignment_id,
                details=dict(details),
            )
        )
        event = AuthzChanged(scope="assignment", ids=(assignment_id,))
        uow.record_event(event, aggregate_type="core.role_assignment", aggregate_id=assignment_id)


def _require_covered(
    uow: UnitOfWork,
    mine: EffectivePermissions,
    permissions: Collection[str],
    valid_to: datetime | None,
    attempt: _Attempt,
) -> None:
    """مجوزی که برنامه کنار گذاشته به کسی چیزی نمی‌دهد، پس جلوی دادن نقش قدیمی را هم نمی‌گیرد. مجوز ناشناخته چنین نیست."""
    missing = mine.missing(set(permissions) - mine.catalog.retired, attempt.scopes, valid_to)
    if missing:
        raise attempt.refused(uow, ErrorCode.ROLE_EXCEEDS_OWN_ACCESS, missing)


def _limits(grant: Mapping[str, frozenset[UUID]]) -> AssignmentScopes:
    found = AssignmentScopes.of({field.removesuffix("_id"): ids for field, ids in grant.items()})
    assert found is not None  # noqa: S101 — فقط برای انتساب محدود صدا زده می‌شود
    return found


async def _period(uow: UnitOfWork, body: RoleAssignmentIn) -> tuple[datetime | None, datetime | None]:
    """شروع گذشته یعنی «از همین حالا»: دسترسی به عقب داده نمی‌شود."""
    now: datetime = (await uow.session.execute(select(func.now()))).scalar_one()
    start = body.valid_from if body.valid_from is not None and body.valid_from > now else None
    if body.valid_to is not None and body.valid_to <= (start or now):
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer="/valid_to", code=ErrorCode.VALIDATION_INVALID)]
        )
    return start, body.valid_to


async def _checked_scopes(uow: UnitOfWork, asked: AssignmentScopes | None) -> Scopes:
    """دامنه‌ای که ذخیره می‌شود.

    محدودیت شعبه، شرکت همان شعبه را هم محدود می‌کند و محدودیت‌های ریزتر (انبار، صندوق، …) شرکت را خواسته‌اند؛ وگرنه کسی که
    فقط «شعبهٔ مرکزی» دارد، با مجوزی که فقط بُعد شرکت دارد همهٔ شرکت‌ها را باز می‌کرد.
    """
    if asked is None:
        return _EVERYWHERE
    scopes = asked.as_scopes()
    companies, branches = scopes.get("company", frozenset()), scopes.get("branch", frozenset())
    errors = []
    if companies and await known_companies(uow, companies) != companies:
        errors.append(FieldError(pointer="/scopes/company_ids", code=ErrorCode.REFERENCE_NOT_FOUND))
    if branches:
        places = await branch_companies(uow, branches)
        of_branches = frozenset(places.values())
        if places.keys() != branches or (companies and not of_branches <= companies):
            errors.append(FieldError(pointer="/scopes/branch_ids", code=ErrorCode.REFERENCE_NOT_FOUND))
        companies = companies or of_branches
    if not companies:
        errors.append(FieldError(pointer="/scopes/company_ids", code=ErrorCode.VALIDATION_MISSING))
    if errors:
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors)
    return {**scopes, "company": companies}


def sync_system_roles(engine: Engine, tenant: UUID | None = None) -> int:
    """مجوز تازه یا برداشته‌شدهٔ قالب‌ها را به نقش‌های سیستمی مستأجران موجود می‌رساند و شمار ردیف‌های عوض‌شده را می‌دهد. فقط در
    فرایند `hk` با نقش `hk_migrator`.

    هر مستأجر تراکنش کوتاه خودش را دارد: قفل نقش‌ها، زنجیرهٔ ممیزی و صف رویداد یکی، کار دیگران را نگه نمی‌دارد و اجرای
    نیمه‌کاره با اجرای دوباره کامل می‌شود. مستأجر ناشناس `LookupError` می‌دهد.
    """
    changed = 0
    with engine.connect() as conn:
        with conn.begin():
            tenants = conn.scalars(select(TENANT.c.id).where(TENANT.c.id == tenant if tenant else true())).all()
        if tenant is not None and not tenants:
            raise LookupError(f"tenant {tenant} does not exist")
        for one in sorted(tenants):
            with conn.begin():
                changed += conn.execute(text("SELECT core.sync_system_roles(:tenant)"), {"tenant": one}).scalar_one()
    return changed
