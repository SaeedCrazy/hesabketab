"""هر فهرست از `ScopedQuery` می‌گذرد (INV-AUTHZ-05): خود مسیرها صدا زده می‌شوند و گذرشان ثبت می‌شود.

مسیر تازه خودبه‌خود سنجیده می‌شود. فهرستی که مجوزش بُعد دامنه دارد و `ScopedQuery` نمی‌خواهد باید این‌جا با دلیل بیاید.
"""

from __future__ import annotations

import re
import typing
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import Select
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant

from hesabketab.app import create_app
from hesabketab.contracts.dto import Dto
from hesabketab.core.api.authz import ScopedQuery
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import RoutePolicy, policy_of
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

# فهرست‌هایی که مجوزشان بُعد شرکت دارد ولی ردیف‌هایشان مال هیچ شرکتی نیست
NOTHING_OF_A_COMPANY = {
    "core_audit_checkpoint_list": "نشان‌های زنجیرهٔ ممیزی: شمارهٔ ردیف و هش، بی هیچ دادهٔ کسب‌وکار",
    "core_setting_definition_list": "کاتالوگ تنظیمات محصول؛ همان برای همهٔ کسب‌وکارها",
    "core_setting_list": "مقدار مؤثر یک جا که درخواست نامش را می‌برد؛ مجوز روی همان شرکت سنجیده می‌شود",
    "core_setup_task_list": "کمبودهای تنظیم یک شرکت که درخواست نامش را می‌برد؛ مجوز روی همان شرکت سنجیده می‌شود",
    "ledger_coa_template_list": "کاتالوگ کدینگ آماده؛ همان برای همهٔ کسب‌وکارها",
    "ledger_dimension_type_list": "نوع تفصیلی مشترک همهٔ شرکت‌های کسب‌وکار است و ستون شرکت ندارد",
    "ledger_exchange_rate_list": "نرخ روز ارز مشترک همهٔ شرکت‌های کسب‌وکار است و ستون شرکت ندارد",
    "ledger_fiscal_period_history": "تاریخچهٔ یک دوره که درخواست نامش را می‌برد؛ مجوز روی شرکت همان دوره سنجیده می‌شود",
    "ledger_journal_line_list": "سطرهای یک سند که درخواست نامش را می‌برد؛ مجوز روی شعبهٔ سرسند و همهٔ سطرها سنجیده می‌شود",
    "ledger_posting_key_list": "کاتالوگ کلیدهای نگاشت محصول؛ همان برای همهٔ کسب‌وکارها",
    "ledger_rate_type_list": "نوع نرخ ارز مشترک همهٔ شرکت‌های کسب‌وکار است و ستون شرکت ندارد",
    "rules_package_list": "بسته‌های قانونی نصب‌شده؛ همان برای همهٔ کسب‌وکارها",
    "rules_param_list": "کاتالوگ پارامترهای قانونی محصول؛ همان برای همهٔ کسب‌وکارها",
    "rules_param_value_list": "مقدار رسمی بستهٔ قانونی؛ جانشین‌های شرکت‌ها فهرست خودشان را دارند",
}
# مجوز ندارند: هر کس فقط چیز خودش را می‌بیند
OWN_DATA = {
    "core_me_tenant_list", "core_me_session_list", "core_me_security_event_list", "core_me_identifier_list",
    "core_me_company_list", "core_me_branch_list",
    "meta_error_list",
}  # fmt: skip
_NOBODY = "00000000-0000-7000-8000-000000000001"
SAMPLE = {"key": "core.locale", "id": _NOBODY, "type_id": _NOBODY, "code": "ir.general", "version": "1"}
QUERY = {"company_id": _NOBODY}  # پارامتر اجباری فهرستی که مال یک شرکت است؛ بی آن، پاسخ ۴۲۲ چیزی را نمی‌سنجید


