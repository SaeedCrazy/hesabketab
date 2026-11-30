"""بردار طلایی تقویم جلالی از همتای پایتونی (jdatetime، ۰۱ §۳-ب) برای آزمون برابری با @hk/jalali (D-30؛ ADR 0007).

برای هر سال ۱۳۰۰ تا ۱۴۹۹: تاریخ میلادی ۱ فروردین و طول سال. با طول ثابت ماه‌ها (۶×۳۱، ۵×۳۰، اسفند ۲۹ یا ۳۰)
همین دو مقدار نگاشت تک‌تک روزهای بازه را تعیین می‌کند.

    uvx --from 'jdatetime==5.3.0' python scripts/gen_vectors.py > test/vectors/jalali_years_1300_1499.json
"""

import json
import sys

import jdatetime

years = []
for jy in range(1300, 1500):
    start = jdatetime.date(jy, 1, 1).togregorian()
    nxt = jdatetime.date(jy + 1, 1, 1).togregorian()
    years.append({"jy": jy, "farvardin1": start.isoformat(), "days": (nxt - start).days})

doc = {
    "format": "hk-test-vectors/1",
    "suite": "jalali-years-v1",
    "source": f"jdatetime {jdatetime.__VERSION__}",
    "note": "Gregorian date of 1 Farvardin and year length for every Jalali year 1300..1499 (D-30 parity: jdatetime == @hk/jalali)",
    "years": years,
}
head = json.dumps({k: v for k, v in doc.items() if k != "years"}, ensure_ascii=False, indent=1)[:-2]
rows = ",\n".join("  " + json.dumps(y, ensure_ascii=False) for y in years)
sys.stdout.write(f'{head},\n "years": [\n{rows}\n ]\n}}\n')
