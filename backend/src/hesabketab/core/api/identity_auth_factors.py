"""رمز و برنامهٔ رمزساز کاربر واردشده، و بازنشانی رمز فراموش‌شده (۰۲ §۵.۲)."""

from __future__ import annotations

import base64
import secrets
from collections.abc import Collection
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from hesabketab.core.api.identity_auth_dto import (
    AuthCall,
    PasswordChange,
    PasswordReset,
    RecoveryCodes,
    SessionIssued,
    TotpConfirm,
    TotpConfirmed,
    TotpEnroll,
    TotpEnrollment,
)
from hesabketab.core.api.identity_auth_steps import (
    OTP_TICKET,
    PASSWORD_TICKET,
    AuthSteps,
    is_fresh,
    own_session,
    own_user,
    reject,
    totp_place,
)
from hesabketab.core.domain.identity_login import normalize_code
from hesabketab.core.domain.identity_policy import (
    PasswordProblem,
    clean_password,
    password_problem,
)
from hesabketab.core.domain.identity_secrets import (
    RECOVERY_CODES,
    SESSION,
    base32_code,
    canonical_base32,
    new_token,
    otpauth_uri,
    sha256,
    totp_step,
)
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.identity_store import (
    SessionRow,
    TenantAccess,
    bump_epoch,
    insert_session,
    lock_account,
    log_event,
    revoke_sessions,
    write_credential,
    write_recovery_codes,
)
from hesabketab.core.infra.tables_identity import APP_USER, LOGIN_IDENTIFIER
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.keys import KeyPurpose

__all__ = ["FactorSteps"]

_ISSUER = "حساب‌کتاب"
_PASSWORD_ERRORS = {
    PasswordProblem.COMMON: ErrorCode.IDENTITY_CREDENTIAL_COMMON,
    PasswordProblem.PERSONAL: ErrorCode.IDENTITY_CREDENTIAL_PERSONAL,
}


