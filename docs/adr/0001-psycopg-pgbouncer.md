# ADR 0001 — psycopg 3 و PgBouncer در حالت transaction (spike ریسک R-07)

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۶ آذر ۱۴۰۵ (2026-11-27)
- **آخرین ویرایش:** ۲ دی ۱۴۰۵ (2026-12-23)
- **دامنه:** صفحهٔ داده در پروفایل SaaS (On-prem و لبه بی PgBouncer وصل می‌شوند؛ ۰۱ §۵-۱۲-۲)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-05، §۵-۵، §۵-۵-ب، §۵-۱۲-۱ (PgBouncer و طرح کش‌شده؛ RV-X4-07)، §۵-۲۰ (`prepare_threshold`)، INV-ARCH-05 و INV-ARCH-06؛ R-GUC در [`change-requests.md`](../design/change-requests.md)؛ [نقشهٔ راه](../design/11-roadmap.md)، فاز ۰ (spike R-07) و فاز ۱

## زمینه

طراحی این پیکربندی را می‌خواهد: PgBouncer با `pool_mode=transaction` و `max_prepared_statements=200`؛ psycopg با
`prepare_threshold` پیش‌فرض و گزینهٔ پشتیبان `HK_DB__PREPARE_THRESHOLD=none`؛ `plan_cache_mode=force_custom_plan` برای
`hk_app` و `hk_reports` با `ALTER ROLE` در `00_foundation.sql`؛ و context مستأجر فقط با `set_config(…, true)` در اولین
دستورهای هر تراکنش. ریسک R-07 این بود که این ترکیب با psycopg 3.3.4، SQLAlchemy 2.0.50 (ناهمگام) و PgBouncer 1.26.1
یا خطای prepared statement بدهد، یا GUC و context را بین کلاینت‌ها نشت دهد، یا طرح «عمومی» برای مستأجر بزرگ برگزیند.

## آزمایش

- **محیط:** خوشهٔ PostgreSQL 18.7 محلی؛ PgBouncer 1.26.1 (بستهٔ pgdg) در حالت transaction با `default_pool_size=2`
  و `max_db_connections=4` تا اشتراک backend بین کلاینت‌ها حتمی باشد، `max_prepared_statements=200`، SCRAM،
  `ignore_startup_parameters=extra_float_digits`. پایگاه داده با baseline کامل (`hk migrate`؛ همهٔ فایل‌های SQL طراحی)
  ساخته شد و همهٔ اتصال‌های برنامه با نقش زمان اجرای `hk_app` بود.
- **اسکریپت:** [`tools/spikes/r07_pgbouncer.py`](../../tools/spikes/r07_pgbouncer.py) (خروجی JSON؛ سه اجرا). همان
  آزمون‌ها با پیکربندی رسمی [`deploy/postgres/pgbouncer.ini`](../../deploy/postgres/pgbouncer.ini) (استخر ۲۰) هم سبز شد.

### نتیجه‌ها

