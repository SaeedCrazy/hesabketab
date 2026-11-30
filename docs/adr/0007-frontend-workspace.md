# ADR 0007 — فضای کاری فرانت: pnpm، پین نسخه‌ها، کیفیت و انحراف‌های آگاهانه از پشتهٔ طراحی

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۷ آذر ۱۴۰۵ (2026-11-28)
- **دامنه:** `frontend/` (فضای کاری pnpm)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-22، D-23، D-29، D-30، §۳-ب (پشتهٔ پین‌شده)، §۵-۱۵
  (زنجیرهٔ تأمین)، §۵-۱۶ (CI)، §۵-۲۳ (فرانت)، §۵-۲۵ (درخت monorepo)، §۹-۱ و §۹-۲ (آزمون)؛ ADR 0004 (پین backend)،
  ADR 0005 (build صندوق)، ADR 0006 (فونت)

## تصمیم‌ها

### ۱. چیدمان

`frontend/` طبق §۵-۲۵: `package.json`، `pnpm-workspace.yaml`، `pnpm-lock.yaml`، `tsconfig.base.json`،
`eslint.config.ts`، `.size-limit.json`؛ برنامه‌های `apps/web` (ردهٔ A) و `apps/pos` (ردهٔ B)؛ بسته‌های `ui`، `money`،
`jalali`، `i18n`، `text`، `config-ts`، `config-eslint`؛ و `e2e/` (Playwright). بسته‌های دیگر §۵-۲۳-۲ (`api-client`،
`offline`، `sync`، `devices`، `auth`، `print`، `test-utils`) و برنامه‌های `admin` و `partner` با فاز خودشان می‌آیند.
بسته‌ها سورس TypeScript را مستقیم export می‌کنند (`exports: ./src/index.ts`)؛ build فقط مال برنامه‌هاست.

### ۲. pnpm و پین نسخه‌ها

- `packageManager: pnpm@10.34.1` (§۳-ب)؛ pnpm محلی هر نسخهٔ 10.x خودش به 10.34.1 سوئیچ می‌کند.
- **تنها جای نسخه `catalog` در `pnpm-workspace.yaml` است** و هر بسته `"x": "catalog:"` می‌نویسد؛ همهٔ نسخه‌ها دقیق‌اند
  (`savePrefix: ""`) و همان جدول §۳-ب، جز وصله‌های امنیتی بند بعد.
- **وابستگی گذرا:** `resolutionMode: time-based` (هم‌ارز `exclude-newer` backend، ADR 0004): زیروابستگی‌ها به نسخهٔ
  منتشرشده پیش از انتشار جدیدترین وابستگی مستقیم حل می‌شوند. سنجش روی lockfile: از ۴۷۹ بستهٔ resolveشده، **۴۱۲ بسته
  پیش از 2026-06-01** منتشر شده‌اند و ۶۷ بستهٔ دیگر فقط وصله‌های امنیتی زیر و وابستگی‌های خودشان‌اند (همه تا 2026-10-20،
  یعنی دست‌کم پنج هفته پیش از تاریخ این ADR).
- **وصلهٔ امنیتی (C-06، §۵-۱۵):** `pnpm audit` روی درخت پین‌شدهٔ پیش از مهلت ۵۵ آسیب‌پذیری (۳۱ High) نشان داد، از جمله
  XSS در `vue-i18n` که در bundle تحویلی هست. وصله همیشه اجباری است؛ کمینهٔ نسخهٔ وصله‌شده در همان major (یا minor)
  انتخاب شد:

  | بسته | از | به | آسیب‌پذیری | جا |
  |---|---|---|---|---|
  | `vue` (و `@vue/*`) | 3.5.35 | 3.5.42 | XSS در `@vue/server-renderer` | catalog |
  | `vue-i18n` (و `@intlify/*`) | 11.4.4 | 11.4.14 | XSS در `escapeParameter` | catalog + `overrides` برای نسخهٔ درون افزونهٔ ESLint |
  | `vite` | 8.0.14 | 8.1.6 | `server.fs` و launch-editor | catalog |
  | `postcss` | 8.5.15 | 8.5.23 | path traversal نقشهٔ منبع | catalog |
  | `vitest`، `@vitest/coverage-v8` | 4.1.7 | 4.1.12 | `@vitest/mocker` | catalog |
  | `happy-dom` | 20.9.0 | 21.0.4 | SSRF و import alias (فقط آزمون) | catalog (major تازه؛ همهٔ آزمون‌ها بی‌تغییر سبزند) |
  | `brace-expansion` (1/2/5)، `js-yaml`، `yaml`، `browserslist`، `baseline-browser-mapping`، `source-map-js`، `postcss-selector-parser` | — | کمینهٔ وصله‌شده | DoS | `overrides` با selector بازهٔ آسیب‌پذیر |

  `overrides` در `pnpm-workspace.yaml` فقط بازهٔ آسیب‌پذیر را بازنویسی می‌کند (`'pkg@<x.y.z': x.y.z`) و نسخه‌ها دقیق‌اند؛
  پس از آن `pnpm dedupe`. نتیجه: `pnpm audit --audit-level high` صفر یافته؛ باقی‌مانده ۳ Moderate در ابزار توسعه
  (`glob@10.5.0` و `minimatch@9.0.9`/`10.2.5` زیر `@vue/test-utils`→`js-beautify` و `eslint`) است که وصله‌اش فقط در major
  بعدی است و بازنویسی آن API وابستگی را می‌شکند. طبق §۵-۱۵ فقط High/Critical دارای وصله CI را می‌شکند؛ این سه با به‌روزرسانی
  `eslint` و `@vue/test-utils` در فاز ۱ بسته می‌شوند. **هر ارتقای بعدی:** نسخهٔ وصله‌شده با دست‌کم دو هفته عمر، سپس
  `pnpm install`، `pnpm dedupe`، `pnpm audit --audit-level high` و زنجیرهٔ کامل اعتبارسنجی (runbook).
