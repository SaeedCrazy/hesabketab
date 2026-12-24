# ADR 0002 — اسکلت backend: ماژول‌ها، مرزهای import، فرمان `hk` و سطح HTTP فاز ۰

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۶ آذر ۱۴۰۵ (2026-11-27)
- **آخرین ویرایش:** ۲ دی ۱۴۰۵ (2026-12-23)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-01، D-08، D-18، D-20، §۵-۱ تا §۵-۳، §۵-۵، §۵-۲۰، §۵-۲۲، §۵-۲۵، §۶، INV-ARCH-07، INV-ARCH-09، INV-ARCH-11، INV-API-04، INV-SEC-01؛ `core.module_registry()` در `docs/design/sql/00_foundation.sql`

## زمینه

۰۱ §۵-۲۵ درخت `backend/src/hesabketab/` و §۵-۳ قرارداد `ModuleSpec` را تعیین می‌کند و §۵-۲ می‌گوید `.importlinter` از
`ModuleSpec`ها ساخته شود. طراحی چند انتخاب را باز گذاشته بود؛ این ADR آن‌ها را برای فاز ۰ می‌بندد.

## تصمیم‌ها

### ۱. ماژول‌ها و `ModuleSpec`

- ۲۲ بسته با `SPEC`: ۲۰ ماژول صفحهٔ داده (`ref` … `assistant`، از جمله بی‌اسکیماهای `integrations`، `platform_link`
  و `packs`)، `edge` (سیم‌کشی نقش) و `platform` (صفحهٔ کنترل). هر بسته زیربسته‌های `api/`، `domain/`، `infra/`، `http/`
  را با docstring فاز ساخت دارد؛ `jobs.py` و `permissions.py` با نخستین محتوا (فاز ۱ به بعد) می‌آیند.
- **افزودهٔ قرارداد:** `ModuleSpec.plane: Plane` (پیش‌فرض `data`) و `summary`. بی `plane`، ماژول صفحهٔ کنترل یا باید
  شمارهٔ لایهٔ ساختگی می‌گرفت یا اعتبارسنجی نمی‌توانست وابستگی بین دو صفحه را رد کند.
- **لایه‌ها:** همان L0 تا L8 جدول ۰۱ §۵-۱؛ `edge` لایهٔ ۹؛ `platform` لایهٔ ۰ صفحهٔ کنترل.
- **خواندن بازه‌ها:** «L0 تا L4 به‌جز assets» و مانند آن **همهٔ** ماژول‌های آن لایه‌ها را می‌گیرد، از جمله بی‌اسکیماهای
  `integrations` و `platform_link`. برابری با پایگاه داده فقط روی ماژول‌های دارای اسکیما سنجیده می‌شود (RV-ARCH-08)،
  پس `core.module_registry()` دست نمی‌خورد. `packs` («L0 تا L7 جز migration») به `reports` وابسته است و این یال
  هم‌لایهٔ L7 است.
- **نقش‌ها (`enabled_in_roles`، موقت تا فاز ۱):** ماژول‌های دارای اسکیما در `api`، `worker`، `scheduler`، `migrate`؛
  `edge` فقط `ref`، `core`، `rules`، `parties`، `catalog`، `pos` و خودش را بار می‌کند (INV-EDGE-01: نه `ledger`، `sales`،
  `tax` یا `payroll`)؛ `assistant` در نقش `assistant` هم؛ `platform` فقط در `platform-api`، `platform-worker`، `migrate`.
- **کشف:** `hesabketab.registry.load_specs()` زیربسته‌ها را پویا import می‌کند و `validate_specs` (یکتایی، اسکیما =
  نام، وابستگی موجود و هم‌صفحه، لایهٔ کمتر یا برابر، DAG، الگوی مجوز ۰۱ §۵-۳) را اجرا می‌کند. import پویا یعنی ریشهٔ
  ترکیب یال ایستایی به لایه‌های خصوصی ماژول‌ها نمی‌سازد.

### ۲. قراردادهای import-linter (تولیدشده)

[`tools/arch/gen_importlinter.py`](../../tools/arch/gen_importlinter.py) فایل [`backend/.importlinter`](../../backend/.importlinter)
را می‌سازد (۴۶ قرارداد):

