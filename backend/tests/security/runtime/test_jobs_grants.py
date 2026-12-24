"""INV-JOB-06: فقط `hk_dispatcher` کار و تحویل برمی‌دارد، lease را پس می‌گیرد، نوبت می‌زند و پاک می‌کند."""

from __future__ import annotations

import re
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from tests.support.database import Database
from tests.support.runtime import Note, rows, spec
from tests.support.source import sources
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs import JobQueue

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-JOB-06")]

FUNCTIONS = {
    "core.job_claim(text[],text,integer,integer,integer)": "('{default}'::text[], 'w', 1, 60, 1)",
    "core.job_reap_expired(integer)": "(1)",
    "core.outbox_claim(text[],text,integer,integer,integer)": "('{uplink}'::text[], 'w', 1, 60, 1)",
    "core.schedule_due(integer,uuid[])": "(1)",
    "core.schedule_fire(uuid,timestamptz,timestamptz,boolean)": "(gen_random_uuid(), now(), now(), true)",
    "core.purge_ephemeral(integer)": "(1)",
}
OTHERS = ("hk_app", "hk_readonly", "hk_reports", "hk_audit_writer", "hk_core_definer")


def test_only_the_dispatcher_may_run_the_queue_functions(db: Database) -> None:
    with db.admin() as conn:
        for function in FUNCTIONS:
            assert conn.execute(
                "SELECT has_function_privilege('hk_dispatcher', %s, 'EXECUTE')", (function,)
            ).fetchone() == (True,)
            for role in (*OTHERS, "public"):
                allowed = conn.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, function)).fetchone()
                assert allowed == (False,), (role, function)


@pytest.mark.parametrize(("function", "arguments"), FUNCTIONS.items(), ids=[f.split("(")[0] for f in FUNCTIONS])
def test_the_application_cannot_call_them(db: Database, tenant_a: SeedTenant, function: str, arguments: str) -> None:
    call = sql.SQL("SELECT * FROM {}{}").format(
        sql.SQL(function.split("(", maxsplit=1)[0]),
        sql.SQL(arguments),
    )
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied for function"):
            conn.execute(call)
    with db.connect("hk_dispatcher") as conn:
        if function.startswith("core.schedule_fire"):  # خود تابع اجرا می‌شود؛ چنین زمان‌بندی‌ای نیست
            with pytest.raises(psycopg.errors.RaiseException, match="HK_SCHEDULE_NOT_FOUND"):
                conn.execute(call)
        else:
            conn.execute(call)
        conn.rollback()


async def test_the_application_cannot_take_a_job_by_hand(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """کار مستأجر دیگر دیده نمی‌شود و کار خودش را هم، با شکلی که همهٔ قیدهای جدول را دارد، پایگاه داده نمی‌دهد."""
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        job_id = await JobQueue().enqueue(uow, spec(), Note(text="x"))

    def take(conn: psycopg.Connection[tuple[object, ...]], tenant: SeedTenant) -> int:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))
        return conn.execute(
            "UPDATE core.job SET status = 'running', attempts = 1, lock_token = %s, lease_owner = 'thief',"
            " lease_expires_at = now() + interval '1 hour' WHERE id = %s",
            (uuid4(), job_id),
        ).rowcount

    with db.connect("hk_app") as conn:
        assert take(conn, tenant_b) == 0
    with (
        db.connect("hk_app") as conn,
        pytest.raises(psycopg.errors.RaiseException, match="HK_JOB_STATE: only the dispatcher claims jobs"),
    ):
        take(conn, tenant_a)
    [free] = rows(db, "SELECT status, attempts, lock_token FROM core.job WHERE id = %s", job_id)
    assert free == {"status": "queued", "attempts": 0, "lock_token": None}


def test_no_application_code_claims_without_the_function() -> None:
    """پایگاه داده این گذار را فقط به `hk_dispatcher` می‌دهد؛ کدی که خودش چنین SQLی بنویسد سقف‌های برداشت را دور می‌زند."""
    by_hand = re.compile(r"\bSET\b((?!\bWHERE\b)[^;])*?\bstatus\s*=\s*'running'", re.IGNORECASE)
    assert by_hand.search("UPDATE core.job SET\n attempts = 1, status = 'running' WHERE id = 1")
    found = {s.name for s in sources() if by_hand.search(s.text)}
    assert found == set()
