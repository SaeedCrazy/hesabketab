# اجرای CI: محلی، Forgejo و GitHub

> **مخاطب:** هر توسعه‌دهنده و بازبین. **وضعیت:** فاز ۰ نقشهٔ راه. **تصمیم‌ها:** [ADR 0008](../adr/0008-ci-and-supply-chain.md)
> (CI و زنجیرهٔ تأمین) و [ADR 0009](../adr/0009-signing-openbao.md) (امضا). **مرجع طراحی:**
> [۰۱ §۵-۱۶](../design/01-architecture.md).

## ۱. یک فرمان

```bash
bash tools/ci/run-local.sh            # همهٔ jobها جز جهش؛ SQL روی snapshot از HEAD
```

خروجی: برای هر job یک خط PASS/FAIL/SKIP با زمان و مسیر لاگ، و جدول پایانی (هم در `out/ci/summary.txt`). هر FAIL یعنی کد
خروج ۱ و ۲۵ سطر آخر لاگ همان‌جا چاپ می‌شود. همین اسکریپت در Forgejo و GitHub با `--ci` اجرا می‌شود.

| گزینه | معنا |
|---|---|
| `<job> …` یا `<group>` | فقط این‌ها؛ گروه‌ها: `backend`، `frontend`، `sql`، `supply-chain` (`--list` همه را نشان می‌دهد) |
| `--mutation` | job `sql-mutation` (جهش نگهبان core، ledger، treasury_pos و commerce؛ حدود ۱۵ دقیقه روی ۴ هسته) را هم اجرا کن |
| `--sql-ref <commit>` / `--sql-in-place` | snapshot فایل‌های SQL طراحی از commit دیگر / درخت کاری بی snapshot |
| `--db-prefix p_` | پیشوند پایگاه‌های آزمون (پیش‌فرض `hkci_`؛ پایگاه‌های jobهای همین اجرا در پایان حذف می‌شوند: `<p>sql_`، `<p>mut_`، `<p>py_`، `<p>api_`، `<p>upl_`، `<p>fe_`)؛ `--keep-dbs` برای اشکال‌زدایی |
| `--offline` | بی هیچ شبکه (`UV_OFFLINE=1`، `pnpm --offline`) از cache گرم |
| `--fail-fast`، `--ci` | توقف با اولین شکست؛ حالت CI (نبود ابزار، PostgreSQL، PgBouncer یا Valkey = شکست، نه SKIP؛ خلاصه در `GITHUB_STEP_SUMMARY`) |

| متغیر | پیش‌فرض | معنا |
|---|---|---|
| `PGHOST` `PGPORT` `PGUSER` `PGPASSWORD` | `localhost` `5433` `postgres` | خوشهٔ PostgreSQL 18 آزمون (`pg_ctlcluster 18 hk start`) |
| `HK_CI_OUT` | `out/ci` | لاگ، SBOM، گزارش‌ها (commit نمی‌شود) |
| `HK_CI_TOOLS_DIR` | `~/.cache/hk-ci-tools` | ابزار باینری (`bin/` به PATH افزوده می‌شود) |
| `HK_UV_MIRROR` | — | `1` روی شبکهٔ میرور (devpi): نصب Python از خروجی قفل با `--require-hashes` |
| `HK_OSV_DB_DIR` | — | پایگاه آفلاین OSV؛ بی آن osv-scanner آنلاین است (فقط ماشین توسعه) |
| `HK_CI_PYTEST_DB_WORKERS` | `3` | شمار کارگرهای آزمون‌های پایگاه‌دار در `test-py` و `api-contract`؛ `0` یعنی یکی‌یکی. آزمون‌های `serial` همیشه تنها اجرا می‌شوند (ADR 0008 §۱) |
| `HK_CI_PGBOUNCER_PORT` | درگاه آزاد | درگاه ثابت PgBouncer آزمون؛ بی آن هر اجرا خودش درگاه آزادی میان ۲۰۰۰۰ تا ۲۹۹۹۹ برمی‌دارد |
| `MUTATION_JOBS`، `HK_MUTATION_SECTIONS` | `4`، `mutation` | موازی‌سازی و بخش‌های جهش (مثلاً `mutation:commerce`) |

## ۲. آماده‌سازی ماشین

```bash
pg_ctlcluster 18 hk start                         # یا هر PostgreSQL 18 با متغیرهای PG*
HK_TOOL_ALLOW_UPSTREAM=1 tools/ci/install-tools.sh # gitleaks، actionlint، cosign، osv-scanner، squawk، oasdiff با sha256 قفل
tools/ci/install-tools.sh --check                 # فقط سنجش: نسخه، sha256 و پیوندها
apt-get install -y shellcheck pgbouncer valkey-server # ci-self؛ pgbouncer ≥ 1.26.2 (مخزن pgdg) برای R-07؛ Valkey برای سقف نرخ و SSE
```

