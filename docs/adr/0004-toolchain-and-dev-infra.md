# ADR 0004 — پین وابستگی‌ها، ابزار کیفیت و زیرساخت توسعهٔ فاز ۰

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۶ آذر ۱۴۰۵ (2026-11-27)
- **آخرین ویرایش:** ۲ دی ۱۴۰۵ (2026-12-23)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-12، §۳-ب (پشتهٔ پین‌شده و قاعدهٔ انتخاب)، §۵-۱۲، §۵-۱۵،
  §۵-۱۶، §۵-۲۰، §۵-۲۵؛ C-06 (کف وصلهٔ امنیتی)

## تصمیم‌ها

### ۱. پروژهٔ Python

- `backend/` پروژهٔ uv است (`uv_build==0.11.17` به‌عنوان build backend، هم‌نسخهٔ uv طراحی)، `requires-python >=3.13,<3.14`
  و نسخهٔ CalVer `2026.11.0` (همان قالب CHECK ستون `core.deployment_info.app_version`).
- همهٔ وابستگی‌های مستقیم دقیق پین‌اند (۰۱ §۳-ب) و `uv.lock` با hash commit می‌شود. برای بازتولیدپذیری وابستگی‌های
  **گذرا** همان قاعدهٔ طراحی در خود پروژه نوشته شد: `[tool.uv] exclude-newer = "2026-06-01T00:00:00Z"`. وصلهٔ امنیتی
  جدیدتر (C-06) با `exclude-newer-package` همین‌جا ثبت می‌شود: تاریخ هر بسته روز پس از انتشار کمینهٔ نسخهٔ وصله‌شده است
  تا resolve تکرارپذیر بماند، و همان کمینه در `[python.security_floor]` از `deploy/versions.lock.toml` ثبت است.
  `lock_check.py` برابری دو فهرست را و پایین‌تر نبودن `uv.lock` از کف را می‌سنجد.
- **وصله‌های امنیتی جاری** (ارتقای ۲ دی ۱۴۰۵؛ پنج waiver ADR 0008 §۶ با آن برداشته شد و osv-scanner روی هر سه قفل بی
  یافته است):

  | بسته | از | به | چرا |
  |---|---|---|---|
  | `anyio` | 4.13.0 | 4.14.2 | GHSA-82r6-8w77-94w6، GHSA-5p39-cfhj-2xmp |
  | `starlette` | 1.2.1 | 1.3.1 | GHSA-82w8-qh3p-5jfq، GHSA-jp82-jpqv-5vv3 (در بازهٔ مجاز FastAPI 0.136.3) |
  | `pydantic-settings` | 2.14.1 | 2.14.2 | GHSA-4xgf-cpjx-pc3j |
  | `mako` (گذرا از Alembic) | 1.3.12 | 1.4.3 | GHSA-5639-2j2p-m4mx |
  | `httpx2`، `httpcore2` (dev) | 2.2.0 | 2.12.0 | GHSA-8xx6-hgc6-gc2m، GHSA-h4x7-gw46-3wm6، GHSA-pf96-p4fj-6566، GHSA-7mj9-2mp8-4m2p |
  | `idna` (dev) | 3.17 | 3.18 | یافته ندارد؛ کف خود `httpx2` 2.12.0 |
  | `certifi` (dev) | 2026.5.20 | حذف | `httpx2` از 2.12 مخزن گواهی سیستم را با `truststore` می‌خواند |

  `exclude-dependencies = ["httpx2-jsfetch"]`: این بسته فقط برای Pyodide است که هدف ما نیست.
- **`httpx2` به‌جای `httpx`:** Starlette 1.2.1 (که FastAPI 0.136.3 قفل می‌کند) `TestClient` را روی `httpx2` می‌برد و
  استفاده از `httpx` را با `StarletteDeprecationWarning` منسوخ می‌کند؛ با `filterwarnings = error` آزمون‌ها می‌شکستند.
  `httpx2` (BSD-3) فقط در گروه dev است.
