"""رویدادهای ماژول ledger. هر ناحیه رویداد خودش را این‌جا می‌افزاید؛ درون یک `VERSION` فقط فیلد اختیاری اضافه می‌شود.

متن آزاد، مثل دلیل بستن دوره، در رویداد نمی‌آید (برنامهٔ فاز ۱ §۱.۹)؛ گیرنده آن را با مجوز خودش از همان سند می‌خواند.
"""

from __future__ import annotations

from datetime import date
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import Field

from hesabketab.contracts.events import DomainEvent

__all__ = [
    "AccountChanged",
    "ChartChanged",
    "DimensionValueMerged",
    "FiscalYearClosed",
    "FiscalYearFinalized",
    "FiscalYearLocked",
    "FiscalYearReopened",
    "JournalPosted",
    "JournalReversed",
    "JournalVoided",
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


class JournalPosted(DomainEvent):
    """سندی در دفتر نشست. aggregate خود سند است. سند ابطال و برگشت این رویداد را ندارند."""

    EVENT_TYPE: ClassVar[str] = "ledger.journal.posted"

    journal_id: UUID
    company_id: UUID
    fiscal_year_id: UUID
    journal_date: date
    journal_type: str
    source_module: str
    source_doc_type: str | None
    source_doc_id: UUID | None
    source_doc_no: str | None
    source_event: str
    reference_no: int
    total_debit_base: str = Field(pattern=r"^[0-9]{1,20}(\.[0-9]{1,4})?$")  # مبلغ دهدهی به ارز پایه، نه عدد JSON
    line_count: int


class JournalVoided(DomainEvent):
    """سند موقت باطل شد و سند آینه‌اش کنارش نشست. aggregate سند اصلی است؛ دلیل در ممیزی است."""

    EVENT_TYPE: ClassVar[str] = "ledger.journal.voided"

    journal_id: UUID
    void_journal_id: UUID


class JournalReversed(DomainEvent):
    """برای سند، سند معکوس ثبت شد. aggregate سند اصلی است و خودش عوض نشده است."""

    EVENT_TYPE: ClassVar[str] = "ledger.journal.reversed"

    journal_id: UUID
    reversal_journal_id: UUID
    reversal_date: date
    source_event: str


class FiscalYearFinalized(DomainEvent):
    """دفتر تا این روز قطعی شد. aggregate سال مالی است. شماره‌ها خالی است وقتی سند موقتی نبود و فقط بُرش جلو رفت."""

    EVENT_TYPE: ClassVar[str] = "ledger.fiscal_year.finalized"

    fiscal_year_id: UUID
    through: date
    from_permanent_no: int | None
    to_permanent_no: int | None
    chain_head: str | None = Field(pattern=r"^[0-9a-f]{64}$")


class _YearRun(DomainEvent):
    fiscal_year_id: UUID
    run_id: UUID | None
    net_result_base: str | None = Field(pattern=r"^-?[0-9]{1,20}(\.[0-9]{1,4})?$")  # سود سال؛ منفی یعنی زیان


class FiscalYearClosed(_YearRun):
    """سال با سندهای پایان سال بسته شد و افتتاحیهٔ سال بعد ثبت است. aggregate سال مالی است."""

    EVENT_TYPE: ClassVar[str] = "ledger.fiscal_year.closed"


class FiscalYearReopened(_YearRun):
    """بستن سال برگشت خورد: سندهای پایان سال و افتتاحیهٔ سال بعد باطل شدند. aggregate سال مالی است."""

    EVENT_TYPE: ClassVar[str] = "ledger.fiscal_year.reopened"


class FiscalYearLocked(_YearRun):
    """سال برای همیشه قفل شد: همهٔ سندها قطعی و همهٔ دوره‌ها قفل‌اند. aggregate سال مالی است."""

    EVENT_TYPE: ClassVar[str] = "ledger.fiscal_year.locked"
