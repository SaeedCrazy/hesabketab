-- =====================================================================
-- حساب‌کتاب — tests/99_integration_test.sql   (مالک: یکپارچه‌ساز، بخش ۲)
-- آزمون یکپارچهٔ صفحهٔ داده: روی پایگاه کامل 00→10→20→25→30→40→50→60→80→99_cross_fk اجرا می‌شود
-- (run_all.sh گام b؛ پیش از گام idempotency). هر بخش دیگر فقط زنجیرهٔ خودش را می‌آزماید؛ این فایل
-- قراردادهای «بین» بخش‌ها را روی SQL واقعی همهٔ بخش‌ها می‌سنجد.
--
-- اجرا (از ریشهٔ مخزن):
--   export PGPASSWORD=postgres
--   PREFIX=it2_ docs/design/sql/run_all.sh integrated            # یا: psql -d <db> -f docs/design/sql/tests/99_integration_test.sql
--
-- نقش‌ها در هر بخش:
--   بخش ۰ (زیرساخت)   postgres: جدول نتیجه public.it_result، کلیدهای fixture public.it_key و کمک‌تابع‌ها (SECURITY INVOKER).
--   بخش A (lint سراسری) postgres فقط کاتالوگ را می‌خواند؛ دسترسی نقش‌ها با has_*_privilege('hk_app'|'hk_readonly', …) سنجیده
--                      می‌شود. هر lint فهرست اشیای خاطی را در پیام شکست می‌آورد.
--   بخش B.1 (fixture)   postgres: دو مستأجر A و B، شرکت، شعبه، کاربر، عضویت، دستگاه، سری شماره، اشخاص، کالا، انبار
--                      (همان چیزی که پنل مالک/provisioning و ماژول‌های پایه می‌سازند).
--   بخش C (جریان‌ها)    hk_app با SET ROLE؛ هر DO block یک تراکنش است و مستأجر را با
--                      set_config('app.tenant_id', …, true) تنظیم می‌کند. جریان‌ها برای هر دو مستأجر اجرا می‌شوند تا
--                      دادهٔ B هم برای بخش B وجود داشته باشد. هر جا طرح تابع SQL مستند دارد همان صدا زده می‌شود
--                      (ledger.provision_tenant/apply_coa_template/resolve_account/reverse_journal/trial_balance/
--                      check_control_accounts، core.number_next/number_record_external، treasury.subledger_*، …)؛
--                      وگرنه «همان ردیف‌هایی که سرویس پایتون مستند درج می‌کند» درج می‌شود (در توضیح هر گام نام سرویس آمده).
--   بخش B.2 (نشت)      hk_app (و hk_readonly): بررسی پویا روی همهٔ جدول‌های مستأجری از کاتالوگ: دیدن ردیف مستأجر دیگر،
--                      درج با tenant_id دیگر، UPDATE/DELETE ردیف مستأجر دیگر، FK ترکیبی به والد مستأجر دیگر، رفتار بدون
--                      مستأجر، و جدول‌های سطح قلمرو (R-USER). پیش از آن postgres برای هر جدولی که جریان‌ها ردیف B نساخته‌اند
--                      یک ردیف ترکیبی B در حالت replica درج می‌کند (فقط برای کاوش؛ پس از B.2 پاک می‌شود). جدول‌هایی که مولد
--                      ساده CHECKشان را برآورده نمی‌کند «fixture ناممکن»‌اند و فهرستشان در گزارش پوشش چاپ می‌شود؛ آن‌ها فقط
--                      با lint ایستای A1 (policy استاندارد روی همه، هیچ policy مجاز بی‌مستأجر) و کاوش درج B2.2/B2.4 پوشش دارند.
--   ترتیب فایل: ۰ → A → B.1 → C → B.2 → گزارش (B.2 پس از C می‌آید تا روی دادهٔ واقعی جریان‌ها اجرا شود).
--
-- سیاست شکست: هر بررسی در public.it_result ثبت می‌شود (PASS/FAIL + شناسهٔ یافته + مسئول). وقتی یک جریان به‌خاطر
-- ناهمخوانی قرارداد بین دو بخش اجرا نمی‌شود، تلاش مستند در زیرتراکنش برگشتی انجام و یافته ثبت می‌شود. هیچ «راه گریزی»
-- نمانده است: جریان‌ها قرارداد فعلی بخش‌ها را دقیقاً دنبال می‌کنند — دو سند فروش/خرید و موجودی (CR-C23، RV-IT2-01)،
-- source_event چک lower(code):seq (RV-IT2-05)، payload امضاشدهٔ رسید (RV-TP-21) و شمارهٔ رسید = شمارهٔ فاکتور (D3-6، RV-IT2-06).
-- کاوش‌های منفی کد خطای دقیق را می‌سنجند (R-QUALITY).
-- در پایان جدول کامل چاپ می‌شود؛ اگر حتی یک FAIL باشد «TEST FAILED» و کد خروج ≠ ۰. هیچ allowlistی برای یافته‌ها
-- نیست: هارنس تا رفع آن‌ها قرمز می‌ماند (همان سیاست RV-IT-01 در بخش ۱).
-- خروجی موفق: «ALL 99_integration TESTS PASSED».
--
-- شناسهٔ یافته‌ها: RV-IT2-NN (پاسخ ساخت‌یافتهٔ یکپارچه‌ساز بخش ۲)؛ RV-IT-NN مال بخش ۱ است.
-- =====================================================================
\set ON_ERROR_STOP 1
\set QUIET 1
SET client_min_messages = warning;
RESET ROLE;

-- =====================================================================
-- بخش ۰: زیرساخت آزمون (postgres)
-- =====================================================================
DROP TABLE IF EXISTS public.it_result;
CREATE TABLE public.it_result (
  seq      bigserial PRIMARY KEY,
  part     text NOT NULL,
  check_id text NOT NULL,
  ok       boolean NOT NULL,
  finding  text,          -- RV-IT2-NN وقتی شکست یک یافتهٔ ثبت‌شده است
  owner    text,          -- بخش مسئول رفع
  detail   text
);
DROP TABLE IF EXISTS public.it_key;
CREATE TABLE public.it_key (name text PRIMARY KEY, id uuid NOT NULL);
GRANT SELECT, INSERT ON public.it_result TO hk_app, hk_readonly;
GRANT USAGE ON SEQUENCE public.it_result_seq_seq TO hk_app, hk_readonly;
GRANT SELECT, INSERT, UPDATE ON public.it_key TO hk_app;
GRANT SELECT ON public.it_key TO hk_readonly;

-- ثبت نتیجهٔ یک بررسی
CREATE OR REPLACE FUNCTION public.it_rec(p_part text, p_check text, p_ok boolean, p_detail text DEFAULT NULL,
                                         p_finding text DEFAULT NULL, p_owner text DEFAULT NULL) RETURNS boolean
LANGUAGE sql AS $$
  INSERT INTO public.it_result (part, check_id, ok, finding, owner, detail)
  VALUES (p_part, p_check, coalesce(p_ok, false),
          CASE WHEN coalesce(p_ok, false) THEN NULL ELSE p_finding END,
          CASE WHEN coalesce(p_ok, false) THEN NULL ELSE p_owner END,
          CASE WHEN coalesce(p_ok, false) THEN NULL ELSE left(p_detail, 4000) END)
  RETURNING ok
$$;

-- اجرای SQL در زیرتراکنش (تریگرهای deferred همان‌جا)؛ برمی‌گرداند NULL اگر موفق شد، وگرنه 'SQLSTATE: پیام'
CREATE OR REPLACE FUNCTION public.it_try(p_sql text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE v_state text; v_msg text;
BEGIN
  BEGIN
    EXECUTE p_sql;
    EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
    EXECUTE 'SET CONSTRAINTS ALL DEFERRED';
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_msg = MESSAGE_TEXT;
    RETURN v_state || ': ' || v_msg;
  END;
  RETURN NULL;
END $$;

-- اجرای SQL و برگرداندن همیشگی (rollback) — برای «باید شکست بخورد» و «تا اینجا اجرا شد»
CREATE OR REPLACE FUNCTION public.it_try_rollback(p_sql text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE v_state text; v_msg text;
BEGIN
  BEGIN
    EXECUTE p_sql;
    EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
    RAISE EXCEPTION 'IT_ROLLBACK_OK';
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_msg = MESSAGE_TEXT;
    IF v_msg = 'IT_ROLLBACK_OK' THEN RETURN NULL; END IF;
    RETURN v_state || ': ' || v_msg;
  END;
END $$;

CREATE OR REPLACE FUNCTION public.it_k(p_name text) RETURNS uuid
LANGUAGE sql STABLE AS $$ SELECT id FROM public.it_key WHERE name = p_name $$;

-- زمینهٔ مستأجر و کاربر (فقط همین تراکنش). '' = بدون مستأجر.
CREATE OR REPLACE FUNCTION public.it_ctx(p_tenant text) RETURNS void
LANGUAGE sql AS $$
  SELECT set_config('app.tenant_id', coalesce((SELECT id::text FROM public.it_key WHERE name = p_tenant || '.T'), ''), true),
         set_config('app.user_id',   coalesce((SELECT id::text FROM public.it_key WHERE name = p_tenant || '.U1'), ''), true);
$$;

-- اسکیماهای صفحهٔ داده = همهٔ اسکیماهای غیرسیستمی جز public (از کاتالوگ؛ اسکیمای تازهٔ هر بخش خودکار پوشش می‌گیرد)
CREATE OR REPLACE FUNCTION public.it_dp_schemas() RETURNS TABLE (oid oid, nspname name)
LANGUAGE sql STABLE AS $$
  SELECT n.oid, n.nspname FROM pg_namespace n
   WHERE n.nspname NOT IN ('pg_catalog','information_schema','public','pg_toast') AND n.nspname NOT LIKE 'pg\_%'
$$;
CREATE OR REPLACE FUNCTION public.it_tenant_tables() RETURNS TABLE (rel regclass, nspname name, relname name)
LANGUAGE sql STABLE AS $$
  SELECT c.oid::regclass, s.nspname, c.relname
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
   WHERE c.relkind IN ('r','p') AND NOT c.relispartition
     AND EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
$$;
-- بخش مسئول هر اسکیما (برای ستون owner گزارش)
CREATE OR REPLACE FUNCTION public.it_owner(p_schema text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_schema WHEN 'core' THEN 'core' WHEN 'ledger' THEN 'ledger' WHEN 'parties' THEN 'masterdata' WHEN 'catalog' THEN 'masterdata'
         WHEN 'ref' THEN 'masterdata' WHEN 'inventory' THEN 'commerce' WHEN 'sales' THEN 'commerce' WHEN 'purchase' THEN 'commerce'
         WHEN 'treasury' THEN 'treasury_pos' WHEN 'pos' THEN 'treasury_pos' WHEN 'tax' THEN 'compliance' WHEN 'payroll' THEN 'compliance'
         WHEN 'assets' THEN 'compliance' WHEN 'rules' THEN 'compliance' WHEN 'migration' THEN 'migration' WHEN 'assistant' THEN 'assistant'
         ELSE 'integration' END
$$;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO hk_app, hk_readonly;

-- =====================================================================
-- بخش A: lint سراسری روی همهٔ اسکیماهای صفحهٔ داده (postgres؛ فقط کاتالوگ)
-- =====================================================================

-- ---------- A1: جدول مستأجری = RLS روشن و اجباری + policy + UNIQUE (tenant_id, id)؛ policyهای مجاز؛ جدول بی‌tenant ----------
DO $$
DECLARE v text;
BEGIN
  SELECT string_agg(rel::text, ', ' ORDER BY rel::text) INTO v FROM public.it_tenant_tables() t
    JOIN pg_class c ON c.oid = t.rel WHERE NOT c.relrowsecurity OR NOT c.relforcerowsecurity;
  PERFORM it_rec('A', 'A1.rls_enabled_and_forced', v IS NULL, 'tenant tables without ENABLE+FORCE RLS: ' || v);

  SELECT string_agg(rel::text, ', ' ORDER BY rel::text) INTO v FROM public.it_tenant_tables() t
   WHERE NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = t.rel);
  PERFORM it_rec('A', 'A1.rls_has_policy', v IS NULL, 'tenant tables without any policy: ' || v);

  -- هر جدول مستأجری policy استاندارد tenant_isolation دارد (FOR ALL، USING و WITH CHECK = tenant_id = core.current_tenant_id())
  SELECT string_agg(rel::text, ', ' ORDER BY rel::text) INTO v FROM public.it_tenant_tables() t
   WHERE NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = t.rel AND p.polcmd = '*' AND p.polpermissive
                       AND pg_get_expr(p.polqual, p.polrelid) = '(tenant_id = core.current_tenant_id())'
                       AND pg_get_expr(p.polwithcheck, p.polrelid) = '(tenant_id = core.current_tenant_id())');
  PERFORM it_rec('A', 'A1.rls_standard_tenant_policy', v IS NULL, 'tenant tables without the standard tenant_isolation policy: ' || v);

  -- policy مجاز (permissive) دیگری که به hk_app/hk_readonly/PUBLIC اعمال شود و به مستأجر محدود نباشد = نشت (OR می‌شود)
  -- allowlist: core.tenant_membership.member_self_select — کاربر عضویت‌های خودش را در همهٔ مستأجرها می‌بیند (02 INV-IAM-02، R-USER)
  SELECT string_agg(p.polrelid::regclass || '.' || p.polname, ', ' ORDER BY 1) INTO v
    FROM pg_policy p JOIN public.it_tenant_tables() t ON t.rel = p.polrelid
   WHERE p.polpermissive
     AND (0 = ANY (p.polroles) OR (SELECT oid FROM pg_roles WHERE rolname = 'hk_app') = ANY (p.polroles)
          OR (SELECT oid FROM pg_roles WHERE rolname = 'hk_readonly') = ANY (p.polroles))
     AND NOT (coalesce(pg_get_expr(p.polqual, p.polrelid), '(tenant_id = core.current_tenant_id())') = '(tenant_id = core.current_tenant_id())'
          AND coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '(tenant_id = core.current_tenant_id())') = '(tenant_id = core.current_tenant_id())')
     AND (p.polrelid::regclass::text, p.polname) NOT IN (('core.tenant_membership', 'member_self_select'));
  PERFORM it_rec('A', 'A1.no_unscoped_permissive_policy', v IS NULL, 'permissive policies for app roles not scoped to the tenant: ' || v);

  -- UNIQUE (tenant_id, id) (یا PRIMARY KEY (tenant_id, id)، R-PK)، نه جزئی
  SELECT string_agg(rel::text, ', ' ORDER BY rel::text) INTO v FROM public.it_tenant_tables() t
   WHERE EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = t.rel AND a.attname = 'id' AND NOT a.attisdropped)
     AND NOT EXISTS (
       SELECT 1 FROM pg_index i
        WHERE i.indrelid = t.rel AND i.indisunique AND i.indisvalid AND i.indpred IS NULL AND i.indnatts = 2 AND i.indnkeyatts = 2
          AND (SELECT array_agg(a.attname::text ORDER BY a.attname) FROM pg_attribute a
                WHERE a.attrelid = t.rel AND a.attnum = ANY (i.indkey)) = ARRAY['id','tenant_id']);
  PERFORM it_rec('A', 'A1.unique_tenant_id_id', v IS NULL, 'tenant tables with id but no UNIQUE (tenant_id, id): ' || v);

  -- جدول بدون tenant_id بیرون از ref فقط با دلیل (سطح قلمرو یا کاتالوگ سراسری)
  CREATE TEMP TABLE it_nontenant_allow (rel text PRIMARY KEY, reason text NOT NULL) ON COMMIT DROP;
  INSERT INTO it_nontenant_allow VALUES
    ('core.tenant', 'ریشهٔ مستأجر؛ RLS روی id (00_foundation)'),
    ('core.app_user', 'R-USER: کاربر سطح قلمرو، RLS کاربرمحور (02 §13.4)'),
    ('core.user_login_identifier', 'R-USER'), ('core.user_credential', 'R-USER'), ('core.user_recovery_code', 'R-USER'),
    ('core.user_session', 'R-USER'), ('core.otp_challenge', 'R-USER'), ('core.auth_event', 'R-USER: لاگ امنیتی قلمرو'),
    ('core.rate_limit_counter', '02 §4: UNLOGGED، کلید scope:sha256 بدون دادهٔ مستأجر'),
    ('core.deployment_info', '02 §4: تک‌ردیف نصب'), ('core.system_task_run', '02 §4: کار سیستمی hk_dispatcher'),
    ('core.job_queue', 'کاتالوگ'), ('core.event_subscriber', 'کاتالوگ'), ('core.event_subscription', 'کاتالوگ'),
    ('core.permission', 'کاتالوگ'), ('core.role_template', 'کاتالوگ'), ('core.role_template_permission', 'کاتالوگ'),
    ('core.field_guard', 'کاتالوگ'), ('core.setting_def', 'کاتالوگ'), ('core.custom_field_entity', 'کاتالوگ'),
    ('core.notification_category', 'کاتالوگ'), ('core.notification_template_def', 'کاتالوگ'),
    ('core.export_table_registry', 'کاتالوگ'), ('core.retention_class', 'کاتالوگ'),
    ('core.outbox_claim_cursor', '02 RV-X4-03: مکان‌نمای برداشت outbox، فقط hk_dispatcher؛ بدون دادهٔ مستأجر'),
    ('core.print_model', 'کاتالوگ کدمحور (02 قالب چاپ)'), ('core.print_template_def', 'کاتالوگ کدمحور (02 قالب چاپ)'),
    ('core.tenant_write_allowlist', 'کاتالوگ سراسری حصار نوشتن مستأجر غیرفعال (01 §4-5-ج، RV-ARCH-07)؛ نقش‌های زمان اجرا فقط SELECT'),
    ('ledger.journal_type', 'کاتالوگ'), ('ledger.posting_key', 'کاتالوگ'), ('ledger.dimension_type_catalog', 'کاتالوگ'),
    ('ledger.coa_template', 'دادهٔ استاندارد R-STDDATA'), ('ledger.coa_template_account', 'R-STDDATA'),
    ('ledger.coa_template_posting_rule', 'R-STDDATA'), ('ledger.subledger_source', 'کاتالوگ'),
    ('ledger.report_template', 'R-STDDATA'), ('ledger.report_template_row', 'R-STDDATA'),
    ('treasury.cheque_state', 'کاتالوگ'), ('treasury.cheque_transition', 'کاتالوگ'), ('treasury.gateway_provider', 'کاتالوگ'),
    ('treasury.statement_header_synonym', 'کاتالوگ'), ('treasury.statement_keyword', 'کاتالوگ'),
    ('treasury.statement_profile_global', 'کاتالوگ'), ('pos.command_type', 'کاتالوگ'),
    ('rules.param_def', 'بستهٔ قواعد سراسری'), ('rules.package', 'بستهٔ قواعد'), ('rules.param_value', 'بستهٔ قواعد'),
    ('rules.golden_test', 'بستهٔ قواعد'), ('rules.golden_run', 'بستهٔ قواعد'), ('rules.package_event', 'بستهٔ قواعد'),
    ('rules.obligation_def', 'بستهٔ قواعد'), ('rules.tax_category', 'بستهٔ قواعد'), ('rules.industry_pack', 'R-STDDATA'),
    ('rules.industry_pack_version', 'R-STDDATA'), ('payroll.statutory_class', 'کاتالوگ'),
    ('migration.source_system', 'کاتالوگ'), ('migration.profile', 'کاتالوگ'), ('migration.header_synonym', 'کاتالوگ'),
    ('migration.template_column', 'کاتالوگ'), ('migration.issue_code', 'کاتالوگ'), ('migration.partition_rule', 'کاتالوگ'),
    ('assistant.data_class', 'کاتالوگ'), ('assistant.purpose', 'کاتالوگ'), ('assistant.proposal_kind', 'کاتالوگ'),
    ('assistant.tool', 'کاتالوگ'), ('assistant.tool_permission', 'کاتالوگ'), ('assistant.prompt_suggestion', 'کاتالوگ');
  -- فقط در پایگاه ساختهٔ «hk migrate» هست (01:C-14؛ ADR 0003). ردیف شرطی است تا نبودن هر جدول دیگر این فهرست هنوز خطا باشد.
  INSERT INTO it_nontenant_allow
  SELECT 'core.alembic_version', 'D-14: جدول نسخهٔ Alembic؛ مالک hk_migrator؛ بی GRANT نقش زمان اجرا'
   WHERE to_regclass('core.alembic_version') IS NOT NULL;
  SELECT string_agg(c.oid::regclass::text, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
   WHERE c.relkind IN ('r','p') AND s.nspname <> 'ref'
     AND NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped)
     AND c.oid::regclass::text NOT IN (SELECT rel FROM it_nontenant_allow);
  PERFORM it_rec('A', 'A1.non_tenant_tables_allowlisted', v IS NULL, 'tables without tenant_id outside ref and not allowlisted: ' || v);

  -- کاتالوگ سراسری (غیر R-USER) برای hk_app/hk_readonly فقط‌خواندنی است؛ نوشتن آن = اثر روی همهٔ مستأجرها
  SELECT string_agg(a.rel || ':' || r.rolname, ', ' ORDER BY 1) INTO v
    FROM it_nontenant_allow a CROSS JOIN (VALUES ('hk_app'), ('hk_readonly')) r(rolname)
   WHERE a.rel NOT IN ('core.tenant','core.app_user','core.user_login_identifier','core.user_credential','core.user_recovery_code',
                       'core.user_session','core.otp_challenge','core.auth_event','core.rate_limit_counter','core.deployment_info')
     AND (has_table_privilege(r.rolname, a.rel, 'INSERT') OR has_any_column_privilege(r.rolname, a.rel, 'UPDATE')
          OR has_table_privilege(r.rolname, a.rel, 'DELETE') OR has_table_privilege(r.rolname, a.rel, 'TRUNCATE'));
  PERFORM it_rec('A', 'A1.global_catalogs_read_only', v IS NULL, 'global catalog tables writable by a runtime role: ' || v);
  SELECT string_agg(c.oid::regclass || ':' || r.rolname, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'ref'
    CROSS JOIN (VALUES ('hk_app'), ('hk_readonly')) r(rolname)
   WHERE c.relkind IN ('r','p')
     AND (has_table_privilege(r.rolname, c.oid, 'INSERT') OR has_any_column_privilege(r.rolname, c.oid, 'UPDATE')
          OR has_table_privilege(r.rolname, c.oid, 'DELETE') OR has_table_privilege(r.rolname, c.oid, 'TRUNCATE'));
  PERFORM it_rec('A', 'A1.ref_read_only', v IS NULL, 'ref tables writable by a runtime role (R-REF): ' || v);
END $$;

-- ---------- A2: هر FK بین دو جدول مستأجری tenant_id را با tenant_id والد جفت می‌کند ----------
DO $$
DECLARE v text;
BEGIN
  SELECT string_agg(con.conrelid::regclass || '/' || con.conname || ' -> ' || con.confrelid::regclass, ', ' ORDER BY 1) INTO v
    FROM pg_constraint con
    JOIN public.it_tenant_tables() s ON s.rel = con.conrelid
    JOIN public.it_tenant_tables() d ON d.rel = con.confrelid
   WHERE con.contype = 'f'
     AND NOT EXISTS (SELECT 1 FROM unnest(con.conkey, con.confkey) AS u(k, fk)
                      WHERE k  = (SELECT attnum FROM pg_attribute WHERE attrelid = con.conrelid  AND attname = 'tenant_id')
                        AND fk = (SELECT attnum FROM pg_attribute WHERE attrelid = con.confrelid AND attname = 'tenant_id'));
  PERFORM it_rec('A', 'A2.fk_tenant_composite', v IS NULL, 'FKs between tenant tables that do not pair tenant_id with tenant_id: ' || v);
  SELECT string_agg(con.conrelid::regclass || '/' || con.conname, ', ' ORDER BY 1) INTO v
    FROM pg_constraint con WHERE con.contype = 'f' AND NOT con.convalidated;
  PERFORM it_rec('A', 'A2.fk_all_validated', v IS NULL, 'NOT VALID foreign keys: ' || v);
  -- جدول مستأجری فقط با tenant_id به core.tenant اشاره می‌کند
  SELECT string_agg(con.conrelid::regclass || '/' || con.conname, ', ' ORDER BY 1) INTO v
    FROM pg_constraint con JOIN public.it_tenant_tables() s ON s.rel = con.conrelid
   WHERE con.contype = 'f' AND con.confrelid = 'core.tenant'::regclass
     AND con.conkey <> ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = con.conrelid AND attname = 'tenant_id')]::int2[];
  PERFORM it_rec('A', 'A2.fk_to_tenant_only_via_tenant_id', v IS NULL, 'tenant tables referencing core.tenant through another column: ' || v);
END $$;

-- ---------- A2-DAG: هر FK بین‌اسکیمایی در depends_on جدول ۰۱ §۵-۱ است یا استثنای برچسب‌دار پذیرفته (RV-ARCH-08) ----------
-- مقایسهٔ شمارهٔ لایه کافی نبود: یال هم‌لایه (چرخهٔ inventory↔tax) و یال رو به پایینِ اعلام‌نشده (treasury→catalog،
-- pos→ledger) از خودآزمایی قدیم 99 می‌گذشت. این بررسی‌ها تابع پایه core.xfk_dag_violations() را می‌سنجند که خودآزمایی
-- 99 (HK_XFK_DAG) هم صدا می‌زند.
DO $$
DECLARE v text; v2 text;
BEGIN
  IF to_regprocedure('core.xfk_dag_violations()') IS NULL OR to_regprocedure('core.module_registry()') IS NULL THEN
    PERFORM it_rec('A', 'A2.cross_schema_fks_follow_dag', false,
                   'core.module_registry()/core.xfk_dag_violations() missing from 00_foundation.sql', 'RV-ARCH-08', 'integration');
    RETURN;
  END IF;
  -- (۱) پایگاه یکپارچه: صفر FK بیرون از DAG بدون برچسب
  SELECT string_agg(x.from_table || '/' || x.conname || ' -> ' || x.to_table || ' [' || x.problem || ']', ', '
                    ORDER BY x.from_table::text, x.conname) INTO v
    FROM core.xfk_dag_violations() x;
  PERFORM it_rec('A', 'A2.cross_schema_fks_follow_dag', v IS NULL,
                 'cross-schema FKs outside 01 §5-1 depends_on without HK_DAG_EXCEPTION: ' || v, 'RV-ARCH-08', 'integration');

  -- (۲) رجیستری با اسکیماهای واقعی برابر است (اسکیمای تازه بدون ردیف DAG = ماژول بدون ADR)
  SELECT string_agg(s.nspname, ', ' ORDER BY s.nspname) INTO v
    FROM public.it_dp_schemas() s WHERE NOT EXISTS (SELECT 1 FROM core.module_registry() m WHERE m.module = s.nspname::text);
  SELECT string_agg(m.module, ', ' ORDER BY m.module) INTO v2
    FROM core.module_registry() m WHERE to_regnamespace(m.module) IS NULL;
  PERFORM it_rec('A', 'A2.dag_registry_matches_schemas', v IS NULL AND v2 IS NULL,
                 'schemas without a module_registry row: ' || coalesce(v, '-') || '; registry modules without a schema: ' || coalesce(v2, '-'),
                 'RV-ARCH-08', 'integration');

  -- (۳) خود رجیستری DAG است: هر وابستگی ثبت‌شده است، به لایهٔ هم‌سطح یا پایین‌تر می‌رود، و هیچ چرخه‌ای نیست
  WITH RECURSIVE e AS (
    SELECT m.module AS src, d AS dst FROM core.module_registry() m, unnest(m.depends_on) d
  ), reach(src, dst, path) AS (
    SELECT src, dst, ARRAY[src, dst] FROM e
    UNION ALL
    SELECT r.src, e.dst, r.path || e.dst FROM reach r JOIN e ON e.src = r.dst WHERE NOT e.dst = ANY (r.path)
  )
  SELECT string_agg(p, '; ' ORDER BY p) INTO v FROM (
    SELECT 'unregistered dependency ' || e.src || '->' || e.dst AS p FROM e
     WHERE NOT EXISTS (SELECT 1 FROM core.module_registry() m WHERE m.module = e.dst)
    UNION ALL
    SELECT 'upward dependency ' || e.src || '->' || e.dst FROM e
      JOIN core.module_registry() ms ON ms.module = e.src JOIN core.module_registry() md ON md.module = e.dst
     WHERE md.layer > ms.layer
    UNION ALL
    SELECT DISTINCT 'cycle at ' || r.src FROM reach r JOIN e ON e.src = r.dst AND e.dst = r.src
  ) q;
  PERFORM it_rec('A', 'A2.dag_registry_is_layered_dag', v IS NULL, v, 'RV-ARCH-08', 'integration');

  -- (۴) هر برچسب HK_DAG_EXCEPTION یک استثنای پذیرفتهٔ change-requests.md (R-XFK بند ۵) است و هر استثنای پذیرفته
  --     برچسب خورده است؛ بخشی نمی‌تواند با برچسب زدن به FK خودش از lint بگذرد.
  WITH accepted(src, dst) AS (VALUES
    ('core.role_assignment_scope', 'inventory.warehouse'), ('core.role_assignment_scope', 'treasury.cash_box'),
    ('core.role_assignment_scope', 'pos.terminal'),        ('core.role_assignment_scope', 'ledger.dimension_value'),
    ('rules.param_override', 'payroll.workshop'),
    ('tax.invoice', 'sales.invoice'), ('tax.invoice_issue_line', 'sales.invoice_line'),
    ('assets.disposal', 'sales.invoice'),
    ('pos.cash_movement', 'ledger.posting_key')
  ), labelled AS (
    SELECT c.conrelid::regclass::text AS src, c.confrelid::regclass::text AS dst, c.conname
      FROM pg_constraint c
     WHERE c.contype = 'f' AND c.conparentid = 0
       AND obj_description(c.oid, 'pg_constraint') LIKE 'HK_DAG_EXCEPTION:%'
  )
  SELECT string_agg(p, '; ' ORDER BY p) INTO v FROM (
    SELECT 'label not in R-XFK-5: ' || l.src || '/' || l.conname || ' -> ' || l.dst AS p FROM labelled l
     WHERE NOT EXISTS (SELECT 1 FROM accepted a WHERE a.src = l.src AND a.dst = l.dst)
    UNION ALL
    SELECT 'accepted exception without a labelled FK: ' || a.src || ' -> ' || a.dst FROM accepted a
     WHERE NOT EXISTS (SELECT 1 FROM labelled l WHERE l.src = a.src AND l.dst = a.dst)
  ) q;
  PERFORM it_rec('A', 'A2.dag_exceptions_match_rulings', v IS NULL, v, 'RV-ARCH-08', 'integration');

  -- (۵) کاوش: FKهای ساختگی در زیرتراکنش برگشتی. باید دقیقاً چهار مورد بی‌برچسب گرفته شوند — چرخهٔ هم‌لایهٔ
  --     inventory↔tax، یال رو به پایین اعلام‌نشدهٔ treasury→catalog، یال رو به بالای ledger→inventory — و FK
  --     اعلام‌شدهٔ sales→catalog و FK برچسب‌دار catalog→inventory گرفته نشوند. خودآزمایی قدیم 99 (مقایسهٔ لایه) هیچ‌کدام
  --     از سه مورد اول را نمی‌گرفت.
  v := NULL;
  BEGIN
    ALTER TABLE inventory.warehouse ADD COLUMN it_dag_probe uuid;
    ALTER TABLE inventory.warehouse ADD CONSTRAINT it_dag_probe_1 FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES tax.invoice (tenant_id, id);
    ALTER TABLE tax.invoice ADD COLUMN it_dag_probe uuid;
    ALTER TABLE tax.invoice ADD CONSTRAINT it_dag_probe_2 FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES inventory.warehouse (tenant_id, id);
    ALTER TABLE treasury.cash_box ADD COLUMN it_dag_probe uuid;
    ALTER TABLE treasury.cash_box ADD CONSTRAINT it_dag_probe_3 FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES catalog.item (tenant_id, id);
    ALTER TABLE ledger.account ADD COLUMN it_dag_probe uuid;
    ALTER TABLE ledger.account ADD CONSTRAINT it_dag_probe_4 FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES inventory.warehouse (tenant_id, id);
    ALTER TABLE sales.invoice ADD COLUMN it_dag_probe uuid;
    ALTER TABLE sales.invoice ADD CONSTRAINT it_dag_probe_ok_declared FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES catalog.item (tenant_id, id);
    ALTER TABLE catalog.item ADD COLUMN it_dag_probe uuid;
    ALTER TABLE catalog.item ADD CONSTRAINT it_dag_probe_ok_labelled FOREIGN KEY (tenant_id, it_dag_probe) REFERENCES inventory.warehouse (tenant_id, id);
    COMMENT ON CONSTRAINT it_dag_probe_ok_labelled ON catalog.item IS 'HK_DAG_EXCEPTION: probe';
    SELECT string_agg(x.conname, ',' ORDER BY x.conname) INTO v FROM core.xfk_dag_violations() x WHERE x.conname LIKE 'it_dag_probe%';
    RAISE EXCEPTION 'IT_DAG_PROBE_DONE';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_DAG_PROBE_DONE' THEN v := 'probe error: ' || SQLSTATE || ' ' || SQLERRM; END IF;
  END;
  PERFORM it_rec('A', 'A2.dag_lint_flags_same_layer_upward_and_undeclared', v = 'it_dag_probe_1,it_dag_probe_2,it_dag_probe_3,it_dag_probe_4',
                 'expected it_dag_probe_1..4 flagged, got: ' || coalesce(v, '<none flagged>'), 'RV-ARCH-08', 'integration');
