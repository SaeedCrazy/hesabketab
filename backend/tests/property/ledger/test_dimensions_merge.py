"""ادغام مقدارهای تفصیلی همیشه تخت است (INV-LED-39): مدل ساده‌ای در کنار پایگاه داده همان نتیجه را می‌دهد."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, refusal

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.api.dimensions import DimensionService, DimensionValueCreate

DIMENSIONS = DimensionService()
SIZE = 6
# مانده به تفکیک مقدار مؤثر، همان نمایی که گزارش‌ها می‌خوانند
BY_EFFECTIVE = text(
    "SELECT v.effective_id, sum(l.debit_base) AS total FROM ledger.journal_line l"
    " JOIN ledger.v_dimension_effective v ON v.dim_value_id = l.dim2_id GROUP BY 1"
)
VALUES = text("SELECT id, merged_into_id, is_active FROM ledger.dimension_value WHERE id = ANY(:ids)")
merges = st.lists(st.tuples(st.integers(0, SIZE - 1), st.integers(0, SIZE - 1)), max_size=10)


@pytest.fixture
async def centers(books: Books) -> list[UUID]:
    """شش مرکز هزینه؛ مرکز شمارهٔ i هزینهٔ ثبت‌شدهٔ ۱۰^i دارد."""
    kind = books.dimension_type("cost_center")
    async with books.write() as uow:
        ids = [
            await DIMENSIONS.create_value(uow, DimensionValueCreate(type_id=kind, code=f"C{i}", name=f"مرکز {i}"))
            for i in range(SIZE)
        ]
    rent, sales = books.account(RENT), books.account(SALES)
    for i, center in enumerate(ids):
        amount = 10**i
        books.post(NOWRUZ_1405, [(rent, amount, 0), (sales, 0, amount)], dimensions={rent: {"dim2": center}})
    return ids


async def values(uow: UnitOfWork, ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    return {row["id"]: dict(row) for row in (await uow.session.execute(VALUES, {"ids": ids})).mappings()}


@pytest.mark.db
@pytest.mark.inv("INV-LED-39")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(steps=merges)
async def test_inv_led_39_merges_stay_flat(books: Books, centers: list[UUID], steps: list[tuple[int, int]]) -> None:
    final = list(range(SIZE))  # مقصد نهایی هر مقدار در مدل
    async with books.discard() as uow:
        for loser, winner in steps:
            target = final[winner]
            refused = await refusal(uow, DIMENSIONS.merge(uow, centers[loser], centers[winner]))
            if loser == target or final[loser] not in {loser, target}:  # در خود، حلقه، یا ادغام دوبارهٔ بازنده
                event("refused")
                assert refused is not None
                continue
            event("merged" if final[loser] == loser else "repeated")
            assert refused is None
            final = [target if goal == loser else goal for goal in final]
        await uow.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        stored = await values(uow, centers)
        for index, center in enumerate(centers):
            merged = final[index] != index
            assert stored[center]["merged_into_id"] == (centers[final[index]] if merged else None)
            assert stored[center]["is_active"] == (not merged)
        totals: dict[UUID, int] = {}
        for index, goal in enumerate(final):
            totals[centers[goal]] = totals.get(centers[goal], 0) + 10**index
        assert dict((await uow.session.execute(BY_EFFECTIVE)).tuples().all()) == totals
