"""نرخ ارز: ورود دستی و گروهی، نوع پیش‌فرض، نرخ کهنه و نرخ آینده (INV-LED-37)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from pydantic import ValidationError
from tests.support.concurrency import failures, race
from tests.support.ledger import END_1405, NOWRUZ_1405, Books, add_company, fields, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.company import CompanyConfigPatch, CompanyConfigService
from hesabketab.ledger.api.rates import (
    ExchangeRateIn,
    FxRateService,
    RateImportIn,
    RateImportOut,
    RateTypeIn,
    RateTypeOut,
    RateTypePatch,
)

pytestmark = pytest.mark.db
RATES = FxRateService()
DAY = date(2026, 11, 20)


async def rate(books: Books, on: date, value: str, currency: str = "USD", kind: str = "official") -> None:
    async with books.write() as uow:
        await RATES.set_rate(uow, kind, currency, on, Decimal(value))


async def missing(books: Books, on: date, currency: str = "USD", kind: str | None = None) -> object:
    """آخرین نرخ گفته‌شده در خطای «نرخ نیست»."""
    async with books.write() as uow:
        refused = await refusal(uow, RATES.convert(uow, books.company_id, Decimal(1), currency, on, kind))
    assert refused is not None
    assert (refused.code, refused.params["currency"]) == (ErrorCode.LEDGER_FX_RATE_MISSING, currency)
    return refused.params["last_rate_date"]


async def rial(books: Books, amount: str, on: date, currency: str = "USD", kind: str | None = None) -> Decimal:
    async with books.read() as uow:
        return (await RATES.convert(uow, books.company_id, Decimal(amount), currency, on, kind)).base


# ---------------------------------------------------------------- تبدیل


@pytest.mark.inv("INV-LED-37")
async def test_inv_led_37_the_latest_rate_on_or_before_the_day(books: Books) -> None:
    await rate(books, DAY, "1000000")
    await rate(books, DAY + timedelta(days=3), "1100000.5")
    assert await rial(books, "2.5", DAY) == Decimal(2_500_000)
    assert await rial(books, "2.5", DAY + timedelta(days=2)) == Decimal(2_500_000)
    assert await rial(books, "1", DAY + timedelta(days=3)) == Decimal(1_100_001)  # نیم ریال رو به بالا
    assert await rial(books, "-1", DAY + timedelta(days=3)) == Decimal(-1_100_001)
    assert await rial(books, "7", DAY, "IRR") == Decimal(7)  # ارز پایه نرخ نمی‌خواهد


@pytest.mark.inv("INV-LED-37")
async def test_inv_led_37_no_rate_is_an_error(books: Books) -> None:
    """نرخ فردا، نرخ ارز دیگر، نوع نرخ دیگر و نرخ کهنه هیچ کدام بی‌صدا جای نرخ امروز نمی‌نشیند."""
    assert await missing(books, DAY) is None
    await rate(books, DAY, "1000000")
    assert await missing(books, DAY - timedelta(days=1)) is None  # نرخ آینده
    assert await missing(books, DAY, "EUR") is None
    [kind] = books.rows("SELECT * FROM ledger.rate_type WHERE code = 'official' AND tenant_id = %s", books.tenant.id)
    edge = DAY + timedelta(days=kind["max_staleness_days"])
    assert await rial(books, "1", edge) == Decimal(1_000_000)
    assert await missing(books, edge + timedelta(days=1)) == DAY.isoformat()
    assert await missing(books, DAY, kind="no_such_type") is None


async def test_the_type_of_the_company_then_of_the_business(books: Books) -> None:
    async with books.write() as uow:
        market = await RATES.create_type(uow, RateTypeIn(code="market", name="بازار"))
    await rate(books, DAY, "1000000")
    await rate(books, DAY, "1500000", kind="market")
    assert await rial(books, "1", DAY) == Decimal(1_000_000)
    assert await rial(books, "1", DAY, kind="market") == Decimal(1_500_000)
    config = CompanyConfigService()
    async with books.write() as uow:
        now = await config.get(uow, books.company_id)
        await config.update(uow, books.company_id, CompanyConfigPatch(default_rate_type_id=market.id), now.row_version)
    assert await rial(books, "1", DAY) == Decimal(1_500_000)
    async with books.write() as uow:
        await RATES.update_type(uow, market.id, RateTypePatch(is_active=False), market.row_version)
    assert await missing(books, DAY) is None  # نوع خاموش خطاست، نه نرخ نوعی دیگر


async def test_the_currency_of_the_books_of_that_day(books: Books) -> None:
    """شرکتی با دفتر دلاری: یورو به دلار و با سنت گرد می‌شود، نه با ریال."""
    other = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    with other.session() as conn:
        conn.execute("UPDATE core.company SET base_currency = 'USD' WHERE id = %s", (other.company_id,))
    async with other.write() as uow:
        await FiscalCalendarService().create_first_year(uow, other.company_id, 1405)
        await RATES.set_rate(uow, "official", "EUR", DAY, Decimal("1.0835"), base_currency="USD")
    assert await rial(other, "10.03", DAY, "EUR") == Decimal("10.87")
    assert await missing(books, DAY, "EUR") is None
    assert tuple(other.years()[0][k] for k in ("start_date", "end_date")) == (NOWRUZ_1405, END_1405)


# ---------------------------------------------------------------- ورود نرخ


async def test_a_corrected_rate_keeps_the_old_one_in_the_audit(books: Books) -> None:
    await rate(books, DAY, "1000000")
    await rate(books, DAY, "1000500")
    [kept] = stored(books)
    assert (kept["rate"], kept["source"], kept["entered_by"]) == (
        Decimal(1_000_500), "manual", books.tenant.owner.user_id,
    )  # fmt: skip
    changes = [a["details"]["rates"][0]["rate"] for a in books.audits("ledger.exchange_rate.set")]
    assert [[None if v is None else Decimal(v) for v in change] for change in changes] == [
        [None, Decimal(1_000_000)], [Decimal(1_000_000), Decimal(1_000_500)],
    ]  # fmt: skip


def stored(books: Books) -> list[dict[str, Any]]:
    return books.rows("SELECT * FROM ledger.exchange_rate WHERE tenant_id = %s", books.tenant.id)


def row(currency: str, on: date, value: str, **values: Any) -> ExchangeRateIn:
    return ExchangeRateIn.model_validate(
        {"rate_type": "official", "currency": currency, "rate_date": on, "rate": Decimal(value)} | values
    )


async def test_an_import_is_all_or_nothing(books: Books) -> None:
    await rate(books, DAY, "1000000")
    bad = [
        row("USD", DAY, "1"), row("USD", DAY, "2"), row("ZZZ", DAY, "3"), row("IRR", DAY, "4"),
        row("EUR", DAY, "5", rate_type="nothing"), row("EUR", DAY, "6"),
    ]  # fmt: skip
    async with books.write() as uow:
        refused = await refusal(uow, RATES.import_rates(uow, RateImportIn(rates=bad)))
        assert refused is not None
        assert [(e.pointer, e.code) for e in fields(refused)] == [
            ("/rates/1/rate_date", ErrorCode.CONFLICT_DUPLICATE),
            ("/rates/2/currency", ErrorCode.REFERENCE_NOT_FOUND),
            ("/rates/3/currency", ErrorCode.VALIDATION_INVALID),
            ("/rates/4/rate_type", ErrorCode.REFERENCE_NOT_FOUND),
        ]
    assert [r["rate"] for r in stored(books)] == [Decimal(1_000_000)]
    good = [row("USD", DAY, "1000001"), row("EUR", DAY, "1200000"), row("USD", DAY + timedelta(days=1), "1000002")]
    async with books.write() as uow:
        assert await RATES.import_rates(uow, RateImportIn(rates=good)) == RateImportOut(added=2, replaced=1)
    assert await rial(books, "1", DAY) == Decimal(1_000_001)


async def test_a_year_of_rates_in_one_import(books: Books) -> None:
    """هزار سطر در یک درخواست، و ممیزی همهٔ آن‌ها را دارد."""
    rows = [row("USD", DAY - timedelta(days=n), str(1_000_000 + n)) for n in range(1000)]
    async with books.write() as uow:
        assert (await RATES.import_rates(uow, RateImportIn(rates=rows))).added == 1000
    audits = books.audits("ledger.exchange_rate.set")
    assert sum(len(a["details"]["rates"]) for a in audits) == 1000
    with pytest.raises(ValidationError):
        RateImportIn(rates=[*rows, rows[0]])


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "1e30"])
def test_a_rate_is_a_positive_number(value: str) -> None:
    with pytest.raises(ValidationError):
        row("USD", DAY, value)


async def test_two_people_enter_the_rate_of_one_day(books: Books) -> None:
    results = await race(5, lambda i: rate(books, DAY, str(1_000_000 + i)))
    assert not failures(results)
    [kept] = stored(books)
    assert kept["row_version"] == 5
    # زنجیرهٔ ممیزی بی‌شکاف: مقدار پیشین هر ردیف همان است که نفر قبل گذاشته بود
    chain = {
        None if old is None else Decimal(old): Decimal(new)
        for old, new in (a["details"]["rates"][0]["rate"] for a in books.audits("ledger.exchange_rate.set"))
    }
    assert len(chain) == 5
    path = [chain[None]]
    while path[-1] in chain:
        path.append(chain[path[-1]])
    assert (len(path), path[-1]) == (5, kept["rate"])


async def test_two_imports_of_the_same_days_in_opposite_order(books: Books) -> None:
    """هر کدام ردیفی را دارد که دیگری می‌خواهد؛ باید پشت سر هم انجام شوند، نه بن‌بست."""
    days = [DAY - timedelta(days=n) for n in range(300)]

    async def load(index: int) -> RateImportOut:
        rates = [
            ExchangeRateIn(rate_type="official", currency="USD", rate_date=day, rate=Decimal(1_000_000 + index))
            for day in (days if index % 2 else reversed(days))
        ]
        async with books.write() as uow:
            return await RATES.import_rates(uow, RateImportIn(rates=rates))

    results = await race(4, load)
    assert not failures(results)
    counts = sorted((r.added, r.replaced) for r in results if isinstance(r, RateImportOut))
    assert counts == [(0, 300), (0, 300), (0, 300), (300, 0)]
    assert len({row["rate"] for row in stored(books)}) == 1  # نرخ همهٔ روزها از یک نفر است


# ---------------------------------------------------------------- نوع نرخ


async def test_a_business_always_has_one_default_type(books: Books) -> None:
    [official] = books.rows("SELECT * FROM ledger.rate_type WHERE is_default AND tenant_id = %s", books.tenant.id)

    async def make(index: int) -> RateTypeOut:
        async with books.write() as uow:
            return await RATES.create_type(uow, RateTypeIn(code=f"market_{index}", name="بازار", is_default=True))

    results = await race(4, make)
    assert not failures(results)
    defaults = "SELECT code FROM ledger.rate_type WHERE is_default AND tenant_id = %s"
    [current] = books.rows(defaults, books.tenant.id)
    assert current["code"] != official["code"]
    chosen = next(r for r in results if isinstance(r, RateTypeOut) and r.code == current["code"])
    async with books.write() as uow:
        for patch, pointer in (
            (RateTypePatch(is_default=False), "/is_default"), (RateTypePatch(is_active=False), "/is_active"),
        ):  # fmt: skip
            refused = await refusal(uow, RATES.update_type(uow, chosen.id, patch, chosen.row_version))
            assert refused is not None
            assert [e.pointer for e in fields(refused)] == [pointer]
        [now] = [r for r in results if isinstance(r, RateTypeOut) and r.code != current["code"]][:1]
        [stored] = books.rows("SELECT row_version FROM ledger.rate_type WHERE id = %s", now.id)
        await RATES.update_type(uow, now.id, RateTypePatch(is_default=True), stored["row_version"])
    assert [r["code"] for r in books.rows(defaults, books.tenant.id)] == [now.code]


async def test_a_type_code_exists_once(books: Books) -> None:
    async with books.write() as uow:
        refused = await refusal(uow, RATES.create_type(uow, RateTypeIn(code="official", name="رسمی")))
    assert isinstance(refused, ProblemError)
    assert refused.code is ErrorCode.LEDGER_FX_DUPLICATE_RATE_TYPE


async def test_the_database_refuses_a_rate_of_zero(books: Books) -> None:
    [kind] = books.rows("SELECT id FROM ledger.rate_type WHERE is_default AND tenant_id = %s", books.tenant.id)
    with pytest.raises(psycopg.errors.CheckViolation), books.session() as conn:
        conn.execute(
            "INSERT INTO ledger.exchange_rate"
            " (tenant_id, rate_type_id, currency, base_currency, rate_date, rate, source)"
            " VALUES (%s, %s, 'USD', 'IRR', %s, 0, 'manual')",
            (books.tenant.id, kind["id"], DAY),
        )


# ---------------------------------------------------------------- تاریخ اشتباه


async def test_a_rate_of_a_mistyped_day_is_refused(books: Books) -> None:
    """«۱۴۰۵» که میلادی خوانده شود؛ چنین نرخی هیچ‌وقت پیدا نمی‌شد یا کهنه شمرده می‌شد."""
    days = [date(1405, 9, 1), DAY, date(1921, 3, 20), date(2122, 3, 21), date(9999, 12, 31)]
    rates = [ExchangeRateIn(rate_type="official", currency="USD", rate_date=day, rate=Decimal(10)) for day in days]
    async with books.write() as uow:
        refused = await refusal(uow, RATES.import_rates(uow, RateImportIn(rates=rates)))
        assert [(e.pointer, e.code) for e in fields(refused)] == [
            (f"/rates/{index}/rate_date", ErrorCode.VALIDATION_RANGE) for index in (0, 2, 3, 4)
        ]
        refused = await refusal(uow, RATES.record(uow, rates[0]))
        assert [e.pointer for e in fields(refused)] == ["/rate_date"]
    assert stored(books) == []
    await rate(books, date(1921, 3, 21), "10")
    await rate(books, date(2122, 3, 20), "10")
