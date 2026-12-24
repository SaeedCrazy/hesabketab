"""baseline دو زنجیرهٔ Alembic (۰۱ D-14، §۵-۱۴؛ ADR 0003).

- upgrade head روی پایگاه تازه ⇒ `core.security_lint()` و lint تکمیلی هارنس هیچ ردیفی ندارند؛
- جدول نسخه در `core` (صفحهٔ داده) و `platform` (صفحهٔ کنترل)؛ `core.deployment_info` پس از migrate؛
- downgrade رد می‌شود (baseline برگشت‌پذیر نیست)، اجرای دوباره بی‌اثر است و هر صفحه روی پایگاه صفحهٔ دیگر رد می‌شود.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from contextlib import redirect_stdout

import psycopg
import pytest
from alembic import command
from typer.testing import CliRunner

from hesabketab import __version__
from hesabketab.cli import EXIT_CONFIG
from hesabketab.cli import app as hk
from hesabketab.kernel.db.migrate import (
    IrreversibleMigrationError,
    WrongDatabaseError,
    alembic_config,
    expected_head,
    upgrade,
)
from hesabketab.kernel.modules import Plane

pytestmark = [pytest.mark.db, pytest.mark.serial]

# همان lint تکمیلی run_all.sh (lint_db) روی همهٔ اسکیماهای غیرسیستمی
HARNESS_LINT = """
WITH sch AS (
  SELECT n.oid, n.nspname FROM pg_namespace n
   WHERE n.nspname NOT IN ('pg_catalog','information_schema','public','pg_toast') AND n.nspname NOT LIKE 'pg\\_%'
), tt AS (
  SELECT c.oid, c.oid::regclass::text AS name, c.relrowsecurity, c.relforcerowsecurity
    FROM pg_class c JOIN sch ON sch.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
   WHERE c.relkind IN ('r','p')
)
SELECT name || '|rls_not_enabled_or_forced' FROM tt WHERE NOT relrowsecurity OR NOT relforcerowsecurity
UNION ALL
SELECT name || '|rls_no_policy' FROM tt WHERE NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = tt.oid)
UNION ALL
SELECT c.oid::regclass::text || '|view_without_security_invoker'
  FROM pg_class c JOIN sch ON sch.oid = c.relnamespace
 WHERE c.relkind = 'v'
   AND NOT EXISTS (SELECT 1 FROM unnest(coalesce(c.reloptions, '{}')) o
                    WHERE lower(o) IN ('security_invoker=true','security_invoker=on','security_invoker=1'))
UNION ALL
SELECT r.rolname || '|runtime_role_privileged' FROM pg_roles r
 WHERE r.rolname IN ('hk_app','hk_readonly','hk_dispatcher','hk_reports','hk_audit_writer','hk_core_definer',
                     'hk_ledger_definer','hk_inventory_definer','hk_stats_reader')
   AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb)
UNION ALL
SELECT c.oid::regclass::text || '|runtime_role_owns_relation'
  FROM pg_class c JOIN sch ON sch.oid = c.relnamespace JOIN pg_roles r ON r.oid = c.relowner
 WHERE r.rolname IN ('hk_app','hk_readonly','hk_dispatcher','hk_reports')