- `strictPeerDependencies: true`، `autoInstallPeers: false`، و **هیچ اسکریپت نصب بسته‌ای اجرا نمی‌شود**
  (`onlyBuiltDependencies: []`؛ پیام اسپانسر core-js با `ignoredBuiltDependencies` نادیده است).
- Node: `.node-version` = 24.16.0 برای CI (§۳-ب)؛ `engines` کمینهٔ 22.12 تا توسعه روی Node 22 LTS هم ممکن باشد.
- وابستگی‌های بیرون از جدول §۳-ب (همه آخرین نسخهٔ پیش از 2026-06-01 جز وصلهٔ امنیتی `postcss`؛ مجوز در فهرست مجاز §۵-۱۵-۲):

  | بسته | نسخه | مجوز | چرا |
  |---|---|---|---|
  | `vazirmatn` | 33.0.3 | OFL-1.1 | منبع فونت (ADR 0006) |
  | `postcss` / `acorn` / `acorn-walk` | 8.5.23 / 8.16.0 / 8.3.5 | MIT | زنجیرهٔ CSS و اسکنر ردهٔ B (ADR 0005) |
  | `terser` | 5.48.0 | BSD-2-Clause | peer الزامی `@vitejs/plugin-legacy` |
  | `jiti` | 2.7.0 | MIT | peer `size-limit` و بارگذار `eslint.config.ts` |
  | `@size-limit/file` | 12.1.0 | MIT | سنجش gzip فایل‌های dist |
  | `@eslint/js` / `vue-eslint-parser` / `jsonc-eslint-parser` / `yaml-eslint-parser` / `eslint-config-prettier` / `globals` | 10.0.1 / 10.4.0 / 3.1.0 / 2.0.0 / 10.1.8 / 17.6.0 | MIT | پیکربندی ESLint (دو parser آخر peer الزامی افزونهٔ vue-i18n) |
  | `@types/node` | 24.12.4 | MIT | هم‌خوان Node 24 |

### ۳. انحراف از پشتهٔ §۳-ب (با شاهد)

1. **`@hk/money` روی BigInt، نه `decimal.js`.** قرارداد D-29 و §۵-۲۳-۸ بی‌تغییر است: `Amount` رشتهٔ دهدهی برنددار،
   خروجی همیشه رشته، `add`/`sub`/`mul`/`allocate`/`roundPerCurrency`/`truncate`/`convertUnit`/`formatAmount`/
   `parseAmount`/`amountToWordsFa`، و قاعدهٔ lint `hk/no-amount-arithmetic`. دلیل: همهٔ عملیات لازم دهدهی با مقیاس
   ثابت‌اند و BigInt (Chrome 67+) دقیق و بی‌وابستگی است؛ مقیاس خروجی مثل `numeric` در PostgreSQL حفظ می‌شود
   (`trunc(16.6, 2)` ← `16.60`) و همین بردارهای `pricing_returns_v1.json` و `line_math` را **بایت‌به‌بایت** برابر SQL و
   Python می‌کند؛ و bundle صندوق ~۱۲ KB gzip سبک‌تر است. `decimal.js` در `deploy/versions.lock.toml` [npm] باید به
   «برنامه‌ریزی‌نشده» برود (کار باز).