- **`layers`** با `containers = hesabketab` و `exhaustive = True` (هر بستهٔ تازهٔ سطح بالا باید در لایه‌ها بیاید):
  `cli` ← `app` ← `registry` ← `edge | platform` ← L8 … L0 ← `kernel` ← `contracts`. قاعدهٔ عمومی زیرلایه: لایه‌ای که
  یال هم‌لایهٔ اعلام‌شده دارد با مرتب‌سازی توپولوژیک شکسته می‌شود؛ نتیجه همان L2 (`catalog` بالای `parties`) و L4
  (`treasury` بالای `assets | inventory | tax`) طراحی است، به‌اضافهٔ L0 (`core` بالای `ref`) و L7 (`packs` بالای
  `migration | reports`) که طراحی صریح نگفته بود.
- **`forbidden` هر ماژول** برای هر ماژول هم‌لایه یا پایین‌تر که در `depends_on` نیست، با `allow_indirect_imports = True`
  (زنجیرهٔ `pos → sales → ledger` مجاز است ولی `pos → ledger` مستقیم نه).
- **`protected` هر ماژول:** `<m>.domain|infra|http` فقط از درون `<m>` (نوع قرارداد `protected` در import-linter 2.11).
- **`protected`:** `integrations.llm` فقط از `assistant` (R-AI).
- **جدایی دو صفحه:** دو قرارداد `forbidden` (صفحهٔ کنترل ← صفحهٔ داده، و صفحهٔ داده و `kernel` و `contracts` ← صفحهٔ
  کنترل). قرارداد `independence` import-linter این‌جا قابل‌استفاده نیست، چون ماژول‌های صفحهٔ داده را هم از هم مستقل
  می‌کرد.
- **`contracts` برگ خالص Pydantic:** `forbidden` به `alembic`، `fastapi`، `psycopg`، `sqlalchemy`، `starlette`،
  `structlog`، `typer` و `uvicorn` (`include_external_packages = True`).
- آزمون‌ها: برابری فایل تولیدی و commitشده، `lint-imports` سبز، و هشت نقض تزریقی در کپی موقت درخت منبع که هر کدام
  قرارداد مشخص خودش را قرمز می‌کند (`tests/unit/arch/test_modulespec.py`)؛ برابری `ModuleSpec` و
  `core.module_registry()` روی پایگاه تازه با فقط 00 و 10 (`tests/security/test_fk_lint.py`).

### ۳. فرمان `hk` (typer)

- کارا در فاز ۰: `serve` (uvicorn؛ uvloop و httptools روی لینوکس؛ فقط نقش‌های HTTP: `api`، `edge`، `assistant`،
  `platform-api`)، `migrate [--plane] [--revision] [--sql]`، `openapi export [--plane] [--output|--check]`،
  `lint arch` (DAG + تازگی `.importlinter` + `lint-imports`)، `lint modules` و `config check` (چاپ SecretRef، هرگز مقدار).
- بقیهٔ فرمان‌های طراحی (`worker`، `scheduler`، `backfill`، `verify`، `tenant`، `migrations lint`،
  `lint errors|routes|events`) با پیام «not implemented in phase 0» و **کد خروج 69** (EX_UNAVAILABLE) تمام می‌شوند تا
  هیچ اسکریپت CI بی‌صدا سبز نشود. کدهای دیگر: 1 نقض lint، 2 پیکربندی نامعتبر.

### ۴. سطح HTTP

- `create_app(plane, role, *, settings=None)`؛ بی `settings` برنامه فقط سند API را می‌سازد (`hk openapi export` بی env) و
  سرویس نمی‌دهد: lifespan آن خطاست. `create_app_from_env` پیکربندی را پیش از ساخت می‌خواند و پیکربندی نامعتبر یعنی شروع نشدن. صفحه‌های Swagger و ReDoc خاموش‌اند (فایل از CDN؛ INV-ARCH-10) و قرارداد در
  `/api/v1/meta/openapi.json` است. `backend/openapi/{data,control}-plane.v1.json` commit و با آزمون برابر نگه داشته
  می‌شوند (job «openapi»).
- **سلامت:** مسیرهای طراحی `/api/v1/system/health/live` و `/ready` (۰۱ §۶) به‌اضافهٔ نام‌های کوتاه probe
  `/healthz` و `/readyz` (همان handlerها، بیرون از OpenAPI). readyz پایگاه دادهٔ همان صفحه را با نقش زمان اجرا می‌سنجد و
  head اسکیما را با head همین نسخهٔ برنامه مقایسه می‌کند: صفحهٔ داده از `core.deployment_info.schema_head` (که `hk_app` از
  پیش می‌خواند) و صفحهٔ کنترل از `platform.alembic_version`. نتیجهٔ ناآماده `503 core.service.not_ready` با
  `params.checks` (`database`: ok|unavailable، `schema`: ok|missing|mismatch|unknown) و `Retry-After: 5` است.