END $$;

-- ---------- A3: مالکیت و امتیازهای نقش‌های زمان اجرا؛ جدول‌های فقط‌افزودنی ----------
DO $$
DECLARE v text; v_list text;
BEGIN
  SELECT string_agg(x, ', ' ORDER BY x) INTO v FROM (
    SELECT c.oid::regclass::text || ' (' || r.rolname || ')' AS x
      FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner
     WHERE r.rolname IN ('hk_app','hk_readonly','hk_reports','hk_dispatcher')
    UNION ALL
    SELECT p.oid::regprocedure::text || ' (' || r.rolname || ')'
      FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
     WHERE r.rolname IN ('hk_app','hk_readonly','hk_reports','hk_dispatcher')
    UNION ALL
    SELECT n.nspname || ' (' || r.rolname || ')' FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner
     WHERE r.rolname IN ('hk_app','hk_readonly','hk_reports','hk_dispatcher')
    UNION ALL
    SELECT t.oid::regtype::text || ' (' || r.rolname || ')' FROM pg_type t JOIN pg_roles r ON r.oid = t.typowner
     WHERE r.rolname IN ('hk_app','hk_readonly','hk_reports','hk_dispatcher')) q;
  PERFORM it_rec('A', 'A3.runtime_roles_own_nothing', v IS NULL, 'objects owned by a runtime role: ' || v);

  SELECT string_agg(r.rolname, ', ') INTO v FROM pg_roles r
   WHERE r.rolname IN ('hk_app','hk_readonly','hk_reports','hk_dispatcher','hk_audit_writer','hk_core_definer',
                       'hk_ledger_definer','hk_inventory_definer','hk_stats_reader')
     AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication);
  PERFORM it_rec('A', 'A3.runtime_roles_unprivileged', v IS NULL, 'runtime/definer roles with SUPERUSER/BYPASSRLS/CREATE*: ' || v);
  -- نقش‌های مالک definer هرگز ورود ندارند (R-ROLE)
  SELECT string_agg(r.rolname, ', ' ORDER BY r.rolname) INTO v FROM pg_roles r
   WHERE r.rolname IN ('hk_audit_writer','hk_core_definer','hk_ledger_definer','hk_inventory_definer','hk_stats_reader') AND r.rolcanlogin;
  PERFORM it_rec('A', 'A3.definer_owner_roles_nologin', v IS NULL, 'definer-owner roles that can log in: ' || v);
  -- hk_stats_reader (RV-ARCH-07): عضو pg_read_all_stats (برای core.tenant_write_drain) و هیچ امتیاز جدولی روی اسکیماهای صفحهٔ داده
  SELECT concat_ws('; ',
           CASE WHEN NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hk_stats_reader') THEN 'role missing' END,
           CASE WHEN NOT pg_has_role('hk_stats_reader', 'pg_read_all_stats', 'USAGE') THEN 'not a member of pg_read_all_stats' END,
           (SELECT 'table privileges: ' || string_agg(c.oid::regclass::text, ', ' ORDER BY 1)
              FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
             WHERE c.relkind IN ('r','p','v')
               AND (has_table_privilege('hk_stats_reader', c.oid, 'SELECT') OR has_table_privilege('hk_stats_reader', c.oid, 'INSERT')
                    OR has_any_column_privilege('hk_stats_reader', c.oid, 'UPDATE') OR has_table_privilege('hk_stats_reader', c.oid, 'DELETE'))))
    INTO v;
  PERFORM it_rec('A', 'A3.stats_reader_reads_stats_only', coalesce(v, '') = '', v, 'RV-ARCH-07', 'integration');
  -- plan_cache_mode = force_custom_plan و مهلت‌ها روی نقش‌های ورود زمان اجرا (RV-X4-07، ۰۱ C-02)
  SELECT string_agg(x.rolname || ':' || x.cfg, ', ' ORDER BY 1) INTO v FROM (VALUES
      ('hk_app', 'plan_cache_mode=force_custom_plan'), ('hk_app', 'statement_timeout=30s'),
      ('hk_app', 'idle_in_transaction_session_timeout=15s'),
      ('hk_reports', 'plan_cache_mode=force_custom_plan'), ('hk_reports', 'statement_timeout=300s'),
      ('hk_reports', 'idle_in_transaction_session_timeout=60s')) x(rolname, cfg)
   WHERE NOT EXISTS (SELECT 1 FROM pg_db_role_setting st JOIN pg_roles ro ON ro.oid = st.setrole
                      WHERE ro.rolname = x.rolname AND st.setdatabase = 0 AND x.cfg = ANY (st.setconfig));
  PERFORM it_rec('A', 'A3.runtime_role_settings', v IS NULL, 'missing ALTER ROLE ... SET: ' || v, 'RV-X4-07', 'integration');

  -- بدون TRUNCATE، REFERENCES یا TRIGGER روی هیچ جدول (این‌ها از RLS عبور می‌کنند یا کد اجرا می‌کنند)
  SELECT string_agg(c.oid::regclass || ':' || r.rolname || ':' || pr.p, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
    CROSS JOIN (VALUES ('hk_app'), ('hk_readonly'), ('hk_reports'), ('hk_dispatcher')) r(rolname)
    CROSS JOIN (VALUES ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) pr(p)
   WHERE c.relkind IN ('r','p','v','m','f')
     AND CASE pr.p WHEN 'REFERENCES' THEN has_any_column_privilege(r.rolname, c.oid, 'REFERENCES')
                   ELSE has_table_privilege(r.rolname, c.oid, pr.p) END;
  PERFORM it_rec('A', 'A3.no_truncate_references_trigger', v IS NULL, 'runtime roles holding TRUNCATE/REFERENCES/TRIGGER: ' || v);

  -- hk_readonly/hk_reports هیچ نوشتنی ندارند
  SELECT string_agg(c.oid::regclass || ':' || r.rolname, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
    CROSS JOIN (VALUES ('hk_readonly'), ('hk_reports')) r(rolname)
   WHERE c.relkind IN ('r','p','v')
     AND (has_table_privilege(r.rolname, c.oid, 'INSERT') OR has_any_column_privilege(r.rolname, c.oid, 'UPDATE')
          OR has_table_privilege(r.rolname, c.oid, 'DELETE'));
  PERFORM it_rec('A', 'A3.readonly_has_no_write', v IS NULL, 'read-only roles with write privileges: ' || v);

  -- فقط‌افزودنی (۱): هر جدول با تریگر سطری core.forbid_mutation روی UPDATE/DELETE → hk_app همان امتیاز را ندارد
  SELECT string_agg(x, ', ' ORDER BY x) INTO v FROM (
    SELECT tg.tgrelid::regclass || ':UPDATE' AS x FROM pg_trigger tg
     WHERE tg.tgfoid = 'core.forbid_mutation'::regproc AND NOT tg.tgisinternal AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 16) <> 0
       AND tg.tgqual IS NULL AND tg.tgattr = ''::int2vector AND has_any_column_privilege('hk_app', tg.tgrelid, 'UPDATE')
    UNION
    SELECT tg.tgrelid::regclass || ':DELETE' FROM pg_trigger tg
     WHERE tg.tgfoid = 'core.forbid_mutation'::regproc AND NOT tg.tgisinternal AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 8) <> 0
       AND tg.tgqual IS NULL AND has_table_privilege('hk_app', tg.tgrelid, 'DELETE')) q;
  PERFORM it_rec('A', 'A3.append_only_grants_match_triggers', v IS NULL, 'hk_app holds UPDATE/DELETE on append-only tables: ' || v);
  -- فقط‌افزودنی (۲): فهرست مستند (۰۲ D-AUD، ۰۳ D-L07، ۰۵ D-C01، ۰۶ D-T03/§۴، ۰۷ D-CMP-200، ۰۹/۱۰ نیست) ←
  -- هر کدام تریگر forbid_mutation برای DELETE (و جز ستون‌های گذار مستند، برای UPDATE) و TRUNCATE دارد
  CREATE TEMP TABLE it_ao_doc (rel text PRIMARY KEY, need_update_block boolean NOT NULL, src text NOT NULL) ON COMMIT DROP;
  INSERT INTO it_ao_doc VALUES
    ('core.audit_log', true, '02 D-AUD'), ('core.number_issued', true, '02 NUM'), ('core.approval_decision', true, '02 APR'),
    ('core.setting_history', true, '02 SET'), ('core.outbox_event', true, '02 OBX (DELETE فقط purge dispatcher)'),
    ('ledger.journal_line', true, '03 D-L07'), ('ledger.period_status_event', true, '03 D-L09'),
    ('ledger.journal', false, '03 D-L07 (فقط گذار وضعیت)'),
    ('inventory.stock_move', true, '05 D-C01'), ('inventory.valuation_layer', true, '05 D-C01'),
    ('sales.credit_check', true, '05 D-C18'),
    ('treasury.cheque_event', true, '06 D-T03'), ('treasury.allocation', false, '06 D-T01 (فقط گذار ابطال)'),
    ('pos.device_command', true, '06 INV-SYNC'), ('pos.ticket', false, '06 INV-POS-08 (فقط پیوندهای ثبت)'),
    ('pos.ticket_line', false, '06 INV-POS-08'), ('pos.ticket_payment', false, '06 INV-POS-08'),
    ('rules.param_value', true, '07 l.200'), ('rules.golden_test', true, '07 l.200'), ('rules.golden_run', true, '07 l.200'),
    ('rules.package_event', true, '07 l.200'), ('rules.calc_snapshot', true, '07 l.200'), ('tax.invoice_issue_line', true, '07 l.200'),
    ('tax.submission_attempt', true, '07 l.200'), ('tax.inquiry_log', true, '07 l.200'), ('payroll.clock_event', true, '07 l.200'),
    ('payroll.accrual_entry', true, '07 l.200'), ('payroll.leave_entry', true, '07 l.200'), ('payroll.gov_file_part', true, '07 l.200'),
    ('assets.asset_txn', true, '07 l.200'), ('assets.asset_movement', true, '07 l.200'), ('rules.tenant_pack_event', true, '07 l.200');
  SELECT string_agg(d.rel || ' [' || d.src || ']: ' ||
           concat_ws('/', CASE WHEN to_regclass(d.rel) IS NULL THEN 'missing table' END,
             CASE WHEN NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal
                                     AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 8) <> 0
                                     AND tg.tgfoid = 'core.forbid_mutation'::regproc)
                       AND d.rel <> 'core.outbox_event' THEN 'no DELETE guard' END,
             CASE WHEN d.need_update_block AND NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal
                                     AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 16) <> 0
                                     AND tg.tgfoid = 'core.forbid_mutation'::regproc) THEN 'no UPDATE guard' END,
             CASE WHEN NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal
                                     AND (tg.tgtype & 32) <> 0) THEN 'no TRUNCATE guard' END,
             CASE WHEN has_table_privilege('hk_app', to_regclass(d.rel), 'DELETE') THEN 'hk_app DELETE' END,
             CASE WHEN d.need_update_block AND has_any_column_privilege('hk_app', to_regclass(d.rel), 'UPDATE') THEN 'hk_app UPDATE' END),
         '; ' ORDER BY d.rel) INTO v
    FROM it_ao_doc d
   WHERE to_regclass(d.rel) IS NULL
      OR (NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal
                        AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 8) <> 0 AND tg.tgfoid = 'core.forbid_mutation'::regproc)
          AND d.rel <> 'core.outbox_event')
      OR (d.need_update_block AND NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal
                        AND (tg.tgtype & 1) = 1 AND (tg.tgtype & 16) <> 0 AND tg.tgfoid = 'core.forbid_mutation'::regproc))
      OR NOT EXISTS (SELECT 1 FROM pg_trigger tg WHERE tg.tgrelid = to_regclass(d.rel) AND NOT tg.tgisinternal AND (tg.tgtype & 32) <> 0)
      OR has_table_privilege('hk_app', to_regclass(d.rel), 'DELETE')
      OR (d.need_update_block AND has_any_column_privilege('hk_app', to_regclass(d.rel), 'UPDATE'));
  PERFORM it_rec('A', 'A3.documented_append_only_enforced', v IS NULL, 'documented append-only tables not enforced: ' || v);
END $$;

-- ---------- A4: هر ویو security_invoker؛ هیچ materialized view ----------
DO $$
DECLARE v text;
BEGIN
  SELECT string_agg(c.oid::regclass::text, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
   WHERE c.relkind = 'v'
     AND NOT EXISTS (SELECT 1 FROM unnest(coalesce(c.reloptions, '{}')) o
                      WHERE lower(o) IN ('security_invoker=true','security_invoker=on','security_invoker=1'));
  PERFORM it_rec('A', 'A4.views_security_invoker', v IS NULL, 'views without security_invoker (allowlist is empty, 01 D-32): ' || v);
  SELECT string_agg(c.oid::regclass::text, ', ' ORDER BY 1) INTO v
    FROM pg_class c JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace WHERE c.relkind = 'm';
  PERFORM it_rec('A', 'A4.no_materialized_views', v IS NULL, 'materialized views on tenant data (01 D-32): ' || v);
END $$;

-- ---------- A5: SECURITY DEFINER فقط از فهرست مجاز مستند و با پنج شرط D-32 ----------
-- شرط ۴ D-32 («tenant_id را خودش با core.current_tenant_id() مقایسه کند») صریح است: تکیه بر RLS جدول‌ها کافی نیست، چون مالک
-- definer روی جدول‌های دیگر policy «definer_read USING (true)» دارد و هر بازنویسی تابع ممکن است بی‌صدا از آن عبور کند.
-- فهرست مجاز = «فهرست مجاز v1» در 01 D-32 (آینهٔ deploy/ci/secdef-allowlist.toml؛ برابری فایل با پایگاه داده در A5.secdef_allowlist_file_mirrors):
--   02 §4-3/D-02 (hk_core_definer): auth_resolve_login/api_key/token، member_invite، device_revoke_sessions، number_next،
--      number_reserve_range، number_record_external، number_void، number_void_range، number_close_reservation،
--      apply_desired_state، provision_tenant (RV-X4-03)، tenant_write_fence (01 §4-5-ج)
--   02 (hk_audit_writer): audit_seal، audit_checkpoint_create؛ 01 §4-5-ج (hk_stats_reader): tenant_write_drain
--   03 D-L24 (hk_ledger_definer): bucket_from_lines، compact_balance_buckets، rebuild_balance_buckets، fiscal_period_history
--   05 D-C02/CR-C04: ده تابع inventory (hk_inventory_definer)
--   06، 07 (D-CMP «هیچ»)، 08، 10 (§4 «هیچ»): هیچ
DO $$
DECLARE v text; rr record;
BEGIN
  CREATE TEMP TABLE it_secdef_allow (fn text PRIMARY KEY, owner text NOT NULL, tenant_free boolean NOT NULL) ON COMMIT DROP;
  INSERT INTO it_secdef_allow VALUES
    ('core.audit_seal', 'hk_audit_writer', false), ('core.audit_checkpoint_create', 'hk_audit_writer', false),
    ('core.auth_resolve_login', 'hk_core_definer', true),     -- پیش از تعیین مستأجر (ورود)؛ فقط شناسه برمی‌گرداند
    ('core.auth_resolve_api_key', 'hk_core_definer', true),
    ('core.auth_resolve_token', 'hk_core_definer', true),
    ('core.member_invite', 'hk_core_definer', false), ('core.device_revoke_sessions', 'hk_core_definer', false),
    ('core.number_next', 'hk_core_definer', false), ('core.number_reserve_range', 'hk_core_definer', false),
    ('core.number_record_external', 'hk_core_definer', false), ('core.number_void', 'hk_core_definer', false),
    ('core.number_void_range', 'hk_core_definer', false), ('core.number_close_reservation', 'hk_core_definer', false),
    ('core.apply_desired_state', 'hk_core_definer', false), ('core.provision_tenant', 'hk_core_definer', false),
    ('core.tenant_write_fence', 'hk_core_definer', false),   -- تابع تریگر (شرط مستأجر روی تریگر سنجیده نمی‌شود)
    ('core.tenant_write_drain', 'hk_stats_reader', true),    -- فقط backendها را می‌شمارد و boolean برمی‌گرداند
    ('ledger.bucket_from_lines', 'hk_ledger_definer', false), ('ledger.compact_balance_buckets', 'hk_ledger_definer', false),
    ('ledger.rebuild_balance_buckets', 'hk_ledger_definer', false), ('ledger.fiscal_period_history', 'hk_ledger_definer', false),
    ('inventory.pool_acquire', 'hk_inventory_definer', false), ('inventory.fifo_take', 'hk_inventory_definer', false),
    ('inventory.valuate', 'hk_inventory_definer', false), ('inventory.stock_move_after', 'hk_inventory_definer', false),
    ('inventory.serial_move_after', 'hk_inventory_definer', false), ('inventory.add_cost_adjustment', 'hk_inventory_definer', false),
    ('inventory.repost_pool', 'hk_inventory_definer', false), ('inventory.create_checkpoint', 'hk_inventory_definer', false),
    ('inventory.verify_pool_replay', 'hk_inventory_definer', false), ('inventory.rebuild_derived', 'hk_inventory_definer', false);
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY 1) INTO v
    FROM pg_proc p JOIN public.it_dp_schemas() s ON s.oid = p.pronamespace
   WHERE p.prosecdef AND (s.nspname || '.' || p.proname) NOT IN (SELECT fn FROM it_secdef_allow);
  PERFORM it_rec('A', 'A5.secdef_only_allowlisted', v IS NULL, 'SECURITY DEFINER functions not on the documented allowlist: ' || v);
  FOR rr IN SELECT public.it_owner(n.nspname) AS owner, string_agg(p.oid::regprocedure || ' [' ||
           concat_ws(',', CASE WHEN r.rolname <> a.owner THEN 'owner=' || r.rolname END,
                          CASE WHEN r.rolcanlogin OR r.rolbypassrls OR r.rolsuper THEN 'owner LOGIN/BYPASSRLS' END,
                          CASE WHEN coalesce(p.proconfig, '{}') <> ARRAY['search_path=pg_catalog, pg_temp'] THEN 'search_path=' || coalesce(array_to_string(p.proconfig, ';'), 'none') END,
                          CASE WHEN has_function_privilege('public', p.oid, 'EXECUTE') THEN 'EXECUTE to PUBLIC' END,
                          CASE WHEN coalesce(obj_description(p.oid, 'pg_proc'), '') NOT LIKE 'HK_DEFINER_REVIEWED:%' THEN 'not reviewed' END,
                          CASE WHEN NOT a.tenant_free AND p.prorettype <> 'trigger'::regtype
                                    AND has_function_privilege('hk_app', p.oid, 'EXECUTE')
                                    AND pg_get_functiondef(p.oid) !~ '(current_tenant_id|require_tenant|assert_tenant)' THEN 'no tenant check' END,
                          CASE WHEN pg_get_functiondef(p.oid) ~* '\mEXECUTE\s+(format|''|\$|[a-z_]+\s*(\|\||;))' THEN 'dynamic SQL' END)
           || ']', ', ' ORDER BY p.oid::regprocedure::text) AS v
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_roles r ON r.oid = p.proowner
    JOIN it_secdef_allow a ON a.fn = n.nspname || '.' || p.proname
   WHERE p.prosecdef
     AND (r.rolname <> a.owner OR r.rolcanlogin OR r.rolbypassrls OR r.rolsuper
          OR coalesce(p.proconfig, '{}') <> ARRAY['search_path=pg_catalog, pg_temp']
          OR has_function_privilege('public', p.oid, 'EXECUTE')
          OR coalesce(obj_description(p.oid, 'pg_proc'), '') NOT LIKE 'HK_DEFINER_REVIEWED:%'
          OR (NOT a.tenant_free AND p.prorettype <> 'trigger'::regtype AND has_function_privilege('hk_app', p.oid, 'EXECUTE')
              AND pg_get_functiondef(p.oid) !~ '(current_tenant_id|require_tenant|assert_tenant)')
          OR pg_get_functiondef(p.oid) ~* '\mEXECUTE\s+(format|''|\$|[a-z_]+\s*(\|\||;))')
            GROUP BY 1 ORDER BY 1 LOOP
    PERFORM it_rec('A', 'A5.secdef_d32_conditions[' || rr.owner || ']', false,
                   'allowlisted SECURITY DEFINER functions breaking a D-32 condition: ' || rr.v, 'D-32', rr.owner);
  END LOOP;
  IF NOT FOUND THEN PERFORM it_rec('A', 'A5.secdef_d32_conditions', true); END IF;

  -- توابع definer داخلی که p_tenant می‌گیرند برای hk_app قابل اجرا نیستند (۰۵ CR-C04)
  SELECT string_agg(p.oid::regprocedure::text, ', ') INTO v
    FROM pg_proc p JOIN public.it_dp_schemas() s ON s.oid = p.pronamespace
   WHERE p.prosecdef AND 'p_tenant' = ANY (p.proargnames) AND has_function_privilege('hk_app', p.oid, 'EXECUTE');
  PERFORM it_rec('A', 'A5.secdef_tenant_param_not_callable', v IS NULL, 'definer functions taking p_tenant executable by hk_app: ' || v);
END $$;

-- A5 (آشتی نهایی): فایل deploy/ci/secdef-allowlist.toml (آینهٔ ۰۱ D-32 که CI از آن می‌خواند) دقیقاً همان توابع definer پایگاه داده با
-- همان مالک و همان پرچم tenant_free است؛ و deploy/ci/read-only-allowlist.toml دقیقاً همان ردیف‌های core.tenant_write_allowlist (A9)
\if :{?secdef_toml_file}
\else
  \set secdef_toml_file deploy/ci/secdef-allowlist.toml
\endif
\if :{?ro_toml_file}
\else
  \set ro_toml_file deploy/ci/read-only-allowlist.toml
\endif
\set secdef_toml `cat :secdef_toml_file`
\set ro_toml `cat :ro_toml_file`
SELECT set_config('it.secdef_toml', :'secdef_toml', false) IS NOT NULL AS loaded \gset
SELECT set_config('it.ro_toml', :'ro_toml', false) IS NOT NULL AS loaded \gset
DO $$
DECLARE v text; v_n int;
BEGIN
  WITH f AS (
    SELECT m[1] AS fn, m[2] AS owner, m[3]::boolean AS tenant_free
      FROM regexp_matches(current_setting('it.secdef_toml'),
             '\[\[function\]\]\s*\nname = "([a-z_]+\.[a-z_]+)"\s*\nowner = "([a-z_]+)"\s*\ntenant_free = (true|false)', 'g') m
  ), d AS (
    SELECT n.nspname || '.' || p.proname AS fn, r.rolname AS owner
      FROM pg_proc p JOIN public.it_dp_schemas() s ON s.oid = p.pronamespace JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_roles r ON r.oid = p.proowner
     WHERE p.prosecdef
  )
  SELECT count(*) FILTER (WHERE true), string_agg(x, ', ' ORDER BY x) INTO v_n, v FROM (
    SELECT 'in file only: ' || f.fn AS x FROM f WHERE NOT EXISTS (SELECT 1 FROM d WHERE d.fn = f.fn AND d.owner = f.owner)
    UNION ALL
    SELECT 'in database only: ' || d.fn || ' (' || d.owner || ')' FROM d WHERE NOT EXISTS (SELECT 1 FROM f WHERE f.fn = d.fn AND f.owner = d.owner)
    UNION ALL
    SELECT 'tenant_free mismatch: ' || f.fn FROM f
     WHERE f.tenant_free <> (f.fn IN ('core.auth_resolve_login','core.auth_resolve_api_key','core.auth_resolve_token','core.tenant_write_drain'))) q;
  PERFORM it_rec('A', 'A5.secdef_allowlist_file_mirrors', v IS NULL
                 AND (SELECT count(*) FROM regexp_matches(current_setting('it.secdef_toml'), '\[\[function\]\]', 'g')) = 31,
                 'deploy/ci/secdef-allowlist.toml differs from the definer functions of the database: ' || coalesce(v, 'count <> 31'), 'D-32', 'architecture');
  WITH f AS (
    SELECT m[1] AS kind, m[2] AS pat, m[3] AS mode, (SELECT array_agg(btrim(x, ' "') ORDER BY btrim(x, ' "')) FROM unnest(string_to_array(m[4], ',')) x) AS sts
      FROM regexp_matches(current_setting('it.ro_toml'),
             '\[\[executor\]\]\s*\nkind = "([a-z]+)"\s*\nname_pattern = "([^"]+)"\s*\nmode = "([a-z]+)"\s*\nstatuses = \[([^\]]*)\]', 'g') m
  ), d AS (
    SELECT a.executor_kind AS kind, a.name_pattern AS pat, a.mode, (SELECT array_agg(x ORDER BY x) FROM unnest(a.statuses) x) AS sts
      FROM core.tenant_write_allowlist a
  )
  SELECT string_agg(x, ', ' ORDER BY x) INTO v FROM (
    SELECT 'in file only: ' || f.kind || ':' || f.pat AS x FROM f WHERE NOT EXISTS (SELECT 1 FROM d WHERE (d.kind, d.pat, d.mode, d.sts) = (f.kind, f.pat, f.mode, f.sts))
    UNION ALL
    SELECT 'in database only: ' || d.kind || ':' || d.pat FROM d WHERE NOT EXISTS (SELECT 1 FROM f WHERE (d.kind, d.pat, d.mode, d.sts) = (f.kind, f.pat, f.mode, f.sts))) q;
  PERFORM it_rec('A', 'A9.read_only_allowlist_file_mirrors', v IS NULL AND (SELECT count(*) FROM core.tenant_write_allowlist) = 17,
                 'deploy/ci/read-only-allowlist.toml differs from core.tenant_write_allowlist: ' || coalesce(v, 'row count <> 17'), 'RV-ARCH-07', 'core');
END $$;

-- ---------- A6: هر جدول مستأجری در رجیستری صدور (R-EXPORT) و رجیستری بی‌ردیف مرده ----------
DO $$
DECLARE v text; n int;
BEGIN
  SELECT count(*), string_agg(t.rel::text, ', ' ORDER BY t.rel::text) INTO n, v FROM public.it_tenant_tables() t
   WHERE NOT EXISTS (SELECT 1 FROM core.export_table_registry r WHERE r.schema_name = t.nspname AND r.table_name = t.relname);
  PERFORM it_rec('A', 'A6.tenant_tables_in_export_registry', v IS NULL,
                 n || ' tenant tables missing from core.export_table_registry (tenant export/move would drop them): ' || v,
                 'RV-IT-01', 'masterdata');
  SELECT string_agg(r.schema_name || '.' || r.table_name, ', ' ORDER BY 1) INTO v FROM core.export_table_registry r
   WHERE to_regclass(quote_ident(r.schema_name) || '.' || quote_ident(r.table_name)) IS NULL;
  PERFORM it_rec('A', 'A6.export_registry_no_stale_rows', v IS NULL, 'export registry rows naming tables that do not exist: ' || v);
  SELECT string_agg(r.schema_name || '.' || r.table_name || '.' || c, ', ' ORDER BY 1) INTO v
    FROM core.export_table_registry r CROSS JOIN LATERAL unnest(r.secret_columns || r.pii_columns) c
   WHERE to_regclass(quote_ident(r.schema_name) || '.' || quote_ident(r.table_name)) IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = to_regclass(quote_ident(r.schema_name) || '.' || quote_ident(r.table_name))
                       AND a.attname = c AND NOT a.attisdropped);
  PERFORM it_rec('A', 'A6.export_registry_columns_exist', v IS NULL, 'secret/pii columns in the registry that do not exist: ' || v);
  -- فیلد سفارشی (RV-IT-CUSTOM): parties.party و catalog.item ثبت شده‌اند (اکنون در 25، نه 99) و هر موجودیت ثبت‌شده هر دو تریگر
  -- اعتبارسنجی و نمایهٔ core.attach_custom_fields را دارد
  SELECT string_agg(x, ', ' ORDER BY x) INTO v FROM (
    SELECT 'not registered: ' || e AS x FROM unnest(ARRAY['parties.party','catalog.item']) e
     WHERE NOT EXISTS (SELECT 1 FROM core.custom_field_entity c WHERE c.entity_type = e)
    UNION ALL
    SELECT c.entity_type || ' without ' || t FROM core.custom_field_entity c CROSS JOIN unnest(ARRAY['trg_custom_fields_check','trg_custom_fields_index']) t
     WHERE to_regclass(c.table_name) IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM pg_trigger g WHERE g.tgrelid = to_regclass(c.table_name) AND g.tgname = t AND NOT g.tgisinternal)) q;
  PERFORM it_rec('A', 'A6.custom_field_entities_attached', v IS NULL, v, 'RV-IT-CUSTOM', 'masterdata');
END $$;

-- ---------- A7: core.security_lint() خالی ----------
DO $$
DECLARE v text; n int;
BEGIN
  SELECT count(*), string_agg(object || '|' || problem, ', ' ORDER BY 1) INTO n, v FROM core.security_lint();
  PERFORM it_rec('A', 'A7.core_security_lint_empty', n = 0, n || ' rows: ' || left(v, 3000), 'RV-IT-01', 'masterdata');
  -- security_lint اسکیماها را از کاتالوگ می‌خواند (core.data_plane_schemas()؛ C-AS-04 / RV-IT-05). کاوش رفتاری: جدول مستأجری
  -- بی‌RLS در اسکیمایی که هیچ فایل و هیچ فهرستی نامش را نمی‌شناسد باید گزارش شود (زیرتراکنش برگشتی؛ همتای T20 در 10_core_test).
  -- همچنین هر اسکیمای واقعی صفحهٔ داده در data_plane_schemas() است.
  v := NULL;
  BEGIN
    CREATE SCHEMA it_lint_probe;
    CREATE TABLE it_lint_probe.t (tenant_id uuid NOT NULL, id uuid NOT NULL, note text);
    SELECT string_agg(problem, ',' ORDER BY problem) INTO v FROM core.security_lint() WHERE object = 'it_lint_probe.t';
    RAISE EXCEPTION 'IT_LINT_PROBE_DONE';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_LINT_PROBE_DONE' THEN v := 'probe error: ' || SQLSTATE || ' ' || SQLERRM; END IF;
  END;
  PERFORM it_rec('A', 'A7.security_lint_covers_unknown_schema',
                 v IS NOT NULL AND v NOT LIKE 'probe error:%' AND v LIKE '%rls_not_enabled_or_forced%' AND v LIKE '%rls_no_policy%',
                 'unsecured tenant table in a new schema it_lint_probe: core.security_lint() reported ' || coalesce(v, '<nothing>'),
                 'RV-IT-05', 'core');
  SELECT string_agg(s.nspname, ', ' ORDER BY s.nspname) INTO v FROM public.it_dp_schemas() s
   WHERE NOT EXISTS (SELECT 1 FROM core.data_plane_schemas() d WHERE d.nspname = s.nspname);
  PERFORM it_rec('A', 'A7.security_lint_covers_all_schemas', v IS NULL, 'schemas missing from core.data_plane_schemas(): ' || v,
                 'RV-IT-05', 'core');
END $$;

