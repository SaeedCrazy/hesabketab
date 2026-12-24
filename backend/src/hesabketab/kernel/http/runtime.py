"""ساخت و بستن وابستگی‌های زمان اجرای لبه؛ lifespan برنامه آن را باز نگه می‌دارد."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.state import HttpRuntime
from hesabketab.kernel.http.tenancy import TenantRouter
from hesabketab.kernel.ratelimit import (
    FallbackRateLimiter,
    LocalRateLimiter,
    PostgresRateLimiter,
    ValkeyRateLimiter,
)
from hesabketab.kernel.settings import Settings

__all__ = ["cursor_key", "digest_key", "http_runtime_of"]


def cursor_key(settings: Settings) -> bytes:
    """کلید امضای cursor. بی راز جدا، از راز اتصال پایگاه داده مشتق می‌شود: میان workerها یکی و در هر نصب جداست.

    چرخش رمز پایگاه داده cursorهای باز را باطل می‌کند و کلاینت فهرست را از اول می‌خواند (`cursor_invalid`).
    """
    return _derived(settings, b"hk:cursor:v1")


def digest_key(settings: Settings) -> bytes:
    """کلید HMAC درهم‌ساز درخواست‌های idempotent، از همان راز.

    با چرخش راز، تکرار درخواستی که پیش از آن انجام شده بازپخش نمی‌شود و `key_reused` می‌گیرد؛ دو بار انجام نمی‌شود.
    """
    return _derived(settings, b"hk:idempotency:v1")


def _derived(settings: Settings, purpose: bytes) -> bytes:
    own = settings.http.cursor_key
    secret = own.resolve() if own is not None else settings.runtime_dsn()
    return HKDF(algorithm=SHA256(), length=32, salt=None, info=purpose).derive(secret.encode())


@asynccontextmanager
async def http_runtime_of(
    settings: Settings, router: DbRouter, *, tenant_router: TenantRouter | None = None
) -> AsyncIterator[HttpRuntime]:
    shared = ValkeyRateLimiter(settings.valkey_url.resolve()) if settings.valkey_url is not None else None
    limiter = FallbackRateLimiter(
        shared=shared, strict=PostgresRateLimiter(lambda: router.primary), local=LocalRateLimiter()
    )
    try:
        yield HttpRuntime(
            plane=settings.plane,
            settings=settings.http,
            limiter=limiter,
            policies=settings.http.policies(),
            tenant_router=tenant_router,
            credential_resolver=None,
            cursor_key=cursor_key(settings),
            digest_key=digest_key(settings),
            valkey=shared,
        )
    finally:
        if shared is not None:
            await shared.aclose()
