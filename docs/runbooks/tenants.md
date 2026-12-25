# کسب‌وکارها: ساخت، وضعیت، پشتیبانی و جابه‌جایی

> **مخاطب:** اپراتور نصب و مهندس backend. **مرجع:** [ADR 0018](../adr/0018-tenant-lifecycle-support-export.md).

دو ماشین داریم. **دفتر** سند می‌سازد و امضا می‌کند (`hk control`) و هیچ نشانی پایگاه داده ندارد. **سلول** همان نرم‌افزار مشتری است و
هیچ کلید کنترلی ندارد. میان این دو فقط سند امضاشده می‌رود. سند راز ندارد و هر دست‌کاری آن رد می‌شود.

## ۱. کلیدها (یک بار، در دفتر)

```bash
hk control keygen --dev --out office/keys        # فقط توسعه: سه ریشه، keyring و کلیدهای برخط
hk control keygen --kid control-2027-1 --purpose control --out office/keys   # کلید واقعی؛ مدخل keyring را چاپ می‌کند
```

- پروندهٔ `*.key` با دسترسی `0600` ساخته می‌شود و دوباره نوشته نمی‌شود. آن را به سلول نبرید.
- در نصب واقعی، keyring را دو نفر از سه دارندهٔ ریشه امضا می‌کنند. ریشه‌ها درون خود نسخهٔ نرم‌افزارند.
- **عوض کردن کلید:** کلید تازه را به keyring بیفزایید، `hk control route build` را با کلید تازه بزنید و مطمئن شوید نما رسیده است؛ بعد کلید
  پیشین را باطل کنید. اگر برعکس کنید، همهٔ نشانی‌ها تا رسیدن نمای تازه از کار می‌افتند.

## ۲. آماده کردن سلول

```bash
hk keys init-master          # کلید اصلی نصب؛ یک نسخهٔ پشتیبان بیرون از سرور نگه دارید
hk migrate                   # پایگاه داده
```

این‌ها هم در پیکربندی لازم‌اند: `HK_HTTP__CURSOR_KEY`، `HK_HTTP__TRUSTED_PROXIES` و `HK_PUBLIC__APP_DOMAIN`
([راه‌اندازی توسعه](dev-setup.md) §۴). در توسعه، `HK_SIGNING__DEVELOPMENT_ROOTS_FILE` را به `roots.json` بخش ۱ بدهید.

| متغیر | پیش‌فرض | کار |
|---|---|---|
| `HK_SIGNING__KEYRING_FILE` | `/var/lib/hesabketab/keyring.json` | آخرین keyring پذیرفته |
| `HK_CONTROL__INBOX` | خالی | پوشهٔ سندهای رسیده با همان چیدمان پوشهٔ دفتر: `keyring.json`، `routing.json`، `commands/` و `states/`. پرونده‌ای که جای دیگری باشد دیده نمی‌شود. زمان‌بند هر ۳۰ ثانیه آن را می‌خواند |
| `HK_CONTROL__ROUTING_FILE` | `/var/lib/hesabketab/routing.json` | آخرین نمای مسیریابی؛ خالی در توسعه یعنی خود پایگاه داده |

## ۳. کسب‌وکار تازه

```bash
# دفتر
hk control provision new alborz --owner-mobile 09120000000 --owner-name "مالک نمونه" --company-name "شرکت البرز" \
  --out office/control --key office/keys/dev-control-1.key
hk control state new alborz --entitlement core.companies=3 --credit credit.sms_parts=500 \
  --out office/control --key office/keys/dev-control-1.key
hk control route build --out office/control --key office/keys/dev-control-1.key

# سلول (مسیر پرونده‌ها را فرمان‌های بالا چاپ می‌کنند)
hk tenant bootstrap --command <فرمان ساخت> --state <نخستین وضعیت> --keyring keyring.json
hk tenant apply-state routing.json
hk tenant status
```

- `--keyring` فقط بار نخست لازم است.
- اگر سال مالی شرکت از فروردین آغاز نمی‌شود، به فرمان ساخت `--first-year 2026-09-23:2027-09-22` بدهید (آغاز و پایان، میلادی). این سال
  بعداً برداشته یا کوتاه نمی‌شود. بی این گزینه، سال جاری شمسی ساخته می‌شود.
- هر فرمان را می‌شود تکرار کرد. اگر کار در میانه قطع شد همان فرمان از گام ناتمام ادامه می‌دهد.
- مالک با پیامک وارد می‌شود، برنامهٔ رمزساز را ثبت می‌کند و بعد صفحه‌ها باز می‌شوند.
- `credit.sms_parts` **جمع کل خرید تا امروز** است، نه مقدار تازه. خرید بعدی یعنی همان عدد به‌اضافهٔ خرید.

