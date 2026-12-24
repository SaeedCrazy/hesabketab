"""مجوز نقش سیستمی فقط با همگام‌سازی رسمی عوض می‌شود (INV-AUTHZ-02؛ ۰۲ §۵.۳، ADR 0016).

آزمون قالب‌های محصول را دست نمی‌زند، چون همهٔ آزمون‌های این پایگاه از آن‌ها می‌خوانند: مجوزی از نقش یک مستأجر برداشته یا به آن
افزوده می‌شود، همان وضعی که مستأجر قدیمی پس از ارتقای قالب دارد.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.audit import read_chain
from tests.support.authz import assign, role_id
from tests.support.database import Database
from tests.support.identity import person
from tests.support.problems import raises_problem
from tests.support.rules import give_tables_to_migrator
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, ctx_for, set_status
from typer.testing import CliRunner

from hesabketab.cli import app as cli_app
from hesabketab.core.api.authz import AuthzService
from hesabketab.core.api.authz_roles import RoleIn, RolePatch, RolePermissionsIn, RoleService, sync_system_roles
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import migrate_engine
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-AUTHZ-02"), pytest.mark.usefixtures("db_router", "real_authorizer")]
LOST, STALE = "core.setting.read", "core.role.manage"  # قالب حسابدار اولی را دارد و دومی را نه


def drift(db: Database, tenant: SeedTenant) -> UUID:
    """نقش حسابدار این مستأجر از قالبش عقب است: یکی کم و یکی زیاد دارد."""
    role = role_id(db, tenant, "accountant")
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("DELETE FROM core.role_permission WHERE role_id = %s AND permission_code = %s", (role, LOST))
        conn.execute(
            "INSERT INTO core.role_permission (tenant_id, role_id, permission_code) VALUES (%s, %s, %s)",
            (tenant.id, role, STALE),
        )
    return role


def sync(db: Database, tenant: SeedTenant | None = None) -> int:
    with db.connect("hk_migrator") as conn:
        row = conn.execute("SELECT core.sync_system_roles(%s)", (tenant.id if tenant else None,)).fetchone()
    assert row is not None
    assert isinstance(row[0], int)
    return row[0]


async def can(member: Member, *permissions: str) -> list[bool]:
    async with unit_of_work(ctx_for(member), TxMode.READ) as uow:
        return [await AuthzService().holds(uow, code) for code in permissions]


def traces(db: Database, tenant: SeedTenant) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    audit = rows(
        db, "SELECT * FROM core.audit_log WHERE tenant_id = %s AND action = 'core.role.synced' ORDER BY seq", tenant.id
    )
    events = rows(
        db,
        "SELECT * FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.authz.changed' ORDER BY seq",
        tenant.id,
    )
    return audit, events


def connect_as(monkeypatch: pytest.MonkeyPatch, dsn: str) -> None:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "test")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_MIGRATE_DSN")
    monkeypatch.setenv("HK_T_MIGRATE_DSN", dsn)


@pytest.mark.fresh_db
@pytest.mark.parametrize("status", [TenantStatus.ACTIVE, TenantStatus.READ_ONLY])
async def test_inv_authz_02_the_sync_reaches_a_running_program_and_leaves_its_trace(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, status: TenantStatus
) -> None:
    """کش گرم است و کسی خبرش نمی‌کند؛ درخواست بعدی باز هم مجوز تازه را می‌بیند. مستأجر فقط‌خواندنی هم همین‌طور."""
    give_tables_to_migrator(db)
    role = drift(db, tenant_a)
    clerk = person(db, tenant_a)
    assign(db, tenant_a, clerk.membership_id, role)
    set_status(db, tenant_a, status)
    for _ in range(2):
        assert await can(clerk.member, LOST, STALE, "ledger.journal.post") == [False, True, True]

    assert sync(db, tenant_a) == 2
    assert await can(clerk.member, LOST, STALE, "ledger.journal.post") == [True, False, True]
    [audit], [event] = traces(db, tenant_a)
    assert json.loads(audit["details"]) == {
        "roles": [{"role_id": str(role), "code": "accountant", "added": [LOST], "removed": [STALE]}]
    }
    assert (audit["actor_kind"], audit["outcome"]) == ("system", "success")
    assert event["payload"] == {"scope": "role", "ids": [str(role)]}
    with db.admin() as conn:
        assert read_chain(conn, tenant_a.id).problems() == []

    assert sync(db, tenant_a) == 0  # بار دوم هیچ اثری ندارد
    assert [len(t) for t in traces(db, tenant_a)] == [1, 1]
    assert traces(db, tenant_b) == ([], [])


@pytest.mark.fresh_db
async def test_the_command_line_does_the_same_for_one_tenant_or_all(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    give_tables_to_migrator(db)
    drift(db, tenant_a)
    drift(db, tenant_b)
    connect_as(monkeypatch, db.dsn("hk_migrator"))
    cli = CliRunner()
    unknown = cli.invoke(cli_app, ["tenant", "sync-roles", "--tenant", "00000000-0000-7000-8000-0000000000ff"])
    assert unknown.exit_code == 1, unknown.output
    assert "does not exist" in unknown.output
    one = cli.invoke(cli_app, ["tenant", "sync-roles", "--tenant", str(tenant_a.id)])
    assert (one.exit_code, one.output) == (0, "system roles: 2 permission row(s) changed\n")
    assert traces(db, tenant_b) == ([], [])
    everyone = cli.invoke(cli_app, ["tenant", "sync-roles"])
    assert everyone.exit_code == 0, everyone.output
    assert [len(t) for t in traces(db, tenant_b)] == [1, 1]
    assert cli.invoke(cli_app, ["tenant", "sync-roles"]).output == "system roles: 0 permission row(s) changed\n"


@pytest.mark.fresh_db
async def test_an_upgrade_of_the_program_does_it_too(
    db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    drift(db, tenant_a)
    connect_as(monkeypatch, db.admin_dsn)
    for changed in (2, 0):
        # این فرمان حلقهٔ رویداد خودش را می‌سازد
        done = await asyncio.to_thread(CliRunner().invoke, cli_app, ["migrate"])
        assert done.exit_code == 0, done.output
        assert f"system roles: {changed} permission row(s) changed\n" in done.output
        assert [len(t) for t in traces(db, tenant_a)] == [1, 1]


async def until_somebody_waits(db: Database) -> None:
    sql = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    for _ in range(500):
        if rows(db, sql):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("nobody waits for a lock")


@pytest.mark.fresh_db
async def test_each_tenant_has_its_own_short_transaction(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """کار یک مستأجر گیر کرده است؛ مستأجر پیش از آن نه منتظر می‌ماند و نه با آن برمی‌گردد."""
    give_tables_to_migrator(db)
    first, second = sorted((tenant_a, tenant_b), key=lambda t: t.id)
    drift(db, first)
    stuck = drift(db, second)

    def everyone() -> int:
        engine = migrate_engine(db.dsn("hk_migrator"))
        try:
            return sync_system_roles(engine)
        finally:
            engine.dispose()

    with db.admin() as other, other.transaction():
        other.execute("SELECT 1 FROM core.role WHERE id = %s FOR UPDATE", (stuck,))
        running = asyncio.create_task(asyncio.to_thread(everyone))
        await until_somebody_waits(db)
        assert [len(t) for t in traces(db, first)] == [1, 1]
        assert traces(db, second) == ([], [])
        async with (
            asyncio.timeout(5),
            unit_of_work(ctx_for(first.owner), TxMode.WRITE) as uow,
        ):  # زنجیرهٔ ممیزی‌اش آزاد است
            await RoleService().create(uow, RoleIn(name="انباردار شب"))
    assert await running == 4
    assert [len(t) for t in traces(db, second)] == [1, 1]


@pytest.mark.fresh_db
async def test_two_upgrades_at_once_report_a_change_once(db: Database, tenant_a: SeedTenant) -> None:
    """دو `hk migrate` هم‌زمان: دومی منتظر می‌ماند و تفاوت را از نو می‌سنجد، پس یک تغییر دو بار ممیزی و خبر نمی‌شود."""
    give_tables_to_migrator(db)
    drift(db, tenant_a)
    with db.connect("hk_migrator") as conn:
        assert conn.execute("SELECT core.sync_system_roles(%s)", (tenant_a.id,)).fetchone() == (2,)
        second = asyncio.create_task(asyncio.to_thread(sync, db, tenant_a))
        await until_somebody_waits(db)
        conn.commit()
    assert await second == 0
    assert [len(t) for t in traces(db, tenant_a)] == [1, 1]


async def test_nobody_else_changes_a_system_role(db: Database, tenant_a: SeedTenant) -> None:
    role = role_id(db, tenant_a, "accountant")
    version = rows(db, "SELECT row_version FROM core.role WHERE id = %s", role)[0]["row_version"]
    service = RoleService()
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        with raises_problem(ErrorCode.ROLE_SYSTEM_LOCKED):
            await service.set_permissions(uow, role, RolePermissionsIn(permissions=[LOST]), expected_version=version)
        with raises_problem(ErrorCode.ROLE_SYSTEM_LOCKED):
            await service.update(uow, role, RolePatch(name="حسابدار ارشد"), expected_version=version)
        with raises_problem(ErrorCode.ROLE_SYSTEM_LOCKED):
            await service.delete(uow, role, expected_version=version)
    grant = "INSERT INTO core.role_permission (tenant_id, role_id, permission_code) VALUES (%s, %s, %s)"
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        with pytest.raises(psycopg.DatabaseError, match="HK_CORE_SYSTEM_ROLE_LOCKED"), conn.transaction():
            conn.execute(grant, (tenant_a.id, role, STALE))
    with db.connect("hk_app") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT core.sync_system_roles(NULL)")  # خود همگام‌سازی هم مال برنامه نیست
