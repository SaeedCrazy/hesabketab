"""هر مسیر دادهٔ پایهٔ دفتر کل: کار درست، تکرار همان درخواست، ۴۰۳، و ۴۰۴ برای کسب‌وکار و شرکت دیگر.

فهرست با مسیرهای خود برنامه سنجیده می‌شود؛ مسیر تازه بی مورد این‌جا آزمون را می‌اندازد.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from itertools import count
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.http import EdgeUnderTest
from tests.support.ledger import RENT, SALES, Books, add_company, member_with, once, version
from tests.support.tenants import SeedTenant

from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.route import Idem

pytestmark = pytest.mark.db
API = "/api/v1/ledger"
READ = ("ledger.account.read", "ledger.dimension.read", "ledger.fiscal.read", "ledger.mapping.read")
AREAS = {f"hesabketab.ledger.http.{name}" for name in ("accounts", "dimensions", "mapping", "calendar", "rates")}


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    json: Any = None
    params: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)

    async def send(self, api: httpx.AsyncClient, **headers: str) -> httpx.Response:
        body = {} if self.json is None else {"json": self.json}
        merged = self.headers | headers
        return await api.request(self.method, f"{API}{self.path}", params=self.params, headers=merged, **body)


@dataclass(frozen=True)
class World:
    books: Books
    owner: httpx.AsyncClient
    serial: Iterator[int] = field(default_factory=lambda: count(1))

    @property
    def company(self) -> str:
        return f"/companies/{self.books.company_id}"

    async def made(self, path: str, body: Any, *, method: str = "POST", **headers: str) -> dict[str, Any]:
        response = await self.owner.request(method, f"{API}{path}", json=body, headers=once() | headers)
        assert response.is_success, response.text
        row: dict[str, Any] = response.json()
        return row

    async def account(self) -> dict[str, Any]:
        """حساب هزینهٔ تازه‌ای که هیچ سند و نگاشتی ندارد."""
        body = {"parent_id": str(self.books.account("72")), "code": f"72{40 + next(self.serial)}", "name": "هزینهٔ تازه"}
        return await self.made(f"{self.company}/accounts", body)

    async def center(self) -> dict[str, Any]:
        type_id = self.books.dimension_type("cost_center")
        body = {"code": f"CC{next(self.serial)}", "name": "مرکز"}
        return await self.made(f"/dimension-types/{type_id}/values", body)

    async def own_type(self) -> dict[str, Any]:
        return await self.made("/dimension-types", {"code": f"own{next(self.serial)}", "name": "نوع من", "slot": 3})

    async def rule(self) -> dict[str, Any]:
        body = {
            "posting_key": "sales.revenue", "account_id": str(self.books.account(SALES)),
            "conditions": {"attr:channel": f"c{next(self.serial)}"},
        }  # fmt: skip
        return await self.made(f"{self.company}/posting-rules", body)

    async def rate_type(self) -> dict[str, Any]:
        return await self.made("/rate-types", {"code": f"kind{next(self.serial)}", "name": "بازار"})

    def empty_company(self) -> UUID:
        return add_company(self.books.db, self.books.tenant)

    def year(self) -> dict[str, Any]:
        return self.books.years()[0]

    def period(self, number: int) -> dict[str, Any]:
        return self.books.periods()[number - 1]


Build = Callable[[World], Awaitable[Call]]
CASES: dict[str, Build] = {}
# هیچ شرکتی ندارند: کاربر محدود به یک شرکت دیگر هم همان را می‌بیند
OF_ALL_COMPANIES = {
    "ledger_coa_template_list", "ledger_coa_template_coverage", "ledger_posting_key_list",
    "ledger_dimension_type_list", "ledger_dimension_type_get", "ledger_dimension_value_list",
    "ledger_dimension_value_get", "ledger_rate_type_list", "ledger_exchange_rate_list",
}  # fmt: skip
# چیزی که مال همهٔ شرکت‌هاست را کسی که فقط یک شرکت دارد عوض نمی‌کند
SHARED_WRITES = {
    "ledger_dimension_type_create", "ledger_dimension_type_update", "ledger_dimension_value_create",
    "ledger_dimension_value_update", "ledger_dimension_value_merge", "ledger_rate_type_create",
    "ledger_rate_type_update", "ledger_exchange_rate_set", "ledger_exchange_rate_import",
}  # fmt: skip
# نشانی‌شان شناسه ندارد؛ کسب‌وکار دیگر دادهٔ خودش را می‌بیند یا می‌سازد
WITHOUT_ID = {
    "ledger_coa_template_list", "ledger_coa_template_coverage", "ledger_posting_key_list", "ledger_dimension_type_list",
    "ledger_rate_type_list", "ledger_exchange_rate_list", "ledger_dimension_type_create", "ledger_rate_type_create",
    "ledger_exchange_rate_set", "ledger_exchange_rate_import",
}  # fmt: skip


def case(name: str) -> Callable[[Build], Build]:
    def register(build: Build) -> Build:
        CASES[f"ledger_{name}"] = build
        return build

    return register


def get(name: str, path: Callable[[World], str], **params: Any) -> None:
    async def build(w: World) -> Call:
        return Call("GET", path(w), params=params)

    CASES[f"ledger_{name}"] = build


get("coa_template_list", lambda w: "/coa-templates")
get("coa_template_coverage", lambda w: "/coa-templates/ir.general/1/coverage", modules="sales,tax")
get("coa_levels_get", lambda w: f"{w.company}/coa/levels")
get("company_config_get", lambda w: f"{w.company}/config")
get("account_list", lambda w: f"{w.company}/accounts")
get("account_tree", lambda w: f"{w.company}/accounts/tree")
get("account_get", lambda w: f"/accounts/{w.books.account(RENT)}")
get("account_dimension_rules_get", lambda w: f"/accounts/{w.books.account(RENT)}/dimension-rules")
get("dimension_type_list", lambda w: "/dimension-types")
get("dimension_type_get", lambda w: f"/dimension-types/{w.books.dimension_type('project')}")
get("dimension_value_list", lambda w: f"/dimension-types/{w.books.dimension_type('project')}/values")
get("posting_key_list", lambda w: "/posting-keys")
get("posting_rule_list", lambda w: f"{w.company}/posting-rules")
get("mapping_coverage", lambda w: f"{w.company}/posting-rules/coverage")
get("mapping_readiness", lambda w: f"{w.company}/mapping/readiness", modules="sales")
get("fiscal_year_list", lambda w: f"{w.company}/fiscal-years")
get("fiscal_year_get", lambda w: f"/fiscal-years/{w.year()['id']}")
get("fiscal_period_get", lambda w: f"/fiscal-periods/{w.period(3)['id']}")
get("fiscal_period_history", lambda w: f"/fiscal-periods/{w.period(3)['id']}/history")
get("rate_type_list", lambda w: "/rate-types")
get("exchange_rate_list", lambda w: "/exchange-rates")


@case("fiscal_year_for_date")
async def _(w: World) -> Call:
    return Call("GET", "/fiscal-years/for-date", params={"company_id": str(w.books.company_id), "date": "2026-11-22"})


@case("dimension_value_get")
async def _(w: World) -> Call:
    return Call("GET", f"/dimension-values/{(await w.center())['id']}")


@case("posting_rule_get")
async def _(w: World) -> Call:
    return Call("GET", f"/posting-rules/{(await w.rule())['id']}")


@case("coa_apply_template")
async def _(w: World) -> Call:
    return Call("POST", f"/companies/{w.empty_company()}/coa/apply-template", {"code": "ir.general", "version": 1})


@case("coa_apply_extension")
async def _(w: World) -> Call:
    return Call("POST", f"{w.company}/coa/apply-extension", {"code": "ir.cafe", "version": 1})


@case("coa_copy")
async def _(w: World) -> Call:
    return Call("POST", f"/companies/{w.empty_company()}/coa/copy-from/{w.books.company_id}", {})


@case("coa_levels_set")
async def _(w: World) -> Call:
    now = (await w.owner.get(f"{API}{w.company}/coa/levels")).json()
    levels = [item | {"name_fa": f"{item['name_fa']} تازه"} for item in now["levels"]]
    return Call(
        "PUT", f"{w.company}/coa/levels", {"code_mode": now["code_mode"], "levels": levels}, headers=version(now)
    )


@case("company_config_update")
async def _(w: World) -> Call:
    now = (await w.owner.get(f"{API}{w.company}/config")).json()
    return Call("PATCH", f"{w.company}/config", {"fx_rounding_mode": "half_even"}, headers=version(now))


@case("account_create")
async def _(w: World) -> Call:
    code = f"72{40 + next(w.serial)}"
    body = {"parent_id": str(w.books.account("72")), "code": code, "name": "پذیرایی"}
    return Call("POST", f"{w.company}/accounts", body)


@case("account_update")
async def _(w: World) -> Call:
    row = await w.account()
    return Call("PATCH", f"/accounts/{row['id']}", {"name": "نام دیگر"}, headers=version(row))


@case("account_delete")
async def _(w: World) -> Call:
    row = await w.account()
    return Call("DELETE", f"/accounts/{row['id']}", headers=version(row))


@case("account_move")
async def _(w: World) -> Call:
    row = await w.account()
    return Call("POST", f"/accounts/{row['id']}/move", {"new_parent_id": str(w.books.account("73"))})


@case("account_dimension_rules_set")
async def _(w: World) -> Call:
    row = await w.account()
    body = {"rules": {"cost_center": "required", "project": "optional"}}
    return Call("PUT", f"/accounts/{row['id']}/dimension-rules", body, headers=version(row))


@case("dimension_type_create")
async def _(w: World) -> Call:
    return Call("POST", "/dimension-types", {"code": f"own{next(w.serial)}", "name": "سطح", "slot": 2})


@case("dimension_type_update")
async def _(w: World) -> Call:
    row = await w.own_type()
    return Call("PATCH", f"/dimension-types/{row['id']}", {"name": "نام دیگر"}, headers=version(row))


@case("dimension_value_create")
async def _(w: World) -> Call:
    type_id = w.books.dimension_type("cost_center")
    return Call("POST", f"/dimension-types/{type_id}/values", {"code": f"N{next(w.serial)}", "name": "شعبه"})


@case("dimension_value_update")
async def _(w: World) -> Call:
    row = await w.center()
    return Call("PATCH", f"/dimension-values/{row['id']}", {"name": "نام دیگر"}, headers=version(row))


@case("dimension_value_merge")
async def _(w: World) -> Call:
    loser, winner = await w.center(), await w.center()
    return Call("POST", f"/dimension-values/{loser['id']}/merge", {"winner_id": winner["id"]})


@case("posting_rule_create")
async def _(w: World) -> Call:
    conditions = {"attr:channel": f"c{next(w.serial)}"}
    body = {"posting_key": "sales.revenue", "account_id": str(w.books.account("6102")), "conditions": conditions}
    return Call("POST", f"{w.company}/posting-rules", body)


@case("posting_rule_update")
async def _(w: World) -> Call:
    row = await w.rule()
    return Call("PATCH", f"/posting-rules/{row['id']}", {"priority": 7}, headers=version(row))


@case("posting_rule_delete")
async def _(w: World) -> Call:
    row = await w.rule()
    return Call("DELETE", f"/posting-rules/{row['id']}", headers=version(row))


@case("posting_rule_resolve")
async def _(w: World) -> Call:
    return Call("POST", f"{w.company}/posting-rules/resolve", {"posting_key": "sales.revenue"})


@case("mapping_module_enable")
async def _(w: World) -> Call:
    with w.books.db.admin() as conn:  # شرکتی که تا امروز فقط خزانه داشته است
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE ledger.company_config SET mapped_modules = '{treasury}' WHERE company_id = %s",
            (w.books.company_id,),
        )
    return Call("POST", f"{w.company}/mapping/modules/sales")


@case("fiscal_year_create")
async def _(w: World) -> Call:
    body = {"code": f"14{5 + len(w.books.years()):02d}", "start_date": "2027-03-21", "end_date": "2028-03-19"}
    return Call("POST", f"{w.company}/fiscal-years", body)


@case("fiscal_year_update")
async def _(w: World) -> Call:
    body = {"books_registration_code": "14051234567"}
    return Call("PATCH", f"/fiscal-years/{w.year()['id']}", body, headers=version(w.year()))


@case("fiscal_period_status_set")
async def _(w: World) -> Call:
    return Call("POST", f"/fiscal-periods/{w.period(1)['id']}/status", {"to": "soft_closed"})


@case("period_module_lock_set")
async def _(w: World) -> Call:
    return Call("PUT", f"/fiscal-periods/{w.period(1)['id']}/module-locks/sales", {"reason": "اظهارنامه رفت"})


@case("period_module_lock_delete")
async def _(w: World) -> Call:
    path = f"/fiscal-periods/{w.period(2)['id']}/module-locks/sales"
    await w.made(path, {"reason": "اظهارنامه رفت"}, method="PUT")
    return Call("DELETE", path, params={"reason": "اصلاح فاکتور"})


@case("rate_type_create")
async def _(w: World) -> Call:
    return Call("POST", "/rate-types", {"code": f"kind{next(w.serial)}", "name": "سنا"})


@case("rate_type_update")
async def _(w: World) -> Call:
    row = await w.rate_type()
    return Call("PATCH", f"/rate-types/{row['id']}", {"max_staleness_days": 3}, headers=version(row))


def rate(day: str) -> dict[str, str]:
    return {"rate_type": "official", "currency": "USD", "rate_date": day, "rate": "1250000.5"}


@case("exchange_rate_set")
async def _(w: World) -> Call:
    return Call("POST", "/exchange-rates", rate("2026-11-20"))


@case("exchange_rate_import")
async def _(w: World) -> Call:
    return Call("POST", "/exchange-rates/import", {"rates": [rate("2026-11-21"), rate("2026-11-22")]})


# درخواست تأیید به سیاست تأیید همان کسب‌وکار نیاز دارد؛ کار درست و تکرارش در test_calendar_unlock.py است
NEEDS_A_POLICY = {"ledger_fiscal_period_unlock_request"}


@case("fiscal_period_unlock_request")
async def _(w: World) -> Call:
    return Call("POST", f"/fiscal-periods/{w.period(1)['id']}/unlock-requests", {"reason": "اصلاح سند"})


# هر مسیر نوشتنی: کار ممیزی‌شده و رویدادی که گیرنده‌ها منتظرش‌اند
LEAVES: dict[str, tuple[str, str | None]] = {
    "ledger_coa_apply_template": ("ledger.coa.template_applied", "ledger.coa.changed"),
    "ledger_coa_apply_extension": ("ledger.coa.extension_applied", "ledger.coa.changed"),
    "ledger_coa_copy": ("ledger.coa.copied", "ledger.coa.changed"),
    "ledger_coa_levels_set": ("ledger.coa_levels.updated", None),
    "ledger_company_config_update": ("ledger.company_config.updated", None),
    "ledger_account_create": ("ledger.account.created", "ledger.account.changed"),
    "ledger_account_update": ("ledger.account.updated", "ledger.account.changed"),
    "ledger_account_delete": ("ledger.account.deleted", "ledger.account.changed"),
    "ledger_account_move": ("ledger.account.moved", "ledger.account.changed"),
    "ledger_account_dimension_rules_set": ("ledger.account.dimension_rules_set", "ledger.account.changed"),
    "ledger_dimension_type_create": ("ledger.dimension_type.created", None),
    "ledger_dimension_type_update": ("ledger.dimension_type.updated", None),
    "ledger_dimension_value_create": ("ledger.dimension_value.created", None),
    "ledger_dimension_value_update": ("ledger.dimension_value.updated", None),
    "ledger_dimension_value_merge": ("ledger.dimension_value.merged", "ledger.dimension_value.merged"),
    "ledger_posting_rule_create": ("ledger.posting_rule.created", "ledger.mapping.changed"),
    "ledger_posting_rule_update": ("ledger.posting_rule.updated", "ledger.mapping.changed"),
    "ledger_posting_rule_delete": ("ledger.posting_rule.deleted", "ledger.mapping.changed"),
    "ledger_mapping_module_enable": ("ledger.mapping.module_enabled", None),
    "ledger_fiscal_year_create": ("ledger.fiscal_year.created", None),
    "ledger_fiscal_year_update": ("ledger.fiscal_year.updated", None),
    "ledger_fiscal_period_status_set": ("ledger.fiscal_period.status_changed", "ledger.period.status_changed"),
    "ledger_period_module_lock_set": ("ledger.fiscal_period.module_locked", "ledger.period.module_locked"),
    "ledger_period_module_lock_delete": ("ledger.fiscal_period.module_unlocked", "ledger.period.module_unlocked"),
    "ledger_rate_type_create": ("ledger.rate_type.created", None),
    "ledger_rate_type_update": ("ledger.rate_type.updated", None),
    "ledger_exchange_rate_set": ("ledger.exchange_rate.set", None),
    "ledger_exchange_rate_import": ("ledger.exchange_rate.set", None),
}
ONLY_COMPUTES = {"ledger_posting_rule_resolve"}  # POST است چون ویژگی‌های سند در بدنه می‌آید


@pytest.fixture
async def world(books: Books, edge: EdgeUnderTest) -> World:
    return World(books, await edge.client(books.tenant.owner))


def body_of(response: httpx.Response) -> Any:
    return response.json() if response.content else None


def routes(edge: EdgeUnderTest) -> dict[str, tuple[Any, Any]]:
    return {str(r.operation_id): (r, p) for r, p in api_routes(edge.app) if r.endpoint.__module__ in AREAS}


def traces(books: Books) -> list[tuple[str, str]]:
    """همهٔ ردیف‌های ممیزی و رویدادهای این کسب‌وکار."""
    found = books.rows(
        "SELECT 'audit' AS kind, action AS name FROM core.audit_log WHERE tenant_id = %s UNION ALL"
        " SELECT 'event', event_type FROM core.outbox_event WHERE tenant_id = %s",
        books.tenant.id, books.tenant.id,
    )  # fmt: skip
    return sorted((row["kind"], row["name"]) for row in found)


def added(before: list[tuple[str, str]], after: list[tuple[str, str]]) -> set[tuple[str, str]]:
    return set((Counter(after) - Counter(before)).keys())


async def test_every_route_of_the_area_has_a_case(edge: EdgeUnderTest) -> None:
    assert routes(edge).keys() == CASES.keys()
    writes = {name for name, (route, _policy) in routes(edge).items() if "GET" not in route.methods}
    assert writes == LEAVES.keys() | NEEDS_A_POLICY | ONLY_COMPUTES


async def test_success_and_replay(world: World, edge: EdgeUnderTest) -> None:
    """مالک کار را انجام می‌دهد، کار در ممیزی و رویدادها می‌ماند، و تکرارش همان پاسخ است بی کار دوباره."""
    wrong = {}
    for name in sorted(CASES.keys() - NEEDS_A_POLICY):
        _route, policy = routes(edge)[name]
        call = await CASES[name](world)
        key = {} if call.method == "GET" or policy.idempotency is Idem.NONE else once()
        before = traces(world.books)
        first = await call.send(world.owner, **key)
        if not first.is_success:
            wrong[name] = f"{first.status_code} {first.text[:300]}"
            continue
        done = traces(world.books)
        action, event = LEAVES.get(name, (None, None))
        expected = {pair for pair in (("audit", action), ("event", event)) if pair[1] is not None}
        if added(before, done) != expected:
            wrong[name] = f"left {added(before, done)}"
        if key:
            again = await call.send(world.owner, **key)
            same = again.status_code == first.status_code and body_of(again) == body_of(first)
            if not same or again.headers.get("Idempotent-Replayed") != "true" or traces(world.books) != done:
                wrong[name] = f"replay {again.status_code} {again.text[:300]}"
    assert not wrong


async def test_requests_without_their_headers_are_refused(world: World, edge: EdgeUnderTest) -> None:
    wrong: dict[str, object] = {}
    for name, (_route, policy) in routes(edge).items():
        call = await CASES[name](world)
        if "If-Match" in call.headers:
            bare = await Call(call.method, call.path, call.json, call.params).send(world.owner, **once())
            stale = await call.send(world.owner, **once() | {"If-Match": '"999999"'})
            answers = [bare.status_code, stale.status_code]
            if call.method != "DELETE":  # همان درخواست با همان نسخه: چیزی عوض نمی‌شود، ولی نسخه کهنه است
                answers += [(await call.send(world.owner, **once())).status_code for _ in range(2)]
            if answers not in ([428, 412], [428, 412, 200, 412]):
                wrong[name] = (answers, stale.text[:200])
        elif policy.idempotency is Idem.REQUIRED:
            answer = await call.send(world.owner)
            if answer.status_code != 428:
                wrong[name] = answer.text
    assert not wrong


async def test_reading_is_not_changing(world: World, edge: EdgeUnderTest) -> None:
    """۴۰۳: کسی که همه را می‌خواند هیچ‌چیز را عوض نمی‌کند، و کسی که این بخش را ندارد حتی فهرست خالی هم نمی‌گیرد."""
    books = world.books
    reader = await edge.client(member_with(books.db, books.tenant, *READ))
    stranger = await edge.client(member_with(books.db, books.tenant, "core.numbering.read"))
    wrong = {}
    for name, (_route, policy) in routes(edge).items():
        call = await CASES[name](world)
        reads = policy.permission in READ and name != "ledger_fiscal_period_status_set"
        for who, api, status in (("reader", reader, 200 if reads else 403), ("stranger", stranger, 403)):
            answer = await call.send(api, **once())
            if answer.status_code != status:
                wrong[f"{name} {who}"] = f"{answer.status_code} {answer.text[:200]}"
    assert not wrong


async def test_an_accountant_does_not_change_the_books(world: World, edge: EdgeUnderTest) -> None:
    """نقش آمادهٔ «حسابدار» همه‌چیز را می‌خواند، دوره را می‌بندد و نرخ می‌گذارد؛ کدینگ، نگاشت، سال و قفل کار مدیر است."""
    books = world.books
    accountant = await edge.client(member_with(books.db, books.tenant, role="accountant"))
    wrong = {}
    for name, (_route, policy) in routes(edge).items():
        call = await CASES[name](world)
        allowed = policy.permission in {*READ, "ledger.fx.manage"}  # مسیر وضعیت دوره: این‌جا فقط بستن نیمه
        answer = await call.send(accountant, **once())
        if answer.is_success != allowed or (not allowed and answer.status_code != 403):
            wrong[name] = f"{answer.status_code} {answer.text[:200]}"
    assert not wrong


async def test_another_business_gets_404(world: World, edge: EdgeUnderTest, tenant_b: SeedTenant) -> None:
    foreigner = await edge.client(tenant_b.owner)
    wrong = {}
    for name in CASES.keys() - WITHOUT_ID:
        answer = await (await CASES[name](world)).send(foreigner, **once())
        if answer.status_code != 404:
            wrong[name] = f"{answer.status_code} {answer.text[:200]}"
    assert not wrong


async def test_another_company_gets_404(world: World, edge: EdgeUnderTest) -> None:
    """مدیر کامل یک شرکت در شرکت دیگر همان کسب‌وکار: نه می‌بیند، نه می‌فهمد که هست."""
    books = world.books
    limited = await edge.client(member_with(books.db, books.tenant, role="admin", company=world.empty_company()))
    wrong = {}
    for name, build in CASES.items():
        expected = 200 if name in OF_ALL_COMPANIES else 403 if name in SHARED_WRITES else 404
        answer = await (await build(world)).send(limited, **once())
        if answer.status_code != expected:
            wrong[name] = f"{answer.status_code} != {expected} {answer.text[:200]}"
    assert not wrong


async def test_an_unknown_id_is_404(world: World, edge: EdgeUnderTest) -> None:
    wrong = {}
    for name in CASES.keys() - WITHOUT_ID:
        call = await CASES[name](world)
        head, _, tail = call.path[1:].partition("/")
        old, _, rest = tail.partition("/")
        if not old or old == "for-date":
            continue
        answer = await Call(
            call.method, f"/{head}/{uuid4()}{'/' + rest if rest else ''}", call.json, call.params, call.headers
        ).send(world.owner, **once())
        if answer.status_code != 404:
            wrong[name] = f"{answer.status_code} {answer.text[:200]}"
    assert not wrong
