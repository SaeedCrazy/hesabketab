# ADR 0004 — پین وابستگی‌ها، ابزار کیفیت و زیرساخت توسعهٔ فاز ۰

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۶ آذر ۱۴۰۵ (2026-11-27)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-12، §۳-ب (پشتهٔ پین‌شده و قاعدهٔ انتخاب)، §۵-۱۲، §۵-۱۵،
  §۵-۱۶، §۵-۲۰، §۵-۲۵؛ C-06 (کف وصلهٔ امنیتی)

## تصمیم‌ها

### ۱. پروژهٔ Python

- `backend/` پروژهٔ uv است (`uv_build==0.11.17` به‌عنوان build backend، هم‌نسخهٔ uv طراحی)، `requires-python >=3.13,<3.14`
  و نسخهٔ CalVer `2026.11.0` (همان قالب CHECK ستون `core.deployment_info.app_version`).
- همهٔ وابستگی‌های مستقیم دقیق پین‌اند (۰۱ §۳-ب) و `uv.lock` با hash commit می‌شود. برای بازتولیدپذیری وابستگی‌های
  **گذرا** همان قاعدهٔ طراحی در خود پروژه نوشته شد: `[tool.uv] exclude-newer = "2026-06-01T00:00:00Z"`. وصلهٔ امنیتی
  جدیدتر (C-06) با `exclude-newer-package` همین‌جا ثبت می‌شود.
- **`httpx2` به‌جای `httpx`:** Starlette 1.2.1 (که FastAPI 0.136.3 قفل می‌کند) `TestClient` را روی `httpx2` می‌برد و
  استفاده از `httpx` را با `StarletteDeprecationWarning` منسوخ می‌کند؛ با `filterwarnings = error` آزمون‌ها می‌شکستند.
  `httpx2==2.2.0` (BSD-3، آخرین نسخه پیش از 2026-06-01) فقط در گروه dev است.
- ابزار کیفیت: ruff 0.15.15 (`ruff.toml`؛ قواعد امنیت، async، pytest و منع import نسبی؛ متن فارسی از قواعد
  «هم‌شکل» RUF001 تا RUF003 معاف است و شناسهٔ غیر ASCII همچنان ممنوع)، mypy 2.1.0 با `strict` و افزونهٔ pydantic
  (`mypy.ini`؛ فقط فایل‌های revision با نام عددی بیرون‌اند و منطقشان در `kernel.db` بررسی می‌شود)، import-linter 2.11
  (ADR 0002)، pytest 9 با `--import-mode=importlib`، `--strict-markers` و `filterwarnings = error`، Hypothesis با سه
  پروفایل `dev`، `ci` و `nightly` (`HYPOTHESIS_PROFILE`).

### ۲. آزمون روی PostgreSQL واقعی

- `HK_TEST_PG_DSN` (پیش‌فرض خوشهٔ توسعهٔ `localhost:5433` با ابرکاربر) و `HK_TEST_DB_PREFIX` (پیش‌فرض `p0b_`، یعنی
  «پایگاه‌های آزمون backend»): هر آزمون پایگاه خودش را با دستور R-DB می‌سازد و حذف می‌کند، پس `pytest -n auto` امن است.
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
- **`deploy/docker/pgbouncer/Dockerfile`:** PgBouncer 1.26.1 روی همان ایمیج پین‌شدهٔ PostgreSQL (که مخزن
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
  خام Ed25519؛ تنها استثناها رمزهای شناخته‌شدهٔ توسعه (نقش = رمز) و بردارهای آزمون‌اند. regexها با RE2 (بی back-reference)
  سازگارند. اجرای gitleaks در این محیط ممکن نبود و در job `secrets` انجام می‌شود.
- `.gitignore` ریشه برای Python، Node، بیلد، بومی، راز محلی و کار موقت.

## پیامدها

- ارتقای هر وابستگی یعنی تغییر هم‌زمان pyproject، uv.lock و versions.lock.toml؛ آزمون قرارداد ناهمخوانی را می‌گیرد.
- شمار `TODO-pin`ها فهرست کار ایستگاه واردات پیش از نخستین انتشار است.

## گزینه‌های ردشده

- **hatchling به‌جای uv_build:** وابستگی بیلد دیگر در میرور devpi بی سود.
- **ماندن روی httpx با چشم‌پوشی از هشدار:** `filterwarnings = error` را سست می‌کرد.
- **ایمیج PgBouncer شخص ثالث:** نگهداری و امضای نامعلوم؛ زنجیرهٔ تأمین را بزرگ‌تر می‌کرد.