def lists(app: FastAPI) -> dict[str, tuple[APIRoute, RoutePolicy]]:
    """هر GET که `Page` یا DTOای با فیلد `data` یا `items` می‌دهد، یا نامش `_list` است."""
    found = {}
    for route, policy in api_routes(app):
        if policy is None or "GET" not in route.methods:
            continue
        if _is_page(route.response_model) or str(route.operation_id).endswith("_list"):
            found[str(route.operation_id)] = (route, policy)
    return found


def _is_page(model: Any) -> bool:
    if typing.get_origin(model) is Page or (isinstance(model, type) and issubclass(model, Page)):
        return True
    return isinstance(model, type) and issubclass(model, Dto) and bool({"items", "data"} & model.model_fields.keys())


@pytest.fixture
async def edge(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as running:
        yield running


def dimensions(db: Database) -> dict[str, list[str]]:
    return {row["code"]: row["scope_dimensions"] for row in rows(db, "SELECT * FROM core.permission")}


@pytest.mark.inv("INV-AUTHZ-05")
async def test_inv_authz_05_every_list_uses_scoped_query(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[str] = []
    apply = ScopedQuery.apply

    async def recorded(self: ScopedQuery, uow: UnitOfWork, stmt: Select[Any]) -> Select[Any]:
        applied.append(self.permission)
        return await apply(self, uow, stmt)

    monkeypatch.setattr(ScopedQuery, "apply", recorded)
    scoped_by = dimensions(db)
    owner = await edge.client(tenant_a.owner)
    without: dict[str, str] = {}
    seen: set[str] = set()
    for name, (route, policy) in lists(edge.app).items():
        if policy.permission is None:
            assert name in OWN_DATA, f"{name} has no permission: say why its rows belong to the reader"
            continue
        applied.clear()
        path = re.sub(r"\{(\w+)[^}]*\}", lambda m: SAMPLE[m[1]], route.path)
        needed = {p.alias: QUERY[p.alias] for p in route.dependant.query_params if p.field_info.is_required()}
        response = await owner.get(path, params=needed)
        assert response.status_code in {200, 404, 422}, f"{name}: {response.text}"  # ۴۰۴: قاعدهٔ قانونی هنوز نصب نیست
        if scoped_by[policy.permission] and policy.permission not in applied:
            without[name] = policy.permission
        elif applied:
            seen.add(name)
    assert set(without) == set(NOTHING_OF_A_COMPANY), without
    assert {
        "core_audit_log_list", "core_approval_policy_list", "core_approval_request_list", "core_device_list",
        "core_number_series_list", "core_setting_history_list", "ledger_dimension_value_list", "ledger_journal_list",
        "rules_override_list",
    } <= seen  # fmt: skip


@pytest.mark.inv("INV-AUTHZ-05")
async def test_the_same_list_shows_two_workspaces_nothing_of_each_other(
    edge: EdgeUnderTest, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    ours, theirs = await edge.client(tenant_a.owner), await edge.client(tenant_b.owner)
    for name in ("roles", "members"):
        mine = await _ids(ours, f"/api/v1/core/{name}")
        assert mine
        assert not mine & await _ids(theirs, f"/api/v1/core/{name}"), name


async def _ids(api: httpx.AsyncClient, path: str) -> set[str]:
    response = await api.get(path)
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()["data"]}


@pytest.mark.inv("INV-AUTHZ-05")
def test_the_exceptions_are_real_routes_with_a_company_permission(db: Database) -> None:
    """استثنایی که مسیرش رفته یا مجوزش دیگر بُعد ندارد باید برداشته شود."""
    scoped_by = dimensions(db)
    found = lists(create_app(Plane.DATA, "api"))
    for name in NOTHING_OF_A_COMPANY:
        route, policy = found[name]
        assert policy_of(route.endpoint) is policy
        assert policy.permission is not None
        assert scoped_by[policy.permission], name
    assert {name for name, (_, policy) in found.items() if policy.permission is None} == OWN_DATA & found.keys()
