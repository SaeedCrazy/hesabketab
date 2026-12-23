"""`testdata/jalali/vectors.json`: بردارهای مشترک تقویم جلالی برای پایتون و TypeScript (D-30؛ برنامهٔ فاز ۱ §۱.۶).

داور jdatetime است، نه `kernel.time.jalali`، تا آزمون یک پیاده‌سازی را با خودش نسنجد. `years` تاریخ میلادی ۱ فروردین و
طول هر سال ۱۳۰۰ تا ۱۵۰۰ است؛ با طول ثابت ماه‌ها همین دو مقدار تک‌تک روزها را تعیین می‌کند. `tehran_days` تاریخ کاری چند
لحظهٔ UTC در دو سوی نیمه‌شب تهران است: تا شهریور ۱۴۰۱ تابستان‌ها ساعت تابستانی (۴:۳۰+) بود و پس از آن نیست (۳:۳۰+).
"""

from __future__ import annotations

import json
from pathlib import Path

import jdatetime  # noqa: TID251 — داور آزمون؛ وارد محصول نمی‌شود (ADR 0010)

TARGET = Path(__file__).resolve().parents[2] / "testdata" / "jalali" / "vectors.json"
FIRST, LAST = 1300, 1500
NOTE = "years: Gregorian date of 1 Farvardin and length of every Jalali year; tehran_days: business date of a UTC instant"
# (لحظهٔ UTC، تاریخ میلادی تهران): اختلاف ساعت از پایگاه دادهٔ منطقهٔ زمانی IANA، با دست سنجیده
TEHRAN_DAYS = (
    ("2026-03-20T20:29:59Z", "2026-03-20"),  # ۲۳:۵۹:۵۹ آخرین روز ۱۴۰۴
    ("2026-03-20T20:30:00Z", "2026-03-21"),  # ۰۰:۰۰ نوروز ۱۴۰۵
    ("2026-07-22T20:29:59Z", "2026-07-22"),  # تابستان ۱۴۰۵ بی ساعت تابستانی
    ("2026-07-22T20:30:00Z", "2026-07-23"),
    ("2021-07-22T19:29:59Z", "2021-07-22"),  # تابستان ۱۴۰۰ با ساعت تابستانی
    ("2021-07-22T19:30:00Z", "2021-07-23"),
    ("2022-07-22T19:30:00Z", "2022-07-23"),  # ۱۴۰۱: واپسین تابستان با ساعت تابستانی
    ("2023-07-22T19:30:00Z", "2023-07-22"),  # ۱۴۰۲: نخستین تابستان بی ساعت تابستانی
    ("2023-07-22T20:30:00Z", "2023-07-23"),
    ("2021-01-15T20:30:00Z", "2021-01-16"),
    ("2025-03-20T20:30:00Z", "2025-03-21"),  # ۱ فروردین ۱۴۰۴ پس از سال کبیسهٔ ۱۴۰۳
)


def outputs() -> dict[Path, str]:
    years = []
    for jy in range(FIRST, LAST + 1):
        start = jdatetime.date(jy, 1, 1).togregorian()
        length = (jdatetime.date(jy + 1, 1, 1).togregorian() - start).days
        years.append({"jy": jy, "farvardin1": start.isoformat(), "days": length})
    days = []
    for instant, on in TEHRAN_DAYS:
        gy, gm, gd = map(int, on.split("-"))
        jalali = jdatetime.date.fromgregorian(year=gy, month=gm, day=gd)
        days.append({"utc": instant, "date": on, "jalali": f"{jalali.year:04d}-{jalali.month:02d}-{jalali.day:02d}"})
    head = {
        "format": "hk-test-vectors/1",
        "suite": "jalali-v2",
        "source": f"jdatetime {jdatetime.__VERSION__}",
        "note": NOTE,
    }
    lines = [f" {json.dumps(k)}: {json.dumps(v)}," for k, v in head.items()]
    for name, rows in (("years", years), ("tehran_days", days)):
        body = ",\n".join(f"  {json.dumps(row)}" for row in rows)
        lines.append(f' "{name}": [\n{body}\n ]{"," if name == "years" else ""}')
    return {TARGET: "{\n" + "\n".join(lines) + "\n}\n"}
