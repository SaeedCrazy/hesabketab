# ADR 0005 — build سازگار صندوق برای Chromium/WebView ۸۸ (spike ریسک R-01)

- **وضعیت:** پذیرفته (فاز ۰)
- **تاریخ:** ۷ آذر ۱۴۰۵ (2026-11-28)
- **آخرین ویرایش:** ۲ دی ۱۴۰۵ (2026-12-23)
- **دامنه:** `frontend/apps/pos` (ردهٔ مرورگر B). برنامهٔ مستأجر `apps/web` ردهٔ A می‌ماند.
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md): D-27، §۵-۲۳-۷ (ردهٔ مرورگر و build سازگار)، §۵-۲۳-۹ (بودجه)،
  §۵-۲۳-۴ (CSP و نبود نشانی بیرونی؛ INV-ARCH-10)، §۹-۶ (`pos/compat-chromium88.spec.ts`)، §۱۱ (R-01 و OQ-ARCH-01)؛
  [نقشهٔ راه](../design/11-roadmap.md)، فاز ۰؛ ADR 0007 (فضای کاری فرانت)

## زمینه

کارتخوان‌های اندرویدی بی Google Play معمولاً WebView قدیمی دارند. طراحی کمینهٔ موقت ردهٔ B را Chromium یا WebView ۸۸
گذاشته است (تا بررسی دستگاه‌های پایلوت، OQ-ARCH-01)، در حالی که خروجی Tailwind 4 برای Chrome ≥ ۱۱۱ نوشته شده است:
cascade layers (Chrome 99)، `color-mix` و `oklch` (111)، nesting (112)، بازهٔ media (104)، ویژگی‌های جدای
`translate`/`scale` (104)، `calc(infinity * 1px)` (116)، `dvh` (108) و `::file-selector-button` (89). مورد آخر از همه
خطرناک‌تر است: یک pseudo-element ناشناخته در فهرست selector **کل قاعده** را در Chromium 88 باطل می‌کند و preflight
دکمه و فیلد بی‌اثر می‌شود. ریسک R-01 این بود که این خروجی روی WebView ۸۸ چیدمان یا کارکرد صندوق را بشکند.

## آزمایش

- **کد:** همان `apps/pos` و بستهٔ `@hk/ui` که در E2E اجرا می‌شوند (پوستهٔ فروش، کالاها، سبد، پرداخت، حالت آفلاین).
- **دو build از یک کد** (`pnpm --filter @hk/pos build`):
  - `--mode compat` ← `dist/`: هدف JS `chrome >= 88` با `@vitejs/plugin-legacy` 8.0.2 (`renderLegacyChunks: false`،
    `modernTargets`، فهرست صریح `modernPolyfills`)؛ CSS با زنجیرهٔ `compat/chrome88.ts`؛
  - `--mode modern` ← `dist-modern/`: همان کد با هدف ردهٔ A (مرجع مقایسه).
- **اسکنر** [`apps/pos/scripts/compat/scan.ts`](../../frontend/apps/pos/scripts/compat/scan.ts): هر CSS را با PostCSS
  و هر JS را با acorn (ES2022) تجزیه می‌کند:
  - **جدول قابلیت‌ها** از `@mdn/browser-compat-data` 8.1.8 ساخته می‌شود (`features.ts`): ۲۴۴ ویژگی، ۱۲ at-rule، ۶۳
    pseudo و ۲۱ شرط media در CSS، و ۴۴۵ نام سراسری، ۴۳۸ عضو ایستا و ۸۹۴ متد در JS که پس از ۸۸ آمده‌اند. قابلیت فقط وقتی
    «در ۸۸ هست» که **هم** Chrome دسکتاپ ۸۸ و **هم** Android WebView 88 آن را داشته باشد. مقدارهای CSS (مثل `oklch` و
    `dvh`) و نحو JS (static block، `#x in o`، پرچم `d` و `v`، …) قاعدهٔ دستی دارند.
  - **پذیرش یافته در CSS:** درون `@supports` که در ۸۸ **حتماً نادرست** است (`supports.ts` خود شرط، از جمله `not`،
    `and`، `or` و `selector()` را برای ۸۸ ارزیابی می‌کند)؛ یا اعلان سازگار همان ویژگی پیش از آن، مگر اعلان `var()` داشته
    باشد (هنگام تجزیه معتبر است، پس جایگزین را کنار می‌زند)؛ یا همان ویژگی با `-webkit-` کنارش.
  - **پذیرش یافته در JS:** polyfill همان API در `MODERN_POLYFILLS`، یا آزمون بودن قابلیت در کد در همان شاخه‌ای که از آن
    استفاده می‌کند.
  - یا فهرست `ALLOWED` با دلیل. وگرنه کد خروج ۱ است و `pnpm -r build` می‌شکند. گزارش JSON در
    `apps/pos/test-results/compat-chrome88.json`؛ ۸۲ آزمون در `apps/pos/test/compat-scan.spec.ts`.
