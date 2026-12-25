"""صدور کامل یک کسب‌وکار: درخواست، دیدن، دانلود و فرمان صفحهٔ کنترل (۰۲ §۵.۱۵، §۶؛ INV-EXP-01، ADR 0018).

کاربر فقط بستهٔ پشتیبان می‌گیرد و آن بسته هیچ رازی ندارد. جابه‌جایی و بستن حساب فرمان امضاشدهٔ صفحهٔ کنترل می‌خواهد
(`tenant.export`)، چون پس از آن نسخهٔ این سلول دیگر سرویس نمی‌دهد. ساخت بسته در `core.export.build` است.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Self
from uuid import UUID

import structlog
from pydantic import AwareDatetime, Field

from hesabketab.contracts.control import ExportPurpose, TenantExportCommand
from hesabketab.contracts.dto import Dto
from hesabketab.core.api.authz import critical_actor
from hesabketab.core.api.identity_sessions import require_recent_mfa
from hesabketab.core.domain.attachments import FileDamagedError
from hesabketab.core.domain.hkx import DRAINED, PackageRecipient
from hesabketab.core.infra.export import ExportRepository, ExportRow
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.jobs.export import EXPORT_BUILD, ExportBuildIn, close_abandoned
from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, current_db_router, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs import JobQueue
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError
from hesabketab.kernel.storage import ObjectMissingError
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["ExportFailure", "ExportIn", "ExportOut", "ExportService", "ExportTicket"]

log = structlog.get_logger(__name__)

CREATE, DOWNLOAD = "core.export.create", "core.export.download"
_TYPE = "core.tenant_export"


class ExportIn(Dto):
    purpose: Literal["backup", "archive"] = Field(
        default="backup", description="`archive` is a copy to keep outside, for example at the end of a year."
    )


class ExportFailure(Dto):
    code: str = Field(description="An error code of the catalogue.")


class ExportOut(Dto):
    id: UUID
    purpose: ExportPurpose
    status: Literal["queued", "running", "completed", "failed", "expired"]
    requested_by: UUID | None = Field(description="Null when the platform asked for it.")
    job_id: UUID | None = Field(description="The background job that builds it; its progress and its cancel are there.")
    include_secrets: bool = Field(description="Never true for an export of this API.")
    size_bytes: int | None
    sha256: str | None = Field(description="Of the downloaded file, in hexadecimal.")
    signing_key_id: str | None
    error: ExportFailure | None
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    expires_at: AwareDatetime | None = Field(description="The package cannot be downloaded after this.")

    @classmethod
    def from_row(cls, stored: ExportRow) -> Self:
        row = stored.settled()  # کار لغوشده یا مرده: صدور همان لحظه پایان‌یافته دیده می‌شود
        return cls(
            id=row.id,
            purpose=row.purpose,
            status=row.status,
            requested_by=row.requested_by,
            job_id=row.job_id,
            include_secrets=row.include_secrets,
            size_bytes=row.size_bytes,
            sha256=row.sha256.hex() if row.sha256 is not None else None,
            signing_key_id=row.signing_key_id,
            error=None if row.error is None else ExportFailure(code=str(row.error.get("code"))),
            created_at=row.created_at,
            started_at=row.started_at,
            completed_at=row.completed_at,
            expires_at=row.expires_at,
        )


@dataclass(frozen=True, slots=True)
class ExportTicket:
    """آنچه دانلود پس از بسته شدن تراکنش لازم دارد."""

    export_id: UUID
    tenant: TenantRef
    file_name: str
    size: int
    sha256: bytes
    object_key: str = field(repr=False)
    key_ref: str = field(repr=False)


def _reader(ctx: RequestContext) -> str:
    """کسی که بسته را برداشته است: کاربر برنامه، یا گردانندهٔ سرور از خط فرمان."""
    user_id = ctx.principal.user_id
    return "operator" if user_id is None else str(user_id)


# کسب‌وکار `read_only` یا `suspended` هم حق گرفتن دادهٔ خودش و بستن حساب را دارد؛ همان ردیف فهرست مجاز مسیر HTTP
_REQUEST = WriteScope.route("core.export.request")


class ExportService:
    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._rows = ExportRepository()
        self._jobs = JobQueue()

    async def request(self, uow: UnitOfWork, body: ExportIn) -> ExportOut:
        """درخواست کاربر؛ بسته پس‌زمینه ساخته می‌شود و هیچ رازی ندارد."""
        by = await critical_actor(uow, CREATE)
        if service_runtime().settings.signing.export_key_file is None:
            raise ProblemError(ErrorCode.EXPORT_NOT_CONFIGURED)
        await self._rows.serialize(uow)
        await close_abandoned(uow)
        if await self._rows.unfinished(uow) is not None:
            raise ProblemError(ErrorCode.EXPORT_ALREADY_RUNNING)
        export_id = uuid7()
        job_id = await self._enqueue(uow, ExportBuildIn(export_id=export_id))
        await self._rows.add(uow, {"id": export_id, "purpose": body.purpose, "requested_by": by, "job_id": job_id})
        uow.record_audit(
            AuditEntry(
                action="core.export.requested",
                resource_type=_TYPE,
                resource_id=export_id,
                details={"purpose": body.purpose},
            )
        )
        return ExportOut.from_row(await self._existing(uow, export_id))

    async def get(self, uow: UnitOfWork, export_id: UUID) -> ExportOut:
        return ExportOut.from_row(await self._existing(uow, export_id))

    # ------------------------------------------------------------ دانلود

    async def open(self, uow: UnitOfWork, export_id: UUID) -> ExportTicket:
        """همهٔ دادهٔ کسب‌وکار در یک پرونده است؛ پس خواندنش هم عامل دوم تازه می‌خواهد. بسته‌ای که رازها را برای گیرندهٔ دیگری
        دارد از این راه بیرون نمی‌رود."""
        require_recent_mfa(uow.ctx)
        row = await self._existing(uow, export_id)
        if row.include_secrets:
            raise ProblemError(ErrorCode.EXPORT_NOT_AVAILABLE)
        return self._ticket(uow, row)

    async def open_for_operator(self, uow: UnitOfWork, export_id: UUID) -> ExportTicket:
        """بسته برای ابزار خط فرمان روی خود سرور (`hk hkx fetch`)، حتی اگر برای یک گیرنده راز داشته باشد؛ رازها فقط با
        کلید خصوصی همان گیرنده باز می‌شوند."""
        return self._ticket(uow, await self._existing(uow, export_id))

    def _ticket(self, uow: UnitOfWork, row: ExportRow) -> ExportTicket:
        ready = row.status == "completed" and row.expires_at is not None and row.expires_at > self._clock.now()
        if not ready or row.object_key is None or row.encryption_key_ref is None:
            raise ProblemError(ErrorCode.EXPORT_NOT_AVAILABLE)
        tenant, size, done, digest = uow.ctx.tenant, row.size_bytes, row.completed_at, row.sha256
        assert tenant and size is not None and done and digest  # noqa: S101, PT018 — CHECK بستهٔ کامل
        name = f"tenant-{tenant.slug}-{done:%Y%m%dT%H%M%SZ}.hkx"
        return ExportTicket(row.id, tenant, name, size, digest, row.object_key, row.encryption_key_ref)

    async def record_download(self, ctx: RequestContext, ticket: ExportTicket) -> None:
        """ردیف ممیزی پیش از نخستین بایت. در کسب‌وکار فقط‌خواندنی حصار نوشتن آن را نمی‌پذیرد؛ مشتری باید بتواند دادهٔ خودش
        را بردارد، پس آن‌جا فقط در لاگ می‌ماند تا ردیف `core.export.download` بازبینی و فعال شود (ADR 0018). در
        `exporting` هم زنجیرهٔ ممیزی خود درون بسته است و پس از snapshot جلو نمی‌رود."""
        tenant = ticket.tenant
        if tenant.status is not TenantStatus.ACTIVE:
            log.warning(
                "export_downloaded",
                tenant_id=str(tenant.tenant_id),
                export_id=str(ticket.export_id),
                by=_reader(ctx),
                tenant_status=tenant.status.value,
            )
            return
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            uow.record_audit(
                AuditEntry(
                    action="core.export.downloaded",
                    resource_type=_TYPE,
                    resource_id=ticket.export_id,
                    details={"by": _reader(ctx)},
                )
            )

    async def content(self, ticket: ExportTicket) -> AsyncIterator[bytes]:
        opened = service_runtime().export_vault.open(
            ticket.object_key, ticket.key_ref, tenant_id=ticket.tenant.tenant_id, attachment_id=ticket.export_id
        )
        try:
            async for chunk in opened:
                yield chunk
        except (ObjectMissingError, FileDamagedError) as exc:
            log.error("export_unreadable", export_id=str(ticket.export_id), reason=str(exc))
            raise ProblemError(ErrorCode.EXPORT_NOT_AVAILABLE) from None

    # ------------------------------------------------------------ فرمان صفحهٔ کنترل

    async def order(self, cmd: TenantExportCommand) -> bool:
        """فرمان بازشدهٔ `tenant.export`. False: پیش‌تر ثبت شده است.

        سرویس سیستمی است و تراکنش خودش را باز می‌کند. فرمان پیش از سند `exporting` فرستاده می‌شود: پس از بسته شدن حصار فقط
        خود کار صدور می‌نویسد، پس کار باید از پیش در صف باشد؛ کار تا پایان مهلت همین فرمان منتظر `exporting` می‌ماند.
        """
        cell = current_db_router().cell_id
        if cmd.cell_id != cell:
            raise UntrustedDocumentError(Refusal.WRONG_TARGET, f"the command is for cell {cmd.cell_id}")
        drained = cmd.purpose in DRAINED
        if drained != cmd.drain:
            raise UntrustedDocumentError(Refusal.MALFORMED, f"drain must be {drained} for {cmd.purpose}")
        key = cmd.recipient_public_key
        recipient = None if key is None else PackageRecipient(bytes.fromhex(key))
        ref = TenantRef(cmd.tenant_id, "", cell, TenantStatus.ACTIVE)
        ctx = RequestContext.system(ref, request_id=f"export:{cmd.command_id}")
        async with unit_of_work(ctx, TxMode.WRITE, write_scope=_REQUEST) as uow:
            await self._rows.serialize(uow)
            if await self._rows.get(uow, cmd.command_id) is not None:
                return False
            if self._clock.now() >= cmd.expires_at:
                raise UntrustedDocumentError(Refusal.EXPIRED, "the export command has expired")
            payload = ExportBuildIn(export_id=cmd.command_id, recipient_public=key, wait_until=cmd.expires_at)
            values: Mapping[str, Any] = {
                "id": cmd.command_id,
                "job_id": await self._enqueue(uow, payload),
                "purpose": cmd.purpose,
                "requested_by_staff_id": cmd.requested_by_staff_id,
                "include_secrets": recipient is not None,
                "recipient_key_fingerprint": recipient.fingerprint if recipient else None,
            }
            await self._rows.add(uow, values)
            uow.record_audit(
                AuditEntry(
                    action="core.export.requested",
                    resource_type=_TYPE,
                    resource_id=cmd.command_id,
                    details={"purpose": cmd.purpose, "staff_id": str(cmd.requested_by_staff_id)},
                )
            )
        return True

    # ------------------------------------------------------------ کمکی

    async def _enqueue(self, uow: UnitOfWork, payload: ExportBuildIn) -> UUID | None:
        return await self._jobs.enqueue(uow, EXPORT_BUILD, payload, dedupe_key=str(payload.export_id))

    async def _existing(self, uow: UnitOfWork, export_id: UUID) -> ExportRow:
        row = await self._rows.get(uow, export_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row
