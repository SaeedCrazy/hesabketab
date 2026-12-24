"""ورود دستگاه با امضای کلیدش و ورود کاربر با PIN روی دستگاه فعال (D-05؛ ۰۲ §۵.۲)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from hesabketab.core.api.identity_auth_dto import (
    AuthCall,
    DeviceChallenge,
    DeviceChallengeRequest,
    DeviceChallengeResponse,
    DeviceTokenIssued,
    PinLogin,
    SessionIssued,
)
from hesabketab.core.api.identity_auth_steps import AuthSteps, reject
from hesabketab.core.api.identity_terminal import terminal_of
from hesabketab.core.domain.identity_device import decode_base64url, is_signed, login_message
from hesabketab.core.domain.identity_login import normalize_code
from hesabketab.core.domain.identity_policy import PIN_LOCK, pin_needs_full_login
from hesabketab.core.domain.identity_secrets import DEVICE, SESSION, new_token, sha256
from hesabketab.core.infra.identity_members import DISABLED_PIN
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.identity_store import insert_session, log_event, setting, tenant_access
from hesabketab.core.infra.tables_identity import APP_USER, DEVICE_TOKEN, MEMBER_PIN, MEMBERSHIP
from hesabketab.core.infra.tables_identity import DEVICE as DEVICE_TABLE
from hesabketab.kernel.context import TenantRef, TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["DeviceSteps"]

DEVICE_TICKET = "device"
_CHALLENGE_TTL = timedelta(seconds=60)
_TOKEN_TTL = timedelta(hours=1)
_SHIFT = timedelta(hours=12)


@dataclass(frozen=True, slots=True)
class _PinHolder:
    membership_id: UUID
    user_id: UUID
    pin_hash: str = field(repr=False)
    failed_count: int
    locked_until: datetime | None
    now: datetime


class DeviceSteps(AuthSteps):
    async def device_challenge(self, req: DeviceChallengeRequest, call: AuthCall) -> DeviceChallenge:
        """پاسخ برای دستگاه ناشناخته هم همین است. challenge جایی ذخیره نمی‌شود؛ بلیتی رمزشده است."""
        rt = identity_runtime()
        claims = {"d": str(req.device_id), "c": str(uuid4()), "h": str(call.host.tenant_id)}
        ticket = rt.secrets.seal_ticket(DEVICE_TICKET, claims, rt.clock.now() + _CHALLENGE_TTL)
        return DeviceChallenge(challenge=ticket, expires_in=int(_CHALLENGE_TTL.total_seconds()))

    async def device_token(self, req: DeviceChallengeResponse, call: AuthCall) -> DeviceTokenIssued:
        """امضای درست challenge ← توکن یک‌ساعته. هر challenge یک بار: شناسهٔ آن شناسهٔ خود توکن است."""
        ticket = self._ticket(DEVICE_TICKET, req.challenge, call)
        signature = decode_base64url(req.signature)
        if ticket is None or signature is None:
            reject()
        device_id = UUID(ticket["d"])
        d = DEVICE_TABLE.c
        async with unit_of_work(call.anonymous(call.host), TxMode.READ) as uow:
            key = (
                await uow.session.execute(
                    select(d.key_alg, d.public_key).where(d.id == device_id, d.status == "active")
                )
            ).one_or_none()
        if key is None or not is_signed(key.key_alg, key.public_key, login_message(req.challenge), signature):
            reject()
        token = new_token(DEVICE)
        async with unit_of_work(call.as_device(device_id), TxMode.WRITE) as uow:
            version = call.ctx.client.version if call.ctx.client is not None else None
            seen = update(DEVICE_TABLE).where(d.id == device_id, d.status == "active")
            seen = seen.values(last_seen_at=func.now(), app_version=func.coalesce(version, d.app_version))
            alive = await uow.session.scalar(seen.returning(d.id))
            issued = None
            if alive is not None:
                values = {
                    "tenant_id": uow.tenant_id,
                    "id": UUID(ticket["c"]),
                    "device_id": device_id,
                    "token_hash": sha256(token),
                    "expires_at": func.now() + _TOKEN_TTL,
                }
                stmt = insert(DEVICE_TOKEN).values(values).on_conflict_do_nothing()
                issued = await uow.session.scalar(stmt.returning(DEVICE_TOKEN.c.expires_at))
        if issued is None:
            reject()
        return DeviceTokenIssued(device_token=token, expires_at=issued)

    async def pin_login(self, req: PinLogin, call: AuthCall) -> SessionIssued:
        """عضو همین کسب‌وکار روی دستگاه فعال آن. قفل PIN از قفل رمز جداست: کسی از بیرون با رمز نادرست صندوق‌دار را بیرون
        نمی‌کند."""
        rt = identity_runtime()
        ctx, tenant = call.ctx, call.ctx.tenant
        device_id = ctx.principal.device_id
        if ctx.principal.kind != "device" or device_id is None or tenant is None:
            raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"})
        pin = normalize_code(req.pin.get_secret_value())
        async with unit_of_work(call.as_device(device_id), TxMode.READ) as uow:
            seen = await _pin_holder(uow, req.membership_id)
        matches = await rt.hasher.verify(seen.pin_hash if seen is not None else None, pin)
        if seen is None:
            reject()
        token = new_token(SESSION)
        session: SessionIssued | None = None
        async with unit_of_work(call.as_user(seen.user_id, tenant), TxMode.WRITE) as uow:
            holder = await _pin_holder(uow, req.membership_id, lock=True)
            scope = await _scope_of(uow, device_id)
            if holder is None or scope is None:
                reject()
            await current_authorizer().require(uow, "pos.session.open", scope)
            if matches and holder.pin_hash == seen.pin_hash and await _pin_open(uow, holder):
                session = await self._open_shift(uow, call, tenant, holder, device_id, token)
            else:
                await _count_pin_failure(uow, holder, counted=not matches)
                await log_event(
                    uow, "pin_failed", user_id=holder.user_id, device_id=device_id, tenant_id=tenant.tenant_id
                )
        if session is None:
            reject()
        return session

    async def _open_shift(
        self, uow: UnitOfWork, call: AuthCall, tenant: TenantRef, holder: _PinHolder, device_id: UUID, token: str
    ) -> SessionIssued:
        access = await tenant_access(uow, holder.user_id)
        await _write_pin_state(uow, holder, failed_count=0, lock=None)
        row = await insert_session(
            uow,
            {
                "user_id": holder.user_id,
                "token_hash": sha256(token),
                "active_tenant_id": tenant.tenant_id,
                "device_id": device_id,
                "client_kind": "pos",
                "amr": ["device_key", "pin"],
                "idle_timeout_seconds": access.idle_s,
            },
            lifetime=min(timedelta(seconds=access.absolute_s), _SHIFT),
        )
        await log_event(
            uow,
            "pin_succeeded",
            user_id=holder.user_id,
            session_id=row.id,
            device_id=device_id,
            tenant_id=tenant.tenant_id,
        )
        return SessionIssued(
            id=row.id,
            user_id=row.user_id,
            tenant_id=row.active_tenant_id,
            client_kind=row.client_kind,
            access_token=token,
            expires_at=row.absolute_expires_at,
            idle_timeout_seconds=row.idle_timeout_seconds,
            mfa_pending=False,
            mfa_methods=[],
        )


async def _pin_holder(uow: UnitOfWork, membership_id: UUID, *, lock: bool = False) -> _PinHolder | None:
    """عضو فعال با کاربر فعال که PIN دارد. قفل روی ردیف PIN دو حدس هم‌زمان را پشت سر هم می‌کند."""
    m, p = MEMBERSHIP.c, MEMBER_PIN.c
    if lock:
        await uow.session.execute(select(p.id).where(p.membership_id == membership_id).with_for_update())
    stmt = (
        select(
            m.id.label("membership_id"), m.user_id, p.pin_hash, p.failed_count, p.locked_until, func.now().label("now")
        )
        .join_from(MEMBERSHIP, MEMBER_PIN, p.membership_id == m.id)
        .join(APP_USER, APP_USER.c.id == m.user_id)
        .where(
            m.tenant_id == uow.tenant_id,
            m.id == membership_id,
            m.status == "active",
            APP_USER.c.status == "active",
            p.pin_hash != DISABLED_PIN,
        )
    )
    row = (await uow.session.execute(stmt)).mappings().one_or_none()
    return _PinHolder(**row) if row is not None else None


async def _scope_of(uow: UnitOfWork, device_id: UUID) -> ScopeRef | None:
    """شرکت، شعبه و پایانهٔ فروش این دستگاه؛ مجوز `pos.session.open` می‌تواند به یک پایانه محدود باشد."""
    d = DEVICE_TABLE.c
    row = (
        await uow.session.execute(select(d.company_id, d.branch_id).where(d.id == device_id, d.status == "active"))
    ).one_or_none()
    if row is None:
        return None
    terminal_id = await terminal_of(uow, device_id)
    return ScopeRef(company_id=row.company_id, branch_id=row.branch_id, pos_terminal_id=terminal_id)


async def _pin_open(uow: UnitOfWork, holder: _PinHolder) -> bool:
    locked = holder.locked_until is not None and holder.locked_until > holder.now
    return not locked and not pin_needs_full_login(holder.failed_count, await _pin_limit(uow))


async def _pin_limit(uow: UnitOfWork) -> int:
    return int(await setting(uow, "pin_max_failures"))


async def _count_pin_failure(uow: UnitOfWork, holder: _PinHolder, *, counted: bool) -> None:
    """هر دور کامل شکست ۵ دقیقه قفل است و پس از دو دور فقط ورود با رمز (یا PIN تازه) آن را باز می‌کند."""
    if not counted or not await _pin_open(uow, holder):
        return
    failed = holder.failed_count + 1
    lock = PIN_LOCK if failed % await _pin_limit(uow) == 0 else None
    await _write_pin_state(uow, holder, failed_count=failed, lock=lock)


async def _write_pin_state(uow: UnitOfWork, holder: _PinHolder, *, failed_count: int, lock: timedelta | None) -> None:
    await uow.session.execute(
        update(MEMBER_PIN)
        .where(MEMBER_PIN.c.membership_id == holder.membership_id)
        .values(failed_count=failed_count, locked_until=func.now() + lock if lock is not None else None)
    )
