"""خواندن و نوشتن فرادادهٔ پیوست و پیوندهایش (۰۲ §۴.۱۰)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Row, delete, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert

from hesabketab.core.infra.tables_attachments import ATTACHMENT, ATTACHMENT_LINK
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["AttachmentRepository", "AttachmentRow", "LinkRow"]

_A, _L = ATTACHMENT.c, ATTACHMENT_LINK.c
_OWNER_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('core.attachment_owner:' || :owner, 0))")


@dataclass(frozen=True, slots=True)
class AttachmentRow:
    id: UUID
    company_id: UUID | None
    object_key: str
    file_name: str = field(repr=False)
    sniffed_content_type: str | None
    size_bytes: int | None
    sha256: bytes | None
    encryption_key_ref: str = field(repr=False)
    status: str
    purpose: str
    scanned_at: datetime | None
    uploaded_by: UUID | None
    uploaded_at: datetime | None
    created_at: datetime
    row_version: int


@dataclass(frozen=True, slots=True)
class LinkRow:
    id: UUID
    attachment_id: UUID
    owner_type: str
    owner_id: UUID
    role: str
    is_locked: bool
    created_at: datetime


_ROW = tuple(_A[f.name] for f in fields(AttachmentRow))
_LINK = tuple(_L[f.name] for f in fields(LinkRow))


def _row(found: Row[Any] | None) -> AttachmentRow | None:
    return None if found is None else AttachmentRow(*found)


class AttachmentRepository:
    async def add(self, uow: UnitOfWork, values: Mapping[str, Any]) -> None:
        await uow.session.execute(insert(ATTACHMENT).values(tenant_id=uow.tenant_id, **values))

    async def update(self, uow: UnitOfWork, attachment_id: UUID, values: Mapping[str, Any]) -> AttachmentRow:
        stmt = update(ATTACHMENT).where(_A.tenant_id == uow.tenant_id, _A.id == attachment_id).values(dict(values))
        return AttachmentRow(*(await uow.session.execute(stmt.returning(*_ROW))).one())

    async def get(self, uow: UnitOfWork, attachment_id: UUID, *, lock: bool = False) -> AttachmentRow | None:
        stmt = select(*_ROW).where(_A.tenant_id == uow.tenant_id, _A.id == attachment_id)
        return _row((await uow.session.execute(stmt.with_for_update() if lock else stmt)).one_or_none())

    async def lock_owner(self, uow: UnitOfWork, owner_type: str, owner_id: UUID) -> None:
        """قفل پیوندهای یک سند: پیوند تازه یا پیش از قطعی شدن سند است یا پس از آن (INV-ATT-03). ترتیب قفل همه‌جا یکی است:
        اول این، بعد ردیف پیوست."""
        await uow.session.execute(_OWNER_LOCK, {"owner": f"{uow.tenant_id}:{owner_type}:{owner_id}"})

    async def lock_of_owner(self, uow: UnitOfWork, owner_type: str, owner_id: UUID) -> None:
        """قفل پیوست‌های یک سند به ترتیب شناسه؛ حذف هم‌زمان پیوست یا پیش از قفل شدن پیوند است یا پس از آن."""
        linked = select(_L.attachment_id).where(
            _L.tenant_id == uow.tenant_id, _L.owner_type == owner_type, _L.owner_id == owner_id
        )
        stmt = select(_A.id).where(_A.tenant_id == uow.tenant_id, _A.id.in_(linked)).order_by(_A.id)
        await uow.session.execute(stmt.with_for_update())

    # ------------------------------------------------------------ پیوند

    async def links(self, uow: UnitOfWork, attachment_id: UUID) -> list[LinkRow]:
        stmt = select(*_LINK).where(_L.tenant_id == uow.tenant_id, _L.attachment_id == attachment_id)
        return [LinkRow(*row) for row in await uow.session.execute(stmt.order_by(_L.created_at, _L.id))]

    async def link(self, uow: UnitOfWork, link_id: UUID) -> LinkRow | None:
        stmt = select(*_LINK).where(_L.tenant_id == uow.tenant_id, _L.id == link_id)
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else LinkRow(*row)

    async def add_link(self, uow: UnitOfWork, values: Mapping[str, Any]) -> tuple[LinkRow, bool]:
        """پیوند تازه، یا همان که پیش‌تر بوده است (`False`)."""
        stmt = insert(ATTACHMENT_LINK).values(tenant_id=uow.tenant_id, **values).on_conflict_do_nothing()
        added = (await uow.session.execute(stmt.returning(*_LINK))).one_or_none()
        if added is not None:
            return LinkRow(*added), True
        same = [_L[name] == values[name] for name in ("attachment_id", "owner_type", "owner_id", "role")]
        stmt_same = select(*_LINK).where(_L.tenant_id == uow.tenant_id, *same)
        return LinkRow(*(await uow.session.execute(stmt_same)).one()), False

    async def remove_link(self, uow: UnitOfWork, link_id: UUID) -> None:
        await uow.session.execute(delete(ATTACHMENT_LINK).where(_L.tenant_id == uow.tenant_id, _L.id == link_id))

    async def remove_links(self, uow: UnitOfWork, attachment_id: UUID) -> None:
        await uow.session.execute(
            delete(ATTACHMENT_LINK).where(_L.tenant_id == uow.tenant_id, _L.attachment_id == attachment_id)
        )

    async def remove_owner_links(self, uow: UnitOfWork, owner_type: str, owner_id: UUID) -> list[UUID]:
        """پیوندهای قفل‌نشدهٔ یک سند؛ شناسهٔ پیوست‌هایی که آزاد شدند."""
        stmt = delete(ATTACHMENT_LINK).where(
            _L.tenant_id == uow.tenant_id, _L.owner_type == owner_type, _L.owner_id == owner_id, ~_L.is_locked
        )
        return list((await uow.session.execute(stmt.returning(_L.attachment_id))).scalars())

    async def lock_links(self, uow: UnitOfWork, owner_type: str, owner_id: UUID) -> int:
        stmt = (
            update(ATTACHMENT_LINK)
            .where(_L.tenant_id == uow.tenant_id, _L.owner_type == owner_type, _L.owner_id == owner_id)
            .where(~_L.is_locked)
            .values(is_locked=True)
        )
        return len((await uow.session.execute(stmt.returning(_L.id))).all())

    async def of_owners(
        self, uow: UnitOfWork, owners: Sequence[tuple[str, UUID]]
    ) -> list[tuple[LinkRow, AttachmentRow]]:
        """پیوست‌های چند سند با هم، برای صفحهٔ همان سندها."""
        if not owners:
            return []
        stmt = (
            select(*_LINK, *_ROW)
            .join_from(ATTACHMENT_LINK, ATTACHMENT, (_A.tenant_id == _L.tenant_id) & (_A.id == _L.attachment_id))
            .where(_L.tenant_id == uow.tenant_id, tuple_(_L.owner_type, _L.owner_id).in_(owners))
            .order_by(_L.created_at, _L.id)
        )
        size = len(_LINK)
        return [(LinkRow(*row[:size]), AttachmentRow(*row[size:])) for row in await uow.session.execute(stmt)]

    # ------------------------------------------------------------ نگهداری

    async def known(self, uow: UnitOfWork, ids: Collection[UUID]) -> set[UUID]:
        """از این شیءها کدام پیوست زنده دارد؟"""
        stmt = select(_A.id).where(_A.tenant_id == uow.tenant_id, _A.id.in_(ids), _A.status != "deleted")
        return set((await uow.session.execute(stmt)).scalars())

    async def lately_deleted(self, uow: UnitOfWork, within: timedelta, limit: int) -> list[str]:
        stmt = select(_A.object_key).where(
            _A.tenant_id == uow.tenant_id, _A.status == "deleted", _A.deleted_at > func.now() - within
        )
        return list((await uow.session.execute(stmt.order_by(_A.deleted_at.desc()).limit(limit))).scalars())

    async def unscanned(self, uow: UnitOfWork, idle: timedelta, limit: int) -> list[UUID]:
        """پیوست‌هایی که بررسی‌شان به نتیجه نرسیده است."""
        stmt = select(_A.id).where(
            _A.tenant_id == uow.tenant_id,
            _A.status.in_(("uploaded", "scanning", "scan_failed")),
            _A.updated_at < func.now() - idle,
        )
        return list((await uow.session.execute(stmt.order_by(_A.updated_at).limit(limit))).scalars())
