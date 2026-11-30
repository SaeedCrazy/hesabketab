# فرانت حساب‌کتاب

فضای کاری pnpm برنامه‌های وب و بسته‌های مشترک (۰۱ §۵-۲۳ و §۵-۲۵). راهنمای اجرا:
[docs/runbooks/frontend-dev.md](../docs/runbooks/frontend-dev.md). تصمیم‌ها: ADR [0005](../docs/adr/0005-pos-chromium88-build.md)
(build صندوق برای Chromium 88)، [0006](../docs/adr/0006-vazirmatn-tnum.md) (فونت و `tnum`) و
[0007](../docs/adr/0007-frontend-workspace.md) (فضای کاری، پین نسخه‌ها، کیفیت).

| مسیر                                           | محتوا                                                                                                      |
| ---------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `apps/web`                                     | برنامهٔ مستأجر (ردهٔ A): ورود، پوستهٔ RTL با منوی سمت راست، پیشخوان، دفتر روزنامهٔ نمونه با مبلغ دقیق، ۴۰۴ |
| `apps/pos`                                     | صندوق تمام‌صفحه (ردهٔ B): build سازگار Chromium/WebView ≥ ۸۸ و اسکنر سازگاری                               |
| `packages/ui`                                  | زبان بصری ONE CAFE با کنتراست WCAG 2.2 AA، سه تم، کامپوننت‌های `Hk*`، Vazirmatn خودمیزبان                  |
| `packages/money`                               | `Amount` دهدهی روی BigInt: parse، format با ارقام فارسی، ریال و تومان دقیق، گرد و قطع، تسهیم، به حروف      |
| `packages/jalali`                              | تقویم جلالی هم‌رأی با jdatetime برای هر روز ۱۳۰۰ تا ۱۴۹۹                                                   |
| `packages/i18n`                                | vue-i18n با fa (پیش‌فرض، RTL) و en (تنبل)                                                                  |
| `packages/text`                                | `normalizeFa` و اعتبارسنج‌های شناسهٔ ایرانی، taxid و سرستون مهاجرت؛ هم‌ارز بایت‌به‌بایت SQL                |
| `packages/config-ts`، `packages/config-eslint` | پیش‌تنظیم TypeScript و ESLint با قاعده‌های `hk/*`                                                          |
| `e2e`                                          | Playwright با axe، RTL، ارقام فارسی، CSP و نبود درخواست بیرونی                                             |
