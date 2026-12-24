"""درگاه احراز هویت (برنامهٔ فاز ۱ §S02): آنچه کلاینت نشان داده است و آنچه `core` از آن می‌فهمد.

لبهٔ HTTP فقط گواهی را از سرآیند یا کوکی برمی‌دارد. معنای آن (نشست، کلید API، توکن دستگاه، جلسهٔ پشتیبانی) را
`CredentialResolver` می‌داند که `core` با `ModuleSpec.provides["credential_resolver"]` می‌بندد. درگاه بسته‌نشده یعنی هر
درخواست دارای گواهی `core.internal.port_missing` می‌گیرد.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from hesabketab.kernel.context import ClientInfo, Impersonation, Principal, TenantRef
from hesabketab.kernel.ports import Port, declare_port

__all__ = [
    "CredentialKind",
    "CredentialResolver",
    "PresentedCredential",
    "RequestContextSeed",
    "credential_resolver",
]

# cookie: `__Host-hk_session`. bearer: توکن کدر (نشست اپ بومی، دستگاه یا پشتیبانی). api_key: `hk_<env>_<…>`
CredentialKind = Literal["cookie", "bearer", "api_key"]


@dataclass(frozen=True, slots=True)
class PresentedCredential:
    kind: CredentialKind
    secret: str = field(repr=False)  # خود توکن؛ در repr، لاگ و پیام خطا نمی‌آید
    tenant: TenantRef | None  # مستأجر میزبان درخواست، برای جست‌وجوی زیر RLS؛ درستی نسبت گواهی با آن را لبه می‌سنجد
    ip: str | None = None
    user_agent: str | None = None


@dataclass(frozen=True, slots=True)
class RequestContextSeed:
    """پاسخ resolver: کنشگر و هر چیزی از زمینهٔ درخواست که فقط گواهی آن را می‌داند."""

    principal: Principal
    tenant_id: UUID | None  # None: نشستی که مستأجر فعال ندارد (فقط مسیرهای خود کاربر مثل /me)
    session_id: UUID | None = None
    impersonation: Impersonation | None = None
    mfa_at: datetime | None = None
    mfa_pending: bool = False  # با tenant_id=None: نشست این مستأجر که هنوز عامل دوم لازمش را نداده است
    api_key_permissions: frozenset[str] | None = None
    locale: str | None = None


class CredentialResolver(Protocol):
    async def resolve(self, presented: PresentedCredential, client: ClientInfo) -> RequestContextSeed | None:
        """None یعنی گواهی نادرست، منقضی یا باطل است؛ لبه تفاوتشان را به کلاینت نمی‌گوید."""
        ...


credential_resolver: Port[CredentialResolver] = declare_port("credential_resolver")
