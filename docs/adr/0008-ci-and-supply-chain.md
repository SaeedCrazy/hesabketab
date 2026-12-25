# ADR 0008 — خط لولهٔ CI، اجرای محلی و زنجیرهٔ تأمین آفلاین فاز ۰

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۷ آذر ۱۴۰۵ (2026-11-28)
- **آخرین ویرایش:** ۳ دی ۱۴۰۵ (2026-12-24)
- **دامنه:** `.forgejo/workflows/`، `.github/`، `tools/ci/`، `deploy/ci/`، `deploy/mirrors/`، `.gitleaks.toml`،
  بخش‌های `[npm]`، `[python.ci*]` و `[tools.*]` در `deploy/versions.lock.toml`
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-12، §۵-۱ (DAG)، §۵-۱۵ (زنجیرهٔ تأمین)، §۵-۱۶ (CI)،
  §۵-۲۳-۹ و §۵-۲۳-۱۰ (بودجه و دسترس‌پذیری)، §۵-۲۵ (درخت)؛ [نقشهٔ راه فاز ۰](../design/11-roadmap.md)؛ ADR 0004 (پین
  backend)، ADR 0007 (فضای کاری فرانت)، ADR 0009 (امضا و OpenBao)؛ راهنماها:
  [ci.md](../runbooks/ci.md) و [supply-chain-mirrors.md](../runbooks/supply-chain-mirrors.md)

## تصمیم‌ها

### ۱. یک منطق CI: `tools/ci/run-local.sh`

- همهٔ jobها در یک اسکریپت‌اند و workflowها فقط ابزار را آماده می‌کنند و `tools/ci/run-local.sh --ci <job>` را
  صدا می‌زنند (۰۱ §۵-۱۶ «هر job با `tools/ci/run-local.sh <job>` به‌صورت آفلاین قابل اجراست»). نتیجهٔ ماشین بازبین،
  Forgejo و GitHub یکی است و هیچ منطقی در YAML نیست.
- jobها به ترتیب اجرا می‌شوند، خروجی هر یک در `out/ci/logs/<job>.log` است (نشانی با `HK_CI_OUT`)، جدول
  PASS/FAIL/SKIP در پایان چاپ و در `out/ci/summary.txt` (و `GITHUB_STEP_SUMMARY`) نوشته می‌شود و هر FAIL کد خروج ۱
  می‌دهد. هر job در subshell با `set -e` اجرا می‌شود؛ اسکریپت در تابع `main` پیچیده شده تا ویرایش هم‌زمان فایل اجرای
  جاری را خراب نکند.
- **نبود وابستگی هرگز PASS نیست:** اگر PostgreSQL، PgBouncer یا ابزاری نباشد، با `--ci` همان job **شکست** است و هیچ گام
  دیگری اجرا نمی‌شود؛ محلی بقیهٔ آزمون‌ها اجرا و نتیجه SKIP با نام وابستگی می‌شود. PgBouncer که در ده ثانیه پاسخ ندهد هم
  شکست است. در bash، `set -e` در تابعی که درون شرط صدا زده شود خاموش است؛ پس گام‌های پیاپی با `&&` بسته‌اند تا build ناموفق
  پیش از `e2e` پنهان نماند. رفتار را `deploy/ci/tests/test_run_local.py` با ابزار ساختگی می‌سنجد.
