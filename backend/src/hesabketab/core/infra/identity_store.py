"""خواندن و نوشتن جدول‌های سراسری هویت: کاربر، رمز، نشست، کد یک‌بارمصرف و رخداد امنیتی.

این جدول‌ها `tenant_id` ندارند و RLS آن‌ها با `app.user_id` است (INV-IAM-01)؛ پس هر تابع در تراکنشی کار می‌کند که کنشگر
آن خود همان کاربر است. زمان همیشه `now()` پایگاه داده است تا قاعدهٔ برنامه و تریگرها یک ساعت داشته باشند.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import takewhile
from typing import Any
from uuid import UUID

from sqlalchemy import (
    LargeBinary,
    RowMapping,
    Select,
    Text,
    and_,
    delete,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from hesabketab.contracts.storable import replace_unstorable
from hesabketab.core.domain.identity_login import LoginId
from hesabketab.core.domain.identity_policy import MembershipStatus, lock_after
from hesabketab.core.infra.tables_authz import PERMISSION, ROLE, ROLE_ASSIGNMENT, ROLE_PERMISSION
from hesabketab.core.infra.tables_identity import (
    APP_USER,
    AUTH_EVENT,
    LOGIN_IDENTIFIER,
    MEMBER_PIN,
    MEMBERSHIP,
    OTP_CHALLENGE,
    RECOVERY_CODE,
    USER_CREDENTIAL,
    USER_SESSION,
)
from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "HANDOFF_S",
    "RESOLVE_API_KEY",
    "Account",
    "Challenge",
    "FactorFailures",
    "ResolvedToken",
    "SessionRow",
    "TenantAccess",
    "bump_epoch",
    "close_challenge",
    "count_failure",
    "factor_failures",
    "insert_challenge",
    "insert_session",
    "live_sessions",
    "lock_account",
    "lock_challenge",
    "log_event",
    "named_by_inviter",
    "needs_second_factor",
    "read_account",
    "read_session",
    "recent_otp_failures",
    "reset_failures",
    "reset_pin",
    "resolve_login",
    "resolve_token",
    "revoke_handoffs_of",
    "revoke_sessions",
    "session_exists",
    "setting",
    "tenant_access",
    "update_session",
    "use_recovery_code",
    "verify_phone",
    "write_credential",
    "write_recovery_codes",
]

_MAX_USER_AGENT = 512
# مهلت نشستی که هنوز از میزبان دیگر برداشته نشده. کمترین مهلت بیکاری تنظیم‌پذیر ۳۰۰ ثانیه است، پس همین عدد نشان
# «در راه» هم هست
HANDOFF_S = 60


@dataclass(frozen=True, slots=True)
class ResolvedToken:
    ref_id: UUID
    user_id: UUID | None
    tenant_id: UUID | None
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ResolvedApiKey:
    tenant_id: UUID
    api_key_id: UUID


RESOLVE_API_KEY = DbFn("core.auth_resolve_api_key", {"p_prefix": Text()}, ResolvedApiKey, many=True)
RESOLVE_LOGIN = DbFn("core.auth_resolve_login", {"p_kind": Text(), "p_value": Text()}, UUID)
RESOLVE_TOKEN = DbFn(
    "core.auth_resolve_token", {"p_kind": Text(), "p_token_hash": LargeBinary()}, ResolvedToken, many=True
)
SETTING_EFFECTIVE = DbFn("core.setting_effective", {"p_key": Text()}, dict)


async def resolve_login(uow: UnitOfWork, login: LoginId | None) -> UUID | None:
    """کاربر فعال این شناسهٔ تأییدشده. شناسهٔ بدشکل هم همان جست‌وجو را می‌کند تا زمان پاسخ یکی بماند."""
    kind, value = (login.kind, login.value) if login is not None else ("username", "")
    return await call_one(uow, RESOLVE_LOGIN, p_kind=kind, p_value=value)


async def resolve_token(uow: UnitOfWork, kind: str, token_hash: bytes) -> ResolvedToken | None:
    rows = await call_many(uow, RESOLVE_TOKEN, p_kind=kind, p_token_hash=token_hash)
    return rows[0] if rows else None


async def setting(uow: UnitOfWork, key: str) -> Any:
    """مقدار مؤثر تنظیم `core.security.*` برای مستأجر زمینه (یا پیش‌فرض، بی مستأجر)."""
    return await call_one(uow, SETTING_EFFECTIVE, p_key=f"core.security.{key}")


# ---------------------------------------------------------------- کاربر و رمز


@dataclass(frozen=True, slots=True)
class Account:
    """وضعیت امنیتی یک کاربر. رازها در repr نمی‌آیند."""

    user_id: UUID
    security_epoch: int
    mfa_required: bool
    locale: str
    now: datetime
    password_hash: str | None = field(repr=False)
    must_change_password: bool
    failed_count: int
    locked_until: datetime | None
    totp_secret_enc: bytes | None = field(repr=False)
    totp_enabled_at: datetime | None
    totp_last_step: int | None
    phone: str | None = field(repr=False)
    has_recovery_codes: bool

    @property
    def locked(self) -> bool:
        return self.locked_until is not None and self.locked_until > self.now

    @property
    def totp_enabled(self) -> bool:
        return self.totp_enabled_at is not None


_PHONE = (
    select(LOGIN_IDENTIFIER.c.value)
    .where(
        LOGIN_IDENTIFIER.c.user_id == APP_USER.c.id,
        LOGIN_IDENTIFIER.c.kind == "phone",
        LOGIN_IDENTIFIER.c.verified_at.is_not(None),
    )
    .order_by(LOGIN_IDENTIFIER.c.is_primary.desc(), LOGIN_IDENTIFIER.c.created_at)
    .limit(1)
    .scalar_subquery()
)
_ACCOUNT = select(
    APP_USER.c.id.label("user_id"),
    APP_USER.c.security_epoch,
    APP_USER.c.mfa_required,
    APP_USER.c.locale,
    func.now().label("now"),
    USER_CREDENTIAL.c.password_hash,
    func.coalesce(USER_CREDENTIAL.c.must_change_password, False).label("must_change_password"),
    func.coalesce(USER_CREDENTIAL.c.failed_count, 0).label("failed_count"),
    USER_CREDENTIAL.c.locked_until,
    USER_CREDENTIAL.c.totp_secret_enc,
    USER_CREDENTIAL.c.totp_enabled_at,
    USER_CREDENTIAL.c.totp_last_step,
    _PHONE.label("phone"),
    exists()
    .where(RECOVERY_CODE.c.user_id == APP_USER.c.id, RECOVERY_CODE.c.used_at.is_(None))
    .label("has_recovery_codes"),
).select_from(APP_USER.outerjoin(USER_CREDENTIAL, USER_CREDENTIAL.c.user_id == APP_USER.c.id))


async def read_account(uow: UnitOfWork, user_id: UUID) -> Account | None:
    stmt = _ACCOUNT.where(APP_USER.c.id == user_id, APP_USER.c.kind == "human", APP_USER.c.status == "active")
    row = (await uow.session.execute(stmt)).mappings().one_or_none()
    return Account(**row) if row is not None else None


async def lock_account(uow: UnitOfWork, user_id: UUID) -> Account | None:
    """قفل کاربر و سپس خواندن تازه: همهٔ سنجش‌های رمز و کد یک کاربر پشت سر هم می‌شوند (دو شکست هم‌زمان دو تا شمرده
    می‌شود). دو دستور است، چون خواندن در همان دستور قفل، رمز پیش از قفل را می‌دید."""
    await uow.session.execute(select(APP_USER.c.id).where(APP_USER.c.id == user_id).with_for_update(key_share=True))
    return await read_account(uow, user_id)


# شمارندهٔ ورود با رمز. فقط ورود با رمز را می‌بندد؛ عامل دوم و نشست باز `factor_failures` دارند
async def count_failure(uow: UnitOfWork, user_id: UUID, *, failed_count: int, lock: timedelta | None) -> None:
    """برای کاربر ناشناخته هم همین دستور اجرا می‌شود و هیچ ردیفی را عوض نمی‌کند."""
    locked_until = func.now() + lock if lock is not None else USER_CREDENTIAL.c.locked_until
    await uow.session.execute(
        update(USER_CREDENTIAL)
        .where(USER_CREDENTIAL.c.user_id == user_id)
        .values(failed_count=failed_count, locked_until=locked_until)
    )


async def reset_failures(uow: UnitOfWork, user_id: UUID) -> None:
    await uow.session.execute(
        update(USER_CREDENTIAL)
        .where(USER_CREDENTIAL.c.user_id == user_id, USER_CREDENTIAL.c.failed_count > 0)
        .values(failed_count=0, locked_until=None)
    )


_FACTOR_WINDOW = timedelta(hours=24)
_FACTOR_ROWS = 20  # از شکست یازدهم مدت قفل بیشتر نمی‌شود
_FACTOR_PROVEN = ("mfa_succeeded", "recovery_used", "password_changed", "totp_enabled")


@dataclass(frozen=True, slots=True)
class FactorFailures:
    """پاسخ‌های نادرست پیاپی عامل دوم یا رمز کنونی، از آخرین پاسخ درست."""

    count: int
    locked: bool


async def factor_failures(uow: UnitOfWork, user_id: UUID, *, signed_in: bool) -> FactorFailures:
    """دو شمارندهٔ جدا از قفل ورود با رمز، چون شمارهٔ کسی را همه دارند و غریبه نباید عامل دوم یا نشست باز او را ببندد:
    `signed_in=True` همهٔ نشست‌های باز کاربر، False دارندگان بلیت پس از عامل نخست. منبع، رخدادهای امنیتی خود کاربر است؛
    قفل حساب پیش از این گرفته شده، پس ترتیب `id` همان ترتیب پاسخ‌هاست."""
    e = AUTH_EVENT.c
    stmt = (
        select(e.event, e.occurred_at, func.now().label("now"))
        .where(
            e.user_id == user_id,
            e.occurred_at > func.now() - _FACTOR_WINDOW,
            e.session_id.is_not(None) if signed_in else e.session_id.is_(None),
            or_(e.event.in_(_FACTOR_PROVEN), and_(e.event == "mfa_failed", e.details.contains({"counted": True}))),
        )
        .order_by(e.id.desc())
        .limit(_FACTOR_ROWS)
    )
    rows = (await uow.session.execute(stmt)).all()
    failed = list(takewhile(lambda row: row.event == "mfa_failed", rows))
    lock = lock_after(len(failed))
    locked = lock is not None and failed[0].now < failed[0].occurred_at + lock
    return FactorFailures(len(failed), locked)


async def write_credential(uow: UnitOfWork, user_id: UUID, values: Mapping[str, Any]) -> None:
    """ردیف رمز و TOTP کاربر؛ کاربری که با کد پیامکی آمده هنوز ردیفی ندارد. درج و ویرایش جداست: در `ON CONFLICT` قاعدهٔ
    `CHECK` روی ردیف نیمه‌پر پیشنهادی هم سنجیده می‌شد."""
    await uow.session.execute(pg_insert(USER_CREDENTIAL).values(user_id=user_id).on_conflict_do_nothing())
    await uow.session.execute(update(USER_CREDENTIAL).where(USER_CREDENTIAL.c.user_id == user_id).values(dict(values)))


async def verify_phone(uow: UnitOfWork, user_id: UUID, phone: str) -> None:
    """کاربر مالک این شماره است. اگر کاربر دیگری همان شماره را زودتر تأیید کرده باشد خطای یکتایی است (INV-IAM-02)."""
    first = select(LOGIN_IDENTIFIER.c.id).where(
        LOGIN_IDENTIFIER.c.user_id == user_id,
        LOGIN_IDENTIFIER.c.verified_at.is_not(None),
        LOGIN_IDENTIFIER.c.is_primary,
    )
    has_primary = await uow.session.scalar(first.limit(1)) is not None
    await uow.session.execute(
        update(LOGIN_IDENTIFIER)
        .where(
            LOGIN_IDENTIFIER.c.user_id == user_id,
            LOGIN_IDENTIFIER.c.kind == "phone",
            LOGIN_IDENTIFIER.c.value == phone,
            LOGIN_IDENTIFIER.c.verified_at.is_(None),
        )
        .values(verified_at=func.now(), is_primary=not has_primary)
    )


async def named_by_inviter(uow: UnitOfWork, user_id: UUID) -> bool:
    """حسابی که یک دعوت ساخته و هنوز هیچ دعوتی را نپذیرفته است: نامش را نخستین دعوت‌کننده نوشته، نه خودش. تراکنش بی
    مستأجر است تا عضویت‌های همهٔ کسب‌وکارها دیده شود."""
    joined = exists().where(MEMBERSHIP.c.user_id == APP_USER.c.id, MEMBERSHIP.c.joined_at.is_not(None))
    stmt = select(APP_USER.c.id).where(APP_USER.c.id == user_id, APP_USER.c.created_via == "invitation", ~joined)
    return await uow.session.scalar(stmt) is not None


async def bump_epoch(uow: UnitOfWork, user_id: UUID) -> None:
    """همهٔ نشست‌ها و بلیت‌های پیشین کاربر همان لحظه بی‌اعتبار می‌شوند (INV-IAM-05)."""
    await uow.session.execute(
        update(APP_USER).where(APP_USER.c.id == user_id).values(security_epoch=APP_USER.c.security_epoch + 1)
    )


async def write_recovery_codes(uow: UnitOfWork, user_id: UUID, hashes: Collection[bytes]) -> None:
    """نسل تازه جای همهٔ کدهای پیشین را می‌گیرد. فهرست خالی یعنی بی کد بازیابی."""
    last = await uow.session.scalar(
        select(func.max(RECOVERY_CODE.c.generation)).where(RECOVERY_CODE.c.user_id == user_id)
    )
    await uow.session.execute(delete(RECOVERY_CODE).where(RECOVERY_CODE.c.user_id == user_id))
    if hashes:
        generation = (last or 0) + 1
        rows = [{"user_id": user_id, "generation": generation, "code_hash": h} for h in hashes]
        await uow.session.execute(insert(RECOVERY_CODE), rows)


async def use_recovery_code(uow: UnitOfWork, user_id: UUID, code_hash: bytes) -> bool:
    """هر کد یک بار؛ از دو درخواست هم‌زمان فقط یکی ردیف را عوض می‌کند."""
    result = await uow.session.execute(
        update(RECOVERY_CODE)
        .where(
            RECOVERY_CODE.c.user_id == user_id,
            RECOVERY_CODE.c.code_hash == code_hash,
            RECOVERY_CODE.c.used_at.is_(None),
        )
        .values(used_at=func.now())
        .returning(RECOVERY_CODE.c.id)
    )
    return result.one_or_none() is not None


# ---------------------------------------------------------------- عضویت کاربر در مستأجر زمینه


@dataclass(frozen=True, slots=True)
class TenantAccess:
    """آنچه ورود به یک مستأجر لازم دارد."""

    membership_id: UUID | None  # None: عضو فعال نیست
    mfa_required: bool
    idle_s: int
    absolute_s: int
    password_min_length: int
    pin_failures: int = 0


def _privileged() -> Any:
    """مالک، یا عضوی با نقشی که مجوز `critical` می‌دهد."""
    critical = exists().where(
        ROLE_PERMISSION.c.tenant_id == ROLE.c.tenant_id,
        ROLE_PERMISSION.c.role_id == ROLE.c.id,
        ROLE_PERMISSION.c.permission_code == PERMISSION.c.code,
        PERMISSION.c.risk == "critical",
    )
    return or_(
        MEMBERSHIP.c.is_owner,
        exists().where(
            ROLE_ASSIGNMENT.c.tenant_id == MEMBERSHIP.c.tenant_id,
            ROLE_ASSIGNMENT.c.membership_id == MEMBERSHIP.c.id,
            ROLE_ASSIGNMENT.c.revoked_at.is_(None),
            ROLE_ASSIGNMENT.c.valid_from <= func.now(),
            or_(ROLE_ASSIGNMENT.c.valid_to.is_(None), ROLE_ASSIGNMENT.c.valid_to > func.now()),
            ROLE.c.tenant_id == ROLE_ASSIGNMENT.c.tenant_id,
            ROLE.c.id == ROLE_ASSIGNMENT.c.role_id,
            ROLE.c.is_active,
            or_(ROLE.c.grants_all, critical),
        ),
    )


async def _active_membership(uow: UnitOfWork, user_id: UUID) -> RowMapping | None:
    pin_failures = select(MEMBER_PIN.c.failed_count).where(MEMBER_PIN.c.membership_id == MEMBERSHIP.c.id)
    stmt = select(
        MEMBERSHIP.c.id,
        or_(MEMBERSHIP.c.mfa_required, _privileged()).label("mfa_required"),
        func.coalesce(pin_failures.scalar_subquery(), 0).label("pin_failures"),
    ).where(
        MEMBERSHIP.c.tenant_id == uow.tenant_id,
        MEMBERSHIP.c.user_id == user_id,
        MEMBERSHIP.c.status == MembershipStatus.ACTIVE.value,
    )
    return (await uow.session.execute(stmt)).mappings().one_or_none()


async def tenant_access(uow: UnitOfWork, user_id: UUID) -> TenantAccess:
    member = await _active_membership(uow, user_id)
    by_setting = bool(await setting(uow, "mfa_required"))
    return TenantAccess(
        membership_id=member["id"] if member is not None else None,
        mfa_required=by_setting or (member is not None and member["mfa_required"]),
        idle_s=int(await setting(uow, "session_idle_s")),
        absolute_s=int(await setting(uow, "session_absolute_s")),
        password_min_length=int(await setting(uow, "password_min_length")),
        pin_failures=member["pin_failures"] if member is not None else 0,
    )


async def reset_pin(uow: UnitOfWork, membership_id: UUID) -> None:
    """ورود با رمز قفل PIN همان عضو را باز می‌کند."""
    await uow.session.execute(
        update(MEMBER_PIN)
        .where(MEMBER_PIN.c.membership_id == membership_id, MEMBER_PIN.c.failed_count > 0)
        .values(failed_count=0, locked_until=None)
    )


async def needs_second_factor(uow: UnitOfWork, user_id: UUID) -> bool:
    """همان قاعدهٔ `tenant_access` برای نشستی که عامل دوم ندارد؛ در هر جست‌وجوی تازهٔ نشست سنجیده می‌شود."""
    member = await _active_membership(uow, user_id)
    by_user = await uow.session.scalar(select(APP_USER.c.mfa_required).where(APP_USER.c.id == user_id))
    return bool(by_user) or (member is not None and member["mfa_required"]) or bool(await setting(uow, "mfa_required"))


# ---------------------------------------------------------------- نشست


@dataclass(frozen=True, slots=True)
class SessionRow:
    id: UUID
    user_id: UUID
    active_tenant_id: UUID | None
    device_id: UUID | None
    client_kind: str
    amr: tuple[str, ...]
    auth_time: datetime
    mfa_at: datetime | None
    last_seen_at: datetime
    idle_timeout_seconds: int
    absolute_expires_at: datetime
    security_epoch: int
    now: datetime

    @property
    def strong(self) -> bool:
        """دو عامل داده شده است: عامل دوم، یا PIN کنار کلید دستگاه."""
        return self.mfa_at is not None or self.device_id is not None

    @property
    def expires_at(self) -> datetime:
        return min(self.absolute_expires_at, self.last_seen_at + timedelta(seconds=self.idle_timeout_seconds))


_SESSION_COLUMNS = tuple(USER_SESSION.c[f] for f in SessionRow.__dataclass_fields__ if f != "now")
_LIVE = and_(
    USER_SESSION.c.revoked_at.is_(None),
    USER_SESSION.c.absolute_expires_at > func.now(),
    USER_SESSION.c.last_seen_at + USER_SESSION.c.idle_timeout_seconds * text("interval '1 second'") > func.now(),
)


def _session(row: RowMapping | None) -> SessionRow | None:
    return SessionRow(**{**row, "amr": tuple(row["amr"])}) if row is not None else None


async def read_session(uow: UnitOfWork, session_id: UUID, *, lock: bool = False) -> SessionRow | None:
    """نشست زندهٔ خود کاربر با epoch جاری."""
    stmt = select(*_SESSION_COLUMNS, func.now().label("now")).where(
        USER_SESSION.c.id == session_id,
        _LIVE,
        USER_SESSION.c.security_epoch
        == select(APP_USER.c.security_epoch).where(APP_USER.c.id == USER_SESSION.c.user_id).scalar_subquery(),
    )
    if lock:
        stmt = stmt.with_for_update(of=USER_SESSION)
    return _session((await uow.session.execute(stmt)).mappings().one_or_none())


def live_sessions(user_id: UUID) -> Select[Any]:
    """نشست‌های باز کاربر، برای فهرست خود او. نشستی که هنوز از میزبان دیگر برداشته نشده در فهرست نیست."""
    s = USER_SESSION.c
    epoch = select(APP_USER.c.security_epoch).where(APP_USER.c.id == s.user_id).scalar_subquery()
    return select(
        s.id,
        s.client_kind,
        func.host(s.ip).label("ip"),
        s.user_agent,
        s.created_at,
        s.last_seen_at,
        s.absolute_expires_at.label("expires_at"),
    ).where(s.user_id == user_id, _LIVE, s.security_epoch == epoch, s.idle_timeout_seconds != HANDOFF_S)


async def insert_session(uow: UnitOfWork, values: Mapping[str, Any], *, lifetime: timedelta) -> SessionRow:
    """نشست تازه؛ `security_epoch` را تریگر از کاربر می‌گذارد. شناسهٔ تکراری (بلیت دوباره مصرف‌شده) خطای یکتایی است."""
    result = await uow.session.execute(
        insert(USER_SESSION)
        .values(
            absolute_expires_at=func.now() + lifetime,
            ip=uow.ctx.ip,
            user_agent=_user_agent(uow),
            **values,
        )
        .returning(*_SESSION_COLUMNS, func.now().label("now"))
    )
    row = _session(result.mappings().one())
    assert row is not None  # noqa: S101 — RETURNING همیشه ردیف درج‌شده را می‌دهد
    return row


async def session_exists(uow: UnitOfWork, session_id: UUID) -> bool:
    return await uow.session.scalar(select(USER_SESSION.c.id).where(USER_SESSION.c.id == session_id)) is not None


async def update_session(
    uow: UnitOfWork, session_id: UUID, values: Mapping[str, Any], *, token_hash: bytes | None = None
) -> SessionRow | None:
    """نشست زنده را عوض می‌کند. `token_hash` توکن کنونی است: از دو چرخش هم‌زمان فقط اولی ردیف را پیدا می‌کند."""
    stmt = (
        update(USER_SESSION)
        .where(
            USER_SESSION.c.id == session_id,
            _LIVE,
            USER_SESSION.c.token_hash == token_hash if token_hash is not None else true(),
        )
        .values(dict(values))
        .returning(*_SESSION_COLUMNS, func.now().label("now"))
    )
    return _session((await uow.session.execute(stmt)).mappings().one_or_none())


async def revoke_sessions(
    uow: UnitOfWork,
    user_id: UUID,
    reason: str,
    *,
    only: UUID | None = None,
    besides: UUID | None = None,
    tenant_id: UUID | None = None,
) -> list[UUID]:
    """نشست‌های باز کاربر را باطل می‌کند و شناسه‌شان را برمی‌گرداند. `tenant_id`: فقط نشست‌های آن کسب‌وکار."""
    stmt = (
        update(USER_SESSION)
        .where(
            USER_SESSION.c.user_id == user_id,
            USER_SESSION.c.revoked_at.is_(None),
            USER_SESSION.c.id == only if only is not None else true(),
            USER_SESSION.c.id != besides if besides is not None else true(),
            USER_SESSION.c.active_tenant_id == tenant_id if tenant_id is not None else true(),
        )
        .values(revoked_at=func.now(), revoke_reason=reason)
        .returning(USER_SESSION.c.id)
    )
    return list((await uow.session.execute(stmt)).scalars())


async def revoke_handoffs_of(uow: UnitOfWork, user_id: UUID, session_id: UUID) -> None:
    """نشست‌های در راه کسب‌وکارهای دیگر که از همین ورود ساخته شده‌اند. نشان مشترکشان `auth_time` است، چون تحویل آن را
    بی تغییر می‌برد."""
    source = USER_SESSION.alias("source")
    born = select(source.c.auth_time).where(source.c.id == session_id, source.c.user_id == user_id).scalar_subquery()
    await uow.session.execute(
        update(USER_SESSION)
        .where(
            USER_SESSION.c.user_id == user_id,
            USER_SESSION.c.revoked_at.is_(None),
            USER_SESSION.c.idle_timeout_seconds == HANDOFF_S,
            USER_SESSION.c.auth_time == born,
        )
        .values(revoked_at=func.now(), revoke_reason="source_ended")
    )


# ---------------------------------------------------------------- کد یک‌بارمصرف و رخداد امنیتی

# همان شرط core.otp_challenge_guard برای مصرف: درست در ثانیهٔ ۱۲۰ کد دیگر معتبر نیست
_OPEN_CHALLENGE = and_(
    OTP_CHALLENGE.c.consumed_at.is_(None),
    OTP_CHALLENGE.c.expires_at > func.now(),
    OTP_CHALLENGE.c.attempts < OTP_CHALLENGE.c.max_attempts,
)


@dataclass(frozen=True, slots=True)
class Challenge:
    purpose: str
    destination: str = field(repr=False)
    code_hash: bytes = field(repr=False)
    open: bool


async def lock_challenge(uow: UnitOfWork, challenge_id: UUID) -> Challenge | None:
    """کد تازه کدهای پیشین همان کار را از اعتبار می‌اندازد. ردیف کهنه «مصرف‌شده» نشان نمی‌خورد، چون پایگاه داده کد
    مصرف‌شده را گواه مالکیت شماره می‌داند (`uli_guard`)."""
    newer = OTP_CHALLENGE.alias("newer")
    replaced = exists().where(
        newer.c.user_id == OTP_CHALLENGE.c.user_id,
        newer.c.purpose == OTP_CHALLENGE.c.purpose,
        newer.c.created_at > OTP_CHALLENGE.c.created_at,
    )
    stmt = select(
        OTP_CHALLENGE.c.purpose,
        OTP_CHALLENGE.c.destination,
        OTP_CHALLENGE.c.code_hash,
        and_(_OPEN_CHALLENGE, ~replaced).label("open"),
    ).where(OTP_CHALLENGE.c.id == challenge_id)
    row = (await uow.session.execute(stmt.with_for_update())).mappings().one_or_none()
    return Challenge(**row) if row is not None else None


async def recent_otp_failures(uow: UnitOfWork, user_id: UUID, purpose: str) -> int:
    """کدهای نادرست یک ساعت گذشته روی همهٔ challengeهای همین کار. کد ورود را هر کسی با شماره می‌گیرد، پس شکست آن کد
    عامل دوم را نمی‌بندد."""
    count = await uow.session.scalar(
        select(func.coalesce(func.sum(OTP_CHALLENGE.c.attempts), 0)).where(
            OTP_CHALLENGE.c.user_id == user_id,
            OTP_CHALLENGE.c.purpose == purpose,
            OTP_CHALLENGE.c.created_at > func.now() - timedelta(hours=1),
        )
    )
    return int(count or 0)


async def close_challenge(uow: UnitOfWork, challenge_id: UUID, *, correct: bool) -> None:
    """کد درست challenge را مصرف می‌کند و کد نادرست یک تلاش آن را."""
    values = {"consumed_at": func.now()} if correct else {"attempts": OTP_CHALLENGE.c.attempts + 1}
    await uow.session.execute(
        update(OTP_CHALLENGE).where(OTP_CHALLENGE.c.id == challenge_id, _OPEN_CHALLENGE).values(**values)
    )


async def insert_challenge(uow: UnitOfWork, values: Mapping[str, Any], *, ttl: timedelta) -> None:
    await uow.session.execute(insert(OTP_CHALLENGE).values(expires_at=func.now() + ttl, ip=uow.ctx.ip, **values))


async def log_event(
    uow: UnitOfWork,
    event: str,
    *,
    user_id: UUID | None,
    session_id: UUID | None = None,
    device_id: UUID | None = None,
    tenant_id: UUID | None = None,
    login_hint: bytes | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """رخداد امنیتی. شماره، نام کاربری و کد هرگز در آن نیست؛ شناسهٔ ورود فقط HMAC است."""
    await uow.session.execute(
        insert(AUTH_EVENT).values(
            user_id=user_id,
            context_tenant_id=tenant_id,
            event=event,
            session_id=session_id,
            device_id=device_id,
            login_hint_hash=login_hint,
            ip=uow.ctx.ip,
            user_agent=_user_agent(uow),
            details=literal(dict(details or {}), JSONB),
        )
    )


def _user_agent(uow: UnitOfWork) -> str | None:
    agent = uow.ctx.user_agent
    return replace_unstorable(agent[:_MAX_USER_AGENT]) if agent else None
