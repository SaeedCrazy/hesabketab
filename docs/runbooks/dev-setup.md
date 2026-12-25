# راه‌اندازی محیط توسعهٔ backend

> **مخاطب:** مهندس تازه‌وارد backend. **وضعیت:** فاز ۰ نقشهٔ راه (اسکلت backend و زیرساخت توسعه).
> **مرجع‌ها:** [۰۱ §۵-۲۵ درخت monorepo](../design/01-architecture.md)، [ADR 0001](../adr/0001-psycopg-pgbouncer.md)
> (PgBouncer)، [ADR 0002](../adr/0002-backend-skeleton.md) (اسکلت)، [ADR 0003](../adr/0003-alembic-baseline.md)
> (migration)، [ADR 0004](../adr/0004-toolchain-and-dev-infra.md) (ابزار و Compose).

## ۱. پیش‌نیازها

| ابزار | نسخه | یادداشت |
|---|---|---|
| uv | ≥ 0.11.17 و < 0.12 | `required-version` در `backend/pyproject.toml` |
| Python | 3.13.x | uv خودش انتخاب می‌کند؛ ایمیج 3.13.13 است |
| PostgreSQL | 18.7 یا بالاتر | خوشهٔ محلی یا Compose |
| PgBouncer | 1.26.2 | فقط برای آزمون‌های R-07 و Compose |
| Docker و Compose | Compose v2 | اختیاری؛ برای `deploy/compose/dev.yml` |

همهٔ نسخه‌ها در [`deploy/versions.lock.toml`](../../deploy/versions.lock.toml) پین‌اند. در CI بی‌اینترنت همین بسته‌ها از
میرورهای داخلی (devpi، Harbor) خوانده می‌شوند (۰۱ §۵-۱۵).

## ۲. شروع سریع با خوشهٔ محلی

```bash
# خوشهٔ توسعه (پورت ۵۴۳۳، کاربر postgres)
pg_ctlcluster 18 hk start

cd backend
uv sync --frozen               # venv در backend/.venv؛ بی‌تغییر uv.lock
uv run ruff check              # lint
uv run ruff format --check     # قالب
uv run mypy                    # mypy --strict روی src، tests، migrations و tools/arch
uv run lint-imports            # قراردادهای DAG ماژول‌ها (backend/.importlinter)
uv run pytest                  # همهٔ آزمون‌ها، یکی‌یکی (پایگاه‌های p0b_* ساخته و حذف می‌شوند)؛ موازی: بخش ۳
```

`uv run hk lint arch` سه بررسی معماری را با هم انجام می‌دهد: DAG `ModuleSpec`ها، تازگی `.importlinter` و `lint-imports`.
`uv run hk codegen all` همهٔ فایل‌های تولیدی را می‌سازد (کد خطا، پیام‌ها، `.importlinter`، `api/__init__.py`، OpenAPI، بردار
جلالی) و با `--check` فقط تازگی آن‌ها را می‌سنجد. در برخورد merge هر طرف را بردارید و دوباره بسازید.

## ۳. آزمون‌ها

| متغیر | پیش‌فرض | معنا |
|---|---|---|
| `HK_TEST_PG_DSN` | `postgresql://postgres:postgres@localhost:5433/postgres` | DSN ابرکاربر خوشهٔ آزمون (ساخت و حذف پایگاه) |
| `HK_TEST_DB_PREFIX` | `p0b_` | پیشوند نام پایگاه‌های آزمون |
| `HK_DESIGN_SQL_DIR` | `docs/design/sql` مخزن | پوشهٔ فایل‌های SQL طراحی (مثلاً یک snapshot) |
| `HK_TEST_PGBOUNCER_DSN` | خالی (آزمون‌های R-07 skip می‌شوند) | DSN نقش `hk_app` به PgBouncer؛ بخش ۵ |
| `HYPOTHESIS_PROFILE` | `dev` | `dev` (۵۰ مثال)، `ci` (۲۰۰)، `nightly` (۲۰۰۰) |

- فقط آزمون‌های بی‌پایگاه: `uv run pytest -m "not db"`.
- موازی، در سه گام (job `test-py` همین است):

  ```bash
  uv run pytest -m "not db" -n auto
  uv run pytest -m "db and not serial" -n 3 --dist worksteal   # هر آزمون پایگاه خودش را از یک الگوی مشترک کپی می‌کند
  uv run pytest -m "db and serial"                             # نقش‌های خوشه، کل SQL طراحی و سنجش زمان: تنها
  ```