- **نگاشت به جدول §۵-۱۶:**

  | job محلی | jobهای §۵-۱۶ | چه می‌کند |
  |---|---|---|
  | `lock-check` | `lock-check` | `uv lock --check --offline` (هر دو پروژه)، نصب محیط‌ها، `pnpm install --frozen-lockfile`، `deploy/ci/lock_check.py` |
  | `offline-build` | معیار خروج فاز ۰ | venv تازه و کپی تازهٔ فضای کاری pnpm با شبکهٔ بسته از cache گرم؛ آزمون واحد و build وب |
  | `secrets` | `secrets` | `gitleaks git` (کل تاریخچه) و `gitleaks dir` روی فایل‌های ردیابی‌شده و نادیده‌گرفته‌نشده |
  | `ci-self` | — | ruff، mypy، pytest روی `deploy/ci`؛ actionlint روی workflowها؛ `bash -n` و shellcheck |
  | `sql-harness` | `db-py` (هارنس) | `run_all.sh` (۷۸ گام) روی snapshot |
  | `sql-mutation` | `mutation-sql` | `run_all.sh mutation` (core، ledger، treasury_pos و commerce)؛ فقط با `--mutation` یا نام صریح |
  | `lint-py`، `type-py`، `arch-py` | همان‌ها | ruff، mypy --strict، `lint-imports`، `hk lint arch\|modules\|errors\|gucs\|routes\|events` و `hk codegen all --check` (DAG §۵-۱) |
  | `migrations-lint` | همان | `hk migrations lint` و squawk روی SQL آفلاین (ADR 0010 §۸) |
  | `test-py` | `unit-py`، `db-py[direct]`، `db-py[pgbouncer]` | pytest بی‌پایگاه موازی با دروازهٔ پوشش `kernel` ≥ ۸۵٪ (ADR 0004 §۱)، سپس آزمون‌های پایگاه‌دار روی PostgreSQL 18 و از راه PgBouncer محلی (R-07) |
  | `openapi`، `api-contract` | همان‌ها | برابری سند commitشده و `oasdiff` نسبت به آخرین انتشار؛ schemathesis روی برنامهٔ زنده (ADR 0012 §۷) |
  | `uplink-catalog` | همان | نام رویدادهای uplink سلول در برابر کاتالوگ صفحهٔ کنترل روی دو پایگاه داده (INV-OPS-17؛ ADR 0011) |
  | `lint-fe`، `type-fe`، `unit-fe` | همان‌ها و `golden` | `pnpm -r lint/typecheck/test`؛ برابری تصادفی SQL در `packages/text` روی همان snapshot |
  | `build-fe` | `build-fe` | `pnpm -r build` (اسکنر Chromium 88) و `size-limit` (بودجهٔ §۵-۲۳-۹) |
  | `e2e` | `e2e-web` و `e2e-pos` | Playwright با axe (جدی و بحرانی صفر؛ §۵-۲۳-۱۰)، RTL، CSP، صندوق آفلاین |
  | `license` | `license-scan` و `sbom` | SBOM و دروازهٔ مجوز (بند ۴ و ۵) |
  | `vuln-scan` | `vuln-scan` | osv-scanner روی سه قفل و `vuln_gate.py` (بند ۶) |

- **موکول‌شده به فاز بعدی** (نقشهٔ راه یا §۵-۱۶ نام می‌برد ولی هنوز چیزی برای سنجیدن نیست):

  | job یا دروازه | فاز | چرا |
  |---|---|---|
  | `migrations-lint` (squawk) | ۱ | تنها migration امروز baseline است؛ قواعد قفل و `online_safe` از نخستین revision بعدی معنا دارد |
  | `lighthouse` | ۱ | بودجهٔ LCP و INP روی صفحه‌های واقعی معنا دارد؛ بودجهٔ حجم همین حالا در `build-fe` است |
  | `images` (build، Trivy، SBOM و امضای ایمیج) | ۱ | runner با BuildKit و Harbor می‌خواهد و سرور آن‌ها را مالک محصول هنوز نداده است (پرسش ۱۱ پژوهش)؛ خود امضا در ADR 0009 آزموده شد |
  | `asvs-trace` | ۱۳ (عرضه) | نقشهٔ راه دروازهٔ OWASP ASVS را کار همان فاز می‌داند |
  | `lint-rust`، `rust-test`، `android`، `desktop-win` | ۴ (پل سخت‌افزار)، ۱۰ و ۱۱ (`hkctl`) | کد `frontend/native/*` هنوز نیست (ADR 0007 §۱) |
