"""مسیرهای HTTP قواعد: بسته‌ها، مقدار مؤثر، جایگزین با تأیید دوم، دامنه و جدا بودن کسب‌وکارها."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.attachments import FILES, MALWARE, PDF, Desk, desk_for
from tests.support.authz import assign, membership_of, new_role, take_back
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.problems import raises_problem
from tests.support.rules import Publisher, add_workshop, content, irr, rule
from tests.support.runtime import rows
from tests.support.settings import scoped
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for

from hesabketab import __version__
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time import SystemClock
from hesabketab.rules.api import OverrideIn, OverrideService

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
WAGE, HOURS, DIVISOR = "payroll.wage.min_daily", "payroll.leave.hours_per_day", "payroll.time.hourly_divisor"
LEVELS = "payroll.wage.other_levels"
READ, MANAGE = "rules.package.read", "rules.override.manage"
RULES = "/api/v1/rules"
type Sign = Callable[[Member], Awaitable[httpx.AsyncClient]]


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


@pytest.fixture
async def installed(publisher: Publisher, migrator: AsyncEngine) -> list[UUID]:
    """دو نسخه پشت سر هم: مزد بالا رفته، ساعت کار همان است و مقسوم‌علیه تازه آمده."""
    first = content(values=[rule(WAGE, irr("1000000")), rule(HOURS, "7.33")])
    raised = [
        rule(WAGE, irr("1000000"), effective_to="2026-03-21"),
        rule(WAGE, irr("1200000"), effective_from="2026-03-21"),
    ]
    second = content(values=[*raised, rule(HOURS, "7.33"), rule(DIVISOR, "7.33")], seq=2)
    return [(await publisher.apply(migrator, document)).package_id for document in (first, second)]


@pytest.fixture
async def edge(app_settings: Settings, installed: list[UUID]) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
def sign(edge: EdgeUnderTest, allow_permissions: Callable[..., Any]) -> Sign:
    """عضو واردشده که همین حالا عامل دوم داده است."""
    allow_permissions({READ, MANAGE})

    async def client(member: Member) -> httpx.AsyncClient:
        return await edge.client(member, mfa_at=SystemClock().now())

    return client


def proposal(tenant: SeedTenant, **changes: Any) -> dict[str, Any]:
    base = {
        "company_id": str(tenant.company_id), "key": HOURS, "effective_from": "2026-03-21", "value": {"v": "8"},
        "basis_kind": "company_policy", "basis_ref": "آیین‌نامهٔ ۱۲",
    }  # fmt: skip
    return base | changes


# ---------------------------------------------------------------- خواندن


async def test_packages_and_their_differences(sign: Sign, tenant_a: SeedTenant, installed: list[UUID]) -> None:
    api = await sign(tenant_a.owner)
    listed = (await api.get(f"{RULES}/packages", params={"code": "ir.payroll"})).json()["data"]
    assert [(p["seq"], p["status"], p["golden_outcome"]) for p in listed] == [
        (2, "active", "passed"), (1, "superseded", "passed"),
    ]  # fmt: skip
    assert {p["engine_version"] for p in listed} == {__version__}
    assert listed[0]["installed_via"] == "test_fixture"  # صفحه می‌گوید این مقدارها واقعی نیستند
    one = (await api.get(f"{RULES}/packages/{installed[1]}")).json()
    assert one["id"] == str(installed[1])
    changes = (await api.get(f"{RULES}/packages/{installed[1]}/diff")).json()
    assert (changes["against_id"], changes["total"]) == (str(installed[0]), 2)
    assert [(c["key"], c["effective_from"], c["before"], c["after"]) for c in changes["changes"]] == [
        (DIVISOR, "2024-03-20", None, {"v": "7.33"}),
        (WAGE, "2026-03-21", irr("1000000"), irr("1200000")),
    ]
    first = (await api.get(f"{RULES}/packages/{installed[0]}/diff")).json()
    assert (first["against_id"], first["total"]) == (None, 2)
    assert code(await api.get(f"{RULES}/packages/{uuid4()}")) == (404, "core.resource.not_found")
    assert code(await api.get(f"{RULES}/packages/{installed[1]}/diff", params={"against": str(uuid4())}))[0] == 404


async def test_definitions_and_official_values(sign: Sign, tenant_a: SeedTenant) -> None:
    api = await sign(tenant_a.owner)
    names: list[str] = []
    cursor: dict[str, str] = {}
    while True:
        page = (await api.get(f"{RULES}/defs", params={"domain": "payroll", "limit": "20"} | cursor)).json()
        names += [d["key"] for d in page["data"]]
        if not page["page"]["next_cursor"]:
            break
        cursor = {"cursor": page["page"]["next_cursor"]}
    assert names == sorted(set(names))
    assert WAGE in names
    found = (await api.get(f"{RULES}/params/{WAGE}")).json()
    assert (found["override_policy"], found["override_levels"], found["unit"]) == ("floor", ["workshop"], "IRR")
    official = (await api.get(f"{RULES}/params/{WAGE}/values", params={"sort": "effective_from"})).json()["data"]
    assert [v["value"]["amount"] for v in official] == ["1000000", "1200000"]
    for path in ("params/payroll.no.such", "params/payroll.no.such/values"):
        assert code(await api.get(f"{RULES}/{path}")) == (404, "core.resource.not_found")


@pytest.mark.inv("INV-RUL-09")
async def test_the_value_in_force_on_a_day(sign: Sign, tenant_a: SeedTenant) -> None:
    api = await sign(tenant_a.owner)

    async def ask(**params: str) -> httpx.Response:
        return await api.get(f"{RULES}/values", params=params)

    before = (await ask(key=WAGE, on="2026-03-20")).json()
    assert (before["value"], before["source"], before["effective_to"]) == (irr("1000000"), "official", "2026-03-21")
    assert (await ask(key=WAGE, on="2026-03-21")).json()["value"] == irr("1200000")
    assert code(await ask(key=WAGE, on="2024-03-19")) == (409, "rules.parameter.unavailable")
    assert code(await ask(key="tax.vat.general_rate", on="2026-03-21")) == (409, "rules.parameter.unavailable")
    assert code(await ask(key="payroll.no.such", on="2026-03-21")) == (422, "rules.parameter.unknown")
    assert code(await ask(key=WAGE, on="2026-02-30")) == (422, "core.validation.failed")
    assert code(await ask(key=WAGE, on="2026-03-21", workshop_id=str(uuid4()))) == (422, "core.validation.failed")


# ---------------------------------------------------------------- جایگزین‌ها


@pytest.mark.inv("INV-RUL-12")
async def test_an_override_with_a_second_approver(
    db: Database, sign: Sign, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    author, second = await sign(tenant_a.owner), await sign(add_member(db, tenant_a, "second"))
    body = proposal(tenant_a, key=DIVISOR, value={"v": "7"})
    made = await author.post(f"{RULES}/overrides", json=body, headers=key())
    assert (made.status_code, made.json()["status"], made.json()["approved_by"]) == (201, "pending", None)
    override = f"{RULES}/overrides/{made.json()['id']}"
    ask = {"key": DIVISOR, "on": "2026-05-01", "company_id": str(tenant_a.company_id)}
    assert (await author.get(f"{RULES}/values", params=ask)).json()["value"] == {"v": "7.33"}
    alone = await author.post(f"{override}/approve", headers=key())
    assert code(alone) == (403, "rules.override.second_approver_required")
    stranger = await sign(tenant_b.owner)
    assert code(await stranger.post(f"{override}/approve", headers=key())) == (404, "core.resource.not_found")
    assert (
        code(await stranger.post(f"{override}/revoke", json={"reason": "دلیل کافی برای لغو"}, headers=key()))[0] == 404
    )
    same = key()
    approved = await second.post(f"{override}/approve", headers=same)
    assert (approved.status_code, approved.json()["status"]) == (200, "active")
    replayed = await second.post(f"{override}/approve", headers=same)
    assert (replayed.json(), replayed.headers["idempotent-replayed"]) == (approved.json(), "true")
    assert code(await second.post(f"{override}/approve", headers=key())) == (409, "rules.override.not_allowed")
    effective = (await author.get(f"{RULES}/values", params=ask)).json()
    assert (effective["value"], effective["source"]) == ({"v": "7"}, "override")
    assert effective["override_id"] == made.json()["id"]
    short = await author.post(f"{override}/revoke", json={"reason": "کوتاه"}, headers=key())
    assert code(short) == (422, "rules.request.reason_required")
    revoked = await author.post(f"{override}/revoke", json={"reason": "پیمان تازه امضا شد"}, headers=key())
    assert (revoked.status_code, revoked.json()["status"]) == (200, "revoked")
    assert (await author.get(f"{RULES}/values", params=ask)).json()["value"] == {"v": "7.33"}
    trail = rows(
        db, "SELECT action, actor_user_id FROM core.audit_log WHERE resource_id = %s ORDER BY seq", made.json()["id"]
    )
    assert [t["action"] for t in trail] == [
        "rules.override.proposed", "rules.override.approved", "rules.override.revoked",
    ]  # fmt: skip


async def test_an_override_nobody_must_approve(db: Database, sign: Sign, tenant_a: SeedTenant) -> None:
    api = await sign(tenant_a.owner)
    same = key()
    made = await api.post(f"{RULES}/overrides", json=proposal(tenant_a), headers=same)
    assert (made.status_code, made.json()["status"]) == (201, "active")
    again = await api.post(f"{RULES}/overrides", json=proposal(tenant_a), headers=same)
    assert (again.status_code, again.json()["id"]) == (201, made.json()["id"])
    clash = await api.post(f"{RULES}/overrides", json=proposal(tenant_a, value={"v": "9"}), headers=key())
    assert code(clash) == (409, "rules.override.overlaps")
    assert len(rows(db, "SELECT 1 FROM rules.param_override")) == 1


@pytest.fixture
async def desk(
    app_settings: Settings, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tmp_path: Path,
    installed: list[UUID], real_authorizer: None,
) -> AsyncIterator[Desk]:  # fmt: skip
    """برنامه با فایل واقعی و مجوزسنج واقعی."""
    async with desk_for(app_settings, db, db_router, tenant_a, tmp_path) as opened:
        yield opened


def basis(db: Database, attachment_id: UUID) -> list[tuple[str, str, bool]]:
    found = rows(db, "SELECT * FROM core.attachment_link WHERE attachment_id = %s", attachment_id)
    return [(str(link["owner_id"]), link["role"], link["is_locked"]) for link in found]


def staff(db: Database, tenant: SeedTenant, *permissions: str, **scopes: Any) -> Member:
    """عضوی با نقشی واقعی، شاید فقط در چند شرکت."""
    member = add_member(db, tenant, f"staff-{uuid4().hex[:6]}")
    assign(db, tenant, membership_of(db, tenant, member.user_id), new_role(db, tenant, *permissions), **scopes)
    return member


async def test_the_document_behind_an_override_is_kept(db: Database, desk: Desk, tenant_b: SeedTenant) -> None:
    """فایل آیین‌نامه با فعال شدن جایگزین قفل می‌شود؛ شناسهٔ فایل کسب‌وکار دیگر «نیست»."""
    author, stranger = await desk.api(), await desk.api(tenant_b.owner)
    file = await desk.stored()
    foreign = await stranger.post(f"{RULES}/overrides", json=proposal(tenant_b, attachment_id=str(file)), headers=key())
    assert code(foreign) == (422, "core.reference.not_found")
    assert foreign.json()["errors"][0]["pointer"] == "/attachment_id"
    made = await author.post(f"{RULES}/overrides", json=proposal(desk.tenant, attachment_id=str(file)), headers=key())
    assert (made.status_code, made.json()["status"]) == (201, "active"), made.text
    assert made.json()["attachment_id"] == str(file)
    assert basis(db, file) == [(made.json()["id"], "basis", True)]
    refused = await author.delete(f"{FILES}/{file}", headers=desk.seen(file) | key())
    assert code(refused) == (409, "core.attachment.locked")


async def test_a_withdrawn_proposal_lets_go_of_its_document(db: Database, desk: Desk) -> None:
    author, second = await desk.api(), await desk.api(staff(db, desk.tenant, READ, MANAGE))
    file = await desk.stored()
    body = proposal(desk.tenant, key=DIVISOR, value={"v": "7"}, attachment_id=str(file))
    made = [(await author.post(f"{RULES}/overrides", json=body, headers=key())).json() for _ in range(2)]
    assert [m["status"] for m in made] == ["pending", "pending"]
    assert [locked for *_, locked in basis(db, file)] == [False, False]
    withdraw, reason = f"{RULES}/overrides/{made[0]['id']}/revoke", {"reason": "پیشنهاد اشتباه بود"}
    same = key()
    answers = [await author.post(withdraw, json=reason, headers=same) for _ in range(2)]
    assert [(a.status_code, a.json()["status"]) for a in answers] == [(200, "revoked")] * 2
    assert answers[1].headers["Idempotent-Replayed"] == "true"
    assert len(rows(db, "SELECT 1 FROM core.audit_log WHERE action = 'rules.override.revoked'")) == 1
    assert basis(db, file) == [(made[1]["id"], "basis", False)]
    approved = await second.post(f"{RULES}/overrides/{made[1]['id']}/approve", headers=key())
    assert approved.status_code == 200, approved.text
    assert basis(db, file) == [(made[1]["id"], "basis", True)]
    ended = await author.post(f"{RULES}/overrides/{made[1]['id']}/revoke", json=reason, headers=key())
    assert ended.status_code == 200
    assert basis(db, file) == [(made[1]["id"], "basis", True)]  # محاسبه‌ای شاید با آن انجام شده باشد


@pytest.mark.parametrize("gone", ["deleted", "infected"])
async def test_nobody_approves_a_proposal_whose_document_is_gone(db: Database, desk: Desk, gone: str) -> None:
    author, second = await desk.api(), await desk.api(staff(db, desk.tenant, READ, MANAGE))
    file = await desk.stored(PDF + (MALWARE if gone == "infected" else b""), scan=False)
    body = proposal(desk.tenant, key=DIVISOR, value={"v": "7"}, attachment_id=str(file))
    made = (await author.post(f"{RULES}/overrides", json=body, headers=key())).json()
    await desk.scan()
    if gone == "deleted":
        removed = await author.delete(f"{FILES}/{file}", headers=desk.seen(file) | key())
        assert removed.status_code == 204, removed.text
    refused = await second.post(f"{RULES}/overrides/{made['id']}/approve", headers=key())
    assert code(refused) == (409, "rules.override.not_allowed")
    assert refused.json()["params"] == {"reason": "basis_missing"}
    [kept] = rows(db, "SELECT status, approved_by FROM rules.param_override")
    assert kept == {"status": "pending", "approved_by": None}


async def test_seeing_a_document_is_not_enough_to_hold_it(db: Database, desk: Desk) -> None:
    """پیوند، فایل را نگه می‌دارد؛ عضوی که فقط آن را می‌بیند فایل دیگری را مبنای جایگزین نمی‌کند."""
    file = await desk.stored()
    made = await (await desk.api()).post(
        f"{RULES}/overrides", json=proposal(desk.tenant, attachment_id=str(file)), headers=key()
    )
    assert made.status_code == 201
    reader = await desk.api(staff(db, desk.tenant, READ, MANAGE, "core.attachment.read"))
    assert (await reader.get(f"{FILES}/{file}")).status_code == 200
    body = proposal(desk.tenant, key=DIVISOR, value={"v": "7"}, attachment_id=str(file))
    assert code(await reader.post(f"{RULES}/overrides", json=body, headers=key())) == (403, "core.auth.forbidden")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"key": "tax.vat.general_rate", "value": {"v": "5"}}, (409, "rules.override.not_allowed")),
        ({"company_id": None}, (409, "rules.override.not_allowed")),
        ({"key": "payroll.no.such"}, (422, "rules.parameter.unknown")),
        ({"value": {"v": "بسیار"}}, (422, "core.validation.failed")),
        ({"value": {"v": 7.33}}, (422, "core.validation.failed")),
        ({"value": {"v": "8", "note": "x"}}, (422, "core.validation.failed")),
        ({"value": {"v": "9" * 19}}, (422, "core.validation.failed")),
        ({"qualifier": "a"}, (422, "core.validation.failed")),
        ({"effective_to": "2026-03-21"}, (422, "core.validation.failed")),
        ({"key": DIVISOR, "value": {"v": "8"}}, (422, "rules.override.above_statutory_ceiling")),
        ({"basis_ref": " "}, (422, "core.validation.failed")),
        ({"company_id": str(uuid4())}, (422, "core.reference.not_found")),
    ],
)
async def test_refused_proposals(
    db: Database, sign: Sign, tenant_a: SeedTenant, changes: dict[str, Any], expected: tuple[int, str]
) -> None:
    api = await sign(tenant_a.owner)
    response = await api.post(f"{RULES}/overrides", json=proposal(tenant_a, **changes), headers=key())
    assert code(response) == expected
    assert rows(db, "SELECT 1 FROM rules.param_override") == []


@pytest.mark.parametrize(
    ("name", "value", "pointer"),
    [
        (WAGE, irr("9" * 18), None),
        (WAGE, irr("9" * 19), "/value/amount"),
        (WAGE, irr("5000000") | {"note": "x" * 100_000}, "/value"),
        (HOURS, {"v": "9" * 60_000}, "/value/v"),
        (HOURS, {"v": "9" * 200_000}, "/value/v"),
        (LEVELS, {"v": {"levels": ["x" * 15_000]}}, None),
        (LEVELS, {"v": {"levels": ["ی" * 9_000]}}, "/value"),  # بایت شمرده می‌شود، نه نویسه
        (LEVELS, {"v": {}, "note": 1}, "/value"),
    ],
)
async def test_a_value_has_a_size(
    db: Database, sign: Sign, tenant_a: SeedTenant, name: str, value: dict[str, Any], pointer: str | None
) -> None:
    """هر محاسبه و snapshot رونوشت جایگزین را نگه می‌دارد؛ مقدار بی‌اندازه پاسخ روشن می‌گیرد، نه خطای ۵۰۰."""
    api = await sign(tenant_a.owner)
    body = proposal(tenant_a, key=name, value=value, workshop_id=str(add_workshop(db, tenant_a)))
    response = await api.post(f"{RULES}/overrides", json=body, headers=key())
    if pointer is None:
        assert response.status_code == 201, response.text
        return
    assert code(response) == (422, "core.validation.failed")
    assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [(pointer, "rules.value.invalid")]
    assert len(response.content) < 2_000


async def test_only_one_of_two_approvals_wins(db: Database, sign: Sign, tenant_a: SeedTenant) -> None:
    author = await sign(tenant_a.owner)
    others = [await sign(add_member(db, tenant_a, f"m{n}")) for n in range(4)]
    body = proposal(tenant_a, key=DIVISOR, value={"v": "7"})
    made = (await author.post(f"{RULES}/overrides", json=body, headers=key())).json()
    answers = await race(4, lambda n: others[n].post(f"{RULES}/overrides/{made['id']}/approve", headers=key()))
    assert sorted(a.status_code for a in answers if isinstance(a, httpx.Response)) == [200, 409, 409, 409]
    assert len(rows(db, "SELECT 1 FROM core.audit_log WHERE action = 'rules.override.approved'")) == 1


async def test_a_package_that_raised_the_floor_stops_a_late_approval(
    db: Database, sign: Sign, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    author, second = await sign(tenant_a.owner), await sign(add_member(db, tenant_a, "second"))
    place = {"workshop_id": str(add_workshop(db, tenant_a)), "key": WAGE, "value": irr("1300000")}
    made = (await author.post(f"{RULES}/overrides", json=proposal(tenant_a, **place), headers=key())).json()
    assert made["status"] == "pending"
    raised = [rule(WAGE, irr("1500000")), rule(HOURS, "7.33"), rule(DIVISOR, "7.33")]
    assert (await publisher.apply(migrator, content(values=raised, seq=3))).active
    late = await second.post(f"{RULES}/overrides/{made['id']}/approve", headers=key())
    assert code(late) == (422, "rules.override.below_statutory_floor")


# ---------------------------------------------------------------- مجوز و دامنه


async def test_permissions(
    edge: EdgeUnderTest, sign: Sign, tenant_a: SeedTenant, allow_permissions: Callable[..., Any], installed: list[UUID]
) -> None:
    body = proposal(tenant_a)
    stale = await edge.client(tenant_a.owner, mfa_at=None)  # بی عامل دوم تازه
    refused = await stale.post(f"{RULES}/overrides", json=body, headers=key())
    assert code(refused) == (401, "core.auth.mfa_step_up_required")
    api = await sign(tenant_a.owner)
    allow_permissions({READ})
    assert code(await api.post(f"{RULES}/overrides", json=body, headers=key())) == (403, "core.auth.forbidden")
    for action, sent in (("approve", {}), ("revoke", {"json": {"reason": "x"}})):
        denied = await api.post(f"{RULES}/overrides/{uuid4()}/{action}", headers=key(), **sent)  # type: ignore[arg-type]
        assert code(denied) == (403, "core.auth.forbidden")
    allow_permissions(set())
    for path in (
        "packages", f"packages/{installed[0]}", f"packages/{installed[0]}/diff", "defs", f"params/{WAGE}",
        f"params/{WAGE}/values", f"values?key={WAGE}&on=2026-03-21", "overrides", f"snapshots/{uuid4()}",
    ):  # fmt: skip
        assert code(await api.get(f"{RULES}/{path}")) == (403, "core.auth.forbidden"), path


@pytest.mark.parametrize("action", ["create", "approve", "revoke"])
async def test_a_role_taken_while_the_request_waits_does_not_count(
    db: Database, desk: Desk, tenant_a: SeedTenant, action: str
) -> None:
    """مسیر HTTP مجوز را پیش از قفل ردیف می‌خواند. اگر در این میان نقش تأییدکننده گرفته شود، تأیید او پذیرفته نیست."""
    body = proposal(tenant_a, key=DIVISOR, value={"v": "7"})
    waiting = (await (await desk.api()).post(f"{RULES}/overrides", json=body, headers=key())).json()
    assert waiting["status"] == "pending"
    second = add_member(db, tenant_a, "second")
    role = new_role(db, tenant_a, READ, MANAGE)
    assignment = assign(db, tenant_a, membership_of(db, tenant_a, second.user_id), role)
    overrides, override_id = OverrideService(), UUID(waiting["id"])
    async with unit_of_work(ctx_for(second), TxMode.WRITE) as uow:
        await current_authorizer().require(uow, MANAGE, ScopeRef())  # کاری که hk_route می‌کند
        take_back(db, assignment)
        with raises_problem(ErrorCode.AUTH_FORBIDDEN):
            if action == "create":
                await overrides.create(uow, OverrideIn.model_validate(body | {"key": HOURS}))
            elif action == "approve":
                await overrides.approve(uow, override_id)
            else:
                await overrides.revoke(uow, override_id, "دلیل کافی برای لغو")
    assert [row["status"] for row in rows(db, "SELECT status FROM rules.param_override")] == ["pending"]


def second_company(db: Database, tenant: SeedTenant) -> UUID:
    with scoped(db, tenant.id) as conn:
        row = conn.execute(
            "INSERT INTO core.company (tenant_id, code, name, legal_name, base_currency)"
            " SELECT tenant_id, 'second', 'شرکت دوم', legal_name, base_currency FROM core.company WHERE id = %s"
            " RETURNING id",
            (tenant.company_id,),
        ).fetchone()
    assert row is not None
    found: UUID = row["id"]
    return found


async def test_a_member_of_one_company_sees_that_company(
    db: Database, edge: EdgeUnderTest, tenant_a: SeedTenant, tenant_b: SeedTenant, real_authorizer: None,
    installed: list[UUID],
) -> None:  # fmt: skip
    """نقش واقعی محدود به یک شرکت: جایگزین، مقدار مؤثر و سند شرکت دیگر دیده نمی‌شود؛ خود قانون برای همه یکی است."""
    owner, other = await edge.client(tenant_a.owner), str(second_company(db, tenant_a))
    mine = (await owner.post(f"{RULES}/overrides", json=proposal(tenant_a), headers=key())).json()
    theirs = (await owner.post(f"{RULES}/overrides", json=proposal(tenant_a, company_id=other), headers=key())).json()
    assert {o["id"] for o in (await owner.get(f"{RULES}/overrides")).json()["data"]} == {mine["id"], theirs["id"]}
    assert (await (await edge.client(tenant_b.owner)).get(f"{RULES}/overrides")).json()["data"] == []
    clerk = await edge.client(staff(db, tenant_a, READ, MANAGE, company=[tenant_a.company_id]))
    assert [o["id"] for o in (await clerk.get(f"{RULES}/overrides")).json()["data"]] == [mine["id"]]
    ask = {"key": HOURS, "on": "2026-05-01"}
    assert (await clerk.get(f"{RULES}/values", params=ask | {"company_id": mine["company_id"]})).json()["value"] == {
        "v": "8"
    }
    assert code(await clerk.get(f"{RULES}/values", params=ask | {"company_id": other})) == (403, "core.auth.forbidden")
    assert (await clerk.get(f"{RULES}/values", params=ask)).json()["value"] == {"v": "7.33"}
    for path in ("packages", f"packages/{installed[1]}", "defs", f"params/{WAGE}", f"params/{WAGE}/values"):
        assert (await clerk.get(f"{RULES}/{path}")).status_code == 200, path
    away = f"{RULES}/overrides/{theirs['id']}/revoke"
    assert (await clerk.post(away, json={"reason": "شرکت من نیست ولی"}, headers=key())).status_code in {403, 404}
    elsewhere = await clerk.post(f"{RULES}/overrides", json=proposal(tenant_a, company_id=other), headers=key())
    assert code(elsewhere) == (403, "core.auth.forbidden")


@pytest.mark.inv("INV-RUL-13")
async def test_the_rules_behind_a_calculation(
    db: Database, edge: EdgeUnderTest, tenant_a: SeedTenant, tenant_b: SeedTenant, real_authorizer: None
) -> None:
    with scoped(db, tenant_a.id) as conn:
        row = conn.execute(
            "INSERT INTO rules.calc_snapshot (tenant_id, company_id, calculator, engine_version, as_of_from, as_of_to,"
            " package_ids, value_ids, content, min_confidence)"
            " SELECT %s, %s, 'payroll.run_calc', %s, '2026-04-01', '2026-04-30', ARRAY[package_id], ARRAY[id],"
            "        '{}', 'high' FROM rules.param_value v WHERE key = %s AND EXISTS"
            "        (SELECT 1 FROM rules.package p WHERE p.id = v.package_id AND p.status = 'active') RETURNING id",
            (tenant_a.id, tenant_a.company_id, __version__, HOURS),
        ).fetchone()
    assert row is not None
    path = f"{RULES}/snapshots/{row['id']}"
    found = (await (await edge.client(tenant_a.owner)).get(path)).json()
    assert found["content"] == {HOURS: {"_": {"v": "7.33"}}}
    hidden = (404, "core.resource.not_found")
    assert code(await (await edge.client(tenant_b.owner)).get(path)) == hidden
    near = await edge.client(staff(db, tenant_a, READ, company=[tenant_a.company_id]))
    assert (await near.get(path)).json()["id"] == found["id"]
    away = await edge.client(staff(db, tenant_a, READ, company=[second_company(db, tenant_a)]))
    assert code(await away.get(path)) == hidden