-- ---------- A8: hk_readonly/hk_reports ستون‌های راز را نمی‌خوانند ----------
-- مرجع راز: export_table_registry.secret_columns + هر ستون با الگوی نام راز (hash رمز/PIN/توکن/کد، کلید خصوصی، مُهرشده)
-- 02 INV-IAM-11 و R-GRANT. hash زنجیره/محتوا (row_hash، request_hash، …) راز نیست و در الگو نمی‌آید.
CREATE OR REPLACE FUNCTION public.it_secret_columns() RETURNS TABLE (rel regclass, nspname name, relname name, col name)
LANGUAGE sql STABLE AS $$
  SELECT c.oid::regclass, s.nspname, c.relname, a.attname
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN public.it_dp_schemas() s ON s.oid = c.relnamespace
   WHERE c.relkind IN ('r','p','v') AND a.attnum > 0 AND NOT a.attisdropped
     AND a.attname ~ '(password_hash|secret_hash|pin_hash|token_hash|code_hash|_sealed|secret_enc|private_key|totp_key_ref|totp_last_step|secret_ref|_secret)$'
     AND a.attname <> 'is_secret'
  UNION
  SELECT to_regclass(quote_ident(e.schema_name) || '.' || quote_ident(e.table_name)), e.schema_name::name, e.table_name::name, x::name
    FROM core.export_table_registry e CROSS JOIN LATERAL unnest(e.secret_columns) x
   WHERE to_regclass(quote_ident(e.schema_name) || '.' || quote_ident(e.table_name)) IS NOT NULL
$$;
GRANT EXECUTE ON FUNCTION public.it_secret_columns() TO hk_app, hk_readonly;
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT public.it_owner(x.nspname) AS owner,
                  string_agg(DISTINCT x.rel || '.' || x.col || ':' || ro.rolname, ', ') AS v
             FROM public.it_secret_columns() x CROSS JOIN (VALUES ('hk_readonly'), ('hk_reports')) ro(rolname)
            WHERE has_column_privilege(ro.rolname, x.rel, x.col, 'SELECT')
            GROUP BY 1 LOOP
    PERFORM it_rec('A', 'A8.readonly_cannot_read_secrets[' || r.owner || ']', false, 'secret columns readable by read-only roles: ' || r.v,
                   CASE r.owner WHEN 'treasury_pos' THEN 'RV-IT2-11' END, r.owner);
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM public.it_secret_columns() x CROSS JOIN (VALUES ('hk_readonly'), ('hk_reports')) ro(rolname)
                  WHERE has_column_privilege(ro.rolname, x.rel, x.col, 'SELECT')) THEN
    PERFORM it_rec('A', 'A8.readonly_cannot_read_secrets', true);
  END IF;
  -- هر ستون راز جدول مستأجری در secret_columns رجیستری آمده (وگرنه صدور مستأجر hash/راز را بی‌مُهر بیرون می‌برد)
  FOR r IN SELECT public.it_owner(x.nspname) AS owner, string_agg(x.rel || '.' || x.col, ', ' ORDER BY 1) AS v
             FROM public.it_secret_columns() x JOIN public.it_tenant_tables() t ON t.rel = x.rel
             JOIN core.export_table_registry e ON e.schema_name = t.nspname AND e.table_name = t.relname
            WHERE e.mode <> 'skip' AND NOT x.col = ANY (e.secret_columns)
            GROUP BY 1 LOOP
    PERFORM it_rec('A', 'A8.secret_columns_registered[' || r.owner || ']', false,
                   'secret columns exported in clear (not in export_table_registry.secret_columns): ' || r.v,
                   CASE r.owner WHEN 'treasury_pos' THEN 'RV-IT2-11' WHEN 'core' THEN 'RV-IT2-12' END, r.owner);
  END LOOP;
  IF NOT FOUND THEN PERFORM it_rec('A', 'A8.secret_columns_registered', true); END IF;
END $$;

-- ---------- A9: قراردادهای پایه (00_foundation) که بخش‌های دیگر به آن تکیه دارند ----------
-- (۱) slug رزرو (RV-ARCH-21، 09:CR-PLT-17): CHECK روی core.tenant.slug آینهٔ دقیق platform.tenant.tenant_slug_not_reserved است.
--     پایگاه کنترل جداست، پس فهرست پلتفرم از متن 70_platform.sql خوانده می‌شود (همان الگوی فایل بردار در آزمون‌های دیگر).
\if :{?plt_sql_file}
\else
  \set plt_sql_file docs/design/sql/70_platform.sql
\endif
\set plt_slug_ddl `sed -n '/ADD CONSTRAINT tenant_slug_not_reserved/,/;$/p' :plt_sql_file`
SELECT set_config('it.plt_slug_ddl', :'plt_slug_ddl', false) IS NOT NULL AS loaded \gset
DO $$
DECLARE v_plt text[]; v_core text[]; v_ddl text := current_setting('it.plt_slug_ddl'); v_bad text; w text; v_err text;
BEGIN
  SELECT array_agg(DISTINCT m[1] ORDER BY m[1]) INTO v_plt FROM regexp_matches(v_ddl, '''([^'']+)''', 'g') m;
  SELECT array_agg(DISTINCT m[1] ORDER BY m[1]) INTO v_core
    FROM pg_constraint c, regexp_matches(pg_get_constraintdef(c.oid), '''([^'']+)''', 'g') m
   WHERE c.conrelid = 'core.tenant'::regclass AND c.conname = 'tenant_slug_not_reserved';
  PERFORM it_rec('A', 'A9.tenant_slug_reserved_mirror',
                 v_plt IS NOT NULL AND cardinality(v_plt) > 10 AND v_core = v_plt AND '^(hk|xn)-' = ANY (v_core),
                 format('core.tenant %s <> platform.tenant %s', v_core, v_plt), 'RV-ARCH-21', 'integration');
  -- رفتار: هر برچسب رزرو و هر پیشوند hk-/xn- رد می‌شود؛ slug معمولی پذیرفته (زیرتراکنش برگشتی)
  FOREACH w IN ARRAY coalesce(array_remove(v_plt, '^(hk|xn)-'), '{}') || ARRAY['hk-shop','xn-shop'] LOOP
    v_err := it_try_rollback(format('INSERT INTO core.tenant (slug, display_name) VALUES (%L, %L)', w, 'probe'));
    IF v_err IS NULL OR v_err NOT LIKE '23514:%tenant_slug_not_reserved%' THEN v_bad := concat_ws(', ', v_bad, w || '=' || coalesce(v_err, 'accepted')); END IF;
  END LOOP;
  v_err := it_try_rollback($q$INSERT INTO core.tenant (slug, display_name) VALUES ('billing-shop', 'probe')$q$);
  IF v_err IS NOT NULL THEN v_bad := concat_ws(', ', v_bad, 'billing-shop rejected: ' || v_err); END IF;
  PERFORM it_rec('A', 'A9.tenant_slug_reserved_rejected', v_bad IS NULL, v_bad, 'RV-ARCH-21', 'integration');
END $$;

-- (۲) core.tenant.status_since (RV-ARCH-07، RV-X2-09): با هر تغییر status خودکار now() می‌شود؛ تنها تغییرش ممنوع است؛ hk_app
--     هیچ UPDATE روی ستون‌های کنترلی ندارد. (۳) حصار نوشتن: core.enable_tenant_rls() وقتی core.tenant_write_fence() هست تریگر
--     سطح دستور trg_tenant_write_fence را می‌گذارد (idempotent؛ معاف: tenant_desired_state و tenant_entitlement)، و اگر حصار ساخته
--     شده باشد روی هر جدول مستأجری دیگر هست.
DO $$
DECLARE v text; v_err text; v_t uuid := uuidv7(); v_since timestamptz; v_ok boolean; v_n int;
BEGIN
  -- درج: مقدار داده‌شده نادیده و now() گذاشته می‌شود؛ تغییر تنهای status_since ← HK_TENANT_STATUS_SINCE
  BEGIN
    INSERT INTO core.tenant (id, slug, display_name, status, status_since) VALUES (v_t, 'it-status-probe', 'probe', 'provisioning', timestamptz '2020-01-01');
    SELECT status_since INTO v_since FROM core.tenant WHERE id = v_t;
    UPDATE core.tenant SET status_since = timestamptz '2020-01-01' WHERE id = v_t;
    RAISE EXCEPTION 'IT_NO_ERROR';
  EXCEPTION WHEN OTHERS THEN v_err := SQLERRM;
  END;
  PERFORM it_rec('A', 'A9.tenant_status_since_not_forgeable', v_err LIKE 'HK_TENANT_STATUS_SINCE:%' AND v_since = now(),
                 format('insert kept status_since=%s; changing it alone gave: %s', v_since, v_err), 'RV-ARCH-07', 'integration');
  -- ردیف درون‌ریزی‌شده (replica) با status_since گذشته: تغییر بی‌ربط آن را دست نمی‌زند؛ تغییر status ← now()
  BEGIN
    SET LOCAL session_replication_role = replica;
    INSERT INTO core.tenant (id, slug, display_name, status, status_since) VALUES (v_t, 'it-status-probe', 'probe', 'active', timestamptz '2020-01-01');
    SET LOCAL session_replication_role = origin;
    UPDATE core.tenant SET display_name = 'probe2' WHERE id = v_t;
    SELECT status_since INTO v_since FROM core.tenant WHERE id = v_t;
    v_ok := v_since = timestamptz '2020-01-01';
    UPDATE core.tenant SET status = 'read_only' WHERE id = v_t;
    SELECT status_since INTO v_since FROM core.tenant WHERE id = v_t;
    v_ok := v_ok AND v_since = now();
    RAISE EXCEPTION 'IT_UNDO';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_UNDO' THEN v_ok := false; v := SQLERRM; END IF;
  END;
  PERFORM it_rec('A', 'A9.tenant_status_since_follows_status', v_ok IS TRUE
                 AND (SELECT attnotnull FROM pg_attribute WHERE attrelid = 'core.tenant'::regclass AND attname = 'status_since'),
                 coalesce(v, 'status_since did not move to now() on a status change (or moved on another change)'), 'RV-ARCH-07', 'integration');
  SELECT string_agg(c, ', ') INTO v FROM unnest(ARRAY['status','status_since','slug','deployment']) c
   WHERE has_column_privilege('hk_app', 'core.tenant', c, 'UPDATE');
  PERFORM it_rec('A', 'A9.app_cannot_update_tenant_control_columns', v IS NULL, 'hk_app holds UPDATE on core.tenant.' || v, 'R-GRANT', 'integration');

  -- (۴) نوع شرکت (D3-3، 08:CR-MG14): live پیش‌فرض، rehearsal مجاز، مقدار دیگر رد، و پس از ساخت تغییرناپذیر
  v := NULL;
  BEGIN
    SET LOCAL session_replication_role = replica;
    INSERT INTO core.tenant (id, slug, display_name) VALUES (v_t, 'it-kind-probe', 'probe');
    SET LOCAL session_replication_role = origin;
    INSERT INTO core.company (tenant_id, id, code, name) VALUES (v_t, v_t, 'IT-K1', 'probe');
    INSERT INTO core.company (tenant_id, code, name, kind) VALUES (v_t, 'IT-K2', 'probe', 'rehearsal');
    v := concat_ws('; ', v,
           CASE WHEN (SELECT kind FROM core.company WHERE id = v_t) <> 'live' THEN 'default kind is not live' END,
           CASE WHEN coalesce(it_try_rollback(format('INSERT INTO core.company (tenant_id, code, name, kind) VALUES (%L, %L, %L, %L)', v_t, 'IT-K3', 'p', 'demo')), '')
                     NOT LIKE '23514:%company_kind_check%' THEN 'kind outside (live, rehearsal) accepted' END,
           CASE WHEN coalesce(it_try_rollback(format('UPDATE core.company SET kind = %L WHERE id = %L', 'rehearsal', v_t)), '')
                     NOT LIKE 'P0001: HK_TENANT_COMPANY_KIND:%' THEN 'live company turned rehearsal' END,
           CASE WHEN coalesce(it_try_rollback(format('UPDATE core.company SET kind = %L WHERE tenant_id = %L AND code = %L', 'live', v_t, 'IT-K2')), '')
                     NOT LIKE 'P0001: HK_TENANT_COMPANY_KIND:%' THEN 'rehearsal company turned live' END);
    RAISE EXCEPTION 'IT_UNDO';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_UNDO' THEN v := concat_ws('; ', v, 'probe error: ' || SQLSTATE || ' ' || SQLERRM); END IF;
  END;
  PERFORM it_rec('A', 'A9.company_kind_fixed_at_creation (D3-3)', coalesce(v, '') = '', v, 'D3-3', 'integration');

  -- (۳) کاوش نصب حصار در زیرتراکنش برگشتی؛ اگر 10_core هنوز تابع را نساخته، تابع ساختگی جایش می‌نشیند
  v := NULL;
  BEGIN
    IF to_regprocedure('core.tenant_write_fence()') IS NULL THEN
      EXECUTE $f$CREATE FUNCTION core.tenant_write_fence() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END'$f$;
    END IF;
    CREATE TABLE public.it_fence_probe (tenant_id uuid NOT NULL, id uuid NOT NULL);
    PERFORM core.enable_tenant_rls('public.it_fence_probe');
    PERFORM core.enable_tenant_rls('public.it_fence_probe');        -- دوباره: idempotent (بدون تریگر تکراری یا خطا)
    PERFORM core.enable_tenant_rls('core.tenant_desired_state');   -- معاف
    SELECT count(*) INTO v_n FROM pg_trigger t
     WHERE t.tgrelid = 'public.it_fence_probe'::regclass AND t.tgname = 'trg_tenant_write_fence' AND NOT t.tgisinternal
       AND t.tgfoid = 'core.tenant_write_fence()'::regprocedure
       AND (t.tgtype & 1) = 0 AND (t.tgtype & 2) = 2 AND (t.tgtype & (4|8|16)) = (4|8|16);   -- STATEMENT، BEFORE، INSERT|DELETE|UPDATE
    v := CASE WHEN v_n <> 1 THEN 'probe table has ' || v_n || ' fence triggers (expected 1 BEFORE INSERT/UPDATE/DELETE FOR EACH STATEMENT)' END;
    IF EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = 'core.tenant_desired_state'::regclass AND t.tgname = 'trg_tenant_write_fence') THEN
      v := concat_ws('; ', v, 'exempt core.tenant_desired_state got the fence');
    END IF;
    RAISE EXCEPTION 'IT_UNDO';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_UNDO' THEN v := 'probe error: ' || SQLSTATE || ' ' || SQLERRM; END IF;
  END;
  PERFORM it_rec('A', 'A9.enable_tenant_rls_installs_write_fence', v IS NULL, v, 'RV-ARCH-07', 'integration');
  IF to_regprocedure('core.tenant_write_fence()') IS NOT NULL THEN
    SELECT string_agg(t.rel::text, ', ' ORDER BY t.rel::text) INTO v FROM public.it_tenant_tables() t
     WHERE t.rel NOT IN ('core.tenant_desired_state'::regclass, 'core.tenant_entitlement'::regclass)
       AND NOT EXISTS (SELECT 1 FROM pg_trigger g WHERE g.tgrelid = t.rel AND NOT g.tgisinternal
                         AND g.tgfoid = 'core.tenant_write_fence()'::regprocedure AND (g.tgtype & 1) = 0);
    PERFORM it_rec('A', 'A9.write_fence_on_every_tenant_table', v IS NULL, 'tenant tables without trg_tenant_write_fence: ' || v,
                   'RV-ARCH-07', 'core');
  END IF;
END $$;

-- =====================================================================
-- بخش B.1: fixture دو مستأجر (postgres) — همان چیزی که provisioning پنل مالک و ماژول‌های پایه می‌سازند
--   مستأجر، شرکت، شعبه، کاربر و عضویت (R-ACTOR)، دستگاه صندوق، سری‌های شماره، اشخاص، کالا، حافظهٔ مالیاتی.
--   هر چیز دیگر را جریان‌های بخش C با hk_app می‌سازند (برای هر دو مستأجر).
-- =====================================================================
DO $$
DECLARE x text; v_t uuid; v_co uuid; v_br uuid; v_u1 uuid; v_u2 uuid; v_dev uuid; n text;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    FOREACH n IN ARRAY ARRAY['T','CO','BR','U1','U2','DEV','NS.PINV','NS.SINV','NS.SRET','NS.RCPT','NS.POS','NS.TAXSER','NS.JRN',
                             'CUST','SUP','WALK','UOM','IPG','ITEM','VAR','MEM','WH','BANK','DRAWER','CASH','TERM','BD','SHIFT'] LOOP
      INSERT INTO public.it_key VALUES (x || '.' || n, uuidv7()) ON CONFLICT (name) DO NOTHING;
    END LOOP;
    v_t := it_k(x || '.T'); v_co := it_k(x || '.CO'); v_br := it_k(x || '.BR'); v_u1 := it_k(x || '.U1'); v_u2 := it_k(x || '.U2');
    v_dev := it_k(x || '.DEV');
    INSERT INTO core.tenant (id, slug, display_name) VALUES (v_t, 'it2-tenant-' || lower(x), 'مستأجر آزمون ' || x);
    INSERT INTO core.company (tenant_id, id, code, name, legal_name, national_id, economic_code)
    VALUES (v_t, v_co, 'CO', 'شرکت ' || x, 'شرکت آزمون ' || x, '14003778990', '14003778990');
    INSERT INTO core.branch (tenant_id, id, company_id, code, name) VALUES (v_t, v_br, v_co, 'BR1', 'شعبهٔ مرکزی');
    INSERT INTO core.app_user (id, display_name) VALUES (v_u1, 'مالک ' || x), (v_u2, 'صندوقدار ' || x);
    INSERT INTO core.tenant_membership (tenant_id, user_id, status, is_owner, joined_at)
    VALUES (v_t, v_u1, 'active', true, now()), (v_t, v_u2, 'active', false, now());
    INSERT INTO core.device (tenant_id, id, company_id, branch_id, kind, name, key_alg, public_key, status, registered_by, activated_at)
    VALUES (v_t, v_dev, v_co, v_br, 'pos', 'صندوق ۱', 'ed25519',
            decode(CASE x WHEN 'A' THEN repeat('a1', 32) ELSE repeat('b1', 32) END, 'hex'), 'active', v_u1, now());
    INSERT INTO core.number_series (tenant_id, id, company_id, code, name, doc_type, scope, branch_id, device_id, allocation, pattern, reset_policy, is_default) VALUES
      (v_t, it_k(x || '.NS.PINV'),   v_co, 'pinv', 'فاکتور خرید',  'purchase.invoice', 'company', NULL, NULL, 'server', 'PI-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.SINV'),   v_co, 'sinv', 'فاکتور فروش',  'sales.invoice',    'company', NULL, NULL, 'server', 'SI-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.SRET'),   v_co, 'sret', 'برگشت فروش',   'sales.return',     'company', NULL, NULL, 'server', 'SR-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.RCPT'),   v_co, 'rcpt', 'سند دریافت',   'treasury.receipt', 'company', NULL, NULL, 'server', 'RC-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.JRN'),    v_co, 'jrn',  'سند حسابداری', 'ledger.journal',   'company', NULL, NULL, 'server', '{seq}',    'fiscal_year', true),
      (v_t, it_k(x || '.NS.TAXSER'), v_co, 'taxser', 'سریال مؤدیان', 'tax.moadian_serial', 'company', NULL, NULL, 'server', '{seq}', 'never', false),
      (v_t, it_k(x || '.NS.POS'),    v_co, 'pos.d1', 'رسید صندوق ۱', 'pos.ticket', 'device', v_br, v_dev, 'device', x || '1-{seq:6}', 'never', false);
    INSERT INTO parties.party (tenant_id, id, code, person_type, name, national_id, national_id_status, economic_code, is_anonymous, created_by) VALUES
      (v_t, it_k(x || '.CUST'), 'C001', 'legal',   'مشتری حقوقی ' || x, '14003778990', 'valid', '14003778990', false, v_u1),
      (v_t, it_k(x || '.SUP'),  'S001', 'legal',   'تأمین‌کننده ' || x,  NULL, NULL, NULL, false, v_u1),
      (v_t, it_k(x || '.WALK'), 'WALK', 'natural', 'مشتری عمومی ' || x, NULL, NULL, NULL, true, v_u1);
    INSERT INTO catalog.uom (tenant_id, id, code, name, dimension, dimension_factor, qty_decimals, moadian_unit_code)
    VALUES (v_t, it_k(x || '.UOM'), 'PCS', 'عدد', 'count', 1, 0, '1627');
    INSERT INTO catalog.item_posting_group (tenant_id, id, code, name) VALUES (v_t, it_k(x || '.IPG'), 'GOODS', 'کالای تجاری');
    INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, posting_group_id, sstid, sstid_kind, created_by)
    VALUES (v_t, it_k(x || '.ITEM'), 'GOODS1', 'کالای یک', 'stock', it_k(x || '.UOM'), it_k(x || '.IPG'), '2710000138624', 'general', v_u1);
    INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES (v_t, it_k(x || '.ITEM'), it_k(x || '.UOM'), 1, true);
    INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES (v_t, it_k(x || '.VAR'), it_k(x || '.ITEM'), 'GOODS1', true);
    INSERT INTO tax.memory (tenant_id, id, company_id, memory_id, label, send_mode, adapter, environment, key_custody, allocation, serial_series_id, created_by)
    VALUES (v_t, it_k(x || '.MEM'), v_co, CASE x WHEN 'A' THEN 'DEF5GH' ELSE 'A2HP31' END, 'حافظهٔ اصلی', 'taxpayer', 'direct_v1_self_tsp',
            'production', 'server_kms', 'server', it_k(x || '.NS.TAXSER'), v_u1);
  END LOOP;
END $$;
-- =====================================================================
-- بخش C: جریان‌های کسب‌وکاری سرتاسری (کمک‌تابع‌ها با postgres ساخته می‌شوند، SECURITY INVOKER؛ با hk_app اجرا)
-- =====================================================================
RESET ROLE;

-- ثبت سند حسابداری مثل LedgerPostingService.post (۰۳ §۵-۴): حساب از کلید با ledger.resolve_account (یا account_id صریح)،
-- بُعد شخص از ledger.dimension_value(party_id)، شمارهٔ عطف از core.number_next(سری ledger.journal، 'fy:'+سال)،
-- سرسند با مقادیر کنترلی، سپس سطرها در یک دستور. سطرها: [{"key"|"acct", "dr"|"cr", "party", "dim1", "attrs"}].
-- مانند PostingRequest: مبلغ خالص هر سطر (dr − cr) منفی به طرف دیگر می‌رود و سطر صفر حذف می‌شود (CHECK journal_line_check3)؛
-- اگر هیچ سطری نماند سندی ساخته نمی‌شود (NULL).
CREATE OR REPLACE FUNCTION public.it_jr(p_x text, p_date date, p_module text, p_doc_type text, p_doc_id uuid, p_event text,
                                        p_lines jsonb, p_type text DEFAULT 'module') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_id uuid := uuidv7(); v_co uuid := it_k(p_x || '.CO'); v_fy uuid; n record; v_tot numeric; v_cnt int;
BEGIN
  SELECT coalesce(sum(greatest(x.amt, 0)), 0), count(*) INTO v_tot, v_cnt
    FROM (SELECT coalesce((l->>'dr')::numeric, 0) - coalesce((l->>'cr')::numeric, 0) AS amt FROM jsonb_array_elements(p_lines) l) x
   WHERE x.amt <> 0;
  IF v_cnt = 0 THEN RETURN NULL; END IF;
  SELECT f.id INTO v_fy FROM ledger.fiscal_year f WHERE f.company_id = v_co AND p_date BETWEEN f.start_date AND f.end_date;
  SELECT * INTO n FROM core.number_next(it_k(p_x || '.NS.JRN'), 'fy:' || v_fy, '{seq}', 'ledger.journal', v_id);
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, journal_date, journal_type, status, reference_no, reference_text,
                              number_issued_id, source_module, source_doc_type, source_doc_id, source_event, base_currency, line_count,
                              total_debit_base, total_credit_base, description)
  VALUES (core.current_tenant_id(), v_id, v_co, v_fy, p_date, p_type, 'temporary', n.value, n.formatted, n.number_id,
          p_module, p_doc_type, p_doc_id, p_event, 'IRR', v_cnt, v_tot, v_tot, 'آزمون یکپارچه: ' || p_doc_type);
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, account_id, branch_id, dim1_id, currency, exchange_rate,
                                   debit_txn, credit_txn, debit_base, credit_base, posting_key)
  SELECT core.current_tenant_id(), v_id, row_number() OVER (ORDER BY q.ord)::int, a.id,
         CASE WHEN a.branch_rule <> 'forbidden' THEN it_k(p_x || '.BR') END,
         coalesce((q.l->>'dim1')::uuid,
                  (SELECT dv.id FROM ledger.dimension_value dv WHERE dv.party_id = (q.l->>'party')::uuid AND dv.merged_into_id IS NULL)),
         'IRR', 1, greatest(q.amt, 0), greatest(-q.amt, 0), greatest(q.amt, 0), greatest(-q.amt, 0), q.l->>'key'
    FROM (SELECT o.ord, o.l, coalesce((o.l->>'dr')::numeric, 0) - coalesce((o.l->>'cr')::numeric, 0) AS amt
            FROM jsonb_array_elements(p_lines) WITH ORDINALITY o(l, ord)) q
    JOIN ledger.account a ON a.id = coalesce((q.l->>'acct')::uuid,
           (SELECT r.account_id FROM ledger.resolve_account(v_co, q.l->>'key', p_date, coalesce(q.l->'attrs', '{}'::jsonb)) r))
   WHERE q.amt <> 0;
  RETURN v_id;
END $$;

-- سند موجودی جدا (قرارداد دو سندی CR-C23 / RV-IT2-01؛ ۰۵ §۵-۶، D-C13): StockPostingService از حرکت‌های زندهٔ همان سند با
-- source_module='inventory' و همان source_doc_type/source_doc_id سند مبدأ ثبت می‌کند: برای هر حساب موجودی (asset_account_id حرکت)
-- ارزش لایه‌های move/تسویه، و طرف مقابل با contra_posting_key حرکت (receipt ← purchase.grni، sale_issue ← inventory.cogs).
-- p_reversals: سند حرکت‌های برگشت. حساب کنترلی موجودی (1401، subledger_only) فقط از inventory و migration سند می‌پذیرد.
CREATE OR REPLACE FUNCTION public.it_stock_jr(p_x text, p_date date, p_doc_type text, p_doc_id uuid, p_reversals boolean DEFAULT false,
                                              p_event text DEFAULT 'post') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_lines jsonb;
BEGIN
  SELECT jsonb_agg(q.x ORDER BY q.ord, q.k) INTO v_lines FROM (
    SELECT 1 AS ord, m.asset_account_id::text AS k,
           jsonb_build_object('acct', m.asset_account_id, 'key', 'inventory.asset', 'dr', sum(l.value)) AS x
      FROM inventory.stock_move m
      JOIN inventory.valuation_layer l ON l.tenant_id = m.tenant_id AND l.move_id = m.id AND l.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = p_doc_id AND m.asset_account_id IS NOT NULL AND (m.reversal_of_move_id IS NOT NULL) = p_reversals
     GROUP BY m.asset_account_id
    UNION ALL
    SELECT 2, m.contra_posting_key, jsonb_build_object('key', m.contra_posting_key, 'cr', sum(l.value))
      FROM inventory.stock_move m
      JOIN inventory.valuation_layer l ON l.tenant_id = m.tenant_id AND l.move_id = m.id AND l.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = p_doc_id AND m.asset_account_id IS NOT NULL AND (m.reversal_of_move_id IS NOT NULL) = p_reversals
     GROUP BY m.contra_posting_key) q;
  IF v_lines IS NULL THEN RETURN NULL; END IF;
  RETURN public.it_jr(p_x, p_date, 'inventory', p_doc_type, p_doc_id, p_event, v_lines);
END $$;

-- برگشت یک سند GL (LedgerPostingService.reverse_by_source → ledger.reverse_journal) با شمارهٔ عطف تازه
CREATE OR REPLACE FUNCTION public.it_rev(p_x text, p_journal uuid, p_date date, p_event text DEFAULT 'cancel') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_rev uuid := uuidv7(); n record; v_fy uuid;
BEGIN
  IF p_journal IS NULL THEN RETURN NULL; END IF;
  SELECT f.id INTO v_fy FROM ledger.fiscal_year f WHERE f.company_id = it_k(p_x || '.CO') AND p_date BETWEEN f.start_date AND f.end_date;
  SELECT * INTO n FROM core.number_next(it_k(p_x || '.NS.JRN'), 'fy:' || v_fy, '{seq}', 'ledger.journal', v_rev);
  PERFORM ledger.reverse_journal(p_journal, v_rev, p_date, n.value, n.formatted, NULL, p_event, false, n.number_id);
  RETURN v_rev;
END $$;

CREATE OR REPLACE FUNCTION public.it_acct(p_x text, p_key text, p_date date DEFAULT DATE '2026-05-01', p_attrs jsonb DEFAULT '{}')
RETURNS uuid LANGUAGE sql STABLE AS $$
  SELECT r.account_id FROM ledger.resolve_account(it_k(p_x || '.CO'), p_key, p_date, p_attrs) r
$$;
CREATE OR REPLACE FUNCTION public.it_pdim(p_party uuid) RETURNS uuid
LANGUAGE sql STABLE AS $$ SELECT id FROM ledger.dimension_value WHERE party_id = p_party AND merged_into_id IS NULL $$;
-- ماندهٔ GL یک حساب (بدهکار − بستانکار) تا تاریخ، اختیاری با بُعد جایگاه ۱
CREATE OR REPLACE FUNCTION public.it_gl(p_x text, p_acct uuid, p_as_of date DEFAULT DATE '2027-03-20', p_dim1 uuid DEFAULT NULL)
RETURNS numeric LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(l.debit_base - l.credit_base), 0) FROM ledger.journal_line l
   WHERE l.company_id = it_k(p_x || '.CO') AND l.account_id = p_acct AND l.journal_date <= p_as_of
     AND (p_dim1 IS NULL OR l.dim1_id = p_dim1)
$$;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO hk_app, hk_readonly;

-- ---------- C0: راه‌اندازی شرکت با نقش برنامه (هر دو مستأجر) ----------
-- ledger.provision_tenant + apply_coa_template('ir.general', 1) + سال مالی ۱۴۰۵ و ۱۲ دوره (۰۳ §۵-۷)،
-- بُعد شخص برای هر شخص (۰۴ §۳ «شخص = بُعد»؛ در تولید subscriber رویداد party.created)، سیاست موجودی و انبار (۰۵)،
-- حساب بانک/کشوی صندوق با بُعد (۰۶ T00)، پایانهٔ صندوق، وضعیت همگام‌سازی، روز کاری و شیفت (۰۶ §۵).
CREATE OR REPLACE FUNCTION public.it_c0_setup(x text) RETURNS void
LANGUAGE plpgsql AS $f$
DECLARE v_t uuid; v_co uuid; v_br uuid; v_fy uuid := NULL; d date; i int;
        lens int[] := ARRAY[31,31,31,31,31,31,30,30,30,30,30,29]; v_dt uuid; v_p uuid; v_err text;