| # | پرسش | آزمایش | نتیجه |
|---|---|---|---|
| ۱ | prepared statement پروتکلی psycopg از PgBouncer کار می‌کند؟ | ۸ کلاینت × ۳۰۰ تراکنش (`set_config` + پرس‌وجوی پارامتردار) برای `prepare_threshold` = None، 5 و 0، هم مستقیم و هم از PgBouncer؛ سه اجرا | **صفر خطا در ۴۳٬۲۰۰ تراکنش.** میانهٔ تأخیر از PgBouncer ۰٫۵۰ تا ۰٫۷۱ ms و مستقیم ۰٫۴۳ تا ۰٫۶۲ ms (هزینهٔ PgBouncer حدود ۰٫۰۵ تا ۰٫۱۵ ms). تفاوت آستانه‌ها در این پرس‌وجوی کوتاه در حد نوسان دستگاه مشترک بود |
| ۲ | PgBouncer یک statement سمت سرور را بین کلاینت‌ها شریک می‌کند؟ | `pg_prepared_statements` روی backend | یک statement سرور (`PGBOUNCER_2`) برای همهٔ ۸ کلاینت ۱۹٬۰۷۰ بار اجرا شد؛ parse سمت سرور تکرار نشد |
| ۳ | context یا GUC بین تراکنش‌ها و کلاینت‌ها نشت می‌کند؟ | ۶۰۰ تراکنش تصادفی روی ۶ کلاینت، ۶۰٪ با `set_config(…, true)` برای `app.tenant_id`، `hk.tenant_write_scope`، `app.actor_via` و `statement_timeout`، و ۴۰٪ بی context | **صفر نشت**، در حالی که هر ۶۰۰ تراکنش از **یک** backend سرور گذشتند (سخت‌ترین حالت). تراکنش بی context همیشه `core.current_tenant_id() IS NULL` و `statement_timeout` پیش‌فرض نقش را دید |
| ۴ | کنترل منفی: SET نشستی چه می‌کند؟ | یک `SET hk.session_probe` بیرون از `set_config(…, true)` | مقدار را **کلاینت‌های دیگر دیدند**؛ پس ممنوعیت SET نشستی در D-05 الزامی است، نه سلیقه‌ای |
| ۵ | `plan_cache_mode` نقش از PgBouncer اعمال می‌شود؟ | `SHOW plan_cache_mode` از PgBouncer با `hk_app`؛ شمارندهٔ طرح statementهای سرور | `force_custom_plan` (تنظیم نقش هنگام ورود اتصال سرور اعمال می‌شود)؛ `generic_plans = 0` برای همهٔ statementهای پارامتردار |
| ۶ | خطر طرح عمومی روی دادهٔ کج چقدر است؟ | جدول ۴۴۰ هزار ردیفی: یک شرکت ۴۰۰ هزار ردیف و ۴٬۰۰۰ شرکت هر کدام ۱۰ ردیف؛ ۶ اجرای شرکت کوچک و سپس شرکت بزرگ | طرح عمومی (اجبارشده) برای شرکت بزرگ `Index Scan … rows=205` در برابر **۴۰۰٬۰۰۰ ردیف واقعی** و ۶۳ تا ۶۹ ms؛ طرح سفارشی `Parallel Seq Scan` و ۲۷ تا ۳۰ ms (۲٫۳ تا ۲٫۶ برابر در همین اندازهٔ کوچک). در حالت `auto` روی این توزیع PostgreSQL طرح سفارشی برگزید؛ پس خطر به توزیع داده بسته است و فقط `force_custom_plan` آن را قطعی می‌بندد |
| ۷ | SQLAlchemy ناهمگام زیر هم‌روندی از PgBouncer سالم است؟ | `kernel.db.engine.async_engine` (`async_creator` + `QueuePool` ۱۰ اتصال) جلوی ۲ اتصال سرور؛ ۳۰۰ UoW هم‌زمان، هر کدام ۵ دستور با مکث تصادفی؛ آستانهٔ 5 و None | **صفر نشت، صفر خطا.** میانهٔ ۱٫۴ تا ۱٫۷ ثانیه فقط صف عمدی روی ۲ اتصال سرور است و معیار تأخیر نیست |

### آزمون خودکار

[`backend/tests/security/test_context.py`](../../backend/tests/security/test_context.py) (INV-ARCH-06؛ فقط با
`HK_TEST_PGBOUNCER_DSN` اجرا می‌شود و بی آن skip می‌شود):

- `test_property_no_context_leak_under_interleaving`: Hypothesis روی دنبالهٔ تصادفی (کلاینت، مستأجر یا بی‌مستأجر)؛
- `test_backends_really_are_shared`: اثبات این‌که backend واقعاً بین کلاینت‌ها شریک است (وگرنه آزمون نشت بی‌معناست)؛
- `test_pgbouncer_prepared_statements`: آستانهٔ 0 و 5، صفر خطا و `generic_plans = 0` (نام آزمون همان نام ۰۱ §۵-۱۲-۱)؛
- `test_sqlalchemy_async_engine_no_leak_under_concurrency`: ۱۲۰ UoW هم‌زمان با همان engine برنامه.

**آزمون جهش:** تبدیل `set_config(…, true)` به `set_config(…, false)` در همین آزمون آن را قرمز کرد، پس آزمون نشت واقعی
را می‌گیرد.

## تصمیم

