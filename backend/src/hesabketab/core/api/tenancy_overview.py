"""نمای مدیر سیستم از مستأجرهای یک نصب، بی باز کردن یک مستأجر (`hk tenant status`؛ نقش `hk_migrator`)."""

from __future__ import annotations

from hesabketab.core.infra.tenancy_overview import TenantRow, tenant_overview

__all__ = ["TenantRow", "tenant_overview"]
