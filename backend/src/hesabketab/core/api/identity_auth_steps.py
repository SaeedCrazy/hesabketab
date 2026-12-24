"""گام‌های مشترک سرویس‌های `/auth`: خواندن وضعیت، شمردن شکست، مصرف کد و صدور یا چرخش نشست (۰۲ §۵.۲).

سرویس‌های هویت تراکنش‌های کوتاه خودشان را باز می‌کنند، چون شکست هم باید بماند: شمارنده و رخداد امنیتی COMMIT می‌شوند و سپس
پاسخ ۴۰۱ می‌رود. جدول‌های هویت مستأجر ندارند؛ پس ورود در کسب‌وکار فقط‌خواندنی هم کار می‌کند. کارهای کند (Argon2، نگهدارندهٔ
کلید) بیرون از هر تراکنش و قفلی است.
"""

from __future__ import annotations

import secrets
from collections.abc import Collection, Mapping
from datetime import timedelta
from typing import Any, NoReturn
from uuid import UUID, uuid4

from sqlalchemy import func

from hesabketab.core.api.identity_auth_dto import (
    AuthCall,
    LoginResult,
    SessionIssued,
)
from hesabketab.core.domain.identity_login import LoginId, normalize_code
from hesabketab.core.domain.identity_policy import (
    OTP_FAILURES_PER_HOUR,
    Factor,
    SecondFactor,
    lock_after,
    second_factors,
    step_up_factors,
)
from hesabketab.core.domain.identity_secrets import (
    SESSION,
    new_token,
    sha256,
)
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_runtime import IdentityRuntime, identity_runtime
from hesabketab.core.infra.identity_store import (
    Account,
    FactorFailures,
    SessionRow,
    TenantAccess,
    close_challenge,
    count_failure,
    factor_failures,
    insert_session,
    lock_challenge,
    log_event,
    read_account,
    read_session,
    recent_otp_failures,
    reset_failures,
    resolve_login,
    revoke_handoffs_of,
    revoke_sessions,
    tenant_access,
    update_session,
)
from hesabketab.kernel.context import TenantRef, TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.keys import KeyPurpose, SealAad, SealedBlob

__all__ = [
    "CHALLENGE_PURPOSE",
    "FRESH",
    "MFA_TICKET",
    "OTP_TICKET",
    "PASSWORD_TICKET",
    "TICKET_TTL",
    "AuthSteps",
    "allowed_factors",
    "is_fresh",
    "own_session",
    "own_user",
    "reject",
    "same_password",
    "totp_place",
]

MFA_TICKET = "mfa"
PASSWORD_TICKET = "password"  # noqa: S105 — نام نوع بلیت است، نه راز
OTP_TICKET = "otp"
TICKET_TTL = timedelta(minutes=5)
FRESH = timedelta(minutes=15)  # عامل یا ورودی که «تازه» به شمار می‌آید
_CLIENT_KINDS = frozenset({"web", "pwa", "windows", "android", "pos", "cli"})
# کاری که کد برای آن است ← `core.otp_challenge.purpose`
CHALLENGE_PURPOSE = {
    "login": "login",
    "password_reset": "password_reset",
    "mfa": "step_up",
    "invitation": "verify_phone",
}