- **SQL روی snapshot:** پیش‌فرض `git archive HEAD` از `docs/design/sql`، `docs/design/02-core-platform.md` و `deploy/ci` در `out/ci/sql-snapshot` (آزمون یکپارچه
  فهرست‌های `deploy/ci/*-allowlist.toml` را نسبت به ریشه می‌خواند)؛ `--sql-ref <commit>` یا `--sql-in-place`. همین
  snapshot به `HK_DESIGN_SQL_DIR` آزمون‌های backend و برابری SQL فرانت هم داده می‌شود تا ویرایش هم‌زمان SQL در درخت
  کاری نتیجه را خراب نکند.
- **پیشوند پایگاه:** `--db-prefix` یا `HK_CI_DB_PREFIX` (پیش‌فرض `hkci_`)؛ هر job زیرپیشوند خودش را دارد (`sql_`،
  `mut_`، `py_`، `fe_`) و در پایان فقط پایگاه‌های jobهای همان اجرا حذف می‌شوند تا اجرای هم‌زمان دیگری (مثلاً جهش) آسیب نبیند.
- **آزمون‌های پایگاه‌دار backend با سه کارگر اجرا می‌شوند** (`HK_CI_PYTEST_DB_WORKERS`؛ `0` یعنی یکی‌یکی). در فاز ۰ ترتیبی
  بودند، چون اعمال هم‌زمان کل SQL طراحی به «out of shared memory» (جدول قفل) و «tuple concurrently updated» (GRANT هم‌زمان
  نقش‌های خوشه) رسید. دروازهٔ موج ۲ علت را برداشت:
  - کل SQL فقط یک بار در یک پایگاه الگو اعمال می‌شود و همهٔ کارگرها همان را کپی می‌کنند. الگو تا کامل نشده نام خودش را
    نمی‌گیرد، پس کارگر دیگر هرگز الگوی نیمه‌کاره نمی‌بیند.
  - هر کاری که نقش‌های خوشه را می‌سازد یا عوض می‌کند زیر یک قفل مشورتی خوشه است (`tests/support/database.py::cluster_lock`).
  - آزمونی که حالت کل خوشه را می‌سنجد یا عوض می‌کند، کل SQL طراحی را اعمال می‌کند یا زمان را می‌سنجد نشانهٔ `serial` دارد و پس
    از بخش موازی، تنها اجرا می‌شود. هیچ آزمونی کم نشد: ۱۰۱۹ آزمون موازی و ۳۹ آزمون تنها همان ۱۰۵۸ آزمون پیشین‌اند.
  - اندازه‌گیری روی ماشین ۴ هسته‌ای با پروفایل `ci`: ترتیبی ۱۱۵۷ ثانیه؛ بخش موازی در ده اجرای پیاپی (هنوز با ۱۰۲۱ آزمون) ۳۳۶ تا ۴۳۵ ثانیه، هر ده سبز، و
    بخش `serial` ۱۸۹ تا ۲۲۱ ثانیه (نیمی از آن سنجش زمان ورود، INV-IAM-12).
  - پس از موج ۴ (۴۵۶۰ آزمون): `test-py` حدود ۲۷ دقیقه و `api-contract` با همان سه کارگر حدود ۸ دقیقه. ماشین‌های GitHub کندترند،
    پس سقف job به نام `backend` نود دقیقه شد (۴۵ دقیقه بود). همان درخت روی GitHub در ۳۹ دقیقه سبز شد (۲۳۶۲ ثانیه).
  - پس از موج ۵ (۴۹۱۳ آزمون و ۴۶۷ آزمون قرارداد) در دو اجرا روی همان ماشین ۴ هسته‌ای: `test-py` ۱۶۰۲ و ۱۷۰۳ ثانیه، `api-contract` ۵۴۷ و
    ۵۵۶، کل گروه `backend` ۳۷ و ۳۹ دقیقه؛ `e2e` با API واقعی ۱۵۴ و ۱۶۸ ثانیه و `lighthouse` ۱۴۱ و ۱۴۶. GitHub در موج ۴ حدود ۱٫۲ برابر
    کندتر بود، پس آن‌جا `backend` حدود ۴۶ دقیقه می‌گیرد: نیمی از سقف. برای همین دو تکه نشد. **اگر روی GitHub از ۷۰ دقیقه گذشت**،
    `api-contract` را به job خودش ببرید؛ آزمون `ci-self` نمی‌گذارد jobی در این جابه‌جایی گم یا دوباره اجرا شود.
  - job شبانهٔ `properties` همین آزمون‌ها را با ده برابر مثال Hypothesis اجرا می‌کند؛ سقفش ۱۸۰ دقیقه شد (۹۰ بود). این عدد برآورد است، چون
    runner خود Forgejo هنوز نیست.
  - PgBouncer آزمون درگاه آزاد می‌گیرد تا دو اجرای هم‌زمان به هم نخورند؛ `HK_CI_PGBOUNCER_PORT` درگاه ثابت می‌دهد.
  - service container در CI همان `max_connections` پیش‌فرض (۱۰۰) را دارد. دو آزمون «چهل درخواست هم‌زمان» هر کدام تا ۸۰ اتصال
    می‌گیرند و کنار دو کارگر دیگر به ۹۱ رسیدند؛ پس آن دو هم `serial` شدند. بقیهٔ بخش موازی روی خوشهٔ پیش‌فرض تا ۵۲ اتصال می‌گیرد.
  - دو اجرای جدا (مثلاً دو برش) روی یک خوشه هنوز پیشوند جدا می‌خواهند، و jobهای SQL طراحی نباید هم‌زمان با آن‌ها اجرا شوند.
