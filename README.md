# حساب‌کتاب

پلتفرم حسابداری و ERP همه‌منظوره برای همهٔ صنف‌ها و همهٔ اندازه‌ها، از مغازه و کافه تا شرکت بزرگ.
دو شکل عرضه دارد: سرویس آنلاین چندمشتری (SaaS) و نصب روی سرور مشتری (On-prem). میزبانی در ایران و بی وابستگی خارجی در
زمان اجرا.

## وضعیت

- **طراحی فنی v1** نوشته، یکپارچه، بازبینی و آشتی شده و صاحب محصول آن را تأیید کرده است (دور چهارم
  [تصمیم‌ها](docs/00-decisions.md))؛ لایهٔ پایگاه داده‌اش روی PostgreSQL 18 آزموده و سبز است.
- **فاز ۰** ([«پایه‌های مهندسی»](docs/design/11-roadmap.md#فاز-۰--پایههای-مهندسی-l)): کد و دروازه‌ها آماده‌اند، ولی فاز بسته نیست:
  Forgejo، میرورها و امضای ایمیج هنوز روی سرور واقعی اجرا نشده‌اند.
  **منتظر صاحب محصول:** سرور CI و میرورها، و نام‌های دامنه (برنامه و عملیات).
- **فاز ۱ در حال ساخت است** ([برنامه](docs/implementation/phase-1-plan.md)، ۱۳ برش). آماده: هستهٔ برنامه، لبهٔ HTTP، کارهای
  پس‌زمینه و رمزنگاری، ورود و اعضا و دستگاه و کلید API، سابقهٔ تغییرات، شماره‌گذاری، تنظیمات و فیلد دلخواه، سطح دسترسی و
  تفکیک وظیفه و گردش تأیید، بستهٔ قواعد قانونی، پیامک و اعلان، پیوست و webhook، ساخت کسب‌وکار و شرکت و شعبه، خروجی و
  درون‌ریزی کامل، دورهٔ نگهداری، پایهٔ دفتر کل (کدینگ، تفصیلی، سال و دورهٔ مالی و نرخ ارز)، ثبت سند حسابداری با پیش‌نویس، تأیید، ابطال،
  برگشت و ورود از اکسل (S01 تا S10)، و نیمهٔ نخست برنامهٔ وب: ورود، انتخاب کسب‌وکار و شرکت، اعضا و نقش‌ها، تنظیمات، کدینگ، تفصیلی و
  دوره‌ها (S13 بخش الف).
- **هنوز نیست:** قطعی کردن سند و بستن سال، گزارش‌ها و صورت‌های مالی، و صفحه‌های وب سند و گزارش. قرارداد پیامک و ویروس‌یاب هم هنوز نیست و
  کدینگ‌های آماده را حسابدار رسمی تأیید نکرده است؛ پس برای کار واقعی قابل استفاده نیست.
- **ورود پشتیبان** ساخته شده ولی خاموش است تا دو نفر آن را بازبینی کنند
  ([ADR 0018](docs/adr/0018-tenant-lifecycle-support-export.md)).

## اجرای همهٔ بررسی‌ها

```bash
pg_ctlcluster 18 hk start                          # PostgreSQL 18 آزمون (یا متغیرهای PGHOST/PGPORT/PGUSER/PGPASSWORD)
HK_TOOL_ALLOW_UPSTREAM=1 tools/ci/install-tools.sh  # gitleaks، actionlint، cosign، osv-scanner، squawk با sha256 قفل
bash tools/ci/run-local.sh                          # همهٔ jobهای CI به ترتیب، با جدول PASS/FAIL و کد خروج
```

همین اسکریپت در Forgejo و GitHub اجرا می‌شود. گزینه‌ها (`--mutation`، `--sql-ref`، `--offline`، `--db-prefix`، نام
job یا گروه)، پیش‌نیازها و عیب‌یابی: [docs/runbooks/ci.md](docs/runbooks/ci.md). هارنس SQL طراحی (۷۸ گام) جزء همین
اجراست و روی snapshot از `HEAD` اجرا می‌شود.

## ساختار مخزن

| مسیر | محتوا |
|---|---|
| `backend/` | مونولیت ماژولار Python 3.13 (uv)، `hk` CLI، migrationهای صفحهٔ داده و کنترل، آزمون‌ها ([راه‌اندازی](docs/runbooks/dev-setup.md)) |
| `frontend/` | فضای کاری pnpm: `apps/web`، `apps/pos`، بسته‌های `ui`، `money`، `jalali`، `i18n`، `text`، E2E ([راه‌اندازی](docs/runbooks/frontend-dev.md)) |
| `deploy/` | `versions.lock.toml` (همهٔ نسخه‌ها و checksumها)، Compose توسعه، PgBouncer، `ci/` (سیاست مجوز، waiver، SBOM، ابزار CI)، `mirrors/` (Harbor، devpi، Verdaccio، panamax، Reposilite، aptly، ایستگاه واردات) |
| `tools/` | `ci/run-local.sh` و `ci/install-tools.sh`، `arch/` و `codegen/` (فایل‌های تولیدی؛ `hk codegen all`)، `spikes/` (شاهد R-07 و R-08) |
| `.forgejo/workflows/`، `.github/` | `ci.yml` و `nightly.yml` Forgejo (runner بی‌اینترنت) و آینهٔ GitHub؛ همه فقط `run-local.sh` را صدا می‌زنند |
| `testdata/` | بردارهای مشترک آزمون پایتون، SQL و TypeScript |
| `docs/` | تصمیم‌ها، پژوهش، طراحی، `adr/` (تصمیم‌های پیاده‌سازی) و `runbooks/` |

## اسناد

| سند | محتوا |
|---|---|
| [docs/00-decisions.md](docs/00-decisions.md) | تصمیم‌های ثبت‌شدهٔ صاحب محصول (چهار دور) |
| [docs/research/README.md](docs/research/README.md) | جمع‌بندی ۷ گزارش پژوهشی: انتقال داده، مالیات و مؤدیان، حقوق و بیمه، بانک و چک، مقایسهٔ امکانات رقبا، معماری SaaS و On-prem |
| [docs/design/README.md](docs/design/README.md) | **نقطهٔ ورود طراحی فنی:** فهرست ده بخش طراحی، نقشهٔ ماژول‌ها و فایل‌های پایگاه داده، اجرای هارنس SQL، قواعد یکپارچه‌سازی، تصمیم‌های صاحب محصول، واژه‌نامه، ثبت ناورداها و مسائل باز |
| [docs/design/11-roadmap.md](docs/design/11-roadmap.md) | نقشهٔ راه پیاده‌سازی: فازها به ترتیب وابستگی، معیار خروج، ورودی‌های لازم از صاحب محصول و ریسک‌ها |
| [docs/design/change-requests.md](docs/design/change-requests.md) | قواعد یکپارچه‌سازی (بر همهٔ بخش‌ها مقدم)، درخواست‌های تغییر بین‌بخشی و وضعیتشان، تصمیم‌های دور سوم و چهارم و نتیجهٔ هارنس |
| [docs/adr/](docs/adr/) | تصمیم‌های فاز ۰: PgBouncer، اسکلت backend، baseline، ابزار، build صندوق، فونت، فضای کاری فرانت، [CI و زنجیرهٔ تأمین](docs/adr/0008-ci-and-supply-chain.md)، [امضا و OpenBao](docs/adr/0009-signing-openbao.md) |
| [docs/runbooks/](docs/runbooks/) | راه‌اندازی backend و فرانت، [اجرای CI](docs/runbooks/ci.md)، [میرورها و build آفلاین](docs/runbooks/supply-chain-mirrors.md) |
