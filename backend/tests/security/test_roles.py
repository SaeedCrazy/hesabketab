"""INV-TEN-04، INV-ARCH-01: نقش‌های زمان اجرا نه RLS را دور می‌زنند، نه مالک چیزی‌اند و نه جدول فقط‌افزودنی را عوض
می‌کنند.
"""

from __future__ import annotations

import psycopg
import pytest
from tests.support.database import Database
from tests.support.security import assert_caught, lint

pytestmark = [pytest.mark.db, pytest.mark.serial]

RUNTIME_ROLES = ("hk_app", "hk_dispatcher", "hk_readonly", "hk_reports")


@pytest.mark.inv("INV-TEN-04", "INV-ARCH-01")
def test_runtime_roles_have_no_bypass_and_own_nothing(db: Database) -> None:
    with db.admin() as conn:
        roles = conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY (%s) AND NOT rolsuper AND NOT rolbypassrls"
            " AND NOT rolcreaterole AND NOT rolcreatedb AND NOT rolreplication ORDER BY 1",
            (list(RUNTIME_ROLES),),
        ).fetchall()
        assert [name for (name,) in roles] == sorted(RUNTIME_ROLES)
        owned = conn.execute(
            """
            SELECT 'relation', oid::regclass::text FROM pg_class WHERE relowner::regrole::text = ANY (%(roles)s)
            UNION ALL
            SELECT 'function', oid::regprocedure::text FROM pg_proc WHERE proowner::regrole::text = ANY (%(roles)s)
            UNION ALL
            SELECT 'schema', nspname FROM pg_namespace WHERE nspowner::regrole::text = ANY (%(roles)s)
            """,
            {"roles": list(RUNTIME_ROLES)},
        ).fetchall()
        assert owned == []
    assert lint(db, "app_role_privileged", "app_role_owns_relation") == []


def test_no_runtime_role_can_become_an_owner_role(db: Database) -> None:
    """عضویت در نقش مالک یا نقش definer همان دور زدن RLS از راه `SET ROLE` است."""
    with db.admin() as conn:
        memberships = conn.execute(
            """
            SELECT r.rolname, o.rolname FROM pg_roles r CROSS JOIN pg_roles o
             WHERE r.rolname = ANY (%(runtime)s) AND o.rolname <> ALL (%(runtime)s)
               AND (o.rolsuper OR o.rolbypassrls OR o.rolname LIKE 'hk\\_%%')
               AND pg_has_role(r.oid, o.oid, 'MEMBER')
            """,
            {"runtime": list(RUNTIME_ROLES)},
        ).fetchall()
        assert memberships == []


def test_lint_sees_an_owned_table_and_extra_privileges(db: Database) -> None:
    assert_caught(db, "app_role_owns_relation", "ALTER TABLE core.branch OWNER TO hk_app")
    assert_caught(db, "append_only_table_grants_update_or_delete", "GRANT UPDATE ON core.audit_log TO hk_app")
    assert_caught(db, "dispatcher_privilege_outside_allowlist", "GRANT SELECT ON core.role TO hk_dispatcher")
    assert_caught(db, "app_can_update_tenant_control_column", "GRANT UPDATE (status) ON core.tenant TO hk_app")


def test_privileges_are_least(db: Database) -> None:
    assert lint(
        db,
        "append_only_table_grants_update_or_delete",
        "dispatcher_privilege_outside_allowlist",
        "dispatcher_reads_secret_column",
        "app_can_update_tenant_control_column",
    ) == []  # fmt: skip


@pytest.mark.parametrize("statement", ["CREATE TABLE core.zz (id int)", "CREATE SCHEMA zz", "TRUNCATE core.branch"])
def test_the_application_role_cannot_change_the_schema(db: Database, statement: str) -> None:
    with db.connect("hk_app") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(statement)


def test_the_readonly_role_cannot_write(db: Database) -> None:
    with db.admin() as conn:
        writable = conn.execute(
            """
            SELECT c.oid::regclass::text FROM pg_class c
              JOIN core.data_plane_schemas() s ON s.nspname = c.relnamespace::regnamespace::text
             WHERE c.relkind IN ('r','p','v')
               AND has_table_privilege('hk_readonly', c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
            """
        ).fetchall()
    assert writable == []
