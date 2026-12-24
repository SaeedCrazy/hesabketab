"""کلید API و حساب سرویس (D-06؛ INV-IAM-10). راز فقط یک بار نشان داده می‌شود و فقط hash آن می‌ماند."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta
from ipaddress import IPv4Network, IPv6Network
from typing import Any
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field
from sqlalchemy import Select, func, insert, select, update

from hesabketab.contracts.dto import Dto, IsoTimestamp
from hesabketab.contracts.events.core import AuthzChanged, MemberJoined
from hesabketab.core.api.authz import AuthzService, begin_access_change, critical_actor
from hesabketab.core.api.authz_roles import RoleService
from hesabketab.core.api.authz_sod import PermissionCode, SodConflictOut
from hesabketab.core.domain.authz import NO_LONGER
from hesabketab.core.domain.identity_names import DisplayName, ShortName
from hesabketab.core.domain.identity_secrets import new_api_key, sha256, split_api_key
from hesabketab.core.infra.authz_roles import find_roles
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.tables_authz import PERMISSION
from hesabketab.core.infra.tables_identity import API_KEY, APP_USER, MEMBERSHIP
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "ApiKeyCreate",
    "ApiKeyCreated",
    "ApiKeyOut",
    "ApiKeyService",
    "ServiceAccountCreate",
    "ServiceAccountOut",
]

MAX_DAYS = 400
_ENVIRONMENT = {"dev": "dev", "test": "test"}  # نصب واقعی: «live»
_K = API_KEY.c


class ApiKeyCreate(Dto):
    name: ShortName
    user_id: UUID | None = Field(
        default=None, description="A service account of this workspace. Leave out for a key of your own."
    )
    permissions: list[PermissionCode] = Field(
        min_length=1,
        max_length=200,
        description="What the key may do, at most what its owner may do. You need every one of them yourself.",
    )
    allowed_cidrs: list[IPv4Network | IPv6Network] = Field(
        default_factory=list, max_length=50, description="Networks the key works from. Empty: anywhere."
    )
    expires_at: IsoTimestamp = Field(description=f"At most {MAX_DAYS} days from now.")


class ApiKeyOut(Dto):
    id: UUID
    name: str
    prefix: str = Field(description="The public start of the key; the secret part is never shown again.")
    user_id: UUID
    permissions: list[str] | None
    allowed_cidrs: list[str]
    expires_at: AwareDatetime
    created_by: UUID
    created_at: AwareDatetime
    last_used_at: AwareDatetime | None
    revoked_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: Any) -> ApiKeyOut:
        return cls(**{**row, "allowed_cidrs": [str(network) for network in row["allowed_cidrs"] or ()]})


class ApiKeyCreated(ApiKeyOut):
    api_key: str | None = Field(
        default=None, description="Shown once. A repeated request with the same Idempotency-Key does not have it."
    )


class ServiceAccountCreate(Dto):
    display_name: DisplayName
    role_ids: list[UUID] = Field(default_factory=list, max_length=20, description="Needs `core.role.assign`.")


class ServiceAccountOut(Dto):
    id: UUID = Field(description="User id of the account; give it as `user_id` when you create its key.")
    membership_id: UUID
    display_name: str
    warnings: list[SodConflictOut] = Field(description="Separation-of-duties rules of kind `warn` that it breaks.")


class ApiKeyService:
    def __init__(self) -> None:
        self._roles = RoleService()

    def listing(self) -> Select[Any]:
        return select(*(_K[name] for name in ApiKeyOut.model_fields))

    async def create(self, uow: UnitOfWork, cmd: ApiKeyCreate) -> ApiKeyCreated:
        by = await begin_access_change(uow, "core.api_key.manage")
        owner = cmd.user_id or by
        if owner != by and not await _is_service_member(uow, owner):
            raise ProblemError(ErrorCode.API_KEY_OWNER_INVALID)
        permissions = sorted(set(cmd.permissions))
        await _require_grantable(uow, permissions, NO_LONGER if owner == by else cmd.expires_at)
        now = await uow.session.scalar(select(func.now()))
        if now is None or not now < cmd.expires_at <= now + timedelta(days=MAX_DAYS):
            raise ProblemError(ErrorCode.API_KEY_EXPIRY_INVALID, params={"max_days": MAX_DAYS})
        prefix, key = new_api_key(_ENVIRONMENT.get(identity_runtime().deployment, "live"))
        parts = split_api_key(key)
        assert parts is not None  # noqa: S101 — کلیدی که همین حالا ساخته شد
        values = {
            "tenant_id": uow.tenant_id,
            "user_id": owner,
            "name": cmd.name,
            "prefix": prefix,
            "secret_hash": sha256(parts[1]),
            "permissions": permissions,
            "allowed_cidrs": [str(network) for network in cmd.allowed_cidrs] or None,
            "expires_at": cmd.expires_at,
            "created_by": by,
        }
        stmt = insert(API_KEY).values(values).returning(*(_K[name] for name in ApiKeyOut.model_fields))
        row = (await uow.session.execute(stmt)).mappings().one()
        _record(uow, row["id"], "created", {"user_id": owner, "permissions": permissions})
        return ApiKeyCreated(**ApiKeyOut.from_row(row).model_dump(), api_key=key)

    async def revoke(self, uow: UnitOfWork, key_id: UUID) -> ApiKeyOut:
        """کلید باطل برنمی‌گردد؛ ابطال دوباره همان پاسخ را می‌دهد."""
        by = await critical_actor(uow, "core.api_key.manage")
        shown = [_K[name] for name in ApiKeyOut.model_fields]
        stmt = update(API_KEY).where(_K.id == key_id, _K.revoked_at.is_(None))
        stmt = stmt.values(revoked_at=func.now(), revoked_by=by)
        row = (await uow.session.execute(stmt.returning(*shown))).mappings().one_or_none()
        if row is None:
            row = (await uow.session.execute(select(*shown).where(_K.id == key_id))).mappings().one_or_none()
            if row is None:
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
            return ApiKeyOut.from_row(row)
        _record(uow, key_id, "revoked", {})

        async def drop() -> None:
            CREDENTIALS.drop(key_id)

        uow.run_after_commit(drop)
        return ApiKeyOut.from_row(row)

    async def create_service_account(self, uow: UnitOfWork, cmd: ServiceAccountCreate) -> ServiceAccountOut:
        """کاربر بی ورود که فقط با کلید API کار می‌کند؛ نقش «همهٔ مجوزها» نمی‌گیرد."""
        by = await begin_access_change(uow, None)
        warnings: list[SodConflictOut] = []
        if cmd.role_ids:
            if any(role.grants_all for role in await find_roles(uow, cmd.role_ids)):
                raise ProblemError(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE)
            warnings = await self._roles.check_new_member(uow, cmd.role_ids)
        user_id, membership_id = uuid4(), uuid4()
        account = {"id": user_id, "kind": "service", "home_tenant_id": uow.tenant_id, "display_name": cmd.display_name}
        await uow.session.execute(insert(APP_USER).values(account))
        await uow.session.execute(
            insert(MEMBERSHIP).values(
                tenant_id=uow.tenant_id, id=membership_id, user_id=user_id, status="active", invited_by=by
            )
        )
        await self._roles.give(uow, membership_id, cmd.role_ids, granted_by=by)
        uow.record_audit(
            AuditEntry(
                action="core.service_account.created",
                resource_type="core.member",
                resource_id=membership_id,
                details={"user_id": user_id, "role_ids": cmd.role_ids},
            )
        )
        joined = MemberJoined(membership_id=membership_id, user_id=user_id)
        uow.record_event(joined, aggregate_type="core.member", aggregate_id=membership_id)
        changed = AuthzChanged(scope="membership", ids=(membership_id,))
        uow.record_event(changed, aggregate_type="core.member", aggregate_id=membership_id)
        return ServiceAccountOut(
            id=user_id, membership_id=membership_id, display_name=cmd.display_name, warnings=warnings
        )


async def _is_service_member(uow: UnitOfWork, user_id: UUID) -> bool:
    m = MEMBERSHIP.c
    stmt = (
        select(m.id)
        .join_from(MEMBERSHIP, APP_USER, APP_USER.c.id == m.user_id)
        .where(
            m.tenant_id == uow.tenant_id,
            m.user_id == user_id,
            m.status == "active",
            APP_USER.c.kind == "service",
            APP_USER.c.home_tenant_id == uow.tenant_id,
            APP_USER.c.status == "active",
        )
    )
    return await uow.session.scalar(stmt) is not None


async def _require_grantable(uow: UnitOfWork, permissions: Collection[str], until: datetime) -> None:
    """هر مجوز کلید باید برای حساب سرویس مجاز باشد و سازنده خودش آن را، همه‌جا و دست‌کم تا `until`، داشته باشد؛ وگرنه کلید
    راه بالا بردن دسترسی بود، یا مهمان دو روزه کلیدی یک ساله از خود به جا می‌گذاشت."""
    p = PERMISSION.c
    usable = select(func.count()).where(p.code.in_(permissions), p.allow_service_account, p.deprecated_at.is_(None))
    if await uow.session.scalar(usable) != len(permissions):
        raise ProblemError(ErrorCode.API_KEY_PERMISSION_NOT_ALLOWED)
    if (await AuthzService().effective(uow, fresh=True)).missing(permissions, {}, until):
        raise ProblemError(ErrorCode.API_KEY_PERMISSION_NOT_ALLOWED)


def _record(uow: UnitOfWork, key_id: UUID, action: str, details: dict[str, Any]) -> None:
    uow.record_audit(
        AuditEntry(action=f"core.api_key.{action}", resource_type="core.api_key", resource_id=key_id, details=details)
    )
