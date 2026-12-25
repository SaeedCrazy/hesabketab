"""سال و دورهٔ مالی روی مرزهای شمسی (INV-LED-17، INV-LED-18).

داور مستقل است: jdatetime و تاریخ‌های چاپ‌شدهٔ تقویم رسمی، نه تبدیل خود محصول.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from itertools import pairwise

import jdatetime  # noqa: TID251 — داور آزمون
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from tests.support.ledger import Books, add_company, refusal

from hesabketab.contracts.fiscal import FirstFiscalYear
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.domain.calendar import (
    EARLIEST,
    LATEST,
    MAX_YEAR_DAYS,
    PeriodPlan,
    PeriodScheme,
    jalali_year,
    partition_problem,
    split_periods,
)

DAY = timedelta(days=1)
CALENDAR = FiscalCalendarService()
# نوروز هر سال به روایت تقویم رسمی؛ ۱۴۰۳ و ۱۴۰۸ کبیسه‌اند
NOWRUZ = {
    1402: date(2023, 3, 21), 1403: date(2024, 3, 20), 1404: date(2025, 3, 21), 1405: date(2026, 3, 21),
    1406: date(2027, 3, 21), 1407: date(2028, 3, 20), 1408: date(2029, 3, 20), 1409: date(2030, 3, 21),
}  # fmt: skip
days = st.dates(min_value=date(2015, 1, 1), max_value=date(2060, 1, 1))
lengths = st.integers(min_value=1, max_value=MAX_YEAR_DAYS)


def judge(day: date) -> jdatetime.date:
    return jdatetime.date.fromgregorian(date=day)


def test_the_first_year_of_a_company_has_the_limits_of_the_ledger() -> None:
    """بازه‌ای که با شرکت می‌آید همان حدها را دارد؛ وگرنه فرمان امضاشده در گام دفتر کل زمین می‌ماند."""

    def accepted(start: date, end: date) -> bool:
        try:
            FirstFiscalYear(start_date=start, end_date=end)
        except ValidationError:
            return False
        return True

    longest = timedelta(days=MAX_YEAR_DAYS - 1)
    assert accepted(EARLIEST, EARLIEST)
    assert accepted(LATEST - longest, LATEST)
    assert not accepted(EARLIEST - DAY, EARLIEST)
    assert not accepted(LATEST, LATEST + DAY)
    assert not accepted(LATEST - longest - DAY, LATEST)
    assert not accepted(LATEST, LATEST - DAY)


@pytest.mark.inv("INV-LED-18")
@pytest.mark.parametrize("jy", range(1402, 1409))
def test_inv_led_18_twelve_months_of_a_jalali_year(jy: int) -> None:
    start, end = jalali_year(jy)
    assert (start, end) == (NOWRUZ[jy], NOWRUZ[jy + 1] - DAY)
    plans = split_periods(start, end, "jalali_month")
    lengths = [(p.end - p.start).days + 1 for p in plans]
    assert lengths == [31] * 6 + [30] * 5 + [30 if jy in {1403, 1408} else 29]
    assert [p.name for p in plans][::11] == ["فروردین", "اسفند"]
    assert [(judge(p.start).month, judge(p.start).day) for p in plans] == [(month, 1) for month in range(1, 13)]
    seasons = split_periods(start, end, "jalali_quarter")
    assert [(p.end - p.start).days + 1 for p in seasons] == [93, 93, 90, 90 if jy in {1403, 1408} else 89]


@pytest.mark.inv("INV-LED-18")
@given(start=days, length=lengths, scheme=st.sampled_from(["jalali_month", "jalali_quarter"]))
def test_inv_led_18_periods_partition_any_year(start: date, length: int, scheme: PeriodScheme) -> None:
    """سال با هر شروع و طولی: بی فاصله، بی هم‌پوشانی، و هیچ دوره‌ای از ماه یا فصل شمسی‌اش بیرون نمی‌زند."""
    assert scheme != "custom"
    end = start + timedelta(days=length - 1)
    plans = split_periods(start, end, scheme)
    assert partition_problem(plans, start, end) is None
    assert plans[0].start == start
    assert plans[-1].end == end
    assert all(right.start - left.end == DAY for left, right in pairwise(plans))
    assert sum((p.end - p.start).days + 1 for p in plans) == length
    assert len({p.name for p in plans}) == len(plans)
    size = 1 if scheme == "jalali_month" else 3
    for plan in plans:
        first, last = judge(plan.start), judge(plan.end)
        assert (first.year, (first.month - 1) // size) == (last.year, (last.month - 1) // size)
    for left, right in pairwise(plans):  # مرز درونی همیشه روز اول ماه است
        assert judge(right.start).day == 1
        assert (judge(right.start).month - 1) % size == 0
        assert left.end < right.start


@pytest.mark.inv("INV-LED-18")
@given(start=days, length=st.integers(2, MAX_YEAR_DAYS), data=st.data())
def test_inv_led_18_a_broken_custom_split_is_found(start: date, length: int, data: st.DataObject) -> None:
    """افراز درست پذیرفته می‌شود و هر جابه‌جایی یک مرز با شمارهٔ همان دوره پیدا می‌شود."""
    end = start + timedelta(days=length - 1)
    cuts = sorted(data.draw(st.sets(st.integers(1, length - 1), max_size=10)))
    edges = [0, *cuts, length]
    plans = [
        PeriodPlan(f"دورهٔ {i}", start + timedelta(days=a), start + timedelta(days=b - 1))
        for i, (a, b) in enumerate(pairwise(edges))
    ]
    assert partition_problem(plans, start, end) is None
    broken = data.draw(st.integers(0, len(plans) - 1))
    plan = plans[broken]
    shifted: Sequence[PeriodPlan] = [
        *plans[:broken],
        PeriodPlan(plan.name, plan.start + DAY, plan.end),
        *plans[broken + 1 :],
    ]
    assert partition_problem(shifted, start, end) == broken
    longer = [*plans[:-1], PeriodPlan("آخر", plans[-1].start, end + DAY)]
    assert partition_problem(longer, start, end) == len(plans) - 1
    shorter = [*plans[:-1], PeriodPlan("آخر", plans[-1].start, end - DAY)]
    assert partition_problem(shorter, start, end) == len(plans) - 1
    assert partition_problem([], start, end) == 0


def test_a_year_that_does_not_start_in_farvardin_names_the_year() -> None:
    """سال مالی مهر ۱۴۰۴ تا شهریور ۱۴۰۵: نام دوره‌ها سال دارند تا دو سال شمسی از هم شناخته شوند."""
    plans = split_periods(date(2025, 9, 23), date(2026, 9, 22), "jalali_month")
    assert len(plans) == 12
    assert plans[0].name == "مهر ۱۴۰۴"
    assert plans[-1].name == "شهریور ۱۴۰۵"
    assert judge(plans[5].end) == jdatetime.date(1404, 12, 29)


@pytest.mark.db
@pytest.mark.inv("INV-LED-17")
@settings(max_examples=12, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(
    first=st.dates(min_value=date(2020, 1, 1), max_value=date(2030, 1, 1)),
    steps=st.lists(st.tuples(st.integers(-3, 3), st.integers(1, 400)), min_size=1, max_size=4),
)
async def test_inv_led_17_years_stay_adjacent(books: Books, first: date, steps: list[tuple[int, int]]) -> None:
    """هر دنباله‌ای از فرمان‌ها: فقط سالی ساخته می‌شود که فردای سال قبلی شروع شود؛ زنجیره فاصله و هم‌پوشانی ندارد."""
    company = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    expected: list[tuple[date, date]] = []
    async with company.write() as uow:
        for number, (gap, length) in enumerate(steps):
            start = first if not expected else expected[-1][1] + DAY + timedelta(days=gap)
            end = start + timedelta(days=length - 1)
            refused = await refusal(
                uow,
                CALENDAR.create_year(
                    uow, company.company_id, code=f"y{number}", start=start, end=end, scheme="jalali_month"
                ),
            )
            if expected and gap:
                assert refused is not None
                assert refused.code is ErrorCode.LEDGER_FISCAL_YEAR_NOT_CONTINUOUS
                assert refused.params == {"expected_start": (expected[-1][1] + DAY).isoformat()}
            else:
                assert refused is None
                expected.append((start, end))
    years = company.years()
    assert [(y["start_date"], y["end_date"]) for y in years] == expected
    assert [y["previous_year_id"] for y in years] == [None, *(y["id"] for y in years[:-1])]
    assert {y["base_currency"] for y in years} == {"IRR"}
    assert all(
        partition_problem([PeriodPlan(p["name"], p["start_date"], p["end_date"]) for p in company.periods(i)], *year)
        is None
        for i, year in enumerate(expected)
    )