class AuthSteps:
    async def _find_user(self, call: AuthCall, login: LoginId | None) -> UUID | None:
        async with unit_of_work(call.anonymous(), TxMode.READ) as uow:
            return await resolve_login(uow, login)

    async def _snapshot(self, call: AuthCall, user_id: UUID) -> tuple[Account | None, TenantAccess]:
        """وضعیت کاربر و عضویتش در مستأجر میزبان، بی قفل؛ آنچه تصمیم به آن وابسته است پس از قفل دوباره خوانده می‌شود."""
        async with unit_of_work(call.as_user(user_id, call.host), TxMode.READ) as uow:
            return await read_account(uow, user_id), await tenant_access(uow, user_id)

    async def _known(self, call: AuthCall, user_id: UUID) -> tuple[Account, TenantAccess]:
        account, access = await self._snapshot(call, user_id)
        if account is None:
            raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
        return account, access

    def _ticket(self, kind: str, sealed: str, call: AuthCall) -> dict[str, Any] | None:
        """بلیت همین میزبان. بلیتی که روی میزبان کسب‌وکار دیگری صادر شده این‌جا بی‌اثر است."""
        rt = identity_runtime()
        ticket = rt.secrets.open_ticket(kind, sealed, rt.clock.now())
        return ticket if ticket is not None and ticket["h"] == str(call.host.tenant_id) else None

    async def _refuse(
        self,
        uow: UnitOfWork,
        call: AuthCall,
        user_id: UUID,
        account: Account | None,
        *,
        counted: bool,
        hint: bytes,
    ) -> None:
        """شمارنده و رخداد ورود ناموفق با رمز. حساب قفل‌شده دیگر نمی‌شمارد، وگرنه مهاجم قفل را بی‌پایان می‌کرد. همهٔ حالت‌ها
        همان دو دستور را اجرا می‌کنند."""
        failed = account.failed_count if account is not None else 0
        locked = account is not None and account.locked
        lock = None
        if counted and not locked:
            failed += 1
            lock = lock_after(failed)
        await count_failure(uow, user_id, failed_count=failed, lock=lock)
        await log_event(
            uow,
            "account_locked" if locked or lock is not None else "login_failed",
            user_id=user_id if account is not None else None,
            tenant_id=call.host.tenant_id,
            login_hint=hint,
        )

    @staticmethod
    async def _refuse_factor(
        uow: UnitOfWork,
        call: AuthCall,
        user_id: UUID | None,
        failures: FactorFailures,
        *,
        factor: str,
        counted: bool,
        session_id: UUID | None,
    ) -> None:
        """عامل دوم یا رمز کنونی نادرست. همین رخداد شمارنده هم هست (`factor_failures`)؛ پاسخ در زمان قفل
        شمرده نمی‌شود."""
        counted = counted and not failures.locked
        tenant_id = call.host.tenant_id
        details = {"factor": factor, "counted": counted}
        await log_event(uow, "mfa_failed", user_id=user_id, session_id=session_id, tenant_id=tenant_id, details=details)
        if counted and lock_after(failures.count + 1) is not None:
            await log_event(uow, "account_locked", user_id=user_id, session_id=session_id, tenant_id=tenant_id)

    async def _confirmed(
        self,
        uow: UnitOfWork,
        call: AuthCall,
        account: Account | None,
        seen: Account,
        row: SessionRow,
        *,
        matches: bool,
    ) -> bool:
        """پیش از تغییر عامل‌های ورود: رمز کنونی، یا برای حساب بی‌رمز ورودی که ۱۵ دقیقه نگذشته است."""
        if account is not None and account.password_hash is None:
            if row.now - max(row.auth_time, row.mfa_at or row.auth_time) > FRESH:
                raise ProblemError(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED)
            return True
        failures = await factor_failures(uow, seen.user_id, signed_in=True)
        if account is not None and matches and same_password(account, seen) and not failures.locked:
            return True
        await self._refuse_factor(
            uow, call, seen.user_id, failures, factor="pwd", counted=not matches, session_id=row.id
        )
        return False

    @staticmethod
    def _needs_other_factor(account: Account, row: SessionRow) -> None:
        """رمزساز تازه خودش عامل دوم می‌شود؛ پس نشستی که یک عامل دارد اول عامل دیگر همان حساب را می‌دهد. وگرنه کسی که فقط
        رمز را دارد رمزساز خودش را ثبت می‌کرد و صاحب حساب بیرون می‌ماند. ملاک خود حساب است، نه آنچه این فرایند
        می‌تواند بفرستد (`allowed_factors`)."""
        others = step_up_factors(
            row.amr,
            totp=False,
            recovery=False,
            password=account.password_hash is not None,
            phone=account.phone is not None,
        )
        if others and not is_fresh(row):
            raise ProblemError(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED)

    @staticmethod
    async def _take_code(uow: UnitOfWork, user_id: UUID, ticket: Mapping[str, Any], given: str) -> bool:
        """کد را یک بار مصرف می‌کند. قفل حساب پیش از این گرفته شده است، پس سقف ساعتی روی چند challenge هم‌زمان هم درست
        شمرده می‌شود."""
        rt = identity_runtime()
        challenge_id = UUID(ticket["c"])
        purpose = CHALLENGE_PURPOSE[ticket["p"]]
        challenge = await lock_challenge(uow, challenge_id)
        failures = await recent_otp_failures(uow, user_id, purpose)
        expected = rt.secrets.otp_hash(challenge_id, normalize_code(given))
        usable = (
            challenge is not None
            and challenge.open
            and challenge.purpose == purpose
            and failures < OTP_FAILURES_PER_HOUR
        )
        stored = challenge.code_hash if challenge is not None else bytes(32)
        correct = usable and secrets.compare_digest(stored, expected)
        if usable or challenge is None:  # کاربر ناشناخته هم همین دستور را اجرا می‌کند
            await close_challenge(uow, challenge_id, correct=correct)
        return correct

    async def _advance(
        self,
        uow: UnitOfWork,
        call: AuthCall,
        account: Account,
        access: TenantAccess,
        amr: list[str],
        *,
        tenant: TenantRef | None,
        strong: bool = False,
        session_id: UUID | None = None,
    ) -> LoginResult:
        """پس از یک عامل درست: یا عامل دوم، یا رمز تازه، یا نشست. شمارندهٔ شکست فقط با نشست صفر می‌شود؛ وگرنه مهاجمی که
        رمز را دارد می‌توانست میان حدس‌های کد، آن را صفر کند."""
        rt = identity_runtime()
        now = rt.clock.now()
        claims = {
            "u": str(account.user_id),
            "e": account.security_epoch,
            "h": str(call.host.tenant_id),
            "t": str(tenant.tenant_id) if tenant is not None else None,
        }
        required = account.totp_enabled or account.mfa_required or (tenant is not None and access.mfa_required)
        methods = allowed_factors(account, amr) if required and not strong else []
        if methods:
            token = rt.secrets.seal_ticket(MFA_TICKET, {**claims, "a": amr, "s": str(uuid4())}, now + TICKET_TTL)
            return LoginResult(status="mfa_required", mfa_token=token, mfa_methods=methods)
        if account.must_change_password:
            token = rt.secrets.seal_ticket(PASSWORD_TICKET, claims, now + TICKET_TTL)
            return LoginResult(status="password_change_required", mfa_token=token)
        token = new_token(SESSION)
        client = call.ctx.client.app if call.ctx.client is not None else "web"
        row = await insert_session(
            uow,
            {
                "id": session_id or uuid4(),
                "user_id": account.user_id,
                "token_hash": sha256(token),
                "active_tenant_id": tenant.tenant_id if tenant is not None else None,
                "client_kind": client if client in _CLIENT_KINDS else "web",
                "amr": amr,
                "mfa_at": func.now() if strong else None,
                "idle_timeout_seconds": access.idle_s,
            },
            lifetime=timedelta(seconds=access.absolute_s),
        )
        await reset_failures(uow, account.user_id)
        await log_event(
            uow,
            "login_succeeded",
            user_id=account.user_id,
            session_id=row.id,
            tenant_id=call.host.tenant_id,
            details={"amr": amr},
        )
        return LoginResult(status="ok", session=self._issued(account, access, row, token))

    async def _rotate(
        self,
        uow: UnitOfWork,
        call: AuthCall,
        account: Account,
        access: TenantAccess,
        row: SessionRow,
        *,
        factor: Factor | None = None,
        tenant_id: UUID | None = None,
    ) -> SessionIssued:
        """توکن تازه برای همان نشست؛ توکن پیشین همان لحظه مرده است. از دو چرخش هم‌زمان با یک توکن فقط اولی می‌ماند."""
        token = new_token(SESSION)
        values: dict[str, Any] = {
            "token_hash": sha256(token),
            "token_rotated_at": func.now(),
            "last_seen_at": func.now(),
        }
        if factor is not None:
            values |= {"amr": sorted({*row.amr, factor}), "mfa_at": func.now()}
        if tenant_id is not None:
            values["active_tenant_id"] = tenant_id
        presented = sha256(call.token) if call.token is not None else None
        rotated = await update_session(uow, row.id, values, token_hash=presented)
        if rotated is None:
            raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
        return self._issued(account, access, rotated, token)

    @staticmethod
    def _issued(account: Account, access: TenantAccess, row: SessionRow, token: str) -> SessionIssued:
        required = account.mfa_required or (row.active_tenant_id is not None and access.mfa_required)
        pending = required and not row.strong
        return SessionIssued(
            id=row.id,
            user_id=row.user_id,
            tenant_id=row.active_tenant_id,
            client_kind=row.client_kind,
            access_token=token,
            expires_at=row.absolute_expires_at,
            idle_timeout_seconds=row.idle_timeout_seconds,
            mfa_pending=pending,
            mfa_methods=allowed_factors(account, row.amr, step_up=True) if pending else [],
        )

    @staticmethod
    async def _totp_secret(rt: IdentityRuntime, account: Account | None) -> bytes | None:
        if account is None or account.totp_secret_enc is None:
            return None
        blob = SealedBlob.load(account.totp_secret_enc)
        return await rt.keys().unseal(None, KeyPurpose.GENERIC, blob, totp_place(account.user_id))

    async def _replace(self, call: AuthCall) -> None:
        """نشستی که مرورگر پیش از این ورود داشت بسته می‌شود؛ کوکی آن همین حالا جایگزین شد و کسی دیگر به آن نیاز ندارد."""
        ctx = call.ctx
        user_id, session_id = ctx.principal.user_id, ctx.session_id
        if user_id is None or session_id is None:
            return
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            await self.end_session(uow, session_id, reason="replaced", tenant_id=call.host.tenant_id)
        CREDENTIALS.drop(session_id)

    @staticmethod
    async def end_session(uow: UnitOfWork, session_id: UUID, *, reason: str, tenant_id: UUID | None) -> bool:
        """یک نشست خود کاربر را می‌بندد. False: چنین نشست بازی ندارد. نشستی که از آن در راه کسب‌وکار دیگری است هم پایان
        می‌یابد، مگر وقتی فقط نشست تازهٔ همین مرورگر جایش را گرفته است (`replaced`)."""
        user_id = uow.ctx.principal.user_id
        if user_id is None or not await revoke_sessions(uow, user_id, reason, only=session_id):
            return False
        if reason != "replaced":
            await revoke_handoffs_of(uow, user_id, session_id)
        await log_event(
            uow,
            "session_revoked",
            user_id=user_id,
            session_id=session_id,
            tenant_id=tenant_id,
            details={"reason": reason},
        )
        return True


