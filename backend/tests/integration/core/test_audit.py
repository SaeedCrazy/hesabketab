"""نوشتن، دیدن، راستی‌آزمایی و خروجی ممیزی روی پایگاه دادهٔ واقعی (INV-AUD-01، 02، 03، 05)."""

from __future__ import annotations

import hashlib
import json
import random  # noqa: TID251 — ترتیب تکرارپذیر آزمون، نه راز
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from psycopg import errors
from sqlalchemy import text
from tests.support.audit import act, read_chain, sql_problems, tamper
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import rows
from tests.support.scopes import allow_scopes
from tests.support.tenants import SeedTenant, add_member, ctx_for, open_support_session, set_status
from typer.testing import CliRunner

from hesabketab.cli import app as cli
from hesabketab.core.api import audit as audit_api
from hesabketab.core.api.audit import AuditService, ChainProblem, verify_file
from hesabketab.kernel.context import Principal, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time import SystemClock

pytestmark = pytest.mark.db
TEHRAN = ZoneInfo("Asia/Tehran")
LOG = "/api/v1/core/audit-log"
ALL = {"core.audit.read", "core.audit.verify", "core.audit.export", "core.job.read"}
Allow = Callable[..., Any]


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions(ALL)
    return await edge.client(tenant_a.owner)