class FactorSteps(AuthSteps):
    async def change_password(self, req: PasswordChange, call: AuthCall) -> SessionIssued:
        """رمز تازه همهٔ نشست‌های دیگر را می‌بندد و به همین مرورگر نشست تازه می‌دهد."""
        rt = identity_runtime()
        user_id = own_user(call)
        account, access = await self._known(call, user_id)
        typed = req.new_password.get_secret_value()
        password = clean_password(typed)
        await self._check_password(call, user_id, typed, access)
        old = clean_password(req.old_password.get_secret_value()) if req.old_password is not None else ""
        matches = await rt.hasher.verify(account.password_hash, old)
        hashed = await rt.hasher.hash(password)
        session: SessionIssued | None = None
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            current = await lock_account(uow, user_id)
            row = await own_session(uow, call, personal=True)
            if await self._confirmed(uow, call, current, account, row, matches=matches) and current is not None:
                if matches and old == password:
                    raise ProblemError(ErrorCode.IDENTITY_CREDENTIAL_REUSED)
                await self._store_password(uow, user_id, hashed, "password_changed", call, session_id=row.id)
                token = new_token(SESSION)
                values = {**_carried(row), "user_id": user_id, "token_hash": sha256(token)}
                fresh = await insert_session(uow, values, lifetime=row.absolute_expires_at - row.now)
                session = self._issued(current, access, fresh, token)
        CREDENTIALS.drop(user_id)
        if session is None:
            reject()
        return session

    async def reset_password(self, req: PasswordReset, call: AuthCall) -> None:
        """با کد پیامکی، یا با بلیتی که ورود `password_change_required` داده است. نشستی نمی‌سازد؛ ورود دوباره عامل دوم را
        هم می‌پرسد."""
        rt = identity_runtime()
        kind, sealed = (OTP_TICKET, req.challenge) if req.mfa_token is None else (PASSWORD_TICKET, req.mfa_token)
        ticket = self._ticket(kind, sealed or "", call)
        if ticket is None or (kind == OTP_TICKET and ticket["p"] != "password_reset"):
            raise ProblemError(ErrorCode.IDENTITY_OTP_INVALID)
        user_id = UUID(ticket["u"])
        typed = req.new_password.get_secret_value()
        password = clean_password(typed)
        seen, access = await self._snapshot(call, user_id)
        # رمز ناپذیرفتنی کد را نمی‌سوزاند؛ پاسخش برای شمارهٔ ناشناخته هم همین است
        self._check_policy(typed, access, [ticket["d"]] if "d" in ticket else [])
        reused = await rt.hasher.verify(seen.password_hash if seen is not None else None, password)
        hashed = await rt.hasher.hash(password)
        done = False
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            account = await lock_account(uow, user_id)
            if kind == OTP_TICKET:
                code = req.code.get_secret_value() if req.code is not None else ""
                proven = await self._take_code(uow, user_id, ticket, code)
            else:
                proven = account is not None and account.security_epoch == ticket["e"] and account.must_change_password
                if proven and reused:
                    raise ProblemError(ErrorCode.IDENTITY_CREDENTIAL_REUSED)
            if proven and account is not None:
                # شناسه‌های دیگر حساب فقط پس از گواه درست سنجیده می‌شوند؛ پاسخ زودتر رایانامهٔ حساب را لو می‌داد. خطا کل
                # تراکنش را برمی‌گرداند، پس کد هنوز به کار می‌آید
                self._check_policy(typed, access, await _identifiers(uow, user_id))
                await self._store_password(uow, user_id, hashed, "password_reset", call)
                done = True
        CREDENTIALS.drop(user_id)
        if not done:
            raise ProblemError(ErrorCode.IDENTITY_OTP_INVALID)

    @staticmethod
    async def _store_password(
        uow: UnitOfWork, user_id: UUID, hashed: str, event: str, call: AuthCall, *, session_id: UUID | None = None
    ) -> None:
        """شمارندهٔ حدس‌های رمز پیشین از نو آغاز می‌شود. حدس‌های عامل دوم شمارندهٔ جدا دارند و با رمز تازه صفر نمی‌شوند."""
        values = {
            "password_hash": hashed,
            "password_changed_at": func.now(),
            "must_change_password": False,
            "failed_count": 0,
            "locked_until": None,
        }
        await write_credential(uow, user_id, values)
        await bump_epoch(uow, user_id)
        await revoke_sessions(uow, user_id, event)
        await log_event(uow, event, user_id=user_id, session_id=session_id, tenant_id=call.host.tenant_id)

    async def _check_password(self, call: AuthCall, user_id: UUID, typed: str, access: TenantAccess) -> None:
        async with unit_of_work(call.as_user(user_id), TxMode.READ) as uow:
            personal = await _identifiers(uow, user_id)
        self._check_policy(typed, access, personal)

    @staticmethod
    def _check_policy(typed: str, access: TenantAccess, personal: Collection[str]) -> None:
        minimum = access.password_min_length
        problem = password_problem(typed, min_length=minimum, personal=personal)
        if problem is PasswordProblem.TOO_SHORT:
            raise ProblemError(ErrorCode.IDENTITY_CREDENTIAL_TOO_SHORT, params={"min_length": minimum})
        if problem is not None:
            raise ProblemError(_PASSWORD_ERRORS[problem])

    async def enroll_totp(self, req: TotpEnroll, call: AuthCall) -> TotpEnrollment:
        """راز تازه؛ تا `confirm_totp` هیچ اثری در ورود ندارد. دزد یک نشست باز بی رمز، و دزد رمز بی عامل دیگر همان حساب،
        نمی‌تواند عامل خودش را ثبت کند."""
        rt = identity_runtime()
        user_id = own_user(call)
        account, _ = await self._known(call, user_id)
        password = req.password.get_secret_value() if req.password is not None else ""
        matches = await rt.hasher.verify(account.password_hash, clean_password(password))
        secret = secrets.token_bytes(20)
        blob = await rt.keys().seal(None, KeyPurpose.GENERIC, secret, totp_place(user_id))
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            current = await lock_account(uow, user_id)
            row = await own_session(uow, call, personal=True)
            if current is not None and current.totp_enabled:
                raise ProblemError(ErrorCode.IDENTITY_TOTP_ACTIVE)
            if current is not None:
                self._needs_other_factor(current, row)
            confirmed = await self._confirmed(uow, call, current, account, row, matches=matches)
            if confirmed:
                await write_credential(
                    uow, user_id, {"totp_secret_enc": blob.dump(), "totp_key_ref": blob.key_id, "totp_last_step": None}
                )
            label = await uow.session.scalar(select(APP_USER.c.display_name).where(APP_USER.c.id == user_id))
        if not confirmed:
            reject()
        name = f"{label} ({call.host.slug})"
        return TotpEnrollment(
            secret=base64.b32encode(secret).decode().rstrip("="), uri=otpauth_uri(secret, name, _ISSUER)
        )

    async def confirm_totp(self, req: TotpConfirm, call: AuthCall) -> TotpConfirmed:
        rt = identity_runtime()
        user_id = own_user(call)
        seen, access = await self._known(call, user_id)
        secret = await self._totp_secret(rt, seen)
        code = normalize_code(req.code.get_secret_value())
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            account = await lock_account(uow, user_id)
            row = await own_session(uow, call, lock=True, personal=True)
            if account is None or account.totp_enabled:
                raise ProblemError(ErrorCode.IDENTITY_TOTP_ACTIVE)
            self._needs_other_factor(account, row)
            if secret is None or account.totp_secret_enc != seen.totp_secret_enc:
                raise ProblemError(ErrorCode.IDENTITY_TOTP_NOT_ACTIVE)
            step = totp_step(secret, code, account.now, after=None)
            if step is None:
                raise ProblemError(ErrorCode.IDENTITY_TOTP_CODE_INVALID)
            await write_credential(uow, user_id, {"totp_enabled_at": func.now(), "totp_last_step": step})
            codes = await self._new_recovery_codes(uow, user_id)
            await log_event(uow, "totp_enabled", user_id=user_id, session_id=row.id, tenant_id=call.host.tenant_id)
            enabled = replace(account, totp_enabled_at=account.now, has_recovery_codes=True)
            session = await self._rotate(uow, call, enabled, access, row, factor="totp")
        CREDENTIALS.drop(row.id)
        return TotpConfirmed(recovery_codes=codes, session=session)

    async def disable_totp(self, call: AuthCall) -> None:
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            row = await self._own_strong_factor(uow, call, user_id)
            cleared = dict.fromkeys(("totp_secret_enc", "totp_key_ref", "totp_enabled_at", "totp_last_step"))
            await write_credential(uow, user_id, cleared)
            await write_recovery_codes(uow, user_id, [])
            await log_event(uow, "totp_disabled", user_id=user_id, session_id=row.id, tenant_id=call.host.tenant_id)

    async def new_recovery_codes(self, call: AuthCall) -> RecoveryCodes:
        """کدهای پیشین همان لحظه بی‌اثر می‌شوند."""
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            row = await self._own_strong_factor(uow, call, user_id)
            codes = await self._new_recovery_codes(uow, user_id)
            await log_event(
                uow,
                "recovery_codes_replaced",
                user_id=user_id,
                session_id=row.id,
                tenant_id=call.host.tenant_id,
            )
        return RecoveryCodes(recovery_codes=codes)

    @staticmethod
    async def _own_strong_factor(uow: UnitOfWork, call: AuthCall, user_id: UUID) -> SessionRow:
        """خاموش کردن TOTP یا کد بازیابی تازه همان عامل را در ۱۵ دقیقهٔ گذشته می‌خواهد؛ پیامک بس نیست."""
        account = await lock_account(uow, user_id)
        row = await own_session(uow, call, personal=True)
        if account is None or not account.totp_enabled:
            raise ProblemError(ErrorCode.IDENTITY_TOTP_NOT_ACTIVE)
        if not is_fresh(row) or not {"totp", "recovery"} & set(row.amr):
            raise ProblemError(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED)
        return row

    @staticmethod
    async def _new_recovery_codes(uow: UnitOfWork, user_id: UUID) -> list[str]:
        codes = [base32_code(80) for _ in range(RECOVERY_CODES)]
        await write_recovery_codes(uow, user_id, [sha256(canonical_base32(code)) for code in codes])
        return codes


async def _identifiers(uow: UnitOfWork, user_id: UUID) -> list[str]:
    result = await uow.session.execute(select(LOGIN_IDENTIFIER.c.value).where(LOGIN_IDENTIFIER.c.user_id == user_id))
    return list(result.scalars())


def _carried(row: SessionRow) -> dict[str, Any]:
    """آنچه نشست تازه از نشست پیشین همان مرورگر نگه می‌دارد."""
    return {
        "active_tenant_id": row.active_tenant_id,
        "client_kind": row.client_kind,
        "amr": list(row.amr),
        "auth_time": func.now(),
        "mfa_at": row.mfa_at,
        "idle_timeout_seconds": row.idle_timeout_seconds,
    }
