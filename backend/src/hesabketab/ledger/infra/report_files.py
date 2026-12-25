"""فایل‌های خروجی کهنه در میان پیوست‌ها.

هسته فقط پیوست‌های کلاس `attachment` را پاک می‌کند و مبدأ دورهٔ بقیه را ماژول صاحبش می‌داند (`RetentionHook`)؛ پس همین یک
پرس‌وجو جدول پیوست و توقیف را می‌خواند. پاک کردن با خود `AttachmentService.purge` است.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Select, Text, Uuid, and_, column, or_, select, table

from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["expired_files"]

_FILE = table(
    "attachment",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("purpose", Text),
    column("status", Text),
    column("created_at", DateTime(timezone=True)),
    schema="core",
)
_LINK = table(
    "attachment_link",
    column("tenant_id", Uuid),
    column("attachment_id", Uuid),
    column("owner_id", Uuid),
    schema="core",
)
_HOLD = table(
    "legal_hold",
    column("tenant_id", Uuid),
    column("scope", Text),
    column("resource_type", Text),
    column("resource_id", Uuid),
    column("subject_id", Uuid),
    column("released_at", DateTime(timezone=True)),
    schema="core",
)


def expired_files(uow: UnitOfWork, purpose: str, cutoff: datetime, limit: int) -> Select[tuple[UUID]]:
    """فایل‌های کهنه‌تر از `cutoff` با قفل ردیف؛ فایلی که خودش یا درخواست‌دهنده‌اش زیر توقیف است می‌ماند."""
    f, h = _FILE.c, _HOLD.c
    owners = select(_LINK.c.owner_id).where(_LINK.c.tenant_id == f.tenant_id, _LINK.c.attachment_id == f.id)
    held = select(h.scope).where(
        h.tenant_id == uow.tenant_id,
        h.released_at.is_(None),
        or_(
            and_(h.scope == "resource", h.resource_type == "core.attachment", h.resource_id == f.id),
            and_(h.scope == "subject", h.subject_id.in_(owners)),
        ),
    )
    return (
        select(f.id)
        .where(
            f.tenant_id == uow.tenant_id,
            f.purpose == purpose,
            f.status.not_in(("deleted", "scanning")),
            f.created_at < cutoff,
            ~held.exists(),
        )
        .order_by(f.created_at, f.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