- ابزار کیفیت: ruff 0.15.15 (`ruff.toml`؛ قواعد امنیت، async، pytest و منع import نسبی؛ متن فارسی از قواعد
  «هم‌شکل» RUF001 تا RUF003 معاف است و شناسهٔ غیر ASCII همچنان ممنوع)، mypy 2.1.0 با `strict` و افزونهٔ pydantic
  (`mypy.ini`؛ فقط فایل‌های revision با نام عددی بیرون‌اند و منطقشان در `kernel.db` بررسی می‌شود)، import-linter 2.11
  (ADR 0002)، pytest 9 با `--import-mode=importlib`، `--strict-markers` و `filterwarnings = error`، Hypothesis با سه
  پروفایل `dev`، `ci` و `nightly` (`HYPOTHESIS_PROFILE`).
- **پوشش `kernel`** (۰۱ §۵-۱۶، دروازهٔ `unit-py`): coverage 7.14.1 با پوشش شاخه‌ای روی آزمون‌های بی‌پایگاه؛ کمینهٔ ۸۵٪ و
  دامنه در `[tool.coverage]` از `backend/pyproject.toml` است و job `test-py` با پوشش کمتر شکست می‌خورد. امروز ۸۶٫۰٪؛
  بخش پوشش‌نیافته بیشتر `kernel/db/migrate.py` است که آزمون‌هایش پایگاه‌دارند. دامنه و کمینه را
  `deploy/ci/tests/test_run_local.py` نگه می‌دارد.

### ۲. آزمون روی PostgreSQL واقعی

- `HK_TEST_PG_DSN` (پیش‌فرض خوشهٔ توسعهٔ `localhost:5433` با ابرکاربر) و `HK_TEST_DB_PREFIX` (پیش‌فرض `p0b_`، یعنی
  «پایگاه‌های آزمون backend»): هر آزمون پایگاه خودش را با دستور R-DB می‌سازد و حذف می‌کند. **این برای اجرای موازی کافی
  نیست:** نام پایگاه‌ها برخورد ندارد، ولی کل SQL طراحی در یک تراکنش اعمال می‌شود و جدول قفل خوشه (`out of shared memory`)
  و `GRANT` نقش‌های خوشه (`tuple concurrently updated`) مشترک‌اند. پس `-n auto` فقط با `-m "not db"` امن است و آزمون‌های
  پایگاه‌دار ترتیبی اجرا می‌شوند، مگر روی خوشهٔ اختصاصی با `max_locks_per_transaction` بزرگ‌تر (ADR 0008 §۱).
  نشانهٔ `db` برای آزمون‌های پایگاه داده‌ای و `pgbouncer` برای آزمون‌های R-07 (`HK_TEST_PGBOUNCER_DSN`).
- ورود نقش‌های زمان اجرا با رمز توسعهٔ `dev_roles.sql` (رمز = نام نقش)؛ fixture فقط روی خوشهٔ محلی و فقط اگر ورود ممکن
  نباشد همان `ALTER ROLE … LOGIN PASSWORD` را اجرا می‌کند.
- testcontainers (طراحی ۰۱ §۹) در فاز ۰ به کار نرفت، چون runner بی دیمون Docker است؛ آزمون‌ها مستقل از نحوهٔ تأمین
  پایگاه‌اند و job `db-py` همان DSN را از service container می‌گیرد.

### ۳. `deploy/versions.lock.toml`

- منبع اجرایی همهٔ نسخه‌ها: زمان اجرا، بسته‌های Python (آینهٔ دقیق pyproject و uv.lock)، npm و بومی (تا آمدن
  lockfileهایشان)، ابزار CI با sha256، و ایمیج‌ها با **digest فهرست چندمعماری OCI** که در 2026-11-27 از رجیستری بالادست
  خوانده شد (postgres 18.7-trixie، python 3.13.13-slim-trixie، valkey 8.1.7-trixie، uv 0.11.17). digest یا sha256
  ناشناخته صریحاً `TODO-pin` است تا ایستگاه واردات پیش از نخستین انتشار پرش کند.
- `tests/contract/test_versions_lock.py` (هستهٔ job `lock-check`): برابری پین‌های backend با pyproject و uv.lock، وجود هر
  ایمیج ارجاع‌شده در Dockerfileها و Compose با همان ref و digest، نبود ایمیج بیرونی بی digest، کف‌های امنیتی، و شکل
  checksumها.

### ۴. ایمیج‌ها

