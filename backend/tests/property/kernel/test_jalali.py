"""تقویم جلالی و تاریخ کاری تهران (D-30): بردار مشترک، برابری روز به روز با jdatetime و مرز سال‌ها."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import jdatetime  # noqa: TID251 — داور آزمون
import pytest
from hypothesis import given
from hypothesis import strategies as st
from tests.support.clock import FrozenClock
from tests.support.vectors import vectors

from hesabketab.kernel.time.clock import SystemClock, business_date, to_utc, utc_iso
from hesabketab.kernel.time.jalali import (
    MONTH_NAMES_FA,
    JalaliDate,
    add_months,
    from_jalali,
    is_leap,
    month_bounds,
    month_length,
    period_keys,
    to_jalali,
    year_bounds,
)

GOLDEN = vectors("jalali/vectors.json")
DAY = timedelta(days=1)
days = st.dates(min_value=date(1921, 3, 21), max_value=date(2122, 3, 20))


def test_every_day_of_1300_to_1500_matches_the_shared_vectors() -> None:
    assert [y["jy"] for y in GOLDEN["years"]] == list(range(1300, 1501))
    for year in GOLDEN["years"]:
        jy, day = year["jy"], date.fromisoformat(year["farvardin1"])
        assert is_leap(jy) is (year["days"] == 366)
        assert year_bounds(jy) == (day, day + DAY * (year["days"] - 1))
        for jm in range(1, 13):
            length = month_length(jy, jm)
            assert month_bounds(jy, jm) == (day, day + DAY * (length - 1))
            for jd in range(1, length + 1):
                assert to_jalali(day) == (jy, jm, jd)
                assert from_jalali(jy, jm, jd) == day
                day += DAY


@given(days)
def test_property_agrees_with_jdatetime(value: date) -> None:
    oracle = jdatetime.date.fromgregorian(date=value)
    assert to_jalali(value) == (oracle.year, oracle.month, oracle.day)
    assert to_jalali(value).isoformat() == oracle.isoformat()


@pytest.mark.parametrize("jy", [1399, 1403, 1408])
def test_leap_years_have_esfand_30(jy: int) -> None:
    assert is_leap(jy)
    last = from_jalali(jy, 12, 30)
    assert to_jalali(last) == JalaliDate(jy, 12, 30)
    assert to_jalali(last + DAY) == JalaliDate(jy + 1, 1, 1)
    assert from_jalali(jy + 1, 1, 1) - DAY == last


@pytest.mark.parametrize(("jy", "jm", "jd"), [(1404, 12, 30), (1405, 7, 31), (1405, 13, 1), (1405, 0, 1), (1405, 1, 0)])
def test_dates_that_do_not_exist(jy: int, jm: int, jd: int) -> None:
    with pytest.raises(ValueError, match="Jalali"):
        from_jalali(jy, jm, jd)


@pytest.mark.parametrize("jy", [-62, 3178])
def test_years_outside_the_algorithm(jy: int) -> None:
    with pytest.raises(ValueError, match="out of range"):
        is_leap(jy)


def test_known_dates() -> None:
    assert to_jalali(date(2026, 3, 20)).isoformat() == "1404-12-29"
    assert to_jalali(date(1979, 2, 11)) == (1357, 11, 22)
    assert period_keys(date(2026, 10, 4)) == ("jy:1405", "jm:1405-07")
    assert (len(MONTH_NAMES_FA), MONTH_NAMES_FA[6]) == (12, "مهر")


@pytest.mark.parametrize(
    ("start", "months", "end"),
    [
        ((1405, 6, 31), 1, (1405, 7, 30)),
        ((1403, 12, 30), 12, (1404, 12, 29)),
        ((1404, 12, 29), 1, (1405, 1, 29)),
        ((1405, 1, 31), -1, (1404, 12, 29)),
        ((1405, 1, 15), -13, (1403, 12, 15)),
        ((1405, 1, 1), 0, (1405, 1, 1)),
    ],
)
def test_add_months(start: tuple[int, int, int], months: int, end: tuple[int, int, int]) -> None:
    assert to_jalali(add_months(from_jalali(*start), months)) == end


@given(value=days, months=st.integers(-600, 600))
def test_property_add_months_moves_only_the_month(value: date, months: int) -> None:
    before, after = to_jalali(value), to_jalali(add_months(value, months))
    assert (after.year * 12 + after.month) - (before.year * 12 + before.month) == months
    assert after.day == min(before.day, month_length(after.year, after.month))


@pytest.mark.parametrize("row", GOLDEN["tehran_days"], ids=lambda r: r["utc"])
def test_business_date_is_the_tehran_day(row: dict[str, str]) -> None:
    clock = FrozenClock(datetime.fromisoformat(row["utc"]))
    assert business_date(clock).isoformat() == row["date"]
    assert to_jalali(business_date(clock)).isoformat() == row["jalali"]


def test_the_other_time_zones_are_explicit() -> None:
    clock = FrozenClock(datetime.fromisoformat("2026-03-20T20:30:00Z"))
    assert business_date(clock, tz="UTC") == date(2026, 3, 20)


def test_utc_text() -> None:
    tehran = timezone(timedelta(hours=3, minutes=30))
    assert utc_iso(datetime(2026, 3, 21, 0, 0, tzinfo=tehran)) == "2026-03-20T20:30:00Z"
    assert utc_iso(datetime(2026, 3, 21, 0, 0, 0, 120000, tzinfo=tehran)) == "2026-03-20T20:30:00.120000Z"
    with pytest.raises(ValueError, match="naive datetime"):
        to_utc(datetime(2026, 3, 21))  # noqa: DTZ001 — همین حالت آزموده می‌شود
    assert SystemClock().now().utcoffset() == timedelta(0)