def own_user(call: AuthCall) -> UUID:
    """کاربری که با نشست خودش آمده است؛ کلید API، دستگاه و پشتیبان به حساب کاربر دست نمی‌زنند."""
    ctx = call.ctx
    if ctx.principal.kind == "anonymous":
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"})
    if ctx.principal.kind != "user" or ctx.principal.user_id is None or ctx.session_id is None or ctx.impersonation:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    return ctx.principal.user_id


async def own_session(uow: UnitOfWork, call: AuthCall, *, lock: bool = False, personal: bool = False) -> SessionRow:
    """ردیف تازهٔ نشست درخواست، نه آنچه در کش است. `personal`: نشست PIN صندوق، که یک PIN کوتاه دارد، حساب شخصی را نه عوض
    می‌کند و نه می‌بیند."""
    row = await read_session(uow, call.ctx.session_id, lock=lock) if call.ctx.session_id is not None else None
    if row is None:
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
    if personal and row.device_id is not None:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    return row


def is_fresh(row: SessionRow) -> bool:
    return row.mfa_at is not None and row.now - row.mfa_at <= FRESH


def reject() -> NoReturn:
    raise ProblemError(ErrorCode.AUTH_INVALID_CREDENTIALS)


def same_password(account: Account | None, seen: Account | None) -> bool:
    """رمز و راز TOTP از هنگام سنجش تا گرفتن قفل عوض نشده‌اند. تغییر رمز در این میان ورود با رمز کهنه را رد می‌کند."""
    if account is None or seen is None:
        return account is seen
    return (account.password_hash, account.totp_secret_enc) == (seen.password_hash, seen.totp_secret_enc)


def allowed_factors(account: Account, amr: Collection[str], *, step_up: bool = False) -> list[SecondFactor]:
    choose = step_up_factors if step_up else second_factors
    return choose(
        amr,
        totp=account.totp_enabled,
        recovery=account.has_recovery_codes,
        password=account.password_hash is not None,
        phone=account.phone is not None and identity_runtime().sms.available,
    )


def totp_place(user_id: UUID) -> SealAad:
    return SealAad(None, "core.user_credential", user_id, "totp_secret_enc")