- **E2E** ([`frontend/e2e/specs/pos/`](../../frontend/e2e/specs/pos)): پروژهٔ `pos-compat` روی `dist/` و `pos-modern`
  روی `dist-modern/`؛ آزمون‌های `@compat-only` فقط روی build سازگار:
  - `register.spec.ts`: RTL، axe بی تخلف جدی یا بحرانی، هدف لمسی ≥ ۴۴px، جریان فروش با مبلغ دقیق و ارقام فارسی،
    حالت آفلاین؛ و روی compat: رنگ پس‌زمینهٔ دکمهٔ اصلی `rgb(214, 58, 12)`، بارگذاری Vazirmatn، نبود `@layer`،
    `color-mix`، `oklch` و `::file-selector-button` در CSS تحویلی، و اجرای chunk polyfill پیش از ورودی.
  - `compat-api.spec.ts`: پیش از بارگذاری، ۱۶ API پس از ۸۸ (`Array.prototype.at`، `Object.hasOwn`، `structuredClone`،
    `findLast`، `toSorted`/`toReversed`/`toSpliced`/`with`، `Object.groupBy`، `Promise.withResolvers`،
    `crypto.randomUUID`، `AbortSignal.timeout`، `Array.fromAsync`، …) از موتور حذف می‌شوند؛ برنامه بی هیچ خطای
    صفحه یا console بالا می‌آید، polyfillها برمی‌گردند و فروش کامل ثبت می‌شود.

### نتیجه‌ها

| سنجه | build ردهٔ A (`dist-modern`) | build سازگار (`dist`) |
|---|---|---|
| قابلیت ناسازگار با Chromium 88 (اسکنر) | **۱۶**: ۵ `@layer`، ۴ `::file-selector-button`، ۳ بازهٔ media، ۲ `translate`/`scale` جدا، ۱ `dvh`، ۱ ترتیب polyfill؛ و ۱ `color-mix` محافظت‌شده | **۰** |
| پوشش‌یافته | — | ۳ polyfill (`toSorted`، `toReversed`، `toSpliced`؛ instrumentation واکنشی Vue)، ۵ آزمون قابلیت در کد (`MathMLElement` در Vue، `startViewTransition`)، ۱ جایگزین (`100vh` پیش از `100dvh`)، ۳ مجاز با دلیل (`scrollbar-width`، `scrollbar-color`، `1lh` در preflight تاریخ Safari) |
| JS کل، gzip | ۶۷٫۵ KB | ۷۳٫۲ KB (polyfill ۵٫۲ KB) — بودجه ≤ ۴۵۰ KB |
| CSS کل، gzip | ۶٫۲ KB (خام ۲۶٫۳ KB) | ۶٫۴ KB (خام ۳۴٫۳ KB؛ selectorهای `:not(#\#)` صاف‌کردن لایه) |
| E2E | ۳ آزمون سبز | ۵ آزمون سبز (از جمله شبیه‌سازی سطح API موتور ۸۸) |

