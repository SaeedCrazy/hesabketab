# درخواست‌های تغییر و تصمیم‌های یکپارچه‌سازی

> مالک: یکپارچه‌ساز. ورودی: همهٔ درخواست‌ها و تعارض‌های §۱۳ ده سند طراحی (حدود ۱۷۰ مورد) و درخواست‌های دور بازبینی و رفع.
> فایل‌های مالک یکپارچه‌ساز: `sql/00_foundation.sql`، `sql/dev_roles.sql`، `sql/99_cross_fk.sql`، `sql/run_all.sh`،
> `sql/tests/99_integration_test.sql` و همین سند.
> هر یافتهٔ بازبینی با شناسهٔ `RV-IT-*` یا `RV-IT2-*` در پاسخ ساخت‌یافتهٔ یکپارچه‌ساز آمده است و این‌جا فقط به آن ارجاع می‌شود.
> **تصمیم‌های مالک در دور سوم (D3-1 تا D3-7) و دور چهارم (D4-1 تا D4-4)، [`docs/00-decisions.md`](../00-decisions.md)،** بر هر
> قاعده و حکم این سند مقدم‌اند؛ اثرشان در بخش‌های «دور سوم» و «دور چهارم» پایین و در وضعیت ردیف‌ها آمده است.

**راهنمای ستون‌ها**

- **تصمیم:** پذیرفته، رد، یا به تعویق.
- **وضعیت:**
  - «انجام‌شده»: در فایل‌ها اعمال و با `run_all.sh` آزموده شده است.
  - «باز»: پذیرفته شده و مسئول اجرا باید آن را انجام دهد.
  - «پرسش صاحب محصول»: تصمیم محصولی بود. هر پنج پرسش در دور سوم پاسخ گرفتند (D3-1 تا D3-5) و ردیف‌هایشان به وضعیت اجرا برگشتند.
- **شناسه:** شمارهٔ سند مبدأ و شناسهٔ همان سند، مثلاً `01:C-02` یا `02:۱۳.۸`. بند‌های بی‌شناسهٔ سند ۰۲ با شمارهٔ بندشان در §۱۳ آمده‌اند.

---

## قواعد یکپارچه‌سازی

این قاعده‌ها بر متن هر سند مقدم‌اند. هر جا سندی با آن‌ها نمی‌خواند، همان سند باید اصلاح شود.

### R-DB — ساخت پایگاه داده
- پایگاه دادهٔ صفحهٔ داده و صفحهٔ کنترل همیشه با این دستور ساخته می‌شود:
  `CREATE DATABASE <name> ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'`
- `00_foundation.sql` در آغاز این‌ها را assert می‌کند:
  - `HK_ENCODING`: پایگاه UTF8 است.
  - `HK_PG_VERSION`: نسخه PostgreSQL 18 یا بالاتر است.
  - `HK_WRONG_DATABASE`: فایل روی پایگاه کنترل اجرا نمی‌شود.
- assertهای `HK_ENCODING` در فایل‌های ماژول تکرار بی‌خطرند و می‌مانند.

### R-ROLE — مدل نقش‌ها
همهٔ نقش‌های صفحهٔ داده فقط در `00_foundation.sql` ساخته می‌شوند: `NOLOGIN`، بدون رمز، و با سخت‌سازی idempotent ویژگی‌ها.

| نقش | ویژگی | کاربرد |
|---|---|---|
| `hk_migrator` | `BYPASSRLS`؛ مالک اسکیماها و اشیای پایه؛ `GRANT SET ON PARAMETER session_replication_role` | `hk migrate`، `hkctl`، نگهداری، پاک‌سازی و درون‌ریزی |
| `hk_app` | `NOBYPASSRLS`؛ مالک هیچ شیئی نیست؛ `statement_timeout=30s`، `idle_in_transaction_session_timeout=15s`، `plan_cache_mode=force_custom_plan` (RV-X4-07) | زمان اجرا. jobهای طولانی با `SET LOCAL statement_timeout` مهلت خود را بالا می‌برند |
| `hk_readonly` | `NOBYPASSRLS`؛ فقط `SELECT` صریح؛ روی جدول‌های دارای راز فقط GRANT ستونی | پشتیبانی و ابزار گزارش |
| `hk_reports` | عضو `hk_readonly` (`INHERIT TRUE, SET FALSE`)؛ `statement_timeout=300s`، `plan_cache_mode=force_custom_plan` | replica گزارش. GRANT جدایی ندارد |
| `hk_dispatcher` | `NOBYPASSRLS`؛ policy مختص روی جدول‌های صف | برداشتن job و outbox |
| `hk_audit_writer`، `hk_core_definer`، `hk_ledger_definer`، `hk_inventory_definer` | همیشه `NOLOGIN NOBYPASSRLS` | مالک توابع `SECURITY DEFINER` فهرست مجاز D-32 |
| `hk_stats_reader` | همیشه `NOLOGIN NOBYPASSRLS`؛ عضو `pg_read_all_stats` (`INHERIT TRUE, SET FALSE`)؛ هیچ GRANT جدولی | مالک `core.tenant_write_drain` (01 §۴-۵-ج، RV-ARCH-07) |

- **فعال‌سازی ورود:**
  - استقرار: ابزار استقرار `ALTER ROLE … LOGIN PASSWORD` را با رمز `SecretStore` اجرا می‌کند.
  - توسعه و آزمون محلی: `psql -v hk_dev_ok=1 -f sql/dev_roles.sql`. بدون این متغیر، اسکریپت با `HK_DEV_ROLES_REFUSED` متوقف می‌شود.
- **محدودیت فایل‌های ماژول:** هیچ فایل ماژولی نقش نمی‌سازد و رمز نمی‌نویسد. بلوک‌های شرطی موجود در 10، 20 و 30 بی‌اثرند، چون پایه زودتر نقش را ساخته است، ولی باید حذف شوند (RV-IT-15).
- **صفحهٔ کنترل:** `70_platform.sql` همین الگو را با نقش‌های `hk_platform_*` رعایت کند (RV-IT-14). `dev_roles.sql` آن نقش‌ها را هم پوشش می‌دهد.

### R-EXT — افزونه‌ها
- `btree_gist` و `pg_trgm` فقط در پایه ساخته می‌شوند، در اسکیمای `public`.
- اسکیمای جدای `ext` رد شد:
  - نام opclassها (`gin_trgm_ops`) و عملگرها (`%`) در فایل‌ها بی‌پیشوندند و با `search_path` پیدا می‌شوند.
  - با اسکیمای جدا، این ارجاع‌ها می‌شکنند.
- `CREATE EXTENSION IF NOT EXISTS` در فایل‌های ماژول بی‌اثر است و حذفش اختیاری است.

### R-REF — دادهٔ مرجع
- **دامنهٔ `ref`:** فقط دادهٔ مرجع بیرونی (ارز، تقسیمات، بانک، واحد و شناسهٔ کالای مؤدیان).
- **کاتالوگ‌های کدمحور:** مثل `core.permission`، `core.setting_def`، `ledger.posting_key` و `ledger.dimension_type_catalog`. هر کدام در اسکیمای ماژول مالک، بدون `tenant_id` و با migration.
- **مالکیت جدول‌های `ref`:**
  - پایه: `ref.currency`.
  - بخش ۰۴: `country`، `province`، `city`، `bank`، `bank_sheba_code`، `bank_card_bin`، `moadian_unit`، `sstid` و توابع `ref.is_valid_*` و `ref.gtin_check_digit` و `ref.sheba_bank_code`.
  - بخش ۰۶: `sayad_credit_status`، `psp`.
  - بخش ۰۷: `sstid_vat_rate`، `ssi_job_code`.
  - هیچ بخشی جدول `ref` بخش دیگر را دوباره تعریف نمی‌کند.
- **نوشتن در `ref`:**
  - فقط `hk_migrator`، از راه migration داده یا بستهٔ امضاشدهٔ `reference_snapshot`.
  - `hk_app` هیچ GRANT نوشتنی روی `ref` ندارد. روی پایگاه یکپارچه بررسی شد: صفر.
  - `SELECT` پیش‌فرض با `ALTER DEFAULT PRIVILEGES` (فقط اسکیمای `ref`).
- **یک‌جاسازی:** انتقال همهٔ جدول‌های `ref` به یک فایل `05_ref.sql` به تعویق افتاد (پس از انجماد v1).

### R-GRANT — دسترسی
- هر فایل پس از ساخت جدول‌هایش GRANT صریح می‌دهد. برای اسکیماهای ماژول هیچ «پیش‌فرض» (default privilege) نیست.
- قسمت «SELECT پیش‌فرض برای اسکیماهای تجاری» در 01:C-04 رد شد، چون با 02:۱۳.۶ تعارض دارد.
- جدولی که ستون راز دارد (`export_table_registry.secret_columns`) به `hk_readonly` فقط GRANT ستونی می‌دهد.
- `core.tenant`:
  - `hk_app`: `SELECT`، `INSERT` و `UPDATE (display_name, locale, timezone)`. هیچ `UPDATE` روی `status`، `status_since`، `slug` و `deployment` ندارد (`security_lint`: `app_can_update_tenant_control_column`؛ آزمون `A9.app_cannot_update_tenant_control_columns`).
  - `status` در زمان اجرا فقط از تابع definer `core.apply_desired_state` تغییر می‌کند (سند امضاشدهٔ `hkstate/1` پنل مالک؛ RV-X2-10، RV-X4-03)؛ `slug` و `deployment` فقط با `hk_migrator` (فرمان پنل مالک یا `hkctl`).
  - `status_since` را تریگر پایه `trg_status_since` می‌نویسد: درج و هر تغییر `status` آن را `now()` می‌کند و تغییر تنهای آن `HK_TENANT_STATUS_SINCE` می‌دهد (RV-ARCH-07). پس `apply_desired_state` نیازی به نوشتن آن ندارد و نمی‌تواند جعلش کند؛ فقط درون‌ریزی `.hkx` (replica) مقدار صادرشده را نگه می‌دارد.
  - `slug` همان فهرست رزرو `platform.tenant` را دارد (`tenant_slug_not_reserved`؛ RV-ARCH-21، 09:CR-PLT-17؛ آزمون `A9.tenant_slug_reserved_mirror` دو فهرست را برابر می‌سنجد).

### R-ORDER — ترتیب فایل‌ها
- **ترتیب رسمی صفحهٔ داده:** `00 → 10 → 20 → 25 → 30 → 40 → 50 → 60 → 80 → 99`.
- **استقلال 20 و 25:** نسبت به هم مستقل‌اند. ترتیب `00 → 10 → 25 → 20 → … → 99` هم در هارنس سبز است.
- **پیش‌نیازها:**
  - 30، 40 و 50 به 10، 20 و 25 نیاز دارند (`HK_PREREQ`).
  - 60 و 80 به 10 نیاز دارند.
  - 99 همیشه آخر و پیش از هر داده است.
- **از این پس 10 پیش‌نیاز همهٔ فایل‌های داده است.**
  - ۰۴: انجام‌شده. زنجیرهٔ مستقل masterdata در هارنس `00 → 10 → 25` است؛ ثبت در کاتالوگ‌های core، `custom_field_entity`/`attach_custom_fields` و ۱۴ FK کنشگر در خود 25 است و 99 آن‌ها را «هم‌ارز» می‌شناسد. shim `core.fa_*` حذف شد (04:CR-03، آشتی نهایی) و 25 بی 10 با `HK_PREREQ` می‌ایستد.
  - ۰۳: انجام‌شده (آشتی نهایی). زنجیرهٔ مستقل ledger `00 → 10 → 20` است و 20 بی 10 با `HK_PREREQ` می‌ایستد؛ ۲۰ FK ledger → core در بخش ۲۲ خود 20 ساخته می‌شوند (آزمون T31) و بند ۲ فایل 99 فقط FK `ledger.dimension_value → parties.party` را دارد (20 و 25 مستقل‌اند). نسخهٔ محلی `ledger.forbid_actor_via` حذف شد.
  - `99_cross_fk.sql` FK هم‌ارز را با هر نامی تشخیص می‌دهد و تکرار نمی‌کند.
- **بخش ۱۱ — گزارش و داشبورد (RV-X3-06، 01 §۵-۲۶ / D-35):** سند `docs/design/11-reports.md`، `sql/55_reports.sql` و آزمونش. جای فایل: پس از 50 و پیش از 60 (`00 → 10 → 20 → 25 → 30 → 40 → 50 → 55`؛ ماژول `reports` در L7 به L0 تا L6 وابسته است). مالک: مالک بخش ۰۳ (تعیین در آشتی نهایی؛ 01 §۱۳)؛ پیش از انجماد v1 نوشته می‌شود؛ هارنس با آمدن فایل زنجیره و ترتیب یکپارچه را می‌افزاید (یادداشت در سرآیند `run_all.sh`).
- **تغییر نام 25 به 15 (C-L07/CR-07):** به تعویق افتاد. پوشش 99 کار می‌کند و تغییر نام وسط بازبینی همهٔ زنجیره‌ها را جابه‌جا می‌کند.

### R-OWNER — مالک اشیای پایگاه داده (`99_cross_fk.sql` §۷-ب)
- همهٔ جدول‌ها، نماها، دنباله‌ها، نوع‌ها و تابع‌های اسکیماهای برنامه مال `hk_migrator` هستند (۰۱ D-06). فایل‌های 00 تا 80 را ابرکاربر اجرا می‌کند، پس 99 در پایان مالکیت را به این نقش می‌دهد؛ هیچ فایل دیگری لازم نیست `OWNER TO` بنویسد، جز برای تابع definer.
- تابع `SECURITY DEFINER` مال نقش `NOLOGIN` ویژهٔ خودش است (D-32). تابعی که مالکش ابرکاربر، دارای `BYPASSRLS` یا دارای ورود باشد با `HK_XFK_DEFINER_OWNER` زنجیره را متوقف می‌کند.
- آزمون: `backend/tests/migration/test_baseline.py`.

### R-XFK — کلیدهای خارجی بین‌ماژولی (`99_cross_fk.sql`)
1. **تعریف FK:**
   - هر FK بین دو جدول مستأجری ترکیبی است و با `tenant_id` شروع می‌شود.
   - اگر هر دو سو `company_id` دارند و مقصد `UNIQUE (tenant_id, company_id, id)` دارد، FK سه‌ستونیِ «همان شرکت» است.
   - با این قاعده نسخهٔ سه‌ستونی این FKها انتخاب شد:
     - `pos.terminal → inventory.warehouse`
     - `pos.* → tax.memory/tax.invoice`
   - `sales.invoice → tax.invoice` چهارستونی است (RV-IT-SALESTAX، 07:CR-CMP-22): `(tenant_id, company_id, tax_document_id, id) → (tenant_id, company_id, id, sales_invoice_id)` روی `invoice_sales_link_key` در 50. پس فاکتور فقط به سند مؤدیانِ خودش اشاره می‌کند (آزمون C7).
   - `treasury.petty_cash_claim_line → tax.purchase_entry` سه‌ستونیِ «همان سطر» است: `(tenant_id, tax_purchase_entry_id, id) → (tenant_id, id, source_line_id)` روی `purchase_entry_line_link_key` (07:CR-CMP-28، CR-T21، RV-TP-10؛ آزمون C8)؛ سطر صورت‌خرج `company_id` ندارد، ولی ثبت دفتر خرید هر سطر `source_line_id` همان سطر را دارد.
2. **FK به جدول سراسری** (`ref.*`، `rules.tax_category`) تک‌ستونی است.
3. **نام قید:** `fk_<from_table>__<to_schema>_<to_table>[_<نقش ستون>]` (01 §۱۲ بند ۴). اگر سندی نام دیگری داده، باید نام 99 را بپذیرد:
   - 02 §۱۲: `role_assignment_scope_*_fk`
   - 04 §۱۲: `fk_party__created_by` و مانند آن
   - 06 §۱۲: `terminal_*_fk` و `ticket_*_fk`
   - 07 §۱۲: `fk_tax_invoice__…` و `fk_item__tax_category`
4. **idempotent:**
   - قید هم‌نام باید هم‌تعریف باشد، وگرنه `HK_XFK_NAME_CLASH`.
   - FK هم‌ارز با نام دیگر دوباره ساخته نمی‌شود.
5. **FK بیرون از DAG:** هر FK بین‌اسکیمایی باید جفت (ماژول مبدأ، ماژول مقصد) آن در ستون «وابستگی مجاز» جدول 01 §۵-۱ باشد. این ستون فهرست کامل است، نه بستار گذرا؛ مثلاً `pos` به `ledger` وابسته نیست، هرچند `treasury` هست. مقایسهٔ شمارهٔ لایه کافی نیست (RV-ARCH-08)، چون یال هم‌لایه (چرخهٔ `inventory ↔ tax`) و یال رو به پایینِ اعلام‌نشده (`treasury → catalog`) را نمی‌گیرد.
   - **منبع در پایگاه داده:** `core.module_registry()` در `00_foundation.sql` (ماژول، لایه، `depends_on`). برابر جدول 01 §۵-۱ است به‌اضافهٔ سه تصمیم پذیرفته: `catalog → parties` (04:CR-01)، `assistant` در L8 با وابستگی به L0 تا L7 (10:C-AS-05) و `treasury → tax` هم‌لایهٔ L4 (06:CR-T21، RV-TP-10). `ModuleSpec.depends_on` باید با آن برابر باشد. هر تغییر DAG هر دو را با هم عوض می‌کند.
   - **چرا `treasury → tax` وابستگی است و نه استثنای برچسب‌دار:** صورت‌خرج تنخواه با ارزش افزودهٔ قابل‌کسر پیش از ثبت `TaxRegisterService.record_purchase` را صدا می‌زند (06:925، `HK_TRS_PETTY_VAT_REGISTER`)؛ پس کد treasury واقعاً tax را import می‌کند و برچسب `HK_DAG_EXCEPTION` (که فقط برای یکپارچگی رکورد بدون import است) آن را پنهان می‌کرد. چرخه ندارد: tax به treasury وابسته نیست. آزمون `A2.dag_registry_is_layered_dag` همین را می‌سنجد.
   - **lint:** `core.xfk_dag_violations()` هر FK بیرون از `depends_on` را که برچسب `COMMENT ON CONSTRAINT … 'HK_DAG_EXCEPTION: …'` ندارد برمی‌گرداند. اسکیمای ثبت‌نشده هم خطاست. خودآزمایی پایانی 99 با `HK_XFK_DAG` متوقف می‌شود. آزمون یکپارچه این‌ها را می‌سنجد:
     - `A2.cross_schema_fks_follow_dag`؛
     - `A2.dag_registry_matches_schemas` و `A2.dag_registry_is_layered_dag`؛
     - `A2.dag_exceptions_match_rulings`: هر برچسب باید در جدول زیر باشد، پس بخشی نمی‌تواند با برچسب زدن به FK خودش از lint بگذرد؛
     - `A2.dag_lint_flags_same_layer_upward_and_undeclared` (کاوش).
   - **استثناهای پذیرفته** (فقط این‌ها):

     | FK | جهت |
     |---|---|
     | `core.role_assignment_scope → inventory.warehouse/treasury.cash_box/pos.terminal/ledger.dimension_value` | L0 به بالا |
     | `rules.param_override → payroll.workshop` | L1→L5 |
     | `tax.invoice → sales.invoice` | L4→L5 |
     | `tax.invoice_issue_line → sales.invoice_line` | L4→L5 |
     | `assets.disposal → sales.invoice` | L4→L5 |
     | `pos.cash_movement (posting_key) → ledger.posting_key` | L6→L3، بیرون از `pos.depends_on` (RV-ARCH-08). فقط کاتالوگ کد سراسری؛ کد `pos` هرگز `ledger` را import نمی‌کند (06 INV-POS-14) و ثبت را treasury انجام می‌دهد |

   - کد ماژول پایین‌دست هرگز ماژول بالادست را import نمی‌کند و شناسه را از payload فرمان یا رویداد می‌گیرد.
   - این بند INV-ARCH-09 بند ۱ و 01 §۵-۲ بند ۳ را اصلاح می‌کند: «هم‌جهت DAG» یعنی «در `depends_on`»، نه «لایهٔ پایین‌تر».
