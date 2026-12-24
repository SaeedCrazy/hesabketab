"""ورود، عامل دوم و نشست (۰۲ §۵.۲).

پاسخ برای کاربر ناشناخته، رمز نادرست، حساب قفل‌شده و کاربری که عضو این کسب‌وکار نیست یکی است (INV-IAM-12): همان پیام، همان
دستورهای پایگاه داده و همان یک hash.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import Row, func, select, update

from hesabketab.core.api.identity_auth_device import DeviceSteps
from hesabketab.core.api.identity_auth_dto import (
    AuthCall,
    HandoffClaim,
    InvitationAccept,
    InvitationAccepted,
    LoginResult,
    MfaVerify,
    OtpChallengeRef,
    OtpRequest,
    OtpVerify,
    PasswordLogin,
    SessionIssued,
    TenantSwitch,
    TenantSwitched,
)
from hesabketab.core.api.identity_auth_factors import FactorSteps
from hesabketab.core.api.identity_auth_steps import (
    CHALLENGE_PURPOSE,
    MFA_TICKET,
    OTP_TICKET,
    allowed_factors,
    own_session,
    own_user,
    reject,
    same_password,
)
from hesabketab.core.api.identity_members import MemberService
from hesabketab.core.api.notifications_identity import announce_login, count_login_code
from hesabketab.core.domain.identity_login import LoginId, normalize_code, normalize_phone, parse_login
from hesabketab.core.domain.identity_policy import (
    OTP_MAX_ATTEMPTS,
    OTP_TTL,
    Factor,
    SecondFactor,
    clean_password,
)
from hesabketab.core.domain.identity_secrets import (
    HANDOFF,
    SESSION,
    canonical_base32,
    new_token,
    sha256,
    token_matches,
    totp_step,
)
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_invitations import find_open_invitation
from hesabketab.core.infra.identity_runtime import identity_runtime
from hesabketab.core.infra.identity_store import (
    HANDOFF_S,
    Account,
    TenantAccess,
    bump_epoch,
    factor_failures,
    insert_challenge,
    insert_session,
    lock_account,
    log_event,
    named_by_inviter,
    read_account,
    reset_pin,
    resolve_token,
    revoke_sessions,
    session_exists,
    tenant_access,
    update_session,
    use_recovery_code,
    verify_phone,
    write_credential,
)
from hesabketab.core.infra.tables_identity import APP_USER, HOST_TENANT, MEMBERSHIP, USER_SESSION
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ratelimit import RateClass

__all__ = ["AuthService"]


@dataclass(frozen=True, slots=True)
class _Proof:
    """عامل دوم کاربر پس از بخش کند سنجش. هیچ‌کدام تا گرفتن قفل حساب به معنای پذیرش نیست."""

    method: SecondFactor
    code: str = field(repr=False)
    password_matches: bool = False
    totp_secret: bytes | None = field(default=None, repr=False)
    challenge_id: UUID | None = None


class AuthService(FactorSteps, DeviceSteps):
    async def login_password(self, req: PasswordLogin, call: AuthCall) -> LoginResult:
        rt = identity_runtime()
        login = parse_login(req.login)
        name = f"{login.kind}:{login.value}" if login is not None else req.login.strip().lower()
        await rt.limit(RateClass.AUTH_LOGIN_NAME, name)
        password = clean_password(req.password.get_secret_value())
        user_id = await self._find_user(call, login)
        subject = user_id or uuid4()  # کاربر ناشناخته همان راه را می‌رود و هیچ ردیفی پیدا نمی‌کند
        result: LoginResult | None = None
        again = True
        while True:
            seen, access = await self._snapshot(call, subject)
            matches = await rt.hasher.verify(seen.password_hash if seen is not None else None, password)
            rehashed = None
            if matches and seen is not None and seen.password_hash and rt.hasher.needs_rehash(seen.password_hash):
                rehashed = await rt.hasher.hash(password)

            async with unit_of_work(call.as_user(subject), TxMode.WRITE) as uow:
                account = await lock_account(uow, subject)
                unchanged = same_password(account, seen)
                if matches and not unchanged and again:
                    again = False  # شاید ورود هم‌زمان دیگری فقط hash را نو کرده است؛ یک بار دیگر می‌سنجد
                    continue
                guessing = await factor_failures(uow, subject, signed_in=False)
                closed = account is None or account.locked or guessing.locked or access.membership_id is None
                if matches and unchanged and account is not None and not closed:
                    if rehashed is not None:
                        await write_credential(uow, subject, {"password_hash": rehashed})
                    result = await self._advance(uow, call, account, access, ["pwd"], tenant=call.host)
                else:
                    hint = rt.secrets.login_hint(name)
                    await self._refuse(uow, call, subject, account, counted=not matches, hint=hint)
            break
        if result is None:
            reject()
        await self._after_login(call, result, access)
        return result

    async def request_otp(self, req: OtpRequest, call: AuthCall) -> OtpChallengeRef:
        """همیشه همان پاسخ. جست‌وجوی عضویت، ثبت کد و فرستادن پیامک پس از پاسخ انجام می‌شود."""
        rt = identity_runtime()
        rt.sms.require()
        user_id, phone, extra = await self._otp_subject(req, call)
        if req.purpose == "mfa":
            # فقط دارندهٔ بلیت یا نشست به این‌جا می‌رسد؛ غریبه‌ای که شماره را دارد این سقف را پر نمی‌کند
            await rt.limit(RateClass.AUTH_OTP_SEND, f"code:mfa:{user_id}")
        else:
            subject = f"code:{req.purpose}:{phone}"
            await rt.limit(RateClass.AUTH_OTP_SEND, subject, tenant_id=call.host.tenant_id)
        if req.purpose in {"login", "password_reset"}:
            user_id = await self._find_user(call, LoginId("phone", phone))
        challenge_id = uuid4()
        if user_id is not None:
            rt.sms.spawn(self._send_otp(call, user_id, phone, req.purpose, challenge_id))
        claims = {
            "u": str(user_id or uuid4()),
            "c": str(challenge_id),
            "p": req.purpose,
            "h": str(call.host.tenant_id),
            "d": phone,
            **extra,
        }
        now = rt.clock.now()
        ttl = int(OTP_TTL.total_seconds())
        return OtpChallengeRef(challenge=rt.secrets.seal_ticket(OTP_TICKET, claims, now + OTP_TTL), expires_in=ttl)

    async def verify_otp(self, req: OtpVerify, call: AuthCall) -> LoginResult:
        """ورود با کد پیامکی، یا تأیید شمارهٔ کاربر دعوت‌شده (نشست بی مستأجر تا پذیرش دعوت)."""
        ticket = self._ticket(OTP_TICKET, req.challenge, call)
        if ticket is None or ticket["p"] not in {"login", "invitation"}:
            raise ProblemError(ErrorCode.IDENTITY_OTP_INVALID)
        user_id, invited = UUID(ticket["u"]), ticket["p"] == "invitation"
        _, access = await self._snapshot(call, user_id)
        result: LoginResult | None = None
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            account = await lock_account(uow, user_id)
            correct = await self._take_code(uow, user_id, ticket, req.code.get_secret_value())
            if correct and account is not None and (invited or access.membership_id is not None):
                if invited:
                    await verify_phone(uow, user_id, ticket["d"])
                result = await self._advance(
                    uow, call, account, access, ["otp_sms"], tenant=None if invited else call.host
                )
            else:
                await log_event(
                    uow,
                    "login_failed",
                    user_id=user_id if account is not None else None,
                    tenant_id=call.host.tenant_id,
                    details={"factor": "otp_sms"},
                )
        if result is None:
            raise ProblemError(ErrorCode.IDENTITY_OTP_INVALID)
        await self._after_login(call, result, access)
        return result

    async def _after_login(self, call: AuthCall, result: LoginResult, access: TenantAccess) -> None:
        """پس از ورود کامل: نشست پیشین همین مرورگر بسته، PIN قفل‌شدهٔ عضو باز و ورود به خودش خبر داده می‌شود."""
        session = result.session
        if session is None:
            return
        await self._replace(call)
        if access.membership_id is not None and access.pin_failures and call.host.status.writable:
            async with unit_of_work(call.as_user(session.user_id, call.host), TxMode.WRITE) as uow:
                await reset_pin(uow, access.membership_id)
        if access.membership_id is not None and session.tenant_id == call.host.tenant_id:
            await announce_login(call.as_user(session.user_id, call.host), session.id, client=session.client_kind)

    async def verify_mfa(self, req: MfaVerify, call: AuthCall) -> LoginResult:
        """گام دوم ورود با `mfa_token`، یا تأیید دوبارهٔ نشست باز. هر کدام شمارندهٔ شکست خودش را دارد و قفل ورود با رمز،
        که هر غریبه‌ای می‌تواند ببندد، روی آن‌ها اثر ندارد."""
        ticket = self._ticket(MFA_TICKET, req.mfa_token, call) if req.mfa_token is not None else None
        if req.mfa_token is not None and ticket is None:
            reject()
        user_id = UUID(ticket["u"]) if ticket is not None else own_user(call)
        seen, access = await self._snapshot(call, user_id)
        proof = await self._prove(req, seen, call)

        result: LoginResult | None = None
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            account = await lock_account(uow, user_id)
            row = await own_session(uow, call, lock=True) if ticket is None else None
            amr = row.amr if row is not None else ticket["a"] if ticket is not None else ()
            allowed = allowed_factors(account, amr, step_up=row is not None) if account is not None else []
            valid = ticket is None or (
                account is not None
                and account.security_epoch == ticket["e"]
                and (ticket["t"] is None or access.membership_id is not None)
                and not await session_exists(uow, UUID(ticket["s"]))
            )
            failures = await factor_failures(uow, user_id, signed_in=row is not None)
            factor: Factor | None = None
            tried = valid and req.method in allowed
            if account is not None and tried and not failures.locked:
                factor = await self._accept(uow, account, same_password(account, seen), proof)
            if account is not None and factor is not None:
                await log_event(
                    uow,
                    "recovery_used" if factor == "recovery" else "mfa_succeeded",
                    user_id=user_id,
                    session_id=row.id if row is not None else None,
                    tenant_id=call.host.tenant_id,
                    details={"factor": factor},
                )
                if row is not None:
                    session = await self._rotate(uow, call, account, access, row, factor=factor)
                    result = LoginResult(status="ok", session=session)
                elif ticket is not None:
                    result = await self._advance(
                        uow,
                        call,
                        account,
                        access,
                        [*ticket["a"], factor],
                        tenant=call.host if ticket["t"] is not None else None,
                        strong=True,
                        session_id=UUID(ticket["s"]),
                    )
            else:
                await self._refuse_factor(
                    uow,
                    call,
                    user_id if account is not None else None,
                    failures,
                    factor=req.method,
                    counted=tried and req.method != "otp_sms",  # کد پیامکی شمارندهٔ خودش را دارد
                    session_id=row.id if row is not None else None,
                )
        if result is None:
            reject()
        if row is not None:
            CREDENTIALS.drop(row.id)
        else:
            await self._after_login(call, result, access)
        return result

    async def _prove(self, req: MfaVerify, account: Account | None, call: AuthCall) -> _Proof:
        """بخش کند سنجش، پیش از قفل: Argon2 یا باز کردن راز TOTP."""
        rt = identity_runtime()
        code = req.code.get_secret_value()
        if req.method == "password":
            stored = account.password_hash if account is not None else None
            return _Proof("password", "", password_matches=await rt.hasher.verify(stored, clean_password(code)))
        if req.method == "totp":
            return _Proof("totp", normalize_code(code), totp_secret=await self._totp_secret(rt, account))
        if req.method == "recovery":
            return _Proof("recovery", canonical_base32(code))
        ticket = self._ticket(OTP_TICKET, req.challenge or "", call)
        mine = ticket is not None and ticket["p"] == "mfa" and account is not None
        if ticket is None or not mine or ticket["u"] != str(account.user_id if account is not None else None):
            return _Proof("otp_sms", code)
        return _Proof("otp_sms", code, challenge_id=UUID(ticket["c"]))

    async def _accept(self, uow: UnitOfWork, account: Account, unchanged: bool, proof: _Proof) -> Factor | None:
        match proof.method:
            case "password":
                return "pwd" if proof.password_matches and unchanged else None
            case "recovery":
                used = await use_recovery_code(uow, account.user_id, sha256(proof.code))
                return "recovery" if used else None
            case "totp":
                if proof.totp_secret is None or not unchanged:
                    return None
                step = totp_step(proof.totp_secret, proof.code, account.now, after=account.totp_last_step)
                if step is None:
                    return None
                await write_credential(uow, account.user_id, {"totp_last_step": step})
                return "totp"
            case "otp_sms":
                claims = {"c": str(proof.challenge_id), "p": "mfa"} if proof.challenge_id is not None else None
                correct = claims is not None and await self._take_code(uow, account.user_id, claims, proof.code)
                return "otp_sms" if correct else None

    async def logout(self, call: AuthCall) -> None:
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            row = await own_session(uow, call)
            await self.end_session(uow, row.id, reason="logout", tenant_id=call.host.tenant_id)
        CREDENTIALS.drop(row.id)

    async def logout_all(self, call: AuthCall) -> None:
        """خروج از همه‌جا: `security_epoch` بالا می‌رود، پس نشستی که همین لحظه در فرایند دیگری ساخته می‌شود هم می‌میرد.
        نشست PIN صندوق فقط خودش را می‌بندد؛ رهگذر پای صندوق صاحبش را از دستگاه‌های دیگر بیرون نمی‌کند."""
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            await lock_account(uow, user_id)
            row = await own_session(uow, call, personal=True)
            await bump_epoch(uow, user_id)
            await revoke_sessions(uow, user_id, "logout_all")
            await log_event(
                uow, "all_sessions_revoked", user_id=user_id, session_id=row.id, tenant_id=call.host.tenant_id
            )
        CREDENTIALS.drop(user_id)

    async def switch_tenant(self, req: TenantSwitch, call: AuthCall) -> TenantSwitched:
        """مستأجر همین میزبان: توکن می‌چرخد (چرخش ۲۴ ساعتهٔ اپ بومی هم همین است). مستأجر دیگر: نشستی تازه با مهلت ۶۰
        ثانیه و توکن تحویل یک‌بارمصرف، چون کوکی `__Host-` به میزبان دیگر نمی‌رود."""
        rt = identity_runtime()
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.READ) as uow:
            target = await self._my_tenant(uow, user_id, req.tenant_id)
        host = f"{target.slug}.{rt.app_domain}" if rt.app_domain else None
        if target.id == call.host.tenant_id:
            account, access = await self._known(call, user_id)
            async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
                row = await own_session(uow, call, lock=True)
                session = await self._rotate(uow, call, account, access, row, tenant_id=target.id)
            CREDENTIALS.drop(row.id)
            return TenantSwitched(status="ok", tenant_id=target.id, host=host, session=session)
        token = new_token(HANDOFF)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            await lock_account(uow, user_id)
            row = await own_session(uow, call, lock=True)  # خروج هم‌زمان یا پیش از این است یا نشست تازه را هم می‌بندد
            if row.device_id is not None:
                raise ProblemError(ErrorCode.AUTH_FORBIDDEN)  # نشست صندوق به دستگاه همان کسب‌وکار بسته است
            await insert_session(
                uow,
                {
                    "user_id": user_id,
                    "token_hash": sha256(token),
                    "active_tenant_id": target.id,
                    "client_kind": row.client_kind,
                    "amr": list(row.amr),
                    "auth_time": row.auth_time,
                    "mfa_at": row.mfa_at,
                    "idle_timeout_seconds": HANDOFF_S,
                },
                lifetime=row.absolute_expires_at - row.now,
            )
        return TenantSwitched(
            status="handoff", tenant_id=target.id, host=host, handoff_token=token, expires_in=HANDOFF_S
        )

    async def claim_handoff(self, req: HandoffClaim, call: AuthCall) -> SessionIssued:
        """توکن تحویل ← نشست معمول این میزبان، فقط یک بار. مرورگری که کاربر دیگری در آن وارد شده است نشستش عوض
        نمی‌شود؛ وگرنه پیوند یک مهاجم کاربر را بی‌خبر وارد حساب مهاجم می‌کرد."""
        given = sha256(req.handoff_token)
        found = None
        if token_matches(HANDOFF, req.handoff_token):
            async with unit_of_work(call.anonymous(), TxMode.READ) as uow:
                found = await resolve_token(uow, "session", given)
        current = call.ctx.principal.user_id
        if found is None or found.user_id is None or found.tenant_id != call.host.tenant_id:
            reject()
        if current is not None and current != found.user_id:
            reject()
        user_id = found.user_id
        account, access = await self._known(call, user_id)
        token = new_token(SESSION)
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            row = await update_session(
                uow,
                found.ref_id,
                {
                    "token_hash": sha256(token),
                    "token_rotated_at": func.now(),
                    "last_seen_at": func.now(),
                    "idle_timeout_seconds": access.idle_s,
                    # این کسب‌وکار شاید عمر نشست کوتاه‌تری خواسته باشد؛ عمر هرگز بلندتر نمی‌شود
                    "absolute_expires_at": func.least(
                        USER_SESSION.c.absolute_expires_at, func.now() + timedelta(seconds=access.absolute_s)
                    ),
                },
                token_hash=given,
            )
            if row is not None:
                await log_event(
                    uow, "tenant_selected", user_id=user_id, session_id=row.id, tenant_id=call.host.tenant_id
                )
        if row is None:  # درخواست هم‌زمان دیگری زودتر برداشته است
            reject()
        session = self._issued(account, access, row, token)
        await self._replace(call)
        return session

    async def accept_invitation(self, invitation_id: UUID, req: InvitationAccept, call: AuthCall) -> InvitationAccepted:
        """کاربر دعوت‌شده با نشستی که از کد پیامکی همان شماره گرفته است عضو می‌شود و همان نشست وارد این کسب‌وکار می‌شود.

        نشست‌های پیشین او در همین کسب‌وکار پایان می‌یابد: کسی که حذف شده و دوباره دعوت شده نشست گوشی گم‌شده‌اش را زنده
        نمی‌کند."""
        user_id = own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.READ) as uow:
            unnamed = await named_by_inviter(uow, user_id)

        async def attempt() -> InvitationAccepted:
            async with unit_of_work(call.as_user(user_id, call.host), TxMode.WRITE) as uow:
                account = await lock_account(uow, user_id)
                row = await own_session(uow, call, lock=True, personal=True)
                membership_id = await MemberService().accept(uow, invitation_id, req.token)
                if account is None:
                    raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
                if unnamed:
                    if req.display_name is None:
                        error = FieldError(pointer="/display_name", code=ErrorCode.VALIDATION_MISSING)
                        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
                    named = update(APP_USER).where(APP_USER.c.id == user_id).values(display_name=req.display_name)
                    await uow.session.execute(named)
                await revoke_sessions(uow, user_id, "membership_started", besides=row.id, tenant_id=uow.tenant_id)
                access = await tenant_access(uow, user_id)
                session = await self._rotate(uow, call, account, access, row, tenant_id=uow.tenant_id)
                return InvitationAccepted(membership_id=membership_id, session=session)

        accepted = await run_with_retry(attempt, retry_safe=True)
        CREDENTIALS.drop(user_id)
        return accepted

    @staticmethod
    async def _my_tenant(uow: UnitOfWork, user_id: UUID, tenant_id: UUID) -> Row[tuple[UUID, str]]:
        """مستأجری که کاربر عضو فعال آن است. زمینهٔ بی‌مستأجر: RLS فقط عضویت‌های خود کاربر را نشان می‌دهد."""
        stmt = (
            select(HOST_TENANT.c.id, HOST_TENANT.c.slug)
            .join_from(HOST_TENANT, MEMBERSHIP, MEMBERSHIP.c.tenant_id == HOST_TENANT.c.id)
            .where(MEMBERSHIP.c.user_id == user_id, MEMBERSHIP.c.status == "active", HOST_TENANT.c.id == tenant_id)
        )
        row = (await uow.session.execute(stmt)).one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.TENANT_NOT_FOUND)
        return row

    async def _otp_subject(self, req: OtpRequest, call: AuthCall) -> tuple[UUID | None, str, Mapping[str, str]]:
        """(کاربر، شماره، ادعاهای افزودهٔ بلیت). کاربر برای ورود و بازنشانی رمز هنوز معلوم نیست."""
        if req.purpose in {"login", "password_reset"}:
            phone = normalize_phone(req.phone or "")
            if phone is None:
                error = FieldError(pointer="/phone", code=ErrorCode.IDENTITY_PHONE_INVALID)
                raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
            return None, phone, {}
        if req.purpose == "invitation":
            async with unit_of_work(call.anonymous(call.host), TxMode.READ) as uow:
                invitation = await find_open_invitation(uow, token_hash=sha256(req.token or ""))
            if invitation is None:
                raise ProblemError(ErrorCode.MEMBER_INVITATION_INVALID)
            # کاربر دعوت شاید موقت باشد؛ حسابی که در این میان همین شماره را تأیید کرده صاحب آن است
            owner = await self._find_user(call, LoginId("phone", invitation.destination))
            return owner or invitation.user_id, invitation.destination, {"i": str(invitation.id)}
        ticket = self._ticket(MFA_TICKET, req.token, call) if req.token is not None else None
        if req.token is not None and ticket is None:
            reject()
        user_id = UUID(ticket["u"]) if ticket is not None else own_user(call)
        async with unit_of_work(call.as_user(user_id), TxMode.READ) as uow:
            account = await read_account(uow, user_id)
            row = await own_session(uow, call) if ticket is None else None
        amr = row.amr if row is not None else ticket["a"] if ticket is not None else ()
        usable = account is not None and "otp_sms" in allowed_factors(account, amr, step_up=row is not None)
        if account is None or account.phone is None or not usable:
            reject()
        return user_id, account.phone, {}

    async def _send_otp(self, call: AuthCall, user_id: UUID, phone: str, purpose: str, challenge_id: UUID) -> None:
        """پس از پاسخ. کد فقط در همین تابع خواناست: در پایگاه داده HMAC آن می‌ماند و در لاگ و outbox هیچ (INV-IAM-14)."""
        rt = identity_runtime()
        if purpose in {"login", "password_reset"}:
            _, access = await self._snapshot(call, user_id)
            if access.membership_id is None:
                return  # عضو این کسب‌وکار نیست؛ کد به کارش نمی‌آید و پیامک مزاحم است
        code = rt.secrets.new_otp()
        async with unit_of_work(call.as_user(user_id), TxMode.WRITE) as uow:
            stored = CHALLENGE_PURPOSE[purpose]
            await lock_account(uow, user_id)
            await insert_challenge(
                uow,
                {
                    "id": challenge_id,
                    "user_id": user_id,
                    "purpose": stored,
                    "channel": "sms",
                    "destination": phone,
                    "code_hash": rt.secrets.otp_hash(challenge_id, code),
                    "max_attempts": OTP_MAX_ATTEMPTS,
                },
                ttl=OTP_TTL,
            )
            await log_event(
                uow, "otp_sent", user_id=user_id, tenant_id=call.host.tenant_id, details={"purpose": stored}
            )
        if await rt.sms.deliver(phone, "otp", {"code": code}, str(challenge_id)):
            await count_login_code(call.host, challenge_id, code)
