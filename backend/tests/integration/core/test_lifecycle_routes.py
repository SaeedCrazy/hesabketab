"""هر مسیر شرکت، پشتیبانی، نگهداری و خروجی با یک جدول: بی مجوز ۴۰۳، کسب‌وکار دیگر ۴۰۴ و تکرار با همان کلید بی اثر دوم.

مسیر تازهٔ این چهار روتر تا در `CALLS` نیاید آزمون نخست را می‌شکند.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.routing import APIRoute
from tests.support.authz import assign, membership_of, new_role
from tests.support.database import Database
from tests.support.exporting import EXPORTS, Installation
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, add_member

from hesabketab.core.http import export, retention, support, tenancy
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.route import policy_of
from hesabketab.kernel.installed import InstalledModules, configure_modules, installed_modules

pytestmark = [pytest.mark.db]
API = "/api/v1/core"
GRANTS, HOLDS, REQUESTS = f"{API}/support-access-grants", f"{API}/legal-holds", f"{API}/data-subject-requests"
VERSION, NEW = {"If-Match": '"1"'}, {"If-None-Match": "*"}


@dataclass(frozen=True)
class Call:
    """یک درخواست درست. `{...}` در نشانی چیزی از کسب‌وکار الف است که پیش از درخواست ساخته می‌شود."""

    operation: str
    method: str
    path: str
    status: int = 200
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    shows: dict[str, Any] = field(default_factory=dict)

    @property
    def about_one(self) -> bool:
        return "{" in self.path

    @property
    def for_everyone(self) -> bool:
        """بی مجوز است و هر کس فقط سهم خودش را می‌بیند."""
        return self.path.startswith("/api/v1/me/")


CALLS = (
    Call("core_me_company_list", "GET", "/api/v1/me/companies"),
    Call("core_me_branch_list", "GET", "/api/v1/me/branches"),
    Call("core_company_list", "GET", f"{API}/companies"),
    Call(
        "core_company_create",
        "POST",
        f"{API}/companies",
        201,
        {"code": "two", "name": "شرکت دوم"},
        shows={"code": "two"},
    ),
    Call("core_company_get", "GET", f"{API}/companies/{{company}}"),
    Call(
        "core_company_update",
        "PATCH",
        f"{API}/companies/{{company}}",
        200,
        {"name": "نام تازه"},
        VERSION,
        {"name": "نام تازه"},
    ),
    Call("core_branch_list", "GET", f"{API}/branches"),
    Call(
        "core_branch_create",
        "POST",
        f"{API}/branches",
        201,
        {"company_id": "{company}", "code": "two", "name": "شعبهٔ دوم"},
        shows={"code": "two"},
    ),
    Call("core_branch_get", "GET", f"{API}/branches/{{branch}}"),
    Call(
        "core_branch_update",
        "PATCH",
        f"{API}/branches/{{branch}}",
        200,
        {"name": "شعبهٔ تازه"},
        VERSION,
        {"name": "شعبهٔ تازه", "row_version": 2},
    ),
    Call("core_onboarding_get", "GET", f"{API}/onboarding"),
    Call("core_setup_task_list", "GET", f"{API}/setup-tasks?company_id={{company}}"),
    Call("core_support_access_list", "GET", GRANTS),
    Call("core_support_access_grant", "POST", GRANTS, 201, {"valid_hours": 2}, shows={"state": "active"}),
    Call("core_support_access_revoke", "POST", f"{GRANTS}/{{grant}}/revoke", shows={"state": "revoked"}),
    Call("core_impersonation_list", "GET", f"{API}/impersonation-sessions"),
    Call("core_retention_list", "GET", f"{API}/retention-overrides"),
    Call(
        "core_retention_update",
        "PUT",
        f"{API}/retention-overrides/notification",
        200,
        {"days": 60},
        NEW,
        {"override_days": 60},
    ),
    Call("core_legal_hold_list", "GET", HOLDS),
    Call(
        "core_legal_hold_place",
        "POST",
        HOLDS,
        201,
        {"scope": "tenant", "reason": "دستور دادگاه"},
        shows={"released_at": None},
    ),
    Call("core_legal_hold_release", "POST", f"{HOLDS}/{{hold}}/release"),
    Call("core_data_request_list", "GET", REQUESTS),
    Call(
        "core_data_request_create",
        "POST",
        REQUESTS,
        201,
        {"subject_type": "user", "subject_id": "{clerk}", "request_type": "access"},
        shows={"status": "received"},
    ),
    Call("core_data_request_get", "GET", f"{REQUESTS}/{{request}}"),
    Call("core_data_request_approve", "POST", f"{REQUESTS}/{{request}}/approve", body={}, shows={"status": "approved"}),
    Call("core_data_request_reject", "POST", f"{REQUESTS}/{{request}}/reject", body={}, shows={"status": "rejected"}),
    Call(
        "core_data_request_execute", "POST", f"{REQUESTS}/{{approved}}/execute", body={}, shows={"status": "completed"}
    ),
    Call("core_data_request_read", "POST", f"{REQUESTS}/{{completed}}/data"),
    Call("core_export_request", "POST", EXPORTS, 202, {"purpose": "backup"}, shows={"status": "queued"}),
    Call("core_export_get", "GET", f"{EXPORTS}/{{export}}"),
    Call("core_export_download", "GET", f"{EXPORTS}/{{export}}/download", 409),
)
ROUTES = {
    route.operation_id: route
    for module in (tenancy, support, retention, export)
    for route in module.router.routes
    if isinstance(route, APIRoute) and route.operation_id is not None
}


def keyed(call: Call) -> bool:
    policy = policy_of(ROUTES[call.operation].endpoint)
    return policy is not None and policy.keyed


@dataclass
class Scene:
    """کسب‌وکار الف با مالک، مسئول دادهٔ شخصی و کارمند بی نقش. چیزهای دیگر فقط اگر درخواستی بخواهد ساخته می‌شوند."""

    edge: EdgeUnderTest
    tenant: SeedTenant
    officer: Member
    clerk: Member
    _known: dict[str, str] = field(default_factory=dict)

    async def owner(self) -> httpx.AsyncClient:
        return await self.edge.client(self.tenant.owner)

    async def send(self, api: httpx.AsyncClient, call: Call, key: str | None = None) -> httpx.Response:
        path = await self._filled(call.path)
        body = call.body and {k: await self._filled(v) if isinstance(v, str) else v for k, v in call.body.items()}
        headers = call.headers | ({"Idempotency-Key": key or uuid4().hex} if keyed(call) else {})
        return await api.request(call.method, path, json=body, headers=headers)

    async def _filled(self, text: str) -> str:
        for name in ("company", "branch", "clerk", "grant", "hold", "request", "approved", "completed", "export"):
            if f"{{{name}}}" in text:
                text = text.replace(f"{{{name}}}", await self._made(name))
        return text

    async def _made(self, name: str) -> str:
        if name not in self._known:
            self._known[name] = await self._make(name)
        return self._known[name]

    async def _make(self, name: str) -> str:
        there = {"company": self.tenant.company_id, "branch": self.tenant.branch_id, "clerk": self.clerk.user_id}
        if name in there:
            return str(there[name])
        owner = await self.owner()
        orders: dict[str, tuple[str, dict[str, Any]]] = {
            "grant": (GRANTS, {"valid_hours": 2}),
            "hold": (HOLDS, {"scope": "tenant", "reason": "دستور دادگاه"}),
            "export": (EXPORTS, {"purpose": "backup"}),
        }
        if name in orders:
            return await _id(owner, *orders[name])
        body = {"subject_type": "user", "subject_id": str(self.clerk.user_id), "request_type": "access"}
        made = await _id(await self.edge.client(self.officer), REQUESTS, body)
        for step in {"request": (), "approved": ("approve",), "completed": ("approve", "execute")}[name]:
            await _id(owner, f"{REQUESTS}/{made}/{step}", {})
        return made


async def _id(api: httpx.AsyncClient, path: str, body: dict[str, Any]) -> str:
    answer = await api.post(path, json=body, headers={"Idempotency-Key": uuid4().hex})
    assert answer.is_success, answer.text
    return str(answer.json()["id"])


@pytest.fixture
async def scene(
    home: Installation, db_router: DbRouter, real_authorizer: None, tenant_a: SeedTenant
) -> AsyncIterator[Scene]:
    db = home.db
    officer, clerk = add_member(db, tenant_a, "مسئول داده"), add_member(db, tenant_a, "بی نقش")
    role = new_role(db, tenant_a, "core.data_request.manage")
    assign(db, tenant_a, membership_of(db, tenant_a, officer.user_id), role)
    async with serving(home.settings) as edge:
        core = [s for s in installed_modules() if s.name == "core"]  # قلاب شرکت ماژول‌های دیگر موضوع این آزمون نیست
        everything = configure_modules(InstalledModules.of(core, installed_modules().resolve))
        yield Scene(edge, tenant_a, officer, clerk)
        configure_modules(everything)


def written(db: Database) -> dict[str, int]:
    """شمار ردیف هر جدول core، جز خود کلیدهای تکرار."""
    names = [
        row["relname"]
        for row in rows(
            db,
            "SELECT relname FROM pg_class WHERE relnamespace = 'core'::regnamespace AND relkind IN ('r', 'p')"
            " AND NOT relispartition AND relname <> 'idempotency_key'",
        )
    ]
    counts = " UNION ALL ".join(f"SELECT '{name}' AS t, count(*) AS n FROM core.{name}" for name in names)
    return {row["t"]: row["n"] for row in rows(db, counts)}


def test_every_route_has_its_row() -> None:
    assert sorted(call.operation for call in CALLS) == sorted(ROUTES)


@pytest.mark.inv("INV-AUTHZ-01")
@pytest.mark.parametrize("call", CALLS, ids=lambda call: call.operation)
async def test_a_member_without_the_right_and_another_business_get_nothing(
    call: Call, home: Installation, scene: Scene, tenant_b: SeedTenant
) -> None:
    ids = {str(scene.tenant.company_id), str(scene.tenant.branch_id), str(scene.tenant.id), scene.tenant.ref.slug}
    await scene.send(await scene.edge.anonymous(scene.tenant.ref), call)  # هر چه لازم است ساخته شود
    before = written(home.db)
    denied = await scene.send(await scene.edge.client(scene.clerk), call)
    if call.for_everyone:
        assert (denied.status_code, denied.json()["data"]) == (200, []), denied.text
    else:
        assert (denied.status_code, denied.json()["code"]) == (403, "core.auth.forbidden"), denied.text
    foreign = await scene.send(await scene.edge.client(tenant_b.owner), call)
    if call.about_one:
        assert (foreign.status_code, foreign.json()["code"]) == (404, "core.resource.not_found"), foreign.text
        after = written(home.db)
        assert {name for name in after if after[name] != before[name]} <= {"audit_log", "audit_chain_head"}  # رد شدن‌ها
    else:
        assert not [value for value in ids if value in foreign.text], foreign.text


@pytest.mark.inv("INV-API-01")
@pytest.mark.parametrize("call", [call for call in CALLS if keyed(call)], ids=lambda call: call.operation)
async def test_the_same_key_does_it_once(call: Call, home: Installation, scene: Scene) -> None:
    api, key = await scene.owner(), uuid4().hex
    first = await scene.send(api, call, key)
    assert first.status_code == call.status, first.text
    assert "Idempotent-Replayed" not in first.headers
    assert first.json() | call.shows == first.json()
    after = written(home.db)
    again = await scene.send(api, call, key)
    assert (again.status_code, again.json()) == (first.status_code, first.json())
    assert again.headers["Idempotent-Replayed"] == "true"
    assert written(home.db) == after


@pytest.mark.parametrize("call", [call for call in CALLS if not keyed(call)], ids=lambda call: call.operation)
async def test_the_owner_gets_an_answer(call: Call, scene: Scene) -> None:
    answer = await scene.send(await scene.owner(), call)
    assert answer.status_code == call.status, answer.text