2. **`@hk/jalali` الگوریتم Borkowski را خودش پیاده می‌کند، نه dayjs و jalaliday.** آزمون برابری هر روز ۱۳۰۰ تا ۱۴۹۹
   با همتای پایتونی (`jdatetime 5.3.0`، بردار تولیدی `test/vectors/jalali_years_1300_1499.json`) نشان داد jalaliday 3.1.1
   تبدیل میلادی به جلالی را در **۲٬۹۴۰ روز از ۷۳٬۰۴۹** یک روز جابه‌جا می‌کند: همهٔ ژانویه و فوریهٔ سال‌های کبیسهٔ
   میلادی (مثلاً ۲۰۲۸-۰۱-۰۱ را ۱۴۰۶/۱۰/۱۲ می‌دهد به‌جای ۱۴۰۶/۱۰/۱۱). علت: در `toJalaali` شرط `year > 2` به‌جای
   `month > 2`. جهت جلالی به میلادی آن (Borkowski) درست بود. پیاده‌سازی ما همان الگوریتم را در هر دو جهت دارد و قالب‌بندی
   (`YYYY`، `MM`، `MMMM`، `dddd`، …) را هم خودش انجام می‌دهد، پس dayjs لازم نیست. آزمون رگرسیون همان چهار تاریخ را
   نگه می‌دارد.
3. بسته‌های دیگر §۳-ب (`@tanstack/vue-query`، `@vueuse/core`، `echarts`، `dexie`، `vite-plugin-pwa`، `@lhci/cli`، …)
   با اولین کاربردشان در فاز مربوط وارد catalog می‌شوند.

### ۴. TypeScript

- `tsconfig.base.json`: `strict`، `noUncheckedIndexedAccess`، `exactOptionalPropertyTypes`،
  `verbatimModuleSyntax`، `allowImportingTsExtensions` (با `noEmit`؛ اسکریپت‌های Node با type stripping بومی اجرا
  می‌شوند). پیش‌تنظیم‌ها در `packages/config-ts` (`lib`، `vue`، `node`)؛ در `vue.json`،
  `exactOptionalPropertyTypes` خاموش است چون propهای اختیاری Vue با آن ناسازگارند.
- `extends` نسبی است (`../config-ts/*.json`)، چون resolver tsconfig در oxc (Vite 8) مسیر نسبیِ درون بستهٔ symlinkشده
  را از جای symlink حل می‌کند.

### ۵. کیفیت

- **ESLint 10 (flat، `eslint.config.ts`):** `typescript-eslint` با `strictTypeChecked` و projectService، `eslint-plugin-vue`
  (`flat/recommended`، فقط `<script setup lang="ts">`)، `@intlify/vue-i18n` (`no-raw-text`، `no-missing-keys` روی
  `packages/i18n/src/locales/*.json`)، و سه قاعدهٔ `hk/*` با آزمون خودشان در `packages/config-eslint`:
  `no-physical-direction` (§۵-۲۳-۶)، `no-bare-outline-none` (§۵-۲۳-۱۰)، `no-amount-arithmetic` (D-29؛ نوع‌دار؛ حساب،
  مقایسهٔ ترتیبی، برابری رشته‌ای دو `Amount` و تبدیل به `number`). قاعدهٔ آخر در همین فاز یک خطای واقعی (`!==` بین دو
  `Amount` در `HkAmountInput`) را گرفت. `prettier --check` بخشی از `lint` هر بسته است.
- **نویسهٔ نامرئی** (ZWNJ، کنترل جهت، فاصله‌های یونیکد) در رشته و regex فقط با `\u{…}` نوشته می‌شود، نه به‌صورت
  نویسهٔ خام (بازبینی‌پذیری؛ و U+2028 خام regex را می‌شکند).
- **بردارهای طلایی** از مسیر واقعی `docs/design/sql/tests/*.json` خوانده می‌شوند (کپی نمی‌شوند) و همان چیزی است که
  SQL و Python می‌خوانند: `fa_text_norm_v1` (۱۹)، `iran_id_vectors_v1` (۵۷)، `mig_header_norm_v1` (۲۷)،
  `moadian_taxid_vectors_v1` (ساخت، مرز، بیرون از بازه، پذیرفته، نامعتبر و `line_math`)، `mig_taxid_v1` (۱۹) و
  `pricing_returns_v1` (۱۲). انتقال به `testdata/` ریشه (§۵-۲۵) کار ساختار مخزن است.
- **برابری تصادفی با SQL** (`packages/text/test/sql-parity.spec.ts`، فقط با `HK_TEST_PG_DSN`): پایگاه موقت با دستور
  R-DB (`LC_CTYPE 'C.UTF-8'`) و توابع برداشته از همان فایل‌های طراحی؛ ۳٬۰۰۰ رشتهٔ تصادفی برای `fa-norm-v1`، ۳٬۰۰۰
  برای `migration.norm_header`، ۳٬۰۰۵ برای `ref.is_valid_*` و ۴٬۰۰۰ برای `tax.taxid_valid`/`migration.taxid_is_valid`:
  **صفر اختلاف.** همین آزمون نشان داد معنای `\s` و `lower()` در `norm_header` به LC_CTYPE بسته است (U+0085، U+00A0،
  U+2007، U+202F فاصله نیستند؛ `lower('İ') = 'i'`)؛ پیاده‌سازی TS دقیقاً همان را دارد.
