"""دادهٔ شخصی یک عضو در جدول‌های core و پاک‌سازی دوره‌ای همین جدول‌ها (۰۲ §۵.۱۶)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import ColumnElement, TableClause, and_, column, delete, func, null, or_, select, table, update
from sqlalchemy.dialects.postgresql import JSONB

from hesabketab.core.domain.notifications import PARTS_KEY
from hesabketab.core.domain.retention import KeepReason
from hesabketab.core.infra.tables_attachments import ATTACHMENT, ATTACHMENT_LINK
from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.core.infra.tables_notifications import NOTIFICATION
from hesabketab.core.infra.tables_retention import LEGAL_HOLD
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["USER_PLACES", "ExpiredRepository", "UserDataRepository", "UserPlace"]

_N, _A, _L, _H, _M = NOTIFICATION.c, ATTACHMENT.c, ATTACHMENT_LINK.c, LEGAL_HOLD.c, MEMBERSHIP.c
_UNFINISHED = ("pending", "held", "sending")


@dataclass(frozen=True, slots=True)
class UserPlace:
    """یک جدول core که از یک عضو چیزی دارد. `owner`: ستونی که شخص را نشان می‌دهد؛ `keep`: چرا حذف نمی‌شود."""

    name: str
    owner: str
    fields: tuple[str, ...]
    order: str = "created_at"
    retention_class: str | None = None
    keep: KeepReason | None = None
    of_tenant: bool = True
    by_membership: bool = False

    @property
    def source(self) -> TableClause:
        names = {"id", self.owner, self.order, *self.fields} | ({"tenant_id"} if self.of_tenant else set())
        return table(self.name.partition(".")[2], *(column(n) for n in sorted(names)), schema="core")


USER_PLACES: Final[Mapping[str, UserPlace]] = {
    place.name: place
    for place in (
        UserPlace("core.app_user", "id", ("display_name", "status"), keep=KeepReason.OWN_ACCOUNT, of_tenant=False),
        UserPlace(
            "core.user_login_identifier",
            "user_id",
            ("kind", "value", "verified_at"),
            "verified_at",
            keep=KeepReason.OWN_ACCOUNT,
            of_tenant=False,
        ),
        UserPlace("core.tenant_membership", "user_id", ("status", "is_owner", "title", "joined_at", "created_at")),
        UserPlace(
            "core.membership_invitation",
            "membership_id",
            ("channel", "destination", "created_at", "accepted_at"),
            by_membership=True,
        ),
        UserPlace(
            "core.notification",
            "recipient_user_id",
            ("category", "channel", "recipient_address", "rendered_subject", "rendered_body", "status", "created_at"),
            retention_class="notification",
        ),
        UserPlace("core.setting_value", "user_id", ("setting_key", "value", "created_at")),
        UserPlace(
            "core.setting_history",
            "user_id",
            ("setting_key", "op", "old_value", "new_value", "changed_at"),
            "changed_at",
            retention_class="audit_log",
            keep=KeepReason.LEGAL_RECORD,
        ),
        UserPlace(
            "core.notification_preference",
            "user_id",
            ("category", "channel", "enabled"),
            "updated_at",
            keep=KeepReason.NOT_PERSONAL,
        ),
        UserPlace(
            "core.api_key",
            "user_id",
            ("name", "prefix", "created_at", "last_used_at", "revoked_at"),
            keep=KeepReason.NOT_PERSONAL,
        ),
        UserPlace(
            "core.attachment",
            "uploaded_by",
            ("file_name", "purpose", "status", "created_at"),
            retention_class="attachment",
            keep=KeepReason.LEGAL_RECORD,
        ),
        UserPlace(
            "core.approval_decision",
            "decided_by",
            ("decision", "comment", "decided_at"),
            "decided_at",
            retention_class="audit_log",
            keep=KeepReason.LEGAL_RECORD,
        ),
        UserPlace(
            "core.audit_log",
            "actor_user_id",
            ("occurred_at", "action", "resource_type", "resource_id", "outcome", "ip", "user_agent"),
            "occurred_at",
            retention_class="audit_log",
            keep=KeepReason.LEGAL_RECORD,
        ),
    )
}


class UserDataRepository:
    async def status(self, uow: UnitOfWork, user_id: UUID) -> str | None:
        """وضعیت عضویت؛ None: این شخص هرگز عضو این کسب‌وکار نبوده است."""
        stmt = select(_M.status).where(_M.tenant_id == uow.tenant_id, _M.user_id == user_id)
        found: str | None = await uow.session.scalar(stmt)
        return found

    async def count(self, uow: UnitOfWork, place: UserPlace, user_id: UUID) -> int:
        source = place.source
        stmt = select(func.count()).select_from(source).where(_mine(uow, place, source, user_id))
        return int(await uow.session.scalar(stmt) or 0)

    async def read(self, uow: UnitOfWork, place: UserPlace, user_id: UUID, limit: int) -> Sequence[Mapping[str, Any]]:
        source = place.source
        stmt = (
            select(*(source.c[name] for name in place.fields))
            .where(_mine(uow, place, source, user_id))
            .order_by(source.c[place.order].desc(), source.c.id)
            .limit(limit)
        )
        return [_plain(row) for row in (await uow.session.execute(stmt)).mappings()]

    async def erase(self, uow: UnitOfWork, table_name: str, user_id: UUID) -> int:
        """دادهٔ شخصی یک جا را پاک می‌کند و شمار ردیف‌های پاک‌شده را می‌دهد. ردیف اعلانِ زیر توقیف یا در جریان می‌ماند."""
        place = USER_PLACES[table_name]
        source = place.source
        mine = _mine(uow, place, source, user_id)
        match table_name:
            case "core.tenant_membership":
                stmt = update(source).where(mine).values(title=null())
            case "core.membership_invitation":
                stmt = update(source).where(mine).values(destination=null())
            case "core.setting_value":
                return _count(await uow.session.execute(delete(source).where(mine).returning(source.c.id)))
            case "core.notification":
                parts = func.jsonb_build_object(PARTS_KEY, _N.params[PARTS_KEY])
                stmt = (
                    update(NOTIFICATION)
                    .where(
                        _N.tenant_id == uow.tenant_id,
                        _N.recipient_user_id == user_id,
                        _N.status.not_in(_UNFINISHED),
                        ~_held(uow, _N.resource_type, _N.resource_id),
                    )
                    .values(
                        recipient_address=null(),
                        rendered_subject=null(),
                        rendered_body=null(),
                        # شمار بخش‌ها مصرف اعتبار پیامک است، نه دادهٔ شخص
                        params=func.jsonb_strip_nulls(parts, type_=JSONB),
                    )
                )
                return _count(await uow.session.execute(stmt.returning(_N.id)))
            case _:
                raise ValueError(f"{table_name} is not erased")
        return _count(await uow.session.execute(stmt.returning(source.c.id)))


class ExpiredRepository:
    """ردیف‌هایی که دورهٔ نگهداری‌شان گذشته است."""

    async def purge_notifications(self, uow: UnitOfWork, cutoff: datetime, limit: int) -> int:
        """همان شرط‌های `core.notification_purge_guard`: ردیفی که پایگاه داده رد می‌کند این‌جا انتخاب نمی‌شود."""
        old = (
            select(_N.id)
            .where(
                _N.tenant_id == uow.tenant_id,
                _N.status.not_in(_UNFINISHED),
                _N.created_at < cutoff,
                ~_held(uow, _N.resource_type, _N.resource_id, subject=_N.recipient_user_id),
            )
            .order_by(_N.created_at, _N.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        stmt = delete(NOTIFICATION).where(_N.tenant_id == uow.tenant_id, _N.id.in_(old)).returning(_N.id)
        return _count(await uow.session.execute(stmt))

    async def attachments(self, uow: UnitOfWork, cls: str, cutoff: datetime, limit: int) -> list[UUID]:
        """پیوست کهنهٔ همین کلاس که به هیچ سند قطعی بسته نیست و خودش یا صاحبش زیر توقیف نیست. پیوستی با کلاس دیگر کار
        ماژولی است که آن را گذاشته: مبدأ دوره (پایان سال مالی، بسته شدن کار) را فقط همان می‌داند."""
        links = select(_L.id).where(_L.tenant_id == _A.tenant_id, _L.attachment_id == _A.id)
        blocked = links.where(or_(_L.is_locked, _held(uow, _L.owner_type, _L.owner_id)))
        stmt = (
            select(_A.id)
            .where(
                _A.tenant_id == uow.tenant_id,
                _A.retention_class == cls,
                _A.status.not_in(("deleted", "scanning")),
                _A.created_at < cutoff,
                ~blocked.exists(),
                ~_held(uow, func.text("core.attachment"), _A.id, subject=_A.uploaded_by),
            )
            .order_by(_A.created_at, _A.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(await uow.session.scalars(stmt))


def _mine(uow: UnitOfWork, place: UserPlace, source: TableClause, user_id: UUID) -> ColumnElement[bool]:
    if place.by_membership:
        membership = select(_M.id).where(_M.tenant_id == uow.tenant_id, _M.user_id == user_id)
        owned: ColumnElement[bool] = source.c[place.owner].in_(membership)
    else:
        owned = source.c[place.owner] == user_id
    return and_(owned, source.c.tenant_id == uow.tenant_id) if place.of_tenant else owned


def _held(
    uow: UnitOfWork,
    resource_type: ColumnElement[Any],
    resource_id: ColumnElement[Any],
    *,
    subject: ColumnElement[Any] | None = None,
) -> ColumnElement[bool]:
    """توقیف خود سند، یا توقیف شخصی که این ردیف مال او یا دربارهٔ اوست (سندی که خودش پروندهٔ همان طرف حساب است). شناسه‌ها
    یکتای سراسری‌اند، پس نوع شخص لازم نیست."""
    people = [resource_id] if subject is None else [resource_id, subject]
    about = or_(
        and_(_H.scope == "resource", _H.resource_type == resource_type, _H.resource_id == resource_id),
        and_(_H.scope == "subject", _H.subject_id.in_(people)),
    )
    active = select(_H.id).where(_H.tenant_id == uow.tenant_id, _H.released_at.is_(None), about)
    return active.exists()


def _count(result: Any) -> int:
    return len(result.all())


def _plain(row: Mapping[Any, Any]) -> dict[str, Any]:
    """نوعی که JSON ندارد (نشانی IP) به متن."""
    return {str(name): value if isinstance(value, _JSON) else str(value) for name, value in row.items()}


_JSON = (str, int, UUID, datetime, dict, list, type(None))
