"""پیوست (۰۲ §۵.۱۱؛ INV-ATT-01..04؛ ADR 0015 §۷): بارگذاری جریانی، پیوند به سند، دانلود و حذف.

- **نوع:** از خود محتوا و فهرست سفید؛ نام و نوع اعلام‌شده فقط باید با آن بخوانند.
- **دیدن:** `core.attachment.read` در شرکت پیوست کافی نیست. پیوست را فرستنده‌اش، کسی که یکی از سندهای صاحب آن را
  می‌بیند یا دارندهٔ مجوز حذف پیوست می‌بیند؛ برای بقیه ۴۰۴ است و وجودش لو نمی‌رود. وگرنه صندوق‌دار فیش حقوق همکارش را
  می‌خواند.
- **پشتیبان** فراداده را می‌بیند، ولی خود فایل را هرگز نمی‌گیرد: از جلسهٔ پشتیبانی هیچ داده‌ای بیرون نمی‌رود (D4-2).
- **سند صاحب:** ماژول مالک نوع سندش را با `register_attachment_owner` ثبت می‌کند. نوع ثبت‌نشده پیوند نمی‌گیرد.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC
from typing import Annotated, Literal, Protocol, Self
from uuid import UUID

import structlog
from pydantic import AwareDatetime, Field, StringConstraints
from sqlalchemy import func, select

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.settings import SettingKey, SettingsService
from hesabketab.core.domain.attachments import (
    ContentInspector,
    FileKind,
    FileRefusal,
    FileRefusedError,
    clean_file_name,
    named_for,
)
from hesabketab.core.infra.attachments import AttachmentRepository, AttachmentRow, LinkRow
from hesabketab.core.infra.attachments_content import DESTROYED, MalwareScanner, ScannerUnavailableError, ScanVerdict
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.jobs.attachments import ask_for_scan
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.storage import ObjectStoreError, tenant_key
from hesabketab.kernel.time.clock import SystemClock

__all__ = [
    "AttachmentLinkIn",
    "AttachmentLinkOut",
    "AttachmentOut",
    "AttachmentOwner",
    "AttachmentService",
    "DocumentOwner",
    "DownloadTicket",
    "MalwareScanner",
    "OwnerRef",
    "ScanVerdict",
    "ScannerUnavailableError",
    "register_attachment_owner",
]

log = structlog.get_logger(__name__)
READ, UPLOAD, DELETE = "core.attachment.read", "core.attachment.upload", "core.attachment.delete"
HARD_LIMIT = 1 << 30  # همان CHECK ستون `size_bytes`
MAX_SIZE = SettingKey.integer("core.attachment.max_size_bytes")
ALLOW_UNSCANNED = SettingKey.boolean("core.attachment.allow_unscanned")
_KEEP_ALIVE = 32 << 20
_BUCKET = "files"  # نام مخزن؛ در `fs` فقط جداکنندهٔ کلیدهاست

type AttachmentStatus = Literal["uploaded", "scanning", "clean", "infected", "scan_failed"]


# ---------------------------------------------------------------- سند صاحب


@dataclass(frozen=True, slots=True)
class OwnerRef:
    """سندی که پیوست به آن می‌چسبد: `type` همان `module.aggregate` است، مثل `ledger.journal_entry`."""

    type: str
    id: UUID


class AttachmentOwner(Protocol):
    async def allows(self, uow: UnitOfWork, owner_id: UUID, action: Literal["read", "edit"]) -> bool:
        """آیا کنشگر این سند را می‌بیند یا ویرایش می‌کند؟ سند ناپیدا یا قطعی‌شده برای ویرایش `False` است.

        برای ردیف سند منتظر نمی‌ماند: هنگام پیوند قفل پیوندهای سند و هنگام حذف قفل خود پیوست در دست است و قطعی کردن
        سند هم همان‌ها را می‌خواهد. قفل ردیف سند فقط با `NOWAIT` درست است."""
        ...


@dataclass(frozen=True, slots=True)
class DocumentOwner:
    """صاحبی که دسترسی‌اش دو مجوز در دامنهٔ خود سند است. `scope`: دامنهٔ سند، یا None وقتی چنین سندی نیست."""

    read: str
    edit: str
    scope: Callable[[UnitOfWork, UUID], Awaitable[ScopeRef | None]]

    async def allows(self, uow: UnitOfWork, owner_id: UUID, action: Literal["read", "edit"]) -> bool:
        scope = await self.scope(uow, owner_id)
        permission = self.read if action == "read" else self.edit
        return scope is not None and await current_authorizer().holds(uow, permission, scope)


_OWNERS: dict[str, AttachmentOwner] = {}


def register_attachment_owner(owner_type: str, owner: AttachmentOwner) -> None:
    """ماژول مالک هنگام بار شدن `api` خودش صدا می‌زند."""
    if _OWNERS.setdefault(owner_type, owner) != owner:
        raise ValueError(f"the attachment owner {owner_type!r} is registered twice")


# ---------------------------------------------------------------- DTO


class AttachmentLinkOut(Dto):
    id: UUID
    owner_type: str
    owner_id: UUID
    role: str
    is_locked: bool = Field(description="The document is final: the file can no longer be removed from it.")
    created_at: AwareDatetime

    @classmethod
    def from_row(cls, row: LinkRow) -> Self:
        return cls(**{name: getattr(row, name) for name in cls.model_fields})


class AttachmentOut(Dto):
    id: UUID
    company_id: UUID | None
    file_name: str
    content_type: str = Field(description="Found from the content itself, not from what the sender said.")
    size_bytes: int
    sha256: str = Field(description="Hex SHA-256 of the file.")
    status: AttachmentStatus = Field(description="Only a `clean` file can be downloaded.")
    scanned_at: AwareDatetime | None
    uploaded_by: UUID | None
    uploaded_at: AwareDatetime
    row_version: int
    links: list[AttachmentLinkOut] = Field(description="The documents of this file that you can open.")

    @classmethod
    def from_row(cls, row: AttachmentRow, links: Sequence[LinkRow] = ()) -> Self:
        derived = {"content_type", "sha256", "links"}
        return cls(
            **{name: getattr(row, name) for name in cls.model_fields if name not in derived},
            content_type=row.sniffed_content_type or "application/octet-stream",
            sha256=(row.sha256 or b"").hex(),
            links=[AttachmentLinkOut.from_row(link) for link in links],
        )


class AttachmentLinkIn(Dto):
    owner_type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$", max_length=100)]
    owner_id: UUID
    role: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,40}$")] = "attachment"


@dataclass(frozen=True, slots=True)
class DownloadTicket:
    """اجازهٔ یک دانلود؛ محتوا بیرون از تراکنش و با `AttachmentService.content` خوانده می‌شود."""

    tenant_id: UUID
    attachment_id: UUID
    object_key: str
    key_ref: str = field(repr=False)
    file_name: str = field(repr=False)
    content_type: str
    size: int


# ---------------------------------------------------------------- سرویس


class AttachmentService:
    def __init__(self) -> None:
        self._rows = AttachmentRepository()
        self._settings = SettingsService()

    # ------------------------------------------------------------ بارگذاری

    async def size_limit(self, uow: UnitOfWork, company_id: UUID | None) -> int:
        return min(await self._settings.get(uow, MAX_SIZE, company_id=company_id), HARD_LIMIT)

    async def upload(
        self,
        uow: UnitOfWork,
        *,
        stream: AsyncIterable[bytes],
        file_name: str,
        declared_type: str | None = None,
        company_id: UUID | None = None,
        purpose: str = "attachment",
    ) -> AttachmentOut:
        """محتوا را می‌سنجد، رمز می‌کند و می‌نویسد، و کار اسکن می‌سازد. مجوز را فراخوان می‌سنجد.

        شیء پیش از COMMIT نوشته می‌شود. اگر تراکنش برگردد همین‌جا پاک می‌شود و اگر فرایند کشته شود کار روزانهٔ
        `core.attachment.cleanup` شیء بی‌ردیف را برمی‌دارد.
        """
        vault, tenant_id, attachment_id = service_runtime().vault, uow.tenant_id, uuid7()
        name, limit = clean_file_name(file_name), await self.size_limit(uow, company_id)
        month = SystemClock().now().astimezone(UTC)
        object_key = tenant_key(tenant_id, f"{month:%Y}", f"{month:%m}", str(attachment_id))
        key, key_ref = await vault.new_key(tenant_id, attachment_id)
        await self._rows.add(
            uow,
            {
                "id": attachment_id,
                "company_id": company_id,
                "storage_backend": service_runtime().settings.object_store.kind,
                "bucket": _BUCKET,
                "object_key": object_key,
                "file_name": name,
                "declared_content_type": (declared_type or "")[:200] or None,
                "encryption_key_ref": key_ref,
                "purpose": purpose,
                "uploaded_by": uow.ctx.principal.user_id,
            },
        )
        content = _Measured(uow, stream, limit)
        try:
            await vault.put(object_key, content.read(), key=key, tenant_id=tenant_id, attachment_id=attachment_id)
            kind = content.kind
            row = await self._rows.update(
                uow,
                attachment_id,
                {
                    "status": "uploaded",
                    "file_name": _named(kind, name, declared_type),
                    "sniffed_content_type": kind.content_type,
                    "size_bytes": content.size,
                    "sha256": content.digest,
                    "uploaded_at": func.now(),
                },
            )
            await ask_for_scan(uow, attachment_id)
        except BaseException:
            await _discard(object_key)
            raise
        self._record(uow, "core.attachment.uploaded", row, {"size": content.size, "type": kind.content_type})
        return AttachmentOut.from_row(row)

    # ------------------------------------------------------------ دیدن

    async def get(self, uow: UnitOfWork, attachment_id: UUID) -> AttachmentOut:
        row, links = await self._visible(uow, attachment_id)
        return AttachmentOut.from_row(row, links)

    async def require_linkable(self, uow: UnitOfWork, attachment_id: UUID, *, pointer: str = "/attachment_id") -> None:
        """برای ماژولی که شناسهٔ پیوست را در بدنهٔ درخواست می‌گیرد، پیش از `link`: پیوستی که کاربر نمی‌بیند با
        پیوستی که نیست یکی است."""
        try:
            row, _ = await self._visible(uow, attachment_id)
        except ProblemError as exc:
            missing = FieldError(pointer=pointer, code=ErrorCode.REFERENCE_NOT_FOUND)
            raise ProblemError(ErrorCode.REFERENCE_NOT_FOUND, errors=[missing]) from exc
        await self._require_own_or_upload(uow, row)

    @staticmethod
    async def _require_own_or_upload(uow: UnitOfWork, row: AttachmentRow) -> None:
        """پیوند سند قطعی فایل را برای همیشه نگه می‌دارد، پس دیدن فایل دیگری برای پیوند زدنش بس نیست."""
        if not _is_own(uow, row):
            await current_authorizer().require(uow, UPLOAD, ScopeRef(company_id=row.company_id))

    async def of_owners(self, uow: UnitOfWork, owners: Sequence[OwnerRef]) -> dict[OwnerRef, list[AttachmentOut]]:
        """پیوست‌های سندهایی که فراخوان خودش دسترسی به آن‌ها را سنجیده است."""
        found: dict[OwnerRef, list[AttachmentOut]] = {owner: [] for owner in owners}
        for link, row in await self._rows.of_owners(uow, [(owner.type, owner.id) for owner in owners]):
            found[OwnerRef(link.owner_type, link.owner_id)].append(AttachmentOut.from_row(row, [link]))
        return found

    async def _visible(self, uow: UnitOfWork, attachment_id: UUID) -> tuple[AttachmentRow, list[LinkRow]]:
        """ردیف و پیوندهایی که کنشگر سندشان را می‌بیند."""
        row = await self._rows.get(uow, attachment_id)
        authorizer = current_authorizer()
        if row is None or row.status in {"pending_upload", "deleted"}:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        scope = ScopeRef(company_id=row.company_id)
        if not await authorizer.holds(uow, READ, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        links = [
            link
            for link in await self._rows.links(uow, attachment_id)
            if (owner := _OWNERS.get(link.owner_type)) is not None and await owner.allows(uow, link.owner_id, "read")
        ]
        if not (_is_own(uow, row) or links or await authorizer.holds(uow, DELETE, scope)):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row, links

    # ------------------------------------------------------------ دانلود

    async def open(self, uow: UnitOfWork, attachment_id: UUID) -> DownloadTicket:
        """INV-ATT-04: فقط فایل سالم؛ فایل بررسی‌نشده فقط وقتی کسب‌وکار خودش آن را پذیرفته باشد."""
        row, _ = await self._visible(uow, attachment_id)
        if uow.ctx.impersonation is not None:
            uow.record_audit(
                AuditEntry(
                    action="core.attachment.download",
                    outcome="denied",
                    resource_type="core.attachment",
                    resource_id=row.id,
                    company_id=row.company_id,
                )
            )
            raise ProblemError(ErrorCode.IMPERSONATION_EXPORT_FORBIDDEN)
        if row.status == "infected":
            raise ProblemError(ErrorCode.ATTACHMENT_INFECTED)
        accepted = row.status == "clean" or (
            row.status == "scan_failed" and await self._settings.get(uow, ALLOW_UNSCANNED, company_id=row.company_id)
        )
        if not accepted:
            raise ProblemError(ErrorCode.ATTACHMENT_NOT_READY)
        return DownloadTicket(
            tenant_id=uow.tenant_id,
            attachment_id=row.id,
            object_key=row.object_key,
            key_ref=row.encryption_key_ref,
            file_name=row.file_name,
            content_type=row.sniffed_content_type or "application/octet-stream",
            size=row.size_bytes or 0,
        )

    @staticmethod
    def content(ticket: DownloadTicket) -> AsyncIterator[bytes]:
        """محتوای بازشده، بیرون از هر تراکنش."""
        return service_runtime().vault.open(
            ticket.object_key, ticket.key_ref, tenant_id=ticket.tenant_id, attachment_id=ticket.attachment_id
        )

    # ------------------------------------------------------------ پیوند

    async def attach(self, uow: UnitOfWork, attachment_id: UUID, body: AttachmentLinkIn) -> AttachmentLinkOut:
        """پیوند به درخواست کاربر: هم پیوست را باید ببیند و هم سند را بتواند ویرایش کند."""
        row, _ = await self._visible(uow, attachment_id)
        await self._require_own_or_upload(uow, row)
        owner = OwnerRef(body.owner_type, body.owner_id)
        await self._rows.lock_owner(uow, owner.type, owner.id)  # سند میان این سنجش و پیوند قطعی نمی‌شود
        await self._require_editable(uow, owner)
        return await self.link(uow, attachment_id, owner, body.role)

    async def link(
        self, uow: UnitOfWork, attachment_id: UUID, owner: OwnerRef, role: str = "attachment"
    ) -> AttachmentLinkOut:
        """پیوند از درون ماژول مالک؛ دسترسی را خود ماژول سنجیده است. پیوند تکراری همان پیوند پیشین است (INV-ATT-03)."""
        await self._rows.lock_owner(uow, owner.type, owner.id)
        row = await self._rows.get(uow, attachment_id, lock=True)  # حذف یا نتیجهٔ اسکن هم‌زمان از این پیوند جلو نزند
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if row.status == "infected":
            raise ProblemError(ErrorCode.ATTACHMENT_INFECTED)
        link, added = await self._rows.add_link(
            uow,
            {
                "attachment_id": attachment_id,
                "owner_module": owner.type.partition(".")[0],
                "owner_type": owner.type,
                "owner_id": owner.id,
                "role": role,
                "created_by": uow.ctx.principal.user_id,
            },
        )
        if added:
            self._record(uow, "core.attachment.linked", row, {"owner_type": owner.type, "owner_id": owner.id})
        return AttachmentLinkOut.from_row(link)

    async def lock_links(self, uow: UnitOfWork, owner: OwnerRef) -> int:
        """ماژول مالک در همان تراکنشِ قطعی کردن سند صدا می‌زند: پیوند دیگر برداشته و پیوست دیگر حذف نمی‌شود."""
        await self._rows.lock_owner(uow, owner.type, owner.id)
        await self._rows.lock_of_owner(uow, owner.type, owner.id)
        return await self._rows.lock_links(uow, owner.type, owner.id)

    async def release_links(self, uow: UnitOfWork, owner: OwnerRef) -> None:
        """سندی که پیش از قطعی شدن کنار گذاشته شد پیوست‌هایش را رها می‌کند. پیوند قفل‌شده می‌ماند."""
        await self._rows.lock_owner(uow, owner.type, owner.id)
        await self._rows.lock_of_owner(uow, owner.type, owner.id)
        for attachment_id in await self._rows.remove_owner_links(uow, owner.type, owner.id):
            row = await self._rows.get(uow, attachment_id)
            if row is not None:
                self._record(uow, "core.attachment.unlinked", row, {"owner_type": owner.type, "owner_id": owner.id})

    async def detach(self, uow: UnitOfWork, link_id: UUID) -> None:
        link = await self._rows.link(uow, link_id)
        if link is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        row, _ = await self._visible(uow, link.attachment_id)
        await self._require_editable(uow, OwnerRef(link.owner_type, link.owner_id))
        await self._rows.get(uow, link.attachment_id, lock=True)
        await self._rows.remove_link(uow, link_id)
        details = {"owner_type": link.owner_type, "owner_id": link.owner_id}
        self._record(uow, "core.attachment.unlinked", row, details)

    @staticmethod
    async def _require_editable(uow: UnitOfWork, ref: OwnerRef) -> None:
        owner = _OWNERS.get(ref.type)
        if owner is None:
            pointer = FieldError(pointer="/owner_type", code=ErrorCode.VALIDATION_FAILED)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[pointer])
        if await owner.allows(uow, ref.id, "edit"):
            return
        readable = await owner.allows(uow, ref.id, "read")
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN if readable else ErrorCode.REFERENCE_NOT_FOUND)

    # ------------------------------------------------------------ حذف

    async def delete(self, uow: UnitOfWork, attachment_id: UUID, expected_version: int) -> None:
        """پیوست سند قطعی حذف نمی‌شود (`core.attachment.locked`). پیوست سند دیگر را هم فقط کسی حذف می‌کند که بتواند آن را
        از همان سند جدا کند؛ وگرنه حذف، راه دور زدن سندی بود که منتظر تأیید است. کلید فایل همین‌جا نابود و شیء پس از
        COMMIT پاک می‌شود."""
        await self._visible(uow, attachment_id)
        row = await self._rows.get(uow, attachment_id, lock=True)
        if row is None or row.status == "deleted":  # حذف هم‌زمان جلو زده است
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await current_authorizer().require(uow, DELETE, ScopeRef(company_id=row.company_id))
        if row.row_version != expected_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        links = await self._rows.links(uow, attachment_id)  # پشت قفل ردیف پیوست، پیوند تازه‌ای نمی‌آید
        if any(link.is_locked for link in links):
            raise ProblemError(ErrorCode.ATTACHMENT_LOCKED)
        for link in links:
            owner = _OWNERS.get(link.owner_type)
            if owner is None or not await owner.allows(uow, link.owner_id, "edit"):
                raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        if row.status == "scanning":
            raise ProblemError(ErrorCode.ATTACHMENT_NOT_READY)
        await self._erase(uow, row, "core.attachment.deleted")

    async def purge(self, uow: UnitOfWork, attachment_id: UUID) -> None:
        """حذف پیوستی که دورهٔ نگهداری‌اش گذشته و همین تراکنش قفلش کرده است؛ شرط‌ها و توقیف را کار نگهداری سنجیده است."""
        row = await self._rows.get(uow, attachment_id, lock=True)
        assert row is not None  # noqa: S101 — همین تراکنش قفلش کرده است
        await self._erase(uow, row, "core.attachment.purged")

    async def _erase(self, uow: UnitOfWork, row: AttachmentRow, action: str) -> None:
        await self._rows.remove_links(uow, row.id)
        await self._rows.update(
            uow, row.id, {"status": "deleted", "deleted_at": func.now(), "encryption_key_ref": DESTROYED}
        )
        self._record(uow, action, row, {"size": row.size_bytes})

        async def discard() -> None:
            await _discard(row.object_key)

        uow.run_after_commit(discard)

    @staticmethod
    def _record(uow: UnitOfWork, action: str, row: AttachmentRow, details: dict[str, object]) -> None:
        """نام فایل در ممیزی نمی‌آید: گاهی نام و کد ملی شخص در آن است."""
        uow.record_audit(
            AuditEntry(
                action=action,
                resource_type="core.attachment",
                resource_id=row.id,
                company_id=row.company_id,
                details=details,
            )
        )


def _is_own(uow: UnitOfWork, row: AttachmentRow) -> bool:
    return row.uploaded_by is not None and row.uploaded_by == uow.ctx.principal.user_id


class _Measured:
    """بایت‌ها را یک بار می‌گذراند: سقف، نوع واقعی، اندازه و درهم‌ساز. نتیجه پس از پایان جریان معلوم است."""

    def __init__(self, uow: UnitOfWork, stream: AsyncIterable[bytes], limit: int) -> None:
        self._uow = uow
        self._stream = stream
        self._limit = limit
        self._hash = hashlib.sha256()
        self._inspector = ContentInspector()
        self._kind: FileKind | None = None
        self.size = 0

    @property
    def digest(self) -> bytes:
        return self._hash.digest()

    @property
    def kind(self) -> FileKind:
        if self._kind is None:
            raise RuntimeError("the stream has not been read to its end")
        return self._kind

    async def read(self) -> AsyncIterator[bytes]:
        asked = 0
        async for chunk in self._stream:
            if not chunk:
                continue
            self.size += len(chunk)
            if self.size > self._limit:
                raise ProblemError(ErrorCode.REQUEST_TOO_LARGE)
            self._hash.update(chunk)
            self._feed(chunk)
            if self.size - asked >= _KEEP_ALIVE:  # دیسک کند نباید مهلت بیکاری تراکنش را تمام کند
                asked = self.size
                await self._uow.session.execute(select(1))
            yield chunk
        try:
            self._kind = self._inspector.finish()
        except FileRefusedError as exc:
            raise _refusal(exc) from None

    def _feed(self, chunk: bytes) -> None:
        try:
            self._inspector.feed(chunk)
        except FileRefusedError as exc:
            raise _refusal(exc) from None


_REFUSALS = {
    FileRefusal.EMPTY: ErrorCode.ATTACHMENT_EMPTY,
    FileRefusal.TYPE: ErrorCode.ATTACHMENT_TYPE_NOT_ALLOWED,
    FileRefusal.MISMATCH: ErrorCode.ATTACHMENT_TYPE_MISMATCH,
}


def _refusal(exc: FileRefusedError) -> ProblemError:
    return ProblemError(_REFUSALS[exc.reason])


def _named(kind: FileKind, name: str, declared: str | None) -> str:
    try:
        return named_for(kind, name, declared)
    except FileRefusedError as exc:
        raise _refusal(exc) from None


async def _discard(object_key: str) -> None:
    """بهترین‌تلاش؛ آنچه بماند با کار روزانه پاک می‌شود."""
    try:
        await service_runtime().vault.delete(object_key)
    except ObjectStoreError as exc:
        log.warning("attachment_object_left", object_key=object_key, reason=str(exc))