- **خوشهٔ بی نقش (service container):** fixtureهای backend فقط روی خوشهٔ محلی `ALTER ROLE … LOGIN` می‌کنند، و PgBouncer پیش از
  آن‌ها با `hk_app` وصل می‌شود. پس `run-local.sh` یک‌بار `00_foundation` و `70_platform` و `dev_roles.sql` را روی پایگاه موقت
  اجرا می‌کند: روی میزبان غیرمحلی (Forgejo) همیشه، و روی میزبان محلی فقط اگر نقش `hk_app` نباشد (خوشهٔ تازه؛ در GitHub،
  service روی `localhost` است).

### ۲. Forgejo (هدف) و GitHub (امروز)

- **Forgejo** (`ci.yml`، `nightly.yml`): `runs-on: hk-linux` = ایمیج `hk/ci-runner` (`deploy/mirrors/forgejo-runner`)
  که uv، Python، Node، pnpm، psql 18، PgBouncer، shellcheck و ابزار باینری را از میرورها دارد؛ نشانی میرورها از
  متغیرهای سازمان (`vars.HK_*`) می‌آید و PostgreSQL service از Harbor با همان digest قفل است. actionها از mirror همان
  Forgejo (`DEFAULT_ACTIONS_URL = self`) خوانده می‌شوند.
- **GitHub** (`.github/workflows/ci.yml`): همان jobها؛ ابزار با action مرکب `.github/actions/toolchain` (نسخه‌ها از
  `versions.lock.toml` و `.node-version`)؛ PostgreSQL service از `docker.io` با همان digest. **هیچ ابزاری فقط با نسخه نصب
  نمی‌شود:** uv و pnpm مثل ابزار باینری با sha256 قفل از `install-tools.sh` می‌آیند (نه `pipx` و `npm -g`)، و مخزن
  apt.postgresql.org فقط با اثر انگشت کامل کلید `[apt.pgdg]` پذیرفته می‌شود (`tools/ci/install-pgdg.sh`) که PgBouncer را هم با
  نسخهٔ `[runtime]` نصب می‌کند.
- **nightly:** پروفایل Hypothesis «nightly»، جهش همهٔ بخش‌ها (core، ledger، treasury_pos و commerce دروازه، همان
  `MUT_SECTIONS` هارنس؛ بقیه گزارشی با `continue-on-error` تا بازمانده‌هایشان تعیین تکلیف شود)، build آفلاین و زنجیرهٔ تأمین با پایگاه OSV تازه.