- **سیاست توکن** (`packages/ui/test/token-usage.spec.ts`): کامپوننت و برنامه فقط توکن معنایی به کار می‌برند و
  `contrast.spec.ts` همهٔ جفت‌های آن را در سه تم می‌سنجد (۱۸۲ بررسی).

### ۶. امنیت فرانت

- برچسب CSP §۵-۲۳-۴ فقط در build (`hkHtml()` در `@hk/ui/vite`) به `index.html` افزوده می‌شود تا E2E خروجی ایستا را
  زیر همان سیاست اجرا کند (fixture هر نقض CSP، خطای صفحه یا console و هر درخواست به origin دیگر را شکست می‌داند).
  سرآیند واقعی، از جمله `frame-ancestors`، کار Caddy است.
- `e2e/specs/static/dist.spec.ts` در هر سه dist دنبال نشانی بیرونی و اسکریپت درون‌خطی می‌گردد (INV-ARCH-10)؛ تنها
  نشانی‌های متنی مجاز با دلیل: فضای نام XML، پیوند خطای Vue، بنر مجوز Tailwind و فرادادهٔ core-js.
- نشست فاز ۰ فقط در حافظه است (`signInStub`)؛ هیچ توکن یا رمزی در storage نمی‌ماند؛ فقط ترجیح نمایشی (تم و واحد) در
  `localStorage` است.

### ۷. فرمان‌ها و نگاشت به CI (§۵-۱۶)

| فرمان (از `frontend/`) | job |
|---|---|
| `pnpm install --frozen-lockfile` | `lock-check` |
| `pnpm -r lint` | `lint-fe` |
| `pnpm -r typecheck` | `type-fe` |
| `pnpm -r test` (vitest با پوشش؛ آستانهٔ ۸۰٪ در `money`، `text`، `jalali`، `i18n`) | `unit-fe` و `golden` |
| `pnpm -r build` (شامل اسکنر Chromium 88) و `pnpm size` | `build-fe` |
| `pnpm e2e` | `e2e-web` و `e2e-pos` |

## پیامدها و کارهای باز

- `deploy/versions.lock.toml` [npm] باید با catalog هم‌خوان شود: `decimal.js` بیرون (یا «برنامه‌ریزی‌نشده»)، و
  ابزارهای جدول بالا افزوده شوند؛ آزمون قرارداد `lock-check` برابری را بسنجد (بیرون از دامنهٔ این تغییر).
- §۳-ب و §۵-۲۳-۲ طراحی هنوز `decimal.js` و `dayjs`/`jalaliday` را نام می‌برند؛ این ADR مرجع تا ویرایش سند است.
- جدول §۳-ب هنوز `vue` 3.5.35، `vue-i18n` 11.4.4، `vite` 8.0.14 و `vitest` 4.1.7 را نام می‌برد؛ طبق C-06 نسخه‌های
  وصله‌شدهٔ §۲ جایگزین‌اند و جدول و `deploy/versions.lock.toml` [npm] باید هم‌خوان شوند.
- سه Moderate باقی‌مانده (`glob`، `minimatch`) با ارتقای `eslint` و `@vue/test-utils` در فاز ۱ بسته می‌شوند؛ تا آن زمان
  اگر CI روی Moderate سخت‌گیر شود، waiver سی‌روزه در `deploy/ci/vuln-waivers.toml` لازم است.
- Lighthouse CI، `HkDataGrid` (TanStack Table و Virtual)، PWA و `vite-plugin-pwa`، و کلاینت OpenAPI در فاز ۱ می‌آیند.
- Playwright 1.60 مرورگر خودش (chromium-1223) را از خزانهٔ ابزار می‌خواهد؛ بی آن `HK_E2E_CHROMIUM` یا Chromium
  پیش‌نصب محیط توسعه به کار می‌رود (`e2e/playwright.config.ts`).

## گزینه‌های ردشده

- **npm یا Yarn workspaces:** طراحی pnpm را با store و lockfile محتوایی خواسته است (D-22، §۵-۱۵).
- **نسخهٔ هر بسته در package.json خودش:** چند منبع حقیقت؛ catalog یکی است.
- **`resolutionMode: highest` و تکیه فقط بر lockfile:** زیروابستگی‌های منتشرشده پس از مهلت طراحی را می‌آورد.
- **تکیه بر jalaliday با وصلهٔ محلی:** وصله کردن کد بیرونی در node_modules تکرارپذیر نیست و dayjs را فقط برای
  قالب‌بندی نگه می‌داشت.
