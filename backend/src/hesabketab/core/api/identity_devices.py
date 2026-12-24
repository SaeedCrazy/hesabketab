"""دستگاه ثبت‌شده و PIN عضو (D-05؛ INV-IAM-06، ۰۹)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, SecretStr
from sqlalchemy import RowMapping, Select, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import DeviceActivated, DeviceRevoked
from hesabketab.core.api.authz import ScopeColumns, ScopedQuery, begin_access_change
from hesabketab.core.api.authz_roles import RoleService
from hesabketab.core.api.identity_sessions import actor_id, require_live_actor
from hesabketab.core.domain.identity_device import DeviceKind, KeyAlg, decode_base64url, is_device_key
from hesabketab.core.domain.identity_login import normalize_code
from hesabketab.core.domain.identity_names import ShortName
from hesabketab.core.domain.identity_policy import MembershipStatus, pin_is_weak
from hesabketab.core.domain.identity_secrets import ENROLLMENT_CODE, base32_code, canonical_base32, sha256
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_members import find_member, is_active_owner, read_member
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.tables_identity import DEVICE, MEMBER_PIN
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

__all__ = [
    "DeviceCreate",
    "DeviceCreated",
    "DeviceEnroll",
    "DeviceOut",
    "DeviceRevoke",
    "DeviceService",
    "DeviceStatus",
    "PinSet",
]

DeviceStatus = Literal["pending", "active", "revoked", "lost"]
_MANAGE = "core.device.manage"
_ENROLLMENT_TTL = timedelta(hours=24)
_PIN_LENGTH = range(4, 9)
_D = DEVICE.c
_DEVICES = ScopedQuery(_MANAGE, ScopeColumns(company_id=_D.company_id, branch_id=_D.branch_id))


class DeviceCreate(Dto):
    company_id: UUID
    branch_id: UUID | None = Field(default=None, description="Required for a point of sale (`pos`).")
    kind: DeviceKind
    name: ShortName


class DeviceOut(Dto):
    id: UUID
    company_id: UUID
    branch_id: UUID | None
    kind: DeviceKind
    name: str
    status: DeviceStatus
    enrollment_expires_at: datetime | None
    activated_at: datetime | None
    last_seen_at: datetime | None
    app_version: str | None
    revoked_at: datetime | None
    revoke_reason: str | None
    created_at: datetime
    row_version: int


class DeviceCreated(DeviceOut):
    enrollment_code: str | None = Field(
        default=None, description="Type it, or scan it, on the device. Shown once; a repeated request does not have it."
    )


class DeviceEnroll(Dto):
    enrollment_code: SecretStr = Field(min_length=1, max_length=40)
    key_alg: KeyAlg = Field(description="`ecdsa_p256` is for Web Crypto and older Android key stores.")
    public_key: str = Field(
        max_length=100, description="base64url. Ed25519: 32 bytes. P-256: the 65 bytes of the uncompressed point."
    )
    app_version: str | None = Field(default=None, max_length=40)


class DeviceRevoke(Dto):
    status: Literal["revoked", "lost"] = "revoked"
    reason: str = Field(min_length=1, max_length=500)


class PinSet(Dto):
    pin: SecretStr = Field(min_length=1, max_length=20, description="4 to 8 digits.")


class DeviceService:
    async def visible(self, uow: UnitOfWork) -> Select[Any]:
        """دستگاه‌های شرکت‌ها و شعبه‌هایی که کنشگر در آن‌ها مجوز دارد."""
        return await _DEVICES.apply(uow, select(*(_D[name] for name in DeviceOut.model_fields)))

    async def create(self, uow: UnitOfWork, cmd: DeviceCreate) -> DeviceCreated:
        await current_authorizer().require(uow, _MANAGE, ScopeRef(company_id=cmd.company_id, branch_id=cmd.branch_id))
        if cmd.kind == "pos" and cmd.branch_id is None:
            error = FieldError(pointer="/branch_id", code=ErrorCode.VALIDATION_MISSING)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        code = base32_code(ENROLLMENT_CODE)
        values = {
            **cmd.model_dump(),
            "tenant_id": uow.tenant_id,
            "enrollment_code_hash": sha256(canonical_base32(code)),
            "enrollment_expires_at": func.now() + _ENROLLMENT_TTL,
            "registered_by": actor_id(uow),
        }
        result = await uow.session.execute(insert(DEVICE).values(values).returning(*_shown()))
        row = result.mappings().one()
        _record(uow, row, "created", {"kind": cmd.kind})
        return DeviceCreated(**row, enrollment_code=code)

    async def enroll(self, uow: UnitOfWork, device_id: UUID, cmd: DeviceEnroll) -> DeviceOut:
        """دستگاه با کد یک‌بارمصرف کلید عمومی‌اش را ثبت می‌کند. کد نادرست، منقضی، مصرف‌شده و دستگاه ناشناخته یک پاسخ
        دارند."""
        key = decode_base64url(cmd.public_key)
        if key is None or not is_device_key(cmd.key_alg, key):
            raise ProblemError(ErrorCode.DEVICE_KEY_INVALID)
        given = sha256(canonical_base32(cmd.enrollment_code.get_secret_value()))
        stmt = (
            update(DEVICE)
            .where(
                _D.id == device_id,
                _D.status == "pending",
                _D.enrollment_code_hash == given,
                _D.enrollment_expires_at > func.now(),
            )
            .values(
                status="active",
                key_alg=cmd.key_alg,
                public_key=key,
                activated_at=func.now(),
                app_version=cmd.app_version,
            )
            .returning(*_shown())
        )
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.DEVICE_ENROLLMENT_EXPIRED)
        _record(uow, row, "activated", {"key_alg": cmd.key_alg})
        event = DeviceActivated(device_id=device_id, kind=row["kind"], branch_id=row["branch_id"])
        uow.record_event(event, aggregate_type="core.device", aggregate_id=device_id, company_id=row["company_id"])
        return DeviceOut(**row)

    async def revoke(self, uow: UnitOfWork, device_id: UUID, reason: str) -> DeviceOut:
        """نشست‌ها و توکن‌های دستگاه در همین تراکنش باطل می‌شوند (تریگر `device_revoke_sessions`)."""
        return await self._close(uow, device_id, "revoked", reason)

    async def mark_lost(self, uow: UnitOfWork, device_id: UUID, reason: str) -> DeviceOut:
        return await self._close(uow, device_id, "lost", reason)

    async def _close(
        self, uow: UnitOfWork, device_id: UUID, status: Literal["revoked", "lost"], reason: str
    ) -> DeviceOut:
        found = await uow.session.execute(
            select(_D.company_id, _D.branch_id, _D.status).where(_D.id == device_id).with_for_update(key_share=True)
        )
        device = found.one_or_none()
        if device is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        scope = ScopeRef(company_id=device.company_id, branch_id=device.branch_id)
        await current_authorizer().require(uow, _MANAGE, scope)
        if device.status != "active" and not (device.status == "pending" and status == "revoked"):
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        values = {"status": status, "revoked_at": func.now(), "revoke_reason": reason}
        stmt = update(DEVICE).where(_D.id == device_id).values(values).returning(*_shown())
        row = (await uow.session.execute(stmt)).mappings().one()
        _record(uow, row, status, {}, reason=reason)
        event = DeviceRevoked(device_id=device_id, kind=row["kind"], branch_id=row["branch_id"], status=status)
        uow.record_event(event, aggregate_type="core.device", aggregate_id=device_id, company_id=row["company_id"])

        async def drop() -> None:
            CREDENTIALS.drop(device_id)

        uow.run_after_commit(drop)
        return DeviceOut(**row)

    async def set_member_pin(self, ctx: RequestContext, membership_id: UUID, pin: str) -> None:
        """PIN تازه قفل را هم باز می‌کند. دیگری با `core.member.manage`، و فقط برای عضوی که هیچ مجوزی بیش از خود کنشگر
        ندارد؛ PIN مالک را فقط مالک. دارندهٔ PIN به جای صاحبش وارد صندوق می‌شود. از خود نشست PIN نمی‌شود: صندوق بازمانده
        PIN صاحبش را به رهگذر نمی‌دهد.

        تراکنش را خودش باز می‌کند: Argon2 کند است و نباید ردیف عضو را قفل نگه دارد. پس حق کنشگر یک بار پیش از hash
        و یک بار پس از قفل سنجیده می‌شود."""
        if ctx.tenant is None:  # نشستی که عامل دومش مانده یا عضو این کسب‌وکار نیست
            raise ProblemError(ErrorCode.TENANT_NOT_FOUND)
        async with unit_of_work(ctx, TxMode.READ) as uow:
            await self._guard_pin(uow, membership_id)
        digits = normalize_code(pin)
        if not (digits.isascii() and digits.isdigit() and len(digits) in _PIN_LENGTH) or pin_is_weak(digits):
            error = FieldError(pointer="/pin", code=ErrorCode.MEMBER_PIN_WEAK)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        fresh = {"pin_hash": await identity_runtime().hasher.hash(digits), "failed_count": 0, "locked_until": None}

        async def attempt() -> None:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                await self._guard_pin(uow, membership_id)
                key = {"tenant_id": uow.tenant_id, "membership_id": membership_id}
                stmt = pg_insert(MEMBER_PIN).values(**key, **fresh)
                target = [MEMBER_PIN.c.tenant_id, MEMBER_PIN.c.membership_id]
                await uow.session.execute(stmt.on_conflict_do_update(index_elements=target, set_=fresh))
                entry = AuditEntry(action="core.member.pin_set", resource_type="core.member", resource_id=membership_id)
                uow.record_audit(entry)

        await run_with_retry(attempt, retry_safe=True)

    @staticmethod
    async def _guard_pin(uow: UnitOfWork, membership_id: UUID) -> None:
        """در تراکنش نوشتنی عضو و کنشگر تا COMMIT قفل می‌مانند."""
        ctx, by = uow.ctx, actor_id(uow)
        member = await find_member(uow, membership_id)
        if member.user_id != by:
            await current_authorizer().require(uow, "core.member.manage", ScopeRef())
            await begin_access_change(uow, "core.member.manage", beside=membership_id)
        elif ctx.session_id is None or ctx.principal.device_id is not None:
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        else:
            await require_live_actor(uow, beside=membership_id)
        member = await find_member(uow, membership_id)  # پس از قفل، وضعیت تازه
        if member.is_owner and not await is_active_owner(uow, by):
            raise ProblemError(ErrorCode.MEMBER_OWNER_PROTECTED)
        kind = (await read_member(uow, membership_id))["kind"]
        if member.status is not MembershipStatus.ACTIVE or kind != "human":
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        if member.user_id != by:
            await RoleService().require_not_above(uow, membership_id)


def _shown() -> list[Any]:
    return [_D[name] for name in DeviceOut.model_fields]


def _record(
    uow: UnitOfWork, row: RowMapping, action: str, details: dict[str, Any], *, reason: str | None = None
) -> None:
    uow.record_audit(
        AuditEntry(
            action=f"core.device.{action}",
            resource_type="core.device",
            resource_id=row["id"],
            company_id=row["company_id"],
            branch_id=row["branch_id"],
            reason=reason,
            details=details,
        )
    )