- آزمون پایگاه‌دار تازه `serial` می‌خواهد فقط اگر نقش یا تنظیم خوشه را عوض کند، کل SQL طراحی را اعمال کند، بیش از حدود ۳۰
  اتصال هم‌زمان بگیرد (سقف پیش‌فرض خوشه برای همهٔ کارگرها ۱۰۰ است) یا زمان را بسنجد
  (ADR 0008 §۱). دو اجرای جدا روی یک خوشه `HK_TEST_DB_PREFIX` جدا می‌خواهند.
- پوشش `kernel` (دروازهٔ CI ≥ ۸۵٪، فقط آزمون‌های بی‌پایگاه):

  ```bash
  uv run coverage erase && uv run coverage run -m pytest -m "not db" -n auto && uv run coverage combine && uv run coverage report
  ```

- `tests/migration/test_design_suite.py` شمای `hk migrate` را با شمای psql می‌سنجد و آزمون‌های SQL طراحی را روی آن اجرا
  می‌کند (کمتر از یک دقیقه). `hk migrate` نصب تازه را خودش `ANALYZE` می‌کند. اگر پایگاه را با `psql -f` و بی
  `hk migrate` می‌سازید، پیش از سنجیدن زمان `ANALYZE` بزنید؛ بی آن آزمون دفتر کل حدود چهار برابر کندتر است.
- آزمون‌های پایگاه داده‌ای با نقش‌های زمان اجرا (`hk_app`، `hk_platform_app`) وصل می‌شوند. روی خوشهٔ محلی، اگر ورود ممکن
  نباشد، fixture همان کار `docs/design/sql/dev_roles.sql` را می‌کند (رمز هر نقش = نام نقش). روی خوشهٔ غیرمحلی خودتان
  اجرا کنید: `psql -v hk_dev_ok=1 -d <db> -f docs/design/sql/dev_roles.sql`.
- پاک کردن پایگاه‌های جامانده از آزمون قطع‌شده:

```bash
psql -X -h localhost -p 5433 -U postgres -d postgres -Atc \
  "SELECT format('DROP DATABASE %I WITH (FORCE);', datname) FROM pg_database WHERE datname LIKE 'p0b\_%'" \
  | psql -X -h localhost -p 5433 -U postgres -d postgres
```

هارنس SQL طراحی جدا از pytest است و باید سبز بماند:

```bash
PREFIX=hk_it bash docs/design/sql/run_all.sh     # از ریشهٔ مخزن؛ ۷۸ گام
```

**وقتی فایل‌های SQL طراحی هم‌زمان در حال ویرایش‌اند** (کار هم‌زمان چند نفر روی `docs/design/sql`)، آزمون‌ها و هارنس را روی
یک snapshot از commit معلوم اجرا کنید تا نیمه‌کارهٔ دیگران نتیجه را خراب نکند. آزمون یکپارچهٔ `99_integration_test.sql`
فایل‌های `deploy/ci/*-allowlist.toml` را نسبت به پوشهٔ جاری می‌خواند، پس snapshot باید `deploy/ci` را هم داشته باشد
(وگرنه `A5.secdef_allowlist_file_mirrors` و `A9.read_only_allowlist_file_mirrors` قرمز می‌شوند):

```bash
SNAP=$(mktemp -d)
git archive <commit> docs/design/sql deploy/ci | tar -x -C "$SNAP"
(cd "$SNAP" && PREFIX=hk_it bash docs/design/sql/run_all.sh)              # هارنس از ریشهٔ snapshot
(cd backend && HK_DESIGN_SQL_DIR="$SNAP/docs/design/sql" uv run pytest)   # baseline و آزمون‌های پایگاه داده
```

## ۴. ساخت پایگاه توسعه با `hk migrate` و اجرای API

