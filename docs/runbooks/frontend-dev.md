# راه‌اندازی و اجرای فرانت (توسعه و CI)

فضای کاری pnpm در `frontend/` (۰۱ §۵-۲۵؛ تصمیم‌ها: ADR 0005، 0006 و 0007). همهٔ فرمان‌ها از پوشهٔ `frontend/` اجرا
می‌شوند.

## پیش‌نیازها

| ابزار | نسخه | یادداشت |
|---|---|---|
| Node.js | 24.16.0 در CI (`.node-version`)؛ ≥ 22.12 برای توسعه | type stripping بومی برای اسکریپت‌های `.ts` لازم است |
| pnpm | 10.34.1 (`packageManager`) | هر pnpm 10.x خودش به این نسخه سوئیچ می‌کند |
| Chromium برای E2E | مرورگر Playwright 1.60 (chromium-1223) | از خزانهٔ ابزار با `PLAYWRIGHT_DOWNLOAD_HOST`؛ یا `HK_E2E_CHROMIUM=/path/to/chrome`؛ در محیط توسعهٔ ابری `/opt/pw-browsers/chromium` خودکار پیدا می‌شود |
| uv (اختیاری) | 0.11.x | فقط برای `fonts:subset` و `fonts:verify` و بازسازی بردار جلالی |
| PostgreSQL 18 (اختیاری) | خوشهٔ آزمون `localhost:5433` | فقط برای آزمون برابری تصادفی SQL |

در CI بی‌اینترنت، `npm_config_registry` به Verdaccio اشاره می‌کند و `pnpm install --frozen-lockfile --offline` از
store نگه‌داشته‌شده نصب می‌کند (۰۱ §۵-۱۵-۱).

## فرمان‌ها

```bash
cd frontend
pnpm install --frozen-lockfile   # هیچ اسکریپت نصب بسته‌ای اجرا نمی‌شود
pnpm -r lint                     # ESLint (vue، i18n، hk/*) + prettier --check
pnpm -r typecheck                # vue-tsc / tsc
pnpm -r test                     # vitest با پوشش (بردارهای طلایی docs/design/sql/tests/*.json)
pnpm -r build                    # web: dist/؛ pos: dist/ (Chromium 88) + dist-modern/ + اسکنر سازگاری
pnpm size                        # بودجهٔ ۰۱ §۵-۲۳-۹ روی dist؛ هر chunk تازه خودکار بودجه دارد (.size-limit.ts)
pnpm e2e                         # Playwright: static، web، pos-compat، pos-modern (پیش‌شرط: build)
pnpm audit --audit-level high    # کد خروج ۰: هیچ High/Critical (C-06؛ ADR 0007 §۲)
```

توسعه: `pnpm --filter @hk/web dev` (پورت 5173) و `pnpm --filter @hk/pos dev` (پورت 5174، مسیر `/pos/`). نشست فاز ۰
فقط در حافظه است: هر نام کاربری و رمز غیرخالی وارد می‌شود و بارگذاری دوبارهٔ صفحه به صفحهٔ ورود برمی‌گردد.

## گزارش‌ها و مصنوعات

| مسیر | محتوا |
|---|---|
| `apps/pos/test-results/compat-chrome88.json` | یافته‌های اسکنر Chromium 88 روی `dist/` (هر یافته با وضعیت `unsupported`، `guarded`، `fallback`، `polyfilled` یا `allowed`) |
| `e2e/test-results/results.json` و `e2e/test-results/*/trace.zip` | نتیجهٔ E2E و trace آزمون ناموفق (`pnpm exec playwright show-trace …`) |
| `packages/*/coverage/` | پوشش vitest |

برای دیدن آنچه build سازگار برطرف می‌کند: `node apps/pos/scripts/compat/scan.ts apps/pos/dist-modern --report /tmp/x.json`.

## کارهای دوره‌ای

