"""INV-TEN-01، INV-ARCH-02: هر جدول مستأجری RLS روشن و اجباری، policy و حصار نوشتن دارد و زمینه را از kernel می‌گیرد."""

from __future__ import annotations

import pytest
from tests.support.database import Database
from tests.support.security import assert_caught, lint

pytestmark = pytest.mark.db

TABLE = "CREATE TABLE sales.zz_probe (tenant_id uuid NOT NULL, id uuid NOT NULL, UNIQUE (tenant_id, id))"


@pytest.mark.inv("INV-TEN-01", "INV-ARCH-02")
def test_every_tenant_table_has_forced_rls(db: Database) -> None:
    assert lint(db, "rls_not_enabled_or_forced", "rls_no_policy", "tenant_table_without_write_fence") == []


@pytest.mark.parametrize("problem", ["rls_not_enabled_or_forced", "rls_no_policy", "tenant_table_without_write_fence"])
def test_lint_sees_an_unprotected_table(db: Database, problem: str) -> None:
    assert_caught(db, problem, TABLE)


@pytest.mark.inv("INV-TEN-01")
def test_every_tenant_policy_compares_the_context_tenant(db: Database) -> None:
    """policy‌ای که `USING (true)` برای نقش زمان اجرا باز باشد RLS روشن را بی‌اثر می‌کند.

    شرط خواندن (`USING`) و شرط نوشتن (`WITH CHECK`) جدا سنجیده می‌شوند: یکی درست، دیگری را نمی‌پوشاند.
    """
    open_policies = """
        SELECT p.polrelid::regclass::text, p.polname
          FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
          JOIN core.data_plane_schemas() s ON s.nspname = c.relnamespace::regnamespace::text
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
         WHERE (0::oid = ANY (p.polroles) OR 'hk_app'::regrole = ANY (p.polroles) OR 'hk_readonly'::regrole = ANY (p.polroles))
           AND p.polpermissive
           AND ((p.polcmd <> 'a' AND coalesce(pg_get_expr(p.polqual, p.polrelid), '') !~ 'current_(tenant|user)_id')
             OR ((p.polcmd = 'a' OR p.polwithcheck IS NOT NULL)
                 AND coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '') !~ 'current_(tenant|user)_id'))
         ORDER BY p.polname
    """  # noqa: E501
    with db.admin() as conn:
        assert conn.execute(open_policies).fetchall() == []
        conn.execute(f"{TABLE}; ALTER TABLE sales.zz_probe ENABLE ROW LEVEL SECURITY")
        mine = "(tenant_id = core.current_tenant_id())"
        for name, rule in {
            "open_read": "FOR SELECT TO hk_app USING (true)",
            "open_read_of_all": f"TO hk_app USING (true) WITH CHECK {mine}",
            "open_write": f"FOR UPDATE TO hk_app USING {mine} WITH CHECK (true)",
            "open_insert": "FOR INSERT TO hk_app WITH CHECK (true)",
            "closed": f"TO hk_app USING {mine}",
        }.items():
            conn.execute(f"CREATE POLICY zz_{name} ON sales.zz_probe {rule}")
        caught = [str(name) for _, name in conn.execute(open_policies).fetchall()]
        assert caught == ["zz_open_insert", "zz_open_read", "zz_open_read_of_all", "zz_open_write"]
        conn.rollback()