6. **FKهای عمداً بیرون از 99** (در §۱۲ هر سند مستندند):
   - ارجاع‌های نرم و چندریختی.
   - FKهای تایپ‌شدهٔ اختیاری `migration.posting`.
   - هر FK به پایگاه کنترل. چنین FKی ممکن نیست.

### R-ACTOR — ستون‌های کنشگر
- هر `*_by` و `actor_user_id` در جدول مستأجری FK ترکیبی به `core.tenant_membership (tenant_id, user_id)` دارد.
- کنشگر سیستمی `NULL` است و نوع کنشگر در `core.audit_log.actor_kind` ثبت می‌شود.
- fixtureهای آزمون مشترک برای هر کاربر عضویت می‌سازند (C-L18).

### R-APPEND — جدول فقط‌افزودنی
- **سازوکار:**
  - تریگر سطری `core.forbid_mutation` برای `UPDATE/DELETE`.
  - تریگر سطح دستور `BEFORE TRUNCATE`.
  - کمک‌تابع پایه: `core.make_append_only(regclass)`.
- **پوشش جدول‌های موجود:** `99_cross_fk.sql` روی هر جدول دارای تریگر سطری `forbid_mutation` خودکار `trg_no_truncate` می‌گذارد. روی پایگاه یکپارچه ۸۰ جدول پوشش گرفتند.
- **پاک‌سازی و درون‌ریزی:** پاک‌سازی نهایی مستأجر و درون‌ریزی `.hkx` با `session_replication_role=replica` (فقط `hk_migrator`) از این تریگرها می‌گذرند.
- **منع `ENABLE ALWAYS`:** هیچ بخشی روی جدول فقط‌افزودنی تریگر `ENABLE ALWAYS` نمی‌گذارد. بررسی شد: صفر مورد.

### R-IMPORT — درون‌ریزی بستهٔ صادراتی همان مستأجر (تعارض 01:C-08 با 02:۱۳.۸ و 03:C-L04)
- **تصمیم به نفع روش replica:**
  - `hk_migrator` با context همان مستأجر و `session_replication_role=replica` COPY می‌کند.
  - سپس قلاب‌های **اجباری** راستی‌آزمایی هر ماژول اجرا می‌شوند.
  - هر ناسازگاری درون‌ریزی را رد می‌کند.
- **قلاب‌ها و کنترل‌ها:**

  | منبع | قلاب یا کنترل |
  |---|---|
  | ledger | D-L27 و بازسازی `balance_bucket` |
  | inventory | `setval` و `rebuild_derived` (CR-C12) |
  | tax | `package_id`ها، مهر دوبارهٔ کلید، `check_control_accounts` (CR-CMP-20) |
  | همه | برابری مقادیر کنترلی |

- **بخش ردشدهٔ 01:C-08:** «تریگرهای روشن» برای مسیر درون‌ریزی رد شد، چون سند دائم و دورهٔ بسته با تریگر روشن درج‌پذیر نیست.
- **بخش پذیرفتهٔ 01:C-08:** «سند تازه ساخته نمی‌شود و مقادیر کنترلی برابرند» در قلاب‌ها حفظ شده است.
- **مهاجرت از نرم‌افزار دیگر** همچنان فقط از `PostingRequest` می‌رود.

### R-TX — یک تراکنش، یک مستأجر
- تنظیم دوبارهٔ `app.tenant_id` با مقدار دیگر در یک تراکنش خطاست. اجرا با `UnitOfWork` است و ledger با `assert_tenant_context` fail-safe است (C-L05).
- **استثنای مسیرهای stream دستیار (C-AS-15):** چند UoW کوتاه پشت سر هم مجاز است، و هر UoW یک مستأجر دارد.

### R-GUC — رجیستری GUC
- **مالک رجیستری:** بخش ۰۲. هر GUC تراکنشی (`set_config(…, true)`) آن‌جا ثبت می‌شود.
- **فهرست GUCهای `app.*`:** `app.tenant_id`، `app.user_id`، `app.actor_via`، `app.impersonation_session_id`، `app.job_lock_token`، `app.system_role_sync` (فقط migration) و `app.worker_id` (lease تحویل outbox در حصار نوشتن؛ 01 §۴-۵-ج).
- **فهرست GUCهای `hk.*`:** `hk.catalog_allow_backdate`، `hk.migration_purge`، `hk.redenomination` (نگهبان ارز پایهٔ C-L09) و `hk.tenant_write_scope` (حصار نوشتن مستأجر غیرفعال؛ 01 §۴-۵-ج، RV-ARCH-07). `hk.parties_merge` حذف شد: ادغام اشخاص دیگر هیچ GUC یا پرچمی ندارد و پس‌شرط‌هایش ساختاری است (04:CR-13، RV-MD-11).
- **حفاظت:** `UnitOfWork` تنظیم `hk.*` را از کد ثبت‌نشده رد می‌کند (04:CR-10).

### R-IDEM — کدهای وضعیت Idempotency (تعارض 01 با 02 و 09)
مطابق الگوریتم 01 §۵-۸ (`run_idempotent`، 01:1321-1349)، سناریوهای مرزی 01 §۸ ردیف ۱۵ و ۱۶، قاعدهٔ «اجباری» 01 §۶ و
INV-API-01 (01:2617). این جدول را بازبینی RV-ARCH-13 / RV-X1-14 اصلاح کرد: نسخهٔ پیشین «کلید نیست» و «کلید بدشکل است» را
در یک ردیف `400 core.idempotency.key_invalid` گذاشته بود و به‌اشتباه به 01 نسبت می‌داد.

| حالت | کد وضعیت | کد خطا |
|---|---|---|
| کلید نیست و مسیر آن را **اجباری** دارد (`money_moving` یا `Idem.REQUIRED`) | **`428`** | `core.idempotency.key_required` |
| کلید هست ولی بدشکل است (با `IDEM_KEY_RE` نمی‌خواند) | `400` | `core.idempotency.key_invalid` |
| درخواست اول در جریان است | `409` | `core.idempotency.in_progress`، با `Retry-After: 2` |
| همان کلید با بدنه یا مسیر دیگر | **`422`** | `core.idempotency.key_reused` |

- **انحراف آگاهانه از پیش‌نویس IETF:** draft-ietf-httpapi-idempotency-key-header برای «کلید نیست» `400` را توصیه (SHOULD) می‌کند. حساب‌کتاب `428 Precondition Required` (RFC 6585) را نگه می‌دارد:
  - هم‌خوان با «نبودِ `If-Match`» که آن هم `428 core.concurrency.precondition_required` است (01:2132)؛
  - کلاینت از کد وضعیت تشخیص می‌دهد که باید سرآیند بفرستد و همان درخواست را تکرار کند، بی‌آن‌که بدنه را تغییر دهد؛
  - همهٔ بخش‌ها (01:2552 و 2617، 06:1712، 07:938، 08:1494، 09:1845) و آزمون قرارداد `test_money_moving_routes_require_idempotency` همین را فرض کرده‌اند.
  - سه حالت دیگر (کلید بدشکل `400`، استفادهٔ دوباره `422`، درخواست هم‌زمان `409`) همان مقادیر پیش‌نویس‌اند.
- **مسیر «پشتیبانی» (اختیاری):** بدون کلید اجرا می‌شود و بازپخش ندارد. کلید بدشکل همان `400` را می‌گیرد.
- **بندهای مخالف:**
  - 02 INV-IDEM-02 «همان کلید + درخواست دیگر ← ۴۰۹» (02:1345) و متن 02:1109 (`409 core.idempotency.key_reused`) باید `422` شوند (RV-IT-07). در همان 02:1109 `Retry-After: 1` باید `2` شود.
  - 02:1173 نام کوتاه `428 idempotency_key_required` باید کد کامل `core.idempotency.key_required` شود (RV-X1-14). در همان سطر «`If-Match` نخواندن ← `409 version_conflict`» باید با 01:2132 یکی شود: `412 core.concurrency.stale` برای عدم تطابق و `428 core.concurrency.precondition_required` برای نبود سرآیند.
  - 09 «`HK_PLT_IDEMPOTENCY_COMPLETED` ← ۴۰۹» (09:1764) باید اصلاح شود (RV-IT-08).
- **تعارض کسب‌وکاری ۴۰۹ می‌ماند.** این موارد مربوط به سرآیند `Idempotency-Key` نیستند:
  - کلید مبدأ تکراری با hash دیگر در ledger (INV-LED-26).
  - `treasury.open_item.source_conflict`.
- **کلید اجباری است** روی:
  - هر POST پولی؛
  - تصمیم تأیید؛
  - رزرو، بستن رزرو و ابطال شماره (02:۱۳.۱۰).

### R-ERR — فضای نام کدهای خطا
- **پایگاه داده:** پیام `HK_<NS>_<REASON>` با `ERRCODE P0001`، مگر SQLSTATE استاندارد.
- **فضاهای نام:**

  | سند | فضای نام |
  |---|---|
  | پایه | `HK_IMMUTABLE`، `HK_ENCODING`، `HK_PG_VERSION`، `HK_PREREQ`، `HK_WRONG_DATABASE`، `HK_TENANT_*`، `HK_DEFINER_*` |
  | 02 | `HK_CORE`، `HK_NUM`، `HK_APPROVAL`، `HK_JOB`، `HK_IMP`، `HK_CF`، `HK_ATT`، `HK_SETTING`، `HK_SCHEDULE`، `HK_RET`، `HK_OUTBOX`، `HK_SOD` |
  | 03 | `HK_LEDGER` (`HK_UNBALANCED` نام مستعار مجاز می‌ماند) |
  | 04 | `HK_PARTY`، `HK_CATALOG` |
  | 05 | `HK_INV`، `HK_SALES`، `HK_PUR`، `HK_COMMERCE` |
  | 06 | `HK_TRS`، `HK_CHQ`، `HK_POS`، `HK_SYNC`، `HK_BNK`، `HK_GW`، `HK_CRD` |
  | 07 | `HK_TAX`، `HK_RULES`، `HK_PAYROLL`، `HK_ASSETS` |
  | 08 | `HK_MIG` |
  | 09 | `HK_PLT` |
  | 10 | `HK_AST` |
  | یکپارچه‌ساز | `HK_XFK` |

  `HK_AST` (دستیار) و `HK_ASSETS` (دارایی) جدا می‌مانند.
- **API** (فیلد `code` در بدنهٔ RFC 9457؛ قاعدهٔ یکتا پس از بازبینی RV-X1-16):
  1. **شکل:** `^[a-z]+(\.[a-z0-9_]+){2,3}$`، یعنی `<module>.<object>.<reason>` یا `<module>.<object>.<sub>.<reason>`. کد ۲ بخشی (`assistant.busy`، `sales.internal_inconsistency`) و کد بی‌پیشوند (`not_found`، `version_conflict`) هیچ استثنایی ندارد. توضیح regex در 01 §۵-۲۲-۲ (`{2}`) باید `{2,3}` شود.
  2. **پیشوند = ماژول تعریف‌کننده:** بخش اول نام ماژولی از 01 §۵-۱ است که کد در `errors.yaml` همان ماژول تعریف شده است. `commerce` ماژول نیست و پیشوند نمی‌شود. کاتالوگ عمومی kernel پیشوند `core.` دارد (مثل نگاشت‌های 01 §۵-۵: `core.reference.not_found`، `core.validation.constraint`، `core.concurrency.*`، `core.idempotency.*`، `core.record.immutable`).
  3. **صدور:** هر ماژول فقط کدهای خودش و کدهای عمومی `core.*` کاتالوگ kernel را برمی‌گرداند (نگاشت پایگاه داده همین را می‌کند). تنها کد بین‌ماژولی `assistant.principal.write_forbidden` است (بند ۵).
  4. **ردهٔ ۵۰۰ (ناوردای شکسته، باگ):** یک املا: `<module>.internal.<reason>`. بخش `internal` رزرو است: وضعیت `500`، `category: internal`، `retryable: false`، بدون مقدار ستون یا stack. برعکس، هر کد `500` همین بخش را دارد. کدهای عمومی kernel: `core.internal.unexpected`، `core.internal.tenant_isolation` (Sev-1) و `core.internal.invariant` (Sev-2؛ هر ماژول می‌تواند آن را برگرداند، مثل 06:1629). پیشوند سطح بالای `internal.*` و شکل `<module>.internal_<x>` ممنوع است.
  5. **رد principal دستیار** (C-AS-11): وابستگی kernel `forbid_assistant_actor` و کد `assistant.principal.write_forbidden` (۴۰۳). کد در `assistant/api/errors.yaml` تعریف می‌شود و kernel آن را از `ErrorCode` تولیدشدهٔ سراسری می‌گیرد، بی‌آن‌که `assistant` را import کند. نام‌های `assistant.write_forbidden` و `ledger.journal.assistant_cannot_post` فقط به‌شکل `alias_of` در کاتالوگ فقط‌افزودنی می‌مانند و هرگز صادر نمی‌شوند.
  6. **lint:** `hk lint errors` (job `arch-py` در 01 §CI) بندهای ۱ تا ۴ را روی هر `errors.yaml` می‌سنجد (regex، پیشوند = `module:` فایل، `internal` ⇔ `500`، و `alias_of` فقط به کد موجود). آزمون: `tests/unit/kernel/test_error_catalog.py::test_codes_follow_r_err`.
- **نام‌های ناسازگار در متن بخش‌ها** (برداشت بازبینی RV-X1-16 به‌اضافهٔ پویش جدول‌های نگاشت همهٔ سندها؛ هر بخش در متن خودش اصلاح می‌کند):

  | سند و سطر | نام فعلی | نام درست |
  |---|---|---|
  | 01:1166 و 01:1167 | `internal.tenant_isolation`، `internal.unexpected` | `core.internal.tenant_isolation`، `core.internal.unexpected` |
  | 02:565 و 02:1433 | `401 mfa_step_up_required` | `core.auth.mfa_step_up_required` |
  | 02:622 و 02:624 | `403 field_write_denied`، `409 sod_conflict` | `core.field.write_denied`، `core.sod.conflict` |
  | 02:1173 | `428 idempotency_key_required`، `409 version_conflict` | `core.idempotency.key_required` و R-IDEM (`412 core.concurrency.stale` / `428 core.concurrency.precondition_required`) |
  | 02:1353، 02:1357، 02:1374 | `last_owner`، `fiscal_year_not_found`، `impersonation_ended` | `core.member.last_owner`، `core.numbering.fiscal_year_not_found`، `core.impersonation.ended` |
  | 03:1052 | `ledger.reason_required` | `ledger.request.reason_required` |
  | 04:1315 | `catalog.code_space_exhausted`، `parties.code_space_exhausted` | `catalog.code_series.exhausted`، `parties.code_series.exhausted` |
  | 04:1321 (۵۰۰) | `core.immutable_field` | `parties.internal.immutable_field` و `catalog.internal.immutable_field` |
  | 05:975 | `inventory.negative_stock` | `inventory.stock.negative` |
  | 05:986 | `sales.internal_inconsistency` | `sales.internal.inconsistency` |
  | 05:987 | `commerce.internal_link` | `<inventory\|sales\|purchase>.internal.link` (ماژول جدولی که پیام را بالا می‌برد) |
  | 05:990 | `purchase.duplicate_supplier_invoice` | `purchase.invoice.duplicate_supplier_invoice` |
  | 05:991 | `not_found` | `core.resource.not_found` |
  | 06:2001 | `ledger.period_closed` (۴۲۲) | `ledger.period.closed` (۴۰۹؛ 03:1039) |
  | 07:988 | `409 inquiry_pending` | `tax.invoice.inquiry_pending` |
  | 10:1206، 10:1227، 10:1432؛ 05:1007 | `assistant.write_forbidden` | `assistant.principal.write_forbidden` |
  | 10:1207 | `assistant.impersonation_forbidden` | `assistant.principal.impersonation_forbidden` |
  | 10:1208، 10:1213، 10:1224 | `assistant.disabled`، `assistant.busy`، `assistant.validation` | `assistant.service.disabled`، `assistant.run.busy`، `assistant.thread.invalid` |
  | 10:1216، 10:1219، 10:1225 | `internal.assistant_budget_config`، `internal.assistant_invariant`، `internal.assistant_retention` | `assistant.internal.budget_config`، `assistant.internal.invariant`، `assistant.internal.retention` |

  نام پیشنهادی ستون سوم الزامی نیست؛ هر نام دیگری که بندهای ۱ تا ۴ را رعایت کند پذیرفته است. وضعیت HTTP هر سطر تغییر نمی‌کند، جز سطر 06:2001.

### R-INV — فضای نام شناسهٔ ناوردا
هر سند فقط در فضای نام خودش شناسه **تعریف** می‌کند. ارجاع به شناسهٔ سند دیگر آزاد است.

| سند | پیشوندها |
|---|---|
| 01 | `ARCH`، `OPS`، `API`، `FE`، `SEC`، `DEV`، `EDGE` |
| 02 | `IAM`، `TEN`، `AUTHZ`، `NUM`، `JOB`، `IMP`، `AUD`، `SET`، `ATT`، `APR`، `TXT`، `SOD`، `RET`، `OBX`، `CF`، `IDEM`، `EXP`، `NTF` |
| 03 | `LED` |
| 04 | `PTY`، `CAT`، `MD`، `REF` |
| 05 | `INV`، `SAL`، `PUR`، `PCK`، `COM`، **`CSG`** (فروش امانی، D4-3) |
| 06 | `CHQ`، `TRS`، `POS`، `SYNC`، `BNK`، `GW`، `CRD`، **`POSSEC`** (جایگزین `SEC-01..05`)، **`POSEDGE`** (جایگزین `EDGE-01..03`) |
| 07 | `TAX`، `PAY`، `RUL`، `AST` (دارایی ثابت)، `CMP` |
| 08 | `MIG` |
| 09 | `P*` (`PBIL`، `PTNT`، …) |
| 10 | **`AI`** (جایگزین `AST-01..33`) |
| یکپارچه‌ساز | `INT` |

