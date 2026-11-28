"""INV-ARCH-09: DAG پایگاه داده (`core.module_registry()`) برابر `ModuleSpec`هاست و هیچ FK بین‌اسکیمایی خلاف آن نیست."""

from __future__ import annotations

from collections.abc import Callable

import psycopg
import pytest

from hesabketab.kernel.db.sqlfiles import apply_sql_files, read_files
from hesabketab.kernel.modules import Plane
from hesabketab.registry import registry_view

pytestmark = pytest.mark.db


def test_module_registry_equals_modulespecs(make_database: Callable[[str], tuple[str, str]]) -> None:
    """پایگاه تازه با فقط 00_foundation و 10_core؛ (ماژول، لایه، depends_on) دو سو یکی است (RV-ARCH-08)."""
    _, dsn = make_database("reg")
    files = [f for f in read_files(Plane.DATA) if f.name in {"00_foundation", "10_core"}]
    assert [f.name for f in files] == ["00_foundation", "10_core"]
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:

            def execute(sql: bytes) -> None:
                cur.execute(sql)

            apply_sql_files(execute, files)
        conn.commit()
        rows = conn.execute("SELECT module, layer, depends_on FROM core.module_registry()").fetchall()
    in_db = {module: (int(layer), frozenset(deps)) for module, layer, deps in rows}
    in_code = registry_view()
    assert set(in_db) == set(in_code), "modules with a schema differ between DB and ModuleSpec"
    mismatched = {m: (in_db[m], in_code[m]) for m in in_db if in_db[m] != in_code[m]}
    assert not mismatched, f"(layer, depends_on) differ — DB vs ModuleSpec: {mismatched}"


def test_cross_schema_fks_follow_dag(data_plane_db: tuple[str, str]) -> None:
    _, dsn = data_plane_db
    with psycopg.connect(dsn) as conn:
        violations = conn.execute("SELECT * FROM core.xfk_dag_violations()").fetchall()
    assert violations == []