- **پین actionها:** هر `uses:` با SHA کامل commit. GitHub: `actions/checkout` v6.1.0، `actions/setup-node` v6.5.0 و
  `actions/upload-artifact` v6.0.0، چون نسخه‌های پیشین روی Node 20 بودند که GitHub کنار می‌گذارد. Forgejo تا نخستین اجرای
  runner واقعی روی `actions/checkout` v4.2.2 و `actions/upload-artifact` v4.6.2 می‌ماند. `lock_check.py` تگ یا شاخه را رد می‌کند. این بررسی درخت YAML را می‌خواند، نه سطرها
  را: `uses` با نقل‌قول، سبک flow یا anchor، action محلی، `docker://` و هر `image` و `container` (با پیشوند رجیستری
  `${{ vars.X }}/` هم) سنجیده می‌شود، و گام `run` که ابزار را بی hash نصب کند (`pipx install`، `npm -g`، `curl … | sh`) رد
  است. actionlint 1.7.12 هر سه فایل را می‌سنجد
  (`.github/actionlint.yaml` برچسب `hk-linux` را می‌شناساند).

### ۳. میرور Python: `uv.lock` نشانی PyPI را پین می‌کند

- آزمون نشان داد `uv sync --frozen` حتی با `UV_DEFAULT_INDEX` (یا `UV_INDEX_URL`) فایل‌ها را از نشانی‌های درون قفل
  (`files.pythonhosted.org`) می‌خواهد؛ پس در شبکهٔ بی‌اینترنت با devpi کار نمی‌کند. و `uv lock --check` با ایندکس دیگر
  دوباره resolve می‌کند و به «publish time» نیاز دارد (exclude-newer) که ایندکس PEP 503 ساده ندارد.
- **تصمیم:** حالت میرور `HK_UV_MIRROR=1` (در workflowهای Forgejo): محیط‌ها با `uv export --frozen --format
  requirements-txt` و `uv pip sync --require-hashes` از `UV_DEFAULT_INDEX` ساخته می‌شوند (همان «hashهای `uv.lock`
  (`--require-hashes`)» جدول §۵-۱۵-۱) و `UV_NO_SYNC=1` نصب دوباره را می‌بندد؛ سازگاری قفل با
  `uv lock --check --offline` بی متغیر ایندکس سنجیده می‌شود (مسیر سریع؛ قفل ناهم‌خوان شکست می‌خورد). قفل همچنان با
  PyPI ساخته و commit می‌شود (GitHub و توسعه).
- **اثبات محلی** (به‌جای devpi یک ایندکس PEP 503 ایستا از wheelhouse ساخته‌شده با `import/pypi.sh`؛ cache خالی uv،
  پروکسی اینترنت مرده): `lock-check`، `lint-py`، `type-py`، `arch-py` و `ci-self` سبز؛ سپس `offline-build` با
  `UV_OFFLINE=1` از cache همان میرور سبز.
- `pnpm-lock.yaml` فقط `integrity` دارد و نشانی ندارد؛ `npm_config_registry` (Verdaccio) کافی است.

### ۴. دروازهٔ مجوز (`deploy/ci/license_gate.py`)

- **منبع مجوز = SBOM**، نه `pip-licenses` و `license-checker-rseidelsohn` جدول §۵-۱۵-۲: هر دو همان فرادادهٔ نصب‌شده را
  می‌خوانند که SBOM CycloneDX هم دارد؛ یک ارزیاب برای هر دو اکوسیستم و دو ابزار کمتر در میرور.
- معنای سیاست (سرآیند `license-policy.toml`): exception (بسته + مجوز + scope) → deny (glob؛ مگر internal_ops و
  `internal_ops_allow`) → allow → review (بی exception رد) → unknown = deny. `OR` بهترین شاخه، `AND` و چند مجوز اعلام‌شده
  بدترین. **هر مجوز اعلام‌شده که به SPDX نگاشت نمی‌شود «ناشناخته» و رد است، کنار مجوز روشن هم** (وگرنه
  «MIT + Other/Proprietary License» سبز می‌شد). تنها استثنا classifier «BSD License» است که فقط شمار بندها را نمی‌گوید:
  کنار شناسهٔ روشن نادیده و به‌تنهایی ناشناخته است. GPL، LGPL و AGPL بی نسخه یعنی «هر نسخه» و با همان نام رد یا بازبینی
  می‌شوند. رفع ابهام فقط با `[[clarifications]]` (بسته + نسخهٔ دقیق + شاهد از فایل LICENSE همان نسخه).