BEGIN
    v_t := it_k(x || '.T'); v_co := it_k(x || '.CO'); v_br := it_k(x || '.BR');
    PERFORM ledger.provision_tenant();
    PERFORM ledger.apply_coa_template(v_co, 'ir.general', 1);
    v_fy := uuidv7(); d := DATE '2026-03-21';
    INSERT INTO ledger.fiscal_year (tenant_id, id, company_id, code, name, start_date, end_date, base_currency)
    VALUES (v_t, v_fy, v_co, '1405', 'سال ۱۴۰۵', d, d + 364, 'IRR');
    FOR i IN 1..12 LOOP
      INSERT INTO ledger.fiscal_period (tenant_id, company_id, fiscal_year_id, period_no, name, start_date, end_date)
      VALUES (v_t, v_co, v_fy, i, 'ماه ' || i, d, d + lens[i] - 1);
      d := d + lens[i];
    END LOOP;
    SELECT id INTO v_dt FROM ledger.dimension_type WHERE code = 'party';
    FOREACH v_p IN ARRAY ARRAY[it_k(x || '.CUST'), it_k(x || '.SUP'), it_k(x || '.WALK')] LOOP
      INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name, source_module, source_entity_id)
      SELECT v_t, v_dt, 1, p.code, p.name, 'parties', p.id FROM parties.party p WHERE p.id = v_p;
    END LOOP;
    INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, valuation_method, inventory_mode, cost_pool_scope)
    VALUES (v_t, v_co, DATE '2026-03-21', 'moving_average', 'perpetual', 'company');
    INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name, kind, negative_policy)
    VALUES (v_t, it_k(x || '.WH'), v_co, v_br, 'W1', 'انبار اصلی', 'standard', 'inherit');
    INSERT INTO treasury.bank_account (tenant_id, id, company_id, code, name, bank_code, sheba, account_type)
    VALUES (v_t, it_k(x || '.BANK'), v_co, 'BK1', 'بانک ملت جاری', 'mellat', 'IR350120000000000001234567', 'current');
    INSERT INTO treasury.cash_box (tenant_id, id, company_id, branch_id, code, name, kind) VALUES
      (v_t, it_k(x || '.DRAWER'), v_co, v_br, 'POS1', 'کشوی صندوق ۱', 'pos_drawer'),
      (v_t, it_k(x || '.CASH'),   v_co, v_br, 'MAIN', 'صندوق اصلی', 'main');
    INSERT INTO ledger.dimension_value (tenant_id, id, dimension_type_id, slot, code, name, source_module, source_entity_id)
    SELECT v_t, uuidv7(), dt.id, dt.slot, e.code, e.code, 'treasury', e.id
      FROM (VALUES ('bank_account', it_k(x || '.BANK'), 'BK1'), ('cash_box', it_k(x || '.DRAWER'), 'POS1'), ('cash_box', it_k(x || '.CASH'), 'MAIN')) e(t, id, code)
      JOIN ledger.dimension_type dt ON dt.code = e.t;
    UPDATE treasury.bank_account b SET dimension_value_id = dv.id FROM ledger.dimension_value dv
     WHERE dv.source_entity_id = b.id AND b.id = it_k(x || '.BANK');
    UPDATE treasury.cash_box b SET dimension_value_id = dv.id FROM ledger.dimension_value dv
     WHERE dv.source_entity_id = b.id AND b.id IN (it_k(x || '.DRAWER'), it_k(x || '.CASH'));
    INSERT INTO pos.terminal (tenant_id, id, company_id, branch_id, code, name, device_id, cash_box_id, receipt_series_id, walk_in_party_id, service_modes)
    VALUES (v_t, it_k(x || '.TERM'), v_co, v_br, 'T1', 'صندوق ۱', it_k(x || '.DEV'), it_k(x || '.DRAWER'), it_k(x || '.NS.POS'), it_k(x || '.WALK'), '{retail}');
    INSERT INTO pos.device_sync_state (tenant_id, device_id, terminal_id, last_hash)
    VALUES (v_t, it_k(x || '.DEV'), it_k(x || '.TERM'), pos.genesis_hash(it_k(x || '.DEV')));
    INSERT INTO pos.business_day (tenant_id, id, company_id, branch_id, business_date, opened_at, opened_by)
    VALUES (v_t, it_k(x || '.BD'), v_co, v_br, DATE '2026-05-20', timestamptz '2026-05-20 08:00+03:30', it_k(x || '.U2'));
    INSERT INTO pos.shift (tenant_id, id, company_id, branch_id, terminal_id, business_day_id, cash_box_id, opened_by, opened_at, opening_float, open_cmd_id)
    VALUES (v_t, it_k(x || '.SHIFT'), v_co, v_br, it_k(x || '.TERM'), it_k(x || '.BD'), it_k(x || '.DRAWER'), it_k(x || '.U2'),
            timestamptz '2026-05-20 08:05+03:30', 0, uuidv7());
END $f$;
GRANT EXECUTE ON FUNCTION public.it_c0_setup(text) TO hk_app;
SET ROLE hk_app;
DO $$ BEGIN PERFORM it_ctx('A'); PERFORM it_c0_setup('A'); END $$;
DO $$ BEGIN PERFORM it_ctx('B'); PERFORM it_c0_setup('B'); END $$;


DO $$
DECLARE x text; n int;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT count(*) INTO n FROM ledger.account WHERE company_id = it_k(x || '.CO');
    PERFORM it_rec('C', 'C0.setup[' || x || '] chart applied and year open', n > 0
                   AND (SELECT status FROM ledger.fiscal_year WHERE company_id = it_k(x || '.CO')) = 'open'
                   AND (SELECT count(*) FROM ledger.fiscal_period p JOIN ledger.fiscal_year f ON f.id = p.fiscal_year_id
                         WHERE f.company_id = it_k(x || '.CO')) = 12, n || ' accounts');
  END LOOP;
END $$;

-- ---------- C0b: قراردادهای راه‌اندازی بین بخش‌ها (کدینگ پیش‌فرض ↔ کلیدهای ثبت ماژول‌ها ↔ زیردفترها) ----------
RESET ROLE;
CREATE OR REPLACE FUNCTION public.it_resolve_err(p_co uuid, p_key text) RETURNS text
LANGUAGE plpgsql STABLE AS $$
BEGIN
  PERFORM 1 FROM ledger.resolve_account(p_co, p_key, DATE '2026-05-01', '{}'::jsonb);
  RETURN NULL;
EXCEPTION WHEN OTHERS THEN RETURN SQLERRM;
END $$;
GRANT EXECUTE ON FUNCTION public.it_resolve_err(uuid, text) TO hk_app;
SET ROLE hk_app;
DO $$
DECLARE v text; r record; v_err text;
BEGIN
  PERFORM it_ctx('A');
  -- (۱) هر کلید ثبتی که بخش‌ها در ledger.posting_key ثبت کرده‌اند در کدینگ پیش‌فرض ir.general نگاشت دارد
  --     (وگرنه جریان v1 مالک آن کلید روی شرکت تازه با HK_LEDGER_MAPPING_MISSING می‌ایستد)
  FOR r IN SELECT k.owner_module, string_agg(k.key, ', ' ORDER BY k.key) AS keys
             FROM ledger.posting_key k WHERE it_resolve_err(it_k('A.CO'), k.key) IS NOT NULL GROUP BY 1 ORDER BY 1 LOOP
    PERFORM it_rec('C', 'C0.default_chart_maps_' || r.owner_module || '_keys', false,
                   'ir.general v1 has no posting rule for: ' || r.keys, 'RV-IT2-03', 'ledger');
  END LOOP;
  IF NOT FOUND THEN PERFORM it_rec('C', 'C0.default_chart_maps_every_posting_key', true); END IF;
  -- (۱-ب) تصمیم مالک D3-7: سرفصل پیش‌فرض کامل عرضه می‌شود و همهٔ جریان‌های نسخهٔ ۱ بی‌تنظیم ثبت می‌شوند. کلیدهای جریان‌هایی که مالک
  --       نام برده باید در کاتالوگ باشند (حذف کلید از کاتالوگ بررسی (۱) را بی‌صدا سبز می‌کرد) و در ir.general نگاشت بی‌شرط داشته باشند.
  SELECT string_agg(k || coalesce(' (' || it_resolve_err(it_k('A.CO'), k) || ')', CASE WHEN NOT EXISTS
           (SELECT 1 FROM ledger.posting_key pk WHERE pk.key = k) THEN ' (not in ledger.posting_key)' END), ', ' ORDER BY k) INTO v
    FROM unnest(ARRAY[
      'purchase.grni','purchase.payable','purchase.purchases',                                   -- خرید با GRNI و موجودی ادواری
      'treasury.cheque_bounced','treasury.cheque_receivable','treasury.cheque_in_collection',    -- چک برگشتی
      'treasury.cash_over_short','pos.tips_payable',                                             -- کسری و اضافهٔ صندوق، انعام
      'payroll.eidi_provision','payroll.eidi_expense','payroll.severance_provision','payroll.severance_expense',
      'payroll.leave_provision','payroll.leave_expense',                                         -- ذخیرهٔ عیدی، سنوات، مرخصی
      'tax.vat_settlement','tax.vat_payable','tax.vat_receivable',                               -- تسویهٔ ارزش افزوده
      'assets.disposal_clearing','assets.disposal_gain','assets.disposal_loss',                  -- فروش و کنارگذاری دارایی
      'ledger.fx.unrealized_gain','ledger.fx.unrealized_loss','ledger.fx.realized_gain','ledger.fx.realized_loss'  -- تسعیر (D3-4)
    ]) k
   WHERE NOT EXISTS (SELECT 1 FROM ledger.posting_key pk WHERE pk.key = k) OR it_resolve_err(it_k('A.CO'), k) IS NOT NULL;
  PERFORM it_rec('C', 'C0.D3-7 default chart maps every owner-listed v1 flow', v IS NULL,
                 'owner decision D3-7 flows not ready on a fresh company with ir.general: ' || v, 'D3-7', 'ledger');
  SELECT string_agg(c.posting_key, ', ' ORDER BY c.posting_key) INTO v FROM ledger.posting_key_coverage('ir.general', 1, NULL) c;
  PERFORM it_rec('C', 'C0.D3-7 ir.general template covers every catalogued posting key', v IS NULL,
                 'ledger.posting_key_coverage(ir.general, 1, all modules) lists unmapped keys: ' || v, 'D3-7', 'ledger');
  -- (۲) قرارداد دو سندی (CR-C23، RV-IT2-01؛ ۰۵ §۵-۶، D-C13): سطرهای موجودی و بهای تمام‌شده در سند جدای inventory می‌آیند.
  --     حساب کنترلی موجودی (subledger_only، فقط inventory و migration) سند موجودی را می‌پذیرد و سند sales/purchase را رد می‌کند.
  v_err := it_try_rollback($q$SELECT it_jr('A', DATE '2026-05-01', 'inventory', 'purchase.invoice', uuidv7(), 'post',
             jsonb_build_array(jsonb_build_object('acct', it_acct('A', 'inventory.asset', DATE '2026-05-01',
                                                                  jsonb_build_object('item_posting_group', 'GOODS', 'warehouse', 'W1')),
                                                  'key', 'inventory.asset', 'dr', 1000),
                               jsonb_build_object('key', 'purchase.grni', 'cr', 1000)))$q$);
  PERFORM it_rec('C', 'C0.inventory_journal_posts_with_source_module_inventory', v_err IS NULL,
                 'documented inventory journal (Dr inventory.asset / Cr purchase.grni, source_module=inventory) rejected: ' || v_err,
                 'RV-IT2-01', 'commerce');
  v_err := it_try_rollback($q$SELECT it_jr('A', DATE '2026-05-01', 'sales', 'sales.invoice', uuidv7(), 'post',
             jsonb_build_array(jsonb_build_object('key', 'inventory.cogs', 'dr', 600), jsonb_build_object('key', 'inventory.asset', 'cr', 600)))$q$);
  PERFORM it_rec('C', 'C0.inventory_control_account_rejects_other_modules', v_err LIKE '%HK_LEDGER_CONTROL_ACCOUNT%',
                 'a sales journal that touches the inventory control account must fail with HK_LEDGER_CONTROL_ACCOUNT, got: '
                 || coalesce(v_err, 'accepted'), 'RV-IT2-01', 'ledger');
  -- (۳) هر subledger_kind که کدینگ روی حساب کنترلی گذاشته در ledger.subledger_source ثبت شده (وگرنه check_control_accounts آن را
  --     بی‌صدا رد می‌کند؛ ۰۳ §۵-۱۴ «party: sales، purchase، parties»، ۰۶ D-T01 «زیردفتر اقلام باز مال treasury»)
  SELECT string_agg(DISTINCT a.subledger_kind || ' (' || a.code || ')', ', ') INTO v FROM ledger.account a
   WHERE a.company_id = it_k('A.CO') AND a.subledger_kind IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM ledger.subledger_source s WHERE s.subledger_kind = a.subledger_kind);
  PERFORM it_rec('C', 'C0.every_control_account_kind_has_a_subledger', v IS NULL,
                 'control accounts whose subledger_kind has no ledger.subledger_source row (never reconciled): ' || v, 'RV-IT2-04', 'treasury_pos');
END $$;

-- ---------- C1: فاکتور خرید مستقیم کالا ثبت → ورود انبار + GL + قلم باز تأمین‌کننده (۰۵ §۵-۶ «فاکتور خرید مستقیم کالا»، §۵-۱۰؛ ۰۶ D-T01) ----------
-- PurchaseInvoiceService.post: شماره (core.number_next) ← حرکت انبار receipt با بهای ورودی و asset_account_id حل‌شده (D-C13)
-- ← LedgerPostingService.post سند خرید (بد GRNI / بد مالیات خرید / بس پرداختنی [شخص]) ← StockPostingService سند موجودی جدا
-- (source_module='inventory': بد موجودی / بس GRNI؛ CR-C23) ← OpenItemService.register ← وضعیت posted.
RESET ROLE;
CREATE OR REPLACE FUNCTION public.it_c1_purchase(x text, p_qty numeric, p_unit numeric, p_date date) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_move uuid := uuidv7(); n record; v_j uuid; v_sj uuid; v_acct uuid;
        v_net numeric := p_qty * p_unit; v_vat numeric := trunc(p_qty * p_unit * 10 / 100); v_co uuid := it_k(x || '.CO');
BEGIN
  INSERT INTO purchase.invoice (tenant_id, id, company_id, branch_id, doc_kind, doc_date, supplier_party_id, supplier_invoice_no,
                                currency, currency_minor, stock_mode, warehouse_id, channel)
  VALUES (core.current_tenant_id(), v_inv, v_co, it_k(x || '.BR'), 'invoice', p_date, it_k(x || '.SUP'), 'F-' || substr(v_inv::text, 25),
          'IRR', 0, 'immediate', it_k(x || '.WH'), 'manual');
  INSERT INTO purchase.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price,
                                     gross_amount, net_amount, vat_rate, vat_amount, line_total)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), p_qty, p_qty, p_unit,
          v_net, v_net, 10, v_vat, v_net + v_vat);
  UPDATE purchase.invoice SET gross_amount = v_net, net_amount = v_net, vat_amount = v_vat, total_amount = v_net + v_vat,
         total_base = v_net + v_vat WHERE id = v_inv;
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.PINV'), 'all', 'PI-{seq}', 'purchase.invoice', v_inv);
  v_acct := it_acct(x, 'inventory.asset', p_date, jsonb_build_object('item_posting_group', 'GOODS', 'warehouse', 'W1'));
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base,
                                    uom_id, qty_uom, valuation_rule, input_value, input_cost_status, party_id, asset_account_id,
                                    source_module, source_doc_type, source_doc_id, source_line_id, origin)
  VALUES (core.current_tenant_id(), v_move, v_co, it_k(x || '.BR'), it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), p_date,
          'receipt', p_qty, it_k(x || '.UOM'), p_qty, 'input', v_net, 'known', it_k(x || '.SUP'), v_acct,
          'purchase', 'purchase.invoice', v_inv, v_line, 'online');
  v_j := it_jr(x, p_date, 'purchase', 'purchase.invoice', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'purchase.grni', 'dr', v_net),
           jsonb_build_object('key', 'tax.vat_receivable', 'dr', v_vat),
           jsonb_build_object('key', 'purchase.payable', 'cr', v_net + v_vat, 'party', it_k(x || '.SUP'))));
  v_sj := it_stock_jr(x, p_date, 'purchase.invoice', v_inv);
  INSERT INTO treasury.open_item (tenant_id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_co, it_k(x || '.BR'), it_k(x || '.SUP'), 'supplier', 'payable', 'credit', 'purchase', 'purchase.invoice',
          v_inv, n.formatted, p_date, p_date + 30, 'IRR', v_net + v_vat, v_net + v_vat, v_j);
  UPDATE purchase.invoice SET status = 'posted', posted_at = now(), number_issued_id = n.number_id, doc_no = n.formatted,
         gl_status = 'posted', gl_journal_id = v_j, stock_journal_id = v_sj WHERE id = v_inv;
  INSERT INTO public.it_key VALUES (x || '.PINV1', v_inv) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;

-- ---------- C2: فاکتور فروش با ارزش افزوده ثبت → درآمد/مالیات/دریافتنی + بهای تمام‌شده + خروج انبار + سند مؤدیان (۰۵ §۵-۷) ----------
-- SalesInvoiceService.post: شماره ← حرکت sale_issue ← سند فروش (بد دریافتنی [شخص] / بس درآمد / بس مالیات فروش؛ مبالغ =
-- sales.invoice_gl_expected) ← سند موجودی جدا (بد بهای تمام‌شده / بس موجودی؛ CR-C23) ← قلم باز ← سند مؤدیان ← posted.
-- p_opts فقط برای کاوش‌های منفی C7: gl=one_rial (سند فروش ۱ ریالی)، tax_doc_of (سند مؤدیانِ فاکتور دیگر).
CREATE OR REPLACE FUNCTION public.it_c2_sales(x text, p_qty numeric, p_price numeric, p_date date, p_key text, p_opts jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_move uuid := uuidv7(); n record; v_j uuid; v_sj uuid; v_acct uuid;
        v_gross numeric := trunc(p_qty * p_price); v_vat numeric := trunc(trunc(p_qty * p_price) * 10 / 100);
        v_co uuid := it_k(x || '.CO'); v_tax uuid := uuidv7();
BEGIN
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, customer_party_id,
                             buyer_person_type, buyer_economic_code, buyer_national_id, buyer_postal_code, currency, currency_minor,
                             exchange_rate, prices_include_tax, settlement_method, stock_mode, warehouse_id, moadian_required,
                             moadian_type, moadian_pattern, tax_snapshot, channel, gl_mode, created_by)
  VALUES (core.current_tenant_id(), v_inv, v_co, it_k(x || '.BR'), 'invoice', 'draft', p_date, 'server', it_k(x || '.CUST'),
          'legal', '14003778990', NULL, NULL, 'IRR', 0, 1, false, 'credit', 'immediate', it_k(x || '.WH'), true, 1, 1,
          '{"vat_rule":"rules:vat.standard_rate"}', 'invoice', 'per_document', it_k(x || '.U1'));
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), p_qty, p_qty, p_price, 0,
          v_gross, 0, 0, 0, v_gross, 'truncate', 10, v_vat, 0, 0, 0, 0, v_gross + v_vat, '2710000138624', '1627', 'price_list', '{}');
  UPDATE sales.invoice SET gross_amount = v_gross, net_amount = v_gross, vat_amount = v_vat, total_amount = v_gross + v_vat,
         total_base = v_gross + v_vat WHERE id = v_inv;
  -- (۳) شماره
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.SINV'), 'all', 'SI-{seq}', 'sales.invoice', v_inv);
  -- (۴) کالا: StockPostingService.post_moves — حساب موجودی پیش از درج روی حرکت (D-C13)
  v_acct := it_acct(x, 'inventory.asset', p_date, jsonb_build_object('item_posting_group', 'GOODS', 'warehouse', 'W1'));
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base,
                                    uom_id, qty_uom, valuation_rule, party_id, asset_account_id, source_module, source_doc_type,
                                    source_doc_id, source_line_id, origin)
  VALUES (core.current_tenant_id(), v_move, v_co, it_k(x || '.BR'), it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), p_date,
          'sale_issue', -p_qty, it_k(x || '.UOM'), p_qty, 'pool_out', it_k(x || '.CUST'), v_acct, 'sales', 'sales.invoice', v_inv, v_line, 'online');
  -- (۵) GL: سند فروش (بد دریافتنی / بس درآمد / بس مالیات فروش) و سند موجودی جدا (بد بهای تمام‌شده / بس موجودی)
  IF p_opts->>'gl' = 'one_rial' THEN   -- فقط کاوش C7: سند همان مبدأ با مبلغ نادرست (مثل c_journal در 30_commerce_test)
    v_j := it_jr(x, p_date, 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
             jsonb_build_object('key', 'sales.receivable', 'dr', 1, 'party', it_k(x || '.CUST')), jsonb_build_object('key', 'sales.revenue', 'cr', 1)));
  ELSE
    v_j := it_jr(x, p_date, 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
             jsonb_build_object('key', 'sales.receivable', 'dr', v_gross + v_vat, 'party', it_k(x || '.CUST')),
             jsonb_build_object('key', 'sales.revenue', 'cr', v_gross),
             jsonb_build_object('key', 'tax.vat_payable', 'cr', v_vat)));
  END IF;
  v_sj := it_stock_jr(x, p_date, 'sales.invoice', v_inv);
  -- (۶) قلم باز دریافتنی
  INSERT INTO treasury.open_item (tenant_id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_co, it_k(x || '.BR'), it_k(x || '.CUST'), 'customer', 'receivable', 'debit', 'sales', 'sales.invoice',
          v_inv, n.formatted, p_date, p_date + 30, 'IRR', v_gross + v_vat, v_gross + v_vat, v_j);
  -- (۷) سند مؤدیان (TaxDocumentService.create_for_sales؛ پیش‌نویس، ارسال async)
  IF p_opts ? 'tax_doc_of' THEN         -- فقط کاوش C7: سند مؤدیانِ فاکتور دیگر
    SELECT tax_document_id INTO v_tax FROM sales.invoice WHERE id = it_k(x || '.' || (p_opts->>'tax_doc_of'));
  ELSE
  INSERT INTO tax.invoice (tenant_id, id, company_id, memory_ref, source_kind, sales_invoice_id, source_doc_no, subject, inv_type, pattern,
                           instruction_version, status, created_by)
  VALUES (core.current_tenant_id(), v_tax, v_co, it_k(x || '.MEM'), 'sales_invoice', v_inv, n.formatted, 1, 1, 1, 'RC_IITP.IS-1', 'pending',
          it_k(x || '.U1'));
  END IF;
  -- (۸) سرسند
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, issued_at = now(), posted_at = now(),
         posted_by = it_k(x || '.U1'), gl_journal_id = v_j, stock_journal_id = v_sj, tax_document_id = v_tax WHERE id = v_inv;
  INSERT INTO public.it_key VALUES (x || '.' || p_key, v_inv) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO hk_app;
