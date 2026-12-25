# ADR 0003 — دو زنجیرهٔ Alembic و baseline از SQL طراحی

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۶ آذر ۱۴۰۵ (2026-11-27)
- **آخرین ویرایش:** ۴ دی ۱۴۰۵ (2026-12-25)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-06، D-14، §۵-۵-ب (نقش `migrate`)، §۵-۱۴-۱، §۵-۱۴-۳؛
  R-ORDER، R-DB و R-ROLE در [`change-requests.md`](../design/change-requests.md)؛ `docs/design/sql/run_all.sh`

## زمینه

۰۱ D-14 یک تاریخچهٔ خطی Alembic برای صفحهٔ داده و یکی جدا برای صفحهٔ کنترل می‌خواهد، بی downgrade. لایهٔ پایگاه داده
امروز ۱۱ فایل SQL صفحهٔ داده و یک فایل صفحهٔ کنترل است که هارنس `run_all.sh` با psql اعمال می‌کند و ۷۸ گامش سبز است.
باید این فایل‌ها نقطهٔ شروع migrationهای واقعی شوند (نقشهٔ راه §۱) بی آن‌که دو نسخه از SQL پیدا شود.

## تصمیم‌ها

1. **دو زنجیره در یک `backend/alembic.ini`:** بخش `[data]` (`backend/migrations`) و `[control]`
   (`backend/platform_migrations`). ورودی پشتیبانی‌شده `hk migrate --plane data|control` است؛ `alembic -n data …` هم کار
   می‌کند. منطق env در `hesabketab.kernel.db.migrate.run_env` است تا با mypy strict بررسی شود.
2. **جدول نسخه:** صفحهٔ داده `core.alembic_version` (`version_table_schema=core`) و صفحهٔ کنترل
   `platform.alembic_version`. اسکیمای جدول نسخه پیش از اجرا با `CREATE SCHEMA IF NOT EXISTS` ساخته می‌شود؛ مالک
   `core.alembic_version` در baseline به `hk_migrator` داده می‌شود و هیچ نقش زمان اجرایی آن را نمی‌خواند.
   `platform.alembic_version` برای `hk_platform_app` و `hk_platform_readonly` خواندنی است (readyz صفحهٔ کنترل).
3. **revision پایه** (`202611270000_core_baseline` و `202611270000_platform_baseline`، نام فایل طبق ۰۱ §۵-۱۴-۱ با
   `hk_meta = MigrationMeta(...)`): فایل‌های طراحی را **در زمان اجرا** از `docs/design/sql` می‌خواند (کپی نمی‌کند) و به
   ترتیب هارنس اعمال می‌کند: صفحهٔ داده `00 → 10 → 20 → 25 → 30 → 40 → 50 → [55] → 60 → 80 → 99` (55 با آمدن فایل،
   همان رفتار `run_all.sh`) و صفحهٔ کنترل فقط `70`. مسیر نسبت به ریشهٔ backend است و با `HK_DESIGN_SQL_DIR` عوض می‌شود؛
   ایمیج همان چیدمان را زیر `/opt/hesabketab` دارد. sha256 هر فایل در لاگ migrate ثبت می‌شود.
4. **اجرا با درایور، نه psql:** هر فایل با یک فراخوانی پروتکل سادهٔ psycopg (چند دستور) درون **یک تراکنش** migration
   اجرا می‌شود (کل baseline صفحهٔ داده حدود ۵ ثانیه). تنها فرمان psql مجاز `\set ON_ERROR_STOP …` است (به توضیح تبدیل
   می‌شود)؛ هر فرمان بک‌اسلشی دیگر (مثل `\if` در `dev_roles.sql`) خطای `PsqlMetaCommandError` می‌دهد، پس
   `dev_roles.sql` هرگز از مسیر migration اجرا نمی‌شود. **جز همان سطرها متن فایل بایت‌به‌بایت به سرور می‌رسد:** جداکنندهٔ
   سطر فقط `\n` است. نسخهٔ نخست با `str.splitlines` می‌شکست که U+2028 را هم پایان سطر می‌داند و آن را درون یک regex از
   `80_assistant.sql` به `\n` تبدیل می‌کرد؛ یک CHECK در شمای migration با شمای psql فرق داشت.
5. **حفاظ دوطرفه:** migrate صفحهٔ داده روی پایگاهی که اسکیمای `platform` دارد و migrate صفحهٔ کنترل روی پایگاهی که `core`
   یا `ledger` دارد، پیش از هر تغییری با `WrongDatabaseError` رد می‌شود (هم‌تای `HK_WRONG_DATABASE` و
   `HK_PLT_WRONG_DATABASE` خود SQL).
6. **`core.deployment_info`:** پس از هر `hk migrate` صفحهٔ داده، `app_version` و `schema_head` و `last_upgrade_at` در همان
   اجرا upsert می‌شوند (۰۱ §۵-۱۴-۱، 07:CR-CMP-10). `profile` و `cell_id` تغییر نمی‌کنند؛ ناهمخوانی با پیکربندی خطاست.
   صف کردن `rules.golden.rerun` با ماژول rules (فاز ۵) افزوده می‌شود.