```bash
export PGPASSWORD=postgres
psql -X -h localhost -p 5433 -U postgres -d postgres \
  -c "CREATE DATABASE hk_dev ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'"

cd backend
# اجرای نخست baseline با نقش bootstrap (ابرکاربر)؛ DSN فقط از راه SecretRef (env:// فقط در dev و test)
HK_DEPLOYMENT=dev HK_DB__URL_PRIMARY=env://HK_DEV_BOOTSTRAP_DSN \
HK_DEV_BOOTSTRAP_DSN=postgresql://postgres:postgres@localhost:5433/hk_dev \
  uv run hk migrate --plane data

# ورود توسعه‌ای نقش‌های زمان اجرا (فقط توسعه)
psql -X -h localhost -p 5433 -U postgres -d hk_dev -v hk_dev_ok=1 -f ../docs/design/sql/dev_roles.sql

# API با نقش hk_app؛ در dev نقش hk_dispatcher مستأجر را از slug میزبان پیدا می‌کند
export HK_DEPLOYMENT=dev HK_LOG_FORMAT=console \
  HK_DB__URL_PRIMARY=env://HK_DEV_APP_DSN HK_DB__URL_DISPATCHER=env://HK_DEV_DISPATCHER_DSN \
  HK_DEV_APP_DSN=postgresql://hk_app:hk_app@localhost:5433/hk_dev \
  HK_DEV_DISPATCHER_DSN=postgresql://hk_dispatcher:hk_dispatcher@localhost:5433/hk_dev \
  HK_OBJECT_STORE__FS_ROOT="$PWD/../out/dev/objects" HK_KMS__MASTER_KEY_FILE="$PWD/../out/dev/master.key"
uv run hk keys init-master           # یک بار؛ راز رمزساز (TOTP) با آن مهر می‌شود و مالک بی رمزساز وارد کسب‌وکار نمی‌شود
uv run hk serve --role api --port 8000
uv run hk worker --with-scheduler    # ترمینال دیگر: کارهای پس‌زمینه، رویدادها و زمان‌بند (ADR 0011)

tail -f ../out/dev/dev_sms.log       # پیامک‌های ساختگی: کد ورود و پیوند دعوت (فقط HK_DEPLOYMENT=dev)
curl -s localhost:8000/healthz       # {"status":"ok"}
curl -s localhost:8000/readyz        # پایگاه داده و head اسکیما
```

صفحهٔ کنترل همین روند را روی پایگاه جدا دارد: `hk migrate --plane control` با `HK_PLANE=control` و
`HK_PLATFORM_DB__URL_PRIMARY`، و `hk serve --plane control --role platform-api`. `uv run hk config check` پیکربندی
نهایی را (فقط ارجاع راز، هرگز مقدار) چاپ می‌کند. پیکربندی نامعتبر یعنی شروع نشدن (کد خروج ۲). خطای
پیش‌بینی‌نشده کد خروج ۷۰ دارد و متن آن از دادهٔ شخصی پاک شده است.

بیرون از `dev` و `test` نقش‌های HTTP سه چیز دیگر هم می‌خواهند (متغیر محیط یا جدول `[http]` و `[kms]` در فایل TOML؛
[ADR 0012 §۹](../adr/0012-http-edge.md)، [ADR 0014 §۱۲](../adr/0014-identity-and-login.md)):

- `HK_HTTP__TRUSTED_PROXIES='["10.0.0.5/32"]'`: نشانی خود پراکسی‌ها. اجباری است و نصب بی پراکسی `[]` می‌دهد؛ بی آن سقف نرخ همهٔ
  کاربران یکی می‌شود.
- `HK_HTTP__CURSOR_KEY=file:///…`: راز امضای cursor و hash کلید تکرار. بلیت‌های ورود هم با آن امضا
  می‌شوند، پس نقش `api` بی آن بالا نمی‌آید. در توسعه از راز اتصال پایگاه مشتق می‌شود و چرخش رمز پایگاه صفحه‌بندی باز و تکرار
  درخواست‌های پیشین را می‌شکند.
- کلید اصلی نصب: `hk keys init-master` آن را در `/etc/hesabketab/secrets/master.key` می‌سازد (`HK_KMS__MASTER_KEY_FILE` جای
  دیگری می‌گوید). بی آن یا با دسترسی بازتر از `0600` نقش `api` بالا نمی‌آید. نسخهٔ پشتیبان آن را بیرون از سرور نگه دارید.

