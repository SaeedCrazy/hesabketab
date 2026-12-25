"""سرعت ثبت سند (برنامهٔ فاز ۱، S10). نام فایل `bench_` است، پس فقط با نام بردن اجرا می‌شود:

    uv run pytest backend/tests/perf/ledger/bench_post_throughput.py -q

هدف: دست‌کم ۱۰۰ سند پنج‌سطری در ثانیه برای یک شرکت با ۸ اتصال هم‌زمان، و صدک ۹۵ سند ده‌هزارسطری زیر ۲ ثانیه. همهٔ سندهای یک
شرکت پشت ردیف شمارهٔ عطف صف می‌کشند، پس همین عدد سقف هر شرکت است و شرکت‌ها از هم مستقل‌اند.

هشت اتصال هم در یک فرایند و هم پخش میان چهار فرایند سنجیده می‌شود: هر فرایند پایتون یک هسته دارد و یک فرایند تنها ممکن
است سرعت خودش را نشان دهد، نه سرعت دفتر را.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from decimal import Decimal
from statistics import median, quantiles
from time import perf_counter, time

import pytest
from tests.support.fake_module import keyed, line, request
from tests.support.ledger import RENT, SALES, Books
from tests.support.tenancy import wired

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import configure_db_router
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings
from hesabketab.ledger.api.posting import LedgerPostingService, PostingRequest

pytestmark = [pytest.mark.db, pytest.mark.serial]
DAY = date(2026, 11, 20)
CONNECTIONS, PER_CONNECTION, WARM_UP = 8, 100, 15
PER_SECOND = 100.0
LONG_LINES, LONG_ROUNDS, LONG_SECONDS = 10_000, 20, 2.0
LEDGER = LedgerPostingService()


def sale(books: Books, amount: int) -> PostingRequest:
    """سند پنج‌سطری فروش و هزینه، نیمی با حساب و نیمی با کلید نگاشت."""
    net = Decimal(amount)
    return request(
        books.company_id,
        DAY,
        [
            line(books.account("1305"), debit=net * 110 / 100),
            keyed("sales.revenue", credit=net),
            keyed("tax.vat_payable", credit=net * 10 / 100),
            keyed("inventory.cogs", debit=net * 60 / 100),
            line(books.account("3207"), credit=net * 60 / 100),
        ],
    )


async def _load(books: Books, connections: int, start_at: float) -> tuple[float, float, list[float]]:
    """آغاز، پایان و زمان تک‌تک سندها پس از گرم شدن اتصال‌ها."""
    took: list[float] = []

    async def post(requests: list[PostingRequest]) -> None:
        for req in requests:
            start = perf_counter()
            async with books.write() as uow:
                await LEDGER.post(uow, req)
            took.append(perf_counter() - start)

    def batch(size: int) -> list[PostingRequest]:
        return [sale(books, 1000 + 10 * i) for i in range(size)]

    await asyncio.gather(*(post(batch(WARM_UP)) for _ in range(connections)))
    took.clear()
    ready = [batch(PER_CONNECTION) for _ in range(connections)]
    await asyncio.sleep(max(0.0, start_at - time()))
    began = time()
    await asyncio.gather(*(post(requests) for requests in ready))
    return began, time(), took


def _process(books: Books, connections: int, start_at: float) -> tuple[float, float, list[float]]:
    """یک فرایند سرور با سیم‌کشی خودش."""

    async def run() -> tuple[float, float, list[float]]:
        router = DbRouter(_settings(books))
        configure_db_router(router)
        try:
            return await _load(books, connections, start_at)
        finally:
            await router.dispose()

    with wired():
        return asyncio.run(run())


def _settings(books: Books) -> Settings:
    os.environ["HK_T_APP_DSN"] = books.db.dsn("hk_app")
    os.environ["HK_T_DISPATCHER_DSN"] = books.db.dsn("hk_dispatcher")
    primary, dispatcher = SecretRef.parse("env://HK_T_APP_DSN"), SecretRef.parse("env://HK_T_DISPATCHER_DSN")
    return Settings(
        deployment="test",
        plane=Plane.DATA,
        role=Role.API,
        db=DbSettings(url_primary=primary, url_dispatcher=dispatcher),
    )


async def test_vouchers_per_second_of_one_company(books: Books, capsys: pytest.CaptureFixture[str]) -> None:
    rates = []
    for processes in (1, 4):
        start_at = time() + 15
        loop = asyncio.get_running_loop()
        with ProcessPoolExecutor(processes, mp_context=multiprocessing.get_context("spawn")) as pool:
            parts = await asyncio.gather(
                *(
                    loop.run_in_executor(pool, _process, books, CONNECTIONS // processes, start_at)
                    for _ in range(processes)
                )
            )
        seconds = max(end for _, end, _ in parts) - min(begin for begin, _, _ in parts)
        took = [value for _, _, values in parts for value in values]
        rates.append(len(took) / seconds)
        _report(
            capsys,
            f"{len(took)} five-line vouchers, {CONNECTIONS} connections in {processes} process(es):"
            f" {rates[-1]:.0f}/s, p95 {_p95(took) * 1000:.0f} ms",
        )
    assert max(rates) >= PER_SECOND


async def test_a_ten_thousand_line_voucher(books: Books, capsys: pytest.CaptureFixture[str]) -> None:
    rent, sales = books.account(RENT), books.account(SALES)
    lines = [line(rent, debit=10 + i) if i % 2 == 0 else line(sales, credit=9 + i) for i in range(LONG_LINES)]
    took: list[float] = []
    posted: list[float] = []
    for _ in range(LONG_ROUNDS):
        req = request(books.company_id, DAY, lines)
        start = perf_counter()  # با COMMIT: تراز بودن سند همان‌جا دوباره سنجیده می‌شود
        async with books.write() as uow:
            await LEDGER.post(uow, req)
            posted.append(perf_counter() - start)
        took.append(perf_counter() - start)
    _report(
        capsys,
        f"{LONG_LINES} lines with COMMIT: median {median(took):.2f} s, p95 {_p95(took):.2f} s"
        f" (without COMMIT: median {median(posted):.2f} s)",
    )
    assert _p95(took) < LONG_SECONDS


def _p95(values: list[float]) -> float:
    return quantiles(values, n=20)[-1]


def _report(capsys: pytest.CaptureFixture[str], text: str) -> None:
    with capsys.disabled():
        sys.stdout.write(f"\n{text}\n")
