"""رضایت و ورود پشتیبانی از راه واقعی: برنامهٔ عمومی، شنوندهٔ داخلی و ادعای امضاشده."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, override

import httpx
from tests.support.http import EdgeUnderTest, FakeCredentials, serving
from tests.support.tenancy import ControlDesk, MemoryKeyrings
from tests.support.tenants import Member, SeedTenant

from hesabketab.core.api.identity_sessions import SessionResolver
from hesabketab.core.api.support import SupportAccessService
from hesabketab.core.http import support_internal
from hesabketab.core.infra.support_assertion import SupportAssertions
from hesabketab.kernel.context import ClientInfo, TenantRef
from hesabketab.kernel.http.credentials import PresentedCredential, RequestContextSeed
from hesabketab.kernel.settings import Settings

__all__ = ["GRANTS", "SESSIONS", "SupportDesk", "support_desk"]

GRANTS = "/api/v1/core/support-access-grants"
SESSIONS = "/api/v1/core/impersonation-sessions"
START = "/internal/v1/impersonation-sessions"


class Credentials(FakeCredentials):
    """کاربران آزمون با گواهی ساختگی؛ توکن پشتیبانی با همان `SessionResolver` محصول."""

    @override
    async def resolve(self, presented: PresentedCredential, client: ClientInfo) -> RequestContextSeed | None:
        return await super().resolve(presented, client) or await SessionResolver().resolve(presented, client)


@dataclass
class SupportDesk:
    edge: EdgeUnderTest
    internal: EdgeUnderTest
    control: ControlDesk = field(default_factory=ControlDesk)

    async def consent(self, owner: Member, **body: Any) -> str:
        api = await self.edge.client(owner)
        made = await api.post(GRANTS, json={"valid_hours": 2} | body)
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    async def revoke(self, owner: Member, grant: str) -> httpx.Response:
        return await (await self.edge.client(owner)).post(f"{GRANTS}/{grant}/revoke")

    async def start(self, tenant: SeedTenant, grant: str, **claims: Any) -> httpx.Response:
        return await self.present(tenant.ref, self.control.assertion(tenant, grant, **claims))

    async def present(self, host: TenantRef, assertion: str) -> httpx.Response:
        return await (await self.internal.anonymous(host)).post(START, json={"assertion": assertion})

    async def end(self, tenant: SeedTenant, session: str) -> httpx.Response:
        return await (await self.internal.anonymous(tenant.ref)).post(f"{START}/{session}/end")

    async def enter(self, tenant: SeedTenant, grant: str, **claims: Any) -> httpx.AsyncClient:
        """کلاینت کارمند با توکن همان جلسه."""
        started = await self.start(tenant, grant, **claims)
        assert started.status_code == 201, started.text
        api = await self.edge.anonymous(tenant.ref)
        api.headers["Authorization"] = f"Bearer {started.json()['token']}"
        return api


@asynccontextmanager
async def support_desk(settings: Settings) -> AsyncIterator[SupportDesk]:
    on = settings.model_copy(update={"support_access_enabled": True})
    async with serving(on, credentials=Credentials()) as edge, serving(on, internal=True) as internal:
        desk = SupportDesk(edge, internal)
        assertions = SupportAssertions(MemoryKeyrings(desk.control.authority.keyring()))
        internal.app.dependency_overrides[support_internal._service] = lambda: SupportAccessService(assertions)
        yield desk