## ۴. تغییر وضعیت

```bash
hk control state set-status alborz read_only --reason unpaid --out office/control --key office/keys/dev-control-1.key
hk tenant apply-state <پروندهٔ وضعیت>            # یا بگذارید زمان‌بند از پوشه بخواند
```

| وضعیت | چه کار می‌کند |
|---|---|
| `active` | همه‌چیز |
| `read_only` و `suspended` | نوشتن بسته است (۴۲۳). مؤدیان، اعلان و خروجی کامل کار می‌کنند |
| `exporting` | هیچ نوشتنی نیست؛ فقط ساخت بستهٔ جابه‌جایی |
| `archived` | پایان کار |

نسخهٔ قدیمی‌تر یا برابر نادیده گرفته می‌شود. همان نسخه با محتوای دیگر رد می‌شود. دلیل رد در لاگ است (`unknown_key`،
`bad_signature`، `wrong_kind` و مانند آن).

**وضعیت زمان‌دار.** `--effective-at 2027-01-05T00:00:00+0330` سند را از پیش می‌سازد و سلول تا آن وقت همان وضعیت پیشین را نگه می‌دارد. پس از رسیدن
وقتش `hk control route build` را دوباره بزنید تا نمای مسیریابی هم عوض شود. تا آن زمان ساختن سند دیگر برای همان کسب‌وکار رد می‌شود؛ اگر
واقعاً می‌خواهید آن را کنار بگذارید `--discard-scheduled` بدهید.

### هشدارهای دریافت سند

| در لاگ | یعنی | کار شما |
|---|---|---|
| `control_document_refused` | سند نادرست است و در هر دور شمرده می‌شود | دلیل را ببینید؛ پروندهٔ خراب را از پوشه بردارید یا keyring درست را برسانید |
| `control_document_waits` | سند درست است ولی وقتش یا وضعیت کسب‌وکار نرسیده | معمولاً هیچ؛ فرمانی که پس از `exporting` برسد منتظر برگشتن وضعیت یا پایان مهلت خودش است |
| `control_document_failed` | کار انجام نشد و دور بعد دوباره می‌آید | پایگاه داده و لاگ همان لحظه را ببینید |
| `routing_version_jump` | شمارهٔ نما یک‌باره خیلی بالا رفت | اگر کار خودتان نیست، کلید کنترل را لورفته بدانید و باطل کنید |

اگر پوشهٔ دفتر از دست رفت، شمارهٔ نما از یک آغاز می‌شود و سلول آن را کهنه می‌داند. سرویس‌ها را بایستانید، در هر ماشین
`hk tenant forget-routing --yes` را بزنید و بعد نمای تازه را برسانید.

## ۵. ورود پشتیبانی

**خاموش است و تا امضای دو بازبین خاموش می‌ماند** (برنامهٔ فاز ۱ §۴.۲). متن ردیف‌هایی که باید ببینند در ADR 0018 §۴ است. پس از تأیید:

1. الگوی پیامک `hk-support-entry` را نزد شرکت پیامک ثبت کنید.
2. گواهی سرور و CA ویژهٔ صفحهٔ کنترل را بسازید و در `HK_INTERNAL__CERTIFICATE_FILE`، `HK_INTERNAL__CERTIFICATE_KEY_FILE` و
   `HK_INTERNAL__CLIENT_CA_FILE` بگذارید.
3. `HK_SUPPORT_ACCESS_ENABLED=true` را برای `api`، `worker` و شنوندهٔ داخلی بگذارید.
4. شنونده را روی شبکهٔ داخلی بالا بیاورید: `hk serve --internal --port 8443`. این درگاه نباید از اینترنت دیده شود.

خاموش کردن دوبارهٔ کلید، نشست‌های باز را هم می‌بندد. در نصب مشتری (On-prem) این راه وجود ندارد.

## ۶. خروجی کامل (`.hkx`)

کلید امضای خروجی مال خود سلول است: در دفتر با `hk control keygen --purpose export` بسازید، مدخلش را به keyring بیفزایید و پرونده را
در سلول در `HK_SIGNING__EXPORT_KEY_FILE` بگذارید. بی آن، ساخت خروجی ۵۰۳ می‌دهد.

```bash
hk hkx export --tenant alborz --out alborz.hkx            # پشتیبان؛ هیچ رمز و کلیدی در آن نیست
hk hkx verify alborz.hkx                                  # امضا، hash و شمارش‌ها؛ پایگاه داده نمی‌خواهد
```

