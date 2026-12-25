"""فهرست «کارهای مانده» از همان سنجشی می‌آید که ثبت سند را نگه می‌دارد، و همیشه با تاریخ تهران (INV-LED-50)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.ledger import SALES, Books, at_tehran, open_books, refusal
from tests.support.tenants import SeedTenant

from hesabketab.core.api import ReadinessService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api.mapping import MappingResolveIn, MappingService

pytestmark = pytest.mark.db
MAPPING = MappingService()
REVENUE = "sales.revenue"
RULE = " WHERE company_id = %s AND posting_key = 'sales.revenue'"
ACCOUNT = " WHERE company_id = %s AND code = '6101'"
ENDED = "UPDATE ledger.posting_rule SET valid_to = '2027-03-20'" + RULE


def broken(books: Books, sql: str, *params: Any) -> None:
    """حالتی که هیچ راه برنامه به آن نمی‌رسد (بازگردانی ناقص، دادهٔ قدیمی)؛ تریگرها خاموش‌اند."""
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(sql, params)


@pytest.mark.inv("INV-LED-50")
@pytest.mark.parametrize(
    ("change", "problem", "detail"),
    [
        ("DELETE FROM ledger.posting_rule" + RULE, "unmapped", "2026-03-21"),
        (ENDED, "mapping_gap", "2027-03-21"),
        ("UPDATE ledger.account SET is_active = false" + ACCOUNT, "account_inactive", SALES),
        ("UPDATE ledger.account SET kind = 'group'" + ACCOUNT, "account_not_postable", SALES),
        ("UPDATE ledger.account SET account_type = 'asset'" + ACCOUNT, "account_type_mismatch", SALES),
    ],
)  # fmt: skip
async def test_inv_led_50_what_is_wrong_is_said_once(books: Books, change: str, problem: str, detail: str) -> None:
    broken(books, change, books.company_id)
    async with books.read() as uow:
        [task] = await MAPPING.readiness(uow, books.company_id, keys=[REVENUE])
        assert (task.posting_key, task.owner_module, task.problem, task.detail) == (REVENUE, "sales", problem, detail)
        usable = problem in {"unmapped", "mapping_gap"}  # حساب خراب پیشنهاد نمی‌شود
        assert task.suggested_account_code == (SALES if usable else None)
        # بی کلید: همان کار در فهرست کارهای مانده و صفحهٔ راه‌اندازی هم هست
        assert REVENUE in {t.posting_key for t in await MAPPING.readiness(uow, books.company_id)}
        assert REVENUE in {m.posting_key for m in await MAPPING.coverage(uow, books.company_id)}
        assert [t.code for t in await ReadinessService().setup_tasks(uow, books.company_id)] == ["ledger.mapping"]


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_required_key_stops_every_operation(books: Books) -> None:
    broken(
        books,
        "DELETE FROM ledger.posting_rule WHERE company_id = %s AND posting_key = 'ledger.rounding'",
        books.company_id,
    )
    async with books.read() as uow:
        for modules in (["sales"], ["treasury"], None):
            tasks = await MAPPING.readiness(uow, books.company_id, modules=modules)
            assert [task.posting_key for task in tasks] == ["ledger.rounding"]
    async with books.write() as uow:
        refused = await refusal(uow, MAPPING.enable_module(uow, books.company_id, "sales"))
        assert refused is None or refused.params["keys"] == ["ledger.rounding"]


@pytest.mark.inv("INV-LED-50")
@pytest.mark.parametrize(
    ("moment", "missing"),
    [
        # ۲۱:۰۰ UTC هنوز ۲۰ مارس لندن است ولی در تهران اول فروردین آغاز شده؛ قاعده دیروزِ تهران پایان گرفته
        (datetime(2027, 3, 20, 20, 29, tzinfo=UTC), "2027-03-21"),
        (datetime(2027, 3, 20, 21, 0, tzinfo=UTC), "2027-03-21"),
    ],
)
async def test_inv_led_50_the_day_is_the_day_in_tehran(
    modules: None, db: Database, db_router: DbRouter, tenant_b: SeedTenant, frozen_clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch, moment: datetime, missing: str,
) -> None:  # fmt: skip
    books = await open_books(db, tenant_b, frozen_clock, monkeypatch)
    broken(books, ENDED, books.company_id)
    books.finalize(None, status="closed")  # سال باز نیست، پس فقط از امروز به بعد حساب لازم است
    frozen_clock.set(moment)
    at_tehran(frozen_clock, monkeypatch)
    async with books.write() as uow:
        [task] = await MAPPING.readiness(uow, books.company_id, keys=[REVENUE])
        midnight_passed = moment.hour == 21
        assert (task.problem, task.detail) == ("unmapped" if midnight_passed else "mapping_gap", missing)
        [gap] = await MAPPING.coverage(uow, books.company_id, keys=[REVENUE])
        assert (gap.problem, gap.detail) == (task.problem, task.detail)
        refused = await refusal(uow, MAPPING.explain(uow, books.company_id, MappingResolveIn(posting_key=REVENUE)))
        assert (refused is not None) == midnight_passed
        if refused is not None:
            assert refused.code is ErrorCode.LEDGER_MAPPING_MISSING
            assert refused.params["date"] == date(2027, 3, 21).isoformat()