uv 0.11.x، Node ≥ 22.12 و pnpm 10 لازم‌اند (نسخه‌ها: `deploy/versions.lock.toml`). روی شبکهٔ داخلی به‌جای
`HK_TOOL_ALLOW_UPSTREAM` متغیر `HK_TOOL_VAULT_URL` (خزانهٔ ابزار) را بدهید. Chromium برای E2E: `HK_E2E_CHROMIUM` یا
مرورگر Playwright ([frontend-dev.md](frontend-dev.md)).

## ۳. jobها

| job | چه می‌کند | معمولاً چرا قرمز می‌شود |
|---|---|---|
| `lock-check` | `uv lock --check --offline` دو پروژه، نصب محیط‌ها، `pnpm install --frozen-lockfile`، `deploy/ci/lock_check.py` | قفل کهنه؛ نسخهٔ catalog بی ردیف `[npm]`؛ وصلهٔ امنیتی بی کف؛ action یا ایمیج پین‌نشده؛ نصب ابزار بی hash |
| `offline-build` | venv تازه و کپی تازهٔ فضای کاری pnpm با شبکهٔ بسته؛ آزمون واحد backend، build وب و آزمون `@hk/money` | cache گرم نیست (اول `lock-check`) |
| `secrets` | gitleaks روی تاریخچه و درخت کاری (فقط فایل‌های ردیابی‌شده یا نادیده‌گرفته‌نشده) | راز واقعی؛ DSN ساختگی آزمون که شکلش استثنای مستند ندارد (متن آزمون را عوض کنید، نه قاعده را؛ ADR 0008 §۷) |
| `ci-self` | آزمون و lint ابزار `deploy/ci`، actionlint، shellcheck | — |
| `sql-harness` | `run_all.sh` (۷۸ گام) روی snapshot | لاگ‌ها در `out/ci/harness/<prefix>/` |
| `sql-mutation` | جهش نگهبان (`MUT_ALLOW` در `run_all.sh`) | بازماندهٔ تازه: آزمون SQL همان محل را بیافزایید |
| `lint-py` `type-py` | ruff و mypy --strict | — |
| `arch-py` | `lint-imports`، `hk lint arch\|modules\|errors\|gucs\|routes\|events`، `hk codegen all --check`، و گزارش `hk lint invariants` (هرگز قرمز نمی‌کند) | تغییر DAG بی ADR؛ مسیر بی `hk_route` یا با مجوز ناموجود؛ فایل تولیدی کهنه (`hk codegen all`)؛ حذف یا تغییر کد خطای منتشرشده |
| `migrations-lint` | `hk migrations lint` و squawk روی SQL آفلاین revisionهای پس از baseline (`deploy/ci/squawk.toml`) | دو head؛ کار ممنوع در فاز `expand`؛ ایندکس بی `CONCURRENTLY`؛ قید بی `NOT VALID` |
| `test-py` | pytest بی‌پایگاه (موازی، با پوشش `kernel`) و پایگاه‌دار (۳ کارگر، سپس آزمون‌های `serial`؛ با PgBouncer محلی و Valkey) | پوشش `kernel` کمتر از ۸۵٪ (جدول `coverage report` در لاگ، سطرهای نپوشیده را می‌گوید)؛ شمای migration متفاوت با psql |
| `openapi` | `hk openapi export --check`، آزمون خود دروازه با تغییرهای ناسازگار کاشته‌شده، سپس `hk openapi breaking` نسبت به آخرین tag انتشار | سند کهنه (`hk codegen all`)؛ حذف یا تنگ‌تر کردن چیزی که منتشر شده است (ADR 0012 §۷) |
| `api-contract` | schemathesis روی برنامهٔ زنده و PostgreSQL: هر عملیات در برابر سند خودش، بی مجوز و با مستأجر دیگر | پاسخی که سند نمی‌گوید؛ خطای بی کد کاتالوگ؛ عدد اعشاری در JSON |
| `uplink-catalog` | اشتراک‌های `uplink` پایگاه صفحهٔ داده در برابر کاتالوگ `platform.uplink_event_type` پایگاه صفحهٔ کنترل، هر دو پس از migration (INV-OPS-17) | رویداد تازهٔ uplink بی ردیف کاتالوگ در `70_platform.sql`، یا ردیف کاتالوگی که هیچ اشتراکی ندارد؛ صفحهٔ کنترل چنین رویدادی را بی‌صدا نادیده می‌گیرد |
| `lint-fe` `type-fe` `unit-fe` | eslint و prettier، vue-tsc، vitest با پوشش و برابری SQL | — |
| `build-fe` | build سه خروجی با اسکنر Chromium 88 و `size-limit` (بودجهٔ ۰۱ §۵-۲۳-۹؛ همهٔ chunkها، `frontend/.size-limit.ts`) | بودجه؛ قابلیت پس از Chromium 88 در صندوق |
| `e2e` | Playwright با axe؛ وب روی نصب زنده (PostgreSQL، `hk migrate`، API، worker؛ ADR 0019 §۴) | تخلف جدی axe، درخواست بیرونی، نقض CSP؛ `backend` ناسازگار با صفحه‌ها. نبود PostgreSQL شکست است، نه SKIP |
| `lighthouse` | LCP، CLS و INP وب روی همان نصب زنده با شبکه و CPU گوشی میان‌رده (ADR 0019 §۵) | زنجیرهٔ درخواست تازه پیش از دیده شدن صفحه، پرش چیدمان، کار سنگین با هر حرف جست‌وجو |
| `license` | SBOM و دروازهٔ مجوز (`out/ci/license-summary.md`) | مجوز ناشناخته یا ممنوع (بند ۴) |
| `vuln-scan` | osv-scanner و `vuln-waivers.toml` (`out/ci/vuln-summary.md`) | High، Critical یا شدت نامعلوم با اصلاح؛ بستهٔ مخرب (`MAL-*`)؛ waiver منقضی |