- **افزوده‌ها به متن طراحی (با شاهد):**
  - `psycopg-binary` همان exception‌های `psycopg` (extra «binary» در backend؛ طراحی آن را نام نبرده بود).
  - `chardet` (LGPL-2.1-or-later؛ فقط `deploy/ci` از راه cyclonedx-bom) و `caniuse-lite` (CC-BY-4.0؛ دادهٔ browserslist
    در build) فقط در scope build.
  - clarification برای `vazirmatn` (OFL-1.1)، `import-linter` و `grimp` (BSD-2-Clause)، `jsonpointer` (BSD-3-Clause) و
    `chardet` (متن LICENSE نسخهٔ ۲٫۱).
  - `[shipped_extra].npm`: `vazirmatn` (فونت) و `tailwindcss` (CSS) که dev-dependencyاند ولی خروجی‌شان در dist است.
  - نحو: متن طراحی کلیدهای exception را با «;» در یک سطر نوشته بود که TOML معتبر نیست؛ هر کلید یک سطر شد.
- scope: SBOMها `hk:scopes` دارند — `backend-image` (و `onprem-bundle`، `edge`)، `web-assets` (و `onprem-bundle`)،
  `test`/`ci-tools` برای گروه dev، build فرانت و ابزار `deploy/ci`. نتیجهٔ ۲ دی ۱۴۰۵: ۵۱۱ جزء، ۱۰۰۹ بررسی، صفر رد.

### ۵. SBOM (`deploy/ci/sbom.sh`)

- CycloneDX 1.6 JSON در `out/ci/sbom/` (commit نمی‌شود؛ `out/` در `.gitignore`): Python با `cyclonedx-py environment`
  روی venv جدای ساخته‌شده از `uv.lock` (زمان اجرا با `--no-dev`؛ dev منهای زمان اجرا)، JS با `deploy/ci/sbom_pnpm.py`.
- **`cyclonedx-npm` به کار نرفت:** روی `npm ls` تکیه دارد و چیدمان `node_modules/.pnpm` را نمی‌شناسد. `sbom_pnpm.py`
  گراف و integrity را از `pnpm-lock.yaml` و مجوز را از `package.json` نصب‌شده می‌خواند و با طرح رسمی 1.6 (حالت strict)
  اعتبارسنجی می‌کند.
- **مرز «تحویلی» در فرانت سه منبع دارد:** بستار `dependencies` برنامه‌ها (بی peer اختیاری)، بسته‌های دیده‌شده در
  sourcemap یک build آزمایشی جدا (`vite build --sourcemap hidden --outDir` بیرون از `dist`) و `[shipped_extra]`. بستهٔ
  ویژهٔ سکوی دیگر (و وابستگی‌هایی که فقط از راه آن لازم‌اند) با `hk:platform-optional` می‌آید و در scope build فقط هشدار
  است؛ runner همان سکو آن را می‌سنجد.
- `sbom_meta.py`: برچسب scope، کنار گذاشتن اجزای SBOM دیگر و SBOM تجمیعی `hesabketab.cdx.json`. با
  `SOURCE_DATE_EPOCH` (زمان آخرین commit) خروجی تکرارپذیر است. امضای SBOM: ADR 0009.

### ۶. آسیب‌پذیری (`deploy/ci/vuln_gate.py`، `vuln-waivers.toml`)

- osv-scanner 2.3.8 روی `backend/uv.lock`، `deploy/ci/uv.lock` و `frontend/pnpm-lock.yaml`؛ در Forgejo با
  `--offline-vulnerabilities` و `HK_OSV_DB_DIR` (نسخهٔ روزانهٔ ایستگاه). شکست: Critical/High (CVSS ≥ ۷ یا برچسب پایگاه)
  که نسخهٔ اصلاح‌شده دارد، مگر waiver با همان شناسه یا نام مستعار، همان بسته، اکوسیستم و نسخه؛ waiver بیش از ۳۰ روز،
  منقضی یا با تاریخ آینده شکست است.
