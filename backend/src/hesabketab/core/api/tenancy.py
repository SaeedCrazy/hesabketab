"""قرارداد راه‌اندازی مستأجر و شرکت برای ماژول‌های دیگر (۰۲ §۵.۲۱؛ ADR 0018)."""

from __future__ import annotations

from typing import Protocol

from hesabketab.core.domain.tenancy import CompanyInput, CompanyKind, ProvisionInput
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["CompanyHook", "CompanyInput", "CompanyKind", "ProvisionInput", "TenantProvisionHook"]


class TenantProvisionHook(Protocol):
    """گام یک ماژول در ساخت مستأجر؛ `ModuleSpec.on_tenant_provisioned` مسیر یک تابع `async` با همین امضاست.

    در تراکنش سیستمی همان مستأجر (وضعیت `provisioning`، بی کاربر) اجرا می‌شود و تراکنش را خودش نه باز می‌کند و نه می‌بندد.
    اگر فرایند میانهٔ کار بیفتد همین گام از نو اجرا می‌شود، ولی فقط وقتی اجرای پیشین COMMIT نشده باشد.
    """

    async def __call__(self, uow: UnitOfWork, p: ProvisionInput) -> None: ...


class CompanyHook(Protocol):
    """کاری که یک ماژول برای هر شرکت تازه می‌کند؛ `ModuleSpec.on_company_created` مسیر یک تابع `async` با همین امضاست.

    در ساخت مستأجر پس از `on_tenant_provisioned` همان ماژول و در همان تراکنش، و هنگام افزودن شرکت در تراکنش ساخت شرکت
    صدا زده می‌شود. شکست آن شرکت را هم برمی‌گرداند. مجوز لازم نیست؛ ساخت شرکت خودش `core.company.manage` می‌خواهد.
    """

    async def __call__(self, uow: UnitOfWork, company: CompanyInput) -> None: ...
