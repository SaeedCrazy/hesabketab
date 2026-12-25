"""واژه‌های رضایت پشتیبانی و جلسهٔ پشتیبان (۰۲ §۵.۵)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

__all__ = ["AccessMode", "EndReason", "GrantState", "GranteeKind", "SessionState", "allowed_hours"]

GranteeKind = Literal["platform_support", "reseller"]
AccessMode = Literal["read_only", "read_write"]


class GrantState(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class SessionState(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"  # مهلتش گذشته و کار پایان هنوز نوبتش نشده است
    ENDED = "ended"


class EndReason(StrEnum):
    STAFF_ENDED = "staff_ended"
    EXPIRED = "expired"
    GRANT_REVOKED = "grant_revoked"  # تریگر پایگاه داده هنگام لغو رضایت می‌نویسد


def allowed_hours(setting: int, plan: int) -> int:
    """سخت‌گیرترِ انتخاب کسب‌وکار و طرح آن؛ پایگاه داده جدا از این‌ها بیش از ۷ روز نمی‌پذیرد."""
    return min(setting, plan)