## ۴. وقتی دروازهٔ مجوز قرمز است

1. `out/ci/license-summary.md` بسته، scope و مجوز را می‌گوید.
2. مجوز مبهم در فراداده (مثلاً classifier «BSD License»): فایل LICENSE **همان نسخه** را بخوانید و `[[clarifications]]`
   با نسخهٔ دقیق و شاهد بنویسید.
3. مجوز review یا ناشناخته که لازم است: `[[exceptions]]` با بسته، مجوز، scopeهای کمینه و دلیل؛ هرگز GPL، AGPL یا SSPL در
   scope تحویلی. هر تغییر `license-policy.toml` دو بازبین می‌خواهد.
4. بستهٔ dev که خروجی‌اش در dist می‌نشیند: `[shipped_extra].npm`.

## ۵. وقتی آسیب‌پذیری قرمز است

اول ارتقا (C-06؛ نسخهٔ وصله‌شده با دست‌کم دو هفته عمر؛ ADR 0004 §۱ و 0007 §۲):

- **backend:** نسخهٔ دقیق در `pyproject.toml` (اگر وابستگی مستقیم است)، سطر بسته در `[tool.uv.exclude-newer-package]` با
  تاریخ روز پس از انتشار، کف در `[python.security_floor]` و پین `[python.backend*]` در `deploy/versions.lock.toml`، سپس
  `uv lock --upgrade-package <بسته>`.
- **فرانت:** catalog (و ردیف `[npm]`) یا کلید `overrides` با بازهٔ آسیب‌پذیر، سپس `pnpm install` و `pnpm dedupe`.
- **زمان اجرا** (PostgreSQL، PgBouncer): `[runtime]` و `[runtime.security_floor]`؛ osv-scanner این‌ها را نمی‌بیند.

بستهٔ مخرب (`MAL-*`) waiver ندارد: بسته را بردارید. اگر ارتقا ممکن نیست:
`[[waiver]]` در `deploy/ci/vuln-waivers.toml` با شناسه، بسته، نسخه، دلیل و تحلیل مواجهه،
`granted` امروز و `expires` حداکثر ۳۰ روز بعد، و نقش تأییدکننده (نه نام شخص).

## ۶. Forgejo و GitHub

- **GitHub** (`.github/workflows/ci.yml`): برای هر job `actions/checkout`، action مرکب `.github/actions/toolchain` و
  `tools/ci/run-local.sh --ci <job>`؛ PostgreSQL 18.7 به‌صورت service با digest قفل. SBOMها artifact نود روزه‌اند.
- **Forgejo** (`.forgejo/workflows/ci.yml` و `nightly.yml`): runner «hk-linux» و میرورها
  ([supply-chain-mirrors.md](supply-chain-mirrors.md) §۵). متغیرهای سازمان: `HK_HARBOR`، `HK_DEVPI_URL`،
  `HK_VERDACCIO_URL`، `HK_TOOL_VAULT`، `HK_OSV_DB_DIR`.
