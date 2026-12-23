"""برنامهٔ فاز ۱ §۱.۱ و INV-ARCH-08 (بخش ایستا): SQL خام هسته و مرز نوشتن ماژول‌ها."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.support.source import SCHEMAS, Source, sources, written_tables
from tests.support.writes import KERNEL_TABLES

from hesabketab.registry import specs_by_name

_NAME_RE = re.compile(rf"\b(?P<schema>{SCHEMAS})\.(?P<name>[a-z_][a-z0-9_]*)\b(?P<call>\s*\()?")
# دفتر زنجیرهٔ مهاجرت؛ migrate و آزمون آمادگی (health) آن را می‌خوانند
_MIGRATION_TABLES = {("core", "alembic_version"), ("platform", "alembic_version")}


def kernel_violations(source: Source) -> list[str]:
    """جدول بیرون از فهرست، یا تابع بیرون از core، در رشته‌های SQL یک فایل هسته."""
    problems = []
    for line, sql in source.sql:
        for match in _NAME_RE.finditer(sql):
            schema, name = match["schema"], match["name"]
            if match["call"] and not re.search(r"\b(?:INTO|TABLE|COPY)\s+$", sql[: match.start()], re.IGNORECASE):
                allowed = schema == "core"
            else:
                allowed = (schema == "core" and name in KERNEL_TABLES) or (schema, name) in _MIGRATION_TABLES
            if not allowed:
                problems.append(f"{source.name}:{line}: {schema}.{name}")
    return problems


def test_kernel_sql_touches_only_infrastructure_tables() -> None:
    kernel = [s for s in sources() if s.owner == "kernel"]
    assert sum(1 for s in kernel for _ in s.sql) >= 5  # خودِ پویش چیزی می‌بیند
    assert [p for s in kernel for p in kernel_violations(s)] == []


@pytest.mark.parametrize(
    ("sql", "count"),
    [
        ("SELECT id FROM core.company", 1),
        ("SELECT 1 FROM core.outbox_event e JOIN core.job j ON true", 0),
        ("INSERT INTO core.audit_log (id) SELECT core.current_tenant_id()", 0),
        ("INSERT INTO core.tenant (id) VALUES (1)", 1),
        ("SELECT ledger.post_journal(:id)", 1),
        ("SELECT version_num FROM core.alembic_version", 0),
        ("SELECT version_num FROM ledger.alembic_version", 1),
    ],
)
def test_the_kernel_scan_catches_violations(sql: str, count: int) -> None:
    planted = Source(Path(sources()[0].path.parent / "kernel" / "x.py"), f'"""doc: SELECT ref.x"""\nQ = """{sql}"""\n')
    assert len(kernel_violations(planted)) == count


def module_violations(source: Source) -> list[str]:
    spec = specs_by_name().get(source.owner)
    if spec is None:
        return []
    found = [f"{line}: writes {s}.{t}" for line, sql in source.sql for s, t in written_tables(sql) if s != spec.schema]
    for name in ("table", "Table"):
        for call in source.calls(name):
            schema = next((k.value for k in call.keywords if k.arg == "schema"), None)
            if schema is not None and getattr(schema, "value", None) != spec.schema:
                found.append(f"{call.lineno}: declares a table outside schema {spec.schema}")
    return [f"{source.name}:{p}" for p in found]


@pytest.mark.inv("INV-ARCH-08")
def test_no_module_writes_or_declares_foreign_tables() -> None:
    assert [p for s in sources() for p in module_violations(s)] == []


@pytest.mark.inv("INV-ARCH-08")
@pytest.mark.parametrize(
    ("code", "count"),
    [
        ('Q = "UPDATE core.company SET name = 1"', 1),
        ('Q = "INSERT INTO ledger.journal_entry (id) VALUES (1)"', 0),
        ('T = table("company", column("id"), schema="core")', 1),
        ('T = table("journal_entry", column("id"), schema="ledger")', 0),
        ('Q = "WITH x AS (DELETE FROM core.job RETURNING id) SELECT 1 FROM x"', 1),
        ('Q = "COPY core.company TO STDOUT"', 0),
        ('Q = "SELECT id FROM core.company FOR UPDATE"', 0),
    ],
)
def test_the_module_scan_catches_violations(code: str, count: int) -> None:
    planted = Source(sources()[0].path.parent / "ledger" / "infra" / "x.py", code)
    assert len(module_violations(planted)) == count