- **problem+json:** کاتالوگ kernel فاز ۰ (`core.internal.unexpected`، `core.resource.not_found`،
  `core.request.invalid`، `core.request.method_not_allowed`، `core.request.too_large`، `core.validation.failed`،
  `core.db.unavailable`، `core.service.not_ready`) به شکل خروجی تولیدشدهٔ `ErrorCode` نگه داشته می‌شود؛ انتقال به
  `kernel/errors.yaml` و codegen با `hk lint errors` در فاز ۱. کاتالوگ از همین حالا فقط‌افزودنی است. `title` و `detail`
  به زبان `Accept-Language` (پیش‌فرض `fa`). استثنای پیش‌بینی‌نشده در `RequestContextMiddleware` (نه
  `ServerErrorMiddleware` بیرونی Starlette) به ۵۰۰ تبدیل می‌شود تا پاسخ هم `X-Request-Id` داشته باشد و هرگز متن استثنا
  یا stack نداشته باشد.
- **نگاشت وضعیت HTTP به کد:** هر `HTTPException` کدی با **همان** وضعیت می‌گیرد: ۴۰۰ `core.request.invalid`، ۴۰۱
  `core.auth.unauthenticated`، ۴۰۳ `core.auth.forbidden`، ۴۰۴، ۴۰۵، ۴۰۹ `core.request.conflict`، ۴۱۲
  `core.concurrency.stale`، ۴۱۳، ۴۱۵ `core.request.unsupported_media_type`، ۴۲۲، ۴۲۹ `core.rate_limit.exceeded` و ۵۰۳
  `core.service.unavailable` (دو کد آخر `retryable`). وضعیت بی نگاشت با همان عدد و کد عمومی
  (`core.request.invalid` برای 4xx و `core.internal.unexpected` برای 5xx) می‌رود؛ هرگز ۴۰۹ به ۴۰۰ یا ۵۰۰ تبدیل نمی‌شود.
  وضعیت کمتر از ۴۰۰ پاسخ خطا نیست و بی problem+json برمی‌گردد. بدنه‌ای که JSON درست نیست ۴۰۰ `core.request.invalid`
  بی فهرست `errors` می‌گیرد، و اشاره‌گر خطای کل بدنه رشتهٔ خالی است (RFC 6901). آزمون: `tests/unit/kernel/test_problem.py`.
- **شناسهٔ درخواست:** `X-Request-Id` معتبر (`^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$`) پذیرفته و بازگردانده می‌شود، وگرنه
  UUIDv7 ساخته می‌شود؛ در contextvar structlog bind و در پایان reset می‌شود.

### ۵. پیکربندی (`Settings`)

- pydantic-settings با پیشوند `HK_` و جداکنندهٔ `__`؛ ترتیب: آرگومان صریح ← `HK_*` ← TOML (`HK_CONFIG_FILE` یا
  `/etc/hesabketab/hesabketab.toml`) ← پیش‌فرض. `.env` عمداً خوانده نمی‌شود. `HK_*` ناشناخته نادیده گرفته می‌شود.
- **افزوده:** `plane` و `platform_db`. صفحهٔ داده فقط `db` و صفحهٔ کنترل فقط `platform_db` دارد (INV-ARCH-11 در هر دو
  جهت)؛ صفحهٔ کنترل هرگز در `onprem` یا `edge` نیست؛ نقش باید از نقش‌های همان صفحه باشد.
- قواعد ۰۱ §۵-۲۰ در اعتبارسنج: SaaS ⇒ `cell_id`، `valkey_url`، `kms=openbao`، `object_store=s3`؛ On-prem و لبه ⇒
  بی PgBouncer؛ `env://` فقط در `dev` و `test`. INV-SEC-01 هنگام resolve: SaaS فقط `sslmode=verify-full`؛ On-prem و
  لبه فقط سوکت محلی یا نام سرویس داخلی Docker.
- **مقصد پایگاه در On-prem و لبه باید در خود DSN روشن باشد.** libpq مقصد را از جاهای دیگر هم می‌گیرد؛ پس `host` اجباری
  است، `hostaddr` فقط loopback است (libpq به آن وصل می‌شود، نه به `host`)، عدد تنها (`167772165` = 10.0.0.5) نام سرویس
  شمرده نمی‌شود، و `service` در DSN یا `PGHOSTADDR` و `PGSERVICE` در محیط رد می‌شود.
