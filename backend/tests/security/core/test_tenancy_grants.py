"""وضعیت کسب‌وکار و حق طرح فقط از راه یک تابع عوض می‌شود و آن تابع یک صداکننده دارد (INV-TEN-10، برنامهٔ فاز ۱ §۴.۱)."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

import psycopg
import pytest
from tests.support.database import Database
from tests.support.source import Source, sources
from tests.support.tenants import SeedTenant

from hesabketab.contracts.control.v1 import RESERVED_PREFIXES, RESERVED_SLUGS

CONSTRAINT = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'tenant_slug_not_reserved'"


def calls(name: str) -> Iterator[tuple[str, str]]:
    """(پرونده، تابع) هر جایی که ثابت `name` به کار رفته است، جز تعریف و import آن."""
    for source in sources():
        for function in ast.walk(ast.parse(source.text)):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            used = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
            used |= {n.attr for n in ast.walk(function) if isinstance(n, ast.Attribute)}
            if name in used:
                yield source.name, function.name


def mentions(pattern: str) -> set[str]:
    def found(source: Source) -> bool:
        return re.search(pattern, source.text) is not None

    return {source.name for source in sources() if found(source)}


@pytest.mark.inv("INV-TEN-10")
def test_one_function_applies_a_desired_state_and_one_service_calls_it() -> None:
    assert mentions(r"core\.apply_desired_state\"") == {"core/infra/tenancy.py", "kernel/db/guc_lint.py"}
    assert set(calls("APPLY_DESIRED_STATE")) == {("core/infra/tenancy.py", "apply")}
    # سیاست پشتیبانی از سند اعمال‌شده فقط می‌خواند
    readers = {"core/infra/tenancy.py", "core/api/tenancy_state.py", "core/api/support.py"}
    assert mentions(r"\bStateRepository\b") == readers
    assert "StateRepository().current(" in next(s.text for s in sources() if s.name == "core/api/support.py")


@pytest.mark.inv("INV-SEC-06")
def test_no_setting_of_the_data_plane_names_a_private_control_key() -> None:
    """تنها کلید خصوصی صفحهٔ داده کلید `export` خود نصب است."""
    loaders = {(name, function) for name, function in calls("FileSigner") if function != "load"}
    allowed = ("cli/control.py", "platform/", "kernel/security/", "cli/hkx.py", "core/infra/export")
    assert [name for name, _ in loaders if not name.startswith(allowed)] == []
    assert not [name for name in mentions(r"SigningPurpose\.CONTROL") if name.startswith("core/infra/export")]


@pytest.mark.db
@pytest.mark.inv("INV-TEN-10")
def test_the_application_cannot_write_status_limits_or_documents(db: Database, tenant_a: SeedTenant) -> None:
    statements = (
        "UPDATE core.tenant SET status = 'active'",
        "UPDATE core.tenant SET slug = 'other'",
        "INSERT INTO core.tenant (id, slug, display_name) VALUES (uuidv7(), 'other', 'x')",
        "INSERT INTO core.tenant_entitlement (tenant_id, feature_key) VALUES (core.current_tenant_id(), 'a.b')",
        "UPDATE core.tenant_entitlement SET limit_value = 1000",
        "DELETE FROM core.tenant_entitlement",
        "UPDATE core.tenant_desired_state SET version = 1",
        "DELETE FROM core.tenant_desired_state",
        "SELECT core.purge_tenant(core.current_tenant_id(), 'x')",
        "SELECT * FROM core.import_verify(core.current_tenant_id())",
    )
    for statement in statements:
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)


@pytest.mark.db
def test_reserved_names_are_the_same_in_the_contract_and_the_database(db: Database) -> None:
    with db.admin() as conn:
        row = conn.execute(CONSTRAINT).fetchone()
    assert row is not None
    names = set(re.findall(r"'([a-z0-9-]+)'::text", str(row[0])))
    assert {n for n in names if not n.startswith("^")} == RESERVED_SLUGS
    prefixes = re.search(r"\^\(([a-z|]+)\)-", str(row[0]))
    assert prefixes is not None
    assert {f"{p}-" for p in prefixes[1].split("|")} == set(RESERVED_PREFIXES)
