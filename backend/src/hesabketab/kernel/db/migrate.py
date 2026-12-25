"""Alembic دو صفحه (۰۱ D-14، §۵-۱۴؛ ADR 0003).

- صفحهٔ داده: بخش `[data]` در `backend/alembic.ini`، پوشهٔ `backend/migrations`، جدول نسخه `core.alembic_version`.
- صفحهٔ کنترل: بخش `[control]`، پوشهٔ `backend/platform_migrations`، جدول نسخه `platform.alembic_version`.

هر دو فقط رو به جلو هستند: downgrade وجود ندارد و راه برگشت بازیابی پشتیبانِ پیش از ارتقاست (D-14). `hk migrate`
همیشه اتصال مستقیم (نه PgBouncer) می‌گیرد و پس از ارتقای صفحهٔ داده `core.deployment_info` را به‌روز می‌کند (۰۱ §۵-۱۴-۱).
پس از آن خود فرمان `hk migrate` نقش‌های سیستمی مستأجران را با قالب‌ها یکی می‌کند (`cli/roles.py`) و آزمون طلایی بسته‌های
قواعد را دوباره اجرا می‌کند (07:CR-CMP-10؛ `cli/rules.py`).

روی پایگاه نصب‌شده هیچ دستوری بیش از ۳ ثانیه منتظر قفل نمی‌ماند، تا صف پشت آن سرویس را نخواباند؛ ارتقا پس از رها کردن همهٔ
قفل‌ها تا ۵ بار با فاصلهٔ فزاینده از همان revision دوباره اجرا می‌شود. دستورهای فاز `data` تا ۱۵ دقیقه فرصت دارند.

نصب تازه (پایگاهی که هنوز revision ندارد) در پایان یک بار `ANALYZE` می‌شود: baseline هزاران ردیف دادهٔ مرجع می‌نویسد و تا
autovacuum برسد، برنامه‌ریز بی آمار است (اندازه‌ها در ADR 0010 §۸). ارتقای بعدی `ANALYZE` ندارد؛ آمار جدول‌ها از پیش هست.

ایندکس نیمه‌کارهٔ `CREATE INDEX CONCURRENTLY` در پایگاه می‌ماند (`indisvalid = false`) و `IF NOT EXISTS` اجرای بعدی آن را
سالم می‌پندارد. پس هر تلاش پیش از کار، ایندکس‌های نامعتبر را پاک می‌کند و revisionی که ایندکس نامعتبر بگذارد ثبت نمی‌شود.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext, MigrationInfo
from alembic.script import Script, ScriptDirectory
from sqlalchemy import Connection, text

from hesabketab import __version__
from hesabketab.kernel.db.engine import migrate_engine
from hesabketab.kernel.db.meta import MigrationMeta
from hesabketab.kernel.db.sqlfiles import apply_sql_files, backend_root, design_sql_dir, read_files
from hesabketab.kernel.http.db_errors import database_error
from hesabketab.kernel.modules import Plane, Role

__all__ = [
    "VERSION_TABLE",
    "VERSION_TABLE_SCHEMA",
    "InvalidIndexError",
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
LOCK_TIMEOUT = "3s"
LOCK_ATTEMPTS = 5
DATA_STATEMENT_TIMEOUT = "15min"
NO_TIMEOUT = "0"  # expand و contract: ساخت ایندکس جدول بزرگ سقف زمان ندارد، چون قفل سنگین نمی‌گیرد
# ایندکسی که همین حالا نشست دیگری می‌سازد «نیمه‌کاره» نیست؛ ایندکس مادر جدول افرازشده جدا کامل می‌شود
_INVALID_INDEXES = """
  SELECT format('%I.%I', n.nspname, c.relname)
    FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE NOT i.indisvalid AND c.relkind = 'i' AND n.nspname NOT LIKE 'pg\\_%'
     AND NOT EXISTS (SELECT FROM pg_stat_progress_create_index p WHERE p.index_relid = i.indexrelid)
   ORDER BY 1"""
# حفاظ دوطرفه، هم‌تای HK_WRONG_DATABASE و HK_PLT_WRONG_DATABASE در خود فایل‌های SQL
_FOREIGN_SCHEMAS: Mapping[Plane, tuple[str, ...]] = {Plane.DATA: ("platform",), Plane.CONTROL: ("core", "ledger")}


class WrongDatabaseError(RuntimeError):
    """migration یک صفحه روی پایگاه دادهٔ صفحهٔ دیگر."""


class InvalidIndexError(RuntimeError):
    """ایندکسی که `CREATE INDEX CONCURRENTLY` نیمه‌کاره گذاشته است؛ revision آن ثبت نمی‌شود."""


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
    sleep: Callable[[float], object] = time.sleep,
) -> None:
    config = alembic_config(plane, dsn=dsn, deployment=deployment, cell_id=cell_id, sql_dir=sql_dir)
    attempt = 1
    while True:
        try:
            _drop_invalid_indexes(dsn)
            return command.upgrade(config, revision)
        except Exception as exc:
            if attempt == LOCK_ATTEMPTS or not isinstance(database_error(exc), psycopg.errors.LockNotAvailable):
                raise
            log.warning("a lock was not free within %s; attempt %d of %d", LOCK_TIMEOUT, attempt, LOCK_ATTEMPTS)
        sleep(2 ** (attempt - 1))
        attempt += 1


def _drop_invalid_indexes(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True, application_name="hk-migrate") as conn:  # CONCURRENTLY بیرون تراکنش
        conn.execute("SELECT set_config('lock_timeout', %s, false)", (LOCK_TIMEOUT,))
        for (name,) in conn.execute(_INVALID_INDEXES).fetchall():
            log.warning("dropping the unfinished index %s left by an earlier attempt", name)
            conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}".encode())  # نام را خود پایگاه نقل کرده است


def _refuse_invalid_indexes(conn: Connection) -> None:
    names = conn.exec_driver_sql(_INVALID_INDEXES.replace("%", "%%")).scalars().all()
    if names:
        raise InvalidIndexError(f"unfinished index(es) after the migration: {', '.join(names)}")


def _statement_timeout(revision: Script | None) -> str:
    meta = getattr(revision.module, "hk_meta", None) if revision is not None else None
    return DATA_STATEMENT_TIMEOUT if isinstance(meta, MigrationMeta) and meta.phase == "data" else NO_TIMEOUT


def _next_revision(chain: ScriptDirectory, installed: str | None) -> Script | None:
    """revision بعدی زنجیرهٔ خطی (بی شاخه؛ `hk migrations lint`)."""
    if installed is None:
        return chain.get_revision(chain.get_bases()[0])
    current = chain.get_revision(installed)
    return next((chain.get_revision(name) for name in current.nextrev), None)


def _limit_statements(conn: Connection, revision: Script | None) -> None:
    conn.execute(text("SELECT set_config('statement_timeout', :value, false)"), {"value": _statement_timeout(revision)})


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
            _ensure_schema(conn, schema)
            installed = current_revision(conn, plane)
            if installed is not None:  # نصب تازه کاربر هم‌زمان ندارد
                conn.execute(text("SELECT set_config('lock_timeout', :value, false)"), {"value": LOCK_TIMEOUT})
            _limit_statements(conn, _next_revision(context.script, installed))
            conn.commit()

            def applied(ctx: MigrationContext, step: MigrationInfo, heads: object, run_args: object) -> None:
                """در تراکنش ثبت شمارهٔ revision: خطا همان ثبت را برمی‌گرداند؛ سپس سقف زمان revision بعدی."""
                _refuse_invalid_indexes(conn)
                _limit_statements(conn, _next_revision(context.script, step.up_revision_id))

            context.configure(
                connection=conn,
                target_metadata=None,
                version_table_schema=schema,
                version_table=VERSION_TABLE,
                transaction_per_migration=True,
                on_version_apply=applied,
            )
            with context.begin_transaction():
                context.run_migrations()
            _limit_statements(conn, None)
            conn.commit()
            if plane is Plane.DATA and deployment is not None:
                _record_deployment(conn, deployment, cell_id, current_revision(conn, plane))
                conn.commit()
            if installed is None:
                conn.execute(text("ANALYZE"))
                conn.commit()
    finally:
        engine.dispose()


def _ensure_schema(conn: Connection, schema: str) -> None:
    """`CREATE SCHEMA IF NOT EXISTS` پیش از نگاه کردن به وجود اسکیما حق CREATE روی خود پایگاه را می‌خواهد.
    `hk_migrator` که ارتقاهای بعدی را اجرا می‌کند این حق را ندارد و لازم هم ندارد."""
    if conn.execute(text("SELECT to_regnamespace(:name) IS NULL"), {"name": schema}).scalar_one():
        conn.execute(text(f"CREATE SCHEMA {schema}"))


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
