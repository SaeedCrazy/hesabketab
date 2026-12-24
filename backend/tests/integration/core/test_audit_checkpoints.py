"""checkpoint و راستی‌آزمایی پس‌زمینه (INV-AUD-06): روزانه بازنویسی زنجیره را می‌بیند و هفتگی هر دست‌کاری پوشیده را."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
from psycopg import errors
from structlog.testing import capture_logs
from tests.support.audit import act, read_chain, sql_problems, tamper
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import Bench, bench, job_row, rows
from tests.support.tenants import SeedTenant, ctx_for, set_status

from hesabketab.core.api.audit import AuditService
from hesabketab.core.domain.audit import AuditRow, row_hash
from hesabketab.core.jobs.audit import AUDIT_VERIFY, ensure_audit_schedules
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
VERIFY, CHECKPOINTS = "/api/v1/core/audit/verify", "/api/v1/core/audit/checkpoints"
Allow = Callable[..., Any]


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions({"core.audit.read", "core.audit.verify", "core.job.read"})
    return await edge.client(tenant_a.owner)


@pytest.fixture
def b(db: Database, db_router: DbRouter) -> Bench:
    return bench(db, db_router, AUDIT_VERIFY)


async def checkpoint(tenant: SeedTenant, *, full: bool = False) -> tuple[str, int, int, list[tuple[int, str]]] | None:
    """(نتیجه، از، تا، ناهمخوانی‌ها)"""
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        made = await AuditService().create_checkpoint(uow, full=full)
    if made is None:
        return None
    return made.result, made.verified_from_seq, made.seq, [(p.seq, p.problem) for p in made.problems]


def events(db: Database, tenant: SeedTenant) -> list[tuple[str, dict[str, Any]]]:
    sql = "SELECT event_type, payload FROM core.outbox_event WHERE tenant_id = %s AND event_type LIKE 'core.audit.%%' ORDER BY id"  # noqa: E501
    return [(r["event_type"], r["payload"]) for r in rows(db, sql, tenant.id)]


def rewrite_from(db: Database, tenant: SeedTenant, seq: int) -> None:
    """مهاجم با دسترسی کامل: یک ردیف را عوض و همهٔ hashهای پس از آن و سر زنجیره را درست می‌کند."""
    from dataclasses import replace

    with db.admin() as conn:
        chain = read_chain(conn, tenant.id)
        changed: list[AuditRow] = []
        previous = chain.rows[seq - 1].prev_hash
        for row in chain.rows[seq - 1 :]:
            whole = replace(row, prev_hash=previous, reason="بازنویسی" if row.seq == seq else row.reason)
            previous = row_hash(whole)
            changed.append(replace(whole, row_hash=previous))
        for row in changed:
            tamper(
                conn,
                "UPDATE core.audit_log SET reason = %s, prev_hash = %s, row_hash = %s"
                " WHERE tenant_id = %s AND seq = %s",
                row.reason, row.prev_hash, row.row_hash, tenant.id, row.seq,
            )  # fmt: skip
        tamper(conn, "UPDATE core.audit_chain_head SET last_hash = %s WHERE tenant_id = %s", previous, tenant.id)


@pytest.mark.inv("INV-AUD-06")
async def test_the_daily_check_sees_a_rewritten_chain_and_the_weekly_one_a_covered_change(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await act(tenant_a, *(["core.test.row"] * 6))
    assert await checkpoint(tenant_a) == ("ok", 1, 6, [])
    await act(tenant_a, *(["core.test.row"] * 2))
    assert await checkpoint(tenant_a) == ("ok", 7, 8, [])  # فقط ردیف‌های تازه

    with db.admin() as conn:  # ردیف پوشیده: روزانه از پس از آن آغاز می‌کند
        tamper(conn, "UPDATE core.audit_log SET reason = 'x' WHERE tenant_id = %s AND seq = 3", tenant_a.id)
    await act(tenant_a, "core.test.row")
    assert await checkpoint(tenant_a) == ("ok", 9, 9, [])
    assert await checkpoint(tenant_a, full=True) == ("broken", 1, 9, [(3, "row_hash_mismatch")])
    # checkpoint خراب آغاز بازهٔ روزانه را جلو نمی‌برد
    await act(tenant_a, "core.test.row")
    assert await checkpoint(tenant_a) == ("ok", 10, 10, [])

    rewrite_from(db, tenant_a, 3)  # حالا خود زنجیره درست است و فقط checkpointها دروغ را نشان می‌دهند
    await act(tenant_a, "core.test.row")
    found = await checkpoint(tenant_a)
    assert found is not None
    assert (found[0], found[3]) == ("broken", [(10, "checkpoint_mismatch")])


@pytest.mark.inv("INV-AUD-06")
def test_a_checkpoint_comes_only_from_its_function(db: Database, tenant_a: SeedTenant) -> None:
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        assert conn.execute("SELECT (core.audit_checkpoint_create()).id").fetchone() == (None,)  # هنوز ردی نیست
        conn.execute(
            "INSERT INTO core.audit_log (tenant_id, actor_kind, action) VALUES (%s, 'system', 'a.b')", (tenant_a.id,)
        )
        conn.execute("SELECT core.audit_checkpoint_create()")
    insert = (
        "INSERT INTO core.audit_checkpoint (tenant_id, chain_no, seq, row_hash, verified_from_seq, result)"
        " VALUES (%s, 0, 1, sha256('x'), 1, 'ok')"
    )
    for statement in (insert, "UPDATE core.audit_checkpoint SET result = 'ok'", "DELETE FROM core.audit_checkpoint"):
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement, (tenant_a.id,) if "%s" in statement else None)
    with db.admin() as conn, pytest.raises(errors.RaiseException, match="HK_AUDIT_CHECKPOINT"):
        conn.execute(insert, (tenant_a.id,))  # hash ساختگی حتی با نقش مالک پذیرفته نیست
    with db.admin() as conn:
        chain = read_chain(conn, tenant_a.id)
    assert chain.checkpoints == ((1, chain.rows[0].row_hash),)


@pytest.mark.inv("INV-AUD-06")
async def test_the_result_is_an_event_and_a_broken_chain_is_an_alarm(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await act(tenant_a, *(["core.test.row"] * 3))
    await checkpoint(tenant_a)
    with db.admin() as conn:
        last = read_chain(conn, tenant_a.id).rows[-1]
        tamper(conn, "UPDATE core.audit_log SET outcome = 'failed' WHERE tenant_id = %s AND seq IN (1, 2)", tenant_a.id)
    with capture_logs() as logs:
        assert (await checkpoint(tenant_a, full=True) or [""])[0] == "broken"
    assert [(e["event"], e["log_level"]) for e in logs if e["event"].startswith("audit")] == [
        ("audit_chain_broken", "critical")
    ]
    whole = {"chain_no": 0, "seq": 3, "hash": last.row_hash.hex()}
    assert [
        (kind, {k: v for k, v in payload.items() if k != "event_version"}) for kind, payload in events(db, tenant_a)
    ] == [
        ("core.audit.checkpoint_created", whole | {"result": "ok"}),
        ("core.audit.checkpoint_created", whole | {"result": "broken"}),
        (
            "core.audit.chain_broken",
            whole | {"seq": 1, "result": "broken", "problem": "row_hash_mismatch", "problem_count": 2},
        ),
    ]


@pytest.mark.inv("INV-AUD-06")
async def test_a_truncated_tail_with_its_head_still_raises_the_alarm(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """سر زنجیره مانده ولی ردیفش نیست: checkpoint ساختنی نیست، پس هشدار باید از راه دیگر برود و کار نشکند."""
    await act(tenant_a, *(["core.test.row"] * 4))
    with db.admin() as conn:
        head = read_chain(conn, tenant_a.id).head
        tamper(conn, "DELETE FROM core.audit_log WHERE tenant_id = %s AND seq > 2", tenant_a.id)
    assert await checkpoint(tenant_a) is None
    [(kind, payload)] = events(db, tenant_a)
    assert head.last_hash is not None
    assert (kind, payload["seq"], payload["problem"], payload["hash"]) == (
        "core.audit.chain_broken",
        4,
        "head_mismatch",
        head.last_hash.hex(),
    )
    assert rows(db, "SELECT 1 FROM core.audit_checkpoint WHERE tenant_id = %s", tenant_a.id) == []


# ---------------------------------------------------------------- کار پس‌زمینه و HTTP


@pytest.mark.fresh_db
async def test_a_requested_check_runs_once_and_leaves_a_checkpoint(
    api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    await act(tenant_a, "core.test.row")
    headers = {"Idempotency-Key": "verify-audit-0001"}
    first = await api.post(VERIFY, json={"full": True}, headers=headers)
    assert (first.status_code, first.json()["kind"]) == (202, "core.audit.verify"), first.text
    assert first.headers["Location"].endswith(first.json()["id"])
    replay = await api.post(VERIFY, json={"full": True}, headers=headers)
    assert (replay.status_code, replay.json()["id"]) == (202, first.json()["id"])
    assert replay.headers["Idempotent-Replayed"] == "true"
    busy = await api.post(VERIFY, json={"full": True})
    assert (busy.status_code, busy.json()["code"]) == (409, "core.job.already_queued")
    await b.work()
    done = job_row(db, UUID(first.json()["id"]))
    assert (done["status"], done["result"]["result"], done["result"]["problem_count"]) == ("succeeded", "ok", 0)
    [listed] = (await api.get(CHECKPOINTS)).json()["data"]
    assert (listed["id"], listed["result"], listed["anchors"]) == (done["result"]["checkpoint_id"], "ok", [])
    with db.admin() as conn:
        assert sql_problems(conn, tenant_a.id) == read_chain(conn, tenant_a.id).problems() == []


@pytest.mark.fresh_db
async def test_the_chain_of_a_read_only_tenant_is_still_checked(
    b: Bench, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await act(tenant_a, "core.test.row")
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        job_id = await b.queue.enqueue(uow, AUDIT_VERIFY, AUDIT_VERIFY.payload_model(full=False))
    assert job_id is not None
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    await b.work()
    assert (job_row(db, job_id)["status"], job_row(db, job_id)["result"]["result"]) == ("succeeded", "ok")


async def test_every_tenant_gets_its_two_schedules_once(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    for _ in range(2):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await ensure_audit_schedules(uow)
    columns = "code, cron, timezone, payload, is_system, is_enabled"
    sql = f"SELECT {columns} FROM core.job_schedule WHERE tenant_id = %s ORDER BY code"
    assert [tuple(r.values()) for r in rows(db, sql, tenant_a.id)] == [
        ("core.audit.verify", "40 2 * * *", "Asia/Tehran", {"full": False}, True, True),
        ("core.audit.verify_weekly", "10 3 * * 5", "Asia/Tehran", {"full": True}, True, True),
    ]


async def test_checkpoints_show_their_anchors_and_stay_in_the_tenant(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, db_router: DbRouter,
    tenant_a: SeedTenant, tenant_b: SeedTenant,
) -> None:  # fmt: skip
    await act(tenant_a, "core.test.row")
    await checkpoint(tenant_a)
    [made] = (await api.get(CHECKPOINTS)).json()["data"]
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        for target in ("control_plane", "printed_report"):
            conn.execute(
                "INSERT INTO core.audit_anchor (tenant_id, checkpoint_id, target, anchor_ref) VALUES (%s, %s, %s, %s)",
                (tenant_a.id, made["id"], target, f"ref-{target}"),
            )
    [shown] = (await api.get(CHECKPOINTS, params={"result": "ok"})).json()["data"]
    assert {a["target"]: a["anchor_ref"] for a in shown["anchors"]} == {
        "control_plane": "ref-control_plane",
        "printed_report": "ref-printed_report",
    }
    assert (await api.get(CHECKPOINTS, params={"result": "broken"})).json()["data"] == []
    other = await edge.client(tenant_b.owner)
    assert (await other.get(CHECKPOINTS)).json()["data"] == []