اندازه‌ها gzip سطح ۹ روی build آذر ۱۴۰۵ (Vite 8.1.6، Vue 3.5.42، vue-i18n 11.4.14) است؛ عدد امروز را `pnpm size` می‌دهد
(۲ دی ۱۴۰۵ با vue-i18n 11.4.22: ۷۳٫۵ KB و ۶۷٫۸ KB) (پس از وصله‌های امنیتی ADR 0007 §۲؛
ارتقا حدود ۱۴ KB از JS هر دو build کم کرد، چون کد استفاده‌نشدهٔ `Transition` و `Suspense` دیگر در bundle نمی‌ماند).

- `::file-selector-button` بدترین مورد بود: در خروجی خام ردهٔ A چهار قاعدهٔ preflight (فونت، رنگ، حاشیه و ظاهر دکمه و
  فیلد) در Chromium 88 کامل باطل می‌شدند.
- رنگ‌های طراحی hex هستند و هیچ رنگ نیمه‌شفافی روی توکن تم‌پذیر ساخته نمی‌شود (`token-usage.spec.ts` در `@hk/ui`)، پس
  `color-mix` فقط در جایگزین ایستای Tailwind می‌آید که Lightning CSS آن را به `rgba` ثابت تبدیل می‌کند. اگر کسی
  `bg-x/50` روی توکنِ وابسته به تم بنویسد، `color-mix` با `var()` می‌ماند و اسکنر build را می‌شکند.
- اجرای واقعی روی باینری Chromium 88 در این محیط ممکن نشد (دانلود و اجرای باینری خارج از خزانهٔ ابزار مجاز نبود).
  نزدیک‌ترین شواهد ممکن جمع شد: تحلیل ایستای کامل CSS و JS تحویلی در برابر جدول نسخه‌ها، و اجرای build سازگار در
  Chromium جدید با حذف APIهای پس از ۸۸.

## تصمیم

1. **صندوق فقط یک artifact تحویل می‌دهد: build سازگار `dist/`.** همین در مرورگر (`/pos/`)، Tauri (WebView2 ≥ ۱۲۰) و
   Capacitor (WebView ≥ ۸۸) اجرا می‌شود. هزینهٔ آن ناچیز است (+۵٫۷ KB gzip در JS و +۰٫۲ KB در CSS) و یک artifact
   سطح آزمون را نصف می‌کند. `dist-modern/` فقط مرجع اندازه‌گیری و آزمون مقایسه‌ای است و توزیع نمی‌شود.
2. **زنجیرهٔ CSS** ([`compat/chrome88.ts`](../../frontend/apps/pos/compat/chrome88.ts)) روی هر asset سبک پس از Vite:
   - postcss `hk-tw4-chrome88`: حذف `@supports`هایی که قابلیت نبودِ ۸۸ را می‌آزمایند، `calc(infinity*1px)` ←
     `9999px`، `translate`/`scale`/`rotate` ← `transform`، جایگزین `vh` پیش از `dvh`/`svh`/`lvh`، حذف
     `::file-selector-button` از فهرست selector؛
   - `@csstools/postcss-cascade-layers` 6.0.0 برای صاف کردن `@layer` با حفظ ترتیب cascade (آزمون واحد ترتیب لایه‌ها)؛
   - Lightning CSS 1.32.0 با `targets: chrome 88` (color-mix ایستا، oklch و lab، nesting، بازهٔ media، ویژگی منطقی).
3. **JS:** هدف `chrome >= 88` از `modernTargets` plugin-legacy؛ polyfill فقط با فهرست صریح
   ([`compat/polyfills.ts`](../../frontend/apps/pos/compat/polyfills.ts)) و نه تشخیص خودکار core-js. فعلاً سه polyfill
   (`es.array.to-reversed`، `to-sorted`، `to-spliced`). chunk SystemJS قدیمی ساخته نمی‌شود (Chromium 88 ماژول ES،
   `import()` و `import.meta` را دارد).
