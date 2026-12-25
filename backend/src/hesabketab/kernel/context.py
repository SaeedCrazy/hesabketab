"""زمینهٔ درخواست و تراکنش (۰۱ §۵-۵، ۰۲ §۵.۱): نوع‌های خالص بی I/O.

همهٔ این‌ها یک بار در لبه (HTTP، کار، CLI) ساخته و تا پایان ثابت می‌مانند. سرویس‌ها زمینه را از `uow.ctx` می‌خوانند و پارامتر
`ctx` جدا ندارند؛ متغیر سراسری «زمینهٔ جاری» جز برای لاگ وجود ندارد.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

__all__ = [
    "ActorVia",
    "ClientInfo",
    "Impersonation",
    "Isolation",
    "Principal",
    "RequestContext",
    "TenantRef",
    "TenantStatus",
    "TxMode",
    "WriteScope",
    "normalize_ip",
]

ActorVia = Literal["direct", "assistant", "assistant_confirm"]
PrincipalKind = Literal["user", "service", "device", "system", "anonymous"]  # anonymous: درخواست بی گواهی معتبر


class TenantStatus(StrEnum):
    """`core.tenant.status` (D-27)."""

    PROVISIONING = "provisioning"
    ACTIVE = "active"
    READ_ONLY = "read_only"
    SUSPENDED = "suspended"
    EXPORTING = "exporting"
    ARCHIVED = "archived"

    @property
    def writable(self) -> bool:
        return self in {TenantStatus.ACTIVE, TenantStatus.PROVISIONING}


class TxMode(StrEnum):
    READ = "read"  # اتصال اصلی، تراکنش READ ONLY
    WRITE = "write"
    REPORT = "report"  # replica با نقش hk_reports، READ ONLY


class Isolation(StrEnum):
    READ_COMMITTED = "READ COMMITTED"
    REPEATABLE_READ = "REPEATABLE READ"
    SERIALIZABLE = "SERIALIZABLE"
    # فقط در تراکنش READ ONLY: آغازش شاید کمی صبر کند، ولی دیگر نه رد می‌شود و نه نویسنده‌ای را رد می‌کند (صدور `.hkx`)
    SNAPSHOT = "SERIALIZABLE DEFERRABLE"


@dataclass(frozen=True, slots=True)
class TenantRef:
    """مستأجر از نمای مسیریابی؛ `status` می‌تواند تا ۳۰ ثانیه کهنه باشد و مرجع آن حصار نوشتن پایگاه داده است."""

    tenant_id: UUID
    slug: str
    cell_id: str
    status: TenantStatus


@dataclass(frozen=True, slots=True)
class Principal:
    kind: PrincipalKind
    user_id: UUID | None  # None فقط برای system، دستگاه و پشتیبانی بی کاربر هدف
    api_key_id: UUID | None = None
    device_id: UUID | None = None

    def __post_init__(self) -> None:
        if self.kind in {"user", "service"} and self.user_id is None:
            raise ValueError(f"a {self.kind} principal needs user_id")
        if self.kind == "device" and self.device_id is None:
            raise ValueError("a device principal needs device_id")
        if self.kind in {"system", "anonymous"} and self.user_id is not None:
            raise ValueError(f"a {self.kind} principal has no user_id")

    @property
    def id(self) -> UUID | None:
        """شناسهٔ مالک کلید idempotency: کلید API، دستگاه یا کاربر؛ None برای system."""
        return self.api_key_id or self.device_id or self.user_id


@dataclass(frozen=True, slots=True)
class Impersonation:
    """جلسهٔ پشتیبانی به‌جای کاربر، با رضایت مستأجر (۰۲ §۵.۵)."""

    session_id: UUID
    staff_id: UUID
    grantee_kind: Literal["platform_support", "reseller"]
    mode: Literal["read_only", "read_write"]


@dataclass(frozen=True, slots=True)
class ClientInfo:
    """سرآیند `X-HK-Client: <app>/<version> (<platform>; <flavor>)` (۰۱ §۵-۲۲-۳)."""

    app: str
    version: str
    platform: str | None = None
    flavor: str | None = None


def normalize_ip(value: str | None) -> str | None:
    """نشانی کلاینت به شکلی که ستون `inet` می‌پذیرد؛ بی پورت، کروشه و شناسهٔ ناحیه. مقدار نامعتبر None است.

    نشانی از سرآیند پراکسی می‌آید و نباید نوشتن ممیزی یک درخواست درست را بشکند.
    """
    if value is None:
        return None
    text = value.strip()
    if text.startswith("["):  # "[2001:db8::1]:443"
        text = text[1:].partition("]")[0]
    elif text.count(":") == 1:  # "203.0.113.7:51234"
        text = text.partition(":")[0]
    try:
        return str(ipaddress.ip_address(text.partition("%")[0]))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class RequestContext:
    request_id: str
    tenant: TenantRef | None  # None فقط برای مسیرهای سراسری هویت (ورود) و کارهای بی مستأجر
    principal: Principal
    session_id: UUID | None = None
    impersonation: Impersonation | None = None
    actor_via: ActorVia = "direct"
    ip: str | None = None
    user_agent: str | None = None
    locale: str = "fa-IR"
    mfa_at: datetime | None = None
    mfa_pending: bool = False  # عامل دوم هنوز داده نشده و tenant به همین دلیل تهی است
    api_key_permissions: frozenset[str] | None = None
    client: ClientInfo | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ip", normalize_ip(self.ip))

    @classmethod
    def system(cls, tenant: TenantRef, *, request_id: str) -> Self:
        """زمینهٔ کار پس‌زمینه و زمان‌بند: کنشگر خود سامانه است."""
        return cls(request_id=request_id, tenant=tenant, principal=Principal(kind="system", user_id=None))


@dataclass(frozen=True, slots=True)
class WriteScope:
    """حوزهٔ نوشتن در مستأجر غیرفعال (R-GUC `hk.tenant_write_scope`؛ ۰۱ §۴-۵-ج).

    این فقط لایهٔ اول است (تراکنش READ ONLY نشود). پایگاه داده با `core.tenant_write_fence` خودش می‌سنجد که کار یا تحویل
    واقعاً در حال اجراست و در `core.tenant_write_allowlist` آمده است.
    """

    kind: Literal["job", "delivery", "route", "desired_state"]
    guc: str
    lock_token: UUID | None = None
    worker_id: str | None = None
    event_id: UUID | None = None

    @classmethod
    def job(cls, job_id: UUID, lock_token: UUID) -> Self:
        return cls(kind="job", guc=f"job:{job_id}", lock_token=lock_token)

    @classmethod
    def delivery(cls, event_id: UUID, subscriber: str, worker_id: str) -> Self:
        return cls(kind="delivery", guc=f"delivery:{event_id}:{subscriber}", worker_id=worker_id, event_id=event_id)

    @classmethod
    def route(cls, name: str) -> Self:
        return cls(kind="route", guc=f"route:{name}")

    @classmethod
    def desired_state(cls) -> Self:
        """اعمال حالت مطلوب امضاشده. حصار پایگاه داده آن را فقط در تراکنشی می‌پذیرد که `core.apply_desired_state` همان‌جا
        سند تازه‌ای نشانده باشد؛ رویداد همان اعمال هم با همین حوزه نوشته می‌شود."""
        return cls(kind="desired_state", guc="desired_state")

    def allows(self, status: TenantStatus) -> bool:
        """آیا تراکنش می‌تواند READ WRITE باز شود؟ بایگانی هرگز، و مسیر HTTP در حال صدور هرگز."""
        if status is TenantStatus.ARCHIVED:
            return False
        return not (status is TenantStatus.EXPORTING and self.kind == "route")