مالک هم از صفحهٔ خروجی همین را می‌گیرد و پایان کار را با اعلان خبر می‌گیرد. بسته ۳۰ روز می‌ماند.

دفتر هم می‌تواند خروجی را با فرمان امضاشده بخواهد. شناسهٔ فرمان همان شناسهٔ خروجی است و کار را `worker` انجام می‌دهد:

```bash
hk control export new alborz backup --staff-id <شناسهٔ کارمند> --out office/control --key office/keys/dev-control-1.key
hk hkx fetch --tenant alborz --export <شناسهٔ خروجی> --out alborz.hkx      # در سلول، پس از پایان کار
```

## ۷. جابه‌جایی به نصب دیگر

هر دو نصب باید روی **یک نسخه** باشند.

```bash
# مقصد: جفت کلید گیرنده. فقط recipient.pub را به مبدأ بدهید
hk hkx keygen --out /etc/hesabketab/secrets/hkx

# دفتر: از این لحظه نوشتن در مبدأ بسته می‌شود
hk control state set-status alborz exporting --reason move --out office/control --key office/keys/dev-control-1.key

# مبدأ
hk tenant apply-state <پروندهٔ وضعیت>
hk hkx export --tenant alborz --purpose move_to_onprem --recipient recipient.pub --out alborz.hkx

# مقصد، در پنجرهٔ نگهداری
hk hkx import alborz.hkx --check --key /etc/hesabketab/secrets/hkx/recipient.key --keyring keyring.json   # آزمایشی
hk hkx import alborz.hkx --key /etc/hesabketab/secrets/hkx/recipient.key
hk tenant apply-state <وضعیت active با نسخهٔ تازه‌تر>
```

- راه دیگر برای مبدأ، فرمان امضاشده است: **اول** `hk control export new alborz move_to_onprem --recipient recipient.pub …` و بعد سند
  `exporting`. کار تا پایان مهلت فرمان (`--valid-days`، پیش‌فرض ۷ روز) منتظر آن وضعیت می‌ماند. بسته را با `hk hkx fetch` بردارید؛ از صفحهٔ مشتری
  داده نمی‌شود.
- اگر خروجی در `exporting` شکست خورد، در آن وضعیت فرمان تازه پذیرفته نمی‌شود. وضعیت را `read_only` کنید، فرمان تازه بدهید و دوباره
  `exporting` بگذارید. یا همان‌جا `hk hkx export` را بزنید که به فرمان نیاز ندارد.
- `--check` همهٔ کار را می‌کند و برمی‌گرداند. فقط اگر بی خطا بود درون‌ریزی واقعی را بزنید.
- کسب‌وکار موجود هرگز بازنویسی نمی‌شود. اگر درون‌ریزی نیمه‌کاره ماند، همان فرمان را دوباره بزنید.
- خط «must be invited again» یعنی آن شخص در مقصد حساب دیگری دارد و باید دوباره دعوت شود.
- بی `--key` یا بی `--recipient`، اعضا رمز تازه می‌گذارند و کلیدهای API و webhookها باید از نو ساخته شوند.
- اگر پشیمان شدید، پیش از فعال کردن مقصد، مبدأ را با یک سند تازه `active` کنید.
- درون‌ریزی با اتصال مستقیم (`HK_DB__URL_DIRECT`) و نقش `hk_migrator` کار می‌کند. خطای ۴۲۵۰۱ یعنی با نقش دیگری وصل شده‌اید.

## ۸. نگهداری داده و توقیف قانونی

- کار `core.retention.purge` هر شب ۳:۲۰ دادهٔ کهنه را پاک می‌کند. مالک دوره‌ها را در تنظیمات می‌بیند. سند حسابداری و ممیزی پاک نمی‌شود.
  فقط دوره‌هایی دیده می‌شوند که چیزی از آن‌ها پیروی می‌کند. کوتاه کردن دورهٔ خروجی، بسته‌های موجود را هم شب بعد پاک می‌کند.
- اگر نامهٔ دادگاه یا مرجع قانونی رسید، **اول** توقیف بگذارید (`POST /api/v1/core/legal-holds`)، بعد پیگیری کنید. توقیف کسب‌وکار همهٔ
  پاک‌سازی را نگه می‌دارد.
- درخواست دادهٔ شخصی را یک نفر ثبت و نفر دیگری تأیید می‌کند. توقیف جلوی حذف را حتی پس از تأیید می‌گیرد.
