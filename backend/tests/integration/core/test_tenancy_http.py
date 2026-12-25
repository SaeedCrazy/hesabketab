"""شرکت، شعبه، راه‌اندازی نخستین و وظیفه‌های تنظیم از راه HTTP (۰۲ §۶)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.authz import StandingRole, assign, membership_of, new_role
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for

from hesabketab.core.api.tenancy_setup import ReadinessService
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.installed import InstalledModules, configure_modules, installed_modules
from hesabketab.kernel.modules import ModuleSpec, ReadinessCheckSpec
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router")]
COMPANIES, BRANCHES = "/api/v1/core/companies", "/api/v1/core/branches"


@pytest.fixture
async def edge(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as running:
        core = [s for s in installed_modules() if s.name == "core"]  # قلاب شرکت ماژول‌های دیگر موضوع این آزمون نیست
        everything = configure_modules(InstalledModules.of(core, installed_modules().resolve))
        yield running
        configure_modules(everything)


def once() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}


def audited(db: Database, tenant: SeedTenant, action: str) -> list[dict[str, Any]]:
    sql = "SELECT details::jsonb AS details FROM core.audit_log WHERE tenant_id = %s AND action = %s ORDER BY seq"
    return rows(db, sql, tenant.id, action)


async def test_a_company_comes_with_its_main_branch(db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api = await edge.client(tenant_a.owner)
    body = {"code": "shop-۲", "name": " فروشگاه كفش ", "national_id": "۱۰۳۸۰۲۸۴۷۹۰"}
    key = once()
    created = await api.post(COMPANIES, json=body, headers=key)
    assert created.status_code == 201, created.text
    company = created.json()
    assert (company["code"], company["name"], company["national_id"]) == ("shop-2", "فروشگاه کفش", "10380284790")
    assert (company["kind"], company["is_active"], company["base_currency"]) == ("live", True, "IRR")
    replay = await api.post(COMPANIES, json=body, headers=key)
    assert (replay.status_code, replay.json()) == (201, company)
    (branch,) = (await api.get(BRANCHES, params={"company_id": company["id"]})).json()["data"]
    assert (branch["code"], branch["name"]) == ("main", "شعبهٔ مرکزی")
    (entry,) = audited(db, tenant_a, "core.company.created")
    assert entry["details"] == {"code": "shop-2", "name": "فروشگاه کفش", "kind": "live"}
    taken = await api.post(COMPANIES, json=body, headers=once())
    assert (taken.status_code, taken.json()["code"]) == (409, "core.company.code_taken")
    listed = await api.get(COMPANIES)
    assert [c["code"] for c in listed.json()["data"]] == ["main", "shop-2"]


async def test_the_kind_of_a_company_is_not_an_input(tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api = await edge.client(tenant_a.owner)
    body = {"code": "x", "name": "نمونه", "kind": "rehearsal"}
    assert (await api.post(COMPANIES, json=body, headers=once())).status_code == 422
    for name in ("\u200c", "\u3164", " "):
        refused = await api.post(COMPANIES, json={"code": "x", "name": name}, headers=once())
        assert refused.status_code == 422, name.encode("unicode_escape")
        assert (await api.post(BRANCHES, json={"company_id": str(tenant_a.company_id), "code": "x", "name": name},
                               headers=once())).status_code == 422  # fmt: skip


async def test_changes_need_the_version_and_never_log_a_national_id(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest
) -> None:
    api = await edge.client(tenant_a.owner)
    path = f"{COMPANIES}/{tenant_a.company_id}"
    read = await api.get(path)
    tag = read.headers["ETag"]
    assert (await api.patch(path, json={"name": "نام تازه"}, headers=once())).status_code == 428
    changed = await api.patch(
        path, json={"legal_name": "شرکت نمونه", "national_id": "10380284790"}, headers=once() | {"If-Match": tag}
    )
    assert changed.status_code == 200, changed.text
    stale = await api.patch(path, json={"name": "نام دیگر"}, headers=once() | {"If-Match": tag})
    assert stale.status_code == 412
    (entry,) = audited(db, tenant_a, "core.company.updated")
    assert entry["details"] == {"changes": {"legal_name": [None, "شرکت نمونه"], "national_id": "changed"}}
    fresh = {"If-Match": changed.headers["ETag"]}
    wrong = await api.patch(path, json={"entity_type": "natural"}, headers=once() | fresh)  # شناسهٔ موجود حقوقی است
    assert (wrong.status_code, wrong.json()["errors"][0]["pointer"]) == (422, "/national_id")
    cleared = await api.patch(path, json={"national_id": None}, headers=once() | fresh)
    assert cleared.json()["national_id"] is None
    nothing = await api.patch(path, json={}, headers=once() | {"If-Match": cleared.headers["ETag"]})
    assert nothing.status_code == 422


async def test_the_last_active_company_and_branch_stay_open(tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api = await edge.client(tenant_a.owner)
    for path, code in (
        (f"{COMPANIES}/{tenant_a.company_id}", "core.company.last_active"),
        (f"{BRANCHES}/{tenant_a.branch_id}", "core.branch.last_active"),
    ):
        tag = (await api.get(path)).headers["ETag"]
        closed = await api.patch(path, json={"is_active": False}, headers=once() | {"If-Match": tag})
        assert (closed.status_code, closed.json()["code"]) == (409, code)


async def test_companies_are_critical_and_need_a_role_for_everything(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest
) -> None:
    no_factor = await edge.client(tenant_a.owner, mfa_at=None)
    body = {"code": "second", "name": "دوم"}
    refused = await no_factor.post(COMPANIES, json=body, headers=once())
    assert (refused.status_code, refused.json()["code"]) == (401, "core.auth.mfa_step_up_required")
    limited = add_member(db, tenant_a, "مدیر یک شرکت")
    role = new_role(db, tenant_a, "core.company.manage", "core.branch.manage")
    assign(db, tenant_a, membership_of(db, tenant_a, limited.user_id), role, company=[tenant_a.company_id])
    api = await edge.client(limited)
    assert (await api.post(COMPANIES, json=body, headers=once())).status_code == 403  # نقشش فقط در یک شرکت است
    owner = await edge.client(tenant_a.owner)
    second = (await owner.post(COMPANIES, json=body, headers=once())).json()["id"]
    assert [c["code"] for c in (await api.get(COMPANIES)).json()["data"]] == ["main"]
    assert (await api.get(f"{COMPANIES}/{second}")).status_code == 404
    hidden = await api.patch(f"{COMPANIES}/{second}", json={"name": "x"}, headers=once() | {"If-Match": '"1"'})
    assert hidden.status_code == 404
    other_branch = {"company_id": second, "code": "b", "name": "شعبه"}
    assert (await api.post(BRANCHES, json=other_branch, headers=once())).status_code == 403
    own_branch = other_branch | {"company_id": str(tenant_a.company_id)}
    assert (await api.post(BRANCHES, json=own_branch, headers=once())).status_code == 201


async def test_a_member_finds_the_places_of_its_role_by_name(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest
) -> None:
    """حسابدار «مدیریت شرکت» ندارد ولی باید شرکتش را در انتخابگر پیدا کند؛ جایی که کاری ندارد نامش را هم نمی‌بیند."""
    owner = await edge.client(tenant_a.owner)
    second = (await owner.post(COMPANIES, json={"code": "second", "name": "دوم"}, headers=once())).json()["id"]
    branch = {"company_id": str(tenant_a.company_id), "code": "north", "name": "شمال"}
    north = (await owner.post(BRANCHES, json=branch, headers=once())).json()["id"]

    async def places(user: Member) -> tuple[list[str], list[str]]:
        api = await edge.client(user)
        answers = [await api.get(f"/api/v1/me/{kind}") for kind in ("companies", "branches")]
        assert [answer.status_code for answer in answers] == [200, 200], answers
        companies, branches = ([row["id"] for row in answer.json()["data"]] for answer in answers)
        return companies, branches

    async def seen_by(name: str, *permissions: str, **scopes: Any) -> tuple[list[str], list[str]]:
        user = add_member(db, tenant_a, name)
        assign(db, tenant_a, membership_of(db, tenant_a, user.user_id), new_role(db, tenant_a, *permissions), **scopes)
        return await places(user)

    first, main = str(tenant_a.company_id), str(tenant_a.branch_id)
    (new_main,) = (await owner.get(BRANCHES, params={"company_id": second})).json()["data"]
    everything = ([first, second], [main, north, new_main["id"]])
    owned = await places(tenant_a.owner)
    assert (owned[0], sorted(owned[1])) == (everything[0], sorted(everything[1]))
    assert await seen_by("حسابدار دوم", "ledger.account.read", company=[UUID(second)]) == ([second], [new_main["id"]])
    in_north = {"company": [tenant_a.company_id], "branch": [UUID(north)]}
    assert await seen_by("صندوقدار شمال", "core.setting.read", **in_north) == ([first], [north])
    assert await seen_by("مدیر اعضا", "core.member.read") == ([], [])  # کاری که مال هیچ شرکتی نیست
    assert await places(add_member(db, tenant_a, "بی نقش")) == ([], [])
    assert await places(tenant_b.owner) == ([str(tenant_b.company_id)], [str(tenant_b.branch_id)])


async def test_every_route_refuses_strangers_and_other_businesses(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest
) -> None:
    nobody, stranger = add_member(db, tenant_a, "بی نقش"), tenant_b.owner
    version = {"If-Match": '"1"'}
    company = {"code": "x", "name": "نمونه"}
    branch = {"company_id": str(tenant_a.company_id), "code": "x", "name": "نمونه"}
    requests: list[tuple[str, str, dict[str, Any] | None, dict[str, str]]] = [
        ("GET", COMPANIES, None, {}),
        ("POST", COMPANIES, company, {}),
        ("GET", f"{COMPANIES}/{tenant_a.company_id}", None, {}),
        ("PATCH", f"{COMPANIES}/{tenant_a.company_id}", {"name": "x"}, version),
        ("GET", BRANCHES, None, {}),
        ("POST", BRANCHES, branch, {}),
        ("GET", f"{BRANCHES}/{tenant_a.branch_id}", None, {}),
        ("PATCH", f"{BRANCHES}/{tenant_a.branch_id}", {"name": "x"}, version),
        ("GET", "/api/v1/core/onboarding", None, {}),
        ("GET", f"/api/v1/core/setup-tasks?company_id={tenant_a.company_id}", None, {}),
    ]
    api, foreign = await edge.client(nobody), await edge.client(stranger)
    for method, path, body, headers in requests:
        denied = await api.request(method, path, json=body, headers=once() | headers)
        assert denied.status_code == 403, f"{method} {path}: {denied.text}"
        if str(tenant_a.company_id) in path or str(tenant_a.branch_id) in path:
            answer = await foreign.request(method, path, json=body, headers=once() | headers)
            assert answer.status_code == 404, f"{method} {path}: {answer.text}"
    leaked = await foreign.post(BRANCHES, json=branch, headers=once())
    assert leaked.status_code == 422
    assert leaked.json()["errors"][0]["pointer"] == "/company_id"
    assert len(rows(db, "SELECT 1 FROM core.branch WHERE company_id = %s", tenant_a.company_id)) == 1


async def test_onboarding_follows_the_data(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: StandingRole
) -> None:
    api = await edge.client(tenant_a.owner)

    async def states() -> dict[str, str]:
        return {s["code"]: s["state"] for s in (await api.get("/api/v1/core/onboarding")).json()["steps"]}

    assert await states() == {"core.company_identity": "pending", "core.people": "pending"}
    path = f"{COMPANIES}/{tenant_a.company_id}"
    tag = (await api.get(path)).headers["ETag"]
    identity = {"legal_name": "شرکت نمونه", "national_id": "10380284790", "economic_code": "10380284790"}
    assert (await api.patch(path, json=identity, headers=once() | {"If-Match": tag})).status_code == 200
    assert await states() == {"core.company_identity": "done", "core.people": "pending"}
    add_member(db, tenant_a, "همکار")
    answer = (await api.get("/api/v1/core/onboarding")).json()
    assert answer["completed"] is True


async def test_setup_tasks_list_what_the_modules_miss(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, worker: Member, members_can: StandingRole
) -> None:
    members_can({"core.setting.read"}, scopes={"company_id": [tenant_a.company_id]})
    ready: dict[str, bool] = {"alpha.bank": False, "alpha.warehouse": True}

    def resolve(ref: str) -> Any:
        async def check(uow: object, company_id: object) -> bool:
            assert company_id == tenant_a.company_id
            return ready[ref.partition(":")[2].replace("_", ".")]

        return check

    checks = tuple(
        ReadinessCheckSpec(code, f"setup.{code}", f"hesabketab.alpha.api.x:{code.replace('.', '_')}", f"/{code}")
        for code in ready
    )
    alpha = ModuleSpec(name="alpha", schema=None, layer=1, depends_on=frozenset(), readiness_checks=checks)
    previous = configure_modules(InstalledModules.of([alpha], resolve))
    try:
        api = await edge.client(worker)
        path = "/api/v1/core/setup-tasks"
        found = await api.get(path, params={"company_id": str(tenant_a.company_id)})
        assert found.json() == {
            "company_id": str(tenant_a.company_id),
            "tasks": [{"code": "alpha.bank", "title_key": "setup.alpha.bank", "link": "/alpha.bank"}],
        }
        service, ctx = ReadinessService(), ctx_for(worker)
        async with unit_of_work(ctx, TxMode.READ) as uow:
            await service.require(uow, tenant_a.company_id, ["alpha.warehouse"])
            with pytest.raises(ProblemError) as missing:
                await service.require(uow, tenant_a.company_id, ["alpha.warehouse", "alpha.bank"])
            with pytest.raises(LookupError, match=r"no\.such\.check"):
                await service.require(uow, tenant_a.company_id, ["no.such.check"])
        assert missing.value.code is ErrorCode.SETUP_REQUIRED
        assert missing.value.params == {"setup_tasks": found.json()["tasks"]}
        ready["alpha.bank"] = True
        assert (await api.get(path, params={"company_id": str(tenant_a.company_id)})).json()["tasks"] == []
        assert (await api.get(path, params={"company_id": str(uuid4())})).status_code == 404
        assert (await api.get(path)).status_code == 422
    finally:
        configure_modules(previous)


@pytest.mark.parametrize("status", [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED])
async def test_a_stopped_business_still_reads_and_never_writes(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, status: TenantStatus
) -> None:
    with db.admin() as conn:
        conn.execute("UPDATE core.tenant SET status = %s WHERE id = %s", (status.value, tenant_a.id))
    api = await edge.client(tenant_a.owner)
    assert (await api.get(COMPANIES)).status_code == 200
    refused = await api.post(COMPANIES, json={"code": "x", "name": "نمونه"}, headers=once())
    assert refused.status_code == 423
