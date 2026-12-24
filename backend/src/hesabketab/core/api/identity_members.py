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
from hesabketab.core.api.identity_sessions import require_live_actor, require_recent_mfa
from hesabketab.core.domain.identity_login import mask_login, normalize_phone
from hesabketab.core.domain.identity_names import DisplayName
from hesabketab.core.domain.identity_policy import MEMBERSHIP_TRANSITIONS, MembershipStatus
from hesabketab.core.domain.identity_secrets import INVITATION as INVITATION_TOKEN
from hesabketab.core.domain.identity_secrets import new_token, sha256
from hesabketab.core.infra.identity_cache import CREDENTIALS
from hesabketab.core.infra.identity_invitations import find_open_invitation, revoke_invitations
from hesabketab.core.infra.identity_members import (
    Ended,
    Member,
    assign_roles,
    grantable_roles,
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
    "actor_id",
    "guard_critical",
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


class InvitationOut(Dto):
    id: UUID
    membership_id: UUID
    expires_at: datetime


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


def actor_id(uow: UnitOfWork) -> UUID:
    user_id = uow.ctx.principal.user_id
    if user_id is None:
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
    return user_id


async def guard_critical(uow: UnitOfWork, *, beside: UUID | None = None) -> UUID:
    """کنشگر کار بحرانی: عامل دوم در ۱۵ دقیقهٔ گذشته، نشست باز و عضویت فعال در همین لحظه. `beside`: عضویتی که همین کار
    عوض می‌کند (`require_live_actor`)."""
    require_recent_mfa(uow.ctx)
    await require_live_actor(uow, beside=beside)
    return actor_id(uow)


class MemberService:
    # ------------------------------------------------------------ خواندن

    def list_members(self, uow: UnitOfWork) -> Select[Any]:
        return member_listing(uow.tenant_id)

    async def may_read_contact(self, uow: UnitOfWork) -> bool:
        try:
            await current_authorizer().require(uow, "core.member.contact.read", ScopeRef())
        except ProblemError as exc:
            if exc.code is not ErrorCode.AUTH_FORBIDDEN:
                raise
            return False
        return True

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
            by = await guard_critical(uow)
        else:
            await require_live_actor(uow)
            by = actor_id(uow)
        phone = normalize_phone(cmd.phone)
        if phone is None:
            error = FieldError(pointer="/phone", code=ErrorCode.IDENTITY_PHONE_INVALID)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        if cmd.role_ids:
            await current_authorizer().require(uow, "core.role.assign", ScopeRef())
            if not await grantable_roles(uow, cmd.role_ids, by_owner=await is_active_owner(uow, by)):
                raise ProblemError(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE)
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
            "channel": "sms",
            "destination": phone,
            "token_hash": sha256(token),
            "role_ids": list(dict.fromkeys(cmd.role_ids)),
            "created_by": by,
        }
        invitation_id = await insert_invitation(uow, values, ttl=_INVITATION_TTL)
        _record(uow, member, "invited", {"invitation_id": invitation_id, "role_ids": cmd.role_ids})
        event = MemberInvited(membership_id=membership_id)
        uow.record_event(event, aggregate_type="core.member", aggregate_id=membership_id)
        params = {"link": _link(rt, uow, invitation_id, token)}

        async def send() -> None:
            rt.sms.spawn(_deliver(rt, phone, params, invitation_id))

        uow.run_after_commit(send)
        return invitation_id

    async def invitation(self, uow: UnitOfWork, invitation_id: UUID) -> InvitationOut:
        i = INVITATION.c
        stmt = select(i.id, i.membership_id, i.expires_at).where(i.id == invitation_id)
        row = (await uow.session.execute(stmt)).mappings().one()
        return InvitationOut(**row)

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
        assignments = await assign_roles(uow, own.id, found.role_ids, granted_by=found.created_by)
        member = Member(own.id, user_id, MembershipStatus.ACTIVE, is_owner=False)
        _record(uow, member, "joined", {"invitation_id": invitation_id, "role_assignment_ids": assignments})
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
        by = await guard_critical(uow, beside=membership_id)
        member = await lock_member(uow, membership_id)
        accepting = member.status is MembershipStatus.INVITED and to is MembershipStatus.ACTIVE
        if (member.status, to) not in MEMBERSHIP_TRANSITIONS or accepting:  # پذیرش فقط کار خود دعوت‌شده است
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        if member.is_owner and not await is_active_owner(uow, by):
            raise ProblemError(ErrorCode.MEMBER_OWNER_PROTECTED)
        values: dict[str, Any] = {"status": to.value}
        if member.is_owner:  # مالک همیشه عضو فعال است (INV-IAM-07)؛ بازگشت از تعلیق مالکیت را برنمی‌گرداند
            values["is_owner"] = False
        ended = Ended()
        changed: dict[str, Any] = {"status": [member.status, to]}
        if member.is_owner:
            changed["is_owner"] = [True, False]
        if to is not MembershipStatus.ACTIVE:
            ended = await strip_privileges(uow, member, by=by, removed=to is MembershipStatus.REMOVED)
            changed |= ended.details()
        await set_member(uow, member.id, values, expected_version=expected_version)
        _record(uow, member, {"active": "reactivated"}.get(to.value, to.value), changed)
        _authz_changed(uow, member)
        _forget(uow, member.user_id, *ended.api_keys)
        return member

    # ------------------------------------------------------------ مالکیت

    async def grant_ownership(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        await self._guard_owner(uow, membership_id)
        await self._make_owner(uow, membership_id, expected_version=expected_version)

    async def revoke_ownership(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        """عضو می‌ماند و مالک نیست. مالک آخر را پایگاه داده نگه می‌دارد، حتی اگر دو مالک هم‌زمان بروند (INV-IAM-07)."""
        await self._guard_owner(uow, membership_id)
        member = await lock_member(uow, membership_id)
        if not member.is_owner:
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        await set_member(uow, member.id, {"is_owner": False}, expected_version=expected_version)
        _record(uow, member, "ownership_revoked", {"is_owner": [True, False]})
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
        await self._make_owner(uow, membership_id, expected_version=expected_version)
        await uow.session.execute(update(MEMBERSHIP).where(MEMBERSHIP.c.id == own).values(is_owner=False))
        mine = Member(own, by, MembershipStatus.ACTIVE, is_owner=True)
        _record(uow, mine, "ownership_transferred", {"to_membership_id": membership_id})
        _authz_changed(uow, mine)
        _forget(uow, by)

    async def _guard_owner(self, uow: UnitOfWork, membership_id: UUID) -> UUID:
        by = await guard_critical(uow, beside=membership_id)
        if not await is_active_owner(uow, by):
            raise ProblemError(ErrorCode.MEMBER_OWNER_GRANT_FORBIDDEN)
        return by

    async def _make_owner(self, uow: UnitOfWork, membership_id: UUID, *, expected_version: int | None) -> None:
        member = await lock_member(uow, membership_id)
        out = await self.get(uow, membership_id)
        if member.is_owner or member.status is not MembershipStatus.ACTIVE or out.kind != "human":
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        await set_member(uow, member.id, {"is_owner": True}, expected_version=expected_version)
        _record(uow, member, "ownership_granted", {"is_owner": [False, True]})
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


async def _deliver(rt: IdentityRuntime, phone: str, params: Mapping[str, str], invitation_id: UUID) -> None:
    await rt.sms.deliver(phone, "invitation", params, str(invitation_id))
