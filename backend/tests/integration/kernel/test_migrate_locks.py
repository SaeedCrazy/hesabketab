"""`hk migrate` روی پایگاهی که دیگران با آن کار می‌کنند (۰۱ §۵-۱۴-۱): انتظار کوتاه برای قفل، تکرار همان revision، ایندکس
نیمه‌کاره و سقف زمان هر فاز."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.exc import OperationalError
from tests.support.database import Database

from hesabketab.cli import EXIT_UNEXPECTED, main
from hesabketab.kernel.db import migrate
from hesabketab.kernel.modules import Plane

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-OPS-06")]

REVISION = '''"""test revision"""

from alembic import op

from hesabketab.kernel.db.meta import MigrationMeta

revision = "{revision}"
down_revision = "{down}"
branch_labels = None
depends_on = None
hk_meta = MigrationMeta(module="core", phase="{phase}", online_safe=True, transactional={transactional})


def upgrade() -> None:
{body}
'''
FIRST, SECOND, THIRD = "209901010000", "209901010001", "209901010002"
Write = Callable[..., None]


@pytest.fixture
def write_revision(db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Write:
    """revisionهای بعدی فقط برای همین آزمون؛ پس از `db`، تا پایگاه الگوی نشست با زنجیرهٔ واقعی ساخته شود."""
    head = migrate.expected_head(Plane.DATA)

    def write(revision: str, *statements: str, phase: str = "expand", transactional: bool = True) -> None:
        down = head if revision == FIRST else str(int(revision) - 1)
        lines = [f"op.execute({statement!r})" for statement in statements]
        if not transactional:
            lines = ["with op.get_context().autocommit_block():", *(f"    {line}" for line in lines)]
        source = REVISION.format(
            revision=revision, down=down, phase=phase, transactional=transactional,
            body="\n".join(f"    {line}" for line in lines),
        )  # fmt: skip
        (tmp_path / f"{revision}_core_zz.py").write_text(source, encoding="utf-8")

    config_of = migrate.alembic_config

    def with_next(plane: Plane, **options: object) -> object:
        config = config_of(plane, **options)  # type: ignore[arg-type]
        shipped = config.get_main_option("version_locations")
        config.set_main_option("version_locations", f"{shipped}:{tmp_path}")
        return config

    monkeypatch.setattr(migrate, "alembic_config", with_next)
    monkeypatch.setattr(migrate, "LOCK_TIMEOUT", "100ms")
    return write


@pytest.fixture
def next_revision(write_revision: Write) -> None:
    write_revision(
        FIRST, "CREATE TABLE core.zz_before_lock (id integer)", "ALTER TABLE core.job ADD COLUMN zz_note text"
    )


@pytest.fixture
def reader(db: Database) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """تراکنش بازی که جدول را خوانده و قفلش را نگه داشته است."""
    with psycopg.connect(db.admin_dsn) as conn:
        conn.execute("SELECT count(*) FROM core.job")
        yield conn


def _state(db: Database) -> tuple[object, ...]:
    with psycopg.connect(db.admin_dsn) as conn:
        row = conn.execute(
            "SELECT (SELECT version_num FROM core.alembic_version), to_regclass('core.zz_before_lock') IS NOT NULL, "
            "EXISTS (SELECT FROM pg_attribute WHERE attrelid = 'core.job'::regclass AND attname = 'zz_note')"
        ).fetchone()
        assert row is not None
        return row


@pytest.mark.usefixtures("next_revision")
def test_a_busy_table_is_retried_after_every_lock_is_released(
    db: Database, reader: psycopg.Connection[tuple[object, ...]]
) -> None:
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        assert _state(db)[1:] == (False, False)  # نیمهٔ نخست revision هم برگشته است
        if len(waits) == 2:
            reader.rollback()

    migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test", sleep=wait)

    assert waits == [1, 2]
    assert _state(db) == ("209901010000", True, True)


@pytest.mark.usefixtures("next_revision", "reader")
def test_a_table_that_stays_busy_fails_after_five_attempts(db: Database) -> None:
    waits: list[float] = []

    with pytest.raises(OperationalError, match="lock timeout"):
        migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test", sleep=waits.append)

    assert waits == [1, 2, 4, 8]
    assert _state(db)[1:] == (False, False)


# ---------------------------------------------------------------- ایندکس نیمه‌کاره

INDEX = "CREATE INDEX CONCURRENTLY IF NOT EXISTS zz_job_note ON core.job (kind)"


def _index_is_valid(db: Database, name: str = "zz_job_note") -> bool | None:
    with psycopg.connect(db.admin_dsn) as conn:
        row = conn.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)", (f"core.{name}",))
        found = row.fetchone()
    return None if found is None else bool(found[0])


@pytest.fixture
def writer(db: Database) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """تراکنش نوشتن باز روی همان جدول: `CREATE INDEX CONCURRENTLY` منتظرش می‌ماند و از سقف قفل رد می‌شود."""
    with psycopg.connect(db.admin_dsn) as conn:
        conn.execute("LOCK TABLE core.job IN ROW EXCLUSIVE MODE")
        yield conn


def test_a_retried_concurrent_index_is_built_not_skipped(
    db: Database, writer: psycopg.Connection[tuple[object, ...]], write_revision: Write
) -> None:
    """تلاش نخست ایندکس نامعتبر می‌گذارد؛ `IF NOT EXISTS` تلاش دوم نباید آن را ساخته‌شده حساب کند."""
    write_revision(FIRST, INDEX, transactional=False)
    seen: list[bool | None] = []

    def wait(_: float) -> None:
        seen.append(_index_is_valid(db))
        writer.rollback()

    migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test", sleep=wait)

    assert seen == [False]
    assert _index_is_valid(db) is True
    assert _state(db)[0] == FIRST


def test_an_unfinished_index_of_an_earlier_run_is_rebuilt(
    db: Database, writer: psycopg.Connection[tuple[object, ...]], write_revision: Write
) -> None:
    """`hk migrate` که وسط کار کشته شده یا پنج بار شکست خورده است؛ اجرای بعدی از همان‌جا درست ادامه می‌دهد."""
    write_revision(FIRST, INDEX, transactional=False)
    with pytest.raises((OperationalError, psycopg.errors.LockNotAvailable), match="lock timeout"):
        migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test", sleep=lambda _: None)
    assert _index_is_valid(db) is False
    assert _state(db)[0] != FIRST
    writer.rollback()
    migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test")
    assert _index_is_valid(db) is True
    assert _state(db)[0] == FIRST


def test_a_revision_that_leaves_an_invalid_index_is_not_recorded(db: Database, write_revision: Write) -> None:
    broken = "UPDATE pg_index SET indisvalid = false WHERE indexrelid = 'core.zz_job_note'::regclass"
    write_revision(FIRST, "CREATE INDEX zz_job_note ON core.job (kind)", broken)
    with pytest.raises(migrate.InvalidIndexError, match=r"core\.zz_job_note"):
        migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test")
    assert _state(db)[0] != FIRST


# ---------------------------------------------------------------- سقف زمان


def test_only_data_revisions_have_a_time_limit(db: Database, write_revision: Write) -> None:
    """۰۱ §۵-۱۴-۱: هر دستور فاز `data` تا ۱۵ دقیقه؛ فازهای دیگر سقف ندارند، در همان یک اجرا."""
    note = "current_setting('statement_timeout')"
    write_revision(FIRST, f"CREATE TABLE core.zz_limits AS SELECT 'expand' AS phase, {note} AS value")
    write_revision(SECOND, f"INSERT INTO core.zz_limits VALUES ('data', {note})", phase="data")
    write_revision(THIRD, f"INSERT INTO core.zz_limits VALUES ('after', {note})")
    migrate.upgrade(Plane.DATA, db.admin_dsn, deployment="test")
    with psycopg.connect(db.admin_dsn) as conn:
        limits: dict[str, str] = dict(conn.execute("SELECT phase, value FROM core.zz_limits").fetchall())
    assert limits == {"expand": "0", "data": "15min", "after": "0"}
    assert _state(db)[0] == THIRD


@pytest.mark.inv("INV-SEC-02")
def test_a_failed_migration_prints_no_row_value(
    db: Database, write_revision: Write, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """خروجی `hk migrate` به لاگ استقرار و پشتیبانی می‌رسد؛ مقدار سطر در DETAIL، CONTEXT و متن خطا نمی‌آید."""
    write_revision(FIRST, "CREATE TABLE core.zz (mobile text, name text)")
    write_revision(SECOND, "INSERT INTO core.zz VALUES ('09123456789', 'علی کریمی'), ('09123456789', 'علی کریمی')")
    monkeypatch.setenv("HK_CONFIG_FILE", "/nonexistent/hesabketab.toml")
    monkeypatch.setenv("HK_DEPLOYMENT", "test")
    monkeypatch.setenv("HK_DB__URL_PRIMARY", "env://HK_T_MIGRATE_DSN")
    monkeypatch.setenv("HK_T_MIGRATE_DSN", db.admin_dsn)
    monkeypatch.setattr(sys, "argv", ["hk", "migrate"])
    monkeypatch.setattr(logging.root, "handlers", [])
    main_error = {
        "CREATE UNIQUE INDEX zz_u ON core.zz (mobile, name)": "could not create unique index",
        "ALTER TABLE core.zz ALTER COLUMN mobile TYPE uuid USING mobile::uuid": "invalid input syntax for type uuid",
    }
    for statement, message in main_error.items():
        write_revision(THIRD, statement)
        with pytest.raises(SystemExit) as stopped:
            main()
        assert stopped.value.code == EXIT_UNEXPECTED
        printed = "".join(capfd.readouterr())
        assert message in printed
        for value in ("0912345", "علی", "کریمی"):
            assert value not in printed
