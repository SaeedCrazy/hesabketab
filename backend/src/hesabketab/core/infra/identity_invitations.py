"""دعوت باز یک عضو. توکن پیوند فقط hash دارد و به‌تنهایی برای پذیرفتن بس نیست."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func, select, update

from hesabketab.core.domain.identity_policy import MembershipStatus
from hesabketab.core.infra.tables_identity import INVITATION, MEMBERSHIP
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["OpenInvitation", "find_open_invitation", "revoke_invitations"]


@dataclass(frozen=True, slots=True)
class OpenInvitation:
    id: UUID
    membership_id: UUID
    user_id: UUID
    destination: str = field(repr=False)
    role_ids: tuple[UUID, ...]
    created_by: UUID


async def find_open_invitation(uow: UnitOfWork, *, token_hash: bytes, lock: bool = False) -> OpenInvitation | None:
    """دعوتی که لغو، استفاده یا منقضی نشده، عضویتش هنوز `invited` است و نویسنده‌اش هنوز عضو فعال. `lock` پس از قفل عضویت
    می‌آید (`lock_member`)، چون حذف عضو هم اول عضویت و سپس دعوت‌ها را قفل می‌کند."""
    author = MEMBERSHIP.alias("author")
    written_by_member = exists().where(
        author.c.tenant_id == uow.tenant_id,
        author.c.user_id == INVITATION.c.created_by,
        author.c.status == MembershipStatus.ACTIVE.value,
    )
    stmt = (
        select(
            INVITATION.c.id,
            INVITATION.c.membership_id,
            MEMBERSHIP.c.user_id,
            INVITATION.c.destination,
            INVITATION.c.role_ids,
            INVITATION.c.created_by,
        )
        .join_from(INVITATION, MEMBERSHIP, MEMBERSHIP.c.id == INVITATION.c.membership_id)
        .where(
            INVITATION.c.token_hash == token_hash,
            INVITATION.c.revoked_at.is_(None),
            INVITATION.c.accepted_at.is_(None),
            INVITATION.c.expires_at > func.now(),
            MEMBERSHIP.c.tenant_id == uow.tenant_id,
            MEMBERSHIP.c.status == MembershipStatus.INVITED.value,
            written_by_member,
        )
    )
    if lock:
        stmt = stmt.with_for_update(of=INVITATION)
    row = (await uow.session.execute(stmt)).mappings().one_or_none()
    return OpenInvitation(**{**row, "role_ids": tuple(row["role_ids"])}) if row is not None else None


async def revoke_invitations(uow: UnitOfWork, which: ColumnElement[bool]) -> tuple[UUID, ...]:
    """دعوت‌های باز `which` را لغو می‌کند و شناسه‌شان را برمی‌گرداند."""
    living = and_(INVITATION.c.accepted_at.is_(None), INVITATION.c.revoked_at.is_(None))
    stmt = update(INVITATION).where(living, which).values(revoked_at=func.now()).returning(INVITATION.c.id)
    return tuple((await uow.session.execute(stmt)).scalars())
