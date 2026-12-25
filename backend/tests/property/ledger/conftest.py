"""دفتر یک شرکت، ساخته با قلاب‌های محصول، و فرایندی که ماژول‌ها و درگاه‌هایش مثل برنامهٔ واقعی سیم‌کشی شده‌اند."""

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
    """کدینگ `ir.general`، سال ۱۴۰۵ با دوازده دوره و سری شمارهٔ سند. ساعت: ظهر ۱ آذر ۱۴۰۵ تهران."""
    return await open_books(db, tenant_a, frozen_clock, monkeypatch)
