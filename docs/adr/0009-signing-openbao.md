# ADR 0009 — spike ریسک R-08: امضای cosign و صدور گواهی cert-manager با OpenBao

- **وضعیت:** پذیرفته برای فاز ۰؛ بخش‌هایی که زیرساخت می‌خواهند روی سرورهای صاحب محصول باز می‌مانند (پایین)
- **تاریخ:** ۷ آذر ۱۴۰۵ (2026-11-28)
- **مرجع‌ها:** [۰۱ معماری](../design/01-architecture.md) D-13، D-17، D-19، §۵-۱۵-۳ (امضا)، §۵-۱۹ (PKI)، §۵-۲۱ (رازها)،
  §۱۱ ریسک R-08؛ [نقشهٔ راه فاز ۰](../design/11-roadmap.md)؛ ADR 0008 (CI و زنجیرهٔ تأمین)
- **شاهد قابل تکرار:** `tools/spikes/r08_signing.sh <bin-dir>` (OpenBao، cosign، crane و registry در یک پوشه)

## پرسش

R-08: آیا cosign با URI کلید KMS (`hashivault://`) روی **OpenBao** کار می‌کند، و آیا issuer نوع Vault در cert-manager با
OpenBao گواهی صادر می‌کند؟ پشتیبان‌های طراحی: کلید فایل‌دار cosign در راز CI، و issuer نوع CA با intermediate صادرشده از
OpenBao.

## آنچه این‌جا (بی اینترنت، بی Kubernetes) آزموده شد

محیط: OpenBao 2.5.4 (انتشار رسمی، sha256 بررسی‌شده) در حالت `-dev` حافظه‌ای روی 127.0.0.1؛ cosign 2.6.3 (sha256 قفل)؛
رجیستری OCI حافظه‌ای و crane از go-containerregistry v0.20.6؛ ایمیج آزمایشی تک‌لایه با `crane append`. همهٔ ۲۰ بررسی سبز:

| گروه | بررسی | نتیجه |
|---|---|---|
| KMS (OpenBao Transit) | ساخت کلید `transit/keys/hk-cosign` نوع ecdsa-p256؛ `cosign public-key --key hashivault://hk-cosign` | PASS |
| | `cosign sign --key hashivault://hk-cosign` ایمیج با digest؛ `cosign verify` با کلید عمومی خروجی و با خود URI | PASS |
| | `cosign sign-blob --bundle` و `verify-blob` برای SBOM (همان سازوکار امضای SBOM و گزارش ایستگاه واردات) | PASS |
| پشتیبان: کلید فایل‌دار | `generate-key-pair` (رمزدار)، امضا و تأیید ایمیج و blob | PASS |
| منفی‌ها | ایمیج تازه زیر همان tag بی امضا ← تأیید رد؛ کلید دیگر ← رد؛ SBOM دست‌کاری‌شده (یک فاصله) ← رد | PASS (رد شد) |
| PKI (API issuer نوع Vault) | موتور `pki_int` با CA آزمایشی، نقش `hk-internal` (فقط `*.hk.internal`، EC P-256، حداکثر ۷۲۰ ساعت) | PASS |
| | `POST /v1/pki_int/sign/hk-internal` با CSR (همان فراخوانی cert-manager)؛ زنجیره با `openssl verify` و SAN درست | PASS |
| | CSR دامنهٔ بیرونی (`evil.example.com`) ← رد | PASS (رد شد) |
| | `/v1/sys/health` (پایش cert-manager) و در دسترس بودن روش `kubernetes` برای auth | PASS |

**نتیجه:** API Transit و PKI در OpenBao 2.5.4 با کلاینت‌های Vault سازگار است: cosign با ارائه‌دهندهٔ `hashivault`
(متغیرهای `VAULT_ADDR`، `VAULT_TOKEN`، `TRANSIT_SECRET_ENGINE_PATH`) بی تغییر کار می‌کند و مسیر امضای CSR همان است که
issuer نوع Vault در cert-manager صدا می‌زند.

## تصمیم

