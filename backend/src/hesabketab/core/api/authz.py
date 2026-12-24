"""مجوزسنج واقعی (۰۲ §۵.۳، D-08؛ ADR 0016): پیاده‌سازی درگاه `authorizer` هسته.

پیش‌فرض منع است. مجوز ناشناخته، کنشگر بی کاربر (دستگاه، سیستم) و عضو غیرفعال چیزی ندارند. رد شدن مجوز حساس یا بحرانی یک
ردیف ممیزی با نتیجهٔ `denied` می‌سازد.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Final, NoReturn
from uuid import UUID

from sqlalchemy import Select

from hesabketab.core.api.identity_sessions import (
    actor_id,
    has_recent_mfa,
    require_live_actor,
    require_recent_mfa,
)
from hesabketab.core.domain.authz import Caller, EffectivePermissions, Grant
from hesabketab.core.infra.authz import ScopeColumns, in_scope, load_catalog, load_grants, template_permissions
from hesabketab.core.infra.authz_roles import lock_authz
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "AuthzService",
    "EffectivePermissions",
    "ScopeColumns",
    "ScopedQuery",
    "begin_access_change",
    "critical_actor",
]

_MEMO: Final = "hk_authz"
SUPPORT_TEMPLATE: Final = "support_readonly"  # جلسهٔ پشتیبانی که به‌جای هیچ عضوی نیست


@dataclass(frozen=True, slots=True)
class _Memo:
    effective: EffectivePermissions
    fresh: bool


def _caller(ctx: RequestContext) -> Caller:
    """کلید API عامل دوم ندارد و مجوز بحرانی را فقط وقتی می‌گیرد که کاتالوگ آن را برای حساب سرویس باز کرده باشد."""
    by_key = ctx.principal.api_key_id is not None
    return Caller(
        api_key=ctx.api_key_permissions,
        service=by_key or ctx.principal.kind == "service",
        support=ctx.impersonation.mode if ctx.impersonation else None,
        stepped_up=by_key or has_recent_mfa(ctx),
    )


async def _grants(uow: UnitOfWork, *, fresh: bool) -> tuple[Grant, ...]:
    ctx = uow.ctx
    if ctx.tenant is None or ctx.principal.kind == "device":  # توکن دستگاه گواهی شخص نیست
        return ()
    if ctx.principal.user_id is not None:
        return await load_grants(uow, ctx.principal.user_id, fresh=fresh)
    if ctx.impersonation is not None:
        return (Grant(permissions=await template_permissions(uow, SUPPORT_TEMPLATE)),)
    return ()


class AuthzService:
    """پیاده‌سازی `kernel.http.authorizer.Authorizer`. حالت ندارد: مجوز مؤثر هر تراکنش یک بار ساخته و همان‌جا نگه داشته
    می‌شود."""

    async def effective(self, uow: UnitOfWork, *, fresh: bool = False) -> EffectivePermissions:
        """`fresh`: مجوز نقش‌ها هم از پایگاه داده خوانده می‌شود، نه از کش."""
        memo: _Memo | None = uow.session.info.get(_MEMO)
        if memo is not None and (memo.fresh or not fresh):
            return memo.effective
        found = EffectivePermissions(
            tenant_id=uow.ctx.tenant.tenant_id if uow.ctx.tenant else None,
            user_id=uow.ctx.principal.user_id,
            grants=await _grants(uow, fresh=fresh),
            catalog=await load_catalog(uow),
            caller=_caller(uow.ctx),
        )
        uow.session.info[_MEMO] = _Memo(found, fresh)
        return found

    @staticmethod
    def forget(uow: UnitOfWork) -> None:
        """پس از گرفتن قفل یا نوشتن نقش: تراکنش مجوزها را از نو می‌خواند."""
        uow.session.info.pop(_MEMO, None)

    async def holds(self, uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> bool:
        effective = await self._for(uow, permission)
        return effective.holds(permission) if scope is None else effective.allows(permission, scope)

    async def require(self, uow: UnitOfWork, permission: str, scope: ScopeRef) -> None:
        effective = await self._for(uow, permission)
        if not effective.allows(permission, scope):
            await self._refuse(uow, effective, permission, scope)
        self._step_up(uow, effective, permission)

    async def require_all(self, uow: UnitOfWork, permissions: Collection[str], scope: ScopeRef) -> None:
        for permission in permissions:
            await self.require(uow, permission, scope)

    async def scope_filter(self, uow: UnitOfWork, permission: str) -> ScopeFilter:
        effective = await self._for(uow, permission)
        found = effective.scope_filter(permission)
        if found is None:
            await self._refuse(uow, effective, permission, ScopeRef())
        self._step_up(uow, effective, permission)
        return found

    def mask(
        self, perms: EffectivePermissions, resource: str, data: Mapping[str, Any], scope: ScopeRef | None = None
    ) -> dict[str, Any]:
        """`data` بی فیلدهایی که کنشگر نباید ببیند. `scope` همان شیء است؛ بی آن، مجوز محدود به یک شرکت بس نیست."""
        return perms.mask(resource, data, scope)

    async def require_fields(
        self, uow: UnitOfWork, resource: str, fields: Collection[str], scope: ScopeRef | None = None
    ) -> None:
        """کنشگر اجازهٔ نوشتن همهٔ این فیلدهای محافظت‌شده را دارد. مجوز فیلد هم مجوز است: رد شدنش در ممیزی می‌ماند و مجوز
        بحرانی از پایگاه داده خوانده می‌شود و عامل دوم تازه می‌خواهد."""
        for field, permission in (await load_catalog(uow)).needed_to_write(resource, fields).items():
            try:
                await self.require(uow, permission, scope or ScopeRef())
            except ProblemError as exc:
                if exc.code is not ErrorCode.AUTH_FORBIDDEN:
                    raise
                raise ProblemError(ErrorCode.FIELD_WRITE_DENIED, params={"field": field}) from exc

    async def _for(self, uow: UnitOfWork, permission: str) -> EffectivePermissions:
        """مجوز `critical` همیشه از پایگاه داده خوانده می‌شود، نه از کش نقش‌ها."""
        definition = (await load_catalog(uow)).permissions.get(permission)
        return await self.effective(uow, fresh=definition is not None and definition.risk == "critical")

    @staticmethod
    async def _refuse(uow: UnitOfWork, effective: EffectivePermissions, permission: str, scope: ScopeRef) -> NoReturn:
        """کسی که هیچ نقشی ندارد شاید در فرایند دیگری همین حالا کنار گذاشته شده و گواهی‌اش هنوز در کش این فرایند است؛
        او ۴۰۱ می‌گیرد و کش پاک می‌شود (INV-IAM-16)."""
        definition = effective.catalog.permissions.get(permission)
        if definition is None or definition.risk != "normal":
            uow.record_audit(
                AuditEntry(action=permission, outcome="denied", company_id=scope.company_id, branch_id=scope.branch_id)
            )
        ctx = uow.ctx
        if not effective.grants and ctx.tenant and ctx.principal.user_id is not None and ctx.impersonation is None:
            await require_live_actor(uow)
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)

    @staticmethod
    def _step_up(uow: UnitOfWork, effective: EffectivePermissions, permission: str) -> None:
        if effective.needs_step_up(permission, writing=uow.mode is TxMode.WRITE):
            raise ProblemError(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED)


class ScopedQuery:
    """تنها راه فهرست گرفتن از دادهٔ دارای دامنه (INV-AUTHZ-05).

    ```python
    DEVICES = ScopedQuery("core.device.manage", ScopeColumns(company_id=_D.company_id, branch_id=_D.branch_id))
    stmt = await DEVICES.apply(uow, select(...))
    ```
    """

    def __init__(self, permission: str, columns: ScopeColumns) -> None:
        self.permission = permission
        self.columns = columns

    async def apply[S: Select[Any]](self, uow: UnitOfWork, stmt: S) -> S:
        """ردیف‌هایی که کنشگر با `permission` می‌بیند. کسی که مجوز را هیچ‌جا ندارد ۴۰۳ می‌گیرد، نه فهرست خالی."""
        return stmt.where(in_scope(await current_authorizer().scope_filter(uow, self.permission), self.columns))


async def critical_actor(uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> UUID:
    """آغاز کار بحرانی دیگری که دسترسی کسی را عوض نمی‌کند. شناسهٔ کنشگر برمی‌گردد.

    مسیر HTTP مجوز را پیش از قفل‌ها خوانده است. اگر این درخواست پشت قفل مانده و در این میان نقش کنشگر گرفته شده باشد، آن
    خوانده کهنه است؛ پس عضویت قفل و مجوز از نو خوانده می‌شود. قفل ردیف خود کار را پیش از این بگیرید.
    """
    require_recent_mfa(uow.ctx)
    await require_live_actor(uow)
    AuthzService.forget(uow)
    await current_authorizer().require(uow, permission, scope or ScopeRef())
    return actor_id(uow)


async def begin_access_change(uow: UnitOfWork, permission: str | None, *, beside: UUID | None = None) -> UUID:
    """آغاز هر کاری که دسترسی کسی را عوض می‌کند، پیش از نخستین خواندن. شناسهٔ کنشگر برمی‌گردد.

    کنشگر عامل دوم تازه می‌خواهد. نخست قفل کسب‌وکار، سپس عضویت کنشگر (و `beside`)، و پس از آن مجوزش از نو خوانده می‌شود:
    اگر درخواست هم‌زمانی همین حالا دسترسی او را گرفته باشد، این یکی رد می‌شود.
    """
    require_recent_mfa(uow.ctx)
    await lock_authz(uow)
    await require_live_actor(uow, beside=beside)
    AuthzService.forget(uow)
    if permission is not None:
        await current_authorizer().require(uow, permission, ScopeRef())
    return actor_id(uow)
