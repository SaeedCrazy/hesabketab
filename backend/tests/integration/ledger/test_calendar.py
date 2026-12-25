"""سال مالی: پیوستگی، سال کوتاه، سال غیرفروردینی، ارز پایه و کد دفاتر (INV-LED-17، INV-LED-18، INV-LED-47)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.clock import FrozenClock
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.ledger import END_1405, NOWRUZ_1405, RENT, SALES, Books, add_company, fields, open_books, refusal
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import FiscalCalendarService, FiscalYearQuery
from hesabketab.ledger.domain.calendar import PeriodPlan

pytestmark = pytest.mark.db
CALENDAR = FiscalCalendarService()


async def year(books: Books, code: str, start: date, end: date, scheme: Any = "jalali_month", **values: Any) -> UUID:
    async with books.write() as uow:
        return await CALENDAR.create_year(
            uow, books.company_id, code=code, start=start, end=end, scheme=scheme, **values
        )


def second_company(books: Books) -> Books:
    """شرکتی بی کدینگ و بی سال مالی."""
    return Books(books.db, books.tenant, add_company(books.db, books.tenant))


@pytest.mark.inv("INV-LED-17")
async def test_inv_led_17_the_next_year_starts_the_day_after(books: Books) -> None:
    """سال ۱۴۰۶ از فردای ۲۹ اسفند ۱۴۰۵؛ سال با فاصله، هم‌پوشان یا پیش از نخستین سال رد می‌شود."""
    tomorrow = END_1405 + timedelta(days=1)
    async with books.write() as uow:
        for start in (tomorrow + timedelta(days=1), END_1405, date(2025, 3, 21)):
            refused = await refusal(
                uow, CALENDAR.create_year(uow, books.company_id, code="x", start=start,
                                          end=start + timedelta(days=364), scheme="jalali_month"),
            )  # fmt: skip
            assert refused is not None
            assert (refused.code, refused.params) == (
                ErrorCode.LEDGER_FISCAL_YEAR_NOT_CONTINUOUS, {"expected_start": tomorrow.isoformat()},
            )  # fmt: skip
    added = await year(books, "1406", tomorrow, date(2028, 3, 19))
    rows = {row["id"]: row for row in books.years()}
    assert rows[added]["previous_year_id"] == next(i for i in rows if i != added)
    assert [p["name"] for p in books.periods(1)][-1] == "اسفند"


@pytest.mark.inv("INV-LED-17")
@pytest.mark.parametrize(
    ("start", "end", "pointer"),
    [
        (date(1405, 1, 1), date(1405, 12, 29), "/start_date"),  # تاریخ شمسی به جای میلادی
        (date(1921, 3, 20), date(1922, 3, 21), "/start_date"),  # یک روز پیش از ۱۳۰۰
        (date(2122, 3, 21), date(2123, 3, 20), "/start_date"),
        (date(2121, 6, 1), date(2122, 3, 21), "/end_date"),  # یک روز پس از ۱۵۰۰
        (date(9999, 1, 1), date(9999, 12, 31), "/start_date"),
    ],
)
async def test_inv_led_17_a_mistyped_year_is_refused(books: Books, start: date, end: date, pointer: str) -> None:
    empty = second_company(books)
    async with books.write() as uow:
        refused = await refusal(
            uow, CALENDAR.create_year(uow, empty.company_id, code="x", start=start, end=end, scheme="jalali_month")
        )
        assert [(e.pointer, e.code) for e in fields(refused)] == [(pointer, ErrorCode.VALIDATION_RANGE)]


async def test_the_first_and_the_last_year_of_the_calendar(books: Books) -> None:
    for jy in (1300, 1500):
        company = second_company(books)
        async with books.write() as uow:
            await CALENDAR.create_first_year(uow, company.company_id, jy)
        assert len(company.periods()) == 12


@pytest.mark.inv("INV-LED-17")
async def test_inv_led_17_two_people_open_the_next_year(books: Books) -> None:
    start = END_1405 + timedelta(days=1)
    results = await race(4, lambda i: year(books, f"1406-{i}", start, date(2028, 3, 19)))
    codes = {e.code for e in failures(results) if isinstance(e, ProblemError)}
    assert (len(failures(results)), codes) == (3, {ErrorCode.LEDGER_FISCAL_YEAR_NOT_CONTINUOUS})
    assert len(books.years()) == 2


@pytest.mark.inv("INV-LED-18")
async def test_inv_led_18_a_company_born_in_the_middle_of_a_month(books: Books) -> None:
    """شرکتی که ۱۵ مرداد ۱۴۰۵ ثبت شده: دورهٔ یکم هفده روز، آخرین دوره اسفند، و سال بعد کامل."""
    short = second_company(books)
    await year(short, "1405", date(2026, 8, 6), END_1405)
    periods = short.periods()
    assert [p["name"] for p in periods] == ["مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
    assert (periods[0]["start_date"], periods[0]["end_date"]) == (date(2026, 8, 6), date(2026, 8, 22))
    assert periods[1]["start_date"] == date(2026, 8, 23)  # اول شهریور
    await year(short, "1406", END_1405 + timedelta(days=1), date(2028, 3, 19))
    assert len(short.periods(1)) == 12


@pytest.mark.inv("INV-LED-18")
async def test_inv_led_18_a_year_from_mehr_to_shahrivar(books: Books) -> None:
    """سال مالی مدرسه: اول مهر ۱۴۰۳ تا ۳۱ شهریور ۱۴۰۴ با اسفند ۳۰روزه در میان."""
    school = second_company(books)
    await year(school, "1403-1404", date(2024, 9, 22), date(2025, 9, 22))
    periods = school.periods()
    assert [p["name"] for p in periods][:7] == [
        "مهر ۱۴۰۳", "آبان ۱۴۰۳", "آذر ۱۴۰۳", "دی ۱۴۰۳", "بهمن ۱۴۰۳", "اسفند ۱۴۰۳", "فروردین ۱۴۰۴",
    ]  # fmt: skip
    esfand = periods[5]
    assert ((esfand["end_date"] - esfand["start_date"]).days + 1, esfand["end_date"]) == (30, date(2025, 3, 20))
    assert len(periods) == 12
    quarters = second_company(books)
    await year(quarters, "1403-1404", date(2024, 9, 22), date(2025, 9, 22), "jalali_quarter")
    assert [p["start_date"] for p in quarters.periods()] == [
        date(2024, 9, 22), date(2024, 12, 21), date(2025, 3, 21), date(2025, 6, 22),
    ]  # fmt: skip


@pytest.mark.inv("INV-LED-18")
async def test_inv_led_18_custom_periods_cover_the_year(books: Books) -> None:
    own = second_company(books)
    start, middle, end = date(2026, 1, 1), date(2026, 7, 1), date(2026, 12, 31)
    good = [PeriodPlan("نیمهٔ یکم", start, middle - timedelta(days=1)), PeriodPlan("نیمهٔ دوم", middle, end)]
    hole = [good[0], PeriodPlan("نیمهٔ دوم", middle + timedelta(days=1), end)]
    async with own.write() as uow:
        cases: list[tuple[Any, Any, str]] = [
            ("custom", hole, "/periods/1"), ("custom", None, "/periods"), ("jalali_month", good, "/periods"),
        ]  # fmt: skip
        for scheme, plans, pointer in cases:
            refused = await refusal(
                uow, CALENDAR.create_year(uow, own.company_id, code="2026", start=start, end=end, scheme=scheme,
                                          custom_periods=plans),
            )  # fmt: skip
            assert refused is not None
            assert [e.pointer for e in fields(refused)] == [pointer]
        for wrong in (start - timedelta(days=1), start + timedelta(days=551)):
            refused = await refusal(
                uow, CALENDAR.create_year(uow, own.company_id, code="2026", start=start, end=wrong,
                                          scheme="jalali_month"),
            )  # fmt: skip
            assert refused is not None
            assert [e.pointer for e in fields(refused)] == ["/end_date"]
    await year(own, "2026", start, end, "custom", custom_periods=good)
    assert [(p["period_no"], p["name"]) for p in own.periods()] == [(1, "نیمهٔ یکم"), (2, "نیمهٔ دوم")]
    with pytest.raises(psycopg.errors.Error), own.session() as conn:  # دوره پس از ساخت جابه‌جا نمی‌شود
        conn.execute("UPDATE ledger.fiscal_period SET end_date = end_date - 1 WHERE company_id = %s", (own.company_id,))


async def test_the_code_of_a_year_exists_once(books: Books) -> None:
    async with books.write() as uow:
        start = END_1405 + timedelta(days=1)
        refused = await refusal(
            uow, CALENDAR.create_year(uow, books.company_id, code="1405", start=start,
                                      end=date(2028, 3, 19), scheme="jalali_month"),
        )  # fmt: skip
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_FISCAL_YEAR_DUPLICATE


async def test_the_year_of_a_date(books: Books) -> None:
    query = FiscalYearQuery()
    await year(books, "1406", END_1405 + timedelta(days=1), date(2028, 3, 19))
    async with books.read() as uow:
        found = {
            day: ref.code if (ref := await query.for_date(uow, books.company_id, day)) else None
            for day in (NOWRUZ_1405 - timedelta(days=1), NOWRUZ_1405, END_1405, END_1405 + timedelta(days=1))
        }
    assert list(found.values()) == [None, "1405", "1405", "1406"]


# ---------------------------------------------------------------- ارز پایه


@pytest.mark.inv("INV-LED-47")
async def test_inv_led_47_the_currency_of_the_books_is_fixed_by_the_first_year(books: Books) -> None:
    company = "UPDATE core.company SET base_currency = %s WHERE id = %s"
    fresh = second_company(books)
    with fresh.session() as conn:  # پیش از نخستین سال آزاد است
        conn.execute(company, ("USD", fresh.company_id))
    await year(fresh, "1405", NOWRUZ_1405, END_1405)
    assert fresh.years()[0]["base_currency"] == "USD"
    for target in (fresh, books):
        with (
            pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_BASE_CURRENCY_LOCKED"),
            target.session() as conn,
        ):
            conn.execute(company, ("EUR", target.company_id))
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_FY"), fresh.session() as conn:
        conn.execute("UPDATE ledger.fiscal_year SET base_currency = 'EUR' WHERE company_id = %s", (fresh.company_id,))


@pytest.mark.inv("INV-LED-47")
async def test_inv_led_47_a_currency_change_races_the_first_year(books: Books) -> None:
    """ارز شرکت و نخستین سال هم‌زمان: هر ترتیبی باشد ارز سال همان ارز شرکت است."""

    async def one(index: int, target: Books) -> None:
        if index == 0:
            await year(target, "1405", NOWRUZ_1405, END_1405)
            return
        async with target.write() as uow:
            from sqlalchemy import text

            await uow.session.execute(
                text("UPDATE core.company SET base_currency = 'USD' WHERE id = :id"), {"id": target.company_id}
            )

    for _ in range(4):
        fresh = second_company(books)
        results = await race(2, lambda i, target=fresh: one(i, target))  # type: ignore[misc]
        for error in failures(results):  # سال زودتر ساخته شده است؛ ارز شرکت دیگر عوض نمی‌شود
            assert isinstance(error, ProblemError)
            assert error.code is ErrorCode.LEDGER_COMPANY_BASE_CURRENCY_LOCKED
        [row] = fresh.rows("SELECT base_currency FROM core.company WHERE id = %s", fresh.company_id)
        assert fresh.years()[0]["base_currency"] == row["base_currency"]


# ---------------------------------------------------------------- نیمه‌شب نوروز


@pytest.mark.parametrize(("minutes", "code"), [(-1, "1405"), (0, "1406")])
async def test_a_company_made_at_the_turn_of_the_year(
    modules: None, db: Database, db_router: DbRouter, tenant_b: SeedTenant, monkeypatch: pytest.MonkeyPatch,
    minutes: int, code: str,
) -> None:  # fmt: skip
    midnight = datetime(2027, 3, 20, 20, 30, tzinfo=UTC)  # ۰۰:۰۰ اول فروردین ۱۴۰۶ به وقت تهران
    clock = FrozenClock(midnight + timedelta(minutes=minutes))
    books = await open_books(db, tenant_b, clock, monkeypatch)
    assert [row["code"] for row in books.years()] == [code]


# ---------------------------------------------------------------- کد دفاتر و افتتاحیه


async def test_the_code_of_the_official_books(books: Books) -> None:
    [row] = books.years()
    async with books.write() as uow:
        await CALENDAR.set_books_registration_code(uow, row["id"], "123456789012", row_version=row["row_version"])
        await CALENDAR.set_books_registration_code(uow, row["id"], "123456789012")  # همان کد: بی‌اثر
        refused = await refusal(
            uow, CALENDAR.set_books_registration_code(uow, row["id"], "1", row_version=row["row_version"])
        )
        assert refused is not None
        assert refused.code is ErrorCode.CONCURRENCY_STALE
    [audit] = books.audits("ledger.fiscal_year.updated", row["id"])
    assert audit["details"]["changes"] == {"books_registration_code": [None, "123456789012"]}


async def test_the_opening_can_start_over_before_anything_is_final(books: Books) -> None:
    [row] = books.years()
    async with books.write() as uow:
        refused = await refusal(uow, CALENDAR.reset_opening(uow, row["id"], "افتتاحیه ندارد"))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_FISCAL_YEAR_TRANSITION_NOT_ALLOWED
    with books.session() as conn:  # «بی افتتاحیه» کار ناحیهٔ افتتاحیه است
        conn.execute("UPDATE ledger.fiscal_year SET opening_state = 'not_required' WHERE id = %s", (row["id"],))
    async with books.write() as uow:
        refused = await refusal(uow, CALENDAR.reset_opening(uow, row["id"], "  "))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_REQUEST_REASON_REQUIRED
        await CALENDAR.reset_opening(uow, row["id"], "ماندهٔ اول دوره پیدا شد")
    assert books.years()[0]["opening_state"] == "pending"
    [audit] = books.audits("ledger.fiscal_year.opening_reset")
    assert audit["details"]["changes"] == {"opening_state": ["not_required", "pending"]}


async def test_a_day_outside_every_year_waits_for_its_year(books: Books) -> None:
    lines = [(books.account(RENT), 5, 0), (books.account(SALES), 0, 5)]
    after = END_1405 + timedelta(days=1)
    async with books.read() as uow:
        assert await FiscalYearQuery().for_date(uow, books.company_id, after) is None
    await year(books, "1406", after, date(2028, 3, 19))
    books.post(after, lines)
    assert books.balance(books.account(RENT)) == 5
