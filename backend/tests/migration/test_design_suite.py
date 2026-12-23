"""پایگاه ساختهٔ `hk migrate` همان پایگاه هارنس SQL است (ADR 0003؛ job «test-py»).

هارنس (`docs/design/sql/run_all.sh`) فایل‌ها را با psql اعمال می‌کند و محصول با Alembic و درایور. هر فرق میان این دو
(مثل U+2028 که `load_sql` به خط جدید تبدیل می‌کرد و CHECK نام اپراتور را می‌شکست) از هارنس پنهان می‌ماند، پس این‌جا:

- `pg_dump --schema-only` دو پایگاه جز جدول نسخهٔ Alembic یکی است، برای هر دو صفحه؛
- آزمون هر بخش و آزمون یکپارچهٔ 99 روی پایگاه ساختهٔ Alembic هم سبز است.

به `psql` و `pg_dump` نسخهٔ ۱۸ نیاز دارد (بستهٔ postgresql-client-18؛ docs/runbooks/dev-setup.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from tests.conftest import ADMIN_DSN, drop_database, dsn_for, unique_name

from hesabketab.kernel.db.migrate import VERSION_TABLE, VERSION_TABLE_SCHEMA
from hesabketab.kernel.db.sqlfiles import DATA_PLANE_ORDER, design_sql_dir, plane_order
from hesabketab.kernel.modules import Plane

pytestmark = pytest.mark.db

SECTION_TESTS = tuple(f"{name}_test" for name in DATA_PLANE_ORDER if name not in {"00_foundation", "99_cross_fk"})


def _client(tool: str) -> str:
    path = shutil.which(tool)
    if path is None:
        pytest.fail(f"{tool} not found; install postgresql-client-18")
    return path


def _run(command: list[str], dsn: str) -> subprocess.CompletedProcess[str]:
    """از ریشهٔ همان نسخهٔ SQL (مخزن یا snapshot): آزمون‌ها بردارها و فهرست‌های deploy/ci را نسبی می‌خوانند."""
    params = conninfo_to_dict(dsn)
    keys = {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD", "dbname": "PGDATABASE"}
    env = {**os.environ, **{variable: str(params[key]) for key, variable in keys.items() if params.get(key)}}
    return subprocess.run(  # noqa: S603 — psql و pg_dump با آرگومان‌های ثابت همین فایل
        command, cwd=design_sql_dir().parents[2], env=env, capture_output=True, text=True, check=False, timeout=1500
    )


def _psql_file(dsn: str, path: Path) -> subprocess.CompletedProcess[str]:
    return _run([_client("psql"), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(path)], dsn)


def _dump(dsn: str, plane: Plane) -> list[str]:
    version_table = f"{VERSION_TABLE_SCHEMA[plane]}.{VERSION_TABLE}"
    done = _run([_client("pg_dump"), "--schema-only", f"--exclude-table={version_table}"], dsn)
    assert done.returncode == 0, done.stderr
    # فقط «\n»: splitlines روی U+2028 هم می‌شکند و همان فرقی را پنهان می‌کند که این آزمون باید ببیند.
    # \restrict و \unrestrict کلید تصادفی هر اجرا را دارند.
    return [line for line in done.stdout.split("\n") if not re.match(r"\\(un)?restrict ", line)]


@pytest.mark.parametrize("plane", list(Plane))
def test_migrated_schema_equals_psql_schema(
    plane: Plane,
    data_plane_db: tuple[str, str],
    control_plane_db: tuple[str, str],
    make_database: Callable[[str], tuple[str, str]],
) -> None:
    _, migrated = data_plane_db if plane is Plane.DATA else control_plane_db
    _, reference = make_database("psql")
    base = design_sql_dir()
    for name in plane_order(plane, base):
        done = _psql_file(reference, base / f"{name}.sql")
        assert done.returncode == 0, f"{name}: {done.stderr[-2000:]}"
    expected, actual = _dump(reference, plane), _dump(migrated, plane)
    assert len(expected) > 1000
    different = [(a, b) for a, b in zip(expected, actual, strict=False) if a != b][:5]
    assert (len(actual), different) == (len(expected), [])


@pytest.fixture
def migrated_copy(data_plane_db: tuple[str, str]) -> Iterator[str]:
    """کپی پایگاه `hk migrate`؛ آزمون‌های SQL در آن داده می‌نویسند."""
    source, _ = data_plane_db
    name = unique_name("suite")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(source)))
    try:
        yield dsn_for(name)
    finally:
        drop_database(name)


def _assert_passed(done: subprocess.CompletedProcess[str]) -> None:
    output = done.stdout + done.stderr
    assert done.returncode == 0, output[-3000:]
    assert "TESTS PASSED" in output
    assert "TEST FAILED" not in output


@pytest.mark.parametrize("test_file", SECTION_TESTS)
def test_section_test_passes_on_migrated_database(test_file: str, migrated_copy: str) -> None:
    _assert_passed(_psql_file(migrated_copy, design_sql_dir() / "tests" / f"{test_file}.sql"))


# جدول نسخهٔ Alembic در پایگاه هارنس نیست، پس فهرست مجاز 99 آن را نمی‌شناسد (01:C-14؛ ADR 0003). تا افزودن آن ردیف به
# فایل آزمون، تنها همین یک یافته و تنها برای همین یک جدول پذیرفته است؛ با آمدن ردیف، آزمون بی هیچ استثنا باید سبز باشد.
_PENDING_ALLOWLIST_ROW = (
    "A1.non_tenant_tables_allowlisted",
    "tables without tenant_id outside ref and not allowlisted: core.alembic_version",
)


def test_integration_test_passes_on_migrated_database(migrated_copy: str) -> None:
    path = design_sql_dir() / "tests" / "99_integration_test.sql"
    done = _psql_file(migrated_copy, path)
    if "('core.alembic_version'" in path.read_text(encoding="utf-8"):
        _assert_passed(done)
        return
    with psycopg.connect(migrated_copy) as conn:
        failed = conn.execute("SELECT check_id, detail FROM public.it_result WHERE NOT ok").fetchall()
    assert failed == [_PENDING_ALLOWLIST_ROW], (done.stdout + done.stderr)[-3000:]
    # آزمون تا گزارش پایانی رسیده است: تنها خطا همان حکم «یک بررسی شکست» است
    errors = [line for line in done.stderr.splitlines() if "ERROR:" in line]
    assert len(errors) == 1
    assert re.search(r"TEST FAILED: 1 of \d+ integration checks failed: A1\.non_tenant_tables_allowlisted$", errors[0])
