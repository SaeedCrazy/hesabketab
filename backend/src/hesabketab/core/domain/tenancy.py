"""چرخهٔ عمر مستأجر: ورودی قلاب‌های راه‌اندازی، وضعیت گام‌ها و کلیدهای حق استفاده (۰۲ §۵.۲۱، ۰۹ §۵؛ ADR 0018)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from hesabketab.contracts.fiscal import FirstFiscalYear

__all__ = [
    "LIMITED",
    "MODULE_FEATURE_PREFIX",
    "CompanyInput",
    "CompanyKind",
    "Entitlement",
    "ProvisionInput",
    "ProvisionStatus",
    "StepState",
    "enabled_features",
    "module_enabled",
]

CompanyKind = Literal["live", "rehearsal"]
MODULE_FEATURE_PREFIX: Final = "modules."
# کلیدهای شمارشی که پایگاه داده سقف سخت آن‌ها را در COMMIT می‌سنجد (`core.entitlement_limit_check`)
LIMITED: Final = frozenset({"core.members.active", "core.devices.active", "core.branches", "core.companies"})


@dataclass(frozen=True, slots=True)
class ProvisionInput:
    """آنچه هر ماژول برای گام خودش در فرمان `tenant.provision` می‌گیرد. شمارهٔ مالک در آن نیست."""

    command_id: UUID
    tenant_id: UUID
    owner_user_id: UUID
    company_id: UUID  # نخستین شرکت؛ ماژول آن را در `on_company_created` راه می‌اندازد
    locale: str
    timezone: str
    deployment: str
    industry_packs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CompanyInput:
    """شرکتی که همین حالا ساخته شد؛ یا نخستین شرکت در راه‌اندازی، یا شرکتی که مدیر افزود (`created_by`)."""

    company_id: UUID
    code: str
    name: str
    kind: CompanyKind = "live"
    created_by: UUID | None = None  # None: راه‌اندازی مستأجر، بی کاربر
    industry_packs: tuple[str, ...] = ()
    first_fiscal_year: FirstFiscalYear | None = None  # None: سال شمسی جاری


class ProvisionStatus(StrEnum):
    """`core.tenant_provisioning.status`."""

    CORE_DONE = "core_done"
    MODULES_RUNNING = "modules_running"
    COMPLETED = "completed"
    FAILED = "failed"


class StepState(StrEnum):
    """`core.tenant_provisioning.steps[<module>]`."""

    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Entitlement:
    """یک ردیف `core.tenant_entitlement`."""

    enabled: bool
    limit: int | None
    hard: bool


def module_enabled(entitlements: Mapping[str, Entitlement], module: str) -> bool:
    """ماژولی که حالت مطلوب نامش را نبرده بسته نیست: فقط خاموش بودن صریح آن را می‌بندد (نصب تک‌مشتری، نسخهٔ قدیمی‌تر
    پنل)."""
    found = entitlements.get(f"{MODULE_FEATURE_PREFIX}{module}")
    return found is None or found.enabled


def enabled_features(entitlements: Mapping[str, Entitlement]) -> list[str]:
    return sorted(key for key, value in entitlements.items() if value.enabled)
