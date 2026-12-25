"""رویدادهای ماژول ledger. هر ناحیه رویداد خودش را این‌جا می‌افزاید؛ درون یک `VERSION` فقط فیلد اختیاری اضافه می‌شود.

متن آزاد، مثل دلیل بستن دوره، در رویداد نمی‌آید (برنامهٔ فاز ۱ §۱.۹)؛ گیرنده آن را با مجوز خودش از همان سند می‌خواند.
"""

from __future__ import annotations

from typing import ClassVar, Literal
from uuid import UUID

from hesabketab.contracts.events import DomainEvent

__all__ = [
    "AccountChanged",
    "ChartChanged",
    "DimensionValueMerged",
    "MappingChanged",
    "PeriodModuleLocked",
    "PeriodModuleUnlocked",
    "PeriodStatusChanged",
]


class AccountChanged(DomainEvent):
    """حسابی ساخته، ویرایش، جابه‌جا یا حذف شد. aggregate همان حساب است. ساخت گروهی حساب‌ها `ChartChanged` است."""

    EVENT_TYPE: ClassVar[str] = "ledger.account.changed"

    account_id: UUID
    changed_fields: list[str]
    change: Literal["created", "updated", "moved", "deleted"] = "updated"


class ChartChanged(DomainEvent):
    """قالب، افزونه یا کدینگ شرکت دیگری یک‌جا روی شرکت آمد؛ حساب، قاعدهٔ بُعد و نگاشت با هم عوض شده‌اند.

    برای تک‌تک آن‌ها رویداد `ledger.account.changed` و `ledger.mapping.changed` ساخته نمی‌شود: کش کدینگ و همهٔ کلیدهای
    نگاشت این شرکت کهنه است. aggregate پیکربندی دفتر کل شرکت است.
    """

    EVENT_TYPE: ClassVar[str] = "ledger.coa.changed"

    company_id: UUID
    change: Literal["template_applied", "extension_applied", "copied"]


class DimensionValueMerged(DomainEvent):
    """مقدار بُعد `loser_id` در `winner_id` ادغام شد. aggregate مقدار بازنده است."""

    EVENT_TYPE: ClassVar[str] = "ledger.dimension_value.merged"

    loser_id: UUID
    winner_id: UUID


class MappingChanged(DomainEvent):
    """قاعده‌های یک کلید نگاشت شرکت عوض شد؛ کش نگاشت همان کلید کهنه است. aggregate همان قاعده است."""

    EVENT_TYPE: ClassVar[str] = "ledger.mapping.changed"

    company_id: UUID
    posting_key: str


class PeriodStatusChanged(DomainEvent):
    """وضعیت یک دورهٔ مالی عوض شد. aggregate همان دوره است."""

    EVENT_TYPE: ClassVar[str] = "ledger.period.status_changed"

    period_id: UUID
    from_status: str
    to_status: str
    approval_ref: UUID | None


class PeriodModuleLocked(DomainEvent):
    """ثبت یک ماژول در یک دوره بسته شد (مثلاً پس از فرستادن اظهارنامه). aggregate همان دوره است."""

    EVENT_TYPE: ClassVar[str] = "ledger.period.module_locked"

    period_id: UUID
    module: str


class PeriodModuleUnlocked(DomainEvent):
    """ثبت یک ماژول در یک دوره دوباره باز شد. aggregate همان دوره است."""

    EVENT_TYPE: ClassVar[str] = "ledger.period.module_unlocked"

    period_id: UUID
    module: str
