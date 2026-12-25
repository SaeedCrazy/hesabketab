"""دفتر یک شرکت برای اندازه‌گیری، ساخته با همان قلاب‌های محصول."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.ledger import Books, open_books
from tests.support.tenancy import wired
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.engine import DbRouter


@pytest.fixture
def modules() -> Iterator[None]:
    with wired():
        yield


@pytest.fixture
async def books(
    modules: None,
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    frozen_clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
) -> Books:
    """کدینگ `ir.general` و سال ۱۴۰۵ با دوازده دوره."""
    return await open_books(db, tenant_a, frozen_clock, monkeypatch)
