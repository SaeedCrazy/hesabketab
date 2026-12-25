"""نخستین سال مالی شرکتی که سالش اول فروردین تا آخر اسفند جاری نیست (۰۳ §۵-۵؛ ADR 0017).

سال مالی پس از ساخت نه حذف می‌شود و نه تاریخش عوض می‌شود؛ پس بازهٔ نخستین سال همراه خود شرکت می‌آید، هم در فرمان ساخت
کسب‌وکار و هم در صفحهٔ شرکت‌ها.
"""

from __future__ import annotations

from datetime import date
from typing import Final, Self

from pydantic import Field, model_validator

from hesabketab.contracts.dto import Dto, IsoDate

__all__ = ["FirstFiscalYear"]

# همان حدهای `ledger.domain.calendar` (آزمون برابری را می‌سنجد): سال ۱۳۰۰ تا ۱۵۰۰ شمسی و حداکثر ۵۵۱ روز
_EARLIEST: Final = date(1921, 3, 21)
_LATEST: Final = date(2122, 3, 20)
_MAX_DAYS: Final = 551


class FirstFiscalYear(Dto):
    """The first fiscal year of a new company. It is split into Jalali months; the next year starts the day after it."""

    start_date: IsoDate = Field(description="First day, for example the day the company was registered.")
    end_date: IsoDate

    @model_validator(mode="after")
    def _is_a_year(self) -> Self:
        if self.start_date < _EARLIEST or self.end_date > _LATEST:
            raise ValueError("a fiscal year is between the Jalali years 1300 and 1500")
        if not 1 <= (self.end_date - self.start_date).days + 1 <= _MAX_DAYS:
            raise ValueError(f"a fiscal year has 1 to {_MAX_DAYS} days")
        return self