- **بی‌خبری سبز نیست:** یافتهٔ دارای اصلاح با شدت نامعلوم مثل High است؛ گزارش بستهٔ مخرب (`MAL-*`) همیشه شکست است، بی
  اصلاح هم، و waiver نمی‌پذیرد؛ و فایلی که گزارش osv-scanner نیست (کلید `results` ندارد) کد خروج ۲ می‌دهد.
- **امروز هیچ waiverی نیست.** پنج waiver نخست (`anyio`، `starlette`، `certifi`، `httpcore2`، `httpx2`؛ انقضا 2026-12-28)
  با ارتقای ۲ دی ۱۴۰۵ برداشته شدند و osv-scanner روی هر سه قفل هیچ یافته‌ای ندارد، حتی Moderate (ADR 0004 §۱، ADR 0007 §۲).
- **حد:** قفل‌های زبان سنجیده می‌شوند، نه بسته‌های سیستم درون ایمیج و نه نسخهٔ ابزار زمان اجرا (PostgreSQL، PgBouncer،
  Valkey). آن‌ها با کف `[runtime.security_floor]` دستی پی گرفته می‌شوند تا job `images` با Trivy بیاید (بند ۱).

### ۷. رازها (`.gitleaks.toml`)

- gitleaks 8.30.1 در این محیط اجرا شد و دو یافتهٔ کاذب نشان داد (DSN ساختگی آزمون‌های backend با میزبان `db` و مقدار enum
  `tsp_taxpayer_key` در آزمون SQL). **در gitleaks 8.30 فهرست مجاز سراسری‌ای که `paths` دارد در اسکن `dir` کل فایل را
  نادیده می‌گیرد و `condition = "AND"` را نمی‌بیند** (`sources/common.go`، `shouldSkipPath`)؛ پس استثناها در سطح قاعده
  (`[[rules.allowlists]]`، که AND را رعایت می‌کند) نوشته شدند، از جمله افزودن فهرست مجاز به قاعدهٔ پایهٔ
  `generic-api-key` با همان id.
- **هیچ استثنایی کل یک پوشه را نمی‌پوشاند** (فهرست مجاز `docs/research/` و بردارهای JSON برداشته شد). قاعدهٔ DSN میزبان و
  پورت را هم در تطبیق دارد؛ رمز `postgres:postgres` فقط روی `localhost`، `127.0.0.1` و سرویس Compose مجاز است. اسکن با
  `--ignore-gitleaks-allow` است: توضیح `gitleaks:allow` در کد اثری ندارد و استثنا فقط با بازبینی همین فایل ممکن است.
- `deploy/ci/tests/test_gitleaks_config.py` ثابت می‌کند راز واقعی (DSN با میزبان دیگر حتی در پوشهٔ آزمون، کلید API
  حساب‌کتاب، کلید عمومی در همان فایل‌های SQL) یافته می‌شود و استثناهای مستند ساکت‌اند. کلید ساختگی آزمون نباید رشتهٔ
  الفبا داشته باشد: stopword پیش‌فرض gitleaks («abcdefghijklmnopqrstuvwxyz») آن را بی‌صدا رد می‌کند.

### ۸. ابزار باینری و «خزانهٔ ابزار»

- `[tools.*]` در `versions.lock.toml` برای gitleaks، actionlint، cosign و osv-scanner اکنون `asset`، `upstream` و sha256
  واقعی انتشار بالادست را دارد (آخرین نسخهٔ پیش از 2026-06-01؛ actionlint 1.7.12 افزوده شد). `tools/ci/install-tools.sh`
  از `HK_TOOL_VAULT_URL/<tool>/<version>/<asset>` (یا با `HK_TOOL_ALLOW_UPSTREAM=1` از بالادست) می‌گیرد، sha256 را
  می‌سنجد و «TODO-pin» را رد می‌کند؛ `import/tools.sh` همان چیدمان خزانه را می‌سازد (آزموده: دست‌کاری فایل خزانه رد شد).
