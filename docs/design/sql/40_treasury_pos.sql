-- =====================================================================
-- حساب‌کتاب — 40_treasury_pos.sql   (سند طراحی: docs/design/06-treasury-pos.md)
-- خزانه‌داری (treasury): صندوق، بانک، تنخواه، اسناد دریافت/پرداخت چندابزاری، اقلام باز و
-- تسویه، چک صیادی (دریافتی/پرداختی/تضمینی) با ماشین حالت رویدادمحور، دسته‌چک و چاپ چک،
-- کارتخوان و تطبیق تسویهٔ شاپرک، درگاه پرداخت مستأجر، ورود صورتحساب و مغایرت‌گیری.
-- صندوق فروشگاهی (pos): پایانه، روز کاری، شیفت، سفارش باز رستوران، رسید تغییرناپذیر،
-- پروتکل همگام‌سازی آفلاین (فرمان امضاشده با زنجیرهٔ hash)، جریان‌های دادهٔ پایه.
--
-- پیش‌نیاز: 00_foundation → 10_core → 20_ledger → 25_masterdata (ترتیب این فایل‌ها مهم نیست
-- مگر اینکه همه پیش از این فایل اجرا شده باشند). اجرا با نقش migrator/superuser.
-- قواعد: PK = id uuid DEFAULT uuidv7()؛ هر جدول مستأجری tenant_id + UNIQUE (tenant_id, id) +
-- core.enable_tenant_rls؛ ارجاع بین جدول‌های مستأجری FK ترکیبی؛ ستون کنشگر → عضویت.
-- ارجاع به inventory، sales و tax فقط uuid است و FK آن در 99_cross_fk (سند §۱۲) می‌آید.
-- کدهای خطا: HK_TRS_* (خزانه)، HK_CHQ_* (چک)، HK_BNK_* (صورتحساب و مغایرت)، HK_CRD_* (کارتخوان)،
-- HK_GW_* (درگاه)، HK_POS_* (صندوق)، HK_SYNC_* (همگام‌سازی). نگاشت به کد API در سند §۵-۱۶.
-- =====================================================================

DO $$
BEGIN
  IF current_setting('server_encoding') <> 'UTF8' THEN
    RAISE EXCEPTION 'HK_ENCODING: data-plane database must be UTF8 (found %)', current_setting('server_encoding');
  END IF;
  IF to_regclass('core.number_series') IS NULL OR to_regclass('ledger.journal') IS NULL
     OR to_regclass('parties.party') IS NULL OR to_regclass('catalog.item_variant') IS NULL THEN
    RAISE EXCEPTION 'HK_PREREQ: 40_treasury_pos.sql needs 00_foundation, 10_core, 20_ledger and 25_masterdata applied first';
  END IF;
END $$;

-- =====================================================================
-- ۱. دادهٔ مرجع سراسری (ref) — فقط SELECT برای برنامه؛ به‌روزرسانی فقط با migration/بستهٔ امضاشده
-- =====================================================================
-- رنگ‌بندی اعتباری صیاد: فقط برچسبِ رنگی که استعلام نشان می‌دهد. هیچ آستانهٔ تعداد/مبلغی ذخیره
-- نمی‌شود و حساب‌کتاب رنگ را خودش محاسبه نمی‌کند (پژوهش ۰۵ §۲-۱-۳، قید راستی‌آزمایی).
CREATE TABLE IF NOT EXISTS ref.sayad_credit_status (
  code          text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,30}$'),
  name_fa       text NOT NULL,
  display_hex   text CHECK (display_hex ~ '^#[0-9A-Fa-f]{6}$'),
  severity      smallint NOT NULL CHECK (severity BETWEEN 0 AND 9),   -- فقط ترتیب نمایش و هشدار داخلی
  is_active     boolean NOT NULL DEFAULT true,
  source        text NOT NULL,
  confidence    text NOT NULL CHECK (confidence IN ('high','medium','low')),
  data_version  text NOT NULL
);
INSERT INTO ref.sayad_credit_status (code, name_fa, display_hex, severity, source, confidence, data_version) VALUES
  ('white',     'سفید',       '#FFFFFF', 0, 'research-05 §2-1-3 (labels only)', 'low', 'sayad-colors-v1'),
  ('yellow',    'زرد',        '#F5C518', 1, 'research-05 §2-1-3 (labels only)', 'low', 'sayad-colors-v1'),
  ('orange',    'نارنجی',     '#F28C28', 2, 'research-05 §2-1-3 (labels only)', 'low', 'sayad-colors-v1'),
  ('brown',     'قهوه‌ای',     '#8B5A2B', 3, 'research-05 §2-1-3 (labels only)', 'low', 'sayad-colors-v1'),
  ('red',       'قرمز',       '#D32F2F', 4, 'research-05 §2-1-3 (labels only)', 'low', 'sayad-colors-v1'),
  ('not_shown', 'نمایش داده نشد', NULL,  9, 'product: inquiry without a colour', 'high', 'sayad-colors-v1')
ON CONFLICT (code) DO NOTHING;

-- شرکت‌های PSP (کارتخوان و درگاه بانکی). داده‌محور؛ نام درایور در integrations همین کد است.
CREATE TABLE IF NOT EXISTS ref.psp (
  code          text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,30}$'),
  name_fa       text NOT NULL,
  name_en       text NOT NULL,
  services      text[] NOT NULL CHECK (cardinality(services) >= 1 AND services <@ ARRAY['card_pos','ipg']::text[]),
  is_active     boolean NOT NULL DEFAULT true,
  source        text NOT NULL,
  confidence    text NOT NULL CHECK (confidence IN ('high','medium','low')),
  data_version  text NOT NULL
);
INSERT INTO ref.psp (code, name_fa, name_en, services, source, confidence, data_version) VALUES
  ('behpardakht', 'به‌پرداخت ملت',             'Behpardakht Mellat',      '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('sadad',       'سداد (بانک ملی)',           'Sadad',                   '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('sep',         'سامان کیش',                 'Saman Electronic Payment','{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('irankish',    'ایران‌کیش',                  'Iran Kish',               '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('pna',         'پرداخت نوین آرین',           'Pardakht Novin Arian',    '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('pec',         'تجارت الکترونیک پارسیان',    'Parsian E-Commerce',      '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('fanava',      'فن‌آوا کارت',                'Fanava Card',             '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('sepehr',      'پرداخت الکترونیک سپهر',      'Sepehr',                  '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('asanpardakht','آسان‌پرداخت',                'Asan Pardakht',           '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1'),
  ('pep',         'پرداخت الکترونیک پاسارگاد',  'Pasargad E-Payment',      '{card_pos,ipg}', 'research-05 §2-5-1', 'medium', 'psp-v1')
ON CONFLICT (code) DO NOTHING;

-- =====================================================================
-- ۲. کاتالوگ‌های کدمحور treasury (بدون tenant_id؛ hk_app فقط SELECT)
-- =====================================================================
-- وضعیت‌های چک به ازای (جهت، کاربرد). is_holding = «هنوز نزد ما یا به عهدهٔ ما» (مبنای زیردفتر)؛
-- sayad_unique = این وضعیت در یکتایی شناسهٔ صیاد شمرده می‌شود.
CREATE TABLE IF NOT EXISTS treasury.cheque_state (
  direction     text NOT NULL CHECK (direction IN ('received','issued')),
  purpose       text NOT NULL CHECK (purpose IN ('payment','guarantee')),
  state         text NOT NULL CHECK (state ~ '^[a-z][a-z_]{1,40}$'),
  is_holding    boolean NOT NULL,
  is_terminal   boolean NOT NULL,
  sayad_unique  boolean NOT NULL,
  name_fa       text NOT NULL,
  PRIMARY KEY (direction, purpose, state),
  CHECK (NOT (is_holding AND is_terminal))
);
INSERT INTO treasury.cheque_state (direction, purpose, state, is_holding, is_terminal, sayad_unique, name_fa) VALUES
  ('received','payment','in_hand',                 true,  false, true,  'نزد صندوق'),
  ('received','payment','deposited',               true,  false, true,  'در جریان وصول'),
  ('received','payment','partially_collected',     true,  false, true,  'وصول بخشی'),
  ('received','payment','bounced',                 true,  false, true,  'برگشتی'),
  ('received','payment','returned_by_third_party', true,  false, true,  'برگشت از شخص ثالث'),
  ('received','payment','endorsed',                false, false, false, 'خرج‌شده (انتقال به غیر)'),
  ('received','payment','collected',               false, true,  false, 'وصول‌شده'),
  ('received','payment','settled',                 false, true,  false, 'تسویهٔ برگشتی'),
  ('received','payment','replaced',                false, true,  false, 'تعویض‌شده'),
  ('received','payment','returned_to_drawer',      false, true,  false, 'عودت به صادرکننده'),
  ('received','payment','cancelled',               false, true,  false, 'ابطال ثبت'),
  ('received','guarantee','held',                  true,  false, true,  'ضمانت نزد ما'),
  ('received','guarantee','returned_to_drawer',    false, true,  false, 'ضمانت عودت‌شده'),
  ('received','guarantee','enforced',              false, true,  false, 'ضمانت به اجرا گذاشته‌شده'),
  ('received','guarantee','cancelled',             false, true,  false, 'ابطال ثبت'),
  ('issued','payment','issued',                    true,  false, true,  'صادره'),
  ('issued','payment','bounced',                   true,  false, true,  'برگشتی (چک ما)'),
  ('issued','payment','cleared',                   false, true,  true,  'پاس‌شده'),
  ('issued','payment','returned',                  false, true,  true,  'عودت از گیرنده'),
  ('issued','payment','cancelled',                 false, true,  false, 'ابطال ثبت'),
  ('issued','guarantee','issued',                  true,  false, true,  'ضمانت صادره'),
  ('issued','guarantee','returned',                false, true,  true,  'ضمانت عودت‌شده'),
  ('issued','guarantee','enforced',                false, true,  false, 'ضمانت اجراشده (برگ و صیاد به چک پرداخت تبدیل‌شده می‌رسد؛ RV-TP-06)'),
  ('issued','guarantee','cancelled',               false, true,  false, 'ابطال ثبت')
ON CONFLICT (direction, purpose, state) DO UPDATE SET is_holding = EXCLUDED.is_holding, is_terminal = EXCLUDED.is_terminal,
  sayad_unique = EXCLUDED.sayad_unique, name_fa = EXCLUDED.name_fa;

-- گذارهای مجاز. جدول پژوهش ۰۵ §۲-۲-۲ (R1..R14 با R3' و R5') و §۲-۲-۳ (P1..P7) عیناً (is_research_row)،
-- به‌اضافهٔ گذارهای ضمانت (G*)، ورود مهاجرت (IMP_*) و چند افزودهٔ مستند (X*).
-- journal_template: آرایهٔ سطر {side, key, amount, dim}. key یا کلید نگاشت ledger است یا نماد:
--   @holding (اسناد دریافتنی جاری یا بلندمدت)، @holding_payable، @counter (حساب طرف که در دریافت/پرداخت
--   ثبت شد)، @bounce_target (طبق سیاست: چک برگشتی یا دریافتنی شخص)، @fund (صندوق یا بانک رویداد)،
--   @cost_target (هزینهٔ واخواست یا دریافتنی شخص). amount: face|partial|remainder|outstanding|explicit.
-- برای هر قالب، چندمجموعهٔ amount در دو طرف برابر است (آزمون T02 تراز ساختاری را می‌سنجد).
CREATE TABLE IF NOT EXISTS treasury.cheque_transition (
  code              text PRIMARY KEY CHECK (code ~ '^[A-Z][A-Za-z0-9_]{0,39}$'),
  direction         text NOT NULL,
  purpose           text NOT NULL,
  from_state        text,                         -- NULL = ایجاد چک
  to_state          text NOT NULL,
  op                text NOT NULL CHECK (op ~ '^[a-z][a-z_]{1,40}$'),
  requires_journal  boolean NOT NULL,
  amount_rule       text NOT NULL CHECK (amount_rule IN ('none','face','partial','outstanding','explicit','installment')),
  requires_fund     boolean NOT NULL DEFAULT false,      -- بانک یا صندوق رویداد لازم است
  requires_counterparty boolean NOT NULL DEFAULT false,  -- طرف تازه (گیرندهٔ انتقال، ...)
  journal_template  jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(journal_template) = 'array'),
  name_fa           text NOT NULL,
  research_ref      text NOT NULL,
  is_research_row   boolean NOT NULL,
  FOREIGN KEY (direction, purpose, to_state) REFERENCES treasury.cheque_state (direction, purpose, state),
  FOREIGN KEY (direction, purpose, from_state) REFERENCES treasury.cheque_state (direction, purpose, state),
  CHECK (NOT requires_journal OR jsonb_array_length(journal_template) >= 2),
  CHECK (requires_journal OR jsonb_array_length(journal_template) = 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS cheque_transition_shape_uq ON treasury.cheque_transition
  (direction, purpose, from_state, to_state, op) NULLS NOT DISTINCT;

INSERT INTO treasury.cheque_transition (code, direction, purpose, from_state, to_state, op, requires_journal, amount_rule,
                                        requires_fund, requires_counterparty, journal_template, name_fa, research_ref, is_research_row) VALUES
  -- ---------- چک دریافتی (پرداخت) ----------
  ('R1',  'received','payment', NULL,          'in_hand',   'receive',          true, 'face', false, false,
   '[{"side":"debit","key":"@holding","amount":"face","dim":"party:from"},{"side":"credit","key":"@counter","amount":"face","dim":"party:from"}]',
   'دریافت چک', '05 §2-2-2 R1', true),
  ('R2',  'received','payment', 'in_hand',     'deposited', 'deposit',          true, 'face', true, false,
   '[{"side":"debit","key":"treasury.cheque_in_collection","amount":"face","dim":"fund"},{"side":"credit","key":"@holding","amount":"face","dim":"party:from"}]',
   'واگذاری به بانک', '05 §2-2-2 R2', true),
  ('R3',  'received','payment', 'deposited',   'collected', 'collect',          true, 'outstanding', true, false,
   '[{"side":"debit","key":"@fund","amount":"outstanding","dim":"fund"},{"side":"credit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"deposit_bank"}]',
   'وصول', '05 §2-2-2 R3', true),
  ('R3B', 'received','payment', 'in_hand',     'collected', 'collect_direct',   true, 'face', true, false,
   '[{"side":"debit","key":"@fund","amount":"face","dim":"fund"},{"side":"credit","key":"@holding","amount":"face","dim":"party:from"}]',
   'وصول مستقیم (R3'')', '05 §2-2-2 R3''', true),
  ('R4',  'received','payment', 'deposited',   'partially_collected', 'collect_partial', true, 'partial', true, false,
   '[{"side":"debit","key":"@fund","amount":"partial","dim":"fund"},{"side":"debit","key":"@bounce_target","amount":"remainder","dim":"party:from"},{"side":"credit","key":"treasury.cheque_in_collection","amount":"partial","dim":"deposit_bank"},{"side":"credit","key":"treasury.cheque_in_collection","amount":"remainder","dim":"deposit_bank"}]',
   'وصول بخشی', '05 §2-2-2 R4', true),
  ('R5',  'received','payment', 'deposited',   'bounced',   'bounce',           true, 'outstanding', false, false,
   '[{"side":"debit","key":"@bounce_target","amount":"outstanding","dim":"party:from"},{"side":"credit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"deposit_bank"}]',
   'برگشت از بانک', '05 §2-2-2 R5', true),
  ('R5B', 'received','payment', 'in_hand',     'bounced',   'bounce_at_counter', true, 'face', false, false,
   '[{"side":"debit","key":"@bounce_target","amount":"face","dim":"party:from"},{"side":"credit","key":"@holding","amount":"face","dim":"party:from"}]',
   'برگشت در شعبه (R5'')', '05 §2-2-2 R5''', true),
  ('R6',  'received','payment', 'bounced',     'bounced',   'protest_cost',     true, 'explicit', true, false,
   '[{"side":"debit","key":"@cost_target","amount":"explicit","dim":"party:from"},{"side":"credit","key":"@fund","amount":"explicit","dim":"fund"}]',
   'هزینهٔ گواهی عدم پرداخت', '05 §2-2-2 R6', true),
  ('R6B', 'received','payment', 'partially_collected', 'partially_collected', 'protest_cost', true, 'explicit', true, false,
   '[{"side":"debit","key":"@cost_target","amount":"explicit","dim":"party:from"},{"side":"credit","key":"@fund","amount":"explicit","dim":"fund"}]',
   'هزینهٔ گواهی (وصول بخشی)', '05 §2-2-2 R6 (applied to R4 remainder)', false),
  ('R6C', 'received','payment', 'returned_by_third_party', 'returned_by_third_party', 'protest_cost', true, 'explicit', true, false,
   '[{"side":"debit","key":"@cost_target","amount":"explicit","dim":"party:from"},{"side":"credit","key":"@fund","amount":"explicit","dim":"fund"}]',
   'هزینهٔ گواهی (برگشت از ثالث)', '05 §2-2-2 R6 (applied to R10)', false),
  ('R7',  'received','payment', 'bounced',     'settled',   'settle',           true, 'outstanding', true, false,
   '[{"side":"debit","key":"@fund","amount":"outstanding","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'تسویهٔ چک برگشتی', '05 §2-2-2 R7', true),
  ('R7B', 'received','payment', 'partially_collected', 'settled', 'settle',     true, 'outstanding', true, false,
   '[{"side":"debit","key":"@fund","amount":"outstanding","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'تسویهٔ باقی‌ماندهٔ وصول بخشی', '05 §2-2-2 R7 (after R4)', false),
  ('R7C', 'received','payment', 'returned_by_third_party', 'settled', 'settle', true, 'outstanding', true, false,
   '[{"side":"debit","key":"@fund","amount":"outstanding","dim":"fund"},{"side":"credit","key":"treasury.cheque_bounced","amount":"outstanding","dim":"party:from"}]',
   'تسویهٔ چک برگشتی از ثالث', '05 §2-2-2 R7 (after R10)', false),
  -- تسویهٔ قسطی (افزوده): 0 < مبلغ < مانده؛ collected_amount به‌اندازهٔ قسط بالا می‌رود و چک در همان وضعیت می‌ماند
  ('R7P', 'received','payment', 'bounced',     'bounced',   'settle_partial',   true, 'installment', true, false,
   '[{"side":"debit","key":"@fund","amount":"explicit","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"explicit","dim":"party:from"}]',
   'تسویهٔ قسطی چک برگشتی', '05 §2-2-2 R7 (installment)', false),
  ('R7PB','received','payment', 'partially_collected', 'partially_collected', 'settle_partial', true, 'installment', true, false,
   '[{"side":"debit","key":"@fund","amount":"explicit","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"explicit","dim":"party:from"}]',
   'تسویهٔ قسطی باقی‌ماندهٔ وصول بخشی', '05 §2-2-2 R7 (installment after R4)', false),
  ('R7PC','received','payment', 'returned_by_third_party', 'returned_by_third_party', 'settle_partial', true, 'installment', true, false,
   '[{"side":"debit","key":"@fund","amount":"explicit","dim":"fund"},{"side":"credit","key":"treasury.cheque_bounced","amount":"explicit","dim":"party:from"}]',
   'تسویهٔ قسطی چک برگشتی از ثالث', '05 §2-2-2 R7 (installment after R10; RV-TP-23)', false),
  ('R8',  'received','payment', 'bounced',     'replaced',  'replace',          true, 'outstanding', false, false,
   '[{"side":"debit","key":"@holding","amount":"outstanding","dim":"party:from"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'تعویض چک برگشتی', '05 §2-2-2 R8', true),
  ('R8B', 'received','payment', 'partially_collected', 'replaced', 'replace',   true, 'outstanding', false, false,
   '[{"side":"debit","key":"@holding","amount":"outstanding","dim":"party:from"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'تعویض باقی‌ماندهٔ وصول بخشی', '05 §2-2-2 R8 (after R4)', false),
  ('R8C', 'received','payment', 'returned_by_third_party', 'replaced', 'replace', true, 'outstanding', false, false,
   '[{"side":"debit","key":"@holding","amount":"outstanding","dim":"party:from"},{"side":"credit","key":"treasury.cheque_bounced","amount":"outstanding","dim":"party:from"}]',
   'تعویض چک برگشتی از ثالث', '05 §2-2-2 R8 (after R10)', false),
  ('R9',  'received','payment', 'in_hand',     'endorsed',  'endorse',          true, 'face', false, true,
   '[{"side":"debit","key":"@counter","amount":"face","dim":"party:endorsee"},{"side":"credit","key":"@holding","amount":"face","dim":"party:from"}]',
   'خرج چک (انتقال به غیر)', '05 §2-2-2 R9', true),
  ('R10', 'received','payment', 'endorsed',    'returned_by_third_party', 'third_party_return', true, 'face', false, false,
   '[{"side":"debit","key":"treasury.cheque_bounced","amount":"face","dim":"party:from"},{"side":"credit","key":"@counter","amount":"face","dim":"party:endorsee"}]',
   'برگشت از شخص ثالث', '05 §2-2-2 R10', true),
  ('R11', 'received','payment', 'in_hand',     'returned_to_drawer', 'return_to_drawer', true, 'face', false, false,
   '[{"side":"debit","key":"@counter","amount":"face","dim":"party:from"},{"side":"credit","key":"@holding","amount":"face","dim":"party:from"}]',
   'عودت به صادرکننده', '05 §2-2-2 R11', true),
  ('R12', 'received','payment', 'deposited',   'in_hand',   'withdraw_deposit', true, 'outstanding', false, false,
   '[{"side":"debit","key":"@holding","amount":"outstanding","dim":"party:from"},{"side":"credit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"deposit_bank"}]',
   'برگشت از بانک بدون ارائه', '05 §2-2-2 R12', true),
  -- ارائهٔ دوبارهٔ چک برگشتی (RV-X2-02؛ افزوده): مانده دوباره «در جریان وصول» می‌شود و R3/R4/R5 از deposited دوباره ممکن است.
  -- مبالغ R3/R4/R5/R12 «مانده» است (برای واگذاری نخست = اسمی).
  ('R2B', 'received','payment', 'bounced',     'deposited', 'deposit',          true, 'outstanding', true, false,
   '[{"side":"debit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'ارائهٔ دوبارهٔ چک برگشتی به بانک', 'design addition (re-presentation, RV-X2-02)', false),
  ('R2C', 'received','payment', 'partially_collected', 'deposited', 'deposit',  true, 'outstanding', true, false,
   '[{"side":"debit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"fund"},{"side":"credit","key":"@bounce_target","amount":"outstanding","dim":"party:from"}]',
   'ارائهٔ دوبارهٔ باقی‌ماندهٔ وصول بخشی', 'design addition (re-presentation, RV-X2-02)', false),
  ('R2D', 'received','payment', 'returned_by_third_party', 'deposited', 'deposit', true, 'outstanding', true, false,
   '[{"side":"debit","key":"treasury.cheque_in_collection","amount":"outstanding","dim":"fund"},{"side":"credit","key":"treasury.cheque_bounced","amount":"outstanding","dim":"party:from"}]',
   'واگذاری چک برگشتی از ثالث به بانک', 'design addition (re-presentation, RV-X2-02)', false),
  ('R13A','received','payment', 'in_hand',     'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R13B','received','payment', 'deposited',   'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R13C','received','payment', 'partially_collected','cancelled','cancel',     false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R13D','received','payment', 'bounced',     'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R13E','received','payment', 'returned_by_third_party','cancelled','cancel', false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R13F','received','payment', 'endorsed',    'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13', true),
  ('R14', 'received','payment', 'in_hand',     'in_hand',   'reclassify_current', true, 'face', false, false,
   '[{"side":"debit","key":"treasury.cheque_receivable","amount":"face","dim":"party:from"},{"side":"credit","key":"treasury.cheque_receivable_lt","amount":"face","dim":"party:from"}]',
   'انتقال از بلندمدت به جاری', '05 §2-2-2 R14', true),
  -- ---------- چک پرداختی ----------
  ('P1',  'issued','payment', NULL,           'issued',    'issue',            true, 'face', false, false,
   '[{"side":"debit","key":"@counter","amount":"face","dim":"party:payee"},{"side":"credit","key":"@holding_payable","amount":"face","dim":"party:payee"}]',
   'صدور چک', '05 §2-2-3 P1', true),
  ('P2',  'issued','payment', 'issued',       'cleared',   'clear',            true, 'face', true, false,
   '[{"side":"debit","key":"@holding_payable","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.bank","amount":"face","dim":"own_bank"}]',
   'پاس شدن', '05 §2-2-3 P2', true),
  ('P3',  'issued','payment', 'issued',       'bounced',   'bounce',           true, 'face', false, false,
   '[{"side":"debit","key":"@holding_payable","amount":"face","dim":"party:payee"},{"side":"credit","key":"@counter","amount":"face","dim":"party:payee"}]',
   'برگشت چک ما', '05 §2-2-3 P3', true),
  ('P4',  'issued','payment', 'issued',       'returned',  'return',           true, 'face', false, false,
   '[{"side":"debit","key":"@holding_payable","amount":"face","dim":"party:payee"},{"side":"credit","key":"@counter","amount":"face","dim":"party:payee"}]',
   'عودت از گیرنده', '05 §2-2-3 P4', true),
  ('P7',  'issued','payment', 'issued',       'issued',    'reclassify_current', true, 'face', false, false,
   '[{"side":"debit","key":"treasury.cheque_payable_lt","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.cheque_payable","amount":"face","dim":"party:payee"}]',
   'انتقال از بلندمدت به جاری', '05 §2-2-3 P7', true),
  ('X2',  'issued','payment', 'bounced',      'cleared',   'clear_after_bounce', true, 'face', true, false,
   '[{"side":"debit","key":"@counter","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.bank","amount":"face","dim":"own_bank"}]',
   'پاس شدن پس از برگشت (ارائهٔ دوباره)', 'design addition (re-presentation after P3)', false),
  ('X4',  'issued','payment', 'bounced',      'returned',  'return_after_bounce', false, 'none', false, false, '[]',
   'عودت برگ برگشتی پس از تسویهٔ دیگر', 'design addition (after P3, no journal)', false),
  ('XC1', 'issued','payment', 'issued',       'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', 'design addition (mirror of R13)', false),
  -- ---------- چک تضمینی (فقط حساب‌های انتظامی) ----------
  -- G4..G6 (ضمانت صادره): طرف‌ها عمداً برعکس متن پژوهش ۰۵ §۲-۲-۳ است (RV-TP-25): حساب نگهداری زیردفتر 8102
  -- «اسناد تضمینی پرداختی» در قالب ledger ماهیت بدهکار دارد، مثل 8101؛ پس صدور آن را بدهکار می‌کند تا
  -- check_control_accounts برای هر دو نوع ضمانت ماندهٔ هم‌علامت بسنجد. جمع انتظامی و افشا تغییر نمی‌کند (D-T08).
  ('G1',  'received','guarantee', NULL,       'held',      'receive',          true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_received","amount":"face","dim":"party:from"},{"side":"credit","key":"treasury.guarantee_received_contra","amount":"face","dim":"party:from"}]',
   'دریافت چک تضمینی', '05 §2-2-2 (guarantee)', true),
  ('G2',  'received','guarantee', 'held',     'returned_to_drawer', 'return_to_drawer', true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_received_contra","amount":"face","dim":"party:from"},{"side":"credit","key":"treasury.guarantee_received","amount":"face","dim":"party:from"}]',
   'عودت چک تضمینی', '05 §2-2-2 (guarantee)', true),
  ('G3',  'received','guarantee', 'held',     'enforced',  'enforce',          true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_received_contra","amount":"face","dim":"party:from"},{"side":"credit","key":"treasury.guarantee_received","amount":"face","dim":"party:from"}]',
   'به اجرا گذاشتن ضمانت (سپس R1 روی چک تبدیل‌شده)', '05 §2-2-2 (guarantee)', true),
  ('GXR', 'received','guarantee', 'held',     'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', '05 §2-2-2 R13 (guarantee)', false),
  ('G4',  'issued','guarantee', NULL,         'issued',    'issue',            true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_given","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.guarantee_given_contra","amount":"face","dim":"party:payee"}]',
   'صدور چک تضمینی', '05 §2-2-3 (guarantee; memo sides deviate: holding 8102 debit-nature, D-T08)', false),
  ('G5',  'issued','guarantee', 'issued',     'returned',  'return',           true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_given_contra","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.guarantee_given","amount":"face","dim":"party:payee"}]',
   'عودت چک تضمینی ما', '05 §2-2-3 (guarantee; memo sides deviate, D-T08)', false),
  ('G6',  'issued','guarantee', 'issued',     'enforced',  'enforce',          true, 'face', false, false,
   '[{"side":"debit","key":"treasury.guarantee_given_contra","amount":"face","dim":"party:payee"},{"side":"credit","key":"treasury.guarantee_given","amount":"face","dim":"party:payee"}]',
   'اجرای ضمانت علیه ما (سپس P1 روی چک تبدیل‌شده)', '05 §2-2-3 (guarantee; memo sides deviate, D-T08)', false),
  ('GXI', 'issued','guarantee', 'issued',     'cancelled', 'cancel',           false,'none', false, false, '[]', 'ابطال ثبت', 'design addition (guarantee)', false),
  -- ---------- ورود از نرم‌افزار قبلی: رکورد چک با وضعیت جاری، بدون سند (مانده از افتتاحیه) ----------
  ('IMP_RP_IN_HAND',   'received','payment', NULL, 'in_hand',   'import', false, 'none', false, false, '[]', 'ورود: نزد صندوق', '05 §3-9', true),
  ('IMP_RP_DEPOSITED', 'received','payment', NULL, 'deposited', 'import', false, 'none', false, false, '[]', 'ورود: در جریان وصول', '05 §3-9', true),
  ('IMP_RP_BOUNCED',   'received','payment', NULL, 'bounced',   'import', false, 'none', false, false, '[]', 'ورود: برگشتی', '05 §3-9', true),
  ('IMP_RG_HELD',      'received','guarantee', NULL, 'held',    'import', false, 'none', false, false, '[]', 'ورود: ضمانت نزد ما', '05 §3-9', true),
  ('IMP_IP_ISSUED',    'issued','payment', NULL, 'issued',      'import', false, 'none', false, false, '[]', 'ورود: صادرهٔ پاس‌نشده', '05 §3-9', true),
  ('IMP_IG_ISSUED',    'issued','guarantee', NULL, 'issued',    'import', false, 'none', false, false, '[]', 'ورود: ضمانت صادره', '05 §3-9', true)
ON CONFLICT (code) DO UPDATE SET
  direction = EXCLUDED.direction, purpose = EXCLUDED.purpose, from_state = EXCLUDED.from_state, to_state = EXCLUDED.to_state,
  op = EXCLUDED.op, requires_journal = EXCLUDED.requires_journal, amount_rule = EXCLUDED.amount_rule,
  requires_fund = EXCLUDED.requires_fund, requires_counterparty = EXCLUDED.requires_counterparty,
  journal_template = EXCLUDED.journal_template, name_fa = EXCLUDED.name_fa, research_ref = EXCLUDED.research_ref,
  is_research_row = EXCLUDED.is_research_row;

-- درگاه‌های پرداخت (رجیستری آداپترهای integrations). status=blocked یعنی پیکربندی جدید ممنوع.
-- واحد مبلغ API فقط برای تبدیل در آداپتر است؛ ذخیره همیشه ریال صحیح.
CREATE TABLE IF NOT EXISTS treasury.gateway_provider (
  code               text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,30}$'),
  name_fa            text NOT NULL,
  provider_kind      text NOT NULL CHECK (provider_kind IN ('psp_bank','payment_facilitator')),
  psp_code           text REFERENCES ref.psp(code),
  api_amount_unit    core.amount_unit NOT NULL,
  verify_deadline_s  integer CHECK (verify_deadline_s > 0),
  needs_settle       boolean NOT NULL DEFAULT false,
  supports_inquiry   boolean NOT NULL,
  supports_refund    boolean NOT NULL,
  status             text NOT NULL CHECK (status IN ('active','deprecated','blocked')),
  status_note        text,
  source             text NOT NULL,
  confidence         text NOT NULL CHECK (confidence IN ('high','medium','low')),
  data_version       text NOT NULL,
  CHECK (status = 'active' OR status_note IS NOT NULL),
  CHECK (provider_kind = 'payment_facilitator' OR psp_code IS NOT NULL)
);
INSERT INTO treasury.gateway_provider (code, name_fa, provider_kind, psp_code, api_amount_unit, verify_deadline_s, needs_settle,
                                       supports_inquiry, supports_refund, status, status_note, source, confidence, data_version) VALUES
  ('zarinpal', 'زرین‌پال',        'payment_facilitator', NULL, 'IRR', NULL, false, true,  true,  'active', NULL, 'research-05 §2-6-1 (official SDK)', 'high', 'gw-v1'),
  ('zibal',    'زیبال',           'payment_facilitator', NULL, 'IRR', NULL, false, true,  false, 'active', NULL, 'research-05 §2-6-1', 'high', 'gw-v1'),
  ('vandar',   'وندار',           'payment_facilitator', NULL, 'IRR', NULL, false, true,  false, 'active', NULL, 'research-05 §2-6-1 (multipay only)', 'medium', 'gw-v1'),
  ('payping',  'پی‌پینگ',          'payment_facilitator', NULL, 'IRT', NULL, false, false, false, 'active', NULL, 'research-05 §2-6-1 (multipay only)', 'medium', 'gw-v1'),
  ('nextpay',  'نکست‌پی',          'payment_facilitator', NULL, 'IRT', NULL, false, false, false, 'active', NULL, 'research-05 §2-6-1 (multipay only)', 'medium', 'gw-v1'),
  ('jibit',    'جیبیت',           'payment_facilitator', NULL, 'IRR', NULL, false, true,  false, 'active', NULL, 'research-05 §2-6-1 (multipay only)', 'medium', 'gw-v1'),
  ('sep',      'سامان (SEP)',     'psp_bank', 'sep',          'IRR', 1800, false, false, false, 'active', NULL, 'research-05 §2-6-1', 'high', 'gw-v1'),
  ('mellat',   'به‌پرداخت ملت',    'psp_bank', 'behpardakht',  'IRR', NULL, true,  true,  false, 'active', NULL, 'research-05 §2-6-1 (codes 43/45 duplicate, 48 reversed)', 'high', 'gw-v1'),
  ('sadad',    'سداد',            'psp_bank', 'sadad',        'IRR', NULL, false, false, false, 'active', NULL, 'research-05 §2-6-1', 'high', 'gw-v1'),
  ('idpay',    'آیدی‌پی',          'payment_facilitator', NULL, 'IRR', NULL, false, false, false, 'blocked',
   'removed from multipay 2025-02-20 (suspicious activity); not recommended', 'research-05 §2-6-1', 'high', 'gw-v1')
ON CONFLICT (code) DO NOTHING;

-- فرهنگ مترادف سرستون صورتحساب (تشخیص خودکار). synonym نرمال‌شده با core.fa_search_key.
CREATE TABLE IF NOT EXISTS treasury.statement_header_synonym (
  field         text NOT NULL CHECK (field IN ('date','time','datetime','value_date','description','debit','credit',
                                               'amount','balance','reference','cheque_no','deposit_id','branch','counterparty',
                                               'counterparty_card')),
  synonym       text NOT NULL CHECK (synonym = core.fa_search_key(synonym) AND char_length(synonym) BETWEEN 1 AND 80),
  weight        numeric(4,2) NOT NULL DEFAULT 1 CHECK (weight > 0 AND weight <= 10),
  data_version  text NOT NULL,
  PRIMARY KEY (field, synonym)
);
INSERT INTO treasury.statement_header_synonym (field, synonym, weight, data_version)
SELECT v.f, core.fa_search_key(v.s), v.w, 'stmt-syn-v1' FROM (VALUES
  ('date','تاریخ',1.0), ('date','تاریخ تراکنش',2.0), ('date','تاریخ سند',1.5), ('date','تاریخ ثبت',1.5),
  ('time','ساعت',1.5), ('time','زمان',1.0),
  ('description','شرح',2.0), ('description','شرح تراکنش',2.5), ('description','شرح عملیات',2.0), ('description','توضیحات',1.5), ('description','بابت',1.0),
  ('debit','برداشت',2.5), ('debit','بدهکار',2.0), ('debit','مبلغ برداشت',3.0), ('debit','بدهکار (ریال)',3.0),
  ('credit','واریز',2.5), ('credit','بستانکار',2.0), ('credit','مبلغ واریز',3.0), ('credit','بستانکار (ریال)',3.0),
  ('amount','مبلغ',1.0), ('amount','مبلغ تراکنش',2.0),
  ('balance','مانده',2.5), ('balance','موجودی',2.0), ('balance','مانده حساب',3.0),
  ('reference','شماره سند',2.0), ('reference','شماره پیگیری',2.5), ('reference','شماره مرجع',2.5), ('reference','کد رهگیری',2.5), ('reference','شماره ارجاع',2.0),
  ('cheque_no','شماره چک',3.0), ('cheque_no','سریال چک',3.0),
  ('deposit_id','شناسه واریز',3.0), ('deposit_id','شناسه پرداخت',2.5),
  ('branch','کد شعبه',2.0), ('branch','شعبه',1.0), ('branch','نام شعبه',1.5),
  ('counterparty','نام واریزکننده',2.5), ('counterparty','شبای مقصد',2.0),
  -- شمارهٔ کارت مبدأ هرگز در counterparty نمی‌رود: نرمال‌ساز آن را ماسک و در counterparty_card_masked می‌گذارد (RV-TP-08)
  ('counterparty_card','شماره کارت مبدا',2.5), ('counterparty_card','کارت مبدا',2.0)
) AS v(f, s, w)
ON CONFLICT DO NOTHING;

-- قواعد کلیدواژهٔ شرح (طبقه‌بندی اولیه؛ پژوهش ۰۵ §۲-۳-۴). الگو regex روی شرح نرمال‌شده است.
CREATE TABLE IF NOT EXISTS treasury.statement_keyword (
  code                   text PRIMARY KEY CHECK (code ~ '^[a-z][a-z0-9_]{1,40}$'),
  pattern                text NOT NULL,
  txn_class              text NOT NULL CHECK (txn_class IN ('paya','satna','pol','card_transfer','pos_settlement','ipg_settlement',
                                                            'cheque','bank_fee','interest','atm','loan','internal','other')),
  direction              text CHECK (direction IN ('in','out')),
  suggested_posting_key  text,
  priority               smallint NOT NULL DEFAULT 100,
  confidence             text NOT NULL CHECK (confidence IN ('high','medium','low')),
  data_version           text NOT NULL
);

-- پروفایل سراسری ورود صورتحساب (منتشرشده از پنل مالک). config: نگاشت ستون، قالب تاریخ، حالت مبلغ، ترتیب، پانویس.
CREATE TABLE IF NOT EXISTS treasury.statement_profile_global (
  code                text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_.-]{1,60}$'),
  version             integer NOT NULL CHECK (version >= 1),
  bank_code           text REFERENCES ref.bank(code),
  name_fa             text NOT NULL,
  config              jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
  status              text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','retired')),
  sample_fixture_ref  text,
  source              text NOT NULL,
  confidence          text NOT NULL CHECK (confidence IN ('high','medium','low')),
  published_at        timestamptz,
  PRIMARY KEY (code, version),
  CHECK (status <> 'published' OR published_at IS NOT NULL)
);
INSERT INTO treasury.statement_profile_global (code, version, bank_code, name_fa, config, status, source, confidence, published_at) VALUES
  ('generic.split', 1, NULL, 'عمومی: ستون برداشت و واریز جدا',
   '{"amount_mode":"split","date_formats":["jalali_slash","jalali_compact","jalali_dash"],"header_detect":"synonym_score","order":"auto","amount_unit":"IRR","footer_regex":"(جمع|مجموع)"}',
   'published', 'design default; per-bank profiles come from pilot samples (research-05 §4 Q1)', 'low', '2026-11-17T00:00:00Z'),
  ('generic.signed', 1, NULL, 'عمومی: یک ستون مبلغ با علامت',
   '{"amount_mode":"signed","date_formats":["jalali_slash","jalali_compact","jalali_dash"],"header_detect":"synonym_score","order":"auto","amount_unit":"IRR","footer_regex":"(جمع|مجموع)"}',
   'published', 'design default', 'low', '2026-11-17T00:00:00Z')
ON CONFLICT DO NOTHING;

-- =====================================================================
-- ۳. توابع کمکی treasury
-- =====================================================================
-- کارت فقط ماسک‌شده: ۱۶ نویسه، ۴ تا ۶ رقم اول، دست‌کم ۲ ستاره، ۴ رقم آخر. شمارهٔ کامل هرگز ذخیره نمی‌شود.
CREATE OR REPLACE FUNCTION treasury.is_masked_pan(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT coalesce(char_length(p) = 16 AND p ~ '^[0-9]{4,6}\*{2,8}[0-9]{4}$', false)
$$;

CREATE OR REPLACE FUNCTION treasury.all_masked_pans(p text[]) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT coalesce(bool_and(treasury.is_masked_pan(x)), true) FROM unnest(p) AS x
$$;

-- شمارهٔ کامل کارت در متن آزاد (RV-TP-08، INV-TRS-02): هر رشتهٔ ۱۶ رقمی جدا (ارقام فارسی/عربی هم)، با جداکنندهٔ
-- اختیاری فاصله یا خط تیره بین گروه‌های ۴تایی، که از Luhn بگذرد «کارت» است. نرمال‌ساز (statement/normalize.py) و
-- سرویس‌ها همین الگو را پیش از ذخیره با treasury.mask_pans ماسک می‌کنند؛ CHECK ستون‌های متن آزاد همین را می‌سنجد.
CREATE OR REPLACE FUNCTION treasury.luhn_ok(p_digits text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT p_digits ~ '^[0-9]{12,19}$' AND
         (SELECT sum(CASE WHEN (n - i) % 2 = 1 THEN (CASE WHEN d * 2 > 9 THEN d * 2 - 9 ELSE d * 2 END) ELSE d END) % 10 = 0
            FROM (SELECT i, substr(p_digits, i, 1)::int AS d, char_length(p_digits) AS n
                    FROM generate_series(1, char_length(p_digits)) AS i) x)
$$;
CREATE OR REPLACE FUNCTION treasury.pan_candidates(p text) RETURNS SETOF text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT m[1] FROM regexp_matches(translate(coalesce(p, ''), '۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'),
                                  '(?<![0-9])([0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4})(?![0-9])', 'g') AS m
$$;
CREATE OR REPLACE FUNCTION treasury.contains_pan(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT coalesce(bool_or(treasury.luhn_ok(regexp_replace(c, '[ -]', '', 'g'))), false) FROM treasury.pan_candidates(p) AS c
$$;
-- ماسک: ۶ رقم اول + ****** + ۴ رقم آخر (همان قالب is_masked_pan). ارقام فارسی پیش از جست‌وجو به لاتین برگردانده می‌شوند.
CREATE OR REPLACE FUNCTION treasury.mask_pans(p text) RETURNS text
LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE v text := translate(p, '۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789'); c text; d text;
BEGIN
  IF p IS NULL OR NOT treasury.contains_pan(p) THEN RETURN p; END IF;
  FOR c IN SELECT * FROM treasury.pan_candidates(v) LOOP
    d := regexp_replace(c, '[ -]', '', 'g');
    IF treasury.luhn_ok(d) THEN
      v := replace(v, c, left(d, 6) || '******' || right(d, 4));
    END IF;
  END LOOP;
  RETURN v;
END $$;

-- شخص مؤثر (پس از ادغام). parties ادغام زنجیره‌ای را فشرده می‌کند، پس یک گام کافی است.
CREATE OR REPLACE FUNCTION treasury.canonical_party(p_tenant uuid, p_party uuid) RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT coalesce(p.merged_into_id, p.id) FROM parties.party p WHERE p.tenant_id = p_tenant AND p.id = p_party
$$;

-- مقدار بُعد «شخص» مؤثر (پس از ادغام بُعدها) برای یک شخص؛ مبنای مقایسهٔ زیردفتر اشخاص با GL
CREATE OR REPLACE FUNCTION treasury.party_dim(p_tenant uuid, p_party uuid) RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT coalesce(dv.merged_into_id, dv.id) FROM ledger.dimension_value dv
    JOIN ledger.dimension_type t ON t.tenant_id = dv.tenant_id AND t.id = dv.dimension_type_id AND t.code = 'party'
   WHERE dv.tenant_id = p_tenant AND dv.source_module = 'parties' AND dv.source_entity_id = p_party
   ORDER BY dv.merged_into_id NULLS FIRST LIMIT 1
$$;

-- مقدار بُعد دفتر کل یک «منبع وجه» باید از نوع درست و متعلق به همین موجودیت باشد.
CREATE OR REPLACE FUNCTION treasury.assert_fund_dimension(p_tenant uuid, p_dim_value uuid, p_type_code text, p_entity uuid)
RETURNS void LANGUAGE plpgsql STABLE AS $$
DECLARE v_type text; v_module text; v_entity uuid;
BEGIN
  IF p_dim_value IS NULL THEN RETURN; END IF;
  SELECT t.code, v.source_module, v.source_entity_id INTO v_type, v_module, v_entity
    FROM ledger.dimension_value v JOIN ledger.dimension_type t ON t.tenant_id = v.tenant_id AND t.id = v.dimension_type_id
   WHERE v.tenant_id = p_tenant AND v.id = p_dim_value;
  IF v_type IS DISTINCT FROM p_type_code OR v_module IS DISTINCT FROM 'treasury' OR v_entity IS DISTINCT FROM p_entity THEN
    PERFORM core.raise_hk('HK_TRS_FUND_DIMENSION',
      format('dimension value must be type %s owned by treasury entity %s (got type %s, module %s, entity %s)',
             p_type_code, p_entity, v_type, v_module, v_entity));
  END IF;
END $$;

-- محافظ عمومی «ستون‌های فهرست‌شده پس از درج تغییرناپذیرند» به core منتقل شد (core.freeze_columns، 06:CR-T12 انجام‌شده در ۰۲).
-- نسخهٔ قدیمی treasury هیچ تریگری نداشت (کد مرده؛ محل جهش‌ناپذیر گام mutation:treasury_pos) و برداشته می‌شود.
DROP FUNCTION IF EXISTS treasury.freeze_columns();

-- =====================================================================
-- ۴. منابع وجه: حساب بانکی، صندوق، تنخواه، پایانهٔ کارتخوان، حساب درگاه
-- =====================================================================
CREATE TABLE IF NOT EXISTS treasury.bank_account (
  tenant_id                    uuid NOT NULL REFERENCES core.tenant(id),
  id                           uuid NOT NULL DEFAULT uuidv7(),
  company_id                   uuid NOT NULL,
  branch_id                    uuid,
  code                         text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name                         text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  bank_code                    text NOT NULL REFERENCES ref.bank(code),
  bank_branch_code             text CHECK (bank_branch_code ~ '^[0-9]{1,6}$'),
  bank_branch_name             text CHECK (bank_branch_name = core.fa_normalize_text(bank_branch_name)),
  account_no                   text CHECK (account_no ~ '^[0-9][0-9./-]{2,30}$'),
  sheba                        text CHECK (sheba IS NULL OR ref.is_valid_sheba(sheba)),
  card_masks                   text[] NOT NULL DEFAULT '{}' CHECK (treasury.all_masked_pans(card_masks)),
  account_type                 text NOT NULL CHECK (account_type IN ('current','qard_hasan_savings','short_term_deposit',
                                                                     'long_term_deposit','foreign_currency','other')),
  currency                     char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  holder_name                  text CHECK (holder_name = core.fa_normalize_text(holder_name)),
  supports_deposit_id          boolean NOT NULL DEFAULT false,
  dimension_value_id           uuid,
  sheba_verified_owner         text,
  sheba_verified_at            timestamptz,
  sheba_verification_provider  text,
  sheba_verification_ref       text,
  opened_on                    date,
  closed_on                    date,
  is_active                    boolean NOT NULL DEFAULT true,
  created_by                   uuid,
  created_at                   timestamptz NOT NULL DEFAULT now(),
  updated_at                   timestamptz NOT NULL DEFAULT now(),
  row_version                  integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dimension_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT bank_account_identifier CHECK (num_nonnulls(sheba, account_no) >= 1),
  CONSTRAINT bank_account_verification CHECK ((sheba_verified_at IS NULL) = (sheba_verified_owner IS NULL)
                                              AND (sheba_verified_at IS NULL) = (sheba_verification_provider IS NULL)),
  CONSTRAINT bank_account_closed CHECK (closed_on IS NULL OR NOT is_active),
  CONSTRAINT bank_account_fx CHECK ((account_type = 'foreign_currency') = (currency <> 'IRR'))
);
SELECT core.enable_tenant_rls('treasury.bank_account');
CREATE UNIQUE INDEX IF NOT EXISTS bank_account_sheba_uq ON treasury.bank_account (tenant_id, sheba) WHERE sheba IS NOT NULL;

CREATE TABLE IF NOT EXISTS treasury.cash_box (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  branch_id           uuid,
  code                text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name                text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  kind                text NOT NULL DEFAULT 'main' CHECK (kind IN ('main','pos_drawer','safe','other')),
  currency            char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  custodian_user_id   uuid,
  dimension_value_id  uuid,
  allow_negative      boolean NOT NULL DEFAULT false,
  is_active           boolean NOT NULL DEFAULT true,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, custodian_user_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, dimension_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cash_box_pos_branch CHECK (kind <> 'pos_drawer' OR branch_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.cash_box');

-- تنخواه‌گردان: نگه‌دارنده یک شخص (کارمند) است؛ سقف تنخواه (imprest) مبنای درخواست جایگزینی است.
CREATE TABLE IF NOT EXISTS treasury.petty_cash_fund (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  branch_id            uuid,
  code                 text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name                 text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  custodian_party_id   uuid NOT NULL,
  custodian_user_id    uuid,
  currency             char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  imprest_amount       core.amount NOT NULL CHECK (imprest_amount > 0),
  dimension_value_id   uuid,
  status               text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','closed')),
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, custodian_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, custodian_user_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, dimension_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id)
);
SELECT core.enable_tenant_rls('treasury.petty_cash_fund');

-- پایانهٔ کارتخوان (دستگاه PSP؛ نوع بُعد «card_terminal» در دفتر کل، تا تغییر نام ledger «pos_terminal»؛ CR-T10).
-- با pos.terminal (ایستگاه صندوق) فرق دارد.
CREATE TABLE IF NOT EXISTS treasury.card_terminal (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  company_id                  uuid NOT NULL,
  branch_id                   uuid,
  psp_code                    text NOT NULL REFERENCES ref.psp(code),
  terminal_no                 text NOT NULL CHECK (terminal_no ~ '^[0-9A-Za-z]{4,16}$'),
  merchant_no                 text CHECK (merchant_no ~ '^[0-9A-Za-z]{4,20}$'),
  name                        text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  settlement_bank_account_id  uuid NOT NULL,
  connection                  text NOT NULL DEFAULT 'standalone' CHECK (connection IN ('standalone','pc_pos','android_integrated')),
  split_rules                 jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(split_rules) = 'array'),
  tax_file_linked             boolean NOT NULL DEFAULT false,
  dimension_value_id          uuid,
  is_active                   boolean NOT NULL DEFAULT true,
  created_by                  uuid,
  created_at                  timestamptz NOT NULL DEFAULT now(),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, psp_code, terminal_no),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, settlement_bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dimension_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id)
);
SELECT core.enable_tenant_rls('treasury.card_terminal');

-- حساب درگاه پرداخت خودِ مستأجر (پول مشتریان مستأجر هرگز از درگاه حساب‌کتاب عبور نمی‌کند).
-- اعتبارنامه فقط مهروموم‌شده (envelope؛ KeyManager) است و hk_readonly آن را نمی‌بیند.
CREATE TABLE IF NOT EXISTS treasury.gateway_account (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  company_id                  uuid NOT NULL,
  code                        text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name                        text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  provider_code               text NOT NULL REFERENCES treasury.gateway_provider(code),
  mode                        text NOT NULL DEFAULT 'live' CHECK (mode IN ('sandbox','live')),
  merchant_public_ref         text CHECK (char_length(merchant_public_ref) BETWEEN 1 AND 100),
  credentials_sealed          bytea NOT NULL CHECK (octet_length(credentials_sealed) BETWEEN 16 AND 16384),
  credentials_key_ref         text NOT NULL CHECK (credentials_key_ref ~ '^[a-z][a-z0-9:._/-]{2,200}$'),
  callback_base_url           text NOT NULL CHECK (callback_base_url ~ '^https://[A-Za-z0-9.-]+(:[0-9]{2,5})?(/[A-Za-z0-9._~/-]*)?$'),
  settlement_bank_account_id  uuid NOT NULL,
  settles_net_of_fee          boolean NOT NULL DEFAULT true,
  dimension_value_id          uuid,
  is_active                   boolean NOT NULL DEFAULT true,
  created_by                  uuid,
  created_at                  timestamptz NOT NULL DEFAULT now(),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, settlement_bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, dimension_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id)
);
SELECT core.enable_tenant_rls('treasury.gateway_account');

-- =====================================================================
-- ۵. اسناد خزانه: دریافت/پرداخت، اقلام باز و تسویه، انتقال وجه، شمارش نقد، تنخواه
-- =====================================================================
-- سند دریافت/پرداخت (چندابزاری). چرخه: draft → posted → cancelled (با سند برگشت). سطرهای ابزار و
-- طرف حساب فقط در draft تغییر می‌کنند. شماره: core.number_next با doc_type = treasury.receipt|treasury.payment.
CREATE TABLE IF NOT EXISTS treasury.money_document (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  branch_id            uuid,
  direction            text NOT NULL CHECK (direction IN ('receipt','payment')),
  doc_date             date NOT NULL,
  party_id             uuid,
  currency             char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  total_amount         core.amount NOT NULL CHECK (total_amount > 0),
  status               text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  number_issued_id     uuid,
  doc_no               text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  journal_id           uuid,
  cancel_journal_id    uuid,
  cancelled_at         timestamptz,
  cancel_reason        text,
  origin               text NOT NULL DEFAULT 'manual'
                       CHECK (origin IN ('manual','pos','gateway','statement','migration','payroll','api','petty_cash','assistant')),
  origin_ref           uuid,
  input_amount_unit    core.amount_unit,
  description          text,
  approval_request_id  uuid,
  approval_subject     text NOT NULL DEFAULT 'treasury.money_document' CHECK (approval_subject = 'treasury.money_document'),
  posted_by            uuid,
  posted_at            timestamptz,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  -- قرارداد RV-CORE-26: تأیید «همین سند» (FK چهارستونی)؛ وضعیت approved در ثبت با core.approval_assert_approved (money_document_post_guard)
  FOREIGN KEY (tenant_id, approval_request_id, approval_subject, id) REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT money_doc_posted_cols CHECK ((status IN ('posted','cancelled'))
        = (journal_id IS NOT NULL AND number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CONSTRAINT money_doc_cancel_cols CHECK ((status = 'cancelled')
        = (cancel_journal_id IS NOT NULL AND cancelled_at IS NOT NULL AND char_length(btrim(coalesce(cancel_reason, ''))) >= 5)),
  CONSTRAINT money_doc_cancel_distinct CHECK (cancel_journal_id IS NULL OR cancel_journal_id <> journal_id),
  CONSTRAINT money_doc_input_unit CHECK (origin NOT IN ('api','migration') OR input_amount_unit IS NOT NULL),
  CONSTRAINT money_doc_origin_ref CHECK (origin IN ('manual','api','assistant','migration') OR origin_ref IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.money_document');
CREATE UNIQUE INDEX IF NOT EXISTS money_document_number_uq ON treasury.money_document (tenant_id, number_issued_id)
  WHERE number_issued_id IS NOT NULL;
-- یک سند زنده به ازای هر مبدأ خودکار (رسید صندوق، پرداخت درگاه، سطر صورتحساب): idempotency ساختاری
CREATE UNIQUE INDEX IF NOT EXISTS money_document_origin_uq ON treasury.money_document (tenant_id, origin, origin_ref)
  WHERE origin_ref IS NOT NULL AND status <> 'cancelled';
CREATE INDEX IF NOT EXISTS money_document_party_idx ON treasury.money_document (tenant_id, party_id, doc_date);
CREATE INDEX IF NOT EXISTS money_document_date_idx ON treasury.money_document (tenant_id, company_id, doc_date);

-- اقلام باز طرف‌حساب (زیردفتر تسویه). فاکتور فروش/خرید، برگشتی، رسید و پرداخت هر کدام یک قلم‌اند؛
-- direction اثر در حساب شخص است (debit = بدهی شخص به ما بیشتر/طلب ما کمتر). sales، purchase، payroll و خود treasury
-- اقلام را از راه OpenItemService.register در همان تراکنش ثبت سند مبدأ درج می‌کنند.
CREATE TABLE IF NOT EXISTS treasury.open_item (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  company_id        uuid NOT NULL,
  branch_id         uuid,
  party_id          uuid NOT NULL,
  party_role        text NOT NULL CHECK (party_role IN ('customer','supplier','employee','other')),
  account_class     text NOT NULL CHECK (account_class IN ('receivable','payable')),
  direction         text NOT NULL CHECK (direction IN ('debit','credit')),
  source_module     text NOT NULL CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type   text NOT NULL CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id     uuid NOT NULL,
  source_doc_no     text,
  source_line_key   text NOT NULL DEFAULT 'main' CHECK (source_line_key ~ '^[a-z0-9][a-z0-9:._-]{0,59}$'),
  doc_date          date NOT NULL,
  due_date          date NOT NULL,
  currency          char(3) NOT NULL REFERENCES ref.currency(code),
  amount            core.amount NOT NULL CHECK (amount > 0),
  amount_base       core.amount NOT NULL CHECK (amount_base > 0),
  allocated_amount  core.amount NOT NULL DEFAULT 0 CHECK (allocated_amount >= 0),
  status            text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed','cancelled')),
  journal_id        uuid,
  account_id        uuid,     -- حساب کنترل GL سطر شخص در سند مبدأ (RV-IT2-04)؛ اگر داده نشود از سند حل می‌شود؛ در commit اجباری
  cancelled_at      timestamptz,
  cancel_date       date,      -- تاریخ دفتری ابطال (= تاریخ سند برگشت؛ پیش‌فرض روز ابطال)؛ مبنای زیردفتر «در تاریخ»
  cancel_reason     text,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  row_version       integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  CONSTRAINT open_item_allocated CHECK (allocated_amount <= amount),
  CONSTRAINT open_item_status CHECK (status = 'cancelled' OR (status = 'closed') = (allocated_amount = amount)),
  CONSTRAINT open_item_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)
                                     AND (status = 'cancelled') = (cancel_date IS NOT NULL)
                                     AND (status <> 'cancelled' OR allocated_amount = 0)),
  CONSTRAINT open_item_due CHECK (due_date >= doc_date)
);
SELECT core.enable_tenant_rls('treasury.open_item');
CREATE UNIQUE INDEX IF NOT EXISTS open_item_source_uq ON treasury.open_item
  (tenant_id, source_module, source_doc_type, source_doc_id, source_line_key) WHERE status <> 'cancelled';
CREATE INDEX IF NOT EXISTS open_item_party_open_idx ON treasury.open_item (tenant_id, company_id, party_id, due_date)
  WHERE status = 'open';

-- تسویه (تخصیص): جفت کردن یک قلم بدهکار با یک قلم بستانکار. فقط درج یا «برگشت» (active → reversed).
CREATE TABLE IF NOT EXISTS treasury.allocation (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  debit_item_id    uuid NOT NULL,
  credit_item_id   uuid NOT NULL,
  amount           core.amount NOT NULL CHECK (amount > 0),
  currency         char(3) NOT NULL REFERENCES ref.currency(code),
  allocation_date  date NOT NULL,
  kind             text NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal','offset')),
  journal_id       uuid,     -- سند تهاتر، طبقه‌بندی بین دو حساب کنترل، یا تفاوت تسعیر تحقق‌یافته (source = treasury.allocation/<id>)
  -- مبلغ پایهٔ مصرف‌شده از هر قلم (به نسبت مبلغ؛ آخرین تخصیص باقی‌مانده) و تفاوت تسعیر تحقق‌یافته = credit_base − debit_base (RV-X3-01)
  debit_base       core.amount NOT NULL DEFAULT 0 CHECK (debit_base >= 0),
  credit_base      core.amount NOT NULL DEFAULT 0 CHECK (credit_base >= 0),
  fx_diff_base     core.amount NOT NULL DEFAULT 0,
  reverse_journal_id uuid,
  source           text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','auto','pos','gateway','statement','migration','payroll','write_off')),
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','reversed')),
  reversed_at      timestamptz,
  reverse_date     date,       -- تاریخ دفتری برگشت تخصیص (پیش‌فرض روز برگشت)؛ مبنای زیردفتر «در تاریخ»
  reversed_by      uuid,
  reverse_reason   text,
  created_by       uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, debit_item_id) REFERENCES treasury.open_item(tenant_id, id),
  FOREIGN KEY (tenant_id, credit_item_id) REFERENCES treasury.open_item(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reverse_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, reversed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT allocation_distinct CHECK (debit_item_id <> credit_item_id),
  CONSTRAINT allocation_fx CHECK (fx_diff_base = credit_base - debit_base AND (fx_diff_base = 0 OR journal_id IS NOT NULL)),
  CONSTRAINT allocation_reverse_journal CHECK (status <> 'reversed' OR journal_id IS NULL OR reverse_journal_id IS NOT NULL),
  CONSTRAINT allocation_reversed CHECK ((status = 'reversed') = (reversed_at IS NOT NULL) AND (status = 'reversed') = (reverse_date IS NOT NULL)
                                       AND (status <> 'reversed' OR char_length(btrim(coalesce(reverse_reason, ''))) >= 5)),
  CONSTRAINT allocation_offset_journal CHECK (kind <> 'offset' OR journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.allocation');
CREATE INDEX IF NOT EXISTS allocation_debit_idx ON treasury.allocation (tenant_id, debit_item_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS allocation_credit_idx ON treasury.allocation (tenant_id, credit_item_id) WHERE status = 'active';

-- سوخت مطالبات (RV-X2-06): بدهی وصول‌نشدنی شخص با سند «هزینهٔ مطالبات سوخت‌شده / دریافتنی[شخص]» (کلید treasury.bad_debt_expense)
-- بسته می‌شود؛ یک قلم باز بستانکار با منبع treasury.write_off/<id> ساخته و با تخصیص source='write_off' به قلم بدهکار جفت می‌شود، پس
-- سنی بدهی و GL هم‌خوان می‌مانند. مجوز critical و تأیید اجباری. وصول بعدی: برگشت سوخت (سند برگشت، برگشت تخصیص، ابطال قلم) و
-- سپس دریافت عادی. مالیات بر ارزش افزودهٔ صورتحساب ثبت‌شده در مؤدیان برگشت نمی‌خورد.
CREATE TABLE IF NOT EXISTS treasury.receivable_write_off (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  party_id             uuid NOT NULL,
  debit_item_id        uuid NOT NULL,
  credit_item_id       uuid,
  amount               core.amount NOT NULL CHECK (amount > 0),
  currency             char(3) NOT NULL REFERENCES ref.currency(code),
  write_off_date       date NOT NULL,
  reason               text NOT NULL CHECK (char_length(btrim(reason)) >= 10),
  approval_request_id  uuid NOT NULL,
  approval_subject     text NOT NULL DEFAULT 'treasury.write_off' CHECK (approval_subject = 'treasury.write_off'),
  journal_id           uuid NOT NULL,
  status               text NOT NULL DEFAULT 'posted' CHECK (status IN ('posted','reversed')),
  reverse_journal_id   uuid,
  reversed_at          timestamptz,
  reverse_reason       text,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, debit_item_id) REFERENCES treasury.open_item(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, credit_item_id) REFERENCES treasury.open_item(tenant_id, company_id, id),
  -- قرارداد RV-CORE-26: تأیید «همین سند» (FK چهارستونی)؛ وضعیت approved در درج با core.approval_assert_approved
  FOREIGN KEY (tenant_id, approval_request_id, approval_subject, id) REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reverse_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT write_off_reversed CHECK ((status = 'reversed') = (reverse_journal_id IS NOT NULL AND reversed_at IS NOT NULL
                                       AND char_length(btrim(coalesce(reverse_reason, ''))) >= 10))
);
SELECT core.enable_tenant_rls('treasury.receivable_write_off');

-- انتقال وجه داخلی بین صندوق، بانک و تنخواه (واریز نقد به بانک، برداشت، جایگزینی تنخواه، تخلیهٔ کشوی صندوق).
-- via_in_transit: دو مرحله (ارسال ← «وجوه در راه» ← دریافت). draft → sent → posted یا draft → posted؛ لغو با سند برگشت.
CREATE TABLE IF NOT EXISTS treasury.fund_transfer (
  tenant_id                uuid NOT NULL REFERENCES core.tenant(id),
  id                       uuid NOT NULL DEFAULT uuidv7(),
  company_id               uuid NOT NULL,
  branch_id                uuid,
  doc_date                 date NOT NULL,
  amount                   core.amount NOT NULL CHECK (amount > 0),
  currency                 char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  fee_amount               core.amount NOT NULL DEFAULT 0 CHECK (fee_amount >= 0),
  from_cash_box_id         uuid,
  from_bank_account_id     uuid,
  from_petty_cash_fund_id  uuid,
  to_cash_box_id           uuid,
  to_bank_account_id       uuid,
  to_petty_cash_fund_id    uuid,
  purpose                  text NOT NULL DEFAULT 'transfer'
                           CHECK (purpose IN ('transfer','deposit_cash','withdraw_cash','petty_replenish','pos_drop','pos_float')),
  transfer_method          text CHECK (transfer_method IN ('internal','paya','satna','pol','card_to_card','cash','unknown')),
  reference_no             text CHECK (char_length(reference_no) BETWEEN 1 AND 40),
  via_in_transit           boolean NOT NULL DEFAULT false,
  received_date            date,
  status                   text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','sent','posted','cancelled')),
  number_issued_id         uuid,
  doc_no                   text,
  journal_id               uuid,
  receive_journal_id       uuid,
  cancel_journal_id        uuid,
  cancel_reason            text,
  origin                   text NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','pos','statement','migration','api')),
  origin_ref               uuid,
  description              text,
  created_by               uuid,
  created_at               timestamptz NOT NULL DEFAULT now(),
  updated_at               timestamptz NOT NULL DEFAULT now(),
  row_version              integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, from_cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, from_bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, from_petty_cash_fund_id) REFERENCES treasury.petty_cash_fund(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, to_cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, to_bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, to_petty_cash_fund_id) REFERENCES treasury.petty_cash_fund(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, receive_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT fund_transfer_one_source CHECK (num_nonnulls(from_cash_box_id, from_bank_account_id, from_petty_cash_fund_id) = 1),
  CONSTRAINT fund_transfer_one_target CHECK (num_nonnulls(to_cash_box_id, to_bank_account_id, to_petty_cash_fund_id) = 1),
  CONSTRAINT fund_transfer_not_self CHECK ((from_cash_box_id IS DISTINCT FROM to_cash_box_id OR from_cash_box_id IS NULL)
        AND (from_bank_account_id IS DISTINCT FROM to_bank_account_id OR from_bank_account_id IS NULL)
        AND (from_petty_cash_fund_id IS DISTINCT FROM to_petty_cash_fund_id OR from_petty_cash_fund_id IS NULL)),
  CONSTRAINT fund_transfer_fee CHECK (fee_amount < amount),
  CONSTRAINT fund_transfer_posted CHECK ((status IN ('sent','posted','cancelled')) = (journal_id IS NOT NULL AND number_issued_id IS NOT NULL)),
  CONSTRAINT fund_transfer_transit CHECK ((via_in_transit OR status <> 'sent')
        AND (via_in_transit OR receive_journal_id IS NULL)
        AND (NOT via_in_transit OR status NOT IN ('posted') OR (receive_journal_id IS NOT NULL AND received_date IS NOT NULL))),
  CONSTRAINT fund_transfer_cancel CHECK ((status = 'cancelled') = (cancel_journal_id IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT fund_transfer_petty CHECK (purpose <> 'petty_replenish' OR to_petty_cash_fund_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.fund_transfer');
CREATE UNIQUE INDEX IF NOT EXISTS fund_transfer_origin_uq ON treasury.fund_transfer (tenant_id, origin, origin_ref)
  WHERE origin_ref IS NOT NULL AND status <> 'cancelled';

-- شمارش نقد (بستن شیفت صندوق یا شمارش دوره‌ای صندوق). اختلاف = شمارش‌شده − مورد انتظار؛ سند کسری/اضافه
-- با کلید treasury.cash_over_short. source_ref شناسهٔ شیفت pos است (بدون FK؛ pos بالادست است و خودش FK دارد).
CREATE TABLE IF NOT EXISTS treasury.cash_count (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  cash_box_id      uuid NOT NULL,
  counted_at       timestamptz NOT NULL,
  business_date    date NOT NULL,
  expected_amount  core.amount NOT NULL,
  counted_amount   core.amount NOT NULL CHECK (counted_amount >= 0),
  difference       core.amount GENERATED ALWAYS AS (counted_amount - expected_amount) STORED,
  denominations    jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(denominations) = 'array'),
  source           text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','pos_shift')),
  source_ref       uuid,
  status           text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted')),
  journal_id       uuid,
  counted_by       uuid,
  approved_by      uuid,
  note             text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, counted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cash_count_source CHECK ((source = 'pos_shift') = (source_ref IS NOT NULL)),
  CONSTRAINT cash_count_posted CHECK (status <> 'posted' OR counted_amount = expected_amount OR journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.cash_count');
CREATE UNIQUE INDEX IF NOT EXISTS cash_count_source_uq ON treasury.cash_count (tenant_id, source, source_ref) WHERE source_ref IS NOT NULL;

-- صورت‌خرج تنخواه: draft → submitted → approved → posted (یا rejected/cancelled). تأییدکننده ≠ ارسال‌کننده.
CREATE TABLE IF NOT EXISTS treasury.petty_cash_claim (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  company_id                  uuid NOT NULL,
  fund_id                     uuid NOT NULL,
  claim_date                  date NOT NULL,
  total_amount                core.amount NOT NULL CHECK (total_amount > 0),
  status                      text NOT NULL DEFAULT 'draft'
                              CHECK (status IN ('draft','submitted','approved','posted','rejected','cancelled')),
  submitted_by                uuid,
  submitted_at                timestamptz,
  approved_by                 uuid,
  approved_at                 timestamptz,
  approval_request_id         uuid,
  approval_subject            text NOT NULL DEFAULT 'treasury.petty_cash_claim' CHECK (approval_subject = 'treasury.petty_cash_claim'),
  number_issued_id            uuid,
  doc_no                      text,
  journal_id                  uuid,
  replenished_by_transfer_id  uuid,
  reject_reason               text,
  note                        text,
  created_by                  uuid,
  created_at                  timestamptz NOT NULL DEFAULT now(),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fund_id) REFERENCES treasury.petty_cash_fund(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, submitted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  -- قرارداد RV-CORE-26: FK چهارستونی به تأیید همین صورت‌خرج؛ approved در تأیید و ثبت با core.approval_assert_approved
  FOREIGN KEY (tenant_id, approval_request_id, approval_subject, id) REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, replenished_by_transfer_id) REFERENCES treasury.fund_transfer(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT petty_claim_submitted CHECK (status IN ('draft','cancelled') OR (submitted_by IS NOT NULL AND submitted_at IS NOT NULL)),
  CONSTRAINT petty_claim_approved CHECK (status NOT IN ('approved','posted') OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)),
  CONSTRAINT petty_claim_sod CHECK (approved_by IS NULL OR approved_by <> submitted_by),
  CONSTRAINT petty_claim_posted CHECK ((status = 'posted') = (journal_id IS NOT NULL AND number_issued_id IS NOT NULL)),
  CONSTRAINT petty_claim_rejected CHECK ((status = 'rejected') = (reject_reason IS NOT NULL)),
  CONSTRAINT petty_claim_replenish CHECK (replenished_by_transfer_id IS NULL OR status = 'posted')
);
SELECT core.enable_tenant_rls('treasury.petty_cash_claim');

CREATE TABLE IF NOT EXISTS treasury.petty_cash_claim_line (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  claim_id              uuid NOT NULL,
  line_no               smallint NOT NULL CHECK (line_no BETWEEN 1 AND 500),
  expense_date          date NOT NULL,
  description           text NOT NULL CHECK (description = core.fa_normalize_text(description) AND char_length(description) BETWEEN 1 AND 500),
  amount                core.amount NOT NULL CHECK (amount > 0),
  vat_amount            core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  posting_key           text REFERENCES ledger.posting_key(key),
  account_id            uuid,
  cost_center_value_id  uuid,
  project_value_id      uuid,
  vendor_party_id       uuid,
  attachment_id         uuid,
  -- اعتبار مالیات خرید (RV-TP-10): فقط صورتحساب ثبت‌شده در سامانهٔ مؤدیان (پژوهش ۰۳؛ از ۱ دی ۱۴۰۴). بقیه (رسید کاغذی، نوع ۲)
  -- ارزش افزوده را به هزینه می‌برند (کلید tax.vat_input_nondeductible). input_credit یعنی TaxRegisterService.record_purchase ثبت
  -- و صلاحیت را قاعدهٔ تاریخ‌دار tax.vat.input_credit_rule در دفتر خرید مالیات تعیین می‌کند.
  vat_treatment         text NOT NULL DEFAULT 'expense' CHECK (vat_treatment IN ('expense','input_credit')),
  seller_taxid          text CHECK (seller_taxid ~ '^([0-9]{10,12}|[0-9]{14})$'),
  tax_invoice_taxid     text CHECK (tax_invoice_taxid ~ '^[0-9A-Z]{22}$'),
  tax_purchase_entry_id uuid,     -- tax.purchase_entry (FK سه‌ستونی fk_petty_cash_claim_line__tax_purchase_entry در 99_cross_fk: فقط ثبتِ ساخته‌شده برای همین سطر، source_line_id = id؛ CR-CMP-28، §۱۲)؛ برای input_credit در ثبت اجباری
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, claim_id, line_no),
  FOREIGN KEY (tenant_id, claim_id) REFERENCES treasury.petty_cash_claim(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, account_id) REFERENCES ledger.account(tenant_id, id),
  FOREIGN KEY (tenant_id, cost_center_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, project_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, vendor_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, attachment_id) REFERENCES core.attachment(tenant_id, id),
  CONSTRAINT petty_line_account CHECK (num_nonnulls(posting_key, account_id) = 1),
  CONSTRAINT petty_line_vat CHECK (vat_amount < amount),
  CONSTRAINT petty_line_vat_credit CHECK (vat_treatment = 'expense'
                                          OR (vat_amount > 0 AND seller_taxid IS NOT NULL AND tax_invoice_taxid IS NOT NULL
                                              AND vendor_party_id IS NOT NULL))
);
-- 07:CR-CMP-28 بند ۲: اعتبار مالیات خرید تأمین‌کنندهٔ شناخته‌شده می‌خواهد (tax.purchase_entry.supplier_party_id NOT NULL و فهرست
-- مادهٔ ۱۶۹ مشخصات فروشنده را می‌خواهد). اعمال دوباره روی پایگاه پیشین قید را با تعریف تازه جایگزین می‌کند.
ALTER TABLE treasury.petty_cash_claim_line DROP CONSTRAINT IF EXISTS petty_line_vat_credit;
ALTER TABLE treasury.petty_cash_claim_line ADD CONSTRAINT petty_line_vat_credit CHECK (vat_treatment = 'expense'
  OR (vat_amount > 0 AND seller_taxid IS NOT NULL AND tax_invoice_taxid IS NOT NULL AND vendor_party_id IS NOT NULL));
SELECT core.enable_tenant_rls('treasury.petty_cash_claim_line');

-- =====================================================================
-- ۶. چک: دسته‌چک، برگ، چک، رویداد (ماشین حالت)، استعلام صیاد، قالب و لاگ چاپ
-- =====================================================================
CREATE TABLE IF NOT EXISTS treasury.cheque_book (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  bank_account_id  uuid NOT NULL,
  medium           text NOT NULL CHECK (medium IN ('paper','electronic')),
  series           text NOT NULL CHECK (series ~ '^[0-9A-Za-z/-]{1,20}$'),
  serial_from      bigint NOT NULL CHECK (serial_from >= 0),
  serial_to        bigint NOT NULL,
  received_on      date NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','exhausted','cancelled')),
  note             text,
  created_by       uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cheque_book_range CHECK (serial_to >= serial_from AND serial_to - serial_from < 500),
  CONSTRAINT cheque_book_no_overlap EXCLUDE USING gist (tenant_id WITH =, bank_account_id WITH =, series WITH =,
                                                        int8range(serial_from, serial_to, '[]') WITH &&)
);
SELECT core.enable_tenant_rls('treasury.cheque_book');

-- برگ دسته‌چک: unused → issued | void (P5) | lost (P6)؛ issued → unused فقط وقتی چکِ آن ابطال ثبت شده است.
CREATE TABLE IF NOT EXISTS treasury.cheque_leaf (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  cheque_book_id    uuid NOT NULL,
  serial_no         bigint NOT NULL,
  sayad_id          text CHECK (sayad_id ~ '^[0-9]{16}$'),
  state             text NOT NULL DEFAULT 'unused' CHECK (state IN ('unused','issued','void','lost')),
  state_reason      text,
  state_changed_at  timestamptz,
  state_changed_by  uuid,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  row_version       integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, cheque_book_id, serial_no),
  FOREIGN KEY (tenant_id, cheque_book_id) REFERENCES treasury.cheque_book(tenant_id, id),
  FOREIGN KEY (tenant_id, state_changed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cheque_leaf_reason CHECK (state NOT IN ('void','lost') OR char_length(btrim(coalesce(state_reason, ''))) >= 3)
);
SELECT core.enable_tenant_rls('treasury.cheque_leaf');
CREATE UNIQUE INDEX IF NOT EXISTS cheque_leaf_sayad_uq ON treasury.cheque_leaf (tenant_id, sayad_id) WHERE sayad_id IS NOT NULL;

-- چک. وضعیت حسابداری (state) فقط از راه درج رویداد در cheque_event عوض می‌شود. وضعیت صیاد (sayad_state)
-- بُعد جداگانه است. مبلغ، شناسه، سررسید و طرفین پس از درج تغییرناپذیرند (تغییر سررسید = تعویض/R8 یا R11+R1).
CREATE TABLE IF NOT EXISTS treasury.cheque (
  tenant_id                 uuid NOT NULL REFERENCES core.tenant(id),
  id                        uuid NOT NULL DEFAULT uuidv7(),
  company_id                uuid NOT NULL,
  branch_id                 uuid,
  direction                 text NOT NULL CHECK (direction IN ('received','issued')),
  purpose                   text NOT NULL DEFAULT 'payment' CHECK (purpose IN ('payment','guarantee')),
  state                     text NOT NULL,
  last_event_seq            integer NOT NULL DEFAULT 0 CHECK (last_event_seq >= 0),
  sayad_unique              boolean NOT NULL DEFAULT true,
  medium                    text NOT NULL CHECK (medium IN ('paper','electronic')),
  instrument                text NOT NULL DEFAULT 'personal' CHECK (instrument IN ('personal','certified','bank_cheque')),
  sayad_id                  text CHECK (sayad_id ~ '^[0-9]{16}$'),
  serial_no                 text CHECK (serial_no ~ '^[0-9A-Za-z/-]{1,30}$'),
  series                    text CHECK (series ~ '^[0-9A-Za-z/-]{1,20}$'),
  is_legacy                 boolean NOT NULL DEFAULT false,
  amount                    core.amount NOT NULL CHECK (amount > 0),
  currency                  char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  amount_base               core.amount NOT NULL CHECK (amount_base > 0),
  issue_date                date,
  due_date                  date NOT NULL,
  reason_text               text CHECK (reason_text = core.fa_normalize_text(reason_text) AND char_length(reason_text) <= 300),
  drawer_party_id           uuid,
  drawer_name               text CHECK (drawer_name = core.fa_normalize_text(drawer_name) AND char_length(drawer_name) BETWEEN 1 AND 300),
  drawer_national_id        text CHECK (drawer_national_id ~ '^[0-9]{10,12}$'),
  drawer_bank_code          text REFERENCES ref.bank(code),
  drawer_branch_code        text CHECK (drawer_branch_code ~ '^[0-9]{1,6}$'),
  drawer_account_no         text CHECK (drawer_account_no ~ '^[0-9][0-9./-]{2,30}$'),
  drawer_sheba              text CHECK (drawer_sheba IS NULL OR ref.is_valid_sheba(drawer_sheba)),
  received_from_party_id    uuid,
  bank_account_id           uuid,
  cheque_leaf_id            uuid,
  payee_party_id            uuid,
  payee_name                text CHECK (payee_name = core.fa_normalize_text(payee_name) AND char_length(payee_name) BETWEEN 1 AND 300),
  payee_national_id         text CHECK (payee_national_id ~ '^[0-9]{10,12}$'),
  collected_amount          core.amount NOT NULL DEFAULT 0 CHECK (collected_amount >= 0),
  deposit_bank_account_id   uuid,
  endorsee_party_id         uuid,
  is_long_term              boolean NOT NULL DEFAULT false,
  sayad_state               text NOT NULL,
  sayad_color_code          text REFERENCES ref.sayad_credit_status(code),
  sayad_inquired_at         timestamptz,
  legal_status              text NOT NULL DEFAULT 'none' CHECK (legal_status IN ('none','certificate_issued','execution_filed','settled')),
  converted_from_cheque_id  uuid,
  replaces_cheque_id        uuid,
  origin                    text NOT NULL CHECK (origin IN ('manual','receipt','payment','pos','migration','opening')),
  money_document_id         uuid,
  note                      text,
  created_by                uuid,
  created_at                timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now(),
  row_version               integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (direction, purpose, state) REFERENCES treasury.cheque_state(direction, purpose, state),
  FOREIGN KEY (tenant_id, drawer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, received_from_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, payee_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, endorsee_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, deposit_bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, cheque_leaf_id) REFERENCES treasury.cheque_leaf(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, converted_from_cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, replaces_cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cheque_sayad_or_legacy CHECK (sayad_id IS NOT NULL OR is_legacy),
  CONSTRAINT cheque_collected CHECK (collected_amount <= amount),
  CONSTRAINT cheque_collected_state CHECK (state <> 'collected' OR direction <> 'received' OR collected_amount = amount),
  CONSTRAINT cheque_partial_state CHECK (state <> 'partially_collected' OR (collected_amount > 0 AND collected_amount < amount)),
  CONSTRAINT cheque_deposited_bank CHECK (state <> 'deposited' OR deposit_bank_account_id IS NOT NULL),
  CONSTRAINT cheque_endorsed_party CHECK (state NOT IN ('endorsed','returned_by_third_party') OR endorsee_party_id IS NOT NULL),
  CONSTRAINT cheque_issued_shape CHECK (direction = 'received'
        OR (bank_account_id IS NOT NULL AND drawer_party_id IS NULL AND received_from_party_id IS NULL
            AND deposit_bank_account_id IS NULL AND endorsee_party_id IS NULL AND sayad_color_code IS NULL)),
  CONSTRAINT cheque_received_shape CHECK (direction = 'issued'
        OR (bank_account_id IS NULL AND cheque_leaf_id IS NULL AND payee_party_id IS NULL)),
  -- چک صیادی در وجه حامل ممنوع است: چک صادرهٔ غیرقدیمی باید ذی‌نفع مشخص داشته باشد
  CONSTRAINT cheque_no_bearer CHECK (direction = 'received' OR is_legacy OR payee_party_id IS NOT NULL OR payee_national_id IS NOT NULL),
  CONSTRAINT cheque_received_from CHECK (direction = 'issued' OR received_from_party_id IS NOT NULL OR origin IN ('migration','opening')),
  CONSTRAINT cheque_issued_leaf CHECK (direction = 'received' OR is_legacy OR origin IN ('migration','opening') OR cheque_leaf_id IS NOT NULL),
  CONSTRAINT cheque_sayad_state CHECK (
        (direction = 'received' AND sayad_state IN ('not_inquired','inquired','accepted','transferred','rejected','legacy'))
     OR (direction = 'issued'   AND sayad_state IN ('not_registered','registered','accepted_by_payee','transferred_by_payee','legacy'))),
  CONSTRAINT cheque_sayad_legacy CHECK ((sayad_state = 'legacy') <= is_legacy),
  CONSTRAINT cheque_color_pair CHECK ((sayad_color_code IS NULL) = (sayad_inquired_at IS NULL)),
  CONSTRAINT cheque_dates CHECK (issue_date IS NULL OR due_date >= issue_date),
  CONSTRAINT cheque_conversion CHECK (converted_from_cheque_id IS NULL OR (purpose = 'payment' AND converted_from_cheque_id <> id)),
  CONSTRAINT cheque_replaces CHECK (replaces_cheque_id IS NULL OR (replaces_cheque_id <> id AND direction = 'received')),
  CONSTRAINT cheque_base_currency CHECK (currency <> 'IRR' OR amount_base = amount)
);
SELECT core.enable_tenant_rls('treasury.cheque');
-- یکتایی صیاد فقط روی چک‌های «فعال» هر جهت (چک خرج‌شده ممکن است دوباره از شخص دیگری برگردد)
CREATE UNIQUE INDEX IF NOT EXISTS cheque_sayad_active_uq ON treasury.cheque (tenant_id, direction, sayad_id)
  WHERE sayad_id IS NOT NULL AND sayad_unique;
-- هر برگ دسته‌چک حداکثر یک چک صادرهٔ فعال؛ ضمانت اجراشده برگش را به چک پرداخت تبدیل‌شده می‌سپارد (RV-TP-06)
DROP INDEX IF EXISTS treasury.cheque_leaf_active_uq;
CREATE UNIQUE INDEX IF NOT EXISTS cheque_leaf_active_uq ON treasury.cheque (tenant_id, cheque_leaf_id)
  WHERE cheque_leaf_id IS NOT NULL AND state NOT IN ('cancelled','enforced');
CREATE INDEX IF NOT EXISTS cheque_due_idx ON treasury.cheque (tenant_id, company_id, direction, due_date) WHERE sayad_unique;
CREATE INDEX IF NOT EXISTS cheque_party_idx ON treasury.cheque (tenant_id, received_from_party_id);
CREATE INDEX IF NOT EXISTS cheque_payee_idx ON treasury.cheque (tenant_id, payee_party_id);

-- رویداد چک (فقط‌افزودنی). seq پیوسته برای هر چک. *_after = وضعیت پس از رویداد. holding_* = حساب، بُعد و مبلغی که
-- ارزش چک پس از رویداد در آن نشسته است (مبنای تابع زیردفتر ledger.check_control_accounts).
CREATE TABLE IF NOT EXISTS treasury.cheque_event (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,               -- از چک (تریگر)؛ همهٔ ارجاع‌ها «همان شرکت» (RV-TP-07)
  cheque_id              uuid NOT NULL,
  seq                    integer NOT NULL CHECK (seq >= 1),
  kind                   text NOT NULL CHECK (kind IN ('transition','undo')),
  transition_code        text REFERENCES treasury.cheque_transition(code),
  undoes_event_id        uuid,
  from_state             text,
  to_state               text NOT NULL,
  event_date             date NOT NULL,
  amount                 core.amount CHECK (amount > 0),
  bank_account_id        uuid,
  cash_box_id            uuid,
  counterparty_party_id  uuid,
  collected_after        core.amount NOT NULL CHECK (collected_after >= 0),
  deposit_bank_after     uuid,
  endorsee_after         uuid,
  long_term_after        boolean NOT NULL,
  holding_account_id     uuid,
  holding_dim_value_id   uuid,
  holding_amount         core.amount CHECK (holding_amount > 0),
  holding_amount_base    core.amount CHECK (holding_amount_base > 0),
  journal_id             uuid,
  money_document_id      uuid,
  statement_line_id      uuid,
  related_cheque_id      uuid,
  reason                 text,
  actor_id               uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, cheque_id, seq),
  FOREIGN KEY (tenant_id, company_id, cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, undoes_event_id) REFERENCES treasury.cheque_event(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, counterparty_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, deposit_bank_after) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, endorsee_after) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, holding_account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, holding_dim_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, related_cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, actor_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cheque_event_kind CHECK ((kind = 'transition') = (transition_code IS NOT NULL)
                                      AND (kind = 'undo') = (undoes_event_id IS NOT NULL)),
  CONSTRAINT cheque_event_holding CHECK ((holding_amount IS NULL) = (holding_account_id IS NULL)
                                         AND (holding_amount IS NULL) = (holding_amount_base IS NULL)
                                         AND (holding_dim_value_id IS NULL OR holding_account_id IS NOT NULL)),
  CONSTRAINT cheque_event_fund CHECK (num_nonnulls(bank_account_id, cash_box_id) <= 1)
);
SELECT core.enable_tenant_rls('treasury.cheque_event');
CREATE UNIQUE INDEX IF NOT EXISTS cheque_event_undo_once_uq ON treasury.cheque_event (tenant_id, undoes_event_id)
  WHERE undoes_event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS cheque_event_journal_idx ON treasury.cheque_event (tenant_id, journal_id) WHERE journal_id IS NOT NULL;

-- استعلام صیاد (فقط‌افزودنی): رنگ و تاریخ، دستی یا از فین‌تک. آخرین استعلام روی چک نگه داشته می‌شود.
CREATE TABLE IF NOT EXISTS treasury.cheque_sayad_inquiry (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  cheque_id        uuid NOT NULL,
  inquired_at      timestamptz NOT NULL,
  color_code       text NOT NULL REFERENCES ref.sayad_credit_status(code),
  channel          text NOT NULL CHECK (channel IN ('manual','provider')),
  provider         text,
  provider_ref     text CHECK (char_length(provider_ref) <= 64),
  details_matched  boolean,
  note             text,
  actor_id         uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, cheque_id) REFERENCES treasury.cheque(tenant_id, id),
  FOREIGN KEY (tenant_id, actor_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT sayad_inquiry_provider CHECK ((channel = 'provider') = (provider IS NOT NULL))
);
SELECT core.enable_tenant_rls('treasury.cheque_sayad_inquiry');

-- قالب چاپ چک (میلی‌متر از گوشهٔ بالا-راست برگ). layout: [{field, x_mm, y_mm, w_mm, font_pt, align}]
CREATE TABLE IF NOT EXISTS treasury.cheque_print_template (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  code             text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name             text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  bank_code        text REFERENCES ref.bank(code),
  medium           text NOT NULL DEFAULT 'paper' CHECK (medium IN ('paper','electronic')),
  page_width_mm    numeric(6,2) NOT NULL CHECK (page_width_mm BETWEEN 50 AND 300),
  page_height_mm   numeric(6,2) NOT NULL CHECK (page_height_mm BETWEEN 30 AND 300),
  layout           jsonb NOT NULL CHECK (jsonb_typeof(layout) = 'array' AND jsonb_array_length(layout) >= 1),
  is_default       boolean NOT NULL DEFAULT false,
  is_active        boolean NOT NULL DEFAULT true,
  created_by       uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  -- هر فیلد قالب از فهرست مجاز و دارای مختصات
  CONSTRAINT cheque_print_layout_fields CHECK (NOT jsonb_path_exists(layout,
    '$[*] ? (!(@.field == "date_digits" || @.field == "date_words" || @.field == "amount_digits" || @.field == "amount_words" || @.field == "payee_name" || @.field == "payee_national_id" || @.field == "reason" || @.field == "sayad_id" || @.field == "drawer_signature_box") || !exists(@.x_mm) || !exists(@.y_mm))'))
);
SELECT core.enable_tenant_rls('treasury.cheque_print_template');
CREATE UNIQUE INDEX IF NOT EXISTS cheque_print_template_default_uq ON treasury.cheque_print_template (tenant_id, bank_code, medium)
  NULLS NOT DISTINCT WHERE is_default AND is_active;

CREATE TABLE IF NOT EXISTS treasury.cheque_print_log (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  cheque_id        uuid NOT NULL,
  template_id      uuid NOT NULL,
  copies           smallint NOT NULL DEFAULT 1 CHECK (copies BETWEEN 1 AND 5),
  rendered_sha256  bytea NOT NULL CHECK (octet_length(rendered_sha256) = 32),
  printed_by       uuid,
  printed_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, cheque_id) REFERENCES treasury.cheque(tenant_id, id),
  FOREIGN KEY (tenant_id, template_id) REFERENCES treasury.cheque_print_template(tenant_id, id),
  FOREIGN KEY (tenant_id, printed_by) REFERENCES core.tenant_membership(tenant_id, user_id)
);
SELECT core.enable_tenant_rls('treasury.cheque_print_log');

-- =====================================================================
-- ۷. کارتخوان: تراکنش، تسویهٔ شاپرک، بستن روز پایانه
-- =====================================================================
-- RRN (ISO 8583 فیلد ۳۷، an 12) و STAN (فیلد ۱۱، n 6) همیشه رشته‌اند.
CREATE TABLE IF NOT EXISTS treasury.card_txn (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,
  card_terminal_id   uuid NOT NULL,
  txn_at             timestamptz NOT NULL,
  business_date      date NOT NULL,
  amount             core.amount NOT NULL CHECK (amount > 0),
  status             text NOT NULL DEFAULT 'approved' CHECK (status IN ('approved','reversed','void')),
  rrn                text CHECK (rrn ~ '^[0-9A-Za-z]{1,12}$'),
  stan               text CHECK (stan ~ '^[0-9]{1,6}$'),
  masked_pan         text CHECK (masked_pan IS NULL OR treasury.is_masked_pan(masked_pan)),
  entry_mode         text NOT NULL DEFAULT 'manual' CHECK (entry_mode IN ('integrated','manual','psp_file','statement')),
  source             text NOT NULL CHECK (source IN ('pos','receipt','psp_file','migration')),
  source_ref         uuid,
  money_document_id  uuid,
  settlement_id      uuid,
  settled_at         timestamptz,
  void_reason        text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  CONSTRAINT card_txn_settled CHECK ((settlement_id IS NULL) = (settled_at IS NULL)),
  CONSTRAINT card_txn_void CHECK ((status = 'void') = (void_reason IS NOT NULL)),
  CONSTRAINT card_txn_unsettled_void CHECK (status = 'approved' OR settlement_id IS NULL)
);
SELECT core.enable_tenant_rls('treasury.card_txn');
CREATE UNIQUE INDEX IF NOT EXISTS card_txn_rrn_uq ON treasury.card_txn (tenant_id, card_terminal_id, rrn)
  WHERE rrn IS NOT NULL AND status <> 'void';
CREATE UNIQUE INDEX IF NOT EXISTS card_txn_source_uq ON treasury.card_txn (tenant_id, source, source_ref)
  WHERE source_ref IS NOT NULL AND status <> 'void';
CREATE INDEX IF NOT EXISTS card_txn_unsettled_idx ON treasury.card_txn (tenant_id, card_terminal_id, business_date)
  WHERE settlement_id IS NULL AND status = 'approved';
-- جست‌وجوی تراکنش‌های یک تسویه (card_settlement_check، آزادسازی، حذف پیش‌نویس؛ RV-TP-19)
CREATE INDEX IF NOT EXISTS card_txn_settlement_idx ON treasury.card_txn (tenant_id, settlement_id) WHERE settlement_id IS NOT NULL;

-- تسویهٔ شاپرک: یک واریز تجمیعی پایانه (سطر صورتحساب) در برابر مجموعهٔ تراکنش‌های تسویه‌نشده.
CREATE TABLE IF NOT EXISTS treasury.card_settlement (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,
  card_terminal_id   uuid NOT NULL,
  bank_account_id    uuid NOT NULL,
  settlement_date    date NOT NULL,
  gross_amount       core.amount NOT NULL CHECK (gross_amount > 0),
  fee_amount         core.amount NOT NULL DEFAULT 0 CHECK (fee_amount >= 0),
  net_amount         core.amount GENERATED ALWAYS AS (gross_amount - fee_amount) STORED,
  matched_by         text NOT NULL CHECK (matched_by IN ('rrn','window','manual')),
  statement_line_id  uuid,
  status             text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  journal_id         uuid,
  cancel_journal_id  uuid,
  created_by         uuid,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT card_settlement_fee CHECK (fee_amount < gross_amount),
  CONSTRAINT card_settlement_posted CHECK ((status IN ('posted','cancelled')) = (journal_id IS NOT NULL)),
  CONSTRAINT card_settlement_cancel CHECK ((status = 'cancelled') = (cancel_journal_id IS NOT NULL))
);
SELECT core.enable_tenant_rls('treasury.card_settlement');
ALTER TABLE treasury.card_txn DROP CONSTRAINT IF EXISTS card_txn_settlement_fk;
ALTER TABLE treasury.card_txn ADD CONSTRAINT card_txn_settlement_fk
  FOREIGN KEY (tenant_id, settlement_id) REFERENCES treasury.card_settlement(tenant_id, id);

-- بستن روز پایانه: جمع گزارش پایان روز دستگاه در برابر جمع دفتری (پژوهش ۰۵ §۲-۵-۲ بند ۲)
CREATE TABLE IF NOT EXISTS treasury.card_day_close (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  card_terminal_id  uuid NOT NULL,
  business_date     date NOT NULL,
  device_total      core.amount NOT NULL CHECK (device_total >= 0),
  device_count      integer NOT NULL CHECK (device_count >= 0),
  book_total        core.amount NOT NULL CHECK (book_total >= 0),
  book_count        integer NOT NULL CHECK (book_count >= 0),
  difference        core.amount GENERATED ALWAYS AS (device_total - book_total) STORED,
  status            text NOT NULL CHECK (status IN ('ok','mismatch','resolved')),
  resolution_note   text,
  closed_by         uuid,
  closed_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, card_terminal_id, business_date),
  FOREIGN KEY (tenant_id, card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, id),
  FOREIGN KEY (tenant_id, closed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT card_day_close_status CHECK ((status = 'ok') = (device_total = book_total AND device_count = book_count)
                                          AND (status <> 'resolved' OR resolution_note IS NOT NULL))
);
SELECT core.enable_tenant_rls('treasury.card_day_close');

-- =====================================================================
-- ۸. درگاه پرداخت مستأجر: پرداخت (لینک فاکتور) و لاگ رخداد
-- =====================================================================
-- ماشین حالت: created → redirected → callback_received → verified | failed | expired | reversed؛ verified → refunded | reversed.
-- کد ۴۸ ملت (و هر پاسخ «reverse شده») = reversed، نه verified؛ فقط ۴۳/۴۵ ملت و ۱۰۱ زرین‌پال «تکراری موفق» است (آداپتر).
CREATE TABLE IF NOT EXISTS treasury.gateway_payment (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  gateway_account_id  uuid NOT NULL,
  provider_code       text NOT NULL REFERENCES treasury.gateway_provider(code),
  open_item_id        uuid,
  party_id            uuid,
  order_id            text NOT NULL CHECK (order_id ~ '^[A-Za-z0-9_-]{6,64}$'),
  amount              core.amount NOT NULL CHECK (amount > 0 AND amount = trunc(amount)),
  api_amount          numeric(24,0) NOT NULL CHECK (api_amount > 0),
  api_amount_unit     core.amount_unit NOT NULL,
  state               text NOT NULL DEFAULT 'created'
                      CHECK (state IN ('created','redirected','callback_received','verified','failed','expired','reversed','refunded')),
  provider_ref        text CHECK (char_length(provider_ref) BETWEEN 1 AND 100),
  provider_txn_ref    text CHECK (char_length(provider_txn_ref) BETWEEN 1 AND 64),
  card_masked         text CHECK (card_masked IS NULL OR treasury.is_masked_pan(card_masked)),
  card_hash           bytea CHECK (card_hash IS NULL OR octet_length(card_hash) = 32),   -- HMAC-SHA256(کلید مستأجر، PAN)؛ راز (RV-IT2-11)
  verified_amount     core.amount,
  fee_amount          core.amount CHECK (fee_amount >= 0),
  last_response_code  text CHECK (char_length(last_response_code) <= 32),
  failure_reason      text,
  link_token_hash     bytea UNIQUE CHECK (link_token_hash IS NULL OR octet_length(link_token_hash) = 32),
  expires_at          timestamptz NOT NULL,
  redirected_at       timestamptz,
  callback_at         timestamptz,
  verified_at         timestamptz,
  refunded_at         timestamptz,
  late_verification   boolean NOT NULL DEFAULT false,
  money_document_id   uuid,
  attempts            integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_inquiry_at     timestamptz,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, order_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, gateway_account_id) REFERENCES treasury.gateway_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, open_item_id) REFERENCES treasury.open_item(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT gateway_payment_verified CHECK (state NOT IN ('verified','refunded')
        OR (provider_txn_ref IS NOT NULL AND verified_at IS NOT NULL AND verified_amount = amount)),
  CONSTRAINT gateway_payment_no_doc_unless_paid CHECK (money_document_id IS NULL OR state IN ('verified','refunded','reversed')),
  CONSTRAINT gateway_payment_refunded CHECK ((state = 'refunded') = (refunded_at IS NOT NULL)),
  CONSTRAINT gateway_payment_redirect CHECK (state = 'created' OR state IN ('failed','expired') OR provider_ref IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.gateway_payment');
-- کلید یکتای ارائه‌دهنده: جلوی اعتبار دوباره با یک تراکنش را می‌گیرد
CREATE UNIQUE INDEX IF NOT EXISTS gateway_payment_provider_ref_uq ON treasury.gateway_payment (tenant_id, provider_code, provider_ref)
  WHERE provider_ref IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS gateway_payment_provider_txn_uq ON treasury.gateway_payment (tenant_id, provider_code, provider_txn_ref)
  WHERE provider_txn_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS gateway_payment_pending_idx ON treasury.gateway_payment (tenant_id, next_inquiry_at)
  WHERE state IN ('created','redirected','callback_received');

CREATE TABLE IF NOT EXISTS treasury.gateway_event (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  gateway_payment_id  uuid NOT NULL,
  kind                text NOT NULL CHECK (kind IN ('request','redirect','callback','verify','settle','inquiry','reverse','refund')),
  outcome             text NOT NULL CHECK (outcome IN ('success','duplicate_success','failed','reversed','pending','error')),
  provider_code       text NOT NULL REFERENCES treasury.gateway_provider(code),
  response_code       text CHECK (char_length(response_code) <= 32),
  http_status         smallint CHECK (http_status BETWEEN 100 AND 599),
  latency_ms          integer CHECK (latency_ms >= 0),
  request_trace_id    text CHECK (char_length(request_trace_id) <= 64),
  note                text CHECK (char_length(note) <= 1000),
  at                  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, gateway_payment_id) REFERENCES treasury.gateway_payment(tenant_id, id)
);
SELECT core.enable_tenant_rls('treasury.gateway_event');

-- =====================================================================
-- ۹. سطرهای سند دریافت/پرداخت (پس از چک، کارت و درگاه چون به آن‌ها ارجاع دارند)
-- =====================================================================
CREATE TABLE IF NOT EXISTS treasury.money_instrument (
  tenant_id                 uuid NOT NULL REFERENCES core.tenant(id),
  id                        uuid NOT NULL DEFAULT uuidv7(),
  company_id                uuid NOT NULL,             -- از سند (تریگر)؛ منبع وجه «همان شرکت» با FK سه‌ستونی (RV-TP-07)
  document_id               uuid NOT NULL,
  line_no                   smallint NOT NULL CHECK (line_no BETWEEN 1 AND 500),
  kind                      text NOT NULL CHECK (kind IN ('cash','card_pos','bank_transfer','card_to_card','cheque',
                                                          'cheque_endorse','gateway','petty_cash')),
  amount                    core.amount NOT NULL CHECK (amount > 0),
  cash_box_id               uuid,
  bank_account_id           uuid,
  card_terminal_id          uuid,
  gateway_payment_id        uuid,
  cheque_id                 uuid,
  petty_cash_fund_id        uuid,
  cheque_draft              jsonb CHECK (cheque_draft IS NULL OR jsonb_typeof(cheque_draft) = 'object'),
  transfer_method           text CHECK (transfer_method IN ('internal','paya','satna','pol','card_to_card','unknown')),
  reference_no              text CHECK (char_length(reference_no) BETWEEN 1 AND 40),
  rrn                       text CHECK (rrn ~ '^[0-9A-Za-z]{1,12}$'),
  stan                      text CHECK (stan ~ '^[0-9]{1,6}$'),
  masked_pan                text CHECK (masked_pan IS NULL OR treasury.is_masked_pan(masked_pan)),
  counterparty_sheba        text CHECK (counterparty_sheba IS NULL OR ref.is_valid_sheba(counterparty_sheba)),
  counterparty_card_masked  text CHECK (counterparty_card_masked IS NULL OR treasury.is_masked_pan(counterparty_card_masked)),
  card_txn_id               uuid,
  fee_amount                core.amount NOT NULL DEFAULT 0 CHECK (fee_amount >= 0),
  note                      text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, document_id, line_no),
  FOREIGN KEY (tenant_id, company_id, document_id) REFERENCES treasury.money_document(tenant_id, company_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, company_id, cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gateway_payment_id) REFERENCES treasury.gateway_payment(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, petty_cash_fund_id) REFERENCES treasury.petty_cash_fund(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, card_txn_id) REFERENCES treasury.card_txn(tenant_id, company_id, id),
  CONSTRAINT instrument_shape CHECK (
       (kind = 'cash'           AND cash_box_id IS NOT NULL
                                AND num_nonnulls(bank_account_id, card_terminal_id, gateway_payment_id, cheque_id, petty_cash_fund_id) = 0)
    OR (kind = 'card_pos'       AND card_terminal_id IS NOT NULL
                                AND num_nonnulls(cash_box_id, bank_account_id, gateway_payment_id, cheque_id, petty_cash_fund_id) = 0)
    OR (kind IN ('bank_transfer','card_to_card') AND bank_account_id IS NOT NULL
                                AND num_nonnulls(cash_box_id, card_terminal_id, gateway_payment_id, cheque_id, petty_cash_fund_id) = 0)
    OR (kind IN ('cheque','cheque_endorse') AND num_nonnulls(cheque_id, cheque_draft) >= 1
                                AND num_nonnulls(cash_box_id, bank_account_id, card_terminal_id, gateway_payment_id, petty_cash_fund_id) = 0)
    OR (kind = 'gateway'        AND gateway_payment_id IS NOT NULL
                                AND num_nonnulls(cash_box_id, bank_account_id, card_terminal_id, cheque_id, petty_cash_fund_id) = 0)
    OR (kind = 'petty_cash'     AND petty_cash_fund_id IS NOT NULL
                                AND num_nonnulls(cash_box_id, bank_account_id, card_terminal_id, gateway_payment_id, cheque_id) = 0)),
  CONSTRAINT instrument_transfer_method CHECK ((transfer_method IS NULL OR kind IN ('bank_transfer','card_to_card'))
                                               AND (kind <> 'card_to_card' OR transfer_method = 'card_to_card')),
  CONSTRAINT instrument_card_refs CHECK ((rrn IS NULL AND stan IS NULL AND masked_pan IS NULL) OR kind IN ('card_pos','gateway','card_to_card')),
  CONSTRAINT instrument_fee CHECK (fee_amount < amount),
  CONSTRAINT instrument_card_txn CHECK (card_txn_id IS NULL OR kind = 'card_pos')
);
SELECT core.enable_tenant_rls('treasury.money_instrument');
-- یک سند زندهٔ دریافت برای هر پرداخت درگاه با تریگر (money_line_guard) سنجیده می‌شود، نه ایندکس یکتا: سند ابطال‌شده جای
-- رسید اصلاحی را نمی‌گیرد (RV-TP-17)
DROP INDEX IF EXISTS treasury.money_instrument_gateway_uq;
CREATE INDEX IF NOT EXISTS money_instrument_gateway_idx ON treasury.money_instrument (tenant_id, gateway_payment_id)
  WHERE gateway_payment_id IS NOT NULL;

-- طرف دیگر سند: شخص (حساب دریافتنی/پرداختنی طبق نقش)، پیش‌دریافت/پیش‌پرداخت، حساب صریح، یا تسویهٔ چک برگشتی.
CREATE TABLE IF NOT EXISTS treasury.money_counter_line (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,                 -- از سند (تریگر)؛ حساب و چک «همان شرکت» (RV-TP-07)
  document_id           uuid NOT NULL,
  line_no               smallint NOT NULL CHECK (line_no BETWEEN 1 AND 500),
  kind                  text NOT NULL CHECK (kind IN ('party','party_advance','account','bounced_cheque')),
  party_id              uuid,
  party_role            text CHECK (party_role IN ('customer','supplier','employee','other')),
  posting_key           text REFERENCES ledger.posting_key(key),
  account_id            uuid,
  cheque_id             uuid,
  amount                core.amount NOT NULL CHECK (amount > 0),
  cost_center_value_id  uuid,
  project_value_id      uuid,
  description           text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, document_id, line_no),
  FOREIGN KEY (tenant_id, company_id, document_id) REFERENCES treasury.money_document(tenant_id, company_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  -- گرد کردن نقدی صندوق (RV-X2-14، قرارداد ۰۵ D-C30): کمتر پرداخت‌شده = تخفیف «rounding» در خود فاکتور؛ بیشتر پرداخت‌شده = سطر
  -- «account» با کلید treasury.cash_over_short. پس هیچ سطر طرف منفی نیست و حساب «گرد کردن» جدایی لازم نیست.
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cheque_id) REFERENCES treasury.cheque(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, cost_center_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, project_value_id) REFERENCES ledger.dimension_value(tenant_id, id),
  CONSTRAINT counter_line_shape CHECK (
       (kind IN ('party','party_advance') AND party_id IS NOT NULL AND party_role IS NOT NULL
                                          AND account_id IS NULL AND posting_key IS NULL AND cheque_id IS NULL)
    OR (kind = 'account'        AND num_nonnulls(posting_key, account_id) = 1 AND cheque_id IS NULL)
    OR (kind = 'bounced_cheque' AND cheque_id IS NOT NULL AND party_id IS NOT NULL
                                AND account_id IS NULL AND posting_key IS NULL))
);
SELECT core.enable_tenant_rls('treasury.money_counter_line');

-- =====================================================================
-- ۱۰. صورتحساب بانک و مغایرت‌گیری
-- =====================================================================
CREATE TABLE IF NOT EXISTS treasury.statement_profile (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  code                 text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  name                 text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  bank_code            text REFERENCES ref.bank(code),
  base_global_code     text,
  base_global_version  integer,
  config               jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
  is_active            boolean NOT NULL DEFAULT true,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code),
  FOREIGN KEY (base_global_code, base_global_version) REFERENCES treasury.statement_profile_global(code, version),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id)
);
SELECT core.enable_tenant_rls('treasury.statement_profile');

-- ورود یک فایل صورتحساب: uploaded → parsed → validated → committed؛ هر وضعیت غیرنهایی → rejected.
-- واحد مبلغ فایل صریح است (core.amount_unit). سطرها به ریال تبدیل‌شده ذخیره می‌شوند.
CREATE TABLE IF NOT EXISTS treasury.statement_import (
  tenant_id                    uuid NOT NULL REFERENCES core.tenant(id),
  id                           uuid NOT NULL DEFAULT uuidv7(),
  company_id                   uuid NOT NULL,
  bank_account_id              uuid NOT NULL,
  attachment_id                uuid NOT NULL,
  file_sha256                  bytea NOT NULL CHECK (octet_length(file_sha256) = 32),
  file_kind                    text NOT NULL CHECK (file_kind IN ('xlsx','xls','html_xls','csv','pdf_text','xml','api')),
  profile_id                   uuid,
  global_profile_code          text,
  global_profile_version       integer,
  amount_unit                  core.amount_unit NOT NULL,
  period_from                  date,
  period_to                    date,
  opening_balance              core.amount,
  closing_balance              core.amount,
  row_count                    integer CHECK (row_count >= 0),
  status                       text NOT NULL DEFAULT 'uploaded'
                               CHECK (status IN ('uploaded','parsed','validated','committed','rejected')),
  continuity_ok                boolean,
  continuity_override_reason   text,
  continuity_overridden_by     uuid,
  errors                       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(errors) = 'array'),
  committed_at                 timestamptz,
  committed_by                 uuid,
  rejected_reason              text,
  created_by                   uuid,
  created_at                   timestamptz NOT NULL DEFAULT now(),
  updated_at                   timestamptz NOT NULL DEFAULT now(),
  row_version                  integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, attachment_id) REFERENCES core.attachment(tenant_id, id),
  FOREIGN KEY (tenant_id, profile_id) REFERENCES treasury.statement_profile(tenant_id, id),
  FOREIGN KEY (global_profile_code, global_profile_version) REFERENCES treasury.statement_profile_global(code, version),
  FOREIGN KEY (tenant_id, continuity_overridden_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, committed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT statement_import_period CHECK (period_to IS NULL OR period_from IS NULL OR period_to >= period_from),
  CONSTRAINT statement_import_profile CHECK (num_nonnulls(profile_id, global_profile_code) <= 1
                                             AND (global_profile_code IS NULL) = (global_profile_version IS NULL)),
  CONSTRAINT statement_import_committed CHECK ((status = 'committed') = (committed_at IS NOT NULL)
        AND (status <> 'committed' OR continuity_ok OR char_length(btrim(coalesce(continuity_override_reason, ''))) >= 5)),
  CONSTRAINT statement_import_override CHECK ((continuity_override_reason IS NULL) = (continuity_overridden_by IS NULL)),
  CONSTRAINT statement_import_rejected CHECK ((status = 'rejected') = (rejected_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('treasury.statement_import');
CREATE UNIQUE INDEX IF NOT EXISTS statement_import_file_uq ON treasury.statement_import (tenant_id, bank_account_id, file_sha256)
  WHERE status <> 'rejected';

-- سطر صورتحساب. dedupe_hash = sha256(تاریخ، ساعت، مبلغ علامت‌دار، مرجع، مانده، شمارهٔ تکرار در گروه یکسان)؛
-- یکتا در حساب بین سطرهای جایگزین‌نشده تا ورود هم‌پوشان تکرار نسازد.
CREATE TABLE IF NOT EXISTS treasury.statement_line (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  import_id           uuid NOT NULL,
  bank_account_id     uuid NOT NULL,
  line_no             integer NOT NULL CHECK (line_no >= 1),
  txn_date            date NOT NULL,
  txn_time            time,
  value_date          date,
  description_raw     text NOT NULL CHECK (char_length(description_raw) <= 2000),
  description_norm    text GENERATED ALWAYS AS (core.fa_search_key(description_raw)) STORED,
  debit               core.amount NOT NULL DEFAULT 0 CHECK (debit >= 0),
  credit              core.amount NOT NULL DEFAULT 0 CHECK (credit >= 0),
  signed_amount       core.amount GENERATED ALWAYS AS (credit - debit) STORED,
  balance             core.amount,
  reference           text CHECK (char_length(reference) <= 64),
  cheque_no           text CHECK (char_length(cheque_no) <= 30),
  deposit_id          text CHECK (char_length(deposit_id) <= 40),
  counterparty        text CHECK (char_length(counterparty) <= 200),
  counterparty_card_masked text CHECK (counterparty_card_masked IS NULL OR treasury.is_masked_pan(counterparty_card_masked)),
  branch_code         text CHECK (char_length(branch_code) <= 20),
  terminal_no         text CHECK (terminal_no ~ '^[0-9A-Za-z]{4,16}$'),
  txn_class           text CHECK (txn_class IN ('paya','satna','pol','card_transfer','pos_settlement','ipg_settlement',
                                                'cheque','bank_fee','interest','atm','loan','internal','other')),
  suggested_party_id  uuid,
  dedupe_hash         bytea NOT NULL CHECK (octet_length(dedupe_hash) = 32),
  is_superseded       boolean NOT NULL DEFAULT false,
  match_status        text NOT NULL DEFAULT 'unmatched' CHECK (match_status IN ('unmatched','matched','ignored')),
  ignored_reason      text,
  updated_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, import_id, line_no),
  FOREIGN KEY (tenant_id, import_id) REFERENCES treasury.statement_import(tenant_id, id),
  FOREIGN KEY (tenant_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, id),
  FOREIGN KEY (tenant_id, suggested_party_id) REFERENCES parties.party(tenant_id, id),
  CONSTRAINT statement_line_one_side CHECK ((debit > 0) <> (credit > 0)),
  CONSTRAINT statement_line_ignored CHECK ((match_status = 'ignored') = (ignored_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('treasury.statement_line');
CREATE UNIQUE INDEX IF NOT EXISTS statement_line_dedupe_uq ON treasury.statement_line (tenant_id, bank_account_id, dedupe_hash)
  WHERE NOT is_superseded;
CREATE INDEX IF NOT EXISTS statement_line_unmatched_idx ON treasury.statement_line (tenant_id, bank_account_id, txn_date)
  WHERE match_status = 'unmatched' AND NOT is_superseded;
CREATE INDEX IF NOT EXISTS statement_line_desc_trgm ON treasury.statement_line USING gin (description_norm gin_trgm_ops);

ALTER TABLE treasury.cheque_event DROP CONSTRAINT IF EXISTS cheque_event_statement_line_fk;
ALTER TABLE treasury.cheque_event ADD CONSTRAINT cheque_event_statement_line_fk
  FOREIGN KEY (tenant_id, statement_line_id) REFERENCES treasury.statement_line(tenant_id, id);
ALTER TABLE treasury.card_settlement DROP CONSTRAINT IF EXISTS card_settlement_statement_line_fk;
ALTER TABLE treasury.card_settlement ADD CONSTRAINT card_settlement_statement_line_fk
  FOREIGN KEY (tenant_id, statement_line_id) REFERENCES treasury.statement_line(tenant_id, id);

-- قاعدهٔ مستأجر برای تطبیق/ثبت خودکار سطرهای بی‌سند (کارمزد، سود، ...).
CREATE TABLE IF NOT EXISTS treasury.recon_rule (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  bank_account_id  uuid,
  name             text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
  priority         smallint NOT NULL DEFAULT 100,
  direction        text CHECK (direction IN ('in','out')),
  pattern          text NOT NULL CHECK (char_length(pattern) BETWEEN 1 AND 500),
  amount_min       core.amount CHECK (amount_min >= 0),
  amount_max       core.amount,
  action           text NOT NULL CHECK (action IN ('suggest','auto_post')),
  txn_class        text CHECK (txn_class IN ('paya','satna','pol','card_transfer','pos_settlement','ipg_settlement',
                                             'cheque','bank_fee','interest','atm','loan','internal','other')),
  posting_key      text REFERENCES ledger.posting_key(key),
  account_id       uuid,
  party_id         uuid,
  is_active        boolean NOT NULL DEFAULT true,
  created_by       uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT recon_rule_amount CHECK (amount_max IS NULL OR amount_min IS NULL OR amount_max >= amount_min),
  CONSTRAINT recon_rule_auto_post CHECK (action <> 'auto_post' OR num_nonnulls(posting_key, account_id) = 1)
);
SELECT core.enable_tenant_rls('treasury.recon_rule');

-- گروه تطبیق: یک یا چند سطر صورتحساب ↔ یک یا چند سطر دفتر کل (سطر حساب بانک با بُعد همین حساب).
CREATE TABLE IF NOT EXISTS treasury.recon_match (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  bank_account_id  uuid NOT NULL,
  method           text NOT NULL CHECK (method IN ('exact','rule','fuzzy','manual','auto_post')),
  confidence       numeric(5,4) CHECK (confidence BETWEEN 0 AND 1),
  rule_id          uuid,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','undone')),
  matched_by       uuid,
  matched_at       timestamptz NOT NULL DEFAULT now(),
  undone_by        uuid,
  undone_at        timestamptz,
  undo_reason      text,
  note             text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, rule_id) REFERENCES treasury.recon_rule(tenant_id, id),
  FOREIGN KEY (tenant_id, matched_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, undone_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT recon_match_undone CHECK ((status = 'undone') = (undone_at IS NOT NULL AND undo_reason IS NOT NULL)),
  CONSTRAINT recon_match_rule CHECK (method <> 'rule' OR rule_id IS NOT NULL),
  CONSTRAINT recon_match_confidence CHECK (method = 'manual' OR confidence IS NOT NULL)
);
SELECT core.enable_tenant_rls('treasury.recon_match');

CREATE TABLE IF NOT EXISTS treasury.recon_match_item (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  match_id           uuid NOT NULL,
  side               text NOT NULL CHECK (side IN ('statement','book')),
  statement_line_id  uuid,
  journal_line_id    uuid,
  amount             core.amount NOT NULL CHECK (amount <> 0),
  is_active          boolean NOT NULL DEFAULT true,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, match_id) REFERENCES treasury.recon_match(tenant_id, id),
  FOREIGN KEY (tenant_id, statement_line_id) REFERENCES treasury.statement_line(tenant_id, id),
  FOREIGN KEY (tenant_id, journal_line_id) REFERENCES ledger.journal_line(tenant_id, id),
  CONSTRAINT recon_item_side CHECK ((side = 'statement') = (statement_line_id IS NOT NULL AND journal_line_id IS NULL)
                                    AND (side = 'book') = (journal_line_id IS NOT NULL AND statement_line_id IS NULL))
);
SELECT core.enable_tenant_rls('treasury.recon_match_item');
CREATE UNIQUE INDEX IF NOT EXISTS recon_item_statement_active_uq ON treasury.recon_match_item (tenant_id, statement_line_id)
  WHERE is_active AND statement_line_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS recon_item_book_active_uq ON treasury.recon_match_item (tenant_id, journal_line_id)
  WHERE is_active AND journal_line_id IS NOT NULL;
-- اقلام یک گروه تطبیق (recon_match_check برای هر قلم، undo، محافظ؛ RV-TP-19)
CREATE INDEX IF NOT EXISTS recon_match_item_match_idx ON treasury.recon_match_item (tenant_id, match_id);

-- صورت مغایرت بانکی در تاریخ as_of. اتحاد: مانده بانک + اقلام دفتری تطبیق‌نشده = ماندهٔ دفتر + اقلام بانکی تطبیق‌نشده.
CREATE TABLE IF NOT EXISTS treasury.bank_reconciliation (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  company_id                  uuid NOT NULL,
  bank_account_id             uuid NOT NULL,
  as_of                       date NOT NULL,
  statement_balance           core.amount NOT NULL,
  book_balance                core.amount NOT NULL,
  unmatched_statement_signed  core.amount NOT NULL,
  unmatched_book_signed       core.amount NOT NULL,
  outstanding                 jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(outstanding) = 'object'),
  status                      text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','finalized')),
  finalized_by                uuid,
  finalized_at                timestamptz,
  created_at                  timestamptz NOT NULL DEFAULT now(),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, bank_account_id, as_of),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, finalized_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT bank_recon_finalized CHECK ((status = 'finalized') = (finalized_at IS NOT NULL AND finalized_by IS NOT NULL)),
  CONSTRAINT bank_recon_identity CHECK (status <> 'finalized'
        OR statement_balance + unmatched_book_signed = book_balance + unmatched_statement_signed)
);
SELECT core.enable_tenant_rls('treasury.bank_reconciliation');

-- ---------- واحد خرد ارز (RV-TP-20): هر مبلغ پولی treasury و pos با minor_unit ارز خودش گرد است (مثل سطر journal ledger) ----------
-- TG_ARGV[0] منبع ارز: 'col:<ستون>'، 'company' (ارز پایهٔ شرکت)، 'doc' (سند دریافت/پرداخت)، 'cheque'، 'cash_box'، 'terminal'
-- (حساب تسویهٔ کارتخوان)، 'bank'، 'claim' (تنخواه صورت‌خرج)، 'fund' (تنخواه)، 'ticket'، 'shift' (کشوی شیفت). بقیه نام ستون‌های مبلغ‌اند.
CREATE OR REPLACE FUNCTION treasury.minor_unit_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE j jsonb := to_jsonb(NEW); v_cur char(3); v_minor smallint; i int; v numeric;
BEGIN
  v_cur := CASE
    WHEN TG_ARGV[0] LIKE 'col:%' THEN j ->> substr(TG_ARGV[0], 5)
    WHEN TG_ARGV[0] = 'company' THEN (SELECT base_currency FROM core.company WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'company_id')::uuid)
    WHEN TG_ARGV[0] = 'doc' THEN (SELECT currency FROM treasury.money_document WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'document_id')::uuid)
    WHEN TG_ARGV[0] = 'cheque' THEN (SELECT currency FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'cheque_id')::uuid)
    WHEN TG_ARGV[0] = 'cash_box' THEN (SELECT currency FROM treasury.cash_box WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'cash_box_id')::uuid)
    WHEN TG_ARGV[0] = 'bank' THEN (SELECT currency FROM treasury.bank_account WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'bank_account_id')::uuid)
    WHEN TG_ARGV[0] = 'terminal' THEN (SELECT b.currency FROM treasury.card_terminal t JOIN treasury.bank_account b
                                         ON b.tenant_id = t.tenant_id AND b.id = t.settlement_bank_account_id
                                        WHERE t.tenant_id = NEW.tenant_id AND t.id = (j ->> 'card_terminal_id')::uuid)
    WHEN TG_ARGV[0] = 'fund' THEN (SELECT currency FROM treasury.petty_cash_fund WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'fund_id')::uuid)
    WHEN TG_ARGV[0] = 'claim' THEN (SELECT f.currency FROM treasury.petty_cash_claim c JOIN treasury.petty_cash_fund f ON f.tenant_id = c.tenant_id AND f.id = c.fund_id
                                     WHERE c.tenant_id = NEW.tenant_id AND c.id = (j ->> 'claim_id')::uuid)
    WHEN TG_ARGV[0] = 'ticket' THEN (SELECT currency FROM pos.ticket WHERE tenant_id = NEW.tenant_id AND id = (j ->> 'ticket_id')::uuid)
    WHEN TG_ARGV[0] = 'shift' THEN (SELECT b.currency FROM pos.shift sh JOIN treasury.cash_box b ON b.tenant_id = sh.tenant_id AND b.id = sh.cash_box_id
                                     WHERE sh.tenant_id = NEW.tenant_id AND sh.id = (j ->> CASE WHEN TG_TABLE_NAME = 'shift' THEN 'id' ELSE 'shift_id' END)::uuid)
  END;
  SELECT minor_unit INTO v_minor FROM ref.currency WHERE code = v_cur;
  IF v_minor IS NULL THEN RETURN NEW; END IF;      -- والد ناموجود را FK خودش رد می‌کند
  FOR i IN 1 .. TG_NARGS - 1 LOOP
    v := (j ->> TG_ARGV[i])::numeric;
    IF v IS NOT NULL AND v <> round(v, v_minor) THEN
      PERFORM core.raise_hk('HK_TRS_MINOR_UNIT', format('%s.%s = %s is finer than the %s minor unit (%s decimals)', TG_TABLE_NAME, TG_ARGV[i], v, v_cur, v_minor));
    END IF;
  END LOOP;
  RETURN NEW;
END $$;
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('treasury','open_item','trg_minor','col:currency','{amount}'), ('treasury','open_item','trg_minor_base','company','{amount_base}'),
      ('treasury','allocation','trg_minor','col:currency','{amount}'),
      ('treasury','money_document','trg_minor','col:currency','{total_amount}'),
      ('treasury','money_instrument','trg_minor','doc','{amount,fee_amount}'),
      ('treasury','money_counter_line','trg_minor','doc','{amount}'),
      ('treasury','fund_transfer','trg_minor','col:currency','{amount,fee_amount}'),
      ('treasury','cash_count','trg_minor','cash_box','{expected_amount,counted_amount}'),
      ('treasury','petty_cash_fund','trg_minor','col:currency','{imprest_amount}'),
      ('treasury','petty_cash_claim','trg_minor','fund','{total_amount}'),
      ('treasury','petty_cash_claim_line','trg_minor','claim','{amount,vat_amount}'),
      ('treasury','cheque','trg_minor','col:currency','{amount,collected_amount}'), ('treasury','cheque','trg_minor_base','company','{amount_base}'),
      ('treasury','cheque_event','trg_minor','cheque','{amount,collected_after,holding_amount}'),
      ('treasury','cheque_event','trg_minor_base','company','{holding_amount_base}'),
      ('treasury','card_txn','trg_minor','terminal','{amount}'),
      ('treasury','card_settlement','trg_minor','bank','{gross_amount,fee_amount}'),
      ('treasury','receivable_write_off','trg_minor','col:currency','{amount}'),
      ('treasury','allocation','trg_minor_base','company','{debit_base,credit_base,fx_diff_base}')) AS v(sch, tbl, trg, src, cols) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I.%I', r.trg, r.sch, r.tbl);
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT OR UPDATE ON %I.%I FOR EACH ROW EXECUTE FUNCTION treasury.minor_unit_guard(%s)',
                   r.trg, r.sch, r.tbl, (SELECT string_agg(quote_literal(x), ', ') FROM unnest(r.src || r.cols::text[]) x));
  END LOOP;
END $$;

-- ---------- هیچ شمارهٔ کامل کارت در متن آزاد خزانه (RV-TP-08، INV-TRS-02) ----------
-- deposit_id عمداً بیرون است: شناسهٔ واریز کلید تطبیق است و ماسک نمی‌شود؛ کارت هرگز در آن نمی‌آید (نرمال‌ساز سرستون).
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('money_document','description'), ('money_document','cancel_reason'), ('money_instrument','reference_no'), ('money_instrument','note'),
      ('money_counter_line','description'), ('fund_transfer','reference_no'), ('fund_transfer','description'), ('fund_transfer','cancel_reason'),
      ('cash_count','note'), ('petty_cash_claim','note'), ('petty_cash_claim','reject_reason'), ('petty_cash_claim_line','description'),
      ('cheque','note'), ('cheque_event','reason'), ('card_txn','void_reason'), ('card_day_close','resolution_note'),
      ('gateway_payment','failure_reason'), ('gateway_event','note'), ('statement_line','description_raw'), ('statement_line','reference'),
      ('statement_line','counterparty'), ('statement_line','cheque_no'), ('recon_match','note'), ('recon_match','undo_reason')) AS v(tbl, col) LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = format('treasury.%I', r.tbl)::regclass AND conname = r.col || '_no_pan') THEN
      EXECUTE format('ALTER TABLE treasury.%I ADD CONSTRAINT %I CHECK (NOT treasury.contains_pan(%I))', r.tbl, r.col || '_no_pan', r.col);
    END IF;
  END LOOP;
END $$;

-- =====================================================================
-- ۱۱. تریگرهای treasury
-- =====================================================================
-- ---------- touch_row روی جدول‌های تغییرپذیر ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['bank_account','cash_box','petty_cash_fund','card_terminal','gateway_account','money_document',
                           'open_item','fund_transfer','cash_count','petty_cash_claim','cheque_book','cheque_leaf','cheque',
                           'cheque_print_template','card_txn','card_settlement','gateway_payment','statement_profile',
                           'statement_import','recon_rule','bank_reconciliation','receivable_write_off'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON treasury.%I', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON treasury.%I FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- ---------- جدول‌های فقط‌افزودنی ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['cheque_event','cheque_sayad_inquiry','cheque_print_log','gateway_event','card_day_close'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_append_only ON treasury.%I', t);
    EXECUTE format('CREATE TRIGGER trg_append_only BEFORE UPDATE OR DELETE ON treasury.%I FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation()', t);
  END LOOP;
  -- حذف ممنوع (به‌روزرسانی با محافظ جدا)
  FOREACH t IN ARRAY ARRAY['open_item','allocation','cheque','cheque_leaf','cheque_book','card_txn','recon_match','recon_match_item',
                           'bank_reconciliation','gateway_payment','receivable_write_off'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_no_delete ON treasury.%I', t);
    EXECUTE format('CREATE TRIGGER trg_no_delete BEFORE DELETE ON treasury.%I FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation()', t);
  END LOOP;
END $$;

-- ---------- شخص ادغام‌شده (درخواست CR-06 بخش ۰۴) ----------
-- اسناد ثبت‌شده به شخص بازنده اشاره می‌مانند؛ پس روی جدول‌های دارای وضعیت قطعی فقط هنگام درج سنجیده می‌شود.
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('money_document','party_id','INSERT'), ('open_item','party_id','INSERT'),
      ('cheque','received_from_party_id','INSERT'), ('cheque','drawer_party_id','INSERT'), ('cheque','payee_party_id','INSERT'),
      ('money_counter_line','party_id','INSERT OR UPDATE'), ('petty_cash_fund','custodian_party_id','INSERT OR UPDATE'),
      ('gateway_payment','party_id','INSERT'), ('petty_cash_claim_line','vendor_party_id','INSERT OR UPDATE'),
      ('recon_rule','party_id','INSERT OR UPDATE'), ('receivable_write_off','party_id','INSERT')) AS v(tbl, col, ev) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON treasury.%I', 'trg_party_guard_' || r.col, r.tbl);
    EXECUTE format('CREATE TRIGGER %I BEFORE %s ON treasury.%I FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard(%L)',
                   'trg_party_guard_' || r.col, r.ev, r.tbl, r.col);
  END LOOP;
END $$;

-- ---------- منابع وجه ----------
CREATE OR REPLACE FUNCTION treasury.bank_account_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_sheba_bank text; v_merged text;
BEGIN
  IF NEW.sheba IS NOT NULL THEN
    SELECT s.bank_code, b.merged_into_code INTO v_sheba_bank, v_merged
      FROM ref.bank_sheba_code s JOIN ref.bank b ON b.code = s.bank_code
     WHERE s.sheba_code = ref.sheba_bank_code(NEW.sheba);
    -- کد بانکِ ناشناخته فقط هشدار سرویس است؛ کد شناخته‌شده باید با بانک حساب (یا جانشین ادغامش) بخواند
    IF v_sheba_bank IS NOT NULL AND v_sheba_bank <> NEW.bank_code AND v_merged IS DISTINCT FROM NEW.bank_code THEN
      PERFORM core.raise_hk('HK_TRS_SHEBA_BANK_MISMATCH',
        format('SHEBA bank code %s belongs to %s, not %s', ref.sheba_bank_code(NEW.sheba), v_sheba_bank, NEW.bank_code));
    END IF;
  END IF;
  PERFORM treasury.assert_fund_dimension(NEW.tenant_id, NEW.dimension_value_id, 'bank_account', NEW.id);
  IF TG_OP = 'UPDATE' AND (NEW.company_id, NEW.currency) IS DISTINCT FROM (OLD.company_id, OLD.currency) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'bank_account company and currency cannot change');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.bank_account;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.bank_account FOR EACH ROW EXECUTE FUNCTION treasury.bank_account_guard();

-- کد نوع بُعد «پایانهٔ کارتخوان» در ledger (CR-T10): پس از تغییر نام ledger «card_terminal» است و تا آن زمان کد قدیمی
-- «pos_terminal» (که با بُعد دامنهٔ مجوز pos_terminal = ایستگاه صندوق اشتباه می‌شد). treasury نام را از کاتالوگ ledger می‌خواند، پس
-- تغییر نام ledger در یک گام و بی‌تغییر این فایل اعمال می‌شود و پس از آن فقط card_terminal پذیرفته است.
CREATE OR REPLACE FUNCTION treasury.card_terminal_dim_code() RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT CASE WHEN EXISTS (SELECT 1 FROM ledger.dimension_type_catalog c WHERE c.code = 'card_terminal') THEN 'card_terminal'
              ELSE 'pos_terminal' END
$$;

CREATE OR REPLACE FUNCTION treasury.fund_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM treasury.assert_fund_dimension(NEW.tenant_id, NEW.dimension_value_id,
                                         CASE TG_ARGV[0] WHEN 'card_terminal' THEN treasury.card_terminal_dim_code() ELSE TG_ARGV[0] END, NEW.id);
  IF TG_OP = 'UPDATE' AND NEW.company_id IS DISTINCT FROM OLD.company_id THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', format('%s company cannot change', TG_TABLE_NAME));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.cash_box;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.cash_box FOR EACH ROW EXECUTE FUNCTION treasury.fund_guard('cash_box');
DROP TRIGGER IF EXISTS trg_guard ON treasury.petty_cash_fund;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.petty_cash_fund FOR EACH ROW EXECUTE FUNCTION treasury.fund_guard('petty_cash');
DROP TRIGGER IF EXISTS trg_guard ON treasury.card_terminal;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.card_terminal FOR EACH ROW EXECUTE FUNCTION treasury.fund_guard('card_terminal');

CREATE OR REPLACE FUNCTION treasury.gateway_account_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text;
BEGIN
  SELECT status INTO v_status FROM treasury.gateway_provider WHERE code = NEW.provider_code;
  IF NEW.is_active AND v_status = 'blocked' THEN
    PERFORM core.raise_hk('HK_GW_PROVIDER_BLOCKED', format('gateway provider %s is blocked', NEW.provider_code));
  END IF;
  PERFORM treasury.assert_fund_dimension(NEW.tenant_id, NEW.dimension_value_id, 'payment_gateway', NEW.id);
  IF TG_OP = 'UPDATE' AND (NEW.company_id, NEW.provider_code) IS DISTINCT FROM (OLD.company_id, OLD.provider_code) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'gateway_account company and provider cannot change');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.gateway_account;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.gateway_account FOR EACH ROW EXECUTE FUNCTION treasury.gateway_account_guard();

-- ---------- سند دریافت/پرداخت ----------
CREATE OR REPLACE FUNCTION treasury.money_document_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_old jsonb; v_new jsonb;
  k_mut CONSTANT text[] := ARRAY['status','cancel_journal_id','cancelled_at','cancel_reason','updated_at','row_version'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN
      PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'only draft documents can be deleted; cancel a posted document');
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status = 'draft' THEN
    IF NEW.status = 'cancelled' THEN
      PERFORM core.raise_hk('HK_TRS_DOC_TRANSITION', 'a draft is discarded (deleted), not cancelled');
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'cancelled' OR NEW.status = 'draft' THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', format('document in status %s cannot change to %s', OLD.status, NEW.status));
  END IF;
  v_old := to_jsonb(OLD) - k_mut; v_new := to_jsonb(NEW) - k_mut;
  IF v_old IS DISTINCT FROM v_new THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a posted document is immutable; only cancellation is allowed');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.money_document;
CREATE TRIGGER trg_guard BEFORE UPDATE OR DELETE ON treasury.money_document FOR EACH ROW EXECUTE FUNCTION treasury.money_document_guard();

-- تأیید «همین سند» در لحظهٔ قطعی شدن (قرارداد RV-CORE-26): اگر سند درخواست تأیید دارد، ورود به یکی از وضعیت‌های TG_ARGV[0]
-- (فهرست با ویرگول) فقط وقتی مجاز است که آن درخواست approved و مال همین سند باشد (core.approval_assert_approved؛
-- HK_APPROVAL_NOT_FOUND / HK_APPROVAL_REQUIRED). FK چهارستونی (approval_request_id, approval_subject, id) نوع و شناسهٔ موضوع را
-- ساختاری می‌کند؛ این تریگر وضعیت را در همان تراکنش ثبت می‌سنجد (درخواستی که بعداً رد یا لغو شود سند ثبت‌شده را عوض نمی‌کند).
CREATE OR REPLACE FUNCTION treasury.approval_post_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE j jsonb := to_jsonb(NEW); o jsonb;
BEGIN
  IF (j ->> 'approval_request_id') IS NULL OR NOT ((j ->> 'status') = ANY (string_to_array(TG_ARGV[0], ','))) THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    o := to_jsonb(OLD);
    IF (o ->> 'status') IS NOT DISTINCT FROM (j ->> 'status') AND (o ->> 'approval_request_id') IS NOT DISTINCT FROM (j ->> 'approval_request_id') THEN
      RETURN NEW;
    END IF;
  END IF;
  PERFORM core.approval_assert_approved((j ->> 'approval_request_id')::uuid, j ->> 'approval_subject', (j ->> 'id')::uuid);
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_approval ON treasury.money_document;
CREATE TRIGGER trg_approval BEFORE INSERT OR UPDATE OF status, approval_request_id ON treasury.money_document
  FOR EACH ROW EXECUTE FUNCTION treasury.approval_post_guard('posted');

-- در commit: سند ثبت‌شده دست‌کم یک ابزار و یک طرف دارد و جمع هر دو برابر مبلغ سند است
CREATE OR REPLACE FUNCTION treasury.money_document_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE d treasury.money_document; v_inst numeric; v_n_inst int; v_ctr numeric; v_n_ctr int; v_draft_cheques int;
BEGIN
  SELECT * INTO d FROM treasury.money_document WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  IF NOT FOUND OR d.status = 'draft' THEN RETURN NULL; END IF;
  SELECT coalesce(sum(amount), 0), count(*), count(*) FILTER (WHERE kind IN ('cheque','cheque_endorse') AND cheque_id IS NULL)
    INTO v_inst, v_n_inst, v_draft_cheques
    FROM treasury.money_instrument WHERE tenant_id = d.tenant_id AND document_id = d.id;
  SELECT coalesce(sum(amount), 0), count(*) INTO v_ctr, v_n_ctr
    FROM treasury.money_counter_line WHERE tenant_id = d.tenant_id AND document_id = d.id;
  IF v_n_inst = 0 OR v_n_ctr = 0 OR v_inst <> d.total_amount OR v_ctr <> d.total_amount THEN
    PERFORM core.raise_hk('HK_TRS_DOC_UNBALANCED',
      format('document %s: instruments %s (%s lines), counter lines %s (%s lines), total %s', d.id, v_inst, v_n_inst, v_ctr, v_n_ctr, d.total_amount));
  END IF;
  IF v_draft_cheques > 0 THEN
    PERFORM core.raise_hk('HK_TRS_DOC_CHEQUE_MISSING', 'every cheque instrument of a posted document must reference its cheque record');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.money_document;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT OR UPDATE ON treasury.money_document
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.money_document_check();

-- سطرها فقط در پیش‌نویس؛ نوع ابزار باید با جهت سند بخواند؛ درگاه فقط با پرداخت verify‌شده
CREATE OR REPLACE FUNCTION treasury.money_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; d treasury.money_document; g treasury.gateway_payment; c treasury.cheque;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  SELECT * INTO d FROM treasury.money_document WHERE tenant_id = r.tenant_id AND id = r.document_id;
  IF NOT FOUND THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;          -- حذف آبشاری پیش‌نویس
    PERFORM core.raise_hk('HK_TRS_DOC_NOT_FOUND', 'money document not found');
  END IF;
  IF d.status <> 'draft' THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', format('lines of a %s document cannot change', d.status));
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  IF TG_OP = 'UPDATE' AND NEW.document_id <> OLD.document_id THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'line cannot move to another document');
  END IF;
  NEW.company_id := d.company_id;     -- FKهای سه‌ستونی منبع وجه، چک و حساب را به همین شرکت می‌بندد (RV-TP-07)
  IF TG_TABLE_NAME = 'money_instrument' THEN
    -- ارز منبع وجه = ارز سند (RV-TP-07)
    IF coalesce((SELECT currency FROM treasury.cash_box WHERE tenant_id = NEW.tenant_id AND id = NEW.cash_box_id),
                (SELECT currency FROM treasury.bank_account WHERE tenant_id = NEW.tenant_id AND id = NEW.bank_account_id),
                (SELECT currency FROM treasury.petty_cash_fund WHERE tenant_id = NEW.tenant_id AND id = NEW.petty_cash_fund_id),
                (SELECT b.currency FROM treasury.card_terminal ct JOIN treasury.bank_account b ON b.tenant_id = ct.tenant_id AND b.id = ct.settlement_bank_account_id
                  WHERE ct.tenant_id = NEW.tenant_id AND ct.id = NEW.card_terminal_id),
                (SELECT currency FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id),
                CASE WHEN NEW.gateway_payment_id IS NOT NULL THEN 'IRR' END,
                d.currency) <> d.currency THEN
      PERFORM core.raise_hk('HK_TRS_INSTRUMENT_CURRENCY', format('instrument fund currency differs from the %s document currency', d.currency));
    END IF;
    IF (d.direction = 'receipt' AND NEW.kind NOT IN ('cash','card_pos','bank_transfer','card_to_card','cheque','gateway'))
       OR (d.direction = 'payment' AND NEW.kind NOT IN ('cash','bank_transfer','card_to_card','cheque','cheque_endorse','petty_cash')) THEN
      PERFORM core.raise_hk('HK_TRS_INSTRUMENT_DIRECTION', format('instrument %s is not allowed in a %s', NEW.kind, d.direction));
    END IF;
    IF NEW.kind = 'gateway' THEN
      SELECT * INTO g FROM treasury.gateway_payment WHERE tenant_id = NEW.tenant_id AND id = NEW.gateway_payment_id FOR UPDATE;
      IF g.state IS DISTINCT FROM 'verified' OR g.amount <> NEW.amount OR g.company_id <> d.company_id THEN
        PERFORM core.raise_hk('HK_GW_NOT_VERIFIED', 'gateway instrument needs a verified gateway payment of the same company and amount');
      END IF;
      -- یک سند زنده (پیش‌نویس یا ثبت‌شده) برای هر پرداخت درگاه؛ سند ابطال‌شده جا را آزاد می‌کند (RV-TP-17، INV-GW-03)
      IF EXISTS (SELECT 1 FROM treasury.money_instrument mi JOIN treasury.money_document md ON md.tenant_id = mi.tenant_id AND md.id = mi.document_id
                  WHERE mi.tenant_id = NEW.tenant_id AND mi.gateway_payment_id = NEW.gateway_payment_id AND mi.id <> NEW.id
                    AND md.status <> 'cancelled') THEN
        PERFORM core.raise_hk('HK_GW_DUPLICATE_RECEIPT', 'the gateway payment already has a live receipt');
      END IF;
    END IF;
    IF NEW.cheque_id IS NOT NULL THEN
      SELECT * INTO c FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id;
      IF c.company_id <> d.company_id OR c.amount <> NEW.amount
         OR (NEW.kind = 'cheque' AND c.direction <> CASE d.direction WHEN 'receipt' THEN 'received' ELSE 'issued' END)
         OR (NEW.kind = 'cheque_endorse' AND (c.direction <> 'received' OR c.purpose <> 'payment'))
         OR c.purpose <> 'payment' THEN
        PERFORM core.raise_hk('HK_TRS_INSTRUMENT_CHEQUE', 'cheque instrument must reference a payment cheque of the same company, amount and direction');
      END IF;
    END IF;
  ELSE
    IF NEW.kind = 'bounced_cheque' THEN
      SELECT * INTO c FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id;
      IF c.direction <> 'received' OR c.state NOT IN ('bounced','partially_collected','returned_by_third_party') OR d.direction <> 'receipt'
         OR c.currency <> d.currency THEN
        PERFORM core.raise_hk('HK_TRS_COUNTER_CHEQUE', 'bounced-cheque settlement line needs a bounced received cheque in a receipt');
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.money_instrument;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.money_instrument FOR EACH ROW EXECUTE FUNCTION treasury.money_line_guard();
DROP TRIGGER IF EXISTS trg_guard ON treasury.money_counter_line;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.money_counter_line FOR EACH ROW EXECUTE FUNCTION treasury.money_line_guard();

-- ---------- اقلام باز و تسویه ----------
CREATE OR REPLACE FUNCTION treasury.open_item_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status = 'cancelled' AND OLD.status <> 'cancelled' THEN
    NEW.cancel_date := coalesce(NEW.cancel_date, NEW.cancelled_at::date);
  END IF;
  IF (to_jsonb(NEW) - ARRAY['allocated_amount','status','cancelled_at','cancel_date','cancel_reason','updated_at','row_version'])
     IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['allocated_amount','status','cancelled_at','cancel_date','cancel_reason','updated_at','row_version']) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'open item identity, amount and dates cannot change');
  END IF;
  IF OLD.status = 'cancelled' THEN
    PERFORM core.raise_hk('HK_TRS_OPEN_ITEM_CANCELLED', 'a cancelled open item cannot change');
  END IF;
  IF NEW.status = 'cancelled' THEN
    IF NEW.allocated_amount <> 0 THEN
      PERFORM core.raise_hk('HK_TRS_OPEN_ITEM_ALLOCATED', 'reverse its allocations before cancelling an open item');
    END IF;
  ELSE
    NEW.status := CASE WHEN NEW.allocated_amount = NEW.amount THEN 'closed' ELSE 'open' END;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.open_item;
CREATE TRIGGER trg_guard BEFORE UPDATE ON treasury.open_item FOR EACH ROW EXECUTE FUNCTION treasury.open_item_guard();

-- حساب کنترل قلم باز (RV-IT2-04): اگر سرویس نداده باشد از سند مبدأ حل می‌شود — سطر همان سمت با بُعد همان شخص؛ اگر چند حساب
-- بخورد، حساب subledger_kind='party' ترجیح دارد. حل‌نشده در commit خطاست (open_item_check).
CREATE OR REPLACE FUNCTION treasury.open_item_resolve() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_pd uuid;
BEGIN
  IF NEW.account_id IS NULL AND NEW.journal_id IS NOT NULL THEN
    v_pd := treasury.party_dim(NEW.tenant_id, NEW.party_id);
    WITH c AS (
      SELECT DISTINCT l.account_id, a.subledger_kind
        FROM ledger.journal_line l
        JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
        LEFT JOIN ledger.dimension_value dv ON dv.tenant_id = l.tenant_id AND dv.id = l.dim1_id
       WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.journal_id
         AND ((NEW.direction = 'debit' AND l.debit_base > 0) OR (NEW.direction = 'credit' AND l.credit_base > 0))
         AND coalesce(dv.merged_into_id, dv.id) = v_pd)
    SELECT CASE WHEN (SELECT count(*) FROM c WHERE subledger_kind = 'party') = 1 THEN (SELECT account_id FROM c WHERE subledger_kind = 'party')
                WHEN (SELECT count(*) FROM c) = 1 THEN (SELECT account_id FROM c) END
      INTO NEW.account_id;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_resolve ON treasury.open_item;
CREATE TRIGGER trg_resolve BEFORE INSERT ON treasury.open_item FOR EACH ROW EXECUTE FUNCTION treasury.open_item_resolve();

-- در commit: مبلغ تخصیص‌یافتهٔ هر قلم = جمع تخصیص‌های فعالِ آن (هیچ مسیری جز allocation آن را عوض نمی‌کند)؛ حساب کنترل معلوم است
-- و اگر قلم سند دارد، آن سند سطری به همان سمت روی همان حساب (و برای حساب شخص‌محور با بُعد همان شخص) دارد (RV-IT2-04)
CREATE OR REPLACE FUNCTION treasury.open_item_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_alloc numeric; o treasury.open_item;
BEGIN
  SELECT * INTO o FROM treasury.open_item WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  SELECT coalesce(sum(amount), 0) INTO v_alloc FROM treasury.allocation
   WHERE tenant_id = NEW.tenant_id AND status = 'active' AND (debit_item_id = NEW.id OR credit_item_id = NEW.id);
  IF o.allocated_amount IS DISTINCT FROM v_alloc THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_DRIFT', format('open item %s allocated_amount %s <> active allocations %s', NEW.id, o.allocated_amount, v_alloc));
  END IF;
  IF o.account_id IS NULL
     OR (o.journal_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM ledger.journal_line l
             JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
             LEFT JOIN ledger.dimension_value dv ON dv.tenant_id = l.tenant_id AND dv.id = l.dim1_id
            WHERE l.tenant_id = o.tenant_id AND l.journal_id = o.journal_id AND l.account_id = o.account_id
              AND ((o.direction = 'debit' AND l.debit_base > 0) OR (o.direction = 'credit' AND l.credit_base > 0))
              AND (a.subledger_kind IS DISTINCT FROM 'party' OR coalesce(dv.merged_into_id, dv.id) = treasury.party_dim(o.tenant_id, o.party_id)))) THEN
    PERFORM core.raise_hk('HK_TRS_OPEN_ITEM_ACCOUNT',
      format('open item %s needs the GL control account its source journal posted for this party on the %s side', o.id, o.direction));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.open_item;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT OR UPDATE ON treasury.open_item
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.open_item_check();

CREATE OR REPLACE FUNCTION treasury.allocation_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE d treasury.open_item; c treasury.open_item; v_base char(3); v_minor smallint;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    NEW.reverse_date := coalesce(NEW.reverse_date, NEW.reversed_at::date);
    IF OLD.status <> 'active' OR NEW.status <> 'reversed' OR NEW.reverse_date < OLD.allocation_date
       OR (to_jsonb(NEW) - ARRAY['status','reversed_at','reverse_date','reversed_by','reverse_reason','reverse_journal_id'])
          IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','reversed_at','reverse_date','reversed_by','reverse_reason','reverse_journal_id']) THEN
      PERFORM core.raise_hk('HK_TRS_ALLOC_IMMUTABLE', 'an allocation can only be reversed (active -> reversed)');
    END IF;
    RETURN NEW;
  END IF;
  -- قفل هر دو قلم به ترتیب شناسه (جلوگیری از بن‌بست)
  PERFORM 1 FROM treasury.open_item WHERE tenant_id = NEW.tenant_id AND id IN (NEW.debit_item_id, NEW.credit_item_id)
    ORDER BY id FOR UPDATE;
  SELECT * INTO d FROM treasury.open_item WHERE tenant_id = NEW.tenant_id AND id = NEW.debit_item_id;
  SELECT * INTO c FROM treasury.open_item WHERE tenant_id = NEW.tenant_id AND id = NEW.credit_item_id;
  IF NEW.status <> 'active' THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_IMMUTABLE', 'allocations are created active');
  END IF;
  IF d.direction <> 'debit' OR c.direction <> 'credit' THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_DIRECTION', 'allocation pairs a debit item with a credit item');
  END IF;
  IF d.status <> 'open' OR c.status <> 'open' THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_ITEM_STATE', 'both open items must be open');
  END IF;
  IF d.company_id <> NEW.company_id OR c.company_id <> NEW.company_id THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_COMPANY', 'open items belong to another company');
  END IF;
  IF d.currency <> NEW.currency OR c.currency <> NEW.currency THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_CURRENCY', 'open items and allocation must share one currency');
  END IF;
  IF treasury.canonical_party(NEW.tenant_id, d.party_id) IS DISTINCT FROM treasury.canonical_party(NEW.tenant_id, c.party_id) THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_PARTY', 'open items belong to different parties');
  END IF;
  IF (NEW.kind = 'normal' AND d.account_class <> c.account_class) OR (NEW.kind = 'offset' AND d.account_class = c.account_class) THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_CLASS', 'normal allocation needs one account class; offset needs receivable vs payable');
  END IF;
  IF d.allocated_amount + NEW.amount > d.amount OR c.allocated_amount + NEW.amount > c.amount THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_EXCEEDS', format('allocation %s exceeds the outstanding amount of an item', NEW.amount));
  END IF;
  -- دو حساب کنترل متفاوت (مثلاً پیش‌دریافت و دریافتنی) بدون سند طبقه‌بندی، زیردفتر را از GL جدا می‌کند (RV-IT2-04)
  IF NEW.kind = 'normal' AND d.account_id IS DISTINCT FROM c.account_id AND NEW.journal_id IS NULL THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_ACCOUNT', 'allocating items of two control accounts needs a reclassification journal');
  END IF;
  -- مبلغ پایهٔ مصرف‌شده از هر قلم و سود/زیان تسعیر تحقق‌یافته (RV-X3-01): ارز پایه = همان مبلغ؛ ارز دیگر = به نسبت، و تخصیص
  -- آخرینِ قلم باقی‌ماندهٔ پایه را می‌گیرد تا جمع دقیقاً amount_base شود. تفاوت ≠ ۰ سند treasury.allocation/<id> می‌خواهد.
  SELECT co.base_currency, cur.minor_unit INTO v_base, v_minor
    FROM core.company co JOIN ref.currency cur ON cur.code = co.base_currency WHERE co.tenant_id = NEW.tenant_id AND co.id = NEW.company_id;
  NEW.debit_base := CASE WHEN d.currency = v_base THEN NEW.amount
                         WHEN d.allocated_amount + NEW.amount = d.amount
                           THEN d.amount_base - (SELECT coalesce(sum(x.debit_base), 0) FROM treasury.allocation x
                                                  WHERE x.tenant_id = NEW.tenant_id AND x.debit_item_id = d.id AND x.status = 'active')
                         ELSE round(NEW.amount * d.amount_base / d.amount, v_minor) END;
  NEW.credit_base := CASE WHEN c.currency = v_base THEN NEW.amount
                          WHEN c.allocated_amount + NEW.amount = c.amount
                            THEN c.amount_base - (SELECT coalesce(sum(x.credit_base), 0) FROM treasury.allocation x
                                                   WHERE x.tenant_id = NEW.tenant_id AND x.credit_item_id = c.id AND x.status = 'active')
                          ELSE round(NEW.amount * c.amount_base / c.amount, v_minor) END;
  NEW.fx_diff_base := NEW.credit_base - NEW.debit_base;
  IF NEW.fx_diff_base <> 0 AND NOT EXISTS (
       SELECT 1 FROM ledger.journal j WHERE j.tenant_id = NEW.tenant_id AND j.id = NEW.journal_id AND j.source_module = 'treasury'
          AND j.source_doc_type = 'treasury.allocation' AND j.source_doc_id = NEW.id AND j.status <> 'voided') THEN
    PERFORM core.raise_hk('HK_TRS_ALLOC_FX_JOURNAL',
      format('allocation consumes base %s of the debit item and %s of the credit item: post the realized FX difference %s (ledger.fx.realized_*)',
             NEW.debit_base, NEW.credit_base, NEW.fx_diff_base));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.allocation;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.allocation FOR EACH ROW EXECUTE FUNCTION treasury.allocation_guard();

CREATE OR REPLACE FUNCTION treasury.allocation_apply() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_delta numeric;
BEGIN
  v_delta := CASE WHEN TG_OP = 'INSERT' THEN NEW.amount ELSE -NEW.amount END;
  UPDATE treasury.open_item SET allocated_amount = allocated_amount + v_delta
   WHERE tenant_id = NEW.tenant_id AND id IN (NEW.debit_item_id, NEW.credit_item_id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_apply ON treasury.allocation;
CREATE TRIGGER trg_apply AFTER INSERT OR UPDATE OF status ON treasury.allocation FOR EACH ROW EXECUTE FUNCTION treasury.allocation_apply();

-- ---------- سوخت مطالبات (RV-X2-06) ----------
CREATE OR REPLACE FUNCTION treasury.write_off_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE d treasury.open_item; j ledger.journal;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF NOT (OLD.status = 'posted' AND NEW.status = 'reversed')
       OR (to_jsonb(NEW) - ARRAY['status','reverse_journal_id','reversed_at','reverse_reason','updated_at','row_version'])
          IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','reverse_journal_id','reversed_at','reverse_reason','updated_at','row_version']) THEN
      PERFORM core.raise_hk('HK_TRS_WRITE_OFF_IMMUTABLE', 'a write-off is immutable and can only be reversed once');
    END IF;
    RETURN NEW;
  END IF;
  SELECT * INTO d FROM treasury.open_item WHERE tenant_id = NEW.tenant_id AND id = NEW.debit_item_id FOR UPDATE;
  SELECT * INTO j FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_id;
  IF d.direction <> 'debit' OR d.account_class <> 'receivable' OR d.status <> 'open' OR d.currency <> NEW.currency
     OR treasury.canonical_party(NEW.tenant_id, d.party_id) IS DISTINCT FROM treasury.canonical_party(NEW.tenant_id, NEW.party_id)
     OR NEW.amount > d.amount - d.allocated_amount THEN
    PERFORM core.raise_hk('HK_TRS_WRITE_OFF_ITEM', 'a write-off closes at most the outstanding amount of an open receivable of the same party and currency');
  END IF;
  IF j.source_module IS DISTINCT FROM 'treasury' OR j.source_doc_type IS DISTINCT FROM 'treasury.write_off' OR j.source_doc_id IS DISTINCT FROM NEW.id
     OR NEW.status <> 'posted' THEN
    PERFORM core.raise_hk('HK_TRS_WRITE_OFF_JOURNAL', 'a write-off is posted with its own treasury.write_off journal');
  END IF;
  PERFORM core.approval_assert_approved(NEW.approval_request_id, 'treasury.write_off', NEW.id);
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.receivable_write_off;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.receivable_write_off FOR EACH ROW EXECUTE FUNCTION treasury.write_off_guard();

-- در commit: ثبت‌شده ⇔ قلم بستانکار زندهٔ همان مبلغ، شخص، حساب و سند، و تخصیص فعال write_off به قلم بدهکار؛
-- برگشت‌خورده ⇔ تخصیص برگشت خورده و قلم بستانکار باطل است
CREATE OR REPLACE FUNCTION treasury.write_off_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE w treasury.receivable_write_off; d treasury.open_item; c treasury.open_item; v_alloc int;
BEGIN
  SELECT * INTO w FROM treasury.receivable_write_off WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  SELECT * INTO d FROM treasury.open_item WHERE tenant_id = w.tenant_id AND id = w.debit_item_id;
  SELECT * INTO c FROM treasury.open_item WHERE tenant_id = w.tenant_id AND id = w.credit_item_id;
  SELECT count(*) INTO v_alloc FROM treasury.allocation x
   WHERE x.tenant_id = w.tenant_id AND x.debit_item_id = w.debit_item_id AND x.credit_item_id = w.credit_item_id
     AND x.source = 'write_off' AND x.amount = w.amount AND x.status = 'active';
  IF c.id IS NULL OR c.direction <> 'credit' OR c.source_module <> 'treasury' OR c.source_doc_type <> 'treasury.write_off' OR c.source_doc_id <> w.id
     OR c.amount <> w.amount OR c.account_id IS DISTINCT FROM d.account_id OR c.journal_id IS DISTINCT FROM w.journal_id
     OR treasury.canonical_party(w.tenant_id, c.party_id) IS DISTINCT FROM treasury.canonical_party(w.tenant_id, d.party_id)
     OR (w.status = 'posted' AND (c.status = 'cancelled' OR v_alloc <> 1))
     OR (w.status = 'reversed' AND (c.status <> 'cancelled' OR v_alloc <> 0)) THEN
    PERFORM core.raise_hk('HK_TRS_WRITE_OFF_ITEM', format('write-off %s must own a live credit item allocated (source write_off) to its receivable, or a cancelled one once reversed', w.id));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.receivable_write_off;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT OR UPDATE ON treasury.receivable_write_off
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.write_off_check();

-- ---------- انتقال وجه، شمارش نقد، تنخواه ----------
CREATE OR REPLACE FUNCTION treasury.fund_currency(p_tenant uuid, p_cash uuid, p_bank uuid, p_petty uuid) RETURNS char(3)
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT currency FROM treasury.cash_box WHERE tenant_id = p_tenant AND id = p_cash),
                  (SELECT currency FROM treasury.bank_account WHERE tenant_id = p_tenant AND id = p_bank),
                  (SELECT currency FROM treasury.petty_cash_fund WHERE tenant_id = p_tenant AND id = p_petty))
$$;

CREATE OR REPLACE FUNCTION treasury.fund_transfer_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE k_mut CONSTANT text[] := ARRAY['status','receive_journal_id','received_date','cancel_journal_id','cancel_reason','updated_at','row_version'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'only draft transfers can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF treasury.fund_currency(NEW.tenant_id, NEW.from_cash_box_id, NEW.from_bank_account_id, NEW.from_petty_cash_fund_id) <> NEW.currency
     OR treasury.fund_currency(NEW.tenant_id, NEW.to_cash_box_id, NEW.to_bank_account_id, NEW.to_petty_cash_fund_id) <> NEW.currency THEN
    PERFORM core.raise_hk('HK_TRS_TRANSFER_CURRENCY', 'both funds must have the transfer currency');
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status <> 'draft' THEN
    IF NOT ((OLD.status = 'sent' AND NEW.status IN ('sent','posted','cancelled'))
         OR (OLD.status = 'posted' AND NEW.status IN ('posted','cancelled'))) THEN
      PERFORM core.raise_hk('HK_TRS_DOC_TRANSITION', format('transfer %s -> %s is not allowed', OLD.status, NEW.status));
    END IF;
    IF (to_jsonb(NEW) - k_mut) IS DISTINCT FROM (to_jsonb(OLD) - k_mut) THEN
      PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a sent/posted transfer is immutable; only completion or cancellation is allowed');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.fund_transfer;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.fund_transfer FOR EACH ROW EXECUTE FUNCTION treasury.fund_transfer_guard();

CREATE OR REPLACE FUNCTION treasury.denominations_total(p jsonb) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(sum((e->>'value')::numeric * (e->>'qty')::numeric), 0) FROM jsonb_array_elements(p) e
$$;

CREATE OR REPLACE FUNCTION treasury.cash_count_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a posted cash count cannot be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a posted cash count is immutable');
  END IF;
  IF jsonb_array_length(NEW.denominations) > 0 THEN
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.denominations) e
                WHERE jsonb_typeof(e->'value') <> 'string' OR (e->>'value') !~ '^[0-9]{1,20}(\.[0-9]{1,4})?$'
                   OR jsonb_typeof(e->'qty') <> 'number' OR (e->>'qty')::numeric < 0 OR (e->>'qty')::numeric <> trunc((e->>'qty')::numeric)) THEN
      PERFORM core.raise_hk('HK_TRS_CASH_COUNT_DENOMINATION', 'denominations must be [{value: decimal string, qty: non-negative integer}]');
    END IF;
    IF treasury.denominations_total(NEW.denominations) <> NEW.counted_amount THEN
      PERFORM core.raise_hk('HK_TRS_CASH_COUNT_TOTAL',
        format('denominations total %s <> counted amount %s', treasury.denominations_total(NEW.denominations), NEW.counted_amount));
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.cash_count;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.cash_count FOR EACH ROW EXECUTE FUNCTION treasury.cash_count_guard();

CREATE OR REPLACE FUNCTION treasury.petty_claim_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'only draft claims can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'draft'     AND NEW.status IN ('submitted','cancelled'))
    OR (OLD.status = 'submitted' AND NEW.status IN ('approved','rejected','draft'))
    OR (OLD.status = 'approved'  AND NEW.status IN ('posted','rejected'))) THEN
    PERFORM core.raise_hk('HK_TRS_DOC_TRANSITION', format('petty cash claim %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF OLD.status IN ('posted','rejected','cancelled') AND (to_jsonb(NEW) - ARRAY['replenished_by_transfer_id','updated_at','row_version'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['replenished_by_transfer_id','updated_at','row_version']) THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a closed petty cash claim is immutable');
  END IF;
  IF OLD.replenished_by_transfer_id IS NOT NULL AND NEW.replenished_by_transfer_id IS DISTINCT FROM OLD.replenished_by_transfer_id THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'replenishment link is set once');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.petty_cash_claim;
CREATE TRIGGER trg_guard BEFORE UPDATE OR DELETE ON treasury.petty_cash_claim FOR EACH ROW EXECUTE FUNCTION treasury.petty_claim_guard();
DROP TRIGGER IF EXISTS trg_approval ON treasury.petty_cash_claim;
CREATE TRIGGER trg_approval BEFORE INSERT OR UPDATE OF status, approval_request_id ON treasury.petty_cash_claim
  FOR EACH ROW EXECUTE FUNCTION treasury.approval_post_guard('approved,posted');

CREATE OR REPLACE FUNCTION treasury.petty_claim_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text; v_total numeric; v_sum numeric;
BEGIN
  SELECT status, total_amount INTO v_status, v_total FROM treasury.petty_cash_claim WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  IF v_status IN ('submitted','approved','posted') THEN
    SELECT coalesce(sum(amount), 0) INTO v_sum FROM treasury.petty_cash_claim_line WHERE tenant_id = NEW.tenant_id AND claim_id = NEW.id;
    IF v_sum <> v_total THEN
      PERFORM core.raise_hk('HK_TRS_DOC_UNBALANCED', format('petty cash claim lines %s <> total %s', v_sum, v_total));
    END IF;
    IF v_status = 'posted' AND EXISTS (SELECT 1 FROM treasury.petty_cash_claim_line l WHERE l.tenant_id = NEW.tenant_id AND l.claim_id = NEW.id
                                         AND l.vat_treatment = 'input_credit' AND l.tax_purchase_entry_id IS NULL) THEN
      PERFORM core.raise_hk('HK_TRS_PETTY_VAT_REGISTER', 'input VAT of a posted petty cash claim is recorded in the tax purchase register first');
    END IF;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.petty_cash_claim;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT OR UPDATE ON treasury.petty_cash_claim
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.petty_claim_check();

CREATE OR REPLACE FUNCTION treasury.petty_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_status text;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  SELECT status INTO v_status FROM treasury.petty_cash_claim WHERE tenant_id = r.tenant_id AND id = r.claim_id;
  IF v_status IS NOT NULL AND v_status <> 'draft' THEN
    PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'claim lines change only while the claim is draft');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.petty_cash_claim_line;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.petty_cash_claim_line FOR EACH ROW EXECUTE FUNCTION treasury.petty_line_guard();

-- ---------- دسته‌چک و برگ ----------
CREATE OR REPLACE FUNCTION treasury.cheque_leaf_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE b treasury.cheque_book; v_active boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO b FROM treasury.cheque_book WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_book_id;
    IF NEW.serial_no NOT BETWEEN b.serial_from AND b.serial_to THEN
      PERFORM core.raise_hk('HK_CHQ_LEAF_RANGE', format('serial %s outside cheque book range [%s, %s]', NEW.serial_no, b.serial_from, b.serial_to));
    END IF;
    IF NEW.state <> 'unused' THEN PERFORM core.raise_hk('HK_CHQ_LEAF_TRANSITION', 'a new leaf is unused'); END IF;
    RETURN NEW;
  END IF;
  IF NEW.cheque_book_id <> OLD.cheque_book_id OR NEW.serial_no <> OLD.serial_no
     OR (OLD.sayad_id IS NOT NULL AND NEW.sayad_id IS DISTINCT FROM OLD.sayad_id) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'leaf book, serial and sayad id are immutable');
  END IF;
  IF NEW.state IS DISTINCT FROM OLD.state THEN
    v_active := EXISTS (SELECT 1 FROM treasury.cheque c WHERE c.tenant_id = NEW.tenant_id AND c.cheque_leaf_id = NEW.id AND c.state <> 'cancelled');
    IF NOT ((OLD.state = 'unused' AND NEW.state = 'issued' AND v_active)
         OR (OLD.state = 'unused' AND NEW.state IN ('void','lost') AND NOT v_active)
         OR (OLD.state = 'issued' AND NEW.state = 'unused' AND NOT v_active)) THEN
      PERFORM core.raise_hk('HK_CHQ_LEAF_TRANSITION', format('leaf %s -> %s is not allowed', OLD.state, NEW.state));
    END IF;
    NEW.state_changed_at := now();
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.cheque_leaf;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.cheque_leaf FOR EACH ROW EXECUTE FUNCTION treasury.cheque_leaf_guard();

-- ---------- چک ----------
CREATE OR REPLACE FUNCTION treasury.sayad_rank(p_state text) RETURNS smallint
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_state WHEN 'not_inquired' THEN 0 WHEN 'inquired' THEN 1 WHEN 'accepted' THEN 2 WHEN 'transferred' THEN 3
                      WHEN 'not_registered' THEN 0 WHEN 'registered' THEN 1 WHEN 'accepted_by_payee' THEN 2
                      WHEN 'transferred_by_payee' THEN 3 ELSE NULL END::smallint
$$;

CREATE OR REPLACE FUNCTION treasury.cheque_before_write() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE e treasury.cheque_event;
  k_frozen CONSTANT text[] := ARRAY['tenant_id','company_id','branch_id','direction','purpose','medium','instrument','sayad_id',
    'serial_no','series','is_legacy','amount','currency','amount_base','issue_date','due_date','reason_text','drawer_party_id',
    'drawer_name','drawer_national_id','drawer_bank_code','drawer_branch_code','drawer_account_no','drawer_sheba',
    'received_from_party_id','bank_account_id','cheque_leaf_id','payee_party_id','payee_name','payee_national_id',
    'converted_from_cheque_id','replaces_cheque_id','origin','money_document_id','created_by','created_at'];
  c text;
BEGIN
  NEW.sayad_unique := coalesce((SELECT s.sayad_unique FROM treasury.cheque_state s
                                 WHERE s.direction = NEW.direction AND s.purpose = NEW.purpose AND s.state = NEW.state), false);
  IF TG_OP = 'INSERT' THEN
    IF NEW.last_event_seq <> 0 THEN
      PERFORM core.raise_hk('HK_CHQ_EVENT_SEQ', 'a new cheque starts with last_event_seq = 0; its creation event follows');
    END IF;
    -- چک پرداخت تبدیل‌شده از ضمانت اجراشده (D-T08؛ RV-TP-06): همان جهت، ضمانتِ enforced، همان صیاد
    IF NEW.converted_from_cheque_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM treasury.cheque g
          WHERE g.tenant_id = NEW.tenant_id AND g.id = NEW.converted_from_cheque_id AND g.purpose = 'guarantee'
            AND g.direction = NEW.direction AND g.state = 'enforced' AND g.sayad_id IS NOT DISTINCT FROM NEW.sayad_id
            AND (NEW.direction = 'received' OR g.cheque_leaf_id IS NOT DISTINCT FROM NEW.cheque_leaf_id)) THEN
      PERFORM core.raise_hk('HK_CHQ_CONVERSION', 'a converted payment cheque needs an enforced guarantee of the same direction, sayad id and leaf');
    END IF;
    RETURN NEW;
  END IF;
  FOREACH c IN ARRAY k_frozen LOOP
    IF (to_jsonb(OLD) -> c) IS DISTINCT FROM (to_jsonb(NEW) -> c) THEN
      PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', format('cheque.%s cannot change after registration', c));
    END IF;
  END LOOP;
  -- وضعیت حسابداری فقط از راه رویداد
  IF (NEW.state, NEW.last_event_seq, NEW.collected_amount, NEW.deposit_bank_account_id, NEW.endorsee_party_id, NEW.is_long_term)
     IS DISTINCT FROM (OLD.state, OLD.last_event_seq, OLD.collected_amount, OLD.deposit_bank_account_id, OLD.endorsee_party_id, OLD.is_long_term) THEN
    SELECT * INTO e FROM treasury.cheque_event WHERE tenant_id = NEW.tenant_id AND cheque_id = NEW.id AND seq = NEW.last_event_seq;
    IF NEW.last_event_seq <> OLD.last_event_seq + 1 OR NOT FOUND OR e.to_state <> NEW.state
       OR NOT ((e.seq = 1 AND e.from_state IS NULL AND OLD.state = NEW.state) OR (e.seq > 1 AND e.from_state = OLD.state))
       OR e.collected_after <> NEW.collected_amount OR e.deposit_bank_after IS DISTINCT FROM NEW.deposit_bank_account_id
       OR e.endorsee_after IS DISTINCT FROM NEW.endorsee_party_id OR e.long_term_after <> NEW.is_long_term THEN
      PERFORM core.raise_hk('HK_CHQ_STATE_VIA_EVENT', 'cheque state changes only by inserting a cheque_event');
    END IF;
  END IF;
  -- بُعد صیاد: فقط رو به جلو؛ رد فقط پیش از تأیید؛ legacy ثابت
  IF NEW.sayad_state IS DISTINCT FROM OLD.sayad_state THEN
    IF OLD.sayad_state IN ('legacy','rejected')
       OR (NEW.sayad_state = 'rejected' AND OLD.sayad_state NOT IN ('not_inquired','inquired'))
       OR (NEW.sayad_state <> 'rejected' AND (treasury.sayad_rank(NEW.sayad_state) IS NULL
                                              OR treasury.sayad_rank(NEW.sayad_state) < treasury.sayad_rank(OLD.sayad_state))) THEN
      PERFORM core.raise_hk('HK_CHQ_SAYAD_TRANSITION', format('sayad state %s -> %s is not allowed', OLD.sayad_state, NEW.sayad_state));
    END IF;
  END IF;
  IF NEW.legal_status IS DISTINCT FROM OLD.legal_status
     AND array_position(ARRAY['none','certificate_issued','execution_filed','settled'], NEW.legal_status)
       < array_position(ARRAY['none','certificate_issued','execution_filed','settled'], OLD.legal_status) THEN
    PERFORM core.raise_hk('HK_CHQ_LEGAL_TRANSITION', format('legal status %s -> %s is not allowed', OLD.legal_status, NEW.legal_status));
  END IF;
  -- رنگ صیاد فقط از راه استعلام ثبت‌شده و فقط تازه‌تر
  IF (NEW.sayad_color_code, NEW.sayad_inquired_at) IS DISTINCT FROM (OLD.sayad_color_code, OLD.sayad_inquired_at) THEN
    IF NEW.sayad_inquired_at IS NULL OR (OLD.sayad_inquired_at IS NOT NULL AND NEW.sayad_inquired_at <= OLD.sayad_inquired_at)
       OR NOT EXISTS (SELECT 1 FROM treasury.cheque_sayad_inquiry i WHERE i.tenant_id = NEW.tenant_id AND i.cheque_id = NEW.id
                         AND i.inquired_at = NEW.sayad_inquired_at AND i.color_code = NEW.sayad_color_code) THEN
      PERFORM core.raise_hk('HK_CHQ_SAYAD_COLOR', 'sayad colour is set only from a recorded, newer inquiry');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.cheque;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.cheque FOR EACH ROW EXECUTE FUNCTION treasury.cheque_before_write();

-- در commit: هر چک رویداد ایجاد (seq = 1) دارد
CREATE OR REPLACE FUNCTION treasury.cheque_check_created() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT last_event_seq FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.id) = 0 THEN
    PERFORM core.raise_hk('HK_CHQ_NO_CREATION_EVENT', format('cheque %s has no creation event', NEW.id));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check_created ON treasury.cheque;
CREATE CONSTRAINT TRIGGER trg_check_created AFTER INSERT ON treasury.cheque
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.cheque_check_created();

-- برگ دسته‌چک: صدور → issued؛ ابطال ثبت چک → unused
CREATE OR REPLACE FUNCTION treasury.cheque_leaf_sync() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE l treasury.cheque_leaf; b treasury.cheque_book;
BEGIN
  IF NEW.cheque_leaf_id IS NULL THEN RETURN NULL; END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO l FROM treasury.cheque_leaf WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_leaf_id FOR UPDATE;
    SELECT * INTO b FROM treasury.cheque_book WHERE tenant_id = NEW.tenant_id AND id = l.cheque_book_id;
    IF NEW.converted_from_cheque_id IS NOT NULL THEN
      -- برگ ضمانت اجراشده (همان برگ فیزیکی) به چک پرداخت می‌رسد و issued می‌ماند
      IF l.state <> 'issued' OR b.bank_account_id <> NEW.bank_account_id THEN
        PERFORM core.raise_hk('HK_CHQ_LEAF_MISMATCH', 'a converted cheque keeps the issued leaf of its enforced guarantee');
      END IF;
      RETURN NULL;
    END IF;
    IF l.state <> 'unused' OR b.bank_account_id <> NEW.bank_account_id OR b.medium <> NEW.medium OR b.status <> 'active'
       OR (l.sayad_id IS NOT NULL AND NEW.sayad_id IS NOT NULL AND l.sayad_id <> NEW.sayad_id) THEN
      PERFORM core.raise_hk('HK_CHQ_LEAF_MISMATCH', 'issued cheque needs an unused leaf of an active book of the same bank account, medium and sayad id');
    END IF;
    UPDATE treasury.cheque_leaf SET state = 'issued', sayad_id = coalesce(sayad_id, NEW.sayad_id)
     WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_leaf_id;
  ELSIF NEW.state = 'cancelled' AND OLD.state <> 'cancelled' THEN
    UPDATE treasury.cheque_leaf SET state = 'unused' WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_leaf_id AND state = 'issued'
       AND NOT EXISTS (SELECT 1 FROM treasury.cheque x WHERE x.tenant_id = NEW.tenant_id AND x.cheque_leaf_id = NEW.cheque_leaf_id
                         AND x.id <> NEW.id AND x.state <> 'cancelled');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_leaf_sync ON treasury.cheque;
CREATE TRIGGER trg_leaf_sync AFTER INSERT OR UPDATE OF state ON treasury.cheque FOR EACH ROW EXECUTE FUNCTION treasury.cheque_leaf_sync();

-- رویداد چک: اعتبارسنجی گذار و مقادیر «پس از» (قبل از درج)، سپس اعمال روی چک (پس از درج)
CREATE OR REPLACE FUNCTION treasury.cheque_event_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE c treasury.cheque; t treasury.cheque_transition; u treasury.cheque_event; p treasury.cheque_event;
        v_hold boolean; v_last_date date; v_outstanding numeric; j ledger.journal; v_ut treasury.cheque_transition; prv treasury.cheque_event;
BEGIN
  SELECT * INTO c FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id FOR UPDATE;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_CHQ_NOT_FOUND', 'cheque not found'); END IF;
  NEW.company_id := c.company_id;    -- ارجاع‌های منبع وجه، سند و حساب «همان شرکت» با FK سه‌ستونی (RV-TP-07)
  IF NEW.seq <> c.last_event_seq + 1 THEN
    PERFORM core.raise_hk('HK_CHQ_EVENT_SEQ', format('next event seq for cheque %s must be %s, got %s', c.id, c.last_event_seq + 1, NEW.seq));
  END IF;
  SELECT max(event_date) INTO v_last_date FROM treasury.cheque_event WHERE tenant_id = NEW.tenant_id AND cheque_id = NEW.cheque_id;
  IF v_last_date IS NOT NULL AND NEW.event_date < v_last_date THEN
    PERFORM core.raise_hk('HK_CHQ_EVENT_DATE', format('event date %s precedes the previous event date %s', NEW.event_date, v_last_date));
  END IF;
  SELECT is_holding INTO v_hold FROM treasury.cheque_state WHERE direction = c.direction AND purpose = c.purpose AND state = NEW.to_state;
  IF NEW.kind = 'transition' THEN
    SELECT * INTO t FROM treasury.cheque_transition WHERE code = NEW.transition_code;
    IF t.direction <> c.direction OR t.purpose <> c.purpose THEN
      PERFORM core.raise_hk('HK_CHQ_TRANSITION_KIND', format('transition %s is for %s/%s cheques', t.code, t.direction, t.purpose));
    END IF;
    -- ۱) اعتبار گذار نسبت به وضعیت جاری
    IF NEW.seq = 1 THEN
      IF t.from_state IS NOT NULL OR NEW.from_state IS NOT NULL OR NEW.to_state <> t.to_state OR c.state <> t.to_state THEN
        PERFORM core.raise_hk('HK_CHQ_TRANSITION', format('first event must be a creation transition into state %s', c.state));
      END IF;
      IF (t.op = 'import') <> (c.origin IN ('migration','opening')) THEN
        PERFORM core.raise_hk('HK_CHQ_IMPORT_ORIGIN', 'migrated/opening cheques are created by import transitions, others by normal ones');
      END IF;
    ELSIF t.from_state IS NULL OR t.from_state <> c.state OR NEW.from_state IS DISTINCT FROM c.state OR NEW.to_state <> t.to_state THEN
      PERFORM core.raise_hk('HK_CHQ_TRANSITION', format('transition %s is not allowed from state %s', t.code, c.state));
    END IF;
    -- ۲) سند، منبع وجه، طرف و مبلغ
    IF t.requires_journal AND NEW.journal_id IS NULL THEN
      PERFORM core.raise_hk('HK_CHQ_JOURNAL_REQUIRED', format('transition %s must reference its journal', t.code));
    END IF;
    IF NOT t.requires_journal AND NEW.journal_id IS NOT NULL THEN
      PERFORM core.raise_hk('HK_CHQ_JOURNAL_UNEXPECTED', format('transition %s has no journal', t.code));
    END IF;
    IF t.requires_fund AND num_nonnulls(NEW.bank_account_id, NEW.cash_box_id) = 0 THEN
      PERFORM core.raise_hk('HK_CHQ_FUND_REQUIRED', format('transition %s needs a bank account or cash box', t.code));
    END IF;
    IF t.op = 'deposit' AND NEW.bank_account_id IS NULL THEN
      PERFORM core.raise_hk('HK_CHQ_FUND_REQUIRED', 'deposit needs a bank account');
    END IF;
    IF t.requires_counterparty AND NEW.counterparty_party_id IS NULL THEN
      PERFORM core.raise_hk('HK_CHQ_COUNTERPARTY_REQUIRED', format('transition %s needs a counterparty', t.code));
    END IF;
    v_outstanding := c.amount - c.collected_amount;
    IF (t.amount_rule = 'partial' AND (NEW.amount IS NULL OR NEW.amount >= v_outstanding))
       OR (t.amount_rule = 'explicit' AND NEW.amount IS NULL)
       OR (t.amount_rule = 'face' AND NEW.amount IS NOT NULL AND NEW.amount <> c.amount)
       OR (t.amount_rule = 'outstanding' AND NEW.amount IS NOT NULL AND NEW.amount <> v_outstanding)
       OR (t.amount_rule = 'installment' AND (NEW.amount IS NULL OR NEW.amount <= 0 OR NEW.amount >= v_outstanding))
       OR (t.amount_rule = 'none' AND NEW.amount IS NOT NULL) THEN
      PERFORM core.raise_hk('HK_CHQ_AMOUNT', format('amount %s is invalid for rule %s', NEW.amount, t.amount_rule));
    END IF;
    -- ۳) مقادیر «پس از» (ایجاد: همان چک ثبت‌شده؛ بعد: طبق نوع عملیات)
    IF NEW.seq = 1 THEN
      IF NEW.collected_after <> c.collected_amount OR NEW.deposit_bank_after IS DISTINCT FROM c.deposit_bank_account_id
         OR NEW.endorsee_after IS DISTINCT FROM c.endorsee_party_id OR NEW.long_term_after <> c.is_long_term THEN
        PERFORM core.raise_hk('HK_CHQ_AFTER_VALUES', 'creation event must describe the registered cheque');
      END IF;
    ELSE
      IF NEW.long_term_after IS DISTINCT FROM (CASE WHEN t.op = 'reclassify_current' THEN false ELSE c.is_long_term END)
         OR (t.op = 'reclassify_current' AND NOT c.is_long_term) THEN
        PERFORM core.raise_hk('HK_CHQ_AFTER_VALUES', 'only reclassify_current changes the long-term flag (true -> false)');
      END IF;
      IF NEW.collected_after IS DISTINCT FROM (CASE t.op WHEN 'collect' THEN c.amount WHEN 'collect_direct' THEN c.amount
                                                         WHEN 'collect_partial' THEN c.collected_amount + NEW.amount
                                                         WHEN 'settle_partial' THEN c.collected_amount + NEW.amount
                                                         ELSE c.collected_amount END) THEN
        PERFORM core.raise_hk('HK_CHQ_AFTER_VALUES', format('collected amount after %s is inconsistent', t.op));
      END IF;
      IF NEW.deposit_bank_after IS DISTINCT FROM (CASE t.op WHEN 'deposit' THEN NEW.bank_account_id WHEN 'withdraw_deposit' THEN NULL
                                                            ELSE c.deposit_bank_account_id END) THEN
        PERFORM core.raise_hk('HK_CHQ_AFTER_VALUES', format('deposit bank after %s is inconsistent', t.op));
      END IF;
      IF NEW.endorsee_after IS DISTINCT FROM (CASE t.op WHEN 'endorse' THEN NEW.counterparty_party_id ELSE c.endorsee_party_id END) THEN
        PERFORM core.raise_hk('HK_CHQ_AFTER_VALUES', format('endorsee after %s is inconsistent', t.op));
      END IF;
    END IF;
    -- محل نگهداری ارزش چک: فقط در وضعیت‌های «نزد ما» و برابر مانده
    IF v_hold <> (NEW.holding_account_id IS NOT NULL)
       OR (NEW.holding_amount IS NOT NULL AND NEW.holding_amount <> c.amount - NEW.collected_after) THEN
      PERFORM core.raise_hk('HK_CHQ_HOLDING', 'holding account/amount must be set exactly for holding states and equal the outstanding amount');
    END IF;
    -- سند گذار از خود همین چک (یا سند دریافت/پرداخت یا واگذاری گروهی آن) است و اگر ارزش چک به حساب یا بُعد تازه‌ای
    -- رفته باشد، سطر همان حساب نگهداری با همان بُعد و همان مبلغ را در سمت ماهیت آن حساب دارد: بدهکار برای اسناد دریافتنی، در جریان
    -- وصول، برگشتی و بلندمدت (ماهیت debit)، بستانکار برای اسناد پرداختنی جاری و بلندمدت (ماهیت credit؛ RV-TP-24) (RV-IT2-10، INV-CHQ-04)
    IF NEW.journal_id IS NOT NULL THEN
      SELECT * INTO j FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_id;
      SELECT * INTO prv FROM treasury.cheque_event WHERE tenant_id = NEW.tenant_id AND cheque_id = NEW.cheque_id AND seq = NEW.seq - 1;
      IF j.company_id IS DISTINCT FROM c.company_id OR j.source_module IS DISTINCT FROM 'treasury' OR j.status = 'voided'
         OR NOT ((j.source_doc_type = 'treasury.cheque' AND j.source_doc_id = c.id AND j.source_event = lower(t.code) || ':' || NEW.seq)
                 OR (NEW.money_document_id IS NOT NULL AND j.source_doc_id = NEW.money_document_id)
                 OR j.source_doc_type = 'treasury.cheque_batch')
         OR (NEW.holding_account_id IS NOT NULL
             AND (NEW.seq = 1 OR (NEW.holding_account_id, NEW.holding_dim_value_id) IS DISTINCT FROM (prv.holding_account_id, prv.holding_dim_value_id))
             AND NOT EXISTS (SELECT 1 FROM ledger.journal_line l
                               JOIN ledger.account ha ON ha.tenant_id = l.tenant_id AND ha.id = l.account_id
                               LEFT JOIN ledger.dimension_value dv ON dv.tenant_id = l.tenant_id AND dv.id = l.dim1_id
                              WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = j.id AND l.account_id = NEW.holding_account_id
                                AND (CASE WHEN ha.nature = 'credit' THEN l.credit_base ELSE l.debit_base END) = NEW.holding_amount_base
                                AND (NEW.holding_dim_value_id IS NULL
                                     OR coalesce(dv.merged_into_id, dv.id) = (SELECT coalesce(h.merged_into_id, h.id) FROM ledger.dimension_value h
                                                                              WHERE h.tenant_id = NEW.tenant_id AND h.id = NEW.holding_dim_value_id))
                                AND (j.source_doc_id = c.id OR l.source_line_ref IS NULL OR l.source_line_ref = 'chq:' || c.id))) THEN
        PERFORM core.raise_hk('HK_CHQ_JOURNAL_SOURCE',
          format('journal of transition %s must come from treasury for this cheque (or its document/batch) and post the holding account %s on its normal side', t.code, NEW.holding_account_id));
      END IF;
    END IF;
  ELSE
    SELECT * INTO u FROM treasury.cheque_event WHERE tenant_id = NEW.tenant_id AND id = NEW.undoes_event_id;
    SELECT * INTO v_ut FROM treasury.cheque_transition WHERE code = u.transition_code;
    IF NOT FOUND OR u.cheque_id <> NEW.cheque_id OR u.seq = 1 OR u.kind <> 'transition' OR v_ut.op = 'cancel' THEN
      PERFORM core.raise_hk('HK_CHQ_UNDO_TARGET', 'only a later, non-cancel transition of the same cheque can be undone (cancellation is final)');
    END IF;
    -- undo تعویض یا اجرای ضمانت: چک تازه/تبدیل‌شده باید پیش‌تر در همین تراکنش ابطال شده باشد (RV-TP-05)
    IF v_ut.op IN ('replace','enforce') AND EXISTS (
         SELECT 1 FROM treasury.cheque x WHERE x.tenant_id = NEW.tenant_id AND x.state <> 'cancelled'
            AND (x.replaces_cheque_id = c.id OR x.converted_from_cheque_id = c.id)) THEN
      PERFORM core.raise_hk('HK_CHQ_UNDO_DEPENDENT', 'cancel the replacement or converted cheque before undoing the replacement or enforcement');
    END IF;
    IF EXISTS (SELECT 1 FROM treasury.cheque_event x
                WHERE x.tenant_id = NEW.tenant_id AND x.cheque_id = NEW.cheque_id AND x.kind = 'transition' AND x.seq > u.seq
                  AND NOT EXISTS (SELECT 1 FROM treasury.cheque_event y WHERE y.tenant_id = x.tenant_id AND y.undoes_event_id = x.id)) THEN
      PERFORM core.raise_hk('HK_CHQ_UNDO_NOT_LAST', 'only the latest effective transition can be undone');
    END IF;
    SELECT * INTO p FROM treasury.cheque_event x
     WHERE x.tenant_id = NEW.tenant_id AND x.cheque_id = NEW.cheque_id AND x.kind = 'transition' AND x.seq < u.seq
       AND NOT EXISTS (SELECT 1 FROM treasury.cheque_event y WHERE y.tenant_id = x.tenant_id AND y.undoes_event_id = x.id)
     ORDER BY x.seq DESC LIMIT 1;
    IF NEW.from_state IS DISTINCT FROM c.state OR NEW.to_state IS DISTINCT FROM p.to_state
       OR NEW.collected_after <> p.collected_after OR NEW.deposit_bank_after IS DISTINCT FROM p.deposit_bank_after
       OR NEW.endorsee_after IS DISTINCT FROM p.endorsee_after OR NEW.long_term_after <> p.long_term_after
       OR NEW.holding_account_id IS DISTINCT FROM p.holding_account_id OR NEW.holding_dim_value_id IS DISTINCT FROM p.holding_dim_value_id
       OR NEW.holding_amount IS DISTINCT FROM p.holding_amount OR NEW.holding_amount_base IS DISTINCT FROM p.holding_amount_base THEN
      PERFORM core.raise_hk('HK_CHQ_UNDO_VALUES', 'undo must restore exactly the state after the previous effective transition');
    END IF;
    IF (u.journal_id IS NOT NULL) <> (NEW.journal_id IS NOT NULL) OR NEW.journal_id = u.journal_id THEN
      PERFORM core.raise_hk('HK_CHQ_JOURNAL_REQUIRED', 'undo references the reversal journal exactly when the undone event had a journal');
    END IF;
    IF NEW.journal_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM ledger.journal x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.journal_id AND x.company_id = c.company_id
            AND x.source_module = 'treasury' AND (x.source_doc_id = c.id OR x.reversal_of_journal_id = u.journal_id)) THEN
      PERFORM core.raise_hk('HK_CHQ_JOURNAL_SOURCE', 'undo journal must be the treasury reversal for this cheque');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.cheque_event;
CREATE TRIGGER trg_guard BEFORE INSERT ON treasury.cheque_event FOR EACH ROW EXECUTE FUNCTION treasury.cheque_event_guard();

-- در commit (RV-TP-11، RV-X2-01): هر سطر سند گذار چک که روی حساب کنترل اشخاص (subledger_kind='party') نشسته، قلم بازِ همان
-- حساب، شخص، سمت و مبلغ پایه دارد (منبع treasury.cheque/<چک>، source_line_key = '<lower(code)>:<seq>[:n]'): برگشت به دریافتنی شخص
-- (R5، R5B، R4 باقی‌مانده با bounce_target=party_receivable)، هزینهٔ واخواست به حساب شخص (R6*)، تسویه و تعویض برگشتی (R7*، R8*)،
-- برگشت از ثالث که بدهی ما به گیرندهٔ انتقال را زنده می‌کند (R10)، عودت (R11، P4)، برگشت چک ما (P3)، و خرج چک (R9). سند
-- دریافت/پرداخت (R1/P1 درون سند) اقلام خودش را دارد. undo: اقلام گذار undo‌شده باطل‌اند؛ ابطال ثبت: همهٔ اقلام چک باطل‌اند.
CREATE OR REPLACE FUNCTION treasury.cheque_event_open_items_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE j ledger.journal; t treasury.cheque_transition; u treasury.cheque_event; v_bad text;
BEGIN
  IF NEW.kind = 'transition' THEN
    SELECT * INTO t FROM treasury.cheque_transition WHERE code = NEW.transition_code;
    IF t.op = 'cancel' THEN
      IF EXISTS (SELECT 1 FROM treasury.open_item o WHERE o.tenant_id = NEW.tenant_id AND o.source_module = 'treasury'
                   AND o.source_doc_type = 'treasury.cheque' AND o.source_doc_id = NEW.cheque_id AND o.status <> 'cancelled') THEN
        PERFORM core.raise_hk('HK_CHQ_OPEN_ITEM', 'cancelling a cheque registration cancels its open items (reverse their allocations first)');
      END IF;
      RETURN NULL;
    END IF;
    IF NEW.journal_id IS NULL THEN RETURN NULL; END IF;
    SELECT * INTO j FROM ledger.journal WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_id;
    IF j.source_doc_type IS DISTINCT FROM 'treasury.cheque' OR j.source_doc_id IS DISTINCT FROM NEW.cheque_id THEN RETURN NULL; END IF;
    WITH gl AS (
      SELECT l.account_id AS acc, coalesce(dv.merged_into_id, dv.id) AS dim, sum(l.debit_base - l.credit_base) AS b
        FROM ledger.journal_line l
        JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id AND a.subledger_kind = 'party'
        LEFT JOIN ledger.dimension_value dv ON dv.tenant_id = l.tenant_id AND dv.id = l.dim1_id
       WHERE l.tenant_id = NEW.tenant_id AND l.journal_id = NEW.journal_id GROUP BY 1, 2),
    oi AS (
      SELECT o.account_id AS acc, treasury.party_dim(o.tenant_id, o.party_id) AS dim,
             sum(CASE o.direction WHEN 'debit' THEN o.amount_base ELSE -o.amount_base END) AS b
        FROM treasury.open_item o
       WHERE o.tenant_id = NEW.tenant_id AND o.source_module = 'treasury' AND o.source_doc_type = 'treasury.cheque'
         AND o.source_doc_id = NEW.cheque_id AND o.status <> 'cancelled'
         AND (o.source_line_key = lower(t.code) || ':' || NEW.seq OR o.source_line_key LIKE lower(t.code) || ':' || NEW.seq || ':%')
       GROUP BY 1, 2)
    SELECT string_agg(coalesce(gl.acc, oi.acc)::text || '/' || coalesce(gl.b, 0) || '<>' || coalesce(oi.b, 0), ', ') INTO v_bad
      FROM gl FULL JOIN oi ON gl.acc = oi.acc AND gl.dim IS NOT DISTINCT FROM oi.dim
     WHERE coalesce(gl.b, 0) <> coalesce(oi.b, 0);
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_CHQ_OPEN_ITEM', format('cheque %s transition %s: party control lines and open items differ (%s)', NEW.cheque_id, t.code, v_bad));
    END IF;
  ELSE
    SELECT * INTO u FROM treasury.cheque_event WHERE tenant_id = NEW.tenant_id AND id = NEW.undoes_event_id;
    SELECT * INTO t FROM treasury.cheque_transition WHERE code = u.transition_code;
    IF EXISTS (SELECT 1 FROM treasury.open_item o WHERE o.tenant_id = NEW.tenant_id AND o.source_module = 'treasury'
                 AND o.source_doc_type = 'treasury.cheque' AND o.source_doc_id = NEW.cheque_id AND o.status <> 'cancelled'
                 AND (o.source_line_key = lower(t.code) || ':' || u.seq OR o.source_line_key LIKE lower(t.code) || ':' || u.seq || ':%')) THEN
      PERFORM core.raise_hk('HK_CHQ_OPEN_ITEM', format('undo of %s cancels the open items that transition registered', t.code));
    END IF;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_open_items ON treasury.cheque_event;
CREATE CONSTRAINT TRIGGER trg_open_items AFTER INSERT ON treasury.cheque_event
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.cheque_event_open_items_check();

CREATE OR REPLACE FUNCTION treasury.cheque_event_apply() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE treasury.cheque
     SET state = NEW.to_state, last_event_seq = NEW.seq, collected_amount = NEW.collected_after,
         deposit_bank_account_id = NEW.deposit_bank_after, endorsee_party_id = NEW.endorsee_after, is_long_term = NEW.long_term_after
   WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_apply ON treasury.cheque_event;
CREATE TRIGGER trg_apply AFTER INSERT ON treasury.cheque_event FOR EACH ROW EXECUTE FUNCTION treasury.cheque_event_apply();

CREATE OR REPLACE FUNCTION treasury.sayad_inquiry_apply() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE c treasury.cheque;
BEGIN
  SELECT * INTO c FROM treasury.cheque WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id FOR UPDATE;
  IF c.direction <> 'received' THEN
    PERFORM core.raise_hk('HK_CHQ_SAYAD_INQUIRY', 'sayad credit inquiry applies to received cheques only');
  END IF;
  IF c.sayad_inquired_at IS NULL OR NEW.inquired_at > c.sayad_inquired_at THEN
    UPDATE treasury.cheque
       SET sayad_color_code = NEW.color_code, sayad_inquired_at = NEW.inquired_at,
           sayad_state = CASE WHEN sayad_state = 'not_inquired' THEN 'inquired' ELSE sayad_state END
     WHERE tenant_id = NEW.tenant_id AND id = NEW.cheque_id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_apply ON treasury.cheque_sayad_inquiry;
CREATE TRIGGER trg_apply AFTER INSERT ON treasury.cheque_sayad_inquiry FOR EACH ROW EXECUTE FUNCTION treasury.sayad_inquiry_apply();

-- ---------- کارتخوان ----------
CREATE OR REPLACE FUNCTION treasury.card_txn_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_set_status text; st treasury.card_settlement;
  k_frozen CONSTANT text[] := ARRAY['tenant_id','company_id','card_terminal_id','txn_at','business_date','amount','entry_mode',
                                    'source','source_ref','created_at'];
  c text;
BEGIN
  -- اتصال به تسویه فقط به تسویهٔ پیش‌نویس همان پایانه و شرکت، با قفل ردیف تسویه؛ تسویهٔ ثبت‌شده یا ابطال‌شده هرگز تراکنش تازه
  -- نمی‌گیرد (RV-TP-04، INV-CRD-02). ثبت تسویه همان قفل را می‌گیرد و card_settlement_check جمع را در commit می‌سنجد.
  IF NEW.settlement_id IS NOT NULL AND (TG_OP = 'INSERT' OR OLD.settlement_id IS NULL) THEN
    SELECT * INTO st FROM treasury.card_settlement WHERE tenant_id = NEW.tenant_id AND id = NEW.settlement_id FOR UPDATE;
    IF st.status IS DISTINCT FROM 'draft' OR st.card_terminal_id <> NEW.card_terminal_id OR st.company_id <> NEW.company_id
       OR NEW.status <> 'approved' THEN
      PERFORM core.raise_hk('HK_CRD_SETTLEMENT_STATE', 'an approved card transaction joins only a draft settlement of its own terminal');
    END IF;
  END IF;
  IF TG_OP = 'INSERT' THEN RETURN NEW; END IF;
  FOREACH c IN ARRAY k_frozen LOOP
    IF (to_jsonb(OLD) -> c) IS DISTINCT FROM (to_jsonb(NEW) -> c) THEN
      PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', format('card_txn.%s cannot change', c));
    END IF;
  END LOOP;
  IF (OLD.rrn IS NOT NULL AND NEW.rrn IS DISTINCT FROM OLD.rrn) OR (OLD.stan IS NOT NULL AND NEW.stan IS DISTINCT FROM OLD.stan)
     OR (OLD.masked_pan IS NOT NULL AND NEW.masked_pan IS DISTINCT FROM OLD.masked_pan) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'rrn, stan and masked pan are set once');
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (OLD.status = 'approved' AND NEW.status IN ('reversed','void')) THEN
    PERFORM core.raise_hk('HK_CRD_TRANSITION', format('card txn %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF NEW.settlement_id IS DISTINCT FROM OLD.settlement_id THEN
    IF OLD.settlement_id IS NOT NULL THEN
      SELECT status INTO v_set_status FROM treasury.card_settlement WHERE tenant_id = OLD.tenant_id AND id = OLD.settlement_id;
      IF NEW.settlement_id IS NOT NULL OR v_set_status NOT IN ('cancelled','draft') THEN
        PERFORM core.raise_hk('HK_CRD_SETTLED_ONCE', 'a card transaction is settled once; release only through settlement cancellation');
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.card_txn;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.card_txn FOR EACH ROW EXECUTE FUNCTION treasury.card_txn_guard();

CREATE OR REPLACE FUNCTION treasury.card_settlement_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'only draft settlements can be deleted'); END IF;
    UPDATE treasury.card_txn SET settlement_id = NULL, settled_at = NULL WHERE tenant_id = OLD.tenant_id AND settlement_id = OLD.id;
    RETURN OLD;
  END IF;
  IF OLD.status <> 'draft' THEN
    IF NOT (OLD.status = 'posted' AND NEW.status = 'cancelled')
       OR (to_jsonb(NEW) - ARRAY['status','cancel_journal_id','updated_at','row_version','net_amount'])
          IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','cancel_journal_id','updated_at','row_version','net_amount']) THEN
      PERFORM core.raise_hk('HK_TRS_DOC_IMMUTABLE', 'a posted settlement can only be cancelled');
    END IF;
  ELSIF NEW.status = 'cancelled' THEN
    PERFORM core.raise_hk('HK_TRS_DOC_TRANSITION', 'a draft settlement is deleted, not cancelled');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.card_settlement;
CREATE TRIGGER trg_guard BEFORE UPDATE OR DELETE ON treasury.card_settlement FOR EACH ROW EXECUTE FUNCTION treasury.card_settlement_guard();

CREATE OR REPLACE FUNCTION treasury.card_settlement_release() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status = 'cancelled' AND OLD.status <> 'cancelled' THEN
    UPDATE treasury.card_txn SET settlement_id = NULL, settled_at = NULL WHERE tenant_id = NEW.tenant_id AND settlement_id = NEW.id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_release ON treasury.card_settlement;
CREATE TRIGGER trg_release AFTER UPDATE OF status ON treasury.card_settlement FOR EACH ROW EXECUTE FUNCTION treasury.card_settlement_release();

-- در commit: تسویهٔ ثبت‌شده = جمع تراکنش‌های تأییدشدهٔ متصل (همان پایانه)
CREATE OR REPLACE FUNCTION treasury.card_settlement_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE s treasury.card_settlement; v_sum numeric; v_other int;
BEGIN
  SELECT * INTO s FROM treasury.card_settlement WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  IF NOT FOUND OR s.status <> 'posted' THEN RETURN NULL; END IF;
  SELECT coalesce(sum(amount) FILTER (WHERE status = 'approved'), 0), count(*) FILTER (WHERE card_terminal_id <> s.card_terminal_id OR status <> 'approved')
    INTO v_sum, v_other FROM treasury.card_txn WHERE tenant_id = s.tenant_id AND settlement_id = s.id;
  IF v_sum <> s.gross_amount OR v_other > 0 THEN
    PERFORM core.raise_hk('HK_CRD_SETTLEMENT_TOTAL',
      format('settlement %s gross %s <> approved transactions %s of its terminal (foreign/void rows: %s)', s.id, s.gross_amount, v_sum, v_other));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.card_settlement;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT OR UPDATE ON treasury.card_settlement
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.card_settlement_check();

-- ---------- درگاه ----------
CREATE OR REPLACE FUNCTION treasury.gateway_payment_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a treasury.gateway_account; pv treasury.gateway_provider; v_doc_status text;
  k_frozen CONSTANT text[] := ARRAY['tenant_id','company_id','gateway_account_id','provider_code','open_item_id','party_id','order_id',
                                    'amount','api_amount','api_amount_unit','created_by','created_at'];
  c text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO a FROM treasury.gateway_account WHERE tenant_id = NEW.tenant_id AND id = NEW.gateway_account_id;
    SELECT * INTO pv FROM treasury.gateway_provider WHERE code = a.provider_code;
    IF NEW.provider_code <> a.provider_code OR NOT a.is_active OR pv.status = 'blocked' THEN
      PERFORM core.raise_hk('HK_GW_ACCOUNT', 'payment needs an active gateway account of a non-blocked provider (provider_code copied from it)');
    END IF;
    IF NEW.api_amount_unit <> pv.api_amount_unit
       OR NEW.api_amount <> (CASE pv.api_amount_unit WHEN 'IRT' THEN NEW.amount / 10 ELSE NEW.amount END)
       OR (pv.api_amount_unit = 'IRT' AND NEW.amount % 10 <> 0) THEN
      PERFORM core.raise_hk('HK_GW_AMOUNT_UNIT', format('api amount %s %s does not match %s IRR for provider %s',
                                                         NEW.api_amount, NEW.api_amount_unit, NEW.amount, pv.code));
    END IF;
    IF NEW.state <> 'created' THEN PERFORM core.raise_hk('HK_GW_TRANSITION', 'a payment starts in state created'); END IF;
    RETURN NEW;
  END IF;
  FOREACH c IN ARRAY k_frozen LOOP
    IF (to_jsonb(OLD) -> c) IS DISTINCT FROM (to_jsonb(NEW) -> c) THEN
      PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', format('gateway_payment.%s cannot change', c));
    END IF;
  END LOOP;
  IF (OLD.provider_ref IS NOT NULL AND NEW.provider_ref IS DISTINCT FROM OLD.provider_ref)
     OR (OLD.provider_txn_ref IS NOT NULL AND NEW.provider_txn_ref IS DISTINCT FROM OLD.provider_txn_ref)
     OR (OLD.money_document_id IS NOT NULL AND NEW.money_document_id IS DISTINCT FROM OLD.money_document_id
         AND (SELECT status FROM treasury.money_document WHERE tenant_id = OLD.tenant_id AND id = OLD.money_document_id) <> 'cancelled') THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'provider refs are set once; the receipt link changes only after that receipt is cancelled');
  END IF;
  IF NEW.state IS DISTINCT FROM OLD.state AND NOT (
       (OLD.state = 'created'           AND NEW.state IN ('redirected','failed','expired'))
    OR (OLD.state = 'redirected'        AND NEW.state IN ('callback_received','verified','failed','expired'))
    OR (OLD.state = 'callback_received' AND NEW.state IN ('verified','failed','expired','reversed'))
    OR (OLD.state = 'expired'           AND NEW.state = 'verified' AND NEW.late_verification)
    OR (OLD.state = 'verified'          AND NEW.state IN ('refunded','reversed'))) THEN
    PERFORM core.raise_hk('HK_GW_TRANSITION', format('gateway payment %s -> %s is not allowed', OLD.state, NEW.state));
  END IF;
  IF NEW.state = 'reversed' AND OLD.state = 'verified' AND NEW.money_document_id IS NOT NULL THEN
    SELECT status INTO v_doc_status FROM treasury.money_document WHERE tenant_id = NEW.tenant_id AND id = NEW.money_document_id;
    IF v_doc_status <> 'cancelled' THEN
      PERFORM core.raise_hk('HK_GW_REVERSE_WITH_RECEIPT', 'cancel the receipt of a verified payment before marking it reversed');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.gateway_payment;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.gateway_payment FOR EACH ROW EXECUTE FUNCTION treasury.gateway_payment_guard();

-- ---------- صورتحساب و مغایرت ----------
-- شکست‌های پیوستگی ماندهٔ فایل (RV-TP-18): ماندهٔ هر سطر = آخرین ماندهٔ ناتهیِ پیشین (یا ماندهٔ اول دوره) + جمع علامت‌دار سطرهای
-- میانی، پس سلول خالی شکست بعدی را پنهان نمی‌کند. سطر بی‌مانده خودش «no_balance» است، پس فایل بی‌ستون مانده بدون override
-- قطعی نمی‌شود (§۸-۳). kind: balance | opening | closing | no_balance.
DROP FUNCTION IF EXISTS treasury.statement_continuity_breaks(uuid);
CREATE OR REPLACE FUNCTION treasury.statement_continuity_breaks(p_import_id uuid)
RETURNS TABLE (line_no integer, kind text, expected_balance numeric, actual_balance numeric)
LANGUAGE sql STABLE AS $$
  WITH imp AS (SELECT * FROM treasury.statement_import WHERE id = p_import_id),
  l AS (SELECT s.line_no, s.signed_amount, s.balance,
               sum(s.signed_amount) OVER (ORDER BY s.line_no) AS cum,
               max(CASE WHEN s.balance IS NOT NULL THEN s.line_no END)
                 OVER (ORDER BY s.line_no ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_ln,
               row_number() OVER (ORDER BY s.line_no DESC) AS rn_desc
          FROM treasury.statement_line s WHERE s.import_id = p_import_id),
  lastb AS (SELECT l.line_no, l.balance, l.cum FROM l WHERE l.balance IS NOT NULL ORDER BY l.line_no DESC LIMIT 1),
  tot AS (SELECT coalesce(max(l.cum) FILTER (WHERE l.rn_desc = 1), 0) AS cum, max(l.line_no) FILTER (WHERE l.rn_desc = 1) AS last_ln FROM l)
  SELECT k.line_no, 'balance', p.balance + (k.cum - p.cum), k.balance FROM l k JOIN l p ON p.line_no = k.prev_ln
   WHERE k.balance IS NOT NULL AND k.balance <> p.balance + (k.cum - p.cum)
  UNION ALL
  SELECT k.line_no, 'opening', imp.opening_balance + k.cum, k.balance FROM l k, imp
   WHERE k.prev_ln IS NULL AND k.balance IS NOT NULL AND imp.opening_balance IS NOT NULL AND k.balance <> imp.opening_balance + k.cum
  UNION ALL
  SELECT tot.last_ln, 'closing', imp.closing_balance,
         coalesce((SELECT b.balance + (tot.cum - b.cum) FROM lastb b), imp.opening_balance + tot.cum)
    FROM tot, imp
   WHERE imp.closing_balance IS NOT NULL AND tot.last_ln IS NOT NULL
     AND imp.closing_balance IS DISTINCT FROM coalesce((SELECT b.balance + (tot.cum - b.cum) FROM lastb b), imp.opening_balance + tot.cum)
  UNION ALL
  SELECT k.line_no, 'no_balance', NULL, NULL FROM l k WHERE k.balance IS NULL
  ORDER BY 1, 2
$$;

CREATE OR REPLACE FUNCTION treasury.statement_import_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.company_id, NEW.bank_account_id, NEW.attachment_id, NEW.file_sha256, NEW.amount_unit)
     IS DISTINCT FROM (OLD.company_id, OLD.bank_account_id, OLD.attachment_id, OLD.file_sha256, OLD.amount_unit) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'statement import file, account and unit are immutable');
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'uploaded'  AND NEW.status IN ('parsed','rejected'))
    OR (OLD.status = 'parsed'    AND NEW.status IN ('validated','rejected'))
    OR (OLD.status = 'validated' AND NEW.status IN ('committed','parsed','rejected'))
    OR (OLD.status = 'committed' AND NEW.status = 'rejected')) THEN
    PERFORM core.raise_hk('HK_BNK_IMPORT_TRANSITION', format('statement import %s -> %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF OLD.status = 'committed' AND NEW.status = 'rejected' AND EXISTS (
       SELECT 1 FROM treasury.recon_match_item i JOIN treasury.statement_line s ON s.tenant_id = i.tenant_id AND s.id = i.statement_line_id
        WHERE s.import_id = OLD.id AND i.is_active) THEN
    PERFORM core.raise_hk('HK_BNK_IMPORT_MATCHED', 'undo the matches of this import before rejecting it');
  END IF;
  IF NEW.status = 'committed' AND OLD.status <> 'committed' THEN
    NEW.continuity_ok := NOT EXISTS (SELECT 1 FROM treasury.statement_continuity_breaks(NEW.id));
    IF NOT NEW.continuity_ok AND char_length(btrim(coalesce(NEW.continuity_override_reason, ''))) < 5 THEN
      PERFORM core.raise_hk('HK_BNK_CONTINUITY', 'running balance breaks; fix the file or record an override reason');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.statement_import;
CREATE TRIGGER trg_guard BEFORE UPDATE ON treasury.statement_import FOR EACH ROW EXECUTE FUNCTION treasury.statement_import_guard();

CREATE OR REPLACE FUNCTION treasury.statement_import_after() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status = 'rejected' AND OLD.status <> 'rejected' THEN
    UPDATE treasury.statement_line SET is_superseded = true WHERE tenant_id = NEW.tenant_id AND import_id = NEW.id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_after ON treasury.statement_import;
CREATE TRIGGER trg_after AFTER UPDATE OF status ON treasury.statement_import FOR EACH ROW EXECUTE FUNCTION treasury.statement_import_after();
DROP TRIGGER IF EXISTS trg_no_delete ON treasury.statement_import;
CREATE TRIGGER trg_no_delete BEFORE DELETE ON treasury.statement_import FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

CREATE OR REPLACE FUNCTION treasury.statement_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE i treasury.statement_import; r record; v_active boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  SELECT * INTO i FROM treasury.statement_import WHERE tenant_id = r.tenant_id AND id = r.import_id;
  IF TG_OP = 'INSERT' THEN
    IF i.status NOT IN ('uploaded','parsed','validated') OR NEW.bank_account_id <> i.bank_account_id OR NEW.is_superseded
       OR NEW.match_status <> 'unmatched' THEN
      PERFORM core.raise_hk('HK_BNK_LINE_STATE', 'lines are added unmatched to a non-committed import of the same bank account');
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF i.status IN ('committed','rejected') THEN
      PERFORM core.raise_hk('HK_BNK_LINE_STATE', 'lines of a committed or rejected import cannot be deleted');
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.import_id <> OLD.import_id OR NEW.bank_account_id <> OLD.bank_account_id OR (OLD.is_superseded AND NOT NEW.is_superseded) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'statement line import/account are fixed and supersession is one-way');
  END IF;
  IF i.status IN ('committed','rejected')
     AND (to_jsonb(NEW) - ARRAY['match_status','ignored_reason','txn_class','suggested_party_id','is_superseded','updated_at',
                                'description_norm','signed_amount'])
         IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['match_status','ignored_reason','txn_class','suggested_party_id','is_superseded','updated_at',
                                'description_norm','signed_amount']) THEN
    PERFORM core.raise_hk('HK_BNK_LINE_STATE', 'data of a committed statement line is immutable');
  END IF;
  v_active := EXISTS (SELECT 1 FROM treasury.recon_match_item m WHERE m.tenant_id = NEW.tenant_id AND m.statement_line_id = NEW.id AND m.is_active);
  IF (NEW.match_status = 'matched') <> v_active THEN
    PERFORM core.raise_hk('HK_BNK_MATCH_STATUS', 'match_status is matched exactly when the line is in an active match');
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.statement_line;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON treasury.statement_line FOR EACH ROW EXECUTE FUNCTION treasury.statement_line_guard();

CREATE OR REPLACE FUNCTION treasury.recon_rule_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    PERFORM '' ~ NEW.pattern;
  EXCEPTION WHEN invalid_regular_expression THEN
    PERFORM core.raise_hk('HK_BNK_RULE_PATTERN', format('invalid regular expression: %s', NEW.pattern));
  END;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.recon_rule;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.recon_rule FOR EACH ROW EXECUTE FUNCTION treasury.recon_rule_guard();

-- قلم تطبیق: سطر صورتحساب کامل (مبلغ علامت‌دار) از ورود قطعی؛ سطر دفتری روی حساب دارایی غیرزیردفتری با بُعد مؤثر همین حساب بانکی
CREATE OR REPLACE FUNCTION treasury.recon_item_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE m treasury.recon_match; s treasury.statement_line; v_imp_status text; ba treasury.bank_account;
        jl record; v_ok boolean; v_final date;
BEGIN
  SELECT * INTO m FROM treasury.recon_match WHERE tenant_id = NEW.tenant_id AND id = NEW.match_id;
  IF TG_OP = 'UPDATE' THEN
    IF (to_jsonb(NEW) - 'is_active') IS DISTINCT FROM (to_jsonb(OLD) - 'is_active') OR NOT (OLD.is_active AND NOT NEW.is_active)
       OR m.status <> 'undone' THEN
      PERFORM core.raise_hk('HK_BNK_MATCH_IMMUTABLE', 'match items are deactivated only by undoing their match');
    END IF;
    RETURN NEW;
  END IF;
  IF m.status <> 'active' OR NOT NEW.is_active THEN
    PERFORM core.raise_hk('HK_BNK_MATCH_STATE', 'items are added active to an active match');
  END IF;
  SELECT * INTO ba FROM treasury.bank_account WHERE tenant_id = NEW.tenant_id AND id = m.bank_account_id;
  -- صورت مغایرت نهایی تطبیق‌های تا تاریخش را قفل می‌کند: تطبیق تازه برای سطر صورتحساب یا سطر دفتری تا as_of ممنوع (RV-TP-13، INV-BNK-07)
  SELECT max(as_of) INTO v_final FROM treasury.bank_reconciliation
   WHERE tenant_id = NEW.tenant_id AND bank_account_id = m.bank_account_id AND status = 'finalized';
  IF v_final IS NOT NULL AND (
       (NEW.side = 'statement' AND (SELECT txn_date FROM treasury.statement_line WHERE tenant_id = NEW.tenant_id AND id = NEW.statement_line_id) <= v_final)
    OR (NEW.side = 'book' AND (SELECT journal_date FROM ledger.journal_line WHERE tenant_id = NEW.tenant_id AND id = NEW.journal_line_id) <= v_final)) THEN
    PERFORM core.raise_hk('HK_BNK_RECON_FINALIZED', format('item dated on or before the finalized reconciliation of %s cannot be matched', v_final));
  END IF;
  IF NEW.side = 'statement' THEN
    SELECT * INTO s FROM treasury.statement_line WHERE tenant_id = NEW.tenant_id AND id = NEW.statement_line_id;
    SELECT status INTO v_imp_status FROM treasury.statement_import WHERE tenant_id = s.tenant_id AND id = s.import_id;
    IF s.bank_account_id <> m.bank_account_id OR s.is_superseded OR v_imp_status <> 'committed' OR s.match_status = 'ignored'
       OR NEW.amount <> s.signed_amount THEN
      PERFORM core.raise_hk('HK_BNK_MATCH_LINE', 'statement item must be a whole committed, non-ignored line of the match bank account');
    END IF;
  ELSE
    SELECT l.company_id, l.currency, l.debit_txn, l.credit_txn, l.debit_base, l.credit_base, l.dim1_id,
           j.status AS journal_status, a.account_type, a.subledger_kind,
           coalesce(dv.merged_into_id, dv.id) AS eff_dim
      INTO jl
      FROM ledger.journal_line l
      JOIN ledger.journal j ON j.tenant_id = l.tenant_id AND j.id = l.journal_id
      JOIN ledger.account a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
      LEFT JOIN ledger.dimension_value dv ON dv.tenant_id = l.tenant_id AND dv.id = l.dim1_id
     WHERE l.tenant_id = NEW.tenant_id AND l.id = NEW.journal_line_id;
    v_ok := jl.company_id = m.company_id AND jl.journal_status <> 'voided' AND jl.account_type = 'asset'
            AND jl.subledger_kind IS NULL AND ba.dimension_value_id IS NOT NULL
            AND jl.eff_dim = (SELECT coalesce(d2.merged_into_id, d2.id) FROM ledger.dimension_value d2
                               WHERE d2.tenant_id = NEW.tenant_id AND d2.id = ba.dimension_value_id)
            AND jl.currency = ba.currency AND NEW.amount = jl.debit_txn - jl.credit_txn;
    IF v_ok IS NOT TRUE THEN
      PERFORM core.raise_hk('HK_BNK_MATCH_BOOK', 'book item must be a non-voided GL line on this bank account (asset, its dimension, its currency, full amount)');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.recon_match_item;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON treasury.recon_match_item FOR EACH ROW EXECUTE FUNCTION treasury.recon_item_guard();

CREATE OR REPLACE FUNCTION treasury.recon_item_after() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.statement_line_id IS NOT NULL THEN
    UPDATE treasury.statement_line SET match_status = CASE WHEN NEW.is_active THEN 'matched' ELSE 'unmatched' END
     WHERE tenant_id = NEW.tenant_id AND id = NEW.statement_line_id;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_after ON treasury.recon_match_item;
CREATE TRIGGER trg_after AFTER INSERT OR UPDATE OF is_active ON treasury.recon_match_item FOR EACH ROW EXECUTE FUNCTION treasury.recon_item_after();

CREATE OR REPLACE FUNCTION treasury.recon_match_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_final date;
BEGIN
  IF NOT (OLD.status = 'active' AND NEW.status = 'undone')
     OR (to_jsonb(NEW) - ARRAY['status','undone_by','undone_at','undo_reason'])
        IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['status','undone_by','undone_at','undo_reason']) THEN
    PERFORM core.raise_hk('HK_BNK_MATCH_IMMUTABLE', 'a match can only be undone');
  END IF;
  SELECT max(as_of) INTO v_final FROM treasury.bank_reconciliation
   WHERE tenant_id = OLD.tenant_id AND bank_account_id = OLD.bank_account_id AND status = 'finalized';
  IF v_final IS NOT NULL AND EXISTS (
       SELECT 1 FROM treasury.recon_match_item i JOIN treasury.statement_line s ON s.tenant_id = i.tenant_id AND s.id = i.statement_line_id
        WHERE i.tenant_id = OLD.tenant_id AND i.match_id = OLD.id AND s.txn_date <= v_final) THEN
    PERFORM core.raise_hk('HK_BNK_RECON_FINALIZED', format('match covers lines on or before the finalized reconciliation of %s', v_final));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.recon_match;
CREATE TRIGGER trg_guard BEFORE UPDATE ON treasury.recon_match FOR EACH ROW EXECUTE FUNCTION treasury.recon_match_guard();

CREATE OR REPLACE FUNCTION treasury.recon_match_after() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status = 'undone' AND OLD.status = 'active' THEN
    UPDATE treasury.recon_match_item SET is_active = false WHERE tenant_id = NEW.tenant_id AND match_id = NEW.id AND is_active;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_after ON treasury.recon_match;
CREATE TRIGGER trg_after AFTER UPDATE OF status ON treasury.recon_match FOR EACH ROW EXECUTE FUNCTION treasury.recon_match_after();

-- در commit: هر گروه تطبیق فعال دو طرف دارد و جمع علامت‌دار دو طرف برابر است
CREATE OR REPLACE FUNCTION treasury.recon_match_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_match uuid; v_status text; v_s numeric; v_b numeric; v_ns int; v_nb int;
BEGIN
  v_match := CASE TG_TABLE_NAME WHEN 'recon_match' THEN NEW.id ELSE (to_jsonb(NEW) ->> 'match_id')::uuid END;
  SELECT status INTO v_status FROM treasury.recon_match WHERE tenant_id = NEW.tenant_id AND id = v_match;
  IF v_status <> 'active' THEN RETURN NULL; END IF;
  SELECT coalesce(sum(amount) FILTER (WHERE side = 'statement'), 0), coalesce(sum(amount) FILTER (WHERE side = 'book'), 0),
         count(*) FILTER (WHERE side = 'statement'), count(*) FILTER (WHERE side = 'book')
    INTO v_s, v_b, v_ns, v_nb
    FROM treasury.recon_match_item WHERE tenant_id = NEW.tenant_id AND match_id = v_match AND is_active;
  IF v_ns = 0 OR v_nb = 0 OR v_s <> v_b THEN
    PERFORM core.raise_hk('HK_BNK_MATCH_UNBALANCED', format('match %s: statement %s (%s lines) <> book %s (%s lines)', v_match, v_s, v_ns, v_b, v_nb));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON treasury.recon_match;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT ON treasury.recon_match
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.recon_match_check();
DROP TRIGGER IF EXISTS trg_check ON treasury.recon_match_item;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT ON treasury.recon_match_item
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION treasury.recon_match_check();

CREATE OR REPLACE FUNCTION treasury.bank_reconciliation_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status = 'finalized' THEN
    PERFORM core.raise_hk('HK_BNK_RECON_FINALIZED', 'a finalized bank reconciliation is immutable');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON treasury.bank_reconciliation;
CREATE TRIGGER trg_guard BEFORE UPDATE ON treasury.bank_reconciliation FOR EACH ROW EXECUTE FUNCTION treasury.bank_reconciliation_guard();

-- =====================================================================
-- ۱۲. ویوها و توابع منتشرشدهٔ treasury
-- =====================================================================
CREATE OR REPLACE VIEW treasury.v_open_item WITH (security_invoker = true) AS
  SELECT o.tenant_id, o.id, o.company_id, o.party_id, treasury.canonical_party(o.tenant_id, o.party_id) AS canonical_party_id,
         o.party_role, o.account_class, o.direction, o.source_module, o.source_doc_type, o.source_doc_id, o.source_doc_no,
         o.doc_date, o.due_date, o.currency, o.amount, o.allocated_amount, o.amount - o.allocated_amount AS outstanding, o.status
    FROM treasury.open_item o;

-- سررسید چک‌ها (دریافتی و پرداختی) برای گزارش، پیش‌بینی جریان نقد و یادآور
CREATE OR REPLACE VIEW treasury.v_cheque_due WITH (security_invoker = true) AS
  SELECT c.tenant_id, c.id AS cheque_id, c.company_id, c.direction, c.purpose, c.state, c.due_date, c.amount,
         c.amount - c.collected_amount AS outstanding, c.currency, c.sayad_id, c.serial_no,
         coalesce(c.received_from_party_id, c.payee_party_id) AS party_id, c.bank_account_id, c.deposit_bank_account_id,
         c.sayad_state, c.sayad_color_code
    FROM treasury.cheque c
    JOIN treasury.cheque_state s ON s.direction = c.direction AND s.purpose = c.purpose AND s.state = c.state
   WHERE s.is_holding;

-- مصرف اعتبار شخص از چک‌ها (ChequeQuery.party_exposure → ChequeExposure؛ RV-TP-22)، به شخص مؤثر:
--   uncleared_amount   : چک نزد ما یا در جریان وصول (هنوز بدهی شخص را صاف نکرده؛ فقط وقتی credit_includes_uncleared_cheques)
--   bounced_outside_ar : ماندهٔ برگشتی که بیرون از دریافتنی تجاری نشسته (حساب نگهداری subledger_kind ≠ party: چک برگشتی، برگشت از ثالث).
--                        همیشه جزء exposure است؛ برگشتی که در AR است (bounce_target=party_receivable) همین‌جا شمرده نمی‌شود چون در AR هست.
--   endorsed_contingent: چک خرج‌شده که ممکن است از ثالث برگردد (R10)؛ فقط نمایش و هشدار، جزء exposure نیست
DROP VIEW IF EXISTS treasury.v_party_cheque_exposure;
CREATE VIEW treasury.v_party_cheque_exposure WITH (security_invoker = true) AS
  SELECT c.tenant_id, c.company_id, treasury.canonical_party(c.tenant_id, c.received_from_party_id) AS party_id, c.currency,
         coalesce(sum(c.amount - c.collected_amount) FILTER (WHERE c.state IN ('in_hand','deposited')), 0) AS uncleared_amount,
         coalesce(sum(c.amount - c.collected_amount) FILTER (WHERE c.state IN ('bounced','partially_collected','returned_by_third_party')
                                                            AND a.subledger_kind IS DISTINCT FROM 'party'), 0) AS bounced_outside_ar,
         coalesce(sum(c.amount) FILTER (WHERE c.state = 'endorsed'), 0) AS endorsed_contingent,
         count(*) FILTER (WHERE c.state IN ('bounced','partially_collected','returned_by_third_party')) AS bounced_count
    FROM treasury.cheque c
    LEFT JOIN LATERAL (SELECT e.holding_account_id FROM treasury.cheque_event e
                        WHERE e.tenant_id = c.tenant_id AND e.cheque_id = c.id ORDER BY e.seq DESC LIMIT 1) le ON true
    LEFT JOIN ledger.account a ON a.tenant_id = c.tenant_id AND a.id = le.holding_account_id
   WHERE c.direction = 'received' AND c.purpose = 'payment' AND c.received_from_party_id IS NOT NULL
   GROUP BY 1, 2, 3, 4;

-- گزارش سنی حساب واسط کارتخوان (تراکنش تأییدشدهٔ تسویه‌نشده)
CREATE OR REPLACE VIEW treasury.v_card_clearing_aging WITH (security_invoker = true) AS
  SELECT t.tenant_id, t.company_id, t.card_terminal_id, t.business_date, count(*) AS txn_count, sum(t.amount) AS amount
    FROM treasury.card_txn t
   WHERE t.status = 'approved' AND t.settlement_id IS NULL
   GROUP BY 1, 2, 3, 4;

-- زیردفتر چک برای ledger.check_control_accounts: وضعیت هر چک در تاریخ = آخرین رویداد تا آن تاریخ (تاریخ رویدادها یکنواخت است).
-- مانده با علامت GL (بدهکار − بستانکار): مبلغ نگهداری در حساب با ماهیت credit (اسناد پرداختنی ۳۱۰۲ و بلندمدت ۴۱۰۳) منفی است (RV-TP-24)
CREATE OR REPLACE FUNCTION treasury.cheque_holdings(p_kind text, p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$
  WITH last_ev AS (
    SELECT DISTINCT ON (e.cheque_id) e.cheque_id, e.holding_account_id, e.holding_dim_value_id, e.holding_amount,
           e.holding_amount_base, c.currency
      FROM treasury.cheque_event e
      JOIN treasury.cheque c ON c.tenant_id = e.tenant_id AND c.id = e.cheque_id
     WHERE c.company_id = p_company_id AND e.event_date <= p_as_of
       AND ((p_kind = 'cheque_receivable'  AND c.direction = 'received' AND c.purpose = 'payment')
         OR (p_kind = 'cheque_payable'     AND c.direction = 'issued'   AND c.purpose = 'payment')
         OR (p_kind = 'guarantee_received' AND c.direction = 'received' AND c.purpose = 'guarantee')
         OR (p_kind = 'guarantee_given'    AND c.direction = 'issued'   AND c.purpose = 'guarantee'))
     ORDER BY e.cheque_id, e.seq DESC)
  SELECT l.holding_account_id, coalesce(dv.merged_into_id, dv.id), l.currency,
         sum(CASE WHEN a.nature = 'credit' THEN -1 ELSE 1 END * l.holding_amount_base),
         sum(CASE WHEN a.nature = 'credit' THEN -1 ELSE 1 END * l.holding_amount)
    FROM last_ev l
    JOIN ledger.account a ON a.id = l.holding_account_id AND a.subledger_kind = p_kind
    LEFT JOIN ledger.dimension_value dv ON dv.id = l.holding_dim_value_id
   WHERE l.holding_account_id IS NOT NULL
   GROUP BY 1, 2, 3
$$;
CREATE OR REPLACE FUNCTION treasury.subledger_cheque_receivable(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$ SELECT * FROM treasury.cheque_holdings('cheque_receivable', p_company_id, p_as_of) $$;
CREATE OR REPLACE FUNCTION treasury.subledger_cheque_payable(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$ SELECT * FROM treasury.cheque_holdings('cheque_payable', p_company_id, p_as_of) $$;
CREATE OR REPLACE FUNCTION treasury.subledger_guarantee_received(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$ SELECT * FROM treasury.cheque_holdings('guarantee_received', p_company_id, p_as_of) $$;
CREATE OR REPLACE FUNCTION treasury.subledger_guarantee_given(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$ SELECT * FROM treasury.cheque_holdings('guarantee_given', p_company_id, p_as_of) $$;

-- زیردفتر اشخاص (دریافتنی و پرداختنی تجاری؛ subledger_kind='party'؛ RV-IT2-04): ماندهٔ اقلام باز در تاریخ، به ازای حساب کنترل،
-- بُعد شخص مؤثر و ارز. قلم تا doc_date و تا تاریخ ابطال؛ تخصیص تا allocation_date و تا تاریخ برگشت. مانده = مبلغ − تخصیص‌ها
-- (پایه: amount_base − پایهٔ مصرف‌شدهٔ تخصیص‌ها)؛ بدهکار مثبت، بستانکار منفی. تخصیص عادی دو قلم یک حساب اثر خالص ندارد،
-- و تهاتر، طبقه‌بندی و تفاوت تسعیر سند خودشان را دارند؛ پس این تابع = GL حساب کنترل به تفکیک شخص.
CREATE OR REPLACE FUNCTION treasury.subledger_party(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$
  WITH items AS (
    SELECT o.* FROM treasury.open_item o JOIN ledger.account a ON a.tenant_id = o.tenant_id AND a.id = o.account_id
     WHERE o.company_id = p_company_id AND a.subledger_kind = 'party' AND o.doc_date <= p_as_of
       AND (o.status <> 'cancelled' OR o.cancel_date > p_as_of)),
  alloc AS (
    SELECT x.debit_item_id AS item_id, x.amount, x.debit_base AS base FROM treasury.allocation x
     WHERE x.company_id = p_company_id AND x.allocation_date <= p_as_of AND (x.status = 'active' OR x.reverse_date > p_as_of)
    UNION ALL
    SELECT x.credit_item_id, x.amount, x.credit_base FROM treasury.allocation x
     WHERE x.company_id = p_company_id AND x.allocation_date <= p_as_of AND (x.status = 'active' OR x.reverse_date > p_as_of))
  SELECT i.account_id, treasury.party_dim(i.tenant_id, i.party_id), i.currency,
         sum(CASE i.direction WHEN 'debit' THEN 1 ELSE -1 END * (i.amount_base - coalesce(a.base, 0))),
         sum(CASE i.direction WHEN 'debit' THEN 1 ELSE -1 END * (i.amount - coalesce(a.amt, 0)))
    FROM items i
    LEFT JOIN (SELECT item_id, sum(amount) AS amt, sum(base) AS base FROM alloc GROUP BY item_id) a ON a.item_id = i.id
   GROUP BY 1, 2, 3
$$;

-- ---------- جریان‌های ثبت و آمادگی نگاشت (تصمیم مالک D3-7؛ ledger D-L30) ----------
-- هر عملیات treasury و pos پیش از شروع (نه هنگام ثبت) کلیدهای ثبت خودش را با ledger.mapping_gaps می‌سنجد. با سرفصل پیش‌فرض
-- ir.general همهٔ جریان‌ها بی‌تنظیم آماده‌اند (آزمون T39)؛ اگر حسابدار نگاشتی را برداشته یا ماژول را بی‌نگاشت فعال کرده باشد، عملیات
-- با «کار راه‌اندازی» (problem و detail همان mapping_gaps) پیشاپیش متوقف می‌شود. فهرست کد است (R-REF، بی جدول)؛ کلید طرف شخص
-- بر اساس نقش (customer/supplier/employee) و کلید هدف برگشت چک (bounce_target) همه در فهرست جریان آمده‌اند.
CREATE OR REPLACE FUNCTION treasury.posting_flows() RETURNS TABLE (flow text, posting_keys text[])
LANGUAGE sql IMMUTABLE AS $$
  VALUES
    ('treasury.receipt',         ARRAY['treasury.cash','treasury.bank','treasury.card_clearing','treasury.cheque_receivable',
                                       'sales.receivable','purchase.payable','payroll.salary_payable','sales.customer_advance']),
    ('treasury.payment',         ARRAY['treasury.cash','treasury.bank','treasury.cheque_payable','purchase.payable','sales.receivable',
                                       'payroll.salary_payable','purchase.supplier_advance']),
    ('treasury.transfer',        ARRAY['treasury.cash','treasury.bank','treasury.petty_cash','treasury.cash_in_transit']),
    ('treasury.cash_count',      ARRAY['treasury.cash','treasury.cash_over_short']),
    ('treasury.petty_cash',      ARRAY['treasury.petty_cash','tax.vat_receivable']),
    ('treasury.cheque_received', ARRAY['treasury.cheque_receivable','treasury.cheque_receivable_lt','treasury.cheque_in_collection',
                                       'treasury.cheque_bounced','treasury.cheque_protest_cost','treasury.bank','treasury.cash',
                                       'sales.receivable']),
    ('treasury.cheque_issued',   ARRAY['treasury.cheque_payable','treasury.cheque_payable_lt','treasury.bank','purchase.payable']),
    ('treasury.guarantee',       ARRAY['treasury.guarantee_received','treasury.guarantee_received_contra','treasury.guarantee_given',
                                       'treasury.guarantee_given_contra']),
    ('treasury.card_settlement', ARRAY['treasury.card_clearing','treasury.bank','treasury.bank_fee']),
    ('treasury.gateway',         ARRAY['treasury.gateway_clearing','treasury.bank','treasury.bank_fee','sales.receivable']),
    ('treasury.bank_statement',  ARRAY['treasury.bank','treasury.bank_fee','treasury.bank_interest_income','treasury.unidentified_receipt']),
    ('treasury.allocation',      ARRAY['ledger.fx.realized_gain','ledger.fx.realized_loss','sales.receivable','purchase.payable',
                                       'sales.customer_advance','purchase.supplier_advance']),
    ('treasury.write_off',       ARRAY['treasury.bad_debt_expense','sales.receivable']),
    ('treasury.fx_revaluation',  ARRAY['ledger.fx.unrealized_gain','ledger.fx.unrealized_loss']),
    ('pos.ticket',               ARRAY['treasury.cash','treasury.card_clearing','treasury.bank','sales.receivable','pos.tips_payable',
                                       'treasury.cash_over_short']),
    ('pos.shift_close',          ARRAY['treasury.cash','treasury.cash_over_short'])
$$;

-- کار راه‌اندازی جریان‌ها (p_flows = NULL: همه): هر کلیدی که شرکت از p_on به بعد نگاشت پیش‌فرض قابل‌ثبت ندارد، و جریان ناشناخته
CREATE OR REPLACE FUNCTION treasury.flow_setup_tasks(p_company_id uuid, p_flows text[] DEFAULT NULL, p_on date DEFAULT current_date)
RETURNS TABLE (flow text, posting_key text, problem text, detail text)
LANGUAGE sql STABLE AS $$
  SELECT f.flow, g.posting_key, g.problem, g.detail
    FROM treasury.posting_flows() f
    CROSS JOIN LATERAL ledger.mapping_gaps(p_company_id, p_on, f.posting_keys) g
   WHERE p_flows IS NULL OR f.flow = ANY (p_flows)
  UNION ALL
  SELECT u.flow, NULL, 'unknown_flow', NULL FROM unnest(p_flows) AS u(flow)
   WHERE NOT EXISTS (SELECT 1 FROM treasury.posting_flows() f WHERE f.flow = u.flow)
  ORDER BY 1, 2, 3
$$;

-- =====================================================================
-- ۱۳. صندوق فروشگاهی (pos) — کاتالوگ نوع فرمان
-- =====================================================================
CREATE TABLE IF NOT EXISTS pos.command_type (
  type             text NOT NULL CHECK (type ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,2}$'),
  schema_version   smallint NOT NULL CHECK (schema_version >= 1),
  money_moving     boolean NOT NULL,
  requires_shift   boolean NOT NULL,
  allowed_offline  boolean NOT NULL,
  edge_only        boolean NOT NULL DEFAULT false,
  description      text NOT NULL,
  introduced_in    text NOT NULL,
  deprecated_at    timestamptz,
  PRIMARY KEY (type, schema_version)
);
INSERT INTO pos.command_type (type, schema_version, money_moving, requires_shift, allowed_offline, edge_only, description, introduced_in) VALUES
  ('business_day.opened',     1, false, false, true,  false, 'open business day of the branch (idempotent per branch+date)', '1.0'),
  ('business_day.closed',     1, false, false, true,  false, 'close business day', '1.0'),
  ('shift.opened',            1, true,  false, true,  false, 'open shift with opening float and cash count', '1.0'),
  ('shift.closed',            1, true,  true,  true,  false, 'close shift with counted cash, card terminal totals', '1.0'),
  ('cash.moved',              1, true,  true,  true,  false, 'pay-in, pay-out, drop or pickup of drawer cash', '1.0'),
  ('sale.completed',          1, true,  true,  true,  false, 'completed sale ticket with lines and payments', '1.0'),
  ('return.completed',        1, true,  true,  true,  false, 'return ticket referencing original lines', '1.0'),
  ('order.upserted',          1, false, false, true,  false, 'open order (table/hold) full state with version', '1.0'),
  ('order.voided',            1, false, false, true,  false, 'void open order (reason; kitchen-sent lines become waste)', '1.0'),
  ('kitchen.sent',            1, false, false, true,  false, 'lines/course fired to preparation stations', '1.0'),
  ('card.payment_started',    1, false, true,  true,  false, 'card payment intent before calling PSP (for unknown-result recovery)', '1.0'),
  ('card.payment_resolved',   1, false, true,  true,  false, 'resolution of an unknown card result via lastTransaction or manual match', '1.0'),
  ('customer.created',        1, false, false, true,  false, 'customer created offline with client UUID', '1.0'),
  ('offline.session_started', 1, false, false, true,  false, 'device went offline (limits start)', '1.0'),
  ('offline.session_ended',   1, false, false, true,  false, 'device back online with offline totals', '1.0'),
  ('receipt.number_voided',   1, false, false, true,  false, 'device receipt number voided (printer jam, crash)', '1.0'),
  ('tax.serial_voided',       1, false, false, true,  false, 'offline tax serial burned without invoice', '1.0'),
  ('device.clock_report',     1, false, false, true,  false, 'device clock vs NTP/server report', '1.0'),
  ('table.transferred',       1, false, false, true,  true,  'move/merge table orders (edge or online)', '1.0')
ON CONFLICT DO NOTHING;

-- =====================================================================
-- ۱۴. pos — پایانه، لبه، روز کاری، شیفت، نقد
-- =====================================================================
-- سرور لبهٔ فروشگاه (v2؛ اسکیمای v1). کلید عمومی خودش را دارد و پاکت دستهٔ پایانه‌ها را امضا می‌کند.
CREATE TABLE IF NOT EXISTS pos.edge_node (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  branch_id             uuid NOT NULL,
  name                  text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 100),
  key_alg               text NOT NULL DEFAULT 'ed25519' CHECK (key_alg IN ('ed25519','ecdsa_p256')),
  public_key            bytea UNIQUE,
  status                text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','active','revoked')),
  enrollment_code_hash  bytea CHECK (enrollment_code_hash IS NULL OR octet_length(enrollment_code_hash) = 32),
  last_seen_at          timestamptz,
  app_version           text,
  revoked_at            timestamptz,
  revoke_reason         text,
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT edge_key CHECK (public_key IS NULL OR (key_alg = 'ed25519' AND octet_length(public_key) = 32)
                             OR (key_alg = 'ecdsa_p256' AND octet_length(public_key) = 65 AND get_byte(public_key, 0) = 4)),
  CONSTRAINT edge_active CHECK (status <> 'active' OR public_key IS NOT NULL),
  CONSTRAINT edge_revoked CHECK ((status = 'revoked') = (revoked_at IS NOT NULL AND revoke_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('pos.edge_node');

-- ایستگاه صندوق. دستگاه (core.device) هویت و کلید را دارد؛ این جدول پیکربندی فروش را.
CREATE TABLE IF NOT EXISTS pos.terminal (
  tenant_id                 uuid NOT NULL REFERENCES core.tenant(id),
  id                        uuid NOT NULL DEFAULT uuidv7(),
  company_id                uuid NOT NULL,
  branch_id                 uuid NOT NULL,
  code                      text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$'),
  name                      text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 100),
  device_id                 uuid,
  status                    text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','retired')),
  cash_box_id               uuid NOT NULL,
  default_card_terminal_id  uuid,
  receipt_series_id         uuid NOT NULL,
  warehouse_id              uuid,                       -- inventory.warehouse (FK در 99_cross_fk)
  price_list_id             uuid,
  walk_in_party_id          uuid NOT NULL,              -- «مشتری عمومی/نقدی» (parties.party.is_anonymous)
  service_modes             text[] NOT NULL DEFAULT '{retail}'
                            CHECK (cardinality(service_modes) >= 1 AND service_modes <@ ARRAY['retail','dine_in','takeaway','delivery']::text[]),
  tax_mode                  text NOT NULL DEFAULT 'none' CHECK (tax_mode IN ('none','online','device_memory','reserved_range')),
  tax_memory_ref            uuid,                       -- tax.memory (FK در 99_cross_fk)
  tax_serial_series_id      uuid,
  offline_policy            jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(offline_policy) = 'object'),
  edge_node_id              uuid,
  config_version            integer NOT NULL DEFAULT 1 CHECK (config_version >= 1),
  created_by                uuid,
  created_at                timestamptz NOT NULL DEFAULT now(),
  updated_at                timestamptz NOT NULL DEFAULT now(),
  row_version               integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, default_card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, receipt_series_id) REFERENCES core.number_series(tenant_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, walk_in_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, tax_serial_series_id) REFERENCES core.number_series(tenant_id, id),
  FOREIGN KEY (tenant_id, edge_node_id) REFERENCES pos.edge_node(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT terminal_active_device CHECK (status <> 'active' OR device_id IS NOT NULL),
  CONSTRAINT terminal_tax_memory CHECK (tax_mode IN ('none','online') OR tax_memory_ref IS NOT NULL),
  CONSTRAINT terminal_tax_range CHECK (tax_mode <> 'reserved_range' OR tax_serial_series_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('pos.terminal');
CREATE UNIQUE INDEX IF NOT EXISTS terminal_device_active_uq ON pos.terminal (tenant_id, device_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS terminal_cash_box_active_uq ON pos.terminal (tenant_id, cash_box_id) WHERE status = 'active';

-- روز کاری شعبه (ممکن است از نیمه‌شب بگذرد). تاریخ ثبت فروش = business_date.
CREATE TABLE IF NOT EXISTS pos.business_day (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  branch_id           uuid NOT NULL,
  business_date       date NOT NULL,
  status              text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  opened_at           timestamptz NOT NULL,
  opened_by           uuid,
  opened_on_device_id uuid,
  closed_at           timestamptz,
  closed_by           uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, branch_id, business_date),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, opened_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, closed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, opened_on_device_id) REFERENCES core.device(tenant_id, id),
  CONSTRAINT business_day_closed CHECK ((status = 'closed') = (closed_at IS NOT NULL) AND (closed_at IS NULL OR closed_at >= opened_at))
);
SELECT core.enable_tenant_rls('pos.business_day');
CREATE UNIQUE INDEX IF NOT EXISTS business_day_one_open_uq ON pos.business_day (tenant_id, branch_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS pos.shift (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL,                       -- UUIDv7 ساخت دستگاه (idempotent)
  company_id           uuid NOT NULL,
  branch_id            uuid NOT NULL,
  terminal_id          uuid NOT NULL,
  business_day_id      uuid NOT NULL,
  cash_box_id          uuid NOT NULL,
  opened_by            uuid NOT NULL,
  opened_at            timestamptz NOT NULL,
  opened_received_at   timestamptz NOT NULL DEFAULT now(),
  opening_float        core.amount NOT NULL CHECK (opening_float >= 0),
  status               text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  closed_by            uuid,
  closed_at            timestamptz,
  expected_cash        core.amount,
  counted_cash         core.amount CHECK (counted_cash >= 0),
  over_short           core.amount,
  cash_count_id        uuid,
  opened_offline       boolean NOT NULL DEFAULT false,
  open_cmd_id          uuid NOT NULL,
  close_cmd_id         uuid,
  ticket_count         integer CHECK (ticket_count >= 0),
  net_sales            core.amount,
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, terminal_id) REFERENCES pos.terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, business_day_id) REFERENCES pos.business_day(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, opened_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, closed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, company_id, cash_count_id) REFERENCES treasury.cash_count(tenant_id, company_id, id),
  CONSTRAINT shift_closed CHECK ((status = 'closed') = (closed_at IS NOT NULL AND counted_cash IS NOT NULL AND over_short IS NOT NULL
                                                       AND expected_cash IS NOT NULL AND close_cmd_id IS NOT NULL AND closed_by IS NOT NULL)),
  CONSTRAINT shift_over_short CHECK (over_short IS NULL OR over_short = counted_cash - expected_cash),
  CONSTRAINT shift_time CHECK (closed_at IS NULL OR closed_at >= opened_at)
);
SELECT core.enable_tenant_rls('pos.shift');
CREATE UNIQUE INDEX IF NOT EXISTS shift_one_open_uq ON pos.shift (tenant_id, terminal_id) WHERE status = 'open';

-- شمارش اسکناس (باز، بستن، تخلیه) — فقط‌افزودنی
CREATE TABLE IF NOT EXISTS pos.shift_count (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  shift_id      uuid NOT NULL,
  kind          text NOT NULL CHECK (kind IN ('open','close','drop','pickup')),
  denomination  core.amount NOT NULL CHECK (denomination > 0),
  qty           integer NOT NULL CHECK (qty >= 0),
  currency      char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  cmd_id        uuid NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, shift_id, kind, cmd_id, denomination, currency),
  FOREIGN KEY (tenant_id, shift_id) REFERENCES pos.shift(tenant_id, id)
);
SELECT core.enable_tenant_rls('pos.shift_count');

-- ورود/خروج نقد کشو در شیفت. سند خزانه (پرداخت متفرقه یا انتقال به گاوصندوق) پس از دریافت ساخته می‌شود.
CREATE TABLE IF NOT EXISTS pos.cash_movement (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL,
  company_id         uuid NOT NULL,                    -- از شیفت (تریگر)؛ صندوق مقصد و سندها «همان شرکت» (RV-TP-07)
  shift_id           uuid NOT NULL,
  kind               text NOT NULL CHECK (kind IN ('pay_in','pay_out','drop','pickup')),
  amount             core.amount NOT NULL CHECK (amount > 0),
  reason             text NOT NULL CHECK (char_length(reason) BETWEEN 3 AND 300),
  occurred_at        timestamptz NOT NULL,
  -- تنها یال پایگاه داده‌ای pos → ledger: کاتالوگ سراسری کد (استثنای برچسب‌دار DAG، R-XFK بند ۵؛ RV-ARCH-08). کد pos هرگز ledger را
  -- import نمی‌کند (INV-POS-14)؛ treasury سند ورود/خروج نقد را ثبت می‌کند. نام R-XFK-3 همان نامی است که 99_cross_fk برچسب می‌زند.
  posting_key        text CONSTRAINT fk_cash_movement__ledger_posting_key REFERENCES ledger.posting_key(key),
  target_cash_box_id uuid,
  money_document_id  uuid,
  fund_transfer_id   uuid,
  cmd_id             uuid NOT NULL,
  actor_id           uuid,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, cmd_id),
  FOREIGN KEY (tenant_id, shift_id) REFERENCES pos.shift(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, target_cash_box_id) REFERENCES treasury.cash_box(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, fund_transfer_id) REFERENCES treasury.fund_transfer(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, actor_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT cash_movement_target CHECK ((kind IN ('drop','pickup')) = (target_cash_box_id IS NOT NULL)),
  CONSTRAINT cash_movement_counter CHECK (kind IN ('drop','pickup') OR posting_key IS NOT NULL),
  CONSTRAINT cash_movement_doc CHECK (num_nonnulls(money_document_id, fund_transfer_id) <= 1)
);
SELECT core.enable_tenant_rls('pos.cash_movement');

-- =====================================================================
-- ۱۵. pos — رستوران و چیدمان: سالن، میز، ایستگاه، چاپگر، modifier
-- =====================================================================
CREATE TABLE IF NOT EXISTS pos.floor (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  company_id  uuid NOT NULL,
  branch_id   uuid NOT NULL,
  code        text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$'),
  name        text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 100),
  sort_order  smallint NOT NULL DEFAULT 0,
  is_active   boolean NOT NULL DEFAULT true,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  row_version integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, branch_id, code),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('pos.floor');

CREATE TABLE IF NOT EXISTS pos.dining_table (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  floor_id    uuid NOT NULL,
  code        text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$'),
  seats       smallint NOT NULL DEFAULT 2 CHECK (seats BETWEEN 1 AND 100),
  layout      jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(layout) = 'object'),
  is_active   boolean NOT NULL DEFAULT true,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  row_version integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, floor_id, code),
  FOREIGN KEY (tenant_id, floor_id) REFERENCES pos.floor(tenant_id, id)
);
SELECT core.enable_tenant_rls('pos.dining_table');

CREATE TABLE IF NOT EXISTS pos.station (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  company_id  uuid NOT NULL,
  branch_id   uuid NOT NULL,
  code        text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$'),
  name        text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 100),
  kind        text NOT NULL DEFAULT 'kitchen' CHECK (kind IN ('kitchen','bar','pastry','grill','other')),
  is_active   boolean NOT NULL DEFAULT true,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  row_version integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, branch_id, code),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('pos.station');

-- مسیر ایستگاه: کالا یا دسته → ایستگاه آماده‌سازی (قوی‌تر: کالا بر دسته؛ سپس priority)
CREATE TABLE IF NOT EXISTS pos.station_route (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  station_id   uuid NOT NULL,
  item_id      uuid,
  category_id  uuid,
  priority     smallint NOT NULL DEFAULT 100,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, station_id, item_id, category_id),
  FOREIGN KEY (tenant_id, station_id) REFERENCES pos.station(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id) REFERENCES catalog.item(tenant_id, id),
  FOREIGN KEY (tenant_id, category_id) REFERENCES catalog.item_category(tenant_id, id),
  CONSTRAINT station_route_target CHECK (num_nonnulls(item_id, category_id) = 1)
);
SELECT core.enable_tenant_rls('pos.station_route');

CREATE TABLE IF NOT EXISTS pos.printer (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  company_id     uuid NOT NULL,
  branch_id      uuid NOT NULL,
  name           text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
  purpose        text NOT NULL CHECK (purpose IN ('receipt','station','label')),
  terminal_id    uuid,
  edge_node_id   uuid,
  station_id     uuid,
  transport      text NOT NULL CHECK (transport IN ('usb','tcp','serial','bt','builtin','bridge')),
  address        text CHECK (char_length(address) <= 200),
  dots_per_line  smallint NOT NULL DEFAULT 576 CHECK (dots_per_line BETWEEN 200 AND 2400),
  has_cutter     boolean NOT NULL DEFAULT true,
  has_drawer     boolean NOT NULL DEFAULT false,
  is_active      boolean NOT NULL DEFAULT true,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  row_version    integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, terminal_id) REFERENCES pos.terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, edge_node_id) REFERENCES pos.edge_node(tenant_id, id),
  FOREIGN KEY (tenant_id, station_id) REFERENCES pos.station(tenant_id, id),
  CONSTRAINT printer_host CHECK (num_nonnulls(terminal_id, edge_node_id) = 1),
  CONSTRAINT printer_station CHECK ((purpose = 'station') = (station_id IS NOT NULL))
);
SELECT core.enable_tenant_rls('pos.printer');

-- modifier: گزینه = SKU (کالای non_stock با دستور پخت خودش؛ قیمت از فهرست قیمت)
CREATE TABLE IF NOT EXISTS pos.modifier_group (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  code         text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$'),
  name         text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 100),
  min_select   smallint NOT NULL DEFAULT 0 CHECK (min_select >= 0),
  max_select   smallint NOT NULL DEFAULT 1 CHECK (max_select >= 1),
  is_active    boolean NOT NULL DEFAULT true,
  updated_at   timestamptz NOT NULL DEFAULT now(),
  row_version  integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code),
  CONSTRAINT modifier_group_range CHECK (min_select <= max_select)
);
SELECT core.enable_tenant_rls('pos.modifier_group');

CREATE TABLE IF NOT EXISTS pos.modifier_option (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  group_id    uuid NOT NULL,
  item_id     uuid NOT NULL,
  variant_id  uuid NOT NULL,
  sort_order  smallint NOT NULL DEFAULT 0,
  is_default  boolean NOT NULL DEFAULT false,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, group_id, variant_id),
  FOREIGN KEY (tenant_id, group_id) REFERENCES pos.modifier_group(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id)
);
SELECT core.enable_tenant_rls('pos.modifier_option');

CREATE TABLE IF NOT EXISTS pos.item_modifier_group (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  item_id     uuid NOT NULL,
  group_id    uuid NOT NULL,
  sort_order  smallint NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, item_id, group_id),
  FOREIGN KEY (tenant_id, item_id) REFERENCES catalog.item(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, group_id) REFERENCES pos.modifier_group(tenant_id, id) ON DELETE CASCADE
);
SELECT core.enable_tenant_rls('pos.item_modifier_group');

-- =====================================================================
-- ۱۶. pos — همگام‌سازی آفلاین: وضعیت دستگاه، دسته، فرمان امضاشده، نتیجه، کسری، نام مستعار، جریان‌ها
-- =====================================================================
-- hash آغاز زنجیرهٔ هر دستگاه (prev_hash فرمان ۱): وابسته به شناسهٔ دستگاه تا زنجیرهٔ دستگاه دیگر بازپخش نشود
CREATE OR REPLACE FUNCTION pos.genesis_hash(p_device_id uuid) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT sha256(convert_to('hk-pos-genesis:v1:' || p_device_id::text, 'UTF8'))
$$;

CREATE TABLE IF NOT EXISTS pos.device_sync_state (
  tenant_id                uuid NOT NULL REFERENCES core.tenant(id),
  id                       uuid NOT NULL DEFAULT uuidv7(),
  device_id                uuid NOT NULL,
  terminal_id              uuid,
  last_seq                 bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
  last_hash                bytea NOT NULL CHECK (octet_length(last_hash) = 32),
  last_cmd_received_at     timestamptz,
  last_push_at             timestamptz,
  last_clock_offset_ms     integer,
  max_abs_clock_offset_ms  integer CHECK (max_abs_clock_offset_ms >= 0),
  highest_occurred_at      timestamptz,
  status                   text NOT NULL DEFAULT 'ok' CHECK (status IN ('ok','quarantined','retired')),
  quarantine_reason        text,
  -- سقف دنبالهٔ پذیرش پس از ابطال/گم شدن دستگاه (RV-TP-01): مدیر پس از شمارش رسیدهای همگام‌نشدهٔ دستگاه اعلام می‌کند.
  -- بدون آن هیچ فرمانی از دستگاه باطل‌شده پذیرفته نمی‌شود، هرچه occurred_at بگوید (زمان را دستگاه امضا می‌کند).
  accept_through_seq       bigint CHECK (accept_through_seq >= 0),
  accept_reason            text,
  accepted_by              uuid,
  accepted_at              timestamptz,
  updated_at               timestamptz NOT NULL DEFAULT now(),
  row_version              integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, device_id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, terminal_id) REFERENCES pos.terminal(tenant_id, id),
  FOREIGN KEY (tenant_id, accepted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT sync_state_quarantine CHECK ((status = 'quarantined') = (quarantine_reason IS NOT NULL)),
  CONSTRAINT sync_state_accept CHECK ((accept_through_seq IS NULL) = (accepted_by IS NULL)
                                      AND (accept_through_seq IS NULL) = (accepted_at IS NULL)
                                      AND (accept_through_seq IS NULL OR char_length(btrim(coalesce(accept_reason, ''))) >= 10))
);
SELECT core.enable_tenant_rls('pos.device_sync_state');

-- پاکت دسته (فقط‌افزودنی): درج پیش از فرمان‌ها؛ via_edge_node_id یعنی از سرور لبه رله شده و edge_sig دارد
CREATE TABLE IF NOT EXISTS pos.sync_batch (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  device_id         uuid NOT NULL,
  client_batch_id   uuid NOT NULL,
  via_edge_node_id  uuid,
  edge_sig          bytea CHECK (edge_sig IS NULL OR octet_length(edge_sig) = 64),
  received_at       timestamptz NOT NULL DEFAULT now(),
  device_sent_at    timestamptz NOT NULL,
  clock_offset_ms   integer NOT NULL,
  first_seq         bigint NOT NULL CHECK (first_seq >= 1),
  last_seq          bigint NOT NULL,
  command_count     integer NOT NULL CHECK (command_count BETWEEN 1 AND 1000),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, device_id, client_batch_id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, via_edge_node_id) REFERENCES pos.edge_node(tenant_id, id),
  CONSTRAINT sync_batch_range CHECK (last_seq >= first_seq AND last_seq - first_seq + 1 = command_count),
  CONSTRAINT sync_batch_edge CHECK ((via_edge_node_id IS NULL) = (edge_sig IS NULL))
);
SELECT core.enable_tenant_rls('pos.sync_batch');

-- فرمان دستگاه (فقط‌افزودنی). body = JSON کانونی (RFC 8785) بدون امضا؛ hash = sha256(body)؛ sig = امضای ۶۴ بایتی hash.
-- پیوستگی device_seq و زنجیرهٔ prev_hash در پایگاه داده اجبار می‌شود؛ امضا در سرویس سنجیده می‌شود.
CREATE TABLE IF NOT EXISTS pos.device_command (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  device_id        uuid NOT NULL,
  device_seq       bigint NOT NULL CHECK (device_seq >= 1),
  cmd_id           uuid NOT NULL,
  type             text NOT NULL,
  schema_version   smallint NOT NULL,
  occurred_at      timestamptz NOT NULL,
  received_at      timestamptz NOT NULL DEFAULT now(),
  clock_offset_ms  integer NOT NULL DEFAULT 0,
  body             text NOT NULL CHECK (char_length(body) BETWEEN 2 AND 262144),
  payload          jsonb GENERATED ALWAYS AS ((body::jsonb) -> 'payload') STORED,
  prev_hash        bytea NOT NULL CHECK (octet_length(prev_hash) = 32),
  hash             bytea NOT NULL CHECK (octet_length(hash) = 32),
  sig              bytea NOT NULL CHECK (octet_length(sig) = 64),
  sig_alg          text NOT NULL CHECK (sig_alg IN ('ed25519','ecdsa_p256')),
  batch_id         uuid NOT NULL,
  edge_node_id     uuid,
  after_revocation boolean NOT NULL DEFAULT false,   -- سرور می‌گذارد: دستگاه هنگام دریافت باطل یا گم‌شده بود (فقط با بازبینی اعمال می‌شود)
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, cmd_id),
  UNIQUE (tenant_id, device_id, device_seq),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (type, schema_version) REFERENCES pos.command_type(type, schema_version),
  FOREIGN KEY (tenant_id, batch_id) REFERENCES pos.sync_batch(tenant_id, id),
  FOREIGN KEY (tenant_id, edge_node_id) REFERENCES pos.edge_node(tenant_id, id),
  CONSTRAINT device_command_hash CHECK (hash = sha256(convert_to(body, 'UTF8')))
);
SELECT core.enable_tenant_rls('pos.device_command');

-- نتیجهٔ پردازش هر فرمان (یک ردیف، با تریگر هم‌زمان با فرمان ساخته می‌شود)
CREATE TABLE IF NOT EXISTS pos.command_outcome (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  command_id       uuid NOT NULL,
  device_id        uuid NOT NULL,
  device_seq       bigint NOT NULL,
  status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','deferred','applied','review','rejected')),
  error_code       text CHECK (error_code ~ '^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$'),
  error_detail     jsonb,
  produced         jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(produced) = 'object'),
  attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  next_attempt_at  timestamptz,
  processed_at     timestamptz,
  resolved_by      uuid,
  resolved_at      timestamptz,
  resolution_note  text,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, command_id),
  UNIQUE (tenant_id, device_id, device_seq),
  FOREIGN KEY (tenant_id, command_id) REFERENCES pos.device_command(tenant_id, id),
  FOREIGN KEY (tenant_id, resolved_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT outcome_error CHECK ((status IN ('review','rejected','deferred')) <= (error_code IS NOT NULL)),
  CONSTRAINT outcome_processed CHECK (status = 'pending' OR processed_at IS NOT NULL)
);
SELECT core.enable_tenant_rls('pos.command_outcome');
CREATE INDEX IF NOT EXISTS command_outcome_queue_idx ON pos.command_outcome (tenant_id, device_id, device_seq)
  WHERE status IN ('pending','deferred');
CREATE INDEX IF NOT EXISTS command_outcome_review_idx ON pos.command_outcome (tenant_id, status) WHERE status = 'review';

-- بازهٔ device_seq اعلام‌شده به‌عنوان «از دست رفته» (دستگاه از دست رفته یا پاک‌شده؛ فقط برای دستگاه بازنشسته)
CREATE TABLE IF NOT EXISTS pos.device_seq_gap (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  device_id    uuid NOT NULL,
  from_seq     bigint NOT NULL CHECK (from_seq >= 1),
  to_seq       bigint,
  reason       text NOT NULL CHECK (char_length(reason) >= 10),
  declared_by  uuid NOT NULL,
  declared_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, declared_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT seq_gap_range CHECK (to_seq IS NULL OR to_seq >= from_seq)
);
SELECT core.enable_tenant_rls('pos.device_seq_gap');

-- شناسهٔ ساخت کلاینت → شناسهٔ مرجع سرور (مثلاً مشتری آفلاین با کد ملی موجود)
CREATE TABLE IF NOT EXISTS pos.client_id_alias (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  entity_type   text NOT NULL CHECK (entity_type IN ('party','open_order','ticket')),
  client_id     uuid NOT NULL,
  canonical_id  uuid NOT NULL,
  device_id     uuid NOT NULL,
  reason        text NOT NULL CHECK (reason IN ('duplicate_national_id','merged_party','manual')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, entity_type, client_id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  CONSTRAINT alias_not_self CHECK (client_id <> canonical_id)
);
SELECT core.enable_tenant_rls('pos.client_id_alias');

-- اجازهٔ کار بی‌اینترنت (offline lease؛ تصمیم مالک D4-4): سرور در bootstrap و پس از هر همگام‌سازی موفق برای دستگاه پایانه صادر
-- می‌کند و در پاسخ امضاشدهٔ سلول به دستگاه می‌دهد. max_hours را خود پایگاه داده حساب می‌کند (pos.offline_cap_hours: کمینهٔ مقدار
-- مؤثر pos.offline.max_hours شعبه، که سقف پلتفرم را دارد، و offline_policy پایانه)، پس برنامه یا دستگاه عدد بزرگ‌تری نمی‌سازد؛
-- platform_cap_hours سقف پلتفرم همان لحظه برای ممیزی است. فقط‌افزودنی.
CREATE TABLE IF NOT EXISTS pos.offline_lease (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  terminal_id         uuid NOT NULL,
  device_id           uuid NOT NULL,
  max_hours           smallint NOT NULL CHECK (max_hours BETWEEN 1 AND 168),
  platform_cap_hours  smallint CHECK (platform_cap_hours >= 1),
  issued_at           timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, terminal_id) REFERENCES pos.terminal(tenant_id, id)
);
SELECT core.enable_tenant_rls('pos.offline_lease');
CREATE INDEX IF NOT EXISTS offline_lease_device_idx ON pos.offline_lease (tenant_id, device_id, issued_at);

-- نشست آفلاین گزارش‌شدهٔ دستگاه (سقف زمان از شروع نشست، سقف مبلغ و نسیه؛ snapshot سیاست). max_hours همان اجازهٔ آفلاین
-- (lease_id) است که دستگاه با آن قطع شد (D4-4؛ offline_session_guard)؛ گذر از آن را سرور هنگام دریافت رسیدها علامت می‌زند.
CREATE TABLE IF NOT EXISTS pos.offline_session (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL,
  device_id         uuid NOT NULL,
  terminal_id       uuid NOT NULL,
  started_at        timestamptz NOT NULL,
  ended_at          timestamptz,
  max_hours         smallint NOT NULL CHECK (max_hours BETWEEN 1 AND 168),
  amount_cap        core.amount CHECK (amount_cap > 0),
  credit_cap        core.amount CHECK (credit_cap >= 0),
  sales_count       integer NOT NULL DEFAULT 0 CHECK (sales_count >= 0),
  sales_amount      core.amount NOT NULL DEFAULT 0,
  credit_amount     core.amount NOT NULL DEFAULT 0 CHECK (credit_amount >= 0),
  limit_exceeded    boolean NOT NULL DEFAULT false,
  start_cmd_id      uuid NOT NULL,
  end_cmd_id        uuid,
  lease_id          uuid NOT NULL,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  row_version       integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, terminal_id) REFERENCES pos.terminal(tenant_id, id),
  FOREIGN KEY (tenant_id, lease_id) REFERENCES pos.offline_lease(tenant_id, id),
  CONSTRAINT offline_session_end CHECK ((ended_at IS NULL) = (end_cmd_id IS NULL) AND (ended_at IS NULL OR ended_at >= started_at))
);
SELECT core.enable_tenant_rls('pos.offline_session');
-- ارتقای درجا (D4-4): ستون اجازهٔ آفلاین؛ نشست تازه را offline_session_guard بی آن نمی‌پذیرد
ALTER TABLE pos.offline_session ADD COLUMN IF NOT EXISTS lease_id uuid;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'pos.offline_session'::regclass AND contype = 'f'
                    AND confrelid = 'pos.offline_lease'::regclass) THEN
    ALTER TABLE pos.offline_session ADD CONSTRAINT offline_session_lease_fk
      FOREIGN KEY (tenant_id, lease_id) REFERENCES pos.offline_lease(tenant_id, id);
  END IF;
END $$;

-- جریان‌های خواندنی (کاتالوگ، قیمت، اشخاص، ...) با نسخهٔ یکنواخت برای هر (جریان، دامنه)
CREATE TABLE IF NOT EXISTS pos.sync_stream_version (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  stream            text NOT NULL CHECK (stream IN ('catalog','prices','parties','tax_profile','settings','layout','tables','staff')),
  scope_key         text NOT NULL CHECK (scope_key ~ '^(tenant|company:[0-9a-f-]{36}|branch:[0-9a-f-]{36})$'),
  version           bigint NOT NULL DEFAULT 0 CHECK (version >= 0),
  snapshot_version  bigint CHECK (snapshot_version >= 0),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, stream, scope_key),
  CONSTRAINT stream_snapshot_le CHECK (snapshot_version IS NULL OR snapshot_version <= version)
);
SELECT core.enable_tenant_rls('pos.sync_stream_version');

CREATE TABLE IF NOT EXISTS pos.stream_change (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  stream       text NOT NULL,
  scope_key    text NOT NULL,
  version      bigint NOT NULL CHECK (version >= 1),
  entity_type  text NOT NULL CHECK (entity_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  entity_id    uuid NOT NULL,
  op           text NOT NULL CHECK (op IN ('upsert','delete')),
  payload      jsonb CHECK (payload IS NULL OR jsonb_typeof(payload) = 'object'),
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, stream, scope_key, entity_type, entity_id, version),
  FOREIGN KEY (tenant_id, stream, scope_key) REFERENCES pos.sync_stream_version(tenant_id, stream, scope_key),
  CONSTRAINT stream_change_payload CHECK ((op = 'upsert') = (payload IS NOT NULL))
);
SELECT core.enable_tenant_rls('pos.stream_change');
CREATE INDEX IF NOT EXISTS stream_change_pull_idx ON pos.stream_change (tenant_id, stream, scope_key, version);

CREATE TABLE IF NOT EXISTS pos.stream_snapshot (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  stream         text NOT NULL,
  scope_key      text NOT NULL,
  version        bigint NOT NULL CHECK (version >= 0),
  attachment_id  uuid NOT NULL,
  item_count     integer NOT NULL CHECK (item_count >= 0),
  sha256         bytea NOT NULL CHECK (octet_length(sha256) = 32),
  created_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, stream, scope_key, version),
  FOREIGN KEY (tenant_id, stream, scope_key) REFERENCES pos.sync_stream_version(tenant_id, stream, scope_key),
  FOREIGN KEY (tenant_id, attachment_id) REFERENCES core.attachment(tenant_id, id)
);
SELECT core.enable_tenant_rls('pos.stream_snapshot');

-- =====================================================================
-- ۱۷. pos — سفارش باز (میز/نگه‌داشته) و رسید تغییرناپذیر
-- =====================================================================
CREATE TABLE IF NOT EXISTS pos.open_order (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL,                       -- UUIDv7 ساخت کلاینت
  company_id         uuid NOT NULL,
  branch_id          uuid NOT NULL,
  terminal_id        uuid NOT NULL,
  table_id           uuid,
  order_type         text NOT NULL CHECK (order_type IN ('dine_in','takeaway','delivery','retail_hold')),
  status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open','paid','voided')),
  guest_count        smallint CHECK (guest_count BETWEEN 1 AND 500),
  customer_party_id  uuid,
  waiter_user_id     uuid,
  delivery_info      jsonb CHECK (delivery_info IS NULL OR jsonb_typeof(delivery_info) = 'object'),
  note               text,
  opened_at          timestamptz NOT NULL,
  closed_at          timestamptz,
  version            integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  void_reason        text,
  last_cmd_id        uuid NOT NULL,
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, terminal_id) REFERENCES pos.terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, table_id) REFERENCES pos.dining_table(tenant_id, id),
  FOREIGN KEY (tenant_id, customer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, waiter_user_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT open_order_table CHECK (order_type <> 'dine_in' OR table_id IS NOT NULL),
  CONSTRAINT open_order_delivery CHECK (order_type <> 'delivery' OR delivery_info IS NOT NULL),
  CONSTRAINT open_order_closed CHECK ((status = 'open') = (closed_at IS NULL)),
  CONSTRAINT open_order_void CHECK ((status = 'voided') = (void_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('pos.open_order');
CREATE INDEX IF NOT EXISTS open_order_table_idx ON pos.open_order (tenant_id, table_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS pos.open_order_line (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL,
  order_id           uuid NOT NULL,
  line_no            smallint NOT NULL CHECK (line_no BETWEEN 1 AND 2000),
  item_id            uuid NOT NULL,
  variant_id         uuid NOT NULL,
  uom_id             uuid NOT NULL,
  qty                core.qty NOT NULL CHECK (qty > 0),
  unit_price         core.amount NOT NULL CHECK (unit_price >= 0),
  parent_line_no     smallint,
  course_no          smallint NOT NULL DEFAULT 1 CHECK (course_no BETWEEN 1 AND 9),
  seat_no            smallint CHECK (seat_no BETWEEN 1 AND 500),
  station_id         uuid,
  note               text CHECK (char_length(note) <= 300),
  status             text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','served','voided')),
  sent_at            timestamptz,
  voided_after_send  boolean NOT NULL DEFAULT false,
  void_reason        text,
  billed_qty         core.qty NOT NULL DEFAULT 0 CHECK (billed_qty >= 0),   -- جمع فروش رسیدها (تقسیم صورتحساب؛ RV-TP-02)
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, order_id, line_no),
  FOREIGN KEY (tenant_id, order_id) REFERENCES pos.open_order(tenant_id, id),
  FOREIGN KEY (tenant_id, order_id, parent_line_no) REFERENCES pos.open_order_line(tenant_id, order_id, line_no),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, station_id) REFERENCES pos.station(tenant_id, id),
  CONSTRAINT open_line_parent CHECK (parent_line_no IS NULL OR parent_line_no < line_no),
  CONSTRAINT open_line_sent CHECK (status = 'pending' OR status = 'voided' OR sent_at IS NOT NULL),
  CONSTRAINT open_line_void CHECK ((status = 'voided') = (void_reason IS NOT NULL) AND (NOT voided_after_send OR status = 'voided')),
  CONSTRAINT open_line_billed CHECK (billed_qty <= qty AND (status <> 'voided' OR billed_qty = 0))
);
SELECT core.enable_tenant_rls('pos.open_order_line');

-- رسید (فروش یا مرجوعی). فقط از روی فرمان امضاشدهٔ دستگاه ساخته می‌شود و تغییرناپذیر است؛
-- فقط ستون‌های ثبت (سند فروش، سند دریافت، سند مالیاتی، وضعیت ثبت) یک‌بار پر می‌شوند.
-- شمارهٔ رسید همان شمارهٔ قانونی فاکتور فروش در دفاتر و سامانهٔ مؤدیان است (تصمیم مالک D3-6): از سری بی‌فاصله و پیشونددار
-- همان دستگاه (core.number_record_external) و فاکتور صندوق همان number_issued_id را دارد (ticket_guard؛ RV-IT2-06).
-- تعویض = دو رسید پیوسته با exchange_ref مشترک: اول مرجوعی، سپس فروش؛ هر کدام شماره، فاکتور و سند مؤدیان خودش را دارد و
-- اعتبار مرجوعی با پرداخت exchange_credit در فروش تسویهٔ خالص می‌شود (CR-C18، RV-X2-04؛ ticket_check).
CREATE TABLE IF NOT EXISTS pos.ticket (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL,                  -- UUIDv7 ساخت دستگاه
  company_id              uuid NOT NULL,
  branch_id               uuid NOT NULL,
  terminal_id             uuid NOT NULL,
  shift_id                uuid NOT NULL,
  business_day_id         uuid NOT NULL,
  device_id               uuid NOT NULL,
  cmd_id                  uuid NOT NULL,
  created_xact            xid8 NOT NULL DEFAULT pg_current_xact_id(),
  kind                    text NOT NULL CHECK (kind IN ('sale','return')),
  order_type              text NOT NULL CHECK (order_type IN ('retail','dine_in','takeaway','delivery')),
  open_order_id           uuid,
  table_id                uuid,
  ticket_no               text NOT NULL CHECK (char_length(ticket_no) BETWEEN 1 AND 100),
  number_issued_id        uuid NOT NULL,
  original_ticket_id      uuid,
  exchange_ref            uuid,                           -- شناسهٔ مشترک دو رسید یک تعویض (مرجوعی + فروش؛ CR-C18)
  customer_party_id       uuid NOT NULL,
  price_list_id           uuid,
  prices_snapshot_version bigint,
  prices_include_tax      boolean NOT NULL DEFAULT false,
  currency                char(3) NOT NULL DEFAULT 'IRR' REFERENCES ref.currency(code),
  line_rounding           text NOT NULL DEFAULT 'truncate' CHECK (line_rounding = 'truncate'),  -- RC_IITP: prdis = trunc(am × fee)، هم‌خوان با sales.invoice_line_gross؛ حالت‌های دیگر رزرو
  subtotal                core.amount NOT NULL,
  order_discount          core.amount NOT NULL DEFAULT 0,
  service_charge          core.amount NOT NULL DEFAULT 0,
  service_charge_rate     numeric(7,4) CHECK (service_charge_rate BETWEEN 0 AND 100),
  tax_total               core.amount NOT NULL DEFAULT 0,
  rounding_adjustment     core.amount NOT NULL DEFAULT 0,
  tip_amount              core.amount NOT NULL DEFAULT 0 CHECK (tip_amount >= 0),
  total                   core.amount NOT NULL,
  tax_rule_version        text,
  taxid                   text CHECK (taxid ~ '^[0-9A-Z]{22}$'),
  tax_indatim_ms          bigint CHECK (tax_indatim_ms > 0),
  tax_inty                smallint CHECK (tax_inty IN (1, 2, 3)),     -- نوع صورتحساب مؤدیان که دستگاه صادر کرد (RV-X2-16)
  tax_inp                 smallint CHECK (tax_inp BETWEEN 1 AND 13),  -- الگوی صورتحساب
  tax_memory_ref          uuid,                           -- tax.memory (FK در 99_cross_fk)
  tax_doc_id              uuid,                           -- tax.invoice (FK در 99_cross_fk)
  occurred_at             timestamptz NOT NULL,
  received_at             timestamptz NOT NULL DEFAULT now(),
  created_offline         boolean NOT NULL DEFAULT false,
  offline_session_id      uuid,
  cashier_user_id         uuid NOT NULL,
  posting_status          text NOT NULL DEFAULT 'pending' CHECK (posting_status IN ('pending','posted','review','not_applicable')),
  sales_doc_id            uuid,                           -- sales.invoice (FK در 99_cross_fk)
  money_document_id       uuid,
  posted_at               timestamptz,
  note                    text,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, cmd_id),
  UNIQUE (tenant_id, number_issued_id),
  UNIQUE (tenant_id, terminal_id, ticket_no),
  FOREIGN KEY (tenant_id, company_id, terminal_id) REFERENCES pos.terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, shift_id) REFERENCES pos.shift(tenant_id, id),
  FOREIGN KEY (tenant_id, business_day_id) REFERENCES pos.business_day(tenant_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, cmd_id) REFERENCES pos.device_command(tenant_id, cmd_id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, open_order_id) REFERENCES pos.open_order(tenant_id, id),
  FOREIGN KEY (tenant_id, table_id) REFERENCES pos.dining_table(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, original_ticket_id) REFERENCES pos.ticket(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, customer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, offline_session_id) REFERENCES pos.offline_session(tenant_id, id),
  FOREIGN KEY (tenant_id, cashier_user_id) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, company_id, money_document_id) REFERENCES treasury.money_document(tenant_id, company_id, id),
  CONSTRAINT ticket_original CHECK (kind <> 'sale' OR original_ticket_id IS NULL),
  CONSTRAINT ticket_sign CHECK ((kind <> 'sale' OR (total >= 0 AND subtotal >= 0 AND order_discount >= 0 AND service_charge >= 0))
                            AND (kind <> 'return' OR (total <= 0 AND subtotal <= 0 AND order_discount <= 0 AND service_charge <= 0))),
  CONSTRAINT ticket_posted CHECK ((posting_status = 'posted') = (posted_at IS NOT NULL)
                                  AND (posting_status <> 'posted' OR sales_doc_id IS NOT NULL)),
  CONSTRAINT ticket_tax_pair CHECK ((taxid IS NULL) = (tax_indatim_ms IS NULL) AND (taxid IS NULL) = (tax_inty IS NULL)
                                    AND (taxid IS NULL) = (tax_inp IS NULL)),
  CONSTRAINT ticket_offline CHECK (NOT created_offline OR offline_session_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('pos.ticket');
CREATE UNIQUE INDEX IF NOT EXISTS ticket_taxid_uq ON pos.ticket (tenant_id, taxid) WHERE taxid IS NOT NULL;
-- هر تعویض حداکثر یک رسید مرجوعی و یک رسید فروش دارد (CR-C18)
CREATE UNIQUE INDEX IF NOT EXISTS ticket_exchange_uq ON pos.ticket (tenant_id, exchange_ref, kind) WHERE exchange_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS ticket_shift_idx ON pos.ticket (tenant_id, shift_id);
CREATE INDEX IF NOT EXISTS ticket_posting_idx ON pos.ticket (tenant_id, posting_status) WHERE posting_status IN ('pending','review');

CREATE TABLE IF NOT EXISTS pos.ticket_line (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  ticket_id            uuid NOT NULL,
  line_no              smallint NOT NULL CHECK (line_no BETWEEN 1 AND 2000),
  direction            text NOT NULL CHECK (direction IN ('sale','return')),
  item_id              uuid NOT NULL,
  variant_id           uuid NOT NULL,
  uom_id               uuid NOT NULL,
  qty                  core.qty NOT NULL CHECK (qty > 0),
  unit_price           core.amount NOT NULL CHECK (unit_price >= 0),
  price_source         text NOT NULL CHECK (price_source IN ('list','override','open_price','modifier','zero')),
  list_price           core.amount CHECK (list_price >= 0),
  server_list_price    core.amount CHECK (server_list_price >= 0),
  line_gross           core.amount NOT NULL CHECK (line_gross >= 0),
  line_discount        core.amount NOT NULL DEFAULT 0 CHECK (line_discount >= 0),
  line_net             core.amount NOT NULL CHECK (line_net >= 0),
  tax_amount           core.amount NOT NULL DEFAULT 0 CHECK (tax_amount >= 0),
  tax_category_code    text CHECK (tax_category_code ~ '^[a-z][a-z0-9_.]{1,63}$'),
  parent_line_no       smallint,
  course_no            smallint CHECK (course_no BETWEEN 1 AND 9),
  seat_no              smallint CHECK (seat_no BETWEEN 1 AND 500),
  station_id           uuid,
  open_order_line_id   uuid,
  original_line_id     uuid,
  note                 text CHECK (char_length(note) <= 300),
  -- شمارنده‌های مرجوعی روی سطر فروش اصلی (RV-TP-02، RV-TP-15): فقط تریگر ticket_line_apply زیر قفل ردیف بالا می‌برد؛
  -- CHECK سقف را ساختاری می‌کند و قید deferred برابری با جمع سطرهای برگشتی را می‌سنجد.
  returned_qty         core.qty NOT NULL DEFAULT 0 CHECK (returned_qty >= 0),
  returned_net         core.amount NOT NULL DEFAULT 0 CHECK (returned_net >= 0),
  returned_tax         core.amount NOT NULL DEFAULT 0 CHECK (returned_tax >= 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, ticket_id, line_no),
  FOREIGN KEY (tenant_id, ticket_id) REFERENCES pos.ticket(tenant_id, id),
  FOREIGN KEY (tenant_id, ticket_id, parent_line_no) REFERENCES pos.ticket_line(tenant_id, ticket_id, line_no),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, station_id) REFERENCES pos.station(tenant_id, id),
  FOREIGN KEY (tenant_id, open_order_line_id) REFERENCES pos.open_order_line(tenant_id, id),
  FOREIGN KEY (tenant_id, original_line_id) REFERENCES pos.ticket_line(tenant_id, id),
  CONSTRAINT ticket_line_net CHECK (line_net = line_gross - line_discount),
  CONSTRAINT ticket_line_parent CHECK (parent_line_no IS NULL OR parent_line_no < line_no),
  CONSTRAINT ticket_line_original CHECK (original_line_id IS NULL OR direction = 'return'),
  CONSTRAINT ticket_line_price_source CHECK (price_source <> 'zero' OR unit_price = 0),
  CONSTRAINT ticket_line_returned CHECK (returned_qty <= qty AND returned_net <= line_net AND returned_tax <= tax_amount
                                         AND (direction = 'sale' OR (returned_qty = 0 AND returned_net = 0 AND returned_tax = 0)))
);
SELECT core.enable_tenant_rls('pos.ticket_line');

CREATE TABLE IF NOT EXISTS pos.ticket_payment (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,                    -- از رسید (تریگر)؛ کارتخوان و بانک «همان شرکت» (RV-TP-07)
  ticket_id          uuid NOT NULL,
  line_no            smallint NOT NULL CHECK (line_no BETWEEN 1 AND 50),
  -- exchange_credit: اعتبار مرجوعیِ همان تعویض (منفی در رسید مرجوعی، مثبت در رسید فروش)؛ پول جابه‌جا نمی‌شود و treasury قلم
  -- بستانکار فاکتور مرجوعی را به قلم بدهکار فاکتور فروش تخصیص می‌دهد (CR-C18)
  method             text NOT NULL CHECK (method IN ('cash','card_pos','card_to_card','bank_transfer','on_account','exchange_credit')),
  amount             core.amount NOT NULL CHECK (amount <> 0),
  tendered           core.amount CHECK (tendered > 0),
  change_given       core.amount NOT NULL DEFAULT 0 CHECK (change_given >= 0),
  card_terminal_id   uuid,
  rrn                text CHECK (rrn ~ '^[0-9A-Za-z]{1,12}$'),
  stan               text CHECK (stan ~ '^[0-9]{1,6}$'),
  masked_pan         text CHECK (masked_pan IS NULL OR treasury.is_masked_pan(masked_pan)),
  card_result        text CHECK (card_result IN ('approved','resolved_unknown','manual_entry')),
  bank_account_id    uuid,
  reference_no       text CHECK (char_length(reference_no) BETWEEN 1 AND 40),
  party_id           uuid,
  card_txn_id        uuid,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, ticket_id, line_no),
  FOREIGN KEY (tenant_id, company_id, ticket_id) REFERENCES pos.ticket(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, card_terminal_id) REFERENCES treasury.card_terminal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, bank_account_id) REFERENCES treasury.bank_account(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, card_txn_id) REFERENCES treasury.card_txn(tenant_id, company_id, id),
  CONSTRAINT payment_cash CHECK (method <> 'cash' OR amount < 0 OR (tendered IS NOT NULL AND amount = tendered - change_given)),
  CONSTRAINT payment_change CHECK (change_given = 0 OR method = 'cash'),
  CONSTRAINT payment_card CHECK ((method = 'card_pos') = (card_terminal_id IS NOT NULL AND card_result IS NOT NULL)),
  -- استرداد کارتی در صندوق ممنوع است (پژوهش ۰۷ §۲-۶-۲): مبلغ کارتی همیشه دریافت است
  CONSTRAINT payment_card_no_refund CHECK (method <> 'card_pos' OR amount > 0),
  CONSTRAINT payment_account CHECK ((method = 'on_account') = (party_id IS NOT NULL)),
  CONSTRAINT payment_transfer CHECK ((method IN ('card_to_card','bank_transfer')) = (bank_account_id IS NOT NULL)),
  CONSTRAINT payment_card_refs CHECK ((rrn IS NULL AND stan IS NULL AND masked_pan IS NULL) OR method IN ('card_pos','card_to_card'))
);
SELECT core.enable_tenant_rls('pos.ticket_payment');

-- سریال و دستهٔ کالای فروخته/برگشتی در صندوق (RV-TP-09): کالای برقی گارانتی‌دار و کالای دسته‌ای. فقط با رسید نوشته می‌شود؛
-- post_from_pos از آن inventory.tracking_bundle می‌سازد و سریال تکراری یا ناموجود را به review می‌برد (serial_conflict، بخش ۰۵).
CREATE TABLE IF NOT EXISTS pos.ticket_line_tracking (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  ticket_line_id  uuid NOT NULL,
  seq             smallint NOT NULL CHECK (seq BETWEEN 1 AND 2000),
  serial_no       text CHECK (serial_no ~ '^[0-9A-Za-z][0-9A-Za-z/._-]{0,63}$'),
  batch_no        text CHECK (batch_no ~ '^[0-9A-Za-z][0-9A-Za-z/._-]{0,63}$'),
  expiry_date     date,
  qty             core.qty NOT NULL CHECK (qty > 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, ticket_line_id, seq),
  FOREIGN KEY (tenant_id, ticket_line_id) REFERENCES pos.ticket_line(tenant_id, id),
  CONSTRAINT tracking_kind CHECK (num_nonnulls(serial_no, batch_no) >= 1),
  CONSTRAINT tracking_serial_unit CHECK (serial_no IS NULL OR qty = 1)
);
SELECT core.enable_tenant_rls('pos.ticket_line_tracking');
CREATE UNIQUE INDEX IF NOT EXISTS ticket_line_tracking_serial_uq ON pos.ticket_line_tracking (tenant_id, ticket_line_id, serial_no)
  WHERE serial_no IS NOT NULL;
-- جست‌وجوی مرجوعی‌های یک سطر فروش و فروش‌های یک سطر سفارش باز (ticket_check؛ RV-TP-19)
CREATE INDEX IF NOT EXISTS ticket_line_original_idx ON pos.ticket_line (tenant_id, original_line_id) WHERE original_line_id IS NOT NULL;
-- مالکیت اعلام‌شدهٔ سطر (فروش امانی، D4-3؛ ۰۵ §۵-۱۸): فقط وقتی دستگاه آفلاین آن را از جریان کاتالوگ قطعاً می‌داند — variant «فقط امانی»
-- زیر قرارداد حق‌العملی که صورتحساب مؤدیان دستگاه شناسهٔ قرارداد را روی سطر می‌خواهد. تخصیص مالکیت بقیهٔ سطرها (variant مختلط) در
-- سرور هنگام ثبت رسید است و روی حرکت‌های فاکتور صندوق می‌نشیند (inventory.consignment_allocate)؛ برگشت با consignment_return_allocate.
-- FK به inventory.consignment_agreement در 99 (زنجیرهٔ مستقل 00→40 بی inventory است)؛ هم‌خوانی با سطر فاکتور در ticket_link_check.
ALTER TABLE pos.ticket_line ADD COLUMN IF NOT EXISTS consignment_agreement_id uuid;
CREATE INDEX IF NOT EXISTS ticket_line_open_order_line_idx ON pos.ticket_line (tenant_id, open_order_line_id) WHERE open_order_line_id IS NOT NULL;

-- =====================================================================
-- ۱۸. تریگرهای pos
-- =====================================================================
-- واحد خرد ارز مبالغ صندوق (RV-TP-20؛ همان treasury.minor_unit_guard)
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('ticket','col:currency','{subtotal,order_discount,service_charge,tax_total,rounding_adjustment,tip_amount,total}'),
      ('ticket_line','ticket','{line_gross,line_discount,line_net,tax_amount}'),
      ('ticket_payment','ticket','{amount,tendered,change_given}'),
      ('shift','shift','{opening_float,expected_cash,counted_cash,over_short}'),
      ('cash_movement','shift','{amount}')) AS v(tbl, src, cols) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_minor ON pos.%I', r.tbl);
    EXECUTE format('CREATE TRIGGER trg_minor BEFORE INSERT OR UPDATE ON pos.%I FOR EACH ROW EXECUTE FUNCTION treasury.minor_unit_guard(%s)',
                   r.tbl, (SELECT string_agg(quote_literal(x), ', ') FROM unnest(r.src || r.cols::text[]) x));
  END LOOP;
END $$;

-- هیچ شمارهٔ کامل کارت در متن آزاد صندوق (RV-TP-08). بدنهٔ امضاشدهٔ فرمان دست نمی‌خورد؛ دستگاه فقط masked_pan می‌فرستد.
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES ('ticket','note'), ('ticket_line','note'), ('ticket_payment','reference_no'), ('cash_movement','reason'),
                                 ('open_order','note'), ('open_order_line','note'), ('command_outcome','resolution_note')) AS v(tbl, col) LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = format('pos.%I', r.tbl)::regclass AND conname = r.col || '_no_pan') THEN
      EXECUTE format('ALTER TABLE pos.%I ADD CONSTRAINT %I CHECK (NOT treasury.contains_pan(%I))', r.tbl, r.col || '_no_pan', r.col);
    END IF;
  END LOOP;
END $$;

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['edge_node','terminal','business_day','shift','floor','dining_table','station','printer',
                           'modifier_group','device_sync_state','command_outcome','offline_session','open_order'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON pos.%I', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON pos.%I FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['shift_count','sync_batch','device_command','device_seq_gap','client_id_alias','stream_snapshot','offline_lease'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_append_only ON pos.%I', t);
    EXECUTE format('CREATE TRIGGER trg_append_only BEFORE UPDATE OR DELETE ON pos.%I FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation()', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['terminal','business_day','shift','ticket','ticket_line','ticket_payment','ticket_line_tracking','open_order',
                           'command_outcome','device_sync_state','cash_movement','offline_session','sync_stream_version'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_no_delete ON pos.%I', t);
    EXECUTE format('CREATE TRIGGER trg_no_delete BEFORE DELETE ON pos.%I FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation()', t);
  END LOOP;
END $$;

DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('terminal','walk_in_party_id','INSERT OR UPDATE'), ('open_order','customer_party_id','INSERT OR UPDATE'),
      ('ticket','customer_party_id','INSERT'), ('ticket_payment','party_id','INSERT')) AS v(tbl, col, ev) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON pos.%I', 'trg_party_guard_' || r.col, r.tbl);
    EXECUTE format('CREATE TRIGGER %I BEFORE %s ON pos.%I FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard(%L)',
                   'trg_party_guard_' || r.col, r.ev, r.tbl, r.col);
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION pos.terminal_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE d core.device; s core.number_series; cb treasury.cash_box; v_anon boolean; v_edge_branch uuid; v_pol_hours integer;
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.company_id, NEW.branch_id) IS DISTINCT FROM (OLD.company_id, OLD.branch_id) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'terminal company and branch cannot change');
  END IF;
  IF NEW.device_id IS NOT NULL THEN
    SELECT * INTO d FROM core.device WHERE tenant_id = NEW.tenant_id AND id = NEW.device_id;
    IF d.company_id <> NEW.company_id OR d.branch_id IS DISTINCT FROM NEW.branch_id OR d.kind NOT IN ('pos','windows','android','browser') THEN
      PERFORM core.raise_hk('HK_POS_TERMINAL_DEVICE', 'terminal device must be a POS-capable device of the same company and branch');
    END IF;
  END IF;
  -- شرکت آزمایشی تمرین انتقال داده (D3-3) هرگز به مؤدیان نمی‌فرستد، و شمارهٔ رسید صندوق شمارهٔ قانونی فاکتور است (D3-6)؛ پس
  -- صندوق فعال در شرکت آزمایشی ممنوع است
  IF NEW.status = 'active' AND EXISTS (SELECT 1 FROM core.company co WHERE co.tenant_id = NEW.tenant_id AND co.id = NEW.company_id
                                                                    AND co.kind = 'rehearsal') THEN
    PERFORM core.raise_hk('HK_POS_TERMINAL_REHEARSAL', 'a migration rehearsal company never runs an active POS terminal (D3-3, D3-6)');
  END IF;
  SELECT * INTO s FROM core.number_series WHERE tenant_id = NEW.tenant_id AND id = NEW.receipt_series_id;
  IF s.doc_type <> 'pos.ticket' OR s.allocation <> 'device' OR s.company_id <> NEW.company_id
     OR (NEW.device_id IS NOT NULL AND s.device_id IS DISTINCT FROM NEW.device_id) THEN
    PERFORM core.raise_hk('HK_POS_TERMINAL_SERIES', 'receipt series must be a device-allocated pos.ticket series of this terminal device');
  END IF;
  SELECT * INTO cb FROM treasury.cash_box WHERE tenant_id = NEW.tenant_id AND id = NEW.cash_box_id;
  IF cb.kind <> 'pos_drawer' OR cb.branch_id IS DISTINCT FROM NEW.branch_id OR NOT cb.is_active THEN
    PERFORM core.raise_hk('HK_POS_TERMINAL_CASH_BOX', 'terminal cash box must be an active pos_drawer of the same branch');
  END IF;
  SELECT is_anonymous INTO v_anon FROM parties.party WHERE tenant_id = NEW.tenant_id AND id = NEW.walk_in_party_id;
  IF v_anon IS NOT TRUE THEN
    PERFORM core.raise_hk('HK_POS_TERMINAL_WALK_IN', 'walk-in customer must be an anonymous party');
  END IF;
  IF NEW.edge_node_id IS NOT NULL THEN
    SELECT branch_id INTO v_edge_branch FROM pos.edge_node WHERE tenant_id = NEW.tenant_id AND id = NEW.edge_node_id;
    IF v_edge_branch <> NEW.branch_id THEN
      PERFORM core.raise_hk('HK_POS_TERMINAL_EDGE', 'edge node must be in the terminal branch');
    END IF;
  END IF;
  -- D4-4: سقف آفلاین خود پایانه فقط سخت‌گیرانه‌تر از سقف مؤثر شعبه (که سقف پلتفرم را دارد)؛ هنگام نوشتن همان سیاست سنجیده می‌شود
  -- و سقفِ بعداً پایین‌آمده را pos.offline_cap_hours هنگام صدور اجازه اعمال می‌کند
  IF NEW.offline_policy ? 'max_hours' AND (TG_OP = 'INSERT' OR NEW.offline_policy IS DISTINCT FROM OLD.offline_policy) THEN
    v_pol_hours := CASE WHEN jsonb_typeof(NEW.offline_policy -> 'max_hours') = 'number' AND (NEW.offline_policy ->> 'max_hours') ~ '^[0-9]{1,5}$'
                        THEN (NEW.offline_policy ->> 'max_hours')::integer END;
    IF v_pol_hours IS NULL OR v_pol_hours < 1
       OR v_pol_hours > (core.setting_effective('pos.offline.max_hours', NEW.company_id, NEW.branch_id) #>> '{}')::integer THEN
      PERFORM core.raise_hk('HK_POS_OFFLINE_POLICY',
        'terminal offline_policy.max_hours is a whole number of hours, at least 1 and never above the effective (platform-capped) limit (D4-4)');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.terminal;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.terminal FOR EACH ROW EXECUTE FUNCTION pos.terminal_guard();

CREATE OR REPLACE FUNCTION pos.business_day_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status = 'closed' THEN
    PERFORM core.raise_hk('HK_POS_DAY_CLOSED', 'a closed business day is immutable');
  END IF;
  IF (NEW.company_id, NEW.branch_id, NEW.business_date) IS DISTINCT FROM (OLD.company_id, OLD.branch_id, OLD.business_date) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'business day identity cannot change');
  END IF;
  -- RV-TP-03: تریگر BEFORE UPDATE پس از قفل ردیف اجرا می‌شود (GetTupleForTrigger)، پس اگر شیفتی هم‌زمان با FOR SHARE همین
  -- روز (shift_guard) باز شود، بستن روز منتظر commit آن می‌ماند و این EXISTS با snapshot تازه آن را می‌بیند (آزمون T34)
  IF NEW.status = 'closed' AND EXISTS (SELECT 1 FROM pos.shift s WHERE s.tenant_id = NEW.tenant_id AND s.business_day_id = NEW.id
                                                                    AND s.status = 'open') THEN
    PERFORM core.raise_hk('HK_POS_DAY_OPEN_SHIFTS', 'close all shifts of the business day first');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.business_day;
CREATE TRIGGER trg_guard BEFORE UPDATE ON pos.business_day FOR EACH ROW EXECUTE FUNCTION pos.business_day_guard();

CREATE OR REPLACE FUNCTION pos.shift_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t pos.terminal; b pos.business_day;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO t FROM pos.terminal WHERE tenant_id = NEW.tenant_id AND id = NEW.terminal_id;
    -- RV-TP-03: FOR SHARE با UPDATE بستن روز تعارض دارد؛ پس از commit بستن، وضعیت تازه دیده می‌شود (بدون write-skew)
    SELECT * INTO b FROM pos.business_day WHERE tenant_id = NEW.tenant_id AND id = NEW.business_day_id FOR SHARE;
    IF t.status <> 'active' OR t.cash_box_id <> NEW.cash_box_id OR t.branch_id <> NEW.branch_id
       OR b.branch_id <> NEW.branch_id OR b.company_id <> NEW.company_id OR b.status <> 'open' OR NEW.status <> 'open' THEN
      PERFORM core.raise_hk('HK_POS_SHIFT_CONTEXT', 'a shift opens on an active terminal, its cash box, in an open business day of its branch');
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'closed' THEN
    IF (to_jsonb(NEW) - ARRAY['cash_count_id','ticket_count','net_sales','updated_at','row_version'])
       IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['cash_count_id','ticket_count','net_sales','updated_at','row_version'])
       OR (OLD.cash_count_id IS NOT NULL AND NEW.cash_count_id IS DISTINCT FROM OLD.cash_count_id) THEN
      PERFORM core.raise_hk('HK_POS_SHIFT_CLOSED', 'a closed shift is immutable (cash count link and summary are set once)');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.company_id, NEW.branch_id, NEW.terminal_id, NEW.business_day_id, NEW.cash_box_id, NEW.opened_by, NEW.opened_at, NEW.opening_float, NEW.open_cmd_id)
     IS DISTINCT FROM (OLD.company_id, OLD.branch_id, OLD.terminal_id, OLD.business_day_id, OLD.cash_box_id, OLD.opened_by, OLD.opened_at, OLD.opening_float, OLD.open_cmd_id) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'shift opening data cannot change');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.shift;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.shift FOR EACH ROW EXECUTE FUNCTION pos.shift_guard();

CREATE OR REPLACE FUNCTION pos.cash_movement_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT status, company_id INTO v_status, NEW.company_id FROM pos.shift WHERE tenant_id = NEW.tenant_id AND id = NEW.shift_id;
    IF v_status <> 'open' THEN PERFORM core.raise_hk('HK_POS_SHIFT_CLOSED', 'cash movements need an open shift'); END IF;
    RETURN NEW;
  END IF;
  IF (to_jsonb(NEW) - ARRAY['money_document_id','fund_transfer_id']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['money_document_id','fund_transfer_id'])
     OR (OLD.money_document_id IS NOT NULL AND NEW.money_document_id IS DISTINCT FROM OLD.money_document_id)
     OR (OLD.fund_transfer_id IS NOT NULL AND NEW.fund_transfer_id IS DISTINCT FROM OLD.fund_transfer_id) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'cash movement is immutable; treasury document links are set once');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.cash_movement;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.cash_movement FOR EACH ROW EXECUTE FUNCTION pos.cash_movement_guard();

-- سفارش باز: پس از بسته شدن تغییرناپذیر؛ هر تغییر نسخه را دقیقاً یک واحد بالا می‌برد (هم‌روندی بین صندوق‌ها)
CREATE OR REPLACE FUNCTION pos.open_order_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status <> 'open' THEN
    PERFORM core.raise_hk('HK_POS_ORDER_CLOSED', format('order is %s and immutable', OLD.status));
  END IF;
  IF (NEW.company_id, NEW.branch_id, NEW.terminal_id, NEW.opened_at) IS DISTINCT FROM (OLD.company_id, OLD.branch_id, OLD.terminal_id, OLD.opened_at) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'order identity cannot change');
  END IF;
  IF NEW.version <> OLD.version + 1 THEN
    PERFORM core.raise_hk('HK_POS_ORDER_VERSION', format('order version must advance from %s to %s (got %s)', OLD.version, OLD.version + 1, NEW.version));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.open_order;
CREATE TRIGGER trg_guard BEFORE UPDATE ON pos.open_order FOR EACH ROW EXECUTE FUNCTION pos.open_order_guard();

CREATE OR REPLACE FUNCTION pos.open_order_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_status text;
BEGIN
  IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
  -- شمارندهٔ صورتحساب (فقط ticket_line_apply؛ یکنواخت؛ برابری با رسیدها در ticket_check) حتی پس از بسته شدن سفارش
  IF TG_OP = 'UPDATE' AND (to_jsonb(NEW) - 'billed_qty') = (to_jsonb(OLD) - 'billed_qty') THEN
    IF NEW.billed_qty < OLD.billed_qty THEN
      PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'billed quantity of an order line only grows with its tickets');
    END IF;
    RETURN NEW;
  END IF;
  SELECT status INTO v_status FROM pos.open_order WHERE tenant_id = r.tenant_id AND id = r.order_id;
  IF v_status <> 'open' THEN
    PERFORM core.raise_hk('HK_POS_ORDER_CLOSED', 'lines of a closed order are immutable');
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'pending' THEN
      PERFORM core.raise_hk('HK_POS_ORDER_LINE_SENT', 'a line sent to a station is voided with a reason, never deleted');
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'pending' OR NEW.voided_after_send THEN
      PERFORM core.raise_hk('HK_POS_ORDER_LINE_STATE', 'new order lines are pending');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.order_id, NEW.line_no, NEW.item_id, NEW.variant_id, NEW.uom_id, NEW.parent_line_no)
     IS DISTINCT FROM (OLD.order_id, OLD.line_no, OLD.item_id, OLD.variant_id, OLD.uom_id, OLD.parent_line_no) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'order line identity cannot change');
  END IF;
  IF OLD.status <> 'pending' AND (NEW.qty, NEW.unit_price) IS DISTINCT FROM (OLD.qty, OLD.unit_price) THEN
    PERFORM core.raise_hk('HK_POS_ORDER_LINE_SENT', 'quantity and price of a sent line cannot change; void and re-add');
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NOT ((OLD.status = 'pending' AND NEW.status IN ('sent','voided'))
         OR (OLD.status = 'sent'    AND NEW.status IN ('served','voided'))
         OR (OLD.status = 'served'  AND NEW.status = 'voided')) THEN
      PERFORM core.raise_hk('HK_POS_ORDER_LINE_STATE', format('order line %s -> %s is not allowed', OLD.status, NEW.status));
    END IF;
    IF NEW.status = 'voided' THEN NEW.voided_after_send := (OLD.status <> 'pending'); END IF;
  ELSIF NEW.voided_after_send IS DISTINCT FROM OLD.voided_after_send THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'voided_after_send is derived');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.open_order_line;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON pos.open_order_line FOR EACH ROW EXECUTE FUNCTION pos.open_order_line_guard();

-- قاعدهٔ مستأجر فقط‌خواندنی (RV-X2-09؛ 01 §5-6): در read_only یا suspended، مسیر pos.sync.push و کار pos.command.process در
-- فهرست مجاز حصار نوشتن‌اند، ولی فقط فرمانی پردازش و ثبت می‌شود که روی دستگاه پیش از خروج مستأجر از active رخ داده
-- (occurred_at ≤ core.tenant.status_since): فاکتور فروش، سند مؤدیان و دریافت خزانه در یک UoW. فرمان دیرتر با کد
-- pos.tenant_read_only به review می‌رود و پس از بازگشت به active دوباره pending می‌شود (command_outcome_guard). exporting و
-- archived را خود حصار نوشتن core رد می‌کند (۴۲۳؛ دستگاه صفش را نگه می‌دارد).
CREATE OR REPLACE FUNCTION pos.assert_tenant_accepts(p_tenant uuid, p_occurred_at timestamptz) RETURNS void
LANGUAGE plpgsql STABLE AS $$
DECLARE v_status text; v_since timestamptz;
BEGIN
  SELECT x.status, x.status_since INTO v_status, v_since FROM core.tenant x WHERE x.id = p_tenant;
  IF v_status NOT IN ('active','provisioning') AND p_occurred_at > v_since THEN
    PERFORM core.raise_hk('HK_POS_TENANT_READ_ONLY',
      format('tenant is %s since %s; a command that occurred at %s is processed after the tenant is active again', v_status, v_since, p_occurred_at));
  END IF;
END $$;

-- رسید: منشأ = فرمان امضاشدهٔ همان دستگاه؛ شماره از سری همان دستگاه (D3-6)؛ پس از درج فقط ستون‌های ثبت (یک‌بار) تغییر می‌کنند.
-- درستی پیوندهای ثبت را قید deferred ticket_link_check می‌سنجد.
CREATE OR REPLACE FUNCTION pos.ticket_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE c pos.device_command; t pos.terminal; s pos.shift;
  k_mut CONSTANT text[] := ARRAY['posting_status','sales_doc_id','money_document_id','tax_doc_id','posted_at'];
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.created_xact := pg_current_xact_id();
    SELECT * INTO c FROM pos.device_command WHERE tenant_id = NEW.tenant_id AND cmd_id = NEW.cmd_id;
    SELECT * INTO t FROM pos.terminal WHERE tenant_id = NEW.tenant_id AND id = NEW.terminal_id;
    SELECT * INTO s FROM pos.shift WHERE tenant_id = NEW.tenant_id AND id = NEW.shift_id;
    IF c.device_id IS DISTINCT FROM NEW.device_id
       OR c.type IS DISTINCT FROM (NEW.kind || '.completed') THEN
      PERFORM core.raise_hk('HK_POS_TICKET_SOURCE', 'ticket must come from a matching signed command of its device');
    END IF;
    IF t.device_id IS DISTINCT FROM NEW.device_id OR t.branch_id <> NEW.branch_id
       OR s.terminal_id IS DISTINCT FROM NEW.terminal_id OR s.business_day_id IS DISTINCT FROM NEW.business_day_id THEN
      PERFORM core.raise_hk('HK_POS_TICKET_CONTEXT', 'ticket terminal, device, shift and business day must agree');
    END IF;
    -- رسید = همان شواهد امضاشده (RV-TP-21): شناسه و زمان از بدنهٔ فرمان؛ جمع‌ها در ticket_check
    IF (c.payload ->> 'ticket_id') IS DISTINCT FROM NEW.id::text OR c.occurred_at IS DISTINCT FROM NEW.occurred_at THEN
      PERFORM core.raise_hk('HK_POS_TICKET_PAYLOAD', 'ticket id and occurred_at must equal the signed command payload');
    END IF;
    IF NEW.posting_status <> 'pending' OR num_nonnulls(NEW.sales_doc_id, NEW.money_document_id, NEW.tax_doc_id, NEW.posted_at) > 0 THEN
      PERFORM core.raise_hk('HK_POS_TICKET_POSTING', 'a ticket is stored first and posted afterwards');
    END IF;
    -- شمارهٔ رسید = شمارهٔ قانونی فاکتور (D3-6): ثبت‌شده برای همین رسید روی سری pos.ticket «دستگاهی» همان دستگاه و شرکت، با همان متن
    IF NOT EXISTS (SELECT 1 FROM core.number_issued n JOIN core.number_series ns ON ns.tenant_id = n.tenant_id AND ns.id = n.series_id
                    WHERE n.tenant_id = NEW.tenant_id AND n.id = NEW.number_issued_id AND n.status = 'used'
                      AND n.doc_type = 'pos.ticket' AND n.doc_id = NEW.id AND n.device_id = NEW.device_id AND n.formatted = NEW.ticket_no
                      AND ns.doc_type = 'pos.ticket' AND ns.allocation = 'device' AND ns.device_id = NEW.device_id
                      AND ns.company_id = NEW.company_id) THEN
      PERFORM core.raise_hk('HK_POS_TICKET_NUMBER',
        'ticket number must be issued to this ticket on the device-prefixed pos.ticket series of its own device (receipt number = legal invoice number, D3-6)');
    END IF;
    PERFORM pos.assert_tenant_accepts(NEW.tenant_id, NEW.occurred_at);
    RETURN NEW;
  END IF;
  IF (to_jsonb(NEW) - k_mut) IS DISTINCT FROM (to_jsonb(OLD) - k_mut) THEN
    PERFORM core.raise_hk('HK_POS_TICKET_IMMUTABLE', 'a ticket is immutable (corrections are return tickets)');
  END IF;
  IF (OLD.sales_doc_id IS NOT NULL AND NEW.sales_doc_id IS DISTINCT FROM OLD.sales_doc_id)
     OR (OLD.money_document_id IS NOT NULL AND NEW.money_document_id IS DISTINCT FROM OLD.money_document_id
         AND (SELECT status FROM treasury.money_document WHERE tenant_id = OLD.tenant_id AND id = OLD.money_document_id) <> 'cancelled')
     OR (OLD.tax_doc_id IS NOT NULL AND NEW.tax_doc_id IS DISTINCT FROM OLD.tax_doc_id) THEN
    PERFORM core.raise_hk('HK_POS_TICKET_IMMUTABLE', 'posting links are set once (the receipt link is replaced only after that receipt is cancelled)');
  END IF;
  IF NEW.posting_status IS DISTINCT FROM OLD.posting_status AND NOT (
       (OLD.posting_status = 'pending' AND NEW.posting_status IN ('posted','review','not_applicable'))
    OR (OLD.posting_status = 'review'  AND NEW.posting_status IN ('posted','not_applicable'))) THEN
    PERFORM core.raise_hk('HK_POS_TICKET_POSTING', format('ticket posting %s -> %s is not allowed', OLD.posting_status, NEW.posting_status));
  END IF;
  IF NEW.posting_status = 'posted' AND OLD.posting_status <> 'posted' THEN
    PERFORM pos.assert_tenant_accepts(NEW.tenant_id, NEW.occurred_at);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.ticket;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.ticket FOR EACH ROW EXECUTE FUNCTION pos.ticket_guard();

-- پیوندهای ثبت رسید (deferred؛ CR-C18، D3-6): در commit، روی ردیف جاری رسید. deferred است تا UoW ثبت (فاکتور، سند مؤدیان، رسید خزانه،
-- سپس رسید) به هر ترتیبی نوشته شود، و FK سه‌ستونی 99 (فوری) و قید deferred فاکتور ۰۵ (HK_COMMERCE_NUMBER_LINK، زودتر در صف) پیش از
-- این بسنجند. فاکتور: ثبت‌شدهٔ همین شرکت که pos_ticket_id آن همین رسید و number_issued_id آن همان شمارهٔ رسید است و سند مؤدیان رسید
-- همان سند مؤدیان فاکتور. pos در L6 است و sales را می‌شناسد، ولی زنجیرهٔ مستقل 00→40 بی sales است، پس خواندن پویاست و بی جدول
-- sales.invoice کنار می‌رود. رسید خزانه: سند ثبت‌شده با مبدأ pos برای همین رسید (per_ticket) یا شیفت آن (per_shift).
CREATE OR REPLACE FUNCTION pos.ticket_link_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t pos.ticket; md treasury.money_document; v_co uuid; v_st text; v_num uuid; v_pt uuid; v_tax uuid; v_bad text;
BEGIN
  SELECT * INTO t FROM pos.ticket WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  -- فقط پیوندی که همین رویداد عوض کرده سنجیده می‌شود (مقدار جاری ردیف)
  IF (NEW.sales_doc_id IS DISTINCT FROM OLD.sales_doc_id OR NEW.tax_doc_id IS DISTINCT FROM OLD.tax_doc_id)
     AND t.sales_doc_id IS NOT NULL AND to_regclass('sales.invoice') IS NOT NULL THEN
    EXECUTE 'SELECT company_id, status, number_issued_id, pos_ticket_id, tax_document_id FROM sales.invoice WHERE tenant_id = $1 AND id = $2'
       INTO v_co, v_st, v_num, v_pt, v_tax USING t.tenant_id, t.sales_doc_id;
    IF v_co IS DISTINCT FROM t.company_id OR v_st IS DISTINCT FROM 'posted' OR v_num IS DISTINCT FROM t.number_issued_id
       OR v_pt IS DISTINCT FROM t.id OR (t.tax_doc_id IS NOT NULL AND v_tax IS DISTINCT FROM t.tax_doc_id) THEN
      PERFORM core.raise_hk('HK_POS_TICKET_SALES_LINK',
        format('ticket %s must link the posted POS invoice that carries its number and its Moadian document (invoice %s: status %s, number %s, ticket %s, tax %s)',
               t.id, t.sales_doc_id, v_st, v_num, v_pt, v_tax));
    END IF;
    -- فروش امانی (D4-3): مالکیت اعلام‌شدهٔ هر سطر رسید = قرارداد سطر فاکتور همان سطر (pos_ticket_line_id)؛ مالکیت مصرف‌شدهٔ سرور روی
    -- حرکت‌های همان سطر فاکتور است و ۰۵ (sales.consignment_verify) آن را با سطر می‌سنجد
    IF EXISTS (SELECT 1 FROM pos.ticket_line l WHERE l.tenant_id = t.tenant_id AND l.ticket_id = t.id AND l.consignment_agreement_id IS NOT NULL) THEN
      EXECUTE 'SELECT string_agg(l.line_no::text, '','' ORDER BY l.line_no) FROM pos.ticket_line l
                 LEFT JOIN sales.invoice_line x ON x.tenant_id = l.tenant_id AND x.pos_ticket_line_id = l.id AND x.invoice_id = $3
                WHERE l.tenant_id = $1 AND l.ticket_id = $2 AND l.consignment_agreement_id IS NOT NULL
                  AND x.consignment_agreement_id IS DISTINCT FROM l.consignment_agreement_id'
         INTO v_bad USING t.tenant_id, t.id, t.sales_doc_id;
      IF v_bad IS NOT NULL THEN
        PERFORM core.raise_hk('HK_POS_TICKET_CONSIGN_LINK', format('ticket %s lines %s: the POS invoice line must carry the declared consignment agreement', t.id, v_bad));
      END IF;
    END IF;
  END IF;
  IF NEW.money_document_id IS DISTINCT FROM OLD.money_document_id AND t.money_document_id IS NOT NULL THEN
    SELECT * INTO md FROM treasury.money_document WHERE tenant_id = t.tenant_id AND id = t.money_document_id;
    IF md.origin IS DISTINCT FROM 'pos' OR md.origin_ref IS NULL OR md.origin_ref NOT IN (t.id, t.shift_id) OR md.status <> 'posted' THEN
      PERFORM core.raise_hk('HK_POS_TICKET_RECEIPT_LINK',
        format('ticket %s must link a posted treasury document of origin pos for this ticket or its shift (got origin %s, ref %s, status %s)',
               t.id, md.origin, md.origin_ref, md.status));
    END IF;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_link_check ON pos.ticket;
CREATE CONSTRAINT TRIGGER trg_link_check AFTER UPDATE OF sales_doc_id, tax_doc_id, money_document_id ON pos.ticket
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
  WHEN (NEW.sales_doc_id IS DISTINCT FROM OLD.sales_doc_id OR NEW.tax_doc_id IS DISTINCT FROM OLD.tax_doc_id
        OR NEW.money_document_id IS DISTINCT FROM OLD.money_document_id)
  EXECUTE FUNCTION pos.ticket_link_check();

-- سطر و پرداخت رسید فقط در همان تراکنشِ درج رسید نوشته می‌شوند؛ پس از آن فقط پیوند تراکنش کارت (یک‌بار)
CREATE OR REPLACE FUNCTION pos.ticket_child_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_xact xid8; v_ticket uuid;
  k_ctr CONSTANT text[] := ARRAY['returned_qty','returned_net','returned_tax'];
BEGIN
  IF TG_TABLE_NAME = 'ticket_line_tracking' THEN
    SELECT l.ticket_id INTO v_ticket FROM pos.ticket_line l WHERE l.tenant_id = NEW.tenant_id AND l.id = NEW.ticket_line_id;
  ELSE
    v_ticket := (to_jsonb(NEW) ->> 'ticket_id')::uuid;
  END IF;
  SELECT created_xact INTO v_xact FROM pos.ticket WHERE tenant_id = NEW.tenant_id AND id = v_ticket;
  IF v_xact = pg_current_xact_id() AND (TG_OP = 'INSERT' OR TG_TABLE_NAME <> 'ticket_line'
                                         OR (to_jsonb(NEW) - k_ctr) = (to_jsonb(OLD) - k_ctr)) THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'ticket_payment' THEN
    IF (to_jsonb(NEW) - 'card_txn_id') = (to_jsonb(OLD) - 'card_txn_id') AND (to_jsonb(OLD) ->> 'card_txn_id') IS NULL THEN
      RETURN NEW;
    END IF;
  END IF;
  -- شمارنده‌های مرجوعی سطر فروش: فقط افزایش (ticket_line_apply)؛ برابری با سطرهای برگشتی در ticket_check
  IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'ticket_line' AND (to_jsonb(NEW) - k_ctr) = (to_jsonb(OLD) - k_ctr) THEN
    IF NEW.returned_qty < OLD.returned_qty OR NEW.returned_net < OLD.returned_net OR NEW.returned_tax < OLD.returned_tax THEN
      PERFORM core.raise_hk('HK_POS_TICKET_IMMUTABLE', 'returned counters of a sale line only grow');
    END IF;
    RETURN NEW;
  END IF;
  PERFORM core.raise_hk('HK_POS_TICKET_IMMUTABLE', format('%s rows are written only with their ticket', TG_TABLE_NAME));
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.ticket_line;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.ticket_line FOR EACH ROW EXECUTE FUNCTION pos.ticket_child_guard();
DROP TRIGGER IF EXISTS trg_guard ON pos.ticket_payment;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.ticket_payment FOR EACH ROW EXECUTE FUNCTION pos.ticket_child_guard();
CREATE OR REPLACE FUNCTION pos.ticket_payment_company() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  SELECT company_id INTO NEW.company_id FROM pos.ticket WHERE tenant_id = NEW.tenant_id AND id = NEW.ticket_id;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_company ON pos.ticket_payment;
CREATE TRIGGER trg_company BEFORE INSERT ON pos.ticket_payment FOR EACH ROW EXECUTE FUNCTION pos.ticket_payment_company();
DROP TRIGGER IF EXISTS trg_guard ON pos.ticket_line_tracking;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.ticket_line_tracking FOR EACH ROW EXECUTE FUNCTION pos.ticket_child_guard();

-- سقف مرجوعی و سقف تقسیم صورتحساب زیر قفل ردیف (RV-TP-02): هر سطر برگشتی شمارندهٔ سطر فروش اصلی و هر سطر فروشِ
-- سفارش باز شمارندهٔ سطر سفارش را با UPDATE شرطی بالا می‌برد. دو صندوق هم‌زمان روی یک سطر به ترتیب پیش می‌روند و
-- دومی پس از commit اولی شرط را روی ردیف تازه می‌سنجد (EvalPlanQual)؛ در REPEATABLE READ خطای سریال‌سازی می‌گیرد.
CREATE OR REPLACE FUNCTION pos.ticket_line_apply() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.original_line_id IS NOT NULL THEN
    UPDATE pos.ticket_line o
       SET returned_qty = o.returned_qty + NEW.qty, returned_net = o.returned_net + NEW.line_net,
           returned_tax = o.returned_tax + NEW.tax_amount
     WHERE o.tenant_id = NEW.tenant_id AND o.id = NEW.original_line_id AND o.direction = 'sale'
       AND o.returned_qty + NEW.qty <= o.qty AND o.returned_net + NEW.line_net <= o.line_net
       AND o.returned_tax + NEW.tax_amount <= o.tax_amount;
    IF NOT FOUND THEN
      PERFORM core.raise_hk('HK_POS_RETURN_EXCEEDS',
        format('return of line %s exceeds the sold quantity, net or tax of the original sale line', NEW.original_line_id));
    END IF;
  END IF;
  IF NEW.open_order_line_id IS NOT NULL AND NEW.direction = 'sale' THEN
    UPDATE pos.open_order_line o SET billed_qty = o.billed_qty + NEW.qty
     WHERE o.tenant_id = NEW.tenant_id AND o.id = NEW.open_order_line_id AND o.status <> 'voided' AND o.billed_qty + NEW.qty <= o.qty;
    IF NOT FOUND THEN
      PERFORM core.raise_hk('HK_POS_SPLIT_EXCEEDS', format('order line %s is billed beyond its quantity (or voided)', NEW.open_order_line_id));
    END IF;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_apply ON pos.ticket_line;
CREATE TRIGGER trg_apply AFTER INSERT ON pos.ticket_line FOR EACH ROW EXECUTE FUNCTION pos.ticket_line_apply();

-- در commit: جمع‌ها، علامت‌ها، پرداخت‌ها، سقف مرجوعی و سقف تقسیم صورتحساب
CREATE OR REPLACE FUNCTION pos.ticket_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t pos.ticket; v_minor smallint; v_n int; v_bad int; v_sub numeric; v_tax numeric; v_pay numeric; v_npay int; v_pl jsonb; r record;
        v_xn int; v_xamt numeric; v_xbad int; xr record;
BEGIN
  SELECT * INTO t FROM pos.ticket WHERE tenant_id = NEW.tenant_id AND id = NEW.id;
  SELECT minor_unit INTO v_minor FROM ref.currency WHERE code = t.currency;
  SELECT count(*),
         count(*) FILTER (WHERE line_gross <> trunc(qty * unit_price, v_minor)
                            OR (t.kind = 'sale' AND direction <> 'sale') OR (t.kind = 'return' AND direction <> 'return')),
         coalesce(sum(CASE direction WHEN 'sale' THEN line_net ELSE -line_net END), 0),
         coalesce(sum(CASE direction WHEN 'sale' THEN tax_amount ELSE -tax_amount END), 0)
    INTO v_n, v_bad, v_sub, v_tax
    FROM pos.ticket_line WHERE tenant_id = t.tenant_id AND ticket_id = t.id;
  IF v_n = 0 OR v_bad > 0 THEN
    PERFORM core.raise_hk('HK_POS_TICKET_LINES', format('ticket %s: %s lines, %s inconsistent (gross rounding or direction)', t.id, v_n, v_bad));
  END IF;
  IF t.subtotal <> v_sub OR t.tax_total <> v_tax
     OR t.total <> t.subtotal - t.order_discount + t.service_charge
                   + (CASE WHEN t.prices_include_tax THEN 0 ELSE t.tax_total END) + t.rounding_adjustment THEN
    PERFORM core.raise_hk('HK_POS_TICKET_TOTALS', format('ticket %s totals do not add up (subtotal %s/%s, tax %s/%s, total %s)',
                                                      t.id, t.subtotal, v_sub, t.tax_total, v_tax, t.total));
  END IF;
  SELECT coalesce(sum(amount), 0), count(*) INTO v_pay, v_npay FROM pos.ticket_payment WHERE tenant_id = t.tenant_id AND ticket_id = t.id;
  IF v_pay <> t.total + t.tip_amount THEN
    PERFORM core.raise_hk('HK_POS_TICKET_PAYMENTS', format('ticket %s payments %s <> total %s + tip %s', t.id, v_pay, t.total, t.tip_amount));
  END IF;
  -- جمع‌ها، تعداد سطر و پرداخت و جمع پرداخت = همان payload امضاشده (رشتهٔ دهدهی؛ RV-TP-21، D-T21)
  SELECT payload INTO v_pl FROM pos.device_command WHERE tenant_id = t.tenant_id AND cmd_id = t.cmd_id;
  IF NOT (jsonb_typeof(v_pl -> 'lines') = 'array' AND jsonb_typeof(v_pl -> 'payments') = 'array'
          AND (v_pl ->> 'subtotal') ~ '^-?[0-9]{1,20}(\.[0-9]{1,4})?$' AND (v_pl ->> 'subtotal')::numeric = t.subtotal
          AND (v_pl ->> 'tax_total') ~ '^-?[0-9]{1,20}(\.[0-9]{1,4})?$' AND (v_pl ->> 'tax_total')::numeric = t.tax_total
          AND (v_pl ->> 'tip_amount') ~ '^[0-9]{1,20}(\.[0-9]{1,4})?$' AND (v_pl ->> 'tip_amount')::numeric = t.tip_amount
          AND (v_pl ->> 'total') ~ '^-?[0-9]{1,20}(\.[0-9]{1,4})?$' AND (v_pl ->> 'total')::numeric = t.total
          AND jsonb_array_length(v_pl -> 'lines') = v_n AND jsonb_array_length(v_pl -> 'payments') = v_npay
          AND (SELECT coalesce(sum((x ->> 'amount')::numeric), 0) FROM jsonb_array_elements(v_pl -> 'payments') x
                WHERE (x ->> 'amount') ~ '^-?[0-9]{1,20}(\.[0-9]{1,4})?$') = v_pay
          AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_pl -> 'payments') x WHERE (x ->> 'amount') !~ '^-?[0-9]{1,20}(\.[0-9]{1,4})?$')) IS TRUE THEN
    PERFORM core.raise_hk('HK_POS_TICKET_PAYLOAD', format('ticket %s totals, line count or payments differ from its signed payload', t.id));
  END IF;
  -- مرجوعی: سطر اصلی فروش از رسید اصلی، همان SKU و واحد؛ مبلغ و مالیات هر سطر برگشتی ≤ سهم نسبی سطر فروش (RV-TP-15)؛
  -- شمارنده‌های سطر فروش (سقف زیر قفل در ticket_line_apply) = جمع همهٔ سطرهای برگشتی آن (بدون drift)
  FOR r IN SELECT l.original_line_id, l.variant_id, l.uom_id, l.qty, l.line_net, l.tax_amount FROM pos.ticket_line l
            WHERE l.tenant_id = t.tenant_id AND l.ticket_id = t.id AND l.original_line_id IS NOT NULL LOOP
    IF NOT EXISTS (SELECT 1 FROM pos.ticket_line o
                    WHERE o.tenant_id = t.tenant_id AND o.id = r.original_line_id AND o.direction = 'sale'
                      AND o.variant_id = r.variant_id AND o.uom_id = r.uom_id
                      AND (t.original_ticket_id IS NULL OR o.ticket_id = t.original_ticket_id)
                      AND r.line_net <= ceil(o.line_net * r.qty / o.qty * power(10, v_minor)) / power(10, v_minor)
                      AND r.tax_amount <= ceil(o.tax_amount * r.qty / o.qty * power(10, v_minor)) / power(10, v_minor))
       OR EXISTS (SELECT 1 FROM pos.ticket_line o
                   CROSS JOIN LATERAL (SELECT coalesce(sum(x.qty), 0) AS q, coalesce(sum(x.line_net), 0) AS n, coalesce(sum(x.tax_amount), 0) AS tx
                                         FROM pos.ticket_line x WHERE x.tenant_id = t.tenant_id AND x.original_line_id = o.id) agg
                   WHERE o.tenant_id = t.tenant_id AND o.id = r.original_line_id
                     AND (o.returned_qty, o.returned_net, o.returned_tax) IS DISTINCT FROM (agg.q, agg.n, agg.tx)) THEN
      PERFORM core.raise_hk('HK_POS_RETURN_EXCEEDS', format('return of line %s exceeds or mismatches the original sale', r.original_line_id));
    END IF;
  END LOOP;
  -- تقسیم صورتحساب: شمارندهٔ هر سطر سفارش باز = جمع فروش آن در همهٔ رسیدها، و سطر باطل نشده (سقف در ticket_line_apply)
  FOR r IN SELECT l.open_order_line_id FROM pos.ticket_line l
            WHERE l.tenant_id = t.tenant_id AND l.ticket_id = t.id AND l.open_order_line_id IS NOT NULL LOOP
    IF NOT EXISTS (SELECT 1 FROM pos.open_order_line o
                    WHERE o.tenant_id = t.tenant_id AND o.id = r.open_order_line_id AND o.status <> 'voided'
                      AND o.billed_qty = (SELECT coalesce(sum(x.qty), 0) FROM pos.ticket_line x
                                           WHERE x.tenant_id = t.tenant_id AND x.open_order_line_id = o.id AND x.direction = 'sale')) THEN
      PERFORM core.raise_hk('HK_POS_SPLIT_EXCEEDS', format('order line %s is billed beyond its quantity (or voided)', r.open_order_line_id));
    END IF;
  END LOOP;
  -- نسیه فقط به نام همان مشتری رسید و هرگز مشتری عمومی (RV-TP-16)؛ صورتحساب نوع ۲ مؤدیان فقط نقدی (RV-X2-16، INV-SAL-15)
  IF EXISTS (SELECT 1 FROM pos.ticket_payment p JOIN parties.party pp ON pp.tenant_id = p.tenant_id AND pp.id = p.party_id
              WHERE p.tenant_id = t.tenant_id AND p.ticket_id = t.id AND p.method = 'on_account'
                AND (treasury.canonical_party(t.tenant_id, p.party_id) IS DISTINCT FROM treasury.canonical_party(t.tenant_id, t.customer_party_id)
                     OR pp.is_anonymous)) THEN
    PERFORM core.raise_hk('HK_POS_ON_ACCOUNT_PARTY', format('ticket %s: on-account payment must name the (non-anonymous) ticket customer', t.id));
  END IF;
  IF t.tax_inty = 2 AND EXISTS (SELECT 1 FROM pos.ticket_payment p WHERE p.tenant_id = t.tenant_id AND p.ticket_id = t.id AND p.method = 'on_account') THEN
    PERFORM core.raise_hk('HK_POS_TYPE2_CASH_ONLY', format('ticket %s: a type-2 Moadian invoice cannot be settled on account', t.id));
  END IF;
  IF t.tax_inty = 1 AND (SELECT is_anonymous FROM parties.party WHERE tenant_id = t.tenant_id AND id = t.customer_party_id) THEN
    PERFORM core.raise_hk('HK_POS_TYPE1_BUYER', format('ticket %s: a type-1 Moadian invoice needs an identified buyer', t.id));
  END IF;
  -- تعویض = دو رسید (CR-C18، RV-X2-04): exchange_ref ⇔ پرداخت exchange_credit؛ اعتبار در مرجوعی منفی و در فروش مثبت. رسید فروش
  -- پس از رسید مرجوعیِ همان تعویض می‌آید (همان دستگاه، دنبالهٔ فرمان کوچک‌تر، همان مشتری مؤثر) و دقیقاً همان اعتبار را مصرف می‌کند.
  SELECT count(*), coalesce(sum(amount), 0), count(*) FILTER (WHERE (t.kind = 'return' AND amount >= 0) OR (t.kind = 'sale' AND amount <= 0))
    INTO v_xn, v_xamt, v_xbad FROM pos.ticket_payment WHERE tenant_id = t.tenant_id AND ticket_id = t.id AND method = 'exchange_credit';
  IF (t.exchange_ref IS NULL) <> (v_xn = 0) OR v_xbad > 0 THEN
    PERFORM core.raise_hk('HK_POS_EXCHANGE',
      format('ticket %s: an exchange ticket carries exchange_ref and an exchange_credit payment (negative on the return, positive on the sale)', t.id));
  END IF;
  IF t.kind = 'sale' AND t.exchange_ref IS NOT NULL THEN
    SELECT rt.id, rt.device_id, rt.customer_party_id, rc.device_seq,
           (SELECT coalesce(sum(p.amount), 0) FROM pos.ticket_payment p WHERE p.tenant_id = rt.tenant_id AND p.ticket_id = rt.id AND p.method = 'exchange_credit') AS credit
      INTO xr
      FROM pos.ticket rt JOIN pos.device_command rc ON rc.tenant_id = rt.tenant_id AND rc.cmd_id = rt.cmd_id
     WHERE rt.tenant_id = t.tenant_id AND rt.exchange_ref = t.exchange_ref AND rt.kind = 'return';
    IF xr.id IS NULL OR xr.device_id <> t.device_id
       OR xr.device_seq >= (SELECT dc.device_seq FROM pos.device_command dc WHERE dc.tenant_id = t.tenant_id AND dc.cmd_id = t.cmd_id)
       OR treasury.canonical_party(t.tenant_id, xr.customer_party_id) IS DISTINCT FROM treasury.canonical_party(t.tenant_id, t.customer_party_id)
       OR xr.credit <> -v_xamt THEN
      PERFORM core.raise_hk('HK_POS_EXCHANGE',
        format('ticket %s: the sale of an exchange follows its return ticket of the same device and customer and uses exactly its credit', t.id));
    END IF;
  END IF;
  -- سریال و دسته: اگر سطری ردیابی دارد، جمع مقدار ردیابی = مقدار سطر
  IF EXISTS (SELECT 1 FROM pos.ticket_line l
              WHERE l.tenant_id = t.tenant_id AND l.ticket_id = t.id
                AND EXISTS (SELECT 1 FROM pos.ticket_line_tracking k WHERE k.tenant_id = l.tenant_id AND k.ticket_line_id = l.id)
                AND l.qty <> (SELECT sum(k.qty) FROM pos.ticket_line_tracking k WHERE k.tenant_id = l.tenant_id AND k.ticket_line_id = l.id)) THEN
    PERFORM core.raise_hk('HK_POS_TRACKING_QTY', format('ticket %s: serial/batch quantities must add up to their line quantity', t.id));
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_check ON pos.ticket;
CREATE CONSTRAINT TRIGGER trg_check AFTER INSERT ON pos.ticket
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION pos.ticket_check();

-- ---------- همگام‌سازی ----------
CREATE OR REPLACE FUNCTION pos.sync_state_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.last_seq <> 0 OR NEW.last_hash <> pos.genesis_hash(NEW.device_id) THEN
      PERFORM core.raise_hk('HK_SYNC_STATE_INIT', 'sync state starts at seq 0 with the genesis hash of the device');
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.device_id <> OLD.device_id THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'sync state device cannot change');
  END IF;
  -- سقف پذیرش پس از ابطال: یک‌بار، فقط برای دستگاه باطل یا گم‌شده، و نه کمتر از آنچه رسیده است
  IF (NEW.accept_through_seq, NEW.accept_reason, NEW.accepted_by, NEW.accepted_at)
     IS DISTINCT FROM (OLD.accept_through_seq, OLD.accept_reason, OLD.accepted_by, OLD.accepted_at) THEN
    IF OLD.accept_through_seq IS NOT NULL
       OR NOT EXISTS (SELECT 1 FROM core.device d WHERE d.tenant_id = NEW.tenant_id AND d.id = NEW.device_id AND d.status IN ('revoked','lost'))
       OR NEW.accept_through_seq < OLD.last_seq THEN
      PERFORM core.raise_hk('HK_SYNC_ACCEPT_BOUND', 'the post-revocation acceptance bound is set once, only for a revoked/lost device, and not below the stored head');
    END IF;
  END IF;
  IF (NEW.last_seq, NEW.last_hash) IS DISTINCT FROM (OLD.last_seq, OLD.last_hash)
     AND (NEW.last_seq <> OLD.last_seq + 1
          OR NOT EXISTS (SELECT 1 FROM pos.device_command c WHERE c.tenant_id = NEW.tenant_id AND c.device_id = NEW.device_id
                                                             AND c.device_seq = NEW.last_seq AND c.hash = NEW.last_hash)) THEN
    PERFORM core.raise_hk('HK_SYNC_STATE_ADVANCE', 'sync head advances only with a stored command');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.device_sync_state;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.device_sync_state FOR EACH ROW EXECUTE FUNCTION pos.sync_state_guard();

-- درج فرمان: بدنه با ستون‌ها بخواند، دنباله پیوسته، prev_hash = hash فرمان قبلی (یا genesis)، دستگاه مجاز
CREATE OR REPLACE FUNCTION pos.device_command_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE s pos.device_sync_state; d core.device; b jsonb; bt pos.sync_batch;
BEGIN
  b := NEW.body::jsonb;
  IF jsonb_typeof(b) <> 'object' OR (b ->> 'v') IS DISTINCT FROM '1' OR jsonb_typeof(b -> 'payload') IS DISTINCT FROM 'object'
     OR (b ->> 'cmd_id')::uuid IS DISTINCT FROM NEW.cmd_id OR (b ->> 'device_id')::uuid IS DISTINCT FROM NEW.device_id
     OR (b ->> 'device_seq')::bigint IS DISTINCT FROM NEW.device_seq OR (b ->> 'type') IS DISTINCT FROM NEW.type
     OR (b ->> 'schema_version')::smallint IS DISTINCT FROM NEW.schema_version
     OR (b ->> 'occurred_at')::timestamptz IS DISTINCT FROM NEW.occurred_at
     OR decode(b ->> 'prev_hash', 'hex') IS DISTINCT FROM NEW.prev_hash THEN
    PERFORM core.raise_hk('HK_SYNC_BODY_MISMATCH', 'command columns must equal the signed canonical body (envelope v1)');
  END IF;
  SELECT * INTO bt FROM pos.sync_batch WHERE tenant_id = NEW.tenant_id AND id = NEW.batch_id;
  IF bt.device_id IS DISTINCT FROM NEW.device_id OR NEW.device_seq NOT BETWEEN bt.first_seq AND bt.last_seq
     OR NEW.edge_node_id IS DISTINCT FROM bt.via_edge_node_id THEN
    PERFORM core.raise_hk('HK_SYNC_BATCH_MISMATCH', 'command must belong to its batch envelope (device, seq range, edge relay)');
  END IF;
  SELECT * INTO s FROM pos.device_sync_state WHERE tenant_id = NEW.tenant_id AND device_id = NEW.device_id FOR UPDATE;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_SYNC_NO_STATE', 'device is not provisioned for sync'); END IF;
  IF s.status <> 'ok' THEN
    PERFORM core.raise_hk('HK_SYNC_QUARANTINED', format('device sync is %s', s.status));
  END IF;
  IF NEW.device_seq <> s.last_seq + 1 THEN
    PERFORM core.raise_hk('HK_SYNC_SEQ_GAP', format('expected device_seq %s, got %s', s.last_seq + 1, NEW.device_seq));
  END IF;
  IF NEW.prev_hash <> s.last_hash THEN
    PERFORM core.raise_hk('HK_SYNC_CHAIN_BROKEN', format('prev_hash of seq %s does not match the stored chain head', NEW.device_seq));
  END IF;
  SELECT * INTO d FROM core.device WHERE tenant_id = NEW.tenant_id AND id = NEW.device_id;
  -- دستگاه باطل/گم‌شده (RV-TP-01): occurred_at را خود دستگاه امضا می‌کند و سد امنیتی نیست. فقط تا سقف دنباله‌ای که مدیر
  -- پس از ابطال اعلام کرده پذیرفته می‌شود، و هر فرمان پذیرفته‌شده پرچم after_revocation دارد (اعمال فقط با بازبینی).
  IF d.key_alg <> NEW.sig_alg
     OR NOT (d.status = 'active'
             OR (d.status IN ('revoked','lost') AND s.accept_through_seq IS NOT NULL AND NEW.device_seq <= s.accept_through_seq
                 AND NEW.occurred_at < d.revoked_at)) THEN
    PERFORM core.raise_hk('HK_SYNC_DEVICE_REVOKED',
      'device is not active and the command is beyond the manager-declared acceptance bound (or dated after revocation), or signature algorithm differs');
  END IF;
  NEW.after_revocation := (d.status <> 'active');
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.device_command;
CREATE TRIGGER trg_guard BEFORE INSERT ON pos.device_command FOR EACH ROW EXECUTE FUNCTION pos.device_command_guard();

CREATE OR REPLACE FUNCTION pos.device_command_apply() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE pos.device_sync_state
     SET last_seq = NEW.device_seq, last_hash = NEW.hash, last_cmd_received_at = NEW.received_at,
         highest_occurred_at = greatest(highest_occurred_at, NEW.occurred_at),
         last_clock_offset_ms = NEW.clock_offset_ms,
         max_abs_clock_offset_ms = greatest(coalesce(max_abs_clock_offset_ms, 0), abs(NEW.clock_offset_ms))
   WHERE tenant_id = NEW.tenant_id AND device_id = NEW.device_id;
  INSERT INTO pos.command_outcome (tenant_id, command_id, device_id, device_seq, status)
  VALUES (NEW.tenant_id, NEW.id, NEW.device_id, NEW.device_seq, 'pending');
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_apply ON pos.device_command;
CREATE TRIGGER trg_apply AFTER INSERT ON pos.device_command FOR EACH ROW EXECUTE FUNCTION pos.device_command_apply();

-- نتیجهٔ فرمان: درج فقط «pending» و هم‌خوان با فرمان؛ گذارها محدود؛ پردازش به ترتیب device_seq
CREATE OR REPLACE FUNCTION pos.command_outcome_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE c pos.device_command;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO c FROM pos.device_command WHERE tenant_id = NEW.tenant_id AND id = NEW.command_id;
    IF NEW.status <> 'pending' OR c.device_id <> NEW.device_id OR c.device_seq <> NEW.device_seq THEN
      PERFORM core.raise_hk('HK_SYNC_OUTCOME', 'outcome rows are created pending and mirror their command');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.command_id, NEW.device_id, NEW.device_seq) IS DISTINCT FROM (OLD.command_id, OLD.device_id, OLD.device_seq) THEN
    PERFORM core.raise_hk('HK_TRS_IMMUTABLE_FIELD', 'outcome identity cannot change');
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    -- review با کد pos.tenant_read_only (فرمان پس از خروج مستأجر از active؛ RV-X2-09) پس از بازگشت مستأجر به active بی‌داور دوباره
    -- pending می‌شود تا به ترتیب دستگاه پردازش شود؛ هر review دیگر فقط با داوری انسان applied یا rejected می‌شود
    IF NOT ((OLD.status = 'pending'  AND NEW.status IN ('applied','review','rejected','deferred'))
         OR (OLD.status = 'deferred' AND NEW.status IN ('pending','applied','review','rejected','deferred'))
         OR (OLD.status = 'review'   AND NEW.status IN ('applied','rejected'))
         OR (OLD.status = 'review'   AND NEW.status = 'pending' AND OLD.error_code = 'pos.tenant_read_only'
             AND EXISTS (SELECT 1 FROM core.tenant x WHERE x.id = NEW.tenant_id AND x.status IN ('active','provisioning')))) THEN
      PERFORM core.raise_hk('HK_SYNC_OUTCOME', format('outcome %s -> %s is not allowed', OLD.status, NEW.status));
    END IF;
    IF NEW.status = 'applied' THEN
      PERFORM pos.assert_tenant_accepts(NEW.tenant_id, (SELECT dc.occurred_at FROM pos.device_command dc
                                                         WHERE dc.tenant_id = NEW.tenant_id AND dc.id = NEW.command_id));
    END IF;
    IF OLD.status = 'review' AND NEW.status <> 'pending'
       AND (NEW.resolved_by IS NULL OR NEW.resolved_at IS NULL OR char_length(btrim(coalesce(NEW.resolution_note, ''))) < 5) THEN
      PERFORM core.raise_hk('HK_SYNC_REVIEW_RESOLUTION', 'resolving a review needs resolver, time and a note');
    END IF;
    IF NEW.status = 'applied' AND OLD.status <> 'review'
       AND (SELECT dc.after_revocation FROM pos.device_command dc WHERE dc.tenant_id = NEW.tenant_id AND dc.id = NEW.command_id) THEN
      PERFORM core.raise_hk('HK_SYNC_REVIEW_REQUIRED', 'a command received after its device was revoked is applied only through a resolved review');
    END IF;
    IF OLD.status = 'pending' AND EXISTS (SELECT 1 FROM pos.command_outcome o
                                           WHERE o.tenant_id = NEW.tenant_id AND o.device_id = NEW.device_id
                                             AND o.device_seq < NEW.device_seq AND o.status = 'pending') THEN
      PERFORM core.raise_hk('HK_SYNC_OUT_OF_ORDER', 'commands of a device are processed in device_seq order');
    END IF;
  ELSIF OLD.status IN ('applied','rejected') AND (to_jsonb(NEW) - ARRAY['updated_at','row_version']) IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['updated_at','row_version']) THEN
    PERFORM core.raise_hk('HK_SYNC_OUTCOME', 'final outcomes are immutable');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.command_outcome;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.command_outcome FOR EACH ROW EXECUTE FUNCTION pos.command_outcome_guard();

CREATE OR REPLACE FUNCTION pos.stream_version_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.stream, NEW.scope_key) IS DISTINCT FROM (OLD.stream, OLD.scope_key) OR NEW.version < OLD.version
     OR coalesce(NEW.snapshot_version, -1) < coalesce(OLD.snapshot_version, -1) THEN
    PERFORM core.raise_hk('HK_SYNC_STREAM_VERSION', 'stream versions only move forward');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.sync_stream_version;
CREATE TRIGGER trg_guard BEFORE UPDATE ON pos.sync_stream_version FOR EACH ROW EXECUTE FUNCTION pos.stream_version_guard();

-- تغییر فقط در نسخهٔ جاری جریان درج می‌شود؛ حذف فقط برای فشرده‌سازی پشت snapshot
CREATE OR REPLACE FUNCTION pos.stream_change_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_version bigint; v_snapshot bigint;
BEGIN
  IF TG_OP = 'UPDATE' THEN PERFORM core.raise_hk('HK_IMMUTABLE', 'stream changes are append-only'); END IF;
  SELECT version, snapshot_version INTO v_version, v_snapshot FROM pos.sync_stream_version
   WHERE tenant_id = coalesce(NEW.tenant_id, OLD.tenant_id) AND stream = coalesce(NEW.stream, OLD.stream)
     AND scope_key = coalesce(NEW.scope_key, OLD.scope_key);
  IF TG_OP = 'INSERT' THEN
    IF NEW.version <> v_version THEN
      PERFORM core.raise_hk('HK_SYNC_STREAM_VERSION', format('change must use the current stream version %s (got %s)', v_version, NEW.version));
    END IF;
    RETURN NEW;
  END IF;
  IF v_snapshot IS NULL OR OLD.version > v_snapshot THEN
    PERFORM core.raise_hk('HK_SYNC_STREAM_COMPACTION', 'only changes covered by a snapshot can be compacted');
  END IF;
  RETURN OLD;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.stream_change;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE OR DELETE ON pos.stream_change FOR EACH ROW EXECUTE FUNCTION pos.stream_change_guard();

-- گام نسخهٔ جریان (یک بار در هر تراکنش انتشار تغییرات)
CREATE OR REPLACE FUNCTION pos.bump_stream(p_stream text, p_scope text) RETURNS bigint
LANGUAGE sql AS $$
  INSERT INTO pos.sync_stream_version (tenant_id, stream, scope_key, version)
  VALUES (core.current_tenant_id(), p_stream, p_scope, 1)
  ON CONFLICT (tenant_id, stream, scope_key) DO UPDATE SET version = pos.sync_stream_version.version + 1, updated_at = now()
  RETURNING version
$$;

-- راستی‌آزمایی مستقل زنجیرهٔ یک دستگاه (خروجی خالی = سالم)
CREATE OR REPLACE FUNCTION pos.verify_device_chain(p_device_id uuid)
RETURNS TABLE (device_seq bigint, problem text)
LANGUAGE sql STABLE AS $$
  WITH c AS (
    SELECT d.device_seq, d.prev_hash, d.hash, d.body,
           lag(d.hash) OVER (ORDER BY d.device_seq) AS prev_stored_hash,
           lag(d.device_seq) OVER (ORDER BY d.device_seq) AS prev_seq
      FROM pos.device_command d WHERE d.device_id = p_device_id)
  SELECT c.device_seq, 'hash_mismatch' FROM c WHERE c.hash <> sha256(convert_to(c.body, 'UTF8'))
  UNION ALL
  SELECT c.device_seq, 'seq_gap' FROM c WHERE c.prev_seq IS NOT NULL AND c.device_seq <> c.prev_seq + 1
  UNION ALL
  SELECT c.device_seq, 'first_seq_not_1' FROM c WHERE c.prev_seq IS NULL AND c.device_seq <> 1
  UNION ALL
  SELECT c.device_seq, 'chain_broken' FROM c
   WHERE (c.prev_seq IS NULL AND c.prev_hash <> pos.genesis_hash(p_device_id))
      OR (c.prev_seq IS NOT NULL AND c.prev_hash <> c.prev_stored_hash)
  ORDER BY 1, 2
$$;

-- موانع بستن دوره/سال از نگاه صندوق (RV-X2-13): قلاب YearEndHook و PeriodCloseHook ماژول pos همین را برمی‌گرداند.
-- خالی = مانعی نیست. فرمان حل‌نشده (pending/deferred/review) دستگاه‌های شرکت با occurred_at تا یک روز پس از پایان بازه (روز کاری
-- از نیمه‌شب می‌گذرد)، رسید ثبت‌نشده، روز یا شیفت باز، و نشست آفلاین بازِ آغازشده پیش از پایان بازه.
CREATE OR REPLACE FUNCTION pos.close_blockers(p_company_id uuid, p_from date, p_to date)
RETURNS TABLE (kind text, ref_id uuid, detail text)
LANGUAGE sql STABLE AS $$
  SELECT 'command_unresolved', o.command_id, o.status || ' seq ' || o.device_seq || coalesce(' ' || o.error_code, '')
    FROM pos.command_outcome o
    JOIN pos.device_command c ON c.tenant_id = o.tenant_id AND c.id = o.command_id
    JOIN core.device d ON d.tenant_id = c.tenant_id AND d.id = c.device_id
   WHERE d.company_id = p_company_id AND o.status IN ('pending','deferred','review')
     AND c.occurred_at < (p_to + 2)::timestamptz AND c.occurred_at >= (p_from - 1)::timestamptz
  UNION ALL
  SELECT 'ticket_unposted', t.id, t.ticket_no || ' ' || t.posting_status
    FROM pos.ticket t JOIN pos.business_day b ON b.tenant_id = t.tenant_id AND b.id = t.business_day_id
   WHERE t.company_id = p_company_id AND t.posting_status IN ('pending','review') AND b.business_date BETWEEN p_from AND p_to
  UNION ALL
  SELECT 'business_day_open', b.id, b.business_date::text
    FROM pos.business_day b WHERE b.company_id = p_company_id AND b.status = 'open' AND b.business_date BETWEEN p_from AND p_to
  UNION ALL
  SELECT 'shift_open', s.id, b.business_date::text
    FROM pos.shift s JOIN pos.business_day b ON b.tenant_id = s.tenant_id AND b.id = s.business_day_id
   WHERE s.company_id = p_company_id AND s.status = 'open' AND b.business_date BETWEEN p_from AND p_to
  UNION ALL
  SELECT 'offline_session_open', x.id, x.started_at::text
    FROM pos.offline_session x JOIN pos.terminal tm ON tm.tenant_id = x.tenant_id AND tm.id = x.terminal_id
   WHERE tm.company_id = p_company_id AND x.ended_at IS NULL AND x.started_at < (p_to + 1)::timestamptz
$$;

CREATE OR REPLACE VIEW pos.v_device_sync_health WITH (security_invoker = true) AS
  SELECT s.tenant_id, s.device_id, s.terminal_id, s.last_seq, s.last_cmd_received_at, s.max_abs_clock_offset_ms, s.status,
         (SELECT count(*) FROM pos.command_outcome o WHERE o.tenant_id = s.tenant_id AND o.device_id = s.device_id AND o.status = 'pending') AS pending,
         (SELECT count(*) FROM pos.command_outcome o WHERE o.tenant_id = s.tenant_id AND o.device_id = s.device_id AND o.status = 'review') AS in_review,
         (SELECT count(*) FROM pos.command_outcome o WHERE o.tenant_id = s.tenant_id AND o.device_id = s.device_id AND o.status = 'deferred') AS deferred
    FROM pos.device_sync_state s;

-- ---------- سقف کار صندوق بدون اینترنت (تصمیم مالک D4-4؛ D-T24) ----------
-- سقف مؤثر یک پایانه: کمینهٔ pos.offline.max_hours مؤثر شعبهٔ پایانه (core.setting_effective سقف پلتفرم را هم پیش‌فرض و هم سقف
-- می‌کند) و offline_policy.max_hours خود پایانه (فقط سخت‌گیرانه‌تر).
CREATE OR REPLACE FUNCTION pos.offline_cap_hours(p_terminal_id uuid) RETURNS integer
LANGUAGE sql STABLE AS $$
  SELECT least((core.setting_effective('pos.offline.max_hours', t.company_id, t.branch_id) #>> '{}')::integer,
               coalesce((t.offline_policy ->> 'max_hours')::integer, 32767))
    FROM pos.terminal t WHERE t.id = p_terminal_id
$$;

-- اجازهٔ آفلاین فقط برای پایانهٔ فعال روی دستگاه خودش، با همان سقفی که پایگاه داده حساب می‌کند (برنامه max_hours را خالی می‌گذارد
-- یا همان عدد را می‌دهد)؛ سقف پلتفرم همان لحظه و زمان صدور را خود پایگاه داده می‌نویسد.
CREATE OR REPLACE FUNCTION pos.offline_lease_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t pos.terminal; v_cap integer;
BEGIN
  SELECT * INTO t FROM pos.terminal WHERE tenant_id = NEW.tenant_id AND id = NEW.terminal_id;
  IF t.status IS DISTINCT FROM 'active' OR t.device_id IS DISTINCT FROM NEW.device_id THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_LEASE', 'an offline lease is issued only to an active terminal on its own device');
  END IF;
  v_cap := pos.offline_cap_hours(NEW.terminal_id);
  IF NEW.max_hours IS NULL THEN
    NEW.max_hours := v_cap;
  ELSIF NEW.max_hours <> v_cap THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_LEASE',
      format('lease max_hours %s differs from the effective offline cap %s of the terminal (D4-4)', NEW.max_hours, v_cap));
  END IF;
  NEW.platform_cap_hours := core.setting_platform_cap('pos.offline.max_hours');
  NEW.issued_at := now();
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.offline_lease;
CREATE TRIGGER trg_guard BEFORE INSERT ON pos.offline_lease FOR EACH ROW EXECUTE FUNCTION pos.offline_lease_guard();

-- نشست آفلاین زیر اجازهٔ همان دستگاه و پایانه و دقیقاً با max_hours همان اجازه (دستگاه نمی‌تواند سقف را بزرگ‌تر گزارش کند)؛
-- پس از درج فقط پایان (یک‌بار)، شمارنده‌ها و پرچم گذر (فقط false → true) تغییر می‌کنند.
CREATE OR REPLACE FUNCTION pos.offline_session_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE l pos.offline_lease;
BEGIN
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO l FROM pos.offline_lease WHERE tenant_id = NEW.tenant_id AND id = NEW.lease_id;
    IF l.id IS NULL OR l.device_id <> NEW.device_id OR l.terminal_id <> NEW.terminal_id OR l.max_hours <> NEW.max_hours THEN
      PERFORM core.raise_hk('HK_POS_OFFLINE_LEASE',
        'an offline session runs under a lease of its own device and terminal and carries exactly its max_hours (D4-4)');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.tenant_id, NEW.id, NEW.device_id, NEW.terminal_id, NEW.started_at, NEW.max_hours, NEW.amount_cap, NEW.credit_cap,
      NEW.start_cmd_id, NEW.lease_id)
     IS DISTINCT FROM (OLD.tenant_id, OLD.id, OLD.device_id, OLD.terminal_id, OLD.started_at, OLD.max_hours, OLD.amount_cap, OLD.credit_cap,
      OLD.start_cmd_id, OLD.lease_id) THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_SESSION', 'offline session identity, start, lease and caps are fixed');
  END IF;
  IF OLD.limit_exceeded AND NOT NEW.limit_exceeded THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_SESSION', 'a breached offline cap stays flagged');
  END IF;
  IF OLD.ended_at IS NOT NULL AND (NEW.ended_at, NEW.end_cmd_id) IS DISTINCT FROM (OLD.ended_at, OLD.end_cmd_id) THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_SESSION', 'an ended offline session keeps its end');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_guard ON pos.offline_session;
CREATE TRIGGER trg_guard BEFORE INSERT OR UPDATE ON pos.offline_session FOR EACH ROW EXECUTE FUNCTION pos.offline_session_guard();

-- سنجش سرور هنگام همگام‌سازی (D4-4؛ D-T23): رسید آفلاین مال نشست آفلاین همان دستگاه و پایانه است که پیش از آن آغاز شده. رسیدی که
-- پس از started_at + max_hours رخ داده (دستگاه باید فروش را تا همگام‌سازی موفق مسدود می‌کرد) رد نمی‌شود، چون فروش رخ داده است؛
-- نشست در همان تراکنش limit_exceeded می‌شود و یک ردیف ممیزی pos.offline.limit_exceeded (کنشگر دستگاه، با سقف، شروع و ساعت آفلاین)
-- می‌گیرد. فهرست رسیدهای پس از سقف: pos.v_offline_cap_breach.
CREATE OR REPLACE FUNCTION pos.ticket_offline_cap() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE s pos.offline_session;
BEGIN
  IF NEW.offline_session_id IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO s FROM pos.offline_session WHERE tenant_id = NEW.tenant_id AND id = NEW.offline_session_id FOR UPDATE;
  IF s.device_id <> NEW.device_id OR s.terminal_id <> NEW.terminal_id OR NEW.occurred_at < s.started_at THEN
    PERFORM core.raise_hk('HK_POS_OFFLINE_SESSION',
      'an offline ticket belongs to an offline session of its own device and terminal that started before it');
  END IF;
  IF NEW.occurred_at > s.started_at + make_interval(hours => s.max_hours) AND NOT s.limit_exceeded THEN
    UPDATE pos.offline_session SET limit_exceeded = true WHERE tenant_id = s.tenant_id AND id = s.id;
    INSERT INTO core.audit_log (tenant_id, actor_kind, device_id, action, resource_type, resource_id, company_id, branch_id, reason, details)
    VALUES (NEW.tenant_id, 'device', NEW.device_id, 'pos.offline.limit_exceeded', 'pos.offline_session', s.id, NEW.company_id, NEW.branch_id,
            'offline_hours_cap',
            jsonb_build_object('terminal_id', NEW.terminal_id, 'lease_id', s.lease_id, 'max_hours', s.max_hours, 'started_at', s.started_at,
                               'first_ticket_id', NEW.id, 'ticket_occurred_at', NEW.occurred_at,
                               'hours_offline', round(extract(epoch FROM NEW.occurred_at - s.started_at) / 3600, 2))::text);
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_offline_cap ON pos.ticket;
CREATE TRIGGER trg_offline_cap AFTER INSERT ON pos.ticket FOR EACH ROW EXECUTE FUNCTION pos.ticket_offline_cap();

-- رسیدهای پس از سقف آفلاین (گزارش مدیر و حسابرس؛ D4-4)
CREATE OR REPLACE VIEW pos.v_offline_cap_breach WITH (security_invoker = true) AS
  SELECT x.tenant_id, x.id AS offline_session_id, x.terminal_id, x.device_id, x.lease_id, x.started_at, x.max_hours,
         t.id AS ticket_id, t.ticket_no, t.occurred_at,
         round(extract(epoch FROM t.occurred_at - x.started_at) / 3600, 2) AS hours_offline
    FROM pos.offline_session x
    JOIN pos.ticket t ON t.tenant_id = x.tenant_id AND t.offline_session_id = x.id
   WHERE t.occurred_at > x.started_at + make_interval(hours => x.max_hours);

-- تعویض دو رسید است (return.completed سپس sale.completed با exchange_ref مشترک؛ CR-C18، RV-X2-04): نوع فرمان یک‌رسیدی مختلط حذف
-- می‌شود. فقط وقتی هیچ فرمانی به آن ارجاع ندارد (پیش از انتشار v1)؛ وگرنه منسوخ علامت می‌خورد و دیگر رسیدی از آن ساخته نمی‌شود.
DELETE FROM pos.command_type t WHERE t.type = 'exchange.completed'
   AND NOT EXISTS (SELECT 1 FROM pos.device_command c WHERE c.type = t.type);
UPDATE pos.command_type SET deprecated_at = now() WHERE type = 'exchange.completed' AND deprecated_at IS NULL;

-- =====================================================================
-- ۱۹. ثبت در کاتالوگ‌های ماژول‌های دیگر (ledger و core) — idempotent
-- =====================================================================
INSERT INTO ledger.posting_key (key, owner_module, expected_account_types, is_required, name_fa, introduced_in) VALUES
  ('treasury.cheque_bounced',       'treasury', '{asset}',            false, 'چک‌های برگشتی', '1.0'),
  ('treasury.cheque_receivable_lt', 'treasury', '{asset}',            false, 'اسناد دریافتنی بلندمدت', '1.0'),
  ('treasury.cheque_payable_lt',    'treasury', '{liability}',        false, 'اسناد پرداختنی بلندمدت', '1.0'),
  ('treasury.cheque_protest_cost',  'treasury', '{expense,asset}',    false, 'هزینهٔ گواهی عدم پرداخت / واخواست', '1.0'),
  ('treasury.gateway_clearing',     'treasury', '{asset}',            false, 'واسط درگاه پرداخت اینترنتی', '1.0'),
  ('treasury.cash_in_transit',      'treasury', '{asset}',            false, 'وجوه در راه', '1.0'),
  ('treasury.cash_over_short',      'treasury', '{expense,income}',   false, 'کسری و اضافهٔ صندوق', '1.0'),
  ('treasury.bank_interest_income', 'treasury', '{income}',           false, 'سود سپردهٔ بانکی', '1.0'),
  ('treasury.unidentified_receipt', 'treasury', '{liability}',        false, 'واریزهای نامشخص', '1.0'),
  ('pos.tips_payable',              'pos',      '{liability}',        false, 'انعام پرداختنی به کارکنان', '1.0')
ON CONFLICT (key) DO NOTHING;

INSERT INTO ledger.dimension_type_catalog (code, slot, owner_module, is_hierarchical, name_fa, introduced_in) VALUES
  ('payment_gateway', 1, 'treasury', false, 'درگاه پرداخت', '1.0')
ON CONFLICT (code) DO NOTHING;

INSERT INTO ledger.subledger_source (subledger_kind, owner_module, balance_function, dim_slot, compare_txn, introduced_in) VALUES
  ('cheque_receivable',  'treasury', 'treasury.subledger_cheque_receivable',  1, true, '1.0'),
  ('cheque_payable',     'treasury', 'treasury.subledger_cheque_payable',     1, true, '1.0'),
  ('guarantee_received', 'treasury', 'treasury.subledger_guarantee_received', 1, true, '1.0'),
  ('guarantee_given',    'treasury', 'treasury.subledger_guarantee_given',    1, true, '1.0'),
  ('party',              'treasury', 'treasury.subledger_party',              1, true, '1.0')
ON CONFLICT (subledger_kind) DO NOTHING;

INSERT INTO core.permission (code, module, scope_dimensions, risk, allow_service_account, allow_impersonation_write, description_key, introduced_in) VALUES
  ('treasury.fund.read',              'treasury', '{company,branch,cash_box}', 'normal',    true,  false, 'perm.treasury.fund.read', '1.0'),
  ('treasury.fund.manage',            'treasury', '{company,branch}',          'sensitive', false, false, 'perm.treasury.fund.manage', '1.0'),
  ('treasury.document.read',          'treasury', '{company,branch,cash_box}', 'normal',    true,  false, 'perm.treasury.document.read', '1.0'),
  ('treasury.document.create',        'treasury', '{company,branch,cash_box}', 'normal',    true,  false, 'perm.treasury.document.create', '1.0'),
  ('treasury.document.post',          'treasury', '{company,branch,cash_box}', 'sensitive', true,  false, 'perm.treasury.document.post', '1.0'),
  ('treasury.document.cancel',        'treasury', '{company,branch,cash_box}', 'sensitive', false, false, 'perm.treasury.document.cancel', '1.0'),
  ('treasury.allocation.manage',      'treasury', '{company}',                 'normal',    true,  false, 'perm.treasury.allocation.manage', '1.0'),
  ('treasury.allocation.offset',      'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.allocation.offset', '1.0'),
  ('treasury.write_off.post',         'treasury', '{company}',                 'critical',  false, false, 'perm.treasury.write_off.post', '1.0'),
  -- پیامک یادآوری بدهی (C-AS-09): فقط برای شخصی با رضایت ثبت‌شده؛ ابزار پیشنهادی دستیار به آن وابسته است
  ('treasury.reminder.send',          'treasury', '{company,branch}',          'sensitive', false, false, 'perm.treasury.reminder.send', '1.0'),
  ('treasury.transfer.create',        'treasury', '{company,branch,cash_box}', 'sensitive', true,  false, 'perm.treasury.transfer.create', '1.0'),
  ('treasury.cash_count.post',        'treasury', '{company,branch,cash_box}', 'sensitive', true,  false, 'perm.treasury.cash_count.post', '1.0'),
  ('treasury.petty_cash.claim',       'treasury', '{company,branch}',          'normal',    false, false, 'perm.treasury.petty_cash.claim', '1.0'),
  ('treasury.petty_cash.approve',     'treasury', '{company,branch}',          'sensitive', false, false, 'perm.treasury.petty_cash.approve', '1.0'),
  ('treasury.cheque.read',            'treasury', '{company,branch}',          'normal',    true,  false, 'perm.treasury.cheque.read', '1.0'),
  ('treasury.cheque.manage',          'treasury', '{company,branch}',          'sensitive', true,  false, 'perm.treasury.cheque.manage', '1.0'),
  ('treasury.cheque.cancel',          'treasury', '{company,branch}',          'critical',  false, false, 'perm.treasury.cheque.cancel', '1.0'),
  ('treasury.cheque.print',           'treasury', '{company,branch}',          'sensitive', false, false, 'perm.treasury.cheque.print', '1.0'),
  ('treasury.cheque.override_sayad',  'treasury', '{company,branch}',          'sensitive', false, false, 'perm.treasury.cheque.override_sayad', '1.0'),
  ('treasury.chequebook.manage',      'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.chequebook.manage', '1.0'),
  ('treasury.statement.import',       'treasury', '{company}',                 'normal',    true,  false, 'perm.treasury.statement.import', '1.0'),
  ('treasury.statement.override',     'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.statement.override', '1.0'),
  ('treasury.recon.match',            'treasury', '{company}',                 'normal',    true,  false, 'perm.treasury.recon.match', '1.0'),
  ('treasury.recon.finalize',         'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.recon.finalize', '1.0'),
  ('treasury.recon.rule.manage',      'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.recon.rule.manage', '1.0'),
  ('treasury.card.read',              'treasury', '{company,branch}',          'normal',    true,  false, 'perm.treasury.card.read', '1.0'),
  ('treasury.card.settle',            'treasury', '{company,branch}',          'sensitive', true,  false, 'perm.treasury.card.settle', '1.0'),
  ('treasury.gateway.manage',         'treasury', '{company}',                 'critical',  false, false, 'perm.treasury.gateway.manage', '1.0'),
  ('treasury.gateway.link.create',    'treasury', '{company}',                 'normal',    true,  false, 'perm.treasury.gateway.link.create', '1.0'),
  ('treasury.gateway.read',           'treasury', '{company}',                 'normal',    true,  false, 'perm.treasury.gateway.read', '1.0'),
  ('treasury.inquiry.sheba',          'treasury', '{company}',                 'sensitive', false, false, 'perm.treasury.inquiry.sheba', '1.0'),
  ('pos.terminal.read',               'pos',      '{company,branch,pos_terminal}', 'normal',    true,  false, 'perm.pos.terminal.read', '1.0'),
  ('pos.terminal.manage',             'pos',      '{company,branch}',          'sensitive', false, false, 'perm.pos.terminal.manage', '1.0'),
  ('pos.session.open',                'pos',      '{pos_terminal}',            'normal',    false, false, 'perm.pos.session.open', '1.0'),
  ('pos.shift.open',                  'pos',      '{pos_terminal}',            'normal',    false, false, 'perm.pos.shift.open', '1.0'),
  ('pos.shift.close',                 'pos',      '{pos_terminal}',            'normal',    false, false, 'perm.pos.shift.close', '1.0'),
  ('pos.shift.force_close',           'pos',      '{company,branch}',          'sensitive', false, false, 'perm.pos.shift.force_close', '1.0'),
  ('pos.sale.create',                 'pos',      '{pos_terminal}',            'normal',    false, false, 'perm.pos.sale.create', '1.0'),
  ('pos.sale.discount',               'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.sale.discount', '1.0'),
  ('pos.sale.price_override',         'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.sale.price_override', '1.0'),
  ('pos.sale.on_account',             'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.sale.on_account', '1.0'),
  ('pos.return.create',               'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.return.create', '1.0'),
  ('pos.return.without_receipt',      'pos',      '{pos_terminal}',            'critical',  false, false, 'perm.pos.return.without_receipt', '1.0'),
  ('pos.order.void_sent',             'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.order.void_sent', '1.0'),
  ('pos.cash.movement',               'pos',      '{pos_terminal}',            'sensitive', false, false, 'perm.pos.cash.movement', '1.0'),
  ('pos.sync.review',                 'pos',      '{company,branch}',          'sensitive', false, false, 'perm.pos.sync.review', '1.0'),
  ('pos.sync.recover',                'pos',      '{company,branch}',          'critical',  false, false, 'perm.pos.sync.recover', '1.0'),
  ('pos.menu.manage',                 'pos',      '{company,branch}',          'normal',    false, false, 'perm.pos.menu.manage', '1.0'),
  ('pos.report.read',                 'pos',      '{company,branch,pos_terminal}', 'normal', true, false, 'perm.pos.report.read', '1.0'),
  ('pos.edge.manage',                 'pos',      '{company,branch}',          'critical',  false, false, 'perm.pos.edge.manage', '1.0'),
  ('pos.edge.read',                   'pos',      '{company,branch}',          'normal',    true,  false, 'perm.pos.edge.read', '1.0')
ON CONFLICT (code) DO NOTHING;

-- مدل چاپ نوع‌دار (RV-CORE-26، RV-X3-05؛ 02 §قالب چاپ): رسید صندوق (pos) و صورت‌حساب شخص (treasury). داده را سرویس ماژول
-- می‌سازد؛ قالب html_v1 فقط متغیر ساده می‌خواند. شمارهٔ رسید همان شمارهٔ قانونی فاکتور فروش و سند مؤدیان است (D3-6): invoice_no.
DO $$
BEGIN
  IF to_regclass('core.print_model') IS NOT NULL THEN
    INSERT INTO core.print_model AS m (code, module, schema_version, json_schema, allowed_papers, read_permission, description_key) VALUES
    ('pos.receipt', 'pos', 1, $js${
      "type": "object", "additionalProperties": false,
      "required": ["company_name", "branch_name", "terminal_code", "invoice_no", "issued_at", "kind", "lines", "total", "payments"],
      "properties": {
        "company_name": {"type": "string"}, "economic_code": {"type": ["string", "null"]}, "branch_name": {"type": "string"},
        "terminal_code": {"type": "string"}, "cashier_name": {"type": ["string", "null"]},
        "invoice_no": {"type": "string"}, "issued_at": {"type": "string"}, "kind": {"enum": ["sale", "return"]},
        "original_invoice_no": {"type": ["string", "null"]}, "exchange_ref": {"type": ["string", "null"]},
        "customer_name": {"type": ["string", "null"]}, "table_name": {"type": ["string", "null"]},
        "lines": {"type": "array", "minItems": 1, "items": {"type": "object", "additionalProperties": false,
          "required": ["name", "qty", "unit_price", "line_total"],
          "properties": {"name": {"type": "string"}, "qty": {"type": "string"}, "unit_price": {"type": "string"},
                         "discount": {"type": ["string", "null"]}, "tax": {"type": ["string", "null"]}, "line_total": {"type": "string"},
                         "modifier_of": {"type": ["integer", "null"]}}}},
        "subtotal": {"type": "string"}, "discount": {"type": ["string", "null"]}, "service_charge": {"type": ["string", "null"]},
        "tax_total": {"type": ["string", "null"]}, "rounding": {"type": ["string", "null"]}, "total": {"type": "string"},
        "tip": {"type": ["string", "null"]},
        "payments": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["method", "amount"],
          "properties": {"method": {"type": "string"}, "amount": {"type": "string"}, "masked_pan": {"type": ["string", "null"]},
                         "rrn": {"type": ["string", "null"]}}}},
        "change": {"type": ["string", "null"]},
        "taxid": {"type": ["string", "null"]}, "tax_qr_image": {"type": ["string", "null"], "pattern": "^data:image/svg\\+xml;base64,"},
        "copy_label": {"type": ["string", "null"]}, "footer": {"type": ["string", "null"]}}}$js$::jsonb,
      '{receipt_80,receipt_58}', 'pos.report.read', 'print.pos.receipt'),
    ('treasury.statement', 'treasury', 1, $js${
      "type": "object", "additionalProperties": false,
      "required": ["company_name", "party_name", "from_date", "to_date", "currency", "opening_balance", "rows", "closing_balance"],
      "properties": {
        "company_name": {"type": "string"}, "party_name": {"type": "string"}, "party_code": {"type": ["string", "null"]},
        "from_date": {"type": "string"}, "to_date": {"type": "string"}, "currency": {"type": "string"},
        "opening_balance": {"type": "string"},
        "rows": {"type": "array", "items": {"type": "object", "additionalProperties": false,
          "required": ["date", "doc_type", "doc_no", "debit", "credit", "balance"],
          "properties": {"date": {"type": "string"}, "doc_type": {"type": "string"}, "doc_no": {"type": "string"},
                         "description": {"type": ["string", "null"]}, "due_date": {"type": ["string", "null"]},
                         "debit": {"type": "string"}, "credit": {"type": "string"}, "balance": {"type": "string"}}}},
        "closing_balance": {"type": "string"},
        "open_cheques": {"type": ["array", "null"], "items": {"type": "object"}},
        "aging": {"type": ["object", "null"]}}}$js$::jsonb,
      '{a4,a5}', 'treasury.document.read', 'print.treasury.statement')
    ON CONFLICT (code) DO UPDATE
      SET module = EXCLUDED.module, schema_version = EXCLUDED.schema_version, json_schema = EXCLUDED.json_schema,
          allowed_papers = EXCLUDED.allowed_papers, read_permission = EXCLUDED.read_permission, description_key = EXCLUDED.description_key
      WHERE (m.module, m.schema_version, m.json_schema, m.allowed_papers, m.read_permission, m.description_key)
            IS DISTINCT FROM (EXCLUDED.module, EXCLUDED.schema_version, EXCLUDED.json_schema, EXCLUDED.allowed_papers,
                              EXCLUDED.read_permission, EXCLUDED.description_key);
    INSERT INTO core.print_template_def AS d (code, model_code, paper, body, is_official, rules_param_key, introduced_in) VALUES
      ('pos.receipt.r80', 'pos.receipt', 'receipt_80', $b$<style>@page{size:80mm auto;margin:2mm}body{direction:rtl;font-size:9pt}.c{text-align:center}.b{font-weight:bold}table{width:100%;border-collapse:collapse}td{padding:1px 0}.n{text-align:left}</style>
<div class="c b">{{ company_name }}</div><div class="c">{{ branch_name }} — {{ terminal_code }}</div>
<div>شمارهٔ صورتحساب: <span class="b">{{ invoice_no }}</span></div><div>{{ issued_at }}</div>
{% if kind == 'return' %}<div class="b">برگشت از فروش{% if original_invoice_no %} — اصل {{ original_invoice_no }}{% endif %}</div>{% endif %}
<table>{% for l in lines %}<tr><td>{{ l.name }} × {{ l.qty }}</td><td class="n">{{ l.line_total }}</td></tr>{% endfor %}</table>
<div>جمع: {{ subtotal }}</div>{% if discount %}<div>تخفیف: {{ discount }}</div>{% endif %}{% if service_charge %}<div>حق سرویس: {{ service_charge }}</div>{% endif %}
{% if tax_total %}<div>مالیات و عوارض: {{ tax_total }}</div>{% endif %}<div class="b">مبلغ قابل پرداخت: {{ total }}</div>
{% for p in payments %}<div>{{ p.method }}: {{ p.amount }}{% if p.masked_pan %} ({{ p.masked_pan }}){% endif %}</div>{% endfor %}
{% if taxid %}<div class="c">شمارهٔ مالیاتی: {{ taxid }}</div>{% endif %}{% if tax_qr_image %}<div class="c"><img src="{{ tax_qr_image }}" alt="QR" style="width:30mm"></div>{% endif %}
{% if copy_label %}<div class="c">{{ copy_label }}</div>{% endif %}{% if footer %}<div class="c">{{ footer }}</div>{% endif %}$b$,
       false, NULL, '1.0'),
      ('pos.receipt.r58', 'pos.receipt', 'receipt_58', $b$<style>@page{size:58mm auto;margin:1mm}body{direction:rtl;font-size:8pt}.c{text-align:center}.b{font-weight:bold}</style>
<div class="c b">{{ company_name }}</div><div>شمارهٔ صورتحساب: <span class="b">{{ invoice_no }}</span></div><div>{{ issued_at }}</div>
{% for l in lines %}<div>{{ l.name }} × {{ l.qty }} = {{ l.line_total }}</div>{% endfor %}
<div class="b">مبلغ: {{ total }}</div>{% for p in payments %}<div>{{ p.method }}: {{ p.amount }}</div>{% endfor %}
{% if taxid %}<div class="c">{{ taxid }}</div>{% endif %}{% if tax_qr_image %}<div class="c"><img src="{{ tax_qr_image }}" alt="QR" style="width:24mm"></div>{% endif %}$b$,
       false, NULL, '1.0'),
      ('treasury.statement.a4', 'treasury.statement', 'a4', $b$<style>@page{size:A4;margin:12mm}body{direction:rtl;font-size:10pt}table{width:100%;border-collapse:collapse}th,td{border:1px solid #999;padding:2px 4px}.b{font-weight:bold}</style>
<h3>صورت‌حساب {{ party_name }}{% if party_code %} ({{ party_code }}){% endif %}</h3><div>{{ company_name }} — از {{ from_date }} تا {{ to_date }} — {{ currency }}</div>
<table><tr><th>تاریخ</th><th>سند</th><th>شماره</th><th>شرح</th><th>سررسید</th><th>بدهکار</th><th>بستانکار</th><th>مانده</th></tr>
<tr><td colspan="7">ماندهٔ ابتدای دوره</td><td>{{ opening_balance }}</td></tr>
{% for r in rows %}<tr><td>{{ r.date }}</td><td>{{ r.doc_type }}</td><td>{{ r.doc_no }}</td><td>{{ r.description }}</td><td>{{ r.due_date }}</td><td>{{ r.debit }}</td><td>{{ r.credit }}</td><td>{{ r.balance }}</td></tr>{% endfor %}
<tr class="b"><td colspan="7">ماندهٔ پایان دوره</td><td>{{ closing_balance }}</td></tr></table>$b$,
       false, NULL, '1.0')
    ON CONFLICT (code) DO UPDATE
      SET model_code = EXCLUDED.model_code, paper = EXCLUDED.paper, body = EXCLUDED.body
      WHERE (d.model_code, d.paper, d.body) IS DISTINCT FROM (EXCLUDED.model_code, EXCLUDED.paper, EXCLUDED.body);
  END IF;
END $$;

-- نگهبان لایهٔ دوم دستیار روی جدول‌های ثبت قطعی (RV-CORE-26، 10:C-AS-02؛ INV-POSSEC-06): در تراکنشی که app.actor_via آن دستیار
-- (assistant یا assistant_confirm) یا ناشناخته است، درج ردیف قطعی و گذار پیش‌نویس به وضعیت قطعی رد می‌شود (core.forbid_actor_via،
-- HK_CORE_ACTOR_VIA). تنها نوع پیشنهاد v1 خزانه payment_reminder_sms (human_send) است و هیچ ردیفی در treasury یا pos نمی‌سازد
-- (C-AS-22)، پس پیش‌نویس‌ها هم نیازی به گشایش ندارند؛ این نگهبان فقط ثبت قطعی را می‌بندد.
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT unnest(ARRAY['treasury.open_item','treasury.allocation','treasury.receivable_write_off','treasury.cheque_event',
                               'treasury.card_txn','treasury.card_day_close','treasury.gateway_event','treasury.recon_match',
                               'pos.ticket','pos.cash_movement','pos.shift_count','pos.device_command']) AS tbl LOOP
    PERFORM core.attach_actor_via_guard(r.tbl::regclass);
  END LOOP;
  FOR r IN SELECT * FROM (VALUES
      ('treasury.money_document',      $w$NEW.status <> 'draft'$w$),
      ('treasury.fund_transfer',       $w$NEW.status <> 'draft'$w$),
      ('treasury.cash_count',          $w$NEW.status = 'posted'$w$),
      ('treasury.petty_cash_claim',    $w$NEW.status IN ('approved','posted')$w$),
      ('treasury.card_settlement',     $w$NEW.status <> 'draft'$w$),
      ('treasury.statement_import',    $w$NEW.status = 'committed'$w$),
      ('treasury.bank_reconciliation', $w$NEW.status = 'finalized'$w$)) AS v(tbl, cond) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS "0_actor_via_guard" ON %s', r.tbl);
    EXECUTE format('CREATE TRIGGER "0_actor_via_guard" BEFORE INSERT OR UPDATE OF status ON %s FOR EACH ROW WHEN (%s) '
                   'EXECUTE FUNCTION core.forbid_actor_via()', r.tbl, r.cond);
  END LOOP;
END $$;

INSERT INTO core.role_template_permission (template_code, permission_code)
SELECT v.t, v.p FROM (VALUES
  ('accountant','treasury.fund.read'), ('accountant','treasury.document.read'), ('accountant','treasury.document.create'),
  ('accountant','treasury.document.post'), ('accountant','treasury.allocation.manage'), ('accountant','treasury.cheque.read'),
  ('accountant','treasury.cheque.manage'), ('accountant','treasury.cheque.print'), ('accountant','treasury.statement.import'),
  ('accountant','treasury.recon.match'), ('accountant','treasury.card.read'), ('accountant','treasury.card.settle'),
  ('accountant','treasury.gateway.read'), ('accountant','treasury.gateway.link.create'), ('accountant','treasury.transfer.create'),
  ('accountant','treasury.cash_count.post'), ('accountant','pos.report.read'), ('accountant','pos.sync.review'),
  ('accountant','treasury.reminder.send'),
  ('cashier','pos.session.open'), ('cashier','pos.shift.open'), ('cashier','pos.shift.close'), ('cashier','pos.sale.create'),
  ('cashier','pos.terminal.read'), ('cashier','treasury.petty_cash.claim'),
  ('sales_clerk','treasury.document.read'), ('sales_clerk','treasury.gateway.link.create'),
  ('auditor','treasury.fund.read'), ('auditor','treasury.document.read'), ('auditor','treasury.cheque.read'),
  ('auditor','treasury.card.read'), ('auditor','treasury.gateway.read'), ('auditor','pos.report.read'), ('auditor','pos.terminal.read')
) AS v(t, p)
-- کسی فقط نقشی را می‌دهد که مجوزهایش را خودش دارد (ADR 0016 §۵)؛ بی این سطر مدیر نمی‌توانست صندوق‌دار یا حسابدار اضافه کند
UNION ALL SELECT 'admin', code FROM core.permission WHERE module IN ('treasury','pos')
ON CONFLICT DO NOTHING;

INSERT INTO core.setting_def (key, module, value_type, enum_values, min_value, max_value, allowed_levels, default_value,
                              read_permission, write_permission, description_key, introduced_in) VALUES
  ('treasury.cheque.bounce_target',        'treasury', 'enum', '{bounced_account,party_receivable}', NULL, NULL, '{tenant,company}', '"bounced_account"', NULL, 'core.setting.manage', 'setting.treasury.cheque.bounce_target', '1.0'),
  ('treasury.cheque.protest_cost_target',  'treasury', 'enum', '{expense,party_receivable}', NULL, NULL, '{tenant,company}', '"party_receivable"', NULL, 'core.setting.manage', 'setting.treasury.cheque.protest_cost_target', '1.0'),
  ('treasury.cheque.sayad_accept_required','treasury', 'enum', '{off,warn,block}', NULL, NULL, '{tenant,company}', '"warn"', NULL, 'core.setting.manage', 'setting.treasury.cheque.sayad_accept_required', '1.0'),
  ('treasury.cheque.long_term_months',     'treasury', 'int',  NULL, 1, 60, '{tenant,company}', '12', NULL, 'core.setting.manage', 'setting.treasury.cheque.long_term_months', '1.0'),
  ('treasury.cheque.reminder_days',        'treasury', 'json', NULL, NULL, NULL, '{tenant,company,user}', '[3,1]', NULL, 'core.setting.manage', 'setting.treasury.cheque.reminder_days', '1.0'),
  ('treasury.cheque.sayad_register_reminder_h','treasury', 'int', NULL, 1, 168, '{tenant,company}', '24', NULL, 'core.setting.manage', 'setting.treasury.cheque.sayad_register_reminder_h', '1.0'),
  ('treasury.recon.auto_match_threshold',  'treasury', 'decimal', NULL, 0.5, 1, '{tenant,company}', '"0.95"', NULL, 'core.setting.manage', 'setting.treasury.recon.auto_match_threshold', '1.0'),
  ('treasury.recon.date_window_days',      'treasury', 'int',  NULL, 0, 30, '{tenant,company}', '3', NULL, 'core.setting.manage', 'setting.treasury.recon.date_window_days', '1.0'),
  ('treasury.card.settlement_window_days', 'treasury', 'int',  NULL, 0, 15, '{tenant,company}', '3', NULL, 'core.setting.manage', 'setting.treasury.card.settlement_window_days', '1.0'),
  ('treasury.card.clearing_alert_days',    'treasury', 'int',  NULL, 1, 60, '{tenant,company}', '5', NULL, 'core.setting.manage', 'setting.treasury.card.clearing_alert_days', '1.0'),
  ('treasury.gateway.inquiry_after_min',   'treasury', 'int',  NULL, 1, 1440, '{tenant}', '15', NULL, 'core.setting.manage', 'setting.treasury.gateway.inquiry_after_min', '1.0'),
  ('pos.offline.max_hours',                'pos', 'int',  NULL, 1, 168, '{tenant,company,branch}', '72', NULL, 'core.setting.manage', 'setting.pos.offline.max_hours', '1.0'),
  ('pos.offline.max_amount',               'pos', 'decimal', NULL, 0, NULL, '{tenant,company,branch}', '"0"', NULL, 'core.setting.manage', 'setting.pos.offline.max_amount', '1.0'),
  ('pos.offline.max_credit_amount',        'pos', 'decimal', NULL, 0, NULL, '{tenant,company,branch}', '"0"', NULL, 'core.setting.manage', 'setting.pos.offline.max_credit_amount', '1.0'),
  ('pos.offline.negative_stock',           'pos', 'enum', '{allow_warn,review}', NULL, NULL, '{tenant,company,branch}', '"allow_warn"', NULL, 'core.setting.manage', 'setting.pos.offline.negative_stock', '1.0'),
  ('pos.offline.price_variance_pct',       'pos', 'decimal', NULL, 0, 100, '{tenant,company}', '"0"', NULL, 'core.setting.manage', 'setting.pos.offline.price_variance_pct', '1.0'),
  ('pos.sync.clock_skew_max_s',            'pos', 'int',  NULL, 5, 3600, '{tenant}', '120', NULL, 'core.setting.manage', 'setting.pos.sync.clock_skew_max_s', '1.0'),
  ('pos.gl_posting_mode',                  'pos', 'enum', '{per_ticket,per_shift}', NULL, NULL, '{tenant,company,branch}', '"per_ticket"', NULL, 'core.setting.manage', 'setting.pos.gl_posting_mode', '1.0'),
  ('pos.service_charge.percent',           'pos', 'decimal', NULL, 0, 100, '{tenant,company,branch}', '"0"', NULL, 'core.setting.manage', 'setting.pos.service_charge.percent', '1.0'),
  ('pos.tips.enabled',                     'pos', 'bool', NULL, NULL, NULL, '{tenant,company,branch}', 'false', NULL, 'core.setting.manage', 'setting.pos.tips.enabled', '1.0'),
  ('pos.tax.warn_before_deadline_h',       'pos', 'int',  NULL, 1, 144, '{tenant}', '24', NULL, 'core.setting.manage', 'setting.pos.tax.warn_before_deadline_h', '1.0')
ON CONFLICT (key) DO NOTHING;
-- روزهای پیش از سررسید؛ طرح JSON را سرویس تنظیمات می‌سنجد و فهرست خالی یعنی بی یادآوری
UPDATE core.setting_def SET json_schema = '{"type": "array", "maxItems": 5, "uniqueItems": true,
    "items": {"type": "integer", "minimum": 0, "maximum": 90}}'
 WHERE key = 'treasury.cheque.reminder_days' AND json_schema IS NULL;
-- D4-4: سقف و پیش‌فرض pos.offline.max_hours از تنظیم پلتفرم با همین کلید در حالت مطلوب (core.tenant_entitlement؛ ۰۹ platform_setting،
-- پیش‌فرض ۷۲، بازهٔ امن ۱..۱۶۸)؛ مستأجر، شرکت و شعبه فقط سخت‌گیرانه‌تر (HK_SETTING_ABOVE_PLATFORM_CAP)؛ همگرایی پایگاه پیشین
UPDATE core.setting_def SET platform_cap_key = 'pos.offline.max_hours', max_value = 168
 WHERE key = 'pos.offline.max_hours' AND (platform_cap_key IS DISTINCT FROM 'pos.offline.max_hours' OR max_value IS DISTINCT FROM 168);
-- گام گرد کردن نقدی صندوق تنظیم واحد ۰۵ است (sales.cash_rounding.increment؛ D-C30، CR-C19)؛ تنظیم تکراری pos حذف می‌شود
DELETE FROM core.setting_def d WHERE d.key = 'pos.cash_rounding_increment'
   AND NOT EXISTS (SELECT 1 FROM core.setting_value v WHERE v.setting_key = d.key);

INSERT INTO core.notification_category (code, module, is_mandatory, default_channels, description_key) VALUES
  ('treasury.cheque',   'treasury', false, '{in_app,sms}', 'ntf.treasury.cheque'),
  ('treasury.bank',     'treasury', false, '{in_app}',     'ntf.treasury.bank'),
  ('treasury.gateway',  'treasury', false, '{in_app}',     'ntf.treasury.gateway'),
  ('pos.sync',          'pos',      true,  '{in_app}',     'ntf.pos.sync'),
  ('pos.tax_deadline',  'pos',      true,  '{in_app,sms}', 'ntf.pos.tax_deadline')
ON CONFLICT DO NOTHING;

INSERT INTO core.event_subscriber (subscriber, ordered, max_attempts, requires_webhook_endpoint, introduced_in) VALUES
  ('pos.sync_streams',               true,  25, false, '1.0'),
  ('pos.party_merged',               false, 25, false, '1.0'),
  ('treasury.party_merged',          false, 25, false, '1.0'),
  ('treasury.payee_bank_changed',    false, 10, false, '1.0')
ON CONFLICT DO NOTHING;
-- RV-X1-24: مشترک بی‌اشتراک treasury.open_item_on_cancel حذف شد؛ ابطال قلم باز هم‌تراکنش است (OpenItemService.cancel، CR-T08).
DELETE FROM core.event_subscriber s WHERE s.subscriber = 'treasury.open_item_on_cancel'
   AND NOT EXISTS (SELECT 1 FROM core.event_subscription x WHERE x.subscriber = s.subscriber)
   AND NOT EXISTS (SELECT 1 FROM core.outbox_delivery x WHERE x.subscriber = s.subscriber)
   AND NOT EXISTS (SELECT 1 FROM core.outbox_claim_cursor x WHERE x.subscriber = s.subscriber);
INSERT INTO core.event_subscription (event_type, subscriber) VALUES
  ('catalog.*',                      'pos.sync_streams'),
  ('parties.party.*',                'pos.sync_streams'),
  ('parties.role.changed',           'pos.sync_streams'),
  ('parties.hold.*',                 'pos.sync_streams'),
  ('pos.terminal.*',                 'pos.sync_streams'),
  -- فروش امانی (D4-3): قرارداد حق‌العملی و شناسهٔ مؤدیانش برای سطر رسید آفلاین variant «فقط امانی»
  ('inventory.consignment_agreement.*', 'pos.sync_streams'),
  ('parties.party.merged',           'pos.party_merged'),
  ('parties.party.merged',           'treasury.party_merged'),
  ('parties.bank_account.changed',   'treasury.payee_bank_changed')
ON CONFLICT DO NOTHING;

-- رجیستری صدور مستأجر (.hkx): همهٔ جدول‌های مستأجری این فایل
INSERT INTO core.export_table_registry (schema_name, table_name, module, mode, export_order, secret_columns, note) VALUES
  ('treasury','bank_account',          'treasury', 'rows', 400, '{}', NULL),
  ('treasury','cash_box',              'treasury', 'rows', 402, '{}', NULL),
  ('treasury','petty_cash_fund',       'treasury', 'rows', 404, '{}', NULL),
  ('treasury','card_terminal',         'treasury', 'rows', 406, '{}', NULL),
  ('treasury','gateway_account',       'treasury', 'hook', 408, '{credentials_sealed}', 'credentials are re-sealed for the target KEK by the treasury export hook'),
  ('treasury','money_document',        'treasury', 'rows', 410, '{}', NULL),
  ('treasury','open_item',             'treasury', 'rows', 412, '{}', NULL),
  ('treasury','allocation',            'treasury', 'rows', 414, '{}', NULL),
  ('treasury','receivable_write_off',  'treasury', 'rows', 415, '{}', NULL),
  ('treasury','fund_transfer',         'treasury', 'rows', 416, '{}', NULL),
  ('treasury','cash_count',            'treasury', 'rows', 418, '{}', NULL),
  ('treasury','petty_cash_claim',      'treasury', 'rows', 420, '{}', NULL),
  ('treasury','petty_cash_claim_line', 'treasury', 'rows', 422, '{}', NULL),
  ('treasury','cheque_book',           'treasury', 'rows', 424, '{}', NULL),
  ('treasury','cheque_leaf',           'treasury', 'rows', 426, '{}', NULL),
  ('treasury','cheque',                'treasury', 'rows', 428, '{}', 'verbatim with replica role; post-import hook re-checks event chains and subledger'),
  ('treasury','cheque_event',          'treasury', 'rows', 430, '{}', NULL),
  ('treasury','cheque_sayad_inquiry',  'treasury', 'rows', 432, '{}', NULL),
  ('treasury','cheque_print_template', 'treasury', 'rows', 434, '{}', NULL),
  ('treasury','cheque_print_log',      'treasury', 'rows', 436, '{}', NULL),
  ('treasury','card_txn',              'treasury', 'rows', 438, '{}', NULL),
  ('treasury','card_settlement',       'treasury', 'rows', 440, '{}', NULL),
  ('treasury','card_day_close',        'treasury', 'rows', 442, '{}', NULL),
  ('treasury','gateway_payment',       'treasury', 'rows', 444, '{link_token_hash,card_hash}', NULL),
  ('treasury','gateway_event',         'treasury', 'rows', 446, '{}', NULL),
  ('treasury','money_instrument',      'treasury', 'rows', 448, '{}', NULL),
  ('treasury','money_counter_line',    'treasury', 'rows', 450, '{}', NULL),
  ('treasury','statement_profile',     'treasury', 'rows', 452, '{}', NULL),
  ('treasury','statement_import',      'treasury', 'rows', 454, '{}', NULL),
  ('treasury','statement_line',        'treasury', 'rows', 456, '{}', NULL),
  ('treasury','recon_rule',            'treasury', 'rows', 458, '{}', NULL),
  ('treasury','recon_match',           'treasury', 'rows', 460, '{}', NULL),
  ('treasury','recon_match_item',      'treasury', 'rows', 462, '{}', NULL),
  ('treasury','bank_reconciliation',   'treasury', 'rows', 464, '{}', NULL),
  ('pos','edge_node',                  'pos', 'rows', 600, '{enrollment_code_hash}', NULL),
  ('pos','terminal',                   'pos', 'rows', 602, '{}', NULL),
  ('pos','business_day',               'pos', 'rows', 604, '{}', NULL),
  ('pos','shift',                      'pos', 'rows', 606, '{}', NULL),
  ('pos','shift_count',                'pos', 'rows', 608, '{}', NULL),
  ('pos','cash_movement',              'pos', 'rows', 610, '{}', NULL),
  ('pos','floor',                      'pos', 'rows', 612, '{}', NULL),
  ('pos','dining_table',               'pos', 'rows', 614, '{}', NULL),
  ('pos','station',                    'pos', 'rows', 616, '{}', NULL),
  ('pos','station_route',              'pos', 'rows', 618, '{}', NULL),
  ('pos','printer',                    'pos', 'rows', 620, '{}', NULL),
  ('pos','modifier_group',             'pos', 'rows', 622, '{}', NULL),
  ('pos','modifier_option',            'pos', 'rows', 624, '{}', NULL),
  ('pos','item_modifier_group',        'pos', 'rows', 626, '{}', NULL),
  ('pos','device_sync_state',          'pos', 'rows', 628, '{}', NULL),
  ('pos','sync_batch',                 'pos', 'rows', 630, '{}', NULL),
  ('pos','device_command',             'pos', 'rows', 632, '{}', 'signed evidence; kept verbatim (retention class pos_command)'),
  ('pos','command_outcome',            'pos', 'rows', 634, '{}', NULL),
  ('pos','device_seq_gap',             'pos', 'rows', 636, '{}', NULL),
  ('pos','client_id_alias',            'pos', 'rows', 638, '{}', NULL),
  ('pos','offline_lease',              'pos', 'rows', 639, '{}', NULL),
  ('pos','offline_session',            'pos', 'rows', 640, '{}', NULL),
  ('pos','sync_stream_version',        'pos', 'skip', 642, '{}', 'derived; rebuilt by pos import hook (devices re-bootstrap after a tenant move)'),
  ('pos','stream_change',              'pos', 'skip', 644, '{}', 'derived delta log; rebuilt'),
  ('pos','stream_snapshot',            'pos', 'skip', 646, '{}', 'derived; rebuilt'),
  ('pos','open_order',                 'pos', 'rows', 648, '{}', NULL),
  ('pos','open_order_line',            'pos', 'rows', 650, '{}', NULL),
  ('pos','ticket',                     'pos', 'rows', 652, '{}', NULL),
  ('pos','ticket_line',                'pos', 'rows', 654, '{}', NULL),
  ('pos','ticket_payment',             'pos', 'rows', 656, '{}', NULL),
  ('pos','ticket_line_tracking',       'pos', 'rows', 658, '{}', NULL)
ON CONFLICT DO NOTHING;
-- ستون‌های راز (RV-IT2-11): همگرایی برای پایگاهی که ردیف را پیش‌تر بدون آن‌ها گرفته است
UPDATE core.export_table_registry SET secret_columns = '{link_token_hash,card_hash}'
 WHERE schema_name = 'treasury' AND table_name = 'gateway_payment' AND secret_columns <> '{link_token_hash,card_hash}';
UPDATE core.export_table_registry SET secret_columns = '{enrollment_code_hash}'
 WHERE schema_name = 'pos' AND table_name = 'edge_node' AND secret_columns <> '{enrollment_code_hash}';

-- =====================================================================
-- ۲۰. دسترسی‌ها (کمینه)
-- =====================================================================
GRANT SELECT ON ref.sayad_credit_status, ref.psp TO hk_app, hk_readonly;
GRANT SELECT ON treasury.cheque_state, treasury.cheque_transition, treasury.gateway_provider, treasury.statement_header_synonym,
                treasury.statement_keyword, treasury.statement_profile_global, pos.command_type TO hk_app, hk_readonly;

-- تغییرپذیر با حذف (پیش‌نویس‌ها و پیکربندی؛ تریگرها حذف را به پیش‌نویس محدود می‌کنند)
GRANT SELECT, INSERT, UPDATE, DELETE ON
  treasury.money_document, treasury.money_instrument, treasury.money_counter_line, treasury.fund_transfer, treasury.cash_count,
  treasury.petty_cash_claim, treasury.petty_cash_claim_line, treasury.card_settlement, treasury.statement_line,
  treasury.statement_profile, treasury.recon_rule, treasury.cheque_print_template,
  pos.floor, pos.dining_table, pos.station, pos.station_route, pos.printer, pos.modifier_group, pos.modifier_option,
  pos.item_modifier_group, pos.open_order_line, pos.edge_node
TO hk_app;
-- تغییرپذیر بدون حذف
GRANT SELECT, INSERT, UPDATE ON
  treasury.bank_account, treasury.cash_box, treasury.petty_cash_fund, treasury.card_terminal, treasury.gateway_account,
  treasury.open_item, treasury.allocation, treasury.receivable_write_off, treasury.cheque_book, treasury.cheque_leaf, treasury.cheque, treasury.card_txn,
  treasury.gateway_payment, treasury.statement_import, treasury.recon_match, treasury.recon_match_item, treasury.bank_reconciliation,
  pos.terminal, pos.business_day, pos.shift, pos.cash_movement, pos.device_sync_state, pos.command_outcome, pos.offline_session,
  pos.sync_stream_version, pos.open_order, pos.ticket, pos.ticket_line, pos.ticket_payment
TO hk_app;
GRANT DELETE ON pos.stream_change TO hk_app;   -- فقط فشرده‌سازی پشت snapshot (تریگر)
-- فقط‌افزودنی
GRANT SELECT, INSERT ON
  treasury.cheque_event, treasury.cheque_sayad_inquiry, treasury.cheque_print_log, treasury.gateway_event, treasury.card_day_close,
  pos.shift_count, pos.sync_batch, pos.device_command, pos.device_seq_gap, pos.client_id_alias, pos.stream_change, pos.stream_snapshot,
  pos.ticket_line_tracking, pos.offline_lease
TO hk_app;

-- hk_readonly (و hk_reports که عضو آن است): همه به‌جز ستون‌های راز رجیستری صدور (R-GRANT؛ RV-IT2-11):
-- gateway_account.credentials_sealed، gateway_payment.link_token_hash و card_hash، edge_node.enrollment_code_hash
DO $$
DECLARE r record; cols text; v_secret text[];
BEGIN
  FOR r IN SELECT n.nspname, c.relname, c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('treasury','pos') AND c.relkind IN ('r','v') LOOP
    SELECT coalesce(x.secret_columns, '{}') INTO v_secret FROM core.export_table_registry x
     WHERE x.schema_name = r.nspname AND x.table_name = r.relname;
    IF coalesce(cardinality(v_secret), 0) = 0 THEN
      EXECUTE format('GRANT SELECT ON %I.%I TO hk_readonly', r.nspname, r.relname);
    ELSE
      EXECUTE format('REVOKE SELECT ON %I.%I FROM hk_readonly', r.nspname, r.relname);
      SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum) INTO cols FROM pg_attribute a
       WHERE a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped;
      EXECUTE format('REVOKE SELECT (%s) ON %I.%I FROM hk_readonly', cols, r.nspname, r.relname);
      SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum) INTO cols FROM pg_attribute a
       WHERE a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped AND a.attname <> ALL (v_secret);
      EXECUTE format('GRANT SELECT (%s) ON %I.%I TO hk_readonly', cols, r.nspname, r.relname);
    END IF;
  END LOOP;
END $$;
GRANT SELECT ON treasury.v_open_item, treasury.v_cheque_due, treasury.v_party_cheque_exposure, treasury.v_card_clearing_aging,
                pos.v_device_sync_health, pos.v_offline_cap_breach TO hk_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA treasury, pos TO hk_app, hk_readonly;