SET ROLE hk_app;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c1_purchase('A', 10, 1000000, DATE '2026-05-01')$q$);
  PERFORM it_rec('C', 'C1.purchase_invoice_posted[A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c1_purchase('B', 10, 1000000, DATE '2026-05-01')$q$);
  PERFORM it_rec('C', 'C1.purchase_invoice_posted[B]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c2_sales('A', 4, 3000000, DATE '2026-05-10', 'SINV1')$q$);
  PERFORM it_rec('C', 'C2.sales_invoice_posted[A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c2_sales('B', 4, 3000000, DATE '2026-05-10', 'SINV1')$q$);
  PERFORM it_rec('C', 'C2.sales_invoice_posted[B]', v IS NULL, v); END $$;

-- ---------- C1/C2 راستی‌آزمایی: مبالغ GL، زیردفتر موجودی، اقلام باز، پیوند دوطرفهٔ فروش ↔ مؤدیان ----------
DO $$
DECLARE x text; v_inv sales.invoice; v_pinv purchase.invoice; v_bad text; v_n int; v_ar numeric; v_oi numeric; v_inv_gl numeric; v_sub numeric;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT * INTO v_pinv FROM purchase.invoice WHERE id = it_k(x || '.PINV1');
    SELECT * INTO v_inv FROM sales.invoice WHERE id = it_k(x || '.SINV1');
    PERFORM it_rec('C', 'C1.purchase GL = invoice totals [' || x || ']',
      it_gl(x, it_acct(x, 'purchase.payable'), DATE '2026-05-01', it_pdim(it_k(x || '.SUP'))) = -v_pinv.total_amount
      AND it_gl(x, it_acct(x, 'tax.vat_receivable'), DATE '2026-05-01') = v_pinv.vat_amount,
      format('payable %s vs total %s', it_gl(x, it_acct(x, 'purchase.payable'), DATE '2026-05-01'), v_pinv.total_amount));
    -- دو سند (CR-C23): سند خرید از purchase، سند موجودی از inventory؛ GRNI پس از هر دو صفر و موجودی = بهای ورود
    PERFORM it_rec('C', 'C1.purchase and inventory journals clear GRNI [' || x || ']',
      (SELECT source_module FROM ledger.journal WHERE id = v_pinv.gl_journal_id) = 'purchase'
      AND (SELECT source_module || ':' || source_doc_id FROM ledger.journal WHERE id = v_pinv.stock_journal_id) = 'inventory:' || v_pinv.id
      AND it_gl(x, it_acct(x, 'purchase.grni'), DATE '2026-05-01') = 0
      AND it_gl(x, it_acct(x, 'inventory.asset', DATE '2026-05-01', jsonb_build_object('item_posting_group', 'GOODS', 'warehouse', 'W1')),
                DATE '2026-05-01') = v_pinv.net_amount,
      format('grni %s inventory %s stock journal %s', it_gl(x, it_acct(x, 'purchase.grni'), DATE '2026-05-01'),
             it_gl(x, it_acct(x, 'inventory.asset'), DATE '2026-05-01'), v_pinv.stock_journal_id));
    PERFORM it_rec('C', 'C2.sales GL = invoice totals [' || x || ']',
      it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-05-10', it_pdim(it_k(x || '.CUST'))) = v_inv.total_amount
      AND it_gl(x, it_acct(x, 'sales.revenue'), DATE '2026-05-10') = -v_inv.gross_amount
      AND it_gl(x, it_acct(x, 'tax.vat_payable'), DATE '2026-05-10') = -v_inv.vat_amount
      AND v_inv.total_amount = 13200000 AND v_inv.vat_amount = 1200000,
      format('AR %s revenue %s vat %s', it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-05-10'),
             it_gl(x, it_acct(x, 'sales.revenue'), DATE '2026-05-10'), it_gl(x, it_acct(x, 'tax.vat_payable'), DATE '2026-05-10')));
    PERFORM it_rec('C', 'C2.COGS = moving-average cost of issued qty [' || x || ']',
      it_gl(x, it_acct(x, 'inventory.cogs'), DATE '2026-05-10') = 4000000
      AND it_gl(x, it_acct(x, 'inventory.asset'), DATE '2026-05-10') = 6000000
      AND (SELECT source_module || ':' || source_doc_id FROM ledger.journal WHERE id = v_inv.stock_journal_id) = 'inventory:' || v_inv.id
      AND NOT EXISTS (SELECT 1 FROM ledger.journal_line l WHERE l.journal_id = v_inv.gl_journal_id
                        AND l.posting_key IN ('inventory.asset','inventory.cogs')),
      format('cogs %s inventory %s', it_gl(x, it_acct(x, 'inventory.cogs'), DATE '2026-05-10'), it_gl(x, it_acct(x, 'inventory.asset'), DATE '2026-05-10')));
    SELECT coalesce(sum(qty_base), 0) INTO v_sub FROM inventory.stock_move WHERE company_id = it_k(x || '.CO') AND variant_id = it_k(x || '.VAR');
    PERFORM it_rec('C', 'C2.stock quantity after purchase and sale [' || x || ']', v_sub = 6, 'qty ' || v_sub);
    -- زیردفتر موجودی = GL (۰۵ INV-INV-35)
    SELECT count(*), string_agg(subledger_kind || ':' || coalesce(gl_base, 0) || '/' || coalesce(sub_base, 0), ', ') INTO v_n, v_bad
      FROM ledger.check_control_accounts(it_k(x || '.CO'), DATE '2026-05-10') WHERE subledger_kind = 'inventory';
    PERFORM it_rec('C', 'C2.inventory subledger reconciles to GL [' || x || ']', v_n = 0, v_bad);
    -- زیردفتر اقلام باز = GL به تفکیک حساب و شخص (۰۶ D-T01): treasury نوع party را در ledger.subledger_source ثبت کرده است
    -- (treasury.subledger_party؛ RV-IT2-04)، پس همان ledger.check_control_accounts داوری می‌کند
    SELECT count(*), string_agg(coalesce(gl_base, 0) || '/' || coalesce(sub_base, 0), ', ') INTO v_n, v_bad
      FROM ledger.check_control_accounts(it_k(x || '.CO'), DATE '2026-05-10') WHERE subledger_kind = 'party' AND problem = 'difference';
    SELECT coalesce(sum(CASE direction WHEN 'debit' THEN amount_base - allocated_amount ELSE -(amount_base - allocated_amount) END), 0) INTO v_oi
      FROM treasury.open_item WHERE company_id = it_k(x || '.CO') AND party_id = it_k(x || '.CUST') AND account_class = 'receivable' AND status <> 'cancelled';
    v_ar := it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-05-10', it_pdim(it_k(x || '.CUST')));
    PERFORM it_rec('C', 'C2.open items = GL receivable for the customer [' || x || ']', v_n = 0 AND v_oi = v_ar AND v_ar = v_inv.total_amount,
                   format('check_control_accounts(party) differences: %s; open items %s GL %s', coalesce(v_bad, '-'), v_oi, v_ar));
    -- پیوند دوطرفهٔ فروش ↔ سند مؤدیان
    PERFORM it_rec('C', 'C2.sales invoice <-> tax document link [' || x || ']',
      (SELECT t.sales_invoice_id FROM tax.invoice t WHERE t.id = v_inv.tax_document_id) = v_inv.id, NULL);
  END LOOP;
END $$;

-- RV-IT2-04 شاهد (CR-T24): از 06:CR-T18 حساب کنترلی 1201 فقط از sales، purchase، treasury، payroll و migration سند می‌پذیرد،
-- پس (۱) سند دستی ledger روی آن پیشاپیش با HK_LEDGER_CONTROL_ACCOUNT رد می‌شود (همتای T37/T39 در 40_treasury_pos_test)؛ و (۲) رانش
-- واقعی فقط از ماژول مجاز بی ثبت قلم باز (OpenItemService.register) ممکن است، و ledger.check_control_accounts باید همان را با
-- اختلاف party گزارش کند. نگهبان سست نمی‌شود: سند (۲) در زیرتراکنش برگشتی است.
DO $$
DECLARE v_n int; v_err text; v_manual text;
BEGIN
  PERFORM it_ctx('A');
  BEGIN
    PERFORM it_jr('A', DATE '2026-05-11', 'ledger', 'ledger.manual', uuidv7(), 'post', jsonb_build_array(
              jsonb_build_object('key', 'sales.receivable', 'dr', 777, 'party', it_k('A.CUST')),
              jsonb_build_object('key', 'sales.revenue', 'cr', 777)), 'manual');
    v_manual := '<accepted>';
  EXCEPTION WHEN OTHERS THEN v_manual := SQLERRM;
  END;
  PERFORM it_rec('C', 'C2.manual journal on the receivable control account is refused up front', v_manual LIKE 'HK_LEDGER_CONTROL_ACCOUNT:%',
                 'manual Dr 1201 [customer] 777 / Cr 6101: ' || v_manual, 'CR-T18', 'ledger');
  BEGIN
    PERFORM it_jr('A', DATE '2026-05-11', 'sales', 'sales.invoice', uuidv7(), 'post', jsonb_build_array(
              jsonb_build_object('key', 'sales.receivable', 'dr', 777, 'party', it_k('A.CUST')),
              jsonb_build_object('key', 'sales.revenue', 'cr', 777)));
    SELECT count(*) INTO v_n FROM ledger.check_control_accounts(it_k('A.CO'), DATE '2026-05-11')
     WHERE subledger_kind = 'party' AND problem = 'difference';
    RAISE EXCEPTION 'IT_ROLLBACK:%', v_n;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM NOT LIKE 'IT_ROLLBACK:%' THEN v_err := SQLERRM; END IF;
    v_n := CASE WHEN SQLERRM LIKE 'IT_ROLLBACK:%' THEN split_part(SQLERRM, ':', 2)::int END;
  END;
  PERFORM it_rec('C', 'C2.receivable drift without an open item is detected by ledger.check_control_accounts', v_n > 0,
                 coalesce(v_err, 'sales journal Dr 1201 [customer] 777 / Cr 6101 without an open item left AR GL <> open items, check_control_accounts returned ' || v_n || ' rows'),
                 'RV-IT2-04', 'treasury_pos');
END $$;

-- ---------- C3: دریافت از مشتری با چک → ثبت چک (R1) → واگذاری به بانک (R2) → وصول (R3) → GL؛ تسویهٔ قلم باز (۰۶ §۵، D-T09) ----------
-- ReceiptService (MoneyDocumentService.create_and_post) + ChequeService.receive/deposit/collect + OpenItemService.allocate
RESET ROLE;
CREATE OR REPLACE FUNCTION public.it_c3_cheque(x text, p_sayad text) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_doc uuid := uuidv7(); v_chq uuid := uuidv7(); n record; v_j1 uuid; v_j2 uuid; v_j3 uuid; v_co uuid := it_k(x || '.CO');
        v_amt numeric; v_inv uuid := it_k(x || '.SINV1'); v_rcpt_item uuid := uuidv7(); v_bank uuid := it_k(x || '.BANK'); v_bdim uuid;
        v_hold uuid; v_coll uuid;
BEGIN
  SELECT total_amount INTO v_amt FROM sales.invoice WHERE id = v_inv;
  SELECT dimension_value_id INTO v_bdim FROM treasury.bank_account WHERE id = v_bank;
  v_hold := it_acct(x, 'treasury.cheque_receivable', DATE '2026-05-15'); v_coll := it_acct(x, 'treasury.cheque_in_collection', DATE '2026-05-20');
  -- سند دریافت (پیش‌نویس) با ابزار «چک» و طرف «مشتری»
  INSERT INTO treasury.money_document (tenant_id, id, company_id, branch_id, direction, doc_date, party_id, total_amount, created_by)
  VALUES (core.current_tenant_id(), v_doc, v_co, it_k(x || '.BR'), 'receipt', DATE '2026-05-15', it_k(x || '.CUST'), v_amt, it_k(x || '.U1'));
  INSERT INTO treasury.cheque (tenant_id, id, company_id, branch_id, direction, purpose, state, medium, sayad_id, amount, amount_base,
                               issue_date, due_date, drawer_name, received_from_party_id, sayad_state, origin, money_document_id, created_by)
  VALUES (core.current_tenant_id(), v_chq, v_co, it_k(x || '.BR'), 'received', 'payment', 'in_hand', 'electronic', p_sayad, v_amt, v_amt,
          DATE '2026-05-15', DATE '2026-06-15', 'مشتری حقوقی', it_k(x || '.CUST'), 'not_inquired', 'receipt', v_doc, it_k(x || '.U1'));
  INSERT INTO treasury.money_instrument (tenant_id, document_id, line_no, kind, amount, cheque_id)
  VALUES (core.current_tenant_id(), v_doc, 1, 'cheque', v_amt, v_chq);
  INSERT INTO treasury.money_counter_line (tenant_id, document_id, line_no, kind, party_id, party_role, amount)
  VALUES (core.current_tenant_id(), v_doc, 1, 'party', it_k(x || '.CUST'), 'customer', v_amt);
  -- R1: بد اسناد دریافتنی [شخص] / بس دریافتنی تجاری [شخص] (قالب کاتالوگ: @holding / @counter)
  v_j1 := it_jr(x, DATE '2026-05-15', 'treasury', 'treasury.receipt', v_doc, 'post', jsonb_build_array(
            jsonb_build_object('acct', v_hold, 'key', 'treasury.cheque_receivable', 'dr', v_amt, 'party', it_k(x || '.CUST')),
            jsonb_build_object('key', 'sales.receivable', 'cr', v_amt, 'party', it_k(x || '.CUST'))));
  INSERT INTO treasury.cheque_event (tenant_id, cheque_id, seq, kind, transition_code, to_state, event_date, collected_after, long_term_after,
                                     journal_id, money_document_id, holding_account_id, holding_dim_value_id, holding_amount, holding_amount_base, actor_id)
  VALUES (core.current_tenant_id(), v_chq, 1, 'transition', 'R1', 'in_hand', DATE '2026-05-15', 0, false, v_j1, v_doc,
          v_hold, it_pdim(it_k(x || '.CUST')), v_amt, v_amt, it_k(x || '.U1'));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.RCPT'), 'all', 'RC-{seq}', 'treasury.receipt', v_doc);
  UPDATE treasury.money_document SET status = 'posted', journal_id = v_j1, number_issued_id = n.number_id, doc_no = n.formatted,
         posted_at = now(), posted_by = it_k(x || '.U1') WHERE id = v_doc;
  -- قلم باز بستانکار دریافت و تخصیص به قلم بدهکار فاکتور
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_rcpt_item, v_co, it_k(x || '.BR'), it_k(x || '.CUST'), 'customer', 'receivable', 'credit', 'treasury',
          'treasury.receipt', v_doc, n.formatted, DATE '2026-05-15', DATE '2026-05-15', 'IRR', v_amt, v_amt, v_j1);
  INSERT INTO treasury.allocation (tenant_id, company_id, debit_item_id, credit_item_id, amount, currency, allocation_date, created_by)
  SELECT core.current_tenant_id(), v_co, oi.id, v_rcpt_item, v_amt, 'IRR', DATE '2026-05-15', it_k(x || '.U1')
    FROM treasury.open_item oi WHERE oi.source_doc_id = v_inv AND oi.direction = 'debit';
  -- R2: واگذاری به بانک — بد در جریان وصول [بانک] / بس اسناد دریافتنی [شخص]
  v_j2 := it_jr(x, DATE '2026-05-20', 'treasury', 'treasury.cheque', v_chq, lower('R2') || ':2', jsonb_build_array(
            jsonb_build_object('acct', v_coll, 'key', 'treasury.cheque_in_collection', 'dr', v_amt, 'dim1', v_bdim),
            jsonb_build_object('acct', v_hold, 'key', 'treasury.cheque_receivable', 'cr', v_amt, 'party', it_k(x || '.CUST'))));
  INSERT INTO treasury.cheque_event (tenant_id, cheque_id, seq, kind, transition_code, from_state, to_state, event_date, collected_after, long_term_after,
                                     journal_id, bank_account_id, deposit_bank_after, holding_account_id, holding_dim_value_id, holding_amount, holding_amount_base, actor_id)
  VALUES (core.current_tenant_id(), v_chq, 2, 'transition', 'R2', 'in_hand', 'deposited', DATE '2026-05-20', 0, false,
          v_j2, v_bank, v_bank, v_coll, v_bdim, v_amt, v_amt, it_k(x || '.U1'));
  -- R3: وصول — بد بانک [بانک] / بس در جریان وصول [بانک]
  v_j3 := it_jr(x, DATE '2026-06-16', 'treasury', 'treasury.cheque', v_chq, lower('R3') || ':3', jsonb_build_array(
            jsonb_build_object('key', 'treasury.bank', 'dr', v_amt, 'dim1', v_bdim),
            jsonb_build_object('acct', v_coll, 'key', 'treasury.cheque_in_collection', 'cr', v_amt, 'dim1', v_bdim)));
  INSERT INTO treasury.cheque_event (tenant_id, cheque_id, seq, kind, transition_code, from_state, to_state, event_date, amount, collected_after,
                                     long_term_after, journal_id, bank_account_id, deposit_bank_after, actor_id)
  VALUES (core.current_tenant_id(), v_chq, 3, 'transition', 'R3', 'deposited', 'collected', DATE '2026-06-16', v_amt, v_amt, false,
          v_j3, v_bank, v_bank, it_k(x || '.U1'));
  INSERT INTO public.it_key VALUES (x || '.CHQ1', v_chq), (x || '.RCPT1', v_doc) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_chq;
END $$;
GRANT EXECUTE ON FUNCTION public.it_c3_cheque(text, text) TO hk_app;
SET ROLE hk_app;
-- قرارداد ۰۶ §۵-۶ (ChequeService.transition): PostingRequest(source_doc_type='treasury.cheque', source_event=lower(code)||':'||seq)
-- (RV-IT2-05؛ 40_treasury_pos_test T30 هر کد کاتالوگ را با CHECK journal_source_event_check ledger می‌سنجد). کاوش زیر همان قالب را
-- روی ledger واقعی می‌آزماید؛ قالب قدیمِ بزرگ‌حرف ('R2:2') را ledger رد می‌کند (CHECK).
DO $$ DECLARE v text; v_old text; BEGIN PERFORM it_ctx('A');
  v := it_try_rollback($q$SELECT it_jr('A', DATE '2026-05-20', 'treasury', 'treasury.cheque', uuidv7(), lower('R2') || ':' || 2, jsonb_build_array(
         jsonb_build_object('key', 'treasury.bank', 'dr', 10, 'dim1', (SELECT dimension_value_id FROM treasury.bank_account WHERE id = it_k('A.BANK'))),
         jsonb_build_object('key', 'treasury.cash', 'cr', 10, 'dim1', (SELECT dimension_value_id FROM treasury.cash_box WHERE id = it_k('A.CASH')))))$q$);
  v_old := it_try_rollback($q$SELECT it_jr('A', DATE '2026-05-20', 'treasury', 'treasury.cheque', uuidv7(), 'R2:2', jsonb_build_array(
         jsonb_build_object('key', 'treasury.bank', 'dr', 10, 'dim1', (SELECT dimension_value_id FROM treasury.bank_account WHERE id = it_k('A.BANK'))),
         jsonb_build_object('key', 'treasury.cash', 'cr', 10, 'dim1', (SELECT dimension_value_id FROM treasury.cash_box WHERE id = it_k('A.CASH')))))$q$);
  PERFORM it_rec('C', 'C3.ledger accepts the documented cheque source_event lower(code):seq (r2:2)',
                 v IS NULL AND v_old LIKE '23514:%journal_source_event_check%',
                 format('r2:2 -> %s; R2:2 -> %s', coalesce(v, 'accepted'), coalesce(v_old, 'accepted'))); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c3_cheque('A', '1111222233334444')$q$);
  PERFORM it_rec('C', 'C3.cheque receipt -> deposit -> collect posted [A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c3_cheque('B', '1111222233334444')$q$);
  PERFORM it_rec('C', 'C3.cheque receipt -> deposit -> collect posted [B]', v IS NULL, v); END $$;

-- C3 راستی‌آزمایی: وضعیت چک، زیردفتر چک = GL در هر سه تاریخ (۰۶ INV-CHQ-14)، بانک، تسویهٔ اقلام باز، دریافتنی صفر
DO $$
DECLARE x text; c treasury.cheque; v_n int; v_bad text; d date; v_bdim uuid;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT * INTO c FROM treasury.cheque WHERE id = it_k(x || '.CHQ1');
    SELECT dimension_value_id INTO v_bdim FROM treasury.bank_account WHERE id = it_k(x || '.BANK');
    PERFORM it_rec('C', 'C3.cheque collected via events [' || x || ']',
                   c.state = 'collected' AND c.collected_amount = c.amount AND c.last_event_seq = 3, format('%s %s/%s', c.state, c.collected_amount, c.amount));
    FOREACH d IN ARRAY ARRAY[DATE '2026-05-15', DATE '2026-05-20', DATE '2026-06-16'] LOOP
      SELECT count(*), string_agg(coalesce(gl_base, 0) || '/' || coalesce(sub_base, 0), ', ') INTO v_n, v_bad
        FROM ledger.check_control_accounts(it_k(x || '.CO'), d) WHERE subledger_kind LIKE 'cheque%';
      PERFORM it_rec('C', 'C3.cheque subledger = GL on ' || d || ' [' || x || ']', v_n = 0, v_bad);
    END LOOP;
    PERFORM it_rec('C', 'C3.bank and receivable balances after collection [' || x || ']',
      it_gl(x, it_acct(x, 'treasury.bank'), DATE '2026-06-16', v_bdim) = c.amount
      AND it_gl(x, it_acct(x, 'treasury.cheque_receivable'), DATE '2026-06-16') = 0
      AND it_gl(x, it_acct(x, 'treasury.cheque_in_collection'), DATE '2026-06-16') = 0
      AND it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-06-16', it_pdim(it_k(x || '.CUST'))) = 0,
      format('bank %s chq %s coll %s AR %s', it_gl(x, it_acct(x, 'treasury.bank'), DATE '2026-06-16', v_bdim),
             it_gl(x, it_acct(x, 'treasury.cheque_receivable'), DATE '2026-06-16'), it_gl(x, it_acct(x, 'treasury.cheque_in_collection'), DATE '2026-06-16'),
             it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-06-16', it_pdim(it_k(x || '.CUST')))));
    PERFORM it_rec('C', 'C3.invoice and receipt open items closed by allocation [' || x || ']',
      (SELECT count(*) FROM treasury.open_item WHERE party_id = it_k(x || '.CUST') AND status = 'closed') = 2
      AND (SELECT status FROM treasury.money_document WHERE id = it_k(x || '.RCPT1')) = 'posted', NULL);
  END LOOP;
END $$;

-- ---------- C4: رسید صندوق (فرمان امضاشدهٔ دستگاه) → فاکتور فروش → رسید نقد خزانه (۰۶ §۵ TicketService.ingest، §۵-۱۶، §۵-۲۰؛ ۰۵ §۵-۷ post_from_pos) ----------
-- تصمیم مالک D3-6: شمارهٔ چاپ‌شده روی رسید صندوق همان شمارهٔ فاکتور فروش در دفاتر و سامانهٔ مؤدیان است و هر صندوق سری بی‌فاصله و
-- پیشونددار خودش را دارد. پس فاکتور صندوق number_source='device' و شمارهٔ رسید همان دستگاه (core.number_issued با doc_type
-- 'pos.ticket'، doc_id = رسید، device_id = دستگاه) را می‌گیرد و هیچ شمارهٔ سروری مصرف نمی‌کند (RV-IT2-06، CR-C23).
RESET ROLE;
-- گام ۱ تا ۳: فرمان امضاشده با payload §۵-۱۶ (جمع‌ها رشتهٔ دهدهی؛ ticket = همان payload امضاشده، RV-TP-21)، شمارهٔ رسید روی سری
-- دستگاه، سپس رسید + سطر + پرداخت نقد. p_no: مقدار بعدی سری دستگاه.
CREATE OR REPLACE FUNCTION public.it_c4_ticket(x text, p_no int DEFAULT 1, p_key text DEFAULT 'TICKET1') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_t uuid := uuidv7(); v_cmd uuid := uuidv7(); v_batch uuid := uuidv7(); v_dev uuid := it_k(x || '.DEV'); s pos.device_sync_state;
        v_body text; v_at timestamptz := timestamptz '2026-05-20 10:00+03:30' + p_no * interval '1 minute'; v_num uuid;
        v_no text := x || '1-' || lpad(p_no::text, 6, '0');
BEGIN
  SELECT * INTO s FROM pos.device_sync_state WHERE device_id = v_dev;
  INSERT INTO pos.sync_batch (tenant_id, id, device_id, client_batch_id, device_sent_at, clock_offset_ms, first_seq, last_seq, command_count)
  VALUES (core.current_tenant_id(), v_batch, v_dev, uuidv7(), v_at, 0, s.last_seq + 1, s.last_seq + 1, 1);
  v_body := jsonb_build_object('v', 1, 'cmd_id', v_cmd, 'device_id', v_dev, 'device_seq', s.last_seq + 1, 'type', 'sale.completed',
                               'schema_version', 1, 'occurred_at', to_char(v_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                               'prev_hash', encode(s.last_hash, 'hex'),
                               'payload', jsonb_build_object(
                                 'ticket_id', v_t, 'subtotal', '3000000', 'tax_total', '300000', 'tip_amount', '0', 'total', '3300000',
                                 'amount_unit', 'IRR',
                                 'lines', jsonb_build_array(jsonb_build_object('line_no', 1, 'item_id', it_k(x || '.ITEM'), 'variant_id', it_k(x || '.VAR'),
                                                                               'qty', '1', 'unit_price', '3000000', 'line_net', '3000000', 'tax_amount', '300000')),
                                 'payments', jsonb_build_array(jsonb_build_object('method', 'cash', 'amount', '3300000', 'tendered', '3500000',
                                                                                  'change_given', '200000'))))::text;
  INSERT INTO pos.device_command (tenant_id, device_id, device_seq, cmd_id, type, schema_version, occurred_at, body, prev_hash, hash, sig,
                                  sig_alg, batch_id, clock_offset_ms)
  VALUES (core.current_tenant_id(), v_dev, s.last_seq + 1, v_cmd, 'sale.completed', 1, v_at, v_body, s.last_hash,
          sha256(convert_to(v_body, 'UTF8')), decode(repeat('ab', 64), 'hex'), 'ed25519', v_batch, 0);
  -- گام ۲: شمارهٔ رسید روی سری دستگاه (doc_type pos.ticket؛ پیشوند دستگاه x1-)
  v_num := core.number_record_external(it_k(x || '.NS.POS'), 'all', p_no, v_no, 'pos.ticket', v_t, v_dev);
  -- گام ۳: رسید + سطر + پرداخت نقد
  INSERT INTO pos.ticket (tenant_id, id, company_id, branch_id, terminal_id, shift_id, business_day_id, device_id, cmd_id, kind, order_type,
                          ticket_no, number_issued_id, customer_party_id, subtotal, tax_total, tip_amount, total, occurred_at, cashier_user_id)
  VALUES (core.current_tenant_id(), v_t, it_k(x || '.CO'), it_k(x || '.BR'), it_k(x || '.TERM'), it_k(x || '.SHIFT'), it_k(x || '.BD'),
          v_dev, v_cmd, 'sale', 'retail', v_no, v_num, it_k(x || '.WALK'), 3000000, 300000, 0, 3300000, v_at, it_k(x || '.U2'));
  INSERT INTO pos.ticket_line (tenant_id, ticket_id, line_no, direction, item_id, variant_id, uom_id, qty, unit_price, price_source,
                               line_gross, line_net, tax_amount)
  VALUES (core.current_tenant_id(), v_t, 1, 'sale', it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 3000000, 'list',
          3000000, 3000000, 300000);
  INSERT INTO pos.ticket_payment (tenant_id, ticket_id, line_no, method, amount, tendered, change_given)
  VALUES (core.current_tenant_id(), v_t, 1, 'cash', 3300000, 3500000, 200000);
  INSERT INTO public.it_key VALUES (x || '.' || p_key, v_t) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_t;
END $$;

-- گام ۴: SalesInvoiceService.post_from_pos — channel='pos'، number_source='device'، device_id، pos_ticket_id و شمارهٔ همان رسید (D3-6)؛
-- حرکت آفلاین با device_id؛ سند فروش و سند موجودی جدا (CR-C23)؛ قلم باز مشتری عمومی؛ سند مؤدیان نوع ۲ با همان شماره.
-- گام ۵: ReceiptService.record_and_allocate — رسید خزانه origin='pos'، origin_ref=رسید: بد کشوی صندوق [کشو] / بس دریافتنی [مشتری]،
-- با قلم باز بستانکار و تخصیص به قلم فاکتور. گام ۸: رسید posted با پیوندها.
-- p_number='server' فقط برای کاوش منفی: شمارهٔ سرور سری sales.invoice به‌جای شمارهٔ رسید.
CREATE OR REPLACE FUNCTION public.it_c4_post_from_pos(x text, p_ticket uuid, p_number text DEFAULT 'ticket') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE t pos.ticket; v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_acct uuid; v_move uuid := uuidv7(); v_j uuid; v_sj uuid; n record;
        v_num uuid; v_no text; v_tax uuid := uuidv7(); v_doc uuid := uuidv7(); v_rj uuid; v_inv_item uuid := uuidv7(); v_rc_item uuid := uuidv7();
        v_ddim uuid; v_d date := DATE '2026-05-20';
BEGIN
  SELECT * INTO t FROM pos.ticket WHERE id = p_ticket;
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, device_id, pos_ticket_id,
                             customer_party_id, buyer_person_type, currency, currency_minor, exchange_rate, prices_include_tax,
                             settlement_method, stock_mode, warehouse_id, moadian_required, moadian_type, moadian_pattern, tax_snapshot,
                             channel, source_ref, gl_mode)
  VALUES (core.current_tenant_id(), v_inv, t.company_id, t.branch_id, 'invoice', 'draft', v_d, 'device', t.device_id, t.id,
          t.customer_party_id, 'natural', 'IRR', 0, 1, false, 'cash', 'immediate', it_k(x || '.WH'), true, 2, 1,
          '{"vat_rule":"rules:vat.standard_rate"}', 'pos', 'pos:' || t.cmd_id, 'per_document');
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 1, 3000000, 0,
          3000000, 0, 0, 0, 3000000, 'truncate', 10, 300000, 0, 0, 0, 0, 3300000, '2710000138624', '1627', 'price_list', '{}');
  UPDATE sales.invoice SET gross_amount = 3000000, net_amount = 3000000, vat_amount = 300000, total_amount = 3300000, total_base = 3300000
   WHERE id = v_inv;
  v_acct := it_acct(x, 'inventory.asset', v_d, jsonb_build_object('item_posting_group', 'GOODS', 'warehouse', 'W1'));
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base,
                                    uom_id, qty_uom, valuation_rule, party_id, asset_account_id, source_module, source_doc_type,
                                    source_doc_id, source_line_id, origin, device_id)
  VALUES (core.current_tenant_id(), v_move, t.company_id, t.branch_id, it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d,
          'sale_issue', -1, it_k(x || '.UOM'), 1, 'pool_out', t.customer_party_id, v_acct, 'sales', 'sales.invoice', v_inv, v_line,
          'offline_device', t.device_id);
  v_j := it_jr(x, v_d, 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'sales.receivable', 'dr', 3300000, 'party', t.customer_party_id),
           jsonb_build_object('key', 'sales.revenue', 'cr', 3000000), jsonb_build_object('key', 'tax.vat_payable', 'cr', 300000)));
  v_sj := it_stock_jr(x, v_d, 'sales.invoice', v_inv);
  -- شمارهٔ فاکتور = شمارهٔ رسید همان دستگاه (D3-6)
  IF p_number = 'server' THEN
    SELECT * INTO n FROM core.number_next(it_k(x || '.NS.SINV'), 'all', 'SI-{seq}', 'sales.invoice', v_inv);
    v_num := n.number_id; v_no := n.formatted;
  ELSE
    v_num := t.number_issued_id; v_no := t.ticket_no;
  END IF;
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module,
                                  source_doc_type, source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_inv_item, t.company_id, t.branch_id, t.customer_party_id, 'customer', 'receivable', 'debit', 'sales',
          'sales.invoice', v_inv, v_no, v_d, v_d, 'IRR', 3300000, 3300000, v_j);
  INSERT INTO tax.invoice (tenant_id, id, company_id, memory_ref, source_kind, sales_invoice_id, source_doc_no, subject, inv_type, pattern,
                           instruction_version, status)
  VALUES (core.current_tenant_id(), v_tax, t.company_id, it_k(x || '.MEM'), 'sales_invoice', v_inv, v_no, 1, 2, 1, 'RC_IITP.IS-1', 'pending');
  UPDATE sales.invoice SET status = 'posted', number_issued_id = v_num, doc_no = v_no, issued_at = t.occurred_at,
         posted_at = now(), gl_journal_id = v_j, stock_journal_id = v_sj, tax_document_id = v_tax WHERE id = v_inv;
  -- گام ۵: رسید نقد کشو
  SELECT dimension_value_id INTO v_ddim FROM treasury.cash_box WHERE id = it_k(x || '.DRAWER');
  INSERT INTO treasury.money_document (tenant_id, id, company_id, branch_id, direction, doc_date, party_id, total_amount, origin, origin_ref, created_by)
  VALUES (core.current_tenant_id(), v_doc, t.company_id, t.branch_id, 'receipt', v_d, t.customer_party_id, 3300000, 'pos', t.id, it_k(x || '.U2'));
  INSERT INTO treasury.money_instrument (tenant_id, document_id, line_no, kind, amount, cash_box_id)
  VALUES (core.current_tenant_id(), v_doc, 1, 'cash', 3300000, it_k(x || '.DRAWER'));
  INSERT INTO treasury.money_counter_line (tenant_id, document_id, line_no, kind, party_id, party_role, amount)
  VALUES (core.current_tenant_id(), v_doc, 1, 'party', t.customer_party_id, 'customer', 3300000);
  v_rj := it_jr(x, v_d, 'treasury', 'treasury.receipt', v_doc, 'post', jsonb_build_array(
            jsonb_build_object('key', 'treasury.cash', 'dr', 3300000, 'dim1', v_ddim),
            jsonb_build_object('key', 'sales.receivable', 'cr', 3300000, 'party', t.customer_party_id)));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.RCPT'), 'all', 'RC-{seq}', 'treasury.receipt', v_doc);
  UPDATE treasury.money_document SET status = 'posted', journal_id = v_rj, number_issued_id = n.number_id, doc_no = n.formatted,
         posted_at = now(), posted_by = it_k(x || '.U2') WHERE id = v_doc;
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module,
                                  source_doc_type, source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_rc_item, t.company_id, t.branch_id, t.customer_party_id, 'customer', 'receivable', 'credit', 'treasury',
          'treasury.receipt', v_doc, n.formatted, v_d, v_d, 'IRR', 3300000, 3300000, v_rj);
  INSERT INTO treasury.allocation (tenant_id, company_id, debit_item_id, credit_item_id, amount, currency, allocation_date, created_by)
  VALUES (core.current_tenant_id(), t.company_id, v_inv_item, v_rc_item, 3300000, 'IRR', v_d, it_k(x || '.U2'));
  -- گام ۸
  UPDATE pos.ticket SET posting_status = 'posted', sales_doc_id = v_inv, money_document_id = v_doc, tax_doc_id = v_tax, posted_at = now()
   WHERE id = p_ticket;
  INSERT INTO public.it_key VALUES (x || '.POSINV1', v_inv), (x || '.POSRCPT1', v_doc) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;
GRANT EXECUTE ON FUNCTION public.it_c4_ticket(text, int, text), public.it_c4_post_from_pos(text, uuid, text) TO hk_app;
SET ROLE hk_app;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c4_ticket('A')$q$);
  PERFORM it_rec('C', 'C4.ticket stored from a signed device command [A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c4_ticket('B')$q$);
  PERFORM it_rec('C', 'C4.ticket stored from a signed device command [B]', v IS NULL, v); END $$;
-- رسید دوم A (شمارهٔ بعدی همان دستگاه) در review می‌ماند (۰۶ §۵-۲۰ گام ۸)؛ کاوش B2.5 روی آن FK pos → sales را می‌سنجد
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c4_ticket('A', 2, 'TICKET2'); UPDATE pos.ticket SET posting_status = 'review' WHERE id = it_k('A.TICKET2')$q$);
  PERFORM it_rec('C', 'C4.second ticket of the same device stored and left in review [A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  -- D3-6 (منفی): فاکتور صندوق شمارهٔ سرور sales.invoice نمی‌گیرد؛ فقط شمارهٔ رسید همان دستگاه
  v := it_try_rollback($q$SELECT it_c4_post_from_pos('A', it_k('A.TICKET1'), 'server')$q$);
  PERFORM it_rec('C', 'C4.pos invoice rejects a server number (D3-6: receipt number = invoice number)', v LIKE '%HK_COMMERCE_NUMBER_LINK%',
                 'POS invoice with a server sales.invoice number: ' || coalesce(v, 'accepted'), 'RV-IT2-06', 'commerce'); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c4_post_from_pos('A', it_k('A.TICKET1'))$q$);
  PERFORM it_rec('C', 'C4.post_from_pos: ticket -> sales invoice -> cash receipt [A]', v IS NULL, v, 'RV-IT2-06', 'commerce'); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c4_post_from_pos('B', it_k('B.TICKET1'))$q$);
  PERFORM it_rec('C', 'C4.post_from_pos: ticket -> sales invoice -> cash receipt [B]', v IS NULL, v, 'RV-IT2-06', 'commerce'); END $$;
-- C4 راستی‌آزمایی: D3-6 (شمارهٔ رسید = شمارهٔ فاکتور = شمارهٔ سند مؤدیان؛ سری پیشونددار همان دستگاه)، حرکت آفلاین با دستگاه،
-- پیوندهای رسید، تسویهٔ قلم باز با رسید نقد و ماندهٔ کشو
DO $$
DECLARE x text; t pos.ticket; i sales.invoice; v_ok boolean; v_ddim uuid;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT * INTO t FROM pos.ticket WHERE id = it_k(x || '.TICKET1');
    SELECT * INTO i FROM sales.invoice WHERE id = t.sales_doc_id;
    v_ok := i.number_source = 'device' AND i.pos_ticket_id = t.id AND i.device_id = t.device_id
        AND i.number_issued_id = t.number_issued_id AND i.doc_no = t.ticket_no AND t.ticket_no LIKE x || '1-%'
        AND EXISTS (SELECT 1 FROM core.number_issued ni JOIN core.number_series ns ON ns.id = ni.series_id
                     WHERE ni.id = t.number_issued_id AND ni.doc_type = 'pos.ticket' AND ni.doc_id = t.id AND ni.device_id = t.device_id
                       AND ns.scope = 'device' AND ns.device_id = t.device_id AND ni.value = 1)
        AND (SELECT source_doc_no FROM tax.invoice WHERE id = i.tax_document_id) = t.ticket_no
        AND NOT EXISTS (SELECT 1 FROM core.number_issued ni WHERE ni.doc_type = 'sales.invoice' AND ni.doc_id = i.id);
    PERFORM it_rec('C', 'C4.D3-6 receipt number is the legal invoice number from the device series [' || x || ']', v_ok IS TRUE,
                   format('ticket %s / invoice %s (%s, %s)', t.ticket_no, i.doc_no, i.number_source, i.number_issued_id), 'RV-IT2-06', 'commerce');
    PERFORM it_rec('C', 'C4.offline stock move carries the device and the invoice its two journals [' || x || ']',
      (SELECT count(*) FROM inventory.stock_move m WHERE m.source_doc_id = i.id AND m.origin = 'offline_device' AND m.device_id = t.device_id) = 1
      AND (SELECT source_module FROM ledger.journal WHERE id = i.gl_journal_id) = 'sales'
      AND (SELECT source_module FROM ledger.journal WHERE id = i.stock_journal_id) = 'inventory', NULL, 'RV-IT2-06', 'commerce');
    SELECT dimension_value_id INTO v_ddim FROM treasury.cash_box WHERE id = it_k(x || '.DRAWER');
    PERFORM it_rec('C', 'C4.cash receipt settles the POS invoice; drawer holds the cash [' || x || ']',
      t.posting_status = 'posted' AND t.money_document_id IS NOT NULL AND t.tax_doc_id = i.tax_document_id
      AND (SELECT status FROM treasury.money_document WHERE id = t.money_document_id) = 'posted'
      AND (SELECT count(*) FROM treasury.open_item WHERE party_id = it_k(x || '.WALK') AND status = 'closed') = 2
      AND it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-05-20', it_pdim(it_k(x || '.WALK'))) = 0
      AND it_gl(x, it_acct(x, 'treasury.cash'), DATE '2026-05-20', v_ddim) = 3300000,
      format('ticket %s receipt %s AR(walk-in) %s drawer %s', t.posting_status, t.money_document_id,
             it_gl(x, it_acct(x, 'sales.receivable'), DATE '2026-05-20', it_pdim(it_k(x || '.WALK'))),
             it_gl(x, it_acct(x, 'treasury.cash'), DATE '2026-05-20', v_ddim)));
  END LOOP;
END $$;
-- ---------- C5: برگشت (ابطال) فاکتور فروش ثبت‌شده (۰۵ §۵-۷ «ابطال»؛ ۰۳ reverse_journal؛ ۰۶ OpenItemService.cancel؛ ۰۷ withdraw) ----------
RESET ROLE;
CREATE OR REPLACE FUNCTION public.it_c5_cancel(x text, p_inv uuid, p_date date) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; m inventory.stock_move; v_rev uuid;
BEGIN
  SELECT * INTO h FROM sales.invoice WHERE id = p_inv FOR UPDATE;
  -- StockPostingService.reverse_source: هر حرکت با valuation_rule='reverse' در همان تاریخ اصل
  FOR m IN SELECT * FROM inventory.stock_move WHERE source_doc_id = p_inv AND reversal_of_move_id IS NULL LOOP
    INSERT INTO inventory.stock_move (tenant_id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                      qty_uom, valuation_rule, reversal_of_move_id, party_id, asset_account_id, source_module, source_doc_type,
                                      source_doc_id, source_line_id, origin)
    VALUES (m.tenant_id, m.company_id, m.branch_id, m.warehouse_id, m.item_id, m.variant_id, m.move_date, m.move_kind, -m.qty_base, m.uom_id,
            m.qty_uom, 'reverse', m.id, m.party_id, m.asset_account_id, m.source_module, m.source_doc_type, m.source_doc_id, m.source_line_id, 'online');
  END LOOP;
  -- LedgerPostingService.reverse_by_source(…, source_event='cancel') → ledger.reverse_journal برای هر دو سند (فروش و موجودی؛ CR-C23)
  v_rev := it_rev(x, h.gl_journal_id, p_date);
  PERFORM it_rev(x, h.stock_journal_id, p_date);
  -- OpenItemService.cancel_by_source(…, cancel_date = تاریخ سند برگشت؛ 06:CR-T19)
  UPDATE treasury.open_item SET status = 'cancelled', cancelled_at = now(), cancel_date = p_date, cancel_reason = 'ابطال فاکتور فروش'
   WHERE source_doc_id = p_inv AND source_module = 'sales' AND status = 'open';
  -- TaxDocumentService.request_cancel: سند مؤدیان هنوز ارسال نشده → withdrawn
  UPDATE tax.invoice SET status = 'withdrawn', withdrawn_at = now(), withdrawn_reason = 'ابطال پیش از ارسال' WHERE id = h.tax_document_id;
  UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancelled_by = it_k(x || '.U1'), cancel_reason = 'اشتباه در صدور',
         cancel_journal_id = v_rev WHERE id = p_inv;
  RETURN v_rev;