4. **دروازهٔ CI:** اسکنر بخشی از `build` بستهٔ `@hk/pos` است؛ هر قابلیتِ پس از ۸۸ که اسکنر **می‌شناسد و در فایل
   می‌بیند** تا وقتی که polyfill یا جایگزین یا دلیل آگاهانه نگیرد build را قرمز می‌کند. **حد آن:** تحلیل ایستا نوع شیء را
   نمی‌داند، پس ویژگی تازهٔ یک شیء دلخواه (`el.inert`)، گزینهٔ تازهٔ یک متد قدیمی، متد نمونه با نام تک‌کلمه‌ای (جز آن‌هایی که
   در جدول polyfill یا قاعدهٔ دستی اسکنر هستند) و نامی که در زمان اجرا ساخته شود ممکن است دیده نشود. به‌روز بودن
   جدول هم به نسخهٔ دادهٔ MDN بسته است. پس اسکنر جای آزمون روی موتور ۸۸ (کار باز پایین) را نمی‌گیرد. پروژه‌های `pos-compat` و
   `pos-modern` در job‌های `e2e-pos` اجرا می‌شوند.
5. **CSS صندوق فقط کامپوننت‌های لازم را اسکن می‌کند** (`@source` گزینشی در `apps/pos/src/styles/main.css`) تا
   utilityهای مخصوص وب (مثل variantهای `rtl:` که `:dir()` می‌سازند) وارد build ردهٔ B نشوند.
6. **کمینه همچنان موقت است:** با پاسخ OQ-ARCH-01 (نسخهٔ WebView دستگاه‌های پایلوت) فقط `TARGET_CHROME` اسکنر،
   `CHROME88_TARGETS` و `modernTargets` عوض می‌شوند.

## پیامدها

- هر نسخهٔ Tailwind یا Vue که قابلیت تازه‌ای در خروجی بیاورد، در build سازگار دیده می‌شود، نه در دستگاه مشتری.
- قاعدهٔ «بی `/NN` روی توکن تم‌پذیر» در `@hk/ui` شرط درستی build سازگار است و با آزمون اجرا می‌شود.
- **کار باز (job CI `e2e-pos-chromium88`):** اجرای همین `register.spec.ts` روی Chromium 88 واقعی (Playwright با
  `executablePath` از خزانهٔ ابزار، ۰۱ §۹-۶) و روی AVD با WebView پین‌شدهٔ ۸۸ و ۱۰۰، پس از آن‌که باینری‌ها با sha256 در
  `deploy/versions.lock.toml` وارد خزانه شدند. Playwright 1.60 با Chromium 88 از راه CDP قدیمی سازگار نیست؛ برای
  آن نسخه، اجرای `--headless --dump-dom` یا CDP خام کافی است (چیدمان و نبود استثنای صفحه).

## گزینه‌های ردشده

- **پایین آوردن کمینهٔ کل محصول یا Tailwind 3:** زبان بصری و ابزار را فدا می‌کند (D-27).
- **تشخیص خودکار polyfill (`modernPolyfills: true`):** core-js تهاجمی است و فهرست را با هر به‌روزرسانی عوض می‌کند؛
  فهرست صریح + اسکنر قابل بازبینی است.
- **chunk قدیمی SystemJS (`renderLegacyChunks`):** Chromium 88 به آن نیاز ندارد و اسکریپت درون‌خطی تشخیص مرورگر با
  CSP `script-src 'self'` ناسازگار است.
- **دو artifact (ردهٔ A برای Tauri و مرورگر، ردهٔ B برای اندروید):** سطح آزمون و توزیع دو برابر برای ۵٫۹ KB صرفه.
- **`doiuse` یا دادهٔ caniuse برای اسکن:** داده‌اش برای قابلیت‌های تازهٔ Tailwind 4 (مثل `translate` جدا یا
  `calc(infinity)`) کامل نیست، WebView اندروید را جدا نمی‌کند و «محافظت‌شده» یا «جایگزین‌دار» را تشخیص نمی‌دهد.
- **فهرست دستی APIها (نسخهٔ نخست اسکنر، ۲۱ API):** هر API بیرون از فهرست بی‌صدا سبز بود (مثل
  `AbortSignal.any` و `document.startViewTransition`)؛ دادهٔ MDN جای آن را گرفت. این بسته (CC0-1.0) فقط
  devDependency است و در dist نمی‌آید.
- **فقط نسخهٔ Chrome دسکتاپ:** بعضی APIها در WebView دیرتر آمده یا نیامده‌اند (`getDirectory` دسکتاپ ۸۶، WebView ۱۰۹).
