"""هر مسیر دو ناحیهٔ مجوز و تأیید از راه HTTP: موفق، ۴۰۳، ۴۰۴ برای کسب‌وکار دیگر و تکرار با همان کلید (۰۲ §۶)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.approvals import (
    SUBJECT,
    Documents,
    approver_role,
    holder,
    make_policy,
    owned_documents,
    step,
    submit,
)
from tests.support.approvals import subject as document
from tests.support.authz import DIMENSIONS, assign, new_role
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.identity import person
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant

from hesabketab.core.http import approvals, authz
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router")]
READ, DECIDE = "core.member.read", "core.approval.request.decide"


@pytest.fixture
async def edge(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as running:
        yield running


@pytest.fixture
def documents(edge: EdgeUnderTest) -> Iterator[Documents]:
    with owned_documents() as found:  # پس از ساختن برنامه، که درگاه‌ها را از نو می‌بندد
        yield found


@dataclass(frozen=True)
class World:
    """داده‌ای که همهٔ مسیرها در یک کسب‌وکار لازم دارند."""

    tenant: SeedTenant
    role: UUID
    membership: UUID
    assignment: UUID
    rule: UUID
    policy: UUID
    request: UUID
    approver: Member

    @classmethod
    async def of(cls, db: Database, tenant: SeedTenant) -> World:
        role = new_role(db, tenant, READ)
        who = person(db, tenant)
        approver = holder(db, tenant, approver_role(db, tenant))
        with db.admin() as conn:
            rule = conn.execute(
                "INSERT INTO core.sod_rule (tenant_id, code, name, kind, permission_a, permission_b)"
                " VALUES (%s, 'pair', 'دو کار', 'static_conflict', 'core.numbering.reserve', 'core.numbering.void')"
                " RETURNING id",
                (tenant.id,),
            ).fetchone()
        assert rule is not None
        policy = await make_policy(tenant, step(approver))
        request = await submit(tenant.owner, document(tenant))
        assignment = assign(db, tenant, who.membership_id, role)
        rule_id = UUID(str(rule[0]))
        return cls(tenant, role, who.membership_id, assignment, rule_id, policy.id, request, approver.member)


@dataclass(frozen=True)
class Call:
    method: str
    path: Callable[[World], str]
    status: int = 200
    body: Callable[[World], dict[str, Any]] | None = None
    by_approver: bool = False
    """مالک خودش درخواست داده است؛ تأیید کار دیگری است."""
    version: int = 0
    """نسخهٔ منبع در `World`؛ صفر یعنی مسیر If-Match نمی‌خواهد."""
    rows: int = 1
    """ردیف‌های ممیزی یک اجرا."""

    async def __call__(self, api: httpx.AsyncClient, world: World, key: str | None = None) -> httpx.Response:
        headers = ({"If-Match": f'"{self.version}"'} if self.version else {}) | (
            {"Idempotency-Key": key or str(uuid4())}
        )
        body = self.body(world) if self.body is not None else None
        return await api.request(self.method, f"/api/v1/core{self.path(world)}", json=body, headers=headers)


def _limits(world: World) -> dict[str, list[str]]:
    return {f"{d}_ids": [str(world.tenant.company_id)] if d == "company" else [] for d in DIMENSIONS}


def _policy(world: World) -> dict[str, Any]:
    return {
        "subject_type": SUBJECT,
        "name": "سند بزرگ",
        "min_amount": "5000000",
        "steps": [{"approver_kind": "user", "user_id": str(world.approver.user_id), "min_approvals": 1}],
    }


CALLS = {
    "core_permission_list": Call("GET", lambda _: "/permissions"),
    "core_role_list": Call("GET", lambda _: "/roles"),
    "core_role_create": Call("POST", lambda _: "/roles", 201, lambda _: {"name": "صندوق شب", "permissions": [READ]}),
    "core_role_get": Call("GET", lambda w: f"/roles/{w.role}"),
    "core_role_update": Call("PATCH", lambda w: f"/roles/{w.role}", 200, lambda _: {"name": "نام تازه"}, version=1),
    "core_role_permissions_set": Call(
        "PUT",
        lambda w: f"/roles/{w.role}/permissions",
        200,
        lambda _: {"permissions": ["core.role.read"]},
        version=1,
    ),
    "core_role_delete": Call("DELETE", lambda w: f"/roles/{w.role}", 204, version=1),
    "core_member_permissions_get": Call("GET", lambda w: f"/members/{w.membership}/effective-permissions"),
    "core_role_assignment_create": Call(
        "POST",
        lambda w: f"/members/{w.membership}/role-assignments",
        201,
        lambda w: {"role_id": str(w.role), "scopes": _limits(w)},
    ),
    "core_role_assignment_revoke": Call("DELETE", lambda w: f"/role-assignments/{w.assignment}", 204),
    "core_sod_rule_list": Call("GET", lambda _: "/sod-rules"),
    "core_sod_rule_create": Call(
        "POST",
        lambda _: "/sod-rules",
        201,
        lambda _: {
            "name": "نقش و دعوت",
            "kind": "static_conflict",
            "permission_a": "core.role.manage",
            "permission_b": "core.member.invite",
        },
    ),
    "core_sod_rule_update": Call(
        "PATCH", lambda w: f"/sod-rules/{w.rule}", 200, lambda _: {"enforcement": "warn"}, version=1
    ),
    "core_sod_conflict_list": Call("GET", lambda _: "/sod-conflicts"),
    "core_approval_policy_list": Call("GET", lambda _: "/approval-policies"),
    "core_approval_policy_create": Call("POST", lambda _: "/approval-policies", 201, _policy),
    "core_approval_policy_update": Call(
        "PATCH", lambda w: f"/approval-policies/{w.policy}", 200, lambda _: {"is_active": False}, version=2
    ),
    "core_approval_request_list": Call("GET", lambda _: "/approval-requests"),
    "core_approval_request_get": Call("GET", lambda w: f"/approval-requests/{w.request}"),
    "core_approval_request_decide": Call(
        "POST",
        lambda w: f"/approval-requests/{w.request}/decisions",
        200,
        lambda _: {"step_no": 1, "decision": "approve"},
        by_approver=True,
        rows=2,  # خود تصمیم و بسته شدن درخواست
    ),
    "core_approval_request_cancel": Call(
        "POST", lambda w: f"/approval-requests/{w.request}/cancel", 200, lambda _: {"reason": "اشتباه بود"}
    ),
}
WRITES = [name for name, call in CALLS.items() if call.method != "GET"]
SELF_CHECKED = {"core_member_permissions_get", "core_approval_request_cancel"}  # permission=None: خود سرویس می‌سنجد


def answers(db: Database, tenant: SeedTenant) -> int:
    [row] = rows(
        db,
        "SELECT count(*) AS n FROM core.audit_log WHERE tenant_id = %s AND outcome = 'success'"
        " AND action NOT LIKE 'core.test.%%'",
        tenant.id,
    )
    return int(row["n"])


def test_the_table_has_every_route_of_the_two_areas(edge: EdgeUnderTest) -> None:
    """مسیر تازه بی این چهار آزمون نمی‌ماند."""
    areas = {authz.__name__, approvals.__name__}
    own = {route.operation_id: policy for route, policy in api_routes(edge.app) if route.endpoint.__module__ in areas}
    assert set(own) == set(CALLS)
    assert {name for name, policy in own.items() if policy is not None and policy.permission is None} == SELF_CHECKED


@pytest.mark.usefixtures("documents")
@pytest.mark.parametrize("name", CALLS)
async def test_who_may_who_may_not_and_another_workspace(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, name: str
) -> None:
    call, mine, theirs = CALLS[name], await World.of(db, tenant_a), await World.of(db, tenant_b)
    owner = await edge.client(tenant_a.owner)
    api = await edge.client(mine.approver) if call.by_approver else owner
    before = answers(db, tenant_a), answers(db, tenant_b)

    clerk = person(db, tenant_a)  # مجوزی دارد، ولی نه این را
    assign(db, tenant_a, clerk.membership_id, mine.role)
    refused = await call(await edge.client(clerk.member), mine)
    expected = (
        (404, "core.resource.not_found") if name == "core_approval_request_cancel" else (403, "core.auth.forbidden")
    )
    assert (refused.status_code, refused.json()["code"]) == expected, refused.text

    if call.path(mine) != call.path(theirs):
        foreign = await call(api, theirs)
        assert (foreign.status_code, foreign.json()["code"]) == (404, "core.resource.not_found"), foreign.text
        nothing = await call(owner if not call.by_approver else api, _nowhere(mine))
        assert (nothing.status_code, nothing.json()["code"]) == (404, "core.resource.not_found")
        assert foreign.json()["title"] == nothing.json()["title"]  # نشان نمی‌دهد که آن شناسه جای دیگری هست
    assert (answers(db, tenant_a), answers(db, tenant_b)) == before

    done = await call(api, mine)
    assert done.status_code == call.status, done.text
    assert answers(db, tenant_a) - before[0] == (call.rows if call.method != "GET" else 0)
    assert answers(db, tenant_b) == before[1]


def _nowhere(world: World) -> World:
    return replace(
        world, role=uuid4(), membership=uuid4(), assignment=uuid4(), rule=uuid4(), policy=uuid4(), request=uuid4()
    )


@pytest.mark.usefixtures("documents")
@pytest.mark.parametrize("name", WRITES)
async def test_a_retry_with_the_same_key_acts_once(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant, name: str
) -> None:
    call, world = CALLS[name], await World.of(db, tenant_a)
    api = await edge.client(world.approver if call.by_approver else tenant_a.owner)
    key, before = str(uuid4()), answers(db, tenant_a)
    first, second = await call(api, world, key), await call(api, world, key)
    assert (first.status_code, second.status_code) == (call.status, call.status), second.text
    assert second.headers["idempotent-replayed"] == "true"
    assert (first.content and first.json()) == (second.content and second.json())
    assert answers(db, tenant_a) == before + call.rows


@pytest.mark.usefixtures("documents")
async def test_a_decision_without_a_key_is_refused(edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant) -> None:
    world = await World.of(db, tenant_a)
    api = await edge.client(world.approver)
    body = {"step_no": 1, "decision": "approve"}
    answer = await api.post(f"/api/v1/core/approval-requests/{world.request}/decisions", json=body)
    assert (answer.status_code, answer.json()["code"]) == (428, "core.idempotency.key_required")


@pytest.mark.usefixtures("documents")
async def test_a_request_outside_the_scope_does_not_exist(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    """درخواست شرکتی که عضو نمی‌بیند برای خواندن و برای تصمیم هر دو «پیدا نشد» است."""
    world = await World.of(db, tenant_a)
    other = uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (id, tenant_id, code, name, legal_name) VALUES (%s, %s, 'two', 'دوم', 'دوم')",
            (other, tenant_a.id),
        )
    role = approver_role(db, tenant_a)
    elsewhere = holder(db, tenant_a, role, company=[other])
    api = await edge.client(elsewhere.member)
    assert (await CALLS["core_approval_request_get"](api, world)).status_code == 404
    assert (await CALLS["core_approval_request_decide"](api, world)).status_code == 404
    listed = await CALLS["core_approval_request_list"](api, world)
    assert (listed.status_code, listed.json()["data"]) == (200, []), listed.text
    here = holder(db, tenant_a, role, company=[tenant_a.company_id])  # می‌بیند، ولی تأییدکنندهٔ این گام نیست
    api = await edge.client(here.member)
    assert (await CALLS["core_approval_request_get"](api, world)).status_code == 200
    refused = await CALLS["core_approval_request_decide"](api, world)
    assert (refused.status_code, refused.json()["code"]) == (409, "core.approval.not_eligible")


async def test_what_the_screens_get(edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant) -> None:
    """مجوزهای مؤثر خود عضو بی هیچ مجوزی دیده می‌شود، مال دیگری نه؛ و مدرک عامل دوم کهنه برای کار بحرانی بس نیست."""
    who, other = person(db, tenant_a), person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, READ), company=[tenant_a.company_id])
    api = await edge.client(who.member)
    own = (await api.get(f"/api/v1/core/members/{who.membership_id}/effective-permissions")).json()
    [grant] = own["assignments"]
    assert (own["membership_id"], own["is_owner"]) == (str(who.membership_id), False)
    assert [p["permission"] for p in own["permissions"]] == [READ]
    assert grant["scopes"]["company_ids"] == [str(tenant_a.company_id)]
    assert (await api.get(f"/api/v1/core/members/{other.membership_id}/effective-permissions")).status_code == 403

    stale = await edge.client(tenant_a.owner, mfa_at=None)
    refused = await stale.post("/api/v1/core/roles", json={"name": "نقش", "permissions": [READ]})
    assert (refused.status_code, refused.json()["code"]) == (401, "core.auth.mfa_step_up_required")
    listed = await stale.get("/api/v1/core/roles", params={"is_system": "false"})
    assert (listed.status_code, [r["permission_count"] for r in listed.json()["data"]]) == (200, [1])
    everything = (await stale.get("/api/v1/core/permissions")).json()["data"]
    assert {"core.role.manage", "ledger.journal.post"} <= {p["code"] for p in everything}