- **افزودن job:** تابع `job_<name>` و ردیف `DESC` در `run-local.sh`، سپس یک job در هر سه workflow که همان را صدا بزند؛
  `actionlint` و `lock_check.py` در `ci-self` و `lock-check` بقیه را می‌سنجند. آزمون `ci-self` شکست می‌خورد اگر jobی در یکی از دو
  `ci.yml` نباشد یا دو بار اجرا شود.

## ۷. اثبات‌ها (ثبت‌شده در ADR 0008 و 0009)

- **build آفلاین از cache گرم:** پس از یک نصب آنلاین، `uv sync --frozen --offline` (venv تازه) و
  `pnpm install --frozen-lockfile --offline` (کپی تازه بی `node_modules`) با پروکسی و registry مرده سبز؛ آزمون
  واحد و build وب هم. job `offline-build` همین را هر بار تکرار می‌کند.
- **build از میرور:** ایندکس PEP 503 ایستا به‌جای devpi، cache خالی و اینترنت بسته: `lock-check` تا `arch-py` سبز.
- **امضا:** `tools/spikes/r08_signing.sh` ← ۲۰ بررسی سبز (ADR 0009).

## ۸. عیب‌یابی

| نشانه | علت و راه |
|---|---|
| `cannot connect to PostgreSQL at localhost:5433` | `pg_ctlcluster 18 hk start` یا متغیرهای `PG*` |
| `MISSING: gitleaks` و SKIP | `tools/ci/install-tools.sh`؛ در `--ci` همین شکست است |
| `out of shared memory` یا `tuple concurrently updated` در test-py | اجرای دیگری (SQL طراحی، جهش یا برش دیگر) هم‌زمان روی همان خوشه است؛ یا آزمون تازه‌ای نقش خوشه را بیرون از `cluster_lock()` عوض می‌کند یا نشانهٔ `serial` ندارد. برای سنجش: `HK_CI_PYTEST_DB_WORKERS=0` |
| `uv.lock is stale` | `uv lock` در همان پوشه و هم‌گام‌سازی `deploy/versions.lock.toml` |
| `coverage report` با کد ۲ در test-py | پوشش `kernel` زیر ۸۵٪ است؛ آزمون بی‌پایگاه بیافزایید، نه استثنا |
| `pgbouncer does not answer` در test-py | لاگ PgBouncer همان‌جا چاپ می‌شود؛ رمز `hk_app` خوشه، یا درگاه ثابت `HK_CI_PGBOUNCER_PORT` که در دست دیگری است. بی این متغیر هر اجرا خودش درگاه آزادی میان ۲۰۰۰۰ تا ۲۹۹۹۹ برمی‌دارد |
| jobی محلی سبز است ولی در GitHub شکست می‌خورد | همان job را روی خوشهٔ تازه با تنظیم پیش‌فرض (`initdb` در پوشهٔ موقت، `max_connections` ۱۰۰) و با `GITHUB_ACTIONS=true` اجرا کنید: خوشهٔ توسعه نقش‌ها و سقف‌های بزرگ‌تر دارد و `squawk` با این متغیر خروجی دیگری می‌نویسد |
| `MISSING: valkey-server` | `apt-get install valkey-server` یا نشانی سرور در `HK_TEST_VALKEY_URL`؛ در `--ci` شکست است |
| `Timeout (0:10:00)!` و stack همهٔ رشته‌ها در test-py | یک آزمون ۱۰ دقیقه بی‌حرکت مانده است (`faulthandler_timeout`)؛ آخرین قاب هر رشته جای گیر کردن را نشان می‌دهد |
| `[python.security_floor] x: missing …` | هر سطر `exclude-newer-package` یک کف در `versions.lock.toml` می‌خواهد |
| `install-pgdg: … fingerprint is …; refusing` | کلید مخزن عوض شده است: اثر انگشت تازه را از سند رسمی PostgreSQL بسنجید و `[apt.pgdg]` را با بازبینی دونفره عوض کنید |
| `Version '1.26.x-*' for 'pgbouncer' was not found` روی GitHub | مخزن pgdg نسخهٔ تازه‌تر دارد: `[runtime].pgbouncer`، کف، Dockerfile و Compose را با هم بالا ببرید |
| `installs a tool without a hash` | ابزار را با `[tools.*]` و `install-tools.sh` نصب کنید |
| `[npm] x = … but catalog has …` | ردیف `[npm]` را با catalog هم‌خوان کنید (هر دو در یک commit) |
| SBOM: `… is in the lockfile but not installed` | `pnpm install --frozen-lockfile` در `frontend/` |
| PgBouncer: `Cannot open logfile` | با root، پوشهٔ موقت باید برای کاربر `postgres` قابل دسترسی باشد (اسکریپت از `/tmp` استفاده می‌کند) |