"""


def test_upgrade_head_on_fresh_db_is_lint_clean(data_plane_db: tuple[str, str]) -> None:
    _, dsn = data_plane_db
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT object, problem FROM core.security_lint()").fetchall() == []
        assert conn.execute(HARNESS_LINT).fetchall() == []


def test_data_plane_version_table_and_deployment_info(data_plane_db: tuple[str, str]) -> None:
    _, dsn = data_plane_db
    head = expected_head(Plane.DATA)
    assert head is not None
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT version_num FROM core.alembic_version").fetchall() == [(head,)]
        owner = conn.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'core.alembic_version'::regclass"
        ).fetchone()
        assert owner == ("hk_migrator",)
        info = conn.execute("SELECT profile, cell_id, app_version, schema_head FROM core.deployment_info").fetchall()
        assert info == [("test", None, __version__, head)]
        # جدول نسخه برای نقش‌های زمان اجرا خواندنی نیست؛ readyz از core.deployment_info می‌خواند
        assert conn.execute("SELECT has_table_privilege('hk_app', 'core.alembic_version', 'SELECT')").fetchone() == (
            False,
        )
        assert conn.execute("SELECT has_table_privilege('hk_app', 'core.deployment_info', 'SELECT')").fetchone() == (
            True,
        )


@pytest.mark.parametrize(
    ("plane", "table"), [(Plane.DATA, "ledger.coa_template_account"), (Plane.CONTROL, "platform.audit_chain_head")]
)
def test_only_a_fresh_install_is_analyzed(
    plane: Plane, table: str, make_database: Callable[[str], tuple[str, str]]
) -> None:
    """نصب تازه آمار برنامه‌ریز دارد (ADR 0010 §۸) و ارتقای بعدی دوباره آن را حساب نمی‌کند."""

    def analyzed_at() -> object:
        # `last_analyze` را فقط ANALYZE دستی می‌نویسد، نه autovacuum
        with psycopg.connect(dsn) as conn:
            row = conn.execute("SELECT pg_stat_get_last_analyze_time(%s::regclass)", (table,)).fetchone()
        assert row is not None
        return row[0]

    _, dsn = make_database("stats")
    upgrade(plane, dsn, deployment="test")
    first = analyzed_at()
    assert first is not None
    upgrade(plane, dsn, deployment="test")
    assert analyzed_at() == first


def test_upgrade_again_is_a_noop(data_plane_db: tuple[str, str]) -> None:
    _, dsn = data_plane_db
    with psycopg.connect(dsn) as conn:
        before = conn.execute("SELECT count(*) FROM pg_class").fetchone()
    upgrade(Plane.DATA, dsn, deployment="test")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM pg_class").fetchone() == before
        assert conn.execute("SELECT count(*) FROM core.alembic_version").fetchone() == (1,)


def test_deployment_profile_cannot_silently_change(data_plane_db: tuple[str, str]) -> None:
    _, dsn = data_plane_db
    with pytest.raises(RuntimeError, match="deployment profile mismatch"):
        upgrade(Plane.DATA, dsn, deployment="dev")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT profile FROM core.deployment_info").fetchone() == ("test",)


@pytest.mark.parametrize("plane", [Plane.DATA, Plane.CONTROL])
def test_downgrade_is_refused(plane: Plane, data_plane_db: tuple[str, str], control_plane_db: tuple[str, str]) -> None:
    """D-14: downgrade وجود ندارد؛ راه برگشت بازیابی پشتیبان پیش از ارتقاست."""
    _, dsn = data_plane_db if plane is Plane.DATA else control_plane_db
    with pytest.raises(IrreversibleMigrationError, match="D-14"):
        command.downgrade(alembic_config(plane, dsn=dsn, deployment="test"), "base")
    schema = "core" if plane is Plane.DATA else "platform"
    with psycopg.connect(dsn) as conn:
        assert conn.execute(f"SELECT version_num FROM {schema}.alembic_version").fetchall() == [(expected_head(plane),)]


def test_control_plane_baseline(control_plane_db: tuple[str, str]) -> None:
    _, dsn = control_plane_db
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT problem, object FROM platform.security_lint()").fetchall() == []
        assert conn.execute("SELECT version_num FROM platform.alembic_version").fetchall() == [
            (expected_head(Plane.CONTROL),)
        ]
        schemas = {r[0] for r in conn.execute("SELECT nspname FROM pg_namespace").fetchall()}
        assert "core" not in schemas  # بدون 00_foundation (R-ORDER)
        assert conn.execute(
            "SELECT has_table_privilege('hk_platform_app', 'platform.alembic_version', 'SELECT')"
        ).fetchone() == (True,)


def test_each_plane_refuses_the_other_database(
    data_plane_db: tuple[str, str], control_plane_db: tuple[str, str]
) -> None:
    with pytest.raises(WrongDatabaseError, match="platform"):
        upgrade(Plane.DATA, control_plane_db[1], deployment="test")
    with pytest.raises(WrongDatabaseError, match="core"):
        upgrade(Plane.CONTROL, data_plane_db[1], deployment="test")
    with psycopg.connect(control_plane_db[1]) as conn:
        assert conn.execute("SELECT to_regnamespace('core')").fetchone() == (None,)


def test_fresh_database_starts_without_schema(make_database: Callable[[str], tuple[str, str]]) -> None:
    """پیش از migrate هیچ اسکیمای برنامه‌ای نیست؛ upgrade به revision خاص هم ممکن است."""
    _, dsn = make_database("rev")
    upgrade(Plane.CONTROL, dsn, deployment="test", revision=expected_head(Plane.CONTROL) or "head")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM platform.alembic_version").fetchone() == (1,)


def test_offline_sql_contains_design_files_in_order() -> None:
    out = io.StringIO()
    with redirect_stdout(out):
        command.upgrade(alembic_config(Plane.DATA), "head", sql=True)
    text = out.getvalue()
    markers = [
        text.index(f"-- hesabketab design sql: {name}.sql") for name in ("00_foundation", "10_core", "99_cross_fk")
    ]
    assert markers == sorted(markers)
    assert "CREATE TABLE core.alembic_version" in text
    assert "INSERT INTO core.alembic_version" in text


def test_hk_migrate_cli_control_plane(
    make_database: Callable[[str], tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """مسیر runbook: `hk migrate --plane control` با پیکربندی از HK_* و DSN از SecretRef."""
    _, dsn = make_database("cli")
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "test")
    monkeypatch.setenv("HK_PLATFORM_DB__URL_PRIMARY", "env://HK_T_BOOTSTRAP_DSN")
    monkeypatch.setenv("HK_T_BOOTSTRAP_DSN", dsn)
    result = CliRunner().invoke(hk, ["migrate", "--plane", "control"])
    assert result.exit_code == 0, result.output
    assert f"control plane at revision {expected_head(Plane.CONTROL)}" in result.output


def test_hk_migrate_cli_refuses_pgbouncer_without_direct_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "dev")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_POOL_DSN")
    monkeypatch.setenv("HK_DB__VIA_PGBOUNCER", "true")
    monkeypatch.setenv("HK_T_POOL_DSN", "postgresql://hk_migrator@pgbouncer:6432/hk")
    result = CliRunner().invoke(hk, ["migrate", "--plane", "data"])
    assert result.exit_code == EXIT_CONFIG
    assert "url_direct" in result.output
