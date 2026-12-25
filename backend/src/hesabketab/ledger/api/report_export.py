"""خروجی اکسل گزارش‌ها: درخواست، فهرست فایل‌های خود کاربر و دانلود (برنامهٔ فاز ۱، S12؛ ADR 0022).

فایل مال کسی است که خواسته: کس دیگر، حتی با همان مجوز، آن را در فهرستش نمی‌بیند و نمی‌گیرد. درخواست و دانلود هر دو عامل
دوم تازه می‌خواهند و هر دو در ممیزی می‌مانند. کلید API عامل دوم ندارد؛ مجوزش را صاحبش با عامل دوم داده است.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final, Literal, Self, override
from uuid import UUID

from pydantic import AwareDatetime, Field

from hesabketab.contracts.dto import Dto
from hesabketab.core.api import (
    AttachmentOut,
    AttachmentOwner,
    AttachmentService,
    DownloadTicket,
    OwnerRef,
    RetentionHook,
    RetentionPolicyService,
    has_recent_mfa,
    register_attachment_owner,
    require_live_actor,
    require_recent_mfa,
)
from hesabketab.kernel.context import Principal, RequestContext, TenantRef, TxMode
from hesabketab.kernel.db.audit import AuditEntry
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.report_sheets import ReportCode, ReportExportIn, check_choices, probe
from hesabketab.ledger.infra.balances import REPORT_EXPORT
from hesabketab.ledger.infra.report_files import expired_files

__all__ = ["LedgerRetention", "ReportExportService", "ReportFileOut", "ReportFilesOut"]

FILE_PURPOSE: Final = "ledger.report_export"
FILE_OWNER: Final = "ledger.report_export"  # شناسهٔ صاحب، خود کاربر است
RETENTION: Final = "tenant_export"
MAX_LISTED: Final = 200
_files = AttachmentService()


class Requester(Dto):
    """کسی که خروجی را خواسته، تا کار پس‌زمینه با دسترسی خود او بخواند نه با دسترسی سامانه."""

    user_id: UUID
    kind: Literal["user", "service"]
    session_id: UUID | None = None
    api_key_id: UUID | None = None
    api_key_permissions: list[str] | None = None
    locale: str

    @classmethod
    def of(cls, ctx: RequestContext) -> Self:
        user_id = ctx.principal.user_id
        if user_id is None:
            raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED)
        granted = ctx.api_key_permissions
        return cls(
            user_id=user_id,
            kind="service" if ctx.principal.kind == "service" else "user",
            session_id=ctx.session_id,
            api_key_id=ctx.principal.api_key_id,
            api_key_permissions=None if granted is None else sorted(granted),
            locale=ctx.locale,
        )

    def context(self, tenant: TenantRef, request_id: str) -> RequestContext:
        granted = self.api_key_permissions
        return RequestContext(
            request_id=request_id,
            tenant=tenant,
            principal=Principal(self.kind, self.user_id, api_key_id=self.api_key_id),
            session_id=self.session_id,
            locale=self.locale,
            api_key_permissions=None if granted is None else frozenset(granted),
        )


class ReportExportOrder(Dto):
    report: ReportCode
    choices: ReportExportIn
    requester: Requester


class ReportFileOut(Dto):
    id: UUID
    company_id: UUID | None
    file_name: str
    size_bytes: int
    state: Literal["checking", "ready", "unchecked", "blocked"] = Field(
        description="Only `ready` can be downloaded. `checking`: the malware scan has not finished. `unchecked`: the "
        "scan could not run; an admin can allow such files in the settings. `blocked`: malware was found."
    )
    created_at: AwareDatetime
    delete_after: AwareDatetime | None = Field(description="The file is deleted some time after this moment.")


class ReportFilesOut(Dto):
    data: list[ReportFileOut] = Field(description=f"Your own files, newest first, at most {MAX_LISTED}.")


class ReportExportService:
    async def request(self, uow: UnitOfWork, report: ReportCode, body: ReportExportIn) -> ReportExportOrder:
        """سنجش درخواست. بازه همین‌جا ثابت می‌شود تا کاری که پس از نیمه‌شب اجرا می‌شود روز دیگری را نشمارد."""
        _step_up(uow.ctx)
        await require_live_actor(uow)
        check_choices(report, body)
        since, to = await probe(uow, report, body)
        order = ReportExportOrder(
            report=report,
            choices=body.model_copy(update={"from_date": since, "to_date": to}),
            requester=Requester.of(uow.ctx),
        )
        uow.record_audit(
            AuditEntry(
                action="ledger.report.export_requested",
                resource_type="ledger.report",
                company_id=body.company_id,
                details={
                    "report": report,
                    "choices": order.choices.model_dump(mode="json", include=body.model_fields_set)
                    | {"from_date": since.isoformat(), "to_date": to.isoformat()},
                },
            )
        )
        return order

    async def files(self, uow: UnitOfWork) -> ReportFilesOut:
        found = await self._mine(uow)
        days = await _kept_days(uow)
        newest = sorted(found.values(), key=lambda f: (f.uploaded_at, f.id), reverse=True)[:MAX_LISTED]
        return ReportFilesOut(data=[_file(item, days) for item in newest])

    async def open(self, uow: UnitOfWork, file_id: UUID) -> DownloadTicket:
        """اجازهٔ دانلود فایل خود کاربر. فایل کس دیگر با فایلی که نیست یکی است."""
        _step_up(uow.ctx)
        if file_id not in await self._mine(uow):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return await _files.open(uow, file_id)

    @staticmethod
    async def record_download(ctx: RequestContext, ticket: DownloadTicket) -> None:
        """ردیف ممیزی پیش از نخستین بایت، در تراکنش خودش."""
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            uow.record_audit(
                AuditEntry(
                    action="ledger.report.downloaded",
                    resource_type="core.attachment",
                    resource_id=ticket.attachment_id,
                    details={"size": ticket.size},
                )
            )

    @staticmethod
    async def _mine(uow: UnitOfWork) -> dict[UUID, AttachmentOut]:
        user_id = uow.ctx.principal.user_id
        if user_id is None:
            return {}
        owner = OwnerRef(FILE_OWNER, user_id)
        return {item.id: item for item in (await _files.of_owners(uow, [owner]))[owner]}


def _step_up(ctx: RequestContext) -> None:
    if ctx.impersonation is not None:  # پشتیبانی هرگز داده بیرون نمی‌برد (D4-2)
        raise ProblemError(ErrorCode.IMPERSONATION_EXPORT_FORBIDDEN)
    if ctx.principal.api_key_id is None:
        require_recent_mfa(ctx)


async def _kept_days(uow: UnitOfWork) -> int | None:
    classes = (await RetentionPolicyService().classes(uow)).classes
    return next((c.override_days or c.default_days for c in classes if c.code == RETENTION), None)


def _file(item: AttachmentOut, days: int | None) -> ReportFileOut:
    states: dict[str, Literal["checking", "ready", "unchecked", "blocked"]] = {
        "clean": "ready",
        "infected": "blocked",
        "scan_failed": "unchecked",
    }
    return ReportFileOut(
        id=item.id,
        company_id=item.company_id,
        file_name=item.file_name,
        size_bytes=item.size_bytes,
        state=states.get(item.status, "checking"),
        created_at=item.uploaded_at,
        delete_after=None if days is None else item.uploaded_at + timedelta(days=days),
    )


class _FileOwner(AttachmentOwner):
    """فایل خروجی در مسیر عمومی پیوست‌ها هم فقط برای خود درخواست‌دهنده، با همان مجوز و عامل دوم، باز می‌شود."""

    @override
    async def allows(self, uow: UnitOfWork, owner_id: UUID, action: Literal["read", "edit"]) -> bool:
        ctx = uow.ctx
        return (
            action == "read"
            and ctx.principal.user_id == owner_id
            and (ctx.principal.api_key_id is not None or has_recent_mfa(ctx))
            and await current_authorizer().holds(uow, REPORT_EXPORT)
        )


register_attachment_owner(FILE_OWNER, _FileOwner())


class LedgerRetention(RetentionHook):
    """فایل‌های خروجی پس از همان دوره‌ای پاک می‌شوند که خروجی کامل کسب‌وکار؛ گزارش را همیشه می‌شود دوباره گرفت."""

    module = "ledger"

    @override
    def classes(self) -> Mapping[str, str]:
        return {"core.attachment": RETENTION}

    @override
    async def purge_expired(self, uow: UnitOfWork, *, cls: str, cutoff: datetime, limit: int) -> int:
        if cls != RETENTION:
            raise ValueError(f"the ledger has no data of class {cls}")
        expired = list(await uow.session.scalars(expired_files(uow, FILE_PURPOSE, cutoff, limit)))
        for attachment_id in expired:
            await _files.purge(uow, attachment_id)
        return len(expired)
