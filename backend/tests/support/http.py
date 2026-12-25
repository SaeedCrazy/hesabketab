"""کلاینت HTTP آزمون روی زنجیرهٔ واقعی لبه: میزبان مستأجر، گواهی جعلی و تنظیم‌های دلخواه.

```python
async with serving(app_settings, router) as edge:
    api = edge.client(tenant_a.owner)
    response = await api.post("/api/v1/core/companies", json={...}, headers={"Idempotency-Key": "k" * 16})
```
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
import structlog
from fastapi import APIRouter, FastAPI
from tests.support.tenants import Member, just_now

from hesabketab.app import create_app
from hesabketab.kernel.context import ClientInfo, Principal, TenantRef
from hesabketab.kernel.http import db_errors, edge, idempotency, middleware, problem
from hesabketab.kernel.http.credentials import PresentedCredential, RequestContextSeed
from hesabketab.kernel.http.headers import CSRF_COOKIE, SESSION_COOKIE
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.http.tenancy import TenantRouter
from hesabketab.kernel.ratelimit import limiter
from hesabketab.kernel.settings import Settings

APP_DOMAIN = "localhost"


def host_of(tenant: TenantRef) -> str:
    return f"{tenant.slug}.{APP_DOMAIN}"


class FakeCredentials:
    """`CredentialResolver` درون حافظه. `presented` هر گواهی دیده‌شده را نگه می‌دارد."""

    def __init__(self) -> None:
        self._seeds: dict[tuple[str, str], RequestContextSeed] = {}
        self.presented: list[PresentedCredential] = []

    def issue(self, seed: RequestContextSeed, kind: str = "bearer") -> str:
        secret = ("hk_test_" if kind == "api_key" else "") + secrets.token_hex(24)
        self._seeds[kind, secret] = seed
        return secret

    def revoke(self, secret: str) -> None:
        self._seeds = {key: seed for key, seed in self._seeds.items() if key[1] != secret}

    async def resolve(self, presented: PresentedCredential, client: ClientInfo) -> RequestContextSeed | None:
        self.presented.append(presented)
        return self._seeds.get((presented.kind, presented.secret))


class SnapshotRouter:
    """`TenantRouter` از یک نمای ثابت؛ `asked` نشان می‌دهد چه میزبان‌هایی پرسیده شد."""

    def __init__(self, tenants: Mapping[str, TenantRef]) -> None:
        self.tenants = dict(tenants)
        self.asked: list[str] = []

    async def by_host(self, host: str) -> TenantRef | None:
        self.asked.append(host)
        return self.tenants.get(host)


class EdgeUnderTest:
    def __init__(self, app: FastAPI, credentials: FakeCredentials, stack: AsyncExitStack[bool | None]) -> None:
        self.app = app
        self.credentials = credentials
        self._stack = stack

    async def anonymous(self, tenant: TenantRef | None = None, **options: Any) -> httpx.AsyncClient:
        host = host_of(tenant) if tenant is not None else "unknown.localhost"
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False, client=("127.0.0.1", 40000))
        options = {"base_url": f"https://{host}"} | options
        return await self._stack.enter_async_context(httpx.AsyncClient(transport=transport, **options))

    async def client(self, member: Member, *, host: TenantRef | None = None, **seed: Any) -> httpx.AsyncClient:
        """کاربر واردشده با توکن Bearer؛ `seed` فیلدهای `RequestContextSeed` را عوض می‌کند."""
        token = self.credentials.issue(seed_for(member, **seed))
        api = await self.anonymous(host or member.tenant)
        api.headers["Authorization"] = f"Bearer {token}"
        return api

    async def browser(self, member: Member) -> httpx.AsyncClient:
        """همان کاربر با کوکی نشست و کوکی CSRF؛ سرآیند `X-HK-CSRF` را خود آزمون می‌گذارد."""
        session = self.credentials.issue(seed_for(member), kind="cookie")
        api = await self.anonymous(member.tenant)
        api.headers["Cookie"] = f"{SESSION_COOKIE}={session}; {CSRF_COOKIE}=csrf-token"
        return api


def seed_for(member: Member, **overrides: Any) -> RequestContextSeed:
    """کاربری که همین حالا عامل دوم داده است؛ `mfa_at=None` یعنی نداده."""
    base = RequestContextSeed(
        principal=Principal(kind="user", user_id=member.user_id), tenant_id=member.tenant.tenant_id, mfa_at=just_now()
    )
    return replace(base, **overrides)


@asynccontextmanager
async def serving(
    settings: Settings,
    *routers: APIRouter,
    http: HttpSettings | None = None,
    tenant_router: TenantRouter | None = None,
    credentials: FakeCredentials | None = None,
    internal: bool = False,
) -> AsyncIterator[EdgeUnderTest]:
    """برنامهٔ واقعی با lifespan، روترهای نمونه زیر `/api/v1` و `FakeCredentials`. `internal`: شنوندهٔ `/internal/v1`."""
    if http is not None:
        settings = settings.model_copy(update={"http": http})
    app = create_app(settings.plane, settings.role, settings=settings, internal=internal)
    for router in routers:
        app.include_router(router, prefix="/api/v1")
    resolver = credentials or FakeCredentials()
    async with app.router.lifespan_context(app), AsyncExitStack[bool | None]() as stack:
        runtime = app.state.hk_http
        app.state.hk_http = replace(
            runtime, credential_resolver=resolver, tenant_router=tenant_router or runtime.tenant_router
        )
        yield EdgeUnderTest(app, resolver, stack)


def fresh_loggers(monkeypatch: pytest.MonkeyPatch) -> None:
    """logger هر ماژول پیکربندی نخستین استفاده را نگه می‌دارد؛ پس از آزمونی که برنامه را راه انداخته، `capture_logs` با
    همان نمونه چیزی نمی‌بیند و نتیجه به ترتیب آزمون‌ها بسته می‌شد. نمونهٔ تازه پیکربندی همین آزمون را می‌گیرد.
    """
    for module in (db_errors, edge, idempotency, limiter, middleware, problem):
        monkeypatch.setattr(module, "log", structlog.get_logger(module.__name__))