- **وصلهٔ امنیتی (C-06):** وقتی `pnpm audit` یا osv-scanner یافتهٔ High/Critical دارد، برای وابستگی مستقیم نسخهٔ catalog
  و برای وابستگی گذرا یک کلید `overrides` با بازهٔ آسیب‌پذیر (`'pkg@<x.y.z': x.y.z`) در `pnpm-workspace.yaml` بنویسید؛
  کمینهٔ نسخهٔ وصله‌شده در همان major با دست‌کم دو هفته عمر؛ رفتن به major بعدی فقط با آزمونی که مسیر مصرف آن بسته را
  بسنجد (نمونه: `packages/config-eslint/test/i18n-rules.spec.ts`). سپس `pnpm install`، `pnpm dedupe`، `pnpm audit --audit-level high`
  و همهٔ فرمان‌های بالا، و ثبت در جدول ADR 0007 §۲.
- **دادهٔ سازگاری مرورگر:** نسخهٔ `@mdn/browser-compat-data` را در catalog و `[npm]` بالا ببرید تا اسکنر Chromium 88 APIهای
  تازه‌تر را بشناسد؛ یافتهٔ تازه در build یعنی کاری که باید بررسی شود، نه خرابی داده (ADR 0005).
- **فونت:** `pnpm --filter @hk/ui fonts:subset` پس از به‌روزرسانی `vazirmatn`، سپس `fonts:verify` (بازتولید
  بایت‌به‌بایت و `tnum`؛ ADR 0006) و commit هم‌زمان `src/fonts/*.woff2` و `fonts.lock.json`.
- **بردارهای مشترک با پایتون** در `testdata/` ریشهٔ مخزن‌اند (جلالی، متن، پول). بردار جلالی را `uv run hk codegen jalali-vectors`
  از `backend/` می‌سازد (D-30).
- **پیام تازه:** در `packages/i18n/src/locales/{fa,en}/<module>.json` با تنها کلید ریشهٔ `<module>`. فایل ماژول تازه:
  `uv run hk codegen i18n` از `backend/`. `errors.json` تولیدی است و دستی ویرایش نمی‌شود.
- **برابری تصادفی با SQL** (در `packages/text`، روی خوشهٔ محلی؛ پایگاه موقت `p0f_textparity_<pid>` ساخته و حذف می‌شود):

  ```bash
  HK_TEST_PG_DSN=postgresql://postgres:postgres@localhost:5433/postgres \
    pnpm --filter @hk/text exec vitest run test/sql-parity.spec.ts
  ```

  `HK_DESIGN_SQL_DIR` می‌تواند به snapshot دیگری از `docs/design/sql` اشاره کند و `HK_TEST_DB_PREFIX` پیشوند پایگاه را
  عوض می‌کند.

## عیب‌یابی

| نشانه | علت و راه |
|---|---|
| `ERR_PNPM_PEER_DEP_ISSUES` | peer تازه‌ای لازم شده؛ نسخهٔ پیش از مهلت را به catalog و `package.json` همان بسته اضافه کنید (`autoInstallPeers` عمداً خاموش است) |
| `chrome88 compat scan: unsupported=N` و شکست `build` | قابلیت پس از ۸۸ وارد شده است؛ گزارش JSON را ببینید: polyfill در `apps/pos/compat/polyfills.ts`، جایگزین CSS، یا ورودی `ALLOWED` با دلیل (ADR 0005) |
| `token usage policy` قرمز | رنگ خام، رنگ دلخواه یا پسوند شفافیت `/NN`؛ از توکن معنایی استفاده کنید (`packages/ui/README.md`) |
| E2E: `Executable doesn't exist` | مرورگر Playwright نصب نیست؛ `HK_E2E_CHROMIUM` را تنظیم کنید |
| `size-limit`: `expected one first-route chunk` یا `no entry script` | ساختار build عوض شده است؛ `apps/web/scripts/size-budget.ts` را هم‌گام کنید (بی ورودی، بودجه‌ای سنجیده نمی‌شود) |
| E2E: پورت 41730/41740/41741 گرفته است | یک `vite preview` دیگر باز مانده است؛ آن را ببندید |
