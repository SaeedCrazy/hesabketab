"""رضایت پشتیبانی و ورود پشتیبان با آن (۰۲ D-10 و §۵.۵، تصمیم مالک D4-2؛ INV-IMP-01 تا 05).

مدیر کسب‌وکار رضایت می‌دهد و هر وقت بخواهد پس می‌گیرد. جلسه را فقط ادعای امضاشدهٔ صفحهٔ کنترل باز می‌کند، از راه شنوندهٔ
داخلی. پنجرهٔ رضایت، سقف مدت، تأییدکنندهٔ دوم حالت نوشتنی و وضعیت مستأجر را پایگاه داده می‌سنجد؛ این سرویس امضا، گیرندهٔ
ادعا و سقف طرح را.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

import structlog
from pydantic import Field, StrictInt
from sqlalchemy import Select

from hesabketab.contracts.control.v1 import SupportAssertion, SupportPolicy, TenantDesiredState
from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import (
    ImpersonationEnded,
    ImpersonationStarted,
    SupportAccessGranted,
    SupportAccessRevoked,
)
from hesabketab.core.api.authz import critical_actor
from hesabketab.core.api.settings import SettingKey, SettingsService
from hesabketab.core.domain.identity_secrets import SUPPORT, new_token, sha256
from hesabketab.core.domain.support import (
    AccessMode,
    EndReason,
    GranteeKind,
    GrantState,
    SessionState,
    allowed_hours,
)
from hesabketab.core.domain.tenancy_names import has_visible_text
from hesabketab.core.infra.support import SupportRepository
from hesabketab.core.infra.support_assertion import SupportAssertions
from hesabketab.core.infra.tenancy import StateRepository
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, current_db_router
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.signing import UntrustedDocumentError

__all__ = [
    "ImpersonationSessionOut",
    "SupportAccessService",
    "SupportGrantIn",
    "SupportGrantOut",
    "SupportSessionStarted",
]

log = structlog.get_logger(__name__)
_GRANT_PERMISSION = "core.support_access.grant"
_LONGEST_GRANT = SettingKey.integer("core.security.support_grant_max_h")


class SupportGrantIn(Dto):
    """رضایت از همین لحظه آغاز می‌شود. پس از ثبت فقط می‌توان آن را پس گرفت."""

    access_mode: AccessMode = "read_only"
    grantee_kind: GranteeKind = "platform_support"
    valid_hours: Annotated[StrictInt, Field(ge=1, le=168)] = Field(description="How long the consent stays open.")
    max_session_minutes: Annotated[StrictInt, Field(ge=5, le=480)] = 60
    reason: str | None = Field(default=None, max_length=500)
    ticket_ref: str | None = Field(default=None, max_length=80)


class SupportGrantOut(Dto):
    id: UUID
    state: GrantState
    grantee_kind: GranteeKind
    access_mode: AccessMode
    reason: str | None
    ticket_ref: str | None
    max_session_minutes: int
    granted_by: UUID
    starts_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    revoked_by: UUID | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class ImpersonationSessionOut(Dto):
    """یک ورود پشتیبانی، برای خود کسب‌وکار: چه کسی، چرا، به‌جای که و تا کی."""

    id: UUID
    grant_id: UUID
    state: SessionState
    grantee_kind: GranteeKind
    staff_id: UUID
    staff_display_name: str
    reason: str
    ticket_ref: str
    mode: AccessMode
    write_approver_staff_id: UUID | None
    target_user_id: UUID | None
    started_at: datetime
    expires_at: datetime
    ended_at: datetime | None
    end_reason: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class SupportSessionStarted(Dto):
    """`token` فقط همین یک بار دیده می‌شود؛ پایگاه داده hash آن را دارد."""

    session_id: UUID
    token: str = Field(repr=False)
    mode: AccessMode
    expires_at: datetime


class SupportAccessService:
    def __init__(
        self, assertions: SupportAssertions | None = None, repository: SupportRepository | None = None
    ) -> None:
        self._assertions = assertions
        self._rows = repository or SupportRepository()

    # ------------------------------------------------------------ رضایت

    def grants(self, uow: UnitOfWork) -> Select[Any]:
        return self._rows.grants(uow)

    def sessions(self, uow: UnitOfWork) -> Select[Any]:
        """همهٔ ورودها، تمام‌شده هم: کسب‌وکار می‌بیند چه کسی کی آمده بود (D4-2)."""
        return self._rows.sessions(uow)

    async def grant(self, uow: UnitOfWork, cmd: SupportGrantIn) -> SupportGrantOut:
        by = await critical_actor(uow, _GRANT_PERMISSION)
        policy = await _policy(uow)
        if cmd.grantee_kind not in policy.grantee_kinds:
            raise ProblemError(ErrorCode.SUPPORT_ACCESS_GRANTEE_UNAVAILABLE)
        most = allowed_hours(await SettingsService().get(uow, _LONGEST_GRANT), policy.max_grant_hours)
        if cmd.valid_hours > most:
            code = ErrorCode.SUPPORT_ACCESS_TOO_LONG
            raise ProblemError(code, params={"max": most}, errors=[FieldError(pointer="/valid_hours", code=code)])
        values = {
            "id": uuid7(),
            "granted_by": by,
            "grantee_kind": cmd.grantee_kind,
            "access_mode": cmd.access_mode,
            "max_session_minutes": cmd.max_session_minutes,
            "reason": _text(cmd.reason),
            "ticket_ref": _text(cmd.ticket_ref),
        }
        row = await self._rows.add_grant(uow, values, hours=cmd.valid_hours)
        details = {"access_mode": cmd.access_mode, "grantee_kind": cmd.grantee_kind, "expires_at": row["expires_at"]}
        self._audit(uow, _GRANT_PERMISSION, row, details | {"max_session_minutes": cmd.max_session_minutes})
        uow.record_event(SupportAccessGranted(**_consent(row)), **_about("grant", row))
        return SupportGrantOut.from_row(row)

    async def revoke(self, uow: UnitOfWork, grant_id: UUID) -> SupportGrantOut:
        """جلسه‌های باز همین رضایت در همین تراکنش تمام می‌شوند (INV-IMP-04). پس گرفتن دوباره بی‌اثر است."""
        row = await self._rows.grant(uow, grant_id, lock=True)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        by = await critical_actor(uow, _GRANT_PERMISSION)
        if row["revoked_at"] is not None:
            return SupportGrantOut.from_row(row)
        row = await self._rows.revoke(uow, grant_id, by)
        closed = await self._rows.ended_by_revocation(uow, grant_id)
        self._audit(uow, "core.support_access.revoke", row, {"ended_sessions": [str(s["id"]) for s in closed]})
        uow.record_event(SupportAccessRevoked(**_consent(row)), **_about("grant", row))
        for session in closed:
            _ended(uow, session)
        return SupportGrantOut.from_row(row)

    # ------------------------------------------------------------ جلسه

    async def start_session(self, uow: UnitOfWork, assertion: str) -> SupportSessionStarted:
        """تنها راه ساختن جلسه. دلیل رد ادعا فقط در لاگ است؛ صفحهٔ کنترل همان «پذیرفته نشد» را می‌گیرد."""
        if self._assertions is None:
            raise ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": "support_assertions"})
        cell = current_db_router().cell_id
        try:
            claims = self._assertions.open(assertion, tenant_id=uow.tenant_id, cell_id=cell)
        except UntrustedDocumentError as exc:
            log.warning("support_assertion_refused", reason=exc.reason.value, tenant_id=str(uow.tenant_id))
            raise ProblemError(ErrorCode.IMPERSONATION_INVALID) from exc
        if (reason := await self._refusal(uow, claims)) is not None:
            log.warning("support_assertion_refused", reason=reason, tenant_id=str(uow.tenant_id))
            raise ProblemError(ErrorCode.IMPERSONATION_INVALID)
        token = new_token(SUPPORT)
        values = {
            "id": uuid7(),
            "grant_id": claims.grant_id,
            "grantee_kind": claims.grantee_kind,
            "staff_id": claims.staff_id,
            "staff_display_name": claims.staff_name,
            "assertion_jti": str(claims.jti),
            "token_hash": sha256(token),
            "reason": claims.reason,
            "ticket_ref": claims.ticket_ref,
            "mode": claims.mode,
            "write_approver_staff_id": claims.write_approver_staff_id,
            "target_user_id": claims.target_user_id,
        }
        row = await self._rows.add_session(uow, values, minutes=claims.max_minutes)
        if row is None:
            log.warning("support_assertion_refused", reason="replayed", tenant_id=str(uow.tenant_id))
            raise ProblemError(ErrorCode.IMPERSONATION_INVALID)
        uow.record_event(ImpersonationStarted(**_visit(row, row["reason"])), **_about("session", row))
        return SupportSessionStarted(session_id=row["id"], token=token, mode=row["mode"], expires_at=row["expires_at"])

    async def _refusal(self, uow: UnitOfWork, claims: SupportAssertion) -> str | None:
        """آنچه امضا نمی‌گوید: عضو بودن کاربر هدف، و طرح امروز مشتری. طرح شاید پس از رضایت سخت‌گیرتر شده باشد؛ رضایت
        قدیمی راه دور زدن آن نیست."""
        if claims.target_user_id is not None and not await self._rows.is_member(uow, claims.target_user_id):
            return "target_not_a_member"
        policy = await _policy(uow)
        kinds, hours = policy.grantee_kinds, policy.max_grant_hours
        beyond = await self._rows.beyond(uow, claims.grant_id, kinds=kinds, hours=hours, minutes=claims.max_minutes)
        return "consent_beyond_plan" if beyond else None

    async def end_session(
        self, uow: UnitOfWork, session_id: UUID, reason: Literal[EndReason.STAFF_ENDED, EndReason.EXPIRED]
    ) -> None:
        """پایان جلسه؛ جلسهٔ تمام‌شده یا (برای `expired`) جلسه‌ای که هنوز مهلت دارد عوض نمی‌شود."""
        row = await self._rows.end(uow, session_id, reason)
        if row is not None:
            _ended(uow, row)
        elif await self._rows.session(uow, session_id) is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)

    async def session_ends_at(self, uow: UnitOfWork, session_id: UUID) -> datetime | None:
        """پایان مهلت جلسهٔ باز؛ برای کاری که پایان آن را ثبت می‌کند."""
        row = await self._rows.session(uow, session_id)
        return row["expires_at"] if row is not None and row["ended_at"] is None else None

    @staticmethod
    def _audit(uow: UnitOfWork, action: str, row: Mapping[Any, Any], details: Mapping[str, Any]) -> None:
        uow.record_audit(
            AuditEntry(
                action=action,
                resource_type="core.support_access_grant",
                resource_id=row["id"],
                reason=row["reason"],
                details=details,
            )
        )


async def _policy(uow: UnitOfWork) -> SupportPolicy:
    """آنچه طرح مشتری اجازه می‌دهد، از سند امضاشده‌ای که اعمال شده است؛ بی سند (dev) پیش‌فرض قرارداد."""
    stored = await StateRepository().current(uow)
    return SupportPolicy() if stored is None else TenantDesiredState.model_validate_json(stored.document).support


def _text(value: str | None) -> str | None:
    """متنی که چیزی در آن دیده نمی‌شود همان نبود متن است."""
    return value.strip() if value is not None and has_visible_text(value) else None


def _about(kind: Literal["grant", "session"], row: Mapping[Any, Any]) -> dict[str, Any]:
    name = "core.support_access_grant" if kind == "grant" else "core.impersonation_session"
    return {"aggregate_type": name, "aggregate_id": row["id"]}


def _consent(row: Mapping[Any, Any]) -> dict[str, Any]:
    names = SupportAccessGranted.model_fields.keys() - {"grant_id"}
    return {"grant_id": row["id"], **{name: row[name] for name in names}}


def _visit(row: Mapping[Any, Any], reason: str) -> dict[str, Any]:
    return {
        "session_id": row["id"],
        "grant_id": row["grant_id"],
        "staff_id": row["staff_id"],
        "mode": row["mode"],
        "reason": reason,
    }


def _ended(uow: UnitOfWork, row: Mapping[Any, Any]) -> None:
    uow.record_event(ImpersonationEnded(**_visit(row, row["end_reason"])), **_about("session", row))