END $$;
GRANT EXECUTE ON FUNCTION public.it_c5_cancel(text, uuid, date) TO hk_app;
SET ROLE hk_app;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try($q$SELECT it_c2_sales('A', 2, 3000000, DATE '2026-05-12', 'SINV2')$q$);
  PERFORM it_rec('C', 'C5.second sales invoice posted [A]', v IS NULL, v);
  v := it_try($q$SELECT it_c5_cancel('A', it_k('A.SINV2'), DATE '2026-05-13')$q$);
  PERFORM it_rec('C', 'C5.posted sales invoice cancelled by reversal [A]', v IS NULL, v); END $$;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('B');
  v := it_try($q$SELECT it_c2_sales('B', 2, 3000000, DATE '2026-05-12', 'SINV2')$q$);
  PERFORM it_rec('C', 'C5.second sales invoice posted [B]', v IS NULL, v);
  v := it_try($q$SELECT it_c5_cancel('B', it_k('B.SINV2'), DATE '2026-05-13')$q$);
  PERFORM it_rec('C', 'C5.posted sales invoice cancelled by reversal [B]', v IS NULL, v); END $$;
DO $$
DECLARE x text; h sales.invoice; v_net numeric; v_n int; v_bad text;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT * INTO h FROM sales.invoice WHERE id = it_k(x || '.SINV2');
    -- سند فروش + برگشتش و سند موجودی + برگشتش: صفر به تفکیک حساب و بُعد
    SELECT count(*) INTO v_n FROM (
      SELECT l.account_id, l.dim1_id, sum(l.debit_base - l.credit_base) s FROM ledger.journal_line l
       WHERE l.journal_id IN (h.gl_journal_id, h.cancel_journal_id, h.stock_journal_id)
          OR l.journal_id IN (SELECT j.id FROM ledger.journal j WHERE j.reversal_of_journal_id = h.stock_journal_id)
       GROUP BY 1, 2 HAVING sum(l.debit_base - l.credit_base) <> 0) q;
    PERFORM it_rec('C', 'C5.cancellation nets the invoice journal to zero per account [' || x || ']',
                   h.status = 'cancelled' AND v_n = 0 AND h.stock_journal_id IS NOT NULL
                   AND (SELECT reversal_of_journal_id FROM ledger.journal WHERE id = h.cancel_journal_id) = h.gl_journal_id
                   AND EXISTS (SELECT 1 FROM ledger.journal j WHERE j.reversal_of_journal_id = h.stock_journal_id AND j.source_module = 'inventory'),
                   h.status || ' / non-zero accounts ' || v_n || ' / stock journal ' || coalesce(h.stock_journal_id::text, '-'));
    -- تا تاریخ ابطال (فروش صندوق C4 در ۲۰ اردیبهشت بعد از آن است)
    PERFORM it_rec('C', 'C5.stock restored after cancellation [' || x || ']',
      (SELECT sum(qty_base) FROM inventory.stock_move WHERE company_id = it_k(x || '.CO') AND move_date <= DATE '2026-05-13') = 6
      AND it_gl(x, it_acct(x, 'inventory.asset'), DATE '2026-05-13') = 6000000,
      format('qty %s inventory GL %s', (SELECT sum(qty_base) FROM inventory.stock_move WHERE company_id = it_k(x || '.CO') AND move_date <= DATE '2026-05-13'),
             it_gl(x, it_acct(x, 'inventory.asset'), DATE '2026-05-13')));
    SELECT count(*), string_agg(subledger_kind || ':' || coalesce(gl_base, 0) || '/' || coalesce(sub_base, 0), ', ') INTO v_n, v_bad
      FROM ledger.check_control_accounts(it_k(x || '.CO'), DATE '2026-05-13') WHERE problem = 'difference';
    PERFORM it_rec('C', 'C5.all registered subledgers reconcile after cancellation [' || x || ']', v_n = 0, v_bad);
    PERFORM it_rec('C', 'C5.cancelled invoice open item and tax document closed [' || x || ']',
      (SELECT status FROM treasury.open_item WHERE source_doc_id = h.id) = 'cancelled'
      AND (SELECT status FROM tax.invoice WHERE id = h.tax_document_id) = 'withdrawn', NULL);
  END LOOP;
END $$;

-- ---------- C6: تراز آزمایشی، سطل‌های مانده، زیردفترها در پایان دوره (۰۳ §۵-۱۱/§۵-۱۳) ----------
DO $$
DECLARE x text; v_dr numeric; v_cr numeric; v_n int; v_bad text; v_fy uuid; v_oi numeric; v_gl numeric;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM set_config('app.tenant_id', it_k(x || '.T')::text, true);
    SELECT id INTO v_fy FROM ledger.fiscal_year WHERE company_id = it_k(x || '.CO');
    SELECT sum(open_debit + period_debit), sum(open_credit + period_credit) INTO v_dr, v_cr
      FROM ledger.trial_balance(it_k(x || '.CO'), DATE '2026-03-21', DATE '2027-03-20');
    PERFORM it_rec('C', 'C6.trial balance balances [' || x || ']', v_dr = v_cr AND v_dr > 0, format('debit %s credit %s', v_dr, v_cr));
    SELECT count(*), string_agg(source || ':' || total_debit || '/' || total_credit, ', ') INTO v_n, v_bad
      FROM ledger.check_trial_balance(it_k(x || '.CO'), v_fy);
    PERFORM it_rec('C', 'C6.ledger.check_trial_balance empty [' || x || ']', v_n = 0, v_bad);
    SELECT count(*) INTO v_n FROM ledger.verify_balance_buckets(it_k(x || '.CO'), v_fy);
    PERFORM it_rec('C', 'C6.balance buckets = journal lines [' || x || ']', v_n = 0, v_n || ' mismatching buckets');
    -- فقط اختلاف‌ها؛ ردیف‌های no_subledger را C0.every_control_account_kind_has_a_subledger می‌پوشاند (RV-LEDGER-13)
    SELECT count(*), string_agg(subledger_kind || ':' || coalesce(gl_base, 0) || '/' || coalesce(sub_base, 0), ', ') INTO v_n, v_bad
      FROM ledger.check_control_accounts(it_k(x || '.CO'), DATE '2027-03-20') WHERE problem = 'difference';
    PERFORM it_rec('C', 'C6.registered subledgers (inventory, party, cheques, guarantees, fixed assets) reconcile [' || x || ']', v_n = 0, v_bad);
    -- اشخاص: اقلام باز (treasury) = GL حساب‌های subledger_kind='party' به تفکیک بُعد شخص؛ مستقل از check_control_accounts (شاهد دوم)
    SELECT count(*), string_agg(q.party || ':' || q.gl || '/' || q.oi, ', ') INTO v_n, v_bad FROM (
      SELECT dv.party_id AS party, coalesce(sum(l.debit_base - l.credit_base), 0) AS gl,
             coalesce((SELECT sum(CASE o.direction WHEN 'debit' THEN o.amount_base - o.allocated_amount ELSE o.allocated_amount - o.amount_base END)
                         FROM treasury.open_item o WHERE o.company_id = it_k(x || '.CO') AND o.party_id = dv.party_id AND o.status <> 'cancelled'), 0) AS oi
        FROM ledger.journal_line l JOIN ledger.account a ON a.id = l.account_id AND a.subledger_kind = 'party'
        JOIN ledger.dimension_value dv ON dv.id = l.dim1_id
       WHERE l.company_id = it_k(x || '.CO') GROUP BY dv.party_id) q WHERE q.gl <> q.oi;
    PERFORM it_rec('C', 'C6.party open items = GL by party [' || x || ']', v_n = 0, v_bad);
  END LOOP;
END $$;

-- ---------- C7: پیوندهای بین‌ماژولی که فقط «مبدأ» را می‌سنجند، نه «همان سند/همان مبلغ» ----------
-- (۱) فاکتور فروش با سند GL که مبلغش با فاکتور نمی‌خواند (۰۵ INV-SAL-13 فقط مبدأ؛ 30_commerce_test با سند ۱ ریالی سبز است)
-- (۲) RV-IT-SALESTAX: فاکتور فروش به سند مؤدیانِ فاکتور دیگر همان شرکت اشاره می‌کند (هر دو با it_c2_sales و p_opts)
RESET ROLE;
-- (۳) رویداد چک با سند GL که از چک نیامده (سند فاکتور فروش) — ۰۶ INV-CHQ-04 فقط وجود سند را می‌سنجد
CREATE OR REPLACE FUNCTION public.it_c7_cheque_foreign_journal(x text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v_chq uuid := uuidv7(); v_amt numeric := 5000000;
BEGIN
  INSERT INTO treasury.cheque (tenant_id, id, company_id, direction, purpose, state, medium, sayad_id, amount, amount_base, due_date,
                               received_from_party_id, sayad_state, origin)
  VALUES (core.current_tenant_id(), v_chq, it_k(x || '.CO'), 'received', 'payment', 'in_hand', 'electronic', '9999888877776666', v_amt, v_amt,
          DATE '2026-07-01', it_k(x || '.CUST'), 'not_inquired', 'manual');
  INSERT INTO treasury.cheque_event (tenant_id, cheque_id, seq, kind, transition_code, to_state, event_date, collected_after, long_term_after,
                                     journal_id, holding_account_id, holding_dim_value_id, holding_amount, holding_amount_base)
  VALUES (core.current_tenant_id(), v_chq, 1, 'transition', 'R1', 'in_hand', DATE '2026-05-15', 0, false,
          (SELECT gl_journal_id FROM sales.invoice WHERE id = it_k(x || '.SINV1')),
          it_acct(x, 'treasury.cheque_receivable'), it_pdim(it_k(x || '.CUST')), v_amt, v_amt);
END $$;
GRANT EXECUTE ON FUNCTION public.it_c7_cheque_foreign_journal(text) TO hk_app;
SET ROLE hk_app;
DO $$ DECLARE v text; BEGIN PERFORM it_ctx('A');
  v := it_try_rollback($q$SELECT it_c2_sales('A', 1, 3000000, DATE '2026-05-14', 'SINV_TMP', '{"gl":"one_rial"}')$q$);
  PERFORM it_rec('C', 'C7.posted sales invoice rejects a GL journal whose amounts differ from the invoice', v LIKE 'P0001: HK_COMMERCE_GL_AMOUNT:%',
                 'invoice total 3,300,000 accepted gl_journal_id of a 1-rial journal from the same source (sales.invoice_verify checks origin only)',
                 'RV-IT2-09', 'commerce');
  v := it_try_rollback($q$SELECT it_c2_sales('A', 1, 3000000, DATE '2026-05-14', 'SINV_TMP', '{"tax_doc_of":"SINV1"}')$q$);
  -- چهارستونی fk_invoice__tax_invoice (99_cross_fk §۴، RV-IT-SALESTAX) همین را رد می‌کند
  PERFORM it_rec('C', 'C7.sales invoice cannot point at the tax document of another invoice', v LIKE '23503:%fk_invoice__tax_invoice%',
                 'sales.invoice.tax_document_id with the tax.invoice of a different invoice: ' || coalesce(v, 'accepted'), 'RV-IT-SALESTAX', 'integration');
  v := it_try_rollback($q$SELECT it_c7_cheque_foreign_journal('A')$q$);
  PERFORM it_rec('C', 'C7.cheque event rejects a GL journal that does not come from treasury/the cheque', v LIKE 'P0001: HK_CHQ_JOURNAL_SOURCE:%',
                 'cheque_event R1 accepted journal_id of the sales-invoice journal (no source check); cheque subledger and GL then diverge silently',
                 'RV-IT2-10', 'treasury_pos');
END $$;

-- ---------- C8: FK تازهٔ treasury → tax (CR-T21 / RV-TP-10) و اشتراک‌های رویداد فقط روی رویداد منتشرشده ----------
-- (۱) سطر صورت‌خرج تنخواه فقط به ورودی موجودِ دفتر خرید مالیاتی همان مستأجر اشاره می‌کند. هیچ جریانی هنوز تنخواه نمی‌سازد، پس
--     صورت‌خرج پیش‌نویس و سطرش در حالت replica (postgres؛ زیرتراکنش برگشتی) درج و سپس فقط tax_purchase_entry_id تغییر داده می‌شود؛
--     FKهای دیگر ردیف (که چون ردیف در همین تراکنش درج شده دوباره سنجیده می‌شوند) برقرارند، پس تنها این FK می‌تواند رد کند.
RESET ROLE;
DO $$
DECLARE v_line uuid := uuidv7(); v_claim uuid := uuidv7(); v_err text; v_ok text;
BEGIN
  PERFORM set_config('app.tenant_id', it_k('A.T')::text, true);
  BEGIN
    SET LOCAL session_replication_role = replica;
    INSERT INTO treasury.petty_cash_claim (tenant_id, id, company_id, fund_id, claim_date, total_amount)
    VALUES (it_k('A.T'), v_claim, it_k('A.CO'), uuidv7(), DATE '2026-05-01', 1);
    INSERT INTO treasury.petty_cash_claim_line (tenant_id, id, claim_id, line_no, expense_date, description, amount, posting_key)
    VALUES (it_k('A.T'), v_line, v_claim, 1, DATE '2026-05-01', 'کاوش', 1, 'treasury.cash');
    SET LOCAL session_replication_role = origin;
    BEGIN
      UPDATE treasury.petty_cash_claim_line SET tax_purchase_entry_id = uuidv7() WHERE id = v_line;
    EXCEPTION WHEN OTHERS THEN v_err := SQLSTATE || ': ' || SQLERRM;
    END;
    UPDATE treasury.petty_cash_claim_line SET tax_purchase_entry_id = NULL WHERE id = v_line;   -- NULL مجاز (MATCH SIMPLE)
    v_ok := 'ok';
    RAISE EXCEPTION 'IT_UNDO';
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM <> 'IT_UNDO' THEN v_err := coalesce(v_err, 'probe error: ' || SQLSTATE || ' ' || SQLERRM); END IF;
  END;
  PERFORM it_rec('C', 'C8.petty cash claim line references only an existing tax purchase entry (CR-T21)',
                 v_ok = 'ok' AND v_err LIKE '23503:%fk_petty_cash_claim_line__tax_purchase_entry%', coalesce(v_err, 'accepted'),
                 'RV-TP-10', 'integration');
END $$;
-- 07:CR-CMP-28 بند ۱: FK سه‌ستونی «همان سطر» — (tenant_id, tax_purchase_entry_id, id) → (tenant_id, id, source_line_id)؛ پس سطر فقط به
-- ثبتِ دفتر خرید ساخته‌شده برای خودش اشاره می‌کند (ثبت سطر دیگر با source_line_id دیگر ردیف مقصد منطبق ندارد)
DO $$
DECLARE v text;
BEGIN
  SELECT (SELECT string_agg(a.attname, ',' ORDER BY k.o) FROM unnest(c.conkey) WITH ORDINALITY k(n, o)
            JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n) || ' -> ' ||
         (SELECT string_agg(a.attname, ',' ORDER BY k.o) FROM unnest(c.confkey) WITH ORDINALITY k(n, o)
            JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n)
    INTO v FROM pg_constraint c
   WHERE c.conrelid = 'treasury.petty_cash_claim_line'::regclass AND c.conname = 'fk_petty_cash_claim_line__tax_purchase_entry';
  PERFORM it_rec('C', 'C8.petty cash claim line references only the tax purchase entry recorded for that same line (CR-CMP-28)',
                 v = 'tenant_id,tax_purchase_entry_id,id -> tenant_id,id,source_line_id', coalesce(v, '<missing>'), 'CR-CMP-28', 'integration');
END $$;

-- (۲) هر ردیف core.event_subscription به رویدادی گوش می‌دهد که ماژول مالکش منتشر می‌کند (RV-IT2-06 بند ۲، CR-C23). منبع: جدول
--     «رویدادهای منتشرشده» هر سند (§۵/§۶ همان بخش). کاتالوگ پایگاه داده‌ای رویداد منتشرشده نیست (کد: ModuleSpec و hk lint events
--     در 01 CI)، پس فهرست زیر آینهٔ اسناد است؛ اشتراک تازه بر رویداد تازه یعنی افزودن همان رویداد به جدول سند مالک و به این فهرست.
--     اشتراک دقیق باید در فهرست باشد؛ اشتراک پیشوندی (a.* یا a.b.*) دست‌کم یک رویداد منتشرشده را بپوشاند؛ '*' فقط core.webhooks.
DO $$
DECLARE v text;
BEGIN
  CREATE TEMP TABLE it_published_event (event_type text PRIMARY KEY, src text NOT NULL) ON COMMIT DROP;
  INSERT INTO it_published_event
  SELECT e, src FROM (VALUES
    ('02 §5.19', ARRAY['core.member.invited','core.member.joined','core.member.suspended','core.member.removed','core.authz.changed',
                       'core.approval.requested','core.approval.approved','core.approval.rejected','core.approval.cancelled','core.approval.expired',
                       'core.support_access.granted','core.support_access.revoked','core.support_access.shortened',
                       'core.impersonation.started','core.impersonation.ended','core.support_ticket.opened',
                       'core.tenant.desired_state_applied','core.tenant.provisioned','core.audit.checkpoint_created','core.audit.chain_broken',
                       'core.number.reservation_closed','core.setting.changed','core.attachment.scanned','core.export.completed',
                       'core.export.failed','core.device.activated','core.device.revoked','core.data_request.completed','core.job.dead_lettered',
                       'core.sms.sent','core.webhook_endpoint.disabled','core.webhook_endpoint.tested']),
    ('03 §5 رویدادها', ARRAY['ledger.period.status_changed','ledger.period.module_locked','ledger.period.module_unlocked',
                             'ledger.fiscal_year.closed','ledger.fiscal_year.reopened','ledger.fiscal_year.locked','ledger.account.changed']),
    ('04 §5 رویدادها', ARRAY['parties.party.created','parties.party.renamed','parties.party.identity_changed','parties.party.status_changed',
                             'parties.party.merged','parties.role.changed','parties.hold.placed','parties.hold.released',
                             'parties.bank_account.changed','catalog.item.created','catalog.item.updated','catalog.item.locked',
                             'catalog.item.status_changed']),
    ('05 §5-13 امانی (D4-3)', ARRAY['inventory.consignment_agreement.activated','inventory.consignment_agreement.suspended',
                                   'inventory.consignment_agreement.closed','inventory.consignment_agreement.line_changed',
                                   'inventory.consignment_doc.posted','inventory.consignment_doc.cancelled',
                                   'purchase.consignment_settlement.posted','purchase.consignment_settlement.cancelled',
                                   'sales.consignee_report.posted','sales.consignee_report.cancelled']),
    ('06 §6 رویدادها', ARRAY['pos.order.line_wasted','pos.terminal.provisioned','pos.terminal.updated']),
    ('07 §5', ARRAY['rules.package.activated','rules.golden.failed','tax.invoice.registered']),
    ('08 §6 رویدادها', ARRAY['migration.job.status_changed','migration.job.committed','migration.job.live','migration.job.rolled_back',
                             'migration.mapping.confirmed']),
    ('10 D-AS-16', ARRAY['assistant.run.metered','assistant.consent.changed'])) x(src, evs), unnest(x.evs) e;
  SELECT string_agg(s.event_type || '→' || s.subscriber, ', ' ORDER BY 1) INTO v
    FROM core.event_subscription s
   WHERE CASE
           WHEN s.event_type = '*' THEN s.subscriber <> 'core.webhooks'
           WHEN s.event_type LIKE '%.*' THEN NOT EXISTS (SELECT 1 FROM it_published_event p
                                                          WHERE p.event_type LIKE left(s.event_type, -1) || '%')
           ELSE NOT EXISTS (SELECT 1 FROM it_published_event p WHERE p.event_type = s.event_type)
         END;
  PERFORM it_rec('C', 'C8.every event subscription listens to a published event', v IS NULL,
                 'subscriptions to events no module publishes (or not in the publishing section''s event table): ' || v, 'RV-IT2-06', 'commerce');
  -- رویداد منتشرشده با نام ماژول مالک شروع می‌شود (نوع سه‌بخشی <module>.<aggregate>.<verb>؛ RV-CORE-21)
  SELECT string_agg(p.event_type, ', ') INTO v FROM it_published_event p
   WHERE p.event_type !~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'
      OR NOT EXISTS (SELECT 1 FROM core.module_registry() m WHERE m.module = split_part(p.event_type, '.', 1));
  PERFORM it_rec('C', 'C8.published event names are <module>.<aggregate>.<verb> of a registered module', v IS NULL, v);
END $$;

-- ---------- C9: فروش امانی سرتاسری (تصمیم مالک D4-3؛ ۰۵ §۵-۱۸، ۰۶ §۵ «امانی»، ۰۷، ۰۳) ----------
-- کالای امانی نزد ما (مدل خرید-فروش، بهای توافقی): قرارداد → رسید امانی → فروش با فاکتور و با رسید صندوق (تخصیص مالکیت در سرور) →
-- برگشت از فروش (به همان قرارداد) → برگشت به امانت‌گذار → صورت‌حساب تسویه (پرداختنی + ثبت دفتر خرید مالیاتی) → پرداخت عادی تأمین‌کننده با
-- تسویهٔ قلم باز؛ و کالای ما نزد امانت‌گیر (انتقال به انبار امانت‌گیر روی حساب ۱۴۰۳ → گزارش فروش او با فاکتور به امانت‌گیر). برای هر دو
-- مستأجر اجرا می‌شود تا کاوش‌های نشت B.2 روی همهٔ جدول‌های امانی دادهٔ واقعی هر دو مستأجر را داشته باشند.
RESET ROLE;
DO $$
DECLARE x text; n text; v_t uuid; v_co uuid; v_br uuid; v_dt uuid;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    FOREACH n IN ARRAY ARRAY['CNS','CNE','WC','AGI','AGO','NS.CREC','NS.CRTN','NS.CSET','NS.CREP','NS.PAY'] LOOP
      INSERT INTO public.it_key VALUES (x || '.' || n, uuidv7()) ON CONFLICT (name) DO NOTHING;
    END LOOP;
    v_t := it_k(x || '.T'); v_co := it_k(x || '.CO'); v_br := it_k(x || '.BR');
    PERFORM set_config('app.tenant_id', v_t::text, true);
    INSERT INTO parties.party (tenant_id, id, code, person_type, name, created_by) VALUES
      (v_t, it_k(x || '.CNS'), 'CNS1', 'legal', 'تولیدی کفش امانت‌گذار ' || x, it_k(x || '.U1')),
      (v_t, it_k(x || '.CNE'), 'CNE1', 'legal', 'فروشگاه امانت‌گیر ' || x, it_k(x || '.U1'));
    INSERT INTO parties.party_role (tenant_id, party_id, role) VALUES
      (v_t, it_k(x || '.CNS'), 'consignor'), (v_t, it_k(x || '.CNS'), 'supplier'),
      (v_t, it_k(x || '.CNE'), 'consignee'), (v_t, it_k(x || '.CNE'), 'customer');
    SELECT id INTO v_dt FROM ledger.dimension_type WHERE tenant_id = v_t AND code = 'party';
    INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name, source_module, source_entity_id)
    SELECT v_t, v_dt, 1, p.code, p.name, 'parties', p.id FROM parties.party p WHERE p.id IN (it_k(x || '.CNS'), it_k(x || '.CNE'));
    INSERT INTO core.number_series (tenant_id, id, company_id, code, name, doc_type, scope, allocation, pattern, reset_policy, is_default) VALUES
      (v_t, it_k(x || '.NS.CREC'), v_co, 'crec', 'رسید امانی',          'inventory.consignment_receipt', 'company', 'server', 'CR-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.CRTN'), v_co, 'crtn', 'برگشت به امانت‌گذار', 'inventory.consignment_return',  'company', 'server', 'CT-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.CSET'), v_co, 'cset', 'صورت‌حساب تسویهٔ امانی', 'purchase.consignment_settlement', 'company', 'server', 'CS-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.CREP'), v_co, 'crep', 'گزارش فروش امانت‌گیر', 'sales.consignee_report', 'company', 'server', 'CE-{seq}', 'never', true),
      (v_t, it_k(x || '.NS.PAY'),  v_co, 'pay',  'سند پرداخت',          'treasury.payment', 'company', 'server', 'PY-{seq}', 'never', true);
    -- کالای GOODS1 هم کالای خود فروشگاه دارد و هم امانی می‌پذیرد (catalog.item_variant.consignment_policy)
    UPDATE catalog.item_variant SET consignment_policy = 'allowed' WHERE id = it_k(x || '.VAR');
    INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name, kind, negative_policy, consignee_party_id)
    VALUES (v_t, it_k(x || '.WC'), v_co, v_br, 'WC1', 'انبار امانت‌گیر', 'consignee', 'block', it_k(x || '.CNE'));
  END LOOP;
END $$;

-- (۱) قرارداد ورودی و رسید امانی (ConsignmentAgreementService.activate، ConsignmentDocService.post)
CREATE OR REPLACE FUNCTION public.it_c9_receive(x text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v_co uuid := it_k(x || '.CO'); v_br uuid := it_k(x || '.BR'); v_ag uuid := it_k(x || '.AGI'); v_doc uuid := uuidv7(); v_l uuid := uuidv7();
        n record; v_d date := DATE '2026-05-15';
BEGIN
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, title, valid_from, currency, payment_days, created_by)
  VALUES (core.current_tenant_id(), v_ag, v_co, 'in', it_k(x || '.CNS'), 'AGI-1', 'قرارداد امانی کفش', DATE '2026-03-21', 'IRR', 10, it_k(x || '.U1'));
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price)
  VALUES (core.current_tenant_id(), v_ag, it_k(x || '.ITEM'), it_k(x || '.VAR'), DATE '2026-03-21', 'agreed_cost', 600000, 1500000);
  UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = it_k(x || '.U1') WHERE id = v_ag;
  INSERT INTO inventory.consignment_doc (tenant_id, id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, consignor_ref, created_by)
  VALUES (core.current_tenant_id(), v_doc, v_co, v_br, v_ag, 'receipt', v_d, it_k(x || '.WH'), 'HV-1001', it_k(x || '.U1'));
  INSERT INTO inventory.consignment_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
  VALUES (core.current_tenant_id(), v_l, v_doc, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 5, 5, 'in');
  INSERT INTO inventory.stock_move (tenant_id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id, qty_uom,
                                    valuation_rule, consignment_agreement_id, source_module, source_doc_type, source_doc_id, source_line_id, origin)
  VALUES (core.current_tenant_id(), v_co, v_br, it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'consign_receipt', 5, it_k(x || '.UOM'), 5,
          'none', v_ag, 'inventory', 'inventory.consignment_doc', v_doc, v_l, 'online');
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.CREC'), 'all', 'CR-{seq}', 'inventory.consignment_receipt', v_doc);
  UPDATE inventory.consignment_doc SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, posted_at = now(),
         posted_by = it_k(x || '.U1') WHERE id = v_doc;
  INSERT INTO public.it_key VALUES (x || '.CREC1', v_doc) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
END $$;

-- ردیف تعهد یک حرکت امانی فروش/برگشت (سرویس؛ همان فرمول sales.consignment_verify، ارز پایه = ریال)
CREATE OR REPLACE FUNCTION public.it_c9_entry(p_move uuid, p_kind text, p_q numeric, p_line_q numeric, p_net numeric, p_tax numeric, p_doc uuid,
                                              p_doc_type text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE m inventory.stock_move; al inventory.consignment_agreement_line; sg int := CASE WHEN p_kind = 'sale_return' THEN -1 ELSE 1 END;
BEGIN
  SELECT * INTO m FROM inventory.stock_move WHERE id = p_move;
  al := inventory.consignment_line_on(m.consignment_agreement_id, m.variant_id, m.move_date);
  INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base, sale_net_base,
                                           sale_tax_base, commission_base, liability_base, source_module, source_doc_type, source_doc_id)
  SELECT core.current_tenant_id(), a.id, al.id, a.party_id, p_kind, p_move, m.move_date, -m.qty_base,
         sg * round(p_net * p_q / p_line_q), sg * round(p_tax * p_q / p_line_q), 0, sg * round(al.agreed_unit_cost * p_q), 'sales', p_doc_type, p_doc
    FROM inventory.consignment_agreement a WHERE a.id = m.consignment_agreement_id;
END $$;

-- (۲) فاکتور فروش: تخصیص مالکیت با inventory.consignment_allocate (ترتیب consigned_first از تنظیم inventory.consignment.consume_order)؛
-- سند فروش عادی (درآمد و مالیات فروشگاه)؛ سند موجودی: بهای کالای خود فروشگاه + بد بهای تمام‌شدهٔ امانی / بس بدهی امانی [امانت‌گذار]
CREATE OR REPLACE FUNCTION public.it_c9_sale(x text) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_co uuid := it_k(x || '.CO'); v_d date := DATE '2026-06-10'; n record; v_j uuid; v_sj uuid;
        al record; v_m uuid; v_acct uuid; v_lines jsonb; v_tax uuid := uuidv7();
BEGIN
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, customer_party_id, buyer_person_type,
                             buyer_economic_code, currency, currency_minor, exchange_rate, prices_include_tax, settlement_method, stock_mode,
                             warehouse_id, moadian_required, moadian_type, moadian_pattern, tax_snapshot, channel, gl_mode, created_by,
                             gross_amount, net_amount, vat_amount, total_amount, total_base)
  VALUES (core.current_tenant_id(), v_inv, v_co, it_k(x || '.BR'), 'invoice', 'draft', v_d, 'server', it_k(x || '.CUST'), 'legal', '14003778990',
          'IRR', 0, 1, false, 'credit', 'immediate', it_k(x || '.WH'), true, 1, 1, '{"vat_rule":"rules:vat.standard_rate"}', 'invoice',
          'per_document', it_k(x || '.U1'), 3000000, 3000000, 300000, 3300000, 3300000);
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 2, 2, 1500000, 0,
          3000000, 0, 0, 0, 3000000, 'truncate', 10, 300000, 0, 0, 0, 0, 3300000, '2710000138624', '1627', 'price_list', '{}');
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.SINV'), 'all', 'SI-{seq}', 'sales.invoice', v_inv);
  FOR al IN SELECT * FROM inventory.consignment_allocate(v_co, it_k(x || '.WH'), it_k(x || '.VAR'), NULL, 2, v_d, NULL, 'consigned_first') LOOP
    v_m := uuidv7();
    v_acct := CASE WHEN al.consignment_agreement_id IS NULL THEN it_acct(x, 'inventory.asset', v_d) END;
    INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                      qty_uom, valuation_rule, consignment_agreement_id, party_id, asset_account_id, source_module, source_doc_type,
                                      source_doc_id, source_line_id, origin)
    VALUES (core.current_tenant_id(), v_m, v_co, it_k(x || '.BR'), it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'sale_issue', -al.qty,
            it_k(x || '.UOM'), al.qty, CASE WHEN al.consignment_agreement_id IS NULL THEN 'pool_out' ELSE 'none' END, al.consignment_agreement_id,
            it_k(x || '.CUST'), v_acct, 'sales', 'sales.invoice', v_inv, v_line, 'online');
    IF al.consignment_agreement_id IS NOT NULL THEN
      PERFORM public.it_c9_entry(v_m, 'sale', al.qty, 2, 3000000, 300000, v_inv, 'sales.invoice');
    END IF;
  END LOOP;
  v_j := it_jr(x, v_d, 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'sales.receivable', 'dr', 3300000, 'party', it_k(x || '.CUST')),
           jsonb_build_object('key', 'sales.revenue', 'cr', 3000000), jsonb_build_object('key', 'tax.vat_payable', 'cr', 300000)));
  SELECT coalesce(jsonb_agg(jsonb_build_object('key', e.key, 'dr', (e.value)::numeric)
           || CASE WHEN e.key = 'inventory.consignment_accrued' THEN jsonb_build_object('party', it_k(x || '.CNS')) ELSE '{}'::jsonb END), '[]')
    INTO v_lines FROM jsonb_each_text(inventory.consignment_gl_expected(ARRAY[v_inv], false)) e WHERE (e.value)::numeric <> 0;
  v_sj := it_jr(x, v_d, 'inventory', 'sales.invoice', v_inv, 'post', v_lines);
  INSERT INTO treasury.open_item (tenant_id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_co, it_k(x || '.BR'), it_k(x || '.CUST'), 'customer', 'receivable', 'debit', 'sales', 'sales.invoice',
          v_inv, n.formatted, v_d, v_d + 30, 'IRR', 3300000, 3300000, v_j);
  INSERT INTO tax.invoice (tenant_id, id, company_id, memory_ref, source_kind, sales_invoice_id, source_doc_no, subject, inv_type, pattern,
                           instruction_version, status, created_by)
  VALUES (core.current_tenant_id(), v_tax, v_co, it_k(x || '.MEM'), 'sales_invoice', v_inv, n.formatted, 1, 1, 1, 'RC_IITP.IS-1', 'pending', it_k(x || '.U1'));
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, issued_at = now(), posted_at = now(),
         posted_by = it_k(x || '.U1'), gl_journal_id = v_j, stock_journal_id = v_sj, tax_document_id = v_tax WHERE id = v_inv;
  INSERT INTO public.it_key VALUES (x || '.CSINV', v_inv), (x || '.CSINV.L1', v_line) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;

