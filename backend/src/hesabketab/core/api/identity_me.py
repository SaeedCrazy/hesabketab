"""حساب خود کاربر (۰۲ §۶، `/me`): نمایه، کسب‌وکارها، نشست‌ها و رخدادهای امنیتی.

همه در تراکنشی بی مستأجر و با هویت خود کاربر: RLS فقط ردیف‌های او را نشان می‌دهد و ویرایش نمایه در کسب‌وکار فقط‌خواندنی هم
کار می‌کند.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import Select, func, select

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.identity_auth_dto import AuthCall
from hesabketab.core.api.identity_auth_steps import AuthSteps, allowed_factors, own_session, own_user
from hesabketab.core.domain.identity_names import DisplayName
from hesabketab.core.domain.identity_policy import SecondFactor
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.identity_store import (
    Account,
    SessionRow,
    TenantAccess,
    live_sessions,
    read_account,
    read_session,
    tenant_access,
)
from hesabketab.core.infra.tables_identity import APP_USER, AUTH_EVENT, HOST_TENANT, LOGIN_IDENTIFIER, MEMBERSHIP
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "MeOut",
    "MePatch",
    "MeService",
    "MySession",
    "MyTenant",
    "SecurityEvent",
    "SecurityEventOut",
    "SessionState",
    "TenantState",
]

Locale = Literal["fa-IR", "en-US"]
_PERSONAL = "Null for a point-of-sale PIN session and an API key: neither sees the personal account."


SecurityEvent = Literal[
    "login_succeeded",
    "login_failed",
    "mfa_succeeded",
    "mfa_failed",
    "pin_succeeded",
    "pin_failed",
    "password_changed",
    "password_reset",
    "totp_enabled",
    "totp_disabled",
    "recovery_used",
    "recovery_codes_replaced",
    "session_revoked",
    "all_sessions_revoked",
    "refresh_reuse_detected",
    "account_locked",
    "tenant_selected",
    "otp_sent",
]


class SessionState(Dto):
    id: UUID
    client_kind: str
    expires_at: datetime
    idle_timeout_seconds: int
    mfa_at: datetime | None
    mfa_pending: bool = Field(description="Give a second factor first; the workspace stays closed until then.")
    mfa_methods: list[SecondFactor]


class TenantState(Dto):
    id: UUID
    slug: str
    display_name: str
    status: str
    membership_id: UUID
    is_owner: bool


class MeOut(Dto):
    id: UUID
    kind: Literal["human", "service"]
    display_name: str
    locale: Locale
    phone: str | None = Field(description=_PERSONAL)
    email: str | None = Field(description=_PERSONAL)
    has_password: bool | None = Field(description=_PERSONAL)
    totp_enabled: bool | None = Field(description=_PERSONAL)
    recovery_codes: bool | None = Field(description=f"At least one unused recovery code is left. {_PERSONAL}")
    tenant: TenantState | None = Field(description="This workspace; null when you are not an active member of it.")
    session: SessionState | None = Field(description="Null for an API key.")
    row_version: int


class MePatch(Dto):
    display_name: DisplayName | None = None
    locale: Locale | None = None


class MyTenant(Dto):
    id: UUID
    slug: str
    display_name: str
    status: str
    is_owner: bool
    host: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> MyTenant:
        domain = identity_runtime().app_domain
        return cls(**row, host=f"{row['slug']}.{domain}" if domain else None)


class MySession(Dto):
    id: UUID
    client_kind: str
    ip: str | None
    user_agent: str | None
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    current: bool


class SecurityEventOut(Dto):
    id: UUID
    occurred_at: datetime
    event: SecurityEvent
    tenant_id: UUID | None
    session_id: UUID | None
    ip: str | None
    user_agent: str | None


class MeService(AuthSteps):
    async def get(self, call: AuthCall) -> MeOut:
        """کاربر واردشده یا کلید API. نشست نیمه‌کاره هم پاسخ می‌گیرد تا برنامه بداند چه عاملی بخواهد. نشست PIN و کلید API
        شماره، ایمیل و وضعیت عامل‌های ورود را نمی‌بینند."""
        ctx = call.ctx
        user_id = ctx.principal.user_id
        if user_id is None or ctx.principal.kind not in {"user", "service"}:
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        async with unit_of_work(call.as_user(user_id, call.host), TxMode.READ) as uow:
            u = APP_USER.c
            columns = (u.id, u.kind, u.display_name, u.locale, u.row_version)
            user = (await uow.session.execute(select(*columns).where(u.id == user_id))).mappings().one_or_none()
            account = await read_account(uow, user_id)
            access = await tenant_access(uow, user_id)
            session = await read_session(uow, ctx.session_id) if ctx.session_id is not None else None
            tenant = await _tenant_state(uow, access.membership_id) if access.membership_id is not None else None
            email = await uow.session.scalar(_verified_email(user_id))
        if user is None or (ctx.session_id is not None and session is None):
            raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
        mine = account if session is not None and session.device_id is None else None
        return MeOut(
            **user,
            phone=mine.phone if mine is not None else None,
            email=email if mine is not None else None,
            has_password=mine.password_hash is not None if mine is not None else None,
            totp_enabled=mine.totp_enabled if mine is not None else None,
            recovery_codes=mine.has_recovery_codes if mine is not None else None,
            tenant=tenant,
            session=_session_state(account, access, session) if session is not None and account is not None else None,
        )

    async def update(self, call: AuthCall, cmd: MePatch, *, expected_version: int | None) -> MeOut:
        user_id = own_user(call)
        values = cmd.model_dump(exclude_none=True)
        if values:
            async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
                await own_session(uow, call, personal=True)
                await update_versioned(uow, APP_USER, id=user_id, expected_version=expected_version, values=values)
            CREDENTIALS.drop(user_id)  # زبان پیام‌ها در کش نشست است
        return await self.get(call)

    def tenants(self, user_id: UUID) -> Select[Any]:
        t, m = HOST_TENANT.c, MEMBERSHIP.c
        return (
            select(t.id, t.slug, t.display_name, t.status, m.is_owner)
            .join_from(HOST_TENANT, MEMBERSHIP, m.tenant_id == t.id)
            .where(m.user_id == user_id, m.status == "active")
        )

    def sessions(self, user_id: UUID) -> Select[Any]:
        return live_sessions(user_id)

    def security_events(self, user_id: UUID) -> Select[Any]:
        e = AUTH_EVENT.c
        shown = (e.id, e.occurred_at, e.event, e.context_tenant_id.label("tenant_id"), e.session_id)
        return select(*shown, func.host(e.ip).label("ip"), e.user_agent).where(e.user_id == user_id)

    async def end_other(self, call: AuthCall, session_id: UUID) -> None:
        """یکی از نشست‌های خودم را می‌بندد. نشست PIN صندوق به نشست‌های دیگر صاحبش دست نمی‌زند."""
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            await own_session(uow, call, personal=True)
            ended = await self.end_session(uow, session_id, reason="ended_by_user", tenant_id=call.host.tenant_id)
        if not ended:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        CREDENTIALS.drop(session_id)


def _verified_email(user_id: UUID) -> Select[Any]:
    i = LOGIN_IDENTIFIER.c
    stmt = select(i.value).where(i.user_id == user_id, i.kind == "email", i.verified_at.is_not(None))
    return stmt.order_by(i.is_primary.desc(), i.created_at).limit(1)


async def _tenant_state(uow: UnitOfWork, membership_id: UUID) -> TenantState:
    t, m = HOST_TENANT.c, MEMBERSHIP.c
    stmt = (
        select(t.id, t.slug, t.display_name, t.status, m.id.label("membership_id"), m.is_owner)
        .join_from(HOST_TENANT, MEMBERSHIP, m.tenant_id == t.id)
        .where(m.id == membership_id)
    )
    return TenantState(**(await uow.session.execute(stmt)).mappings().one())


def _session_state(account: Account, access: TenantAccess, row: SessionRow) -> SessionState:
    required = account.mfa_required or (row.active_tenant_id is not None and access.mfa_required)
    pending = required and not row.strong
    return SessionState(
        id=row.id,
        client_kind=row.client_kind,
        expires_at=row.absolute_expires_at,
        idle_timeout_seconds=row.idle_timeout_seconds,
        mfa_at=row.mfa_at,
        mfa_pending=pending,
        mfa_methods=allowed_factors(account, row.amr, step_up=True),
    )