- `uv`، `pnpm` و `node` هم `[tools.*]` دارند؛ نسخه‌شان باید برابر `[runtime]` باشد و ایمیج runner و action GitHub هر دو از
  همان‌ها نصب می‌کنند. Dockerfile runner نسخه یا sha256 دومی ندارد.
- **ابزار نصب‌شده در هر اجرا دوباره سنجیده می‌شود:** asset کنار ابزار نگه داشته و با sha256 قفل، و درخت نصب‌شده
  بایت‌به‌بایت با محتوای همان asset مقایسه می‌شود. باینری دست‌کاری‌شده در cache پایدار runner دوباره نصب می‌شود و در
  `--check` شکست است.
- `lock_check.py` هم‌خوانی `[npm]` با catalog فرانت (کار باز ADR 0007؛ `decimal.js` و دو بستهٔ برنامه‌ریزی‌شده به
  `[npm.planned]`)، `[python.ci*]` با `deploy/ci`، Node و pnpm و uv، کف وصله‌های امنیتی backend
  (`[python.security_floor]`، ADR 0004 §۱)، پین actionها و ایمیج‌های workflow و ایمیج runner را می‌سنجد.

### ۹. ابزار Python خود CI (`deploy/ci/pyproject.toml`)

پروژهٔ uv جدا (`package = false`؛ همان قاعدهٔ پین ADR 0004 و `exclude-newer`): cyclonedx-bom 7.3.0،
cyclonedx-python-lib 11.7.0 (با اعتبارسنج JSON)، PyYAML؛ dev: pytest، ruff، mypy. ۱۷۸ آزمون (دروازهٔ مجوز، SBOM pnpm،
تجمیع، waiver، هم‌خوانی قفل با جهش ساختگی، پیکربندی gitleaks، رفتار `run-local.sh`، اسکریپت‌های نصب، و هم‌خوانی بخش‌های جهش nightly با هارنس) در job
`ci-self`.

## پیامدها

- افزودن job تازه = یک تابع `job_<name>` در `run-local.sh` و یک job در هر workflow که همان را صدا بزند.
- تغییر `license-policy.toml`، `vuln-waivers.toml`، `.gitleaks.toml` و `deploy/` دو بازبین می‌خواهد (۰۱ §۵-۱۶).
- هر ابزار باینری تازهٔ CI: ردیف `[tools.<name>]` با asset و sha256، و `REQUIRED_TOOLS` در `lock_check.py`.

## کارهای باز

- sha256 ابزارهای دیگر `[tools.*]` (trivy، syft، oasdiff، squawk، …)؛ ساخت ایمیج runner و digest آن (این محیط دیمون Docker
  ندارد). نصب کامل `install-pgdg.sh` فقط روی runner GitHub اجرا می‌شود؛ این‌جا سنجش کلید آن آزموده شده است.
- devpi واقعی: PEP 691 و `upload-time` را بیازمایید تا `uv lock` (نه فقط `--check --offline`) هم از میرور کار کند.

## گزینه‌های ردشده

- **منطق CI در YAML:** دو نسخهٔ Forgejo و GitHub از هم جدا می‌شدند و بازبین نمی‌توانست همان را محلی اجرا کند.
- **`uv sync --frozen` با میرور:** نشانی‌های قفل را می‌خواهد (بند ۳).
- **قفل جدا برای devpi:** دو قفل برای یک پروژه؛ hashها همان‌اند و `--require-hashes` کافی است.
- **`cyclonedx-npm` یا cdxgen:** اولی pnpm را نمی‌شناسد؛ دومی وابستگی بزرگ و نامعلوم به میرور اضافه می‌کرد.
- **مرز تحویلی فقط با `dependencies`:** polyfillها و CSS و فونت که از dev-dependencyها در dist می‌نشینند پنهان می‌ماندند.
- **تمدید waiverها به‌جای ارتقا:** نسخهٔ وصله‌شده وجود داشت و C-06 ارتقا را مقدم می‌داند.
- **پین نسخهٔ uv و pnpm بی sha256 (`pipx install uv==…`):** نسخه جلوی بستهٔ جایگزین‌شده در ایندکس را نمی‌گیرد.