def code_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def actions(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [entry["action"] for entry in response.json()["data"]]


# ---------------------------------------------------------------- پایگاه داده


@pytest.mark.inv("INV-AUD-01")
async def test_an_audit_row_is_only_ever_added(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    await act(tenant_a, "core.test.once")
    statements = (
        "UPDATE core.audit_log SET reason = 'دیگر' WHERE tenant_id = %s",
        "DELETE FROM core.audit_log WHERE tenant_id = %s",
    )
    for statement in statements:
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement, (tenant_a.id,))
        with db.admin() as conn, pytest.raises(errors.RaiseException, match="HK_IMMUTABLE"):
            conn.execute(statement, (tenant_a.id,))  # مالک پایگاه داده هم بی خاموش کردن تریگر نمی‌تواند
    for role in ("hk_app", "hk_dispatcher"):
        with db.connect(role) as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute("TRUNCATE core.audit_log CASCADE")


@pytest.mark.inv("INV-AUD-02")
async def test_audit_chain_concurrent_writers(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """۸ نویسنده، هرکدام ۴۰ تراکنش ۱ تا ۳ ردیفی در دو مستأجر؛ یک‌پنجم تراکنش‌ها برمی‌گردند."""
    before = {
        t.id: len(rows(db, "SELECT 1 FROM core.audit_log WHERE tenant_id = %s", t.id)) for t in (tenant_a, tenant_b)
    }
    written: dict[UUID, int] = {tenant_a.id: 0, tenant_b.id: 0}

    class Refused(Exception):  # noqa: N818
        pass

    async def writer(index: int) -> None:
        rng = random.Random(index)  # noqa: S311
        tenant = (tenant_a, tenant_b)[index % 4 == 3]
        for _ in range(40):
            size, rolled_back = rng.randint(1, 3), rng.random() < 0.2
            try:
                async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
                    for n in range(size):
                        uow.record_audit(AuditEntry(action="core.test.race", details={"w": index, "n": n}))
                    if rolled_back:
                        raise Refused
                written[tenant.id] += size
            except Refused:
                pass

    assert failures(await race(8, writer)) == []
    for tenant in (tenant_a, tenant_b):
        with db.admin() as conn:
            chain = read_chain(conn, tenant.id)
            assert [r.seq for r in chain.rows] == list(range(1, before[tenant.id] + written[tenant.id] + 1))
            assert chain.problems() == sql_problems(conn, tenant.id) == []


@pytest.mark.inv("INV-AUD-02")
async def test_two_transactions_of_one_tenant_wait_for_each_other(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """دومی تا پایان اولی منتظر است و اگر اولی برگردد همان شماره را می‌گیرد؛ حلقه از روی تراکنش برگشته رد نمی‌شود."""
    insert = "INSERT INTO core.audit_log (tenant_id, actor_kind, action) VALUES (%s, 'system', %s)"
    with db.connect() as first, db.connect() as second:
        for conn in (first, second):
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        first.execute(insert, (tenant_a.id, "core.test.first"))
        second.execute("SET LOCAL lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):
            second.execute(insert, (tenant_a.id, "core.test.second"))
        first.rollback()
        second.rollback()
        second.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        second.execute(insert, (tenant_a.id, "core.test.second"))
    with db.admin() as conn:
        chain = read_chain(conn, tenant_a.id)
    assert (chain.rows[-1].action, chain.problems()) == ("core.test.second", [])


@pytest.mark.inv("INV-AUD-03")
def test_the_application_cannot_choose_the_seal(db: Database, tenant_a: SeedTenant) -> None:
    write(db, tenant_a, "core.test.a")
    lie = b"\x01" * 32
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        found = conn.execute(
            "INSERT INTO core.audit_log (tenant_id, actor_kind, action, details, seq, recorded_at, details_sha256,"
            " prev_hash, row_hash) VALUES (%s, 'system', 'core.test.forged', '{ \"a\": 1 }', 1, '2020-01-01',"
            " %s, %s, %s) RETURNING seq, recorded_at, details_sha256, prev_hash, row_hash",
            (tenant_a.id, lie, lie, lie),
        ).fetchone()
        assert found is not None
        seq, recorded_at, details_hash, prev_hash, row_hash = found
    assert isinstance(seq, int)
    assert isinstance(recorded_at, datetime)
    assert seq > 1
    assert abs(recorded_at - SystemClock().now()) < timedelta(minutes=5)
    assert details_hash == hashlib.sha256(b'{ "a": 1 }').digest()  # متن ذخیره‌شده، نه JSON بازنویسی‌شده
    assert lie not in (prev_hash, row_hash)
    with db.admin() as conn:
        assert read_chain(conn, tenant_a.id).problems() == []
    for statement in (
        "UPDATE core.audit_chain_head SET last_seq = 0",
        "DELETE FROM core.audit_chain_head",
        "INSERT INTO core.audit_chain_head (tenant_id, chain_no, last_seq, last_hash)"
        " VALUES (core.current_tenant_id(), 1, 0, sha256('x'))",
    ):
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement)


@pytest.mark.inv("INV-AUD-05")
def test_a_row_belongs_to_the_tenant_of_the_context(db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant) -> None:
    insert = "INSERT INTO core.audit_log (tenant_id, actor_kind, action, details, act_staff_id) VALUES (%s, 'system', 'a.b', %s, %s)"  # noqa: E501
    refused: list[tuple[UUID, str, UUID | None, type[psycopg.Error]]] = [
        (tenant_b.id, "{}", None, errors.DatabaseError),
        (tenant_a.id, "[]", None, errors.CheckViolation),
        (tenant_a.id, "رویداد", None, errors.CheckViolation),
        (tenant_a.id, "{}", uuid4(), errors.CheckViolation),  # کارمند پلتفرم بی جلسهٔ پشتیبانی
    ]
    for tenant_id, details, staff, error in refused:
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            with pytest.raises(error):
                conn.execute(insert, (tenant_id, details, staff))
    with db.connect("hk_app") as conn, pytest.raises(psycopg.DatabaseError):  # بی مستأجر
        conn.execute(insert, (tenant_a.id, "{}", None))


@pytest.mark.inv("INV-AUD-05")
async def test_support_staff_and_the_assistant_are_named_next_to_the_user(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    session = open_support_session(db, tenant_a, "read_write")
    device, key = uuid4(), uuid4()
    contexts = [
        ctx_for(tenant_a.owner, impersonation=session),
        ctx_for(tenant_a.owner, actor_via="assistant"),
        ctx_for(tenant_a.owner, principal=Principal(kind="service", user_id=tenant_a.owner.user_id, api_key_id=key)),
        ctx_for(tenant_a.owner, principal=Principal(kind="device", user_id=None, device_id=device), ip="10.0.0.1"),
    ]
    for number, context in enumerate(contexts):
        async with unit_of_work(context, TxMode.WRITE) as uow:
            uow.record_audit(AuditEntry(action=f"core.test.actor{number}"))
    sql = (
        "SELECT actor_kind, actor_user_id, act_staff_id, impersonation_session_id, api_key_id, device_id,"
        " host(ip) AS ip FROM core.audit_log WHERE tenant_id = %s AND action LIKE 'core.test.actor%%' ORDER BY seq"
    )
    owner = tenant_a.owner.user_id
    assert [tuple(row.values()) for row in rows(db, sql, tenant_a.id)] == [
        ("platform_staff", owner, session.staff_id, session.session_id, None, None, None),
        ("assistant", owner, None, None, None, None, None),
        ("service", owner, None, None, key, None, None),
        ("device", None, None, None, None, device, "10.0.0.1"),
    ]


# ---------------------------------------------------------------- دیدن


async def test_the_list_filters_sorts_and_shows_details(
    api: httpx.AsyncClient, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    resource = uuid4()
    await act(tenant_a, "core.test.first", resource_type="core.thing", resource_id=resource)
    await act(tenant_a, "core.test.second", details={"مبلغ": "12.50", "rate": 3}, reason="اصلاح")
    assert actions(await api.get(LOG, params={"limit": 2})) == ["core.test.second", "core.test.first"]
    found = await api.get(LOG, params={"resource_type": "core.thing", "resource_id": str(resource)})
    assert actions(found) == ["core.test.first"]
    [entry] = found.json()["data"]
    assert "details" not in entry
    assert entry["actor_user_id"] == str(tenant_a.owner.user_id)
    assert entry["occurred_at"].endswith("Z")
    [second] = (await api.get(LOG, params={"action": "core.test.second"})).json()["data"]
    detail = (await api.get(f"{LOG}/{second['id']}")).json()
    assert (detail["details"], detail["reason"]) == ({"rate": 3, "مبلغ": "12.50"}, "اصلاح")
    assert len(detail["row_hash"]) == len(detail["prev_hash"]) == 64
    seqs = [e["seq"] for e in (await api.get(LOG, params={"sort": "seq", "limit": 200})).json()["data"]]
    assert seqs == list(range(1, len(seqs) + 1))
    assert code_of(await api.get(LOG, params={"outcome": "maybe"}))[0] == 422
    assert code_of(await api.get(LOG, params={"details": "x"}))[0] == 400


async def test_a_decimal_in_old_details_reaches_the_browser_as_text(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute(
            "INSERT INTO core.audit_log (tenant_id, actor_kind, action, details)"
            " VALUES (%s, 'system', 'core.test.sql', '{\"amount\": 12345678901234567.89}')",
            (tenant_a.id,),
        )
    [entry] = (await api.get(LOG, params={"action": "core.test.sql"})).json()["data"]
    assert (await api.get(f"{LOG}/{entry['id']}")).json()["details"] == {"amount": "12345678901234567.89"}


async def test_reading_stays_inside_the_scope_of_the_user(
    edge: EdgeUnderTest, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant, allow_permissions: Allow
) -> None:
    other_branch = uuid4()
    await act(tenant_a, "core.test.none")
    await act(tenant_a, "core.test.company", company_id=tenant_a.company_id)
    await act(tenant_a, "core.test.branch", company_id=tenant_a.company_id, branch_id=other_branch)
    await act(tenant_a, "core.test.elsewhere", company_id=uuid4())
    await act(tenant_b, "core.test.foreign")
    allow_permissions({"core.audit.read"})
    everything = (await (await edge.client(tenant_a.owner)).get(LOG, params={"limit": 200})).json()["data"]
    ids = {e["action"]: e["id"] for e in everything}
    assert "core.test.foreign" not in ids
    foreign = (await (await edge.client(tenant_b.owner)).get(LOG, params={"action": "core.test.foreign"})).json()
    clerk = await edge.client(tenant_a.owner)
    not_found = (404, "core.resource.not_found")
    assert code_of(await clerk.get(f"{LOG}/{foreign['data'][0]['id']}")) == not_found
    allow_permissions({"core.audit.read"}, scopes={"company_id": [tenant_a.company_id]})
    seen = await clerk.get(LOG, params={"sort": "seq", "limit": 200})
    assert [a for a in actions(seen) if a.startswith("core.test.")] == ["core.test.company", "core.test.branch"]
    assert (await clerk.get(f"{LOG}/{ids['core.test.branch']}")).status_code == 200
    for hidden in ("core.test.none", "core.test.elsewhere"):
        assert code_of(await clerk.get(f"{LOG}/{ids[hidden]}")) == not_found
    allow_permissions({"core.audit.read"}, scopes={"branch_id": [other_branch]})
    assert actions(await clerk.get(LOG, params={"limit": 200})) == ["core.test.branch"]


async def test_every_audit_route_needs_its_permission(
    edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions({"core.company.read"})
    api = await edge.client(tenant_a.owner)
    for response in (
        await api.get(LOG),
        await api.get(f"{LOG}/{uuid4()}"),
        await api.post("/api/v1/core/audit/verify", json={}),
        await api.get("/api/v1/core/audit/checkpoints"),
        await api.post("/api/v1/core/audit/exports", json={}),
    ):
        assert code_of(response) == (403, "core.auth.forbidden")
    anonymous = await edge.anonymous(tenant_a.ref)
    assert (await anonymous.get(LOG)).status_code == 401


async def test_what_happened_outside_business_hours(
    api: httpx.AsyncClient, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """پیش‌فرض ۸ تا ۲۰ به وقت تهران و جمعه تعطیل؛ شعبه قاعدهٔ خودش را دارد و بر شرکت و مستأجر مقدم است."""
    moments = {  # همه UTC؛ تهران ۳:۳۰ جلوتر است
        "core.hours.open": datetime(2026, 11, 22, 4, 30, tzinfo=UTC),  # یکشنبه ۰۸:۰۰
        "core.hours.before": datetime(2026, 11, 22, 4, 29, 59, tzinfo=UTC),
        "core.hours.closing": datetime(2026, 11, 22, 16, 30, tzinfo=UTC),  # ۲۰:۰۰
        "core.hours.friday": datetime(2026, 11, 20, 8, 30, tzinfo=UTC),
        "core.hours.thursday_late": datetime(2026, 11, 19, 20, 30, tzinfo=UTC),  # جمعه ۰۰:۰۰ تهران
    }
    for action, moment in moments.items():
        await act(tenant_a, action, occurred_at=moment)
    night = {"company_id": tenant_a.company_id, "branch_id": tenant_a.branch_id}
    await act(tenant_a, "core.night.open", occurred_at=datetime(2026, 11, 20, 22, 0, tzinfo=UTC), **night)  # ۰۱:۳۰ شنبه
    await act(tenant_a, "core.night.closed", occurred_at=datetime(2026, 11, 22, 8, 30, tzinfo=UTC), **night)

    async def outside() -> set[str]:
        found = actions(await api.get(LOG, params={"outside_business_hours": "true", "limit": 200}))
        inside = actions(await api.get(LOG, params={"outside_business_hours": "false", "limit": 200}))
        assert set(found) | set(inside) >= {*moments, "core.night.open", "core.night.closed"}
        assert not set(found) & set(inside) & set(moments)
        return {a for a in found if ".hours." in a or ".night." in a}

    usual = {"core.hours.before", "core.hours.closing", "core.hours.friday", "core.hours.thursday_late"}
    assert await outside() == usual | {"core.night.open"}
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute(
            "INSERT INTO core.setting_value (tenant_id, setting_key, level, company_id, branch_id, value) VALUES"
            " (%s, 'core.audit.business_hours', 'branch', %s, %s,"
            ' \'{"start":"18:00","end":"02:00","weekend":[]}\')',
            (tenant_a.id, tenant_a.company_id, tenant_a.branch_id),
        )
    assert await outside() == usual | {"core.night.closed"}


async def test_a_night_shift_belongs_to_the_day_it_started(
    api: httpx.AsyncClient, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """کافه‌ای از ۱۸:۰۰ تا ۰۲:۰۰ باز است و جمعه تعطیل: ۰۱:۰۰ جمعه دنبالهٔ پنجشنبه است و ۰۱:۰۰ شنبه دنبالهٔ جمعه."""
    moments = {  # روز و ساعت تهران
        "core.shift.in_thu_2300": (19, 23, 0),
        "core.shift.in_fri_0000": (20, 0, 0),
        "core.shift.in_fri_0100": (20, 1, 0),
        "core.shift.out_fri_0200": (20, 2, 0),
        "core.shift.out_fri_1800": (20, 18, 0),
        "core.shift.out_sat_0100": (21, 1, 0),
        "core.shift.out_sat_1759": (21, 17, 59),
        "core.shift.in_sat_1800": (21, 18, 0),
        "core.shift.in_sun_0159": (22, 1, 59),
    }
    for action, (day, hour, minute) in moments.items():
        await act(tenant_a, action, occurred_at=datetime(2026, 11, day, hour, minute, tzinfo=TEHRAN))
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute(
            "INSERT INTO core.setting_value (tenant_id, setting_key, level, value) VALUES"
            ' (%s, \'core.audit.business_hours\', \'tenant\', \'{"start":"18:00","end":"02:00","weekend":[5]}\')',
            (tenant_a.id,),
        )
    for outside in ("true", "false"):
        found = actions(await api.get(LOG, params={"outside_business_hours": outside, "limit": 200}))
        wanted = {a for a in moments if (".out_" in a) is (outside == "true")}
        assert {a for a in found if a.startswith("core.shift.")} == wanted, outside


@pytest.mark.inv("INV-API-08")
async def test_a_page_mark_belongs_to_one_answer_about_business_hours(
    api: httpx.AsyncClient, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """اگر کاربر میان دو صفحه این گزینه را عوض کند، ردیف‌ها بی‌صدا جا نمی‌افتند."""
    closed, opened = datetime(2026, 11, 20, 9, 0, tzinfo=TEHRAN), datetime(2026, 11, 22, 9, 0, tzinfo=TEHRAN)
    for n in range(4):
        await act(tenant_a, "core.mark.out", occurred_at=closed + timedelta(minutes=n))
        await act(tenant_a, "core.mark.in", occurred_at=opened + timedelta(minutes=n))
    query = {"outside_business_hours": "true", "action": "core.mark.out"}
    cursor = (await api.get(LOG, params=query | {"limit": 1})).json()["page"]["next_cursor"]
    for size in ({"limit": "2"}, {"limit": "200", "include_total": "true"}):  # اندازهٔ صفحه آزاد است
        assert set(actions(await api.get(LOG, params=query | size | {"cursor": cursor}))) == {"core.mark.out"}
    for changed in (query | {"outside_business_hours": "false"}, {"action": "core.mark.out"}, query | {"action": "x"}):
        answer = await api.get(LOG, params=changed | {"cursor": cursor})
        assert code_of(answer) == (400, "core.pagination.cursor_mismatch"), changed


# ---------------------------------------------------------------- راستی‌آزمایی و خروجی


async def test_verify_reports_every_problem_but_lists_only_the_first(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act(tenant_a, *(["core.test.row"] * 6))
    monkeypatch.setattr(audit_api, "MAX_PROBLEMS", 2)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert (await AuditService().verify(uow)).ok
    with db.admin() as conn:
        last = read_chain(conn, tenant_a.id).head.last_seq
        tamper(conn, "UPDATE core.audit_log SET reason = 'x' WHERE tenant_id = %s AND seq > %s", tenant_a.id, last - 5)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        report = await AuditService().verify(uow)
        assert (report.ok, report.problem_count) == (False, 5)
        assert [(p.seq, p.problem) for p in report.problems] == [
            (last - 4, "row_hash_mismatch"),
            (last - 3, "row_hash_mismatch"),
        ]
        assert (await AuditService().verify(uow, from_seq=1, to_seq=last - 5)).ok


async def test_an_export_can_be_checked_without_this_system(
    api: httpx.AsyncClient, db_router: DbRouter, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act(tenant_a, *(["core.test.row"] * 5), reason="ثبت 😀")
    response = await api.post("/api/v1/core/audit/exports", json={})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert "attachment" in response.headers["content-disposition"]
    lines = response.content.splitlines()
    verdict = verify_file(lines)
    assert (verdict.problems, verdict.tenant_id, verdict.from_seq) == ((), tenant_a.id, 1)
    # خود گیرنده با sha256 همان hash را می‌سازد
    row = json.loads(lines[2])
    assert hashlib.sha256(bytes.fromhex(row["prev_hash"]) + row["canonical"].encode()).hexdigest() == row["row_hash"]
    [logged] = (await api.get(LOG, params={"action": "core.audit.export"})).json()["data"]
    assert logged["resource_type"] == "core.audit_log"

    monkeypatch.setattr(audit_api, "MAX_EXPORT_ROWS", 3)
    first = (await api.post("/api/v1/core/audit/exports", json={})).content.splitlines()
    footer = json.loads(first[-1])
    assert (footer["more"], footer["to_seq"], footer["rows"], footer["head"]) == (True, 3, 3, None)
    second = (await api.post("/api/v1/core/audit/exports", json={"from_seq": 4, "to_seq": 5})).content.splitlines()
    assert json.loads(second[-1])["more"] is False
    assert verify_file(first).problems == verify_file(second).problems == ()


async def test_an_export_starts_at_a_row_that_can_be_linked(
    api: httpx.AsyncClient, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """فایلی که پس از پایان زنجیره آغاز شود پیوند ندارد و گیرنده آن را «دست‌خورده» می‌خواند."""
    await act(tenant_a, *(["core.test.row"] * 5))

    async def export(**asked: int) -> httpx.Response:
        return await api.post("/api/v1/core/audit/exports", json=asked)

    def refused(response: httpx.Response) -> tuple[str, str]:
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "core.audit.range_invalid"
        [error] = response.json()["errors"]
        return error["pointer"], error["code"]

    async def newest() -> int:
        seq: int = (await api.get(LOG, params={"sort": "-seq", "limit": 1})).json()["data"][0]["seq"]
        return seq

    wrong = "core.audit.range_invalid"
    assert refused(await export(from_seq=4, to_seq=3)) == ("/to_seq", wrong)
    head = await newest()
    for from_seq in (head + 2, head + 50, 10**15):
        assert refused(await export(from_seq=from_seq)) == ("/from_seq", wrong)
    assert await newest() == head  # خروجی ردشده ردیف ممیزی هم ندارد
    after = await export(from_seq=head + 1)  # هنوز ردیفی نیست ولی پیوند هست
    assert (after.status_code, verify_file(after.content.splitlines()).problems) == (200, ())
    last = await export(from_seq=await newest())
    assert (last.status_code, verify_file(last.content.splitlines()).problems) == (200, ())


async def test_an_export_needs_the_right_to_read_every_company(
    api: httpx.AsyncClient, db_router: DbRouter, tenant_a: SeedTenant, allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """خروجی همهٔ زنجیره است: مدیر یک شرکت نباید با آن حقوق شرکت دیگر را بخواند."""
    await act(tenant_a, "core.test.mine", company_id=tenant_a.company_id)
    await act(tenant_a, "core.test.other_company", company_id=uuid4(), details={"salary": "900000000"})
    read, export = "core.audit.read", "core.audit.export"
    for grants in (
        {read: tenant_a.company_id, export: None},
        {read: None, export: tenant_a.company_id},
        {export: None},
    ):
        allow_scopes(allow_permissions, monkeypatch, grants)
        denied = await api.post("/api/v1/core/audit/exports", json={})
        assert code_of(denied) == (403, "core.auth.forbidden"), grants
        assert "900000000" not in denied.text
    allow_scopes(allow_permissions, monkeypatch, {read: None, export: None})
    assert "900000000" in (await api.post("/api/v1/core/audit/exports", json={})).text


async def test_an_export_of_a_damaged_chain_shows_the_damage(
    api: httpx.AsyncClient, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await act(tenant_a, *(["core.test.row"] * 4))
    with db.admin() as conn:
        head = read_chain(conn, tenant_a.id).head.last_seq
        tamper(conn, "DELETE FROM core.audit_log WHERE tenant_id = %s AND seq = %s", tenant_a.id, head)
    response = await api.post("/api/v1/core/audit/exports", json={})
    # خود ثبت خروجی یک ردیف تازه پس از جای خالی می‌سازد، ولی فایل پیش از آن خوانده شده است
    assert [(p.seq, p.problem) for p in verify_file(response.content.splitlines()).problems] == [
        (head, "head_mismatch")
    ]
    late = await api.post("/api/v1/core/audit/exports", json={"from_seq": head + 1})
    assert verify_file(late.content.splitlines()).problems == (ChainProblem(head, "missing_predecessor"),)


# ---------------------------------------------------------------- hk verify audit


@pytest.fixture
def hk(monkeypatch: pytest.MonkeyPatch, app_settings: Settings) -> Callable[..., Any]:
    """با همان متغیرهایی که راهنمای نصب می‌گوید؛ نقش فرایند (`HK_ROLE`) جزو آن‌ها نیست."""
    assert app_settings.db is not None
    monkeypatch.setenv("HK_DEPLOYMENT", app_settings.deployment)
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_APP_DSN")
    monkeypatch.setenv("HK_DB__URL_DISPATCHER", "env://HK_T_DISPATCHER_DSN")
    return lambda *argv: CliRunner().invoke(cli, ["verify", "audit", *map(str, argv)])


def write(db: Database, tenant: SeedTenant, *names: str) -> None:
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))
        for name in names:
            conn.execute(
                "INSERT INTO core.audit_log (tenant_id, actor_kind, action) VALUES (%s, 'system', %s)",
                (tenant.id, name),
            )


@pytest.mark.fresh_db
def test_the_command_checks_every_tenant_without_the_sql_functions(
    hk: Callable[..., Any], db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    write(db, tenant_a, "core.test.a", "core.test.b")
    set_status(db, tenant_b, TenantStatus.SUSPENDED)
    with db.admin() as conn:  # یک تابع SQL دست‌کاری‌شده که همیشه «سالم» می‌گوید نباید چیزی را پنهان کند
        conn.execute(
            "CREATE OR REPLACE FUNCTION core.audit_verify(p_chain_no smallint DEFAULT 0, p_from_seq bigint DEFAULT 1,"
            " p_to_seq bigint DEFAULT NULL) RETURNS TABLE (seq bigint, problem text) LANGUAGE sql STABLE"
            " AS $$ SELECT 0::bigint, ''::text WHERE false $$"
        )
    result = hk("--all-tenants")
    assert result.exit_code == 0, result.output
    assert f"tenant {tenant_a.id}: ok, rows" in result.output
    assert f"tenant {tenant_b.id}: ok, rows" in result.output
    with db.admin() as conn:
        head = read_chain(conn, tenant_a.id).head.last_seq
        tamper(conn, "UPDATE core.audit_log SET occurred_at = 'infinity' WHERE tenant_id = %s AND seq = 1", tenant_a.id)
        tamper(conn, "UPDATE core.audit_log SET reason = 'x' WHERE tenant_id = %s AND seq = %s", tenant_a.id, head)
    result = hk("--tenant", tenant_a.id)
    assert result.exit_code == 1
    assert "BROKEN (2 problems)" in result.output
    assert "seq 1: row_hash_mismatch" in result.output
    assert hk("--tenant", tenant_b.id).exit_code == 0
    assert hk("--all-tenants").exit_code == 1


@pytest.mark.fresh_db
def test_a_tenant_that_cannot_be_read_does_not_hide_the_others(
    hk: Callable[..., Any],
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(db, tenant_a, "core.test.a")
    write(db, tenant_b, "core.test.b")
    real = audit_api.verify_stored

    async def verify(uow: UnitOfWork) -> Any:
        if uow.tenant_id == first:
            await uow.session.execute(text("SELECT 1 / 0"))
        return await real(uow)

    monkeypatch.setattr(audit_api, "verify_stored", verify)
    for first, second in ((tenant_a.id, tenant_b.id), (tenant_b.id, tenant_a.id)):
        result = hk("--all-tenants")
        assert result.exit_code == 1, result.output
        assert f"tenant {first}: NOT VERIFIED: " in result.output
        assert f"tenant {second}: ok, rows" in result.output


def test_sql_and_python_read_an_impossible_time_the_same_way(db: Database, tenant_a: SeedTenant) -> None:
    write(db, tenant_a, "core.test.a")
    with closing(db.admin()) as conn:
        tamper(
            conn, "UPDATE core.audit_log SET recorded_at = '-infinity' WHERE tenant_id = %s AND seq = 1", tenant_a.id
        )
        assert ChainProblem(1, "row_hash_mismatch") in sql_problems(conn, tenant_a.id)
        conn.rollback()


async def test_the_command_checks_a_file_without_a_database(
    api: httpx.AsyncClient,
    hk: Callable[..., Any],
    db_router: DbRouter,
    tenant_a: SeedTenant,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await act(tenant_a, "core.test.row")

    def refuse() -> Settings:
        raise AssertionError("no settings are needed for a file")

    monkeypatch.setattr("hesabketab.cli.audit.load_settings", refuse)
    file = tmp_path / "audit.ndjson"
    content = (await api.post("/api/v1/core/audit/exports", json={})).content
    file.write_bytes(content)
    assert hk("--file", file).exit_code == 0
    file.write_bytes(content.replace(b'"outcome":"success"', b'"outcome":"failed"', 1))
    broken = hk("--file", file)
    assert broken.exit_code == 1
    assert "row_hash_mismatch" in broken.output
    file.write_bytes(b"\n".join(content.splitlines()[:-1]))
    assert hk("--file", file).exit_code == 2  # فایل ناقص: سطر پایانی ندارد
    assert hk("--file", tmp_path / "missing").exit_code == 2


def test_the_command_refuses_unclear_arguments(hk: Callable[..., Any], tenant_a: SeedTenant) -> None:
    assert hk().exit_code == 2
    assert hk("--all-tenants", "--tenant", tenant_a.id).exit_code == 2
    unknown = hk("--tenant", uuid4())
    assert (unknown.exit_code, "unknown tenant" in unknown.output) == (2, True)


async def test_the_member_of_another_tenant_never_reaches_the_chain(
    edge: EdgeUnderTest, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant,
    allow_permissions: Allow,
) -> None:  # fmt: skip
    allow_permissions(ALL)
    clerk = add_member(db, tenant_b, "کاربر")
    await act(tenant_a, "core.test.secret")
    exported = await (await edge.client(clerk)).post("/api/v1/core/audit/exports", json={})
    assert b"core.test.secret" not in exported.content
    assert verify_file(exported.content.splitlines()).tenant_id == tenant_b.id