| فرمان | کار |
|---|---|
| `hk serve --role api\|edge\|assistant\|platform-api [--plane] [--grace S]` | سرور HTTP (uvicorn)؛ پس از SIGTERM هر درخواست باز ۲۰ ثانیه فرصت دارد |
| `hk migrate [--plane data\|control] [--revision] [--sql]` | ارتقای اسکیما با اتصال مستقیم؛ downgrade ندارد |
| `hk openapi export [--plane data\|control] [--output F] [--check [F]]` | قرارداد OpenAPI 3.1؛ `--check` بی `--plane` هر دو صفحه را با فایل commitشده می‌سنجد |
| `hk openapi breaking [--base REF]` | تغییر ناسازگار نسبت به آخرین tag انتشار (oasdiff) |
| `hk lint arch`، `hk lint modules` | بررسی‌های معماری |
| `hk lint errors`، `hk lint invariants` | کاتالوگ خطا؛ گزارش قاعده‌های INV بی آزمون |
| `hk lint gucs` | هر `SET`/`set_config` در پایتون و SQL ثبت‌شده و در جای مجاز خودش است |
| `hk lint routes`، `hk lint events` | سیاست، مجوز و نام هر مسیر؛ رویدادها و مشترک‌ها در برابر کاتالوگ SQL |
| `hk migrations lint [--sql-dir D]` | یک head، فراداده و کارهای مجاز هر فاز؛ نوشتن SQL برای squawk |
| `hk codegen <name>\|all [--check]` | فایل‌های تولیدی |
| `hk config check` | اعتبارسنجی پیکربندی |
| `hk worker [--queues Q] [--concurrency N] [--heavy-cap N] [--grace S] [--with-scheduler]` | اجرای کارها و رساندن رویدادها؛ SIGTERM کارهای در جریان را تا `--grace` ثانیه تمام می‌کند. ورود هر فایل اکسل تا ۵۱۲ مبی‌بایت می‌گیرد و چهار کار سنگین با هم می‌رود، پس کارگر حدود ۲ گیبی‌بایت حافظهٔ آزاد می‌خواهد؛ روی ماشین کوچک `--heavy-cap 1` |
| `hk scheduler` | زمان‌بندی‌ها و کارهای سیستمی؛ چند نسخهٔ هم‌زمان بی‌خطر است |
| `hk keys init-master\|verify\|rotate-tenant\|destroy-tenant` | کلید اصلی نصب On-prem و کلید مستأجرها؛ هیچ کلیدی چاپ نمی‌شود |
| `hk verify audit --all-tenants\|--tenant T\|--file F` | راستی‌آزمایی مستقل زنجیرهٔ ممیزی، یا یک فایل خروجی بی پایگاه داده |
| `hk control keygen\|provision new\|state new\|state set-status\|route build` | ساخت و امضای سندهای کنترل؛ هیچ پایگاه داده‌ای نمی‌خواهد ([راهنمای کسب‌وکارها](tenants.md)) |
| `hk tenant bootstrap\|apply-state\|status\|sync-roles` | ساخت کسب‌وکار از فرمان امضاشده، اعمال وضعیت و نمای مسیریابی |
| `hk hkx export\|verify\|import\|keygen` | خروجی کامل یک کسب‌وکار و درون‌ریزی آن در نصب دیگر |
| `hk serve --internal` | شنوندهٔ داخلی با TLS دوطرفه؛ فقط با `HK_SUPPORT_ACCESS_ENABLED=true` |
| `hk backfill` | هنوز ساخته نشده؛ کد خروج ۶۹ |

## ۵. PgBouncer محلی (آزمون‌های R-07)

```bash
apt-get install -y pgbouncer                 # 1.26.2 یا تازه‌تر از مخزن pgdg
mkdir -p /tmp/hk-pgbouncer && cd /tmp/hk-pgbouncer
sed -e 's#^\* = host=postgres port=5432#* = host=127.0.0.1 port=5433#' \
    -e 's#^listen_addr = 0.0.0.0#listen_addr = 127.0.0.1#' \
    -e "s#^auth_file = .*#auth_file = $PWD/userlist.txt#" \
    /path/to/hesabketab/deploy/postgres/pgbouncer.ini > pgbouncer.ini
cp /path/to/hesabketab/deploy/compose/pgbouncer/userlist.txt .
chown -R postgres: . && sudo -u postgres pgbouncer pgbouncer.ini &     # پس‌زمینه؛ پورت ۶۴۳۲

cd /path/to/hesabketab/backend
HK_TEST_PGBOUNCER_DSN=postgresql://hk_app:hk_app@127.0.0.1:6432/postgres \
  uv run pytest tests/security/test_context.py
```