-- (۳) رسید صندوق (آفلاین) کالای امانی: دستگاه مالکیت این variant مختلط را نمی‌داند؛ سرور هنگام post_from_pos تخصیص می‌دهد و حرکت
-- آفلاین با قرارداد روی سطر فاکتور صندوق (pos_ticket_line_id) می‌نشیند؛ رسید نقد کشو مثل C4
CREATE OR REPLACE FUNCTION public.it_c9_pos(x text, p_ticket uuid) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE t pos.ticket; v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_d date := DATE '2026-05-20'; v_j uuid; v_sj uuid; al record; v_m uuid;
        v_acct uuid; v_lines jsonb; v_tax uuid := uuidv7(); v_doc uuid := uuidv7(); v_rj uuid; v_ii uuid := uuidv7(); v_ri uuid := uuidv7(); n record;
        v_ddim uuid; v_tl uuid;
BEGIN
  SELECT * INTO t FROM pos.ticket WHERE id = p_ticket;
  SELECT id INTO v_tl FROM pos.ticket_line WHERE ticket_id = t.id AND line_no = 1;
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, device_id, pos_ticket_id,
                             customer_party_id, buyer_person_type, currency, currency_minor, exchange_rate, prices_include_tax,
                             settlement_method, stock_mode, warehouse_id, moadian_required, moadian_type, moadian_pattern, tax_snapshot,
                             channel, source_ref, gl_mode, gross_amount, net_amount, vat_amount, total_amount, total_base)
  VALUES (core.current_tenant_id(), v_inv, t.company_id, t.branch_id, 'invoice', 'draft', v_d, 'device', t.device_id, t.id,
          t.customer_party_id, 'natural', 'IRR', 0, 1, false, 'cash', 'immediate', it_k(x || '.WH'), true, 2, 1,
          '{"vat_rule":"rules:vat.standard_rate"}', 'pos', 'pos:' || t.cmd_id, 'per_document', 3000000, 3000000, 300000, 3300000, 3300000);
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra, pos_ticket_line_id)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 1, 3000000, 0,
          3000000, 0, 0, 0, 3000000, 'truncate', 10, 300000, 0, 0, 0, 0, 3300000, '2710000138624', '1627', 'price_list', '{}', v_tl);
  FOR al IN SELECT * FROM inventory.consignment_allocate(t.company_id, it_k(x || '.WH'), it_k(x || '.VAR'), NULL, 1, v_d, NULL, 'consigned_first') LOOP
    v_m := uuidv7();
    v_acct := CASE WHEN al.consignment_agreement_id IS NULL THEN it_acct(x, 'inventory.asset', v_d) END;
    INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                      qty_uom, valuation_rule, consignment_agreement_id, party_id, asset_account_id, source_module, source_doc_type,
                                      source_doc_id, source_line_id, origin, device_id)
    VALUES (core.current_tenant_id(), v_m, t.company_id, t.branch_id, it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'sale_issue',
            -al.qty, it_k(x || '.UOM'), al.qty, CASE WHEN al.consignment_agreement_id IS NULL THEN 'pool_out' ELSE 'none' END,
            al.consignment_agreement_id, t.customer_party_id, v_acct, 'sales', 'sales.invoice', v_inv, v_line, 'offline_device', t.device_id);
    IF al.consignment_agreement_id IS NOT NULL THEN
      PERFORM public.it_c9_entry(v_m, 'sale', al.qty, 1, 3000000, 300000, v_inv, 'sales.invoice');
    END IF;
  END LOOP;
  v_j := it_jr(x, v_d, 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'sales.receivable', 'dr', 3300000, 'party', t.customer_party_id),
           jsonb_build_object('key', 'sales.revenue', 'cr', 3000000), jsonb_build_object('key', 'tax.vat_payable', 'cr', 300000)));
  SELECT coalesce(jsonb_agg(jsonb_build_object('key', e.key, 'dr', (e.value)::numeric)
           || CASE WHEN e.key = 'inventory.consignment_accrued' THEN jsonb_build_object('party', it_k(x || '.CNS')) ELSE '{}'::jsonb END), '[]')
    INTO v_lines FROM jsonb_each_text(inventory.consignment_gl_expected(ARRAY[v_inv], false)) e WHERE (e.value)::numeric <> 0;
  v_sj := it_jr(x, v_d, 'inventory', 'sales.invoice', v_inv, 'post', v_lines);
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module,
                                  source_doc_type, source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_ii, t.company_id, t.branch_id, t.customer_party_id, 'customer', 'receivable', 'debit', 'sales',
          'sales.invoice', v_inv, t.ticket_no, v_d, v_d, 'IRR', 3300000, 3300000, v_j);
  INSERT INTO tax.invoice (tenant_id, id, company_id, memory_ref, source_kind, sales_invoice_id, source_doc_no, subject, inv_type, pattern,
                           instruction_version, status)
  VALUES (core.current_tenant_id(), v_tax, t.company_id, it_k(x || '.MEM'), 'sales_invoice', v_inv, t.ticket_no, 1, 2, 1, 'RC_IITP.IS-1', 'pending');
  UPDATE sales.invoice SET status = 'posted', number_issued_id = t.number_issued_id, doc_no = t.ticket_no, issued_at = t.occurred_at,
         posted_at = now(), gl_journal_id = v_j, stock_journal_id = v_sj, tax_document_id = v_tax WHERE id = v_inv;
  SELECT dimension_value_id INTO v_ddim FROM treasury.cash_box WHERE id = it_k(x || '.DRAWER');
  INSERT INTO treasury.money_document (tenant_id, id, company_id, branch_id, direction, doc_date, party_id, total_amount, origin, origin_ref, created_by)
  VALUES (core.current_tenant_id(), v_doc, t.company_id, t.branch_id, 'receipt', v_d, t.customer_party_id, 3300000, 'pos', t.id, it_k(x || '.U2'));
  INSERT INTO treasury.money_instrument (tenant_id, document_id, line_no, kind, amount, cash_box_id)
  VALUES (core.current_tenant_id(), v_doc, 1, 'cash', 3300000, it_k(x || '.DRAWER'));
  INSERT INTO treasury.money_counter_line (tenant_id, document_id, line_no, kind, party_id, party_role, amount)
  VALUES (core.current_tenant_id(), v_doc, 1, 'party', t.customer_party_id, 'customer', 3300000);
  v_rj := it_jr(x, v_d, 'treasury', 'treasury.receipt', v_doc, 'post', jsonb_build_array(
            jsonb_build_object('key', 'treasury.cash', 'dr', 3300000, 'dim1', v_ddim),
            jsonb_build_object('key', 'sales.receivable', 'cr', 3300000, 'party', t.customer_party_id)));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.RCPT'), 'all', 'RC-{seq}', 'treasury.receipt', v_doc);
  UPDATE treasury.money_document SET status = 'posted', journal_id = v_rj, number_issued_id = n.number_id, doc_no = n.formatted,
         posted_at = now(), posted_by = it_k(x || '.U2') WHERE id = v_doc;
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module,
                                  source_doc_type, source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_ri, t.company_id, t.branch_id, t.customer_party_id, 'customer', 'receivable', 'credit', 'treasury',
          'treasury.receipt', v_doc, n.formatted, v_d, v_d, 'IRR', 3300000, 3300000, v_rj);
  INSERT INTO treasury.allocation (tenant_id, company_id, debit_item_id, credit_item_id, amount, currency, allocation_date, created_by)
  VALUES (core.current_tenant_id(), t.company_id, v_ii, v_ri, 3300000, 'IRR', v_d, it_k(x || '.U2'));
  UPDATE pos.ticket SET posting_status = 'posted', sales_doc_id = v_inv, money_document_id = v_doc, tax_doc_id = v_tax, posted_at = now()
   WHERE id = p_ticket;
  INSERT INTO public.it_key VALUES (x || '.CPOSINV', v_inv) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;

-- (۴) برگشت یک عدد از فاکتور فروش امانی: مالکیت با inventory.consignment_return_allocate (عکس ترتیب مصرف) ← همان قرارداد؛
-- سند برگشت فروش و سند موجودی قرینهٔ تعهد (بد بدهی امانی / بس بهای تمام‌شدهٔ امانی)
CREATE OR REPLACE FUNCTION public.it_c9_return(x text) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid := uuidv7(); v_line uuid := uuidv7(); v_co uuid := it_k(x || '.CO'); v_d date := DATE '2026-06-15'; n record; v_j uuid; v_sj uuid;
        al record; v_m uuid; v_lines jsonb; v_src uuid;
BEGIN
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, original_invoice_id, customer_party_id,
                             buyer_person_type, buyer_economic_code, currency, currency_minor, exchange_rate, prices_include_tax, settlement_method,
                             stock_mode, warehouse_id, moadian_required, moadian_type, moadian_pattern, tax_snapshot, channel, gl_mode, created_by,
                             gross_amount, net_amount, vat_amount, total_amount, total_base)
  VALUES (core.current_tenant_id(), v_inv, v_co, it_k(x || '.BR'), 'return', 'draft', v_d, 'server', it_k(x || '.CSINV'), it_k(x || '.CUST'), 'legal',
          '14003778990', 'IRR', 0, 1, false, 'credit', 'immediate', it_k(x || '.WH'), true, 1, 1, '{"vat_rule":"rules:vat.standard_rate"}',
          'invoice', 'per_document', it_k(x || '.U1'), 1500000, 1500000, 150000, 1650000, 1650000);
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra, original_line_id)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 1, 1500000, 0,
          1500000, 0, 0, 0, 1500000, 'truncate', 10, 150000, 0, 0, 0, 0, 1650000, '2710000138624', '1627', 'price_list', '{}', it_k(x || '.CSINV.L1'));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.SRET'), 'all', 'SR-{seq}', 'sales.return', v_inv);
  FOR al IN SELECT * FROM inventory.consignment_return_allocate(it_k(x || '.CSINV.L1'), 1) LOOP
    v_m := uuidv7();
    SELECT m.id INTO v_src FROM inventory.stock_move m WHERE m.source_line_id = it_k(x || '.CSINV.L1') AND m.move_kind = 'sale_issue'
       AND m.consignment_agreement_id IS NOT DISTINCT FROM al.consignment_agreement_id LIMIT 1;
    INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                      qty_uom, valuation_rule, consignment_agreement_id, cost_source_move_id, party_id, asset_account_id,
                                      source_module, source_doc_type, source_doc_id, source_line_id, origin)
    VALUES (core.current_tenant_id(), v_m, v_co, it_k(x || '.BR'), it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'sale_return', al.qty,
            it_k(x || '.UOM'), al.qty, CASE WHEN al.consignment_agreement_id IS NULL THEN 'source' ELSE 'none' END, al.consignment_agreement_id,
            CASE WHEN al.consignment_agreement_id IS NULL THEN v_src END, it_k(x || '.CUST'),
            CASE WHEN al.consignment_agreement_id IS NULL THEN it_acct(x, 'inventory.asset', v_d) END, 'sales', 'sales.return', v_inv, v_line, 'online');
    IF al.consignment_agreement_id IS NOT NULL THEN
      PERFORM public.it_c9_entry(v_m, 'sale_return', al.qty, 1, 1500000, 150000, v_inv, 'sales.return');
    END IF;
  END LOOP;
  v_j := it_jr(x, v_d, 'sales', 'sales.return', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'sales.returns', 'dr', 1500000), jsonb_build_object('key', 'tax.vat_payable', 'dr', 150000),
           jsonb_build_object('key', 'sales.receivable', 'cr', 1650000, 'party', it_k(x || '.CUST'))));
  SELECT coalesce(jsonb_agg(jsonb_build_object('key', e.key, 'dr', (e.value)::numeric)
           || CASE WHEN e.key = 'inventory.consignment_accrued' THEN jsonb_build_object('party', it_k(x || '.CNS')) ELSE '{}'::jsonb END), '[]')
    INTO v_lines FROM jsonb_each_text(inventory.consignment_gl_expected(ARRAY[v_inv], false)) e WHERE (e.value)::numeric <> 0;
  v_sj := it_jr(x, v_d, 'inventory', 'sales.return', v_inv, 'post', v_lines);
  INSERT INTO treasury.open_item (tenant_id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_co, it_k(x || '.BR'), it_k(x || '.CUST'), 'customer', 'receivable', 'credit', 'sales', 'sales.return',
          v_inv, n.formatted, v_d, v_d, 'IRR', 1650000, 1650000, v_j);
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, issued_at = now(), posted_at = now(),
         posted_by = it_k(x || '.U1'), gl_journal_id = v_j, stock_journal_id = v_sj WHERE id = v_inv;
  INSERT INTO public.it_key VALUES (x || '.CSRET', v_inv) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_inv;
END $$;

-- (۵) برگشت کالای فروش‌نرفته به امانت‌گذار، (۶) صورت‌حساب تسویه (پرداختنی + دفتر خرید مالیاتی تا رسیدن صورتحساب مؤدیان امانت‌گذار)،
-- (۷) پرداخت عادی تأمین‌کننده با تسویهٔ قلم باز
CREATE OR REPLACE FUNCTION public.it_c9_settle_pay(x text) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_co uuid := it_k(x || '.CO'); v_br uuid := it_k(x || '.BR'); v_ag uuid := it_k(x || '.AGI'); v_cns uuid := it_k(x || '.CNS');
        v_doc uuid := uuidv7(); v_l uuid := uuidv7(); n record; v_s uuid := uuidv7(); t record; v_j uuid; v_pi uuid := uuidv7();
        v_pay uuid := uuidv7(); v_pj uuid; v_di uuid := uuidv7(); v_bdim uuid; v_d date := DATE '2026-06-30';
BEGIN
  INSERT INTO inventory.consignment_doc (tenant_id, id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, created_by)
  VALUES (core.current_tenant_id(), v_doc, v_co, v_br, v_ag, 'return', DATE '2026-06-20', it_k(x || '.WH'), it_k(x || '.U1'));
  INSERT INTO inventory.consignment_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
  VALUES (core.current_tenant_id(), v_l, v_doc, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 1, 'out');
  INSERT INTO inventory.stock_move (tenant_id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id, qty_uom,
                                    valuation_rule, consignment_agreement_id, source_module, source_doc_type, source_doc_id, source_line_id, origin)
  VALUES (core.current_tenant_id(), v_co, v_br, it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), DATE '2026-06-20', 'consign_return', -1,
          it_k(x || '.UOM'), 1, 'none', v_ag, 'inventory', 'inventory.consignment_doc', v_doc, v_l, 'online');
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.CRTN'), 'all', 'CT-{seq}', 'inventory.consignment_return', v_doc);
  UPDATE inventory.consignment_doc SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, posted_at = now(),
         posted_by = it_k(x || '.U1') WHERE id = v_doc;
  -- تسویه: همهٔ ردیف‌های تسویه‌نشدهٔ قرارداد تا period_to؛ مالیات صورتحساب امانت‌گذار ۱۰٪ بدهی
  INSERT INTO purchase.consignment_settlement (tenant_id, id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date, period_to, currency,
                                               currency_minor, consignor_invoice_no, consignor_invoice_date, created_by)
  VALUES (core.current_tenant_id(), v_s, v_co, v_br, v_ag, v_cns, 'principal', v_d, v_d, 'IRR', 0, 'CNS-INV-77', v_d, it_k(x || '.U1'));
  INSERT INTO purchase.consignment_settlement_line (tenant_id, settlement_id, entry_id)
  SELECT core.current_tenant_id(), v_s, e.id FROM inventory.consignment_entry e WHERE e.agreement_id = v_ag AND e.entry_date <= v_d;
  SELECT sum(e.qty_base) q, sum(e.sale_net_base) net, sum(e.sale_tax_base) tax, sum(e.liability_base) acc
    INTO t FROM purchase.consignment_settlement_line l JOIN inventory.consignment_entry e ON e.id = l.entry_id WHERE l.settlement_id = v_s;
  UPDATE purchase.consignment_settlement SET qty_total = t.q, sale_net_total = t.net, sale_tax_total = t.tax, accrued_total = t.acc,
         vat_input_amount = round(t.acc * 0.10), payable_amount = t.acc + round(t.acc * 0.10) WHERE id = v_s;
  v_j := it_jr(x, v_d, 'purchase', 'purchase.consignment_settlement', v_s, 'post', jsonb_build_array(
           jsonb_build_object('key', 'inventory.consignment_accrued', 'dr', t.acc, 'party', v_cns),
           jsonb_build_object('key', 'tax.vat_receivable', 'dr', round(t.acc * 0.10)),
           jsonb_build_object('key', 'purchase.payable', 'cr', t.acc + round(t.acc * 0.10), 'party', v_cns)));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.CSET'), 'all', 'CS-{seq}', 'purchase.consignment_settlement', v_s);
  UPDATE purchase.consignment_settlement SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, posted_at = now(),
         posted_by = it_k(x || '.U1'), gl_journal_id = v_j, due_date = v_d + 10 WHERE id = v_s;
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_pi, v_co, v_br, v_cns, 'supplier', 'payable', 'credit', 'purchase', 'purchase.consignment_settlement',
          v_s, n.formatted, v_d, v_d + 10, 'IRR', t.acc + round(t.acc * 0.10), t.acc + round(t.acc * 0.10), v_j);
  -- دفتر خرید مالیاتی (۰۷ TaxRegisterService.record_purchase): اعتبار مالیات خرید تا رسیدن صورتحساب مؤدیان امانت‌گذار «در انتظار»
  INSERT INTO tax.purchase_entry (tenant_id, company_id, source_module, source_doc_type, source_doc_id, source_doc_no, entry_kind, supplier_party_id,
                                  supplier_tin, doc_date, period_key, sign, net_amount, vat_amount)
  VALUES (core.current_tenant_id(), v_co, 'purchase', 'purchase.consignment_settlement', v_s, n.formatted, 'invoice', v_cns, NULL, v_d,
          'jq:1405Q2', 1, t.acc, round(t.acc * 0.10));
  -- پرداخت حواله‌ای از بانک (پرداخت عادی تأمین‌کننده) و تسویهٔ قلم باز
  SELECT dimension_value_id INTO v_bdim FROM treasury.bank_account WHERE id = it_k(x || '.BANK');
  INSERT INTO treasury.money_document (tenant_id, id, company_id, branch_id, direction, doc_date, party_id, total_amount, created_by)
  VALUES (core.current_tenant_id(), v_pay, v_co, v_br, 'payment', DATE '2026-07-05', v_cns, t.acc + round(t.acc * 0.10), it_k(x || '.U1'));
  INSERT INTO treasury.money_instrument (tenant_id, document_id, line_no, kind, amount, bank_account_id, transfer_method)
  VALUES (core.current_tenant_id(), v_pay, 1, 'bank_transfer', t.acc + round(t.acc * 0.10), it_k(x || '.BANK'), 'paya');
  INSERT INTO treasury.money_counter_line (tenant_id, document_id, line_no, kind, party_id, party_role, amount)
  VALUES (core.current_tenant_id(), v_pay, 1, 'party', v_cns, 'supplier', t.acc + round(t.acc * 0.10));
  v_pj := it_jr(x, DATE '2026-07-05', 'treasury', 'treasury.payment', v_pay, 'post', jsonb_build_array(
            jsonb_build_object('key', 'purchase.payable', 'dr', t.acc + round(t.acc * 0.10), 'party', v_cns),
            jsonb_build_object('key', 'treasury.bank', 'cr', t.acc + round(t.acc * 0.10), 'dim1', v_bdim)));
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.PAY'), 'all', 'PY-{seq}', 'treasury.payment', v_pay);
  UPDATE treasury.money_document SET status = 'posted', journal_id = v_pj, number_issued_id = n.number_id, doc_no = n.formatted,
         posted_at = now(), posted_by = it_k(x || '.U1') WHERE id = v_pay;
  INSERT INTO treasury.open_item (tenant_id, id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_di, v_co, v_br, v_cns, 'supplier', 'payable', 'debit', 'treasury', 'treasury.payment', v_pay, n.formatted,
          DATE '2026-07-05', DATE '2026-07-05', 'IRR', t.acc + round(t.acc * 0.10), t.acc + round(t.acc * 0.10), v_pj);
  INSERT INTO treasury.allocation (tenant_id, company_id, debit_item_id, credit_item_id, amount, currency, allocation_date, created_by)
  VALUES (core.current_tenant_id(), v_co, v_di, v_pi, t.acc + round(t.acc * 0.10), 'IRR', DATE '2026-07-05', it_k(x || '.U1'));
  INSERT INTO public.it_key VALUES (x || '.CSET', v_s), (x || '.CPAY', v_pay) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_s;
END $$;

-- (۸) کالای ما نزد امانت‌گیر: قرارداد خروجی، انتقال ۲ عدد به انبار امانت‌گیر (حساب ۱۴۰۳)، گزارش فروش ۱ عدد با فاکتور به امانت‌گیر
CREATE OR REPLACE FUNCTION public.it_c9_out(x text) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_co uuid := it_k(x || '.CO'); v_br uuid := it_k(x || '.BR'); v_ag uuid := it_k(x || '.AGO'); v_cne uuid := it_k(x || '.CNE');
        v_tdoc uuid := uuidv7(); v_out uuid := uuidv7(); v_in uuid := uuidv7(); v_val numeric; v_inv uuid := uuidv7(); v_line uuid := uuidv7();
        v_m uuid := uuidv7(); n record; v_j uuid; v_sj uuid; v_r uuid := uuidv7(); v_tax uuid := uuidv7();
        v_d date := DATE '2026-06-05'; v_a1401 uuid; v_a1403 uuid;
BEGIN
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency, warehouse_id, created_by)
  VALUES (core.current_tenant_id(), v_ag, v_co, 'out', v_cne, 'AGO-1', DATE '2026-03-21', 'IRR', it_k(x || '.WC'), it_k(x || '.U1'));
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
  VALUES (core.current_tenant_id(), v_ag, it_k(x || '.ITEM'), it_k(x || '.VAR'), DATE '2026-03-21', 'agreed_cost', 2500000);
  UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = it_k(x || '.U1') WHERE id = v_ag;
  v_a1401 := it_acct(x, 'inventory.asset', v_d); v_a1403 := it_acct(x, 'inventory.consigned_out', v_d);
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                    qty_uom, valuation_rule, asset_account_id, source_module, source_doc_type, source_doc_id, origin)
  VALUES (core.current_tenant_id(), v_out, v_co, v_br, it_k(x || '.WH'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'transfer_out', -2,
          it_k(x || '.UOM'), 2, 'pool_out', v_a1401, 'inventory', 'inventory.transfer', v_tdoc, 'online');
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                    qty_uom, valuation_rule, cost_source_move_id, asset_account_id, source_module, source_doc_type, source_doc_id, origin)
  VALUES (core.current_tenant_id(), v_in, v_co, v_br, it_k(x || '.WC'), it_k(x || '.ITEM'), it_k(x || '.VAR'), v_d, 'transfer_in', 2,
          it_k(x || '.UOM'), 2, 'source', v_out, v_a1403, 'inventory', 'inventory.transfer', v_tdoc, 'online');
  SELECT sum(l.value) INTO v_val FROM inventory.valuation_layer l WHERE l.move_id = v_in AND l.reason IN ('move','negative_settlement');
  PERFORM it_jr(x, v_d, 'inventory', 'inventory.transfer', v_tdoc, 'post', jsonb_build_array(
            jsonb_build_object('acct', v_a1403, 'key', 'inventory.consigned_out', 'dr', v_val),
            jsonb_build_object('acct', v_a1401, 'key', 'inventory.asset', 'cr', v_val)));
  -- گزارش فروش امانت‌گیر: فاکتور ۱ عدد به قیمت توافقی از انبار امانت‌گیر (درآمد و بهای تمام‌شده همین‌جا)
  INSERT INTO sales.invoice (tenant_id, id, company_id, branch_id, doc_kind, status, doc_date, number_source, customer_party_id, buyer_person_type,
                             buyer_economic_code, currency, currency_minor, exchange_rate, prices_include_tax, settlement_method, stock_mode,
                             warehouse_id, moadian_required, moadian_type, moadian_pattern, tax_snapshot, channel, gl_mode, created_by,
                             gross_amount, net_amount, vat_amount, total_amount, total_base)
  VALUES (core.current_tenant_id(), v_inv, v_co, v_br, 'invoice', 'draft', DATE '2026-06-25', 'server', v_cne, 'legal', '14003778990',
          'IRR', 0, 1, false, 'credit', 'immediate', it_k(x || '.WC'), true, 1, 1, '{"vat_rule":"rules:vat.standard_rate"}', 'invoice',
          'per_document', it_k(x || '.U1'), 2500000, 2500000, 250000, 2750000, 2750000);
  INSERT INTO sales.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
                                  gross_amount, line_discount_amount, invoice_discount_alloc, discount_amount, net_amount, tax_rounding,
                                  vat_rate, vat_amount, other_tax_rate, other_tax_amount, other_levy_rate, other_levy_amount, line_total,
                                  sstid, moadian_unit_code, price_source, moadian_extra)
  VALUES (core.current_tenant_id(), v_line, v_inv, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), it_k(x || '.UOM'), 1, 1, 2500000, 0,
          2500000, 0, 0, 0, 2500000, 'truncate', 10, 250000, 0, 0, 0, 0, 2750000, '2710000138624', '1627', 'price_list', '{}');
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.SINV'), 'all', 'SI-{seq}', 'sales.invoice', v_inv);
  INSERT INTO inventory.stock_move (tenant_id, id, company_id, branch_id, warehouse_id, item_id, variant_id, move_date, move_kind, qty_base, uom_id,
                                    qty_uom, valuation_rule, party_id, asset_account_id, source_module, source_doc_type, source_doc_id, source_line_id, origin)
  VALUES (core.current_tenant_id(), v_m, v_co, v_br, it_k(x || '.WC'), it_k(x || '.ITEM'), it_k(x || '.VAR'), DATE '2026-06-25', 'sale_issue', -1,
          it_k(x || '.UOM'), 1, 'pool_out', v_cne, v_a1403, 'sales', 'sales.invoice', v_inv, v_line, 'online');
  v_j := it_jr(x, DATE '2026-06-25', 'sales', 'sales.invoice', v_inv, 'post', jsonb_build_array(
           jsonb_build_object('key', 'sales.receivable', 'dr', 2750000, 'party', v_cne),
           jsonb_build_object('key', 'sales.revenue', 'cr', 2500000), jsonb_build_object('key', 'tax.vat_payable', 'cr', 250000)));
  v_sj := it_stock_jr(x, DATE '2026-06-25', 'sales.invoice', v_inv);
  INSERT INTO treasury.open_item (tenant_id, company_id, branch_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
                                  source_doc_id, source_doc_no, doc_date, due_date, currency, amount, amount_base, journal_id)
  VALUES (core.current_tenant_id(), v_co, v_br, v_cne, 'customer', 'receivable', 'debit', 'sales', 'sales.invoice',
          v_inv, n.formatted, DATE '2026-06-25', DATE '2026-07-25', 'IRR', 2750000, 2750000, v_j);
  INSERT INTO tax.invoice (tenant_id, id, company_id, memory_ref, source_kind, sales_invoice_id, source_doc_no, subject, inv_type, pattern,
                           instruction_version, status, created_by)
  VALUES (core.current_tenant_id(), v_tax, v_co, it_k(x || '.MEM'), 'sales_invoice', v_inv, n.formatted, 1, 1, 1, 'RC_IITP.IS-1', 'pending', it_k(x || '.U1'));
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, issued_at = now(), posted_at = now(),
         posted_by = it_k(x || '.U1'), gl_journal_id = v_j, stock_journal_id = v_sj, tax_document_id = v_tax WHERE id = v_inv;
  INSERT INTO sales.consignee_report (tenant_id, id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to, consignee_ref,
                                      sales_invoice_id, created_by)
  VALUES (core.current_tenant_id(), v_r, v_co, v_br, v_ag, v_cne, DATE '2026-06-25', DATE '2026-06-01', DATE '2026-06-25', 'REP-6', v_inv, it_k(x || '.U1'));
  INSERT INTO sales.consignee_report_line (tenant_id, report_id, line_no, item_id, variant_id, qty_base, reported_unit_price, invoice_line_id)
  VALUES (core.current_tenant_id(), v_r, 1, it_k(x || '.ITEM'), it_k(x || '.VAR'), 1, 3200000, v_line);
  SELECT * INTO n FROM core.number_next(it_k(x || '.NS.CREP'), 'all', 'CE-{seq}', 'sales.consignee_report', v_r);
  UPDATE sales.consignee_report SET status = 'posted', number_issued_id = n.number_id, doc_no = n.formatted, posted_at = now(),
         posted_by = it_k(x || '.U1') WHERE id = v_r;
  INSERT INTO public.it_key VALUES (x || '.CREP', v_r), (x || '.CEINV', v_inv) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN v_r;
END $$;
GRANT EXECUTE ON FUNCTION public.it_c9_receive(text), public.it_c9_entry(uuid, text, numeric, numeric, numeric, numeric, uuid, text),
  public.it_c9_sale(text), public.it_c9_pos(text, uuid), public.it_c9_return(text), public.it_c9_settle_pay(text), public.it_c9_out(text) TO hk_app;
SET ROLE hk_app;
DO $$
DECLARE x text; v text;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM it_ctx(x);
    v := it_try(format($q$SELECT it_c9_receive(%L)$q$, x));
    PERFORM it_rec('C', 'C9.consignment agreement activated and consigned goods received (quantity only) [' || x || ']', v IS NULL, v, 'D4-3', 'commerce');
    v := it_try(format($q$SELECT it_c9_sale(%L)$q$, x));
    PERFORM it_rec('C', 'C9.consigned sale by invoice: liability at sale, accrual in the stock journal [' || x || ']', v IS NULL, v, 'D4-3', 'commerce');
    -- شمارهٔ بعدی سری همان دستگاه (A: رسید ۱ و ۲ در C4؛ B: رسید ۱)
    v := it_try(format($q$SELECT it_c4_ticket(%L, %s, 'CTICKET'); SELECT it_c9_pos(%L, it_k(%L))$q$, x, CASE x WHEN 'A' THEN 3 ELSE 2 END, x, x || '.CTICKET'));
    PERFORM it_rec('C', 'C9.consigned sale by an offline POS ticket: server allocates ownership at posting [' || x || ']', v IS NULL, v, 'D4-3', 'treasury_pos');
    v := it_try(format($q$SELECT it_c9_return(%L)$q$, x));
    PERFORM it_rec('C', 'C9.sales return restores the consigned ownership it was sold from [' || x || ']', v IS NULL, v, 'D4-3', 'commerce');
    v := it_try(format($q$SELECT it_c9_settle_pay(%L)$q$, x));
    PERFORM it_rec('C', 'C9.return to consignor, settlement statement and ordinary supplier payment [' || x || ']', v IS NULL, v, 'D4-3', 'commerce');
    v := it_try(format($q$SELECT it_c9_out(%L)$q$, x));
    PERFORM it_rec('C', 'C9.goods placed with a consignee (1403) and the consignee sales report [' || x || ']', v IS NULL, v, 'D4-3', 'commerce');
  END LOOP;
