"""آزمون طلایی: اجرای دوباره پس از هر ارتقا و دروازهٔ پایگاه داده (INV-RUL-07، INV-CMP-08)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from structlog.testing import capture_logs
from tests.support.database import Database
from tests.support.rules import ROOTS_FILE, Publisher, content, irr, lookup, ready, rule
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, add_member
from typer.testing import CliRunner

from hesabketab import __version__
from hesabketab.app import modules_for
from hesabketab.cli import app as hk
from hesabketab.cli.rules import rerun_after_upgrade
from hesabketab.contracts.events.rules import RulesGoldenFailed
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import Settings
from hesabketab.registry import resolve_ref, wire
from hesabketab.rules.api.installer import PackageRefusal, PackageRefusedError
from hesabketab.rules.infra.installer import PackageStore

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
WAGE = "payroll.wage.min_daily"
NEXT = "2027.1.0"


def runs(db: Database) -> list[tuple[str, str, str]]:
    found = rows(db, "SELECT engine_version, runner, outcome FROM rules.golden_run ORDER BY finished_at")
    return [(r["engine_version"], r["runner"], r["outcome"]) for r in found]


async def upgraded(engine: AsyncEngine, version: str = NEXT) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE core.deployment_info SET app_version = :v"), {"v": version})


@pytest.mark.inv("INV-CMP-08")
async def test_active_packages_are_tested_again_after_an_upgrade(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, content(values=[rule(WAGE, irr("1000000"))]))
    await publisher.apply(migrator, content("ir.general", [rule("retention.accounting_records.years", 10)]))
    same = publisher.installer()
    assert await same.golden_active(migrator, runner="upgrade", only_missing=True) == []  # همین نسخه پیش‌تر گذرانده است
    await upgraded(migrator)
    newer = publisher.installer(engine_version=NEXT)
    again = await newer.golden_active(migrator, runner="upgrade", only_missing=True)
    assert [(r.code, r.engine_version, r.ok) for r in again] == [("ir.general", NEXT, True), ("ir.payroll", NEXT, True)]
    assert runs(db)[-2:] == [(NEXT, "upgrade", "passed")] * 2
    assert await newer.golden_active(migrator, runner="upgrade", only_missing=True) == []


@pytest.mark.inv("INV-CMP-08")
@pytest.mark.inv("INV-PAY-13")
async def test_a_changed_calculator_is_caught_and_payroll_stays_closed(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """موتور تازه همان ورودی را طور دیگری حساب می‌کند: ارتقا انجام شده، ولی دروازهٔ پایگاه داده بسته می‌ماند."""
    await publisher.apply(migrator, content(values=[rule(WAGE, irr("1000000"))]))
    await upgraded(migrator)

    newer = publisher.installer(engine_version=NEXT, calculators=lambda _: Off())
    with capture_logs() as logs:
        [failed] = await newer.golden_active(migrator, runner="upgrade", only_missing=True)
    assert not failed.ok
    assert failed.failures[0]["actual"] == {"value": irr("1000001")}
    assert [(entry["event"], entry["log_level"]) for entry in logs] == [("rules_golden_failed", "error")]
    [package] = rows(db, "SELECT id, status FROM rules.package")
    assert package["status"] == "active"
    passed = "SELECT 1 FROM rules.golden_run WHERE package_id = %s AND engine_version = %s AND outcome = 'passed'"
    assert rows(db, passed, package["id"], NEXT) == []  # شرط `rules.snapshot_golden_ok` برای تأیید حقوق


class Off:
    """ماشین‌حساب نسخهٔ تازه که یک ریال جابه‌جا حساب می‌کند."""

    code = "rules.lookup"

    def run(self, values: Any, as_of: Any, input: dict[str, Any]) -> dict[str, Any]:
        return {"value": {"amount": "1000001", "unit": "IRR"}}


@pytest.mark.inv("INV-CMP-08")
async def test_owners_hear_that_the_rules_failed_after_an_upgrade(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant, publisher: Publisher,
    migrator: AsyncEngine,
) -> None:  # fmt: skip
    """راه کامل: آزمون پس از ارتقا، رویداد هر کسب‌وکار، رلهٔ محصول و صندوق مالک. نه کارمند خبر می‌گیرد و نه تکرار آزمون
    خبر دوم می‌سازد؛ بستهٔ سالم کنارش بی‌خبر می‌ماند."""
    add_member(db, tenant_a, "کارمند")
    applied = await publisher.apply(migrator, content(values=[rule(WAGE, irr("1000000"))]))
    await upgraded(migrator)
    newer = publisher.installer(engine_version=NEXT, calculators=lambda _: Off())
    for runner in ("upgrade", "manual"):
        [failed] = await newer.golden_active(migrator, runner=runner)
        assert not failed.ok
    events = rows(db, "SELECT * FROM core.outbox_event WHERE event_type = 'rules.golden.failed'")
    assert {e["tenant_id"] for e in events} == {tenant_a.id, tenant_b.id}
    assert len(events) == 2
    told = RulesGoldenFailed.model_validate(events[0]["payload"])
    assert (told.package_id, told.engine_version, told.total, told.failed) == (applied.package_id, NEXT, 1, 1)
    modules = modules_for(Plane.DATA, Role.WORKER)
    wire(modules)
    relay = Relay(
        DeliveryStore(db_router.dispatcher, worker="relay-1"),
        SubscriberRegistry.from_modules(modules, resolve_ref),
        TenantReader(),
        cell_id=db_router.cell_id,
    )
    while await relay.run_once():
        pass
    waiting = rows(db, "SELECT status FROM core.outbox_delivery WHERE subscriber = 'rules.golden_notice'")
    assert [d["status"] for d in waiting] == ["done", "done"]
    found = rows(db, "SELECT * FROM core.notification WHERE category = 'rules.golden_failed' ORDER BY tenant_id")
    assert {(n["tenant_id"], n["recipient_user_id"], n["channel"]) for n in found} == {
        (t.id, t.owner.user_id, "in_app") for t in (tenant_a, tenant_b)
    }
    assert len(found) == 2
    assert "ir.payroll نسخهٔ ۱۴۰۵.۱" in found[0]["rendered_body"]
    assert (found[0]["resource_type"], found[0]["resource_id"]) == ("rules.package", applied.package_id)


@pytest.mark.inv("INV-CMP-08")
async def test_a_healthy_upgrade_tells_nobody(
    db: Database, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, content(values=[rule(WAGE, irr("1000000"))]))
    await upgraded(migrator)
    [passed] = await publisher.installer(engine_version=NEXT).golden_active(migrator, runner="upgrade")
    assert passed.ok
    assert rows(db, "SELECT 1 FROM core.outbox_event WHERE event_type = 'rules.golden.failed'") == []


async def test_a_corrected_package_that_came_first_leaves_nothing_to_tell(
    db: Database, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """میان آزمون و خبرش بستهٔ اصلاح‌شده فعال شده است."""
    bad = lookup(WAGE, "2026-05-01", {"value": irr("5")})
    rejected = await publisher.apply(migrator, content(values=[rule(WAGE, irr("1"))], tests=[bad]))
    assert rejected.golden is not None
    async with migrator.begin() as conn:
        assert await PackageStore().fan_out_failure(conn, rejected.golden.run_id, 10) == 0


@pytest.mark.inv("INV-RUL-07")
async def test_every_failure_of_a_run_is_reported(db: Database, publisher: Publisher, migrator: AsyncEngine) -> None:
    good = lookup(WAGE, "2026-05-01", {"value": irr("1000000")}, code="good")
    bad = lookup(WAGE, "2026-05-01", {"value": irr("5")}, code="bad")
    crash = lookup(WAGE, "2026-05-01", {}, code="crash") | {"input": {"key": WAGE, "surplus": 1}}
    early = lookup(WAGE, "2020-01-01", {"error": "rules.parameter.unavailable"}, code="early")
    document = content(values=[rule(WAGE, irr("1000000"))], tests=[good, bad, crash, early])
    applied = await publisher.apply(migrator, document)
    assert applied.golden is not None
    assert (applied.golden.total, applied.golden.failed) == (4, 2)
    assert {f["code"]: f.get("error") for f in applied.golden.failures} == {"bad": None, "crash": "ValueError"}
    [row] = rows(db, "SELECT total, passed, failed FROM rules.golden_run")
    assert row == {"total": 4, "passed": 2, "failed": 2}


async def test_a_package_is_tested_against_the_other_active_packages(
    publisher: Publisher, migrator: AsyncEngine
) -> None:
    """آزمون یک بسته می‌تواند مقدار بستهٔ دیگری را بخواند، همان مقداری که پس از فعال شدن هم برقرار است."""
    await publisher.apply(migrator, content("ir.general", [rule("retention.accounting_records.years", 10)]))
    other = lookup("retention.accounting_records.years", "2026-05-01", {"value": {"v": 10}})
    applied = await publisher.apply(migrator, content(values=[rule(WAGE, irr("1"))], tests=[other]))
    assert applied.active, applied.golden
    unknown = lookup("tax.eledger.period", "2026-05-01", {"error": "rules.parameter.unavailable"})
    applied = await publisher.apply(migrator, content(values=[rule(WAGE, irr("1"))], tests=[unknown], seq=2))
    assert applied.active, applied.golden


async def test_naming_a_package_that_is_not_active_is_an_error(publisher: Publisher, migrator: AsyncEngine) -> None:
    installer = publisher.installer()
    assert await installer.golden_active(migrator, runner="manual") == []
    with pytest.raises(PackageRefusedError) as caught:
        await installer.golden_active(migrator, runner="manual", code="ir.tax")
    assert caught.value.reason is PackageRefusal.NOT_INSTALLED


# ---------------------------------------------------------------- فرمان‌ها


@pytest.fixture
def cli(db: Database, migrator: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    for name, value in {
        "HK_DEPLOYMENT": "test", "HK_DB__URL_PRIMARY": "env://HK_T_MIGRATE_DSN",
        "HK_T_MIGRATE_DSN": db.dsn("hk_migrator"),
        "HK_SIGNING__KEYRING_FILE": str(tmp_path / "cli" / "keyring.json"),
        "HK_SIGNING__DEVELOPMENT_ROOTS_FILE": str(ROOTS_FILE),
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    return CliRunner()


@pytest.mark.serial
def test_the_whole_life_of_a_package_from_the_command_line(cli: CliRunner, db: Database) -> None:
    file = str(ready("ir.formats"))
    checked = cli.invoke(hk, ["rules", "verify", file])
    assert checked.exit_code == 0, checked.output
    assert "development keys" in checked.output
    assert rows(db, "SELECT 1 FROM rules.package") == []
    applied = cli.invoke(hk, ["rules", "apply", file])
    assert applied.exit_code == 0, applied.output
    assert "ir.formats 1405.1 is active" in applied.output
    repeated = cli.invoke(hk, ["rules", "apply", file])
    assert repeated.exit_code == 0
    assert "already active" in repeated.output
    assert "0 announcements" in cli.invoke(hk, ["rules", "announce"]).output
    tested = cli.invoke(hk, ["rules", "golden", "--all"])
    assert tested.exit_code == 0, tested.output
    assert "4 of 4 golden tests passed" in tested.output
    assert cli.invoke(hk, ["rules", "golden"]).exit_code == 2
    assert cli.invoke(hk, ["rules", "golden", "ir.formats", "--all"]).exit_code == 2
    assert cli.invoke(hk, ["rules", "golden", "ir.tax"]).exit_code == 1
    short = cli.invoke(hk, ["rules", "withdraw", "ir.formats", "--reason", "کوتاه"])
    assert short.exit_code == 1
    assert "reason_required" in short.output
    gone = cli.invoke(hk, ["rules", "withdraw", "ir.formats", "--reason", "قالب نادرست بود"])
    assert gone.exit_code == 0, gone.output
    assert cli.invoke(hk, ["rules", "apply", file]).exit_code == 1
    assert runs(db) == [(__version__, "install", "passed"), (__version__, "manual", "passed")]


@pytest.mark.serial
def test_a_bad_file_ends_with_a_reason_and_no_traceback(cli: CliRunner, db: Database, tmp_path: Path) -> None:
    broken = tmp_path / "broken.hkrules"
    broken.write_bytes(b"PK not an archive")
    result = cli.invoke(hk, ["rules", "apply", str(broken)])
    assert result.exit_code == 1
    assert "refused (" in result.output
    stranger = Publisher(tmp_path / "other")
    foreign = tmp_path / "foreign.hkrules"
    foreign.write_bytes(stranger.package(content(values=[rule(WAGE, irr("1"))])))
    result = cli.invoke(hk, ["rules", "apply", str(foreign)])
    assert result.exit_code == 1
    assert "too_few_roots" in result.output
    assert rows(db, "SELECT 1 FROM rules.package") == []
    assert cli.invoke(hk, ["rules", "apply", str(tmp_path / "missing")]).exit_code == 2
    file = tmp_path / "ok.hkrules"
    file.write_bytes(ready("ir.general").read_bytes())
    assert cli.invoke(hk, ["rules", "verify", str(file)]).exit_code == 0


@pytest.mark.inv("INV-CMP-08")
@pytest.mark.serial
def test_the_upgrade_command_runs_the_golden_tests(cli: CliRunner, db: Database, tenant_a: SeedTenant) -> None:
    applied = cli.invoke(hk, ["rules", "apply", str(ready("ir.general"))])
    assert (applied.exit_code, "1 announcements" in applied.output) == (0, True), applied.output
    settings = Settings(plane=Plane.DATA, role=Role.MIGRATE)
    rerun_after_upgrade(settings)
    assert len(runs(db)) == 1
    with db.admin() as conn:  # انگار همین بسته را نسخهٔ پیشین برنامه نصب کرده است
        conn.execute("ALTER TABLE rules.golden_run DISABLE TRIGGER USER")
        conn.execute("UPDATE rules.golden_run SET engine_version = '2026.9.0'")
        conn.execute("ALTER TABLE rules.golden_run ENABLE TRIGGER USER")
    with db.admin() as conn:  # و خبر فعال شدنش هنوز نرفته است
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM core.outbox_delivery")
        conn.execute("DELETE FROM core.outbox_event")
    rerun_after_upgrade(settings)
    assert (__version__, "upgrade", "passed") in runs(db)
    assert len(rows(db, "SELECT 1 FROM core.outbox_event WHERE event_type = 'rules.package.activated'")) == 1