1. **امضای ایمیج و SBOM:** cosign با کلید Transit در OpenBao (`hashivault://hk-cosign`)، بی بارگذاری در Rekor
   (`--tlog-upload=false`؛ اینترنت و Sigstore عمومی در دسترس نیست) و تأیید با کلید عمومی ثبت‌شده
   (`--insecure-ignore-tlog` در تأیید آفلاین، چون شفافیت را خزانهٔ انتشار و تأیید دونفرهٔ release فراهم می‌کند).
   کلید خصوصی هرگز از OpenBao بیرون نمی‌آید. پشتیبان طراحی (کلید فایل‌دار در راز CI) آزموده و آماده است ولی پیش‌فرض نیست.
2. **امضای SBOM و گزارش ایستگاه واردات:** `cosign sign-blob --bundle` با همان کلید (یا کلید جدای `hk-import`)؛
   `deploy/mirrors/import/lib.sh` همین را صدا می‌زند.
3. **Harbor:** پروژهٔ `hk` با `enable_content_trust_cosign` فقط ایمیج امضاشده را تحویل می‌دهد
   (`deploy/mirrors/harbor/projects.json`)؛ در خوشه، سیاست پذیرش (Kyverno یا policy-controller sigstore) با کلید عمومی.
4. **cert-manager:** issuer نوع Vault روی OpenBao (موتور PKI intermediate، نقش جدا برای هر کاربرد، auth با روش
   `kubernetes`). پشتیبان طراحی (issuer نوع CA با intermediate صادرشده از OpenBao) لازم نشد ولی چون همان intermediate را
   می‌خواهد بی‌هزینه می‌ماند.

## آنچه روی سرورهای صاحب محصول باقی است (نمی‌شد این‌جا آزمود)

- **OpenBao واقعی:** حالت HA با Raft، unseal (Shamir یا transit خودکار)، TLS با CA داخلی، سیاست‌های جدا
  (`hk-cosign-sign` فقط `transit/sign/hk-cosign`؛ `hk-pki-issue` فقط `pki_int/sign/<role>`)، ممیزی فعال.
- **هویت CI نزد OpenBao:** Forgejo Actions توکن OIDC برای job ندارد (در نسخهٔ پین‌شده بررسی شود)؛ پیشنهاد AppRole با
  `secret_id` کوتاه‌عمر که فقط job `sign-publish` روی tag می‌گیرد، یا JWT اگر Forgejo آن را بدهد.
- **cert-manager درون RKE2:** نصب از Harbor، `ClusterIssuer` نوع Vault با `auth.kubernetes` و ServiceAccount جدا، چرخش
  گواهی و هشدار انقضا (runbook چرخش گواهی؛ ۰۱ §۵-۱۹). مسیر auth کوبرنتیز فقط «فعال‌شدنی» آزموده شد، نه با توکن واقعی.
- **سیاست پذیرش در خوشه** که ایمیج بی امضای `hk` را رد کند، و آزمون منفی آن.
- **کلید ریشهٔ آفلاین HKSB (D-13) و Ed25519** موضوع این spike نبود؛ کلید امضای APK و Authenticode هم (R-03).
- چرخش کلید `hk-cosign` (نسخهٔ تازهٔ کلید Transit) و نگه‌داری کلیدهای عمومی قدیمی برای تأیید انتشارهای گذشته.

## پیامدها

- job `sign-publish` (فقط روی tag، دو تأییدکننده) در فاز انتشار با همین فرمان‌ها نوشته می‌شود؛ تا آن زمان CI فقط SBOM
  بی امضا را artifact می‌کند.
- cosign 2.6.3 با sha256 در `deploy/versions.lock.toml` است؛ OpenBao 2.5.4 در `[runtime]`؛ crane و registry فقط ابزار
  spike‌اند و در خط لوله نیستند.

## گزینه‌های ردشده

- **کلید فایل‌دار به‌عنوان پیش‌فرض:** کلید در اختیار runner می‌ماند؛ Transit امضا را بی بیرون آمدن کلید ممکن می‌کند.
- **Sigstore keyless (Fulcio و Rekor عمومی):** وابستگی به سرویس خارجی، خلاف D-12.
- **Notary v2 / notation:** ابزار دوم برای همان کار؛ cosign در Harbor و سیاست‌های پذیرش رایج‌تر است.