END $$;
-- C9 راستی‌آزمایی: موجودی و مالکیت، بی‌ارزش بودن کالای امانی، GL و اقلام باز، دفتر خرید مالیاتی، کالای ما نزد امانت‌گیر
DO $$
DECLARE x text; v_cns_dim uuid; v_acc uuid; v_pay uuid; v_ok boolean; v_det text;
BEGIN
  FOREACH x IN ARRAY ARRAY['A','B'] LOOP
    PERFORM it_ctx(x);
    -- رسید ۵ − فاکتور ۲ − صندوق ۱ + برگشت ۱ − برگشت به امانت‌گذار ۱ = ۲
    PERFORM it_rec('C', 'C9.consigned balance 5-2-1+1-1 = 2; sales and the POS ticket consumed consigned stock first [' || x || ']',
      (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = it_k(x || '.WH') AND variant_id = it_k(x || '.VAR')
          AND consignment_agreement_id = it_k(x || '.AGI')) = 2
      AND (SELECT count(*) FROM inventory.stock_move m WHERE m.source_doc_id IN (it_k(x || '.CSINV'), it_k(x || '.CPOSINV'))
             AND m.consignment_agreement_id = it_k(x || '.AGI')) = 2
      AND EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.source_doc_id = it_k(x || '.CPOSINV') AND m.origin = 'offline_device'
                    AND m.consignment_agreement_id = it_k(x || '.AGI')),
      (SELECT string_agg(coalesce(consignment_agreement_id::text, 'own') || '=' || qty, ', ') FROM inventory.stock_balance
        WHERE warehouse_id = it_k(x || '.WH') AND variant_id = it_k(x || '.VAR')), 'D4-3', 'commerce');
    PERFORM it_rec('C', 'C9.consigned goods never enter valuation, cost pools or the inventory subledger [' || x || ']',
      NOT EXISTS (SELECT 1 FROM inventory.valuation_layer l JOIN inventory.stock_move m ON m.id = l.move_id WHERE m.consignment_agreement_id IS NOT NULL)
      AND NOT EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.consignment_agreement_id IS NOT NULL AND (m.pool_id IS NOT NULL OR m.asset_account_id IS NOT NULL))
      AND NOT EXISTS (SELECT 1 FROM inventory.verify_derived(it_k(x || '.CO'))), NULL, 'D4-3', 'commerce');
    SELECT it_pdim(it_k(x || '.CNS')) INTO v_cns_dim;
    v_acc := it_acct(x, 'inventory.consignment_accrued'); v_pay := it_acct(x, 'purchase.payable');
    v_ok := it_gl(x, v_acc, DATE '2027-03-20', v_cns_dim) = 0
        AND it_gl(x, v_pay, DATE '2027-03-20', v_cns_dim) = 0
        AND it_gl(x, it_acct(x, 'inventory.consignment_cogs')) = 1200000
        AND (SELECT accrued_total = 1200000 AND vat_input_amount = 120000 AND payable_amount = 1320000 AND qty_total = 2
               FROM purchase.consignment_settlement WHERE id = it_k(x || '.CSET'))
        AND (SELECT count(*) FROM treasury.open_item WHERE party_id = it_k(x || '.CNS') AND status = 'closed') = 2;
    v_det := format('accrued %s payable %s cogs %s', it_gl(x, v_acc, DATE '2027-03-20', v_cns_dim), it_gl(x, v_pay, DATE '2027-03-20', v_cns_dim),
                    it_gl(x, it_acct(x, 'inventory.consignment_cogs')));
    PERFORM it_rec('C', 'C9.GL and open items reconcile: accrual (2 sold + 1 POS - 1 returned) x agreed cost settled, payable paid, items closed [' || x || ']',
                   v_ok IS TRUE, v_det, 'D4-3', 'commerce');
    PERFORM it_rec('C', 'C9.settlement registers the consignor purchase VAT pending the consignor Moadian invoice (07) [' || x || ']',
      (SELECT credit_eligibility = 'pending' AND vat_amount = 120000 AND supplier_party_id = it_k(x || '.CNS') FROM tax.purchase_entry
        WHERE source_doc_type = 'purchase.consignment_settlement' AND source_doc_id = it_k(x || '.CSET')), NULL, 'D4-3', 'compliance');
    PERFORM it_rec('C', 'C9.consignor statement and aging views follow the settlement [' || x || ']',
      (SELECT count(*) FROM purchase.v_consignment_statement WHERE agreement_id = it_k(x || '.AGI') AND settlement_id = it_k(x || '.CSET')) = 3
      AND NOT EXISTS (SELECT 1 FROM purchase.v_consignment_aging WHERE agreement_id = it_k(x || '.AGI'))
      AND (SELECT qty FROM inventory.v_consigned_stock WHERE agreement_id = it_k(x || '.AGI')) = 2, NULL, 'D4-3', 'commerce');
    PERFORM it_rec('C', 'C9.goods with the consignee stay our inventory on 1403 until reported; report bills the consignee [' || x || ']',
      (SELECT qty FROM sales.v_consignee_stock WHERE warehouse_id = it_k(x || '.WC')) = 1
      AND it_gl(x, it_acct(x, 'inventory.consigned_out')) = (SELECT value FROM sales.v_consignee_stock WHERE warehouse_id = it_k(x || '.WC'))
      AND it_gl(x, it_acct(x, 'inventory.consigned_out')) > 0
      AND (SELECT status FROM sales.consignee_report WHERE id = it_k(x || '.CREP')) = 'posted',
      format('1403 %s, consignee stock value %s', it_gl(x, it_acct(x, 'inventory.consigned_out')),
             (SELECT value FROM sales.v_consignee_stock WHERE warehouse_id = it_k(x || '.WC'))), 'D4-3', 'commerce');
  END LOOP;
END $$;
-- C9 کاوش‌های بین‌مستأجری صریح (کنار B.2 پویا): ارجاع به قرارداد مستأجر دیگر از هر جدول تازهٔ ارجاع‌دهنده رد می‌شود
DO $$
DECLARE v1 text; v2 text; v3 text;
BEGIN
  PERFORM it_ctx('A');
  v1 := it_try_rollback(format($q$INSERT INTO inventory.consignment_doc (tenant_id, company_id, agreement_id, doc_type, doc_date, warehouse_id)
                                  VALUES (%L, %L, %L, 'receipt', DATE '2026-06-01', %L)$q$, it_k('A.T'), it_k('A.CO'), it_k('B.AGI'), it_k('A.WH')));
  v2 := it_try_rollback(format($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from,
                                  pricing_basis, agreed_unit_cost) VALUES (%L, %L, %L, %L, DATE '2026-03-21', 'agreed_cost', 1)$q$,
                                it_k('A.T'), it_k('B.AGI'), it_k('A.ITEM'), it_k('A.VAR')));
  v3 := it_try_rollback(format($q$INSERT INTO sales.consignee_report (tenant_id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to)
                                  VALUES (%L, %L, %L, %L, %L, DATE '2026-06-25', DATE '2026-06-01', DATE '2026-06-25')$q$,
                                it_k('A.T'), it_k('A.CO'), it_k('A.BR'), it_k('B.AGO'), it_k('A.CNE')));
  PERFORM it_rec('B', 'B2.8 D4-3 a tenant cannot reference another tenant''s consignment agreement (composite FKs)',
                 v1 LIKE '23503%' AND v2 LIKE '23503%' AND v3 LIKE '23503%', concat_ws(' | ', v1, v2, v3), 'D4-3', 'commerce');
  PERFORM it_rec('B', 'B2.8 D4-3 tenant A sees no consignment rows of tenant B',
    NOT EXISTS (SELECT 1 FROM inventory.consignment_agreement WHERE tenant_id <> it_k('A.T'))
    AND NOT EXISTS (SELECT 1 FROM inventory.consignment_entry WHERE tenant_id <> it_k('A.T'))
    AND NOT EXISTS (SELECT 1 FROM purchase.consignment_settlement WHERE tenant_id <> it_k('A.T'))
    AND NOT EXISTS (SELECT 1 FROM sales.consignee_report WHERE tenant_id <> it_k('A.T'))
    AND NOT EXISTS (SELECT 1 FROM inventory.v_consigned_stock WHERE tenant_id <> it_k('A.T'))
    AND (SELECT count(*) FROM inventory.consignment_agreement) = 2, NULL, 'D4-3', 'commerce');
END $$;

-- =====================================================================
-- بخش B.2: کاوش نشت بین مستأجری روی همهٔ جدول‌های مستأجری (پویا از کاتالوگ)
--   پیش‌شرط: B.1 و جریان‌های C برای هر دو مستأجر داده ساخته‌اند. پوشش داده در پایان چاپ می‌شود.
-- =====================================================================
RESET ROLE;
-- پوشش: جدول‌هایی که برای هر دو مستأجر ردیف دارند (postgres؛ RLS دور زده می‌شود فقط برای شمارش)
DROP TABLE IF EXISTS public.it_coverage;
CREATE TABLE public.it_coverage (rel text PRIMARY KEY, rows_a bigint, rows_b bigint);
DO $$
DECLARE r record; a bigint; b bigint;
BEGIN
  FOR r IN SELECT rel FROM public.it_tenant_tables() ORDER BY rel::text LOOP
    EXECUTE format('SELECT count(*) FILTER (WHERE tenant_id = $1), count(*) FILTER (WHERE tenant_id = $2) FROM %s', r.rel)
      INTO a, b USING it_k('A.T'), it_k('B.T');
    INSERT INTO public.it_coverage VALUES (r.rel::text, a, b);
  END LOOP;
END $$;
GRANT SELECT ON public.it_coverage TO hk_app, hk_readonly;
-- ردیف ترکیبی (synthetic) برای مستأجر B در هر جدولی که جریان‌ها برایش ردیف B نساخته‌اند — فقط برای کاوش نشت.
-- با session_replication_role=replica (postgres) درج می‌شود تا FK/تریگر دور زده شود؛ CHECKها برقرارند و هر جدولی که
-- مولد ساده نتواند CHECKهایش را برآورد «fixture ناممکن» است و نامش در گزارش پوشش می‌آید. پس از B.2 همه پاک می‌شوند.
CREATE OR REPLACE FUNCTION public.it_synth_value(p_rel regclass, p_col name, p_type oid, p_typmod int, p_try int) RETURNS text
LANGUAGE plpgsql STABLE AS $$
DECLARE v_check text; v_m text[]; v_base oid; v_tname text;
BEGIN
  -- CHECK (col = ANY (ARRAY['a'::text, ...])) یا (col = 'a') → نخستین مقدار مجاز
  FOR v_check IN SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c
                  WHERE c.conrelid = p_rel AND c.contype = 'c' AND c.conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = p_rel AND attname = p_col)]::int2[] LOOP
    v_m := regexp_match(v_check, 'ARRAY\[''([^'']*)''');
    IF v_m IS NOT NULL THEN RETURN quote_literal(v_m[1]); END IF;
    v_m := regexp_match(v_check, '= ANY \(ARRAY\[([0-9]+)');
    IF v_m IS NOT NULL THEN RETURN v_m[1]; END IF;
  END LOOP;
  SELECT t.typbasetype, t.typname INTO v_base, v_tname FROM pg_type t WHERE t.oid = p_type;
  IF v_base <> 0 THEN p_type := v_base; END IF;
  IF EXISTS (SELECT 1 FROM pg_enum WHERE enumtypid = p_type) THEN
    RETURN quote_literal((SELECT enumlabel FROM pg_enum WHERE enumtypid = p_type ORDER BY enumsortorder LIMIT 1)) || '::' || p_type::regtype;
  END IF;
  RETURN CASE p_type::regtype::text
    WHEN 'uuid' THEN 'uuidv7()'
    WHEN 'text' THEN CASE p_try WHEN 0 THEN '''x''' WHEN 1 THEN '''abc''' WHEN 2 THEN '''A1''' ELSE '''a.b''' END
    WHEN 'character varying' THEN '''x'''
    WHEN 'character' THEN '''IRR'''
    WHEN 'numeric' THEN '1' WHEN 'integer' THEN '1' WHEN 'smallint' THEN '1' WHEN 'bigint' THEN '1'
    WHEN 'boolean' THEN 'false' WHEN 'date' THEN '''2026-05-01''' WHEN 'timestamp with time zone' THEN 'now()'
    WHEN 'jsonb' THEN '''{}''' WHEN 'json' THEN '''{}''' WHEN 'bytea' THEN 'sha256(''x''::bytea)'
    WHEN 'text[]' THEN '''{}''' WHEN 'uuid[]' THEN '''{}''' WHEN 'inet' THEN '''127.0.0.1''' WHEN 'interval' THEN '''1 day'''
    WHEN 'xid8' THEN 'pg_current_xact_id()' WHEN 'daterange' THEN '''[2026-05-01,2026-06-01)''' WHEN 'tstzrange' THEN 'tstzrange(now(), now() + interval ''1 day'')'
    WHEN 'time without time zone' THEN '''08:00''' WHEN 'smallint[]' THEN '''{}''' WHEN 'integer[]' THEN '''{}'''
    ELSE 'NULL' END;
END $$;

DROP TABLE IF EXISTS public.it_synth;
CREATE TABLE public.it_synth (rel text PRIMARY KEY, ok boolean, err text);
SET session_replication_role = replica;
DO $$
DECLARE r record; c record; v_cols text; v_vals text; v_try int; v_err text; v_ok boolean;
BEGIN
  FOR r IN SELECT t.rel FROM public.it_tenant_tables() t
            WHERE NOT EXISTS (SELECT 1 FROM public.it_coverage cv WHERE cv.rel = t.rel::text AND cv.rows_b > 0) ORDER BY 1 LOOP
    v_ok := false; v_err := NULL;
    FOR v_try IN 0..3 LOOP
      v_cols := 'tenant_id'; v_vals := quote_literal(it_k('B.T'));
      FOR c IN SELECT a.attname, a.atttypid, a.atttypmod FROM pg_attribute a
                WHERE a.attrelid = r.rel AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = '' AND a.attidentity <> 'a'
                  AND a.attname <> 'tenant_id' AND a.attnotnull AND NOT a.atthasdef ORDER BY a.attnum LOOP
        v_cols := v_cols || ', ' || quote_ident(c.attname);
        v_vals := v_vals || ', ' || CASE WHEN c.attname = 'company_id' THEN quote_literal(it_k('B.CO'))
                                         WHEN c.attname = 'branch_id' THEN quote_literal(it_k('B.BR'))
                                         ELSE public.it_synth_value(r.rel, c.attname, c.atttypid, c.atttypmod, v_try) END;
      END LOOP;
      BEGIN
        EXECUTE format('INSERT INTO %s (%s) VALUES (%s)', r.rel, v_cols, v_vals);
        v_ok := true; EXIT;
      EXCEPTION WHEN OTHERS THEN v_err := SQLSTATE || ' ' || SQLERRM;
      END;
    END LOOP;
    INSERT INTO public.it_synth VALUES (r.rel::text, v_ok, CASE WHEN NOT v_ok THEN v_err END);
  END LOOP;
END $$;
SET session_replication_role = origin;
UPDATE public.it_coverage cv SET rows_b = rows_b + 1 FROM public.it_synth x WHERE x.rel = cv.rel AND x.ok;

SET ROLE hk_app;
-- ---------- B2.1: با مستأجر A هیچ ردیفی از مستأجر دیگر دیده نمی‌شود (هر جدول مستأجری) ----------
DO $$
DECLARE r record; n bigint; v text := NULL; v_err text := NULL;
BEGIN
  PERFORM it_ctx('A');
  FOR r IN SELECT rel FROM public.it_tenant_tables() ORDER BY rel::text LOOP
    BEGIN
      EXECUTE format('SELECT count(*) FROM %s WHERE tenant_id IS DISTINCT FROM $1', r.rel) INTO n USING it_k('A.T');
      IF n > 0 THEN v := concat_ws(', ', v, r.rel || '=' || n); END IF;
    EXCEPTION WHEN insufficient_privilege THEN NULL;   -- hk_app بدون SELECT (مثلاً سطل‌ها)؛ نشتی ممکن نیست
    END;
  END LOOP;
  PERFORM it_rec('B', 'B2.1 hk_app[A] sees no row of another tenant in any tenant table', v IS NULL, v);
END $$;
-- ---------- B2.2: درج با tenant_id=B در زمینهٔ A شکست می‌خورد (هر جدول مستأجری؛ INSERT (tenant_id) VALUES (B)) ----------
-- RLS WITH CHECK پیش از NOT NULL/CHECK اجرا می‌شود؛ پس 42501 اثبات RLS است. خطای دیگر = تریگر BEFORE زودتر رد کرد (پذیرفته، شمارش می‌شود).
DO $$
DECLARE r record; v_ok int := 0; v_other int := 0; v_leak text := NULL; v_state text; v_msg text;
BEGIN
  PERFORM it_ctx('A');
  FOR r IN SELECT rel FROM public.it_tenant_tables() ORDER BY rel::text LOOP
    BEGIN
      EXECUTE format('INSERT INTO %s (tenant_id) VALUES ($1)', r.rel) USING it_k('B.T');
      EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
      v_leak := concat_ws(', ', v_leak, r.rel::text);
      RAISE EXCEPTION 'IT_UNDO';
    EXCEPTION WHEN OTHERS THEN
      GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_msg = MESSAGE_TEXT;
      IF v_msg = 'IT_UNDO' THEN NULL;
      ELSIF v_state = '42501' THEN v_ok := v_ok + 1;
      ELSE v_other := v_other + 1; END IF;
    END;
  END LOOP;
  PERFORM it_rec('B', 'B2.2 hk_app[A] cannot insert a row for tenant B (' || v_ok || ' rejected by RLS/grant, ' || v_other || ' by an earlier trigger)',
                 v_leak IS NULL, 'tables that accepted a tenant-B row from tenant A: ' || v_leak);
END $$;
-- ---------- B2.3: UPDATE/DELETE ردیف‌های B از زمینهٔ A هیچ ردیفی را لمس نمی‌کند ----------
DO $$
DECLARE r record; n bigint; v text := NULL; v_msg text;
BEGIN
  PERFORM it_ctx('A');
  FOR r IN SELECT c.rel FROM public.it_tenant_tables() c JOIN public.it_coverage cv ON cv.rel = c.rel::text WHERE cv.rows_b > 0 ORDER BY 1 LOOP
    BEGIN
      EXECUTE format('UPDATE %s SET tenant_id = tenant_id WHERE tenant_id = $1', r.rel) USING it_k('B.T');
      GET DIAGNOSTICS n = ROW_COUNT;
      IF n > 0 THEN v := concat_ws(', ', v, r.rel || ':update=' || n); END IF;
      EXECUTE format('DELETE FROM %s WHERE tenant_id = $1', r.rel) USING it_k('B.T');
      GET DIAGNOSTICS n = ROW_COUNT;
      IF n > 0 THEN v := concat_ws(', ', v, r.rel || ':delete=' || n); END IF;
      RAISE EXCEPTION 'IT_UNDO';
    EXCEPTION WHEN OTHERS THEN
      GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT;
      IF v_msg <> 'IT_UNDO' AND v_msg NOT LIKE 'permission denied%' THEN
        v := concat_ws(', ', v, r.rel || ':' || v_msg);    -- خطای غیرمنتظره (ردیف B دیده شد و تریگر اجرا شد)
      END IF;
    END;
  END LOOP;
  PERFORM it_rec('B', 'B2.3 hk_app[A] UPDATE/DELETE of tenant-B rows touches nothing', v IS NULL, v);
END $$;
-- ---------- B2.4: بدون مستأجر: خواندن صفر ردیف، نوشتن شکست ----------
DO $$
DECLARE r record; n bigint; v text := NULL; v_leak text := NULL; v_msg text;
BEGIN
  PERFORM set_config('app.tenant_id', '', true); PERFORM set_config('app.user_id', '', true);
  FOR r IN SELECT rel FROM public.it_tenant_tables() ORDER BY rel::text LOOP
    BEGIN
      EXECUTE format('SELECT count(*) FROM %s', r.rel) INTO n;
      IF n > 0 THEN v := concat_ws(', ', v, r.rel || '=' || n); END IF;
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
      EXECUTE format('INSERT INTO %s (tenant_id) VALUES ($1)', r.rel) USING it_k('A.T');
      EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
      v_leak := concat_ws(', ', v_leak, r.rel::text);
      RAISE EXCEPTION 'IT_UNDO';
    EXCEPTION WHEN OTHERS THEN NULL;
    END;
  END LOOP;
  PERFORM it_rec('B', 'B2.4 no tenant context: every tenant table reads 0 rows', v IS NULL, v);
  PERFORM it_rec('B', 'B2.4 no tenant context: every insert fails', v_leak IS NULL, v_leak);
  -- جدول‌های سطح قلمرو هم بدون مستأجر و کاربر چیزی نشان نمی‌دهند
  PERFORM it_rec('B', 'B2.4 no context: core.tenant/app_user/login identifiers invisible',
                 (SELECT count(*) FROM core.tenant) = 0 AND (SELECT count(*) FROM core.app_user) = 0
                 AND (SELECT count(*) FROM core.user_login_identifier) = 0, NULL);
END $$;
-- ---------- B2.5: FK ترکیبی به والد مستأجر B از زمینهٔ A رد می‌شود (نمونه‌های بین‌ماژولی) ----------
DO $$
DECLARE v text; v_bad text := NULL; v_seen text := '';
        probes text[] := ARRAY[
  -- core: شعبه → شرکت B
  $q$INSERT INTO core.branch (tenant_id, company_id, code, name) VALUES (it_k('A.T'), it_k('B.CO'), 'XB', 'x')$q$,
  -- catalog: variant → کالای B
  $q$INSERT INTO catalog.item_variant (tenant_id, item_id, code, is_default) VALUES (it_k('A.T'), it_k('B.ITEM'), 'XX', false)$q$,
  -- inventory → core: انبار → شعبهٔ B
  $q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name) VALUES (it_k('A.T'), it_k('A.CO'), it_k('B.BR'), 'XW', 'x')$q$,
  -- sales → parties: مشتری B
  $q$INSERT INTO sales.invoice (tenant_id, company_id, branch_id, doc_date, customer_party_id, currency, currency_minor, stock_mode)
       VALUES (it_k('A.T'), it_k('A.CO'), it_k('A.BR'), DATE '2026-05-01', it_k('B.CUST'), 'IRR', 0, 'none')$q$,
  -- sales: سطر در فاکتور B
  $q$INSERT INTO sales.invoice_line (tenant_id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, currency_minor,
       gross_amount, net_amount, tax_rounding, vat_rate, vat_amount, line_total)
       VALUES (it_k('A.T'), it_k('B.SINV1'), 9, it_k('A.ITEM'), it_k('A.VAR'), it_k('A.UOM'), 1, 1, 1, 0, 1, 1, 'truncate', 0, 0, 1)$q$,
  -- treasury → parties: قلم باز برای شخص B
  $q$INSERT INTO treasury.open_item (tenant_id, company_id, party_id, party_role, account_class, direction, source_module, source_doc_type,
       source_doc_id, doc_date, due_date, currency, amount, amount_base) VALUES (it_k('A.T'), it_k('A.CO'), it_k('B.CUST'), 'customer',
       'receivable', 'debit', 'sales', 'sales.invoice', uuidv7(), DATE '2026-05-01', DATE '2026-05-01', 'IRR', 1, 1)$q$,
  -- tax → sales (99_cross_fk، خلاف DAG)
  $q$INSERT INTO tax.invoice (tenant_id, company_id, memory_ref, source_kind, sales_invoice_id, subject, inv_type, pattern, instruction_version, status)
       VALUES (it_k('A.T'), it_k('A.CO'), it_k('A.MEM'), 'sales_invoice', it_k('B.SINV1'), 1, 1, 1, 'RC_IITP.IS-1', 'pending')$q$,
  -- pos → sales (99_cross_fk سه‌ستونی)؛ رسید دوم A در review است (پیوند ثبت هنوز خالی؛ گذار review → posted مجاز)
  $q$UPDATE pos.ticket SET sales_doc_id = it_k('B.SINV1'), posting_status = 'posted', posted_at = now() WHERE id = it_k('A.TICKET2')$q$];
BEGIN
  PERFORM it_ctx('A');
  FOR i IN 1 .. array_length(probes, 1) LOOP
    v := it_try_rollback(probes[i]);
    IF v IS NULL THEN
      v_bad := concat_ws(' | ', v_bad, 'probe ' || i || ' accepted');
    ELSIF v !~ '^(23503|42501)' THEN
      v_bad := concat_ws(' | ', v_bad, 'probe ' || i || ' failed for another reason (FK not proven): ' || v);
    END IF;
    v_seen := v_seen || i || ':' || coalesce(left(v, 5), 'ok') || ' ';
  END LOOP;
  PERFORM it_rec('B', 'B2.5 composite FKs reject a tenant-B parent from tenant A (' || v_seen || ')', v_bad IS NULL, v_bad);
END $$;
-- ---------- B2.6: جدول‌های سطح قلمرو (R-USER): مستأجر A به کاربر/عضویت مستأجر B دست نمی‌یابد ----------
DO $$
DECLARE v text; n int;
BEGIN
  PERFORM it_ctx('A');
  SELECT count(*) INTO n FROM core.app_user WHERE id IN (it_k('B.U1'), it_k('B.U2'));
  PERFORM it_rec('B', 'B2.6 tenant A cannot see users of tenant B', n = 0, n || ' visible');
  SELECT count(*) INTO n FROM core.tenant_membership WHERE tenant_id = it_k('B.T');
  PERFORM it_rec('B', 'B2.6 tenant A cannot see memberships of tenant B', n = 0, n || ' visible');
  SELECT count(*) INTO n FROM core.tenant WHERE id <> it_k('A.T');
  PERFORM it_rec('B', 'B2.6 tenant A sees only its own core.tenant row', n = 0, n || ' visible');
  -- شناسهٔ ورود برای کاربر مستأجر دیگر: ورود OTP به این مقدار = ورود به حساب قربانی (auth_resolve_login تأیید را نمی‌سنجد)
  v := it_try_rollback($q$INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at, is_primary)
                          VALUES (it_k('B.U1'), 'email', 'attacker@example.ir', now(), false)$q$);
  PERFORM it_rec('B', 'B2.6 tenant A cannot attach a login identifier to a user of tenant B', v IS NOT NULL,
                 'core.user_login_identifier accepted a login identifier for a user who is not a member of the current tenant (policy uli_insert: user_id = current_user_id() OR current_tenant_id() IS NOT NULL)',
                 'RV-IT2-07', 'core');
  -- همان با app_user: ساختن کاربر انسانی تازه مجاز است (دعوت)، ولی ویرایش کاربر مستأجر دیگر نه
  v := it_try_rollback($q$UPDATE core.app_user SET display_name = 'x' WHERE id = it_k('B.U1')$q$);
  PERFORM it_rec('B', 'B2.6 tenant A cannot rename a user of tenant B', v IS NULL
                 AND NOT EXISTS (SELECT 1 FROM core.app_user WHERE id = it_k('B.U1')), v);
  -- عضویت «active» بدون پذیرش کاربر: هویت کاربر B (شماره/ایمیل) را برای A قابل‌دیدن می‌کند
  v := it_try_rollback($q$INSERT INTO core.tenant_membership (tenant_id, user_id, status, is_owner, joined_at)
                          VALUES (it_k('A.T'), it_k('B.U2'), 'active', false, now())$q$);
  PERFORM it_rec('B', 'B2.6 tenant A cannot enrol a user of tenant B as active member without acceptance', v IS NOT NULL,
                 'core.tenant_membership accepted (A, user of B, status=active) without an invitation; the user''s login identifiers become visible to A (uli_select)',
                 'RV-IT2-08', 'core');
END $$;
-- ---------- B2.7: hk_readonly همان جداسازی را دارد ----------
RESET ROLE;
SET ROLE hk_readonly;
DO $$
DECLARE r record; n bigint; v text := NULL;
BEGIN
  PERFORM it_ctx('A');
  FOR r IN SELECT rel FROM public.it_tenant_tables() ORDER BY rel::text LOOP
    BEGIN
      EXECUTE format('SELECT count(*) FROM %s WHERE tenant_id IS DISTINCT FROM $1', r.rel) INTO n USING it_k('A.T');
      IF n > 0 THEN v := concat_ws(', ', v, r.rel || '=' || n); END IF;
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
  END LOOP;
  PERFORM it_rec('B', 'B2.7 hk_readonly[A] sees no row of another tenant', v IS NULL, v);
  PERFORM it_rec('B', 'B2.7 hk_readonly[A] sees its own business data', (SELECT count(*) FROM sales.invoice) > 0
                 AND (SELECT count(*) FROM ledger.journal_line) > 0, NULL);
END $$;
RESET ROLE;
-- پاک‌سازی ردیف‌های ترکیبی (همان جدول‌ها پیش از آن ردیف B نداشتند)
SET session_replication_role = replica;
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT rel FROM public.it_synth WHERE ok LOOP
    EXECUTE format('DELETE FROM %s WHERE tenant_id = $1', r.rel) USING it_k('B.T');
  END LOOP;
END $$;
SET session_replication_role = origin;

-- =====================================================================
-- گزارش پایانی: پوشش داده، جدول نتیجه، و حکم
-- =====================================================================
RESET ROLE;
\echo '== 99_integration: coverage of tenant tables during B.2 (rows_b includes synthetic rows)'
SELECT count(*) FILTER (WHERE rows_a > 0 AND rows_b > 0) AS both_tenants,
       count(*) FILTER (WHERE rows_a > 0 AND rows_b = 0) AS tenant_a_only,
       count(*) FILTER (WHERE rows_a = 0 AND rows_b > 0) AS tenant_b_only,
       count(*) FILTER (WHERE rows_a = 0 AND rows_b = 0) AS no_rows,
       count(*) AS tenant_tables
  FROM public.it_coverage;
-- جدول‌های بدون داده در هر دو مستأجر: بررسی B2.1/B2.3 روی آن‌ها فقط با policy پوشش دارد (A1 ثابت می‌کند policy استاندارد
-- tenant_isolation روی همه هست و هیچ policy مجاز بی‌مستأجری نیست)، و B2.2/B2.4 (درج) بی‌نیاز از داده روی همه اجرا شد.
\echo '== 99_integration: tenant-B rows: from business flows / synthetic (replica-mode) / impractical (covered only statically by A1 + insert probes B2.2/B2.4)'
SELECT count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM public.it_synth x WHERE x.rel = cv.rel)) AS from_flows_and_fixtures,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM public.it_synth x WHERE x.rel = cv.rel AND x.ok)) AS synthetic,
       count(*) FILTER (WHERE rows_b = 0) AS impractical
  FROM public.it_coverage cv;
SELECT string_agg(rel, ', ' ORDER BY rel) AS impractical_tables_no_tenant_b_row FROM public.it_coverage WHERE rows_b = 0;
\echo '== 99_integration: results'
\pset pager off
SELECT seq, part, check_id, CASE WHEN ok THEN 'PASS' ELSE 'FAIL' END AS result, finding, owner, left(detail, 600) AS detail
  FROM public.it_result ORDER BY seq;
DO $$
DECLARE n_fail int; n_all int; v text;
BEGIN
  SELECT count(*) FILTER (WHERE NOT ok), count(*),
         string_agg(CASE WHEN NOT ok THEN check_id || coalesce(' [' || finding || ' → ' || owner || ']', '') END, '; ' ORDER BY seq)
    INTO n_fail, n_all, v FROM public.it_result;
  IF n_fail > 0 THEN
    RAISE EXCEPTION 'TEST FAILED: % of % integration checks failed: %', n_fail, n_all, v;
  END IF;
END $$;
\echo 'ALL 99_integration TESTS PASSED'
