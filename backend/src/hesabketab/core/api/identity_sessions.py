"""از گواهی تا کنشگر (۰۲ §۵.۲): `SessionResolver` درگاه `credential_resolver` هسته را پیاده می‌کند.

دو نگهبان کار حساس هم این‌جاست: `require_recent_mfa` (عامل دوم تازه) و `require_live_actor` (خواندن دوبارهٔ نشست و
عضویت از پایگاه داده، چون کش تا ۳۰ ثانیه از تعلیق یا ابطال فرایند دیگر بی‌خبر است).
"""

from __future__ import annotations

import hmac
from datetime import timedelta
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from uuid import UUID

from sqlalchemy import func, or_, select, update

from hesabketab.core.domain.identity_secrets import (
    DEVICE,
    SESSION,
    SUPPORT,
    sha256,
    split_api_key,
    token_matches,
)
from hesabketab.core.domain.support import SessionState
from hesabketab.core.infra.identity_cache import CREDENTIALS, CredentialCache
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.identity_store import (
    RESOLVE_API_KEY,
    needs_second_factor,
    read_session,
    resolve_token,
    update_session,
)
from hesabketab.core.infra.support import SupportRepository
from hesabketab.core.infra.tables_identity import API_KEY, APP_USER, MEMBERSHIP
from hesabketab.kernel.context import ClientInfo, Impersonation, Principal, RequestContext, TenantRef, TxMode
from hesabketab.kernel.db.fn import call_many
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.credentials import PresentedCredential, RequestContextSeed
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.state import ANONYMOUS
from hesabketab.kernel.time.clock import SystemClock

__all__ = [
    "SessionResolver",
    "actor_id",
    "has_recent_mfa",
    "require_live_actor",
    "require_recent_mfa",
]

_TOUCH_AFTER = timedelta(seconds=60)
_CLOCK = SystemClock()


def has_recent_mfa(ctx: RequestContext, max_age: timedelta = timedelta(minutes=15)) -> bool:
    return ctx.mfa_at is not None and _CLOCK.now() - ctx.mfa_at <= max_age


def require_recent_mfa(ctx: RequestContext, max_age: timedelta = timedelta(minutes=15)) -> None:
    """کنشگر در `max_age` گذشته عامل دوم داده است؛ وگرنه ۴۰۱ «تأیید دوباره» (`POST /auth/mfa/verify`)."""
    if not has_recent_mfa(ctx, max_age):
        raise ProblemError(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED)


def actor_id(uow: UnitOfWork) -> UUID:
    user_id = uow.ctx.principal.user_id
    if user_id is None:
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
    return user_id


async def require_live_actor(uow: UnitOfWork, *, beside: UUID | None = None) -> None:
    """کنشگر همین حالا عضو فعال مستأجر است و نشستش باطل نشده است. برای کارهای حساس، پیش از نخستین نوشتن.

    در تراکنش نوشتنی عضویت او تا COMMIT قفل می‌ماند: تعلیق یا حذف هم‌زمان یا پیش از این کار است و آن را رد می‌کند، یا پس از
    آن است و کلید و دعوت تازه را هم می‌بیند. `beside` عضویتی است که همین تراکنش عوض می‌کند؛ هر دو با ترتیب شناسه قفل
    می‌شوند تا دو مدیر که هم‌زمان یکدیگر را معلق می‌کنند به بن‌بست نرسند.
    """
    ctx = uow.ctx
    user_id = ctx.principal.user_id
    if user_id is None:
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
    m = MEMBERSHIP.c
    who = m.user_id == user_id if beside is None else or_(m.user_id == user_id, m.id == beside)
    stmt = select(m.user_id, m.status).where(m.tenant_id == uow.tenant_id, who).order_by(m.id)
    if uow.writable:
        stmt = stmt.with_for_update(read=True) if beside is None else stmt.with_for_update(key_share=True)
    rows = (await uow.session.execute(stmt)).all()
    member = any(row.user_id == user_id and row.status == "active" for row in rows)
    session = await read_session(uow, ctx.session_id) if ctx.session_id is not None else None
    if not member or (ctx.session_id is not None and session is None):
        CREDENTIALS.drop(user_id)
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)