7. **نقش اجرا:** نخستین اجرای baseline صفحهٔ داده به نقش bootstrap (ابرکاربر) نیاز دارد، چون `00_foundation.sql` نقش‌ها،
   افزونه‌ها و `BYPASSRLS` را می‌سازد (همان‌طور که سرآیند خود فایل می‌گوید)؛ revisionهای بعدی با `hk_migrator`. `hkctl` در
   On-prem و Job migrate در SaaS همین تفکیک را دارند. اتصال migrate همیشه مستقیم است (ADR 0001).
   برای همین `99_cross_fk.sql` در پایان baseline **مالکیت همهٔ جدول‌ها، نماها، دنباله‌ها، نوع‌ها و تابع‌ها را به
   `hk_migrator` می‌دهد**، جز تابع‌های `SECURITY DEFINER` که نقش بی‌ورود خودشان را دارند (۰۱ D-32). هر تابع definer که هنوز مال
   ابرکاربر باشد خطای `HK_XFK_DEFINER_OWNER` می‌دهد. بی این گام، revision بعدی و `hk hkx import` با خطای ۴۲۵۰۱ می‌ایستادند.
8. **downgrade:** وجود ندارد. `downgrade()` هر revision `IrreversibleMigrationError` می‌دهد؛ راه برگشت بازیابی پشتیبانِ
   گرفته‌شده درست پیش از ارتقاست (D-14، ۰۱ §۵-۱۴-۳) و آزمون `test_downgrade_is_refused` آن را برای هر دو زنجیره
   می‌سنجد.
9. **حالت آفلاین:** `hk migrate --sql` متن فایل‌ها را با سرآیند نام و sha256 هر فایل چاپ می‌کند (ورودی squawk در job
   `migrations-lint`).

## آزمون‌ها

`backend/tests/migration/test_baseline.py` و `tests/integration/test_health.py` روی پایگاه‌های تازهٔ PostgreSQL 18
(پیشوند `HK_TEST_DB_PREFIX`، دستور R-DB):

- upgrade head ⇒ `core.security_lint()` **و** lint تکمیلی `run_all.sh` (RLS اجباری روی همهٔ اسکیماها، `security_invoker`،
  نقش‌های زمان اجرای بی‌امتیاز و بی‌مالکیت) هیچ ردیفی ندارند؛ `platform.security_lint()` هم خالی است؛
- جدول‌های نسخه، مالکیت و دسترسی آن‌ها، و ردیف `core.deployment_info`؛
- مالک همهٔ چیزها `hk_migrator` است و اجرای بعدی `hk migrate` با همین نقش کار می‌کند؛
- اجرای دوباره بی‌اثر است؛ تغییر بی‌صدای profile رد می‌شود؛ downgrade رد می‌شود؛ هر صفحه پایگاه صفحهٔ دیگر را رد می‌کند؛
- **برابری شما** (`tests/migration/test_design_suite.py`): `pg_dump --schema-only` پایگاه ساختهٔ `hk migrate` با پایگاه
  ساختهٔ psql، برای هر دو صفحه، جز جدول نسخهٔ Alembic سطر به سطر یکی است؛
- **آزمون‌های طراحی روی پایگاه migration** (همان فایل): آزمون همهٔ بخش‌ها و `99_integration_test.sql` روی کپی (`TEMPLATE`)
  پایگاه `hk migrate` سبزند؛ پس چیزی که هارنس psql ثابت می‌کند دربارهٔ شمای تحویلی هم درست است؛
- خروجی آفلاین ترتیب فایل‌ها را دارد؛ `core.xfk_dag_violations()` خالی است؛
- readyz با `hk_app` و `hk_platform_app` پس از migrate «ready»، پیش از migrate `schema: missing` و با head دیگر
  `schema: mismatch`.

## پیامدها

- **تا نخستین انتشار** baseline با فایل‌های طراحی هم‌گام می‌ماند (هر تغییر SQL طراحی در baseline دیده می‌شود). **از نخستین
  انتشار** baseline یخ می‌زند: هر تغییر اسکیما revision تازه با `phase` و `online_safe` است و فایل‌های طراحی یا به
  revisionهای جدا شکسته می‌شوند یا baseline با hash پین می‌شود. این تصمیم پیش از نخستین نصب پایلوت گرفته و ADR می‌شود.
- **فهرست مجاز آزمون 99:** `core.alembic_version` بیرون از `ref` است و `tenant_id` ندارد؛ پس ردیف آن در
  `it_nontenant_allow` آزمون یکپارچه (`docs/design/sql/tests/99_integration_test.sql`، بررسی A1) آمده است. ردیف فقط وقتی
  درج می‌شود که جدول باشد، چون پایگاه هارنس psql آن را ندارد. آزمون 99 روی پایگاه `hk migrate` هیچ استثنای دیگری ندارد.

## گزینه‌های ردشده

- **کپی فایل‌های SQL در `migrations/`:** دو منبع حقیقت برای اسکیما.
- **اجرای psql از درون Alembic:** وابستگی باینری psql در ایمیج و دو مسیر خطا؛ درایور همان تراکنش Alembic را می‌دهد.
- **جدول نسخه در `public`:** `public` بیرون از قرارداد «یک اسکیما برای هر ماژول» است و حفاظ دوطرفهٔ صفحه‌ها را ضعیف می‌کرد.
- **downgrade Alembic برای baseline:** D-14 صریحاً رد کرده است.
