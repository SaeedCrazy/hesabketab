"""کار `core.export.build`: ساخت و نگه‌داری بستهٔ `.hkx` (۰۲ §۵.۱۵؛ INV-EXP-04، INV-OPS-13).

برای جابه‌جایی و بستن حساب، نخست مستأجر باید `exporting` باشد و سپس هر تراکنشی که پیش از آن آغاز شده تمام شود؛ وگرنه
نوشته‌ای که حصار را با وضعیت `active` گذرانده از بسته جا می‌ماند. اگر وضعیت در میانهٔ ساخت عوض شود بسته دور ریخته می‌شود.

سند `exporting` شاید ساعت‌ها پس از فرمان برسد و در آن وضعیت دیگر فرمان تازه‌ای پذیرفته نمی‌شود. پس کار تا پایان مهلت خود
فرمان صبر می‌کند و این صبر تلاش شمرده نمی‌شود.

کار هیچ ردیف ممیزی نمی‌نویسد: زنجیرهٔ ممیزی خود بخشی از بسته است و پس از snapshot نباید جلو برود.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

import structlog
from pydantic import AwareDatetime, Field
from sqlalchemy import func

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import ExportCompleted, ExportFailed
from hesabketab.core.api.export_package import ExportedPackage, ExportOrder, HkxExporter
from hesabketab.core.api.notifications import NotificationService, Recipient, ResourceRef
from hesabketab.core.domain.hkx import DRAINED, PackageRecipient
from hesabketab.core.infra.export import BUILD, ExportRepository, ExportRow
from hesabketab.core.infra.export_files import VaultTarget, export_signer
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobResult, JobSpec, QueueName, Retryable
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["EXPORT_BUILD", "ExportBuildIn", "ExportBuildJob", "close_abandoned"]

log = structlog.get_logger(__name__)

DRAIN_TIMEOUT: Final = timedelta(minutes=5)
_STATEMENT: Final = DRAIN_TIMEOUT + timedelta(minutes=1)
_WAIT: Final = timedelta(minutes=1)
_AGGREGATE = "core.tenant_export"


class ExportBuildIn(Dto):
    export_id: UUID
    recipient_public: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    # مهلت فرمان صفحهٔ کنترل: تا آن وقت کار منتظر آماده شدن مستأجر می‌ماند. None: درخواست کاربر، با همان سقف تلاش
    wait_until: AwareDatetime | None = None


@dataclass(frozen=True, slots=True)
class _Prepared:
    order: ExportOrder
    exporting_since: datetime | None  # فقط برای هدفی که نویسنده‌هایش تخلیه شده‌اند


@dataclass(frozen=True, slots=True)
class _Failed:
    """شکستی که تلاش دوباره عوضش نمی‌کند. به `finish` می‌رسد تا ردیف صدور هم همان لحظه شکست‌خورده شود."""

    code: str


@dataclass(frozen=True, slots=True)
class _Built:
    package: ExportedPackage
    target: VaultTarget


class ExportBuildJob:
    def __init__(self, clock: Clock | None = None) -> None:
        self._rows = ExportRepository()
        self._clock = clock or SystemClock()

    async def prepare(self, uow: UnitOfWork, payload: ExportBuildIn, job: JobContext) -> _Prepared | _Failed | None:
        row = await self._rows.get(uow, payload.export_id, lock=True)
        if row is None or row.status not in {"queued", "running"}:
            return None
        try:
            if await self._rows.blocked_by(uow) is not None:
                raise Retryable(ErrorCode.EXPORT_BLOCKED.value)
            since = await self._drained(uow) if row.purpose in DRAINED else None
        except Retryable as exc:
            if payload.wait_until is not None and self._clock.now() < payload.wait_until:
                raise Retryable(exc.code, after=_WAIT, counted=False) from None
            if payload.wait_until is None and job.attempt < job.max_attempts:
                raise
            await self._rows.set(uow, row.id, {"status": "running"})
            return _Failed(exc.code)
        await self._rows.set(uow, row.id, {"status": "running", "started_at": func.now()})
        assert uow.ctx.tenant is not None  # noqa: S101 — کار همیشه مستأجر دارد
        return _Prepared(_order(uow.ctx.tenant, row, payload), since)

    async def _drained(self, uow: UnitOfWork) -> datetime:
        since = await self._rows.exporting_since(uow)
        if since is None:
            raise Retryable(ErrorCode.EXPORT_WRONG_STATE.value)
        if not await self._rows.drain(uow, DRAIN_TIMEOUT):
            log.error("export_drain_timeout", tenant_id=str(uow.tenant_id))  # تراکنشی گیر کرده است
            raise Retryable(ErrorCode.EXPORT_DRAIN_TIMEOUT.value)
        return since

    async def call(self, prepared: _Prepared | _Failed, job: JobContext) -> _Built | _Failed:
        if isinstance(prepared, _Failed):
            return prepared
        runtime, order = service_runtime(), prepared.order
        try:
            exporter = HkxExporter(export_signer(runtime.settings))
            target = VaultTarget(runtime.export_vault, order.tenant.tenant_id, order.export_id)
            return _Built(await exporter.export(order, target, report=job.report), target)
        except ProblemError as exc:
            if CATALOG[exc.code].retryable and job.attempt < job.max_attempts:
                raise
            return _Failed(exc.code.value)
        except Exception as exc:
            if job.attempt < job.max_attempts:
                raise
            log.exception("export_failed", export_id=str(order.export_id), error=type(exc).__name__)
            return _Failed(ErrorCode.INTERNAL_UNEXPECTED.value)

    async def finish(
        self,
        uow: UnitOfWork,
        payload: ExportBuildIn,
        prepared: _Prepared | _Failed,
        result: _Built | _Failed,
        job: JobContext,
    ) -> JobResult:
        row = await self._rows.get(uow, payload.export_id, lock=True)
        if row is None or row.status != "running":
            return None
        if isinstance(result, _Built) and await self._reopened(uow, prepared):
            uow.run_after_commit(result.target.discard)
            result = _Failed(ErrorCode.EXPORT_WRONG_STATE.value)
        if isinstance(result, _Failed):
            await self._rows.set(uow, row.id, {"status": "failed", "error": {"code": result.code}})
            await _failed(uow, row.id, row.purpose, row.requested_by, result.code)
            return {"status": "failed", "export_id": str(row.id), "code": result.code}
        package, target = result.package, result.target
        await self._rows.complete(
            uow,
            row.id,
            {
                "object_key": target.object_key,
                "encryption_key_ref": target.key_ref,
                "sha256": package.sha256,
                "size_bytes": package.size,
                "manifest": dict(package.manifest),
                "signature": package.signature,
                "signing_key_id": package.kid,
                "schema_version": package.manifest["generator"]["schema_version"],
                "app_version": package.manifest["generator"]["app_version"],
            },
        )
        event = ExportCompleted(export_id=row.id, purpose=row.purpose)
        uow.record_event(event, aggregate_type=_AGGREGATE, aggregate_id=row.id)
        ready = await self._rows.get(uow, row.id)
        assert ready is not None and ready.expires_at is not None  # noqa: S101, PT018 — همین تراکنش آن را نوشته است
        await _tell(uow, row.id, row.requested_by, "core.export_completed", {"until": ready.expires_at})
        return {"status": "completed", "export_id": str(row.id), "size_bytes": package.size}

    async def _reopened(self, uow: UnitOfWork, prepared: _Prepared | _Failed) -> bool:
        """هدف جابه‌جایی: اگر در میانهٔ ساخت نوشتن دوباره باز شده باشد بسته شاید چیزی کم دارد."""
        if isinstance(prepared, _Failed) or prepared.exporting_since is None:
            return False
        return await self._rows.exporting_since(uow) != prepared.exporting_since


def _order(tenant: TenantRef, row: ExportRow, payload: ExportBuildIn) -> ExportOrder:
    recipient = None if payload.recipient_public is None else PackageRecipient(bytes.fromhex(payload.recipient_public))
    if (recipient.fingerprint if recipient else None) != row.recipient_key_fingerprint:
        raise ProblemError(ErrorCode.INTERNAL_INVARIANT)  # کار و ردیفش در یک تراکنش نوشته شده‌اند
    return ExportOrder(
        export_id=row.id,
        tenant=tenant,
        purpose=row.purpose,
        requested_by_user_id=row.requested_by,
        requested_by_staff_id=row.requested_by_staff_id,
        recipient=recipient,
    )


async def _failed(uow: UnitOfWork, export_id: UUID, purpose: str, requested_by: UUID | None, code: str) -> None:
    event = ExportFailed(export_id=export_id, purpose=purpose, code=code)
    uow.record_event(event, aggregate_type=_AGGREGATE, aggregate_id=export_id)
    await _tell(uow, export_id, requested_by, "core.export_failed", {})


async def _tell(
    uow: UnitOfWork, export_id: UUID, requested_by: UUID | None, template: str, params: Mapping[str, datetime]
) -> None:
    """خبر درون‌برنامه به خود درخواست‌دهنده. صدور صفحهٔ کنترل کاربری ندارد، و در `exporting` چیزی پس از snapshot نوشته
    نمی‌شود."""
    if requested_by is None or await ExportRepository().exporting_since(uow) is not None:
        return
    await NotificationService().notify(
        uow,
        category="core.system",
        template_code=template,
        params=params,
        recipients=[Recipient(user_id=requested_by)],
        resource=ResourceRef(_AGGREGATE, export_id),
        dedupe_key=f"{template}:{export_id}",
    )


async def close_abandoned(uow: UnitOfWork) -> int:
    """صدورهایی که کارشان مرده یا لغو شده است بسته می‌شوند؛ پیش از درخواست تازه و در پاک‌سازی روزانه. تا آن وقت
    `ExportRow.settled` همان نتیجه را نشان می‌دهد."""
    closed = await ExportRepository().close_abandoned(uow)
    for row in closed:
        assert row.error is not None  # noqa: S101 — همان دستور آن را نوشته است
        code = str(row.error["code"])
        event = ExportFailed(export_id=row.id, purpose=row.purpose, code=code)
        uow.record_event(event, aggregate_type=_AGGREGATE, aggregate_id=row.id)
        if code != ErrorCode.EXPORT_CANCELLED.value:  # کسی که لغو کرده خودش می‌داند
            await _tell(uow, row.id, row.requested_by, "core.export_failed", {})
    return len(closed)


EXPORT_BUILD = JobSpec(
    kind=BUILD,
    queue=QueueName.HEAVY,
    payload_model=ExportBuildIn,
    handler=ExportBuildJob(),
    max_attempts=10,
    backoff_cap_s=900,
    read_only_tenant="write",
    statement_timeout=_STATEMENT,
)
