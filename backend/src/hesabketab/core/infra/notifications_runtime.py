"""وابستگی‌های زمان اجرای پیام، پیوست و webhook: فرستنده‌ها، نگهدارندهٔ کلید و تنظیمات فرایند.

API آن را با lifespan روتر اعلان و worker با `serving_services` می‌سازد. نصب واقعیِ بی سرویس‌دهندهٔ پیامک در هر دو بالا
نمی‌آید. نبود آن در سرویسی که لازمش دارد `core.internal.port_missing` است.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import UUID

from fastapi import FastAPI

from hesabketab.core.domain.notifications import SmsPartLimits
from hesabketab.core.infra.attachments_content import ContentVault, MalwareScanner
from hesabketab.core.infra.identity_sms import SmsSender, open_senders
from hesabketab.core.infra.notifications_email import EmailSender, open_email
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.outbound.client import OutboundHttpClient
from hesabketab.kernel.outbound.dns import Resolver
from hesabketab.kernel.outbound.policy import EgressPolicy
from hesabketab.kernel.security.keys import KeyManager
from hesabketab.kernel.security.local_keys import key_manager_for
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.storage import ObjectStore, object_store_for

__all__ = [
    "ServiceRuntime",
    "configure_services",
    "open_services",
    "service_lifespan",
    "service_runtime",
    "service_runtime_or_none",
    "serving_services",
]


@dataclass(frozen=True, slots=True)
class ServiceRuntime:
    settings: Settings = field(repr=False)
    sms: SmsSender | None  # None: نقشی که ماژول `integrations` را ندارد (`edge`)
    email: EmailSender | None
    keys: Callable[[], KeyManager] = field(repr=False)
    store: Callable[[], ObjectStore] = field(repr=False)
    scanner: MalwareScanner | None = None  # تا فاز ۱۱: پیوست‌ها `scan_failed` می‌مانند
    resolver: Resolver | None = field(default=None, repr=False)  # None: حل‌کنندهٔ مستأجر در هستهٔ شبکه

    @property
    def vault(self) -> ContentVault:
        return ContentVault(self.store(), self.keys())

    @property
    def export_vault(self) -> ContentVault:
        """بسته‌های `.hkx` نگه‌داشته‌شده؛ کلیدشان در `core.tenant_export` است."""
        return ContentVault(self.store(), self.keys(), table="core.tenant_export")

    def webhook_policy(self, tenant_id: UUID, *, allow_private_network: bool) -> EgressPolicy:
        return EgressPolicy.tenant_supplied(self.settings, tenant_id, allow_private_network=allow_private_network)

    def webhook_client(self, tenant_id: UUID, *, allow_private_network: bool) -> OutboundHttpClient:
        """نشانی را مشتری داده است: فقط اینترنت عمومی، مگر شبکهٔ داخلی خود او در نصب On-prem."""
        policy = self.webhook_policy(tenant_id, allow_private_network=allow_private_network)
        return OutboundHttpClient(policy, resolver=self.resolver)

    @property
    def prepaid_sms(self) -> bool:
        """پیامک خط پلتفرم اعتبار پیش‌خرید می‌خواهد (D3-5)؛ مشتری On-prem پیامک را خودش می‌خرد."""
        return self.settings.deployment == "saas"

    @property
    def sms_limits(self) -> SmsPartLimits:
        sms = self.settings.sms
        if not sms.order:
            return SmsPartLimits()
        provider = sms.providers[sms.order[0]]
        return SmsPartLimits(provider.single_part_chars, provider.multi_part_chars)


def open_services(settings: Settings) -> ServiceRuntime:
    senders = open_senders(settings)
    return ServiceRuntime(
        settings=settings,
        sms=senders[0] if senders else None,  # جایگزینی میان سرویس‌دهنده‌ها درون همین فرستنده است
        email=open_email(settings),
        keys=lambda: key_manager_for(settings),
        store=lambda: object_store_for(settings),
    )


_current: ServiceRuntime | None = None


def configure_services(runtime: ServiceRuntime | None) -> ServiceRuntime | None:
    global _current
    previous, _current = _current, runtime
    return previous


def service_runtime_or_none() -> ServiceRuntime | None:
    return _current


def service_runtime() -> ServiceRuntime:
    if _current is None:
        raise ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": "service_runtime"})
    return _current


@asynccontextmanager
async def serving_services(settings: Settings) -> AsyncIterator[ServiceRuntime]:
    runtime = open_services(settings)
    previous = configure_services(runtime)
    try:
        yield runtime
    finally:
        configure_services(previous)


@asynccontextmanager
async def service_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """lifespan روتر اعلان؛ FastAPI آن را پس از lifespan برنامه باز می‌کند."""
    async with serving_services(app.state.hk_settings):
        yield