class SessionResolver:
    """کوکی، توکن Bearer اپ بومی، توکن دستگاه، توکن پشتیبانی و کلید API.

    توکن تحویل، دعوت و بلیت‌ها پیشوند دیگری دارند و این‌جا هرگز پذیرفته نمی‌شوند.
    """

    def __init__(self, cache: CredentialCache = CREDENTIALS) -> None:
        self._cache = cache

    async def resolve(self, presented: PresentedCredential, client: ClientInfo) -> RequestContextSeed | None:
        secret = presented.secret
        key = sha256(secret)
        if (entry := self._cache.get(key)) is not None:
            return entry.seed if _from_allowed(presented.ip, entry.networks) else None
        if presented.kind == "api_key":
            return await self._api_key(presented, key)
        if token_matches(SESSION, secret):
            return await self._session(presented, key)
        if presented.kind == "bearer" and token_matches(DEVICE, secret):
            return await self._device(presented, key)
        if presented.kind == "bearer" and token_matches(SUPPORT, secret):
            return await self._support(presented, key)
        return None

    async def _session(self, presented: PresentedCredential, key: bytes) -> RequestContextSeed | None:
        generation = self._cache.generation
        async with unit_of_work(_context(presented, ANONYMOUS), TxMode.READ) as uow:
            found = await resolve_token(uow, "session", key)
        if found is None or found.user_id is None:
            return None
        user_id, tenant_id = found.user_id, found.tenant_id
        here = presented.tenant if presented.tenant is not None and presented.tenant.tenant_id == tenant_id else None
        mine = _context(presented, Principal("user", user_id), here)
        async with unit_of_work(mine, TxMode.READ) as uow:
            row = await read_session(uow, found.ref_id)
            locale = await uow.session.scalar(select(APP_USER.c.locale).where(APP_USER.c.id == user_id))
            # نشست یک‌عاملی کاربری که عامل دوم لازم دارد مستأجر ندارد؛ فقط /auth و /me برایش باز است
            weak = row is not None and here is not None and not row.strong and await needs_second_factor(uow, user_id)
        if row is None:
            return None
        if row.now - row.last_seen_at >= _TOUCH_AFTER:
            async with unit_of_work(_context(presented, Principal("user", user_id)), TxMode.WRITE) as uow:
                await update_session(uow, row.id, {"last_seen_at": func.now()}, token_hash=key)
        seed = RequestContextSeed(
            principal=Principal("user", user_id, device_id=row.device_id),
            tenant_id=None if weak else tenant_id,
            session_id=row.id,
            mfa_at=row.mfa_at,
            mfa_pending=weak,
            locale=locale,
        )
        if here is not None and not weak:
            left = (found.expires_at - row.now).total_seconds()
            self._cache.put(key, seed, valid_for_s=left, generation=generation)
        return seed

    async def _device(self, presented: PresentedCredential, key: bytes) -> RequestContextSeed | None:
        generation = self._cache.generation
        async with unit_of_work(_context(presented, ANONYMOUS), TxMode.READ) as uow:
            found = await resolve_token(uow, "device", key)
            now = await uow.session.scalar(select(func.now()))
        if found is None or now is None:
            return None
        principal = Principal("device", None, device_id=found.ref_id)
        seed = RequestContextSeed(principal=principal, tenant_id=found.tenant_id)
        self._cache.put(key, seed, valid_for_s=(found.expires_at - now).total_seconds(), generation=generation)
        return seed

    @staticmethod
    async def _support(presented: PresentedCredential, key: bytes) -> RequestContextSeed | None:
        """جلسهٔ پشتیبانی فقط روی میزبان همان کسب‌وکار و هر بار از پایگاه داده: لغو رضایت منتظر کش نمی‌ماند. توکنی که درست
        بوده و جلسه‌اش تمام شده همین را می‌شنود؛ توکن ناشناخته ۴۰۱ معمول است. عامل دوم کارمند عامل دوم مستأجر نیست، پس کار
        بحرانی با این جلسه ممکن نیست."""
        if presented.tenant is None or not identity_runtime().support_access:
            return None
        async with unit_of_work(_context(presented, ANONYMOUS, presented.tenant), TxMode.READ) as uow:
            row = await SupportRepository().session_of(uow, key)
        if row is None:
            return None
        if row["state"] != SessionState.ACTIVE:
            raise ProblemError(ErrorCode.IMPERSONATION_ENDED)
        target = row["target_user_id"]
        return RequestContextSeed(
            principal=ANONYMOUS if target is None else Principal("user", target),
            tenant_id=presented.tenant.tenant_id,
            impersonation=Impersonation(row["id"], row["staff_id"], row["grantee_kind"], row["mode"]),
        )

    async def _api_key(self, presented: PresentedCredential, key: bytes) -> RequestContextSeed | None:
        """راز پس از یافتن ردیف با پیشوند و در زمان ثابت سنجیده می‌شود. کلید فقط روی میزبان مستأجر خودش کار می‌کند."""
        parts = split_api_key(presented.secret)
        if parts is None or presented.tenant is None:
            return None
        generation = self._cache.generation
        async with unit_of_work(_context(presented, ANONYMOUS), TxMode.READ) as uow:
            found = await call_many(uow, RESOLVE_API_KEY, p_prefix=parts[0])
        if not found or found[0].tenant_id != presented.tenant.tenant_id:
            return None
        key_id = found[0].api_key_id
        async with unit_of_work(_context(presented, ANONYMOUS, presented.tenant), TxMode.READ) as uow:
            stmt = select(API_KEY, APP_USER.c.kind, APP_USER.c.locale, func.now().label("now")).join_from(
                API_KEY, APP_USER, APP_USER.c.id == API_KEY.c.user_id
            )
            row = (await uow.session.execute(stmt.where(API_KEY.c.id == key_id))).mappings().one_or_none()
        if row is None or not hmac.compare_digest(row["secret_hash"], sha256(parts[1])):
            return None
        networks = tuple(ip_network(str(network)) for network in row["allowed_cidrs"] or ())
        if not _from_allowed(presented.ip, networks):
            return None
        stale = row["last_used_at"] is None or row["now"] - row["last_used_at"] >= _TOUCH_AFTER
        if stale and presented.tenant.status.writable:
            await self._touch_key(presented, presented.tenant, key_id)
        seed = RequestContextSeed(
            principal=Principal("service" if row["kind"] == "service" else "user", row["user_id"], api_key_id=key_id),
            tenant_id=presented.tenant.tenant_id,
            api_key_permissions=frozenset(row["permissions"]) if row["permissions"] is not None else None,
            locale=row["locale"],
        )
        left = (row["expires_at"] - row["now"]).total_seconds()
        self._cache.put(key, seed, valid_for_s=left, generation=generation, networks=networks)
        return seed

    @staticmethod
    async def _touch_key(presented: PresentedCredential, tenant: TenantRef, key_id: UUID) -> None:
        async with unit_of_work(_context(presented, ANONYMOUS, tenant), TxMode.WRITE) as uow:
            stale = or_(API_KEY.c.last_used_at.is_(None), API_KEY.c.last_used_at < func.now() - _TOUCH_AFTER)
            await uow.session.execute(
                update(API_KEY).where(API_KEY.c.id == key_id, stale).values(last_used_at=func.now())
            )


def _context(presented: PresentedCredential, principal: Principal, tenant: TenantRef | None = None) -> RequestContext:
    return RequestContext(
        request_id="credential", tenant=tenant, principal=principal, ip=presented.ip, user_agent=presented.user_agent
    )


def _from_allowed(ip: str | None, networks: tuple[IPv4Network | IPv6Network, ...]) -> bool:
    if not networks:
        return True
    if ip is None:
        return False
    address = ip_address(ip)
    return any(address in network for network in networks)
