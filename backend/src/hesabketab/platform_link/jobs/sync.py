"""کار زمان‌بند `platform_sync.pull_desired_state`: هر ۳۰ ثانیه یک دور `PlatformSync` (۰۱ §۵-۱۱)."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from hesabketab.core.api.tenancy_routes import RoutingStore, SharedSnapshot
from hesabketab.core.api.tenancy_state import ControlDocuments, DesiredStateApplier, TenantProvisioningService
from hesabketab.kernel.db.engine import LOCAL_CELL
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.system_tasks import SystemTask, TaskResult
from hesabketab.kernel.settings import Settings
from hesabketab.platform_link.api.sync import PlatformSync
from hesabketab.platform_link.infra.control_inbox import FolderControlSource

__all__ = ["TASK", "platform_sync_task"]

TASK: Final = "platform_sync.pull_desired_state"
EVERY: Final = timedelta(seconds=30)


def platform_sync_task(settings: Settings) -> SystemTask:
    """کارخانهٔ `ModuleSpec.system_tasks`. نصبی که صندوق کنترل ندارد کار بی‌اثری دارد که همین را گزارش می‌کند."""
    sync = _sync(settings)

    async def run(_: JobStore) -> TaskResult:
        if sync is None:
            return {"source": "none"}
        return dict((await sync.pull()).as_detail())

    return SystemTask(TASK, EVERY, run)


def _sync(settings: Settings) -> PlatformSync | None:
    if settings.control.inbox is None:
        return None
    documents = ControlDocuments.from_settings(settings)
    path = settings.routing_file
    cell = settings.cell_id or LOCAL_CELL
    return PlatformSync(
        source=FolderControlSource(settings.control.inbox),
        documents=documents,
        provisioning=TenantProvisioningService(),
        applier=DesiredStateApplier(documents),
        routing=None if path is None else RoutingStore(path, documents, cell_id=cell),
        shared=SharedSnapshot(settings.valkey_url.resolve()) if settings.valkey_url is not None else None,
    )
