"""صدور به پرونده از خط فرمان، و برداشتن بسته‌ای که کار صدور پیش‌تر ساخته است (ADR 0018).

هر دو فقط روی ماشین سرور است. صدور مستقیم صف کار و ردیف `core.tenant_export` ندارد و هیچ چیزی در پایگاه داده نمی‌نویسد؛
خبرش در لاگ همان ماشین می‌ماند. برداشتن بستهٔ آماده تنها راه بسته‌ای است که برای نصب دیگری راز دارد، چون آن بسته از API
بیرون نمی‌رود؛ خواندنش هم مثل دانلود کاربر ممیزی می‌شود.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final
from uuid import UUID

import structlog

from hesabketab.contracts.control import ExportPurpose
from hesabketab.core.api.export import ExportService, ExportTicket
from hesabketab.core.api.export_package import ExportedPackage, ExportOrder, HkxExporter
from hesabketab.core.domain.hkx import DRAINED, PackageRecipient
from hesabketab.core.infra.export import ExportRepository
from hesabketab.core.infra.export_files import FileTarget, Metered, export_signer
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.infra.tenancy import find_tenant
from hesabketab.kernel.context import RequestContext, TenantRef, TxMode
from hesabketab.kernel.db.uow import current_db_router, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7

__all__ = ["export_to_file", "fetch_to_file"]

log = structlog.get_logger(__name__)
DRAIN_TIMEOUT: Final = timedelta(minutes=5)


async def export_to_file(
    slug: str, path: Path, *, purpose: ExportPurpose, recipient: PackageRecipient | None
) -> ExportedPackage:
    signer = export_signer(service_runtime().settings)
    tenant = await find_tenant(current_db_router(), slug)
    if tenant is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    export_id = uuid7()
    since = await _ready(tenant, purpose, export_id=str(export_id))
    order = ExportOrder(export_id, tenant, purpose, recipient=recipient)
    package = await HkxExporter(signer).export(order, FileTarget(path))
    if since is not None and await _ready(tenant, purpose, export_id=str(export_id)) != since:
        await asyncio.to_thread(path.unlink)  # نوشتن در میانهٔ صدور دوباره باز شده است
        raise ProblemError(ErrorCode.EXPORT_WRONG_STATE)
    log.info("exported", tenant_id=str(tenant.tenant_id), export_id=str(export_id), purpose=purpose, bytes=package.size)
    return package


async def fetch_to_file(slug: str, export_id: UUID, path: Path) -> ExportTicket:
    """بستهٔ آمادهٔ یک صدور را در پروندهٔ تازه می‌گذارد؛ محتوا هنگام نوشتن با SHA-256 ثبت‌شده سنجیده می‌شود."""
    tenant = await find_tenant(current_db_router(), slug)
    if tenant is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    service, ctx = ExportService(), RequestContext.system(tenant, request_id=f"fetch:{export_id}")
    async with unit_of_work(ctx, TxMode.READ) as uow:
        ticket = await service.open_for_operator(uow, export_id)
    await service.record_download(ctx, ticket)
    content = Metered(service.content(ticket))
    await FileTarget(path).write(content)
    if content.sha256 != ticket.sha256:  # رمز ذخیره‌ساز هر تکه را سنجیده است؛ این یعنی ردیف و شیء مال هم نیستند
        await asyncio.to_thread(path.unlink)
        raise ProblemError(ErrorCode.EXPORT_NOT_AVAILABLE)
    return ticket


async def _ready(tenant: TenantRef, purpose: ExportPurpose, *, export_id: str) -> datetime | None:
    """همان شرط‌های کار صدور: هیچ مانعی نباشد و برای جابه‌جایی، حصار بسته و نویسنده‌های پیشین تمام شده باشند."""
    rows = ExportRepository()
    ctx = RequestContext.system(tenant, request_id=f"export:{export_id}")
    async with unit_of_work(ctx, TxMode.READ, statement_timeout=DRAIN_TIMEOUT + timedelta(minutes=1)) as uow:
        if await rows.blocked_by(uow) is not None:
            raise ProblemError(ErrorCode.EXPORT_BLOCKED)
        if purpose not in DRAINED:
            return None
        since = await rows.exporting_since(uow)
        if since is None:
            raise ProblemError(ErrorCode.EXPORT_WRONG_STATE)
        if not await rows.drain(uow, DRAIN_TIMEOUT):
            raise ProblemError(ErrorCode.EXPORT_DRAIN_TIMEOUT)
    return since