- **برخوردهای شناسه (رفع‌شده):**
  - `INV-SEC-01..05` و `INV-EDGE-01..03` پیش‌تر هم در 01 و هم در 06 تعریف شده بودند (RV-IT-09). 06 به `INV-POSSEC-*` و `INV-POSEDGE-*` تغییر نام داد.
  - `INV-AST-01..13` در 07 و `INV-AST-01..33` در 10 تعریف شده بودند (RV-IT-10). 10 به `INV-AI-*` تغییر نام داد.
  - بررسی ویراستار نهایی (۶ آذر ۱۴۰۵): ۸۹۲ شناسهٔ ناوردا در ده سند، همه یکتا، هر کدام در فضای نام سند مالک؛ هیچ ارجاع به شناسهٔ تعریف‌نشده در اسناد، SQL و آزمون‌ها. ثبت ناورداها: [`README.md`](README.md#ثبت-ناورداها-inv-).
  - دور چهارم (D4-3، فروش امانی): ۲۱ شناسهٔ تازه، هر کدام در فضای نام سند مالک: ۰۵ `INV-CSG-01..18`، ۰۴ `INV-PTY-26` و `INV-CAT-29`، ۰۶ `INV-POS-22`. شمار کل ۹۱۳، همه یکتا؛ هیچ ارجاع به شناسهٔ تعریف‌نشده در اسناد، SQL و آزمون‌ها (همان اسکریپت شمارش).
  - بازبینی امانی (۷ آذر ۱۴۰۵): سه شناسهٔ تازهٔ ۰۵ `INV-CSG-19..21` (reclass، شمارش با مالکیت، `consignment_verify_all`)؛ شمار کل ۹۱۶، همه یکتا.
  - بازبینی دور چهارم: چهار شناسهٔ تازهٔ ۰۵ `INV-CSG-22..25` (حرکت ↔ سند، ادغام شخص، تطبیق کامل با دفتر، قرارداد خروجی زنده)؛ شمار کل ۹۲۰، همه یکتا.
- **انتخاب سندی که تغییر نام می‌دهد:** سندی که هزینهٔ تغییر کمتری دارد. 07 در ۵۲ برچسب آزمون SQL از `INV-AST` استفاده می‌کند. 10 هیچ برچسب آزمون SQL با `INV-AST` ندارد.

### R-AI — تنها استثنای «بدون فراخوانی خارجی» (Q-F)
1. **فراخوانی مجاز:** تنها فراخوانی شبکه‌ای که ممکن است به سرویس غیرایرانی برسد، endpoint سازگار با OpenAI دستیار است.
2. **مسیر فراخوانی:**
   - فقط از `contracts.ports.llm.LlmCompletionPort` در ماژول `assistant`.
   - از راه `OutboundHttpClient`، با allowlist اپراتور (`platform.ai_provider` و بلوک امضاشدهٔ `assistant_policy` در `hkcellstate/1`).
   - هیچ ماژول دیگری کلاینت LLM نمی‌سازد. پیشنهاد نگاشت مهاجرت هم از همین درگاه با `purpose=migration_mapping` می‌رود (C-AS-14).
3. **پیش‌فرض و رضایت:**
   - پیش‌فرض برای هر مستأجر خاموش است.
   - روشن شدن به رضایت مستأجر با هدف و ردهٔ داده نیاز دارد.
   - بودجه، ممیزی و کلید خاموشی دارد. خاموش کردن آزاد است و روشن کردن با تأیید دونفره (CR-PLT-10).
4. **بی‌اثر بر حسابداری:**
   - خاموش یا قطع بودن دستیار هیچ اثری بر حسابداری ندارد.
   - هیچ FK از ماژول دیگر به `assistant` نیست.
   - پیش‌نویس‌ها فقط ستون منشأ دارند.
   - هیچ مسیر حسابداری منتظر پاسخ مدل نمی‌ماند.
5. **حالت مدل:**
   - هر فراخوانی ابزار در حالت مدل در تراکنش `READ ONLY` با `app.actor_via='assistant'` اجرا می‌شود.
   - تحقق پیشنهاد فقط با تأیید انسانی و `actor_via='assistant_confirm'` انجام می‌شود.
   - مجوز critical هرگز در سقف دستیار نیست.
6. **On-prem و سرور داخل سلول:** ارائه‌دهنده می‌تواند سرور مدل داخل سلول یا خودمیزبان باشد. `http` فقط برای `network='cell_private'` مجاز است.
7. **سایر فراخوانی‌های بیرونی** (مؤدیان، بانک، پیامک، درگاه) فقط به سرویس‌های داخلی و از ماژول بی‌حالت `integrations` می‌روند (C-AS-13).

### R-AI-PRINCIPAL — principal دستیار (03:C-L17، 07:CR-CMP-18، 10:C-AS-01)
- `Principal.delegation` و `is_ai_assistant` افزوده می‌شوند.
- `core.audit_log.actor_kind` مقدار `'assistant'` را می‌پذیرد، با `actor_user_id` اجباری.
- قالب نقش `ai_assistant` حذف می‌شود.
- سقف مجوز دستیار = اشتراک سقف ابزار (`assistant.v_permission_ceiling`) و مجوزهای کاربر نیابت‌دهنده.
- در حالت مدل فقط `*.read` مجاز است و مجوز critical هرگز.

### R-EXPORT — رجیستری صدور برای هر جدول مستأجری
- هر جدول دارای `tenant_id` در **همان فایلی که آن را می‌سازد** در `core.export_table_registry` ثبت می‌شود: `rows`، `hook`، یا `skip` با دلیل اجباری.
- یافتهٔ `tenant_table_not_in_export_registry` در هارنس allowlist ندارد و گام lint را قرمز می‌کند (RV-IT-01).

### R-OUTBOX — fan-out تحویل
- ساخت ردیف‌های `outbox_delivery` با تریگر `core.outbox_fanout` روی کاتالوگ مشترک‌ها است (02:۱۳.۱۴).
- `OutboxWriter` فقط رویداد را درج می‌کند.
- متن 01:657 و INV-OPS-01 (01:2629) باید اصلاح شود (RV-IT-06).

### سایر قاعده‌های مشترک پذیرفته
- **R-USER:** جدول‌های سطح کاربر در `core` بدون `tenant_id`، با RLS کاربرمحور (`core.current_user_id()`) مجازند و فقط بخش ۰۲ آن‌ها را تعریف می‌کند (02:۱۳.۴).
- **R-PK:** برای جدول‌های پرحجم فقط‌افزودنی که نامزد پارتیشن `HASH(tenant_id)` هستند، `PRIMARY KEY (tenant_id, id)` مجاز است. شرط `UNIQUE (tenant_id, id)` با همان کلید برقرار است. تصمیم پیش از تولید اعمال شود (C-L01).
- **R-CP:** در پایگاه کنترل:
  - `tenant_id` شناسهٔ موضوع است و محور RLS نماینده (`partner_own`) است.
  - مبلغ `numeric(24,0)` ریال صحیح است، با ستون `currency` و `CHECK currency='IRR'`. حذف چهار صفر با migration انجام می‌شود (CR-PLT-01/02).
  - کمک‌تابع‌های تکراری `platform.*` با آزمون برابری با پایه هم‌خوان نگه داشته می‌شوند (CR-PLT-16).
- **R-STDDATA:** کدینگ، قالب صورت‌ها و سایر «دادهٔ استاندارد» با `industry_pack_version` منتشر می‌شوند: بازبین، `confidence` و دروازهٔ `report_coverage` به‌اضافهٔ ردیف کنترلی صفر (C-L11، CR-PLT-13).
- **R-QUALITY:**
  - هر بررسی پایگاه داده‌ای با الگوی دقیق کد و پیام خودش آزموده می‌شود.
  - CI آزمون جهش را روی همهٔ فایل‌های SQL اجرا می‌کند.
  - بازماندهٔ مجاز فقط با اثبات دسترس‌ناپذیری پذیرفته است.
  - اجرای موازی جهش، `ALTER ROLE` را از اعمال جهش جدا می‌کند (C-L19، CR-PLT-14).
  - **کار CI «جهش نگهبان» در هارنس (RV-CORE-10، RV-TP-12):** `run_all.sh mutation` (یا `mutation:<بخش>`)؛ جدا از اجرای بی‌آرگومان. هر محل خطای فایل بخش (`PERFORM core.raise_hk(`، `PERFORM ledger.raise_error(` و `migration.raise_error(`، و `RAISE EXCEPTION 'HK_…'`) یکی‌یکی بی‌اثر، روی کپی پایگاه قالبِ زنجیرهٔ پیش‌نیاز همان بخش اعمال، و آزمون همان بخش اجرا می‌شود؛ هر جهش باید آزمون را بشکند. کلید پایدار هر جهش `<کد خطا>#<رخداد>` است (شکل `RAISE EXCEPTION`: `<کد خطا>!<رخداد>`) و بخش بی هیچ محل خطا قرمز می‌شود و بازماندهٔ مجاز فقط با دلیل در `MUT_ALLOW` (مثل `LINT_ALLOW`). بخش‌های پیش‌فرض: core، treasury_pos، (از بازبینی دور چهارم) commerce و (از دروازهٔ موج ۰ فاز ۱) ledger. بردارهای جهش دیگر (مثلاً ۱۱۷ جهش دستی ۰۶) هنوز فایل مخزن نیستند؛ اگر CI بخواهد، مالک بخش آن‌ها را به‌شکل فایل بردار کنار آزمونش می‌گذارد.
- **R-GLOSSARY:**
  - در ledger: posted = temporary ∪ permanent، و cancelled = voided یا reversed (مشتق).
  - فقط `permanent` قطعی قانونی است (C-L02).
  - rollback مهاجرت فقط جبرانی است (CR-MG17).
  - اصطلاحات HIF، `migration.job` و staging مشترک با RLS (CR-MG16).

---

## ۱. پایه (`00_foundation.sql`، `dev_roles.sql`) — مسئول: یکپارچه‌ساز

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 01:C-01 | معماری | نقش‌ها `NOLOGIN` و بدون رمز | پذیرفته | رمز ثابت نباید به تولید برسد (R-ROLE) | یکپارچه‌ساز | انجام‌شده (+ `dev_roles.sql`) |
| 01:C-02 | معماری | `hk_migrator`، `hk_dispatcher`، `hk_reports` و مهلت‌ها | پذیرفته | 01 D-06. `hk_reports` عضو `hk_readonly` شد تا GRANT ستونی تکرار نشود | یکپارچه‌ساز | انجام‌شده |
| 01:C-03 | معماری | policy `dispatcher_read` و GRANT ستونی `(id, slug, status)` روی `core.tenant` | پذیرفته | policy و GRANT در 10_core ساخته شده‌اند. نقش در پایه است | هسته | انجام‌شده |
| 01:C-04 | معماری | `ALTER DEFAULT PRIVILEGES` | پذیرفته فقط برای `ref` | پیش‌فرض SELECT روی اسکیماهای تجاری با پنهان کردن ستون راز (02:۱۳.۶) تعارض دارد (R-GRANT) | یکپارچه‌ساز | انجام‌شده |
| 01:C-05 | معماری | نوشتن `ref` فقط با `hk_migrator` | پذیرفته | R-REF. روی پایگاه یکپارچه هیچ GRANT نوشتنی برای `hk_app` روی `ref` نیست | همه | انجام‌شده |
| 02:۱۳.۱ | هسته | assert `UTF8` در پایه | پذیرفته | R-DB | یکپارچه‌ساز | انجام‌شده |
| 02:۱۳.۲ | هسته | نقش‌ها و افزونه‌ها در پایه؛ اسکیمای `ext` | نقش و افزونه پذیرفته؛ `ext` رد | بدون پیشوند ماندن `gin_trgm_ops` و `%` (R-EXT) | یکپارچه‌ساز | انجام‌شده |
| 02:۱۳.۳ | هسته | `UNIQUE (tenant_id, company_id, id)` روی `core.branch`، policyهای `core.tenant`، رجیستری صدور company/branch | پذیرفته | قید با همان نام به پایه آمد (بررسی 10_core بی‌اثر می‌شود). policy و رجیستری مال هسته می‌مانند، چون به `tenant_membership` وابسته‌اند | یکپارچه‌ساز / هسته | انجام‌شده |
| 02:۱۳.۸ | هسته | نسخهٔ `TRUNCATE` نگهبان؛ بدون `ENABLE ALWAYS` | پذیرفته | R-APPEND: `core.make_append_only`. 99 روی ۸۰ جدول `trg_no_truncate` گذاشت. در حالت replica عبور می‌کند (آزموده شد) | یکپارچه‌ساز | انجام‌شده |
| 02:۱۳.۹ | هسته | GRANT ستونی `UPDATE` روی `core.tenant` | پذیرفته | وضعیت و نوع استقرار را پنل مالک تعیین می‌کند | یکپارچه‌ساز | انجام‌شده |
| 03:C-L06 | دفتر کل | ساخت `hk_ledger_definer` در پایه | پذیرفته | R-ROLE. ورود به allowlist ← جدول معماری | یکپارچه‌ساز | انجام‌شده |
| 03:C-L10 | دفتر کل | ردیف ریال جدید در `ref.currency` | به تعویق | کد ISO 4217 هنوز قطعی نیست. ضریب فقط در پارامتر `currency.redenomination.factor` است (CR-CMP-15) | یکپارچه‌ساز | باز (پس از اعلام کد) |
| 04:CR-09 | دادهٔ پایه | انتقال نگهبان `HK_ENCODING` به پایه | پذیرفته | R-DB | یکپارچه‌ساز | انجام‌شده |
| 04:CR-11 | دادهٔ پایه | نقش `hk_migrator` | پذیرفته | R-ROLE | یکپارچه‌ساز | انجام‌شده |
| 05:CR-C03 | تجارت | ساخت `hk_inventory_definer` و همهٔ نقش‌های definer در پایه | پذیرفته | migration ماژول به `CREATEROLE` نیاز ندارد | یکپارچه‌ساز | انجام‌شده |
| 07:CR-CMP-01 | انطباق | نقش `hk_migrator` | پذیرفته | R-ROLE | یکپارچه‌ساز | انجام‌شده |
| 08:CR-MG19 | مهاجرت | نقش `hk_migrator` | پذیرفته | R-ROLE | یکپارچه‌ساز | انجام‌شده |
| 08:CR-MG14 | مهاجرت | `core.company.kind IN ('live','rehearsal')` | پذیرفته (تصمیم مالک D3-3) | D3-3: شرکت آزمایشی رایگان است، در سقف پلن و صورتحساب نمی‌آید، پس از مدت نگهداری (تنظیم پلتفرم) خودکار پاک می‌شود و هرگز به مؤدیان یا دفاتر الکترونیکی نمی‌رود. ستون `kind` (پیش‌فرض `live`) و تریگر `trg_company_kind` (نوع پس از ساخت تغییر نمی‌کند، `HK_TENANT_COMPANY_KIND`) در پایه است؛ آزمون `A9.company_kind_fixed_at_creation`. رعایت ستون با بخش‌ها: شمارش `core.companies` بی شرکت آزمایشی (۰۲)، کار تمرینی فقط روی شرکت آزمایشی و کار واقعی فقط روی شرکت زنده (۰۸)، منع ارسال مؤدیان و صدور دفاتر (۰۷ و ۰۳)، صورتحساب و پاک‌سازی خودکار (۰۹ و ۰۲) | یکپارچه‌ساز + ۰۲ + ۰۳ + ۰۷ + ۰۸ + ۰۹ | انجام‌شده (پایه و بخش‌ها؛ آشتی نهایی rc1: سقف هسته T30، کار تمرینی ⇔ شرکت آزمایشی و پاک‌سازی خودکار ۰۸ T35، منع مؤدیان ۰۷ INV-TAX-29، منع دفاتر ۰۳ `HK_LEDGER_EXPORT_REHEARSAL`، صورتحساب و تنظیم نگهداری ۰۹، دستیار ۱۰) |
| 10:C-AS-16 | دستیار | اسکیمای `assistant` و `USAGE` در پایه | پذیرفته | یک اسکیما برای هر ماژول، در یک جا | یکپارچه‌ساز | انجام‌شده |
| 04:CR-02 | دادهٔ پایه | فایل `05_ref.sql` یا مالکیت رسمی | پذیرفته (مالکیت رسمی)؛ یک‌جاسازی به تعویق | R-REF | ۰۴ | انجام‌شده (قاعده) |
| 06:CR-T11 | خزانه | انتقال `ref.sayad_credit_status` و `ref.psp` به فایل `ref` | به تعویق | R-REF: مالکیت با ۰۶ می‌ماند | ۰۶ | انجام‌شده (قاعده) |
| 07:CR-CMP-02 | انطباق | افزودن `ref.sstid_vat_rate` و `ref.ssi_job_code` به فهرست رسمی و `reference_snapshot` | پذیرفته | R-REF. سازوکار snapshot در بخش ۰۹ و ۰۷ | ۰۷ / ۰۹ | انجام‌شده (کلیدهای `ref.sstid_vat_rate.snapshot` و `ref.ssi_job_code.snapshot` در `50_compliance.sql`؛ راستی‌آزمایی ویراستار نهایی) |
| RV-ARCH-07 | معماری | (۱) `core.enable_tenant_rls()` تریگر سطح دستور `trg_tenant_write_fence` را هم بگذارد وقتی `core.tenant_write_fence()` هست؛ (۲) `core.tenant.status_since`؛ (۳) `plan_cache_mode=force_custom_plan` برای `hk_app` و `hk_reports` (RV-X4-07)؛ (۴) نقش `hk_stats_reader` | پذیرفته | (۱) معاف فقط `core.tenant_desired_state` و `core.tenant_entitlement`؛ idempotent؛ (۲) تریگر `trg_status_since` آن را ساختاری می‌کند (R-GRANT)؛ (۴) `NOLOGIN NOBYPASSRLS`، عضو `pg_read_all_stats`، بی GRANT جدولی. آزمون‌ها: `A9.enable_tenant_rls_installs_write_fence`، `A9.write_fence_on_every_tenant_table` (پس از ساخت حصار در 10)، `A9.tenant_status_since_*`، `A3.runtime_role_settings`، `A3.stats_reader_reads_stats_only`. خود حصار و تخلیه مال ۰۲ است | یکپارچه‌ساز / ۰۲ | انجام‌شده (پایه و ۰۲: `tenant_write_fence`، `tenant_write_drain`، ۱۷ ردیف فهرست مجاز با آینهٔ `deploy/ci/read-only-allowlist.toml` و آزمون A9) |
| RV-ARCH-21 / 09:CR-PLT-17 | معماری، پلتفرم | CHECK `tenant_slug_not_reserved` روی `core.tenant.slug`، آینهٔ `platform.tenant` | پذیرفته | میزبان‌های پلتفرم (billing.، activate.، partner.، …) هرگز slug مستأجر نمی‌شوند، حتی در On-prem. آزمون `A9.tenant_slug_reserved_mirror` فهرست 70_platform.sql را از متن فایل می‌خواند و با CHECK پایه برابر می‌سنجد؛ `A9.tenant_slug_reserved_rejected` هر برچسب را می‌آزماید | یکپارچه‌ساز | انجام‌شده |

## ۲. قرارداد مشترک (همهٔ بخش‌ها)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 02:۱۳.۴ | هسته | جدول‌های سطح کاربر بدون `tenant_id` | پذیرفته | R-USER | ۰۲ | انجام‌شده |
| 02:۱۳.۵ | هسته | `ref` فقط دادهٔ بیرونی؛ کاتالوگ‌ها در اسکیمای ماژول | پذیرفته | R-REF | همه | انجام‌شده |
| 02:۱۳.۶ | هسته | `hk_readonly` بدون ستون‌های راز | پذیرفته | R-GRANT | همه | انجام‌شده (۰۲، ۰۷)؛ دیگر بخش‌ها هنگام افزودن راز |
| 07:CR-CMP-07 | انطباق | همان: GRANT ستونی عمومی | پذیرفته | R-GRANT | همه | انجام‌شده |
| 02:۱۳.۷ | هسته | FK کنشگر به `tenant_membership` | پذیرفته | R-ACTOR | همه | انجام‌شده |
| 03:C-L08 | دفتر کل | همان، قرارداد مشترک شود | پذیرفته | R-ACTOR | همه | انجام‌شده |
| 03:C-L18 | دفتر کل | 99 پیش از داده؛ fixture با عضویت | پذیرفته | R-ACTOR و R-ORDER. هارنس 99 را پیش از هر آزمون یکپارچه اجرا می‌کند | یکپارچه‌ساز / همه | انجام‌شده |
| 08:CR-MG21 | مهاجرت | همان | پذیرفته | R-ACTOR | همه | انجام‌شده |
| 02:۱۳.۱۰ | هسته | ۴۰۹ به‌جای ۴۲۲؛ کلید اجباری روی تأیید و شماره | ۴۰۹ رد (R-IDEM: ۴۲۲)؛ اجباری بودن پذیرفته | هم‌راستا با 01 و پیش‌نویس IETF | ۰۲ / ۰۹ | انجام‌شده (۰۲ §۵.۱۷، INV-IDEM-02؛ ۰۹ §۵-۲۰/§۶، RV-IT-08) |
| 02:۱۳.۱۱ | هسته | `details` ممیزی متن canonical | پذیرفته | hash مستقل از قالب jsonb | ۰۲ | انجام‌شده |
| 02:۱۳.۱۲ | هسته | جلالی فقط در Python و TS | پذیرفته؛ `core.jalali_ym` به تعویق | منطق تقویم فقط یک مالک دارد | ۰۲ | انجام‌شده |
| 02:۱۳.۱۳ | هسته | کلید `fy:<uuid>` بدون FK | پذیرفته | جلوگیری از چرخه. سال مالی دارای سند حذف‌شدنی نیست | ۰۳ | انجام‌شده |
| 02:۱۳.۱۴ | هسته | fan-out با تریگر | پذیرفته | R-OUTBOX. «رویداد بدون تحویل» در پایگاه داده ناممکن است | ۰۱ (متن) | انجام‌شده (۰۱ INV-OPS-01، RV-IT-06) |
| 02:۱۳.۱۵ | هسته | مجوز ۳ تا ۴ بخشی؛ نوع رویداد دقیقاً ۳ بخشی (`<module>.<aggregate>.<verb_past>`) | پذیرفته | CHECKهای 10_core (`core.permission`، `outbox_event`، `event_subscription`) همین را اجبار می‌کنند (RV-CORE-21). متن پیشین «نوع رویداد ۳ تا ۵ بخشی» نادرست بود؛ رویدادهای چهاربخشی ۰۹ سه‌بخشی شدند (`core.support_access.*`، `core.support_ticket.opened`) | همه | انجام‌شده |
| RV-ARCH-13 | بازبینی | R-IDEM «کلید نیست ← ۴۰۰» را به ۰۱ نسبت می‌داد، ولی ۰۱ و همهٔ بخش‌ها `428` دارند | پذیرفته | R-IDEM اصلاح شد: نبود کلید `428 core.idempotency.key_required`؛ کلید بدشکل `400 core.idempotency.key_invalid` | یکپارچه‌ساز / ۰۲ | انجام‌شده (قاعده و ۰۲ §۵.۱۷) |
| RV-X1-14 | بازبینی | همان RV-ARCH-13 | تکراری | — | — | انجام‌شده (RV-ARCH-13) |
| RV-X1-16 | بازبینی | R-ERR «۳ یا ۴ بخش، پیشوند ماژول» را می‌گفت ولی خودش `assistant.write_forbidden` (۲ بخش) را اجباری می‌کرد؛ سه املا برای ردهٔ ۵۰۰؛ پیشوند `commerce` | پذیرفته | R-ERR بندهای ۱ تا ۶: regex `{2,3}`، پیشوند = ماژول تعریف‌کننده، کاتالوگ عمومی `core.*`، ردهٔ ۵۰۰ فقط `<module>.internal.<reason>`، `assistant.principal.write_forbidden`، lint `hk lint errors`. جدول نام‌های ناسازگار در R-ERR | ۰۱ / ۰۲ / ۰۳ / ۰۴ / ۰۵ / ۰۶ / ۰۷ / ۱۰ | انجام‌شده (قاعده)؛ باز (متن بخش‌ها) |
| 03:C-L01 | دفتر کل | `PRIMARY KEY (tenant_id, id)` برای جدول‌های پرحجم | پذیرفته | R-PK. پیش از تولید اعمال شود | ۰۳ | باز |
| 03:C-L02 | دفتر کل | واژه‌نامهٔ posted، permanent و cancelled | پذیرفته | R-GLOSSARY | همه | انجام‌شده |
| 03:C-L05 | دفتر کل | یک تراکنش، یک مستأجر | پذیرفته | R-TX | ۰۱ / ۰۲ (UoW) | باز (UoW) |
| 03:C-L19 | دفتر کل | آزمون دقیق کد و پیام + جهش در CI | پذیرفته | R-QUALITY. گام `mutation` در `run_all.sh` (جهش نگهبان؛ core، ledger، treasury_pos و commerce پیش‌فرض، هر بخش با `mutation:<بخش>`) | ۰۱ (CI) / همه | انجام‌شده (هارنس)؛ باز (کار CI در ۰۱ و افزودن بخش‌های دیگر) |
| 09:CR-PLT-14 | پلتفرم | جهش موازی و جهش CHECK | پذیرفته | R-QUALITY. جهش موازی در هارنس هست (`MUTATION_JOBS`)؛ جهش CHECK هنوز نه | ۰۱ (CI) | باز (جهش CHECK) |
| 03:C-L11 | دفتر کل | خانهٔ «دادهٔ استاندارد» | پذیرفته | R-STDDATA | ۰۹ / ۰۵ / ۰۳ | باز |
| 09:CR-PLT-13 | پلتفرم | همان | پذیرفته | R-STDDATA | ۰۹ | باز |
| 04:CR-10 | دادهٔ پایه | رجیستری GUC | پذیرفته | R-GUC. رجیستری در ۰۲ §۵.۱۸ هست؛ `hk.parties_merge` باید از آن حذف و `hk.tenant_write_scope` و `app.worker_id` (01 §۴-۵-ج) افزوده شوند (04:CR-13) | ۰۲ | انجام‌شده (۰۲ §۵.۱۸ و R-GUC) |
| 06:CR-T12 | خزانه | `freeze_columns` (بدون ستون مولد) به `core` | پذیرفته | کمک‌تابع عمومی مانند `forbid_mutation`. به `core.raise_hk` وابسته است، پس مال 10_core است | ۰۲ | انجام‌شده (۰۲ §۱۳) |
| 08:CR-MG16 | مهاجرت | اصطلاحات HIF و `migration.job` | پذیرفته | R-GLOSSARY. متن ۰۵ «run_id» ← `job_id` | ۰۵ | باز |
| 08:CR-MG17 | مهاجرت | rollback فقط جبرانی | پذیرفته | تغییرناپذیری سند ثبت‌شده | همه | انجام‌شده |
| 09:CR-PLT-01 | پلتفرم | قاعدهٔ RLS مستأجری فقط برای صفحهٔ داده | پذیرفته | R-CP | ۰۹ | انجام‌شده |
| 09:CR-PLT-02 | پلتفرم | پول صفحهٔ کنترل `numeric(24,0)` IRR | پذیرفته | R-CP | ۰۹ | انجام‌شده |
| 09:CR-PLT-16 | پلتفرم | تکرار عمدی کمک‌تابع‌ها | پذیرفته | پایه روی پایگاه کنترل اجرا نمی‌شود. آزمون برابری لازم است | ۰۹ | باز (آزمون برابری) |
| 10:C-AS-13 | دستیار | «تنها فراخوانی بیرونی» و حصار آن | پذیرفته | R-AI | ۰۱ / ۱۰ | انجام‌شده (قاعده) |
| 10:C-AS-15 | دستیار | چند UoW در مسیر stream دستیار | پذیرفته (محدود به همین مسیر) | R-TX | ۰۱ / ۰۲ | انجام‌شده (۰۱ D-33: «هماهنگ‌کننده چند UoW کوتاه پشت سر هم») |
| 10:C-AS-17 | دستیار | برخورد `INV-SEC-05` | پذیرفته | R-INV | ۰۶ / ۱۰ | انجام‌شده (RV-IT-09، RV-IT-10) |
| 10:C-AS-11 | دستیار | نام واحد نگهبان دستیار | پذیرفته؛ نام کد با RV-X1-16 سه‌بخشی شد | R-ERR بند ۵: وابستگی `forbid_assistant_actor` و کد `assistant.principal.write_forbidden`؛ `assistant.write_forbidden` و `ledger.journal.assistant_cannot_post` فقط `alias_of` | ۰۳ / ۰۵ / ۰۶ / ۱۰ | انجام‌شده (R-ERR بند ۵؛ ۰۱، ۰۳، ۱۰؛ `HK_CORE_ACTOR_VIA` هم همان ۴۰۳ + هشدار، ۰۲ §۶) |
| 07:CR-CMP-09 | انطباق | محدودیت فنی API بیرونی = پارامتر قواعد با سقف عقلانی DB | پذیرفته | سازمان‌ها بی‌اعلام تغییر می‌دهند | همه | انجام‌شده (۰۷) |
| 01:C-06 | معماری | نسخهٔ پین‌شده «کف» است؛ وصلهٔ امنیتی اجباری | پذیرفته | PostgreSQL 18.7 و PgBouncer 1.26.2 | ۰۱ | انجام‌شده |
| 01:C-07 | معماری | همهٔ فایل‌های امضاشده HKSB v1 | پذیرفته | یک راستی‌آزما | ۰۱ / ۰۷ / ۰۸ / ۰۹ | انجام‌شده (قاعده) |
| 01:C-08 | معماری | درون‌ریزی با تریگرهای روشن | رد برای مسیر درون‌ریزی؛ اصل «بی‌سند تازه، برابری کنترل» پذیرفته | R-IMPORT | ۰۲ / همه | باز (قلاب‌ها) |
| 03:C-L04 | دفتر کل | replica + قلاب راستی‌آزمایی | پذیرفته | R-IMPORT. `GRANT SET ON PARAMETER session_replication_role TO hk_migrator` در پایه است | ۰۲ / همه | انجام‌شده (نقش)؛ باز (قلاب‌ها) |
| 03:C-L12 | دفتر کل | نوع `Rate` و `Qty` در JSON | پذیرفته | هم‌تراز با دامنه‌های `core.rate` و `core.qty` | ۰۱ (kernel) | باز |

## ۳. معماری (`01-architecture.md`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 01:C-09 | معماری | رد `hk_platform BYPASSRLS` | پذیرفته | D-06. پلتفرم فقط از uplink و پشتیبانی با رضایت می‌بیند | ۰۹ | انجام‌شده |
| 01:C-10 | معماری | `integrations` بی‌حالت و بی‌اسکیما | پذیرفته | — | همه | انجام‌شده |
| 01:C-11 | معماری | کد ONE CAFE بی‌اصلاح قابل استفاده نیست | پذیرفته | کنتراست، پول float، RPC و ARIA. اصلاحات ۵-۲۳-۱۱ الزامی‌اند | ۰۱ (FE) | انجام‌شده (فاز ۰؛ `packages/ui`، ADR 0007) |
| 01:C-12 | معماری | build دوم POS برای Chromium 88 | پذیرفته | Tailwind 4 به Chrome 111+ نیاز دارد | ۰۱ / ۰۶ | انجام‌شده (فاز ۰؛ ADR 0005)؛ دستگاه واقعی منتظر OQ-ARCH-01 |
| 01:C-13 | معماری | pub/sub Valkey برای SSE «گذرا» است | پذیرفته | هیچ تحویل پایداری به آن وابسته نیست. outbox منبع است | ۰۱ | انجام‌شده |
| 01:C-14 | معماری | `core.alembic_version` | پذیرفته | بدون `tenant_id`؛ آزمون یکپارچه A1 آن را با دلیل می‌پذیرد | ۰۱ / ۰۲ | انجام‌شده (فاز ۰؛ ADR 0003) |
| 01:C-15 | معماری | `edge` در `core.tenant.deployment` لازم نیست | پذیرفته | لبه ویژگی نصب است: `core.deployment_info.profile` | ۰۲ | انجام‌شده |
| 01:C-16 | معماری | ساخت جدول‌های قرارداد §۴ در هسته | پذیرفته | 10_core ابرمجموعه را ساخته است (02:۱۳.۱۶) | ۰۲ | انجام‌شده |
| 01:C-17 | معماری | psycopg 3 و صف PostgreSQL | پذیرفته | — | همه | انجام‌شده |
| 01:C-18 | معماری | `SECURITY DEFINER` فقط با allowlist و پنج شرط | پذیرفته | `security_lint` شرط‌ها را می‌سنجد | ۰۱ | انجام‌شده |
| 03:C-L06 | دفتر کل | سه تابع definer ledger در allowlist (و `fiscal_period_history`، 03 D-L24؛ RV-LEDGER-24) | پذیرفته | پنج شرط را دارند (lint صفر) | ۰۱ | انجام‌شده (فهرست v1 در 01 D-32، فایل `deploy/ci/secdef-allowlist.toml` و آزمون A5.secdef_allowlist_file_mirrors) |
| 05:CR-C04 | تجارت | ده تابع definer موجودی در allowlist | پذیرفته با بازبینی | یک الگوریتم برای ثبت و بازپخش؛ `hk_app` به مشتق‌ها دسترسی نوشتن ندارد. lint صفر | ۰۱ | انجام‌شده (01 D-32 و A5)؛ باز (فایل toml) |
| RV-ARCH-10 / RV-X4-03 | معماری، هسته | A5 با فهرست v1 در 01 D-32 هم‌خوان شود (توابع definer تازهٔ core: `apply_desired_state`، `provision_tenant`، `member_invite`، `device_revoke_sessions`، `number_*`، `audit_checkpoint_create`؛ و `tenant_write_fence`/`tenant_write_drain` آینده) | پذیرفته | A5.secdef_only_allowlisted سبز است. A5.secdef_d32_conditions شرط ۴ D-32 را صریح می‌سنجد: شش تابع `core.number_*` خودشان `tenant_id` را با `core.current_tenant_id()` مقایسه نمی‌کنند و فقط به RLS تکیه دارند، در حالی که مالکشان `hk_core_definer` روی جدول‌های دیگر policy «`definer_read USING (true)`» دارد | ۰۲ | انجام‌شده (فهرست و شرط ۴ D-32 در `number_*`؛ A5 سبز) |
| 06:CR-T21 / RV-TP-10 | خزانه | FK `treasury.petty_cash_claim_line (tenant_id, tax_purchase_entry_id) → tax.purchase_entry (tenant_id, id)` در 99 | پذیرفته؛ یال `treasury → tax` به `depends_on` افزوده شد | R-XFK بند ۵: یال هم‌لایه است ولی کد treasury واقعاً `TaxRegisterService.record_purchase` را صدا می‌زند؛ پس وابستگی اعلام‌شده است، نه استثنای برچسب‌دار. چرخه ندارد. آزمون `C8.petty cash claim line …` | یکپارچه‌ساز / ۰۱ | انجام‌شده (پایه، 99 و ۰۱ §۵-۱/§۵-۲/import-linter؛ FK در آشتی نهایی سه‌ستونی شد، 07:CR-CMP-28) |
| RV-X3-06 | معماری | بخش ۱۱ گزارش و داشبورد (`11-reports.md`، `55_reports.sql`، آزمون) طبق 01 §۵-۲۶ / D-35 | پذیرفته | R-ORDER: پس از 50؛ هارنس با آمدن فایل زنجیره را می‌افزاید | مالک تعیین‌نشده | مالک تعیین شد: مالک بخش ۰۳ (۰۱ §۱۳)؛ باز (نوشتن پیش از انجماد v1؛ هارنس خودکار) |
| 04:CR-01 | دادهٔ پایه | `catalog.depends_on += parties` | پذیرفته | سه ارجاع ذاتی؛ چرخه ندارد. در `core.module_registry()` (پایه) اعمال شد و lint DAG پایگاه داده آن را می‌پذیرد | ۰۱ | انجام‌شده (پایه)؛ باز (جدول ۰۱ §۵-۱، نمودار ۵-۲ و import-linter) |
| 05:CR-C02 | تجارت | ماژول کدی `packs` و مجوزهای `packs.pack.*` | پذیرفته | بسته داده می‌ماند و `packs` فقط نصب‌کننده است. مجوزها هنوز در `core.permission` نیستند | ۰۱ / ۰۵ | انجام‌شده (مجوزهای `packs.pack.*` در `core.permission`، 30_commerce) |
| 05:CR-C07 | تجارت | FK `core.role_assignment_scope → inventory.warehouse` فقط در 99 | پذیرفته | R-XFK بند ۵ (برچسب `HK_DAG_EXCEPTION`) | یکپارچه‌ساز | انجام‌شده |
| 07:CR-CMP-08 | انطباق | استثنای DAG `rules.param_override → payroll.workshop`؛ جهت فشاری sales ← tax | پذیرفته | R-XFK بند ۵. FK `tax.invoice → sales.invoice` هم برچسب گرفت | یکپارچه‌ساز / ۰۱ | انجام‌شده (99)؛ باز (متن INV-ARCH-09) |
| RV-ARCH-08 | بازبینی | lint DAG پایگاه داده فقط شمارهٔ لایه را می‌سنجید و یال هم‌لایه، چرخه و یال رو به پایینِ اعلام‌نشده را رد نمی‌کرد | پذیرفته | R-XFK بند ۵: `core.module_registry()` و `core.xfk_dag_violations()` در پایه؛ خودآزمایی 99 و پنج بررسی `A2.*` آزمون یکپارچه. متن ۰۱ (§۵-۲ بند ۳، INV-ARCH-09، §۱۲ بند ۱) باید بگوید «در `depends_on`»، نه «لایهٔ پایین‌تر»، و `test_cross_schema_fks_follow_dag` باید `core.module_registry()` را با `ModuleSpec` برابر بداند | یکپارچه‌ساز / ۰۱ | انجام‌شده (SQL و آزمون)؛ باز (متن ۰۱) |
| 08:CR-MG06 | مهاجرت | لنگر اعتماد «کلید نشست» برای HIF در HKSB | پذیرفته | HIF روی ماشین مشتری ساخته می‌شود | ۰۱ | باز |
| 08:CR-MG07 | مهاجرت | کمینهٔ ویندوز ۱۰ یا Server 2016 برای عامل؛ `python-tds` (MIT)؛ CI ویندوز | پذیرفته (تصمیم مالک D3-1) | D3-1: کمینه Windows 10 و Windows Server 2016؛ روی ماشین قدیمی‌تر مشتری فایل پشتیبان را خودش در وب بارگذاری می‌کند. هدف build عامل و ماتریس CI ویندوز همین است | ۰۱ / ۰۸ | انجام‌شده (۰۱ D3-1 و CI ویندوز، ۰۸ D-MG06/D-MG08، پروفایل `migration-sandbox` ۰۱ §۵-۱۲-۲) |
| 09:CR-PLT-03 | پلتفرم | HKSB نوع `state` با امضاکنندهٔ نصب | پذیرفته | زنجیرهٔ ریشه ← لایسنس ← `install_pubkey` | ۰۱ | باز |
| 09:CR-PLT-11 | پلتفرم | ابرمجموعهٔ قرارداد §۴-۸ | پذیرفته | اطلاعی | ۰۱ | انجام‌شده |
| 09:CR-PLT-12 | پلتفرم | مبدأهای `billing.` و `activate.` | پذیرفته | callback درگاه و فعال‌سازی On-prem به مبدأ عمومی نیاز دارند | ۰۱ | باز |
| 09:CR-PLT-15 | پلتفرم | صفحهٔ کنترل به Valkey نیاز ندارد | پذیرفته | اطلاعی | — | انجام‌شده |
| 10:C-AS-05 | دستیار | `assistant` در L8، `integrations.llm`، نقش فرایند `assistant`، `KeyPurpose.LLM_API_KEY`، stream روی POST، `contracts.ports.llm` | پذیرفته | R-AI. ردیف L8 با وابستگی به L0 تا L7 در `core.module_registry()` (پایه) آمده است | ۰۱ | باز (متن ۰۱) |
| 10:C-AS-06 | دستیار | به‌روزرسانی فرض‌های پیش از پاسخ Q-F در ۰۱ | پذیرفته | API قابل تنظیم و ابزار درون‌فرایند | ۰۱ | انجام‌شده (۰۱ §۱۰ و ردیف Q-F در §۱۱؛ راستی‌آزمایی ویراستار نهایی) |
| 02:۱۳.۱۶ | هسته | هم‌راستایی با ۰۱ (ابرمجموعه، `lock_token`، `job_claim`، PIN برای هر عضویت) | پذیرفته | امنیت PIN برابر است و مدیریتش ساده‌تر. ۰۱ متن PIN و claim را به‌روز کند | ۰۱ | باز |
| 07:CR-CMP-10 | انطباق | `hk migrate` در هر ارتقا `deployment_info.app_version` را به‌روز کند و `rules.golden.rerun` را صف کند | پذیرفته | دروازهٔ طلایی به آن تکیه دارد | ۰۱ / ۰۲ | باز |

## ۴. هسته (`02-core-platform.md`، `10_core.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 03:C-L03 | دفتر کل | رزرو `doc_type='ledger.journal.permanent'` | پذیرفته | شمارهٔ دائم بی‌فاصله و به ترتیب تاریخ با موتور core بیان‌پذیر نیست | ۰۲ | انجام‌شده (۰۲ §۱۳) |
| 03:C-L13 | دفتر کل | `project` در `scope_dimensions` | پذیرفته | — | ۰۲ | انجام‌شده (`scope_dimensions` و `role_assignment_scope.project_id`) |
| 03:C-L16 | دفتر کل | بازهٔ رزرو سمت سرور برای هر worker | پذیرفته برای v2 | فعلاً POS سند تجمیعی و مهاجرت اندازهٔ تکه | ۰۲ | به تعویق (v2) |
| 03:C-L17 | دفتر کل | تشخیص principal دستیار و سقف مجوز | پذیرفته | R-AI-PRINCIPAL | ۰۲ | انجام‌شده (`actor_kind='assistant'`) |
| 10:C-AS-01 | دستیار | `Principal.delegation`، `actor_kind='assistant'`، حذف قالب `ai_assistant` | پذیرفته | R-AI-PRINCIPAL | ۰۲ | انجام‌شده |
| 07:CR-CMP-18 | انطباق | مجوزهای critical و sensitive انطباق بیرون از سقف دستیار | پذیرفته | R-AI-PRINCIPAL | ۰۲ / ۱۰ | انجام‌شده (۰۲) |
| 10:C-AS-02 | دستیار | `core.forbid_actor_via()` و تریگر `"0_actor_via_guard"` روی جدول‌های ثبت قطعی | پذیرفته | دفاع لایهٔ دوم پس از `READ ONLY` حالت مدل. تابع در 10_core؛ هر ماژول تریگر جدول‌های خودش را می‌گذارد | ۰۲، سپس ۰۳/۰۵/۰۶/۰۷ | انجام‌شده (۰۲ تابع و کمک‌تابع؛ نصب در ۰۳/۰۵/۰۶/۰۷؛ 80 T21) |
| 10:C-AS-03 | دستیار | GUC `app.impersonation_session_id` | پذیرفته | R-GUC | ۰۲ | انجام‌شده (رجیستری ۰۲ §۵.۱۸) |
| 10:C-AS-04 | دستیار | فهرست اسکیمای `security_lint` از کاتالوگ | پذیرفته | `core.data_plane_schemas()`. آزمون یکپارچه دیگر متن lint را grep نمی‌کند: `A7.security_lint_covers_unknown_schema` جدول بی‌RLS در اسکیمای تازه می‌سازد و گزارش آن را می‌خواهد (همتای T20 در 10_core_test) | ۰۲ | انجام‌شده (RV-IT-05) |
| 10:C-AS-18 | دستیار | نگهداری `assistant_conversation` با مبنای `created_at`؛ job نگهداری بدون `app.user_id` | پذیرفته | — | ۰۲ | انجام‌شده (کلاس نگهداری؛ ۰۲ §۱۳) |
| 05:CR-C07 | تجارت | `core.number_issued` قرارداد خواندن منتشرشده | پذیرفته | تریگرهای deferred ۰۵ و ۰۷ آن را می‌خوانند | ۰۲ | انجام‌شده (امضاها بی‌تغییر؛ `number_void_range` و `number_gap_ranges` افزوده) |
| 05:CR-C12 | تجارت | `import_hook` هر ماژول پس از COPY | پذیرفته | R-IMPORT | ۰۲ | انجام‌شده (قرارداد `ImportHook` و `core.import_verify`) |
| 07:CR-CMP-06 | انطباق | `doc_type='tax.moadian_serial'`؛ `number_record_external`، `number_void` و `number_issued` قرارداد بمانند | پذیرفته | — | ۰۲ | انجام‌شده |
| 07:CR-CMP-17 | انطباق | کلید `retention.accounting_records.years` در ۰۷ | پذیرفته | اطمینان پایین، تا پاسخ Q-CMP-13 | ۰۷ | انجام‌شده |
| 07:CR-CMP-20 | انطباق | بررسی‌های درون‌ریزی `.hkx` (بستهٔ قواعد، مهر دوبارهٔ کلید، کنترل دارایی) | پذیرفته | R-IMPORT | ۰۲ | انجام‌شده (`core.import_verify`) |
| 08:CR-MG04 | مهاجرت | پیشوند `t/<tenant>/migration/` در پاک‌سازی و صدور؛ GUC `hk.migration_purge` | پذیرفته | سقف ۱ گیگابایتی پیوست برای بکاپ کافی نیست | ۰۲ | انجام‌شده |
| 08:CR-MG05 | مهاجرت | رد صدور `.hkx` هنگام `committing` یا `rolling_back` | پذیرفته با سازوکار عمومی | core نمی‌تواند migration را بخواند (DAG). core رجیستری «مانع صدور» می‌سازد و migration در آن ثبت می‌کند | ۰۲ / ۰۸ | انجام‌شده (`core.export_blocker`، `HK_EXPORT_BLOCKED`) |
| 08:CR-MG08 | مهاجرت | `cell_cap` اختیاری روی `core.job_queue` | پذیرفته (v1.1) | تا آن زمان پیکربندی worker | ۰۲ | به تعویق |
| 06:CR-T03 | خزانه | `'edge'` در `core.device.kind` | پذیرفته برای v2 | تا آن زمان کلید خود `pos.edge_node` | ۰۲ | به تعویق (v2) |
| 06:CR-T05 | خزانه | بُعد دامنهٔ `bank_account` | پذیرفته برای v1.1 | تا آن زمان دامنهٔ شرکت و شعبه | ۰۲ | به تعویق (v1.1) |
| 09:CR-PLT-04 | پلتفرم | مجوز `core.billing.manage` و assertion پرتال صورتحساب | پذیرفته | — | ۰۲ | انجام‌شده (کاتالوگ) |
| 09:CR-PLT-05 | پلتفرم | رویدادهای uplink | پذیرفته | ۰۹ اکنون همان نام‌های تولیدکننده را مصرف می‌کند که 10_core برای `uplink` مشترک کرده است: `core.support_access.*`، `core.impersonation.*`، `core.support_ticket.opened` (RV-X1-05، RV-CORE-21). آزمون `C8.every event subscription listens to a published event` همهٔ اشتراک‌ها را با جدول رویدادهای منتشرشدهٔ اسناد می‌سنجد | ۰۲ / ۰۹ | انجام‌شده |
| 09:CR-PLT-06 | پلتفرم | توقف پیامک خط پلتفرم در سقف اعتبار (OTP و امنیتی معاف) | پذیرفته (تصمیم مالک D3-5) | D3-5: با تمام شدن اعتبار پیش‌خرید، پیامک‌های عادی (غیرامنیتی) خط پلتفرم متوقف می‌شوند و پیش از تمام شدن هشدار داده می‌شود؛ پیامک‌های امنیتی (OTP و هشدار ورود) همیشه ارسال می‌شوند. دستهٔ اعلان `core.security` در ۰۲ معاف است | ۰۹ (سقف و هشدار) / ۰۲ (معافیت دستهٔ امنیتی) | انجام‌شده (۰۲ §۵.۱۳ و §۵.۲۱ بند ۵، ۰۹ `v_sms_credit_status` و `meter.sms_security_parts`) |
| 02:۱۳.۱–۱۶ | هسته | (بندهای دیگر) | — | در جدول‌های ۱ و ۲ | — | — |
| RV-IT-15 | یکپارچه‌ساز | حذف `CREATE ROLE hk_dispatcher LOGIN PASSWORD 'hk_dispatcher'` و بلوک‌های نقش از 10_core | پذیرفته | R-ROLE | ۰۲ | انجام‌شده (هیچ `CREATE ROLE` در فایل‌های ماژول نیست) |

## ۵. دفتر کل (`03-ledger.md`، `20_ledger.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 03:C-L07 | دفتر کل | ترتیب فایل‌ها مطابق DAG؛ `name_search` مولد | ۱۰ پیش‌نیاز: پذیرفته؛ تغییر نام فایل: به تعویق | R-ORDER | ۰۳ | انجام‌شده (10 پیش‌نیاز اجباری 20 و 25 با `HK_PREREQ`؛ ۲۰ FK ledger → core در 20؛ آزمون T31)؛ تغییر نام فایل به تعویق |
| 03:C-L09 | دفتر کل | نگهبان تغییر `core.company.base_currency` | پذیرفته؛ مالک اجرا ledger | نگهبانی که سال مالی را می‌خواند مال ledger است (جهت DAG). تریگر روی `core.company` در 20_ledger، با گریز `hk.redenomination` | ۰۳ | باز (RV-IT-03) |
| 03:C-L14 | دفتر کل | `reversed` مشتق است | پذیرفته | D-L04 | — | انجام‌شده |
| 03:C-L15 | دفتر کل | اسکیمای تسعیر در v1، فعال‌سازی v2 | فعال‌سازی در v1 (تصمیم مالک D3-4) | D3-4: تسعیر ارز در نسخهٔ ۱ فعال است. کلیدهای `ledger.fx.*` در کدینگ پیش‌فرض نگاشت دارند (آزمون `C0.D3-7 …`) | ۰۳؛ ۰۶ (حساب‌های ارزی بانک و صندوق)؛ ۰۵/۰۶ (اقلام باز ارزی) | انجام‌شده (۰۳ D-L17 و T30، ۰۶ D-T38) |
| 04:CR-04 | دادهٔ پایه | `ensure_value` تنبل در همان تراکنش `ledger.post` | پذیرفته | فاکتور ثانیه‌ای پس از ساخت مشتری نباید شکست بخورد | ۰۳ | باز |
| 04:CR-05 | دادهٔ پایه | بُعد `party` به‌جای `employee` | پذیرفته | یک کارت برای هر شخص. 07:CR-CMP-03 هم موافق است. هنوز در `dimension_type_catalog` است | ۰۳ / ۰۷ | انجام‌شده (نوع `employee` از کاتالوگ حذف شد) |
| 05:CR-C06 | تجارت | مالک اقلام باز فقط treasury؛ اصلاح متن §۲ ۰۳ | پذیرفته | — | ۰۳ | باز (متن) |
| 05:CR-C11 | تجارت | `v_journal_line` منتشرشده؛ `opening_import` موجودی؛ هشدار coverage؛ `BalanceQuery.party_balance` | پذیرفته | — | ۰۳ | انجام‌شده (۰۳ §۱۳: ویو، `opening_import`، coverage، `party_balance`) |
| 05:CR-C13 | تجارت | ترتیب بستن سال ← تبدیل زیردفتر ← افتتاحیه | پذیرفته (v2) | حذف چهار صفر | ۰۳ | به تعویق (v2) |
| 06:CR-T02 | خزانه | حساب قالب و قاعدهٔ پیش‌فرض برای ده کلید ثبت | پذیرفته (و تصمیم مالک D3-7) | `ir.general` هر کلید کاتالوگ را بی‌شرط نگاشت می‌کند (`C0.default_chart_maps_every_posting_key`، `C0.D3-7 ir.general template covers every catalogued posting key`، RV-IT2-03) | ۰۳ | انجام‌شده |
| 06:CR-T07 | خزانه | کلید `sales.service_charge` | پذیرفته | ۰۵ کلید را ثبت کند و ۰۳ حساب قالب بدهد | ۰۵ / ۰۳ | انجام‌شده (کلید در `30_commerce.sql`، حساب `6105` قالب `ir.general` در `20_ledger.sql`؛ راستی‌آزمایی ویراستار نهایی) |
| 06:CR-T10 | خزانه | تغییر نام بُعد `pos_terminal` به `card_terminal` | پذیرفته | ابهام با بُعد دامنهٔ مجوز core. پیش از انجماد v1 | ۰۳ / ۰۶ | انجام‌شده (CR-T23: `card_terminal` در 20؛ T00 و T39) |
| 07:CR-CMP-03 | انطباق | `3205` و `4102` با بُعد `party`؛ ۱۸ کلید تازه در قالب | پذیرفته | همان CR-05 و CR-T02؛ کلیدهای حقوق (عیدی، سنوات، مرخصی) نگاشت دارند (`C0.D3-7 …`) | ۰۳ | انجام‌شده (نگاشت)؛ بُعد party طبق 04:CR-05 با ۰۳ |
| 07:CR-CMP-15 | انطباق | ضریب حذف صفر در قواعد | پذیرفته | — | ۰۷ | انجام‌شده |
| 07:CR-CMP-16 | انطباق | `ledger.eledger_export` قالب را نگه دارد | پذیرفته | ستون‌های `format_rule_key` و `format_version` موجودند | ۰۳ | انجام‌شده |
| 08:CR-MG03 | مهاجرت | ثبت `opening_import` و `history_import` مهاجرت روی حساب کنترل؛ `reset_opening`؛ `source_doc_type`ها | پذیرفته | — | ۰۳ | باز |
| 08:CR-MG18 | مهاجرت | مهاجرت تجمیع نمی‌کند | پذیرفته | با C-L16 تعارضی ندارد | — | انجام‌شده |
| 03:(مشاهده) | دفتر کل | ۳۹ یافتهٔ lint در `catalog` و `parties` | — | جدول ۶، RV-IT-01 | ۰۴ | انجام‌شده (lint صفر) |
| RV-IT-16 | یکپارچه‌ساز | T00 آزمون ledger «۹ نوع بُعد» را سخت‌کد کرده است | پذیرفته | روی پایگاه یکپارچه ۱۰ نوع است (`payment_gateway` از ۰۶) | ۰۳ | انجام‌شده (T00 «provision = catalog» قابل حمل؛ فهرست ۹ کد شناختهٔ ledger با `card_terminal`) |
| RV-LEDGER-13 | دفتر کل | C5/C6 فقط ردیف‌های `problem='difference'` را بشمارند | پذیرفته | `check_control_accounts` اکنون `no_subledger` را هم برمی‌گرداند و آن را `C0.every_control_account_kind_has_a_subledger` می‌پوشاند | یکپارچه‌ساز | انجام‌شده |
| RV-LEDGER-24 | دفتر کل | `ledger.fiscal_period_history` در فهرست مجاز A5 | پذیرفته | تابع تریگر definer بازبینی‌شده (03 D-L24؛ 01 D-32) | یکپارچه‌ساز | انجام‌شده (A5 و فایل `deploy/ci/secdef-allowlist.toml`) |

## ۶. دادهٔ پایه (`04-masterdata.md`، `25_masterdata.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 04:CR-03 | دادهٔ پایه | 10 پیش‌نیاز و حذف shim `core.fa_*` | پذیرفته | R-ORDER. یک مالک برای fa-norm. `CHAIN[masterdata]` در هارنس `00 → 10 → 25` شد و سبز است | ۰۴ (+ هارنس) | انجام‌شده (هارنس)؛ باز (۰۴: حذف shim) |
| 04:CR-07 | دادهٔ پایه | تغییر نام به `15_masterdata.sql` | به تعویق | R-ORDER | ۰۴ | به تعویق |
| 04:CR-08 | دادهٔ پایه | کاتالوگ سراسری `rules.tax_category` | پذیرفته | ۰۷ ساخت (CR-CMP-13). سه FK در 99 | ۰۷ / یکپارچه‌ساز | انجام‌شده |
| 04:C-01 | دادهٔ پایه | سری کد شخص و کالا جدا از شماره‌گذاری اسناد | پذیرفته | دادهٔ پایه بی‌فاصله نیست | — | انجام‌شده |
| 05:CR-C14 | تجارت | ۳۹ جدول بیرون از `export_table_registry` | پذیرفته | R-EXPORT. A6 و `core.security_lint()` روی پایگاه یکپارچه سبزند | ۰۴ | انجام‌شده (RV-IT-01) |
| 06:CR-T15 / 08:CR-MG20 | خزانه، مهاجرت | همان | پذیرفته | همان | ۰۴ | انجام‌شده (RV-IT-01) |
| 05:CR-C08 | تجارت | `warranty_days` و `warranty_basis` در `catalog.v_sku` | پذیرفته | — | ۰۴ | انجام‌شده |
| 05:CR-C10 | تجارت | تشخیص ویرایش کاربر با `content_sha256` | پذیرفته | `row_version` مثبت کاذب می‌دهد | ۰۴ | انجام‌شده |
| 08:CR-MG09 | مهاجرت | `run_id` ← `job_id`؛ یک مفهوم برای `source_scope/source_db`؛ `deactivate_if_unused` | پذیرفته | R-GLOSSARY. ستون `*_legacy_code.migration_job_id` است (متن 99 هم اصلاح شد) | ۰۴ | انجام‌شده |
| 10:C-AS-10 | دستیار | مجوزهای parties و catalog در `core.permission` | پذیرفته | — | ۰۴ | انجام‌شده (RV-IT-02) |
| RV-IT-CUSTOM | یکپارچه‌ساز | ثبت `custom_field_entity` و `core.attach_custom_fields` برای `parties.party` و `catalog.item` | پذیرفته | اکنون در خود 25 (محافظت‌شده با `to_regclass`)؛ بند ۶ فایل 99 حذف شد | ۰۴ / یکپارچه‌ساز | انجام‌شده |

## ۷. تجارت (`05-commerce.md`، `30_commerce.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 04:CR-06 | دادهٔ پایه | `parties.child_party_guard` روی جدول‌های تغییرپذیر | پذیرفته | ۰۶ و ۰۷ گذاشته‌اند؛ 30_commerce هیچ‌کدام. فاکتور پیش‌نویس برای شخص ادغام‌شده پذیرفته می‌شود | ۰۵ | باز (RV-IT-04) |
| 05:CR-C01 | تجارت | جدول‌های بستهٔ صنفی در `rules` | پذیرفته | ۰۷ ساخت (CR-CMP-19) | ۰۷ | انجام‌شده |
| 05:CR-C05 | تجارت | `pos.ticket.sales_doc_id → sales.invoice`؛ گرد کردن قطع | پذیرفته | CR-T04. FK سه‌ستونی در 99 | ۰۶ / یکپارچه‌ساز | انجام‌شده |
| 05:CR-C09 | تجارت | قرارداد `TaxCalculator` و `TaxDocumentService` | پذیرفته | CR-CMP-04 | ۰۷ | انجام‌شده |
| 06:CR-T06 | خزانه | `post_shift_batch` برای `per_shift`؛ FK معکوس `pos.shift.gl_batch_id` | پذیرفته (v1.1) | — | ۰۵ / ۰۶ | به تعویق (v1.1) |
| 06:CR-T08 | خزانه | ثبت قلم باز در همان تراکنش | پذیرفته | — | ۰۵ / ۰۷ | انجام‌شده (۰۵ پذیرفته)؛ ۰۷ انجام‌شده |
| 06:CR-T16 | خزانه | یک نسخه از FKهای `pos → inventory/sales` | پذیرفته | R-XFK بند ۱: سه‌ستونی | یکپارچه‌ساز | انجام‌شده |
| 07:CR-CMP-04 | انطباق | `tax_snapshot` با شناسهٔ `calc_snapshot`؛ `update_moadian_match`؛ سطر دارایی به `assets.disposal_clearing` | پذیرفته | — | ۰۵ | باز |
| 08:CR-MG01 | مهاجرت | افتتاحیهٔ موجودی مهاجرت بی‌GL (`gl_effect='none'`)؛ کلید idempotency = lineage | پذیرفته | قاعدهٔ یکسان: افتتاحیهٔ زیردفترها از مهاجرت بی‌GL است و GL فقط از سند `opening_import` مهاجرت می‌آید (مانند ۰۶ D-T12) | ۰۵ | باز |
| 08:CR-MG15 | مهاجرت | `history` با `per_document` در دورهٔ باز گذشته؛ `cancel_history` | پذیرفته | — | ۰۵ | باز |
| 10:C-AS-12 | دستیار | ستون `origin` در `purchase."order"` و `PurchaseOrderService.validate/create_draft` | پذیرفته | هم‌شکل `ledger.journal_draft.created_via` و `treasury.money_document.origin` | ۰۵ | انجام‌شده در SQL (ستون `origin` و CHECK در `purchase."order"`، `30_commerce.sql`)؛ سرویس پایتون در فاز پیاده‌سازی |
| 10:C-AS-19 | دستیار | بخش اختیاری `assistant` در `hkpack/1` | پذیرفته | فقط اعتبارسنج، بدون Applier | ۰۵ / ۰۷ | باز |
| RV-IT-SALESTAX | یکپارچه‌ساز | دو اشارهٔ مستقل `sales.invoice.tax_document_id` و `tax.invoice.sales_invoice_id` | پذیرفته | FK چهارستونی `fk_invoice__tax_invoice` در 99 روی کلید `invoice_sales_link_key` (۰۷، 07:CR-CMP-22) هم‌خوانی دوطرفه را می‌بندد؛ آزمون C7 کد `23503` همین قید را می‌خواهد | ۰۷ / یکپارچه‌ساز | انجام‌شده |
| 05:CR-C23 / RV-IT2-01 / RV-IT2-06 | تجارت | جریان‌های C0/C1/C2/C4/C5 آزمون یکپارچه با قرارداد دو سندی و شمارهٔ دستگاه | پذیرفته | C0: سند موجودی با `source_module='inventory'` پذیرفته و سند فروش روی حساب کنترلی موجودی با `HK_LEDGER_CONTROL_ACCOUNT` رد می‌شود؛ راه گریز «باز کردن 1401 برای sales/purchase» حذف شد. C1/C2/C5: سند موجودی جدا (`stock_journal_id`) و برگشتش در ابطال. C4: فاکتور صندوق با `pos_ticket_id`، شمارهٔ رسید همان دستگاه (D3-6) و `stock_move.device_id`، سپس رسید نقد کشو و تخصیص. C8: هر `event_subscription` روی رویداد منتشرشده | یکپارچه‌ساز | انجام‌شده |

## ۸. خزانه و صندوق (`06-treasury-pos.md`، `40_treasury_pos.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 06:CR-T01 | خزانه | `ecdsa_p256` در کنار `ed25519` | پذیرفته | اطلاعی؛ WebCrypto | — | انجام‌شده |
| 06:CR-T04 | خزانه | `line_rounding='truncate'` و FK سه‌ستونی | پذیرفته | پاسخ CR-C05 | ۰۶ | انجام‌شده |
| 06:CR-T09 | خزانه | نام‌های `tax.memory` و `tax.invoice`، `TaxOfflineService`، پارامتر مهلت | پذیرفته؛ نام پارامتر = `tax.moadian.send_deadline_days` | ۰۷ مالک پارامترهای مؤدیان است (CR-CMP-05) | ۰۶ | انجام‌شده (RV-IT-11) |
| 06:CR-T13 | خزانه | یکتایی `(provider, provider_ref)` در هر مستأجر | پذیرفته | یکتایی سراسری با RLS نشت‌زاست | — | انجام‌شده |
| 06:CR-T14 | خزانه | ۵۱ ردیف کاتالوگ گذار چک | پذیرفته | اطلاعی، مطابق پژوهش ۰۵ | — | انجام‌شده |
| 07:CR-CMP-05 | انطباق | FKهای سه‌ستونی `pos → tax` | پذیرفته | R-XFK بند ۱ | یکپارچه‌ساز | انجام‌شده |
| 07:CR-CMP-12 | انطباق | قلم باز خالص حقوق | پذیرفته | — | ۰۷ | انجام‌شده |
| 08:CR-MG02 | مهاجرت | `source_module='migration'` بی‌سند؛ `TreasuryImportService.*`؛ `import_cheque_history` | پذیرفته (`import_cheque_history` در v2) | CHECK `source_module` الگوی آزاد دارد و `migration` را می‌پذیرد | ۰۶ | انجام‌شده (امضاها در 06 §۵-۳؛ `import_cheque_history` در §۱۰، v2) |
| 10:C-AS-09 | دستیار | `PartyReminderService` و مجوز `treasury.reminder.send` | پذیرفته | فقط با رضایت ثبت‌شدهٔ شخص | ۰۶ | انجام‌شده |
| 10:C-AS-17 | دستیار | تغییر نام `INV-SEC-*` و `INV-EDGE-*` در ۰۶ | پذیرفته | R-INV: `INV-POSSEC-*` و `INV-POSEDGE-*` | ۰۶ | انجام‌شده (RV-IT-09) |
| RV-IT2-04 | یکپارچه‌ساز | زیردفتر اقلام باز در `ledger.subledger_source` ثبت نبود؛ C2/C6 تطبیق دستی می‌کردند | پذیرفته | treasury نوع `party` را ثبت کرد (`treasury.subledger_party`). C2 اکنون `check_control_accounts(…) WHERE subledger_kind='party' AND problem='difference'` را می‌خواند و شاهد «سند دستی روی دریافتنی بی‌قلم باز» آن را می‌گیرد؛ C6 تطبیق دستی را فقط به‌عنوان شاهد دوم نگه می‌دارد | ۰۶ / یکپارچه‌ساز | انجام‌شده |
| RV-IT2-05 | یکپارچه‌ساز | قالب `source_event` چک | پذیرفته | 06 §۵-۶: `lower(code):seq`؛ کاوش C3 `r2:2` را می‌پذیرد و `R2:2` را با CHECK `journal_source_event_check` رد می‌بیند؛ نسبت دادن یافته به ۰۶ حذف شد | ۰۶ / یکپارچه‌ساز | انجام‌شده |
| RV-TP-21 | خزانه | payload امضاشدهٔ رسید در C4 | پذیرفته | C4 payload §۵-۱۶ را می‌سازد (جمع‌ها رشتهٔ دهدهی، سطرها، پرداخت‌ها) و `HK_POS_TICKET_PAYLOAD` آن را می‌پذیرد | یکپارچه‌ساز | انجام‌شده |
| RV-TP-12 | خزانه | 40_treasury_pos در کار CI جهش | پذیرفته | `run_all.sh mutation:treasury_pos` (جهش نگهبان؛ قالب 00..25) | یکپارچه‌ساز | انجام‌شده (هارنس) |
| RV-ARCH-08 | بازبینی | FK `pos.cash_movement.posting_key → ledger.posting_key` با «pos در DAG به ledger وابسته نیست» (06:41) نمی‌خواند | FK می‌ماند و استثنای برچسب‌دار R-XFK بند ۵ شد. `ledger` به `pos.depends_on` افزوده **نمی‌شود** | فقط وجود کد در کاتالوگ سراسری تضمین می‌شود؛ تضمین import (INV-POS-14) سالم می‌ماند. 99 قید موجود را با `hk_add_fk` («هم‌ارز») برچسب می‌زند | ۰۶ | انجام‌شده (99)؛ باز (متن ۰۶: سطر ۴۱ و §۱۲؛ اختیاری: نام R-XFK-3 `fk_cash_movement__ledger_posting_key` در 40) |

## ۹. انطباق (`07-compliance.md`، `50_compliance.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 07:CR-CMP-13 | انطباق | شکل `rules.tax_category` با تفاوت (اعتبار روی مقدار نرخ) | پذیرفته | اعتبار و منبع مال مقدار نرخ است | ۰۷ | انجام‌شده |
| 07:CR-CMP-14 | انطباق | صندوق ورودی Excel کارپوشه در ۰۵ | پذیرفته | — | ۰۵ | انجام‌شده |
| 07:CR-CMP-19 | انطباق | جدول‌های بستهٔ صنفی ساخته شد | پذیرفته | — | ۰۷ | انجام‌شده |
| 08:CR-MG11 | مهاجرت | `TaxImportService` (`set_continuity`، `import_invoice_history`، `revert_continuity`) | پذیرفته | — | ۰۷ | باز |
| 08:CR-MG12 | مهاجرت | `PayrollImportService` | پذیرفته | — | ۰۷ | باز |
| 08:CR-MG13 | مهاجرت | `AssetImportService(gl_effect='none')` | پذیرفته | قاعدهٔ CR-MG01 | ۰۷ | باز |
| 08:CR-MG22 | مهاجرت | `lpad` در `tax.taxid_control_string` رقم را کوتاه می‌کند؛ ادغام فایل بردار | پذیرفته | روی پایگاه یکپارچه بازتولید شد | ۰۷ | انجام‌شده (RV-IT-12؛ `tax.taxid_control_string` دیگر رقم را کوتاه نمی‌کند) |
| 09:CR-PLT-08 | پلتفرم | `support_until ≥ published_at` برای `.hkrules` با `distribution='support_required'` | رد (تصمیم مالک D3-2) | D3-2: بستهٔ قواعد قانونی (`.hkrules`: نرخ مالیات، بیمه، پارامترهای حقوق) به **همهٔ** نصب‌های On-prem می‌رسد، با یا بی پشتیبانی فعال، تا هیچ مشتری با پارامتر قانونی کهنه محاسبه نکند. فقط بستهٔ امکانات و به‌روزرسانی نرم‌افزار پشتیبانی فعال می‌خواهد. پس `support_required` برای `.hkrules` مجاز نیست | ۰۹ (مجوز و حق به‌روزرسانی) / ۰۷ (توزیع قواعد) / ۰۱ (جریان به‌روزرسانی On-prem) | انجام‌شده (رد؛ ستون `distribution` حذف، ۰۷ D-CMP-30، ۰۱ §۵-۱۴-۳ و `legal_only`) |
| 09:CR-PLT-09 | پلتفرم | کلید نشانگر `ref.<table>.snapshot` در `rules.param_def` | پذیرفته | دروازهٔ یکسان برای بستهٔ مرجع | ۰۷ | انجام‌شده (کلیدهای `ref.*.snapshot` در `rules.param_def`، `50_compliance.sql`؛ راستی‌آزمایی ویراستار نهایی) |
| 10:C-AS-08 | دستیار | `payroll.report.read` و `PayrollQuery.cost_summary` تجمیعی | پذیرفته | بدون دادهٔ فردی | ۰۷ | انجام‌شده در SQL (مجوز `payroll.report.read`، `50_compliance.sql`)؛ `PayrollQuery.cost_summary` در فاز پیاده‌سازی |
| 10:C-AS-19 | دستیار | `rules.PackQuery.active_packs/manifest_section` | پذیرفته | فقط‌خواندنی | ۰۷ | باز |
| RV-IT-SALESTAX | یکپارچه‌ساز | `UNIQUE (tenant_id, company_id, id, sales_invoice_id)` روی `tax.invoice` تا 99 اشارهٔ دوطرفه را با FK چهارستونی ببندد | پذیرفته | ۰۷ کلید `invoice_sales_link_key` را ساخت (CR-CMP-22)؛ 99 `fk_invoice__tax_invoice` را چهارستونی کرد و نسخهٔ سه‌ستونی پیشین را در ارتقا برمی‌دارد | ۰۷ / یکپارچه‌ساز | انجام‌شده |

## ۱۰. مهاجرت (`08-migration.md`، `60_migration.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 08:§۱۲ (اختیاری) | مهاجرت | ستون‌های تایپ‌شدهٔ `stock_doc_id`، `cheque_id` و `open_item_id` در `migration.posting` با FK | رد | ارجاع چندریختی با `doc_count` و lineage تطبیق می‌شود. 99 ستون نمی‌سازد | — | انجام‌شده (رد) |
| 09:CR-PLT-07 | پلتفرم | مسیر `/api/v1/migration/*` روی مبدأ admin؛ `assisted_migration_order` = `service_order` | پذیرفته | قرارداد `/api/v1` | ۰۸ | باز (متن) |
| 10:C-AS-14 | دستیار | پیشنهاد نگاشت از `LlmCompletionPort` | پذیرفته | R-AI بند ۲ | ۰۸ | انجام‌شده (۱۰ C-AS-14 و D-AS-05؛ 08:CR-MG30) |

## ۱۱. پلتفرم مالک (`09-owner-platform.md`، `70_platform.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 07:CR-CMP-11 | انطباق | الزامات تألیف بستهٔ قواعد | پذیرفته | — | ۰۹ | باز (تأیید پوشش) |
| 07:CR-CMP-21 | انطباق | هشدار استفادهٔ یک حافظهٔ مؤدیان در دو مستأجر با hash شناسه | پذیرفته | فقط hash، بدون دادهٔ شخصی | ۰۹ / ۰۲ | باز |
| 08:CR-MG10 | مهاجرت | جدول‌های مهاجرت در صفحهٔ کنترل، اشتراک uplink، مجوز و payload | پذیرفته با نگاشت CR-PLT-07 | `assisted_migration_order` همان `service_order` است | ۰۹ | باز |
| 10:C-AS-07 | دستیار | گسترش `ai_provider` و جدول‌های AI | پذیرفته | CR-PLT-10 | ۰۹ | انجام‌شده |
| RV-IT-14 | یکپارچه‌ساز | نقش‌های `hk_platform_*` با `LOGIN PASSWORD` ثابت | پذیرفته | R-ROLE: 70_platform.sql نقش‌ها را `NOLOGIN` و بی‌رمز می‌سازد | ۰۹ | انجام‌شده |
| RV-IT-08 | یکپارچه‌ساز | `key_reused` ← ۴۲۲ | پذیرفته | R-IDEM: `422 key_reused` و کدهای kernel در 09 §۵-۲۰/§۶ | ۰۹ | انجام‌شده |
| 08:CR-MG14 (بخش ۰۹) | مهاجرت | شرکت آزمایشی در پلن و صورتحساب | تصمیم مالک D3-3 | رایگان و بیرون از سقف پلن و صورتحساب؛ مدت نگهداری پیش از پاک‌سازی خودکار = تنظیم پلتفرم (بند ۱، ستون `core.company.kind`) | ۰۹ | انجام‌شده (۰۹ CR-MG31: `migration_job_stat.rehearsal`، تنظیم `migration.rehearsal.retention_days`) |
| 09:CR-PLT-06 (بخش ۰۹) | پلتفرم | سقف اعتبار پیامک | تصمیم مالک D3-5 | جدول ۴ | ۰۹ | انجام‌شده (۰۹ §۵-۱۱) |

## ۱۲. دستیار (`10-assistant.md`، `80_assistant.sql`)

| شناسه | از بخش | درخواست | تصمیم | دلیل | مسئول اجرا | وضعیت |
|---|---|---|---|---|---|---|
| 09:CR-PLT-10 | پلتفرم | `CellAssistantPolicy` بلوکی از `hkcellstate/1`؛ «خاموش آزاد، روشن با تأیید» | پذیرفته | یک امضا و یک pull | ۱۰ | انجام‌شده (۱۰ C-AS-07) |
| RV-IT-10 | یکپارچه‌ساز | `INV-AST-*` ← `INV-AI-*` | پذیرفته | R-INV | ۱۰ | انجام‌شده (10 §۱۳: همهٔ ناورداها `INV-AI-*`) |

---

## تصمیم‌های دور سوم مالک (D3-1 تا D3-7؛ `docs/00-decisions.md`، ۲۸ آبان ۱۴۰۵)

هر پنج پرسش باز این سند پاسخ گرفت و دو تصمیم تازه هم آمد. این تصمیم‌ها بر هر قاعده یا حکم پیشین این سند مقدم‌اند.

| تصمیم | خلاصه | چه را می‌بندد یا عوض می‌کند | اجرا | وضعیت |
|---|---|---|---|---|
| **D3-1** | کمینهٔ عامل انتقال داده: Windows 10 و Windows Server 2016 به بالا؛ روی ماشین قدیمی‌تر مشتری فایل پشتیبان را خودش در وب بارگذاری می‌کند | پرسش ۱ و 08:CR-MG07 (پذیرفته) | ۰۸ (عامل، مسیر بارگذاری دستی)، ۰۱ (هدف build و CI ویندوز) | انجام‌شده (۰۸ عامل و بارگذاری دستی B2؛ ۰۱ هدف build، CI ویندوز و پروفایل `migration-sandbox` بستهٔ On-prem؛ ۰۹ `client_release_migration_agent_min_os`) |
| **D3-2** | بستهٔ قواعد قانونی `.hkrules` (نرخ مالیات، بیمه، حقوق) به **همهٔ** نصب‌های On-prem می‌رسد، با یا بی پشتیبانی؛ فقط امکانات و به‌روزرسانی نرم‌افزار پشتیبانی فعال می‌خواهد | پرسش ۲ و 09:CR-PLT-08 (رد: `support_required` برای `.hkrules` مجاز نیست) | ۰۹ (مجوز و حق به‌روزرسانی)، ۰۷ (توزیع بستهٔ قواعد)، ۰۱ (جریان به‌روزرسانی On-prem) | انجام‌شده (۰۷ D-CMP-30 با `covers_to`، `HK_RULES_PACKAGE_STALE` و قاعدهٔ `min_engine_version`؛ ۰۹ حذف `distribution`، `v_installation_rules_eligibility` بی شرط و `release.legal_only` با آزمون T20؛ ۰۱ §۵-۱۴-۳؛ Q-CMP-16 بسته) |
| **D3-3** | شرکت آزمایشی تمرین انتقال: رایگان، بیرون از سقف پلن و صورتحساب، پاک‌سازی خودکار پس از مدت محدود (تنظیم پلتفرم)، هرگز ارسال به مؤدیان یا دفاتر الکترونیکی | پرسش ۳ و 08:CR-MG14 (پذیرفته) | پایه: `core.company.kind` ثابت پس از ساخت (انجام‌شده، `A9.company_kind_fixed_at_creation`)؛ ۰۲ شمارش `core.companies` بی شرکت آزمایشی و پاک‌سازی؛ ۰۸ کار تمرینی فقط روی شرکت `rehearsal`؛ ۰۷ و ۰۳ منع ارسال مؤدیان و صدور دفاتر برای آن؛ ۰۹ صورتحساب و تنظیم مدت نگهداری | انجام‌شده (پایه `company.kind`؛ ۰۲ سقف T30؛ ۰۸ کار تمرینی ⇔ شرکت آزمایشی، مدت نگهداری و `purge_rehearsal_company` T35؛ ۰۷ INV-TAX-29؛ ۰۳ `HK_LEDGER_EXPORT_REHEARSAL`؛ ۰۹ صورتحساب و تنظیم؛ ۱۰ `HK_AST_REHEARSAL_COMPANY`) |
| **D3-4** | تسعیر ارز در نسخهٔ ۱ فعال است | پرسش ۴ و 03:C-L15 (فعال‌سازی v1) | ۰۳ (اجرای تسعیر)، ۰۶ (حساب‌های ارزی بانک و صندوق)، ۰۵/۰۶ (اقلام باز ارزی). نگاشت `ledger.fx.*` در کدینگ پیش‌فرض را آزمون `C0.D3-7 …` می‌سنجد | انجام‌شده (۰۳ D-L17/T30، ۰۶ D-T38، C0 نگاشت `ledger.fx.*`) |
| **D3-5** | با تمام شدن اعتبار پیش‌خرید پیامک، پیامک‌های غیرامنیتی خط پلتفرم متوقف می‌شوند و پیش از آن هشدار داده می‌شود؛ پیامک امنیتی (OTP، هشدار ورود) همیشه ارسال می‌شود | پرسش ۵ و 09:CR-PLT-06 (پذیرفته) | ۰۹ (سقف، توقف، هشدار)، ۰۲ (معافیت دستهٔ `core.security`) | انجام‌شده (۰۲ `is_security`/`held` و §۵.۲۱ بند ۵؛ ۰۹ `v_sms_credit_status` و `meter.sms_security_parts`؛ ۱۰ سناریوی ۳۷) |
| **D3-6** | شمارهٔ چاپ‌شده روی رسید صندوق همان شمارهٔ فاکتور فروش در دفاتر و سامانهٔ مؤدیان است؛ هر صندوق سری بی‌فاصله و پیشوند‌دار خودش را دارد | RV-IT2-06 (قرارداد شماره): حکم «فاکتور صندوق `number_source='device'` با شمارهٔ رسید همان دستگاه» تثبیت شد | آزمون یکپارچه C4 (انجام‌شده): فاکتور = شمارهٔ رسید سری `scope='device'` همان دستگاه، سند مؤدیان با همان شماره، شمارهٔ سرور رد (`HK_COMMERCE_NUMBER_LINK`). ۰۶ و ۰۵ (قرارداد)، ۰۷ (`inno`/سریال مؤدیان)، ۰۲ (سری دستگاه بی‌فاصله) | انجام‌شده (۰۲ سری دستگاه پیشونددار یکتا T30؛ ۰۶ INV-POS-19؛ ۰۵ `HK_COMMERCE_NUMBER_LINK`؛ ۰۷ `source_number_issued_id`؛ 99 C4) |
| **D3-7** | سرفصل پیش‌فرض کامل عرضه می‌شود و همهٔ جریان‌های نسخهٔ ۱ (GRNI، موجودی ادواری، چک برگشتی، کسری/اضافهٔ صندوق و انعام، عیدی/سنوات/مرخصی، تسویهٔ ارزش افزوده، فروش دارایی، سود/زیان تسعیر) بی‌تنظیم ثبت می‌شوند؛ حسابدار می‌تواند تغییرش دهد؛ نگاشت غایب یا حذف‌شده عملیات را **پیش از شروع** با راهنمای تنظیم متوقف می‌کند، نه با خطا هنگام ثبت | 06:CR-T02، 07:CR-CMP-03 و RV-IT2-03 را به قاعده تبدیل می‌کند | آزمون یکپارچه (انجام‌شده): `C0.default_chart_maps_every_posting_key`، `C0.D3-7 default chart maps every owner-listed v1 flow`، `C0.D3-7 ir.general template covers every catalogued posting key`. ۰۳ و ۰۴ و هر ماژول ثبت‌کننده: بررسی آمادگی نگاشت پیش از شروع عملیات (پرسش‌وجوی سطح شرکت؛ `HK_LEDGER_MAPPING_MISSING` هنگام ثبت فقط لایهٔ دوم است) | انجام‌شده (C0 سه بررسی؛ `ledger.mapping_gaps` و `mapping_required_verify`؛ `ReadinessService.require` و `409 core.setup.required` در ۰۲؛ پرسش پیش از شروع در ۰۵، ۰۶، ۰۷، ۰۸) |


## تصمیم دور چهارم مالک: D4-3 فروش امانی (مالک طراحی: ۰۵ §۵-۱۸)

مالک فروش امانی را به نسخهٔ ۱ آورد: کالا مال تأمین‌کننده (امانت‌گذار) است، فروشگاه پس از فروش با او تسویه می‌کند و کالای امانی جزو دارایی و بهای موجودی فروشگاه نیست. جهت ورودی (کالای امانی نزد ما) کامل و جهت خروجی (کالای ما نزد امانت‌گیر) ساده‌تر طراحی شد. این تصمیم **Q-C10** (۰۵ §۱۱) و یافتهٔ **RV-X3-11** (کالای امانی کفش و پوشاک، پیش‌تر «نیمه‌رفع» و به تعویق تا پاسخ Q-C10) را می‌بندد و بر حکم پیشین «امانی در v2» (۰۵ §۱۰ و §۱۱، README، نقشهٔ راه) مقدم است.

| درخواست (۰۵ → مالک) | موضوع | تصمیم | اجرا و آزمون | وضعیت |
|---|---|---|---|---|
| 05:CR-C28 → ۰۳ | ۹ کلید ثبت امانی در کاتالوگ و ۸ حساب `ir.general` با نگاشت بی‌شرط (D3-7)؛ `7113`/`7114` در `ir.apparel` | پذیرفته | `20_ledger.sql`؛ 20 T30 (شمار قالب و نگاشت؛ درآمد حق‌العمل روی `6107`) | انجام‌شده |
| 05:CR-C29 → ۰۴ | نقش‌های `consignor`/`consignee`؛ `catalog.item_variant.consignment_policy` و قفل گذار پس از کاربرد | پذیرفته | `25_masterdata.sql`؛ INV-PTY-26 (T07b)، INV-CAT-29 (T13c) | انجام‌شده |
| 05:CR-C30 → ۰۶ | ستون `pos.ticket_line.consignment_agreement_id`، سنجش در `pos.ticket_link_check`، اشتراک `inventory.consignment_agreement.*` ← `pos.sync_streams` (فقط رفتار امانی صندوق؛ سقف آفلاین دست نخورد) | پذیرفته | `40_treasury_pos.sql`؛ INV-POS-22 (T39b با جدول خُرد sales در زنجیرهٔ مستقل) | انجام‌شده |
| 05:CR-C31 → ۰۷ | `tax.invoice_issue_line.agency_contract_uid`؛ چهار کلید تاریخ‌دار `tax.consignment.*`؛ منبع خرید `purchase.consignment_settlement`؛ پرسش‌های مشاور Q-CMP-22..25 | پذیرفته | `50_compliance.sql`؛ G14؛ 99 C9 | انجام‌شده (رقم‌ها و تفسیر ⚠ تا پاسخ مشاور) |
| 05:CR-C32 → ۰۸ | موجودیت `consigned_stock_opening`، ستون T12 `consignment_agreement_code`، سه کد مشکل `MIG_CONSIGN_*` | پذیرفته | `60_migration.sql`؛ T08b و T12 | انجام‌شده |
| 05:CR-C33 → یکپارچه‌ساز | FK دوستونی `fk_ticket_line__inventory_consignment_agreement` (R-XFK؛ سطر رسید `company_id` ندارد)؛ جریان سرتاسری C9 و کاوش‌های بین‌مستأجری B2.8؛ رویدادهای امانی در فهرست C8 | پذیرفته | `99_cross_fk.sql`، `tests/99_integration_test.sql` (C9، B2.8، C8) | انجام‌شده |
| R-INV | پیشوند تازهٔ `CSG` برای ۰۵ | پذیرفته | جدول R-INV بالا | انجام‌شده |

- **مرز DAG:** `purchase` و `sales` هم‌لایه‌اند و به هم ارجاع نمی‌دهند؛ پیوند فاکتور حق‌العمل به ردیف‌های تعهد در جدول `sales.consignment_fee_entry` (مالک sales، ارجاع به `inventory`) است و صورت‌حساب تسویه هیچ ارجاعی به `sales` ندارد. `tax` (L4) به `inventory` و `purchase` ارجاع نمی‌دهد؛ شناسهٔ قرارداد مؤدیان مقدار متنی سطر صدور است.
- **پیش‌فرض‌های تا پاسخ مالک یا مشاور:** مدل مالیاتی قرارداد تازه «خرید-فروش» (`principal`)؛ حق‌العمل‌کاری فقط ورودی و فقط با شناسهٔ قرارداد ثبت‌شده در کارپوشه؛ ترتیب مصرف `owned_first`؛ کسری کالای امانی به عهدهٔ امانت‌گیر (ما)؛ برگشت کالای فروش‌نرفته «هر زمان»؛ دورهٔ تسویه ماهانه.

### بازبینی امانی D4-3 (۷ آذر ۱۴۰۵؛ ۴۸ یافتهٔ CSG-AT-01..17، D4R-DB-01..14، FLOW-01..14؛ جدول کامل نتیجه: ۰۵ §۱۳-۳)

همهٔ یافته‌ها بازتولید شدند؛ هیچ‌کدام رد نشد (D4R-DB-13 با جایگزین پذیرفته شد: به‌جای جدول ۱:۱ «تسویه فقط یک بار»، تابع سنجش کامل `inventory.consignment_verify_all` که پس از ورود `.hkx` هم اجرا می‌شود). درخواست‌های بین‌بخشی این دور:

| درخواست (۰۵ → مالک) | موضوع | تصمیم | اجرا و آزمون | وضعیت |
|---|---|---|---|---|
| 05 → ۰۷ (CSG-AT-02، FLOW-09) | مالیات فروش حق‌العملی بیرون از خروجی اظهارنامهٔ ما: `tax.vat_output_split`، ستون `tax.vat_return.output_vat_agency`، ردیف آشتی `agency_sales`؛ پارامترهای تاریخ‌دار `tax.consignment.agency_threshold_basis` و `tax.consignment.out_supply_point`؛ پرسش مشاور Q-CMP-26 | پذیرفته | `50_compliance.sql`؛ G14 (۶ کلید)، G15 | انجام‌شده (تفسیر ⚠ تا پاسخ مشاور) |
| 05 → ۰۸ (FLOW-08، CSG-AT-14) | موجودیت‌های مرحله‌ای `consignment_agreement`/`consignment_agreement_line`، ستون `consignment_policy` شیت T04، شیت T04b، کنترل موجودی فقط ردیف‌های خود فروشگاه، کدهای `MIG_CONSIGN_VALUE_IN_GL` و `MIG_CONSIGN_AGREEMENT_INVALID`، ترتیب commit در یک کار | پذیرفته | `60_migration.sql`؛ T01 (۲۲ شیت)، T08c | انجام‌شده |
| 05 → ۱۰ (FLOW-10) | دو ابزار خواندنی `inventory.consigned_stock` و `purchase.consignment_payable` با ردیف‌های `tool_permission`؛ بی نوع پیشنهاد امانی | پذیرفته | `80_assistant.sql`؛ T25 | انجام‌شده |
| 05 → ۰۶ (CSG-AT-04، CSG-AT-13، D4R-DB-02) | فقط متن §۵-۲۰-ب: معافیت آفلاین از وضعیت قرارداد، reclass مازاد آفلاین، مرجوعی سریالی | پذیرفته | ۰۶ §۵-۲۰-ب (پیاده‌سازی و آزمون در ۰۵: T107..T110) | انجام‌شده |
| 05 → نقشهٔ راه، README، پژوهش (FLOW-14) | فاز ۳ و ۴ و ۷ و ۱۲ و ۱۴ نقشهٔ راه، برداشتن درخواست کهنهٔ Q-T6، یادداشت «D4-3: امانی به v1 آمد» در `docs/research` | پذیرفته | `11-roadmap.md`، `README.md`، `docs/research/README.md`، `docs/research/06-feature-benchmark.md` | انجام‌شده |

- **جهش `mutation:commerce`:** ۱۶ بازماندهٔ پیش از D4-3 (کلیدهای فهرست‌شده در ۰۵ §۹) و ۴ بازماندهٔ تازهٔ این دور با آزمون تازه کشته شدند؛ نگهبان فعال‌سازی BOM (`trg_bom_consignment_guard`) پس از بستن درج variant تازهٔ «فقط امانی» دسترس‌ناپذیر بود و برداشته شد. هیچ ردیف `MUT_ALLOW` برای commerce لازم نشد.
- **پیش‌فرض‌های تازه تا پاسخ مالک یا مشاور:** قرارداد امانی v1 فقط به ارز پایه؛ برگشت پس از تسویه ← صورت‌حساب تسویهٔ اعتباری (یادداشت بدهکار امانت‌گذار)؛ کسری بازیافت‌شده به امانت‌گذار برنمی‌گردد (ردیف بازیافت)؛ مبنای آستانهٔ حق‌العملی «فقط حق‌العمل»؛ نقطهٔ عرضهٔ کالای ما نزد امانت‌گیر «گزارش فروش او».

### بازبینی دور چهارم (RA/RB): اثر بر بخش‌های دیگر

جزئیات ۳۱ یافته در [۰۵ §۱۳-۴](05-commerce.md#۱۳-۴-بازبینی-دور-چهارم-دو-بازبین-مستقل-۳۱-یافته) است. اینجا فقط آنچه به بخش دیگری می‌رسد:

| درخواست (مالک) | موضوع | تصمیم | اجرا و آزمون | وضعیت |
|---|---|---|---|---|
| ← ۰۷ (RB-01) | مالیات خروجی دوره: اصلاحی، برگشت و ابطال به‌جای جمع ساده، تفاوت با صورتحساب مرجع‌اند (`tax.issue_contribution`)؛ `tax.vat_output_split` از همان می‌سازد | پذیرفته | `50_compliance.sql`؛ G16 | انجام‌شده |
| ← ۰۸ (RB-10) | کالای خودمان نزد امانت‌گیر: افتتاحیه در انبار خودمان و سند انتقال در `D`؛ استثنای محدود D-MG10 و INV-MIG-38 در `migration.posting_guard` | پذیرفته | `60_migration.sql`؛ 60 T08d، 30 T126 | انجام‌شده |
| ← ۰۱ (RB-11) | متن مسیر `core.impersonation.start`: پشتیبانی چیزی صادر نمی‌کند (D4-2) | پذیرفته | ۰۱ §۵-۶ | انجام‌شده |
| ← یکپارچه‌ساز (RB-12، RB-13) | `commerce` جزء `MUT_SECTIONS`؛ شمار جهش و ناوردا از اجرای واقعی | پذیرفته | `run_all.sh`، README | انجام‌شده |

## تصمیم‌های دور چهارم مالک: D4-2 ورود پشتیبانی و D4-4 سقف کار صندوق بدون اینترنت

مالک ورود پشتیبانی به مستأجر معلق یا فقط‌خواندنی را **تأیید کرد** (D4-2: با ثبت کامل در ممیزی و نمایش به مشتری؛ پشتیبان فقط کمک می‌کند و داده خروجی نمی‌گیرد؛ هرگز برای مستأجر `exporting`) و به **Q-T6** (۰۶ §۱۱) پاسخ داد (D4-4: حداکثر کار صندوق بدون اینترنت پیش‌فرض ۷۲ ساعت؛ صاحب پلتفرم بعداً از پنل مدیریت تغییرش می‌دهد). این دو تصمیم مسئلهٔ باز «ورود به‌جای کاربر» (۰۲ §۱۱، README) و Q-T6 را می‌بندند.

| درخواست (درخواست‌دهنده → مالک) | موضوع | تصمیم | اجرا و آزمون | وضعیت |
|---|---|---|---|---|
| D4-2 → ۰۲ | قیدهای «فقط کمک» در خود پایگاه داده: نشست فقط برای مستأجر `active`/`read_only`/`suspended` و در دو وضعیت آخر فقط `read_only` (`HK_IMP_TENANT_STATUS`)؛ ممیزی `core.impersonation.started`/`.ended` و اعلان درون‌برنامهٔ مالکان هم‌تراکنش با نشست (تریگر `impersonation_effects`، مستقل از مشترک outbox که در مستأجر غیرفعال مکث می‌کند)؛ بی صدور و بی کار صف خروجی در نشست (`HK_IMP_EXPORT_FORBIDDEN`)؛ قاعدهٔ خروجی `AuthzService.allows` | پذیرفته | `10_core.sql`؛ ۰۲ D-10، §۵.۳، §۵.۵، INV-IMP-05؛ آزمون T31 | انجام‌شده |
| D4-2 → ۰۹ | همان قاعدهٔ وضعیت در درخواست ورود پنل مالک (`HK_PLT_IMPERSONATION_TENANT` از `data_plane_status`) | پذیرفته | `70_platform.sql`؛ ۰۹ D-P17، INV-PSUP-02؛ آزمون T36b | انجام‌شده |
| D4-2 → ۰۱، یکپارچه‌ساز | ردیف route `core.impersonation.start` (read_only، suspended؛ هرگز exporting) تأیید شد؛ فقط متن دلیل در `core.tenant_write_allowlist` و `deploy/ci/read-only-allowlist.toml` «فقط‌خواندنی، فقط کمک، بی خروجی؛ D4-2» شد (ردیف، حالت و وضعیت‌ها بی‌تغییر؛ ۱۷ ردیف؛ A9 سبز). **بازبینی امنیتی دونفرهٔ این ردیف** گام فرایندی هنگام پیاده‌سازی مسیر (فاز ۱) است. متن ۰۱ §۵-۶ که «صدور» را در کمک پشتیبانی آورده با D4-2 ناهم‌خوان بود و با RB-11 به «راهنمایی پرداخت و عیب‌یابی، بی صدور و بی خروجی داده» اصلاح شد | پذیرفته | `10_core.sql`، `deploy/ci/read-only-allowlist.toml` | انجام‌شده (متن ۰۱ §۵-۶ هم با RB-11 اصلاح شد) |
| D4-4 → ۰۹ | تنظیم پلتفرم `pos.offline.max_hours` (پیش‌فرض ۷۲، بازهٔ امن ۱..۱۶۸، غیرقابل‌فروش)، جایگزین مستأجر فقط `set` در همان بازه با `platform.settings.manage` (`HK_PLT_SETTING_RANGE`)، ممیزی زنجیره‌ای هر تغییر و هر جایگزین با کارمند و قبلی/تازه، رسیدن به `hkstate/1` | پذیرفته | `70_platform.sql`؛ ۰۹ D-P09، INV-PCTL-15؛ آزمون T36 | انجام‌شده |
| D4-4 → ۰۲ | سازوکار عمومی «سقف پلتفرم تنظیم»: `setting_def.platform_cap_key`، `core.setting_platform_cap`، `setting_value_guard` (`HK_SETTING_ABOVE_PLATFORM_CAP`)، `setting_effective` (سقف = پیش‌فرض و برش)، `entitlement_changes` در ممیزی `apply_desired_state` | پذیرفته | `10_core.sql`؛ ۰۲ §۵.۹، §۵.۲۱، INV-SET-01/03؛ آزمون T31 | انجام‌شده |
| D4-4 → ۰۶ | اجرای صندوق: `pos.offline_lease` (سقف را پایگاه داده می‌سازد)، `pos.offline_session.lease_id` و سقف برابر اجازه، تریگر رسید (گذر ← `limit_exceeded` و ممیزی `pos.offline.limit_exceeded`؛ رسید رد نمی‌شود)، `offline_policy` پایانه فقط کمتر، `pos.v_offline_cap_breach`؛ Q-T6 بسته | پذیرفته | `40_treasury_pos.sql`؛ ۰۶ D-T24، §۵-۱۸، INV-SYNC-13؛ آزمون T42 | انجام‌شده |

- **پیش‌فرض‌های طراحی این دور (تا تصمیم دیگر):** بازهٔ امن سقف ۱..۱۶۸ ساعت (یک هفته؛ مرز فقط با migration)؛ سقف از شروع نشست آفلاین سنجیده می‌شود؛ رسید پس از سقف نگه داشته و علامت و ممیزی می‌شود (D-T23)؛ پیامک اعلان ورود پشتیبانی در مستأجر غیرفعال پس از بازگشت به `active` می‌رود، ولی اعلان درون‌برنامه و ممیزی همان لحظه ثبت می‌شوند.

---

## آشتی نهایی (دور ۱، `rc1`) — باقی‌ماندهٔ درخواست‌های بین‌بخشی

همهٔ باقی‌مانده‌های گزارش‌شدهٔ یکپارچه‌ساز و مالکان بخش‌ها یکی‌یکی روی فایل‌های فعلی راستی‌آزمایی شدند. بسیاری را مالکان در همان دور انجام داده بودند (فهرست درخواست پیش از کار آن‌ها گرفته شده بود)؛ این‌ها با «پیش‌تر انجام‌شده» آمده‌اند. هر تغییر پایگاه داده‌ای این دور آزمون بازگشت دارد.

| موضوع (درخواست‌دهنده → مالک) | نتیجه | اجرا و آزمون |
|---|---|---|
| شرط ۴ D-32 در `core.number_*` (یکپارچه‌ساز → ۰۲) | پیش‌تر انجام‌شده | هر شش تابع سری/رزرو را با `tenant_id = core.current_tenant_id()` می‌خوانند؛ A5 و T30 سبز |
| حصار نوشتن `tenant_write_fence`/`tenant_write_drain` (→ ۰۲) | پیش‌تر انجام‌شده | `10_core.sql`؛ A9.write_fence_on_every_tenant_table و T30 |
| رجیستری GUC 02 §۵.۱۸ (→ ۰۲) | پیش‌تر انجام‌شده | `hk.parties_merge` حذف، `hk.tenant_write_scope` و `app.worker_id` ثبت |
| D3-3 در سقف پلن و پاک‌سازی شرکت آزمایشی (→ ۰۲، ۰۸) | پیش‌تر انجام‌شده | `entitlement_limit_check` (T30.7)؛ پاک‌سازی خودکار مال ۰۸ (`migration.purge_rehearsal_company`، `rehearsal_purge_due`؛ T35) با قلاب‌های ErasureHook ماژول‌ها؛ ۰۲ §۵.۲۱ بند ۴ بازنویسی شد (دستیار در شرکت آزمایشی ردیفی ندارد) |
| کار تمرینی ⇔ شرکت آزمایشی (→ ۰۸) | پیش‌تر انجام‌شده | `job_guard` (`HK_MIG_REHEARSAL_SCOPE`؛ T35) |
| منع مؤدیان و دفاتر برای شرکت آزمایشی (→ ۰۷، ۰۳) | پیش‌تر انجام‌شده | ۰۷ `tax.rehearsal_guard` روی شش جدول (INV-TAX-29)؛ ۰۳ `HK_LEDGER_EXPORT_REHEARSAL` |
| D3-2 بی `support_required` (→ ۰۷، ۰۹) | پیش‌تر انجام‌شده | ستون `distribution` حذف؛ `v_installation_rules_eligibility` بی شرط لایسنس |
| D3-2 انتشار `legal_only` (۰۱ → ۰۹) | **انجام‌شده** | `platform.release.legal_only` (ثابت پس از انتشار، `release_guard`)، `v_installation_update_eligibility` با معافیت و `latest_legal_only_version`؛ 09 D-P19/INV-PLIC-15؛ آزمون‌های `T20 D3-2 …` |
| D3-2 قاعدهٔ `min_engine_version` و Q-CMP-16 (۰۱ → ۰۷) | **انجام‌شده** | 07 D-CMP-30 و الزامات صفحهٔ کنترل؛ Q-CMP-16 با `.hku` `legal_only` بسته شد |
| D3-7 پرسش آمادگی نگاشت پیش از شروع (→ ۰۳) | پیش‌تر انجام‌شده | `ledger.mapping_gaps` + `ReadinessService`؛ ۰۲ کدهای `tax/payroll/assets.mapping.*` و دستهٔ `rules.package_expiring` را مستند کرد (07:CR-CMP-31) |
| R-ORDER: 10 پیش‌نیاز 20 و انتقال FKهای ledger → core (→ ۰۳) | **انجام‌شده** | `HK_PREREQ` در 20؛ ۲۰ FK در بخش ۲۲ فایل 20؛ بند ۲ فایل 99 فقط FK به parties؛ `CHAIN[ledger] = 00 10 20`؛ حذف `ledger.forbid_actor_via` و توضیح کهنهٔ بالای `0_actor_via_guard`؛ آزمون T31 |
| CR-T23 تغییر نام بُعد `pos_terminal` → `card_terminal` (۰۶ → ۰۳) | **انجام‌شده** | کاتالوگ و سیاست حساب 1303 در 20؛ T00 در 20 و T39 در 40 اکنون دقیقاً `card_terminal` را می‌خواهند |
| حذف shim `core.fa_*` (→ ۰۴) | **انجام‌شده** | 25 بی 10 با `HK_PREREQ` می‌ایستد؛ T02 بردارهای هسته |
| اشتراک uplink `core.tenant.provisioned` (۰۹، ۰۱ → ۰۲) | **انجام‌شده** | ردیف `core.event_subscription`؛ آزمون T11 (fan-out به `uplink`) |
| ورود به‌جای کاربر در مستأجر غیرفعال (۰۲ → ۰۱) | **پذیرفته و انجام‌شده؛ تأیید مالک D4-2** | ردیف route `core.impersonation.start` (read_only، suspended؛ هرگز exporting)؛ ۱۷ ردیف؛ آزمون‌های `T30 impersonation …`؛ قیدهای D4-2 در بخش «تصمیم‌های دور چهارم» بالا (T31، T36b) |
| نگاشت `HK_CORE_ACTOR_VIA` (۰۱ → ۰۲) | **انجام‌شده با تغییر** | به‌جای ۵۰۰ پیشنهادی، همان ۴۰۳ `assistant.principal.write_forbidden` (هم‌خوان با ۰۳ و ۱۰، R-ERR بند ۵) + هشدار Sev-2 لایهٔ دوم؛ ۰۱، ۰۲ §۶، ۰۳ |
| `EntitlementGate` (۰۴ → ۰۲) | **انجام‌شده** | Protocol 02 با `is_enabled`/`limit`/`check` (۰۱ §۴-۵-ب) |
| SERIALIZABLE روی replica (۰۱ → ۰۲) | **انجام‌شده** | 02 §۴ و §۵.۱۵: replica = `REPEATABLE READ READ ONLY` پس از رسیدن replay LSN؛ SERIALIZABLE فقط روی کلون ارتقایافته یا primary |
| سنگ قبر پس از PITR/کلون (۰۹ → ۰۱، ۰۲) | **انجام‌شده** | ۰۱ §۵-۱۸ بند ۲ runbook و ۰۲ §۵.۱۶ (`scope`/`action`) |
| دستهٔ سلامت و سنجهٔ پیامک (۰۹ → ۰۲) | **انجام‌شده** | ۰۲ §۵.۲۱ بند ۵ (`rehearsal_companies` جدا، شمارش هم‌شکل سقف، `meter.sms_security_parts`) |
| `deploy/ci/secdef-allowlist.toml` (یکپارچه‌ساز → ۰۱) | **انجام‌شده** | فایل در مخزن (۳۱ تابع) + آینهٔ تازهٔ `deploy/ci/read-only-allowlist.toml` (۱۷ ردیف)؛ آزمون‌های A5.secdef_allowlist_file_mirrors و A9.read_only_allowlist_file_mirrors (با فایل دست‌کاری‌شده قرمز می‌شوند) |
| `treasury.depends_on += tax` در ۰۱ (جدول، نمودار، import-linter) | پیش‌تر انجام‌شده | ۰۱ §۵-۱ و §۵-۲ |
| D3-1 و D3-2 در متن ۰۱؛ پروفایل `migration-sandbox` (08:CR-MG32) | **انجام‌شده** | ۰۱ §۵-۱۲-۲ (سرویس و پروفایل اختیاری، آیتم بستهٔ آفلاین، بررسی منابع `hkctl`) |
| مالک بخش ۱۱ گزارش | **مالک تعیین شد** | مالک بخش ۰۳؛ ۰۱ §۱۳ و سرآیند `run_all.sh`؛ خود سند هنوز نوشته نشده (پیش از انجماد v1) |
| ۳۷ بازماندهٔ جهش treasury_pos | پیش‌تر انجام‌شده | اجرای دوبارهٔ `run_all.sh mutation:treasury_pos` روی فایل فعلی: **۲۱۱ از ۲۱۱ کشته**، بی هیچ `MUT_ALLOW` |
| A1، C2 (CR-T24)، T21، T33 (یکپارچه‌ساز و همه) | **انجام‌شده / پیش‌تر انجام‌شده** | A1: `core.tenant_write_allowlist` در فهرست سراسری؛ C2: سند دستی ledger روی 1201 پیشاپیش رد (`HK_LEDGER_CONTROL_ACCOUNT`) و رانش از سند `sales` بی قلم باز کشف می‌شود؛ T21 (۱۰) و T33 (۰۸) را مالکان پیش‌تر اصلاح کرده بودند |
| C4 و B2.5 کاوش ۸ با `HK_POS_TICKET_SALES_LINK` (۰۵) | پیش‌تر برطرف | در هارنس فعلی سبزند |
| CHECK `petty_line_vat_credit` با `vendor_party_id` و FK سه‌ستونی تنخواه (۰۷ → ۰۶، یکپارچه‌ساز) | **انجام‌شده** | 40 (قید بازتعریف idempotent؛ آزمون T37) و 99 (FK `(tenant_id, tax_purchase_entry_id, id) → (tenant_id, id, source_line_id)`؛ آزمون C8) |
| سری دستگاه پیشونددار و حوزهٔ نوشتن `pos.sync.push` (۰۲ → ۰۶) | پیش‌تر انجام‌شده | CHECK و `number_series_device_pattern_uniq` در ۰۲؛ ردیف‌های فهرست مجاز؛ ۰۶ D-T35/D-T37 |
| CR-C25 فرمول برگشت صندوق (۰۵ → ۰۶) | **انجام‌شده** | تابع مشترک `sales.return_discount_share` (که `invoice_verify` به کار می‌برد)، بردار `sql/tests/pricing_returns_v1.json`، آزمون 30 T95؛ ۰۶ قرارداد دستگاه |
| قلاب بستن دوره pos و سند تعدیل غیرنقدی شخص (۰۳ → ۰۶) | پیش‌تر انجام‌شده / **مستند شد** | `PeriodCloseHook`/`YearEndHook` (CR-T22)؛ ۰۶ فهرست سندهای غیرنقدی (سوخت مطالبات، تهاتر، طبقه‌بندی، برگ ۰۵) |
| CR-CMP-29 فیلدهای snapshot (۰۷ → ۰۵، ۰۶) | **انجام‌شده** | ۰۷ `SalesTaxSnapshot` (`number_issued_id`، `gl_booking`، `gl_date`) و ۰۶ `PosTaxData` |
| CR-C26 قرارداد withdraw و کلید چیدمان رسمی (۰۵ → ۰۷) | **انجام‌شده** | ۰۷ §۵ `withdraw`؛ کلید `tax.moadian.instruction_version` تأیید شد |
| CR-C27 نگاشت T12b (۰۵ → ۰۸) | **انجام‌شده** | ۰۸ قرارداد `serial_history` با ستون‌های خواسته‌شده |
| بستهٔ `retail_apparel` و `apply_coa_extension` (۰۳، ۰۴ → ۰۵) | **انجام‌شده** | ۰۵ §۵-۱۱ (گروه‌های `SHOES`/`APPAREL`، اعمال در همان تراکنش) |
| درج موقت کلیدهای اقساط در 30 (۰۳ → ۰۵) | پیش‌تر انجام‌شده | در فایل نیست |
| `inventory.assert_gl_amounts` از ویوی منتشرشده (۰۳ → ۰۵) | **انجام‌شده** | `ledger.v_journal_line`؛ آزمون T95 |
| `core.internal.tenant_isolation` در ۰۵ و چاپ برچسب از رسید (۰۴ → ۰۵) | **انجام‌شده** | ۰۵ §۵ `ReceiptService.print_labels` و نام R-ERR |
| ۱۰: کلاس `assistant_conversation` با سقف ۳۶۵ روز و دروازهٔ شرکت آزمایشی | پیش‌تر انجام‌شده | 80 (`max_period`، `HK_AST_REHEARSAL_COMPANY`؛ T24) |
| نقش اختیاری `hk_policy_sync` (C-AS-23) | **به تعویق (v1.1)** | تصمیم مالک ۱۰ (§۱۰)؛ ستون‌های سیاست از سند امضاشده تولید می‌شوند، پس نقش جدا فقط دفاع لایهٔ دوم است؛ هنگام اجرا: نقش در 00 و GRANT در 80 |
| یادداشت `supersedes` بردار اثرانگشت، CR-MG30، CR-MG31، CR-PLT-19، مسیر آزمون کاتالوگ uplink | **انجام‌شده** | `assistant_fingerprint_v2.json`؛ ۰۸ §۱۳؛ ۰۹ §۱۳؛ ۰۹ INV-PCTL-14 |
| ReminderPreview.delivery (C-AS-25، v1.1) | **مستند شد** | ۰۶ §۵ `PartyReminderService.preview` |
| جریان سرتاسری مستأجر فقط‌خواندنی و `source_number_issued_id` در جریان‌های C (اختیاری) | **به تعویق** | سدهای پایگاه داده را 40 T40، 10 T30 و 99 C4 می‌سنجند؛ جریان سرتاسری آزمون یکپارچهٔ پایتون (`test_read_only_pos.py`) است |
| 40 روی کپی پایگاه یکپارچه (`INTEGRATED_TESTS=1`) | پیش‌تر برطرف | روی پایگاه یکپارچهٔ فعلی سبز است |

## نتیجهٔ هارنس (`PREFIX=rc1 docs/design/sql/run_all.sh`، آشتی نهایی دور ۱)

- **(a) زنجیرهٔ مستقل هر بخش:** هر ۹ بخش دارای SQL سبز است. ledger اکنون روی `00 → 10 → 20` (و روی `00 → 20` با `HK_PREREQ` می‌ایستد)، masterdata روی `00 → 10 → 25` بی shim؛ اعمال دوبارهٔ `70_platform.sql` سبز است.
- **(b) پایگاه یکپارچه:** زنجیرهٔ 00 تا 80 و `99_cross_fk.sql` سبز (خودآزمایی `HK_XFK_DAG` صفر)؛ `core.security_lint()` و lint تکمیلی هارنس صفر. `tests/99_integration_test.sql`: **۱۵۰ از ۱۵۰ بررسی سبز** (افزوده‌های این دور: A1 فهرست سراسری حصار نوشتن، A5.secdef_allowlist_file_mirrors، A9.read_only_allowlist_file_mirrors، C2 سد پیشاپیش سند دستی و رانش از ماژول مجاز، C8 FK سه‌ستونی «همان سطر»).
- **(c) ترتیب دوم:** `00,10,25,20,…,99` سبز.
- **(d) idempotency:** اعمال دوبارهٔ همهٔ فایل‌ها روی پایگاه یکپارچه و lint دوباره سبز.
- **جدول:** PASS=78، FAIL=0، SKIP=0.
- **کپی پایگاه یکپارچه (`INTEGRATED_TESTS=1`):** آزمون 40 روی پایگاه یکپارچه سبز است (پیش‌تر در سطر ۱۴۷۴ می‌شکست).
- **(f) جهش نگهبان** (`PREFIX=rc1m run_all.sh mutation`، اجرای جدا روی همین فایل‌ها): core **۱۸۳ از ۱۹۱ کشته**، ۸ بازمانده همان ۸ موردِ مستند ۰۲ §۹.۱ در `MUT_ALLOW` ⇒ سبز؛ treasury_pos **۲۱۱ از ۲۱۱ کشته** بی هیچ `MUT_ALLOW` ⇒ سبز (۳۷ بازماندهٔ گزارش‌شدهٔ پیشین را مالک ۰۶ پیش از این دور با آزمون کشته بود).

## نتیجهٔ هارنس پس از دور چهارم (۲ دی ۱۴۰۵)

- **`PREFIX=gr run_all.sh`:** PASS=78، FAIL=0، SKIP=0.
- **`PREFIX=grm run_all.sh mutation`:** core **۱۸۸ از ۱۹۶ کشته** (همان ۸ بازماندهٔ مستند ۰۲ §۹.۱ در `MUT_ALLOW`)، treasury_pos **۲۲۰ از ۲۲۰**، commerce **۲۶۹ از ۲۶۹**؛ دو بخش آخر بی `MUT_ALLOW`.
- **رفع‌های این گام:** ردیف شرطی `core.alembic_version` در فهرست مجاز A1 آزمون 99 (01:C-14)؛ نویسه‌های نامرئی خام در الگوهای `80_assistant.sql` با escape نوشته شدند، بی تغییر رفتار.
