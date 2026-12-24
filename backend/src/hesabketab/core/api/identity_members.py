"""عضویت در کسب‌وکار: دعوت، پذیرش، تعلیق، حذف و مالکیت (۰۲ §۵.۱؛ INV-IAM-07، ۰۸، ۱۵ و INV-TEN-09).

کارهای مدیریت اعضا «بحرانی»‌اند: عامل دوم تازه می‌خواهند و نشست و عضویت کنشگر را دوباره از پایگاه داده می‌خوانند.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import Select, exists, func, select, update

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import AuthzChanged, MemberInvited, MemberJoined, MemberRemoved, MemberSuspended
from hesabketab.core.api.authz import begin_access_change
from hesabketab.core.api.authz_roles import RoleService
from hesabketab.core.api.authz_sod import SodConflictOut, SodService, sod_warnings
from hesabketab.core.api.identity_sessions import actor_id, require_live_actor
from hesabketab.core.api.notifications import business_locale
from hesabketab.core.api.notifications_identity import (
    email_available,
    reserve_invitation_sms,
    send_invitation_email,
    settle_invitation_sms,
)
from hesabketab.core.domain.identity_login import mask_login, normalize_phone, parse_login
from hesabketab.core.domain.identity_names import DisplayName
from hesabketab.core.domain.identity_policy import MEMBERSHIP_TRANSITIONS, MembershipStatus
from hesabketab.core.domain.identity_secrets import INVITATION as INVITATION_TOKEN
from hesabketab.core.domain.identity_secrets import new_token, sha256
from hesabketab.core.infra.authz_roles import find_roles, lock_authz
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_invitations import find_open_invitation, revoke_invitations
from hesabketab.core.infra.identity_members import (
    Ended,
    Member,
    insert_invitation,
    invite_member,
    is_active_owner,
    lock_invited_to,
    lock_member,
    lock_number,
    member_listing,
    own_invited_membership,
    read_member,
    set_member,
    strip_privileges,
)
from hesabketab.core.infra.identity_runtime import Charges, IdentityRuntime, identity_runtime
from hesabketab.core.infra.tables_identity import INVITATION, LOGIN_IDENTIFIER, MEMBERSHIP
from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ratelimit import RateClass, RatePolicy

__all__ = [
    "InvitationOut",
    "InviteMember",
    "MemberKind",
    "MemberOut",
    "MemberPatch",
    "MemberService",
    "MembershipStatus",
]

MemberKind = Literal["human", "service"]
_IDENTIFIED = frozenset({MembershipStatus.ACTIVE.value, MembershipStatus.SUSPENDED.value})
_INVITATION_TTL = timedelta(days=7)
# هر دعوت پیامکی به شمارهٔ دلخواه است؛ این سقف بمباران پیامکی و آزمودن انبوه شماره‌ها را می‌بندد
INVITATIONS_PER_WORKSPACE = RatePolicy(30, 3600)


class InviteMember(Dto):
    phone: str = Field(max_length=40, examples=["09121234567"], description="Mobile number; the invitation goes there.")
    display_name: DisplayName = Field(description="Used only when this number has no account yet.")
    role_ids: list[UUID] = Field(
        default_factory=list,
        max_length=20,
        description="Roles the member gets on acceptance, without a scope limit. Needs `core.role.assign`.",
    )
    channel: Literal["sms", "email"] = Field(
        default="sms", description="How the link is sent. The member still confirms the mobile number with a code."
    )
    email: str | None = Field(default=None, max_length=254, description="Only with `channel=email`; it is not stored.")

    @model_validator(mode="after")
    def _address_of_channel(self) -> Self:
        if (self.channel == "email") != (self.email is not None):
            raise ValueError("email goes with channel=email")
        return self


class InvitationOut(Dto):
    id: UUID
    membership_id: UUID
    expires_at: datetime
    warnings: list[SodConflictOut] = Field(
        description="Separation-of-duties rules of kind `warn` that the roles of this invitation break."
    )


class MemberOut(Dto):
    """کسی که هنوز دعوت را نپذیرفته، یا حذف شده، نه نام دارد و نه شناسهٔ کاربر: شناسه زمان ساخت حساب را در خود دارد و
    وجود حساب او در کسب‌وکارهای دیگر را لو می‌داد."""

    id: UUID
    user_id: UUID | None = Field(description="Null until the person accepts, and after removal.")
    kind: MemberKind = "human"
    display_name: str | None
    status: MembershipStatus
    is_owner: bool
    phone: str | None
    email: str | None
    contact_masked: bool = Field(description="True without `core.member.contact.read`: only part of it is shown.")
    has_pin: bool
    joined_at: datetime | None
    created_at: datetime
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[str, Any], *, with_contact: bool) -> Self:
        values = dict(row)
        if not with_contact:
            values["phone"] = mask_login("phone", values["phone"]) if values["phone"] else None
            values["email"] = mask_login("email", values["email"]) if values["email"] else None
        values["kind"] = values["kind"] or "human"
        if values["status"] not in _IDENTIFIED:
            values["user_id"] = None
        return cls(**values, contact_masked=not with_contact)


class MemberPatch(Dto):
    """یک تغییر در هر درخواست."""

    status: Literal["active", "suspended", "removed"] | None = None
    ownership: Literal["grant", "revoke", "transfer"] | None = Field(
        default=None, description="`transfer` makes the member an owner and ends your own ownership in one step."
    )

    @model_validator(mode="after")
    def _one_change(self) -> Self:
        if (self.status is None) == (self.ownership is None):
            raise ValueError("give either status or ownership")
        return self


class MemberService:
    def __init__(self) -> None:
        self._roles = RoleService()
        self._sod = SodService()

    # ------------------------------------------------------------ خواندن

    def list_members(self, uow: UnitOfWork) -> Select[Any]:
        return member_listing(uow.tenant_id)

    async def may_read_contact(self, uow: UnitOfWork) -> bool:
        return await current_authorizer().holds(uow, "core.member.contact.read", ScopeRef())

    async def get(self, uow: UnitOfWork, membership_id: UUID) -> MemberOut:
        row = await read_member(uow, membership_id)
        return MemberOut.from_row(row, with_contact=await self.may_read_contact(uow))

    # ------------------------------------------------------------ دعوت

    async def invite(self, uow: UnitOfWork, cmd: InviteMember, charges: Charges | None = None) -> UUID:
        """شناسهٔ دعوت. پیوند پس از COMMIT پیامک می‌شود و به‌تنهایی بس نیست: پذیرش کد پیامکی همان شماره را می‌خواهد.

        دعوت با نقش یعنی دادن دسترسی و کار بحرانی است. `charges` میان تلاش‌های یک درخواست مشترک است تا سقف پیامک یک بار
        شمرده شود."""
        rt = identity_runtime()
        rt.sms.require()
        if cmd.role_ids:
            by = await begin_access_change(uow, None)
        else:
            await require_live_actor(uow)
            by = actor_id(uow)
        phone = normalize_phone(cmd.phone)
        if phone is None:
            error = FieldError(pointer="/phone", code=ErrorCode.IDENTITY_PHONE_INVALID)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        email = _email(cmd)
        warnings = await self._roles.check_new_member(uow, cmd.role_ids) if cmd.role_ids else []
        charges = charges or Charges()
        await charges.limit(RateClass.AUTH_OTP_SEND, f"invitation:{phone}")
        await charges.limit(
            RateClass.AUTH_OTP_SEND, "invitations", tenant_id=uow.tenant_id, policy=INVITATIONS_PER_WORKSPACE
        )
        await lock_number(uow, phone)
        membership_id = await invite_member(uow, "phone", phone, cmd.display_name)
        member = await lock_member(uow, membership_id)
        if member.status is not MembershipStatus.INVITED:
            raise ProblemError(ErrorCode.MEMBER_ALREADY_MEMBER)
        await revoke_invitations(uow, INVITATION.c.membership_id == membership_id)  # پیوند پیشین دیگر کار نمی‌کند
        for stale in await lock_invited_to(uow, phone, besides=membership_id):  # صاحب شماره حالا حساب واقعی دارد
            await self._retire(uow, stale, by=by, moved_to=membership_id)
        token = new_token(INVITATION_TOKEN)
        values = {
            "membership_id": membership_id,
            "channel": cmd.channel,
            "destination": phone,  # شماره‌ای که هنگام پذیرش کد می‌گیرد، در هر دو کانال
            "token_hash": sha256(token),
            "role_ids": list(dict.fromkeys(cmd.role_ids)),
            "created_by": by,
        }
        invitation_id = await insert_invitation(uow, values, ttl=_INVITATION_TTL)
        broken = {"sod_warnings": [c.rule_code for c in warnings]} if warnings else {}
        _record(uow, member, "invited", {"invitation_id": invitation_id, "role_ids": cmd.role_ids, **broken})
        event = MemberInvited(membership_id=membership_id)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=membership_id)
        link = _link(rt, uow, invitation_id, token)
        tenant = uow.ctx.tenant
        assert tenant is not None  # noqa: S101 — uow.tenant_id پیش از این خوانده شده است
        locale = await business_locale(uow)
        if email is None:
            await reserve_invitation_sms(uow, invitation_id, link, recipient=member.user_id)

        async def send() -> None:
            if email is not None:
                rt.sms.spawn(_mail(email, link, invitation_id, locale))
            else:
                rt.sms.spawn(_deliver(rt, tenant, phone, link, invitation_id))

        uow.run_after_commit(send)
        return invitation_id

    async def invitation(self, uow: UnitOfWork, invitation_id: UUID) -> InvitationOut:
        i = INVITATION.c
        stmt = select(i.id, i.membership_id, i.expires_at, i.role_ids).where(i.id == invitation_id)
        row = (await uow.session.execute(stmt)).one()
        roles = await find_roles(uow, row.role_ids) if row.role_ids else []
        warnings = await self._roles.conflicts_between(uow, roles)
        return InvitationOut(id=row.id, membership_id=row.membership_id, expires_at=row.expires_at, warnings=warnings)

    async def accept(self, uow: UnitOfWork, invitation_id: UUID, token: str) -> UUID:
        """کاربر دعوت‌شده عضو فعال می‌شود و نقش‌های دعوت را می‌گیرد. تراکنش، مستأجر میزبان و هویت خود او را دارد.

        دعوت از آنِ صاحب شماره است، نه کاربر موقتی که هنگام دعوت ساخته شد: اگر در این میان حساب دیگری همان شماره را تأیید
        کرده باشد، همان حساب عضو می‌شود."""
        user_id = actor_id(uow)
        seen = await find_open_invitation(uow, token_hash=sha256(token))
        if seen is None or seen.id != invitation_id:
            raise ProblemError(ErrorCode.MEMBER_INVITATION_INVALID)
        if not await _owns_number(uow, user_id, seen.destination):
            raise ProblemError(ErrorCode.MEMBER_NOT_INVITEE)
        await lock_authz(uow)
        await lock_number(uow, seen.destination)
        moved = seen.user_id != user_id
        if moved:
            own = await own_invited_membership(uow, beside=seen.membership_id, invited_by=seen.created_by)
        else:
            own = await lock_member(uow, seen.membership_id)
        found = await find_open_invitation(uow, token_hash=sha256(token), lock=True)
        if found is None:  # در انتظار قفل لغو یا پذیرفته شد
            raise ProblemError(ErrorCode.MEMBER_INVITATION_INVALID)
        if moved:
            await uow.session.execute(
                update(INVITATION).where(INVITATION.c.id == found.id).values(membership_id=own.id)
            )
            temporary = Member(found.membership_id, found.user_id, MembershipStatus.INVITED, is_owner=False)
            await self._retire(uow, temporary, by=user_id, moved_to=own.id)
        await uow.session.execute(
            update(MEMBERSHIP)
            .where(MEMBERSHIP.c.id == own.id, MEMBERSHIP.c.status == MembershipStatus.INVITED.value)
            .values(status=MembershipStatus.ACTIVE.value)
        )
        await uow.session.execute(update(INVITATION).where(INVITATION.c.id == found.id).values(accepted_at=func.now()))
        given = await self._roles.give(uow, own.id, found.role_ids, granted_by=found.created_by)
        member = Member(own.id, user_id, MembershipStatus.ACTIVE, is_owner=False)
        details = {"invitation_id": invitation_id, "role_assignment_ids": given.assignment_ids}
        if given.withheld_role_ids:
            details["withheld_role_ids"] = given.withheld_role_ids
        _record(uow, member, "joined", details)
        event = MemberJoined(membership_id=member.id, user_id=user_id)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=member.id)
        _authz_changed(uow, member)
        return member.id

    @staticmethod
    async def _retire(uow: UnitOfWork, temporary: Member, *, by: UUID, moved_to: UUID) -> None:
        """عضویت کاربر موقت کنار می‌رود، چون صاحب واقعی همان شماره با عضویت `moved_to` آمده است."""
        ended = await strip_privileges(uow, temporary, by=by, removed=True)
        await uow.session.execute(
            update(MEMBERSHIP).where(MEMBERSHIP.c.id == temporary.id).values(status=MembershipStatus.REMOVED.value)
        )
        changed = {"status": [temporary.status, MembershipStatus.REMOVED], "moved_to_membership_id": moved_to}
        _record(uow, temporary, "removed", {**changed, **ended.details()})
        event = MemberRemoved(membership_id=temporary.id, user_id=None)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=temporary.id)

    # ------------------------------------------------------------ وضعیت

    async def suspend(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        """نشست‌ها، کلیدها و PIN عضو از همین لحظه (در فرایندهای دیگر تا ۳۰ ثانیه) در این کسب‌وکار کار نمی‌کنند. مالکی که
        معلق شود دیگر مالک نیست."""
        member = await self._change(uow, membership_id, MembershipStatus.SUSPENDED, expected_version=expected_version)
        event = MemberSuspended(membership_id=member.id, user_id=member.user_id)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=member.id)

    async def reactivate(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        member = await self._change(uow, membership_id, MembershipStatus.ACTIVE, expected_version=expected_version)
        event = MemberJoined(membership_id=member.id, user_id=member.user_id)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=member.id)

    async def remove(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        """نقش‌ها، کلیدهای API و PIN هم پایان می‌یابد؛ دعوت دوبارهٔ همان شخص از صفر شروع می‌شود."""
        member = await self._change(uow, membership_id, MembershipStatus.REMOVED, expected_version=expected_version)
        joined = member.status is not MembershipStatus.INVITED
        event = MemberRemoved(membership_id=member.id, user_id=member.user_id if joined else None)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=member.id)

    async def _change(
        self, uow: UnitOfWork, membership_id: UUID, to: MembershipStatus, *, expected_version: int | None
    ) -> Member:
        by = await begin_access_change(uow, None, beside=membership_id)
        member = await lock_member(uow, membership_id)
        accepting = member.status is MembershipStatus.INVITED and to is MembershipStatus.ACTIVE
        if (member.status, to) not in MEMBERSHIP_TRANSITIONS or accepting:  # پذیرش فقط کار خود دعوت‌شده است
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        if member.is_owner and not await is_active_owner(uow, by):
            raise ProblemError(ErrorCode.MEMBER_OWNER_PROTECTED)
        if to is MembershipStatus.ACTIVE:  # نقش‌هایش با او برمی‌گردند، پس مثل دادن همان نقش‌هاست
            await self._roles.require_not_above(uow, member.id)
        values: dict[str, Any] = {"status": to.value}
        if member.is_owner:  # مالک همیشه عضو فعال است (INV-IAM-07)؛ بازگشت از تعلیق مالکیت را برنمی‌گرداند
            values["is_owner"] = False
        ended = Ended()
        changed: dict[str, Any] = {"status": [member.status, to]}
        if member.is_owner:
            changed["is_owner"] = [True, False]
        # بستن دسترسی هرگز به قاعدهٔ تفکیک وظیفه گیر نمی‌کند؛ ترکیبی که معافیت مالک پنهانش می‌کرد در ممیزی می‌ماند
        async with self._sod.watch(uow, [member.id] if member.is_owner else [], refuse=False) as found:
            if to is not MembershipStatus.ACTIVE:
                ended = await strip_privileges(uow, member, by=by, removed=to is MembershipStatus.REMOVED)
                changed |= ended.details()
            if member.is_owner:
                await self._roles.follow_ownership(uow, member.id, owner=False, by=by)
            await set_member(uow, member.id, values, expected_version=expected_version)
        changed |= sod_warnings(found)
        _record(uow, member, {"active": "reactivated"}.get(to.value, to.value), changed)
        _authz_changed(uow, member)
        _forget(uow, member.user_id, *ended.api_keys)
        return member

    # ------------------------------------------------------------ مالکیت

    async def grant_ownership(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        by = await self._guard_owner(uow, membership_id)
        await self._make_owner(uow, membership_id, by=by, expected_version=expected_version)

    async def revoke_ownership(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        """عضو می‌ماند و مالک نیست؛ فقط نقش‌های دیگرش می‌مانند. مالک آخر را پایگاه داده نگه می‌دارد، حتی اگر دو مالک هم‌زمان
        بروند (INV-IAM-07). اگر نقش‌های مانده با هم ممنوع باشند و فقط معافیت مالک جایشان داده بود، اول یکی پس گرفته
        می‌شود."""
        by = await self._guard_owner(uow, membership_id)
        member = await lock_member(uow, membership_id)
        if not member.is_owner:
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        async with self._sod.watch(uow, [member.id]) as found:
            await set_member(uow, member.id, {"is_owner": False}, expected_version=expected_version)
            await self._roles.follow_ownership(uow, member.id, owner=False, by=by)
        _record(uow, member, "ownership_revoked", {"is_owner": [True, False], **sod_warnings(found)})
        _authz_changed(uow, member)
        _forget(uow, member.user_id)

    async def transfer_ownership(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        """عضو مالک می‌شود و کنشگر دیگر نیست؛ هر دو با هم یا هیچ‌کدام."""
        by = await self._guard_owner(uow, membership_id)
        own = await uow.session.scalar(
            select(MEMBERSHIP.c.id).where(MEMBERSHIP.c.tenant_id == uow.tenant_id, MEMBERSHIP.c.user_id == by)
        )
        if own is None or own == membership_id:
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        await self._make_owner(uow, membership_id, by=by, expected_version=expected_version)
        async with self._sod.watch(uow, [own]) as found:
            await uow.session.execute(update(MEMBERSHIP).where(MEMBERSHIP.c.id == own).values(is_owner=False))
            await self._roles.follow_ownership(uow, own, owner=False, by=by)
        mine = Member(own, by, MembershipStatus.ACTIVE, is_owner=True)
        _record(uow, mine, "ownership_transferred", {"to_membership_id": membership_id, **sod_warnings(found)})
        _authz_changed(uow, mine)
        _forget(uow, by)

    async def _guard_owner(self, uow: UnitOfWork, membership_id: UUID) -> UUID:
        by = await begin_access_change(uow, None, beside=membership_id)
        if not await is_active_owner(uow, by):
            raise ProblemError(ErrorCode.MEMBER_OWNER_GRANT_FORBIDDEN)
        return by

    async def _make_owner(
        self, uow: UnitOfWork, membership_id: UUID, *, by: UUID, expected_version: int | None
    ) -> None:
        member = await lock_member(uow, membership_id)
        out = await self.get(uow, membership_id)
        if member.is_owner or member.status is not MembershipStatus.ACTIVE or out.kind != "human":
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        # مالک همهٔ مجوزها را دارد، پس هر قاعدهٔ بی معافیت مالک را می‌شکند. رد کردنش یعنی کسب‌وکار دیگر مالک تازه نداشت
        async with self._sod.watch(uow, [member.id], refuse=False) as found:
            await set_member(uow, member.id, {"is_owner": True}, expected_version=expected_version)
            await self._roles.follow_ownership(uow, member.id, owner=True, by=by)
        _record(uow, member, "ownership_granted", {"is_owner": [False, True], **sod_warnings(found)})
        _authz_changed(uow, member)
        _forget(uow, member.user_id)


def _record(uow: UnitOfWork, member: Member, action: str, details: Mapping[str, Any]) -> None:
    uow.record_audit(
        AuditEntry(
            action=f"core.member.{action}", resource_type="core.member", resource_id=member.id, details=dict(details)
        )
    )


def _authz_changed(uow: UnitOfWork, member: Member) -> None:
    event = AuthzChanged(scope="membership", ids=(member.id,))
    uow.record_event(event, aggregate_type="core.member", aggregate_id=member.id)


def _forget(uow: UnitOfWork, *owners: UUID) -> None:
    async def drop() -> None:
        CREDENTIALS.drop(*owners)

    uow.run_after_commit(drop)


async def _owns_number(uow: UnitOfWork, user_id: UUID, phone: str) -> bool:
    """شمارهٔ دعوت شناسهٔ تأییدشدهٔ خود همین کاربر است؛ پیوند لورفته به‌تنهایی کسی را عضو نمی‌کند."""
    i = LOGIN_IDENTIFIER.c
    stmt = select(exists().where(i.user_id == user_id, i.value == phone, i.verified_at.is_not(None)))
    return bool(await uow.session.scalar(stmt))


def _link(rt: IdentityRuntime, uow: UnitOfWork, invitation_id: UUID, token: str) -> str:
    """توکن پس از `#` است: مرورگر آن را به هیچ سروری نمی‌فرستد و در لاگ پراکسی نمی‌ماند."""
    tenant = uow.ctx.tenant
    assert tenant is not None  # noqa: S101 — uow.tenant_id پیش از این خوانده شده است
    host = f"https://{tenant.slug}.{rt.app_domain}" if rt.app_domain else ""
    return f"{host}/invitation/{invitation_id}#{token}"


async def _deliver(rt: IdentityRuntime, tenant: TenantRef, phone: str, link: str, invitation_id: UUID) -> None:
    sent = await rt.sms.deliver(phone, "invitation", {"link": link}, str(invitation_id))
    await settle_invitation_sms(tenant, invitation_id, sent=sent)


async def _mail(address: str, link: str, invitation_id: UUID, locale: str) -> None:
    await send_invitation_email(address, link, invitation_id, locale=locale)


def _email(cmd: InviteMember) -> str | None:
    if cmd.email is None:
        return None
    login = parse_login(cmd.email)
    if login is None or login.kind != "email":
        error = FieldError(pointer="/email", code=ErrorCode.VALIDATION_INVALID)
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
    if not email_available():
        raise ProblemError(ErrorCode.NOTIFICATION_CHANNEL_OFF)
    return login.value
