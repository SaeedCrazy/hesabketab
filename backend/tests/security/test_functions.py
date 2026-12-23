"""INV-TEN-05، INV-ARCH-04: توابع SECURITY DEFINER فقط از `deploy/ci/secdef-allowlist.toml` و با پنج شرط ۰۱ D-32."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest
from tests.support.database import Database
from tests.support.security import assert_caught, lint, planted
from tests.support.tenants import SeedTenant

pytestmark = pytest.mark.db

ALLOWLIST = Path(__file__).resolve().parents[3] / "deploy" / "ci" / "secdef-allowlist.toml"
TENANT_CHECK = re.compile(r"current_tenant_id|require_tenant|assert_tenant")
DYNAMIC_SQL = re.compile(r"\bEXECUTE\s+(format|'|\$|[a-z_]+\s*(\|\||;))", re.IGNORECASE)
DEFINERS = """
    SELECT s.nspname || '.' || p.proname, p.oid::regprocedure::text, r.rolname,
           r.rolcanlogin OR r.rolbypassrls OR r.rolsuper, coalesce(array_to_string(p.proconfig, ';'), ''),
           has_function_privilege('public', p.oid, 'EXECUTE'), has_function_privilege('hk_app', p.oid, 'EXECUTE'),
           coalesce(obj_description(p.oid, 'pg_proc'), ''), pg_get_functiondef(p.oid),
           p.prorettype = 'trigger'::regtype,
           coalesce((SELECT string_agg('NULL::' || format_type(t, NULL), ', ' ORDER BY n)
                       FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY u(t, n)), '')
      FROM pg_proc p JOIN core.data_plane_schemas() s ON s.nspname = p.pronamespace::regnamespace::text
      JOIN pg_roles r ON r.oid = p.proowner
     WHERE p.prosecdef ORDER BY 1
"""


@dataclass(frozen=True, slots=True)
class Definer:
    name: str
    signature: str
    owner: str
    privileged_owner: bool
    config: str
    public: bool
    callable_by_app: bool
    comment: str
    source: str
    is_trigger: bool
    null_arguments: str


@dataclass(frozen=True, slots=True)
class Allowed:
    owner: str
    tenant_free: bool


def allowlist() -> dict[str, Allowed]:
    entries = tomllib.loads(ALLOWLIST.read_text(encoding="utf-8"))["function"]
    return {e["name"]: Allowed(e["owner"], e["tenant_free"]) for e in entries}


def definers(conn: psycopg.Connection[tuple[object, ...]]) -> list[Definer]:
    return [Definer(*row) for row in conn.execute(DEFINERS).fetchall()]  # type: ignore[arg-type]


def problems(function: Definer, allowed: Allowed | None) -> list[str]:
    if allowed is None:
        return ["not in deploy/ci/secdef-allowlist.toml"]
    needs_tenant = not allowed.tenant_free and not function.is_trigger and function.callable_by_app
    checks = {
        f"owned by {function.owner}": function.owner != allowed.owner,
        "owner can log in or bypass RLS": function.privileged_owner,
        f"config is {function.config!r}": function.config != "search_path=pg_catalog, pg_temp",
        "executable by PUBLIC": function.public,
        "no HK_DEFINER_REVIEWED comment": not function.comment.startswith("HK_DEFINER_REVIEWED:"),
        "no comparison with the context tenant": needs_tenant and not TENANT_CHECK.search(function.source),
        "builds dynamic SQL": bool(DYNAMIC_SQL.search(function.source)),
    }
    return [text for text, broken in checks.items() if broken]


@pytest.mark.inv("INV-TEN-05", "INV-ARCH-04")
def test_security_definer_only_allowlisted_and_hardened(db: Database) -> None:
    allowed = allowlist()
    with db.admin() as conn:
        found = definers(conn)
    assert {f.signature: p for f in found if (p := problems(f, allowed.get(f.name)))} == {}
    assert {f.name for f in found} == set(allowed), "the allowlist names functions that no longer exist"
    assert lint(
        db,
        "security_definer_not_reviewed",
        "security_definer_without_search_path",
        "security_definer_owned_by_privileged_role",
    ) == []  # fmt: skip


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ("ALTER FUNCTION core.number_next(uuid, date) OWNER TO postgres", "owner can log in or bypass RLS"),
        ("ALTER FUNCTION core.number_next(uuid, date) SET search_path = core", "config is"),
        ("ALTER FUNCTION core.number_next(uuid, date) SET role = 'postgres'", "config is"),
        ("GRANT EXECUTE ON FUNCTION core.number_next(uuid, date) TO PUBLIC", "executable by PUBLIC"),
        ("COMMENT ON FUNCTION core.number_next(uuid, date) IS 'x'", "no HK_DEFINER_REVIEWED comment"),
    ],
)
def test_the_check_sees_a_softened_function(db: Database, change: str, problem: str) -> None:
    with db.admin() as conn:
        name = conn.execute("SELECT oid::regprocedure::text FROM pg_proc WHERE proname = 'number_next'").fetchone()
    assert name is not None
    with planted(db, change.replace("core.number_next(uuid, date)", str(name[0]))) as conn:
        function = next(f for f in definers(conn) if f.name == "core.number_next")
    assert any(p.startswith(problem) for p in problems(function, allowlist()["core.number_next"]))


def test_a_new_definer_function_needs_the_allowlist(db: Database) -> None:
    body = "RETURNS bigint LANGUAGE sql SECURITY DEFINER AS 'SELECT count(*) FROM core.company'"
    with planted(db, f"CREATE FUNCTION sales.zz_probe() {body}") as conn:
        assert [f.name for f in definers(conn) if problems(f, allowlist().get(f.name))] == ["sales.zz_probe"]
    assert_caught(db, "security_definer_not_reviewed", f"CREATE FUNCTION sales.zz_probe() {body}")


@pytest.mark.inv("INV-ARCH-04")
def test_definer_functions_give_nothing_without_a_tenant(db: Database, tenant_a: SeedTenant) -> None:
    """بی زمینهٔ مستأجر، هر تابع definer که برنامه می‌تواند صدا بزند خطا می‌دهد یا هیچ برمی‌گرداند."""
    allowed = allowlist()
    with db.admin() as conn:
        callable_by_app = [f for f in definers(conn) if f.callable_by_app and not f.is_trigger]
    assert {"core.number_next", "ledger.rebuild_balance_buckets"} <= {f.name for f in callable_by_app}
    leaked: dict[str, object] = {}
    for function in callable_by_app:
        if allowed[function.name].tenant_free:
            continue
        with db.connect("hk_app") as conn:
            try:
                rows = conn.execute(f"SELECT * FROM {function.name}({function.null_arguments})").fetchall()
            except psycopg.Error:
                continue
            if any(value not in {None, "", 0} for row in rows for value in row):
                leaked[function.signature] = rows
    assert leaked == {}
