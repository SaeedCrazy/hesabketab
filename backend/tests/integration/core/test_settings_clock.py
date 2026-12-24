"""ساعت پیوستهٔ نصب (INV-SET-05): `max_seen_at` فقط جلو می‌رود، حتی با نقش برنامه و حتی هم‌زمان."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest
from tests.support.database import Database
from tests.support.runtime import rows

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.jobs.system_tasks import kernel_tasks

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
SEEN = "SELECT max_seen_at - now() AS ahead, install_id, app_version FROM core.deployment_info"


def shift(db: Database, role: str, by: str) -> None:
    with db.connect(role) as conn:
        conn.execute("UPDATE core.deployment_info SET max_seen_at = max_seen_at + %s::interval", (by,))


@pytest.mark.inv("INV-SET-05")
@pytest.mark.parametrize("role", ["hk_app", "postgres"])
def test_the_highest_time_seen_never_goes_back(db: Database, role: str) -> None:
    before = rows(db, "SELECT max_seen_at FROM core.deployment_info")
    connect = db.connect if role == "hk_app" else lambda _: db.admin()
    for by in ("-1 microsecond", "-3 days"):
        with connect(role) as conn, pytest.raises(psycopg.errors.RaiseException, match="HK_CORE_CLOCK_ROLLBACK"):
            conn.execute("UPDATE core.deployment_info SET max_seen_at = max_seen_at + %s::interval", (by,))
    assert rows(db, "SELECT max_seen_at FROM core.deployment_info") == before


@pytest.mark.inv("INV-SET-05")
def test_the_application_changes_nothing_else_of_the_installation(db: Database) -> None:
    for column in ("install_id = gen_random_uuid()", "app_version = '2000.1.0'", "profile = 'dev'"):
        with db.connect("hk_app") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(f"UPDATE core.deployment_info SET {column}")


@pytest.mark.inv("INV-SET-05")
async def test_a_clock_pulled_back_is_seen_and_does_not_lower_the_mark(db: Database, db_router: DbRouter) -> None:
    """ساعت سرور سه روز عقب کشیده شد: وظیفهٔ پایش آن را می‌بیند و نشان را پایین نمی‌آورد."""
    [guard] = [t for t in kernel_tasks("onprem") if t.name == "ops.clock_guard"]
    shift(db, "hk_app", "3 days")
    report = await guard.run(None)  # type: ignore[arg-type]
    assert report["checked"] is True
    assert timedelta(days=2, hours=23) < timedelta(seconds=report["behind_s"]) <= timedelta(days=3)
    [row] = rows(db, SEEN)
    assert row["ahead"] > timedelta(days=2, hours=23)
