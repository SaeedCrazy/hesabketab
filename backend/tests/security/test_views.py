"""INV-TEN-06، INV-ARCH-03: هر ویو `security_invoker` است و هیچ ویوی مادی روی دادهٔ مستأجر نیست (۰۱ D-32)."""

from __future__ import annotations

import pytest
from tests.support.database import Database
from tests.support.security import assert_caught, lint

pytestmark = pytest.mark.db


@pytest.mark.inv("INV-TEN-06", "INV-ARCH-03")
def test_views_are_security_invoker(db: Database) -> None:
    assert lint(db, "view_without_security_invoker") == []
    assert_caught(db, "view_without_security_invoker", "CREATE VIEW ledger.zz_v AS SELECT * FROM core.company")


@pytest.mark.inv("INV-TEN-06", "INV-ARCH-03")
def test_no_materialized_views_on_tenant_schemas(db: Database) -> None:
    assert lint(db, "materialized_view_on_tenant_data") == []
    assert_caught(
        db, "materialized_view_on_tenant_data", "CREATE MATERIALIZED VIEW ledger.zz_mv AS SELECT * FROM core.company"
    )
