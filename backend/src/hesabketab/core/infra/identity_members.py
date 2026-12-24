"""خواندن و نوشتن عضویت‌ها در زمینهٔ مستأجر. RLS کاربر دعوت‌شده را که هنوز نپذیرفته پنهان می‌کند (INV-TEN-09)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, Text, exists, func, insert, literal, or_, select, update

from hesabketab.core.domain.identity_policy import MembershipStatus
from hesabketab.core.infra.identity_invitations import revoke_invitations
from hesabketab.core.infra.tables_identity import (
    API_KEY,
    APP_USER,
    INVITATION,
    LOGIN_IDENTIFIER,
    MEMBER_PIN,
    MEMBERSHIP,
    ROLE,
    ROLE_ASSIGNMENT,
)
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "DISABLED_PIN",
    "Ended",
    "Member",
    "assign_roles",
    "find_member",
    "grantable_roles",
    "insert_invitation",
    "invite_member",
    "is_active_owner",
    "lock_invited_to",
    "lock_member",
    "lock_number",
    "member_listing",
    "own_invited_membership",
    "read_member",
    "set_member",
    "strip_privileges",
]

_INVITE = DbFn("core.member_invite", {"p_kind": Text(), "p_value": Text(), "p_display_name": Text()}, UUID)
# هیچ PINای با آن نمی‌خواند؛ hk_app اجازهٔ حذف ردیف member_pin را ندارد
DISABLED_PIN = "$argon2id$disabled"
_M = MEMBERSHIP.c


@dataclass(frozen=True, slots=True)
class Member:
    id: UUID
    user_id: UUID
    status: MembershipStatus
    is_owner: bool


async def find_member(uow: UnitOfWork, membership_id: UUID, *, lock: bool = False) -> Member:
    stmt = select(_M.id, _M.user_id, _M.status, _M.is_owner).where(
        _M.tenant_id == uow.tenant_id, _M.id == membership_id
    )
    if lock:
        stmt = stmt.with_for_update(key_share=True)
    row = (await uow.session.execute(stmt)).one_or_none()
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return Member(row.id, row.user_id, MembershipStatus(row.status), row.is_owner)


async def lock_member(uow: UnitOfWork, membership_id: UUID) -> Member:
    return await find_member(uow, membership_id, lock=True)


async def lock_number(uow: UnitOfWork, phone: str) -> None:
    """دعوت‌ها و پذیرش‌های یک شماره پشت سر هم می‌شوند: کاربر موقتِ شمارهٔ تازه در همهٔ کسب‌وکارها یکی است و دو دعوت هم‌زمان
    دو کاربر می‌ساخت."""
    key = func.hashtextextended(f"core.member:{phone}", 0)
    await uow.session.execute(select(func.pg_advisory_xact_lock(key)))


async def lock_invited_to(uow: UnitOfWork, phone: str, *, besides: UUID) -> list[Member]:
    """عضویت‌های `invited` دیگری که دعوتشان به همین شماره رفته بود: کاربر موقتی که پیش از تأیید شماره ساخته شد."""
    sent = exists().where(INVITATION.c.membership_id == _M.id, INVITATION.c.destination == phone)
    stmt = select(_M.id, _M.user_id).where(
        _M.tenant_id == uow.tenant_id, _M.id != besides, _M.status == MembershipStatus.INVITED.value, sent
    )
    rows = (await uow.session.execute(stmt.order_by(_M.id).with_for_update(key_share=True))).all()
    return [Member(row.id, row.user_id, MembershipStatus.INVITED, is_owner=False) for row in rows]


async def own_invited_membership(uow: UnitOfWork, *, beside: UUID, invited_by: UUID) -> Member:
    """عضویت `invited` خود کنشگر، برای دعوتی که به عضویت موقت `beside` بسته است. هر دو ردیف با ترتیب شناسه قفل می‌شوند.
    عضو فعال یا معلق چیزی از این دعوت نمی‌گیرد."""
    by = uow.ctx.principal.user_id
    both = select(_M.id, _M.user_id, _M.status).where(
        _M.tenant_id == uow.tenant_id, or_(_M.user_id == by, _M.id == beside)
    )
    rows = (await uow.session.execute(both.order_by(_M.id).with_for_update(key_share=True))).all()
    mine = next((row for row in rows if row.user_id == by), None)
    invited = MembershipStatus.INVITED.value
    if mine is None:
        values = {"tenant_id": uow.tenant_id, "user_id": by, "status": invited, "invited_by": invited_by}
        membership_id = (await uow.session.execute(insert(MEMBERSHIP).values(values).returning(_M.id))).scalar_one()
    elif mine.status in {MembershipStatus.ACTIVE.value, MembershipStatus.SUSPENDED.value}:
        raise ProblemError(ErrorCode.MEMBER_ALREADY_MEMBER)
    else:
        membership_id = mine.id
        if mine.status != invited:
            await uow.session.execute(
                update(MEMBERSHIP).where(_M.id == mine.id).values(status=invited, invited_by=invited_by)
            )
    assert by is not None  # noqa: S101 — پذیرنده همیشه کاربر واردشده است
    return Member(membership_id, by, MembershipStatus.INVITED, is_owner=False)


async def set_member(
    uow: UnitOfWork, membership_id: UUID, values: Mapping[str, Any], *, expected_version: int | None
) -> None:
    await update_versioned(uow, MEMBERSHIP, id=membership_id, expected_version=expected_version, values=values)


async def is_active_owner(uow: UnitOfWork, user_id: UUID | None) -> bool:
    stmt = select(_M.id).where(
        _M.tenant_id == uow.tenant_id, _M.user_id == user_id, _M.is_owner, _M.status == MembershipStatus.ACTIVE.value
    )
    return await uow.session.scalar(stmt) is not None


async def invite_member(uow: UnitOfWork, kind: str, value: str, display_name: str) -> UUID:
    """کاربر موجود (با شناسهٔ تأییدشده) یا تازه، و عضویتش. عضو فعال یا معلق دست نمی‌خورد."""
    membership_id = await call_one(uow, _INVITE, p_kind=kind, p_value=value, p_display_name=display_name)
    assert membership_id is not None  # noqa: S101 — تابع همیشه شناسه می‌دهد یا خطا
    return membership_id


async def insert_invitation(uow: UnitOfWork, values: Mapping[str, Any], *, ttl: timedelta) -> UUID:
    stmt = insert(INVITATION).values(tenant_id=uow.tenant_id, expires_at=func.now() + ttl, **values)
    invitation_id: UUID = (await uow.session.execute(stmt.returning(INVITATION.c.id))).scalar_one()
    return invitation_id


async def grantable_roles(uow: UnitOfWork, role_ids: Collection[UUID], *, by_owner: bool) -> bool:
    """همهٔ نقش‌ها فعال‌اند و نقش «همهٔ مجوزها» را فقط مالک می‌دهد."""
    stmt = select(func.count()).where(
        ROLE.c.tenant_id == uow.tenant_id,
        ROLE.c.id.in_(role_ids),
        ROLE.c.is_active,
        or_(~ROLE.c.grants_all, literal(by_owner)),
    )
    return await uow.session.scalar(stmt) == len(set(role_ids))


async def assign_roles(
    uow: UnitOfWork, membership_id: UUID, role_ids: Collection[UUID], *, granted_by: UUID
) -> list[UUID]:
    """نقش‌های دعوت پذیرفته‌شده. نقشی که در این میان غیرفعال شده، یا نقش «همهٔ مجوزها» از کسی که دیگر مالک نیست، داده
    نمی‌شود."""
    if not role_ids:
        return []
    by_owner = await is_active_owner(uow, granted_by)
    allowed = select(ROLE.c.tenant_id, literal(membership_id), ROLE.c.id, literal(granted_by)).where(
        ROLE.c.tenant_id == uow.tenant_id,
        ROLE.c.id.in_(role_ids),
        ROLE.c.is_active,
        or_(~ROLE.c.grants_all, literal(by_owner)),
    )
    stmt = insert(ROLE_ASSIGNMENT).from_select(["tenant_id", "membership_id", "role_id", "granted_by"], allowed)
    return list((await uow.session.execute(stmt.returning(ROLE_ASSIGNMENT.c.id))).scalars())


@dataclass(frozen=True, slots=True)
class Ended:
    """آنچه با تعلیق یا حذف عضو پایان یافت؛ در ممیزی می‌ماند، چون ردیف‌ها خودشان نمی‌گویند چرا بسته شدند."""

    invitations: tuple[UUID, ...] = ()
    role_assignments: tuple[UUID, ...] = ()
    api_keys: tuple[UUID, ...] = ()

    def details(self) -> dict[str, list[UUID]]:
        return {
            "ended_invitation_ids": sorted(self.invitations),
            "ended_role_assignment_ids": sorted(self.role_assignments),
            "ended_api_key_ids": sorted(self.api_keys),
        }


async def strip_privileges(uow: UnitOfWork, member: Member, *, by: UUID, removed: bool) -> Ended:
    """پیش از نوشتن وضعیت تازه صدا زده می‌شود، چون پس از حذف، RLS شماره‌های عضو را نشان نمی‌دهد.

    در هر دو حالت دعوت‌هایی که خودش فرستاده یا به شمارهٔ خودش رفته لغو می‌شوند؛ وگرنه مدیر کنارگذاشته‌شده با دعوتی که از پیش
    برای خودش یا همدستش فرستاده برمی‌گشت. حذف، نقش‌ها، کلیدها و PIN را هم می‌برد: دعوت دوباره دسترسی کهنه را زنده نمی‌کند.
    """
    session = uow.session
    i = INVITATION.c
    numbers = select(LOGIN_IDENTIFIER.c.value).where(
        LOGIN_IDENTIFIER.c.user_id == member.user_id, LOGIN_IDENTIFIER.c.verified_at.is_not(None)
    )
    whose = or_(i.created_by == member.user_id, i.membership_id == member.id, i.destination.in_(numbers))
    invitations = await revoke_invitations(uow, whose)
    if not removed:
        return Ended(invitations)
    roles = update(ROLE_ASSIGNMENT).where(
        ROLE_ASSIGNMENT.c.membership_id == member.id, ROLE_ASSIGNMENT.c.revoked_at.is_(None)
    )
    roles = roles.values(revoked_at=func.now(), revoked_by=by)
    assignments = (await session.execute(roles.returning(ROLE_ASSIGNMENT.c.id))).scalars()
    await session.execute(
        update(MEMBER_PIN).where(MEMBER_PIN.c.membership_id == member.id).values(pin_hash=DISABLED_PIN)
    )
    keys = update(API_KEY).where(API_KEY.c.user_id == member.user_id, API_KEY.c.revoked_at.is_(None))
    keys = keys.values(revoked_at=func.now(), revoked_by=by)
    return Ended(
        invitations, tuple(assignments), tuple((await session.execute(keys.returning(API_KEY.c.id))).scalars())
    )


def _verified(kind: str) -> Any:
    """شناسهٔ اصلی تأییدشدهٔ عضو فعال یا معلق؛ برای بقیه RLS ردیفی نمی‌دهد."""
    i = LOGIN_IDENTIFIER.c
    stmt = select(i.value).where(i.user_id == _M.user_id, i.kind == kind, i.verified_at.is_not(None))
    return stmt.order_by(i.is_primary.desc(), i.created_at).limit(1).scalar_subquery()


def member_listing(tenant_id: UUID) -> Select[Any]:
    """نام و تماس عضو. از کسی که هنوز نپذیرفته فقط مقصد دعوت خود همین کسب‌وکار پیداست، نه نام حسابش (INV-TEN-09)."""
    invited_to = (
        select(INVITATION.c.destination)
        .where(INVITATION.c.membership_id == _M.id, _M.status == MembershipStatus.INVITED.value)
        .order_by(INVITATION.c.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    pin = exists().where(MEMBER_PIN.c.membership_id == _M.id, MEMBER_PIN.c.pin_hash != DISABLED_PIN)
    return (
        select(
            _M.id,
            _M.user_id,
            _M.status,
            _M.is_owner,
            _M.joined_at,
            _M.created_at,
            _M.row_version,
            APP_USER.c.kind,
            APP_USER.c.display_name,
            func.coalesce(_verified("phone"), invited_to).label("phone"),
            _verified("email").label("email"),
            pin.label("has_pin"),
        )
        .select_from(MEMBERSHIP.outerjoin(APP_USER, APP_USER.c.id == _M.user_id))
        .where(_M.tenant_id == tenant_id)
    )


async def read_member(uow: UnitOfWork, membership_id: UUID) -> dict[str, Any]:
    row = (
        (await uow.session.execute(member_listing(uow.tenant_id).where(_M.id == membership_id)))
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return dict(row)
