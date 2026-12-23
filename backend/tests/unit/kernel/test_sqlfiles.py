"""خواندن فایل‌های SQL طراحی برای baseline (R-ORDER؛ ADR 0003)."""

from __future__ import annotations

from pathlib import Path

import pytest

from hesabketab.kernel.db.sqlfiles import (
    CONTROL_PLANE_ORDER,
    DATA_PLANE_ORDER,
    PsqlMetaCommandError,
    design_sql_dir,
    load_sql,
    plane_order,
    read_files,
)
from hesabketab.kernel.modules import Plane


def test_order_matches_harness() -> None:
    """همان DATA_PLANE_ORDER1 در run_all.sh؛ 70_platform فقط روی پایگاه کنترل."""
    harness = (design_sql_dir() / "run_all.sh").read_text(encoding="utf-8")
    line = next(x for x in harness.splitlines() if x.startswith("DATA_PLANE_ORDER1="))
    assert tuple(line.split("=", 1)[1].strip('"').split()) == DATA_PLANE_ORDER
    assert CONTROL_PLANE_ORDER == ("70_platform",)
    assert "70_platform" not in DATA_PLANE_ORDER


def test_optional_reports_file_slots_after_compliance(tmp_path: Path) -> None:
    for name in DATA_PLANE_ORDER:
        (tmp_path / f"{name}.sql").write_text("SELECT 1;\n", encoding="utf-8")
    assert plane_order(Plane.DATA, tmp_path) == DATA_PLANE_ORDER
    (tmp_path / "55_reports.sql").write_text("SELECT 1;\n", encoding="utf-8")
    order = plane_order(Plane.DATA, tmp_path)
    assert order[order.index("50_compliance") + 1] == "55_reports"
    assert order[-1] == "99_cross_fk"


def test_allowed_psql_meta_becomes_comment(tmp_path: Path) -> None:
    f = tmp_path / "x.sql"
    f.write_text("\\set ON_ERROR_STOP 1\nSELECT 1;\n", encoding="utf-8")
    text = load_sql(f)
    assert "\\set" not in text.split("--", 1)[0]
    assert text.startswith("-- (psql) \\set ON_ERROR_STOP 1\n")


@pytest.mark.parametrize("name", [*DATA_PLANE_ORDER, *CONTROL_PLANE_ORDER])
def test_loaded_text_equals_the_source_except_allowed_meta_lines(name: str) -> None:
    """هیچ نویسه‌ای عوض نمی‌شود: U+2028 درون regex نگهبان assistant پیش‌تر به خط جدید تبدیل می‌شد."""
    path = design_sql_dir() / f"{name}.sql"
    source = path.read_bytes().decode("utf-8").split("\n")
    loaded = load_sql(path).split("\n")
    assert len(loaded) == len(source)
    changed = [(a, b) for a, b in zip(source, loaded, strict=True) if a != b]
    assert all(a.startswith("\\set ON_ERROR_STOP") and b == f"-- (psql) {a.strip()}" for a, b in changed), changed


def test_only_line_feed_separates_lines(tmp_path: Path) -> None:
    text = "SELECT 'a\u2028\\b', 'c\u2029\x85\x0b\x0c\x1c\x1d\x1ed', 'e\r\nf';\r\nSELECT 2; -- no newline at end"
    f = tmp_path / "x.sql"
    f.write_bytes(text.encode("utf-8"))
    assert load_sql(f) == text


@pytest.mark.parametrize("meta", ["\\if :{?hk_dev_ok}", "\\i other.sql", "\\set hk_dev_ok 1", "\\copy t from x"])
def test_other_psql_meta_commands_are_refused(tmp_path: Path, meta: str) -> None:
    f = tmp_path / "x.sql"
    f.write_text(f"SELECT 1;\n{meta}\n", encoding="utf-8")
    with pytest.raises(PsqlMetaCommandError, match=r"x\.sql:2"):
        load_sql(f)


def test_dev_roles_is_never_loadable() -> None:
    """dev_roles.sql (رمز شناخته‌شده) هرگز از مسیر migration اجرا نمی‌شود."""
    with pytest.raises(PsqlMetaCommandError):
        load_sql(design_sql_dir() / "dev_roles.sql")


def test_design_files_load_for_both_planes() -> None:
    data = read_files(Plane.DATA)
    assert [f.name for f in data][:2] == ["00_foundation", "10_core"]
    assert all(len(f.sha256) == 64 for f in data)
    assert [f.name for f in read_files(Plane.CONTROL)] == ["70_platform"]


def test_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="00_foundation"):
        read_files(Plane.DATA, tmp_path)
