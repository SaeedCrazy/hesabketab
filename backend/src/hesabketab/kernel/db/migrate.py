"""Alembic دو صفحه (۰۱ D-14، §۵-۱۴؛ ADR 0003).

- صفحهٔ داده: بخش `[data]` در `backend/alembic.ini`، پوشهٔ `backend/migrations`، جدول نسخه `core.alembic_version`.
- صفحهٔ کنترل: بخش `[control]`، پوشهٔ `backend/platform_migrations`، جدول نسخه `platform.alembic_version`.

هر دو فقط رو به جلو هستند: downgrade وجود ندارد و راه برگشت بازیابی پشتیبانِ پیش از ارتقاست (D-14). `hk migrate`
همیشه اتصال مستقیم (نه PgBouncer) می‌گیرد و پس از ارتقای صفحهٔ داده `core.deployment_info` را به‌روز می‌کند
(۰۱ §۵-۱۴-۱، 07:CR-CMP-10؛ صف کردن `rules.golden.rerun` با ماژول rules در فاز ۵ افزوده می‌شود).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text

from hesabketab import __version__
from hesabketab.kernel.db.engine import migrate_engine
from hesabketab.kernel.db.sqlfiles import apply_sql_files, backend_root, design_sql_dir, read_files
from hesabketab.kernel.modules import Plane, Role

__all__ = [
    "VERSION_TABLE",
    "VERSION_TABLE_SCHEMA",
    "IrreversibleMigrationError",
    "WrongDatabaseError",
    "alembic_config",
    "apply_design_sql",
    "current_revision",
    "expected_head",
    "irreversible",
    "run_env",
    "upgrade",
]

log = logging.getLogger("hesabketab.migrate")

INI_SECTION: Mapping[Plane, str] = {Plane.DATA: "data", Plane.CONTROL: "control"}
VERSION_TABLE_SCHEMA: Mapping[Plane, str] = {Plane.DATA: "core", Plane.CONTROL: "platform"}
VERSION_TABLE = "alembic_version"
# حفاظ دوطرفه، هم‌تای HK_WRONG_DATABASE و HK_PLT_WRONG_DATABASE در خود فایل‌های SQL
_FOREIGN_SCHEMAS: Mapping[Plane, tuple[str, ...]] = {Plane.DATA: ("platform",), Plane.CONTROL: ("core", "ledger")}


class WrongDatabaseError(RuntimeError):
    """migration یک صفحه روی پایگاه دادهٔ صفحهٔ دیگر."""


class IrreversibleMigrationError(RuntimeError):
    """downgrade وجود ندارد (D-14)."""


def alembic_config(
    plane: Plane,
    *,
    dsn: str | None = None,
    deployment: str | None = None,
    cell_id: str | None = None,
    sql_dir: Path | None = None,
) -> Config:
    """پیکربندی Alembic یک صفحه. مقدارهای صریح بر `Settings` (متغیرهای HK_*) مقدم‌اند."""
    cfg = Config(str(backend_root() / "alembic.ini"), ini_section=INI_SECTION[plane])
    cfg.attributes["hk_plane"] = plane
    if dsn is not None:
        cfg.attributes["hk_dsn"] = dsn
    if deployment is not None:
        cfg.attributes["hk_deployment"] = deployment
        cfg.attributes["hk_cell_id"] = cell_id
    if sql_dir is not None:
        cfg.attributes["hk_sql_dir"] = sql_dir
    return cfg


def expected_head(plane: Plane) -> str | None:
    """head مورد انتظار همین نسخهٔ برنامه (برای readyz و `hk migrate`)."""
    return ScriptDirectory.from_config(alembic_config(plane)).get_current_head()


def upgrade(
    plane: Plane,
    dsn: str,
    *,
    deployment: str,
    cell_id: str | None = None,
    revision: str = "head",
    sql_dir: Path | None = None,
) -> None:
    command.upgrade(alembic_config(plane, dsn=dsn, deployment=deployment, cell_id=cell_id, sql_dir=sql_dir), revision)


def current_revision(conn: Connection, plane: Plane) -> str | None:
    mctx = MigrationContext.configure(
        conn, opts={"version_table_schema": VERSION_TABLE_SCHEMA[plane], "version_table": VERSION_TABLE}
    )
    return mctx.get_current_revision()


def _settings_for(plane: Plane) -> tuple[str, str, str | None]:
    from hesabketab.kernel.settings import Settings

    settings = Settings(plane=plane, role=Role.MIGRATE)  # بقیه از HK_*
    return settings.migrate_dsn(), settings.deployment, settings.cell_id


def run_env(plane: Plane) -> None:
    """بدنهٔ مشترک env.py هر دو زنجیره."""
    from alembic import context

    cfg = context.config
    schema = VERSION_TABLE_SCHEMA[plane]
    if context.is_offline_mode():
        context.configure(
            dialect_name="postgresql",
            version_table_schema=schema,
            version_table=VERSION_TABLE,
            transaction_per_migration=True,
            literal_binds=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    attrs = cfg.attributes
    if "hk_dsn" in attrs:
        dsn = cast("str", attrs["hk_dsn"])
        deployment = cast("str | None", attrs.get("hk_deployment"))
        cell_id = cast("str | None", attrs.get("hk_cell_id"))
    else:
        dsn, deployment, cell_id = _settings_for(plane)
    if plane is Plane.DATA and deployment is None:
        raise ValueError("data-plane migrate needs the deployment profile (HK_DEPLOYMENT) for core.deployment_info")

    engine = migrate_engine(dsn)
    try:
        with engine.connect() as conn:
            _guard_database(conn, plane)
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            conn.commit()
            context.configure(
                connection=conn,
                target_metadata=None,
                version_table_schema=schema,
                version_table=VERSION_TABLE,
                transaction_per_migration=True,
            )
            with context.begin_transaction():
                context.run_migrations()
            if plane is Plane.DATA and deployment is not None:
                _record_deployment(conn, deployment, cell_id, current_revision(conn, plane))
                conn.commit()
    finally:
        engine.dispose()


def _guard_database(conn: Connection, plane: Plane) -> None:
    foreign = conn.execute(
        text("SELECT string_agg(nspname, ',') FROM pg_namespace WHERE nspname = ANY(:names)"),
        {"names": list(_FOREIGN_SCHEMAS[plane])},
    ).scalar_one()
    conn.commit()
    if foreign:
        raise WrongDatabaseError(f"{plane}-plane migrations refused: database already has schema(s) {foreign}")


def _record_deployment(conn: Connection, deployment: str, cell_id: str | None, head: str | None) -> None:
    """`core.deployment_info`: نسخهٔ برنامه و head اسکیما پس از هر `hk migrate` (۰۱ §۵-۱۴-۱)."""
    if head is None:
        raise RuntimeError("no schema head after upgrade")
    row = conn.execute(
        text(
            "INSERT INTO core.deployment_info (profile, cell_id, app_version, schema_head, last_upgrade_at) "
            "VALUES (:profile, :cell_id, :app_version, :head, now()) "
            "ON CONFLICT (singleton) DO UPDATE SET app_version = EXCLUDED.app_version, "
            "schema_head = EXCLUDED.schema_head, last_upgrade_at = EXCLUDED.last_upgrade_at "
            "RETURNING profile, cell_id"
        ),
        {"profile": deployment, "cell_id": cell_id, "app_version": __version__, "head": head},
    ).one()
    if (row.profile, row.cell_id) != (deployment, cell_id):
        conn.rollback()
        raise RuntimeError(
            f"deployment profile mismatch: database is {row.profile}/{row.cell_id}, settings say {deployment}/{cell_id}"
        )


def apply_design_sql(plane: Plane) -> None:
    """بدنهٔ revision پایه: فایل‌های SQL طراحی به ترتیب هارنس، از `docs/design/sql` در زمان اجرا."""
    from alembic import op

    mctx = op.get_context()
    configured = mctx.config.attributes.get("hk_sql_dir") if mctx.config is not None else None
    sql_dir = Path(configured) if configured else design_sql_dir()
    files = read_files(plane, sql_dir)
    for file in files:
        log.info("design sql %s sha256=%s", file.name, file.sha256)
    if mctx.as_sql:
        for file in files:
            mctx.impl.static_output(f"-- hesabketab design sql: {file.name}.sql sha256={file.sha256}\n{file.text}")
        return
    raw = cast("psycopg.Connection[Any]", op.get_bind().connection.driver_connection)
    with raw.cursor() as cur:

        def execute(sql: bytes) -> None:
            cur.execute(sql)

        apply_sql_files(execute, files)
        cur.execute(_VERSION_TABLE_PRIVILEGES[plane])
    log.info("applied %d design sql file(s) for the %s plane from %s", len(files), plane, sql_dir)


# مالک جدول نسخه hk_migrator است (مثل بقیهٔ اشیاء صفحهٔ داده؛ D-06). readyz صفحهٔ کنترل head را با نقش زمان اجرا
# از جدول نسخه می‌خواند؛ صفحهٔ داده از core.deployment_info که از پیش برای hk_app خواندنی است.
_VERSION_TABLE_PRIVILEGES: Mapping[Plane, bytes] = {
    Plane.DATA: b"""
DO $hk$
BEGIN
  IF (SELECT relowner FROM pg_class WHERE oid = 'core.alembic_version'::regclass)
     <> (SELECT oid FROM pg_roles WHERE rolname = 'hk_migrator') THEN
    ALTER TABLE core.alembic_version OWNER TO hk_migrator;
  END IF;
END $hk$;
REVOKE ALL ON core.alembic_version FROM PUBLIC;
""",
    Plane.CONTROL: b"""
REVOKE ALL ON platform.alembic_version FROM PUBLIC;
GRANT SELECT ON platform.alembic_version TO hk_platform_app, hk_platform_readonly;
""",
}


def irreversible(revision: str) -> None:
    raise IrreversibleMigrationError(
        f"revision {revision} has no downgrade: restore the backup taken before the upgrade (D-14)"
    )
