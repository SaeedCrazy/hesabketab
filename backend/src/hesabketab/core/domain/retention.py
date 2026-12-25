"""واژه‌ها و قواعد نگهداری و حذف داده (۰۲ §۵.۱۶)؛ بی پایگاه داده."""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal

__all__ = [
    "SHARED_PURGE",
    "HoldScope",
    "KeepReason",
    "RequestStatus",
    "RequestType",
    "RequestedVia",
    "SubjectType",
    "within",
]

SubjectType = Literal["party", "user", "employee"]
HoldScope = Literal["tenant", "company", "resource", "subject"]
RequestType = Literal["access", "export", "erase", "rectify"]
RequestStatus = Literal["received", "in_review", "approved", "rejected", "completed"]
RequestedVia = Literal["tenant_admin", "data_subject", "platform_support"]

# کلاس‌هایی که `core.purge_ephemeral` با دورهٔ خود کسب‌وکار پاک می‌کند؛ بقیه با قلاب ماژول‌ها
SHARED_PURGE: Final = frozenset({"job_finished", "job_failed", "outbox", "technical_log"})
_LONGEST: Final = 36_500  # ستون interval بی سقف است؛ صد سال برای هر کلاسی بس است


class KeepReason(StrEnum):
    """چرا داده‌ای با درخواست حذف پاک نمی‌شود."""

    LEGAL_RECORD = "legal_record"  # سند مالی، مؤدیان یا ممیزی در مدت قانونی
    ACTIVE_MEMBER = "active_member"  # تا عضویت پایان نگرفته لازم است
    OWN_ACCOUNT = "own_account"  # حساب ورود مال خود شخص است و شاید عضو کسب‌وکار دیگری هم باشد
    NOT_PERSONAL = "not_personal"  # فقط شناسهٔ درونی دارد
    IN_USE = "in_use"  # هنوز در جریان است یا زیر توقیف یک سند است
    NOT_APPROVED = "not_approved"  # هنگام تأیید قرار نبود پاک شود


def within(days: int, *, shortest: int | None, longest: int | None) -> bool:
    """دورهٔ خواسته‌شده میان کف و سقف کلاس. همین را پایگاه داده هم می‌سنجد، ولی با سال ۳۶۰ روزه."""
    return (shortest or 1) <= days <= min(longest or _LONGEST, _LONGEST)