- **`backend/Dockerfile`** چندمرحله‌ای: مرحلهٔ build با `uv sync --frozen --no-dev` (اول وابستگی‌ها، سپس پروژه به‌صورت
  non-editable)، مرحلهٔ runtime بی uv و بی کامپایلر با کاربر غیر root (`10001`)، `HEALTHCHECK` روی `/healthz`،
  `ENTRYPOINT ["hk"]`. context ساخت ریشهٔ مخزن است (baseline فایل‌های `docs/design/sql` را می‌خواند؛ ADR 0003) و
  `backend/Dockerfile.dockerignore` فقط مسیرهای لازم را می‌فرستد. هیچ `# syntax=` (دانلود frontend BuildKit) نیست.
  چیدمان ایمیج (venv نصب‌شده، `HK_BACKEND_ROOT`، `HK_DESIGN_SQL_DIR`) بی Docker شبیه‌سازی و `hk serve` از آن تا readyz
  «ready» از راه PgBouncer اجرا شد؛ ساخت واقعی ایمیج در این محیط ممکن نبود (دیمون Docker نیست) و در job `images` انجام
  می‌شود.
- **`deploy/docker/pgbouncer/Dockerfile`:** PgBouncer 1.26.2 روی همان ایمیج پین‌شدهٔ PostgreSQL (که مخزن
  apt.postgresql.org را از پیش دارد)، تا هیچ ایمیج یا مخزن بیرونی دیگری لازم نباشد؛ ایمیج رسمی پایداری برای PgBouncer
  نیست.

### ۵. Compose توسعه (`deploy/compose/dev.yml`)

`postgres` (18.7، `--data-checksums`، `pg_stat_statements`، پایگاه‌های `hk_dev` و `hk_platform_dev` با دستور R-DB)،
`pgbouncer` (`deploy/postgres/pgbouncer.ini`)، `valkey` (فقط کش، بی پایداری)، `migrate` (یک‌باره، نقش bootstrap)،
`dev-roles` (یک‌باره، `dev_roles.sql`)، `api` (از PgBouncer، با `url_direct` برای LISTEN)، و پروفایل `control`
(`migrate-control`، `dev-roles-control`، `platform-api`). DSNها با `env://` می‌آیند (فقط dev). `docker compose config`
برای هر دو پروفایل معتبر است.

### ۶. فایل‌های ریشه

- `.editorconfig` و `.gitattributes` (LF، CRLF فقط برای اسکریپت ویندوز، دودویی‌ها، lockfileها `linguist-generated` و
  `merge=binary`).
- `.gitleaks.toml`: قواعد پیش‌فرض به‌اضافهٔ کلید API حساب‌کتاب (`hk_<env>_<base32>`؛ D-21)، DSN با رمز درون‌خطی، و seed
  خام Ed25519؛ تنها استثناها رمزهای شناخته‌شدهٔ توسعه (نقش = رمز، فقط روی میزبان‌های توسعه) و نمونه‌های نام‌بردهٔ آزمون‌اند.
  regexها با RE2 (بی back-reference) سازگارند. job `secrets` آن را با gitleaks 8.30.1 روی تاریخچه و درخت کاری اجرا می‌کند
  و `deploy/ci/tests/test_gitleaks_config.py` هر قاعده و هر استثنا را می‌آزماید (ADR 0008 §۷).
- `.gitignore` ریشه برای Python، Node، بیلد، بومی، راز محلی و کار موقت.

## پیامدها

- ارتقای هر وابستگی یعنی تغییر هم‌زمان pyproject، uv.lock و versions.lock.toml (و برای وصلهٔ امنیتی، کف آن)؛ آزمون قرارداد
  و `lock_check.py` ناهمخوانی را می‌گیرند.
- شمار `TODO-pin`ها فهرست کار ایستگاه واردات پیش از نخستین انتشار است.

## گزینه‌های ردشده

- **hatchling به‌جای uv_build:** وابستگی بیلد دیگر در میرور devpi بی سود.
- **ماندن روی httpx با چشم‌پوشی از هشدار:** `filterwarnings = error` را سست می‌کرد.
- **ایمیج PgBouncer شخص ثالث:** نگهداری و امضای نامعلوم؛ زنجیرهٔ تأمین را بزرگ‌تر می‌کرد.
