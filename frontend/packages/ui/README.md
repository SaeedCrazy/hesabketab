# `@hk/ui`

بستهٔ طراحی حساب‌کتاب از زبان بصری ONE CAFE، با اصلاحات الزامی D-23 و ۰۱ §۵-۲۳-۱۱.

- **سبک:** `@import '@hk/ui/styles.css';` در CSS برنامه (Tailwind 4، فونت، توکن‌ها، سه تم، utilityها). برنامه با
  `@source` فقط کامپوننت‌هایی را که به کار می‌برد اسکن می‌کند (صندوق کمتر، ADR 0005).
- **توکن‌ها:** `src/styles/tokens.css` (تیره، پیش‌فرض) و `themes.css` (روشن و پرکنتراست). utilityهای معنایی:
  `text-{strong,default,secondary,muted,brand,on-brand,success,danger,warning}`،
  `bg-{base,sunken,raised,overlay,hover,brand,danger,*-soft,scrim}`، `border-{subtle,field,brand,danger}`.
- **کامپوننت‌ها:** `HkAppShell`، `HkButton`، `HkInput`، `HkSelect`، `HkFormField`، `HkTable`، `HkModal`، `HkToastHost`
  و `toast()`، `HkCard`، `HkStatCard`، `HkBadge`، `HkEmptyState`، `HkLoadingState`، `HkSkeleton`، `HkSegmented`،
  `HkMoney`، `HkAmountInput`، `HkJalaliDateInput`.
- **Vite:** `@hk/ui/vite` (`hkHtml()` برای preload دو وزن فونت و برچسب CSP در build، `VUE_DEFINES`).
- **فونت:** `src/fonts/*.subset.woff2` از `vazirmatn@33.0.3`؛ `pnpm --filter @hk/ui fonts:subset` بازسازی و
  `fonts:verify` (fontTools و HarfBuzz) بازتولیدپذیری و tnum را می‌سنجد (ADR 0006).

| آزمون                      | چه چیزی را تضمین می‌کند                                                                               |
| -------------------------- | ----------------------------------------------------------------------------------------------------- |
| `test/contrast.spec.ts`    | هر جفت متن/سطح ≥ ۴٫۵:۱ و هر جزء غیرمتنی ≥ ۳:۱، در هر سه تم؛ و دو اصلاح عددی D-23                      |
| `test/token-usage.spec.ts` | کامپوننت‌ها و برنامه‌ها فقط توکن معنایی به کار می‌برند (نه طیف خام، نه رنگ دلخواه، نه `/NN`)          |
| `test/fonts.spec.ts`       | hash فونت‌ها برابر manifest، منبع پین‌شده، ۴ وزن، ≤ ۱۶۰ KB                                            |
| `test/components.spec.ts`  | ARIA و صفحه‌کلید: dialog و تلهٔ فوکوس، نواحی زندهٔ toast، radiogroup، برچسب و خطای فیلد، مبلغ و تاریخ |
