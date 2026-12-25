"""ماتریس همهٔ مسیرها (۰۱ §۹-۴): کسب‌وکار دیگر، شرکت دیگر، عضو بی مجوز و کسب‌وکار فقط‌خواندنی.

فهرست مسیرها از خود برنامه می‌آید و هر مسیر درخواستی درست روی ردیف‌های واقعی دارد (`tests/support/route_matrix.py`). پس
۴۰۴ یعنی «این ردیف مال تو نیست»، نه «چنین ردیفی نبود»: آزمون آخر همان درخواست‌ها را با صاحبشان می‌فرستد.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support import tenants
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.exporting import installation
from tests.support.http import EdgeUnderTest, serving
from tests.support.ledger import add_company, member_with, open_books
from tests.support.notifications import serving_with, using_services
from tests.support.route_matrix import (
    CATALOGUES,
    ENDLESS,
    FILTERS,
    OF_COMPANY,
    WAGE,
    Furnisher,
    Operation,
    Site,
    footprint,
    new_session,
    nobody,
    operations,
)
from tests.support.rules import Publisher, content, migrator, publisher, rule
from tests.support.runtime import rows, spec
from tests.support.tenants import Member

from hesabketab.core.http import jobs as http_jobs
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.jobs import JobRegistry
from hesabketab.kernel.ratelimit import RateClass
from hesabketab.kernel.settings import Settings

__all__ = ["migrator", "publisher"]
pytestmark = [pytest.mark.db, pytest.mark.fresh_db]


# دعوت فقط با رمز خودش پیدا می‌شود: شناسهٔ واقعی بی رمز درست و شناسهٔ ساختگی یک پاسخ دارند
REFUSED = {"core_member_invitation_accept": 409}
NOT_MADE_YET = "core.export.not_available"  # خروجی کامل را کارگر می‌سازد، که این‌جا نیست
# پیش از نوشتن به حالت درخواست نگاه می‌کند؛ بی‌تغییر ماندن ردیف‌ها را آزمون جدا می‌سنجد
STOPS_EARLIER = {"core_data_request_read": "core.data_request.state_invalid"}
# به ردیف رسیده و قاعدهٔ خود کار جلویش را گرفته است: تصمیم با شخص دیگری است
REACHED = {"core_data_request_approve": "core.data_request.own_decision"}
NOTHING_DONE = {"core_notification_mark_read": {"marked": 0}}  # شناسهٔ ناآشنا را بی خطا کنار می‌گذارد


@dataclass
class World:
    db: Database
    edge: EdgeUnderTest
    routes: list[Operation]
    main: Site
    second: Site  # شرکت دیگر همان کسب‌وکار
    neighbour: Site  # شرکت کسب‌وکار دیگر
    permissions: frozenset[str]
    scoped: frozenset[str]  # مجوزهایی که به یک شرکت محدود می‌شوند

    def member(self, permissions: Collection[str], company: str | None = None) -> Member:
        only = None if company is None else UUID(company)
        return member_with(self.db, self.main.tenant, *permissions, company=only)

    async def client(self, member: Member, **seed: Any) -> httpx.AsyncClient:
        return await self.edge.client(member, session_id=new_session(self.db, member), **seed)


@pytest.fixture
async def world(
    db: Database,
    db_router: DbRouter,
    app_settings: Settings,
    tmp_path: Path,
    frozen_clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
    publisher: Publisher,
    migrator: AsyncEngine,
) -> AsyncIterator[World]:
    await publisher.apply(migrator, content(values=[rule(WAGE, "7.33")]))
    unlimited = HttpSettings(rate_limits=dict.fromkeys(RateClass, ((1000000, 1),)))
    settings = installation(app_settings, db, tmp_path).settings.model_copy(update={"support_access_enabled": True})
    report = spec(kind="core.test.report", schedulable=True)
    monkeypatch.setattr(http_jobs._schedules, "_kinds", JobRegistry([report]))
    async with serving(settings, http=unlimited) as edge:
        with using_services(serving_with(settings)):
            routes = operations(edge.app)
            by_name = {op.name: op for op in routes}
            sites: list[Site] = []
            ours, theirs = tenants.provision(db, "home"), tenants.provision(db, "neighbour")
            other = add_company(db, ours)
            for tenant, company, mark in (
                (ours, ours.company_id, "homemark"),
                (ours, other, "secondmark"),
                (theirs, theirs.company_id, "neighbourmark"),
            ):
                books = await open_books(db, tenant, frozen_clock, monkeypatch, company_id=company)
                furnisher = Furnisher(db, await edge.client(tenant.owner), books, by_name)
                sites.append(await furnisher.furnish(mark, whole=company != other))
            catalogue = "SELECT code, 'company' = ANY (scope_dimensions) AS scoped FROM core.permission"
            known = {row["code"]: row["scoped"] for row in rows(db, catalogue)}
            limited = frozenset(name for name, scoped in known.items() if scoped)
            main, second, neighbour = sites
            yield World(db, edge, routes, main, second, neighbour, frozenset(known), limited)


JSON = ("application/json", "application/problem+json")
_NOTHING: Mapping[str, str] = {}
type Outcome = tuple[int, dict[str, Any]]


def outcome(response: httpx.Response) -> Outcome:
    """پاسخ بی آنچه در هر درخواست تازه است؛ دو پاسخ برابر یعنی فرستنده تفاوتی نمی‌بیند."""
    if not response.headers.get("content-type", "").startswith(JSON):
        return response.status_code, {"bytes": len(response.content)}
    body = response.json()
    return response.status_code, {k: v for k, v in body.items() if k not in {"instance", "trace_id"}}


async def send(
    api: httpx.AsyncClient, op: Operation, at: Site, about: Site | None = None, *, query: Mapping[str, str] = _NOTHING
) -> httpx.Response:
    async with asyncio.timeout(20):  # جریانی که باز شد به‌جای رد شدن، آزمون را نگه نمی‌دارد
        return await api.request(**op.request(at, about, **query))


def leaks(response: httpx.Response, hidden: Collection[str]) -> set[str]:
    """نشان‌های `hidden` در پاسخ، جز آنچه خود درخواست فرستاده است."""
    request = response.request
    sent = f"{request.url} {request.content.decode(errors='replace')}"
    text = response.text + " ".join(response.headers.values())
    return {trace for trace in hidden if trace in text and trace not in sent}


@dataclass
class Faults:
    """همهٔ مسیرها سنجیده می‌شوند و گزارش آخر هر مسیر نادرست را نشان می‌دهد، نه فقط اولی را."""

    hidden: Collection[str] = ()
    found: list[str] = field(default_factory=list)

    def check(self, what: str, op: Operation, good: bool, response: httpx.Response) -> None:
        leaked = leaks(response, self.hidden)
        if not good or leaked or response.status_code >= 500:
            leaked_text = f" LEAKS {sorted(leaked)}" if leaked else ""
            body = outcome(response)[1]
            answer = body.get("code") or list(body)
            invalid = [(error["pointer"], error["code"]) for error in body.get("errors", ())]
            self.found.append(f"{op.name} [{what}]: {response.status_code} {answer} {invalid or ''}{leaked_text}")

    def none(self) -> None:
        if self.found:
            pytest.fail("\n".join([f"{len(self.found)} answers are wrong", *self.found]), pytrace=False)


@pytest.mark.inv("INV-TEN-03", "INV-API-12", "INV-LED-38")
async def test_every_route_cross_tenant_matrix(world: World) -> None:
    """مالک یک کسب‌وکار با شناسه‌های واقعی همسایه در نشانی، بدنه و پرس‌وجو همان پاسخی را می‌گیرد که با شناسهٔ ساختگی. روی
    نشانی اینترنتی همسایه هم نشستش به هیچ مسیری راه ندارد."""
    ours, theirs = world.main, replace(world.neighbour, mark=world.main.mark)
    owner = await world.client(ours.tenant.owner)
    visitor = await world.client(ours.tenant.owner, host=theirs.tenant.ref)
    before = footprint(world.db, "tenant_id", theirs.tenant.id)
    faults = Faults(world.neighbour.traces())

    for op in world.routes:
        response = await send(visitor, op, theirs)
        faults.check("their address", op, outcome(response)[1].get("code") == "core.tenant.not_found", response)
        if op.name == ENDLESS:
            continue
        if op.kinds - CATALOGUES:
            real, unknown = await send(owner, op, theirs, ours), await send(owner, op, nobody(theirs), ours)
            refused = REFUSED.get(op.name, 404)
            faults.check("their id", op, real.status_code == refused and outcome(real) == outcome(unknown), real)
        if op.refers_to(ours, theirs):
            real, unknown = await send(owner, op, ours, theirs), await send(owner, op, ours, nobody(theirs))
            good = outcome(real) == outcome(unknown)
            good &= op.method == "GET" or not real.is_success or real.json() == NOTHING_DONE.get(op.name)
            faults.check("their reference", op, good, real)
        for name in op.query & FILTERS.keys():
            real = await send(owner, op, ours, query=op.asking(name, theirs))
            unknown = await send(owner, op, ours, query=op.asking(name, nobody(theirs)))
            faults.check(f"their {name}", op, outcome(real) == outcome(unknown), real)
        if op.method == "GET":
            response = await send(owner, op, ours)
            faults.check("no id", op, good=True, response=response)
    faults.none()
    assert footprint(world.db, "tenant_id", theirs.tenant.id) == before


FORBIDDEN = "core.auth.forbidden"
MFA_REQUIRED = "core.auth.mfa_required"
NO_TENANT = "core.tenant.not_found"
PERSONAL = ("/api/v1/me", "/api/v1/auth/", "/api/v1/meta/", "/api/v1/system/version")
# مسیرهای شخص واردشده که پیش از عامل دوم هم باز است: حساب، نشست‌ها و راه گرفتن عامل دوم (ADR 0014 §۳)
BEFORE_THE_SECOND_FACTOR = {
    "core_auth_logout", "core_auth_logout_all", "core_auth_password_change", "core_auth_recovery_codes",
    "core_auth_switch_tenant", "core_auth_totp_confirm", "core_auth_totp_disable", "core_auth_totp_enroll",
    "core_me_get", "core_me_security_event_list", "core_me_session_delete", "core_me_session_list",
    "core_me_tenant_list", "core_me_update", "core_member_invitation_accept", "meta_client_config",
    "system_version_get",
}  # fmt: skip
# کارهایی که خود سرویس یک مجوز دیگر هم برایشان می‌خواهد
MORE_NEEDED = {"core_audit_export": "core.audit.read", "ledger_fiscal_period_status_set": "ledger.period.close"}


OF_THE_ROLE = {"company_id", "branch_id", "account_id", "device_id"}  # پالایه‌هایی که با دامنهٔ نقش سنجیده می‌شوند


def found_rows(response: httpx.Response) -> bool:
    """آیا پاسخ موفق است و ردیفی دارد؟"""
    return response.is_success and bool(response.json().get("data", True))


def code(response: httpx.Response) -> str:
    return str(outcome(response)[1].get("code", ""))


@pytest.mark.inv("INV-AUTHZ-04", "INV-LED-38")
async def test_every_route_stays_in_the_company_of_the_role(world: World) -> None:
    """عضوی که همهٔ مجوزها را دارد، ولی فقط در یک شرکت: از شرکت دیگر همان کسب‌وکار نه می‌بیند و نه چیزی عوض می‌کند."""
    ours, others = world.main, replace(world.second, mark=world.main.mark)
    manager = await world.client(world.member(world.permissions, company=ours.company))
    audited = "SELECT id FROM core.audit_log WHERE company_id = %s AND outcome = 'success' ORDER BY id"
    before, done = footprint(world.db, "company_id", others.company), rows(world.db, audited, others.company)
    faults = Faults(world.second.traces(of_company=True))
    for op in world.routes:
        if op.name == ENDLESS or op.policy.permission not in world.scoped:
            continue
        if op.kinds & OF_COMPANY:
            refused = await send(manager, op, others, ours)
            faults.check("id of the other company", op, refused.status_code in {403, 404}, refused)
        if op.refers_to(ours, others):
            refused = await send(manager, op, ours, others)
            faults.check("reference to the other company", op, refused.is_client_error, refused)
        for name in op.query & OF_THE_ROLE:
            answered = await send(manager, op, ours, query=op.asking(name, others))
            faults.check(f"{name} of the other company", op, not found_rows(answered), answered)
        if op.method == "GET":
            place = {"company_id": ours.company} if "company_id" in op.query else {}
            answered = await send(manager, op, ours, query=place)
            faults.check("own company", op, answered.is_success, answered)
    faults.none()
    after = footprint(world.db, "company_id", others.company)
    assert after.pop("core.audit_log") != before.pop("core.audit_log")  # ردیف «اجازه نداد» در ممیزی همان شرکت است
    assert after == before
    assert rows(world.db, audited, others.company) == done


@pytest.mark.inv("INV-AUTHZ-04")
async def test_every_route_needs_its_own_permission(world: World) -> None:
    """مجاز است اگر و فقط اگر مجوز خود مسیر را داشته باشد: همهٔ مجوزها جز آن یکی کافی نیست و همان یکی کافی است."""
    faults = Faults()
    nothing = await world.client(world.member([]))
    guarded = [op for op in world.routes if op.policy.permission]
    assert len(guarded) > 150
    for permission in sorted({str(op.policy.permission) for op in guarded}):
        without = await world.client(world.member(world.permissions - {permission}))
        only = await world.client(world.member([permission]))
        for op in guarded:
            if op.policy.permission != permission:
                continue
            for who, api in (("no role", nothing), ("all but its own", without)):
                refused = await send(api, op, world.main)
                faults.check(who, op, (refused.status_code, code(refused)) == (403, FORBIDDEN), refused)
            admitted = await send(only, op, world.main)
            faults.check("only its own", op, (code(admitted) != FORBIDDEN) != (op.name in MORE_NEEDED), admitted)
            if op.name in MORE_NEEDED:
                both = await world.client(world.member([permission, MORE_NEEDED[op.name]]))
                admitted = await send(both, op, world.main)
                faults.check("both of them", op, code(admitted) != FORBIDDEN, admitted)
    faults.none()


@pytest.mark.inv("INV-AUTHZ-04")
async def test_a_route_without_a_permission_shows_only_oneself(world: World) -> None:
    """مسیری که مجوز ثابت ندارد یا دربارهٔ خود شخص است یا دسترسی را خودش می‌سنجد؛ مسیر تازه باید یکی از این دو باشد."""
    visitor = await world.client(world.member([]))
    faults = Faults()
    for op in world.routes:
        if op.policy.permission or op.name == ENDLESS:
            continue
        response = await send(visitor, op, world.main)
        personal = op.path.startswith(PERSONAL) and not op.kinds
        faults.check("no role", op, personal or response.status_code in {403, 404, 409}, response)
    faults.none()


@pytest.mark.inv("INV-AUTHZ-04")
async def test_every_route_waits_for_the_second_factor(world: World) -> None:
    """کسی که عامل دوم را هنوز نداده به هیچ مسیر کسب‌وکار راه ندارد و همهٔ آن‌ها می‌گویند چه مانده است؛ کسی که عضو نیست هم
    وجود کسب‌وکار را نمی‌فهمد. مسیری که پیش از آن باز است باید این‌جا نوشته شود."""
    owner = world.main.tenant.owner
    pending = await world.client(owner, mfa_pending=True, tenant_id=None, mfa_at=None)
    stranger = await world.client(owner, tenant_id=None, mfa_at=None)
    faults = Faults()
    for op in world.routes:
        if op.policy.public or op.policy.personal:
            continue
        refused = await send(pending, op, world.main)
        faults.check("waiting", op, (refused.status_code, code(refused)) == (403, MFA_REQUIRED), refused)
        refused = await send(stranger, op, world.main)
        faults.check("no member", op, (refused.status_code, code(refused)) == (404, NO_TENANT), refused)
    faults.none()
    assert {op.name for op in world.routes if op.policy.personal} == BEFORE_THE_SECOND_FACTOR


@pytest.mark.inv("INV-TEN-11")
async def test_every_write_stops_in_a_read_only_business(world: World) -> None:
    """کسب‌وکار فقط‌خواندنی: هر مسیر نوشتنی ۴۲۳ است و هیچ ردیفی عوض نمی‌شود؛ خواندن مثل پیش کار می‌کند."""
    owner = await world.client(world.main.tenant.owner)
    tenants.set_status(world.db, world.main.tenant, TenantStatus.READ_ONLY)
    before = footprint(world.db, "tenant_id", world.main.tenant.id)
    faults = Faults()
    allowed = {op.name for op in world.routes if op.policy.allow_in_read_only_tenant}
    assert allowed == {"core_export_request"}  # گرفتن خروجی دادهٔ خود هیچ‌گاه بسته نمی‌شود
    for op in world.routes:
        if op.name == ENDLESS or op.name in allowed:
            continue
        response = await send(owner, op, world.main)
        if op.writes:
            stopped = (response.status_code, code(response)) == (423, "core.tenant.read_only")
            faults.check("write", op, stopped or code(response) == STOPS_EARLIER.get(op.name), response)
        elif op.method == "GET":
            faults.check("read", op, response.is_success or code(response) == NOT_MADE_YET, response)
    faults.none()
    assert footprint(world.db, "tenant_id", world.main.tenant.id) == before


@pytest.mark.inv("INV-TEN-03")
async def test_the_same_requests_reach_the_rows_of_their_owner(world: World) -> None:
    """شاهد آزمون‌های بالا: همان درخواست‌ها با صاحب داده نه ۴۰۳ می‌گیرند و نه ۴۰۴. خواندن اول است و پاک کردن آخر."""
    owner = await world.client(world.neighbour.tenant.owner)
    faults = Faults()
    for op in world.routes:
        if op.name == ENDLESS or (op.path.startswith(PERSONAL) and not op.kinds):
            continue
        response = await send(owner, op, world.neighbour)
        reached = response.is_success or response.status_code in {409, 412} or code(response) == REACHED.get(op.name)
        faults.check("owner", op, reached, response)
    faults.none()


@pytest.mark.inv("INV-TEN-03", "INV-AUTHZ-05")
async def test_every_list_and_filter_shows_rows_to_its_owner(world: World) -> None:
    """شاهد دیگر آزمون‌های بالا: «ردیف دیگری دیده نشد» از فهرستی که برای صاحبش هم خالی است چیزی را ثابت نمی‌کند. پس هر
    فهرست و هر پالایه‌ای که آن‌جا سنجیده شد این‌جا دست کم یک ردیف دارد؛ مسیر تازه‌ای که داده‌اش ساخته نشده همین‌جا
    می‌شکند."""
    neighbour, owner = await world.client(world.neighbour.tenant.owner), await world.client(world.main.tenant.owner)
    faults = Faults()

    async def ask(who: httpx.AsyncClient, op: Operation, at: Site, filtered: str | None = None) -> None:
        query = {} if filtered is None else op.asking(filtered, at)
        response = await send(who, op, at, query=query)
        body = outcome(response)[1]
        shown = response.is_success and body.get("data") != []
        what = f"{at.mark} by {filtered}" if filtered else at.mark
        faults.check(what, op, shown or code(response) == NOT_MADE_YET, response)

    for op in world.routes:
        if op.name == ENDLESS or op.method != "GET":
            continue
        await ask(neighbour, op, world.neighbour)
        for name in op.query & FILTERS.keys():
            await ask(neighbour, op, world.neighbour, name)
        if op.policy.permission in world.scoped:
            for name in op.query & OF_THE_ROLE:
                await ask(owner, op, world.second, name)
    faults.none()