1. **PgBouncer ≥ 1.26.2** (کف امنیتی C-06 در `deploy/versions.lock.toml`) با `pool_mode=transaction`، `max_prepared_statements=200`،
   `server_reset_query` خالی، `idle_transaction_timeout=15` (هم‌خوان با `idle_in_transaction_session_timeout` نقش `hk_app`) و
   `ignore_startup_parameters=extra_float_digits`. منبع: [`deploy/postgres/pgbouncer.ini`](../../deploy/postgres/pgbouncer.ini).
   شاهدهای بالا با 1.26.1 گرفته شد. 1.26.2 (۲۴ آذر ۱۴۰۵، 2026-12-15) ده آسیب‌پذیری را می‌بندد (CVE-2026-145678 تا
   CVE-2026-145687)، از جمله اجرای دستور با کاربر دیگر در حالت `transaction`؛ آزمون‌های خودکار همین ADR با 1.26.2 هم
   سبزند.
2. **psycopg با `prepare_threshold=5`** (پیش‌فرض `DbSettings`). گزینهٔ پشتیبان بی‌تغییر کد و بی‌تغییر PgBouncer:
   `HK_DB__PREPARE_THRESHOLD=none` (`env_parse_none_str` در `Settings`؛ آزمون `test_prepare_threshold_fallback_none_from_env`).
3. **`plan_cache_mode=force_custom_plan`** همچنان با `ALTER ROLE` در `00_foundation.sql`؛ هیچ تنظیم سمت برنامه یا
   PgBouncer لازم نیست. `hk verify roles` (فاز ۱) آن را می‌سنجد.
4. **context فقط با `set_config(…, true)`** (هم‌ارز `SET LOCAL`، ولی پارامتردار) در اولین دستورهای تراکنش؛ هیچ `SET`
   نشستی، هیچ شنوندهٔ `connect` که SET بفرستد، و هیچ `DISCARD ALL`. savepoint فقط با `uow.savepoint()`؛
   `tests/unit/arch/test_gucs.py` فراخوانی `begin_nested` را در هر جای دیگر رد می‌کند.
5. **engine برنامه** با `async_creator` از DSN خام libpq، `QueuePool` و `pool_pre_ping=True`
   ([`kernel/db/engine.py`](../../backend/src/hesabketab/kernel/db/engine.py)).
6. **اتصال مستقیم (نه PgBouncer)** برای `hk migrate`، `LISTEN hk_wake`، قفل‌های نشستی و `CREATE INDEX CONCURRENTLY`.
   `Settings.migrate_dsn()` وقتی `via_pgbouncer` روشن است بی `url_direct` خطا می‌دهد.
7. job `db-py[pgbouncer]` در CI همین آزمون‌ها را با `HK_TEST_PGBOUNCER_DSN` اجرا می‌کند.

## پیامدها و ریسک باقی‌مانده

- آزمون کیفیت طرح با مستأجر ≥ ۱۰ میلیون ردیف میان ≥ ۱٬۰۰۰ مستأجر (`perf/test_skewed_tenant_plans.py`) و سنجش هزینهٔ
  برنامه‌ریزی دوبارهٔ `force_custom_plan` زیر بار، با دفتر کل در فاز ۱ انجام می‌شود (۰۱ §۵-۱۲-۱).
- اندازهٔ استخر هر سلول (`default_pool_size`، `max_db_connections`) با آزمون بار فاز ۱ نهایی می‌شود؛ مقدارهای فایل
  فعلی پیش‌فرض محافظه‌کارانه‌اند.
- TLS بین PgBouncer و PostgreSQL (`server_tls_sslmode=verify-full`) و احراز هویت از راز OpenBao در chart helm SaaS
  (فاز ۱) می‌آید؛ فایل فعلی برای Compose توسعه TLS را خاموش دارد.
- psycopg در هر اتصال حداکثر ۱۰۰ statement نگه می‌دارد (`prepared_max`) و PgBouncer ۲۰۰؛ ناسازگاری‌ای دیده نشد.

## گزینه‌های ردشده

- **`prepare_threshold=None` به‌عنوان پیش‌فرض:** هیچ مشکلی برای توجیهش دیده نشد و صرفه‌جویی parse از دست می‌رفت؛
  گزینهٔ پشتیبان می‌ماند.
- **`pool_mode=session`:** هم‌تافتگی (multiplexing) هزاران مستأجر را از بین می‌برد.
- **`SET` نشستی با `server_reset_query=DISCARD ALL`:** در حالت transaction اجرا نمی‌شود و کنترل منفی همین ADR نشت را
  نشان داد.
- **کش طرح عمومی (`auto`) با امید به برآورد درست:** روی دادهٔ کج قطعی نیست (ردیف ۶).
