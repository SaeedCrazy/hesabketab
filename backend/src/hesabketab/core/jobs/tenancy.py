"""گام هسته در راه‌اندازی مستأجر: زمان‌بندی‌های سامانه‌ای هر کسب‌وکار (۰۲ §۵.۲۱).

بی این‌ها زنجیرهٔ ممیزی هرگز بررسی نمی‌شود، درخواست تأیید منقضی نمی‌شود، پیامک مانده پاک نمی‌شود و پیوست اسکن‌نشده دوباره
سنجیده نمی‌شود. بی کار نگهداری هم اعلان و بستهٔ خروجی کهنه برای همیشه می‌ماند.
"""

from __future__ import annotations

from hesabketab.core.api.tenancy import ProvisionInput
from hesabketab.core.jobs.approvals import ensure_approval_schedules
from hesabketab.core.jobs.attachments import ensure_attachment_schedules
from hesabketab.core.jobs.audit import ensure_audit_schedules
from hesabketab.core.jobs.notifications import ensure_notification_schedules
from hesabketab.core.jobs.retention import ensure_retention_schedules
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["ensure_core_schedules", "provision_core"]


async def ensure_core_schedules(uow: UnitOfWork) -> None:
    """همهٔ زمان‌بندی‌های core؛ تکرارش بی‌اثر است. بستهٔ `.hkx` زمان‌بندی‌ها را همراه خود دارد."""
    await ensure_audit_schedules(uow)
    await ensure_approval_schedules(uow)
    await ensure_notification_schedules(uow)
    await ensure_attachment_schedules(uow)
    await ensure_retention_schedules(uow)


async def provision_core(uow: UnitOfWork, p: ProvisionInput) -> None:
    """`ModuleSpec.on_tenant_provisioned` ماژول core."""
    await ensure_core_schedules(uow)
