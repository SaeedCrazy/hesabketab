"""وابستگی‌های زمان اجرای هویت: کلیدهای سرور، سقف نرخ، پیامک، نگهدارندهٔ کلید و hash رمز.

lifespan روتر هویت آن را می‌سازد و `configure_identity` می‌دهد؛ سرویس‌ها هنگام کار می‌خوانند، پس بی فرایند HTTP هم ساخته
می‌شوند. نبود آن `core.internal.port_missing` است، نه رفتار پیش‌فرض خاموش.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import UUID

import structlog
from fastapi import FastAPI

from hesabketab.core.domain.identity_secrets import PasswordHashes, ServerSecrets
from hesabketab.core.infra.identity_sms import SmsOutbox, open_senders
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.state import HttpRuntime
from hesabketab.kernel.ratelimit import RateClass, RateKey, RatePolicy, enforce
from hesabketab.kernel.security.keys import KeyManager, KeyManagerError
from hesabketab.kernel.security.local_keys import key_manager_for
from hesabketab.kernel.settings import Deployment, Settings
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = [
    "Charges",
    "Hasher",
    "IdentityRuntime",
    "MissingServerKeyError",
    "configure_identity",
    "identity_lifespan",
    "identity_runtime",
    "require_master_key",
    "require_server_key",
]

log = structlog.get_logger(__name__)


class Hasher:
    """Argon2 در نخ‌های خودش: هر hash حدود ۶۴ مگابایت و ده‌ها میلی‌ثانیه می‌گیرد و حلقهٔ رویداد را نگه نمی‌دارد.

    شمار نخ‌ها سقف حافظهٔ سیل ورود هم هست؛ بقیه در صف همین‌جا می‌مانند.
    """

    def __init__(self, hashes: PasswordHashes | None = None, *, threads: int | None = None) -> None:
        self._hashes = hashes or PasswordHashes()
        workers = threads or min(4, os.cpu_count() or 1)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="hk-argon2")

    async def hash(self, secret: str) -> str:
        return await self._run(self._hashes.hash, secret)

    async def verify(self, stored: str | None, secret: str) -> bool:
        """`None` (کاربر یا رمز ناموجود) همان زمان را می‌برد."""
        return await self._run(self._hashes.verify, stored, secret)

    def needs_rehash(self, stored: str) -> bool:
        return self._hashes.needs_rehash(stored)

    async def _run[T](self, fn: Callable[..., T], *args: object) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


@dataclass(frozen=True, slots=True)
class IdentityRuntime:
    http: HttpRuntime
    deployment: Deployment
    app_domain: str | None
    secrets: ServerSecrets = field(repr=False)
    hasher: Hasher
    sms: SmsOutbox
    # تنبل: نصبی که هنوز کلید اصلی ندارد بالا می‌آید و فقط ثبت TOTP در آن خطا می‌دهد
    keys: Callable[[], KeyManager] = field(repr=False)
    clock: Clock = field(default_factory=SystemClock)
    support_access: bool = False  # `HK_SUPPORT_ACCESS_ENABLED`؛ خاموش شدنش جلسه‌های باز را هم می‌بندد

    async def limit(
        self, rate_class: RateClass, subject: str, *, tenant_id: UUID | None = None, policy: RatePolicy | None = None
    ) -> None:
        """سقفی که فقط سرویس موضوعش را می‌داند: شناسهٔ ورود یا شماره. پر بودن آن ۴۲۹ است. `tenant_id` شمارندهٔ هر
        کسب‌وکار را جدا می‌کند و `policy` به‌جای سقف‌های خود کلاس می‌نشیند."""
        policies = self.http.policies if policy is None else {rate_class: (policy,)}
        await enforce(self.http.limiter, RateKey(rate_class, subject, tenant_id), policies)


class Charges:
    """سقف‌های نرخ یک درخواست. تراکنشی که پس از بن‌بست دوباره اجرا می‌شود همان سقف را دوباره نمی‌شمارد، وگرنه تلاش دوم
    خودش ۴۲۹ می‌گرفت."""

    def __init__(self) -> None:
        self._counted: set[tuple[RateClass, str]] = set()

    async def limit(
        self, rate_class: RateClass, subject: str, *, tenant_id: UUID | None = None, policy: RatePolicy | None = None
    ) -> None:
        if (rate_class, subject) in self._counted:
            return
        await identity_runtime().limit(rate_class, subject, tenant_id=tenant_id, policy=policy)
        self._counted.add((rate_class, subject))


class MissingServerKeyError(RuntimeError):
    """نصب واقعی بی راز سرور یا کلید اصلی. متن آن فقط نام تنظیم و مسیر پرونده را دارد."""


def require_server_key(settings: Settings) -> None:
    """کلید بلیت‌های ورود از `digest_key` هسته است و آن بی راز جدا از متن DSN مشتق می‌شود. DSN سوکت محلی هیچ رازی ندارد:
    هر کسی که نام پایگاه را بداند بلیت «رمز درست بود» می‌سازد. پس نصب واقعی بی این راز بالا نمی‌آید."""
    if settings.deployment not in {"dev", "test"} and settings.http.cursor_key is None:
        raise MissingServerKeyError(
            f"HK_HTTP__CURSOR_KEY is required for deployment={settings.deployment}: login tickets are signed with it"
        )


def require_master_key(settings: Settings) -> None:
    """راز رمزساز با کلید اصلی مهر می‌شود و مالک کسب‌وکار بی رمزساز وارد نمی‌شود. نصب واقعی بی این کلید بالا نمی‌آید، نه
    این‌که نخستین مالک هنگام ثبت رمزساز خطای داخلی ببیند."""
    try:
        key_manager_for(settings)
    except KeyManagerError as exc:
        if settings.deployment not in {"dev", "test"}:
            raise MissingServerKeyError(f"{exc}; create it with `hk keys init-master`") from None
        log.warning("master_key_unavailable", reason=str(exc), fix="hk keys init-master, HK_KMS__MASTER_KEY_FILE")


_current: IdentityRuntime | None = None


def configure_identity(runtime: IdentityRuntime | None) -> IdentityRuntime | None:
    global _current
    previous, _current = _current, runtime
    return previous


def identity_runtime() -> IdentityRuntime:
    if _current is None:
        raise ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": "identity_runtime"})
    return _current


@asynccontextmanager
async def identity_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """lifespan روتر هویت؛ FastAPI آن را پس از lifespan برنامه باز می‌کند. فرستندهٔ ساختگی پیامک یا نبود راز سرور در نصب
    واقعی همین‌جا شروع فرایند را می‌شکند."""
    settings: Settings = app.state.hk_settings
    http: HttpRuntime = app.state.hk_http
    hasher = Hasher()
    sms = SmsOutbox(open_senders(settings))
    require_server_key(settings)
    require_master_key(settings)
    runtime = IdentityRuntime(
        http=http,
        deployment=settings.deployment,
        app_domain=settings.public.app_domain,
        secrets=ServerSecrets(http.digest_key),
        hasher=hasher,
        sms=sms,
        keys=lambda: key_manager_for(settings),
        support_access=settings.support_access_enabled,
    )
    previous = configure_identity(runtime)
    try:
        yield
    finally:
        await sms.drain()
        configure_identity(previous)
        hasher.close()
