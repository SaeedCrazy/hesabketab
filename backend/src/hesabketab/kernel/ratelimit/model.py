"""نوع‌های محدودیت نرخ و سقف‌های پیش‌فرض (۰۱ §۵-۱۰؛ برنامهٔ فاز ۱ §۴.۱ ردیف ۱۱)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv6Address, IPv6Network, ip_address
from typing import Protocol
from uuid import UUID

__all__ = [
    "DEFAULT_POLICIES",
    "RateClass",
    "RateDecision",
    "RateKey",
    "RateLimiter",
    "RateLimiterUnavailableError",
    "RatePolicy",
    "ip_subject",
]

_IPV6_CLIENT_PREFIX = 64


class RateClass(StrEnum):
    READ = "read"
    WRITE = "write"
    BULK = "bulk"
    REPORT = "report"
    SYNC = "sync"
    PUBLIC_API = "public_api"  # افزون بر کلاس مسیر، برای هر کلید API
    AUTH_LOGIN = "auth.login"  # هر IP
    AUTH_LOGIN_NAME = "auth.login_name"  # هر شناسهٔ ورود (پس از نرمال‌سازی در سرویس ورود)
    AUTH_OTP_SEND = "auth.otp_send"  # هر شماره
    AUTH_VERIFY = "auth.verify"  # هر کاربر یا دستگاه واردشده در مسیرهایی که رمز، PIN یا کد می‌سنجند
    CREDENTIAL_FAILED = "credential_failed"  # هر IP: فقط گواهی‌های نادرست شمرده می‌شوند
    UNKNOWN_HOST = "unknown_host"  # هر IP

    @property
    def fail_closed(self) -> bool:
        """بی شمارندهٔ مشترک، حدس رمز و سوءاستفاده از پیامک باز نمی‌ماند؛ بقیه تقریبی ادامه می‌دهند."""
        return self.value.startswith("auth.")

    @property
    def exact(self) -> bool:
        """هیچ پنجره‌ای به طول `window_s` بیش از `quota` پذیرفته ندارد (`exact.decide_exact`)؛ بقیه GCRA هستند."""
        return self.fail_closed

    @property
    def per_tenant(self) -> bool:
        """سقف مشترک همهٔ کاربران یک مستأجر، نه هر کاربر."""
        return self in {RateClass.BULK, RateClass.REPORT}


@dataclass(frozen=True, slots=True)
class RatePolicy:
    """`quota` درخواست در هر `window_s` ثانیه.

    کلاس‌های `exact` همین عدد را دقیق نگه می‌دارند. در GCRA جهش تا `quota` آزاد است و پس از آن هر `window_s / quota` یکی؛
    پس بلافاصله پس از جهش، یک پنجره می‌تواند تا `2 * quota - 1` درخواست ببیند.
    """

    quota: int
    window_s: int

    def __post_init__(self) -> None:
        if self.quota < 1 or self.window_s < 1:
            raise ValueError("a rate policy needs a positive quota and window")


@dataclass(frozen=True, slots=True)
class RateKey:
    rate_class: RateClass
    subject: str  # شناسهٔ کنشگر، IP، شمارهٔ نرمال‌شده یا «*» برای کل مستأجر
    tenant_id: UUID | None = None

    def digest(self, policy: RatePolicy) -> str:
        """hash کلید؛ IP و شمارهٔ موبایل نه در Valkey خوانا می‌مانند و نه در PostgreSQL."""
        parts = (str(self.tenant_id or "-"), self.subject, f"{policy.quota}/{policy.window_s}")
        return hashlib.sha256("\x1f".join(parts).encode("utf-8", "surrogatepass")).hexdigest()


@dataclass(frozen=True, slots=True)
class RateDecision:
    allowed: bool
    remaining: int
    reset_s: int  # تا پر شدن دوبارهٔ سقف
    retry_after_s: int  # صفر وقتی پذیرفته شده است


def ip_subject(ip: str | None) -> str:
    """موضوع سقف نرخ یک نشانی. هر مشترک IPv6 دست‌کم یک /64 کامل دارد؛ شمردن نشانی کامل یعنی بی‌سقف."""
    address = ip_address(ip) if ip is not None else None
    if isinstance(address, IPv6Address):
        return f"ip:{IPv6Network((address, _IPV6_CLIENT_PREFIX), strict=False)}"
    return f"ip:{address}"


class RateLimiterUnavailableError(RuntimeError):
    """شمارنده در دسترس نیست؛ تصمیم باز یا بسته ماندن با `FallbackRateLimiter` است."""


class RateLimiter(Protocol):
    async def hit(self, key: RateKey, policy: RatePolicy) -> RateDecision:
        """یک درخواست می‌شمارد. درخواست ردشده شمرده نمی‌شود، پس سیل درخواست مهلت را عقب نمی‌اندازد."""
        ...


# چند سیاست یعنی همه با هم؛ سخت‌ترین تصمیم می‌گیرد
DEFAULT_POLICIES: Mapping[RateClass, tuple[RatePolicy, ...]] = {
    RateClass.READ: (RatePolicy(600, 60),),
    RateClass.WRITE: (RatePolicy(120, 60),),
    RateClass.BULK: (RatePolicy(10, 60),),
    RateClass.REPORT: (RatePolicy(30, 60),),
    RateClass.SYNC: (RatePolicy(60, 60),),
    RateClass.PUBLIC_API: (RatePolicy(600, 60),),
    RateClass.AUTH_LOGIN: (RatePolicy(10, 60), RatePolicy(20, 300)),
    RateClass.AUTH_LOGIN_NAME: (RatePolicy(10, 900),),
    RateClass.AUTH_OTP_SEND: (RatePolicy(1, 60), RatePolicy(5, 3600)),
    RateClass.AUTH_VERIFY: (RatePolicy(10, 60), RatePolicy(60, 900)),
    RateClass.CREDENTIAL_FAILED: (RatePolicy(60, 60),),
    RateClass.UNKNOWN_HOST: (RatePolicy(30, 60),),
}
