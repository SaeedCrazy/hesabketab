"""`/api/v1/meta/*` و `/api/v1/system/version`: موفق، ۴۰۱، ۴۰۳ و ۴۰۴ (۰۱ §۶)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from tests.support.http import EdgeUnderTest, serving
from tests.support.http_sample import DepositMade
from tests.support.tenants import SeedTenant

from hesabketab import __version__
from hesabketab.contracts.events import DomainEvent
from hesabketab.contracts.events.core import WebhookEndpointTested
from hesabketab.kernel.db.migrate import expected_head
from hesabketab.kernel.http import meta
from hesabketab.kernel.http.errors import CATALOG
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db


async def test_the_error_catalogue_is_public(edge: EdgeUnderTest) -> None:
    anonymous = await edge.anonymous()  # بی مستأجر و بی گواهی
    response = await anonymous.get("/api/v1/meta/errors")
    entries = response.json()["data"]
    assert (response.status_code, response.headers["cache-control"]) == (200, "public, max-age=300")
    assert [e["code"] for e in entries] == [d.code for d in CATALOG.values()]
    assert all(e["title"]["fa"] and e["title"]["en"] and e["detail"]["fa"] for e in entries)
    some = (await anonymous.get("/api/v1/meta/errors", params={"module": "core"})).json()["data"]
    assert {e["module"] for e in some} == {"core"}
    assert (await anonymous.get("/api/v1/meta/errors", params={"module": "nothing"})).json() == {"data": []}


async def test_one_error_by_its_code(edge: EdgeUnderTest) -> None:
    anonymous = await edge.anonymous()
    entry = (await anonymous.get("/api/v1/meta/errors/core.idempotency.in_progress")).json()
    assert (entry["status"], entry["retryable"]) == (409, True)
    missing = await anonymous.get("/api/v1/meta/errors/core.no.such")
    assert (missing.status_code, missing.json()["code"]) == (404, "core.resource.not_found")
    assert "cache-control" in missing.headers
    assert missing.headers["cache-control"] == "no-store"


async def test_the_type_of_a_problem_points_to_its_document(edge: EdgeUnderTest) -> None:
    anonymous = await edge.anonymous()
    problem = (await anonymous.get("/api/v1/core/profile")).json()
    path = httpx.URL(problem["type"]).path
    assert (await anonymous.get(path)).json()["code"] == problem["code"]


async def test_client_compat_needs_nothing(app_settings: Settings) -> None:
    async with serving(app_settings, http=HttpSettings(min_client_versions={"web": "2027.1"})) as edge:
        response = await (await edge.anonymous()).get("/api/v1/meta/client-compat")
        assert response.json() == {"min_client_versions": {"web": "2027.1"}}


async def test_the_version_is_for_signed_in_users(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    path = "/api/v1/system/version"
    answer = (await (await edge.client(tenant_a.owner)).get(path)).json()
    assert (answer["app_version"], answer["schema_head"]) == (__version__, expected_head(Plane.DATA))
    assert (answer["api_versions"], answer["deployment"]) == (["v1"], "test")
    assert (await (await edge.anonymous(tenant_a.ref)).get(path)).status_code == 401


async def test_the_client_configuration(app_settings: Settings, tenant_a: SeedTenant) -> None:
    dsn = "https://key@glitchtip.example/1"
    async with serving(app_settings, http=HttpSettings(client_glitchtip_dsn=dsn)) as edge:
        path = "/api/v1/meta/client-config"
        answer = (await (await edge.client(tenant_a.owner)).get(path)).json()
        assert (answer["glitchtip_dsn"], answer["features"]) == (dsn, [])  # این مستأجر هیچ ویژگی فعالی ندارد
        assert "core" in answer["modules"]
        assert answer["amount_display_unit"] in {"IRR", "IRT"}
        assert (await (await edge.anonymous(tenant_a.ref)).get(path)).status_code == 401


async def test_the_features_come_from_the_port(
    edge: EdgeUnderTest, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Source:
        async def features(self, uow: Any) -> list[str]:
            assert uow.ctx.tenant.tenant_id == tenant_a.id
            return ["treasury", "pos"]

    monkeypatch.setattr(meta.feature_source, "get", Source)
    answer = await (await edge.client(tenant_a.owner)).get("/api/v1/meta/client-config")
    assert answer.json()["features"] == ["pos", "treasury"]


async def test_event_types_need_the_webhook_permission(
    api: httpx.AsyncClient, allow_permissions: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/api/v1/meta/event-types"
    assert (await api.get(path)).status_code == 403
    allow_permissions({"core.webhook.read"})
    models: dict[str, type[DomainEvent]] = {
        DepositMade.EVENT_TYPE: DepositMade,
        WebhookEndpointTested.EVENT_TYPE: WebhookEndpointTested,  # پیام آزمایشی انتخاب‌کردنی نیست
    }
    monkeypatch.setattr(meta, "event_models", lambda: models)
    ((entry),) = (await api.get(path)).json()["data"]
    assert (entry["type"], entry["version"]) == ("core.deposit.made", 1)
    assert entry["payload_schema"]["properties"]["amount"]["type"] == "string"
