-- =====================================================================
-- حساب‌کتاب — 20_ledger.sql   (سند طراحی: docs/design/03-ledger.md)
-- هستهٔ حسابداری: کدینگ، ابعاد (تفصیلی شناور)، سال و دورهٔ مالی، سند حسابداری،
-- دفتر کل فقط‌افزودنی، شماره‌گذاری دائم ترتیبی، ارز و نرخ، نگاشت حساب (posting profile)،
-- بستن سال، تراز و صورت‌های مالی، و توابع راستی‌آزمایی.
--
-- ترتیب رسمی (R-ORDER): 00_foundation.sql → 10_core.sql → این فایل. 10_core پیش‌نیاز اجباری است (HK_PREREQ پایین؛
-- زنجیرهٔ مستقل هارنس 00 → 10 → 20): ثبت در کاتالوگ‌های core (رجیستری صدور، مجوزها، مشترک رویداد)، پیوند شمارهٔ عطف با
-- core.number_issued (RV-LEDGER-21)، سنجش تأیید قفل‌گشایی با core.approval_request (RV-LEDGER-20)، نگهبان دستیار
-- core.forbid_actor_via و FKهای ledger → core (R-XFK-6؛ پیش‌تر در بند ۲ فایل 99) همه در همین فایل‌اند. FK به parties
-- (dimension_value.party_id) در 99_cross_fk.sql می‌ماند، چون 20 و 25 نسبت به هم مستقل‌اند.
-- اجرا با نقش migrator/superuser. برنامه با hk_app (نه مالک، NOBYPASSRLS) وصل می‌شود.
-- پیشوند پیام خطاها: HK_LEDGER_* (SQLSTATE P0001) — نگاشت به کد API در سند §۵-۱۲.
-- =====================================================================

-- EXCLUDE روی بازهٔ تاریخ سال/دوره و قاعدهٔ نگاشت
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- پیش‌نیاز (R-ORDER): 10_core.sql
DO $$
BEGIN
  IF to_regclass('core.tenant_membership') IS NULL OR to_regclass('core.number_issued') IS NULL
     OR to_regclass('core.approval_request') IS NULL OR to_regprocedure('core.attach_actor_via_guard(regclass)') IS NULL THEN
    RAISE EXCEPTION 'HK_PREREQ: apply 10_core.sql before 20_ledger.sql (R-ORDER)';
  END IF;
END $$;

-- نقش مالک توابع SECURITY DEFINER این ماژول (D-32؛ NOLOGIN, NOBYPASSRLS) را فقط 00_foundation.sql می‌سازد (R-ROLE؛ RV-IT-15).
-- این فایل هیچ نقشی نمی‌سازد؛ فقط دسترسی اسکیما را می‌دهد.
GRANT USAGE ON SCHEMA ledger, core TO hk_ledger_definer;

-- قید کمکی روی core.branch (هم‌نام و هم‌تعریف با 10_core.sql تا هر دو ترتیب اجرا سازگار باشد)
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_constraint WHERE conname = 'branch_tenant_company_id_key') THEN
    ALTER TABLE core.branch ADD CONSTRAINT branch_tenant_company_id_key UNIQUE (tenant_id, company_id, id);
  END IF;
END $$;

-- ---------- کمکی‌ها ----------
CREATE OR REPLACE FUNCTION ledger.raise_error(p_code text, p_message text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '%: %', p_code, p_message USING ERRCODE = 'P0001';
END $$;

-- تریگرهای deferred در commit با زمینهٔ مستأجرِ همان لحظه اجرا می‌شوند؛ تعویض مستأجر وسط تراکنش ممنوع است
CREATE OR REPLACE FUNCTION ledger.assert_tenant_context(p_tenant uuid) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_tenant IS DISTINCT FROM core.current_tenant_id() THEN
    RAISE EXCEPTION 'HK_LEDGER_TENANT_CONTEXT: tenant context changed inside the transaction' USING ERRCODE = 'P0001';
  END IF;
END $$;

-- نگهبان منشأ تراکنش (C-AS-02، R-AI-PRINCIPAL): در تراکنش آغازشده با مدل دستیار ('assistant') یا تحقق پیشنهاد
-- ('assistant_confirm') هیچ نوشتنی در جدول‌های ثبت و وضعیت دفتر کل مجاز نیست (پیش‌نویس با created_via='assistant' آزاد است).
-- GUC تراکنشی app.actor_via در رجیستری R-GUC ثبت است و UnitOfWork آن را می‌گذارد. تریگرها تابع مشترک core.forbid_actor_via()
-- را صدا می‌زنند (کد HK_CORE_ACTOR_VIA؛ بخش ۱۴ پایین): هر مقدار جز 'direct' — از جمله مقدار ناشناخته (fail-closed) — رد می‌شود.
-- نسخهٔ محلی پیشین (ledger.forbid_actor_via، HK_LEDGER_ACTOR_VIA) فقط برای زنجیرهٔ بی core بود و با پیش‌نیاز شدن 10 حذف شد.

-- گرد کردن با حالت مشخص (همتای Python: Decimal.quantize)
CREATE OR REPLACE FUNCTION ledger.round_amount(p_value numeric, p_minor smallint, p_mode text DEFAULT 'half_up')
RETURNS numeric LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE f numeric := power(10::numeric, p_minor); x numeric;
BEGIN
  IF p_mode = 'truncate' THEN RETURN trunc(p_value, p_minor); END IF;
  IF p_mode = 'half_up' THEN RETURN round(p_value, p_minor); END IF;  -- numeric round = half away from zero
  IF p_mode = 'half_even' THEN
    x := p_value * f;
    IF abs(x - trunc(x)) = 0.5 THEN
      RETURN (CASE WHEN mod(trunc(x), 2) = 0 THEN trunc(x) ELSE trunc(x) + sign(x) END) / f;
    END IF;
    RETURN round(p_value, p_minor);
  END IF;
  RAISE EXCEPTION 'HK_LEDGER_ROUNDING_MODE: unknown rounding mode %', p_mode USING ERRCODE = 'P0001';
END $$;

-- رقم اعشار یک ارز برای سرویس‌ها (FxService.convert): ref.currency جدول این ماژول نیست و پایتون فقط جدول ماژول خودش را می‌خواند.
-- ارز ناشناخته یا غیرفعال: NULL
CREATE OR REPLACE FUNCTION ledger.currency_minor_unit(p_currency text) RETURNS smallint
LANGUAGE sql STABLE AS $$ SELECT minor_unit FROM ref.currency WHERE code = p_currency AND is_active $$;
-- ارز پایهٔ شرکت؛ NULL یعنی این مستأجر چنین شرکتی ندارد (core.company هم جدول این ماژول نیست)
CREATE OR REPLACE FUNCTION ledger.company_base_currency(p_company_id uuid) RETURNS text
LANGUAGE sql STABLE AS $$ SELECT base_currency::text FROM core.company WHERE id = p_company_id $$;
-- از این شناسه‌ها کدام شعبهٔ این شرکت‌اند (شرط branch قاعدهٔ نگاشت)
CREATE OR REPLACE FUNCTION ledger.branches_of_company(p_company_id uuid, p_branch_ids uuid[]) RETURNS SETOF uuid
LANGUAGE sql STABLE AS $$ SELECT id FROM core.branch WHERE company_id = p_company_id AND id = ANY (p_branch_ids) $$;
-- شعبه‌های این شرکت با کدشان؛ فایل ورودی شعبه را با کد نام می‌برد، نه با شناسه
CREATE OR REPLACE FUNCTION ledger.branches_by_code(p_company_id uuid, p_codes text[]) RETURNS TABLE (code text, id uuid)
LANGUAGE sql STABLE AS $$ SELECT b.code, b.id FROM core.branch b WHERE b.company_id = p_company_id AND b.code = ANY (p_codes) $$;

-- =====================================================================
-- ۱. کاتالوگ‌های سراسری (بدون tenant_id؛ hk_app فقط SELECT؛ با migration/انتشار پر می‌شوند)
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.journal_type (
  code                          text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,40}$'),
  entry_class                   text NOT NULL CHECK (entry_class IN ('opening','regular','closing')),
  class_rank                    smallint NOT NULL,
  origin                        text NOT NULL CHECK (origin IN ('manual','module','system','mirror','import')),
  skip_line_rules               boolean NOT NULL DEFAULT false,  -- سطرها کپی سطرهای معتبرند (آینه) یا بستن سال
  bypass_posting_policy         boolean NOT NULL DEFAULT false,  -- مجاز به ثبت در حساب کنترلی بدون زیردفتر
  allows_base_only_lines        boolean NOT NULL DEFAULT false,  -- سطر «فقط ارز پایه» (تسعیر، بستن)
  requires_input_unit           boolean NOT NULL DEFAULT false,  -- واحد مبلغ ورودی (IRR/IRT/IRR_NEW) اجباری
  excluded_from_subledger_check boolean NOT NULL DEFAULT false,  -- در تطبیق GL و زیردفتر کنار گذاشته می‌شود (تسعیر)
  name_fa                       text NOT NULL,
  introduced_in                 text NOT NULL,
  CHECK ((entry_class, class_rank) IN (('opening',0::smallint),('regular',1::smallint),('closing',2::smallint)))
);

CREATE TABLE IF NOT EXISTS ledger.posting_key (
  key                     text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,4}$'),
  owner_module            text NOT NULL,
  expected_account_types  text[] NOT NULL DEFAULT '{}'
                          CHECK (expected_account_types <@ ARRAY['asset','liability','equity','income','expense','memo']::text[]),
  is_required             boolean NOT NULL DEFAULT false,
  name_fa                 text NOT NULL,
  introduced_in           text NOT NULL,
  CHECK (split_part(key, '.', 1) = owner_module)
);

CREATE TABLE IF NOT EXISTS ledger.dimension_type_catalog (
  code             text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,40}$'),
  slot             smallint NOT NULL CHECK (slot BETWEEN 1 AND 6),
  owner_module     text NOT NULL,
  is_hierarchical  boolean NOT NULL DEFAULT false,
  name_fa          text NOT NULL,
  introduced_in    text NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger.coa_template (
  code             text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_.-]{1,60}$'),
  version          integer NOT NULL CHECK (version >= 1),
  industry_pack    text NOT NULL DEFAULT 'general',
  extends_code     text,
  extends_version  integer,
  name_fa          text NOT NULL,
  status           text NOT NULL DEFAULT 'published' CHECK (status IN ('draft','published','retired')),
  code_mode        text NOT NULL DEFAULT 'hierarchical' CHECK (code_mode IN ('hierarchical','free')),
  levels           jsonb NOT NULL CHECK (jsonb_typeof(levels) = 'array' AND jsonb_array_length(levels) BETWEEN 1 AND 9),
  source           text,
  confidence       text NOT NULL DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
  reviewed_by      text,
  PRIMARY KEY (code, version),
  FOREIGN KEY (extends_code, extends_version) REFERENCES ledger.coa_template(code, version),
  CHECK ((extends_code IS NULL) = (extends_version IS NULL))
);

CREATE TABLE IF NOT EXISTS ledger.coa_template_account (
  template_code           text NOT NULL,
  template_version        integer NOT NULL,
  code                    text NOT NULL CHECK (code ~ '^[0-9A-Za-z._-]{1,40}$'),
  parent_code             text,
  level                   smallint NOT NULL CHECK (level BETWEEN 1 AND 9),
  name_fa                 text NOT NULL,
  name_en                 text,
  kind                    text NOT NULL CHECK (kind IN ('group','posting')),
  account_type            text NOT NULL CHECK (account_type IN ('asset','liability','equity','income','expense','memo')),
  nature                  text NOT NULL DEFAULT 'none' CHECK (nature IN ('debit','credit','none')),
  role                    text,
  tags                    text[] NOT NULL DEFAULT '{}',
  posting_policy          text NOT NULL DEFAULT 'open' CHECK (posting_policy IN ('open','subledger_only','system_only')),
  allowed_source_modules  text[] NOT NULL DEFAULT '{}',
  subledger_kind          text,
  currency_policy         text NOT NULL DEFAULT 'base_only' CHECK (currency_policy IN ('base_only','any','fixed')),
  revalue_fx              boolean NOT NULL DEFAULT false,
  branch_rule             text NOT NULL DEFAULT 'optional' CHECK (branch_rule IN ('required','optional','forbidden')),
  dimension_rules         jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(dimension_rules) = 'object'),
  PRIMARY KEY (template_code, template_version, code),
  FOREIGN KEY (template_code, template_version) REFERENCES ledger.coa_template(code, version),
  CHECK ((level = 1) = (parent_code IS NULL))
);

CREATE TABLE IF NOT EXISTS ledger.coa_template_posting_rule (
  template_code     text NOT NULL,
  template_version  integer NOT NULL,
  posting_key       text NOT NULL REFERENCES ledger.posting_key(key),
  priority          integer NOT NULL DEFAULT 100,
  conditions        jsonb NOT NULL DEFAULT '{}',
  account_code      text NOT NULL,
  PRIMARY KEY (template_code, template_version, posting_key, priority, account_code),
  FOREIGN KEY (template_code, template_version) REFERENCES ledger.coa_template(code, version)
);

-- قرارداد زیردفتر: هر ماژول مالک زیردفتر تابع ماندهٔ خود را ثبت می‌کند:
--   <schema>.<fn>(p_company_id uuid, p_as_of date)
--   RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
CREATE TABLE IF NOT EXISTS ledger.subledger_source (
  subledger_kind    text PRIMARY KEY CHECK (subledger_kind ~ '^[a-z][a-z0-9_]{1,40}$'),
  owner_module      text NOT NULL,
  balance_function  text NOT NULL CHECK (balance_function ~ '^[a-z_][a-z0-9_]{0,62}\.[a-z_][a-z0-9_]{0,62}$'),
  dim_slot          smallint CHECK (dim_slot BETWEEN 1 AND 6),   -- NULL = مقایسه در سطح حساب
  compare_txn       boolean NOT NULL DEFAULT true,
  introduced_in     text NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger.report_template (
  code          text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_.-]{1,60}$'),
  version       integer NOT NULL CHECK (version >= 1),
  kind          text NOT NULL CHECK (kind IN ('balance_sheet','profit_loss','cash_flow','equity_changes','custom')),
  name_fa       text NOT NULL,
  standard_ref  text,
  confidence    text NOT NULL DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
  status        text NOT NULL DEFAULT 'published' CHECK (status IN ('draft','published','retired')),
  PRIMARY KEY (code, version)
);

CREATE TABLE IF NOT EXISTS ledger.report_template_row (
  template_code     text NOT NULL,
  template_version  integer NOT NULL,
  row_code          text NOT NULL CHECK (row_code ~ '^[A-Z][A-Z0-9_]{0,30}$'),
  sort_order        integer NOT NULL,
  indent            smallint NOT NULL DEFAULT 0 CHECK (indent BETWEEN 0 AND 6),
  label_fa          text NOT NULL,
  row_type          text NOT NULL CHECK (row_type IN ('heading','accounts','formula','pl_result')),
  selector          jsonb,
  balance_basis     text CHECK (balance_basis IN ('closing','opening','period_net','change')),
  sign              smallint NOT NULL DEFAULT 1 CHECK (sign IN (1,-1)),
  formula           text CHECK (formula ~ '^[+-]?\s*[A-Z][A-Z0-9_]*(\s*[+-]\s*[A-Z][A-Z0-9_]*)*$'),
  is_check_row      boolean NOT NULL DEFAULT false,      -- مقدار باید صفر باشد (کنترل جریان وجوه نقد)
  PRIMARY KEY (template_code, template_version, row_code),
  UNIQUE (template_code, template_version, sort_order),
  FOREIGN KEY (template_code, template_version) REFERENCES ledger.report_template(code, version),
  CHECK ((row_type = 'accounts') = (selector IS NOT NULL)),
  CHECK (selector IS NULL OR jsonb_typeof(selector) = 'object'),
  CHECK ((row_type = 'formula') = (formula IS NOT NULL)),
  CHECK ((row_type IN ('accounts','pl_result')) = (balance_basis IS NOT NULL))
);

-- =====================================================================
-- ۲. پیکربندی شرکت و سطوح کدینگ
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.rate_type (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  code                 text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_]{1,40}$'),
  name                 text NOT NULL,
  is_default           boolean NOT NULL DEFAULT false,
  max_staleness_days   smallint NOT NULL DEFAULT 7 CHECK (max_staleness_days BETWEEN 0 AND 366),
  is_active            boolean NOT NULL DEFAULT true,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code)
);
SELECT core.enable_tenant_rls('ledger.rate_type');
CREATE UNIQUE INDEX IF NOT EXISTS rate_type_one_default ON ledger.rate_type (tenant_id) WHERE is_default;

CREATE TABLE IF NOT EXISTS ledger.company_config (
  tenant_id                       uuid NOT NULL REFERENCES core.tenant(id),
  id                              uuid NOT NULL DEFAULT uuidv7(),
  company_id                      uuid NOT NULL,
  code_mode                       text NOT NULL DEFAULT 'hierarchical' CHECK (code_mode IN ('hierarchical','free')),
  legal_book_level                smallint NOT NULL DEFAULT 2 CHECK (legal_book_level BETWEEN 1 AND 9),
  eledger_kol_level               smallint NOT NULL DEFAULT 2 CHECK (eledger_kol_level BETWEEN 1 AND 9),
  eledger_moein_level             smallint NOT NULL DEFAULT 3 CHECK (eledger_moein_level BETWEEN 1 AND 9),
  eledger_detail_source           text NOT NULL DEFAULT 'dim_slot:1' CHECK (eledger_detail_source ~ '^(none|level:[1-9]|dim_slot:[1-6])$'),
  default_rate_type_id            uuid,
  fx_rounding_mode                text NOT NULL DEFAULT 'half_up' CHECK (fx_rounding_mode IN ('half_up','half_even','truncate')),
  require_review_before_finalize  boolean NOT NULL DEFAULT false,
  coa_template_code               text,
  coa_template_version            integer,
  -- D3-7: ماژول‌هایی که کلیدهای نگاشتشان برای این شرکت باید همیشه نگاشت پیش‌فرض داشته باشند (NULL = همهٔ ماژول‌های نسخه؛
  -- کلیدهای is_required همیشه). apply_coa_template آن را از p_modules می‌گذارد؛ فعال‌سازی ماژول تازه آن را گسترش می‌دهد و
  -- نگهبان mapping_required_verify گسترش یا حذف نگاشتی را که شکاف بسازد رد می‌کند (HK_LEDGER_MAPPING_REQUIRED).
  mapped_modules                  text[] CHECK (mapped_modules IS NULL OR cardinality(mapped_modules) = 0
                                                OR array_to_string(mapped_modules, ',') ~ '^[a-z][a-z0-9_]{1,30}(,[a-z][a-z0-9_]{1,30})*$'),
  created_at                      timestamptz NOT NULL DEFAULT now(),
  updated_at                      timestamptz NOT NULL DEFAULT now(),
  row_version                     integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, default_rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  CHECK (eledger_moein_level > eledger_kol_level)
);
SELECT core.enable_tenant_rls('ledger.company_config');

CREATE TABLE IF NOT EXISTS ledger.coa_level (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  company_id      uuid NOT NULL,
  level_no        smallint NOT NULL CHECK (level_no BETWEEN 1 AND 9),
  name_fa         text NOT NULL,          -- گروه، کل، معین، ...
  segment_length  smallint CHECK (segment_length BETWEEN 1 AND 12),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  row_version     integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, level_no),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id)
);
SELECT core.enable_tenant_rls('ledger.coa_level');

-- افزونه‌های کدینگ بستهٔ صنفی که روی کدینگ پایهٔ شرکت اعمال شده‌اند (ir.cafe، ir.apparel، ir.electrical روی ir.general؛
-- RV-LEDGER-09). فقط‌افزودنی؛ هر افزونه یک بار برای هر شرکت (اعمال دوباره بی‌اثر است).
CREATE TABLE IF NOT EXISTS ledger.coa_extension_applied (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  company_id        uuid NOT NULL,
  template_code     text NOT NULL,
  template_version  integer NOT NULL,
  accounts_added    integer NOT NULL CHECK (accounts_added >= 0),
  rules_added       integer NOT NULL CHECK (rules_added >= 0),
  applied_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, template_code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (template_code, template_version) REFERENCES ledger.coa_template(code, version)
);
SELECT core.enable_tenant_rls('ledger.coa_extension_applied');

-- =====================================================================
-- ۳. ابعاد (تفصیلی شناور)
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.dimension_type (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  code             text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_]{1,40}$'),
  name             text NOT NULL,
  slot             smallint NOT NULL CHECK (slot BETWEEN 1 AND 6),
  kind             text NOT NULL DEFAULT 'user' CHECK (kind IN ('system','user')),
  owner_module     text NOT NULL DEFAULT 'ledger',
  is_hierarchical  boolean NOT NULL DEFAULT false,
  is_active        boolean NOT NULL DEFAULT true,
  sort_order       integer NOT NULL DEFAULT 0,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, id, slot),
  UNIQUE (tenant_id, code),
  CHECK (kind = 'system' OR owner_module = 'ledger')
);
SELECT core.enable_tenant_rls('ledger.dimension_type');

CREATE TABLE IF NOT EXISTS ledger.dimension_value (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  dimension_type_id  uuid NOT NULL,
  slot               smallint NOT NULL CHECK (slot BETWEEN 1 AND 6),   -- = نوع؛ با FK ترکیبی تضمین می‌شود
  code               text NOT NULL CHECK (code ~ '^[0-9A-Za-z._/-]{1,40}$'),
  name               text NOT NULL,
  name_search        text GENERATED ALWAYS AS (core.fa_search_key(name)) STORED,
  parent_id          uuid,
  company_id         uuid,                -- NULL = مشترک بین شرکت‌های مستأجر
  is_group           boolean NOT NULL DEFAULT false,
  is_active          boolean NOT NULL DEFAULT true,
  source_module      text NOT NULL DEFAULT 'ledger',
  source_entity_id   uuid,                -- شناسهٔ موجودیت مالک (شخص، حساب بانکی، صندوق، ...)
  party_id           uuid GENERATED ALWAYS AS (CASE WHEN source_module = 'parties' THEN source_entity_id END) STORED,
  legacy_code        text,
  merged_into_id     uuid,                -- ادغام (مثلاً دو شخص تکراری): سطرهای قدیم دفتر تغییر نمی‌کنند، گزارش به مقصد نسبت می‌دهد
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, dimension_type_id, code),
  FOREIGN KEY (tenant_id, dimension_type_id, slot) REFERENCES ledger.dimension_type(tenant_id, id, slot),
  FOREIGN KEY (tenant_id, parent_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, merged_into_id) REFERENCES ledger.dimension_value(tenant_id, id),
  CHECK ((source_module = 'ledger') = (source_entity_id IS NULL)),
  CHECK (parent_id IS NULL OR parent_id <> id),
  CHECK (merged_into_id IS NULL OR (merged_into_id <> id AND NOT is_active))
);
SELECT core.enable_tenant_rls('ledger.dimension_value');
CREATE UNIQUE INDEX IF NOT EXISTS dimension_value_source_uq ON ledger.dimension_value (tenant_id, dimension_type_id, source_entity_id)
  WHERE source_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS dimension_value_search_idx ON ledger.dimension_value (tenant_id, dimension_type_id, name_search);

-- =====================================================================
-- ۴. کدینگ حساب‌ها
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.account (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL DEFAULT uuidv7(),
  company_id              uuid NOT NULL,
  parent_id               uuid,
  level                   smallint NOT NULL CHECK (level BETWEEN 1 AND 9),
  code                    text NOT NULL CHECK (code ~ '^[0-9A-Za-z._-]{1,40}$'),
  name                    text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
  name_en                 text,
  name_search             text GENERATED ALWAYS AS (core.fa_search_key(name || ' ' || COALESCE(name_en, ''))) STORED,
  kind                    text NOT NULL CHECK (kind IN ('group','posting')),
  account_type            text NOT NULL CHECK (account_type IN ('asset','liability','equity','income','expense','memo')),
  nature                  text NOT NULL DEFAULT 'none' CHECK (nature IN ('debit','credit','none')),
  role                    text CHECK (role ~ '^[A-Z][A-Z0-9_]{1,40}$'),
  tags                    text[] NOT NULL DEFAULT '{}',
  posting_policy          text NOT NULL DEFAULT 'open' CHECK (posting_policy IN ('open','subledger_only','system_only')),
  allowed_source_modules  text[] NOT NULL DEFAULT '{}',
  subledger_kind          text CHECK (subledger_kind ~ '^[a-z][a-z0-9_]{1,40}$'),
  currency_policy         text NOT NULL DEFAULT 'base_only' CHECK (currency_policy IN ('base_only','any','fixed')),
  fixed_currency          char(3) REFERENCES ref.currency(code),
  revalue_fx              boolean NOT NULL DEFAULT false,
  branch_rule             text NOT NULL DEFAULT 'optional' CHECK (branch_rule IN ('required','optional','forbidden')),
  is_active               boolean NOT NULL DEFAULT true,
  legacy_code             text,
  legacy_path             text,
  legacy_system           text,
  description             text,
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now(),
  row_version             integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, parent_id) REFERENCES ledger.account(tenant_id, company_id, id),
  CHECK ((level = 1) = (parent_id IS NULL)),
  CHECK ((currency_policy = 'fixed') = (fixed_currency IS NOT NULL)),
  CHECK (posting_policy <> 'subledger_only' OR cardinality(allowed_source_modules) > 0),
  CHECK (NOT revalue_fx OR currency_policy <> 'base_only'),
  -- حساب کنترلی را فقط ماژول زیردفترش پر می‌کند؛ سند دستی روی آن، مانده را از زیردفتر جدا می‌کرد
  CHECK (subledger_kind IS NULL OR posting_policy = 'subledger_only'),
  -- فقط دارایی و بدهی پولی تسعیر می‌شوند؛ غیرپولی بودن (پیش‌پرداخت، موجودی و …) را سرویس از برچسب حساب می‌سنجد
  CHECK (NOT revalue_fx OR account_type IN ('asset','liability'))
);
SELECT core.enable_tenant_rls('ledger.account');
CREATE INDEX IF NOT EXISTS account_parent_idx ON ledger.account (tenant_id, parent_id);
CREATE INDEX IF NOT EXISTS account_role_idx ON ledger.account (tenant_id, company_id, role) WHERE role IS NOT NULL;
CREATE INDEX IF NOT EXISTS account_legacy_idx ON ledger.account (tenant_id, company_id, legacy_code) WHERE legacy_code IS NOT NULL;

CREATE TABLE IF NOT EXISTS ledger.account_dimension_rule (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  account_id         uuid NOT NULL,
  dimension_type_id  uuid NOT NULL,
  requirement        text NOT NULL CHECK (requirement IN ('required','optional','forbidden')),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, account_id, dimension_type_id),
  FOREIGN KEY (tenant_id, account_id) REFERENCES ledger.account(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, dimension_type_id) REFERENCES ledger.dimension_type(tenant_id, id)
);
SELECT core.enable_tenant_rls('ledger.account_dimension_rule');

-- =====================================================================
-- ۵. سال مالی، دوره، تاریخچهٔ وضعیت، قفل ماژولی
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.fiscal_year (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,
  code               text NOT NULL CHECK (code ~ '^[0-9A-Za-z._-]{1,20}$'),
  name               text NOT NULL,
  start_date         date NOT NULL,
  end_date           date NOT NULL,
  status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closing','closed','locked')),
  base_currency      char(3) NOT NULL REFERENCES ref.currency(code),
  previous_year_id   uuid,
  opening_state      text NOT NULL DEFAULT 'pending' CHECK (opening_state IN ('pending','posted','not_required')),
  finalized_through  date,                 -- سندهای تا این تاریخ دائم‌اند؛ ثبت با تاریخ ≤ آن ممنوع
  last_permanent_no  integer NOT NULL DEFAULT 0 CHECK (last_permanent_no >= 0),
  chain_head_hash    bytea,
  -- کد رهگیری پلمپ دفاتر سال (سازمان ثبت اسناد و املاک؛ پیش‌نیاز ارسال دفاتر الکترونیکی مادهٔ ۹۵؛ RV-LEDGER-30).
  -- پس از ثبت رسید هر خروجی دفاتر این سال تغییرناپذیر است (fiscal_year_guard).
  books_registration_code text CHECK (books_registration_code IS NULL
                                      OR (books_registration_code = btrim(books_registration_code)
                                          AND char_length(books_registration_code) BETWEEN 3 AND 60
                                          AND books_registration_code !~ '[[:cntrl:]]')),
  status_reason      text,
  closed_at          timestamptz,
  closed_by          uuid,
  locked_at          timestamptz,
  locked_by          uuid,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  UNIQUE (tenant_id, previous_year_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, previous_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  CHECK (end_date >= start_date AND end_date - start_date <= 550),
  CHECK (finalized_through IS NULL OR finalized_through BETWEEN start_date AND end_date),
  CHECK ((last_permanent_no = 0) = (chain_head_hash IS NULL)),
  EXCLUDE USING gist (tenant_id WITH =, company_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
);
SELECT core.enable_tenant_rls('ledger.fiscal_year');
CREATE UNIQUE INDEX IF NOT EXISTS fiscal_year_one_first ON ledger.fiscal_year (tenant_id, company_id) WHERE previous_year_id IS NULL;

CREATE TABLE IF NOT EXISTS ledger.fiscal_period (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  fiscal_year_id       uuid NOT NULL,
  period_no            smallint NOT NULL CHECK (period_no BETWEEN 1 AND 24),
  name                 text NOT NULL,
  start_date           date NOT NULL,
  end_date             date NOT NULL,
  status               text NOT NULL DEFAULT 'open' CHECK (status IN ('open','soft_closed','closed','locked')),
  status_reason        text,
  status_approval_ref  uuid,                -- core.approval_request (FK در 99_cross_fk)
  status_changed_at    timestamptz,
  status_changed_by    uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, fiscal_year_id, id),
  UNIQUE (tenant_id, fiscal_year_id, period_no),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  CHECK (end_date >= start_date),
  EXCLUDE USING gist (tenant_id WITH =, company_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
);
SELECT core.enable_tenant_rls('ledger.fiscal_period');
CREATE INDEX IF NOT EXISTS fiscal_period_date_idx ON ledger.fiscal_period (tenant_id, company_id, start_date, end_date);

CREATE TABLE IF NOT EXISTS ledger.period_status_event (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  period_id            uuid NOT NULL,
  from_status          text NOT NULL,
  to_status            text NOT NULL,
  reason               text,
  approval_ref         uuid,
  actor_user_id        uuid,
  occurred_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, period_id) REFERENCES ledger.fiscal_period(tenant_id, id)
);
SELECT core.enable_tenant_rls('ledger.period_status_event');
CREATE INDEX IF NOT EXISTS period_status_event_idx ON ledger.period_status_event (tenant_id, period_id, occurred_at);

CREATE TABLE IF NOT EXISTS ledger.period_module_lock (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  period_id    uuid NOT NULL,
  module       text NOT NULL CHECK (module ~ '^[a-z][a-z0-9_]{1,30}$'),
  reason       text,
  locked_by    uuid,
  locked_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, period_id, module),
  FOREIGN KEY (tenant_id, period_id) REFERENCES ledger.fiscal_period(tenant_id, id)
);
SELECT core.enable_tenant_rls('ledger.period_module_lock');

-- =====================================================================
-- ۶. نرخ ارز
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.exchange_rate (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  rate_type_id   uuid NOT NULL,
  currency       char(3) NOT NULL REFERENCES ref.currency(code),
  base_currency  char(3) NOT NULL REFERENCES ref.currency(code),
  rate_date      date NOT NULL,
  rate           core.rate NOT NULL CHECK (rate > 0),   -- 1 واحد currency = rate واحد base_currency
  source         text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','import','feed')),
  entered_by     uuid,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  row_version    integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, rate_type_id, currency, base_currency, rate_date),
  FOREIGN KEY (tenant_id, rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  CHECK (currency <> base_currency)
);
SELECT core.enable_tenant_rls('ledger.exchange_rate');

-- =====================================================================
-- ۷. نگاشت حساب (posting profile)
-- =====================================================================
CREATE OR REPLACE FUNCTION ledger.valid_conditions(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT jsonb_typeof(p) = 'object'
     AND NOT EXISTS (
       SELECT 1 FROM jsonb_each(p) e
        WHERE e.key !~ '^(branch|currency|dim:[a-z][a-z0-9_]{1,40}|attr:[a-z][a-z0-9_.]{1,60})$'
           OR NOT (jsonb_typeof(e.value) = 'string'
                   OR (jsonb_typeof(e.value) = 'array' AND jsonb_array_length(e.value) BETWEEN 1 AND 200
                       AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(e.value) x WHERE jsonb_typeof(x) <> 'string'))))
$$;

CREATE TABLE IF NOT EXISTS ledger.posting_rule (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  posting_key         text NOT NULL REFERENCES ledger.posting_key(key),
  priority            integer NOT NULL DEFAULT 100 CHECK (priority BETWEEN 0 AND 10000),
  conditions          jsonb NOT NULL DEFAULT '{}' CHECK (ledger.valid_conditions(conditions)),
  account_id          uuid NOT NULL,
  dimension_defaults  jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(dimension_defaults) = 'object'),
  valid_from          date NOT NULL DEFAULT '1900-01-01',
  valid_to            date NOT NULL DEFAULT '9999-12-31',
  is_active           boolean NOT NULL DEFAULT true,
  note                text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  CHECK (valid_to >= valid_from),
  EXCLUDE USING gist (tenant_id WITH =, company_id WITH =, posting_key WITH =, priority WITH =,
                      md5(conditions::text) WITH =, daterange(valid_from, valid_to, '[]') WITH &&) WHERE (is_active)
);
SELECT core.enable_tenant_rls('ledger.posting_rule');
CREATE INDEX IF NOT EXISTS posting_rule_lookup_idx ON ledger.posting_rule (tenant_id, company_id, posting_key) WHERE is_active;

-- =====================================================================
-- ۸. پیش‌نویس سند (فضای کاری قابل‌ویرایش؛ هنوز در دفتر کل نیست)
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.journal_draft (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),   -- پس از ارسال، شناسهٔ همان سند در ledger.journal
  company_id            uuid NOT NULL,
  branch_id             uuid,
  journal_date          date NOT NULL,
  journal_type          text NOT NULL DEFAULT 'manual' REFERENCES ledger.journal_type(code),
  description           text NOT NULL DEFAULT '',
  status                text NOT NULL DEFAULT 'editing' CHECK (status IN ('editing','pending_approval','approved')),
  approval_request_id   uuid,
  recurring_journal_id  uuid,
  recurring_occurrence  date,
  input_amount_unit     core.amount_unit,
  legacy_ref            text,
  -- منشأ پیش‌نویس؛ سرویس از principal تعیین می‌کند و کلاینت نمی‌تواند آن را بفرستد.
  -- 'assistant' = پیشنهاد دستیار هوشمند (Q-F): فقط کاربر انسانی می‌تواند آن را ارسال (submit) کند.
  created_via           text NOT NULL DEFAULT 'user'
                        CHECK (created_via IN ('user','api','recurring','copy','import','assistant')),
  created_by            uuid,
  -- هر کس که پس از ساخت محتوا را عوض کرده است؛ هیچ‌کدام از نویسندگان تأییدکنندهٔ همان سند نمی‌شود (INV-LED-09، ۰۲ §۵-۵)
  edited_by             uuid[] NOT NULL DEFAULT '{}',
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  CHECK ((recurring_journal_id IS NULL) = (recurring_occurrence IS NULL)),
  CHECK (created_via <> 'recurring' OR recurring_journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('ledger.journal_draft');
CREATE UNIQUE INDEX IF NOT EXISTS journal_draft_recurring_uq ON ledger.journal_draft (tenant_id, recurring_journal_id, recurring_occurrence)
  WHERE recurring_journal_id IS NOT NULL;
-- فهرست سندها و پیش‌نویس‌ها یکی است و به ترتیب تاریخ صفحه می‌شود
CREATE INDEX IF NOT EXISTS journal_draft_date_idx ON ledger.journal_draft (tenant_id, company_id, journal_date);

CREATE TABLE IF NOT EXISTS ledger.journal_draft_line (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  draft_id       uuid NOT NULL,
  line_no        integer NOT NULL CHECK (line_no >= 1),
  company_id     uuid NOT NULL,
  account_id     uuid,                  -- پیش‌نویس می‌تواند ناقص باشد
  branch_id      uuid,
  dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
  currency       char(3) REFERENCES ref.currency(code),
  exchange_rate  core.rate CHECK (exchange_rate > 0),
  rate_type_id   uuid,
  debit_txn      core.amount NOT NULL DEFAULT 0 CHECK (debit_txn >= 0),
  credit_txn     core.amount NOT NULL DEFAULT 0 CHECK (credit_txn >= 0),
  debit_base     core.amount CHECK (debit_base >= 0),
  credit_base    core.amount CHECK (credit_base >= 0),
  quantity       core.qty,
  description    text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, draft_id, line_no),
  FOREIGN KEY (tenant_id, draft_id) REFERENCES ledger.journal_draft(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dim1_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim2_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim3_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim4_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim5_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim6_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  CHECK (NOT (debit_txn > 0 AND credit_txn > 0))
);
SELECT core.enable_tenant_rls('ledger.journal_draft_line');

-- =====================================================================
-- ۹. سند حسابداری و سطرهای دفتر کل (تنها منبع حقیقت گزارش‌های مالی)
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.journal (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL DEFAULT uuidv7(),
  company_id              uuid NOT NULL,
  fiscal_year_id          uuid NOT NULL,
  period_id               uuid NOT NULL,
  branch_id               uuid,                        -- شعبهٔ اصلی سند (دامنهٔ دسترسی)
  journal_date            date NOT NULL,
  journal_type            text NOT NULL REFERENCES ledger.journal_type(code),
  entry_class             text NOT NULL CHECK (entry_class IN ('opening','regular','closing')),
  class_rank              smallint NOT NULL,
  status                  text NOT NULL CHECK (status IN ('temporary','permanent','voided')),
  reference_no            bigint NOT NULL CHECK (reference_no >= 1),   -- شمارهٔ عطف (core numbering، بی‌فاصله در سال)
  reference_text          text NOT NULL CHECK (char_length(reference_text) BETWEEN 1 AND 100),
  number_issued_id        uuid,                        -- core.number_issued (FK در 99_cross_fk)
  permanent_no            integer CHECK (permanent_no >= 1),            -- شمارهٔ سند دائم: ۱..n بی‌فاصله و به ترتیب تاریخ
  daily_no                integer CHECK (daily_no >= 1),                -- شمارهٔ روزانه
  description             text NOT NULL DEFAULT '',
  source_module           text NOT NULL CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type         text CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id           uuid,
  source_doc_no           text,
  source_event            text NOT NULL DEFAULT 'post' CHECK (source_event ~ '^[a-z0-9][a-z0-9_:.-]{0,60}$'),
  request_hash            bytea,
  base_currency           char(3) NOT NULL REFERENCES ref.currency(code),
  line_count              integer NOT NULL CHECK (line_count BETWEEN 2 AND 1000000),
  total_debit_base        core.amount NOT NULL,
  total_credit_base       core.amount NOT NULL,
  memo_debit_base         core.amount NOT NULL DEFAULT 0,
  memo_credit_base        core.amount NOT NULL DEFAULT 0,
  input_amount_unit       core.amount_unit,
  soft_close_override     boolean NOT NULL DEFAULT false,
  reversal_of_journal_id  uuid,
  void_of_journal_id      uuid,
  adjusts_journal_id      uuid,
  recurring_journal_id    uuid,
  approval_request_id     uuid,                        -- core.approval_request (FK در 99_cross_fk)
  legacy_ref              text,
  legacy_permanent_no     integer,
  void_reason             text,
  posted_by               uuid,
  posted_at               timestamptz NOT NULL DEFAULT now(),
  reviewed_by             uuid,
  reviewed_at             timestamptz,
  finalized_by            uuid,
  finalized_at            timestamptz,
  chain_prev_hash         bytea,
  chain_hash              bytea,
  updated_at              timestamptz NOT NULL DEFAULT now(),
  row_version             integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, fiscal_year_id, reference_no),
  UNIQUE (tenant_id, company_id, fiscal_year_id, permanent_no),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, fiscal_year_id, period_id) REFERENCES ledger.fiscal_period(tenant_id, fiscal_year_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reversal_of_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, void_of_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, adjusts_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  CHECK (total_debit_base = total_credit_base AND total_debit_base > 0),
  CHECK (memo_debit_base = memo_credit_base AND memo_debit_base >= 0 AND memo_debit_base <= total_debit_base),
  CHECK ((entry_class, class_rank) IN (('opening',0::smallint),('regular',1::smallint),('closing',2::smallint))),
  CHECK ((status = 'permanent') = (permanent_no IS NOT NULL)),
  CHECK ((status = 'permanent') = (chain_hash IS NOT NULL AND chain_prev_hash IS NOT NULL AND finalized_at IS NOT NULL AND daily_no IS NOT NULL)),
  CHECK ((journal_type = 'void') = (void_of_journal_id IS NOT NULL)),
  CHECK ((journal_type IN ('reversal','fx_revaluation_reversal')) = (reversal_of_journal_id IS NOT NULL)),
  CHECK (void_of_journal_id IS NULL OR status = 'voided'),
  CHECK (status <> 'voided' OR void_reason IS NOT NULL OR void_of_journal_id IS NOT NULL),
  CHECK ((source_doc_type IS NULL) = (source_doc_id IS NULL))
);
SELECT core.enable_tenant_rls('ledger.journal');
-- idempotency بر اساس مرجع مبدأ (سند ابطال‌شده جای خود را آزاد می‌کند)
CREATE UNIQUE INDEX IF NOT EXISTS journal_source_uq ON ledger.journal
  (tenant_id, company_id, source_module, source_doc_type, source_doc_id, source_event)
  WHERE source_doc_id IS NOT NULL AND status <> 'voided';
-- هر سند حداکثر یک برگشت فعال
CREATE UNIQUE INDEX IF NOT EXISTS journal_one_reversal_uq ON ledger.journal (tenant_id, reversal_of_journal_id)
  WHERE reversal_of_journal_id IS NOT NULL AND status <> 'voided';
CREATE UNIQUE INDEX IF NOT EXISTS journal_one_void_uq ON ledger.journal (tenant_id, void_of_journal_id)
  WHERE void_of_journal_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_date_idx ON ledger.journal (tenant_id, company_id, journal_date);
CREATE INDEX IF NOT EXISTS journal_temporary_idx ON ledger.journal (tenant_id, company_id, fiscal_year_id, journal_date, class_rank)
  WHERE status = 'temporary';
CREATE INDEX IF NOT EXISTS journal_source_idx ON ledger.journal (tenant_id, source_doc_id) WHERE source_doc_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS ledger.journal_line (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  journal_id       uuid NOT NULL,
  line_no          integer NOT NULL CHECK (line_no >= 1),
  -- رونوشت از سرسند (تریگر پر می‌کند)
  company_id       uuid NOT NULL,
  fiscal_year_id   uuid NOT NULL,
  period_id        uuid NOT NULL,
  journal_date     date NOT NULL,
  entry_class      text NOT NULL CHECK (entry_class IN ('opening','regular','closing')),
  is_memo          boolean NOT NULL DEFAULT false,
  -- حساب و ابعاد
  account_id       uuid NOT NULL,
  branch_id        uuid,
  dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
  -- مبلغ‌ها: ارز معامله و ارز پایه
  currency         char(3) NOT NULL REFERENCES ref.currency(code),
  exchange_rate    core.rate NOT NULL CHECK (exchange_rate > 0),
  rate_type_id     uuid,
  debit_txn        core.amount NOT NULL DEFAULT 0 CHECK (debit_txn >= 0),
  credit_txn       core.amount NOT NULL DEFAULT 0 CHECK (credit_txn >= 0),
  debit_base       core.amount NOT NULL DEFAULT 0 CHECK (debit_base >= 0),
  credit_base      core.amount NOT NULL DEFAULT 0 CHECK (credit_base >= 0),
  line_kind        text NOT NULL DEFAULT 'normal' CHECK (line_kind IN ('normal','rounding','base_adjustment')),
  quantity         core.qty,
  description      text,
  posting_key      text,
  posting_rule_id  uuid,
  source_line_ref  text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, journal_id, line_no),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dim1_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim2_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim3_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim4_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim5_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim6_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  FOREIGN KEY (tenant_id, posting_rule_id) REFERENCES ledger.posting_rule(tenant_id, id),
  -- هر سطر فقط یک طرف دارد و طرف ارز معامله و ارز پایه یکی است
  CHECK (NOT (debit_base > 0 AND credit_base > 0)),
  CHECK (NOT (debit_txn > 0 AND credit_txn > 0)),
  CHECK (NOT (debit_base > 0 AND credit_txn > 0) AND NOT (credit_base > 0 AND debit_txn > 0)),
  CHECK (debit_base + credit_base + debit_txn + credit_txn > 0),
  CHECK (line_kind <> 'base_adjustment' OR (debit_txn = 0 AND credit_txn = 0)),
  CHECK (quantity IS NULL OR quantity >= 0)
);
SELECT core.enable_tenant_rls('ledger.journal_line');
CREATE INDEX IF NOT EXISTS journal_line_account_idx ON ledger.journal_line
  (tenant_id, company_id, account_id, journal_date, journal_id, line_no)
  INCLUDE (debit_base, credit_base, debit_txn, credit_txn, currency, entry_class);
CREATE INDEX IF NOT EXISTS journal_line_period_idx ON ledger.journal_line (tenant_id, company_id, period_id, account_id);
CREATE INDEX IF NOT EXISTS journal_line_dim1_idx ON ledger.journal_line (tenant_id, dim1_id, journal_date) WHERE dim1_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_line_dim2_idx ON ledger.journal_line (tenant_id, dim2_id, journal_date) WHERE dim2_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_line_dim3_idx ON ledger.journal_line (tenant_id, dim3_id, journal_date) WHERE dim3_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_line_dim4_idx ON ledger.journal_line (tenant_id, dim4_id, journal_date) WHERE dim4_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_line_dim5_idx ON ledger.journal_line (tenant_id, dim5_id, journal_date) WHERE dim5_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS journal_line_dim6_idx ON ledger.journal_line (tenant_id, dim6_id, journal_date) WHERE dim6_id IS NOT NULL;
-- شاخهٔ انتظامی check_trial_balance (RV-X4-07): سطرهای انتظامی یک (شرکت، سال) بی‌پیمایش کل journal_line مشترک (index-only)
CREATE INDEX IF NOT EXISTS journal_line_memo_idx ON ledger.journal_line (tenant_id, company_id, fiscal_year_id)
  INCLUDE (debit_base, credit_base) WHERE is_memo;

-- =====================================================================
-- ۱۰. سطل‌های مانده (دادهٔ مشتق؛ درج در همان تراکنش + فشرده‌سازی + راستی‌آزمایی)
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.balance_bucket (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  company_id      uuid NOT NULL,
  fiscal_year_id  uuid NOT NULL,
  period_id       uuid NOT NULL,
  account_id      uuid NOT NULL,
  entry_class     text NOT NULL,
  branch_id       uuid,
  dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
  currency        char(3) NOT NULL,
  debit_base      numeric NOT NULL,
  credit_base     numeric NOT NULL,
  debit_txn       numeric NOT NULL,
  credit_txn      numeric NOT NULL,
  line_count      bigint NOT NULL,
  is_compacted    boolean NOT NULL DEFAULT false,
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id)
);
SELECT core.enable_tenant_rls('ledger.balance_bucket');
CREATE INDEX IF NOT EXISTS balance_bucket_key_idx ON ledger.balance_bucket (tenant_id, company_id, fiscal_year_id, period_id, account_id);
CREATE INDEX IF NOT EXISTS balance_bucket_dim1_idx ON ledger.balance_bucket (tenant_id, dim1_id, period_id) WHERE dim1_id IS NOT NULL;

-- =====================================================================
-- ۱۱. سند تکرارشونده
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.recurring_journal (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,
  code               text NOT NULL CHECK (code ~ '^[0-9A-Za-z._-]{1,40}$'),
  name               text NOT NULL,
  journal_type       text NOT NULL DEFAULT 'recurring' REFERENCES ledger.journal_type(code),
  description        text NOT NULL DEFAULT '',
  frequency          text NOT NULL CHECK (frequency IN ('daily','weekly','monthly','quarterly','semiannual','yearly')),
  interval_count     smallint NOT NULL DEFAULT 1 CHECK (interval_count BETWEEN 1 AND 24),
  day_rule           text NOT NULL DEFAULT 'same_day' CHECK (day_rule IN ('same_day','first_day','last_day')),
  calendar           text NOT NULL DEFAULT 'jalali' CHECK (calendar IN ('jalali','gregorian')),
  start_date         date NOT NULL,
  end_date           date,
  next_run_date      date,
  max_occurrences    integer CHECK (max_occurrences >= 1),
  occurrences_done   integer NOT NULL DEFAULT 0 CHECK (occurrences_done >= 0),
  mode               text NOT NULL DEFAULT 'draft' CHECK (mode IN ('draft','post')),
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active','paused','ended')),
  branch_id          uuid,
  created_by         uuid,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  CHECK (end_date IS NULL OR end_date >= start_date),
  CHECK (journal_type IN ('recurring','manual','adjustment'))
);
SELECT core.enable_tenant_rls('ledger.recurring_journal');
CREATE INDEX IF NOT EXISTS recurring_journal_due_idx ON ledger.recurring_journal (next_run_date) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS ledger.recurring_journal_line (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  recurring_journal_id  uuid NOT NULL,
  company_id            uuid NOT NULL,
  line_no               integer NOT NULL CHECK (line_no >= 1),
  account_id            uuid NOT NULL,
  branch_id             uuid,
  dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
  currency              char(3) NOT NULL REFERENCES ref.currency(code),
  rate_type_id          uuid,
  debit_txn             core.amount NOT NULL DEFAULT 0 CHECK (debit_txn >= 0),
  credit_txn            core.amount NOT NULL DEFAULT 0 CHECK (credit_txn >= 0),
  description           text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, recurring_journal_id, line_no),
  FOREIGN KEY (tenant_id, recurring_journal_id) REFERENCES ledger.recurring_journal(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dim1_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim2_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim3_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim4_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim5_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, dim6_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  CHECK ((debit_txn > 0) <> (credit_txn > 0))
);
SELECT core.enable_tenant_rls('ledger.recurring_journal_line');

ALTER TABLE ledger.journal_draft DROP CONSTRAINT IF EXISTS journal_draft_recurring_fk;
ALTER TABLE ledger.journal_draft ADD CONSTRAINT journal_draft_recurring_fk
  FOREIGN KEY (tenant_id, recurring_journal_id) REFERENCES ledger.recurring_journal(tenant_id, id);
ALTER TABLE ledger.journal DROP CONSTRAINT IF EXISTS journal_recurring_fk;
ALTER TABLE ledger.journal ADD CONSTRAINT journal_recurring_fk
  FOREIGN KEY (tenant_id, recurring_journal_id) REFERENCES ledger.recurring_journal(tenant_id, id);

-- =====================================================================
-- ۱۲. اجراها: بستن سال، تسعیر، دفاتر الکترونیکی، راستی‌آزمایی، نگاشت گزارش
-- =====================================================================
CREATE TABLE IF NOT EXISTS ledger.year_close_run (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  company_id                  uuid NOT NULL,
  fiscal_year_id              uuid NOT NULL,
  next_fiscal_year_id         uuid NOT NULL,
  status                      text NOT NULL DEFAULT 'running' CHECK (status IN ('running','completed','reverted','failed')),
  conversion_factor           core.rate NOT NULL DEFAULT 1 CHECK (conversion_factor > 0),   -- حذف صفرها: ارز پایهٔ سال بعد
  net_result_base             core.amount,
  pl_closing_journal_id       uuid,
  re_transfer_journal_id      uuid,
  balance_closing_journal_id  uuid,
  opening_journal_id          uuid,
  summary                     jsonb NOT NULL DEFAULT '{}',
  started_by                  uuid,
  started_at                  timestamptz NOT NULL DEFAULT now(),
  completed_at                timestamptz,
  reverted_at                 timestamptz,
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, next_fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, pl_closing_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, re_transfer_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, balance_closing_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, opening_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('ledger.year_close_run');
CREATE UNIQUE INDEX IF NOT EXISTS year_close_run_active_uq ON ledger.year_close_run (tenant_id, fiscal_year_id)
  WHERE status IN ('running','completed');

CREATE TABLE IF NOT EXISTS ledger.fx_revaluation_run (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  period_id             uuid NOT NULL,
  as_of_date            date NOT NULL,
  rate_type_id          uuid NOT NULL,
  reversal_date         date,
  status                text NOT NULL DEFAULT 'posted' CHECK (status IN ('posted','voided')),
  journal_id            uuid,
  reversal_journal_id   uuid,
  rates_snapshot        jsonb NOT NULL CHECK (jsonb_typeof(rates_snapshot) = 'object'),
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, period_id) REFERENCES ledger.fiscal_period(tenant_id, id),
  FOREIGN KEY (tenant_id, rate_type_id) REFERENCES ledger.rate_type(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reversal_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  CHECK (reversal_date IS NULL OR reversal_date > as_of_date)
);
SELECT core.enable_tenant_rls('ledger.fx_revaluation_run');
CREATE UNIQUE INDEX IF NOT EXISTS fx_revaluation_run_uq ON ledger.fx_revaluation_run (tenant_id, company_id, as_of_date, rate_type_id)
  WHERE status = 'posted';

CREATE TABLE IF NOT EXISTS ledger.eledger_export (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  fiscal_year_id      uuid NOT NULL,
  from_date           date NOT NULL,
  to_date             date NOT NULL,
  format_rule_key     text NOT NULL,         -- کلید پارامتر در موتور قواعد، مثل tax.eledger.format
  format_version      text NOT NULL,         -- نسخهٔ snapshot‌شده، مثل 1404-02-document
  status              text NOT NULL DEFAULT 'generated' CHECK (status IN ('generated','submitted','superseded')),
  row_count           integer NOT NULL CHECK (row_count >= 0),
  total_debit         core.amount NOT NULL,
  total_credit        core.amount NOT NULL,
  file_attachment_id  uuid,                  -- core.attachment (FK در 99_cross_fk)
  file_sha256         bytea NOT NULL,
  generated_by        uuid,
  generated_at        timestamptz NOT NULL DEFAULT now(),
  submitted_at        timestamptz,
  submission_ref      text,                  -- کد رهگیری سامانه
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  CHECK (to_date >= from_date),
  CHECK (total_debit = total_credit),
  -- رسید ارسال فقط با ارسال ثبت می‌شود و پس از آن (حتی در superseded) می‌ماند؛ گذارها در eledger_export_guard
  CHECK (status <> 'generated' OR (submitted_at IS NULL AND submission_ref IS NULL)),
  CHECK (status <> 'submitted' OR (submitted_at IS NOT NULL AND submission_ref IS NOT NULL)),
  CHECK ((submitted_at IS NULL) = (submission_ref IS NULL))
);
SELECT core.enable_tenant_rls('ledger.eledger_export');

CREATE TABLE IF NOT EXISTS ledger.integrity_run (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  company_id      uuid NOT NULL,
  fiscal_year_id  uuid,
  check_code      text NOT NULL CHECK (check_code IN ('journal_balance','trial_balance','balance_buckets','permanent_chain',
                                                       'control_accounts','year_close','numbering','report_coverage')),
  status          text NOT NULL CHECK (status IN ('ok','violation','error')),
  violations      integer NOT NULL DEFAULT 0 CHECK (violations >= 0),
  details         jsonb NOT NULL DEFAULT '[]',
  started_at      timestamptz NOT NULL,
  finished_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  CHECK ((status = 'ok') = (violations = 0))
);
SELECT core.enable_tenant_rls('ledger.integrity_run');

CREATE TABLE IF NOT EXISTS ledger.report_account_map (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  company_id        uuid NOT NULL,
  template_code     text NOT NULL,
  template_version  integer NOT NULL,
  row_code          text NOT NULL,
  account_id        uuid NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, template_code, template_version, account_id),
  FOREIGN KEY (template_code, template_version, row_code) REFERENCES ledger.report_template_row(template_code, template_version, row_code),
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id) ON DELETE CASCADE
);
SELECT core.enable_tenant_rls('ledger.report_account_map');

-- =====================================================================
-- ۱۳. تریگرها: کدینگ، ابعاد، سال و دوره
-- =====================================================================
CREATE OR REPLACE FUNCTION ledger.account_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE p ledger.account; v_mode text; v_len integer; v_levels integer; v_has_lines boolean;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF NEW.tenant_id <> OLD.tenant_id OR NEW.id <> OLD.id OR NEW.company_id <> OLD.company_id OR NEW.level <> OLD.level THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_IMMUTABLE', 'tenant, company and level of an account are immutable');
    END IF;
    -- سطر دفتر، زیرحساب و قاعدهٔ بُعدِ در جریان ردیف حساب را FOR KEY SHARE نگه داشته‌اند و قفل خود UPDATE با آن تعارض ندارد. پس
    -- تغییر شکل حساب اول منتظر آن‌ها می‌ماند و سپس با snapshot تازه می‌سنجد (journal_line_guard و خواندن والد در پایین همین
    -- قفل را می‌گیرند و پشت تغییر در جریان می‌ایستند).
    IF NEW.kind <> OLD.kind OR NEW.account_type <> OLD.account_type THEN
      PERFORM 1 FROM ledger.account WHERE tenant_id = OLD.tenant_id AND id = OLD.id FOR UPDATE;
    END IF;
    v_has_lines := EXISTS (SELECT 1 FROM ledger.journal_line l
                            WHERE l.tenant_id = OLD.tenant_id AND l.company_id = OLD.company_id AND l.account_id = OLD.id);
    IF NEW.account_type <> OLD.account_type AND (v_has_lines OR EXISTS (
         SELECT 1 FROM ledger.account c WHERE c.tenant_id = OLD.tenant_id AND c.parent_id = OLD.id)) THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_TYPE_LOCKED', 'account type cannot change once the account has postings or children');
    END IF;
    IF OLD.kind = 'posting' AND NEW.kind = 'group' AND v_has_lines THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_HAS_POSTINGS', 'an account with postings cannot become a group account');
    END IF;
    IF OLD.kind = 'posting' AND NEW.kind = 'group' AND EXISTS (
         SELECT 1 FROM ledger.account_dimension_rule r WHERE r.tenant_id = OLD.tenant_id AND r.account_id = OLD.id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_RULE_ON_GROUP', 'remove the dimension rules of the account before it becomes a group account');
    END IF;
    IF OLD.kind = 'group' AND NEW.kind = 'posting' AND EXISTS (
         SELECT 1 FROM ledger.account c WHERE c.tenant_id = OLD.tenant_id AND c.parent_id = OLD.id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_HAS_CHILDREN', 'a group account with children cannot become a posting account');
    END IF;
  END IF;

  IF NEW.parent_id IS NOT NULL THEN
    SELECT * INTO p FROM ledger.account WHERE tenant_id = NEW.tenant_id AND id = NEW.parent_id FOR KEY SHARE;
    IF p.kind <> 'group' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PARENT_NOT_GROUP', 'parent account must be a group account');
    END IF;
    IF NEW.level <> p.level + 1 THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_LEVEL', format('child level %s must be parent level %s + 1', NEW.level, p.level));
    END IF;
    IF NEW.account_type <> p.account_type THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_TYPE_MISMATCH', 'child account type must equal parent account type');
    END IF;
  END IF;

  SELECT count(*) INTO v_levels FROM ledger.coa_level WHERE tenant_id = NEW.tenant_id AND company_id = NEW.company_id;
  IF v_levels > 0 AND NOT EXISTS (SELECT 1 FROM ledger.coa_level WHERE tenant_id = NEW.tenant_id
                                     AND company_id = NEW.company_id AND level_no = NEW.level) THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_DEPTH', format('level %s is not defined for this company', NEW.level));
  END IF;

  SELECT c.code_mode INTO v_mode FROM ledger.company_config c WHERE c.tenant_id = NEW.tenant_id AND c.company_id = NEW.company_id;
  IF v_mode = 'hierarchical' THEN
    -- سطح بی طول ثابت (segment_length تهی) طول کد را در آن سطح و سطح‌های پس از آن آزاد می‌گذارد؛ پیشوند والد همیشه لازم است
    SELECT CASE WHEN bool_and(segment_length IS NOT NULL) THEN sum(segment_length) END INTO v_len FROM ledger.coa_level
     WHERE tenant_id = NEW.tenant_id AND company_id = NEW.company_id AND level_no <= NEW.level;
    IF NEW.code !~ '^[0-9]+$' OR (v_len IS NOT NULL AND char_length(NEW.code) <> v_len)
       OR (NEW.parent_id IS NOT NULL AND left(NEW.code, char_length(p.code)) <> p.code) THEN
      PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_CODE', format('code %s does not follow the hierarchical coding of this company', NEW.code));
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.account;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.account FOR EACH ROW EXECUTE FUNCTION ledger.account_guard();

-- در کدینگ سلسله‌مراتبی، تغییر کد گروه باید با کد فرزندان هم‌خوان شود (در پایان تراکنش)
CREATE OR REPLACE FUNCTION ledger.account_children_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_mode text; v_code text;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  SELECT c.code_mode INTO v_mode FROM ledger.company_config c WHERE c.tenant_id = NEW.tenant_id AND c.company_id = NEW.company_id;
  SELECT a.code INTO v_code FROM ledger.account a WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.id;
  IF v_mode = 'hierarchical' AND EXISTS (SELECT 1 FROM ledger.account ch WHERE ch.tenant_id = NEW.tenant_id AND ch.parent_id = NEW.id
                                            AND left(ch.code, char_length(v_code)) <> v_code) THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_CODE', format('children of %s must be recoded in the same transaction', v_code));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_children_verify ON ledger.account;
CREATE CONSTRAINT TRIGGER trg_children_verify AFTER UPDATE OF code ON ledger.account
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.account_children_verify();

-- قاعدهٔ بعد: در هر جایگاه (slot) حداکثر یک نوع «اجباری»، و اگر اجباری هست نوع دیگری در آن جایگاه مجاز نیست
CREATE OR REPLACE FUNCTION ledger.account_rule_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_bad integer; v_kind text;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  -- قفل حساب: دو نفر که هم‌زمان برای یک حساب قاعده می‌گذارند یکی‌یکی سنجیده می‌شوند، وگرنه هر دو قاعدهٔ دیگری را نمی‌دیدند
  SELECT kind INTO v_kind FROM ledger.account WHERE tenant_id = NEW.tenant_id AND id = NEW.account_id FOR NO KEY UPDATE;
  IF v_kind IS DISTINCT FROM 'posting' THEN
    PERFORM ledger.raise_error('HK_LEDGER_RULE_ON_GROUP', 'dimension rules are defined on posting accounts only');
  END IF;
  SELECT count(*) INTO v_bad FROM (
    SELECT t.slot
      FROM ledger.account_dimension_rule r
      JOIN ledger.dimension_type t ON t.tenant_id = r.tenant_id AND t.id = r.dimension_type_id
     WHERE r.tenant_id = NEW.tenant_id AND r.account_id = NEW.account_id AND r.requirement <> 'forbidden'
     GROUP BY t.slot
    HAVING count(*) FILTER (WHERE r.requirement = 'required') > 1
        OR (count(*) FILTER (WHERE r.requirement = 'required') = 1 AND count(*) > 1)) s;
  IF v_bad > 0 THEN
    PERFORM ledger.raise_error('HK_LEDGER_RULE_SLOT_CONFLICT', 'a slot with a required dimension type cannot allow another type');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_verify ON ledger.account_dimension_rule;
CREATE CONSTRAINT TRIGGER trg_verify AFTER INSERT OR UPDATE ON ledger.account_dimension_rule
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.account_rule_verify();

-- حساب کنترلی تفصیلی زیردفترش را اجباری می‌کند، وگرنه check_control_accounts نمی‌داند مانده مال کیست: نوعی که کدش همان
-- subledger_kind است (party، fixed_asset)، و اگر چنین نوعی نیست (چک و تضمین) یک نوع اجباری در جایگاهی که زیردفتر با آن
-- مقایسه می‌شود (subledger_source.dim_slot؛ تهی = مقایسه در سطح حساب، مثل موجودی کالا).
CREATE OR REPLACE FUNCTION ledger.control_dimension_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_tenant uuid; v_account uuid; a ledger.account; v_type uuid; v_slot smallint;
BEGIN
  IF TG_TABLE_NAME = 'account' THEN
    v_tenant := NEW.tenant_id; v_account := NEW.id;
  ELSE
    v_tenant := OLD.tenant_id; v_account := OLD.account_id;
  END IF;
  PERFORM ledger.assert_tenant_context(v_tenant);
  SELECT * INTO a FROM ledger.account WHERE tenant_id = v_tenant AND id = v_account FOR NO KEY UPDATE;
  IF a.subledger_kind IS NULL OR a.kind <> 'posting' THEN RETURN NULL; END IF;   -- یا حساب در همین تراکنش حذف شده
  SELECT t.id INTO v_type FROM ledger.dimension_type t WHERE t.tenant_id = v_tenant AND t.code = a.subledger_kind;
  IF v_type IS NULL THEN
    SELECT s.dim_slot INTO v_slot FROM ledger.subledger_source s WHERE s.subledger_kind = a.subledger_kind;
    IF v_slot IS NULL THEN RETURN NULL; END IF;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM ledger.account_dimension_rule r
                   JOIN ledger.dimension_type t ON t.tenant_id = r.tenant_id AND t.id = r.dimension_type_id
                  WHERE r.tenant_id = v_tenant AND r.account_id = a.id AND r.requirement = 'required'
                    AND (t.id = v_type OR t.slot = v_slot)) THEN
    PERFORM ledger.raise_error('HK_LEDGER_RULE_CONTROL_DIMENSION',
      format('control account %s must require the dimension of its subledger %s', a.code, a.subledger_kind));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_control_dimension ON ledger.account_dimension_rule;
CREATE CONSTRAINT TRIGGER trg_control_dimension AFTER UPDATE OR DELETE ON ledger.account_dimension_rule
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.requirement = 'required') EXECUTE FUNCTION ledger.control_dimension_verify();
DROP TRIGGER IF EXISTS trg_control_dimension ON ledger.account;
CREATE CONSTRAINT TRIGGER trg_control_dimension AFTER INSERT OR UPDATE OF subledger_kind, kind ON ledger.account
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.subledger_kind IS NOT NULL) EXECUTE FUNCTION ledger.control_dimension_verify();

CREATE OR REPLACE FUNCTION ledger.dimension_value_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_slot smallint; p ledger.dimension_value;
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.dimension_type_id <> OLD.dimension_type_id OR NEW.tenant_id <> OLD.tenant_id) THEN
    PERFORM ledger.raise_error('HK_LEDGER_DIM_IMMUTABLE', 'dimension type of a value is immutable');
  END IF;
  SELECT slot INTO v_slot FROM ledger.dimension_type WHERE tenant_id = NEW.tenant_id AND id = NEW.dimension_type_id;
  NEW.slot := v_slot;
  IF NEW.parent_id IS NOT NULL THEN
    SELECT * INTO p FROM ledger.dimension_value WHERE tenant_id = NEW.tenant_id AND id = NEW.parent_id;
    IF p.dimension_type_id <> NEW.dimension_type_id OR NOT p.is_group THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_PARENT', 'parent must be a group value of the same type');
    END IF;
  END IF;
  IF NEW.merged_into_id IS NOT NULL THEN
    IF TG_OP = 'UPDATE' AND OLD.merged_into_id IS NOT NULL AND NEW.merged_into_id <> OLD.merged_into_id
       AND NOT EXISTS (SELECT 1 FROM ledger.dimension_value x WHERE x.tenant_id = NEW.tenant_id AND x.id = OLD.merged_into_id
                         AND x.merged_into_id = NEW.merged_into_id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_MERGE', 'a merge can only be re-pointed along the chain of its target');
    END IF;
    -- FOR SHARE: مقصدی که هم‌زمان خودش ادغام می‌شود پیش یا پس از این ادغام است، نه کنار آن (زنجیرهٔ A→B و B→C)
    SELECT * INTO p FROM ledger.dimension_value WHERE tenant_id = NEW.tenant_id AND id = NEW.merged_into_id FOR SHARE;
    IF p.dimension_type_id <> NEW.dimension_type_id OR p.merged_into_id IS NOT NULL OR p.is_group <> NEW.is_group THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_MERGE', 'merge target must be an unmerged value of the same type and kind');
    END IF;
  ELSIF TG_OP = 'UPDATE' AND OLD.merged_into_id IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_DIM_MERGE', 'a merge cannot be undone; post reclassification journals instead');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.dimension_value;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.dimension_value FOR EACH ROW EXECUTE FUNCTION ledger.dimension_value_guard();

-- ادغام همیشه تخت است (RV-LEDGER-06): در پایان تراکنش هیچ مقداری به مقدار ادغام‌شده اشاره نمی‌کند، پس مقدار مؤثر
-- (v_dimension_effective و check_control_accounts) با یک گام به مقصد نهایی می‌رسد. ادغام زنجیره‌ای (B→C وقتی A→B)
-- فقط وقتی commit می‌شود که DimensionService.merge در همان تراکنش هر مقدارِ اشاره‌کننده به بازنده را به برنده برگرداند.
CREATE OR REPLACE FUNCTION ledger.dimension_merge_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_cur ledger.dimension_value; v_ptr text;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  SELECT * INTO v_cur FROM ledger.dimension_value WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  IF v_cur.merged_into_id IS NULL THEN
    RETURN NULL;
  END IF;
  IF EXISTS (SELECT 1 FROM ledger.dimension_value t WHERE t.tenant_id = v_cur.tenant_id AND t.id = v_cur.merged_into_id
                AND t.merged_into_id IS NOT NULL) THEN
    PERFORM ledger.raise_error('HK_LEDGER_DIM_MERGE_CHAIN', format('dimension value %s is merged into a merged value', v_cur.code));
  END IF;
  SELECT string_agg(x.code, ',' ORDER BY x.code) INTO v_ptr FROM ledger.dimension_value x
   WHERE x.tenant_id = v_cur.tenant_id AND x.merged_into_id = v_cur.id;
  IF v_ptr IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_DIM_MERGE_CHAIN',
      format('values %s still point to merged value %s; re-point them to the winner in the same transaction', v_ptr, v_cur.code));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_merge_verify ON ledger.dimension_value;
CREATE CONSTRAINT TRIGGER trg_merge_verify AFTER INSERT OR UPDATE OF merged_into_id ON ledger.dimension_value
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.merged_into_id IS NOT NULL) EXECUTE FUNCTION ledger.dimension_merge_verify();

CREATE OR REPLACE FUNCTION ledger.posting_rule_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a ledger.account; k ledger.posting_key;
BEGIN
  SELECT * INTO a FROM ledger.account WHERE tenant_id = NEW.tenant_id AND id = NEW.account_id FOR SHARE;
  SELECT * INTO k FROM ledger.posting_key WHERE key = NEW.posting_key;
  IF a.kind <> 'posting' THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_NOT_POSTABLE', 'a posting rule must target a posting account');
  END IF;
  IF cardinality(k.expected_account_types) > 0 AND NOT (a.account_type = ANY (k.expected_account_types)) THEN
    PERFORM ledger.raise_error('HK_LEDGER_MAPPING_ACCOUNT_TYPE',
      format('key %s expects %s, account is %s', k.key, k.expected_account_types, a.account_type));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.posting_rule;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.posting_rule FOR EACH ROW EXECUTE FUNCTION ledger.posting_rule_guard();

-- ---------- سال مالی ----------
CREATE OR REPLACE FUNCTION ledger.fiscal_year_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prev ledger.fiscal_year; nxt ledger.fiscal_year; v_base char(3); v_max integer; v_head bytea;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'open' OR NEW.finalized_through IS NOT NULL OR NEW.last_permanent_no <> 0 THEN
      PERFORM ledger.raise_error('HK_LEDGER_FY_INSERT', 'a new fiscal year starts open, unfinalized and without permanent numbers');
    END IF;
    -- FOR SHARE: تغییر هم‌زمان ارز پایهٔ شرکت پیش یا پس از ساخت سال است (INV-LED-47)؛ NULL یعنی همان ارز شرکت
    SELECT base_currency INTO v_base FROM core.company WHERE tenant_id = NEW.tenant_id AND id = NEW.company_id FOR SHARE;
    NEW.base_currency := COALESCE(NEW.base_currency, v_base);
    IF NEW.base_currency <> v_base THEN
      PERFORM ledger.raise_error('HK_LEDGER_FY_CURRENCY', 'fiscal year base currency must equal the company base currency');
    END IF;
    IF NEW.previous_year_id IS NULL THEN
      IF EXISTS (SELECT 1 FROM ledger.fiscal_year f WHERE f.tenant_id = NEW.tenant_id AND f.company_id = NEW.company_id) THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_CHAIN', 'only the first fiscal year of a company may have no previous year');
      END IF;
    ELSE
      SELECT * INTO prev FROM ledger.fiscal_year WHERE tenant_id = NEW.tenant_id AND id = NEW.previous_year_id;
      IF prev.end_date + 1 <> NEW.start_date THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_CHAIN', 'a fiscal year must start the day after its previous year ends');
      END IF;
      IF NEW.opening_state <> 'pending' THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_INSERT', 'opening of a non-first year comes from closing the previous year');
      END IF;
    END IF;
    RETURN NEW;
  END IF;

  -- UPDATE
  IF (NEW.tenant_id, NEW.id, NEW.company_id, NEW.start_date, NEW.end_date, NEW.base_currency, NEW.previous_year_id)
     IS DISTINCT FROM (OLD.tenant_id, OLD.id, OLD.company_id, OLD.start_date, OLD.end_date, OLD.base_currency, OLD.previous_year_id) THEN
    PERFORM ledger.raise_error('HK_LEDGER_FY_IMMUTABLE', 'dates, currency and chain of a fiscal year are immutable');
  END IF;
  -- قفل انحصاری ردیف تا ثبت‌های در جریان (که FOR KEY SHARE گرفته‌اند) تمام شوند. قفل خود UPDATE (FOR NO KEY UPDATE)
  -- با FOR KEY SHARE تعارض ندارد؛ پس هر گذار محدودکننده — وضعیت، بُرش و وضعیت افتتاحیه (RV-LEDGER-04: تکهٔ افتتاحیهٔ
  -- در جریان پیش از سنجش صفر بودن حساب واسط) — صریحاً FOR UPDATE می‌گیرد و سپس بررسی‌ها را با snapshot تازه اجرا می‌کند.
  IF NEW.status <> OLD.status OR NEW.finalized_through IS DISTINCT FROM OLD.finalized_through
     OR NEW.opening_state <> OLD.opening_state THEN
    PERFORM 1 FROM ledger.fiscal_year WHERE tenant_id = OLD.tenant_id AND id = OLD.id FOR UPDATE;
  END IF;
  IF NEW.books_registration_code IS DISTINCT FROM OLD.books_registration_code AND EXISTS (
       SELECT 1 FROM ledger.eledger_export e WHERE e.tenant_id = OLD.tenant_id AND e.fiscal_year_id = OLD.id
          AND e.submitted_at IS NOT NULL) THEN
    PERFORM ledger.raise_error('HK_LEDGER_BOOKS_CODE_LOCKED', 'the books registration code is fixed once an e-ledger export of the year is submitted');
  END IF;
  SELECT * INTO nxt FROM ledger.fiscal_year WHERE tenant_id = OLD.tenant_id AND previous_year_id = OLD.id;

  IF NEW.status <> OLD.status THEN
    IF (OLD.status, NEW.status) = ('open','closing') THEN
      IF EXISTS (SELECT 1 FROM ledger.fiscal_period p WHERE p.tenant_id = OLD.tenant_id AND p.fiscal_year_id = OLD.id
                    AND p.status NOT IN ('closed','locked')) THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_PERIODS_OPEN', 'all periods must be closed before year-end closing');
      END IF;
    ELSIF (OLD.status, NEW.status) = ('closing','open') THEN
      IF EXISTS (SELECT 1 FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id AND j.fiscal_year_id = OLD.id
                    AND j.entry_class = 'closing' AND j.status <> 'voided') THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_CLOSING_JOURNALS', 'void closing journals before reopening the year');
      END IF;
      IF nxt.id IS NOT NULL AND EXISTS (SELECT 1 FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id AND j.fiscal_year_id = nxt.id
                    AND j.journal_type = 'opening' AND j.status <> 'voided') THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_CLOSING_JOURNALS', 'void the opening journal of the next year before reopening');
      END IF;
    ELSIF (OLD.status, NEW.status) = ('closing','closed') THEN
      IF nxt.id IS NULL OR nxt.opening_state <> 'posted' THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_NO_OPENING', 'the next fiscal year must have its opening journal posted');
      END IF;
      NEW.closed_at := now(); NEW.closed_by := core.current_user_id();
    ELSIF (OLD.status, NEW.status) = ('closed','closing') THEN
      IF COALESCE(OLD.finalized_through, OLD.start_date - 1) >= OLD.end_date
         OR (nxt.id IS NOT NULL AND nxt.finalized_through IS NOT NULL) THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_FINALIZED', 'closing/opening journals are permanent; use prior-period adjustments');
      END IF;
    ELSIF (OLD.status, NEW.status) = ('closed','locked') THEN
      IF NEW.finalized_through IS DISTINCT FROM OLD.end_date OR EXISTS (
           SELECT 1 FROM ledger.fiscal_period p WHERE p.tenant_id = OLD.tenant_id AND p.fiscal_year_id = OLD.id AND p.status <> 'locked') THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_LOCK', 'locking a year requires full finalization and all periods locked');
      END IF;
      NEW.locked_at := now(); NEW.locked_by := core.current_user_id();
    ELSE
      PERFORM ledger.raise_error('HK_LEDGER_FY_TRANSITION', format('fiscal year transition %s -> %s is not allowed', OLD.status, NEW.status));
    END IF;
  END IF;

  IF NEW.opening_state <> OLD.opening_state THEN
    IF (OLD.opening_state, NEW.opening_state) = ('pending','posted') THEN
      IF NOT EXISTS (SELECT 1 FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id AND j.fiscal_year_id = OLD.id
                       AND j.entry_class = 'opening' AND j.status <> 'voided') THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_NO_OPENING', 'no opening journal exists');
      END IF;
      -- افتتاحیهٔ چندتکه (دفتر کل + زیردفترها) فقط وقتی کامل است که هر حساب تراز افتتاحیه صفر شده باشد: حساب نقش‌دار، و هر
      -- حسابی که سطری از کلید ledger.opening_balance_clearing گرفته است (نگاشت شاید میان دو تکه عوض شده باشد)
      IF EXISTS (SELECT 1 FROM ledger.journal_line l JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
                  WHERE l.tenant_id = OLD.tenant_id AND l.company_id = OLD.company_id AND l.fiscal_year_id = OLD.id
                    AND l.entry_class = 'opening'
                 GROUP BY l.account_id
                 HAVING bool_or(a.role = 'OPENING_BALANCE_CLEARING' OR l.posting_key = 'ledger.opening_balance_clearing')
                    AND sum(l.debit_base - l.credit_base) <> 0) THEN
        PERFORM ledger.raise_error('HK_LEDGER_OPENING_CLEARING', 'opening balance clearing account must net to zero');
      END IF;
    ELSIF (OLD.opening_state, NEW.opening_state) = ('pending','not_required') THEN
      IF OLD.previous_year_id IS NOT NULL THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_OPENING_STATE', 'only the first fiscal year may skip the opening journal');
      END IF;
    ELSIF (OLD.opening_state, NEW.opening_state) IN (('posted','pending'),('not_required','pending')) THEN
      IF OLD.finalized_through IS NOT NULL OR EXISTS (SELECT 1 FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id
             AND j.fiscal_year_id = OLD.id AND j.entry_class = 'opening' AND j.status <> 'voided') THEN
        PERFORM ledger.raise_error('HK_LEDGER_FY_OPENING_STATE', 'opening can be reset only before finalization and after voiding');
      END IF;
    ELSE
      PERFORM ledger.raise_error('HK_LEDGER_FY_OPENING_STATE', 'invalid opening_state transition');
    END IF;
  END IF;

  IF NEW.finalized_through IS DISTINCT FROM OLD.finalized_through THEN
    IF OLD.finalized_through IS NOT NULL AND (NEW.finalized_through IS NULL OR NEW.finalized_through < OLD.finalized_through) THEN
      PERFORM ledger.raise_error('HK_LEDGER_FINALIZE_BACKWARD', 'the finalization cut-off only moves forward');
    END IF;
    IF NEW.opening_state = 'pending' THEN
      PERFORM ledger.raise_error('HK_LEDGER_OPENING_PENDING', 'post (or waive) the opening journal before finalizing');
    END IF;
    IF EXISTS (SELECT 1 FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id AND j.company_id = OLD.company_id
                 AND j.fiscal_year_id = OLD.id AND j.status = 'temporary' AND j.journal_date <= NEW.finalized_through) THEN
      PERFORM ledger.raise_error('HK_LEDGER_FINALIZE_GAP', 'temporary journals remain on or before the cut-off date');
    END IF;
  END IF;

  IF NEW.last_permanent_no <> OLD.last_permanent_no OR NEW.chain_head_hash IS DISTINCT FROM OLD.chain_head_hash THEN
    SELECT j.permanent_no, j.chain_hash INTO v_max, v_head FROM ledger.journal j
     WHERE j.tenant_id = OLD.tenant_id AND j.company_id = OLD.company_id AND j.fiscal_year_id = OLD.id AND j.status = 'permanent'
     ORDER BY j.permanent_no DESC LIMIT 1;
    IF COALESCE(v_max, 0) <> NEW.last_permanent_no OR v_head IS DISTINCT FROM NEW.chain_head_hash THEN
      PERFORM ledger.raise_error('HK_LEDGER_CHAIN_HEAD', 'last_permanent_no/chain_head_hash must match the last permanent journal');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.fiscal_year;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.fiscal_year FOR EACH ROW EXECUTE FUNCTION ledger.fiscal_year_guard();

-- نگهبان ارز پایهٔ شرکت (C-L09، RV-IT-03): پس از نخستین سال مالی، core.company.base_currency فقط از مسیر رویهٔ حذف صفرها
-- (GUC تراکنشی hk.redenomination='on' در رجیستری R-GUC؛ UnitOfWork آن را فقط برای همان رویه می‌گذارد) تغییر می‌کند.
-- این نگهبان سال مالی را می‌خواند، پس طبق جهت DAG مال ledger است و روی جدول core در این فایل نصب می‌شود.
CREATE OR REPLACE FUNCTION ledger.company_base_currency_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.base_currency IS DISTINCT FROM OLD.base_currency THEN
    PERFORM ledger.assert_tenant_context(OLD.tenant_id);   -- بدون زمینهٔ مستأجر RLS سال‌ها را پنهان می‌کرد (fail-closed)
    IF COALESCE(current_setting('hk.redenomination', true), '') <> 'on' AND EXISTS (
         SELECT 1 FROM ledger.fiscal_year f WHERE f.tenant_id = OLD.tenant_id AND f.company_id = OLD.id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_BASE_CURRENCY_LOCKED',
        'the base currency of a company with fiscal years changes only through the redenomination procedure');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_ledger_base_currency_guard ON core.company;
CREATE TRIGGER trg_ledger_base_currency_guard BEFORE UPDATE OF base_currency ON core.company
  FOR EACH ROW EXECUTE FUNCTION ledger.company_base_currency_guard();

-- پوشش کامل سال با دوره‌ها (در پایان تراکنش ساخت سال)
CREATE OR REPLACE FUNCTION ledger.assert_period_partition(p_tenant uuid, p_fiscal_year_id uuid) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE s record; fy ledger.fiscal_year;
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year WHERE tenant_id = p_tenant AND id = p_fiscal_year_id;
  IF NOT FOUND THEN
    RETURN;   -- سال در همان تراکنش حذف شده (فقط مسیر پاک‌سازی مالک)؛ FK دوره‌های باقی‌مانده را می‌سنجد
  END IF;
  SELECT count(*) AS n, min(p.start_date) AS mn, max(p.end_date) AS mx, COALESCE(sum(p.end_date - p.start_date + 1), 0) AS days,
         bool_and(p.period_no = p.rn) AS ordered
    INTO s
    FROM (SELECT fp.*, row_number() OVER (ORDER BY fp.start_date) AS rn
            FROM ledger.fiscal_period fp WHERE fp.tenant_id = p_tenant AND fp.fiscal_year_id = p_fiscal_year_id) p;
  IF s.n = 0 OR s.mn <> fy.start_date OR s.mx <> fy.end_date OR s.days <> (fy.end_date - fy.start_date + 1) OR NOT s.ordered THEN
    PERFORM ledger.raise_error('HK_LEDGER_PERIOD_COVERAGE',
      'periods must partition the fiscal year exactly and be numbered 1..n in date order');
  END IF;
END $$;

CREATE OR REPLACE FUNCTION ledger.fiscal_year_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  PERFORM ledger.assert_period_partition(NEW.tenant_id, NEW.id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_verify ON ledger.fiscal_year;
CREATE CONSTRAINT TRIGGER trg_verify AFTER INSERT ON ledger.fiscal_year
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.fiscal_year_verify();

-- هر درج یا حذف دوره، حتی پس از ساخت سال و حتی با نقش مالک، افراز سال را دوباره می‌سنجد (RV-LEDGER-19).
-- hk_app حق DELETE روی دوره و سال ندارد؛ این تریگر لایهٔ دوم است.
CREATE OR REPLACE FUNCTION ledger.fiscal_period_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r ledger.fiscal_period;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  PERFORM ledger.assert_tenant_context(r.tenant_id);
  PERFORM ledger.assert_period_partition(r.tenant_id, r.fiscal_year_id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_verify ON ledger.fiscal_period;
CREATE CONSTRAINT TRIGGER trg_verify AFTER INSERT OR DELETE ON ledger.fiscal_period
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.fiscal_period_verify();

-- ---------- دوره ----------
CREATE OR REPLACE FUNCTION ledger.fiscal_period_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE fy ledger.fiscal_year; v_rank_old int; v_rank_new int;
BEGIN
  -- FOR KEY SHARE: گذار سال (بستن، بُرش) ردیف سال را FOR UPDATE می‌گیرد؛ بازگشایی دوره و شروع بستن سال یکی‌یکی انجام می‌شوند
  SELECT * INTO fy FROM ledger.fiscal_year WHERE tenant_id = NEW.tenant_id AND id = NEW.fiscal_year_id FOR KEY SHARE;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'open' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_INSERT', 'a new period starts open');
    END IF;
    IF NEW.start_date < fy.start_date OR NEW.end_date > fy.end_date OR fy.status <> 'open' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_RANGE', 'period must lie inside an open fiscal year');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.tenant_id, NEW.id, NEW.company_id, NEW.fiscal_year_id, NEW.period_no, NEW.start_date, NEW.end_date)
     IS DISTINCT FROM (OLD.tenant_id, OLD.id, OLD.company_id, OLD.fiscal_year_id, OLD.period_no, OLD.start_date, OLD.end_date) THEN
    PERFORM ledger.raise_error('HK_LEDGER_PERIOD_IMMUTABLE', 'period identity and dates are immutable');
  END IF;
  IF NEW.status = OLD.status THEN
    RETURN NEW;
  END IF;
  v_rank_old := array_position(ARRAY['open','soft_closed','closed','locked'], OLD.status);
  v_rank_new := array_position(ARRAY['open','soft_closed','closed','locked'], NEW.status);
  IF v_rank_new > v_rank_old THEN
    -- محدودتر شدن: صبر برای ثبت‌های در جریان (FOR KEY SHARE) پیش از تغییر
    PERFORM 1 FROM ledger.fiscal_period WHERE tenant_id = OLD.tenant_id AND id = OLD.id FOR UPDATE;
  END IF;

  IF (OLD.status, NEW.status) IN (('open','soft_closed'), ('soft_closed','open')) THEN
    IF NEW.status = 'open' AND fy.status <> 'open' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_TRANSITION', 'cannot reopen a period of a year that is not open');
    END IF;
  ELSIF NEW.status = 'closed' AND OLD.status IN ('open','soft_closed') THEN
    IF EXISTS (SELECT 1 FROM ledger.fiscal_period p WHERE p.tenant_id = OLD.tenant_id AND p.fiscal_year_id = OLD.fiscal_year_id
                 AND p.period_no < OLD.period_no AND p.status NOT IN ('closed','locked')) THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_SEQUENCE', 'earlier periods must be closed first');
    END IF;
  ELSIF OLD.status = 'closed' AND NEW.status IN ('open','soft_closed') THEN
    IF fy.status <> 'open' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_TRANSITION', 'cannot reopen a period of a year that is not open');
    END IF;
    IF COALESCE(fy.finalized_through, fy.start_date - 1) >= OLD.end_date THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_FINALIZED', 'all dates of this period are finalized; reopening is pointless');
    END IF;
    IF NEW.status_reason IS NULL OR char_length(btrim(NEW.status_reason)) < 5 THEN
      PERFORM ledger.raise_error('HK_LEDGER_REASON_REQUIRED', 'reopening a closed period requires a reason');
    END IF;
  ELSIF (OLD.status, NEW.status) = ('closed','locked') THEN
    IF COALESCE(fy.finalized_through, fy.start_date - 1) < OLD.end_date THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_NOT_FINALIZED', 'lock requires all journals of the period to be permanent');
    END IF;
  ELSIF (OLD.status, NEW.status) = ('locked','closed') THEN
    IF fy.status = 'locked' THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_TRANSITION', 'periods of a locked fiscal year cannot be unlocked');
    END IF;
    IF NEW.status_approval_ref IS NULL OR NEW.status_reason IS NULL OR char_length(btrim(NEW.status_reason)) < 5 THEN
      PERFORM ledger.raise_error('HK_LEDGER_UNLOCK_APPROVAL', 'unlocking a period requires an approval reference and a reason');
    END IF;
    -- تأیید باید واقعاً «تأییدشده» و برای همین دوره و شرکت باشد (RV-LEDGER-20). core.approval_request با 10_core می‌آید
    -- (R-ORDER)؛ بررسی هنگام اجرا شرطی است تا فایل روی 00 تنها هم اعمال شود.
    IF to_regclass('core.approval_request') IS NOT NULL THEN
      IF NOT EXISTS (SELECT 1 FROM core.approval_request ar
                      WHERE ar.tenant_id = NEW.tenant_id AND ar.id = NEW.status_approval_ref AND ar.status = 'approved'
                        AND ar.subject_type = 'ledger.fiscal_period' AND ar.subject_id = NEW.id
                        AND ar.company_id = NEW.company_id) THEN
        PERFORM ledger.raise_error('HK_LEDGER_UNLOCK_APPROVAL',
          'the approval reference must be an approved request for this period (subject ledger.fiscal_period) of this company');
      END IF;
    END IF;
  ELSE
    PERFORM ledger.raise_error('HK_LEDGER_PERIOD_TRANSITION', format('period transition %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  NEW.status_changed_at := now();
  NEW.status_changed_by := core.current_user_id();
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.fiscal_period;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.fiscal_period FOR EACH ROW EXECUTE FUNCTION ledger.fiscal_period_guard();

-- تاریخچهٔ فقط‌افزودنی را فقط همین تریگر می‌نویسد (RV-LEDGER-24): hk_app حق INSERT روی period_status_event ندارد و
-- تابع با نقش hk_ledger_definer (NOLOGIN، NOBYPASSRLS) و مقایسهٔ صریح مستأجر اجرا می‌شود (D-L24).
CREATE OR REPLACE FUNCTION ledger.fiscal_period_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF NEW.tenant_id IS DISTINCT FROM core.current_tenant_id() THEN
    RAISE EXCEPTION 'HK_LEDGER_TENANT_CONTEXT: period status change outside the current tenant context' USING ERRCODE = 'P0001';
  END IF;
  INSERT INTO ledger.period_status_event (tenant_id, period_id, from_status, to_status, reason, approval_ref, actor_user_id)
  VALUES (NEW.tenant_id, NEW.id, OLD.status, NEW.status, NEW.status_reason, NEW.status_approval_ref, core.current_user_id());
  RETURN NULL;
END $$;
ALTER FUNCTION ledger.fiscal_period_history() OWNER TO hk_ledger_definer;
COMMENT ON FUNCTION ledger.fiscal_period_history() IS
  'HK_DEFINER_REVIEWED: 2026-11-18 section 03 (RV-LEDGER-24); appends the period transition of the current tenant only (explicit check + RLS); fixed search_path; no dynamic SQL';
DROP TRIGGER IF EXISTS trg_history ON ledger.fiscal_period;
CREATE TRIGGER trg_history AFTER UPDATE OF status ON ledger.fiscal_period
  FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status) EXECUTE FUNCTION ledger.fiscal_period_history();

-- قفل ماژولی گذار محدودکننده است (RV-LEDGER-01، D-L09): درج قفل ردیف دوره را FOR UPDATE می‌گیرد، پس منتظر ثبت‌های در جریان
-- همان دوره (FOR KEY SHARE در journal_before_insert) می‌ماند و ثبت‌های بعدی قفل را می‌بینند. قرارداد خواننده (مثلاً تهیهٔ
-- اظهارنامه): اول قفل، بعد خواندن ارقام در همان تراکنش. گشودن قفل (DELETE) محدودکننده نیست.
CREATE OR REPLACE FUNCTION ledger.period_module_lock_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM ledger.fiscal_period WHERE tenant_id = NEW.tenant_id AND id = NEW.period_id FOR UPDATE;
  IF NOT FOUND THEN
    PERFORM ledger.raise_error('HK_LEDGER_NO_PERIOD', 'module lock refers to an unknown period');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.period_module_lock;
CREATE TRIGGER trg_guard BEFORE INSERT ON ledger.period_module_lock FOR EACH ROW EXECUTE FUNCTION ledger.period_module_lock_guard();

-- =====================================================================
-- ۱۴. تریگرهای سند و سطر
-- =====================================================================
-- شکل متعارف سند دائم برای زنجیرهٔ hash (بدون زمان و کاربر تا بازپخش قطعی باشد)
CREATE OR REPLACE FUNCTION ledger.journal_canonical(j ledger.journal) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT concat_ws('|', 'v1', j.company_id, j.fiscal_year_id, j.id, j.permanent_no, j.journal_date, j.journal_type,
                   j.entry_class, j.reference_no, j.source_module, COALESCE(j.source_doc_type, '-'),
                   COALESCE(j.source_doc_id::text, '-'), j.source_event, j.base_currency, j.line_count,
                   j.total_debit_base, j.memo_debit_base,
                   COALESCE(j.reversal_of_journal_id::text, '-'), char_length(j.description) || ':' || j.description)
         || E'\n' ||
         COALESCE((SELECT string_agg(concat_ws(',', l.line_no, l.account_id, COALESCE(l.branch_id::text, '-'),
                                               COALESCE(l.dim1_id::text, '-'), COALESCE(l.dim2_id::text, '-'),
                                               COALESCE(l.dim3_id::text, '-'), COALESCE(l.dim4_id::text, '-'),
                                               COALESCE(l.dim5_id::text, '-'), COALESCE(l.dim6_id::text, '-'),
                                               l.currency, l.exchange_rate, l.debit_txn, l.credit_txn, l.debit_base,
                                               l.credit_base, l.line_kind, COALESCE(l.quantity::text, '-'),
                                               char_length(COALESCE(l.description, '')) || ':' || COALESCE(l.description, '')),
                                     E'\n' ORDER BY l.line_no)
                     FROM ledger.journal_line l WHERE l.tenant_id = j.tenant_id AND l.journal_id = j.id), '')
$$;

CREATE OR REPLACE FUNCTION ledger.chain_genesis(p_company_id uuid, p_fiscal_year_id uuid) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT sha256(convert_to('hk-ledger-chain-v1:' || p_company_id::text || ':' || p_fiscal_year_id::text, 'UTF8'))
$$;

CREATE OR REPLACE FUNCTION ledger.journal_before_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t ledger.journal_type; fy ledger.fiscal_year; prev_fy ledger.fiscal_year; p ledger.fiscal_period; o ledger.journal;
BEGIN
  SELECT * INTO t FROM ledger.journal_type WHERE code = NEW.journal_type;
  IF NOT FOUND THEN
    PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_TYPE', format('unknown journal type %s', NEW.journal_type));
  END IF;
  IF NEW.permanent_no IS NOT NULL OR NEW.daily_no IS NOT NULL OR NEW.chain_hash IS NOT NULL OR NEW.chain_prev_hash IS NOT NULL
     OR NEW.finalized_at IS NOT NULL OR NEW.reviewed_at IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_INSERT', 'permanent/review fields are set only by later transitions');
  END IF;

  -- سال مالی: قفل اشتراکی تا نهایی‌سازی/تغییر وضعیت هم‌زمان منتظر بماند (و ما مقدار تازه را بخوانیم)
  IF NEW.fiscal_year_id IS NULL THEN
    SELECT f.id INTO NEW.fiscal_year_id FROM ledger.fiscal_year f
     WHERE f.tenant_id = NEW.tenant_id AND f.company_id = NEW.company_id AND NEW.journal_date BETWEEN f.start_date AND f.end_date;
  END IF;
  SELECT * INTO fy FROM ledger.fiscal_year f
   WHERE f.tenant_id = NEW.tenant_id AND f.id = NEW.fiscal_year_id AND f.company_id = NEW.company_id FOR KEY SHARE;
  IF NOT FOUND OR NEW.journal_date NOT BETWEEN fy.start_date AND fy.end_date THEN
    PERFORM ledger.raise_error('HK_LEDGER_NO_FISCAL_YEAR', format('no fiscal year of this company contains %s', NEW.journal_date));
  END IF;
  SELECT * INTO p FROM ledger.fiscal_period fp
   WHERE fp.tenant_id = NEW.tenant_id AND fp.fiscal_year_id = fy.id AND NEW.journal_date BETWEEN fp.start_date AND fp.end_date
   FOR KEY SHARE;
  IF NOT FOUND OR (NEW.period_id IS NOT NULL AND NEW.period_id <> p.id) THEN
    PERFORM ledger.raise_error('HK_LEDGER_NO_PERIOD', format('journal date %s is not inside the given period', NEW.journal_date));
  END IF;
  NEW.period_id := p.id;
  IF NEW.base_currency IS DISTINCT FROM fy.base_currency THEN
    PERFORM ledger.raise_error('HK_LEDGER_BASE_CURRENCY', 'journal base currency must equal the fiscal year base currency');
  END IF;

  -- کلاس سند (ابطال کلاس سند اصلی را می‌گیرد)
  IF NEW.journal_type = 'void' THEN
    SELECT * INTO o FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.void_of_journal_id FOR UPDATE;
    IF NOT FOUND OR o.status <> 'temporary' THEN
      PERFORM ledger.raise_error('HK_LEDGER_VOID_NOT_TEMPORARY', 'only a temporary journal can be voided');
    END IF;
    IF o.journal_date <> NEW.journal_date OR o.company_id <> NEW.company_id OR NEW.status <> 'voided'
       OR o.source_module <> NEW.source_module THEN
      PERFORM ledger.raise_error('HK_LEDGER_VOID_PAIR', 'a void journal mirrors its original on the same date and source');
    END IF;
    NEW.entry_class := o.entry_class; NEW.class_rank := o.class_rank;
  ELSE
    IF NEW.status <> 'temporary' THEN
      PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_INSERT', 'a journal is inserted as temporary');
    END IF;
    NEW.entry_class := t.entry_class; NEW.class_rank := t.class_rank;
  END IF;

  IF NEW.reversal_of_journal_id IS NOT NULL THEN
    -- FOR SHARE با قفل ابطال (FOR UPDATE / UPDATE وضعیت) تعارض دارد: برگشت منتظر ابطال در جریان می‌ماند و وضعیت تازه را
    -- می‌خواند، و ابطالِ بعدی برگشت فعال را می‌بیند (RV-LEDGER-03؛ هر مسیر درج، نه فقط ledger.reverse_journal)
    SELECT * INTO o FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.reversal_of_journal_id FOR SHARE;
    IF NOT FOUND OR o.status NOT IN ('temporary','permanent') OR o.entry_class <> 'regular' THEN
      PERFORM ledger.raise_error('HK_LEDGER_REVERSAL_TARGET', 'only a temporary or permanent regular journal can be reversed');
    END IF;
    -- برگشتِ برگشت سند اصلی را زنده می‌کرد ولی «یک برگشت فعال» آن هنوز پر می‌ماند و برگشت بعدی‌اش بی‌اثر می‌شد؛ سند برگشت
    -- فقط باطل می‌شود و سند اصلی از نو قابل برگشت است
    IF o.reversal_of_journal_id IS NOT NULL THEN
      PERFORM ledger.raise_error('HK_LEDGER_REVERSAL_CHAIN', 'a reversal is voided, not reversed');
    END IF;
    IF NEW.journal_date < o.journal_date OR o.source_module <> NEW.source_module THEN
      PERFORM ledger.raise_error('HK_LEDGER_REVERSAL_DATE', 'a reversal is dated on/after its original and keeps its source module');
    END IF;
    IF (NEW.journal_type = 'fx_revaluation_reversal') <> (o.journal_type = 'fx_revaluation') THEN
      PERFORM ledger.raise_error('HK_LEDGER_REVERSAL_TYPE', 'fx revaluations are reversed with fx_revaluation_reversal only');
    END IF;
  END IF;

  -- مبدأ سند
  IF t.origin = 'manual' AND NEW.source_module <> 'ledger' THEN
    PERFORM ledger.raise_error('HK_LEDGER_SOURCE_MODULE', 'manual journal types belong to the ledger module');
  ELSIF t.origin = 'module' AND NEW.source_module = 'ledger' THEN
    PERFORM ledger.raise_error('HK_LEDGER_SOURCE_MODULE', 'module journals must name their source module');
  ELSIF t.origin = 'system' AND NEW.source_module <> 'ledger' THEN
    PERFORM ledger.raise_error('HK_LEDGER_SOURCE_MODULE', 'system journal types are created by the ledger');
  END IF;   -- origin = 'import': هر ماژول مالک داده (ledger، migration، treasury، inventory، ...) با واحد مبلغ صریح
  IF t.requires_input_unit AND NEW.input_amount_unit IS NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_INPUT_UNIT', 'imported amounts must declare their unit (IRR/IRT/IRR_NEW)');
  END IF;
  -- idempotency ساختاری (INV-LED-26، RV-LEDGER-17): سند ماژولی و ورودی بدون مرجع مبدأ از journal_source_uq بیرون می‌ماند
  IF t.origin IN ('module','import') AND NEW.source_doc_id IS NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_SOURCE_REQUIRED',
      format('%s journals must carry their source reference (source_doc_type, source_doc_id)', NEW.journal_type));
  END IF;
  -- پیوند شمارهٔ عطف (INV-LED-40، RV-LEDGER-21، RV-IT2-13): اگر شمارهٔ این سند در همین تراکنش با core.number_next
  -- (doc_type='ledger.journal'، doc_id=شناسهٔ سند) صادر شده و فراخوان پیوند را نداده، پیوند پر می‌شود؛ درستی پیوند و
  -- اجباری بودن آن را journal_verify در commit می‌سنجد.
  -- جست‌وجو از سری ledger.journal همین شرکت و ایندکس یکتای number_issued_one_per_doc (tenant_id, series_id, doc_id)؛
  -- نه اسکن number_issued همهٔ اسناد مستأجر
  IF NEW.number_issued_id IS NULL AND to_regclass('core.number_issued') IS NOT NULL THEN
    SELECT n.id INTO NEW.number_issued_id
      FROM core.number_series s
      JOIN core.number_issued n ON n.tenant_id = s.tenant_id AND n.series_id = s.id AND n.doc_id = NEW.id AND n.status = 'used'
     WHERE s.tenant_id = NEW.tenant_id AND s.company_id = NEW.company_id AND s.doc_type = 'ledger.journal'
     ORDER BY n.issued_at DESC LIMIT 1;
  END IF;

  -- بُرش نهایی‌سازی
  IF fy.finalized_through IS NOT NULL AND NEW.journal_date <= fy.finalized_through THEN
    PERFORM ledger.raise_error('HK_LEDGER_FINALIZED_DATE', format('dates up to %s are finalized (permanent)', fy.finalized_through));
  END IF;

  -- وضعیت سال و دوره بر اساس کلاس
  IF NEW.entry_class = 'closing' THEN
    IF fy.status <> 'closing' OR NEW.journal_date <> fy.end_date OR p.status = 'locked' THEN
      PERFORM ledger.raise_error('HK_LEDGER_CLOSING_STATE', 'closing journals are posted on the last day while the year is closing');
    END IF;
  ELSIF NEW.entry_class = 'opening' THEN
    IF fy.status <> 'open' OR NEW.journal_date <> fy.start_date OR p.status = 'locked' THEN
      PERFORM ledger.raise_error('HK_LEDGER_OPENING_STATE', 'opening journals are posted on the first day of an open year');
    END IF;
    IF NEW.journal_type = 'opening' THEN
      SELECT * INTO prev_fy FROM ledger.fiscal_year WHERE tenant_id = NEW.tenant_id AND id = fy.previous_year_id;
      IF NOT FOUND OR prev_fy.status <> 'closing' THEN
        PERFORM ledger.raise_error('HK_LEDGER_OPENING_STATE', 'a year-close opening journal requires the previous year to be closing');
      END IF;
    ELSIF NEW.journal_type = 'opening_import' AND (fy.previous_year_id IS NOT NULL OR fy.opening_state <> 'pending') THEN
      PERFORM ledger.raise_error('HK_LEDGER_OPENING_STATE', 'opening balances can be imported only into a first year still pending');
    END IF;
  ELSE
    IF fy.status <> 'open' THEN
      PERFORM ledger.raise_error('HK_LEDGER_YEAR_NOT_OPEN', format('fiscal year %s is %s', fy.code, fy.status));
    END IF;
    IF p.status IN ('closed','locked') THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_CLOSED', format('period %s is %s', p.name, p.status));
    END IF;
    IF p.status = 'soft_closed' AND NOT NEW.soft_close_override THEN
      PERFORM ledger.raise_error('HK_LEDGER_PERIOD_SOFT_CLOSED', format('period %s is soft-closed', p.name));
    END IF;
  END IF;
  IF NEW.entry_class <> 'closing' AND EXISTS (SELECT 1 FROM ledger.period_module_lock m
       WHERE m.tenant_id = NEW.tenant_id AND m.period_id = p.id AND m.module = NEW.source_module) THEN
    PERFORM ledger.raise_error('HK_LEDGER_MODULE_LOCKED', format('period %s is locked for module %s', p.name, NEW.source_module));
  END IF;

  NEW.posted_at := now();
  NEW.posted_by := COALESCE(NEW.posted_by, core.current_user_id());
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_before_insert ON ledger.journal;
CREATE TRIGGER trg_before_insert BEFORE INSERT ON ledger.journal FOR EACH ROW EXECUTE FUNCTION ledger.journal_before_insert();

CREATE OR REPLACE FUNCTION ledger.journal_before_update() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_mutable constant text[] := ARRAY['status','permanent_no','daily_no','finalized_at','finalized_by','chain_prev_hash',
                                     'chain_hash','reviewed_at','reviewed_by','void_reason','updated_at','row_version'];
  prev ledger.journal; fy ledger.fiscal_year; v_review boolean;
BEGIN
  IF (to_jsonb(NEW) - v_mutable) IS DISTINCT FROM (to_jsonb(OLD) - v_mutable) THEN
    PERFORM ledger.raise_error('HK_IMMUTABLE', 'posted journal content is immutable; use a reversal or adjustment');
  END IF;
  IF OLD.status <> 'temporary' THEN
    PERFORM ledger.raise_error('HK_IMMUTABLE', format('a %s journal cannot change', OLD.status));
  END IF;

  IF NEW.status = 'temporary' THEN
    IF NEW.permanent_no IS NOT NULL OR NEW.void_reason IS NOT NULL
       OR (OLD.reviewed_at IS NOT NULL AND (NEW.reviewed_at, NEW.reviewed_by) IS DISTINCT FROM (OLD.reviewed_at, OLD.reviewed_by)) THEN
      PERFORM ledger.raise_error('HK_LEDGER_BAD_TRANSITION', 'a temporary journal may only be marked reviewed once');
    END IF;
    RETURN NEW;
  ELSIF NEW.status = 'voided' THEN
    IF NOT EXISTS (SELECT 1 FROM ledger.journal v WHERE v.tenant_id = OLD.tenant_id AND v.void_of_journal_id = OLD.id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_VOID_PAIR', 'insert the mirroring void journal before voiding');
    END IF;
    IF NEW.void_reason IS NULL OR char_length(btrim(NEW.void_reason)) < 3 OR NEW.permanent_no IS NOT NULL THEN
      PERFORM ledger.raise_error('HK_LEDGER_REASON_REQUIRED', 'voiding requires a reason');
    END IF;
    IF EXISTS (SELECT 1 FROM ledger.journal r WHERE r.tenant_id = OLD.tenant_id AND r.reversal_of_journal_id = OLD.id
                 AND r.status <> 'voided') THEN
      PERFORM ledger.raise_error('HK_LEDGER_VOID_HAS_REVERSAL', 'void the reversal of this journal first');
    END IF;
    RETURN NEW;
  ELSIF NEW.status = 'permanent' THEN
    SELECT * INTO fy FROM ledger.fiscal_year WHERE tenant_id = OLD.tenant_id AND id = OLD.fiscal_year_id;
    IF fy.opening_state = 'pending' THEN
      PERFORM ledger.raise_error('HK_LEDGER_OPENING_PENDING', 'post (or waive) the opening journal before finalizing');
    END IF;
    SELECT c.require_review_before_finalize INTO v_review FROM ledger.company_config c
     WHERE c.tenant_id = OLD.tenant_id AND c.company_id = OLD.company_id;
    IF COALESCE(v_review, false) AND OLD.reviewed_at IS NULL THEN
      PERFORM ledger.raise_error('HK_LEDGER_NOT_REVIEWED', 'journal must be reviewed before it becomes permanent');
    END IF;
    IF NEW.permanent_no IS NULL OR NEW.finalized_at IS NULL THEN
      PERFORM ledger.raise_error('HK_LEDGER_BAD_TRANSITION', 'permanent number and finalization time are required');
    END IF;
    IF NEW.permanent_no = 1 THEN
      IF NEW.chain_prev_hash IS DISTINCT FROM ledger.chain_genesis(OLD.company_id, OLD.fiscal_year_id) OR NEW.daily_no <> 1 THEN
        PERFORM ledger.raise_error('HK_LEDGER_CHAIN_LINK', 'first permanent journal must link to the genesis hash');
      END IF;
    ELSE
      -- «آخرین شمارهٔ کوچک‌تر» و نه «شماره = n−1»: ترتیبش همان ایندکس یکتای شمارهٔ دائم است؛ با تساوی، برنامه‌ریز در جدول
      -- بی آمار (پایگاه تازه بازیابی‌شده) ایندکس تاریخ را برمی‌داشت و قطعی کردن انبوه O(n²) می‌شد
      SELECT * INTO prev FROM ledger.journal j WHERE j.tenant_id = OLD.tenant_id AND j.company_id = OLD.company_id
         AND j.fiscal_year_id = OLD.fiscal_year_id AND j.permanent_no < NEW.permanent_no
       ORDER BY j.permanent_no DESC LIMIT 1;
      IF NOT FOUND OR prev.permanent_no <> NEW.permanent_no - 1 THEN
        PERFORM ledger.raise_error('HK_LEDGER_PERMANENT_GAP', format('permanent number %s skips %s', NEW.permanent_no, NEW.permanent_no - 1));
      END IF;
      IF (OLD.journal_date, OLD.class_rank) < (prev.journal_date, prev.class_rank) THEN
        PERFORM ledger.raise_error('HK_LEDGER_PERMANENT_ORDER', 'permanent numbers must follow date order');
      END IF;
      IF NEW.chain_prev_hash IS DISTINCT FROM prev.chain_hash THEN
        PERFORM ledger.raise_error('HK_LEDGER_CHAIN_LINK', 'chain_prev_hash must equal the previous permanent journal hash');
      END IF;
      IF NEW.daily_no <> (CASE WHEN prev.journal_date = OLD.journal_date THEN prev.daily_no + 1 ELSE 1 END) THEN
        PERFORM ledger.raise_error('HK_LEDGER_DAILY_NO', 'daily number must continue within the day');
      END IF;
    END IF;
    -- «موقت‌های زودتر پیش‌تر دائم می‌شوند» بررسی جداگانهٔ سطری ندارد (RV-LEDGER-07: هر بررسی سطری روی ایندکس اسناد موقت
    -- در قطعی کردن انبوه O(n²) بود). این ناوردا از سه بررسی دیگر نتیجه می‌شود: (۱) دائم ⇔ تاریخ ≤ بُرش
    -- (journal_permanent_verify، deferred)؛ (۲) جلو رفتن بُرش با موقتِ ≤ بُرش ممکن نیست (HK_LEDGER_FINALIZE_GAP)؛
    -- (۳) شمارهٔ دائم n پس از n−1 به ترتیب تاریخ (HK_LEDGER_PERMANENT_ORDER). پس موقتِ زودتر یا پیش‌تر دائم می‌شود یا تراکنش
    -- commit نمی‌شود (آزمون T10 «earlier temporary journals block a later permanent»).
    IF NEW.chain_hash IS DISTINCT FROM sha256(NEW.chain_prev_hash || convert_to(ledger.journal_canonical(NEW), 'UTF8')) THEN
      PERFORM ledger.raise_error('HK_LEDGER_CHAIN_CONTENT', 'chain_hash does not match the canonical content');
    END IF;
    RETURN NEW;
  END IF;
  PERFORM ledger.raise_error('HK_LEDGER_BAD_TRANSITION', format('journal transition %s -> %s is not allowed', OLD.status, NEW.status));
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_before_update ON ledger.journal;
CREATE TRIGGER trg_before_update BEFORE UPDATE ON ledger.journal FOR EACH ROW EXECUTE FUNCTION ledger.journal_before_update();
-- در پایان تراکنش: هر سند دائم داخل بُرش نهایی‌سازی است (دائم ⇔ تاریخ ≤ finalized_through و باطل‌نشده)
CREATE OR REPLACE FUNCTION ledger.journal_permanent_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_cut date;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  SELECT finalized_through INTO v_cut FROM ledger.fiscal_year WHERE tenant_id = NEW.tenant_id AND id = NEW.fiscal_year_id;
  IF v_cut IS NULL OR NEW.journal_date > v_cut THEN
    PERFORM ledger.raise_error('HK_LEDGER_PERMANENT_CUTOFF', 'a journal becomes permanent only together with the finalization cut-off');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_permanent_verify ON ledger.journal;
CREATE CONSTRAINT TRIGGER trg_permanent_verify AFTER UPDATE OF status ON ledger.journal
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.status = 'permanent') EXECUTE FUNCTION ledger.journal_permanent_verify();
DROP TRIGGER IF EXISTS trg_nodelete ON ledger.journal;
CREATE TRIGGER trg_nodelete BEFORE DELETE ON ledger.journal FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
DROP TRIGGER IF EXISTS trg_touch ON ledger.journal;
CREATE TRIGGER trg_touch BEFORE UPDATE ON ledger.journal FOR EACH ROW EXECUTE FUNCTION core.touch_row();

-- پیوند شمارهٔ عطف با موتور شماره‌گذاری core (فقط وقتی 10_core اعمال شده صدا زده می‌شود؛ ارجاع به core.* هنگام اجرا حل می‌شود)
CREATE OR REPLACE FUNCTION ledger.verify_number_link(p_tenant uuid, p_journal_id uuid, p_company_id uuid, p_fiscal_year_id uuid,
                                                     p_reference_no bigint, p_number_issued_id uuid) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_number_issued_id IS NULL THEN
    IF EXISTS (SELECT 1 FROM core.number_series s WHERE s.tenant_id = p_tenant AND s.company_id = p_company_id
                  AND s.doc_type = 'ledger.journal' AND s.is_active) THEN
      PERFORM ledger.raise_error('HK_LEDGER_NUMBER_LINK',
        format('reference number %s must be issued by core.number_next (series ledger.journal) and linked', p_reference_no));
    END IF;
    RETURN;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.number_issued n JOIN core.number_series s ON s.tenant_id = n.tenant_id AND s.id = n.series_id
                  WHERE n.tenant_id = p_tenant AND n.id = p_number_issued_id AND n.status = 'used'
                    AND n.doc_type = 'ledger.journal' AND n.doc_id = p_journal_id AND n.value = p_reference_no
                    AND n.period_key = 'fy:' || p_fiscal_year_id::text
                    AND s.company_id = p_company_id AND s.doc_type = 'ledger.journal') THEN
    PERFORM ledger.raise_error('HK_LEDGER_NUMBER_LINK',
      format('number %s was not issued as reference %s of this journal (ledger.journal, fy:%s)', p_number_issued_id, p_reference_no, p_fiscal_year_id));
  END IF;
END $$;

-- در پایان تراکنش: تعداد سطرها، تراز پایه، تراز انتظامی، آینه بودن ابطال/برگشت، و پیوند شمارهٔ عطف
CREATE OR REPLACE FUNCTION ledger.journal_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE s record; o ledger.journal; v_bad integer;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  SELECT count(*) AS n, COALESCE(sum(l.debit_base), 0) AS dr, COALESCE(sum(l.credit_base), 0) AS cr,
         COALESCE(sum(l.debit_base) FILTER (WHERE l.is_memo), 0) AS mdr,
         COALESCE(sum(l.credit_base) FILTER (WHERE l.is_memo), 0) AS mcr
    INTO s FROM ledger.journal_line l WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.id;
  IF s.n <> NEW.line_count THEN
    PERFORM ledger.raise_error('HK_LEDGER_LINE_COUNT', format('journal %s declares %s lines but has %s', NEW.reference_text, NEW.line_count, s.n));
  END IF;
  IF s.dr <> s.cr OR s.dr <> NEW.total_debit_base OR s.cr <> NEW.total_credit_base THEN
    PERFORM ledger.raise_error('HK_UNBALANCED', format('journal %s: debit %s, credit %s, declared %s', NEW.reference_text, s.dr, s.cr, NEW.total_debit_base));
  END IF;
  IF s.mdr <> s.mcr OR s.mdr <> NEW.memo_debit_base OR s.mcr <> NEW.memo_credit_base THEN
    PERFORM ledger.raise_error('HK_LEDGER_MEMO_UNBALANCED', format('journal %s: memo debit %s, memo credit %s', NEW.reference_text, s.mdr, s.mcr));
  END IF;
  IF NEW.void_of_journal_id IS NOT NULL OR NEW.reversal_of_journal_id IS NOT NULL THEN
    SELECT * INTO o FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = COALESCE(NEW.void_of_journal_id, NEW.reversal_of_journal_id);
    IF NEW.void_of_journal_id IS NOT NULL AND o.status <> 'voided' THEN
      PERFORM ledger.raise_error('HK_LEDGER_VOID_PAIR', 'the original of a void journal must be voided in the same transaction');
    END IF;
    SELECT count(*) INTO v_bad
      FROM (SELECT * FROM ledger.journal_line WHERE tenant_id = NEW.tenant_id AND journal_id = NEW.id) x
      FULL JOIN (SELECT * FROM ledger.journal_line WHERE tenant_id = NEW.tenant_id AND journal_id = o.id) y USING (line_no)
     WHERE x.id IS NULL OR y.id IS NULL
        OR x.account_id <> y.account_id OR x.branch_id IS DISTINCT FROM y.branch_id
        OR x.dim1_id IS DISTINCT FROM y.dim1_id OR x.dim2_id IS DISTINCT FROM y.dim2_id OR x.dim3_id IS DISTINCT FROM y.dim3_id
        OR x.dim4_id IS DISTINCT FROM y.dim4_id OR x.dim5_id IS DISTINCT FROM y.dim5_id OR x.dim6_id IS DISTINCT FROM y.dim6_id
        OR x.currency <> y.currency OR x.exchange_rate <> y.exchange_rate OR x.line_kind <> y.line_kind
        OR x.debit_base <> y.credit_base OR x.credit_base <> y.debit_base
        OR x.debit_txn <> y.credit_txn OR x.credit_txn <> y.debit_txn
        OR x.quantity IS DISTINCT FROM y.quantity;
    IF v_bad > 0 THEN
      PERFORM ledger.raise_error('HK_LEDGER_MIRROR', format('%s lines of %s do not mirror the original', v_bad, NEW.reference_text));
    END IF;
  END IF;
  -- شمارهٔ عطف = شمارهٔ صادرشدهٔ core (INV-LED-40، RV-LEDGER-21): پیوند، اگر هست، باید همین سند، همین نوع سند، همین شرکت،
  -- کلید سال (fy:<id>) و همین مقدار باشد؛ و شرکتی که سری فعال ledger.journal دارد (راه‌اندازی تولیدی) سند بی‌پیوند نمی‌پذیرد.
  IF to_regclass('core.number_issued') IS NOT NULL THEN
    PERFORM ledger.verify_number_link(NEW.tenant_id, NEW.id, NEW.company_id, NEW.fiscal_year_id, NEW.reference_no, NEW.number_issued_id);
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_verify ON ledger.journal;
CREATE CONSTRAINT TRIGGER trg_verify AFTER INSERT ON ledger.journal
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.journal_verify();

-- plan_cache_mode: پرسش‌های این تریگر همه جست‌وجو با کلید یکتاست، ولی PostgreSQL برای هر سطر برنامهٔ تازه می‌ساخت (برآورد برنامهٔ
-- مشترک کمی گران‌تر بود). با برنامهٔ مشترک، ده هزار سطر به‌جای ۲٫۴ ثانیه ۰٫۴ ثانیه می‌گیرد؛ خود قاعده‌ها دست نخورده‌اند.
CREATE OR REPLACE FUNCTION ledger.journal_line_guard() RETURNS trigger
LANGUAGE plpgsql SET plan_cache_mode = force_generic_plan AS $$
DECLARE
  h ledger.journal; t ledger.journal_type; a ledger.account;
  v_minor_base smallint; v_minor_txn smallint; v_dims uuid[]; v_val record; v_req text; k integer; r record;
BEGIN
  SELECT * INTO h FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_id;
  IF NOT FOUND THEN
    PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_NOT_FOUND', 'the journal header must be inserted before its lines');
  END IF;
  IF h.status NOT IN ('temporary','voided') THEN
    PERFORM ledger.raise_error('HK_IMMUTABLE', 'lines cannot be added to a permanent journal');
  END IF;
  IF NEW.line_no > h.line_count THEN
    PERFORM ledger.raise_error('HK_LEDGER_LINE_SLOT', format('line_no %s exceeds the declared line_count %s', NEW.line_no, h.line_count));
  END IF;
  NEW.company_id := h.company_id; NEW.fiscal_year_id := h.fiscal_year_id; NEW.period_id := h.period_id;
  NEW.journal_date := h.journal_date; NEW.entry_class := h.entry_class; NEW.created_at := now();

  SELECT * INTO t FROM ledger.journal_type WHERE code = h.journal_type;
  SELECT * INTO a FROM ledger.account WHERE tenant_id = NEW.tenant_id AND id = NEW.account_id FOR KEY SHARE;
  IF NOT FOUND OR a.company_id <> h.company_id THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_COMPANY', 'account does not belong to the journal company');
  END IF;
  IF a.kind <> 'posting' THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_NOT_POSTABLE', format('account %s is a group account', a.code));
  END IF;
  NEW.is_memo := (a.account_type = 'memo');

  -- دقت مبلغ‌ها بر اساس minor_unit هر ارز
  SELECT minor_unit INTO v_minor_base FROM ref.currency WHERE code = h.base_currency;
  SELECT minor_unit INTO v_minor_txn FROM ref.currency WHERE code = NEW.currency;
  IF NEW.debit_base <> round(NEW.debit_base, v_minor_base) OR NEW.credit_base <> round(NEW.credit_base, v_minor_base)
     OR NEW.debit_txn <> round(NEW.debit_txn, v_minor_txn) OR NEW.credit_txn <> round(NEW.credit_txn, v_minor_txn) THEN
    PERFORM ledger.raise_error('HK_LEDGER_AMOUNT_PRECISION', 'amount has more decimals than the currency minor unit');
  END IF;

  -- سازگاری مبلغ پایه با مبلغ معامله × نرخ
  IF NEW.currency = h.base_currency THEN
    IF NEW.exchange_rate <> 1 OR NEW.debit_txn <> NEW.debit_base OR NEW.credit_txn <> NEW.credit_base OR NEW.line_kind = 'base_adjustment' THEN
      PERFORM ledger.raise_error('HK_LEDGER_BASE_MISMATCH', 'a base-currency line has rate 1 and equal transaction and base amounts');
    END IF;
  ELSIF NEW.line_kind = 'base_adjustment' THEN
    IF NOT t.allows_base_only_lines THEN
      PERFORM ledger.raise_error('HK_LEDGER_BASE_ONLY_LINE', format('journal type %s does not allow base-only lines', t.code));
    END IF;
  ELSIF abs((NEW.debit_base - NEW.credit_base) - (NEW.debit_txn - NEW.credit_txn) * NEW.exchange_rate) >= power(10::numeric, -v_minor_base) THEN
    PERFORM ledger.raise_error('HK_LEDGER_BASE_MISMATCH', 'base amount must equal round(transaction amount x rate)');
  END IF;

  IF t.skip_line_rules THEN
    RETURN NEW;   -- آینه (ابطال/برگشت) با journal_verify، بستن سال با check_year_close راستی‌آزمایی می‌شود
  END IF;

  IF NOT a.is_active THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_INACTIVE', format('account %s is inactive', a.code));
  END IF;
  IF NOT t.bypass_posting_policy THEN
    IF a.posting_policy = 'subledger_only' AND NOT (h.source_module = ANY (a.allowed_source_modules)) THEN
      PERFORM ledger.raise_error('HK_LEDGER_CONTROL_ACCOUNT',
        format('account %s accepts postings only from %s', a.code, array_to_string(a.allowed_source_modules, ',')));
    END IF;
    IF a.posting_policy = 'system_only' AND t.origin IN ('manual','import') THEN
      PERFORM ledger.raise_error('HK_LEDGER_SYSTEM_ONLY_ACCOUNT', format('account %s accepts system postings only', a.code));
    END IF;
  END IF;
  IF a.currency_policy = 'base_only' AND NEW.currency <> h.base_currency
     OR a.currency_policy = 'fixed' AND NEW.currency <> a.fixed_currency THEN
    PERFORM ledger.raise_error('HK_LEDGER_ACCOUNT_CURRENCY', format('account %s does not accept currency %s', a.code, NEW.currency));
  END IF;
  IF a.branch_rule = 'required' AND NEW.branch_id IS NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_BRANCH_REQUIRED', format('account %s requires a branch', a.code));
  ELSIF a.branch_rule = 'forbidden' AND NEW.branch_id IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_BRANCH_FORBIDDEN', format('account %s does not accept a branch', a.code));
  END IF;

  v_dims := ARRAY[NEW.dim1_id, NEW.dim2_id, NEW.dim3_id, NEW.dim4_id, NEW.dim5_id, NEW.dim6_id];
  FOR k IN 1..6 LOOP
    CONTINUE WHEN v_dims[k] IS NULL;
    SELECT v.slot, v.dimension_type_id, v.is_active, v.is_group, v.company_id INTO v_val
      FROM ledger.dimension_value v WHERE v.tenant_id = NEW.tenant_id AND v.id = v_dims[k];
    IF v_val.slot <> k THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_SLOT', format('dimension value in dim%s_id belongs to slot %s', k, v_val.slot));
    END IF;
    -- سطر تعدیل تسعیر گردش تازه نیست: ماندهٔ ارزی همان تفصیلی را می‌رساند، هرچند پروژه یا شخص دیگر غیرفعال باشد
    IF (NOT v_val.is_active AND NEW.line_kind <> 'base_adjustment') OR v_val.is_group THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_NOT_POSTABLE', format('dimension value in slot %s is inactive or a group', k));
    END IF;
    IF v_val.company_id IS NOT NULL AND v_val.company_id <> h.company_id THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_COMPANY', format('dimension value in slot %s belongs to another company', k));
    END IF;
    SELECT requirement INTO v_req FROM ledger.account_dimension_rule
     WHERE tenant_id = NEW.tenant_id AND account_id = a.id AND dimension_type_id = v_val.dimension_type_id;
    IF v_req IS NULL OR v_req = 'forbidden' THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_FORBIDDEN', format('account %s does not accept the dimension in slot %s', a.code, k));
    END IF;
  END LOOP;
  FOR r IN SELECT ar.dimension_type_id, dt.slot, dt.code
             FROM ledger.account_dimension_rule ar
             JOIN ledger.dimension_type dt ON dt.tenant_id = ar.tenant_id AND dt.id = ar.dimension_type_id
            WHERE ar.tenant_id = NEW.tenant_id AND ar.account_id = a.id AND ar.requirement = 'required' LOOP
    IF v_dims[r.slot] IS NULL OR NOT EXISTS (SELECT 1 FROM ledger.dimension_value v WHERE v.tenant_id = NEW.tenant_id
                                               AND v.id = v_dims[r.slot] AND v.dimension_type_id = r.dimension_type_id) THEN
      PERFORM ledger.raise_error('HK_LEDGER_DIM_REQUIRED', format('account %s requires dimension %s', a.code, r.code));
    END IF;
  END LOOP;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.journal_line;
CREATE TRIGGER trg_guard BEFORE INSERT ON ledger.journal_line FOR EACH ROW EXECUTE FUNCTION ledger.journal_line_guard();
DROP TRIGGER IF EXISTS trg_immutable ON ledger.journal_line;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON ledger.journal_line FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

-- سطل‌های مانده: در همان تراکنش، یک ردیف تجمیعی برای هر کلید در هر دستور درج
CREATE OR REPLACE FUNCTION ledger.bucket_from_lines() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM new_lines n WHERE n.tenant_id IS DISTINCT FROM core.current_tenant_id()) THEN
    RAISE EXCEPTION 'HK_LEDGER_TENANT_CONTEXT: lines outside the current tenant context' USING ERRCODE = 'P0001';
  END IF;
  INSERT INTO ledger.balance_bucket (tenant_id, company_id, fiscal_year_id, period_id, account_id, entry_class, branch_id,
                                     dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                     debit_base, credit_base, debit_txn, credit_txn, line_count)
  SELECT n.tenant_id, n.company_id, n.fiscal_year_id, n.period_id, n.account_id, n.entry_class, n.branch_id,
         n.dim1_id, n.dim2_id, n.dim3_id, n.dim4_id, n.dim5_id, n.dim6_id, n.currency,
         sum(n.debit_base), sum(n.credit_base), sum(n.debit_txn), sum(n.credit_txn), count(*)
    FROM new_lines n
   GROUP BY n.tenant_id, n.company_id, n.fiscal_year_id, n.period_id, n.account_id, n.entry_class, n.branch_id,
            n.dim1_id, n.dim2_id, n.dim3_id, n.dim4_id, n.dim5_id, n.dim6_id, n.currency;
  RETURN NULL;
END $$;
ALTER FUNCTION ledger.bucket_from_lines() OWNER TO hk_ledger_definer;
COMMENT ON FUNCTION ledger.bucket_from_lines() IS
  'HK_DEFINER_REVIEWED: 2026-11-17 section 03; inserts derived buckets for rows of the current tenant only (explicit check + RLS); fixed search_path; no dynamic SQL';
DROP TRIGGER IF EXISTS trg_bucket ON ledger.journal_line;
CREATE TRIGGER trg_bucket AFTER INSERT ON ledger.journal_line REFERENCING NEW TABLE AS new_lines
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.bucket_from_lines();

-- فقط‌افزودنی بودن تاریخچهٔ وضعیت دوره و نتایج راستی‌آزمایی
DROP TRIGGER IF EXISTS trg_immutable ON ledger.period_status_event;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON ledger.period_status_event FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
DROP TRIGGER IF EXISTS trg_immutable ON ledger.integrity_run;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON ledger.integrity_run FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();
DROP TRIGGER IF EXISTS trg_immutable ON ledger.coa_extension_applied;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON ledger.coa_extension_applied FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

-- خروجی دفاتر الکترونیکی سابقهٔ یک ارسال قانونی است (RV-LEDGER-18): محتوای فایل پس از تولید ثابت است؛ فقط وضعیت و رسید
-- ارسال تغییر می‌کنند، با گذارهای generated → submitted، و generated|submitted → superseded. رسید پس از ثبت ثابت می‌ماند.
CREATE OR REPLACE FUNCTION ledger.eledger_export_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_mutable constant text[] := ARRAY['status','submitted_at','submission_ref','updated_at','row_version'];
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'generated' THEN
      PERFORM ledger.raise_error('HK_LEDGER_EXPORT_TRANSITION', 'an e-ledger export is inserted as generated');
    END IF;
    -- تصمیم مالک D3-3: شرکت آزمایشی تمرین انتقال داده (core.company.kind = 'rehearsal') هرگز دفاتر الکترونیکی قانونی تولید یا
    -- ارسال نمی‌کند (رسید ارسال فقط روی همین ردیف ثبت می‌شود، پس رد درج هر دو را می‌بندد)
    IF EXISTS (SELECT 1 FROM core.company c WHERE c.tenant_id = NEW.tenant_id AND c.id = NEW.company_id AND c.kind = 'rehearsal') THEN
      PERFORM ledger.raise_error('HK_LEDGER_EXPORT_REHEARSAL', 'a migration rehearsal company never produces or submits commercial e-ledger books');
    END IF;
    RETURN NEW;
  END IF;
  IF (to_jsonb(NEW) - v_mutable) IS DISTINCT FROM (to_jsonb(OLD) - v_mutable) THEN
    PERFORM ledger.raise_error('HK_LEDGER_EXPORT_IMMUTABLE', 'e-ledger export content is immutable after generation');
  END IF;
  IF OLD.submitted_at IS NOT NULL AND (NEW.submitted_at, NEW.submission_ref) IS DISTINCT FROM (OLD.submitted_at, OLD.submission_ref) THEN
    PERFORM ledger.raise_error('HK_LEDGER_EXPORT_IMMUTABLE', 'the submission receipt of an e-ledger export cannot change');
  END IF;
  IF NEW.status <> OLD.status AND (OLD.status, NEW.status) NOT IN (('generated','submitted'), ('generated','superseded'),
                                                                   ('submitted','superseded')) THEN
    PERFORM ledger.raise_error('HK_LEDGER_EXPORT_TRANSITION', format('e-ledger export transition %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF NEW.status = OLD.status AND (NEW.submitted_at, NEW.submission_ref) IS DISTINCT FROM (OLD.submitted_at, OLD.submission_ref) THEN
    PERFORM ledger.raise_error('HK_LEDGER_EXPORT_TRANSITION', 'the submission receipt is recorded only by generated -> submitted');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.eledger_export;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.eledger_export FOR EACH ROW EXECUTE FUNCTION ledger.eledger_export_guard();

-- اجرای بستن سال (RV-LEDGER-18): مشخصات اجرا ثابت؛ شناسه‌های سند فقط یک بار و فقط در running پر می‌شوند؛
-- گذارها running → completed|failed و completed → reverted (بازگشایی).
CREATE OR REPLACE FUNCTION ledger.year_close_run_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_fixed constant text[] := ARRAY['tenant_id','id','company_id','fiscal_year_id','next_fiscal_year_id','conversion_factor',
                                   'started_by','started_at'];
  k text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'running' OR NEW.completed_at IS NOT NULL OR NEW.reverted_at IS NOT NULL THEN
      PERFORM ledger.raise_error('HK_LEDGER_RUN_TRANSITION', 'a year-close run is inserted as running');
    END IF;
    RETURN NEW;
  END IF;
  FOREACH k IN ARRAY v_fixed LOOP
    IF (to_jsonb(NEW) -> k) IS DISTINCT FROM (to_jsonb(OLD) -> k) THEN
      PERFORM ledger.raise_error('HK_LEDGER_RUN_IMMUTABLE', format('year-close run field %s is immutable', k));
    END IF;
  END LOOP;
  FOREACH k IN ARRAY ARRAY['pl_closing_journal_id','re_transfer_journal_id','balance_closing_journal_id','opening_journal_id',
                           'net_result_base','summary'] LOOP
    IF (to_jsonb(NEW) -> k) IS DISTINCT FROM (to_jsonb(OLD) -> k)
       AND (OLD.status <> 'running' OR (k <> 'summary' AND (to_jsonb(OLD) -> k) <> 'null'::jsonb)) THEN
      PERFORM ledger.raise_error('HK_LEDGER_RUN_IMMUTABLE', format('year-close run field %s is set once while running', k));
    END IF;
  END LOOP;
  IF NEW.status <> OLD.status THEN
    IF (OLD.status, NEW.status) NOT IN (('running','completed'), ('running','failed'), ('completed','reverted')) THEN
      PERFORM ledger.raise_error('HK_LEDGER_RUN_TRANSITION', format('year-close run transition %s -> %s is not allowed', OLD.status, NEW.status));
    END IF;
    IF NEW.status = 'completed' THEN NEW.completed_at := COALESCE(NEW.completed_at, now()); END IF;
    IF NEW.status = 'reverted' THEN NEW.reverted_at := COALESCE(NEW.reverted_at, now()); END IF;
  ELSIF (NEW.completed_at, NEW.reverted_at) IS DISTINCT FROM (OLD.completed_at, OLD.reverted_at) THEN
    PERFORM ledger.raise_error('HK_LEDGER_RUN_IMMUTABLE', 'completion and revert times are set by their transitions');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.year_close_run;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.year_close_run FOR EACH ROW EXECUTE FUNCTION ledger.year_close_run_guard();

-- اجرای تسعیر: snapshot نرخ و سند تسعیر ثابت؛ سند برگشت فقط یک بار؛ تنها گذار posted → voided
CREATE OR REPLACE FUNCTION ledger.fx_revaluation_run_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_mutable constant text[] := ARRAY['status','reversal_journal_id','updated_at','row_version'];
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'posted' THEN
      PERFORM ledger.raise_error('HK_LEDGER_RUN_TRANSITION', 'a revaluation run is inserted as posted');
    END IF;
    RETURN NEW;
  END IF;
  IF (to_jsonb(NEW) - v_mutable) IS DISTINCT FROM (to_jsonb(OLD) - v_mutable)
     OR (OLD.reversal_journal_id IS NOT NULL AND NEW.reversal_journal_id IS DISTINCT FROM OLD.reversal_journal_id) THEN
    PERFORM ledger.raise_error('HK_LEDGER_RUN_IMMUTABLE', 'revaluation run content is immutable (the reversal journal is set once)');
  END IF;
  IF NEW.status <> OLD.status AND (OLD.status, NEW.status) <> ('posted','voided') THEN
    PERFORM ledger.raise_error('HK_LEDGER_RUN_TRANSITION', format('revaluation run transition %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON ledger.fx_revaluation_run;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON ledger.fx_revaluation_run FOR EACH ROW EXECUTE FUNCTION ledger.fx_revaluation_run_guard();

-- updated_at و row_version روی جدول‌های تغییرپذیر
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ledger.rate_type','ledger.company_config','ledger.coa_level','ledger.dimension_type','ledger.dimension_value',
                           'ledger.account','ledger.account_dimension_rule','ledger.fiscal_year','ledger.fiscal_period',
                           'ledger.exchange_rate','ledger.posting_rule','ledger.journal_draft','ledger.recurring_journal',
                           'ledger.year_close_run','ledger.fx_revaluation_run','ledger.eledger_export']
  LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON %s', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON %s FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- نگهبان دستیار (C-AS-02، INV-LED-44) روی جدول‌های ثبت، وضعیت، نگاشت و کدینگ؛ نام "0_…" تا پیش از هر تریگر دیگر اجرا شود.
-- تابع همیشه core.forbid_actor_via است (10_core پیش‌نیاز است). journal_line هم نگهبان خود را دارد (پایین، RV-AST-19).
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('ledger.journal', 'INSERT OR UPDATE'), ('ledger.fiscal_year', 'INSERT OR UPDATE'), ('ledger.fiscal_period', 'INSERT OR UPDATE'),
      ('ledger.period_module_lock', 'INSERT OR DELETE'), ('ledger.posting_rule', 'INSERT OR UPDATE OR DELETE'),
      ('ledger.account', 'INSERT OR UPDATE OR DELETE'), ('ledger.account_dimension_rule', 'INSERT OR UPDATE OR DELETE'),
      ('ledger.company_config', 'INSERT OR UPDATE'), ('ledger.coa_level', 'INSERT OR UPDATE OR DELETE'),
      ('ledger.coa_extension_applied', 'INSERT'), ('ledger.year_close_run', 'INSERT OR UPDATE'),
      ('ledger.fx_revaluation_run', 'INSERT OR UPDATE'), ('ledger.eledger_export', 'INSERT OR UPDATE')) AS v(tbl, ev) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS "0_actor_via_guard" ON %s', r.tbl);
    EXECUTE format('CREATE TRIGGER "0_actor_via_guard" BEFORE %s ON %s FOR EACH ROW EXECUTE FUNCTION core.forbid_actor_via()', r.ev, r.tbl);
  END LOOP;
  -- جدول ثبت قطعی journal_line هم (RV-AST-19، 10:C-AS-02) با کمک‌تابع مشترک core.attach_actor_via_guard (BEFORE INSERT؛ سطر
  -- دفتر به‌روزرسانی یا حذف نمی‌پذیرد). journal بالا رویدادهای گسترده‌تر (INSERT OR UPDATE) را نگه می‌دارد چون گذار وضعیت سند
  -- (بررسی، دائم، ابطال) هم نوشتن است؛ attach_actor_via_guard فقط INSERT می‌گذارد و آن را تنگ نمی‌کند.
  -- پیش‌نویس‌ها (journal_draft، journal_draft_line) عمداً نگهبان ندارند (تحقق پیشنهاد دستیار = ساخت پیش‌نویس).
  PERFORM core.attach_actor_via_guard('ledger.journal_line'::regclass);
END $$;
-- تابع محلی پیشین (زنجیرهٔ بی core) دیگر هیچ تریگری ندارد؛ اعمال دوباره روی پایگاه قدیمی آن را برمی‌دارد
DROP FUNCTION IF EXISTS ledger.forbid_actor_via();

-- =====================================================================
-- ۱۵. عملیات (توابع با نقش فراخوان؛ RLS برقرار است)
-- =====================================================================
-- plan_cache_mode در سه تابع زیر: سنجش کلید خارجی هر سطر هم یک پرسش است و PostgreSQL برای هر سطر برنامهٔ تازه‌ای می‌ساخت. با
-- برنامهٔ مشترک، سند ده‌هزارسطری یک‌چهارم زودتر ثبت می‌شود. تنظیم با پایان تابع برمی‌گردد و به بقیهٔ تراکنش نمی‌رسد.

-- درج یک سند تازه: سرسند و همهٔ سطرها از دو سند JSON (مبلغ و نرخ متن‌اند، نه عدد JSON) که سرویس ثبت پیش از گرفتن شمارهٔ عطف
-- ساخته است. قاعده‌ای این‌جا نیست: همهٔ سنجش‌ها در تریگرهای journal و journal_line است و درج مستقیم هم از همان‌ها می‌گذرد.
CREATE OR REPLACE FUNCTION ledger.insert_voucher(p_header text, p_lines text, p_request_hash bytea, p_reference_no bigint,
                                                 p_reference_text text, p_number_issued_id uuid)
RETURNS void LANGUAGE plpgsql SET plan_cache_mode = force_generic_plan AS $$
DECLARE h ledger.journal;
BEGIN
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, period_id, branch_id, journal_date, journal_type,
                              entry_class, class_rank, status, reference_no, reference_text, number_issued_id, description,
                              source_module, source_doc_type, source_doc_id, source_doc_no, source_event, request_hash,
                              base_currency, line_count, total_debit_base, total_credit_base, memo_debit_base, memo_credit_base,
                              input_amount_unit, soft_close_override, adjusts_journal_id, recurring_journal_id,
                              approval_request_id, legacy_ref, legacy_permanent_no, posted_by)
  SELECT g.tenant_id, g.id, g.company_id, g.fiscal_year_id, g.period_id, g.branch_id, g.journal_date, g.journal_type,
         g.entry_class, g.class_rank, g.status, p_reference_no, p_reference_text, p_number_issued_id, g.description,
         g.source_module, g.source_doc_type, g.source_doc_id, g.source_doc_no, g.source_event, p_request_hash,
         g.base_currency, g.line_count, g.total_debit_base, g.total_credit_base, g.memo_debit_base, g.memo_credit_base,
         g.input_amount_unit, g.soft_close_override, g.adjusts_journal_id, g.recurring_journal_id,
         g.approval_request_id, g.legacy_ref, g.legacy_permanent_no, g.posted_by
    FROM json_populate_record(NULL::ledger.journal, p_header::json) g
  RETURNING * INTO h;
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date, entry_class,
                                   is_memo, account_id, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                   exchange_rate, rate_type_id, debit_txn, credit_txn, debit_base, credit_base, line_kind,
                                   quantity, description, posting_key, posting_rule_id, source_line_ref)
  SELECT h.tenant_id, h.id, l.line_no, h.company_id, h.fiscal_year_id, h.period_id, h.journal_date, h.entry_class,
         l.is_memo, l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
         l.exchange_rate, l.rate_type_id, l.debit_txn, l.credit_txn, l.debit_base, l.credit_base, l.line_kind,
         l.quantity, l.description, l.posting_key, l.posting_rule_id, l.source_line_ref
    FROM json_populate_recordset(NULL::ledger.journal_line, p_lines::json) l ORDER BY l.line_no;
END $$;

-- ابطال سند موقت: سند آینه با همان تاریخ؛ هر دو «باطل» و بیرون از شماره‌گذاری دائم. شرح با پیشوندش از همان سقف ۱۰۰۰ نویسهٔ
-- شرح سند نمی‌گذرد، وگرنه از سند ابطال یا برگشت رونوشت گرفتن ممکن نبود.
-- p_number_issued_id: شمارهٔ عطف تازهٔ سند ابطال از core.number_next (RV-IT2-13). اگر داده نشود ولی شماره با doc_id همین سند
-- صادر شده باشد، تریگر درج پیوند را پر می‌کند؛ journal_verify درستی و اجباری بودن پیوند را می‌سنجد.
DROP FUNCTION IF EXISTS ledger.void_journal(uuid, uuid, bigint, text, text, boolean);
CREATE OR REPLACE FUNCTION ledger.void_journal(p_journal_id uuid, p_void_id uuid, p_reference_no bigint, p_reference_text text,
                                               p_reason text, p_soft_close_override boolean DEFAULT false,
                                               p_number_issued_id uuid DEFAULT NULL)
RETURNS uuid LANGUAGE plpgsql SET plan_cache_mode = force_generic_plan AS $$
DECLARE j ledger.journal;
BEGIN
  SELECT * INTO j FROM ledger.journal WHERE id = p_journal_id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_NOT_FOUND', 'journal not found'); END IF;
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, period_id, branch_id, journal_date, journal_type,
                              entry_class, class_rank, status, reference_no, reference_text, description, source_module,
                              source_doc_type, source_doc_id, source_doc_no, source_event, base_currency, line_count,
                              total_debit_base, total_credit_base, memo_debit_base, memo_credit_base, soft_close_override,
                              void_of_journal_id, void_reason, number_issued_id)
  VALUES (j.tenant_id, p_void_id, j.company_id, j.fiscal_year_id, j.period_id, j.branch_id, j.journal_date, 'void',
          j.entry_class, j.class_rank, 'voided', p_reference_no, p_reference_text, left('ابطال: ' || j.description, 1000), j.source_module,
          j.source_doc_type, j.source_doc_id, j.source_doc_no, 'void:' || left(j.source_event, 55), j.base_currency, j.line_count,
          j.total_debit_base, j.total_credit_base, j.memo_debit_base, j.memo_credit_base, p_soft_close_override,
          j.id, p_reason, p_number_issued_id);
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date, entry_class,
                                   account_id, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                   exchange_rate, rate_type_id, debit_txn, credit_txn, debit_base, credit_base, line_kind,
                                   quantity, description, posting_key, posting_rule_id, source_line_ref)
  SELECT l.tenant_id, p_void_id, l.line_no, l.company_id, l.fiscal_year_id, l.period_id, l.journal_date, l.entry_class,
         l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
         l.exchange_rate, l.rate_type_id, l.credit_txn, l.debit_txn, l.credit_base, l.debit_base, l.line_kind,
         l.quantity, l.description, l.posting_key, l.posting_rule_id, l.source_line_ref
    FROM ledger.journal_line l WHERE l.tenant_id = j.tenant_id AND l.journal_id = j.id ORDER BY l.line_no;
  UPDATE ledger.journal SET status = 'voided', void_reason = p_reason WHERE tenant_id = j.tenant_id AND id = j.id;
  RETURN p_void_id;
END $$;

-- سند برگشت (معکوس) با تاریخ ≥ تاریخ اصل؛ اصل تغییر نمی‌کند و «برگشت‌خورده» حالت مشتق است
DROP FUNCTION IF EXISTS ledger.reverse_journal(uuid, uuid, date, bigint, text, text, text, boolean);
CREATE OR REPLACE FUNCTION ledger.reverse_journal(p_journal_id uuid, p_reversal_id uuid, p_date date, p_reference_no bigint,
                                                  p_reference_text text, p_description text DEFAULT NULL,
                                                  p_source_event text DEFAULT 'reverse', p_soft_close_override boolean DEFAULT false,
                                                  p_number_issued_id uuid DEFAULT NULL)
RETURNS uuid LANGUAGE plpgsql SET plan_cache_mode = force_generic_plan AS $$
DECLARE j ledger.journal;
BEGIN
  SELECT * INTO j FROM ledger.journal WHERE id = p_journal_id FOR SHARE;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_JOURNAL_NOT_FOUND', 'journal not found'); END IF;
  INSERT INTO ledger.journal (tenant_id, id, company_id, branch_id, journal_date, journal_type, status, reference_no, reference_text,
                              description, source_module, source_doc_type, source_doc_id, source_doc_no, source_event,
                              base_currency, line_count, total_debit_base, total_credit_base, memo_debit_base, memo_credit_base,
                              soft_close_override, reversal_of_journal_id, entry_class, class_rank, number_issued_id)
  SELECT j.tenant_id, p_reversal_id, j.company_id, j.branch_id, p_date,
         CASE WHEN j.journal_type = 'fx_revaluation' THEN 'fx_revaluation_reversal' ELSE 'reversal' END,
         'temporary', p_reference_no, p_reference_text, COALESCE(p_description, left('برگشت: ' || j.description, 1000)),
         j.source_module, j.source_doc_type, j.source_doc_id, j.source_doc_no, p_source_event,
         f.base_currency, j.line_count, j.total_debit_base, j.total_credit_base, j.memo_debit_base, j.memo_credit_base,
         p_soft_close_override, j.id, 'regular', 1, p_number_issued_id
    FROM ledger.fiscal_year f
   WHERE f.tenant_id = j.tenant_id AND f.company_id = j.company_id AND p_date BETWEEN f.start_date AND f.end_date;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_NO_FISCAL_YEAR', format('no fiscal year contains %s', p_date)); END IF;
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date, entry_class,
                                   account_id, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                   exchange_rate, rate_type_id, debit_txn, credit_txn, debit_base, credit_base, line_kind,
                                   quantity, description, posting_key, posting_rule_id, source_line_ref)
  SELECT l.tenant_id, p_reversal_id, l.line_no, l.company_id, l.fiscal_year_id, l.period_id, l.journal_date, l.entry_class,
         l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
         l.exchange_rate, l.rate_type_id, l.credit_txn, l.debit_txn, l.credit_base, l.debit_base, l.line_kind,
         l.quantity, l.description, l.posting_key, l.posting_rule_id, l.source_line_ref
    FROM ledger.journal_line l WHERE l.tenant_id = j.tenant_id AND l.journal_id = j.id ORDER BY l.line_no;
  RETURN p_reversal_id;
END $$;

-- قطعی (دائم) کردن اسناد موقت تا یک تاریخ: شمارهٔ دائم ۱..n به ترتیب (تاریخ، کلاس، شمارهٔ عطف) + زنجیرهٔ hash.
-- زنجیره یک بار حساب و همهٔ سندها با یک دستور نوشته می‌شوند (ADR 0021): UPDATE جدا برای هر سند، ۳۰٬۰۰۰ سند را از سقف
-- ۳۰ ثانیهٔ دستور بیرون می‌برد. ترتیب نوشتن مهم است، چون trigger هر سند شمارهٔ پیشین را می‌خواند؛ MERGE با شاخهٔ NOT MATCHED
-- (که هرگز رخ نمی‌دهد: ردیف‌ها قفل‌اند) پیوند بیرونی است و با nested loop منبع مرتب را به همان ترتیب می‌خواند. پیوند ساده را
-- برنامه‌ریز می‌توانست وارونه کند. enable_sort = off همان ایندکس شمارهٔ دائم را در trigger سند نگه می‌دارد، حتی وقتی جدول
-- هنوز آمار ندارد؛ مرتب‌سازی‌های لازم همچنان انجام می‌شوند.
CREATE OR REPLACE FUNCTION ledger.finalize_through(p_fiscal_year_id uuid, p_through date)
RETURNS integer LANGUAGE plpgsql
SET plan_cache_mode = force_generic_plan SET enable_hashjoin = off SET enable_mergejoin = off SET enable_sort = off AS $$
DECLARE fy ledger.fiscal_year; j ledger.journal; n integer; v_prev bytea; v_last_date date; v_daily integer;
        v_count integer := 0; v_user uuid := core.current_user_id(); v_now timestamptz := now();
        v_ids uuid[] := '{}'; v_dailies integer[] := '{}'; v_prevs bytea[] := '{}'; v_hashes bytea[] := '{}';
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year WHERE id = p_fiscal_year_id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_NO_FISCAL_YEAR', 'fiscal year not found'); END IF;
  IF p_through < fy.start_date OR p_through > fy.end_date THEN
    PERFORM ledger.raise_error('HK_LEDGER_FINALIZE_RANGE', 'cut-off date must be inside the fiscal year');
  END IF;
  IF fy.finalized_through IS NOT NULL AND p_through <= fy.finalized_through THEN
    RETURN 0;
  END IF;
  n := fy.last_permanent_no;
  IF n = 0 THEN
    v_prev := ledger.chain_genesis(fy.company_id, fy.id); v_last_date := NULL; v_daily := 0;
  ELSE
    SELECT x.chain_hash, x.journal_date, x.daily_no INTO v_prev, v_last_date, v_daily FROM ledger.journal x
     WHERE x.tenant_id = fy.tenant_id AND x.company_id = fy.company_id AND x.fiscal_year_id = fy.id AND x.permanent_no = n;
  END IF;
  FOR j IN SELECT * FROM ledger.journal x
            WHERE x.tenant_id = fy.tenant_id AND x.company_id = fy.company_id AND x.fiscal_year_id = fy.id
              AND x.status = 'temporary' AND x.journal_date <= p_through
            ORDER BY x.journal_date, x.class_rank, x.legacy_permanent_no NULLS LAST, x.reference_no
            FOR UPDATE LOOP
    n := n + 1; v_count := v_count + 1;
    v_daily := CASE WHEN v_last_date = j.journal_date THEN v_daily + 1 ELSE 1 END;
    j.status := 'permanent'; j.permanent_no := n;
    v_ids[v_count] := j.id; v_dailies[v_count] := v_daily; v_prevs[v_count] := v_prev;
    v_prev := sha256(v_prev || convert_to(ledger.journal_canonical(j), 'UTF8'));
    v_hashes[v_count] := v_prev; v_last_date := j.journal_date;
  END LOOP;
  MERGE INTO ledger.journal t
  USING (SELECT * FROM unnest(v_ids, v_dailies, v_prevs, v_hashes) WITH ORDINALITY AS u(id, daily_no, prev, hash, i)
          ORDER BY u.i) x
     ON t.tenant_id = fy.tenant_id AND t.id = x.id
   WHEN MATCHED THEN UPDATE SET status = 'permanent', permanent_no = fy.last_permanent_no + x.i, daily_no = x.daily_no,
                                finalized_at = v_now, finalized_by = v_user, chain_prev_hash = x.prev, chain_hash = x.hash
   WHEN NOT MATCHED THEN INSERT (id) VALUES (x.id);
  UPDATE ledger.fiscal_year
     SET finalized_through = p_through, last_permanent_no = n,
         chain_head_hash = CASE WHEN n = 0 THEN NULL ELSE v_prev END
   WHERE tenant_id = fy.tenant_id AND id = fy.id;
  RETURN v_count;
END $$;

-- سطرهای یک سند بستن سال، از خود سطرهای دفتر (نه سطل‌های مانده) و همیشه با همین یک قاعده (§۵-۷؛ RV-LEDGER-14، RV-LEDGER-16):
--   closing_pl      : قرینهٔ ماندهٔ هر کلید درآمد و هزینه؛ طرف مقابل خلاصهٔ سود و زیان
--   closing_re      : قرینهٔ خلاصهٔ سود و زیان همین اجرا؛ طرف مقابل سود انباشته
--   closing_balance : قرینهٔ ماندهٔ هر کلید باقی‌مانده، انتظامی هم؛ بی طرف مقابل
--   opening         : قرینهٔ سند اختتامیهٔ همین اجرا × conversion_factor، به ارز پایهٔ سال بعد؛ طرف مقابل، اگر گرد کردن تفاوتی
--                     گذاشته باشد، سطر rounding. تفاوت سطرهای انتظامی روی بزرگ‌ترین حساب انتظامی می‌نشیند تا جمعشان صفر بماند.
-- کلید = (حساب، شعبه، شش بُعد، ارز). کلید ارزی یک سطر با نرخ P/T است؛ اگر علامت ارزی و پایه یکی نباشد یا یکی از دو صفر باشد،
-- سطر ارزی با نرخ مرجع (نرخ پایان سال، وگرنه میانگین نرخ سطرهای کلید) به‌علاوهٔ سطر base_adjustment برای بقیهٔ مبلغ پایه.
-- p_counter: ستون‌های سطر مقابل (account_id، بُعدها، posting_key، posting_rule_id) از نگاشت؛ مبلغش همین‌جا حساب می‌شود.
CREATE OR REPLACE FUNCTION ledger.year_end_lines(p_run_id uuid, p_step text, p_rate_type_id uuid, p_counter text)
RETURNS TABLE (line_no integer, is_memo boolean, account_id uuid, branch_id uuid,
               dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
               currency char(3), exchange_rate numeric, debit_txn numeric, credit_txn numeric, debit_base numeric, credit_base numeric,
               line_kind text, posting_key text, posting_rule_id uuid)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE
  run ledger.year_close_run; fy ledger.fiscal_year; nxt ledger.fiscal_year; c ledger.journal_line;
  v_factor numeric := 1; v_base char(3); v_minor smallint; v_unit numeric; v_source uuid; v_opening boolean := p_step = 'opening';
BEGIN
  SELECT * INTO run FROM ledger.year_close_run r WHERE r.id = p_run_id;
  SELECT * INTO fy FROM ledger.fiscal_year f WHERE f.tenant_id = run.tenant_id AND f.id = run.fiscal_year_id;
  SELECT * INTO nxt FROM ledger.fiscal_year f WHERE f.tenant_id = run.tenant_id AND f.id = run.next_fiscal_year_id;
  c := json_populate_record(NULL::ledger.journal_line, p_counter::json);
  v_base := fy.base_currency;
  IF p_step = 'closing_re' THEN v_source := run.pl_closing_journal_id; END IF;
  IF v_opening THEN
    v_source := run.balance_closing_journal_id; v_factor := run.conversion_factor; v_base := nxt.base_currency;
  END IF;
  SELECT u.minor_unit INTO v_minor FROM ref.currency u WHERE u.code = v_base;
  v_unit := power(10::numeric, -v_minor);
  RETURN QUERY
  WITH src AS (
    SELECT l.account_id AS acc, l.branch_id AS br, l.dim1_id AS d1, l.dim2_id AS d2, l.dim3_id AS d3, l.dim4_id AS d4,
           l.dim5_id AS d5, l.dim6_id AS d6, l.currency AS cur, sum(l.debit_txn - l.credit_txn) AS t,
           sum(l.debit_base - l.credit_base) AS b, avg(l.exchange_rate) AS r
      FROM ledger.journal_line l JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
     WHERE l.tenant_id = fy.tenant_id AND l.company_id = fy.company_id AND l.fiscal_year_id = fy.id
       AND CASE p_step WHEN 'closing_pl' THEN a.account_type IN ('income','expense')
                       WHEN 'closing_balance' THEN true
                       WHEN 'closing_re' THEN l.journal_id = v_source AND l.posting_key = 'ledger.income_summary'
                       WHEN 'opening' THEN l.journal_id = v_source END
     GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
  ), key AS (
    -- مبلغ سطر تازه: قرینهٔ مانده؛ در افتتاحیه به ارز پایهٔ سال بعد
    SELECT s.acc, s.br, s.d1, s.d2, s.d3, s.d4, s.d5, s.d6,
           CASE WHEN s.cur = fy.base_currency THEN v_base ELSE s.cur END AS cur,
           CASE WHEN s.cur = fy.base_currency THEN -round(s.b * v_factor, v_minor) ELSE -s.t END AS t,
           -round(s.b * v_factor, v_minor) AS b, round(s.r * v_factor, 12) AS r
      FROM src s
  ), priced AS (
    SELECT k.*, a.code, a.account_type = 'memo' AS memo, x.exact,
           CASE WHEN k.cur = v_base THEN 1 WHEN x.exact THEN round(k.b / k.t, 12)
                WHEN v_opening THEN k.r
                ELSE COALESCE((SELECT o.rate FROM ledger.rate_on(p_rate_type_id, k.cur, v_base, fy.end_date) o), k.r) END AS rate
      FROM key k JOIN ledger.account a ON a.tenant_id = fy.tenant_id AND a.id = k.acc
     CROSS JOIN LATERAL (SELECT CASE WHEN k.t * k.b > 0
                                     THEN round(k.b / k.t, 12) > 0 AND abs(k.b - k.t * round(k.b / k.t, 12)) < v_unit
                                     ELSE false END AS exact) x
     WHERE k.t <> 0 OR k.b <> 0
  ), normal AS (
    SELECT p.*, CASE WHEN p.t = 0 THEN 0 WHEN p.cur = v_base OR p.exact THEN p.b ELSE round(p.t * p.rate, v_minor) END AS nb
      FROM priced p
  ), ln AS (
    SELECT 1 AS part, n.*, n.t AS lt, n.nb AS lb, 'normal'::text AS kind, NULL::text AS pkey, NULL::uuid AS prule FROM normal n WHERE n.t <> 0
    UNION ALL
    SELECT 1, n.*, 0, n.b - n.nb, 'base_adjustment', NULL, NULL FROM normal n WHERE n.b <> n.nb
    UNION ALL
    SELECT 2, m.*, m.t, m.b, CASE WHEN v_opening THEN 'rounding' ELSE 'normal' END, c.posting_key, c.posting_rule_id FROM (
      SELECT CASE WHEN g.memo THEN g.big ELSE c.account_id END AS acc, CASE WHEN NOT g.memo THEN c.branch_id END AS br,
             CASE WHEN NOT g.memo THEN c.dim1_id END AS d1, CASE WHEN NOT g.memo THEN c.dim2_id END AS d2,
             CASE WHEN NOT g.memo THEN c.dim3_id END AS d3, CASE WHEN NOT g.memo THEN c.dim4_id END AS d4,
             CASE WHEN NOT g.memo THEN c.dim5_id END AS d5, CASE WHEN NOT g.memo THEN c.dim6_id END AS d6,
             v_base AS cur, -g.b AS t, -g.b AS b, 1::numeric AS r, NULL::text AS code, g.memo, true AS exact, 1::numeric AS rate, -g.b AS nb
        FROM (SELECT p.memo, sum(p.b) AS b, (array_agg(p.acc ORDER BY abs(p.b) DESC, p.code))[1] AS big
                FROM priced p GROUP BY p.memo) g
       WHERE g.b <> 0 AND p_step <> 'closing_balance'
    ) m
  )
  SELECT row_number() OVER (ORDER BY z.part, z.memo, z.code, z.br, z.d1, z.d2, z.d3, z.d4, z.d5, z.d6, z.cur, z.kind DESC)::integer,
         z.memo, z.acc, z.br, z.d1, z.d2, z.d3, z.d4, z.d5, z.d6, z.cur::char(3), z.rate,
         greatest(z.lt, 0), greatest(-z.lt, 0), greatest(z.lb, 0), greatest(-z.lb, 0), z.kind, z.pkey, z.prule
    FROM ln z;
END $$;

-- جمع‌های همان سطرها، برای سرسند. سندی که سطری ندارد نوشته نمی‌شود و شمارهٔ عطفی هم نمی‌گیرد.
CREATE OR REPLACE FUNCTION ledger.year_end_totals(p_run_id uuid, p_step text, p_rate_type_id uuid, p_counter text)
RETURNS TABLE (line_count integer, total_debit_base numeric, total_credit_base numeric, memo_debit_base numeric, memo_credit_base numeric,
               counter_base numeric)
LANGUAGE sql STABLE AS $$
  SELECT count(*)::integer, COALESCE(sum(l.debit_base), 0), COALESCE(sum(l.credit_base), 0),
         COALESCE(sum(l.debit_base) FILTER (WHERE l.is_memo), 0), COALESCE(sum(l.credit_base) FILTER (WHERE l.is_memo), 0),
         COALESCE(sum(l.debit_base - l.credit_base) FILTER (WHERE l.posting_key IS NOT NULL), 0)
    FROM ledger.year_end_lines(p_run_id, p_step, p_rate_type_id, p_counter) l
$$;

-- نوشتن یک سند بستن سال با یک دستور: سرسند از همان insert_voucher و سطرها از year_end_lines. مرحله همان نوع سند است.
CREATE OR REPLACE FUNCTION ledger.insert_year_end_voucher(p_header text, p_run_id uuid, p_rate_type_id uuid, p_counter text,
                                                          p_reference_no bigint, p_reference_text text, p_number_issued_id uuid)
RETURNS void LANGUAGE plpgsql SET plan_cache_mode = force_generic_plan AS $$
DECLARE j ledger.journal;
BEGIN
  PERFORM ledger.insert_voucher(p_header, '[]', NULL, p_reference_no, p_reference_text, p_number_issued_id);
  SELECT * INTO j FROM ledger.journal WHERE id = (p_header::json ->> 'id')::uuid;
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date, entry_class,
                                   is_memo, account_id, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                   exchange_rate, debit_txn, credit_txn, debit_base, credit_base, line_kind, posting_key, posting_rule_id)
  SELECT j.tenant_id, j.id, l.line_no, j.company_id, j.fiscal_year_id, j.period_id, j.journal_date, j.entry_class,
         l.is_memo, l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
         l.exchange_rate, l.debit_txn, l.credit_txn, l.debit_base, l.credit_base, l.line_kind, l.posting_key, l.posting_rule_id
    FROM ledger.year_end_lines(p_run_id, j.journal_type, p_rate_type_id, p_counter) l ORDER BY l.line_no;
END $$;

-- حل حساب از روی کلید نگاشت و ویژگی‌های زمینه (قطعی؛ گره → خطا)
CREATE OR REPLACE FUNCTION ledger.resolve_account(p_company_id uuid, p_key text, p_date date, p_attrs jsonb)
RETURNS TABLE (rule_id uuid, account_id uuid, dimension_defaults jsonb)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE c record; first_rec record; n integer := 0;
BEGIN
  FOR c IN
    SELECT r.id, r.account_id, r.dimension_defaults, r.priority,
           (SELECT count(*) FROM jsonb_object_keys(r.conditions)) AS specificity
      FROM ledger.posting_rule r
     WHERE r.company_id = p_company_id AND r.posting_key = p_key AND r.is_active
       AND p_date BETWEEN r.valid_from AND r.valid_to
       AND NOT EXISTS (
         SELECT 1 FROM jsonb_each(r.conditions) e
          WHERE NOT COALESCE(CASE jsonb_typeof(e.value)
                               WHEN 'string' THEN (p_attrs ->> e.key) = (e.value #>> '{}')
                               WHEN 'array'  THEN e.value ? (p_attrs ->> e.key)
                             END, false))
     ORDER BY r.priority, specificity DESC, r.id
     LIMIT 2
  LOOP
    n := n + 1;
    IF n = 1 THEN
      first_rec := c;
    ELSIF c.priority = first_rec.priority AND c.specificity = first_rec.specificity THEN
      PERFORM ledger.raise_error('HK_LEDGER_MAPPING_AMBIGUOUS',
        format('key %s: rules %s and %s match with equal priority and specificity', p_key, first_rec.id, c.id));
    END IF;
  END LOOP;
  IF n = 0 THEN
    PERFORM ledger.raise_error('HK_LEDGER_MAPPING_MISSING', format('no account mapping for key %s on %s', p_key, p_date));
  END IF;
  rule_id := first_rec.id; account_id := first_rec.account_id; dimension_defaults := first_rec.dimension_defaults;
  RETURN NEXT;
END $$;

-- گام ۲ الگوریتم post (RV-LEDGER-29): قفل تراکنشی روی کلید مبدأ و سپس جست‌وجوی سند باطل‌نشدهٔ همان کلید. درخواست هم‌زمانِ دوم
-- پشت قفل می‌ماند و پس از commit اولی سند او را می‌بیند (بازپخش با hash یکسان، یا ledger.posting.source_conflict با hash دیگر)،
-- به‌جای 23505 روی journal_source_uq که کل تراکنش فراخوان را خراب می‌کرد.
CREATE OR REPLACE FUNCTION ledger.claim_source(p_company_id uuid, p_source_module text, p_source_doc_type text,
                                               p_source_doc_id uuid, p_source_event text)
RETURNS TABLE (journal_id uuid, request_hash bytea)
LANGUAGE plpgsql AS $$
#variable_conflict use_column
DECLARE v_tenant uuid := core.current_tenant_id();
BEGIN
  IF v_tenant IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TENANT_CONTEXT', 'tenant context is required'); END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(concat_ws(':', 'ledger.source', v_tenant, p_company_id, p_source_module,
                                                           p_source_doc_type, p_source_doc_id, p_source_event), 0));
  RETURN QUERY
    SELECT j.id, j.request_hash FROM ledger.journal j
     WHERE j.tenant_id = v_tenant AND j.company_id = p_company_id AND j.source_module = p_source_module
       AND j.source_doc_type = p_source_doc_type AND j.source_doc_id = p_source_doc_id AND j.source_event = p_source_event
       AND j.status <> 'voided';
END $$;

-- آخرین نرخ تا یک تاریخ
CREATE OR REPLACE FUNCTION ledger.rate_on(p_rate_type_id uuid, p_currency char(3), p_base char(3), p_date date)
RETURNS TABLE (rate numeric, rate_date date)
LANGUAGE sql STABLE AS $$
  SELECT CASE WHEN p_currency = p_base THEN 1::numeric END, p_date WHERE p_currency = p_base
  UNION ALL
  (SELECT x.rate, x.rate_date FROM ledger.exchange_rate x
    WHERE p_currency <> p_base AND x.rate_type_id = p_rate_type_id AND x.currency = p_currency
      AND x.base_currency = p_base AND x.rate_date <= p_date
    ORDER BY x.rate_date DESC LIMIT 1)
$$;

-- ابعاد سیستمی و نوع نرخ پیش‌فرض برای مستأجر جاری (idempotent)
CREATE OR REPLACE FUNCTION ledger.provision_tenant() RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE v_tenant uuid := core.current_tenant_id(); n integer;
BEGIN
  IF v_tenant IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TENANT_CONTEXT', 'tenant context is required'); END IF;
  INSERT INTO ledger.dimension_type (tenant_id, code, name, slot, kind, owner_module, is_hierarchical, sort_order)
  SELECT v_tenant, c.code, c.name_fa, c.slot, 'system', c.owner_module, c.is_hierarchical, row_number() OVER (ORDER BY c.slot, c.code)
    FROM ledger.dimension_type_catalog c
  ON CONFLICT (tenant_id, code) DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  INSERT INTO ledger.rate_type (tenant_id, code, name, is_default)
  SELECT v_tenant, 'official', 'نرخ رسمی', NOT EXISTS (SELECT 1 FROM ledger.rate_type WHERE tenant_id = v_tenant AND is_default)
  ON CONFLICT (tenant_id, code) DO NOTHING;
  RETURN n;
END $$;

-- پوشش کلیدهای نگاشت در یک قالب (RV-IT2-03): کلیدهایی که قالب برایشان قاعدهٔ بی‌شرط (conditions = '{}') ندارد، پس روی شرکت تازه
-- با HK_LEDGER_MAPPING_MISSING می‌ایستند. دامنه: کلیدهای is_required همیشه؛ به‌اضافهٔ کلیدهای ماژول‌های p_modules، یا همهٔ
-- کلیدهای کاتالوگ وقتی p_modules = NULL (همهٔ ماژول‌های نسخه). قالب افزونه (extends) قواعد قالب پایه را هم به حساب می‌آورد.
CREATE OR REPLACE FUNCTION ledger.posting_key_coverage(p_code text, p_version integer, p_modules text[] DEFAULT NULL)
RETURNS TABLE (posting_key text, owner_module text, is_required boolean)
LANGUAGE sql STABLE AS $$
  WITH RECURSIVE chain AS (
    SELECT t.code, t.version, t.extends_code, t.extends_version FROM ledger.coa_template t
     WHERE t.code = p_code AND t.version = p_version
    UNION ALL
    SELECT b.code, b.version, b.extends_code, b.extends_version FROM ledger.coa_template b
      JOIN chain c ON b.code = c.extends_code AND b.version = c.extends_version
  )
  SELECT k.key, k.owner_module, k.is_required FROM ledger.posting_key k
   WHERE (k.is_required OR p_modules IS NULL OR k.owner_module = ANY (p_modules))
     AND NOT EXISTS (SELECT 1 FROM ledger.coa_template_posting_rule r JOIN chain c
                       ON r.template_code = c.code AND r.template_version = c.version
                      WHERE r.posting_key = k.key AND r.conditions = '{}'::jsonb)
   ORDER BY k.key
$$;

-- اعمال قالب کدینگ روی یک شرکت (سطوح، پیکربندی، حساب‌ها، قواعد بُعد، نگاشت‌ها). قالبی که کلیدهای ماژول‌های فعال را
-- نگاشت نکند رد می‌شود (HK_LEDGER_TEMPLATE_COVERAGE؛ p_modules = NULL یعنی همهٔ ماژول‌های نسخه).
DROP FUNCTION IF EXISTS ledger.apply_coa_template(uuid, text, integer);
CREATE OR REPLACE FUNCTION ledger.apply_coa_template(p_company_id uuid, p_code text, p_version integer, p_modules text[] DEFAULT NULL)
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE v_tenant uuid := core.current_tenant_id(); tpl ledger.coa_template; lvl jsonb; ta record; v_parent uuid; v_id uuid;
        v_count integer := 0; d record; v_type uuid; v_missing text;
BEGIN
  SELECT * INTO tpl FROM ledger.coa_template WHERE code = p_code AND version = p_version AND status = 'published';
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_NOT_FOUND', format('template %s v%s not found', p_code, p_version)); END IF;
  IF EXISTS (SELECT 1 FROM ledger.account WHERE company_id = p_company_id) THEN
    PERFORM ledger.raise_error('HK_LEDGER_COA_NOT_EMPTY', 'the company already has accounts');
  END IF;
  IF tpl.extends_code IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_EXTENDS', 'apply the flattened template (extends is resolved at publish time)');
  END IF;
  DELETE FROM ledger.coa_level WHERE company_id = p_company_id;
  FOR lvl IN SELECT * FROM jsonb_array_elements(tpl.levels) LOOP
    INSERT INTO ledger.coa_level (tenant_id, company_id, level_no, name_fa, segment_length)
    VALUES (v_tenant, p_company_id, (lvl->>'level')::smallint, lvl->>'name_fa', (lvl->>'segment_length')::smallint);
  END LOOP;
  INSERT INTO ledger.company_config (tenant_id, company_id, code_mode, coa_template_code, coa_template_version, mapped_modules)
  VALUES (v_tenant, p_company_id, tpl.code_mode, tpl.code, tpl.version, p_modules)
  ON CONFLICT (tenant_id, company_id) DO UPDATE SET code_mode = EXCLUDED.code_mode,
     coa_template_code = EXCLUDED.coa_template_code, coa_template_version = EXCLUDED.coa_template_version,
     mapped_modules = EXCLUDED.mapped_modules;
  FOR ta IN SELECT * FROM ledger.coa_template_account
             WHERE template_code = p_code AND template_version = p_version ORDER BY level, code LOOP
    v_parent := NULL;
    IF ta.parent_code IS NOT NULL THEN
      SELECT id INTO v_parent FROM ledger.account WHERE company_id = p_company_id AND code = ta.parent_code;
      IF v_parent IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_PARENT', format('parent %s missing', ta.parent_code)); END IF;
    END IF;
    INSERT INTO ledger.account (tenant_id, company_id, parent_id, level, code, name, name_en, kind, account_type, nature, role, tags,
                                posting_policy, allowed_source_modules, subledger_kind, currency_policy, revalue_fx, branch_rule)
    VALUES (v_tenant, p_company_id, v_parent, ta.level, ta.code, ta.name_fa, ta.name_en, ta.kind, ta.account_type, ta.nature, ta.role,
            ta.tags, ta.posting_policy, ta.allowed_source_modules, ta.subledger_kind, ta.currency_policy, ta.revalue_fx, ta.branch_rule)
    RETURNING id INTO v_id;
    v_count := v_count + 1;
    FOR d IN SELECT key, value #>> '{}' AS req FROM jsonb_each(ta.dimension_rules) LOOP
      SELECT id INTO v_type FROM ledger.dimension_type WHERE code = d.key;
      IF v_type IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_DIM_TYPE_MISSING', format('dimension type %s not provisioned', d.key)); END IF;
      INSERT INTO ledger.account_dimension_rule (tenant_id, account_id, dimension_type_id, requirement)
      VALUES (v_tenant, v_id, v_type, d.req);
    END LOOP;
  END LOOP;
  INSERT INTO ledger.posting_rule (tenant_id, company_id, posting_key, priority, conditions, account_id)
  SELECT v_tenant, p_company_id, r.posting_key, r.priority, r.conditions, a.id
    FROM ledger.coa_template_posting_rule r
    JOIN ledger.account a ON a.company_id = p_company_id AND a.code = r.account_code
   WHERE r.template_code = p_code AND r.template_version = p_version;
  SELECT string_agg(c.posting_key, ', ' ORDER BY c.posting_key) INTO v_missing
    FROM ledger.posting_key_coverage(p_code, p_version, p_modules) c;
  IF v_missing IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_COVERAGE', format('template %s v%s has no default mapping for: %s', p_code, p_version, v_missing));
  END IF;
  RETURN v_count;
END $$;

-- افزونهٔ کدینگ بستهٔ صنفی روی کدینگ پایهٔ شرکت (RV-LEDGER-09؛ AccountService.apply_extension؛ Applier بستهٔ ۰۵):
-- فقط اگر قالب پایهٔ اعمال‌شدهٔ شرکت همان extends افزونه باشد. حساب‌ها و قواعد بُعد و نگاشت‌های نبوده افزوده می‌شوند؛
-- حساب هم‌کد باید هم‌شکل و فعال باشد و قاعدهٔ هم‌کلید (کلید، اولویت، شرط) باید به همان حساب اشاره کند، وگرنه کل اعمال برمی‌گردد.
-- اعمال دوبارهٔ همان نسخه بی‌اثر است (۰ برمی‌گرداند).
CREATE OR REPLACE FUNCTION ledger.apply_coa_extension(p_company_id uuid, p_code text, p_version integer)
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE v_tenant uuid := core.current_tenant_id(); tpl ledger.coa_template; cfg ledger.company_config; prev ledger.coa_extension_applied;
        ta record; ex ledger.account; pa ledger.account; v_parent uuid; v_id uuid; v_acc integer := 0; v_rules integer := 0;
        d record; v_type uuid; r record; v_target uuid; v_existing uuid; v_active boolean;
BEGIN
  IF v_tenant IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TENANT_CONTEXT', 'tenant context is required'); END IF;
  SELECT * INTO tpl FROM ledger.coa_template WHERE code = p_code AND version = p_version AND status = 'published';
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_NOT_FOUND', format('template %s v%s not found', p_code, p_version)); END IF;
  IF tpl.extends_code IS NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_NOT_EXTENSION', format('template %s is a base chart; use apply_coa_template', p_code));
  END IF;
  SELECT * INTO cfg FROM ledger.company_config WHERE tenant_id = v_tenant AND company_id = p_company_id;
  IF NOT FOUND OR (cfg.coa_template_code, cfg.coa_template_version) IS DISTINCT FROM (tpl.extends_code, tpl.extends_version) THEN
    PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_BASE_MISMATCH',
      format('extension %s requires base chart %s v%s', p_code, tpl.extends_code, tpl.extends_version));
  END IF;
  SELECT * INTO prev FROM ledger.coa_extension_applied
   WHERE tenant_id = v_tenant AND company_id = p_company_id AND template_code = p_code;
  IF FOUND THEN
    IF prev.template_version = p_version THEN RETURN 0; END IF;
    PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_EXTENSION_APPLIED',
      format('extension %s v%s is already applied; a version upgrade is a pack migration', p_code, prev.template_version));
  END IF;
  FOR ta IN SELECT * FROM ledger.coa_template_account
             WHERE template_code = p_code AND template_version = p_version ORDER BY level, code LOOP
    SELECT * INTO ex FROM ledger.account WHERE tenant_id = v_tenant AND company_id = p_company_id AND code = ta.code;
    IF FOUND THEN
      SELECT * INTO pa FROM ledger.account WHERE tenant_id = v_tenant AND id = ex.parent_id;
      IF ex.kind <> ta.kind OR ex.account_type <> ta.account_type OR ex.level <> ta.level
         OR pa.code IS DISTINCT FROM ta.parent_code THEN
        PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_CONFLICT', format('account %s exists with a different shape', ta.code));
      END IF;
      IF NOT ex.is_active THEN
        PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_CONFLICT', format('account %s exists but is inactive', ta.code));
      END IF;
      CONTINUE;
    END IF;
    v_parent := NULL;
    IF ta.parent_code IS NOT NULL THEN
      SELECT id, is_active INTO v_parent, v_active FROM ledger.account
       WHERE tenant_id = v_tenant AND company_id = p_company_id AND code = ta.parent_code;
      IF v_parent IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_PARENT', format('parent %s missing', ta.parent_code)); END IF;
      IF NOT v_active THEN
        PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_CONFLICT', format('parent %s of account %s is inactive', ta.parent_code, ta.code));
      END IF;
    END IF;
    INSERT INTO ledger.account (tenant_id, company_id, parent_id, level, code, name, name_en, kind, account_type, nature, role, tags,
                                posting_policy, allowed_source_modules, subledger_kind, currency_policy, revalue_fx, branch_rule)
    VALUES (v_tenant, p_company_id, v_parent, ta.level, ta.code, ta.name_fa, ta.name_en, ta.kind, ta.account_type, ta.nature, ta.role,
            ta.tags, ta.posting_policy, ta.allowed_source_modules, ta.subledger_kind, ta.currency_policy, ta.revalue_fx, ta.branch_rule)
    RETURNING id INTO v_id;
    v_acc := v_acc + 1;
    FOR d IN SELECT key, value #>> '{}' AS req FROM jsonb_each(ta.dimension_rules) LOOP
      SELECT id INTO v_type FROM ledger.dimension_type WHERE tenant_id = v_tenant AND code = d.key;
      IF v_type IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_DIM_TYPE_MISSING', format('dimension type %s not provisioned', d.key)); END IF;
      INSERT INTO ledger.account_dimension_rule (tenant_id, account_id, dimension_type_id, requirement) VALUES (v_tenant, v_id, v_type, d.req);
    END LOOP;
  END LOOP;
  FOR r IN SELECT * FROM ledger.coa_template_posting_rule
            WHERE template_code = p_code AND template_version = p_version ORDER BY posting_key, priority LOOP
    SELECT id, is_active INTO v_target, v_active FROM ledger.account
     WHERE tenant_id = v_tenant AND company_id = p_company_id AND code = r.account_code;
    IF v_target IS NULL THEN PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_PARENT', format('mapped account %s missing', r.account_code)); END IF;
    IF NOT v_active THEN   -- نگاشت روی آن نخستین سند این کلید را رد می‌کرد
      PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_CONFLICT', format('mapped account %s of %s is inactive', r.account_code, r.posting_key));
    END IF;
    SELECT pr.account_id INTO v_existing FROM ledger.posting_rule pr
     WHERE pr.tenant_id = v_tenant AND pr.company_id = p_company_id AND pr.posting_key = r.posting_key AND pr.is_active
       AND pr.priority = r.priority AND pr.conditions = r.conditions;
    IF FOUND THEN
      IF v_existing <> v_target THEN
        PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_CONFLICT',
          format('company already maps %s (priority %s, %s) to another account', r.posting_key, r.priority, r.conditions));
      END IF;
      CONTINUE;
    END IF;
    INSERT INTO ledger.posting_rule (tenant_id, company_id, posting_key, priority, conditions, account_id)
    VALUES (v_tenant, p_company_id, r.posting_key, r.priority, r.conditions, v_target);
    v_rules := v_rules + 1;
  END LOOP;
  INSERT INTO ledger.coa_extension_applied (tenant_id, company_id, template_code, template_version, accounts_added, rules_added)
  VALUES (v_tenant, p_company_id, p_code, p_version, v_acc, v_rules);
  RETURN v_acc + v_rules;
END $$;

-- ---------- D3-7: سرفصل کامل و توقف پیشاپیش (نه شکست هنگام ثبت) ----------
-- کلیدهایی که شرکت از p_on به بعد برایشان «نگاشت پیش‌فرض قابل‌ثبت» ندارد = کار راه‌اندازی (MappingService.readiness، چک‌لیست
-- راه‌اندازی، پیش‌شرط شروع هر عملیات ماژول). نگاشت پیش‌فرض = قاعدهٔ فعال بی‌شرط (conditions = '{}')؛ قاعدهٔ شرط‌دار جای آن را نمی‌گیرد.
-- دامنه: p_keys اگر داده شود (کلیدهای یک عملیات)؛ وگرنه is_required ∪ کلیدهای ماژول‌های p_modules، یا اگر p_modules تهی است
-- company_config.mapped_modules (هر دو NULL = همهٔ کاتالوگ). problem:
--   unmapped              : هیچ قاعدهٔ بی‌شرطی خود p_on را نمی‌پوشاند (detail = p_on)
--   mapping_gap           : پوشش پس از پایان اعتبار قاعده‌ای قطع می‌شود (detail = نخستین روز بی‌نگاشت)
--   account_inactive / account_not_postable / account_type_mismatch : حساب مقصدِ قاعدهٔ بی‌شرطِ معتبر از p_on به بعد غیرفعال است،
--                           برگ نیست یا نوعش با کلید نمی‌خواند (detail = کد حساب)
CREATE OR REPLACE FUNCTION ledger.mapping_gaps(p_company_id uuid, p_on date DEFAULT current_date,
                                               p_keys text[] DEFAULT NULL, p_modules text[] DEFAULT NULL)
RETURNS TABLE (posting_key text, owner_module text, problem text, detail text)
LANGUAGE sql STABLE AS $$
  WITH cfg AS (
    SELECT COALESCE(p_modules, (SELECT c.mapped_modules FROM ledger.company_config c WHERE c.company_id = p_company_id)) AS mods
  ),
  k AS (
    SELECT pk.key, pk.owner_module, pk.expected_account_types FROM ledger.posting_key pk CROSS JOIN cfg
     WHERE CASE WHEN p_keys IS NOT NULL THEN pk.key = ANY (p_keys)
                ELSE pk.is_required OR cfg.mods IS NULL OR pk.owner_module = ANY (cfg.mods) END
  ),
  u AS (
    SELECT r.posting_key, r.valid_from, r.valid_to, a.code, a.is_active, a.kind, a.account_type
      FROM ledger.posting_rule r JOIN ledger.account a ON a.tenant_id = r.tenant_id AND a.id = r.account_id
     WHERE r.company_id = p_company_id AND r.is_active AND r.conditions = '{}'::jsonb AND r.valid_to >= p_on
       AND r.posting_key IN (SELECT k.key FROM k)
  )
  SELECT k.key, k.owner_module, 'unmapped'::text, p_on::text FROM k
   WHERE NOT EXISTS (SELECT 1 FROM u WHERE u.posting_key = k.key AND p_on BETWEEN u.valid_from AND u.valid_to)
  UNION ALL
  SELECT k.key, k.owner_module, 'mapping_gap', min(u.valid_to + 1)::text FROM k JOIN u ON u.posting_key = k.key
   WHERE u.valid_to < DATE '9999-12-31'
     AND NOT EXISTS (SELECT 1 FROM u u2 WHERE u2.posting_key = k.key AND u.valid_to + 1 BETWEEN u2.valid_from AND u2.valid_to)
   GROUP BY k.key, k.owner_module
  UNION ALL
  SELECT k.key, k.owner_module,
         CASE WHEN NOT u.is_active THEN 'account_inactive' WHEN u.kind <> 'posting' THEN 'account_not_postable'
              ELSE 'account_type_mismatch' END, u.code
    FROM k JOIN u ON u.posting_key = k.key
   WHERE NOT u.is_active OR u.kind <> 'posting'
      OR (cardinality(k.expected_account_types) > 0 AND NOT (u.account_type = ANY (k.expected_account_types)))
   ORDER BY 1, 3, 4
$$;

-- نگهبان D3-7 (deferred): هیچ تغییری کلیدی از دامنهٔ شرکت (is_required ∪ mapped_modules) را بی‌نگاشت پیش‌فرض نمی‌گذارد —
-- حذف، غیرفعال کردن یا پایان اعتبار قاعدهٔ بی‌شرط؛ غیرفعال، گروه یا هم‌نوع‌نبودن حساب مقصد؛ گسترش mapped_modules به ماژولی
-- که کلیدش نگاشت ندارد. جایگزینی در همان تراکنش (پایان قاعدهٔ قدیم + قاعدهٔ تازه) مجاز است. تاریخ سنجش: آغاز قدیمی‌ترین سال
-- open/closing شرکت (ثبت گذشته‌تاریخ در سال باز هم نباید هنگام ثبت بشکند)، یا امروز. شرکت بی‌پیکربندی (کدینگ راه‌نیفتاده) آزاد است.
-- نوع حساب برای قاعدهٔ شرط‌دار هم سنجیده می‌شود: تغییر نوع حسابِ مقصد مثل نوشتن قاعده روی حساب ناهم‌نوع است.
CREATE OR REPLACE FUNCTION ledger.mapping_required_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_tenant uuid; v_company uuid; v_keys text[]; v_from date; v_gaps text; cfg ledger.company_config;
BEGIN
  IF TG_TABLE_NAME = 'posting_rule' THEN
    v_tenant := OLD.tenant_id; v_company := OLD.company_id;
  ELSE
    v_tenant := NEW.tenant_id; v_company := NEW.company_id;
  END IF;
  PERFORM ledger.assert_tenant_context(v_tenant);
  -- همهٔ سنجش‌های یک شرکت پشت این قفل‌اند: دو نفر که هر کدام یکی از دو قاعدهٔ یک کلید را پایان می‌دهند، یا یکی حساب را غیرفعال
  -- می‌کند و دیگری قاعده را روی همان حساب می‌برد، یکی‌یکی سنجیده می‌شوند و دومی نتیجهٔ اولی را می‌بیند.
  SELECT * INTO cfg FROM ledger.company_config c WHERE c.tenant_id = v_tenant AND c.company_id = v_company FOR NO KEY UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF TG_TABLE_NAME = 'posting_rule' THEN
    v_keys := ARRAY[OLD.posting_key];
  ELSIF TG_TABLE_NAME = 'account' THEN
    -- نوع حساب برای هر قاعدهٔ فعال، شرط‌دار هم (INV-LED-36): همان سنجش posting_rule_guard، وقتی حساب عوض می‌شود نه قاعده
    SELECT format('key %s expects %s, account is %s', k.key, k.expected_account_types, a.account_type) INTO v_gaps
      FROM ledger.posting_rule r
      JOIN ledger.account a ON a.tenant_id = r.tenant_id AND a.id = r.account_id
      JOIN ledger.posting_key k ON k.key = r.posting_key
     WHERE r.tenant_id = NEW.tenant_id AND r.account_id = NEW.id AND r.is_active
       AND cardinality(k.expected_account_types) > 0 AND NOT (a.account_type = ANY (k.expected_account_types))
     ORDER BY k.key LIMIT 1;
    IF v_gaps IS NOT NULL THEN PERFORM ledger.raise_error('HK_LEDGER_MAPPING_ACCOUNT_TYPE', v_gaps); END IF;
    SELECT array_agg(DISTINCT r.posting_key) INTO v_keys FROM ledger.posting_rule r
     WHERE r.tenant_id = NEW.tenant_id AND r.account_id = NEW.id AND r.is_active AND r.conditions = '{}'::jsonb;
    IF v_keys IS NULL THEN RETURN NULL; END IF;
  END IF;
  IF v_keys IS NOT NULL THEN
    SELECT array_agg(pk.key) INTO v_keys FROM ledger.posting_key pk
     WHERE pk.key = ANY (v_keys) AND (pk.is_required OR cfg.mapped_modules IS NULL OR pk.owner_module = ANY (cfg.mapped_modules));
    IF v_keys IS NULL THEN RETURN NULL; END IF;     -- کلید بیرون از دامنهٔ شرکت (ماژول فعال‌نشده)
  END IF;
  SELECT LEAST(current_date, min(f.start_date)) INTO v_from FROM ledger.fiscal_year f
   WHERE f.tenant_id = v_tenant AND f.company_id = v_company AND f.status IN ('open','closing');
  SELECT string_agg(g.posting_key || ' (' || g.problem || ' ' || g.detail || ')', ', ' ORDER BY g.posting_key, g.problem) INTO v_gaps
    FROM ledger.mapping_gaps(v_company, v_from, v_keys, cfg.mapped_modules) g;
  IF v_gaps IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_MAPPING_REQUIRED',
      format('the change leaves company %s without a default account mapping (setup task) for: %s', v_company, v_gaps));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_mapping_required ON ledger.posting_rule;
CREATE CONSTRAINT TRIGGER trg_mapping_required AFTER UPDATE OR DELETE ON ledger.posting_rule
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.is_active AND OLD.conditions = '{}'::jsonb)
  EXECUTE FUNCTION ledger.mapping_required_verify();
DROP TRIGGER IF EXISTS trg_mapping_required ON ledger.account;
CREATE CONSTRAINT TRIGGER trg_mapping_required AFTER UPDATE OF is_active, kind, account_type ON ledger.account
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  WHEN ((OLD.is_active AND NOT NEW.is_active) OR OLD.kind IS DISTINCT FROM NEW.kind OR OLD.account_type IS DISTINCT FROM NEW.account_type)
  EXECUTE FUNCTION ledger.mapping_required_verify();
DROP TRIGGER IF EXISTS trg_mapping_required ON ledger.company_config;
CREATE CONSTRAINT TRIGGER trg_mapping_required AFTER UPDATE OF mapped_modules ON ledger.company_config
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.mapped_modules IS DISTINCT FROM NEW.mapped_modules)
  EXECUTE FUNCTION ledger.mapping_required_verify();

-- ---------- D3-4: تسعیر ارز پایان دوره در v1 (D-L17، §۵-۸) ----------
-- پیش‌نمایش قطعی FxService.revalue و همان محاسبه برای سنجش سند: برای هر کلید (حساب revalue_fx، شعبه، شش بُعد، ارز ≠ ارز پایهٔ
-- سال) در سالِ شامل p_as_of، ماندهٔ ارزی T و پایه B تا p_as_of (افتتاحیهٔ همان سال + همهٔ اسناد عادی؛ کلاس closing کنار؛
-- p_exclude_journal_id = سندِ خودِ تسعیر هنگام سنجش؛ بُعد ادغام‌شده با مقدار مؤثرش جمع می‌شود، پس تعدیل روی برنده می‌نشیند)، نرخ = rate_on(p_rate_type_id، ارز، پایه، p_as_of) با کهنگی ≤ max_staleness_days،
-- target = round_amount(T × نرخ، minor ارز پایه، fx_rounding_mode شرکت) و delta = target − B (مثبت = بدهکار = سود). فقط delta ≠ 0.
CREATE OR REPLACE FUNCTION ledger.fx_revaluation_preview(p_company_id uuid, p_as_of date, p_rate_type_id uuid,
                                                         p_exclude_journal_id uuid DEFAULT NULL)
RETURNS TABLE (account_id uuid, branch_id uuid, dim1_id uuid, dim2_id uuid, dim3_id uuid, dim4_id uuid, dim5_id uuid, dim6_id uuid,
               currency char(3), balance_txn numeric, balance_base numeric, rate numeric, target_base numeric, delta_base numeric)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE fy ledger.fiscal_year; v_minor smallint; v_mode text; v_stale smallint; r record; x record;
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year f WHERE f.company_id = p_company_id AND p_as_of BETWEEN f.start_date AND f.end_date;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_NO_FISCAL_YEAR', 'no fiscal year contains the date'); END IF;
  SELECT c.minor_unit INTO v_minor FROM ref.currency c WHERE c.code = fy.base_currency;
  v_mode := COALESCE((SELECT cc.fx_rounding_mode FROM ledger.company_config cc WHERE cc.company_id = p_company_id), 'half_up');
  SELECT t.max_staleness_days INTO v_stale FROM ledger.rate_type t WHERE t.id = p_rate_type_id;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_FX_RATE_MISSING', 'unknown rate type'); END IF;
  FOR r IN
    SELECT l.account_id AS acc, l.branch_id AS br,
           COALESCE(v1.merged_into_id, l.dim1_id) AS d1, COALESCE(v2.merged_into_id, l.dim2_id) AS d2,
           COALESCE(v3.merged_into_id, l.dim3_id) AS d3, COALESCE(v4.merged_into_id, l.dim4_id) AS d4,
           COALESCE(v5.merged_into_id, l.dim5_id) AS d5, COALESCE(v6.merged_into_id, l.dim6_id) AS d6, l.currency AS cur,
           sum(l.debit_txn - l.credit_txn) AS t, sum(l.debit_base - l.credit_base) AS b
      FROM ledger.journal_line l JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
      LEFT JOIN ledger.dimension_value v1 ON v1.tenant_id = l.tenant_id AND v1.id = l.dim1_id
      LEFT JOIN ledger.dimension_value v2 ON v2.tenant_id = l.tenant_id AND v2.id = l.dim2_id
      LEFT JOIN ledger.dimension_value v3 ON v3.tenant_id = l.tenant_id AND v3.id = l.dim3_id
      LEFT JOIN ledger.dimension_value v4 ON v4.tenant_id = l.tenant_id AND v4.id = l.dim4_id
      LEFT JOIN ledger.dimension_value v5 ON v5.tenant_id = l.tenant_id AND v5.id = l.dim5_id
      LEFT JOIN ledger.dimension_value v6 ON v6.tenant_id = l.tenant_id AND v6.id = l.dim6_id
     WHERE l.company_id = p_company_id AND l.fiscal_year_id = fy.id AND l.journal_date <= p_as_of
       AND l.entry_class <> 'closing' AND a.revalue_fx AND l.currency <> fy.base_currency
       AND (p_exclude_journal_id IS NULL OR l.journal_id <> p_exclude_journal_id)
     GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
    -- کلیدی که کاملاً صفر شده نرخ نمی‌خواهد: ارزی که دیگر در دفتر نیست جلو تسعیر بقیه را نمی‌گیرد
    HAVING sum(l.debit_txn - l.credit_txn) <> 0 OR sum(l.debit_base - l.credit_base) <> 0
     ORDER BY 9, 1, 2, 3, 4, 5, 6, 7, 8
  LOOP
    SELECT o.rate, o.rate_date INTO x FROM ledger.rate_on(p_rate_type_id, r.cur, fy.base_currency, p_as_of) o;
    IF x.rate IS NULL OR p_as_of - x.rate_date > v_stale THEN
      PERFORM ledger.raise_error('HK_LEDGER_FX_RATE_MISSING',
        format('no %s rate within %s days before %s (last: %s)', r.cur, v_stale, p_as_of, COALESCE(x.rate_date::text, 'none')));
    END IF;
    account_id := r.acc; branch_id := r.br; dim1_id := r.d1; dim2_id := r.d2; dim3_id := r.d3; dim4_id := r.d4; dim5_id := r.d5;
    dim6_id := r.d6; currency := r.cur; balance_txn := r.t; balance_base := r.b; rate := x.rate;
    target_base := ledger.round_amount(r.t * x.rate, v_minor, v_mode);
    delta_base := target_base - r.b;
    IF delta_base <> 0 THEN RETURN NEXT; END IF;
  END LOOP;
END $$;

-- سنجش اجرای تسعیر (deferred، در commit): سند fx_revaluation همان اجرا (تاریخ = as_of = پایان دورهٔ اجرا؛ برگشت روز بعد) هر کلید
-- را دقیقاً به target می‌رساند: سطرهای base_adjustment روی کلیدهای revalue_fx = delta پیش‌نمایش (بی خود سند)؛ هر سطر دیگر فقط کلید
-- ledger.fx.unrealized_gain (بستانکار) یا unrealized_loss (بدهکار) به ارز پایه، با Σ سود = Σ delta مثبت و Σ زیان = Σ |delta منفی|؛
-- snapshot نرخ = rate_on هر ارز. سند برگشت (یک بار) آینهٔ همان سند در reversal_date است؛ ابطال اجرا = سند ابطال‌شده.
CREATE OR REPLACE FUNCTION ledger.fx_revaluation_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE j ledger.journal; rv ledger.journal; v_end date; v_bad text; v_gain numeric; v_loss numeric; v_pos numeric; v_neg numeric;
BEGIN
  PERFORM ledger.assert_tenant_context(NEW.tenant_id);
  SELECT * INTO j FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_id;
  IF NEW.status = 'voided' THEN
    IF j.status IS DISTINCT FROM 'voided' THEN
      PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION', 'a revaluation run is voided only together with its journal');
    END IF;
    RETURN NULL;
  END IF;
  SELECT p.end_date INTO v_end FROM ledger.fiscal_period p WHERE p.tenant_id = NEW.tenant_id AND p.id = NEW.period_id;
  IF j.id IS NULL OR j.journal_type <> 'fx_revaluation' OR j.status = 'voided' OR j.journal_date <> NEW.as_of_date
     OR NEW.as_of_date <> v_end OR NEW.reversal_date IS DISTINCT FROM NEW.as_of_date + 1 THEN
    PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION',
      'a revaluation run points at its own fx_revaluation journal dated at the end of its period, reversed the next day');
  END IF;
  IF NEW.reversal_journal_id IS NOT NULL THEN
    SELECT * INTO rv FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.reversal_journal_id;
    IF rv.journal_type IS DISTINCT FROM 'fx_revaluation_reversal' OR rv.reversal_of_journal_id IS DISTINCT FROM NEW.journal_id
       OR rv.journal_date IS DISTINCT FROM NEW.reversal_date THEN
      PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION', 'the reversal must be the fx_revaluation_reversal of the run journal on reversal_date');
    END IF;
  END IF;
  IF TG_OP = 'UPDATE' THEN RETURN NULL; END IF;   -- محتوای اجرا و سند ثابت است (fx_revaluation_run_guard، تغییرناپذیری سند)
  SELECT string_agg(DISTINCT l.currency, ',') INTO v_bad
    FROM ledger.journal_line l
   WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id AND l.currency <> j.base_currency
     AND (NEW.rates_snapshot -> l.currency) IS DISTINCT FROM          -- مقایسهٔ عددی jsonb (600000 = 600000.000000000000)
         to_jsonb((SELECT o.rate FROM ledger.rate_on(NEW.rate_type_id, l.currency, j.base_currency, NEW.as_of_date) o));
  IF v_bad IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION', format('rates_snapshot differs from the %s rate on %s for: %s',
      'run rate type', NEW.as_of_date, v_bad));
  END IF;
  WITH p AS (
    SELECT * FROM ledger.fx_revaluation_preview(NEW.company_id, NEW.as_of_date, NEW.rate_type_id, j.id)
  ), jl AS (
    -- پیش‌نمایش مقدار مؤثر بُعد را می‌دهد؛ سطری که روی مقدار ادغام‌شده نشسته باشد با آن نمی‌خواند و رد می‌شود
    SELECT l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
           sum(l.debit_base - l.credit_base) AS d
      FROM ledger.journal_line l JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
     WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id AND a.revalue_fx AND l.currency <> j.base_currency
       AND l.line_kind = 'base_adjustment'
     GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
  )
  SELECT string_agg(format('%s/%s: expected %s, journal %s', k.account_id, k.currency, k.expected, k.posted), '; ')
    INTO v_bad
    FROM (SELECT x.account_id, x.currency, sum(x.expected) AS expected, sum(x.posted) AS posted
            FROM (SELECT p.account_id, p.branch_id, p.dim1_id, p.dim2_id, p.dim3_id, p.dim4_id, p.dim5_id, p.dim6_id, p.currency,
                         p.delta_base AS expected, 0 AS posted FROM p
                  UNION ALL
                  SELECT jl.account_id, jl.branch_id, jl.dim1_id, jl.dim2_id, jl.dim3_id, jl.dim4_id, jl.dim5_id, jl.dim6_id, jl.currency,
                         0, jl.d FROM jl) x
           GROUP BY x.account_id, x.branch_id, x.dim1_id, x.dim2_id, x.dim3_id, x.dim4_id, x.dim5_id, x.dim6_id, x.currency) k
   WHERE k.expected <> k.posted;
  IF v_bad IS NOT NULL THEN
    PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION', 'revaluation lines do not bring the balances to the closing rate: ' || v_bad);
  END IF;
  IF EXISTS (SELECT 1 FROM ledger.journal_line l JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
              WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id
                AND NOT (a.revalue_fx AND l.currency <> j.base_currency AND l.line_kind = 'base_adjustment')
                AND NOT (l.currency = j.base_currency AND l.line_kind = 'normal'
                         AND ((l.posting_key IS NOT DISTINCT FROM 'ledger.fx.unrealized_gain' AND l.debit_base = 0)
                              OR (l.posting_key IS NOT DISTINCT FROM 'ledger.fx.unrealized_loss' AND l.credit_base = 0)))) THEN
    PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION',
      'other revaluation lines must be base-currency credits on ledger.fx.unrealized_gain or debits on ledger.fx.unrealized_loss');
  END IF;
  SELECT COALESCE(sum(l.credit_base) FILTER (WHERE l.posting_key = 'ledger.fx.unrealized_gain'), 0),
         COALESCE(sum(l.debit_base) FILTER (WHERE l.posting_key = 'ledger.fx.unrealized_loss'), 0)
    INTO v_gain, v_loss
    FROM ledger.journal_line l WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id AND l.currency = j.base_currency;
  SELECT COALESCE(sum(l.debit_base), 0), COALESCE(sum(l.credit_base), 0) INTO v_pos, v_neg
    FROM ledger.journal_line l WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id AND l.line_kind = 'base_adjustment';
  IF v_gain <> v_pos OR v_loss <> v_neg THEN
    PERFORM ledger.raise_error('HK_LEDGER_FX_REVALUATION',
      format('unrealized gain %s / loss %s must equal the upward %s / downward %s adjustments', v_gain, v_loss, v_pos, v_neg));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_verify ON ledger.fx_revaluation_run;
CREATE CONSTRAINT TRIGGER trg_verify AFTER INSERT OR UPDATE ON ledger.fx_revaluation_run
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION ledger.fx_revaluation_verify();

-- =====================================================================
-- ۱۶. سطل‌های مانده: فشرده‌سازی، بازسازی، راستی‌آزمایی
-- =====================================================================
CREATE OR REPLACE FUNCTION ledger.compact_balance_buckets(p_company_id uuid, p_period_id uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_tenant uuid := core.current_tenant_id(); n integer; v_fy uuid;
BEGIN
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'HK_LEDGER_TENANT_CONTEXT: tenant context is required' USING ERRCODE = 'P0001';
  END IF;
  SELECT p.fiscal_year_id INTO v_fy FROM ledger.fiscal_period p
   WHERE p.tenant_id = v_tenant AND p.company_id = p_company_id AND p.id = p_period_id;
  IF v_fy IS NULL THEN
    RAISE EXCEPTION 'HK_LEDGER_NO_PERIOD: period not found for this company' USING ERRCODE = 'P0001';
  END IF;
  -- همان قفل rebuild_balance_buckets (هر دو به ازای شرکت و سال؛ RV-LEDGER-02): فشرده‌سازی و بازسازی هم‌زمان سریال می‌شوند
  -- و دستور بعدی snapshot تازه (پس از commit دیگری) می‌گیرد؛ وگرنه بازسازی ردیف‌های فشرده‌شدهٔ تازه را نمی‌دید و دوبار می‌شمرد.
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(
    'ledger.bucket:' || v_tenant::text || ':' || p_company_id::text || ':' || v_fy::text, 0));
  WITH victims AS (
    DELETE FROM ledger.balance_bucket b
     WHERE b.tenant_id = v_tenant AND b.company_id = p_company_id AND b.period_id = p_period_id
    RETURNING b.*
  ), ins AS (
    INSERT INTO ledger.balance_bucket (tenant_id, company_id, fiscal_year_id, period_id, account_id, entry_class, branch_id,
                                       dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                       debit_base, credit_base, debit_txn, credit_txn, line_count, is_compacted)
    SELECT v.tenant_id, v.company_id, v.fiscal_year_id, v.period_id, v.account_id, v.entry_class, v.branch_id,
           v.dim1_id, v.dim2_id, v.dim3_id, v.dim4_id, v.dim5_id, v.dim6_id, v.currency,
           sum(v.debit_base), sum(v.credit_base), sum(v.debit_txn), sum(v.credit_txn), sum(v.line_count), true
      FROM victims v
     GROUP BY v.tenant_id, v.company_id, v.fiscal_year_id, v.period_id, v.account_id, v.entry_class, v.branch_id,
              v.dim1_id, v.dim2_id, v.dim3_id, v.dim4_id, v.dim5_id, v.dim6_id, v.currency
    RETURNING 1
  )
  SELECT count(*) INTO n FROM ins;
  RETURN n;
END $$;
ALTER FUNCTION ledger.compact_balance_buckets(uuid, uuid) OWNER TO hk_ledger_definer;
COMMENT ON FUNCTION ledger.compact_balance_buckets(uuid, uuid) IS
  'HK_DEFINER_REVIEWED: 2026-11-17 section 03; sum-preserving compaction in one statement for the current tenant; fixed search_path; no dynamic SQL';

CREATE OR REPLACE FUNCTION ledger.rebuild_balance_buckets(p_company_id uuid, p_fiscal_year_id uuid)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_tenant uuid := core.current_tenant_id(); n integer;
BEGIN
  IF v_tenant IS NULL THEN
    RAISE EXCEPTION 'HK_LEDGER_TENANT_CONTEXT: tenant context is required' USING ERRCODE = 'P0001';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(
    'ledger.bucket:' || v_tenant::text || ':' || p_company_id::text || ':' || p_fiscal_year_id::text, 0));
  -- یک دستور = یک snapshot: سطرهای دیده‌شده دقیقاً همان‌هایی‌اند که سطل‌هایشان حذف می‌شود
  WITH del AS (
    DELETE FROM ledger.balance_bucket b
     WHERE b.tenant_id = v_tenant AND b.company_id = p_company_id AND b.fiscal_year_id = p_fiscal_year_id
    RETURNING 1
  ), ins AS (
    INSERT INTO ledger.balance_bucket (tenant_id, company_id, fiscal_year_id, period_id, account_id, entry_class, branch_id,
                                       dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
                                       debit_base, credit_base, debit_txn, credit_txn, line_count, is_compacted)
    SELECT l.tenant_id, l.company_id, l.fiscal_year_id, l.period_id, l.account_id, l.entry_class, l.branch_id,
           l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
           sum(l.debit_base), sum(l.credit_base), sum(l.debit_txn), sum(l.credit_txn), count(*), true
      FROM ledger.journal_line l
     WHERE l.tenant_id = v_tenant AND l.company_id = p_company_id AND l.fiscal_year_id = p_fiscal_year_id
     GROUP BY l.tenant_id, l.company_id, l.fiscal_year_id, l.period_id, l.account_id, l.entry_class, l.branch_id,
              l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency
    RETURNING 1
  )
  SELECT (SELECT count(*) FROM ins) INTO n FROM (SELECT count(*) FROM del) d;
  RETURN n;
END $$;
ALTER FUNCTION ledger.rebuild_balance_buckets(uuid, uuid) OWNER TO hk_ledger_definer;
COMMENT ON FUNCTION ledger.rebuild_balance_buckets(uuid, uuid) IS
  'HK_DEFINER_REVIEWED: 2026-11-17 section 03; rebuilds derived buckets of the current tenant from journal_line in one statement; fixed search_path; no dynamic SQL';

-- تفاوت سطل‌ها با سطرها (خالی = درست). شعبه و بُعد خالی با COALESCE کلید پیوند hash می‌شوند (IS NOT DISTINCT FROM نمی‌شود) تا
-- حسابی با ده‌ها هزار تفصیلی هر سطر را با همهٔ سطرهای دیگر همان حساب نسنجد
CREATE OR REPLACE FUNCTION ledger.verify_balance_buckets(p_company_id uuid, p_fiscal_year_id uuid)
RETURNS TABLE (period_id uuid, account_id uuid, entry_class text, currency char(3),
               line_debit numeric, bucket_debit numeric, line_credit numeric, bucket_credit numeric)
LANGUAGE sql STABLE AS $$
  WITH l AS (
    SELECT period_id, account_id, entry_class, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
           sum(debit_base) AS dr, sum(credit_base) AS cr, sum(debit_txn) AS tdr, sum(credit_txn) AS tcr, count(*) AS n
      FROM ledger.journal_line WHERE company_id = p_company_id AND fiscal_year_id = p_fiscal_year_id
     GROUP BY 1,2,3,4,5,6,7,8,9,10,11
  ), b AS (
    SELECT period_id, account_id, entry_class, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
           sum(debit_base) AS dr, sum(credit_base) AS cr, sum(debit_txn) AS tdr, sum(credit_txn) AS tcr, sum(line_count) AS n
      FROM ledger.balance_bucket WHERE company_id = p_company_id AND fiscal_year_id = p_fiscal_year_id
     GROUP BY 1,2,3,4,5,6,7,8,9,10,11
  )
  SELECT COALESCE(l.period_id, b.period_id), COALESCE(l.account_id, b.account_id), COALESCE(l.entry_class, b.entry_class),
         COALESCE(l.currency, b.currency), l.dr, b.dr, l.cr, b.cr
    FROM l FULL JOIN b
      ON (l.period_id, l.account_id, l.entry_class, l.currency) = (b.period_id, b.account_id, b.entry_class, b.currency)
     AND COALESCE(l.branch_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.branch_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim1_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim1_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim2_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim2_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim3_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim3_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim4_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim4_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim5_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim5_id, '00000000-0000-0000-0000-000000000000'::uuid)
     AND COALESCE(l.dim6_id, '00000000-0000-0000-0000-000000000000'::uuid) = COALESCE(b.dim6_id, '00000000-0000-0000-0000-000000000000'::uuid)
   WHERE l.dr IS DISTINCT FROM b.dr OR l.cr IS DISTINCT FROM b.cr OR l.tdr IS DISTINCT FROM b.tdr
      OR l.tcr IS DISTINCT FROM b.tcr OR l.n IS DISTINCT FROM b.n
$$;

-- =====================================================================
-- ۱۷. گزارش‌ها و راستی‌آزمایی‌ها (SECURITY INVOKER؛ RLS)
-- =====================================================================
-- تراز آزمایشی در سطح حساب معین/برگ: گردش ابتدای دوره (شامل افتتاحیه) و گردش طی دوره، به ارز پایه
CREATE OR REPLACE FUNCTION ledger.trial_balance(p_company_id uuid, p_from date, p_to date, p_include_closing boolean DEFAULT false)
RETURNS TABLE (account_id uuid, open_debit numeric, open_credit numeric, period_debit numeric, period_credit numeric)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE fy ledger.fiscal_year;
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year f WHERE f.company_id = p_company_id AND p_from BETWEEN f.start_date AND f.end_date;
  IF NOT FOUND OR p_to < p_from OR p_to > fy.end_date THEN
    PERFORM ledger.raise_error('HK_LEDGER_REPORT_RANGE', 'report range must lie inside one fiscal year');
  END IF;
  RETURN QUERY
  WITH pr AS (
    SELECT p.id,
           CASE WHEN p.end_date < p_from THEN 'before'
                WHEN p.start_date >= p_from AND p.end_date <= p_to THEN 'inside'
                WHEN p.start_date > p_to THEN 'after'
                ELSE 'partial' END AS pos
      FROM ledger.fiscal_period p WHERE p.fiscal_year_id = fy.id
  ), src AS (
    SELECT b.account_id AS acc, b.entry_class AS cls,
           CASE WHEN pr.pos = 'before' OR b.entry_class = 'opening' THEN 'open' ELSE 'period' END AS col,
           b.debit_base AS dr, b.credit_base AS cr
      FROM ledger.balance_bucket b JOIN pr ON pr.id = b.period_id
     WHERE b.company_id = p_company_id AND b.fiscal_year_id = fy.id AND pr.pos IN ('before','inside')
    UNION ALL
    SELECT l.account_id, l.entry_class,
           CASE WHEN l.journal_date < p_from OR l.entry_class = 'opening' THEN 'open' ELSE 'period' END,
           l.debit_base, l.credit_base
      FROM ledger.journal_line l JOIN pr ON pr.id = l.period_id
     WHERE l.company_id = p_company_id AND l.fiscal_year_id = fy.id AND pr.pos = 'partial' AND l.journal_date <= p_to
  )
  SELECT s.acc,
         COALESCE(sum(s.dr) FILTER (WHERE s.col = 'open'), 0), COALESCE(sum(s.cr) FILTER (WHERE s.col = 'open'), 0),
         COALESCE(sum(s.dr) FILTER (WHERE s.col = 'period'), 0), COALESCE(sum(s.cr) FILTER (WHERE s.col = 'period'), 0)
    FROM src s
   WHERE s.cls <> 'closing' OR p_include_closing
   GROUP BY s.acc;
END $$;

-- نیاکان هر حساب (شامل خودش)
CREATE OR REPLACE VIEW ledger.v_account_lineage WITH (security_invoker = true) AS
WITH RECURSIVE up AS (
  SELECT a.tenant_id, a.id AS account_id, a.id AS ancestor_id, a.level AS ancestor_level
    FROM ledger.account a
  UNION ALL
  SELECT up.tenant_id, up.account_id, p.parent_id, (p.level - 1)::smallint
    FROM up JOIN ledger.account p ON p.tenant_id = up.tenant_id AND p.id = up.ancestor_id
   WHERE p.parent_id IS NOT NULL
)
SELECT tenant_id, account_id, ancestor_id, ancestor_level FROM up;

-- تراز در سطح دلخواه (گروه/کل/معین/...): برگ‌های عمیق‌تر به نیای آن سطح جمع می‌شوند
CREATE OR REPLACE FUNCTION ledger.trial_balance_rollup(p_company_id uuid, p_from date, p_to date, p_level smallint,
                                                       p_include_closing boolean DEFAULT false)
RETURNS TABLE (account_id uuid, code text, name text, open_debit numeric, open_credit numeric, period_debit numeric, period_credit numeric)
LANGUAGE sql STABLE AS $$
  WITH tb AS (SELECT * FROM ledger.trial_balance(p_company_id, p_from, p_to, p_include_closing)),
  m AS (
    SELECT tb.*, COALESCE(lg.ancestor_id, tb.account_id) AS target
      FROM tb LEFT JOIN ledger.v_account_lineage lg ON lg.account_id = tb.account_id AND lg.ancestor_level = p_level
  )
  SELECT a.id, a.code, a.name, sum(m.open_debit), sum(m.open_credit), sum(m.period_debit), sum(m.period_credit)
    FROM m JOIN ledger.account a ON a.id = m.target
   GROUP BY a.id, a.code, a.name
$$;

-- تراز کل باید صفر باشد: ردیف خروجی = ناترازی (خالی = درست)
CREATE OR REPLACE FUNCTION ledger.check_trial_balance(p_company_id uuid, p_fiscal_year_id uuid)
RETURNS TABLE (period_id uuid, source text, total_debit numeric, total_credit numeric)
LANGUAGE sql STABLE AS $$
  SELECT l.period_id, 'lines', sum(l.debit_base), sum(l.credit_base) FROM ledger.journal_line l
   WHERE l.company_id = p_company_id AND l.fiscal_year_id = p_fiscal_year_id
   GROUP BY l.period_id HAVING sum(l.debit_base) <> sum(l.credit_base)
  UNION ALL
  SELECT b.period_id, 'buckets', sum(b.debit_base), sum(b.credit_base) FROM ledger.balance_bucket b
   WHERE b.company_id = p_company_id AND b.fiscal_year_id = p_fiscal_year_id
   GROUP BY b.period_id HAVING sum(b.debit_base) <> sum(b.credit_base)
  UNION ALL
  SELECT NULL, 'memo', sum(l.debit_base), sum(l.credit_base) FROM ledger.journal_line l
   WHERE l.company_id = p_company_id AND l.fiscal_year_id = p_fiscal_year_id AND l.is_memo
  HAVING sum(l.debit_base) <> sum(l.credit_base)
$$;

-- زنجیرهٔ سندهای دائم و پیوستگی شماره‌ها (خالی = سالم)
CREATE OR REPLACE FUNCTION ledger.verify_permanent_chain(p_fiscal_year_id uuid)
RETURNS TABLE (permanent_no integer, problem text)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE fy ledger.fiscal_year; j ledger.journal; v_prev bytea; v_expected integer := 1;
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year WHERE id = p_fiscal_year_id;
  v_prev := ledger.chain_genesis(fy.company_id, fy.id);
  FOR j IN SELECT * FROM ledger.journal x WHERE x.company_id = fy.company_id AND x.fiscal_year_id = fy.id AND x.status = 'permanent'
            ORDER BY x.permanent_no LOOP
    IF j.permanent_no <> v_expected THEN
      permanent_no := v_expected; problem := 'gap'; RETURN NEXT; v_expected := j.permanent_no;
    END IF;
    IF j.chain_prev_hash IS DISTINCT FROM v_prev THEN
      permanent_no := j.permanent_no; problem := 'broken_link'; RETURN NEXT;
    END IF;
    IF j.chain_hash IS DISTINCT FROM sha256(j.chain_prev_hash || convert_to(ledger.journal_canonical(j), 'UTF8')) THEN
      permanent_no := j.permanent_no; problem := 'content_hash_mismatch'; RETURN NEXT;
    END IF;
    v_prev := j.chain_hash; v_expected := v_expected + 1;
  END LOOP;
  IF fy.last_permanent_no <> v_expected - 1 OR (fy.last_permanent_no > 0 AND fy.chain_head_hash IS DISTINCT FROM v_prev) THEN
    permanent_no := fy.last_permanent_no; problem := 'head_mismatch'; RETURN NEXT;
  END IF;
END $$;

-- تطبیق حساب‌های کنترلی با زیردفترهای ثبت‌شده (خالی = برابر). ستون problem:
--   'difference'   : ماندهٔ GL (به بُعد مؤثر و ارز) ≠ ماندهٔ زیردفتر؛
--   'no_subledger' : حساب کنترلی‌ای که برای subledger_kind آن تابع زیردفتری ثبت یا نصب نشده (RV-LEDGER-13؛ سناریوی مرزی ۱۷).
-- بازهٔ GL (RV-LEDGER-12): سالِ شامل as_of، و تا وقتی افتتاحیهٔ آن ثبت نشده (opening_state ≠ posted) سال‌های قبلی زنجیره هم؛
-- کلاس closing همیشه و افتتاحیهٔ سال‌های میانی (تکرار ماندهٔ سال قبل) کنار گذاشته می‌شوند. زیردفتر ماندهٔ تجمعی است.
-- تسعیر (RV-LEDGER-15): سند تسعیر و برگشت آن کنار گذاشته می‌شوند، مگر برگشتی که اصلش بیرون از بازه است: افتتاحیهٔ داخل
-- بازه ماندهٔ تسعیرشدهٔ سال قبل را آورده و همان برگشت اثر تسعیر را خنثی می‌کند.
DROP FUNCTION IF EXISTS ledger.check_control_accounts(uuid, date);
CREATE FUNCTION ledger.check_control_accounts(p_company_id uuid, p_as_of date)
RETURNS TABLE (subledger_kind text, account_id uuid, dim_value_id uuid, currency char(3),
               gl_base numeric, sub_base numeric, gl_txn numeric, sub_txn numeric, problem text)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE s ledger.subledger_source; fy ledger.fiscal_year; y ledger.fiscal_year; v_years uuid[]; v_dim text;
BEGIN
  SELECT * INTO fy FROM ledger.fiscal_year f WHERE f.company_id = p_company_id AND p_as_of BETWEEN f.start_date AND f.end_date;
  IF NOT FOUND THEN PERFORM ledger.raise_error('HK_LEDGER_NO_FISCAL_YEAR', 'no fiscal year contains the date'); END IF;
  v_years := ARRAY[fy.id]; y := fy;
  WHILE y.previous_year_id IS NOT NULL AND y.opening_state <> 'posted' LOOP
    SELECT * INTO y FROM ledger.fiscal_year f WHERE f.tenant_id = fy.tenant_id AND f.id = y.previous_year_id;
    v_years := y.id || v_years;
  END LOOP;
  -- y = نخستین سال بازه؛ افتتاحیهٔ همین سال ماندهٔ پیش از بازه را می‌آورد
  RETURN QUERY
    SELECT a.subledger_kind, a.id, NULL::uuid, NULL::char(3), NULL::numeric, NULL::numeric, NULL::numeric, NULL::numeric, 'no_subledger'::text
      FROM ledger.account a
      LEFT JOIN ledger.subledger_source ss ON ss.subledger_kind = a.subledger_kind
     WHERE a.company_id = p_company_id AND a.subledger_kind IS NOT NULL
       AND (ss.subledger_kind IS NULL OR to_regprocedure(ss.balance_function || '(uuid,date)') IS NULL)
     ORDER BY a.subledger_kind, a.code;
  FOR s IN SELECT * FROM ledger.subledger_source x
            WHERE to_regprocedure(x.balance_function || '(uuid,date)') IS NOT NULL ORDER BY x.subledger_kind LOOP
    v_dim := CASE WHEN s.dim_slot IS NULL THEN 'NULL::uuid'
                  ELSE format('(SELECT COALESCE(dv.merged_into_id, dv.id) FROM ledger.dimension_value dv WHERE dv.tenant_id = l.tenant_id AND dv.id = l.dim%s_id)', s.dim_slot) END;
    RETURN QUERY EXECUTE format($q$
      WITH gl AS (
        SELECT l.account_id AS acc, %1$s AS dim, l.currency AS cur,
               sum(l.debit_base - l.credit_base) AS base, sum(l.debit_txn - l.credit_txn) AS txn
          FROM ledger.journal_line l
          JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
          JOIN ledger.journal j ON j.tenant_id = l.tenant_id AND j.id = l.journal_id
          JOIN ledger.journal_type jt ON jt.code = j.journal_type
          LEFT JOIN ledger.journal o ON o.tenant_id = j.tenant_id AND o.id = j.reversal_of_journal_id
         WHERE l.company_id = $1 AND l.fiscal_year_id = ANY ($3) AND l.journal_date <= $2 AND a.subledger_kind = $4
           AND l.entry_class <> 'closing'
           AND NOT (l.entry_class = 'opening' AND l.fiscal_year_id <> $6)
           AND (NOT jt.excluded_from_subledger_check
                OR (j.journal_type = 'fx_revaluation_reversal' AND o.fiscal_year_id <> ALL ($3)))
         GROUP BY 1, 2, 3
      ), sub AS (
        SELECT x.account_id AS acc, x.dim_value_id AS dim, x.currency AS cur, sum(x.balance_base) AS base, sum(x.balance_txn) AS txn
          FROM %2$s($1, $2) x GROUP BY 1, 2, 3
      )
      SELECT $4::text, COALESCE(gl.acc, sub.acc), COALESCE(gl.dim, sub.dim), COALESCE(gl.cur, sub.cur)::char(3),
             gl.base, sub.base, gl.txn, sub.txn, 'difference'::text
        FROM gl FULL JOIN sub ON gl.acc = sub.acc AND gl.cur = sub.cur
                             AND COALESCE(gl.dim, '00000000-0000-0000-0000-000000000000') = COALESCE(sub.dim, '00000000-0000-0000-0000-000000000000')
       WHERE COALESCE(gl.base, 0) <> COALESCE(sub.base, 0)
          OR ($5 AND COALESCE(gl.txn, 0) <> COALESCE(sub.txn, 0))
    $q$, v_dim, s.balance_function)
    USING p_company_id, p_as_of, v_years, s.subledger_kind, s.compare_txn, y.id;
  END LOOP;
END $$;

-- بستن سال (خالی = درست):
--   temporary_account_not_closed : حساب درآمد/هزینه پیش از اختتامیه (به‌جز اسناد بستنِ باطل‌شده و آینه‌شان؛ RV-LEDGER-05) صفر نیست
--   balance_not_closed / txn_balance_not_closed : پس از اختتامیه ماندهٔ پایه / ارزی کلیدی (حساب، شعبه، شش بُعد، ارز) صفر نیست
--                                                 (RV-LEDGER-16: تفکیک بُعد و ارز D-L11)
--   opening_mismatch : افتتاحیهٔ سال بعد ≠ −اختتامیه × conversion_factor اجرای بستن (ارز پایهٔ قدیم ↔ ارز پایهٔ سال بعد؛
--                      مبلغ ارزی سطر غیرپایه بی‌ضریب). با ضریب ≠ ۱ مدارا نیم واحد ارز پایهٔ جدید برای هر کلید است و سطرهای
--                      rounding افتتاحیه (تفاوت گرد به ledger.rounding) کنار گذاشته می‌شوند؛ با ضریب ۱ برابری دقیق.
CREATE OR REPLACE FUNCTION ledger.check_year_close(p_fiscal_year_id uuid)
RETURNS TABLE (problem text, account_id uuid, amount numeric)
LANGUAGE sql STABLE AS $$
  WITH fy AS (SELECT * FROM ledger.fiscal_year WHERE id = p_fiscal_year_id),
  nxt AS (SELECT n.* FROM ledger.fiscal_year n JOIN fy ON n.tenant_id = fy.tenant_id AND n.previous_year_id = fy.id),
  run AS (
    SELECT COALESCE((SELECT r.conversion_factor FROM ledger.year_close_run r JOIN fy ON r.tenant_id = fy.tenant_id AND r.fiscal_year_id = fy.id
                      WHERE r.status IN ('running','completed') LIMIT 1), 1)::numeric AS f,
           COALESCE((SELECT power(10::numeric, -c.minor_unit) / 2 FROM nxt JOIN ref.currency c ON c.code = nxt.base_currency), 0) AS half
  ),
  ln AS (
    SELECT l.*, a.account_type, j.journal_type, j.status AS jstatus
      FROM ledger.journal_line l JOIN fy ON l.tenant_id = fy.tenant_id AND l.fiscal_year_id = fy.id
      JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
      JOIN ledger.journal j ON j.tenant_id = l.tenant_id AND j.id = l.journal_id
  ),
  key_bal AS (
    SELECT account_id, account_type, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
           sum(debit_base - credit_base) AS b, sum(debit_txn - credit_txn) AS t,
           sum(debit_base - credit_base) FILTER (WHERE entry_class <> 'closing'
              OR (journal_type IN ('closing_pl','closing_re') AND jstatus <> 'voided')) AS b_pre,
           sum(debit_txn - credit_txn) FILTER (WHERE entry_class <> 'closing'
              OR (journal_type IN ('closing_pl','closing_re') AND jstatus <> 'voided')) AS t_pre
      FROM ln
     GROUP BY account_id, account_type, branch_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency
  ),
  close_bal AS (
    SELECT l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id,
           (l.currency = fy.base_currency) AS is_base,
           CASE WHEN l.currency = fy.base_currency THEN (SELECT nxt.base_currency FROM nxt) ELSE l.currency END AS open_cur,
           sum(l.debit_base - l.credit_base) AS b, sum(l.debit_txn - l.credit_txn) AS t
      FROM ln l CROSS JOIN fy
     WHERE l.journal_type = 'closing_balance' AND l.jstatus <> 'voided'
     GROUP BY 1,2,3,4,5,6,7,8,9,10
  ),
  open_bal AS (
    SELECT l.account_id, l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id, l.currency,
           (l.currency = nxt.base_currency) AS is_base,
           sum(l.debit_base - l.credit_base) AS b, sum(l.debit_txn - l.credit_txn) AS t
      FROM ledger.journal_line l JOIN nxt ON l.tenant_id = nxt.tenant_id AND l.fiscal_year_id = nxt.id
      JOIN ledger.journal j ON j.tenant_id = l.tenant_id AND j.id = l.journal_id
     WHERE j.journal_type = 'opening' AND j.status <> 'voided'
       AND (l.line_kind <> 'rounding' OR (SELECT f FROM run) = 1)
     GROUP BY 1,2,3,4,5,6,7,8,9,10
  ),
  -- گروه‌بندی، نه FULL JOIN: شعبه و بُعد خالی کلید پیوند hash نمی‌شوند و با صدهزار تفصیلی روی یک حساب، پیوند چند ساعت می‌کشید
  pair AS (
    SELECT c.account_id, c.branch_id, c.dim1_id, c.dim2_id, c.dim3_id, c.dim4_id, c.dim5_id, c.dim6_id, c.open_cur AS currency, c.is_base,
           c.b * run.f AS b, c.t * CASE WHEN c.is_base THEN run.f ELSE 1 END AS t
      FROM close_bal c CROSS JOIN run
    UNION ALL
    SELECT o.account_id, o.branch_id, o.dim1_id, o.dim2_id, o.dim3_id, o.dim4_id, o.dim5_id, o.dim6_id, o.currency, o.is_base, o.b, o.t
      FROM open_bal o
  ),
  om AS (
    SELECT p.account_id, sum(p.b) AS diff_b, sum(p.t) AS diff_t,
           CASE WHEN run.f = 1 THEN 0 ELSE run.half END AS tol_b,
           CASE WHEN run.f = 1 OR NOT bool_or(p.is_base) THEN 0 ELSE run.half END AS tol_t
      FROM pair p CROSS JOIN run
     GROUP BY p.account_id, p.branch_id, p.dim1_id, p.dim2_id, p.dim3_id, p.dim4_id, p.dim5_id, p.dim6_id, p.currency, run.f, run.half
  )
  SELECT 'temporary_account_not_closed', k.account_id, k.b_pre FROM key_bal k
   WHERE k.account_type IN ('income','expense') AND (COALESCE(k.b_pre, 0) <> 0 OR COALESCE(k.t_pre, 0) <> 0)
  UNION ALL
  SELECT 'balance_not_closed', k.account_id, k.b FROM key_bal k WHERE k.b <> 0
  UNION ALL
  SELECT 'txn_balance_not_closed', k.account_id, k.t FROM key_bal k WHERE k.t <> 0
  UNION ALL
  SELECT 'opening_mismatch', om.account_id, om.diff_b FROM om
   WHERE EXISTS (SELECT 1 FROM nxt) AND (abs(om.diff_b) > om.tol_b OR abs(om.diff_t) > om.tol_t)
$$;

-- انطباق حساب با انتخاب‌گر ردیف قالب گزارش
CREATE OR REPLACE FUNCTION ledger.account_matches(a ledger.account, sel jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT NOT (a.tags && COALESCE(ARRAY(SELECT jsonb_array_elements_text(sel->'exclude_tags')), '{}'))
     AND (   a.tags && COALESCE(ARRAY(SELECT jsonb_array_elements_text(sel->'tags_any')), '{}')
          OR COALESCE(a.role = ANY (ARRAY(SELECT jsonb_array_elements_text(sel->'roles'))), false)
          OR a.account_type = ANY (COALESCE(ARRAY(SELECT jsonb_array_elements_text(sel->'account_types')), '{}'))
          OR EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(sel->'code_ranges', '[]')) r
                      WHERE a.code BETWEEN r->>0 AND r->>1))
$$;

-- نگاشت حساب‌های برگ به ردیف‌های قالب (با اولویت نگاشت صریح شرکت)
CREATE OR REPLACE FUNCTION ledger.report_row_accounts(p_company_id uuid, p_template_code text, p_version integer)
RETURNS TABLE (row_code text, account_id uuid)
LANGUAGE sql STABLE AS $$
  SELECT m.row_code, m.account_id FROM ledger.report_account_map m
   WHERE m.company_id = p_company_id AND m.template_code = p_template_code AND m.template_version = p_version
  UNION ALL
  SELECT r.row_code, a.id
    FROM ledger.report_template_row r
    JOIN ledger.account a ON a.company_id = p_company_id AND a.kind = 'posting'
   WHERE r.template_code = p_template_code AND r.template_version = p_version AND r.row_type = 'accounts'
     AND ledger.account_matches(a, r.selector)
     AND NOT EXISTS (SELECT 1 FROM ledger.report_account_map m WHERE m.company_id = p_company_id
                       AND m.template_code = p_template_code AND m.template_version = p_version AND m.account_id = a.id)
$$;

-- پوشش قالب‌ها: هر حساب برگ غیرانتظامی دقیقاً یک بار در ردیف‌های «accounts» با مبنای غیر از opening
CREATE OR REPLACE FUNCTION ledger.report_coverage(p_company_id uuid, p_templates text[], p_versions integer[])
RETURNS TABLE (account_id uuid, code text, problem text, row_codes text[])
LANGUAGE sql STABLE AS $$
  WITH t AS (SELECT unnest(p_templates) AS code, unnest(p_versions) AS version),
  hits AS (
    SELECT ra.account_id, t.code || ':' || ra.row_code AS rc
      FROM t CROSS JOIN LATERAL ledger.report_row_accounts(p_company_id, t.code, t.version) ra
      JOIN ledger.report_template_row r ON r.template_code = t.code AND r.template_version = t.version AND r.row_code = ra.row_code
     WHERE r.balance_basis <> 'opening'
  )
  SELECT a.id, a.code, CASE WHEN count(h.rc) = 0 THEN 'unmapped' ELSE 'multi_mapped' END, array_remove(array_agg(h.rc), NULL)
    FROM ledger.account a LEFT JOIN hits h ON h.account_id = a.id
   WHERE a.company_id = p_company_id AND a.kind = 'posting' AND a.account_type <> 'memo'
   GROUP BY a.id, a.code
  HAVING count(h.rc) <> 1
$$;

-- ارزیابی قالب صورت مالی؛ مقدار هر ردیف = sign × Σ(بدهکار − بستانکار) با مبنای ردیف
CREATE OR REPLACE FUNCTION ledger.evaluate_statement(p_company_id uuid, p_template_code text, p_version integer,
                                                     p_from date, p_to date, p_include_closing boolean DEFAULT false)
RETURNS TABLE (row_code text, sort_order integer, label_fa text, value numeric, is_check_row boolean)
LANGUAGE plpgsql STABLE AS $$
#variable_conflict use_column
DECLARE r ledger.report_template_row; vals jsonb := '{}'; v numeric; term text[]; v_term numeric; v_tb jsonb;
BEGIN
  -- تراز یک‌باره: account_id → {o: ماندهٔ ابتدا, p: خالص طی دوره, t: نوع حساب}
  SELECT COALESCE(jsonb_object_agg(tb.account_id::text,
           jsonb_build_object('o', tb.open_debit - tb.open_credit, 'p', tb.period_debit - tb.period_credit, 't', a.account_type)), '{}')
    INTO v_tb
    FROM ledger.trial_balance(p_company_id, p_from, p_to, p_include_closing) tb
    JOIN ledger.account a ON a.id = tb.account_id;
  FOR r IN SELECT * FROM ledger.report_template_row x WHERE x.template_code = p_template_code AND x.template_version = p_version
            ORDER BY x.sort_order LOOP
    v := NULL;
    IF r.row_type IN ('accounts','pl_result') THEN
      SELECT COALESCE(sum(CASE r.balance_basis
                            WHEN 'closing'    THEN (e.value->>'o')::numeric + (e.value->>'p')::numeric
                            WHEN 'opening'    THEN (e.value->>'o')::numeric
                            ELSE (e.value->>'p')::numeric END), 0) * r.sign
        INTO v
        FROM jsonb_each(v_tb) e
       WHERE (r.row_type = 'pl_result' AND e.value->>'t' IN ('income','expense'))
          OR (r.row_type = 'accounts' AND e.key::uuid IN (
                SELECT ra.account_id FROM ledger.report_row_accounts(p_company_id, p_template_code, p_version) ra
                 WHERE ra.row_code = r.row_code));
    ELSIF r.row_type = 'formula' THEN
      v := 0;
      FOR term IN SELECT regexp_matches(regexp_replace(r.formula, '\s', '', 'g'), '([+-]?)([A-Z][A-Z0-9_]*)', 'g') LOOP
        IF NOT vals ? term[2] THEN
          PERFORM ledger.raise_error('HK_LEDGER_TEMPLATE_FORMULA', format('row %s references %s before it is computed', r.row_code, term[2]));
        END IF;
        v_term := (vals ->> term[2])::numeric;
        v := v + CASE WHEN term[1] = '-' THEN -v_term ELSE v_term END;
      END LOOP;
    END IF;
    IF v IS NOT NULL THEN vals := vals || jsonb_build_object(r.row_code, v); END IF;
    row_code := r.row_code; sort_order := r.sort_order; label_fa := r.label_fa; value := v; is_check_row := r.is_check_row;
    RETURN NEXT;
  END LOOP;
END $$;

-- =====================================================================
-- ۱۸. ویوهای منتشرشده (security_invoker)
-- =====================================================================
CREATE OR REPLACE VIEW ledger.v_journal_line WITH (security_invoker = true) AS
SELECT l.tenant_id, l.id AS line_id, l.journal_id, l.line_no, l.company_id, l.fiscal_year_id, l.period_id, l.journal_date,
       l.entry_class, j.journal_type, j.status, j.reference_no, j.reference_text, j.permanent_no, j.daily_no,
       j.description AS journal_description, j.source_module, j.source_doc_type, j.source_doc_id, j.source_doc_no,
       (EXISTS (SELECT 1 FROM ledger.journal r WHERE r.tenant_id = j.tenant_id AND r.reversal_of_journal_id = j.id
                  AND r.status <> 'voided')) AS is_reversed,
       l.account_id, a.code AS account_code, a.name AS account_name, a.account_type, l.is_memo,
       l.branch_id, l.dim1_id, l.dim2_id, l.dim3_id, l.dim4_id, l.dim5_id, l.dim6_id,
       l.currency, l.exchange_rate, l.debit_txn, l.credit_txn, l.debit_base, l.credit_base, l.line_kind,
       l.quantity, l.description, l.source_line_ref,
       -- کلید نگاشتی که حساب سطر از آن حل شد (05:CR-C16، RV-IT2-09)؛ ستون تازه همیشه در انتها (CREATE OR REPLACE VIEW)
       l.posting_key
  FROM ledger.journal_line l
  JOIN ledger.journal j ON j.tenant_id = l.tenant_id AND j.id = l.journal_id
  JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id;

-- مقدار مؤثر بعد پس از ادغام (برای گزارش و تطبیق)
CREATE OR REPLACE VIEW ledger.v_dimension_effective WITH (security_invoker = true) AS
SELECT v.tenant_id, v.id AS dim_value_id, COALESCE(v.merged_into_id, v.id) AS effective_id
  FROM ledger.dimension_value v;

CREATE OR REPLACE VIEW ledger.v_period_balance WITH (security_invoker = true) AS
SELECT tenant_id, company_id, fiscal_year_id, period_id, account_id, entry_class, branch_id,
       dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,
       sum(debit_base) AS debit_base, sum(credit_base) AS credit_base,
       sum(debit_txn) AS debit_txn, sum(credit_txn) AS credit_txn, sum(line_count) AS line_count
  FROM ledger.balance_bucket
 GROUP BY tenant_id, company_id, fiscal_year_id, period_id, account_id, entry_class, branch_id,
          dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency;

-- =====================================================================
-- ۱۹. دسترسی‌ها
-- =====================================================================
GRANT SELECT ON ledger.journal_type, ledger.posting_key, ledger.dimension_type_catalog, ledger.coa_template,
                ledger.coa_template_account, ledger.coa_template_posting_rule, ledger.subledger_source,
                ledger.report_template, ledger.report_template_row TO hk_app, hk_readonly;

GRANT SELECT, INSERT, UPDATE, DELETE ON ledger.rate_type, ledger.company_config, ledger.coa_level, ledger.dimension_type,
      ledger.dimension_value, ledger.account, ledger.account_dimension_rule, ledger.exchange_rate, ledger.posting_rule,
      ledger.journal_draft, ledger.journal_draft_line, ledger.recurring_journal, ledger.recurring_journal_line,
      ledger.report_account_map TO hk_app;
-- سال و دوره حذف‌شدنی نیستند (RV-LEDGER-19؛ 02:۱۳.۱۳)؛ تاریخچهٔ وضعیت دوره را فقط تریگر definer می‌نویسد (RV-LEDGER-24)
GRANT SELECT, INSERT, UPDATE ON ledger.fiscal_year, ledger.fiscal_period TO hk_app;
REVOKE DELETE ON ledger.fiscal_year, ledger.fiscal_period FROM hk_app;
GRANT SELECT, INSERT, DELETE ON ledger.period_module_lock TO hk_app;
GRANT SELECT ON ledger.period_status_event TO hk_app;
REVOKE INSERT, UPDATE, DELETE ON ledger.period_status_event FROM hk_app;
GRANT SELECT, INSERT ON ledger.journal_line, ledger.integrity_run, ledger.coa_extension_applied TO hk_app;
GRANT SELECT, INSERT ON ledger.journal TO hk_app;
GRANT UPDATE (status, permanent_no, daily_no, finalized_at, finalized_by, chain_prev_hash, chain_hash,
              reviewed_at, reviewed_by, void_reason) ON ledger.journal TO hk_app;
GRANT SELECT, INSERT, UPDATE ON ledger.year_close_run, ledger.fx_revaluation_run, ledger.eledger_export TO hk_app;
GRANT SELECT ON ledger.balance_bucket TO hk_app;
GRANT SELECT ON ledger.v_journal_line, ledger.v_period_balance, ledger.v_account_lineage, ledger.v_dimension_effective TO hk_app, hk_readonly;

GRANT SELECT ON ALL TABLES IN SCHEMA ledger TO hk_readonly;

-- نقش definer فقط آنچه سطل‌ها لازم دارند
GRANT SELECT, INSERT, DELETE ON ledger.balance_bucket TO hk_ledger_definer;
GRANT SELECT ON ledger.journal_line, ledger.fiscal_period TO hk_ledger_definer;
GRANT INSERT ON ledger.period_status_event TO hk_ledger_definer;
REVOKE ALL ON FUNCTION ledger.fiscal_period_history() FROM PUBLIC;

REVOKE ALL ON FUNCTION ledger.compact_balance_buckets(uuid, uuid), ledger.rebuild_balance_buckets(uuid, uuid),
                       ledger.bucket_from_lines() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ledger.compact_balance_buckets(uuid, uuid), ledger.rebuild_balance_buckets(uuid, uuid) TO hk_app;

-- =====================================================================
-- ۲۰. دادهٔ کاتالوگ
-- =====================================================================
INSERT INTO ledger.journal_type (code, entry_class, class_rank, origin, skip_line_rules, bypass_posting_policy, allows_base_only_lines,
                                 requires_input_unit, excluded_from_subledger_check, name_fa, introduced_in) VALUES
  ('manual',                  'regular', 1, 'manual', false, false, false, false, false, 'سند دستی', '1.0'),
  ('adjustment',              'regular', 1, 'manual', false, false, false, false, false, 'سند اصلاحی', '1.0'),
  ('prior_period_adjustment', 'regular', 1, 'manual', false, false, false, false, false, 'تعدیلات سنواتی', '1.0'),
  ('recurring',               'regular', 1, 'manual', false, false, false, false, false, 'سند تکرارشونده', '1.0'),
  ('module',                  'regular', 1, 'module', false, false, false, false, false, 'سند خودکار ماژول', '1.0'),
  ('fx_revaluation',          'regular', 1, 'system', false, true,  true,  false, true,  'تسعیر ارز', '1.0'),
  ('fx_revaluation_reversal', 'regular', 1, 'mirror', true,  true,  true,  false, true,  'برگشت تسعیر ارز', '1.0'),
  ('reversal',                'regular', 1, 'mirror', true,  true,  true,  false, false, 'سند برگشت (معکوس)', '1.0'),
  ('void',                    'regular', 1, 'mirror', true,  true,  true,  false, false, 'ابطال سند موقت', '1.0'),
  ('opening',                 'opening', 0, 'system', true,  true,  true,  false, false, 'سند افتتاحیه', '1.0'),
  ('opening_import',          'opening', 0, 'import', false, false, false, true,  false, 'افتتاحیهٔ ورودی (انتقال داده)', '1.0'),
  ('history_import',          'regular', 1, 'import', false, false, false, true,  false, 'سند منتقل‌شده از نرم‌افزار قبلی', '1.0'),
  ('closing_pl',              'closing', 2, 'system', true,  true,  true,  false, false, 'بستن حساب‌های موقت', '1.0'),
  ('closing_re',              'closing', 2, 'system', true,  true,  true,  false, false, 'انتقال سود و زیان به سود انباشته', '1.0'),
  ('closing_balance',         'closing', 2, 'system', true,  true,  true,  false, false, 'سند اختتامیه', '1.0')
ON CONFLICT (code) DO NOTHING;

INSERT INTO ledger.dimension_type_catalog (code, slot, owner_module, is_hierarchical, name_fa, introduced_in) VALUES
  ('party',        1, 'parties',  false, 'اشخاص',              '1.0'),
  ('bank_account', 1, 'treasury', false, 'حساب بانکی',          '1.0'),
  ('cash_box',     1, 'treasury', false, 'صندوق',               '1.0'),
  ('petty_cash',   1, 'treasury', false, 'تنخواه‌گردان',          '1.0'),
  -- پایانهٔ کارتخوان بانکی (treasury.card_terminal)، نه صندوق فروش pos.terminal (06:CR-T10/CR-T23: نام پیشین pos_terminal)
  ('card_terminal', 1, 'treasury', false, 'پایانهٔ کارتخوان',    '1.0'),
  -- payment_gateway را بخش ۰۶ هم با همین تعریف (ON CONFLICT DO NOTHING) ثبت می‌کند؛ این‌جا هم می‌آید تا حساب قالب
  -- «واسط درگاه» در زنجیرهٔ مستقل قاعدهٔ بُعد داشته باشد. نوع employee حذف شد (CR-05، CR-CMP-03): کارمند همان شخص است.
  ('payment_gateway', 1, 'treasury', false, 'درگاه پرداخت',     '1.0'),
  ('fixed_asset',  1, 'assets',   false, 'دارایی ثابت',         '1.0'),
  ('cost_center',  2, 'ledger',   true,  'مرکز هزینه',          '1.0'),
  ('project',      3, 'ledger',   true,  'پروژه',               '1.0')
ON CONFLICT (code) DO NOTHING;

INSERT INTO ledger.posting_key (key, owner_module, expected_account_types, is_required, name_fa, introduced_in) VALUES
  ('ledger.rounding',                  'ledger',    '{expense,income}',   true,  'تفاوت گرد کردن', '1.0'),
  ('ledger.fx.unrealized_gain',        'ledger',    '{income}',           false, 'سود تسعیر تحقق‌نیافته', '1.0'),
  ('ledger.fx.unrealized_loss',        'ledger',    '{expense}',          false, 'زیان تسعیر تحقق‌نیافته', '1.0'),
  ('ledger.fx.realized_gain',          'ledger',    '{income}',           false, 'سود تسعیر تحقق‌یافته', '1.0'),
  ('ledger.fx.realized_loss',          'ledger',    '{expense}',          false, 'زیان تسعیر تحقق‌یافته', '1.0'),
  ('ledger.income_summary',            'ledger',    '{equity}',           true,  'خلاصهٔ سود و زیان', '1.0'),
  ('ledger.retained_earnings',         'ledger',    '{equity}',           true,  'سود (زیان) انباشته', '1.0'),
  ('ledger.prior_period_adjustment',   'ledger',    '{equity}',           false, 'تعدیلات سنواتی', '1.0'),
  ('ledger.opening_balance_clearing',  'ledger',    '{asset,liability,equity}', false, 'حساب تراز افتتاحیه', '1.0'),
  ('ledger.suspense',                  'ledger',    '{asset,liability}',  false, 'حساب معلق', '1.0'),
  ('sales.revenue',                    'sales',     '{income}',           false, 'فروش', '1.0'),
  ('sales.returns',                    'sales',     '{income}',           false, 'برگشت از فروش', '1.0'),
  ('sales.discount',                   'sales',     '{income}',           false, 'تخفیفات فروش', '1.0'),
  ('sales.receivable',                 'sales',     '{asset}',            false, 'حساب‌های دریافتنی', '1.0'),
  ('sales.customer_advance',           'sales',     '{liability}',        false, 'پیش‌دریافت از مشتری', '1.0'),
  ('purchase.payable',                 'purchase',  '{liability}',        false, 'حساب‌های پرداختنی', '1.0'),
  ('purchase.supplier_advance',        'purchase',  '{asset}',            false, 'پیش‌پرداخت به تأمین‌کننده', '1.0'),
  ('purchase.expense',                 'purchase',  '{expense,asset}',    false, 'خرید خدمات/هزینه', '1.0'),
  ('tax.vat_payable',                  'tax',       '{liability}',        false, 'مالیات بر ارزش افزودهٔ فروش', '1.0'),
  ('tax.vat_receivable',               'tax',       '{asset}',            false, 'مالیات بر ارزش افزودهٔ خرید', '1.0'),
  ('inventory.asset',                  'inventory', '{asset}',            false, 'موجودی کالا', '1.0'),
  ('inventory.cogs',                   'inventory', '{expense}',          false, 'بهای تمام‌شدهٔ کالای فروش‌رفته', '1.0'),
  ('inventory.adjustment',             'inventory', '{expense,income}',   false, 'کسری و اضافی انبار', '1.0'),
  ('inventory.goods_in_transit',       'inventory', '{asset}',            false, 'کالای در راه', '1.0'),
  ('treasury.cash',                    'treasury',  '{asset}',            false, 'صندوق', '1.0'),
  ('treasury.bank',                    'treasury',  '{asset}',            false, 'بانک', '1.0'),
  ('treasury.petty_cash',              'treasury',  '{asset}',            false, 'تنخواه‌گردان', '1.0'),
  ('treasury.card_clearing',           'treasury',  '{asset}',            false, 'واسط کارتخوان', '1.0'),
  ('treasury.cheque_receivable',       'treasury',  '{asset}',            false, 'اسناد دریافتنی', '1.0'),
  ('treasury.cheque_in_collection',    'treasury',  '{asset}',            false, 'چک‌های در جریان وصول', '1.0'),
  ('treasury.cheque_payable',          'treasury',  '{liability}',        false, 'اسناد پرداختنی', '1.0'),
  ('treasury.bank_fee',                'treasury',  '{expense}',          false, 'کارمزد بانکی', '1.0'),
  ('treasury.guarantee_received',      'treasury',  '{memo}',             false, 'اسناد تضمینی دریافتی', '1.0'),
  ('treasury.guarantee_received_contra','treasury', '{memo}',             false, 'طرف اسناد تضمینی دریافتی', '1.0'),
  ('treasury.guarantee_given',         'treasury',  '{memo}',             false, 'اسناد تضمینی پرداختی', '1.0'),
  ('treasury.guarantee_given_contra',  'treasury',  '{memo}',             false, 'طرف اسناد تضمینی پرداختی', '1.0'),
  ('assets.cost',                      'assets',    '{asset}',            false, 'بهای تمام‌شدهٔ دارایی ثابت', '1.0'),
  ('assets.accumulated_depreciation',  'assets',    '{asset}',            false, 'استهلاک انباشته', '1.0'),
  ('assets.depreciation_expense',      'assets',    '{expense}',          false, 'هزینهٔ استهلاک', '1.0'),
  ('payroll.salary_expense',           'payroll',   '{expense}',          false, 'هزینهٔ حقوق و دستمزد', '1.0'),
  ('payroll.salary_payable',           'payroll',   '{liability}',        false, 'حقوق پرداختنی', '1.0'),
  ('payroll.insurance_payable',        'payroll',   '{liability}',        false, 'حق بیمهٔ پرداختنی', '1.0'),
  ('payroll.tax_payable',              'payroll',   '{liability}',        false, 'مالیات حقوق پرداختنی', '1.0'),
  ('payroll.employer_insurance_expense','payroll',   '{expense}',          false, 'حق بیمهٔ سهم کارفرما', '1.0'),
  -- کلیدهای جریان‌های v1 که بخش‌های ۰۵، ۰۶ و ۰۷ در فایل خود (با همین تعریف، ON CONFLICT DO NOTHING) ثبت می‌کنند؛ این‌جا هم
  -- می‌آیند تا قالب ir.general برایشان قاعدهٔ پیش‌فرض داشته باشد (RV-IT2-03، CR-T02، CR-T07، CR-CMP-03). تعریف هر کلید مال
  -- ماژول مالک است و هر دو نسخه باید برابر بمانند (آزمون یکپارچه C0).
  ('purchase.grni',                  'purchase',  '{liability}',        false, 'کالای دریافتی صورتحساب‌نشده', '1.0'),
  ('purchase.price_difference',      'purchase',  '{expense,income}',   false, 'تفاوت قیمت خرید', '1.0'),
  ('purchase.purchases',             'purchase',  '{expense}',          false, 'خرید کالا (حالت ادواری)', '1.0'),
  ('purchase.returns',               'purchase',  '{expense,income}',   false, 'برگشت از خرید (حالت ادواری)', '1.0'),
  ('purchase.discount',              'purchase',  '{expense,income}',   false, 'تخفیفات خرید (حالت ادواری)', '1.0'),
  ('purchase.landed_cost_clearing',  'purchase',  '{liability,asset}',  false, 'واسط هزینه‌های جانبی خرید', '1.0'),
  ('inventory.waste',                'inventory', '{expense}',          false, 'ضایعات کالا', '1.0'),
  ('inventory.internal_consumption', 'inventory', '{expense}',          false, 'مصرف داخلی کالا', '1.0'),
  ('sales.commission_expense',       'sales',     '{expense}',          false, 'هزینهٔ پورسانت فروش', '1.0'),
  ('sales.commission_payable',       'sales',     '{liability}',        false, 'پورسانت پرداختنی', '1.0'),
  ('sales.service_charge',           'sales',     '{income}',           false, 'حق سرویس (رستوران)', '1.0'),
  -- فروش اقساطی (05:CR-C17(1)، RV-X3-04): تعریف مال sales (30_commerce با همین تعریف)؛ حساب‌های اختصاصی و نگاشت مال ledger
  ('sales.installment_unearned',     'sales',     '{liability}',        false, 'درآمد اقساطی تحقق‌نیافته', '1.0'),
  ('sales.installment_income',       'sales',     '{income}',           false, 'درآمد فروش اقساطی', '1.0'),
  ('treasury.cheque_bounced',        'treasury',  '{asset}',            false, 'چک‌های برگشتی', '1.0'),
  ('treasury.cheque_receivable_lt',  'treasury',  '{asset}',            false, 'اسناد دریافتنی بلندمدت', '1.0'),
  ('treasury.cheque_payable_lt',     'treasury',  '{liability}',        false, 'اسناد پرداختنی بلندمدت', '1.0'),
  ('treasury.cheque_protest_cost',   'treasury',  '{expense,asset}',    false, 'هزینهٔ گواهی عدم پرداخت / واخواست', '1.0'),
  ('treasury.gateway_clearing',      'treasury',  '{asset}',            false, 'واسط درگاه پرداخت اینترنتی', '1.0'),
  ('treasury.cash_in_transit',       'treasury',  '{asset}',            false, 'وجوه در راه', '1.0'),
  ('treasury.cash_over_short',       'treasury',  '{expense,income}',   false, 'کسری و اضافهٔ صندوق', '1.0'),
  ('treasury.bank_interest_income',  'treasury',  '{income}',           false, 'سود سپردهٔ بانکی', '1.0'),
  ('treasury.unidentified_receipt',  'treasury',  '{liability}',        false, 'واریزهای نامشخص', '1.0'),
  -- سوخت مطالبات (06:CR-T17، RV-X2-06): کلید مال treasury، ولی فقط 20_ledger نگاشت قالب دارد پس این‌جا ثبت می‌شود.
  -- v2: treasury.doubtful_debt_allowance (ذخیرهٔ مطالبات مشکوک‌الوصول، کاهندهٔ دریافتنی).
  ('treasury.bad_debt_expense',      'treasury',  '{expense}',          false, 'هزینهٔ مطالبات سوخت‌شده', '1.0'),
  ('pos.tips_payable',               'pos',       '{liability}',        false, 'انعام پرداختنی به کارکنان', '1.0'),
  ('tax.vat_settlement',             'tax',       '{liability,asset}',  false, 'تسویهٔ مالیات بر ارزش افزوده', '1.0'),
  ('tax.other_tax_payable',          'tax',       '{liability}',        false, 'سایر مالیات‌ها و عوارض پرداختنی', '1.0'),
  ('tax.levy_payable',               'tax',       '{liability}',        false, 'سایر وجوه قانونی پرداختنی', '1.0'),
  ('tax.vat_input_nondeductible',    'tax',       '{expense}',          false, 'ارزش افزودهٔ خرید غیرقابل‌کسر', '1.0'),
  ('payroll.unemployment_insurance_expense','payroll', '{expense}',     false, 'بیمهٔ بیکاری سهم کارفرما', '1.0'),
  ('payroll.eidi_expense',           'payroll',   '{expense}',          false, 'هزینهٔ عیدی و پاداش', '1.0'),
  ('payroll.eidi_provision',         'payroll',   '{liability}',        false, 'ذخیرهٔ عیدی و پاداش', '1.0'),
  ('payroll.severance_expense',      'payroll',   '{expense}',          false, 'هزینهٔ مزایای پایان خدمت', '1.0'),
  ('payroll.severance_provision',    'payroll',   '{liability}',        false, 'ذخیرهٔ مزایای پایان خدمت', '1.0'),
  ('payroll.leave_expense',          'payroll',   '{expense}',          false, 'هزینهٔ مرخصی ذخیره', '1.0'),
  ('payroll.leave_provision',        'payroll',   '{liability}',        false, 'ذخیرهٔ مرخصی', '1.0'),
  ('payroll.employee_loan',          'payroll',   '{asset}',            false, 'وام کارکنان', '1.0'),
  ('payroll.employee_advance',       'payroll',   '{asset}',            false, 'مساعدهٔ کارکنان', '1.0'),
  ('payroll.other_deduction_payable','payroll',   '{liability}',        false, 'سایر کسورات پرداختنی', '1.0'),
  ('assets.acquisition_clearing',    'assets',    '{asset,liability}',  false, 'واسط تحصیل دارایی ثابت', '1.0'),
  ('assets.disposal_clearing',       'assets',    '{asset,liability}',  false, 'واسط فروش دارایی ثابت', '1.0'),
  ('assets.disposal_gain',           'assets',    '{income}',           false, 'سود فروش دارایی ثابت', '1.0'),
  ('assets.disposal_loss',           'assets',    '{expense}',          false, 'زیان واگذاری دارایی ثابت', '1.0'),
  -- امانی (D4-3؛ ۰۵ §۵-۱۸): تعریف مال inventory و sales (30_commerce با همین تعریف)؛ حساب‌ها و نگاشت مال ledger (D3-7)
  ('inventory.consigned_out',              'inventory', '{asset}',     false, 'کالای امانی نزد دیگران', '1.0'),
  ('inventory.consigned_in_memo',          'inventory', '{memo}',      false, 'کالای امانی نزد ما (انتظامی)', '1.0'),
  ('inventory.consigned_in_memo_contra',   'inventory', '{memo}',      false, 'طرف کالای امانی نزد ما (انتظامی)', '1.0'),
  ('inventory.consignment_cogs',           'inventory', '{expense}',   false, 'بهای تمام‌شدهٔ کالای امانی فروش‌رفته', '1.0'),
  ('inventory.consignment_accrued',        'inventory', '{liability}', false, 'بدهی کالای امانی فروش‌رفتهٔ تسویه‌نشده', '1.0'),
  ('inventory.consignment_shrinkage',      'inventory', '{expense}',   false, 'کسری کالای امانی به عهدهٔ فروشگاه', '1.0'),
  ('sales.consignment_agency_clearing',    'sales',     '{liability}', false, 'سهم امانت‌گذار از فروش حق‌العملی', '1.0'),
  ('sales.consignment_commission_income',  'sales',     '{income}',    false, 'درآمد حق‌العمل فروش امانی', '1.0'),
  ('sales.consignment_commission_expense', 'sales',     '{expense}',   false, 'هزینهٔ حق‌العمل امانت‌گیران', '1.0')
ON CONFLICT (key) DO NOTHING;

-- ---------- قالب کدینگ عمومی (نمونهٔ v1؛ پیش از انتشار تولیدی باید حسابدار رسمی بازبینی کند) ----------
INSERT INTO ledger.coa_template (code, version, industry_pack, name_fa, code_mode, levels, source, confidence) VALUES
  ('ir.general', 1, 'general', 'کدینگ عمومی کسب‌وکارهای کوچک و متوسط', 'hierarchical',
   '[{"level":1,"name_fa":"گروه","segment_length":1},{"level":2,"name_fa":"کل","segment_length":1},{"level":3,"name_fa":"معین","segment_length":2}]',
   'design sample (docs/design/03-ledger.md §4); requires accountant review', 'low')
ON CONFLICT DO NOTHING;

INSERT INTO ledger.coa_template_account (template_code, template_version, code, parent_code, level, name_fa, kind, account_type, nature,
       role, tags, posting_policy, allowed_source_modules, subledger_kind, currency_policy, revalue_fx, dimension_rules)
SELECT 'ir.general', 1, v.code, v.parent, v.lvl, v.name, v.kind, v.atype, v.nature, v.role, v.tags::text[], v.policy,
       v.mods::text[], v.subledger, v.cur, v.reval, v.dims::jsonb
FROM (VALUES
  ('1',    NULL, 1, 'دارایی‌های جاری',                'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('11',   '1',  2, 'موجودی نقد',                     'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1101', '11', 3, 'صندوق',                          'posting', 'asset', 'debit', 'CASH', '{bs.ca.cash}', 'open', '{}', NULL, 'any', true, '{"cash_box":"required"}'),
  ('1102', '11', 3, 'بانک‌ها',                         'posting', 'asset', 'debit', 'BANK', '{bs.ca.cash}', 'open', '{}', NULL, 'any', true, '{"bank_account":"required"}'),
  ('1104', '11', 3, 'وجوه در راه',                    'posting', 'asset', 'debit', 'CASH_IN_TRANSIT', '{bs.ca.cash}', 'open', '{}', NULL, 'base_only', false, '{"cash_box":"optional","bank_account":"optional"}'),
  ('1103', '11', 3, 'تنخواه‌گردان',                    'posting', 'asset', 'debit', 'PETTY_CASH', '{bs.ca.cash}', 'open', '{}', NULL, 'base_only', false, '{"petty_cash":"required"}'),
  ('12',   '1',  2, 'دریافتنی‌های تجاری',              'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  -- 06:CR-T18 (RV-IT2-04): حساب‌های زیردفتر party فقط از ماژول‌هایی که قلم باز ثبت می‌کنند (سند دستی شکاف زیردفتر/GL نمی‌سازد)
  ('1201', '12', 3, 'حساب‌های دریافتنی تجاری',         'posting', 'asset', 'debit', 'AR_TRADE', '{bs.ca.trade_receivables}', 'subledger_only', '{sales,purchase,treasury,payroll,migration}', 'party', 'any', true, '{"party":"required","project":"optional"}'),
  ('1202', '12', 3, 'اسناد دریافتنی',                  'posting', 'asset', 'debit', 'NOTES_RECEIVABLE', '{bs.ca.trade_receivables}', 'subledger_only', '{treasury,migration}', 'cheque_receivable', 'base_only', false, '{"party":"required"}'),
  ('1203', '12', 3, 'چک‌های در جریان وصول',            'posting', 'asset', 'debit', 'CHEQUES_IN_COLLECTION', '{bs.ca.trade_receivables}', 'subledger_only', '{treasury,migration}', 'cheque_receivable', 'base_only', false, '{"bank_account":"required"}'),
  ('1204', '12', 3, 'چک‌های برگشتی',                   'posting', 'asset', 'debit', 'CHEQUES_BOUNCED', '{bs.ca.trade_receivables}', 'subledger_only', '{treasury,migration}', 'cheque_receivable', 'base_only', false, '{"party":"required"}'),
  ('13',   '1',  2, 'سایر دریافتنی‌ها',                'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1301', '13', 3, 'سایر حساب‌های دریافتنی',          'posting', 'asset', 'debit', NULL, '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('1302', '13', 3, 'مالیات بر ارزش افزودهٔ خرید',     'posting', 'asset', 'debit', 'VAT_RECEIVABLE', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1303', '13', 3, 'حساب واسط کارتخوان',             'posting', 'asset', 'debit', 'CARD_CLEARING', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"card_terminal":"required"}'),
  ('1304', '13', 3, 'حساب تراز افتتاحیه',             'posting', 'asset', 'none',  'OPENING_BALANCE_CLEARING', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1305', '13', 3, 'حساب معلق',                       'posting', 'asset', 'none',  'SUSPENSE', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1306', '13', 3, 'واسط فروش دارایی ثابت',           'posting', 'asset', 'none',  'ASSET_DISPOSAL_CLEARING', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"fixed_asset":"optional"}'),
  ('1307', '13', 3, 'مساعدهٔ کارکنان',                  'posting', 'asset', 'debit', 'EMPLOYEE_ADVANCES', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('1308', '13', 3, 'وام کارکنان',                     'posting', 'asset', 'debit', 'EMPLOYEE_LOANS', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('1309', '13', 3, 'واسط درگاه پرداخت اینترنتی',      'posting', 'asset', 'debit', 'GATEWAY_CLEARING', '{bs.ca.other_receivables}', 'open', '{}', NULL, 'base_only', false, '{"payment_gateway":"required"}'),
  ('14',   '1',  2, 'موجودی مواد و کالا',              'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('1401', '14', 3, 'موجودی کالا',                    'posting', 'asset', 'debit', 'INVENTORY', '{bs.ca.inventory}', 'subledger_only', '{inventory,migration}', 'inventory', 'base_only', false, '{}'),
  -- کالای ما نزد امانت‌گیر (consignment-out) هنوز موجودی ماست، به بها؛ زیردفتر inventory (حرکت‌های انبار امانت‌گیر؛ D4-3)
  ('1403', '14', 3, 'کالای امانی نزد دیگران',         'posting', 'asset', 'debit', 'CONSIGNED_OUT_INVENTORY', '{bs.ca.inventory}', 'subledger_only', '{inventory,migration}', 'inventory', 'base_only', false, '{}'),
  ('1402', '14', 3, 'کالای در راه',                   'posting', 'asset', 'debit', 'GOODS_IN_TRANSIT', '{bs.ca.inventory}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('15',   '1',  2, 'پیش‌پرداخت‌ها',                    'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  -- پیش‌پرداخت و پیش‌دریافت قلم غیرپولی‌اند و تسعیر نمی‌شوند (اصل IAS 21؛ ⚠ ارجاع استاندارد ایران تأییدنشده؛ D3-4)
  ('1501', '15', 3, 'پیش‌پرداخت خرید',                 'posting', 'asset', 'debit', 'PREPAYMENTS', '{bs.ca.prepayments}', 'open', '{}', NULL, 'any', false, '{"party":"required"}'),
  ('2',    NULL, 1, 'دارایی‌های غیرجاری',              'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('21',   '2',  2, 'دارایی‌های ثابت مشهود',           'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('2101', '21', 3, 'ساختمان',                        'posting', 'asset', 'debit', 'FIXED_ASSET_COST', '{bs.nca.ppe_cost}', 'subledger_only', '{assets,migration}', 'fixed_asset', 'base_only', false, '{"fixed_asset":"required"}'),
  ('2102', '21', 3, 'اثاثه و منصوبات',                'posting', 'asset', 'debit', 'FIXED_ASSET_COST', '{bs.nca.ppe_cost}', 'subledger_only', '{assets,migration}', 'fixed_asset', 'base_only', false, '{"fixed_asset":"required"}'),
  ('2103', '21', 3, 'وسایل نقلیه',                    'posting', 'asset', 'debit', 'FIXED_ASSET_COST', '{bs.nca.ppe_cost}', 'subledger_only', '{assets,migration}', 'fixed_asset', 'base_only', false, '{"fixed_asset":"required"}'),
  ('2190', '21', 3, 'استهلاک انباشته',                'posting', 'asset', 'credit', 'ACCUMULATED_DEPRECIATION', '{bs.nca.ppe_accdep}', 'subledger_only', '{assets,migration}', 'fixed_asset', 'base_only', false, '{"fixed_asset":"required"}'),
  ('22',   '2',  2, 'دارایی‌های نامشهود',              'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('2201', '22', 3, 'سرقفلی و حق کسب و پیشه',          'posting', 'asset', 'debit', NULL, '{bs.nca.intangible}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('23',   '2',  2, 'سرمایه‌گذاری‌های بلندمدت',         'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('2301', '23', 3, 'سرمایه‌گذاری‌های بلندمدت',         'posting', 'asset', 'debit', NULL, '{bs.nca.investments}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('25',   '2',  2, 'سایر دارایی‌های غیرجاری',           'group',   'asset', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('2501', '25', 3, 'اسناد دریافتنی بلندمدت',          'posting', 'asset', 'debit', 'NOTES_RECEIVABLE_LT', '{bs.nca.other}', 'subledger_only', '{treasury,migration}', 'cheque_receivable', 'base_only', false, '{"party":"required"}'),
  ('3',    NULL, 1, 'بدهی‌های جاری',                   'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('31',   '3',  2, 'پرداختنی‌های تجاری',              'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3101', '31', 3, 'حساب‌های پرداختنی تجاری',         'posting', 'liability', 'credit', 'AP_TRADE', '{bs.cl.trade_payables}', 'subledger_only', '{sales,purchase,treasury,payroll,migration}', 'party', 'any', true, '{"party":"required","project":"optional"}'),
  ('3102', '31', 3, 'اسناد پرداختنی',                  'posting', 'liability', 'credit', 'NOTES_PAYABLE', '{bs.cl.trade_payables}', 'subledger_only', '{treasury,migration}', 'cheque_payable', 'base_only', false, '{"party":"required"}'),
  ('3103', '31', 3, 'کالای دریافتی صورتحساب‌نشده',      'posting', 'liability', 'credit', 'GRNI', '{bs.cl.trade_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  -- امانی (D4-3): بدهی کالای امانی فروش‌رفته تا صورت‌حساب تسویه (مدل خرید-فروش و کسری) و سهم امانت‌گذار از فروش حق‌العملی
  ('3105', '31', 3, 'بدهی کالای امانی فروش‌رفته (تسویه‌نشده)', 'posting', 'liability', 'credit', 'CONSIGNMENT_ACCRUED', '{bs.cl.trade_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('3106', '31', 3, 'سهم امانت‌گذار از فروش حق‌العملی', 'posting', 'liability', 'credit', 'CONSIGNMENT_AGENCY_CLEARING', '{bs.cl.trade_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('3104', '31', 3, 'واسط هزینه‌های جانبی خرید',        'posting', 'liability', 'none',   'LANDED_COST_CLEARING', '{bs.cl.trade_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('32',   '3',  2, 'سایر پرداختنی‌ها',                'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3201', '32', 3, 'سایر حساب‌های پرداختنی',          'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('3202', '32', 3, 'مالیات بر ارزش افزودهٔ فروش',     'posting', 'liability', 'credit', 'VAT_PAYABLE', '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3203', '32', 3, 'مالیات حقوق پرداختنی',           'posting', 'liability', 'credit', NULL, '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3204', '32', 3, 'حق بیمهٔ پرداختنی',               'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3205', '32', 3, 'حقوق و دستمزد پرداختنی',          'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('3206', '32', 3, 'واسط تحصیل دارایی ثابت',          'posting', 'liability', 'none',   'ASSET_ACQUISITION_CLEARING', '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3207', '32', 3, 'ذخیرهٔ عیدی و پاداش',              'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3208', '32', 3, 'ذخیرهٔ مرخصی',                    'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3209', '32', 3, 'سایر کسورات حقوق پرداختنی',        'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3210', '32', 3, 'انعام پرداختنی به کارکنان',        'posting', 'liability', 'credit', 'TIPS_PAYABLE', '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3211', '32', 3, 'پورسانت پرداختنی',                 'posting', 'liability', 'credit', NULL, '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('3212', '32', 3, 'سایر وجوه قانونی پرداختنی',        'posting', 'liability', 'credit', NULL, '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3213', '32', 3, 'سایر مالیات‌ها و عوارض پرداختنی',  'posting', 'liability', 'credit', NULL, '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3214', '32', 3, 'تسویهٔ مالیات بر ارزش افزوده',      'posting', 'liability', 'none',   'VAT_SETTLEMENT', '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3215', '32', 3, 'واریزهای نامشخص',                 'posting', 'liability', 'credit', 'UNIDENTIFIED_RECEIPTS', '{bs.cl.other_payables}', 'open', '{}', NULL, 'base_only', false, '{"bank_account":"optional"}'),
  ('33',   '3',  2, 'پیش‌دریافت‌ها',                    'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3301', '33', 3, 'پیش‌دریافت فروش',                 'posting', 'liability', 'credit', 'CUSTOMER_ADVANCES', '{bs.cl.advances}', 'open', '{}', NULL, 'any', false, '{"party":"required"}'),
  ('3302', '33', 3, 'درآمد تحقق‌نیافتهٔ فروش اقساطی',     'posting', 'liability', 'credit', 'INSTALLMENT_UNEARNED', '{bs.cl.advances}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('34',   '3',  2, 'ذخایر و تسهیلات جاری',            'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3401', '34', 3, 'ذخیرهٔ مالیات بر درآمد',          'posting', 'liability', 'credit', NULL, '{bs.cl.tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('3402', '34', 3, 'تسهیلات مالی کوتاه‌مدت',          'posting', 'liability', 'credit', 'LOANS', '{bs.cl.loans}', 'open', '{}', NULL, 'base_only', false, '{"bank_account":"optional"}'),
  ('4',    NULL, 1, 'بدهی‌های غیرجاری',                'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('41',   '4',  2, 'بدهی‌های بلندمدت',                'group',   'liability', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('4101', '41', 3, 'تسهیلات مالی بلندمدت',            'posting', 'liability', 'credit', 'LOANS', '{bs.ncl.loans}', 'open', '{}', NULL, 'base_only', false, '{"bank_account":"optional"}'),
  ('4102', '41', 3, 'ذخیرهٔ مزایای پایان خدمت کارکنان', 'posting', 'liability', 'credit', NULL, '{bs.ncl.provisions}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('4103', '41', 3, 'اسناد پرداختنی بلندمدت',          'posting', 'liability', 'credit', 'NOTES_PAYABLE_LT', '{bs.ncl.other}', 'subledger_only', '{treasury,migration}', 'cheque_payable', 'base_only', false, '{"party":"required"}'),
  ('5',    NULL, 1, 'حقوق مالکانه',                    'group',   'equity', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('51',   '5',  2, 'سرمایه',                          'group',   'equity', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('5101', '51', 3, 'سرمایه',                          'posting', 'equity', 'credit', 'CAPITAL', '{bs.eq.capital}', 'open', '{}', NULL, 'base_only', false, '{"party":"optional"}'),
  ('5102', '51', 3, 'حساب جاری شرکا',                  'posting', 'equity', 'none',   'PARTNER_CURRENT', '{bs.eq.capital}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('52',   '5',  2, 'اندوخته‌ها',                       'group',   'equity', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('5201', '52', 3, 'اندوختهٔ قانونی',                  'posting', 'equity', 'credit', NULL, '{bs.eq.reserves}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('53',   '5',  2, 'سود (زیان) انباشته',              'group',   'equity', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('5301', '53', 3, 'سود (زیان) انباشته',              'posting', 'equity', 'none',   'RETAINED_EARNINGS', '{bs.eq.retained}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('5302', '53', 3, 'تعدیلات سنواتی',                  'posting', 'equity', 'none',   'PRIOR_PERIOD_ADJ', '{bs.eq.retained}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('5303', '53', 3, 'خلاصهٔ سود و زیان',               'posting', 'equity', 'none',   'INCOME_SUMMARY', '{bs.eq.retained}', 'system_only', '{}', NULL, 'base_only', false, '{}'),
  ('6',    NULL, 1, 'درآمدها',                          'group',   'income', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('61',   '6',  2, 'فروش',                            'group',   'income', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('6101', '61', 3, 'فروش کالا',                       'posting', 'income', 'credit', 'SALES', '{pl.revenue}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional","project":"optional"}'),
  ('6102', '61', 3, 'فروش خدمات',                      'posting', 'income', 'credit', 'SALES', '{pl.revenue}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional","project":"optional"}'),
  ('6103', '61', 3, 'برگشت از فروش',                   'posting', 'income', 'debit',  'SALES_RETURNS', '{pl.revenue_deductions}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('6104', '61', 3, 'تخفیفات فروش',                    'posting', 'income', 'debit',  'SALES_DISCOUNTS', '{pl.revenue_deductions}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('6105', '61', 3, 'درآمد حق سرویس',                  'posting', 'income', 'credit', 'SALES', '{pl.revenue}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('6107', '61', 3, 'درآمد حق‌العمل فروش امانی',         'posting', 'income', 'credit', NULL, '{pl.revenue}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('6106', '61', 3, 'درآمد فروش اقساطی',               'posting', 'income', 'credit', 'INSTALLMENT_INCOME', '{pl.revenue}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('62',   '6',  2, 'سایر درآمدها',                     'group',   'income', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('6201', '62', 3, 'سود تسعیر ارز',                   'posting', 'income', 'credit', 'FX_GAIN', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('6202', '62', 3, 'سایر درآمدهای غیرعملیاتی',        'posting', 'income', 'credit', 'OTHER_INCOME', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('6203', '62', 3, 'سود فروش دارایی ثابت',            'posting', 'income', 'credit', 'ASSET_DISPOSAL_GAIN', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('6204', '62', 3, 'سود سپردهٔ بانکی',                'posting', 'income', 'credit', 'BANK_INTEREST_INCOME', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{"bank_account":"optional"}'),
  ('7',    NULL, 1, 'بهای تمام‌شده و هزینه‌ها',         'group',   'expense', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('71',   '7',  2, 'بهای تمام‌شدهٔ کالای فروش‌رفته',    'group',   'expense', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7101', '71', 3, 'بهای تمام‌شدهٔ کالای فروش‌رفته',    'posting', 'expense', 'debit', 'COGS', '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7102', '71', 3, 'کسری و اضافی انبار',              'posting', 'expense', 'none',  NULL, '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  -- 7103 «موجودی ابتدای دوره» حذف شد (05:CR-C17(2)، RV-COM-09: بستن ادواری از حساب موجودی هر سطر)؛ ضایعات 7103 شد تا 7104
  -- برای «بهای تمام‌شدهٔ منو»ی افزونهٔ ir.cafe آزاد بماند (RV-LEDGER-28)
  ('7103', '71', 3, 'ضایعات کالا',                     'posting', 'expense', 'debit', NULL, '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7105', '71', 3, 'خرید کالا',                       'posting', 'expense', 'debit', 'PURCHASES', '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7106', '71', 3, 'برگشت از خرید',                   'posting', 'expense', 'credit', 'PURCHASE_RETURNS', '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7107', '71', 3, 'تخفیفات خرید',                    'posting', 'expense', 'credit', 'PURCHASE_DISCOUNTS', '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7109', '71', 3, 'بهای تمام‌شدهٔ کالای امانی فروش‌رفته', 'posting', 'expense', 'debit', NULL, '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7108', '71', 3, 'تفاوت قیمت خرید',                 'posting', 'expense', 'none',  NULL, '{pl.cogs}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('72',   '7',  2, 'هزینه‌های عمومی، اداری و فروش',     'group',   'expense', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7201', '72', 3, 'حقوق و دستمزد',                   'posting', 'expense', 'debit', 'EXPENSE_PAYROLL', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional","project":"optional"}'),
  ('7202', '72', 3, 'اجاره',                           'posting', 'expense', 'debit', 'EXPENSE_RENT', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7203', '72', 3, 'آب، برق، گاز و تلفن',             'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7204', '72', 3, 'هزینهٔ استهلاک',                   'posting', 'expense', 'debit', 'EXPENSE_DEPRECIATION', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7205', '72', 3, 'کارمزد بانکی',                    'posting', 'expense', 'debit', 'EXPENSE_BANK', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7206', '72', 3, 'سایر هزینه‌ها',                    'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional","project":"optional"}'),
  ('7207', '72', 3, 'مصرف داخلی کالا',                 'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7208', '72', 3, 'هزینهٔ پورسانت فروش',              'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7209', '72', 3, 'ارزش افزودهٔ خرید غیرقابل‌کسر',     'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7210', '72', 3, 'کسری و اضافهٔ صندوق',              'posting', 'expense', 'none',  'CASH_OVER_SHORT', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cash_box":"optional"}'),
  ('7212', '72', 3, 'هزینهٔ حق‌العمل امانت‌گیران',         'posting', 'expense', 'debit', NULL, '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('7211', '72', 3, 'هزینهٔ مطالبات سوخت‌شده',            'posting', 'expense', 'debit', 'BAD_DEBT_EXPENSE', '{pl.opex}', 'open', '{}', NULL, 'base_only', false, '{"cost_center":"optional"}'),
  ('73',   '7',  2, 'هزینه‌های مالی و غیرعملیاتی',       'group',   'expense', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7301', '73', 3, 'هزینه‌های مالی',                   'posting', 'expense', 'debit', 'EXPENSE_FINANCE', '{pl.finance_costs}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7302', '73', 3, 'زیان تسعیر ارز',                  'posting', 'expense', 'debit', 'FX_LOSS', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7303', '73', 3, 'تفاوت گرد کردن',                  'posting', 'expense', 'none',  'ROUNDING', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7304', '73', 3, 'هزینهٔ مالیات بر درآمد',           'posting', 'expense', 'debit', 'INCOME_TAX', '{pl.income_tax}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('7305', '73', 3, 'زیان واگذاری دارایی ثابت',        'posting', 'expense', 'debit', 'ASSET_DISPOSAL_LOSS', '{pl.other_nonop}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('8',    NULL, 1, 'حساب‌های انتظامی',                 'group',   'memo', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('81',   '8',  2, 'حساب‌های انتظامی',                 'group',   'memo', 'debit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('8101', '81', 3, 'اسناد تضمینی دریافتی',            'posting', 'memo', 'debit',  'MEMO_GUARANTEE_RECEIVED', '{}', 'subledger_only', '{treasury,migration}', 'guarantee_received', 'base_only', false, '{"party":"required"}'),
  ('8102', '81', 3, 'اسناد تضمینی پرداختی',            'posting', 'memo', 'debit',  'MEMO_GUARANTEE_GIVEN', '{}', 'subledger_only', '{treasury,migration}', 'guarantee_given', 'base_only', false, '{"party":"required"}'),
  ('82',   '8',  2, 'طرف حساب‌های انتظامی',             'group',   'memo', 'credit', NULL, '{}', 'open', '{}', NULL, 'base_only', false, '{}'),
  ('8201', '82', 3, 'طرف اسناد تضمینی دریافتی',        'posting', 'memo', 'credit', 'MEMO_GUARANTEE_RECEIVED_CONTRA', '{}', 'subledger_only', '{treasury,migration}', NULL, 'base_only', false, '{"party":"required"}'),
  -- کالای امانی نزد ما (D4-3): بیرون از ترازنامه؛ ثبت انتظامی اختیاری به ارزش مرجع قرارداد (consignment_agreement.memo_tracking)
  ('8103', '81', 3, 'کالای امانی نزد ما',              'posting', 'memo', 'debit',  'MEMO_CONSIGNED_IN', '{}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('8203', '82', 3, 'طرف کالای امانی نزد ما',          'posting', 'memo', 'credit', 'MEMO_CONSIGNED_IN_CONTRA', '{}', 'open', '{}', NULL, 'base_only', false, '{"party":"required"}'),
  ('8202', '82', 3, 'طرف اسناد تضمینی پرداختی',        'posting', 'memo', 'credit', 'MEMO_GUARANTEE_GIVEN_CONTRA', '{}', 'subledger_only', '{treasury,migration}', NULL, 'base_only', false, '{"party":"required"}')
) AS v(code, parent, lvl, name, kind, atype, nature, role, tags, policy, mods, subledger, cur, reval, dims)
ON CONFLICT DO NOTHING;

INSERT INTO ledger.coa_template_posting_rule (template_code, template_version, posting_key, account_code) VALUES
  ('ir.general', 1, 'ledger.rounding', '7303'), ('ir.general', 1, 'ledger.fx.unrealized_gain', '6201'),
  ('ir.general', 1, 'ledger.fx.unrealized_loss', '7302'), ('ir.general', 1, 'ledger.fx.realized_gain', '6201'),
  ('ir.general', 1, 'ledger.fx.realized_loss', '7302'), ('ir.general', 1, 'ledger.income_summary', '5303'),
  ('ir.general', 1, 'ledger.retained_earnings', '5301'), ('ir.general', 1, 'ledger.prior_period_adjustment', '5302'),
  ('ir.general', 1, 'ledger.opening_balance_clearing', '1304'),
  ('ir.general', 1, 'sales.revenue', '6101'), ('ir.general', 1, 'sales.returns', '6103'), ('ir.general', 1, 'sales.discount', '6104'),
  ('ir.general', 1, 'sales.receivable', '1201'), ('ir.general', 1, 'sales.customer_advance', '3301'),
  ('ir.general', 1, 'purchase.payable', '3101'), ('ir.general', 1, 'purchase.supplier_advance', '1501'),
  ('ir.general', 1, 'purchase.expense', '7206'),
  ('ir.general', 1, 'tax.vat_payable', '3202'), ('ir.general', 1, 'tax.vat_receivable', '1302'),
  ('ir.general', 1, 'inventory.asset', '1401'), ('ir.general', 1, 'inventory.cogs', '7101'),
  ('ir.general', 1, 'inventory.adjustment', '7102'), ('ir.general', 1, 'inventory.goods_in_transit', '1402'),
  ('ir.general', 1, 'treasury.cash', '1101'), ('ir.general', 1, 'treasury.bank', '1102'), ('ir.general', 1, 'treasury.petty_cash', '1103'),
  ('ir.general', 1, 'treasury.card_clearing', '1303'), ('ir.general', 1, 'treasury.cheque_receivable', '1202'),
  ('ir.general', 1, 'treasury.cheque_in_collection', '1203'), ('ir.general', 1, 'treasury.cheque_payable', '3102'),
  ('ir.general', 1, 'treasury.bank_fee', '7205'),
  ('ir.general', 1, 'treasury.guarantee_received', '8101'), ('ir.general', 1, 'treasury.guarantee_received_contra', '8201'),
  ('ir.general', 1, 'treasury.guarantee_given', '8102'), ('ir.general', 1, 'treasury.guarantee_given_contra', '8202'),
  ('ir.general', 1, 'assets.cost', '2102'), ('ir.general', 1, 'assets.accumulated_depreciation', '2190'),
  ('ir.general', 1, 'assets.depreciation_expense', '7204'),
  ('ir.general', 1, 'payroll.salary_expense', '7201'), ('ir.general', 1, 'payroll.salary_payable', '3205'),
  ('ir.general', 1, 'payroll.insurance_payable', '3204'), ('ir.general', 1, 'payroll.tax_payable', '3203'),
  ('ir.general', 1, 'payroll.employer_insurance_expense', '7201'),
  -- RV-IT2-03 / CR-T02 / CR-T07 / CR-CMP-03: هر کلید کاتالوگ قاعدهٔ بی‌شرط دارد (دروازهٔ posting_key_coverage)
  ('ir.general', 1, 'ledger.suspense', '1305'),
  ('ir.general', 1, 'purchase.grni', '3103'), ('ir.general', 1, 'purchase.price_difference', '7108'),
  ('ir.general', 1, 'purchase.purchases', '7105'), ('ir.general', 1, 'purchase.returns', '7106'),
  ('ir.general', 1, 'purchase.discount', '7107'), ('ir.general', 1, 'purchase.landed_cost_clearing', '3104'),
  ('ir.general', 1, 'inventory.waste', '7103'), ('ir.general', 1, 'inventory.internal_consumption', '7207'),
  ('ir.general', 1, 'sales.commission_expense', '7208'), ('ir.general', 1, 'sales.commission_payable', '3211'),
  ('ir.general', 1, 'sales.service_charge', '6105'),
  ('ir.general', 1, 'sales.installment_unearned', '3302'), ('ir.general', 1, 'sales.installment_income', '6106'),   -- 05:CR-C17(1)
  ('ir.general', 1, 'treasury.cheque_bounced', '1204'), ('ir.general', 1, 'treasury.cheque_receivable_lt', '2501'),
  ('ir.general', 1, 'treasury.cheque_payable_lt', '4103'), ('ir.general', 1, 'treasury.cheque_protest_cost', '7205'),
  ('ir.general', 1, 'treasury.gateway_clearing', '1309'), ('ir.general', 1, 'treasury.cash_in_transit', '1104'),
  ('ir.general', 1, 'treasury.cash_over_short', '7210'), ('ir.general', 1, 'treasury.bank_interest_income', '6204'),
  ('ir.general', 1, 'treasury.unidentified_receipt', '3215'), ('ir.general', 1, 'pos.tips_payable', '3210'),
  ('ir.general', 1, 'treasury.bad_debt_expense', '7211'),                                                            -- 06:CR-T17
  ('ir.general', 1, 'tax.vat_settlement', '3214'), ('ir.general', 1, 'tax.other_tax_payable', '3213'),
  ('ir.general', 1, 'tax.levy_payable', '3212'), ('ir.general', 1, 'tax.vat_input_nondeductible', '7209'),
  ('ir.general', 1, 'payroll.unemployment_insurance_expense', '7201'), ('ir.general', 1, 'payroll.eidi_expense', '7201'),
  ('ir.general', 1, 'payroll.eidi_provision', '3207'), ('ir.general', 1, 'payroll.severance_expense', '7201'),
  ('ir.general', 1, 'payroll.severance_provision', '4102'), ('ir.general', 1, 'payroll.leave_expense', '7201'),
  ('ir.general', 1, 'payroll.leave_provision', '3208'), ('ir.general', 1, 'payroll.employee_loan', '1308'),
  ('ir.general', 1, 'payroll.employee_advance', '1307'), ('ir.general', 1, 'payroll.other_deduction_payable', '3209'),
  ('ir.general', 1, 'assets.acquisition_clearing', '3206'), ('ir.general', 1, 'assets.disposal_clearing', '1306'),
  ('ir.general', 1, 'assets.disposal_gain', '6203'), ('ir.general', 1, 'assets.disposal_loss', '7305'),
  -- امانی (D4-3؛ ۰۵ §۵-۱۸): هر جریان امانی بی‌تنظیم ثبت می‌شود
  ('ir.general', 1, 'inventory.consigned_out', '1403'), ('ir.general', 1, 'inventory.consigned_in_memo', '8103'),
  ('ir.general', 1, 'inventory.consigned_in_memo_contra', '8203'), ('ir.general', 1, 'inventory.consignment_cogs', '7109'),
  ('ir.general', 1, 'inventory.consignment_accrued', '3105'), ('ir.general', 1, 'inventory.consignment_shrinkage', '7102'),
  ('ir.general', 1, 'sales.consignment_agency_clearing', '3106'), ('ir.general', 1, 'sales.consignment_commission_income', '6107'),
  ('ir.general', 1, 'sales.consignment_commission_expense', '7212')
ON CONFLICT DO NOTHING;

-- شرط‌های پیش‌فرض قالب (CR-T02): طرف حساب «سایر» (party_role=other) به دریافتنی/پرداختنی غیرتجاری می‌رود
INSERT INTO ledger.coa_template_posting_rule (template_code, template_version, posting_key, priority, conditions, account_code) VALUES
  ('ir.general', 1, 'sales.receivable', 50, '{"attr:party_role":"other"}', '1301'),
  ('ir.general', 1, 'purchase.payable', 50, '{"attr:party_role":"other"}', '3201')
ON CONFLICT DO NOTHING;

-- ---------- افزونه‌های کدینگ چهار بستهٔ صنفی v1 (Q-A، D-L28، D3-7؛ apply_coa_extension روی ir.general) ----------
-- کد حساب‌ها در افزونه‌ها از هم جداست (چند بسته روی یک شرکت هم‌زمان فعال‌اند و حساب هم‌کد «همان حساب» شمرده می‌شود). قاعدهٔ
-- ویژگی کالا اولویت ۵۰ و قاعدهٔ ویژگی شخص (برق) اولویت ۶۰ دارد، پس دو بستهٔ هم‌زمان هرگز گره هم‌اولویت نمی‌سازند. همهٔ
-- کلیدها در ir.general قاعدهٔ بی‌شرط دارند؛ افزونه فقط تفکیک می‌افزاید. نمونهٔ v1 با confidence=low (بازبینی حسابدار پیش از انتشار).
INSERT INTO ledger.coa_template (code, version, industry_pack, extends_code, extends_version, name_fa, code_mode, levels, source, confidence) VALUES
  ('ir.cafe',       1, 'cafe',              'ir.general', 1, 'افزونهٔ کدینگ کافه و رستوران', 'hierarchical',
   '[{"level":1,"name_fa":"گروه","segment_length":1},{"level":2,"name_fa":"کل","segment_length":1},{"level":3,"name_fa":"معین","segment_length":2}]',
   'design sample (docs/design/03-ledger.md D-L28; 05 §5-11 pack cafe); requires accountant review', 'low'),
  ('ir.apparel',    1, 'retail_apparel',    'ir.general', 1, 'افزونهٔ کدینگ کفش و پوشاک', 'hierarchical',
   '[{"level":1,"name_fa":"گروه","segment_length":1},{"level":2,"name_fa":"کل","segment_length":1},{"level":3,"name_fa":"معین","segment_length":2}]',
   'design sample (docs/design/03-ledger.md D-L28; 05 §5-11 pack retail_apparel); requires accountant review', 'low'),
  ('ir.electrical', 1, 'retail_electrical', 'ir.general', 1, 'افزونهٔ کدینگ کالای برق', 'hierarchical',
   '[{"level":1,"name_fa":"گروه","segment_length":1},{"level":2,"name_fa":"کل","segment_length":1},{"level":3,"name_fa":"معین","segment_length":2}]',
   'design sample (docs/design/03-ledger.md D-L28; 05 §5-11 pack retail_electrical); requires accountant review', 'low')
ON CONFLICT DO NOTHING;

INSERT INTO ledger.coa_template_account (template_code, template_version, code, parent_code, level, name_fa, kind, account_type, nature,
       role, tags, posting_policy, allowed_source_modules, subledger_kind, currency_policy, revalue_fx, dimension_rules)
SELECT v.t, 1, v.code, v.parent, 3, v.name, 'posting', v.atype, v.nature, NULL, v.tags::text[], 'open', '{}', NULL, 'base_only', false,
       '{"cost_center":"optional"}'::jsonb
FROM (VALUES
  -- کافه (RV-LEDGER-28): بهای تمام‌شدهٔ منو جدا از بهای تمام‌شدهٔ کالا؛ ضایعات آشپزخانه و مصرف کارکنان همان حساب‌های پایه‌اند
  ('ir.cafe',       '7104', '71', 'بهای تمام‌شدهٔ منو',              'expense', 'debit',  '{pl.cogs}'),
  -- کفش و پوشاک: درآمد و بهای تمام‌شده به تفکیک گروه ثبت کالا (SHOES، APPAREL)
  ('ir.apparel',    '6111', '61', 'فروش کفش',                       'income',  'credit', '{pl.revenue}'),
  ('ir.apparel',    '6112', '61', 'فروش پوشاک',                     'income',  'credit', '{pl.revenue}'),
  ('ir.apparel',    '7111', '71', 'بهای تمام‌شدهٔ کفش فروش‌رفته',      'expense', 'debit',  '{pl.cogs}'),
  ('ir.apparel',    '7112', '71', 'بهای تمام‌شدهٔ پوشاک فروش‌رفته',    'expense', 'debit',  '{pl.cogs}'),
  -- کفش و پوشاک امانی (D4-3): بهای تمام‌شدهٔ کالای امانی (مدل خرید-فروش) به تفکیک گروه کالا. درآمد حق‌العمل (مدل حق‌العملی) فقط
  -- در فاکتور حق‌العمل خدمت ثبت می‌شود و تفکیک گروه کالا ندارد (۶۱۰۷ عمومی)
  ('ir.apparel',    '7113', '71', 'بهای تمام‌شدهٔ کفش امانی فروش‌رفته',  'expense', 'debit',  '{pl.cogs}'),
  ('ir.apparel',    '7114', '71', 'بهای تمام‌شدهٔ پوشاک امانی فروش‌رفته', 'expense', 'debit',  '{pl.cogs}'),
  -- کالای برق: فروش عمده به همکاران (گروه شخص CONTRACTOR) جدا از خرده‌فروشی؛ ذخیرهٔ گارانتی later
  ('ir.electrical', '6121', '61', 'فروش عمده به همکاران',            'income',  'credit', '{pl.revenue}')
) AS v(t, code, parent, name, atype, nature, tags)
ON CONFLICT DO NOTHING;

INSERT INTO ledger.coa_template_posting_rule (template_code, template_version, posting_key, priority, conditions, account_code) VALUES
  ('ir.cafe',       1, 'inventory.cogs', 50, '{"attr:item_posting_group":"MENU"}',    '7104'),
  ('ir.apparel',    1, 'sales.revenue',  50, '{"attr:item_posting_group":"SHOES"}',   '6111'),
  ('ir.apparel',    1, 'sales.revenue',  50, '{"attr:item_posting_group":"APPAREL"}', '6112'),
  ('ir.apparel',    1, 'inventory.cogs', 50, '{"attr:item_posting_group":"SHOES"}',   '7111'),
  ('ir.apparel',    1, 'inventory.cogs', 50, '{"attr:item_posting_group":"APPAREL"}', '7112'),
  ('ir.apparel',    1, 'inventory.consignment_cogs', 50, '{"attr:item_posting_group":"SHOES"}',   '7113'),
  ('ir.apparel',    1, 'inventory.consignment_cogs', 50, '{"attr:item_posting_group":"APPAREL"}', '7114'),
  ('ir.electrical', 1, 'sales.revenue',  60, '{"attr:customer_group":"CONTRACTOR"}',  '6121')
ON CONFLICT DO NOTHING;

-- ---------- قالب‌های صورت مالی (استانداردهای حسابداری ایران؛ اسکلت نسخه‌دار، نیازمند بازبینی) ----------
INSERT INTO ledger.report_template (code, version, kind, name_fa, standard_ref, confidence) VALUES
  ('ir.bs', 1, 'balance_sheet', 'صورت وضعیت مالی', 'استاندارد حسابداری ۱ (ارائهٔ صورت‌های مالی) — نیازمند تطبیق با متن رسمی', 'low'),
  ('ir.pl', 1, 'profit_loss',   'صورت سود و زیان', 'استاندارد حسابداری ۱ — نیازمند تطبیق با متن رسمی', 'low'),
  ('ir.cf', 1, 'cash_flow',     'صورت جریان‌های نقدی (روش غیرمستقیم، اسکلت)', 'استاندارد حسابداری ۲ — نیازمند تطبیق با متن رسمی', 'low')
ON CONFLICT DO NOTHING;

INSERT INTO ledger.report_template_row (template_code, template_version, row_code, sort_order, indent, label_fa, row_type, selector,
                                        balance_basis, sign, formula, is_check_row)
SELECT v.t, 1, v.rc, v.so, v.ind, v.label, v.rt, v.sel::jsonb, v.basis, v.sgn, v.f, v.chk
FROM (VALUES
  ('ir.bs','H_ASSETS',      10, 0, 'دارایی‌ها',                        'heading',  NULL, NULL, 1, NULL, false),
  ('ir.bs','NCA_PPE',       20, 2, 'دارایی‌های ثابت مشهود',             'accounts', '{"tags_any":["bs.nca.ppe_cost","bs.nca.ppe_accdep"]}', 'closing', 1, NULL, false),
  ('ir.bs','NCA_INTANG',    30, 2, 'دارایی‌های نامشهود',                'accounts', '{"tags_any":["bs.nca.intangible"]}', 'closing', 1, NULL, false),
  ('ir.bs','NCA_INV',       40, 2, 'سرمایه‌گذاری‌های بلندمدت',          'accounts', '{"tags_any":["bs.nca.investments"]}', 'closing', 1, NULL, false),
  ('ir.bs','NCA_OTHER',     45, 2, 'سایر دارایی‌های غیرجاری',           'accounts', '{"tags_any":["bs.nca.other"]}', 'closing', 1, NULL, false),
  ('ir.bs','NCA_TOTAL',     50, 1, 'جمع دارایی‌های غیرجاری',            'formula',  NULL, NULL, 1, 'NCA_PPE + NCA_INTANG + NCA_INV + NCA_OTHER', false),
  ('ir.bs','CA_PREPAY',     60, 2, 'پیش‌پرداخت‌ها',                     'accounts', '{"tags_any":["bs.ca.prepayments"]}', 'closing', 1, NULL, false),
  ('ir.bs','CA_INVENTORY',  70, 2, 'موجودی مواد و کالا',               'accounts', '{"tags_any":["bs.ca.inventory"]}', 'closing', 1, NULL, false),
  ('ir.bs','CA_TRADE_REC',  80, 2, 'دریافتنی‌های تجاری',               'accounts', '{"tags_any":["bs.ca.trade_receivables"]}', 'closing', 1, NULL, false),
  ('ir.bs','CA_OTHER_REC',  90, 2, 'سایر دریافتنی‌ها',                 'accounts', '{"tags_any":["bs.ca.other_receivables"]}', 'closing', 1, NULL, false),
  ('ir.bs','CA_CASH',      100, 2, 'موجودی نقد',                       'accounts', '{"tags_any":["bs.ca.cash"]}', 'closing', 1, NULL, false),
  ('ir.bs','CA_TOTAL',     110, 1, 'جمع دارایی‌های جاری',               'formula',  NULL, NULL, 1, 'CA_PREPAY + CA_INVENTORY + CA_TRADE_REC + CA_OTHER_REC + CA_CASH', false),
  ('ir.bs','ASSETS_TOTAL', 120, 0, 'جمع دارایی‌ها',                     'formula',  NULL, NULL, 1, 'NCA_TOTAL + CA_TOTAL', false),
  ('ir.bs','H_EQ_LIAB',    130, 0, 'حقوق مالکانه و بدهی‌ها',             'heading',  NULL, NULL, 1, NULL, false),
  ('ir.bs','EQ_CAPITAL',   140, 2, 'سرمایه و جاری شرکا',               'accounts', '{"tags_any":["bs.eq.capital"]}', 'closing', -1, NULL, false),
  ('ir.bs','EQ_RESERVES',  150, 2, 'اندوخته‌ها',                        'accounts', '{"tags_any":["bs.eq.reserves"]}', 'closing', -1, NULL, false),
  ('ir.bs','EQ_RETAINED',  160, 2, 'سود (زیان) انباشته',               'accounts', '{"tags_any":["bs.eq.retained"]}', 'closing', -1, NULL, false),
  ('ir.bs','EQ_CURRENT',   170, 2, 'سود (زیان) دورهٔ جاری',              'pl_result', NULL, 'closing', -1, NULL, false),
  ('ir.bs','EQ_TOTAL',     180, 1, 'جمع حقوق مالکانه',                  'formula',  NULL, NULL, 1, 'EQ_CAPITAL + EQ_RESERVES + EQ_RETAINED + EQ_CURRENT', false),
  ('ir.bs','NCL_LOANS',    190, 2, 'تسهیلات مالی بلندمدت',              'accounts', '{"tags_any":["bs.ncl.loans"]}', 'closing', -1, NULL, false),
  ('ir.bs','NCL_PROV',     200, 2, 'ذخیرهٔ مزایای پایان خدمت',           'accounts', '{"tags_any":["bs.ncl.provisions"]}', 'closing', -1, NULL, false),
  ('ir.bs','NCL_OTHER',    205, 2, 'سایر بدهی‌های غیرجاری',              'accounts', '{"tags_any":["bs.ncl.other"]}', 'closing', -1, NULL, false),
  ('ir.bs','NCL_TOTAL',    210, 1, 'جمع بدهی‌های غیرجاری',               'formula',  NULL, NULL, 1, 'NCL_LOANS + NCL_PROV + NCL_OTHER', false),
  ('ir.bs','CL_TRADE_PAY', 220, 2, 'پرداختنی‌های تجاری',                'accounts', '{"tags_any":["bs.cl.trade_payables"]}', 'closing', -1, NULL, false),
  ('ir.bs','CL_OTHER_PAY', 230, 2, 'سایر پرداختنی‌ها',                  'accounts', '{"tags_any":["bs.cl.other_payables"]}', 'closing', -1, NULL, false),
  ('ir.bs','CL_TAX',       240, 2, 'مالیات پرداختنی',                   'accounts', '{"tags_any":["bs.cl.tax"]}', 'closing', -1, NULL, false),
  ('ir.bs','CL_ADV',       250, 2, 'پیش‌دریافت‌ها',                      'accounts', '{"tags_any":["bs.cl.advances"]}', 'closing', -1, NULL, false),
  ('ir.bs','CL_LOANS',     260, 2, 'تسهیلات مالی جاری',                 'accounts', '{"tags_any":["bs.cl.loans"]}', 'closing', -1, NULL, false),
  ('ir.bs','CL_TOTAL',     270, 1, 'جمع بدهی‌های جاری',                  'formula',  NULL, NULL, 1, 'CL_TRADE_PAY + CL_OTHER_PAY + CL_TAX + CL_ADV + CL_LOANS', false),
  ('ir.bs','LIAB_TOTAL',   280, 1, 'جمع بدهی‌ها',                        'formula',  NULL, NULL, 1, 'NCL_TOTAL + CL_TOTAL', false),
  ('ir.bs','EQ_LIAB_TOTAL',290, 0, 'جمع حقوق مالکانه و بدهی‌ها',          'formula',  NULL, NULL, 1, 'EQ_TOTAL + LIAB_TOTAL', false),
  ('ir.bs','BS_CHECK',     300, 0, 'کنترل توازن (باید صفر باشد)',        'formula',  NULL, NULL, 1, 'ASSETS_TOTAL - EQ_LIAB_TOTAL', true),

  ('ir.pl','REV',           10, 1, 'درآمد فروش',                         'accounts', '{"tags_any":["pl.revenue"]}', 'period_net', -1, NULL, false),
  ('ir.pl','REV_DED',       20, 1, 'برگشت از فروش و تخفیفات',            'accounts', '{"tags_any":["pl.revenue_deductions"]}', 'period_net', -1, NULL, false),
  ('ir.pl','NET_REV',       30, 0, 'درآمدهای عملیاتی',                    'formula',  NULL, NULL, 1, 'REV + REV_DED', false),
  ('ir.pl','COGS',          40, 1, 'بهای تمام‌شدهٔ درآمدهای عملیاتی',       'accounts', '{"tags_any":["pl.cogs"]}', 'period_net', -1, NULL, false),
  ('ir.pl','GROSS',         50, 0, 'سود (زیان) ناخالص',                   'formula',  NULL, NULL, 1, 'NET_REV + COGS', false),
  ('ir.pl','OPEX',          60, 1, 'هزینه‌های فروش، اداری و عمومی',        'accounts', '{"tags_any":["pl.opex"]}', 'period_net', -1, NULL, false),
  ('ir.pl','OP_RESULT',     70, 0, 'سود (زیان) عملیاتی',                  'formula',  NULL, NULL, 1, 'GROSS + OPEX', false),
  ('ir.pl','FIN_COST',      80, 1, 'هزینه‌های مالی',                       'accounts', '{"tags_any":["pl.finance_costs"]}', 'period_net', -1, NULL, false),
  ('ir.pl','OTHER_NONOP',   90, 1, 'سایر درآمدها و هزینه‌های غیرعملیاتی',   'accounts', '{"tags_any":["pl.other_nonop"]}', 'period_net', -1, NULL, false),
  ('ir.pl','PBT',          100, 0, 'سود (زیان) پیش از مالیات',              'formula',  NULL, NULL, 1, 'OP_RESULT + FIN_COST + OTHER_NONOP', false),
  ('ir.pl','TAX',          110, 1, 'مالیات بر درآمد',                      'accounts', '{"tags_any":["pl.income_tax"]}', 'period_net', -1, NULL, false),
  ('ir.pl','NET',          120, 0, 'سود (زیان) خالص',                     'formula',  NULL, NULL, 1, 'PBT + TAX', false),
  ('ir.pl','PL_CHECK',     130, 0, 'کنترل با جمع حساب‌های موقت (باید صفر باشد)', 'formula', NULL, NULL, 1, 'NET - PL_ALL', true),
  ('ir.pl','PL_ALL',       125, 0, 'جمع حساب‌های درآمد و هزینه',           'pl_result', NULL, 'period_net', -1, NULL, false),

  ('ir.cf','CF_PROFIT',     10, 1, 'سود (زیان) خالص',                      'pl_result', NULL, 'period_net', -1, NULL, false),
  ('ir.cf','CF_DEP',        20, 1, 'استهلاک (تغییر استهلاک انباشته)',       'accounts', '{"tags_any":["bs.nca.ppe_accdep"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_WC_REC',     30, 1, 'تغییر دریافتنی‌ها',                     'accounts', '{"tags_any":["bs.ca.trade_receivables","bs.ca.other_receivables","bs.nca.other"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_WC_INV',     40, 1, 'تغییر موجودی‌ها',                        'accounts', '{"tags_any":["bs.ca.inventory"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_WC_PRE',     50, 1, 'تغییر پیش‌پرداخت‌ها',                    'accounts', '{"tags_any":["bs.ca.prepayments"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_WC_PAY',     60, 1, 'تغییر پرداختنی‌ها، مالیات و پیش‌دریافت‌ها', 'accounts', '{"tags_any":["bs.cl.trade_payables","bs.cl.other_payables","bs.cl.tax","bs.cl.advances","bs.ncl.provisions","bs.ncl.other"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_OPERATING',  70, 0, 'جریان خالص نقد از فعالیت‌های عملیاتی',   'formula',  NULL, NULL, 1, 'CF_PROFIT + CF_DEP + CF_WC_REC + CF_WC_INV + CF_WC_PRE + CF_WC_PAY', false),
  ('ir.cf','CF_INVESTING',  80, 1, 'خرید و فروش دارایی‌های بلندمدت',        'accounts', '{"tags_any":["bs.nca.ppe_cost","bs.nca.intangible","bs.nca.investments"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_INV_TOTAL',  90, 0, 'جریان خالص نقد از فعالیت‌های سرمایه‌گذاری', 'formula', NULL, NULL, 1, 'CF_INVESTING', false),
  ('ir.cf','CF_FIN_LOANS', 100, 1, 'دریافت و بازپرداخت تسهیلات',           'accounts', '{"tags_any":["bs.cl.loans","bs.ncl.loans"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_FIN_EQ',    110, 1, 'تغییرات سرمایه، اندوخته و سود انباشته',  'accounts', '{"tags_any":["bs.eq.capital","bs.eq.reserves","bs.eq.retained"]}', 'change', -1, NULL, false),
  ('ir.cf','CF_FIN_TOTAL', 120, 0, 'جریان خالص نقد از فعالیت‌های تأمین مالی', 'formula', NULL, NULL, 1, 'CF_FIN_LOANS + CF_FIN_EQ', false),
  ('ir.cf','CF_NET',       130, 0, 'خالص افزایش (کاهش) موجودی نقد',         'formula',  NULL, NULL, 1, 'CF_OPERATING + CF_INV_TOTAL + CF_FIN_TOTAL', false),
  ('ir.cf','CF_CASH_OPEN', 140, 1, 'موجودی نقد ابتدای دوره',               'accounts', '{"tags_any":["bs.ca.cash"]}', 'opening', 1, NULL, false),
  ('ir.cf','CF_CASH_CLOSE',150, 1, 'موجودی نقد پایان دوره',                'accounts', '{"tags_any":["bs.ca.cash"]}', 'closing', 1, NULL, false),
  ('ir.cf','CF_CHECK',     160, 0, 'کنترل (باید صفر باشد)',                 'formula',  NULL, NULL, 1, 'CF_CASH_OPEN + CF_NET - CF_CASH_CLOSE', true)
) AS v(t, rc, so, ind, label, rt, sel, basis, sgn, f, chk)
ON CONFLICT DO NOTHING;

-- =====================================================================
-- ۲۱. ثبت شرطی در کاتالوگ‌های core (اگر 10_core.sql پیش‌تر اجرا شده باشد)
-- =====================================================================
DO $$
BEGIN
  IF to_regclass('core.export_table_registry') IS NOT NULL THEN
    INSERT INTO core.export_table_registry (schema_name, table_name, module, mode, export_order, note) VALUES
      ('ledger','rate_type',              'ledger', 'rows', 300, NULL),
      ('ledger','company_config',         'ledger', 'rows', 302, NULL),
      ('ledger','coa_level',              'ledger', 'rows', 304, NULL),
      ('ledger','dimension_type',         'ledger', 'rows', 306, NULL),
      ('ledger','dimension_value',        'ledger', 'rows', 308, NULL),
      ('ledger','account',                'ledger', 'rows', 310, NULL),
      ('ledger','account_dimension_rule', 'ledger', 'rows', 312, NULL),
      ('ledger','exchange_rate',          'ledger', 'rows', 314, NULL),
      ('ledger','posting_rule',           'ledger', 'rows', 316, NULL),
      ('ledger','recurring_journal',      'ledger', 'rows', 318, NULL),
      ('ledger','recurring_journal_line', 'ledger', 'rows', 320, NULL),
      ('ledger','journal_draft',          'ledger', 'rows', 322, NULL),
      ('ledger','journal_draft_line',     'ledger', 'rows', 324, NULL),
      ('ledger','fiscal_year',            'ledger', 'rows', 330, NULL),
      ('ledger','fiscal_period',          'ledger', 'rows', 332, NULL),
      ('ledger','period_status_event',    'ledger', 'rows', 334, NULL),
      ('ledger','period_module_lock',     'ledger', 'rows', 336, NULL),
      ('ledger','journal',                'ledger', 'rows', 340, 'verbatim; post-import hook verifies chains, numbering and control totals (03-ledger §5-13)'),
      ('ledger','journal_line',           'ledger', 'rows', 342, 'verbatim; verified by the ledger import hook'),
      ('ledger','balance_bucket',         'ledger', 'skip', 344, 'derived; rebuilt by ledger import hook (rebuild_balance_buckets)'),
      ('ledger','year_close_run',         'ledger', 'rows', 346, NULL),
      ('ledger','fx_revaluation_run',     'ledger', 'rows', 348, NULL),
      ('ledger','eledger_export',         'ledger', 'rows', 350, NULL),
      ('ledger','integrity_run',          'ledger', 'rows', 352, NULL),
      ('ledger','report_account_map',     'ledger', 'rows', 354, NULL),
      ('ledger','coa_extension_applied',  'ledger', 'rows', 305, NULL)
    ON CONFLICT DO NOTHING;
  END IF;
  -- مشترک رویدادهای اشخاص (RV-MD-08، RV-X1-03؛ D-M04، CR-04): بُعد شخص با ensure_value (created)، rename (renamed) و
  -- merge (merged؛ بازنده و هر مقدار زنجیرهٔ آن به برنده، INV-LED-39). همهٔ گرداننده‌ها idempotent با party_id / merge_id.
  -- post هم ensure_value را تنبل در همان تراکنش صدا می‌زند، پس ترتیب تحویل رویداد بر ثبت اثر ندارد.
  IF to_regclass('core.event_subscriber') IS NOT NULL THEN
    INSERT INTO core.event_subscriber (subscriber, ordered, max_attempts, requires_webhook_endpoint, introduced_in)
    VALUES ('ledger.party_dimension', true, 25, false, '1.0')
    ON CONFLICT DO NOTHING;
    INSERT INTO core.event_subscription (event_type, subscriber) VALUES
      ('parties.party.created', 'ledger.party_dimension'),
      ('parties.party.renamed', 'ledger.party_dimension'),
      ('parties.party.merged',  'ledger.party_dimension')
    ON CONFLICT DO NOTHING;
  END IF;
  IF to_regclass('core.permission') IS NOT NULL THEN
    INSERT INTO core.permission (code, module, scope_dimensions, risk, allow_service_account, allow_impersonation_write, description_key, introduced_in) VALUES
      ('ledger.account.read',          'ledger', '{company}',        'normal',    true,  false, 'perm.ledger.account.read', '1.0'),
      ('ledger.account.manage',        'ledger', '{company}',        'sensitive', false, false, 'perm.ledger.account.manage', '1.0'),
      ('ledger.coa.setup',             'ledger', '{company}',        'critical',  false, false, 'perm.ledger.coa.setup', '1.0'),
      ('ledger.dimension.read',        'ledger', '{company}',        'normal',    true,  false, 'perm.ledger.dimension.read', '1.0'),
      ('ledger.dimension.manage',      'ledger', '{company}',        'sensitive', true,  false, 'perm.ledger.dimension.manage', '1.0'),
      ('ledger.fiscal.read',           'ledger', '{company}',        'normal',    true,  false, 'perm.ledger.fiscal.read', '1.0'),
      ('ledger.fiscal.manage',         'ledger', '{company}',        'critical',  false, false, 'perm.ledger.fiscal.manage', '1.0'),
      ('ledger.period.close',          'ledger', '{company}',        'sensitive', false, false, 'perm.ledger.period.close', '1.0'),
      ('ledger.period.reopen',         'ledger', '{company}',        'critical',  false, false, 'perm.ledger.period.reopen', '1.0'),
      ('ledger.period.lock',           'ledger', '{company}',        'critical',  false, false, 'perm.ledger.period.lock', '1.0'),
      ('ledger.period.unlock',         'ledger', '{company}',        'critical',  false, false, 'perm.ledger.period.unlock', '1.0'),
      ('ledger.period.post_soft_closed','ledger','{company}',        'sensitive', false, false, 'perm.ledger.period.post_soft_closed', '1.0'),
      ('ledger.journal.read',          'ledger', '{company,branch}', 'normal',    true,  false, 'perm.ledger.journal.read', '1.0'),
      ('ledger.journal.create',        'ledger', '{company,branch}', 'normal',    true,  false, 'perm.ledger.journal.create', '1.0'),
      ('ledger.journal.post',          'ledger', '{company,branch}', 'sensitive', true,  false, 'perm.ledger.journal.post', '1.0'),
      ('ledger.journal.review',        'ledger', '{company,branch}', 'sensitive', false, false, 'perm.ledger.journal.review', '1.0'),
      ('ledger.journal.void',          'ledger', '{company,branch}', 'sensitive', false, false, 'perm.ledger.journal.void', '1.0'),
      ('ledger.journal.reverse',       'ledger', '{company,branch}', 'sensitive', false, false, 'perm.ledger.journal.reverse', '1.0'),
      ('ledger.journal.finalize',      'ledger', '{company}',        'critical',  false, false, 'perm.ledger.journal.finalize', '1.0'),
      ('ledger.year.close',            'ledger', '{company}',        'critical',  false, false, 'perm.ledger.year.close', '1.0'),
      ('ledger.year.reopen',           'ledger', '{company}',        'critical',  false, false, 'perm.ledger.year.reopen', '1.0'),
      ('ledger.year.lock',             'ledger', '{company}',        'critical',  false, false, 'perm.ledger.year.lock', '1.0'),
      ('ledger.fx.manage',             'ledger', '{company}',        'sensitive', true,  false, 'perm.ledger.fx.manage', '1.0'),
      ('ledger.fx.revalue',            'ledger', '{company}',        'sensitive', false, false, 'perm.ledger.fx.revalue', '1.0'),
      ('ledger.mapping.read',          'ledger', '{company}',        'normal',    true,  false, 'perm.ledger.mapping.read', '1.0'),
      ('ledger.mapping.manage',        'ledger', '{company}',        'critical',  false, false, 'perm.ledger.mapping.manage', '1.0'),
      ('ledger.recurring.manage',      'ledger', '{company}',        'sensitive', false, false, 'perm.ledger.recurring.manage', '1.0'),
      ('ledger.opening.import',        'ledger', '{company}',        'critical',  true,  false, 'perm.ledger.opening.import', '1.0'),
      ('ledger.report.read',           'ledger', '{company,branch,cost_center}', 'normal', true, false, 'perm.ledger.report.read', '1.0'),
      ('ledger.report.export',         'ledger', '{company,branch,cost_center}', 'sensitive', true, false, 'perm.ledger.report.export', '1.0'),
      ('ledger.eledger.export',        'ledger', '{company}',        'critical',  false, false, 'perm.ledger.eledger.export', '1.0'),
      ('ledger.integrity.verify',      'ledger', '{company}',        'normal',    true,  false, 'perm.ledger.integrity.verify', '1.0')
    ON CONFLICT (code) DO NOTHING;
  END IF;
  -- قالب نقش‌ها (بی این، در مستأجر تازه جز مالک هیچ‌کس دفتر کل را نمی‌دید). حسابدار سند می‌زند و گزارش می‌بیند؛ کارهای
  -- برگشت‌ناپذیر و تنظیمات (کدینگ و حساب، بُعد، سال و دوره، قطعی‌کردن، بستن سال، نگاشت، افتتاحیه، دفتر الکترونیکی) با مدیر است.
  IF to_regclass('core.role_template_permission') IS NOT NULL THEN
    INSERT INTO core.role_template_permission (template_code, permission_code)
    SELECT 'accountant', p.code FROM core.permission p
     WHERE p.module = 'ledger' AND p.code NOT IN (
       'ledger.coa.setup', 'ledger.account.manage', 'ledger.dimension.manage', 'ledger.fiscal.manage',
       'ledger.period.reopen', 'ledger.period.lock', 'ledger.period.unlock', 'ledger.journal.finalize',
       'ledger.year.close', 'ledger.year.reopen', 'ledger.year.lock', 'ledger.mapping.manage', 'ledger.opening.import',
       'ledger.eledger.export')
    UNION ALL SELECT 'admin', p.code FROM core.permission p WHERE p.module = 'ledger'
    UNION ALL SELECT 'auditor', p.code FROM core.permission p
     WHERE p.module = 'ledger' AND (p.code LIKE 'ledger.%.read' OR p.code IN ('ledger.report.export', 'ledger.integrity.verify'))
    UNION ALL SELECT 'support_readonly', p.code FROM core.permission p
     WHERE p.module = 'ledger' AND p.code LIKE 'ledger.%.read'
    UNION ALL SELECT 'integration', p.code FROM core.permission p
     WHERE p.module = 'ledger' AND p.allow_service_account AND p.code <> 'ledger.opening.import'
    -- حسابدار فاکتور را به سند پیوست و سند را از فایل وارد می‌کند و نتیجهٔ همان کار را می‌بیند (ADR 0020 §۷)
    UNION ALL SELECT 'accountant', p.code FROM core.permission p WHERE p.code IN ('core.attachment.upload', 'core.job.read')
    ON CONFLICT DO NOTHING;
  END IF;
END $$;

-- =====================================================================
-- ۲۲. FKهای ledger → core (R-XFK-6، R-ACTOR؛ ۰۳ §۱۲). با پیش‌نیاز شدن 10_core (R-ORDER) از بند ۲ فایل 99 به این‌جا آمدند؛
--     نام‌ها همان نام‌های 99 است. کنشگر هر عمل عضو مستأجر است و کنشگر سیستمی NULL. idempotent: FK هم‌ارز (همان ستون‌ها به
--     همان جدول، با هر نامی، مثلاً ساختهٔ 99 روی پایگاه پیشین) دوباره ساخته نمی‌شود. FK به parties در 99 می‌ماند.
-- =====================================================================
DO $$
DECLARE r record; v_src regclass; v_dst regclass;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('fk_journal__core_number_issued',                'ledger.journal',             'number_issued_id',    'core.number_issued',     'id'),
    ('fk_journal__core_approval_request',             'ledger.journal',             'approval_request_id', 'core.approval_request',  'id'),
    ('fk_journal_draft__core_approval_request',       'ledger.journal_draft',       'approval_request_id', 'core.approval_request',  'id'),
    ('fk_fiscal_period__core_approval_request',       'ledger.fiscal_period',       'status_approval_ref', 'core.approval_request',  'id'),
    ('fk_period_status_event__core_approval_request', 'ledger.period_status_event', 'approval_ref',        'core.approval_request',  'id'),
    ('fk_eledger_export__core_attachment',            'ledger.eledger_export',      'file_attachment_id',  'core.attachment',        'id'),
    ('fk_journal__core_tenant_membership_posted',     'ledger.journal',             'posted_by',           'core.tenant_membership', 'user_id'),
    ('fk_journal__core_tenant_membership_reviewed',   'ledger.journal',             'reviewed_by',         'core.tenant_membership', 'user_id'),
    ('fk_journal__core_tenant_membership_finalized',  'ledger.journal',             'finalized_by',        'core.tenant_membership', 'user_id'),
    ('fk_journal_draft__core_tenant_membership',      'ledger.journal_draft',       'created_by',          'core.tenant_membership', 'user_id'),
    ('fk_fiscal_year__core_tenant_membership_closed', 'ledger.fiscal_year',         'closed_by',           'core.tenant_membership', 'user_id'),
    ('fk_fiscal_year__core_tenant_membership_locked', 'ledger.fiscal_year',         'locked_by',           'core.tenant_membership', 'user_id'),
    ('fk_fiscal_period__core_tenant_membership_status','ledger.fiscal_period',      'status_changed_by',   'core.tenant_membership', 'user_id'),
    ('fk_period_status_event__core_tenant_membership','ledger.period_status_event', 'actor_user_id',       'core.tenant_membership', 'user_id'),
    ('fk_period_module_lock__core_tenant_membership', 'ledger.period_module_lock',  'locked_by',           'core.tenant_membership', 'user_id'),
    ('fk_exchange_rate__core_tenant_membership',      'ledger.exchange_rate',       'entered_by',          'core.tenant_membership', 'user_id'),
    ('fk_recurring_journal__core_tenant_membership',  'ledger.recurring_journal',   'created_by',          'core.tenant_membership', 'user_id'),
    ('fk_year_close_run__core_tenant_membership',     'ledger.year_close_run',      'started_by',          'core.tenant_membership', 'user_id'),
    ('fk_fx_revaluation_run__core_tenant_membership', 'ledger.fx_revaluation_run',  'created_by',          'core.tenant_membership', 'user_id'),
    ('fk_eledger_export__core_tenant_membership',     'ledger.eledger_export',      'generated_by',        'core.tenant_membership', 'user_id')
  ) AS v(fk, src, col, dst, refcol) LOOP
    v_src := r.src::regclass; v_dst := r.dst::regclass;
    CONTINUE WHEN EXISTS (
      SELECT 1 FROM pg_constraint c
       WHERE c.conrelid = v_src AND c.contype = 'f' AND c.confrelid = v_dst
         AND c.conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = v_src AND attname = 'tenant_id'),
                              (SELECT attnum FROM pg_attribute WHERE attrelid = v_src AND attname = r.col)]::int2[]);
    EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I FOREIGN KEY (tenant_id, %I) REFERENCES %s (tenant_id, %I)',
                   v_src, r.fk, r.col, v_dst, r.refcol);
  END LOOP;
END $$;