PgBouncer باید در حالت `transaction` و با ورودی `*` در `[databases]` باشد (آزمون نام پایگاه را عوض می‌کند).
اسکریپت شواهد ADR 0001: `uv run python ../tools/spikes/r07_pgbouncer.py --help`.

## ۶. Compose توسعه

```bash
docker compose -f deploy/compose/dev.yml up -d --build                 # postgres، pgbouncer، valkey، migrate، dev-roles، api
docker compose -f deploy/compose/dev.yml --profile control up -d       # + migrate-control، platform-api (پورت ۸۱۰۰)
docker compose -f deploy/compose/dev.yml logs -f api
docker compose -f deploy/compose/dev.yml down -v                        # حذف کامل همراه دادهٔ پایگاه
```

پورت‌ها فقط روی `127.0.0.1`اند: PostgreSQL ۵۴۳۲، PgBouncer ۶۴۳۲، Valkey ۶۳۷۹، API ۸۰۰۰. رمزهای Compose «شناخته‌شدهٔ
توسعه»اند و در هیچ استقراری به کار نمی‌روند. ایمیج backend از ریشهٔ مخزن ساخته می‌شود:
`docker build -f backend/Dockerfile -t hk-backend:dev .`

## ۷. کارهای روزمره

| کار | فرمان (از `backend/`) |
|---|---|
| افزودن یا تغییر وابستگی | ویرایش `pyproject.toml` (نسخهٔ دقیق) ← `uv lock` ← هم‌گام کردن `deploy/versions.lock.toml` |
| وصلهٔ امنیتی پس از مهلت نسخه‌ها | [ci.md §۵](ci.md#۵-وقتی-آسیبپذیری-قرمز-است) (`exclude-newer-package` و `[python.security_floor]`) |
| تغییر DAG ماژول‌ها | `SPEC` ماژول + ردیف `core.module_registry()` + ADR ← `uv run hk codegen importlinter` |
| تغییر API، DTO عمومی، کاتالوگ خطا یا پیام‌ها | `uv run hk codegen all` |
| کد خطای تازه | `<module>/api/errors/*.yaml` با متن fa و en ← `uv run hk codegen errors` |
| revision تازه | `uv run alembic -n data revision -m "<module>_<slug>"` ← فایل را به `versions/<YYYY>/` ببرید و `hk_meta` را پر کنید |

## ۸. عیب‌یابی

| نشانه | علت و راه |
|---|---|
| `connection refused` روی ۵۴۳۳ | خوشه خاموش است: `pg_ctlcluster 18 hk start` |
| `password authentication failed for user "hk_app"` | `dev_roles.sql` روی خوشه اجرا نشده (بخش ۳) |
| `WrongDatabaseError` در migrate | migrate صفحهٔ داده روی پایگاه کنترل یا برعکس (ADR 0003 بند ۵) |
| `backend/.importlinter is stale` | `uv run hk codegen importlinter` |
| پیکربندی رد شد: `database target must be explicit in the DSN` | در On-prem و لبه `host` صریح لازم است و `service`، `PGHOSTADDR` و `PGSERVICE` مجاز نیست (ADR 0002 §۵) |
| `PsqlMetaCommandError` | فایل SQL طراحی فرمان psql غیرمجاز دارد؛ فقط `\set ON_ERROR_STOP` مجاز است |
| readyz: `schema: missing` یا `mismatch` | `hk migrate` اجرا نشده یا نسخهٔ برنامه با head پایگاه نمی‌خواند |
| هارنس: فقط `A5.secdef_allowlist_file_mirrors` و `A9.read_only_allowlist_file_mirrors` قرمز | هارنس از ریشهٔ مخزن (یا snapshot همراه `deploy/ci`) اجرا نشده است (بخش ۳) |
| PgBouncer محلی: `could not open … pgbouncer.ini` | کاربر `postgres` به پوشهٔ پیکربندی دسترسی ندارد؛ پوشه‌ای مثل `/tmp/hk-pgbouncer` بسازید (بخش ۵) |