- **راز در پیام خطا نیست:** همهٔ مدل‌های پیکربندی `hide_input_in_errors` دارند، چون مقدار نادرست یک فیلد راز معمولاً خود
  راز است (DSN با رمز به‌جای `SecretRef`). پیام‌های خودمان هم مقدار، scheme ناشناخته یا میزبان DSN را بازگو نمی‌کنند و
  خطای تجزیهٔ libpq زنجیر نمی‌شود. engineهای SQLAlchemy `hide_parameters=True` دارند (INV-SEC-02). آزمون:
  `tests/unit/kernel/test_settings.py`؛ `hk config check`، `serve`، `migrate`، کارخانهٔ uvicorn و alembic.
- `SecretRef` در فاز ۰ فقط `env://` و `file://` را resolve می‌کند؛ `openbao://` و `dpapi://` با `KeyManager` فاز ۱.
  عمداً dataclass نیست، چون pydantic-settings مقدار env فیلد dataclass را JSON می‌پندارد.
- **دستور `openbao://<mount>/<path>#<field>` سخت‌گیرانه است:** mount، هر بخش مسیر (دست‌کم یکی) و field ناخالی‌اند و
  فاصله، `#`، `?` یا نویسهٔ کنترلی ندارند؛ field `/` ندارد. نسخهٔ نخست فقط «وجود `/` در مسیر» را می‌سنجید و
  `openbao://kv//cells#dsn` یا `openbao:///kv/cells#dsn` را می‌پذیرفت ولی `openbao://a//#_` را نه (Hypothesis این
  ناهمخوانی را یافت). آزمون‌ها: `test_openbao_ref_rejects_empty_segments_and_junk` و
  `test_property_malformed_openbao_ref_rejected`.

### ۶. لاگ

structlog به JSON در stdout (`HK_LOG_FORMAT=console` برای توسعه). پوشاندن راز در همهٔ مسیرها یکی است
([`kernel/observability/logging.py`](../../backend/src/hesabketab/kernel/observability/logging.py)):

- کلید حساس در هر عمق از dict و list؛ و در متن پیام و traceback: «کلید=مقدار»، سرآیند `Authorization` و `Cookie`، رمز
  درون DSN یا URL، پارامترهای SQL و سطر `DETAIL` PostgreSQL. تکرارهای regex کران‌دارند تا زمان با طول متن خطی بماند
  (مسیر URL را کلاینت می‌سازد و به لاگ می‌رسد).
- لاگ کتابخانه‌ها (stdlib) هم از همان مسیر می‌گذرد. `create_app_from_env` و `hk serve` پیش از هر کار `configure_logging`
  را صدا می‌زنند و uvicorn با `log_config=None` پیکربندی لاگ خودش را نمی‌آورد؛ وگرنه لاگ دسترسی، query string را با توکن
  خام چاپ می‌کرد.
- پوشاندن الگوهای رقمی (کد ملی، شماره کارت، شبا؛ INV-SEC-02) با `RedactingProcessor` در **فاز ۱** می‌آید: به کاتالوگ
  فیلدهای شخصی `core` بسته است که پیش از آن فاز وجود ندارد.

## پیامدها

- افزودن ماژول تازه یعنی: بسته با `SPEC`، ردیف `core.module_registry()` (ADR)، بازتولید `.importlinter`؛ هر جا جا بیفتد
  آزمون‌های برابری قرمز می‌شوند.
- لایهٔ `exhaustive` هر بستهٔ سطح بالای تازه (حتی ابزار) را مجبور به جای‌گیری در DAG می‌کند.
- کدهای خطای فاز ۰ بخشی از قرارداد عمومی‌اند و از این پس فقط‌افزودنی.

## گزینه‌های ردشده

- **لایهٔ عددی ساختگی برای `platform`:** با اعتبارسنجی «وابستگی هم‌صفحه» نمی‌خواند.
- **ثبت دستی SPECها در یک فهرست:** فراموش کردن ماژول تازه را ممکن می‌کرد؛ کشف پویا + `exhaustive` آن را می‌بندد.
- **`independence` برای جدایی دو صفحه:** معنای اشتباهی برای ماژول‌های صفحهٔ داده داشت.
- **فقط `/api/v1/system/health/*` بی نام کوتاه:** probeهای k8s و Compose با `/healthz` و `/readyz` ساده‌ترند؛ هر دو
  یک handler دارند.
- **کاتالوگ خطای YAML از همین فاز:** نیاز به وابستگی تازهٔ YAML و codegen داشت که با `hk lint errors` فاز ۱ می‌آید.
