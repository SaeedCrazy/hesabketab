-- =====================================================================
-- آزمون پایگاه داده‌ای 30_commerce.sql (سند: docs/design/05-commerce.md §۷ و §۹)
--
-- اجرا (از ریشهٔ مخزن؛ پایگاه دادهٔ تازه با UTF8):
--   export PGPASSWORD=postgres
--   psql -h localhost -p 5433 -U postgres -d postgres -c "DROP DATABASE IF EXISTS ds_commerce"
--   psql -h localhost -p 5433 -U postgres -d postgres -c "CREATE DATABASE ds_commerce ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'"
--   for f in 00_foundation 10_core 20_ledger 25_masterdata 30_commerce; do
--     psql -h localhost -p 5433 -U postgres -d ds_commerce -v ON_ERROR_STOP=1 -f docs/design/sql/$f.sql; done
--   psql -h localhost -p 5433 -U postgres -d ds_commerce -v ON_ERROR_STOP=1 -f docs/design/sql/tests/30_commerce_test.sql
--
-- ساختار (یک نشست psql که با superuser وصل می‌شود):
--   بخش ۱ (fixture، نقش postgres): مستأجر A (شرکت CA: میانگین موزون، استخر شرکت، دائمی؛ CF: FIFO، استخر انبار؛
--         CP: ادواری) و مستأجر B؛ کاربران و عضویت‌ها؛ کدینگ ir.general و سال مالی ۱۴۰۵؛ کالاها (ساده، بچ/انقضا،
--         سریال، منو با دستور پخت، خدمت، بدون تخفیف، نیمه‌آماده)؛ اشخاص؛ سری شماره؛ توابع کمکی آزمون
--         (c_ok, c_err, c_ctx, c_num, c_journal, c_move).
--   بخش ۲ (assert، «SET ROLE hk_app»؛ نه مالک، NOBYPASSRLS): هر DO block یک تراکنش است و مستأجر را با
--         set_config('app.tenant_id', ..., true) تنظیم می‌کند. موارد منفیِ deferred با SET CONSTRAINTS ALL IMMEDIATE
--         درون زیرتراکنش c_err آزموده می‌شوند. هر شکست «TEST FAILED: ...» است و psql با کد ≠ ۰ خارج می‌شود.
--   بخش ۳: جداسازی مستأجر (مستأجر B) و نقش hk_readonly.
-- خروجی موفق با «ALL 30_commerce TESTS PASSED» پایان می‌یابد.
-- =====================================================================
\set ON_ERROR_STOP 1
\set QUIET 1
SET client_min_messages = warning;

-- =====================================================================
-- بخش ۱: fixture (postgres)
-- =====================================================================
RESET ROLE;
CREATE OR REPLACE FUNCTION public.c_ok(p_cond boolean, p_label text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  IF p_cond IS NOT TRUE THEN RAISE EXCEPTION 'TEST FAILED: %', p_label; END IF;
END $$;

-- اجرای SQL در زیرتراکنش؛ تریگرهای deferred همان‌جا اجرا می‌شوند؛ خطا باید با الگو (regex روی پیام یا SQLSTATE) بخواند
CREATE OR REPLACE FUNCTION public.c_err(p_sql text, p_pattern text, p_label text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v_state text; v_msg text;
BEGIN
  BEGIN
    EXECUTE p_sql;
    EXECUTE 'SET CONSTRAINTS ALL IMMEDIATE';
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE, v_msg = MESSAGE_TEXT;
    IF v_state ~ ('^(' || p_pattern || ')$') OR v_msg ~ p_pattern THEN RETURN; END IF;
    RAISE EXCEPTION 'TEST FAILED: % — expected /%/, got % %', p_label, p_pattern, v_state, v_msg;
  END;
  RAISE EXCEPTION 'TEST FAILED: % — statement succeeded but must fail', p_label;
END $$;

CREATE OR REPLACE FUNCTION public.c_ctx(p_tenant text) RETURNS void
LANGUAGE sql AS $$
  SELECT set_config('app.tenant_id', CASE p_tenant WHEN 'A' THEN '30a00000-0000-7000-8000-000000000001'
                                                    WHEN 'B' THEN '30b00000-0000-7000-8000-000000000001' ELSE '' END, true),
         set_config('app.user_id', CASE p_tenant WHEN 'A' THEN '30a00000-0000-7000-8000-00000000aa01'
                                                  WHEN 'B' THEN '30b00000-0000-7000-8000-00000000aa01' ELSE '' END, true);
$$;

-- شمارهٔ بی‌فاصله برای یک سند (سری پیش‌فرض شرکت/نوع)
CREATE OR REPLACE FUNCTION public.c_num(p_company uuid, p_doc_type text, p_doc_id uuid) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_series uuid; r record;
BEGIN
  SELECT s.id INTO v_series FROM core.number_series s WHERE s.company_id = p_company AND s.doc_type = p_doc_type AND s.is_default;
  SELECT * INTO r FROM core.number_next(v_series, 'all', p_doc_type || '-{seq}', p_doc_type, p_doc_id);
  RETURN r.number_id;
END $$;
CREATE OR REPLACE FUNCTION public.c_no(p_number uuid) RETURNS text
LANGUAGE sql STABLE AS $$ SELECT formatted FROM core.number_issued WHERE id = p_number $$;

-- سند حسابداری آزمایشی با مرجع مبدأ (در تولید: LedgerPostingService.post)
CREATE OR REPLACE FUNCTION public.c_journal(p_company uuid, p_date date, p_module text, p_doc_type text, p_doc_id uuid,
                                            p_event text DEFAULT 'post') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_id uuid := uuidv7(); v_fy uuid; v_ref bigint; a1 uuid; a2 uuid;
BEGIN
  SELECT f.id INTO v_fy FROM ledger.fiscal_year f WHERE f.company_id = p_company AND p_date BETWEEN f.start_date AND f.end_date;
  SELECT coalesce(max(j.reference_no), 0) + 1 INTO v_ref FROM ledger.journal j WHERE j.company_id = p_company AND j.fiscal_year_id = v_fy;
  SELECT id INTO a1 FROM ledger.account WHERE company_id = p_company AND code = '7303';
  SELECT id INTO a2 FROM ledger.account WHERE company_id = p_company AND code = '6202';
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, journal_date, journal_type, status, reference_no, reference_text,
                              source_module, source_doc_type, source_doc_id, source_event, base_currency, line_count,
                              total_debit_base, total_credit_base, description)
  VALUES (core.current_tenant_id(), v_id, p_company, v_fy, p_date, 'module', 'temporary', v_ref, 'T-' || v_ref,
          p_module, p_doc_type, p_doc_id, p_event, 'IRR', 2, 1, 1, 'آزمون بازرگانی');
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, account_id, currency, exchange_rate, debit_txn, credit_txn, debit_base, credit_base)
  VALUES (core.current_tenant_id(), v_id, 1, a1, 'IRR', 1, 1, 0, 1, 0),
         (core.current_tenant_id(), v_id, 2, a2, 'IRR', 1, 0, 1, 0, 1);
  RETURN v_id;
END $$;

-- سند حسابداری واقعی از کلیدهای ثبت (در تولید: LedgerPostingService.post): سطرها [{key, dr|cr, party?, acct?}]؛ مبلغ منفی به طرف
-- دیگر می‌رود و صفر حذف می‌شود؛ حساب با ledger.resolve_account؛ بُعد شخص (جایگاه ۱) از ledger.dimension_value.party_id.
CREATE OR REPLACE FUNCTION public.c_jr(p_company uuid, p_date date, p_module text, p_doc_type text, p_doc_id uuid, p_event text,
                                       p_lines jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_id uuid := uuidv7(); v_fy uuid; v_ref bigint; v_tot numeric; v_cnt int; v_br uuid; v_memo numeric;
BEGIN
  SELECT f.id INTO v_fy FROM ledger.fiscal_year f WHERE f.company_id = p_company AND p_date BETWEEN f.start_date AND f.end_date;
  SELECT coalesce(max(j.reference_no), 0) + 1 INTO v_ref FROM ledger.journal j WHERE j.company_id = p_company AND j.fiscal_year_id = v_fy;
  SELECT b.id INTO v_br FROM core.branch b WHERE b.company_id = p_company ORDER BY b.code LIMIT 1;
  CREATE TEMP TABLE IF NOT EXISTS c_jr_lines (ord int, acct uuid, key text, amt numeric, party uuid) ON COMMIT DROP;
  DELETE FROM c_jr_lines;
  INSERT INTO c_jr_lines
  SELECT o.ord::int, coalesce((o.l->>'acct')::uuid, (SELECT r.account_id FROM ledger.resolve_account(p_company, o.l->>'key', p_date, '{}'::jsonb) r)),
         o.l->>'key', coalesce((o.l->>'dr')::numeric, 0) - coalesce((o.l->>'cr')::numeric, 0), (o.l->>'party')::uuid
    FROM jsonb_array_elements(p_lines) WITH ORDINALITY o(l, ord)
   WHERE coalesce((o.l->>'dr')::numeric, 0) - coalesce((o.l->>'cr')::numeric, 0) <> 0;
  SELECT coalesce(sum(greatest(amt, 0)), 0), count(*) INTO v_tot, v_cnt FROM c_jr_lines;
  IF v_cnt = 0 THEN RETURN NULL; END IF;
  -- سطرهای انتظامی (امانی، D4-3) جمع انتظامی جدا دارند
  SELECT coalesce(sum(greatest(x.amt, 0)), 0) INTO v_memo FROM c_jr_lines x JOIN ledger.account a ON a.id = x.acct WHERE a.account_type = 'memo';
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, journal_date, journal_type, status, reference_no, reference_text,
                              source_module, source_doc_type, source_doc_id, source_event, base_currency, line_count,
                              total_debit_base, total_credit_base, memo_debit_base, memo_credit_base, description)
  VALUES (core.current_tenant_id(), v_id, p_company, v_fy, p_date, 'module', 'temporary', v_ref, 'T-' || v_ref,
          p_module, p_doc_type, p_doc_id, p_event, 'IRR', v_cnt, v_tot, v_tot, v_memo, v_memo, 'آزمون بازرگانی: ' || p_doc_type);
  INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, account_id, branch_id, dim1_id, currency, exchange_rate,
                                   debit_txn, credit_txn, debit_base, credit_base, posting_key)
  SELECT core.current_tenant_id(), v_id, row_number() OVER (ORDER BY x.ord), x.acct,
         CASE WHEN a.branch_rule <> 'forbidden' THEN v_br END,
         (SELECT dv.id FROM ledger.dimension_value dv WHERE dv.party_id = x.party AND dv.merged_into_id IS NULL LIMIT 1),
         'IRR', 1, greatest(x.amt, 0), greatest(-x.amt, 0), greatest(x.amt, 0), greatest(-x.amt, 0), x.key
    FROM c_jr_lines x JOIN ledger.account a ON a.id = x.acct;
  RETURN v_id;
END $$;

-- سند موجودی (source_module='inventory') از حرکت‌های زندهٔ سند(ها): برای هر (حساب موجودی، کلید طرف مقابل) ارزش لایه‌های move و
-- تسویه؛ ارزش صفر ← بی‌سند (NULL). p_off: انحراف عمدی برای آزمون منفی.
CREATE OR REPLACE FUNCTION public.c_stock_jr(p_company uuid, p_date date, p_doc_type text, p_doc_id uuid, p_docs uuid[],
                                             p_event text DEFAULT 'post', p_reversals boolean DEFAULT false, p_off numeric DEFAULT 0)
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE v_lines jsonb;
BEGIN
  SELECT jsonb_agg(x) INTO v_lines FROM (
    SELECT jsonb_build_object('acct', m.asset_account_id, 'key', 'inventory.asset', 'dr', sum(l.value) + p_off) AS x
      FROM inventory.stock_move m JOIN inventory.valuation_layer l ON l.move_id = m.id AND l.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = ANY (p_docs) AND m.asset_account_id IS NOT NULL AND (m.reversal_of_move_id IS NOT NULL) = p_reversals
     GROUP BY m.asset_account_id, m.contra_posting_key
    UNION ALL
    SELECT jsonb_build_object('key', m.contra_posting_key, 'cr', sum(l.value) + p_off)
      FROM inventory.stock_move m JOIN inventory.valuation_layer l ON l.move_id = m.id AND l.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = ANY (p_docs) AND m.asset_account_id IS NOT NULL AND (m.reversal_of_move_id IS NOT NULL) = p_reversals
     GROUP BY m.asset_account_id, m.contra_posting_key) q;
  IF v_lines IS NULL THEN RETURN NULL; END IF;
  RETURN public.c_jr(p_company, p_date, 'inventory', p_doc_type, p_doc_id, p_event, v_lines);
END $$;

-- برگشت یک سند GL (در تولید: LedgerPostingService.reverse_by_source)
CREATE OR REPLACE FUNCTION public.c_rev_jr(p_journal uuid, p_date date, p_event text DEFAULT 'cancel') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_ref bigint; j ledger.journal;
BEGIN
  IF p_journal IS NULL THEN RETURN NULL; END IF;
  SELECT * INTO j FROM ledger.journal WHERE id = p_journal;
  SELECT coalesce(max(x.reference_no), 0) + 1 INTO v_ref FROM ledger.journal x WHERE x.company_id = j.company_id AND x.fiscal_year_id = j.fiscal_year_id;
  RETURN ledger.reverse_journal(p_journal, uuidv7(), p_date, v_ref, 'R-' || v_ref, NULL, p_event);
END $$;

-- درج حرکت انبار با پیش‌فرض‌ها: {"company","wh","item","variant","kind","qty","date", اختیاری: "rule","value","cost",
-- "unknown","src","rev","group","batch","uom","qty_uom","doc","line","origin","party","acct","id"}
CREATE OR REPLACE FUNCTION public.c_move(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE r inventory.stock_move;
BEGIN
  r.tenant_id := core.current_tenant_id();
  r.id := coalesce((p->>'id')::uuid, uuidv7());
  r.company_id := (p->>'company')::uuid; r.warehouse_id := (p->>'wh')::uuid;
  r.item_id := (p->>'item')::uuid; r.variant_id := (p->>'variant')::uuid; r.batch_id := (p->>'batch')::uuid;
  r.move_date := (p->>'date')::date; r.move_kind := p->>'kind'; r.qty_base := (p->>'qty')::numeric;
  r.uom_id := coalesce((p->>'uom')::uuid, (SELECT s.base_uom_id FROM catalog.v_sku s WHERE s.variant_id = r.variant_id));
  r.qty_uom := coalesce((p->>'qty_uom')::numeric, abs(r.qty_base));
  r.valuation_rule := coalesce(p->>'rule', CASE WHEN p ? 'rev' THEN 'reverse'
                                                 WHEN inventory.kind_sign(r.move_kind) > 0 THEN 'input' ELSE 'pool_out' END);
  r.input_value := (p->>'value')::numeric; r.input_unit_cost := (p->>'cost')::numeric;
  r.input_cost_status := CASE WHEN p ? 'unknown' THEN 'unknown' ELSE 'known' END;
  r.cost_source_move_id := (p->>'src')::uuid; r.reversal_of_move_id := (p->>'rev')::uuid; r.cost_group_id := (p->>'group')::uuid;
  r.party_id := (p->>'party')::uuid; r.asset_account_id := (p->>'acct')::uuid;
  -- شبیه سرویس (D-C13): در حالت دائمی حساب موجودی حل‌شده روی حرکت می‌نشیند (گزینهٔ no_acct برای آزمون منفی)
  r.consignment_agreement_id := (p->>'agreement')::uuid;      -- بُعد مالکیت (امانی، D4-3)
  IF r.asset_account_id IS NULL AND NOT p ? 'no_acct' AND r.reversal_of_move_id IS NULL AND r.consignment_agreement_id IS NULL
     AND (SELECT x.inventory_mode FROM inventory.company_policy x WHERE x.company_id = r.company_id AND x.effective_from <= r.move_date
           ORDER BY x.effective_from DESC LIMIT 1) = 'perpetual' THEN
    -- انبار امانت‌گیر (D4-3): کالای ما نزد امانت‌گیر روی حساب inventory.consigned_out
    SELECT a.account_id INTO r.asset_account_id
      FROM ledger.resolve_account(r.company_id, CASE WHEN (SELECT w.kind FROM inventory.warehouse w WHERE w.id = r.warehouse_id) = 'consignee'
                                                     THEN 'inventory.consigned_out' ELSE 'inventory.asset' END, r.move_date, '{}'::jsonb) a;
  END IF;
  IF r.reversal_of_move_id IS NOT NULL AND NOT p ? 'acct' THEN
    SELECT m.asset_account_id INTO r.asset_account_id FROM inventory.stock_move m WHERE m.id = r.reversal_of_move_id;
  END IF;
  r.contra_posting_key := p->>'contra';
  r.source_module := coalesce(p->>'module', 'inventory'); r.source_doc_type := coalesce(p->>'doc_type', 'inventory.test');
  r.source_doc_id := coalesce((p->>'doc')::uuid, uuidv7()); r.source_line_id := (p->>'line')::uuid;
  r.origin := coalesce(p->>'origin', 'online');
  -- فروش آفلاین فقط از دستگاه صندوق و برای سند فروش (RV-COM-20)
  IF r.origin = 'offline_device' THEN
    r.device_id := coalesce((p->>'device')::uuid, public.k('DEV1'));
    r.source_module := coalesce(p->>'module', 'sales'); r.source_doc_type := coalesce(p->>'doc_type', 'sales.invoice');
  END IF;
  INSERT INTO inventory.stock_move SELECT r.*;
  RETURN r.id;
END $$;
CREATE OR REPLACE FUNCTION public.c_mval(p_move uuid) RETURNS numeric
LANGUAGE sql STABLE AS $$ SELECT coalesce(sum(value), 0) FROM inventory.valuation_layer WHERE move_id = p_move $$;
GRANT EXECUTE ON FUNCTION public.c_ok(boolean, text), public.c_err(text, text, text), public.c_ctx(text),
  public.c_num(uuid, text, uuid), public.c_no(uuid), public.c_journal(uuid, date, text, text, uuid, text),
  public.c_move(jsonb), public.c_mval(uuid), public.c_jr(uuid, date, text, text, uuid, text, jsonb),
  public.c_stock_jr(uuid, date, text, uuid, uuid[], text, boolean, numeric), public.c_rev_jr(uuid, date, text) TO hk_app, hk_readonly;


-- نام‌های کوتاه شناسه‌های fixture
CREATE TABLE IF NOT EXISTS public.c_key (name text PRIMARY KEY, id uuid NOT NULL);
INSERT INTO public.c_key VALUES
  ('A','30a00000-0000-7000-8000-000000000001'), ('B','30b00000-0000-7000-8000-000000000001'),
  ('CA','30a00000-0000-7000-8000-0000000000c1'), ('CF','30a00000-0000-7000-8000-0000000000c2'), ('CP','30a00000-0000-7000-8000-0000000000c3'),
  ('CB','30b00000-0000-7000-8000-0000000000c1'), ('BA','30a00000-0000-7000-8000-0000000000b1'), ('BF','30a00000-0000-7000-8000-0000000000b2'),
  ('BP','30a00000-0000-7000-8000-0000000000b3'), ('BB','30b00000-0000-7000-8000-0000000000b1'),
  ('U1','30a00000-0000-7000-8000-00000000aa01'), ('U2','30a00000-0000-7000-8000-00000000aa02'), ('UB','30b00000-0000-7000-8000-00000000aa01'),
  ('W1','30a00000-0000-7000-8000-00000000d001'), ('W2','30a00000-0000-7000-8000-00000000d002'), ('WT','30a00000-0000-7000-8000-00000000d003'),
  ('F1','30a00000-0000-7000-8000-00000000d011'), ('F2','30a00000-0000-7000-8000-00000000d012'), ('FT','30a00000-0000-7000-8000-00000000d013'),
  ('P1','30a00000-0000-7000-8000-00000000d021'),
  ('PCS','30a00000-0000-7000-8000-00000000c001'), ('CTN','30a00000-0000-7000-8000-00000000c002'), ('KG','30a00000-0000-7000-8000-00000000c003'),
  ('CUP','30a00000-0000-7000-8000-00000000c006'),
  ('I.X','30a00000-0000-7000-8000-00000000c101'), ('V.X','30a00000-0000-7000-8000-00000000c111'),
  ('I.MILK','30a00000-0000-7000-8000-00000000c102'), ('V.MILK','30a00000-0000-7000-8000-00000000c112'),
  ('I.TV','30a00000-0000-7000-8000-00000000c103'), ('V.TV','30a00000-0000-7000-8000-00000000c113'),
  ('I.LATTE','30a00000-0000-7000-8000-00000000c104'), ('V.LATTE','30a00000-0000-7000-8000-00000000c114'),
  ('I.SRV','30a00000-0000-7000-8000-00000000c105'), ('V.SRV','30a00000-0000-7000-8000-00000000c115'),
  ('I.NOD','30a00000-0000-7000-8000-00000000c106'), ('V.NOD','30a00000-0000-7000-8000-00000000c116'),
  ('I.SYR','30a00000-0000-7000-8000-00000000c107'), ('V.SYR','30a00000-0000-7000-8000-00000000c117'),
  ('BOM.LATTE','30a00000-0000-7000-8000-00000000c201'), ('BOM.SYR','30a00000-0000-7000-8000-00000000c202'),
  ('ANON','30a00000-0000-7000-8000-00000000a100'), ('C1','30a00000-0000-7000-8000-00000000a101'), ('C2','30a00000-0000-7000-8000-00000000a102'),
  ('S1','30a00000-0000-7000-8000-00000000a201'), ('S2','30a00000-0000-7000-8000-00000000a202'), ('AG1','30a00000-0000-7000-8000-00000000a301'),
  ('DEV1','30a00000-0000-7000-8000-0000000de001'), ('DEV2','30a00000-0000-7000-8000-0000000de002'),
  ('I.DA','30a00000-0000-7000-8000-00000000c1a1'), ('V.DA','30a00000-0000-7000-8000-00000000c1b1'),
  ('I.DB','30a00000-0000-7000-8000-00000000c1a2'), ('V.DB','30a00000-0000-7000-8000-00000000c1b2'),
  ('I.LK','30a00000-0000-7000-8000-00000000c1a3'), ('V.LK','30a00000-0000-7000-8000-00000000c1b3'),
  ('W9','30a00000-0000-7000-8000-00000000d009'),
  ('M1','30a00000-0000-7000-8000-00000000a401'), ('M2','30a00000-0000-7000-8000-00000000a402'),
  ('NS.TICKET','30a00000-0000-7000-8000-0000000de101'),
  ('I.AC','30a00000-0000-7000-8000-00000000c1a4'), ('V.AC','30a00000-0000-7000-8000-00000000c1b4')
ON CONFLICT DO NOTHING;
CREATE OR REPLACE FUNCTION public.k(p_name text) RETURNS uuid
LANGUAGE sql STABLE AS $$ SELECT id FROM public.c_key WHERE name = p_name $$;
-- حرکت با نام‌های کوتاه: c_mv('CA','W1','X','receipt',10,'2026-04-01','{"value":1000}')
CREATE OR REPLACE FUNCTION public.c_mv(p_company text, p_wh text, p_sku text, p_kind text, p_qty numeric, p_date date,
                                       p_extra jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE sql AS $$
  SELECT public.c_move(jsonb_build_object('company', public.k(p_company), 'wh', public.k(p_wh), 'item', public.k('I.' || p_sku),
                                          'variant', public.k('V.' || p_sku), 'kind', p_kind, 'qty', p_qty, 'date', p_date) || p_extra)
$$;
CREATE OR REPLACE FUNCTION public.c_pool(p_move uuid) RETURNS inventory.cost_pool
LANGUAGE sql STABLE AS $$ SELECT c.* FROM inventory.cost_pool c JOIN inventory.stock_move m ON m.pool_id = c.id WHERE m.id = p_move $$;
GRANT SELECT ON public.c_key TO hk_app, hk_readonly;
GRANT EXECUTE ON FUNCTION public.k(text), public.c_mv(text, text, text, text, numeric, date, jsonb), public.c_pool(uuid) TO hk_app, hk_readonly;

BEGIN;
\o /dev/null
SELECT set_config('app.tenant_id', '30a00000-0000-7000-8000-000000000001', true);
\o
INSERT INTO core.tenant (id, slug, display_name) VALUES
  ('30a00000-0000-7000-8000-000000000001', 'cm-tenant-a', 'A'),
  ('30b00000-0000-7000-8000-000000000001', 'cm-tenant-b', 'B');
INSERT INTO core.company (tenant_id, id, code, name) VALUES
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000c1', 'CA', 'کافه و فروشگاه الف'),
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000c2', 'CF', 'پوشاک الف'),
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000c3', 'CP', 'ادواری الف'),
  ('30b00000-0000-7000-8000-000000000001', '30b00000-0000-7000-8000-0000000000c1', 'CB', 'شرکت ب');
INSERT INTO core.branch (tenant_id, id, company_id, code, name) VALUES
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000b1', '30a00000-0000-7000-8000-0000000000c1', 'BR1', 'شعبه ۱'),
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000b2', '30a00000-0000-7000-8000-0000000000c2', 'BR1', 'شعبه ۱'),
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000000b3', '30a00000-0000-7000-8000-0000000000c3', 'BR1', 'شعبه ۱'),
  ('30b00000-0000-7000-8000-000000000001', '30b00000-0000-7000-8000-0000000000b1', '30b00000-0000-7000-8000-0000000000c1', 'BR1', 'شعبه ۱');
INSERT INTO core.app_user (id, display_name) VALUES
  ('30a00000-0000-7000-8000-00000000aa01', 'کاربر یک'), ('30a00000-0000-7000-8000-00000000aa02', 'کاربر دو'),
  ('30b00000-0000-7000-8000-00000000aa01', 'کاربر ب');
INSERT INTO core.tenant_membership (tenant_id, user_id, status, is_owner, joined_at) VALUES
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-00000000aa01', 'active', true, now()),
  ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-00000000aa02', 'active', false, now()),
  ('30b00000-0000-7000-8000-000000000001', '30b00000-0000-7000-8000-00000000aa01', 'active', true, now());
-- سری شماره (یکی برای هر نوع سند در CA و CF و CB)
INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, pattern, reset_policy)
SELECT c.tenant_id, c.id, d, d, d, 'company', '{prefix}{seq}', 'never'
  FROM core.company c CROSS JOIN unnest(ARRAY['inventory.adjustment','inventory.transfer','inventory.opening','inventory.production',
       'inventory.count','sales.invoice','sales.return','sales.correction','sales.delivery','sales.quotation','sales.order',
       'purchase.receipt','purchase.invoice','purchase.return','purchase.order','purchase.requisition']) d;
COMMIT;

-- کدینگ، سال مالی و دادهٔ پایه (با زمینهٔ مستأجر؛ هنوز postgres)
DO $$
DECLARE t uuid := '30a00000-0000-7000-8000-000000000001'; c uuid; v_fy uuid; lens int[] := ARRAY[31,31,31,31,31,31,30,30,30,30,30,29];
        d date; i int;
BEGIN
  PERFORM public.c_ctx('A');
  PERFORM ledger.provision_tenant();
  FOREACH c IN ARRAY ARRAY['30a00000-0000-7000-8000-0000000000c1','30a00000-0000-7000-8000-0000000000c2','30a00000-0000-7000-8000-0000000000c3']::uuid[] LOOP
    PERFORM ledger.apply_coa_template(c, 'ir.general', 1);
    v_fy := uuidv7(); d := DATE '2026-03-21';
    INSERT INTO ledger.fiscal_year (tenant_id, id, company_id, code, name, start_date, end_date, base_currency)
    VALUES (t, v_fy, c, '1405', 'سال ۱۴۰۵', d, d + 364, 'IRR');
    FOR i IN 1..12 LOOP
      INSERT INTO ledger.fiscal_period (tenant_id, company_id, fiscal_year_id, period_no, name, start_date, end_date)
      VALUES (t, c, v_fy, i, 'ماه ' || i, d, d + lens[i] - 1);
      d := d + lens[i];
    END LOOP;
  END LOOP;

  INSERT INTO catalog.uom (tenant_id, id, code, name, dimension, dimension_factor, qty_decimals, moadian_unit_code) VALUES
    (t, '30a00000-0000-7000-8000-00000000c001', 'PCS', 'عدد', 'count', 1, 0, '1627'),
    (t, '30a00000-0000-7000-8000-00000000c002', 'CTN', 'کارتن', 'count', NULL, 0, '1624'),
    (t, '30a00000-0000-7000-8000-00000000c003', 'KG', 'کیلوگرم', 'mass', 1, 3, '164'),
    (t, '30a00000-0000-7000-8000-00000000c006', 'CUP', 'لیوان', 'count', NULL, 0, '16108');
  INSERT INTO catalog.item_posting_group (tenant_id, id, code, name) VALUES
    (t, '30a00000-0000-7000-8000-00000000c041', 'GOODS', 'کالای تجاری');
  -- X: کالای ساده (کارتن = ۱۲ عدد)
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, posting_group_id, sstid, sstid_kind) VALUES
    (t, '30a00000-0000-7000-8000-00000000c101', 'X', 'کالای ایکس', 'stock', '30a00000-0000-7000-8000-00000000c001',
     '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general');
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c101', '30a00000-0000-7000-8000-00000000c001', 1, true),
    (t, '30a00000-0000-7000-8000-00000000c101', '30a00000-0000-7000-8000-00000000c002', 12, false);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c111', '30a00000-0000-7000-8000-00000000c101', 'X', true);
  -- MILK: بچ + انقضا
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, track_batch, track_expiry, shelf_life_days) VALUES
    (t, '30a00000-0000-7000-8000-00000000c102', 'MILK', 'شیر', 'stock', '30a00000-0000-7000-8000-00000000c003', true, true, 10);
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c102', '30a00000-0000-7000-8000-00000000c003', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c112', '30a00000-0000-7000-8000-00000000c102', 'MILK', true);
  -- TV: سریال + گارانتی ۳۶۵ روز
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, track_serial, warranty_days, sstid, sstid_kind) VALUES
    (t, '30a00000-0000-7000-8000-00000000c103', 'TV', 'تلویزیون', 'stock', '30a00000-0000-7000-8000-00000000c001', true, 365,
     '2710000138624', 'general');
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c103', '30a00000-0000-7000-8000-00000000c001', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c113', '30a00000-0000-7000-8000-00000000c103', 'TV', true);
  -- LATTE: منو (غیرانباری) با دستور پخت
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, sstid, sstid_kind) VALUES
    (t, '30a00000-0000-7000-8000-00000000c104', 'LATTE', 'لاته', 'non_stock', '30a00000-0000-7000-8000-00000000c006',
     '2710000138624', 'general');
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c104', '30a00000-0000-7000-8000-00000000c006', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c114', '30a00000-0000-7000-8000-00000000c104', 'LATTE', true);
  -- SRV: خدمت؛ NOD: کالای انباری بدون تخفیف و بدون تغییر قیمت؛ SYR: نیمه‌آمادهٔ تولیدی
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, allow_discount, allow_price_override) VALUES
    (t, '30a00000-0000-7000-8000-00000000c105', 'SRV', 'خدمت نصب', 'service', '30a00000-0000-7000-8000-00000000c001', true, true),
    (t, '30a00000-0000-7000-8000-00000000c106', 'NOD', 'کالای قیمت ثابت', 'stock', '30a00000-0000-7000-8000-00000000c001', false, false),
    (t, '30a00000-0000-7000-8000-00000000c107', 'SYR', 'سیروپ', 'stock', '30a00000-0000-7000-8000-00000000c003', true, true);
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c105', '30a00000-0000-7000-8000-00000000c001', 1, true),
    (t, '30a00000-0000-7000-8000-00000000c106', '30a00000-0000-7000-8000-00000000c001', 1, true),
    (t, '30a00000-0000-7000-8000-00000000c107', '30a00000-0000-7000-8000-00000000c003', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c115', '30a00000-0000-7000-8000-00000000c105', 'SRV', true),
    (t, '30a00000-0000-7000-8000-00000000c116', '30a00000-0000-7000-8000-00000000c106', 'NOD', true),
    (t, '30a00000-0000-7000-8000-00000000c117', '30a00000-0000-7000-8000-00000000c107', 'SYR', true);
  INSERT INTO catalog.bom (tenant_id, id, item_id, kind, version_no, yield_qty, yield_uom_id) VALUES
    (t, '30a00000-0000-7000-8000-00000000c201', '30a00000-0000-7000-8000-00000000c104', 'recipe', 1, 1, '30a00000-0000-7000-8000-00000000c006'),
    (t, '30a00000-0000-7000-8000-00000000c202', '30a00000-0000-7000-8000-00000000c107', 'production', 1, 1, '30a00000-0000-7000-8000-00000000c003');
  INSERT INTO catalog.bom_line (tenant_id, bom_id, line_no, component_item_id, qty, uom_id) VALUES
    (t, '30a00000-0000-7000-8000-00000000c201', 1, '30a00000-0000-7000-8000-00000000c102', 0.2, '30a00000-0000-7000-8000-00000000c003'),
    (t, '30a00000-0000-7000-8000-00000000c202', 1, '30a00000-0000-7000-8000-00000000c102', 1, '30a00000-0000-7000-8000-00000000c003');
  -- فعال‌سازی پس‌تاریخ BOM فقط با پرچم مهاجرت/fixture (RV-MD-16 در 25_masterdata)
  PERFORM set_config('hk.catalog_allow_backdate', 'on', true);
  UPDATE catalog.bom SET status = 'active', valid_from = DATE '2026-03-21', activated_at = now()
   WHERE tenant_id = t AND id IN ('30a00000-0000-7000-8000-00000000c201','30a00000-0000-7000-8000-00000000c202');

  INSERT INTO parties.party (tenant_id, id, code, person_type, name, is_anonymous) VALUES
    (t, '30a00000-0000-7000-8000-00000000a100', 'ANON', 'natural', 'مشتری نقدی', true);
  INSERT INTO parties.party (tenant_id, id, code, person_type, name, first_name, last_name, national_id, national_id_status) VALUES
    (t, '30a00000-0000-7000-8000-00000000a101', 'C1', 'natural', 'علی محمدی', 'علی', 'محمدی', '0013542419', 'valid');
  INSERT INTO parties.party (tenant_id, id, code, person_type, name, national_id, national_id_status, economic_code) VALUES
    (t, '30a00000-0000-7000-8000-00000000a102', 'C2', 'legal', 'شرکت نمونه', '14003778990', 'valid', '14003778990');
  INSERT INTO parties.party (tenant_id, id, code, person_type, name) VALUES
    (t, '30a00000-0000-7000-8000-00000000a201', 'S1', 'legal', 'تأمین‌کننده یک'),
    (t, '30a00000-0000-7000-8000-00000000a202', 'S2', 'legal', 'تأمین‌کننده دو'),
    (t, '30a00000-0000-7000-8000-00000000a301', 'AG1', 'natural', 'بازاریاب یک'),
    (t, '30a00000-0000-7000-8000-00000000a401', 'M1', 'legal', 'مشتری برنده'),
    (t, '30a00000-0000-7000-8000-00000000a402', 'M2', 'legal', 'مشتری تکراری');

  -- سیاست موجودی: CA میانگین/شرکت/دائمی، CF فایفو/انبار، CP ادواری
  INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, valuation_method, inventory_mode, cost_pool_scope) VALUES
    (t, '30a00000-0000-7000-8000-0000000000c1', '2026-03-21', 'moving_average', 'perpetual', 'company'),
    (t, '30a00000-0000-7000-8000-0000000000c2', '2026-03-21', 'fifo', 'perpetual', 'warehouse'),
    (t, '30a00000-0000-7000-8000-0000000000c3', '2026-03-21', 'moving_average', 'periodic', 'company');
  INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name, kind, negative_policy, is_default_transit) VALUES
    (t, '30a00000-0000-7000-8000-00000000d001', '30a00000-0000-7000-8000-0000000000c1', '30a00000-0000-7000-8000-0000000000b1', 'W1', 'انبار اصلی', 'standard', 'inherit', false),
    (t, '30a00000-0000-7000-8000-00000000d002', '30a00000-0000-7000-8000-0000000000c1', '30a00000-0000-7000-8000-0000000000b1', 'W2', 'انبار بسته', 'standard', 'block', false),
    (t, '30a00000-0000-7000-8000-00000000d003', '30a00000-0000-7000-8000-0000000000c1', NULL, 'WT', 'کالای در راه', 'transit', 'block', true),
    (t, '30a00000-0000-7000-8000-00000000d011', '30a00000-0000-7000-8000-0000000000c2', '30a00000-0000-7000-8000-0000000000b2', 'F1', 'انبار یک', 'standard', 'inherit', false),
    (t, '30a00000-0000-7000-8000-00000000d012', '30a00000-0000-7000-8000-0000000000c2', '30a00000-0000-7000-8000-0000000000b2', 'F2', 'انبار دو', 'standard', 'inherit', false),
    (t, '30a00000-0000-7000-8000-00000000d013', '30a00000-0000-7000-8000-0000000000c2', NULL, 'FT', 'در راه', 'transit', 'block', true),
    (t, '30a00000-0000-7000-8000-00000000d021', '30a00000-0000-7000-8000-0000000000c3', '30a00000-0000-7000-8000-0000000000b3', 'P1', 'انبار ادواری', 'standard', 'inherit', false),
    (t, '30a00000-0000-7000-8000-00000000d009', '30a00000-0000-7000-8000-0000000000c1', '30a00000-0000-7000-8000-0000000000b1', 'W9', 'انبار افتتاحیه', 'standard', 'inherit', false);
  -- کالاهای هم‌شکل برای آزمون تفاضلی ترتیب درج (DA، DB) و قفل کاربرد کالا (LK)
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1a1', 'DA', 'کالای تفاضلی الف', 'stock', '30a00000-0000-7000-8000-00000000c001'),
    (t, '30a00000-0000-7000-8000-00000000c1a2', 'DB', 'کالای تفاضلی ب', 'stock', '30a00000-0000-7000-8000-00000000c001'),
    (t, '30a00000-0000-7000-8000-00000000c1a3', 'LK', 'کالای قفل', 'stock', '30a00000-0000-7000-8000-00000000c001');
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1a1', '30a00000-0000-7000-8000-00000000c001', 1, true),
    (t, '30a00000-0000-7000-8000-00000000c1a2', '30a00000-0000-7000-8000-00000000c001', 1, true),
    (t, '30a00000-0000-7000-8000-00000000c1a3', '30a00000-0000-7000-8000-00000000c001', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1b1', '30a00000-0000-7000-8000-00000000c1a1', 'DA', true),
    (t, '30a00000-0000-7000-8000-00000000c1b2', '30a00000-0000-7000-8000-00000000c1a2', 'DB', true),
    (t, '30a00000-0000-7000-8000-00000000c1b3', '30a00000-0000-7000-8000-00000000c1a3', 'LK', true);
  -- AC: کولر سریالی با گارانتی ۵۴۰ روزه «از فعال‌سازی» و ضامن S1 (05:CR-C08؛ catalog.v_sku)
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, track_serial, warranty_days, warranty_basis,
                            warranty_provider_party_id, sstid, sstid_kind) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1a4', 'AC', 'کولر گازی', 'stock', '30a00000-0000-7000-8000-00000000c001', true, 540, 'activation',
     '30a00000-0000-7000-8000-00000000a201', '2710000138624', 'general');
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1a4', '30a00000-0000-7000-8000-00000000c001', 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES
    (t, '30a00000-0000-7000-8000-00000000c1b4', '30a00000-0000-7000-8000-00000000c1a4', 'AC', true);
  -- دستگاه صندوق فعال (DEV1) و دستگاه در انتظار ثبت (DEV2)
  INSERT INTO core.device (tenant_id, id, company_id, branch_id, kind, name, public_key, status, activated_at, registered_by) VALUES
    (t, '30a00000-0000-7000-8000-0000000de001', '30a00000-0000-7000-8000-0000000000c1', '30a00000-0000-7000-8000-0000000000b1', 'pos',
     'صندوق یک', decode(repeat('ab', 32), 'hex'), 'active', now(), '30a00000-0000-7000-8000-00000000aa01');
  INSERT INTO core.device (tenant_id, id, company_id, branch_id, kind, name, status, enrollment_code_hash, enrollment_expires_at, registered_by) VALUES
    (t, '30a00000-0000-7000-8000-0000000de002', '30a00000-0000-7000-8000-0000000000c1', '30a00000-0000-7000-8000-0000000000b1', 'pos',
     'صندوق دو', 'pending', sha256('enroll'::bytea), now() + interval '1 day', '30a00000-0000-7000-8000-00000000aa01');
  -- سری شمارهٔ رسید صندوق دستگاه DEV1 (شمارهٔ دستگاهی = شمارهٔ فاکتور صندوق؛ RV-IT2-06)
  INSERT INTO core.number_series (tenant_id, id, company_id, code, name, doc_type, scope, branch_id, device_id, allocation, pattern, reset_policy)
  VALUES (t, '30a00000-0000-7000-8000-0000000de101', '30a00000-0000-7000-8000-0000000000c1', 'pos.ticket.dev1', 'رسید صندوق ۱', 'pos.ticket',
          'device', '30a00000-0000-7000-8000-0000000000b1', '30a00000-0000-7000-8000-0000000de001', 'device', 'D1-{seq}', 'never');
  -- بُعد شخص (در تولید: مشترک ledger.party_dimension روی parties.party.created)
  INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name, source_module, source_entity_id)
  SELECT t, dt.id, dt.slot, p.code, p.name, 'parties', p.id
    FROM parties.party p CROSS JOIN ledger.dimension_type dt WHERE dt.code = 'party' AND p.tenant_id = t;
END $$;
DO $$
BEGIN
  PERFORM public.c_ctx('B');
  PERFORM ledger.provision_tenant();
  INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from) VALUES
    ('30b00000-0000-7000-8000-000000000001', '30b00000-0000-7000-8000-0000000000c1', '2026-03-21');
END $$;

-- ---------- کمکی‌های فروش و خرید (شبیه‌ساز سرویس؛ SECURITY INVOKER) ----------
CREATE OR REPLACE FUNCTION public.c_inv(p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE r sales.invoice;
BEGIN
  r.tenant_id := core.current_tenant_id(); r.id := coalesce((p->>'id')::uuid, uuidv7());
  r.company_id := coalesce((p->>'company')::uuid, public.k('CA')); r.branch_id := coalesce((p->>'branch')::uuid, public.k('BA'));
  r.doc_kind := coalesce(p->>'kind', 'invoice'); r.status := 'draft'; r.doc_date := coalesce((p->>'date')::date, DATE '2026-05-10');
  r.number_source := 'server'; r.original_invoice_id := (p->>'original')::uuid; r.supersedes_invoice_id := (p->>'supersedes')::uuid;
  r.order_id := (p->>'order')::uuid;
  r.customer_party_id := coalesce((p->>'customer')::uuid, public.k('C2'));
  r.buyer_person_type := coalesce(p->>'buyer_type', 'legal');
  r.buyer_economic_code := CASE WHEN p ? 'buyer_eco' THEN p->>'buyer_eco' ELSE '14003778990' END;
  r.buyer_national_id := p->>'buyer_nid'; r.buyer_postal_code := p->>'buyer_postal';
  r.currency := 'IRR'; r.currency_minor := 0; r.exchange_rate := 1; r.prices_include_tax := false;
  r.settlement_method := coalesce(p->>'setm', 'credit'); r.cash_amount := (p->>'cash')::numeric; r.credit_amount := (p->>'credit')::numeric;
  r.stock_mode := coalesce(p->>'stock_mode', CASE WHEN r.doc_kind = 'correction' THEN 'none' ELSE 'immediate' END);
  r.warehouse_id := CASE WHEN r.stock_mode = 'immediate' THEN coalesce((p->>'wh')::uuid, public.k('W1')) END;
  r.gross_amount := 0; r.line_discount_total := 0; r.invoice_discount_mode := 'none'; r.invoice_discount_amount := 0;
  r.net_amount := 0; r.vat_amount := 0; r.other_tax_amount := 0; r.other_levy_amount := 0; r.total_amount := 0; r.total_base := 0;
  r.moadian_required := coalesce((p->>'moadian')::boolean, true); r.moadian_type := coalesce((p->>'inty')::smallint, 1);
  r.moadian_pattern := 1; r.moadian_extra := '{}'; r.tax_snapshot := '{"vat_rule":"test"}';
  r.channel := coalesce(p->>'channel', 'invoice'); r.gl_mode := coalesce(p->>'gl_mode', 'per_document'); r.gl_batch_id := (p->>'batch')::uuid;
  IF p ? 'device' THEN r.number_source := 'device'; r.device_id := (p->>'device')::uuid; r.pos_ticket_id := (p->>'ticket')::uuid; END IF;
  IF p ? 'currency' THEN r.currency := p->>'currency'; r.currency_minor := coalesce((p->>'minor')::smallint, 2); END IF;
  r.exchange_rate := coalesce((p->>'rate')::numeric, 1);
  r.custom := '{}'; r.created_at := now(); r.updated_at := now(); r.row_version := 1;
  -- ستون تولیدی approval_subject_type (RV-CORE-26) مقدار نمی‌پذیرد؛ درج با فهرست ستون‌های غیرتولیدی
  EXECUTE (SELECT format('INSERT INTO sales.invoice (%1$s) SELECT %1$s FROM jsonb_populate_record(NULL::sales.invoice, $1)',
                         string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum))
             FROM pg_attribute a WHERE a.attrelid = 'sales.invoice'::regclass AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = '')
    USING to_jsonb(r);
  RETURN r.id;
END $$;

CREATE OR REPLACE FUNCTION public.c_line(p_inv uuid, p_line_no int, p_sku text, p_qty numeric, p_price numeric, p jsonb DEFAULT '{}')
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE r sales.invoice_line; v_ld numeric := coalesce((p->>'ld')::numeric, 0); v_ia numeric := coalesce((p->>'ia')::numeric, 0);
BEGIN
  r.tenant_id := core.current_tenant_id(); r.id := coalesce((p->>'id')::uuid, uuidv7()); r.invoice_id := p_inv; r.line_no := p_line_no;
  r.item_id := public.k('I.' || p_sku); r.variant_id := public.k('V.' || p_sku);
  r.uom_id := (SELECT base_uom_id FROM catalog.v_sku WHERE variant_id = r.variant_id);
  r.qty := p_qty; r.qty_base := p_qty; r.unit_price := p_price; r.currency_minor := coalesce((p->>'minor')::smallint, 0);
  r.gross_amount := coalesce((p->>'gross')::numeric, trunc(p_qty * p_price, 0));
  r.line_discount_amount := v_ld; r.invoice_discount_alloc := v_ia; r.discount_amount := v_ld + v_ia;
  r.net_amount := r.gross_amount - r.discount_amount; r.tax_rounding := 'truncate'; r.vat_rate := coalesce((p->>'vat')::numeric, 10);
  r.vat_amount := coalesce((p->>'vam')::numeric, trunc(r.net_amount * r.vat_rate / 100, 0));
  r.other_tax_rate := coalesce((p->>'otr')::numeric, 0); r.other_tax_code := p->>'otc';
  r.other_tax_amount := trunc(r.net_amount * r.other_tax_rate / 100, 0); r.other_levy_rate := 0; r.other_levy_amount := 0;
  r.line_total := r.net_amount + r.vat_amount + r.other_tax_amount;
  r.sstid := CASE WHEN p ? 'no_sstid' THEN NULL ELSE '2710000138624' END; r.moadian_unit_code := '1627';
  r.pos_ticket_line_id := (p->>'pos_line')::uuid;
  r.price_source := coalesce(p->>'price_source', 'price_list'); r.original_line_id := (p->>'orig')::uuid;
  r.line_kind := coalesce(p->>'line_kind', 'goods'); r.warehouse_id := (p->>'wh')::uuid; r.bom_id := (p->>'bom')::uuid;
  r.delivery_line_id := (p->>'delivery_line')::uuid;
  IF p ? 'sstid' THEN r.sstid := p->>'sstid'; END IF;
  r.order_line_id := (p->>'order_line')::uuid; r.moadian_extra := '{}';
  r.consignment_agreement_id := (p->>'ag')::uuid;     -- مالکیت اعلام‌شده / قرارداد سطر حق‌العمل (D4-3)
  INSERT INTO sales.invoice_line SELECT r.*;
  IF v_ld > 0 AND NOT p ? 'no_trace' THEN
    INSERT INTO sales.invoice_line_discount (tenant_id, line_id, seq, source, basis, amount) VALUES (r.tenant_id, r.id, 1, 'manual', 'amount', v_ld);
  END IF;
  IF v_ia > 0 AND NOT p ? 'no_trace' THEN
    INSERT INTO sales.invoice_line_discount (tenant_id, line_id, seq, source, basis, amount) VALUES (r.tenant_id, r.id, 2, 'invoice', 'amount', v_ia);
  END IF;
  RETURN r.id;
END $$;

-- جمع‌های سرسند = Σ سطرها (+ انحراف عمدی برای آزمون منفی)
CREATE OR REPLACE FUNCTION public.c_totals(p_inv uuid, p_adjust numeric DEFAULT 0) RETURNS void
LANGUAGE sql AS $$
  UPDATE sales.invoice i
     SET gross_amount = t.g + p_adjust, line_discount_total = t.ld,
         invoice_discount_mode = CASE WHEN t.ia > 0 THEN 'amount' ELSE 'none' END, invoice_discount_amount = t.ia,
         net_amount = t.g + p_adjust - t.ld - t.ia, vat_amount = t.v, other_tax_amount = t.ot,
         total_amount = t.tot + p_adjust, total_base = round((t.tot + p_adjust) * i.exchange_rate, 0),
         credit_amount = CASE WHEN i.settlement_method = 'mixed' THEN t.tot + p_adjust - t.v - t.ot - i.cash_amount ELSE i.credit_amount END
    FROM (SELECT coalesce(sum(gross_amount), 0) g, coalesce(sum(line_discount_amount), 0) ld, coalesce(sum(invoice_discount_alloc), 0) ia,
                 coalesce(sum(vat_amount), 0) v, coalesce(sum(other_tax_amount), 0) ot, coalesce(sum(line_total), 0) tot
            FROM sales.invoice_line WHERE invoice_id = p_inv) t
   WHERE i.id = p_inv
$$;

-- سند فروش یک فاکتور از سرسند (مستقل از تابع پایگاه داده): بد دریافتنی (کل) و تخفیف / بس درآمد (ناخالص) و مالیات‌ها؛ برگشت قرینه
-- با sales.returns؛ اصلاحی فقط تفاوت با نسخهٔ قبل. p_off: دریافتنی و درآمد هر دو + p_off (تراز ولی نادرست).
CREATE OR REPLACE FUNCTION public.c_sales_jr(p_inv uuid, p_event text DEFAULT 'post', p_doc uuid DEFAULT NULL, p_off numeric DEFAULT 0)
RETURNS uuid LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; pv sales.invoice; s int; g numeric; d numeric; v numeric; ot numeric; tot numeric; sc numeric; mk numeric;
BEGIN
  SELECT * INTO h FROM sales.invoice WHERE id = p_inv;
  SELECT coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'goods'), 0), coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'service_charge'), 0),
         coalesce(sum(net_amount) FILTER (WHERE line_kind = 'installment_markup'), 0)
    INTO g, sc, mk FROM sales.invoice_line WHERE invoice_id = h.id;
  d := h.line_discount_total + h.invoice_discount_amount; v := h.vat_amount; ot := h.other_tax_amount; tot := h.total_base;
  s := CASE WHEN h.doc_kind = 'return' THEN -1 ELSE 1 END;
  IF h.doc_kind = 'correction' THEN
    SELECT * INTO pv FROM sales.invoice WHERE id = h.supersedes_invoice_id;
    g := g - (SELECT coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'goods'), 0) FROM sales.invoice_line WHERE invoice_id = pv.id);
    sc := sc - (SELECT coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'service_charge'), 0) FROM sales.invoice_line WHERE invoice_id = pv.id);
    d := d - (pv.line_discount_total + pv.invoice_discount_amount); v := v - pv.vat_amount; ot := ot - pv.other_tax_amount;
    tot := tot - pv.total_base;
  END IF;
  RETURN public.c_jr(h.company_id, h.doc_date, 'sales', 'sales.' || h.doc_kind, coalesce(p_doc, h.id), p_event, jsonb_build_array(
           jsonb_build_object('key', 'sales.receivable', 'dr', s * tot + p_off, 'party', h.customer_party_id),
           jsonb_build_object('key', 'sales.discount', 'dr', s * d),
           jsonb_build_object('key', CASE WHEN h.doc_kind = 'return' THEN 'sales.returns' ELSE 'sales.revenue' END, 'cr', s * g + p_off),
           jsonb_build_object('key', 'sales.service_charge', 'cr', s * sc),
           jsonb_build_object('key', 'sales.installment_unearned', 'cr', s * mk, 'party', h.customer_party_id),
           jsonb_build_object('key', 'tax.vat_payable', 'cr', s * v),
           jsonb_build_object('key', 'tax.other_tax_payable', 'cr', s * ot)));
END $$;

-- ثبت (شبیه سرویس): شماره، حرکت انبار، سند فروش و سند موجودی، تغییر وضعیت.
-- گزینه‌ها: skip_stock، no_gl، gl_other، gl_off، no_stock_gl، stock_gl_off، num_other، adjust، rule (قاعدهٔ حرکت برگشت)، src_other
CREATE OR REPLACE FUNCTION public.c_post(p_inv uuid, p jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; l record; n uuid; j uuid; sj uuid; src uuid;
BEGIN
  PERFORM public.c_totals(p_inv, coalesce((p->>'adjust')::numeric, 0));
  SELECT * INTO h FROM sales.invoice WHERE id = p_inv;
  n := public.c_num(h.company_id, 'sales.' || h.doc_kind, CASE WHEN p ? 'num_other' THEN uuidv7() ELSE h.id END);
  IF h.stock_mode = 'immediate' AND NOT p ? 'skip_stock' THEN
    FOR l IN SELECT x.* FROM sales.invoice_line x JOIN catalog.v_sku s ON s.variant_id = x.variant_id
              WHERE x.invoice_id = p_inv AND s.item_type = 'stock' ORDER BY x.line_no LOOP
      IF h.doc_kind = 'return' THEN
        SELECT m.id INTO src FROM inventory.stock_move m
         WHERE m.source_line_id = CASE WHEN p ? 'src_other' THEN (p->>'src_other')::uuid ELSE l.original_line_id END
           AND m.move_kind = 'sale_issue' AND m.reversal_of_move_id IS NULL LIMIT 1;
        PERFORM public.c_move(jsonb_build_object('company', h.company_id, 'wh', coalesce(l.warehouse_id, h.warehouse_id), 'item', l.item_id,
                'variant', l.variant_id, 'kind', 'sale_return', 'qty', l.qty_base, 'date', h.doc_date, 'module', 'sales',
                'doc_type', 'sales.return', 'doc', h.id, 'line', l.id, 'party', h.customer_party_id)
                || CASE WHEN p->>'rule' = 'input' THEN jsonb_build_object('rule', 'input', 'value', 1)
                        ELSE jsonb_build_object('rule', 'source', 'src', src) END);
      ELSE
        PERFORM public.c_move(jsonb_build_object('company', h.company_id, 'wh', coalesce(l.warehouse_id, h.warehouse_id), 'item', l.item_id,
                'variant', l.variant_id, 'kind', 'sale_issue', 'qty', -l.qty_base, 'date', h.doc_date, 'module', 'sales',
                'doc_type', 'sales.invoice', 'doc', h.id, 'line', l.id, 'party', h.customer_party_id));
      END IF;
    END LOOP;
  END IF;
  IF h.gl_mode = 'per_document' AND p ? 'dummy_gl' THEN
    j := public.c_journal(h.company_id, h.doc_date, 'sales', 'sales.' || h.doc_kind, h.id);
  ELSIF h.gl_mode = 'per_document' AND NOT p ? 'no_gl' THEN
    j := public.c_sales_jr(h.id, 'post', CASE WHEN p ? 'gl_other' THEN uuidv7() END, coalesce((p->>'gl_off')::numeric, 0));
    IF NOT p ? 'no_stock_gl' THEN
      sj := public.c_stock_jr(h.company_id, h.doc_date, 'sales.' || h.doc_kind, h.id, ARRAY[h.id], 'post', false,
                              coalesce((p->>'stock_gl_off')::numeric, 0));
    END IF;
  END IF;
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n, doc_no = public.c_no(n), issued_at = now(), posted_at = now(),
         gl_journal_id = j, stock_journal_id = sj WHERE id = p_inv;
END $$;

-- ابطال: برگشت همهٔ حرکت‌ها + برگشت اسناد فروش و موجودی (گزینه‌ها: skip_stock، no_gl، gl_other، no_reverse)
CREATE OR REPLACE FUNCTION public.c_cancel(p_inv uuid, p jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; m inventory.stock_move; j uuid;
BEGIN
  SELECT * INTO h FROM sales.invoice WHERE id = p_inv;
  IF NOT p ? 'skip_stock' THEN
    FOR m IN SELECT * FROM inventory.stock_move WHERE source_doc_id = p_inv AND reversal_of_move_id IS NULL ORDER BY posting_seq DESC LOOP
      PERFORM public.c_move(jsonb_build_object('company', m.company_id, 'wh', m.warehouse_id, 'item', m.item_id, 'variant', m.variant_id,
              'kind', m.move_kind, 'qty', -m.qty_base, 'date', m.move_date, 'rev', m.id, 'module', 'sales', 'doc_type', m.source_doc_type,
              'doc', m.source_doc_id, 'line', m.source_line_id, 'batch', m.batch_id));
    END LOOP;
  END IF;
  IF p ? 'gl_other' THEN
    j := public.c_journal(h.company_id, h.doc_date, 'sales', 'sales.invoice', uuidv7(), 'cancel');
  ELSIF p ? 'no_reverse' THEN
    j := public.c_journal(h.company_id, h.doc_date, 'sales', 'sales.' || h.doc_kind, h.id, 'cancel');
  ELSIF NOT p ? 'no_gl' THEN
    j := public.c_rev_jr(h.gl_journal_id, h.doc_date);
    PERFORM public.c_rev_jr(h.stock_journal_id, h.doc_date);
  END IF;
  UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه در صدور', cancel_journal_id = j WHERE id = p_inv;
END $$;
GRANT EXECUTE ON FUNCTION public.c_inv(jsonb), public.c_line(uuid, int, text, numeric, numeric, jsonb), public.c_totals(uuid, numeric),
  public.c_post(uuid, jsonb), public.c_cancel(uuid, jsonb), public.c_sales_jr(uuid, text, uuid, numeric) TO hk_app;

-- پیوست آزمایشی برای دستهٔ کارپوشه
INSERT INTO core.attachment (tenant_id, id, company_id, storage_backend, bucket, object_key, file_name, encryption_key_ref)
VALUES ('30a00000-0000-7000-8000-000000000001', '30a00000-0000-7000-8000-0000000a7001', '30a00000-0000-7000-8000-0000000000c1', 's3', 'hk',
        't/30a00000-0000-7000-8000-000000000001/2026/05/30a00000-0000-7000-8000-0000000a7001', 'karpoosheh.xlsx', 'dek://test');

-- فاکتور خرید با یک سطر X (۱۰۰٬۰۰۰ ریال) و هزینهٔ جانبی اختیاری. گزینه‌ها: id, line_id, kind, original, orig_line, qty, charge,
-- no_alloc, alloc_line, supno, taxid, supplier, channel, unit, adjust, post, skip_stock, date
CREATE OR REPLACE FUNCTION public.c_pinv(p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_id uuid := coalesce((p->>'id')::uuid, uuidv7()); l uuid := coalesce((p->>'line_id')::uuid, uuidv7()); c uuid; n uuid; j uuid; sj uuid;
        q numeric := coalesce((p->>'qty')::numeric, 10); v_charge numeric := coalesce((p->>'charge')::numeric, 0);
        v_kind text := coalesce(p->>'kind', 'invoice'); v_date date := coalesce((p->>'date')::date, DATE '2026-05-05'); v_src uuid;
        v_adj numeric := coalesce((p->>'adjust')::numeric, 0);
BEGIN
  INSERT INTO purchase.invoice (tenant_id, id, company_id, branch_id, doc_kind, doc_date, supplier_party_id, supplier_invoice_no, supplier_taxid,
                                original_invoice_id, currency, currency_minor, stock_mode, warehouse_id, channel, amount_unit)
  VALUES (core.current_tenant_id(), v_id, public.k('CA'), public.k('BA'), v_kind, v_date, coalesce((p->>'supplier')::uuid, public.k('S1')),
          CASE WHEN v_kind = 'invoice' THEN coalesce(p->>'supno', 'F-' || substr(v_id::text, 25)) END, p->>'taxid', (p->>'original')::uuid,
          'IRR', 0, 'immediate', public.k('W1'), coalesce(p->>'channel', 'manual'), (p->>'unit')::core.amount_unit);
  INSERT INTO purchase.invoice_line (tenant_id, id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price,
                                     gross_amount, net_amount, vat_rate, vat_amount, line_total, original_line_id)
  VALUES (core.current_tenant_id(), l, v_id, 1, public.k('I.X'), public.k('V.X'), public.k('PCS'), q, q, 100000,
          q * 100000, q * 100000, 10, q * 10000, q * 110000, (p->>'orig_line')::uuid);
  IF v_charge > 0 THEN
    c := uuidv7();
    INSERT INTO purchase.invoice_charge (tenant_id, id, invoice_id, line_no, charge_kind, amount, capitalize)
    VALUES (core.current_tenant_id(), c, v_id, 1, 'freight', v_charge, true);
    IF NOT p ? 'no_alloc' THEN
      INSERT INTO purchase.cost_allocation (tenant_id, charge_id, target_invoice_line_id, basis_value, amount, amount_base)
      VALUES (core.current_tenant_id(), c, coalesce((p->>'alloc_line')::uuid, l), q * 100000, v_charge, v_charge);
    END IF;
  END IF;
  UPDATE purchase.invoice SET gross_amount = q * 100000 + v_adj, net_amount = q * 100000 + v_adj, vat_amount = q * 10000,
         charges_amount = v_charge, total_amount = q * 110000 + v_adj + v_charge, total_base = q * 110000 + v_adj + v_charge
   WHERE id = v_id;
  IF p ? 'post' THEN
    IF NOT p ? 'skip_stock' THEN
      IF v_kind = 'return' THEN
        SELECT m.id INTO v_src FROM inventory.stock_move m WHERE m.source_line_id = (p->>'orig_line')::uuid AND m.move_kind = 'receipt' LIMIT 1;
        PERFORM public.c_move(jsonb_build_object('company', public.k('CA'), 'wh', public.k('W1'), 'item', public.k('I.X'), 'variant', public.k('V.X'),
                'kind', 'purchase_return', 'qty', -q, 'date', v_date, 'module', 'purchase',
                'doc_type', 'purchase.return', 'doc', v_id, 'line', l)
                || CASE WHEN p->>'rule' = 'pool_out' THEN '{"rule":"pool_out"}'::jsonb ELSE jsonb_build_object('rule', 'source', 'src', v_src) END);
      ELSE
        PERFORM public.c_move(jsonb_build_object('company', public.k('CA'), 'wh', public.k('W1'), 'item', public.k('I.X'), 'variant', public.k('V.X'),
                'kind', 'receipt', 'qty', q, 'date', v_date, 'value', q * 100000 + v_charge + coalesce((p->>'value_off')::numeric, 0), 'module', 'purchase',
                'doc_type', 'purchase.invoice', 'doc', v_id, 'line', l));
      END IF;
    END IF;
    n := public.c_num(public.k('CA'), 'purchase.' || v_kind, v_id);
    -- سند خرید: بد GRNI (خالص + هزینهٔ سرمایه‌ای) و مالیات خرید / بس پرداختنی (کل)؛ برگشت قرینه. سند موجودی جدا (RV-IT2-01).
    j := public.c_jr(public.k('CA'), v_date, 'purchase', 'purchase.' || v_kind, CASE WHEN p ? 'gl_other' THEN uuidv7() ELSE v_id END, 'post',
           jsonb_build_array(
             jsonb_build_object('key', 'purchase.grni', 'dr', (CASE WHEN v_kind = 'return' THEN -1 ELSE 1 END) * (q * 100000 + v_adj + v_charge)),
             jsonb_build_object('key', 'tax.vat_receivable', 'dr', (CASE WHEN v_kind = 'return' THEN -1 ELSE 1 END) * q * 10000),
             jsonb_build_object('key', 'purchase.payable', 'cr', (CASE WHEN v_kind = 'return' THEN -1 ELSE 1 END) * (q * 110000 + v_adj + v_charge)
                                                                  + coalesce((p->>'gl_off')::numeric, 0),
                                'party', coalesce((p->>'supplier')::uuid, public.k('S1'))),
             jsonb_build_object('key', 'purchase.grni', 'dr', coalesce((p->>'gl_off')::numeric, 0))));
    IF NOT p ? 'no_stock_gl' THEN
      sj := public.c_stock_jr(public.k('CA'), v_date, 'purchase.' || v_kind, v_id, ARRAY[v_id]);
    END IF;
    UPDATE purchase.invoice SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = public.c_no(n),
           gl_status = 'posted', gl_journal_id = j, stock_journal_id = sj WHERE id = v_id;
  END IF;
  RETURN v_id;
END $$;
GRANT EXECUTE ON FUNCTION public.c_pinv(jsonb) TO hk_app;

-- درخواست تأیید core برای یک موضوع (RV-CORE-26): سیاست یک‌گامی «کاربر U2»، درخواست‌دهنده U1؛ p_approve ← تصمیم U2 و approved
CREATE OR REPLACE FUNCTION public.c_approval(p_company uuid, p_subject_type text, p_subject_id uuid, p_approve boolean) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_pol uuid; v_req uuid;
BEGIN
  SELECT p.id INTO v_pol FROM core.approval_policy p WHERE p.company_id = p_company AND p.subject_type = p_subject_type AND p.is_active;
  IF v_pol IS NULL THEN
    INSERT INTO core.approval_policy (tenant_id, subject_type, company_id, name)
    VALUES (core.current_tenant_id(), p_subject_type, p_company, 'آزمون ' || p_subject_type) RETURNING id INTO v_pol;
    INSERT INTO core.approval_policy_step (tenant_id, policy_id, step_no, approver_kind, user_id, min_approvals)
    VALUES (core.current_tenant_id(), v_pol, 1, 'user', public.k('U2'), 1);
  END IF;
  INSERT INTO core.approval_request (tenant_id, company_id, subject_type, subject_id, requested_by, policy_id, policy_version,
                                     steps_snapshot, enforce_sod, distinct_approvers)
  VALUES (core.current_tenant_id(), p_company, p_subject_type, p_subject_id, public.k('U1'), v_pol, 1, '[]', true, true)
  RETURNING id INTO v_req;
  IF p_approve THEN
    INSERT INTO core.approval_decision (tenant_id, request_id, step_no, decided_by, decision)
    VALUES (core.current_tenant_id(), v_req, 1, public.k('U2'), 'approve');
    UPDATE core.approval_request SET status = 'approved' WHERE id = v_req;
  END IF;
  RETURN v_req;
END $$;
GRANT EXECUTE ON FUNCTION public.c_approval(uuid, text, uuid, boolean) TO hk_app;

-- =====================================================================
-- بخش ۲: ادعاها با نقش برنامه
-- =====================================================================
SET ROLE hk_app;
DO $$ BEGIN PERFORM c_ok(current_user = 'hk_app', 'running as hk_app'); END $$;

-- ---------- T01 (INV-INV-01/02): سیاست و انبار ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-01-01','{"value":10}')$q$, 'HK_INV_POLICY_MISSING', 'T01 move before first policy');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name, kind, negative_policy)
                  VALUES (k('A'), k('CA'), NULL, 'TX', 'در راه بد', 'transit', 'allow')$q$, 'warehouse_transit_blocks_negative', 'T01 transit must block negative');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, code, name) VALUES (k('A'), k('CA'), 'NB', 'بی‌شعبه')$q$,
                'warehouse_branch_required', 'T01 standard warehouse needs a branch');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, code, name, kind, negative_policy, is_default_transit)
                  VALUES (k('A'), k('CA'), 'WT2', 'در راه دوم', 'transit', 'block', true)$q$, '23505', 'T01 one default transit per company');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name)
                  VALUES (k('A'), k('CA'), k('BF'), 'XB', 'شعبهٔ شرکت دیگر')$q$, '23503', 'T01 branch of another company');
END $$;

-- ---------- T02 (INV-INV-03..08): حرکت، میانگین موزون، علامت، قاعده، واحد، بچ، در راه، تغییرناپذیری ----------
DO $$
DECLARE r1 uuid; r2 uuid; i1 uuid; r3 uuid; p inventory.cost_pool;
BEGIN
  PERFORM c_ctx('A');
  r1 := c_mv('CA','W1','X','receipt',10,'2026-04-01','{"value":1000}');
  r2 := c_mv('CA','W1','X','receipt',10,'2026-04-02','{"cost":200}');
  i1 := c_mv('CA','W1','X','sale_issue',-5,'2026-04-03', jsonb_build_object('id', '30a00000-0000-7000-8000-0000000f0001'));
  PERFORM c_ok(c_mval(r1) = 1000 AND c_mval(r2) = 2000, 'T02 receipt values (input value / input unit cost)');
  PERFORM c_ok(c_mval(i1) = -750, 'T02 moving-average issue = 5 × 150');
  p := c_pool(i1);
  PERFORM c_ok(p.qty = 15 AND p.value = 2250 AND p.method = 'moving_average' AND p.warehouse_id IS NULL, 'T02 company-scope pool state');
  PERFORM c_ok((SELECT posting_seq FROM inventory.stock_move WHERE id = r2) > (SELECT posting_seq FROM inventory.stock_move WHERE id = r1), 'T02 posting_seq increases');
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.X')) = 15, 'T02 stock balance');
  PERFORM c_ok((SELECT branch_id FROM inventory.stock_move WHERE id = r1) = k('BA'), 'T02 branch taken from warehouse');
  -- واحد فرعی: کارتن = ۱۲
  r3 := c_mv('CA','W1','X','receipt',12,'2026-04-04', jsonb_build_object('uom', k('CTN'), 'qty_uom', 1, 'value', 1800));
  PERFORM c_ok((c_pool(r3)).qty = 27 AND (c_pool(r3)).value = 4050, 'T02 carton receipt converted to base');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',10,'2026-04-04', jsonb_build_object('uom', k('CTN'), 'qty_uom', 1, 'value', 10))$q$,
                'HK_INV_MOVE_UOM', 'T02 qty_base must equal qty_uom × factor');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',-1,'2026-04-04','{"value":10}')$q$, 'HK_INV_MOVE_SIGN', 'T02 receipt must be positive');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','sale_issue',1,'2026-04-04')$q$, 'HK_INV_MOVE_SIGN', 'T02 issue must be negative');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-04-04','{"rule":"pool_in"}')$q$, 'HK_INV_MOVE_RULE', 'T02 receipt rule must be input');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-04-04')$q$, 'stock_move_input_shape', 'T02 input rule needs a cost');
  PERFORM c_err($q$SELECT c_mv('CA','W1','LATTE','receipt',1,'2026-04-04','{"value":1}')$q$, 'HK_INV_NOT_STOCK_ITEM', 'T02 non-stock item has no moves');
  PERFORM c_err($q$SELECT c_mv('CA','W1','MILK','receipt',1,'2026-04-04','{"value":1}')$q$, 'HK_INV_BATCH_REQUIRED', 'T02 batch item needs batch');
  PERFORM c_err($q$SELECT c_mv('CA','WT','X','receipt',1,'2026-04-04','{"value":1}')$q$, 'HK_INV_TRANSIT_KIND', 'T02 transit only for transfers');
  PERFORM c_err(format($q$SELECT c_move(jsonb_build_object('company',k('CA'),'wh',k('W1'),'item',k('I.X'),'variant',k('V.TV'),'kind','receipt','qty',1,'date','2026-04-04','value',1))$q$),
                'HK_INV_SKU_NOT_FOUND', 'T02 variant must belong to item');
  PERFORM c_err($q$SELECT c_mv('CA','F1','X','receipt',1,'2026-04-04','{"value":1}')$q$, '23503', 'T02 warehouse of another company');
  PERFORM c_err(format('UPDATE inventory.stock_move SET qty_base = 1 WHERE id = %L', r1), '42501', 'T02 stock_move has no UPDATE grant');
  PERFORM c_err(format('DELETE FROM inventory.stock_move WHERE id = %L', r1), '42501', 'T02 stock_move has no DELETE grant');
  PERFORM c_err(format($q$INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value, cost_status, gl_date)
                         SELECT tenant_id, company_id, pool_id, id, 'adjustment', false, 'landed_cost', 1, 'known', move_date FROM inventory.stock_move WHERE id = %L$q$, r1),
                '42501', 'T02 valuation layers are engine-only');
  PERFORM c_err(format('UPDATE inventory.cost_pool SET value = 0 WHERE id = %L', p.id), '42501', 'T02 cost pool is engine-only');
  PERFORM c_err('UPDATE inventory.stock_balance SET qty = 0', '42501', 'T02 stock balance is engine-only');
  PERFORM c_err(format($q$SELECT inventory.valuate(m, 'initial', NULL, NULL) FROM inventory.stock_move m WHERE m.id = %L$q$, r1),
                '42501', 'T02 internal engine function is not executable by hk_app');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CA'))), 'T02 derived state consistent');
  PERFORM c_ok(inventory.verify_pool_replay(p.id) = 0, 'T02 full replay reproduces layers');
END $$;

-- ---------- T03 (INV-INV-09/10): منفی مجاز با هشدار، بهای نامعلوم، تسویهٔ کسری (میانگین) ----------
DO $$
DECLARE i uuid; r uuid; p inventory.cost_pool;
BEGIN
  PERFORM c_ctx('A');
  i := c_mv('CA','W1','NOD','sale_issue',-3,'2026-04-01');
  PERFORM c_ok(c_mval(i) = 0 AND (SELECT cost_status FROM inventory.valuation_layer WHERE move_id = i) = 'unknown', 'T03 issue from empty pool is unknown, not invented');
  PERFORM c_ok((SELECT count(*) FROM inventory.stock_exception WHERE move_id = i AND kind IN ('negative_stock','unknown_cost')) = 2,
               'T03 negative + unknown-cost exceptions recorded');
  r := c_mv('CA','W1','NOD','receipt',5,'2026-04-02','{"value":500}');
  PERFORM c_ok((SELECT value FROM inventory.valuation_layer WHERE move_id = r AND layer_kind = 'settlement') = -300, 'T03 settlement layer for deficit');
  p := c_pool(r);
  PERFORM c_ok(p.qty = 2 AND p.value = 200, 'T03 pool after settlement = 2 × 100');
  PERFORM c_ok(inventory.verify_pool_replay(p.id) = 0, 'T03 replay reproduces settlement');
END $$;

-- ---------- T04 (INV-INV-11): FIFO با کسری و تسویه (CF، استخر انبار) ----------
DO $$
DECLARE r1 uuid; r2 uuid; i1 uuid; i2 uuid; r3 uuid; p inventory.cost_pool;
BEGIN
  PERFORM c_ctx('A');
  r1 := c_mv('CF','F1','X','receipt',10,'2026-04-01','{"value":1000}');
  r2 := c_mv('CF','F1','X','receipt',10,'2026-04-02','{"value":2000}');
  i1 := c_mv('CF','F1','X','sale_issue',-15,'2026-04-03');
  PERFORM c_ok(c_mval(i1) = -2000, 'T04 FIFO issue 10×100 + 5×200');
  PERFORM c_ok(jsonb_array_length((SELECT fifo_detail FROM inventory.valuation_layer WHERE move_id = i1)) = 2, 'T04 fifo detail lists consumed layers');
  PERFORM c_ok((c_pool(i1)).warehouse_id = k('F1') AND (c_pool(i1)).method = 'fifo', 'T04 warehouse-scope FIFO pool');
  i2 := c_mv('CF','F1','X','sale_issue',-10,'2026-04-04');
  PERFORM c_ok(c_mval(i2) = -2000 AND (SELECT cost_status FROM inventory.valuation_layer WHERE move_id = i2) = 'estimated',
               'T04 deficit valued at last cost (estimated)');
  PERFORM c_ok((c_pool(i2)).deficit_qty = 5 AND (c_pool(i2)).deficit_value = 1000, 'T04 deficit tracked');
  r3 := c_mv('CF','F1','X','receipt',10,'2026-04-05','{"value":3000}');
  PERFORM c_ok((SELECT value FROM inventory.valuation_layer WHERE move_id = r3 AND layer_kind = 'settlement') = -500, 'T04 FIFO settlement 1000 − 1500');
  p := c_pool(r3);
  PERFORM c_ok(p.qty = 5 AND p.value = 1500 AND p.deficit_qty = 0, 'T04 pool after replenishment');
  PERFORM c_ok((SELECT sum(qty_remaining) FROM inventory.fifo_layer WHERE pool_id = p.id) = 5, 'T04 queue holds 5');
  PERFORM c_ok(inventory.verify_pool_replay(p.id) = 0, 'T04 replay reproduces FIFO');
END $$;

-- ---------- T05 (INV-INV-12/13): ثبت پس‌تاریخ و بازارزیابی idempotent ----------
DO $$
DECLARE r1 uuid; i1 uuid; b uuid; run uuid; n int; p inventory.cost_pool; b2 uuid;
BEGIN
  PERFORM c_ctx('A');
  r1 := c_mv('CA','W1','SYR','receipt',10,'2026-04-10', jsonb_build_object('value',1000,'id','30a00000-0000-7000-8000-0000000f0010'));
  i1 := c_mv('CA','W1','SYR','sale_issue',-4,'2026-04-12', jsonb_build_object('id','30a00000-0000-7000-8000-0000000f0011'));
  PERFORM c_ok(c_mval(i1) = -400, 'T05 issue before backdating');
  b := c_mv('CA','W1','SYR','receipt',10,'2026-04-11','{"value":3000}');
  p := c_pool(b);
  PERFORM c_ok(p.dirty_from_date = DATE '2026-04-11', 'T05 backdated move marks the pool dirty');
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CA'), 'backdated', '2026-04-01')
  RETURNING id INTO run;
  n := inventory.repost_pool(p.id, run, '2026-04-01');
  PERFORM c_ok(n = 1 AND c_mval(i1) = -800, 'T05 repost adds one delta: issue now 4 × 200');
  PERFORM c_ok((c_pool(b)).dirty_from_date IS NULL AND (c_pool(b)).qty = 16 AND (c_pool(b)).value = 3200, 'T05 pool clean after repost');
  PERFORM c_ok(inventory.repost_pool(p.id, run, '2026-04-01') = 0, 'T05 repost of a clean pool is a no-op');
  PERFORM c_ok(inventory.verify_pool_replay(p.id) = 0, 'T05 idempotent: full replay adds nothing');
  PERFORM c_ok((SELECT layers_added FROM inventory.repost_run WHERE id = run) = 1, 'T05 run counters');
  -- کف تاریخ GL: اصلاح در دورهٔ بسته به نخستین تاریخ باز می‌رود
  b2 := c_mv('CA','W1','SYR','receipt',4,'2026-04-09','{"value":4000}');
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CA'), 'backdated', '2026-05-01')
  RETURNING id INTO run;
  PERFORM inventory.repost_pool(p.id, run, '2026-05-01');
  PERFORM c_ok((SELECT gl_date FROM inventory.valuation_layer WHERE move_id = i1 AND repost_run_id = run) = DATE '2026-05-01', 'T05 GL floor date applied');
  PERFORM c_err(format('SELECT inventory.repost_pool(%L, uuidv7(), %L)', p.id, '2026-05-01'), 'HK_INV_REPOST_RUN', 'T05 repost needs a running run');
  UPDATE inventory.repost_run SET status = 'completed', finished_at = now() WHERE id = run;
  PERFORM c_err(format('SELECT inventory.repost_pool(%L, %L, %L)', p.id, run, '2026-05-01'), 'HK_INV_REPOST_RUN', 'T05 completed run cannot be reused');
END $$;

-- ---------- T06 (INV-INV-14): تعدیل بهای ثابت (هزینهٔ جانبی) ----------
DO $$
DECLARE r1 uuid := '30a00000-0000-7000-8000-0000000f0010'; i1 uuid := '30a00000-0000-7000-8000-0000000f0011'; run uuid; v_before numeric;
BEGIN
  PERFORM c_ctx('A');
  v_before := c_mval(i1);
  PERFORM inventory.add_cost_adjustment(r1, 1000, 'landed_cost', 'purchase', 'purchase.invoice', uuidv7(), NULL);
  PERFORM c_ok((c_pool(r1)).dirty_from_date = DATE '2026-04-10', 'T06 fixed adjustment dirties the pool from the receipt');
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CA'), 'cost_adjustment', '2026-04-01')
  RETURNING id INTO run;
  PERFORM inventory.repost_pool((c_pool(r1)).id, run, '2026-04-01');
  PERFORM c_ok(c_mval(i1) < v_before, 'T06 landed cost flows to the later issue');
  PERFORM c_ok(inventory.verify_pool_replay((c_pool(r1)).id) = 0, 'T06 replay consistent after adjustment');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, 10, 'landed_cost', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, i1),
                'HK_INV_ADJUST_TARGET', 'T06 adjustment only on incoming input moves');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, 0, 'landed_cost', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, r1),
                'HK_INV_ADJUST_AMOUNT', 'T06 zero delta rejected');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, 1.5, 'landed_cost', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, r1),
                'HK_INV_ADJUST_AMOUNT', 'T06 delta must respect the currency minor unit');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, 10, 'repost', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, r1),
                'HK_INV_ADJUST_REASON', 'T06 only fixed reasons');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, -999999, 'price_difference', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, r1),
                'HK_INV_ADJUST_NEGATIVE', 'T06 incoming value cannot become negative');
END $$;

-- ---------- T07 (INV-INV-15/16): سیاست block (جاری و پس‌تاریخ) و صندوق آفلاین ----------
DO $$
DECLARE o uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_mv('CA','W2','NOD','receipt',2,'2026-04-05','{"value":300}');
  PERFORM c_err($q$SELECT c_mv('CA','W2','NOD','sale_issue',-3,'2026-04-06')$q$, 'HK_INV_NEGATIVE_STOCK', 'T07 block warehouse rejects negative');
  PERFORM c_mv('CA','W2','NOD','receipt',10,'2026-04-25','{"value":1000}');
  PERFORM c_mv('CA','W2','NOD','sale_issue',-1,'2026-04-20');
  PERFORM c_err($q$SELECT c_mv('CA','W2','NOD','sale_issue',-2,'2026-04-21')$q$, 'HK_INV_NEGATIVE_STOCK',
                'T07 backdated issue that makes a past point negative is rejected');
  PERFORM c_mv('CA','W2','NOD','sale_issue',-1,'2026-04-21');
  o := c_mv('CA','W2','NOD','sale_issue',-20,'2026-04-26','{"origin":"offline_device"}');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_exception WHERE move_id = o AND kind = 'negative_stock'), 'T07 offline sale accepted with exception');
  PERFORM c_err($q$SELECT c_mv('CA','WT','NOD','transfer_out',-1,'2026-04-26','{"origin":"offline_device"}')$q$, 'HK_INV_NEGATIVE_STOCK',
                'T07 transit never goes negative, even offline');
END $$;

-- ---------- T08 (INV-INV-17): برگشت حرکت (ابطال) ----------
DO $$
DECLARE i1 uuid := '30a00000-0000-7000-8000-0000000f0001'; rv uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',5,'2026-04-04', jsonb_build_object('rev', %L::uuid))$q$, i1),
                'HK_INV_REVERSAL_MISMATCH', 'T08 reversal keeps the original date');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',4,'2026-04-03', jsonb_build_object('rev', %L::uuid))$q$, i1),
                'HK_INV_REVERSAL_MISMATCH', 'T08 reversal negates the full quantity');
  rv := c_mv('CA','W1','X','sale_issue',5,'2026-04-03', jsonb_build_object('rev', i1));
  PERFORM c_ok(c_mval(rv) = -c_mval(i1), 'T08 reversal value is the exact negation');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',5,'2026-04-03', jsonb_build_object('rev', %L::uuid))$q$, i1),
                '23505', 'T08 one reversal per move');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',5,'2026-04-03', jsonb_build_object('rev', %L::uuid))$q$, rv),
                'HK_INV_REVERSAL_MISMATCH', 'T08 a reversal is not reversible');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',-5,'2026-04-03', jsonb_build_object('rev', %L::uuid))$q$, rv),
                'HK_INV_MOVE_SIGN', 'T08 reversal quantity has the opposite sign');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',5,'2026-04-03', jsonb_build_object('rev', %L::uuid, 'acct', (SELECT id FROM ledger.account WHERE company_id = k('CA') AND code = '1402')))$q$, i1),
                'HK_INV_REVERSAL_MISMATCH', 'T08 reversal keeps the GL inventory account of the original');
END $$;

-- ---------- T09 (INV-INV-18): افتتاحیهٔ انبار یکتا و نخستین ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_mv('CF','F2','X','opening',5,'2026-03-21','{"value":500}');
  PERFORM c_err($q$SELECT c_mv('CF','F2','X','opening',5,'2026-03-21','{"value":500}')$q$, 'HK_INV_OPENING_DUPLICATE', 'T09 opening repeated for the same key (Sepidar trap)');
  PERFORM c_mv('CF','F2','SYR','opening',1,'2026-04-01','{"value":100}');
  PERFORM c_err($q$SELECT c_mv('CF','F2','SYR','receipt',1,'2026-03-25','{"value":1}')$q$, 'HK_INV_BEFORE_OPENING', 'T09 no move before opening');
  PERFORM c_err($q$SELECT c_mv('CF','F1','X','opening',1,'2026-04-10','{"value":1}')$q$, 'HK_INV_OPENING_NOT_FIRST', 'T09 opening after other moves');
  PERFORM c_ok((SELECT (c_pool(id)).warehouse_id FROM inventory.stock_move WHERE move_kind = 'opening' AND warehouse_id = k('F2') AND variant_id = k('V.X')) = k('F2'), 'T09 opening pool');
END $$;
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_mv('CF','F1','SYR','opening',1,'2026-03-21','{"value":100}');
END $$;
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CF','F1','SYR','opening',1,'2026-03-22','{"value":100}')$q$, 'HK_INV_OPENING_DUPLICATE', 'T09 second opening rejected (committed)');
END $$;

-- ---------- T10 (INV-INV-19..22): سریال: وضعیت، تعداد، تعارض آفلاین، گارانتی ----------
DO $$
DECLARE r uuid; i uuid; o uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES
    (k('A'), '30a00000-0000-7000-8000-0000000e0001', k('I.TV'), k('V.TV'), 'SN001'),
    (k('A'), '30a00000-0000-7000-8000-0000000e0002', k('I.TV'), k('V.TV'), 'SN002'),
    (k('A'), '30a00000-0000-7000-8000-0000000e0003', k('I.TV'), k('V.TV'), 'SN003');
  r := c_mv('CA','W1','TV','receipt',2,'2026-04-01','{"value":20000000}');
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES
    (k('A'), r, '30a00000-0000-7000-8000-0000000e0001'), (k('A'), r, '30a00000-0000-7000-8000-0000000e0002');
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT count(*) FROM inventory.serial WHERE status = 'in_stock' AND warehouse_id = k('W1')) = 2, 'T10 received serials in stock');
  PERFORM c_err($q$WITH m AS (SELECT c_mv('CA','W1','TV','receipt',2,'2026-04-02','{"value":2}') AS id)
                  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) SELECT k('A'), m.id, '30a00000-0000-7000-8000-0000000e0003' FROM m$q$,
                'HK_INV_SERIAL_COUNT', 'T10 serial count must equal quantity');
  PERFORM c_err($q$WITH m AS (SELECT c_mv('CA','W1','TV','sale_issue',-1,'2026-04-02') AS id)
                  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) SELECT k('A'), m.id, '30a00000-0000-7000-8000-0000000e0003' FROM m$q$,
                'HK_INV_SERIAL_STATE', 'T10 cannot issue a serial that is not in stock');
  PERFORM c_err($q$WITH m AS (SELECT c_mv('CA','W1','TV','receipt',1,'2026-04-02','{"value":2}') AS id)
                  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) SELECT k('A'), m.id, '30a00000-0000-7000-8000-0000000e0001' FROM m$q$,
                'HK_INV_SERIAL_STATE', 'T10 cannot receive a serial already in stock');
  i := c_mv('CA','W1','TV','sale_issue',-1,'2026-04-02', jsonb_build_object('party', k('C1')));
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), i, '30a00000-0000-7000-8000-0000000e0001');
  PERFORM c_ok((SELECT status = 'out' AND warranty_start = DATE '2026-04-02' AND warranty_end = DATE '2026-04-02' + 365 AND sold_to_party_id = k('C1')
                  FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0001'), 'T10 sale sets warranty and buyer');
  o := c_mv('CA','W1','TV','sale_issue',-1,'2026-04-03','{"origin":"offline_device"}');
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), o, '30a00000-0000-7000-8000-0000000e0001');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_exception WHERE move_id = o AND kind = 'serial_conflict'), 'T10 offline serial conflict recorded');
  PERFORM c_ok((SELECT sold_to_party_id = k('C1') AND warranty_start = DATE '2026-04-02' FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0001'),
               'T10 an offline conflict keeps the legitimate buyer and warranty (RV-X2-05)');
  PERFORM c_ok((SELECT detail->>'sold_to_before' = k('C1')::text FROM inventory.stock_exception WHERE move_id = o AND kind = 'serial_conflict'),
               'T10 the conflict records the previous buyer');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no, status) VALUES (k('A'), k('I.TV'), k('V.TV'), 'SN9', 'in_stock')$q$,
                'HK_INV_SERIAL_STATE', 'T10 new serial starts registered');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no) VALUES (k('A'), k('I.X'), k('V.X'), 'SN9')$q$,
                'HK_INV_SERIAL_NOT_TRACKED', 'T10 serial only for serial-tracked items');
  PERFORM c_err($q$UPDATE inventory.serial SET status = 'in_stock' WHERE serial_no = 'SN003'$q$, '42501', 'T10 serial state is engine-only');
  PERFORM c_err($q$UPDATE inventory.serial SET serial_no = 'X' WHERE serial_no = 'SN003'$q$, '42501', 'T10 serial number immutable');
  UPDATE inventory.serial SET notes = 'یادداشت' WHERE serial_no = 'SN003';
  PERFORM c_err($q$WITH m AS (SELECT c_mv('CA','W1','X','receipt',1,'2026-04-20','{"value":1}') AS id)
                  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) SELECT k('A'), m.id, '30a00000-0000-7000-8000-0000000e0003' FROM m$q$,
                'HK_INV_SERIAL_SKU', 'T10 serial of another SKU');
  PERFORM c_err($q$UPDATE inventory.serial_move SET qty_sign = 1$q$, '42501', 'T10 serial moves are append-only');
END $$;

-- ---------- T11 (INV-INV-23/24): بچ، انقضا، FEFO ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$INSERT INTO inventory.batch (tenant_id, item_id, batch_no) VALUES (k('A'), k('I.X'), 'L1')$q$, 'HK_INV_BATCH_NOT_TRACKED', 'T11 batch only for batch items');
  PERFORM c_err($q$INSERT INTO inventory.batch (tenant_id, item_id, batch_no) VALUES (k('A'), k('I.MILK'), 'L1')$q$, 'HK_INV_BATCH_EXPIRY_REQUIRED', 'T11 expiry required');
  INSERT INTO inventory.batch (tenant_id, id, item_id, batch_no, expiry_date) VALUES
    (k('A'), '30a00000-0000-7000-8000-0000000b0001', k('I.MILK'), 'B1', '2026-04-20'),
    (k('A'), '30a00000-0000-7000-8000-0000000b0002', k('I.MILK'), 'B2', '2026-04-15'),
    (k('A'), '30a00000-0000-7000-8000-0000000b0003', k('I.MILK'), 'B3', '2026-04-30');
  PERFORM c_mv('CA','W1','MILK','receipt',2,'2026-04-05', jsonb_build_object('value',200,'batch','30a00000-0000-7000-8000-0000000b0001'));
  PERFORM c_mv('CA','W1','MILK','receipt',2,'2026-04-05', jsonb_build_object('value',200,'batch','30a00000-0000-7000-8000-0000000b0002'));
  PERFORM c_mv('CA','W1','MILK','receipt',2,'2026-04-05', jsonb_build_object('value',200,'batch','30a00000-0000-7000-8000-0000000b0003'));
  PERFORM c_ok((SELECT array_agg(batch_no ORDER BY expiry_date) FROM inventory.fefo_candidates(k('W1'), k('V.MILK'), 3, '2026-04-10')) = ARRAY['B2','B1'],
               'T11 FEFO picks earliest expiry first');
  PERFORM c_ok((SELECT sum(take) FROM inventory.fefo_candidates(k('W1'), k('V.MILK'), 3, '2026-04-10')) = 3, 'T11 FEFO covers the quantity');
  PERFORM c_ok((SELECT array_agg(batch_no ORDER BY expiry_date) FROM inventory.fefo_candidates(k('W1'), k('V.MILK'), 3, '2026-04-18')) = ARRAY['B1','B3'],
               'T11 FEFO skips expired batches');
  PERFORM c_mv('CA','W1','MILK','sale_issue',-1,'2026-04-18', jsonb_build_object('batch','30a00000-0000-7000-8000-0000000b0002'));
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_exception WHERE kind = 'expired_batch'), 'T11 expired sale warns by default');
  INSERT INTO core.setting_value (tenant_id, setting_key, level, company_id, value)
  VALUES (k('A'), 'inventory.expired_batch_sale', 'company', k('CA'), '"block"');
  PERFORM c_err($q$SELECT c_mv('CA','W1','MILK','sale_issue',-1,'2026-04-18', jsonb_build_object('batch','30a00000-0000-7000-8000-0000000b0002'))$q$,
                'HK_INV_BATCH_EXPIRED', 'T11 expired sale blocked by setting');
  UPDATE inventory.batch SET status = 'recalled' WHERE id = '30a00000-0000-7000-8000-0000000b0003';
  PERFORM c_err($q$SELECT c_mv('CA','W1','MILK','sale_issue',-1,'2026-04-18', jsonb_build_object('batch','30a00000-0000-7000-8000-0000000b0003'))$q$,
                'HK_INV_BATCH_BLOCKED', 'T11 recalled batch cannot be sold');
  PERFORM c_err($q$UPDATE inventory.batch SET expiry_date = '2026-05-20' WHERE batch_no = 'B1'$q$, 'HK_INV_BATCH_LOCKED', 'T11 batch dates fixed after first move');
END $$;

-- ---------- T12 (INV-INV-25/26): bundle ردیابی ----------
DO $$
DECLARE b uuid; b2 uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.tracking_bundle (tenant_id, id, company_id, item_id, variant_id, warehouse_id, direction, total_qty_base)
  VALUES (k('A'), uuidv7(), k('CA'), k('I.TV'), k('V.TV'), k('W1'), 'out', 1) RETURNING id INTO b;
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, serial_no, qty_base) VALUES (k('A'), b, 'NEW-SERIAL', 1);
  PERFORM c_err(format($q$UPDATE inventory.tracking_bundle SET status = 'posted', source_doc_type = 'sales.invoice', source_doc_id = uuidv7() WHERE id = %L$q$, b),
                'HK_INV_BUNDLE_OUT_NEW', 'T12 outgoing bundle cannot invent serials');
  DELETE FROM inventory.tracking_bundle_entry WHERE bundle_id = b;
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, serial_id, qty_base) VALUES (k('A'), b, '30a00000-0000-7000-8000-0000000e0002', 1);
  UPDATE inventory.tracking_bundle SET status = 'posted', source_doc_type = 'sales.invoice', source_doc_id = uuidv7() WHERE id = b;
  PERFORM c_err(format($q$INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, serial_id, qty_base) VALUES (k('A'), %L, '30a00000-0000-7000-8000-0000000e0003', 1)$q$, b),
                'HK_INV_BUNDLE_LOCKED', 'T12 posted bundle entries are immutable');
  PERFORM c_err(format($q$UPDATE inventory.tracking_bundle SET total_qty_base = 2 WHERE id = %L$q$, b), 'HK_INV_BUNDLE_LOCKED', 'T12 posted bundle is immutable');
  -- بازماندهٔ جهش mutation:commerce: حذف bundle ثبت‌شده
  PERFORM c_err(format($q$DELETE FROM inventory.tracking_bundle WHERE id = %L$q$, b), 'HK_INV_BUNDLE_LOCKED', 'T12 a posted bundle is never deleted');
  INSERT INTO inventory.tracking_bundle (tenant_id, id, company_id, item_id, variant_id, warehouse_id, direction, total_qty_base)
  VALUES (k('A'), uuidv7(), k('CA'), k('I.MILK'), k('V.MILK'), k('W1'), 'in', 5) RETURNING id INTO b2;
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, new_batch_no, new_batch_expiry, qty_base) VALUES (k('A'), b2, 'B9', '2026-06-01', 3);
  PERFORM c_err(format($q$UPDATE inventory.tracking_bundle SET status = 'posted', source_doc_type = 'purchase.receipt', source_doc_id = uuidv7() WHERE id = %L$q$, b2),
                'HK_INV_BUNDLE_QTY', 'T12 bundle entries must sum to the line quantity');
  PERFORM c_err(format($q$INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, serial_no, qty_base) VALUES (k('A'), %L, 'Z', 2)$q$, b2),
                'bundle_entry_serial_qty', 'T12 a serial entry is one unit');
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, new_batch_no, new_batch_expiry, qty_base) VALUES (k('A'), b2, 'B10', '2026-06-02', 2);
  PERFORM c_err(format($q$UPDATE inventory.tracking_bundle SET status = 'posted' WHERE id = %L$q$, b2), '23514', 'T12 posted bundle needs its source document');
END $$;

-- ---------- T13 (INV-INV-27..29): چرخهٔ سند انبار؛ پیوند شماره، GL و حرکت (RV-COM-03) ----------
DO $$
DECLARE d uuid := uuidv7(); d2 uuid := uuidv7(); n uuid; l uuid; l2 uuid; mv uuid; j uuid; o1 uuid; o2 uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$INSERT INTO inventory.stock_doc (tenant_id, company_id, doc_type, doc_date, warehouse_id, to_warehouse_id)
                  VALUES (k('A'), k('CA'), 'transfer', '2026-04-20', k('W1'), k('W1'))$q$, 'stock_doc_transfer_shape', 'T13 transfer to the same warehouse');
  -- ردیف کاملاً معتبرِ «ثبت‌شده» در درج: فقط نگهبان گذار رد می‌کند (بدون جایگزین CHECK)
  PERFORM c_err($q$INSERT INTO inventory.stock_doc (tenant_id, id, company_id, doc_type, doc_date, warehouse_id, status, posted_at,
                                                    number_issued_id, doc_no, gl_status)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f1301', k('CA'), 'adjustment', '2026-04-20', k('W1'), 'posted', now(),
                          c_num(k('CA'), 'inventory.adjustment', '30a00000-0000-7000-8000-0000000f1301'), 'ADJ-X', 'not_required')$q$,
                'HK_INV_DOC_TRANSITION', 'T13 documents start as draft');
  -- بازماندهٔ جهش mutation:commerce: سند ثبت‌شدهٔ بی‌سطر
  PERFORM c_err($q$INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, reason_code)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f1302', k('CA'), k('BA'), 'adjustment', '2026-04-20', k('W1'), 'waste');
                  SELECT c_num(k('CA'), 'inventory.adjustment', '30a00000-0000-7000-8000-0000000f1302');
                  UPDATE inventory.stock_doc d SET status = 'posted', posted_at = now(), number_issued_id = x.id, doc_no = x.formatted, gl_status = 'not_required'
                    FROM core.number_issued x WHERE x.doc_id = d.id AND d.id = '30a00000-0000-7000-8000-0000000f1302'$q$,
                'HK_INV_DOC_EMPTY', 'T13 a posted stock document has at least one line');
  INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, reason_code)
  VALUES (k('A'), d, k('CA'), k('BA'), 'adjustment', '2026-04-20', k('W1'), 'waste');
  INSERT INTO inventory.stock_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction, reason_code)
  VALUES (k('A'), uuidv7(), d, 1, k('I.X'), k('V.X'), k('PCS'), 1, 1, 'out', 'waste') RETURNING id INTO l;
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), gl_status = 'not_required' WHERE id = %L$q$, d),
                'stock_doc_number_when_issued', 'T13 posting needs a number');
  n := c_num(k('CA'), 'inventory.adjustment', d);
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'not_required' WHERE id = %L$q$, n, d),
                'HK_INV_DOC_STOCK_LINK', 'T13 posted lines need their stock moves');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = c_num(k('CA'), 'sales.invoice', uuidv7()),
                         doc_no = 'A', gl_status = 'not_required' WHERE id = %L$q$, d),
                'HK_COMMERCE_NUMBER_LINK', 'T13 number must be issued to this stock document');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','NOD','waste',-1,'2026-04-20', jsonb_build_object('doc', %L::uuid, 'line', %L::uuid, 'doc_type', 'inventory.adjustment'));
                         UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'posted',
                                gl_journal_id = c_stock_jr(k('CA'), '2026-04-20', 'inventory.adjustment', %L, ARRAY[%L::uuid]) WHERE id = %L$q$, d, l, n, d, d, d),
                'HK_INV_DOC_STOCK_LINK', 'T13 a move of another SKU does not satisfy the line');
  mv := c_mv('CA','W1','X','waste',-1,'2026-04-20', jsonb_build_object('doc', d, 'line', l, 'doc_type', 'inventory.adjustment'));
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'not_required' WHERE id = %L$q$, n, d),
                'HK_COMMERCE_STOCK_GL_MISSING', 'T13 a valued perpetual adjustment needs its inventory journal');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = c_no(%L), gl_status = 'deferred' WHERE id = %L$q$, n, n, d),
                'HK_INV_DOC_GL', 'T13 a perpetual stock document GL is posted or not required, never deferred');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'posted',
                         gl_journal_id = c_journal(k('CA'), '2026-04-20', 'sales', 'sales.invoice', %L) WHERE id = %L$q$, n, d, d),
                'HK_COMMERCE_GL_LINK', 'T13 GL journal must originate from inventory/this document');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'posted',
                         gl_journal_id = c_stock_jr(k('CA'), '2026-04-20', 'inventory.adjustment', %L, ARRAY[%L::uuid], 'post', false, 1) WHERE id = %L$q$, n, d, d, d),
                'HK_COMMERCE_GL_AMOUNT', 'T13 inventory journal equals the move values');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'A', gl_status = 'not_required' WHERE id = %L$q$, n, d),
                'HK_COMMERCE_STOCK_GL_MISSING', 'T13 gl_status cannot dodge the journal of a valued move');
  j := c_stock_jr(k('CA'), '2026-04-20', 'inventory.adjustment', d, ARRAY[d]);
  UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted', gl_journal_id = j
   WHERE id = d;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT sum(debit_base - credit_base) FROM ledger.journal_line WHERE journal_id = j AND posting_key = 'inventory.waste') = -c_mval(mv),
               'T13 waste journal: Dr inventory.waste / Cr inventory at the issue value');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET description = 'تغییر' WHERE id = %L$q$, d), 'HK_INV_DOC_IMMUTABLE', 'T13 posted header immutable');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'draft' WHERE id = %L$q$, d), 'HK_INV_DOC_TRANSITION', 'T13 no posted → draft');
  PERFORM c_err(format($q$DELETE FROM inventory.stock_doc WHERE id = %L$q$, d), 'HK_INV_DOC_IMMUTABLE', 'T13 posted doc cannot be deleted');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc_line SET qty = 2, qty_base = 2 WHERE id = %L$q$, l), 'HK_INV_DOC_IMMUTABLE', 'T13 posted lines immutable');
  PERFORM c_err(format($q$INSERT INTO inventory.stock_doc_line (tenant_id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
                         VALUES (k('A'), %L, 2, k('I.X'), k('V.X'), k('PCS'), 1, 1, 'out')$q$, d), 'HK_INV_DOC_IMMUTABLE', 'T13 no lines added after posting');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'cancelled', cancelled_at = now(), cancel_journal_id = c_rev_jr(gl_journal_id, '2026-04-20')
                         WHERE id = %L$q$, d), 'stock_doc_cancel_meta', 'T13 cancel needs a reason');
  -- ابطال (RV-COM-02): حرکت‌ها برگردند و سند GL ابطال (برگشت سند اصل) لازم است
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-04-20') WHERE id = %L$q$, d), 'HK_INV_CANCEL_STOCK', 'T13 cancel reverses every move');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','waste',1,'2026-04-20', jsonb_build_object('rev', %L::uuid, 'doc', %L::uuid, 'line', %L::uuid, 'doc_type', 'inventory.adjustment'));
                         UPDATE inventory.stock_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه' WHERE id = %L$q$, mv, d, l, d),
                'stock_doc_cancel_gl', 'T13 cancelling a GL-posted document needs its cancel journal');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','waste',1,'2026-04-20', jsonb_build_object('rev', %L::uuid, 'doc', %L::uuid, 'line', %L::uuid, 'doc_type', 'inventory.adjustment'));
                         UPDATE inventory.stock_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه',
                                cancel_journal_id = c_stock_jr(k('CA'), '2026-04-20', 'inventory.adjustment', %L, ARRAY[%L::uuid], 'cancel', true) WHERE id = %L$q$,
                       mv, d, l, d, d, d),
                'HK_COMMERCE_GL_NOT_REVERSED', 'T13 cancel journal must be the reversal of the posted journal');
  PERFORM c_mv('CA','W1','X','waste',1,'2026-04-20', jsonb_build_object('rev', mv, 'doc', d, 'line', l, 'doc_type', 'inventory.adjustment'));
  UPDATE inventory.stock_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه', cancel_journal_id = c_rev_jr(j, '2026-04-20')
   WHERE id = d;
  -- انتقال دومرحله‌ای: ارسال (W1 → در راه) → دریافت (در راه → W2)
  INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, to_warehouse_id, transit_warehouse_id, two_step)
  VALUES (k('A'), d2, k('CA'), k('BA'), 'transfer', '2026-04-21', k('W1'), k('W2'), k('WT'), true);
  INSERT INTO inventory.stock_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
  VALUES (k('A'), uuidv7(), d2, 1, k('I.X'), k('V.X'), k('PCS'), 2, 2, 'out') RETURNING id INTO l2;
  n := c_num(k('CA'), 'inventory.transfer', d2);
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'in_transit', posted_at = now(), number_issued_id = %L, doc_no = 'T', gl_status = 'not_required' WHERE id = %L$q$, n, d2),
                'HK_INV_DOC_STOCK_LINK', 'T13 sending needs the out/in-transit moves');
  o1 := c_mv('CA','W1','X','transfer_out',-2,'2026-04-21', jsonb_build_object('doc', d2, 'line', l2, 'doc_type', 'inventory.transfer'));
  PERFORM c_mv('CA','WT','X','transfer_in',2,'2026-04-21', jsonb_build_object('rule','source','src', o1, 'doc', d2, 'line', l2, 'doc_type', 'inventory.transfer'));
  UPDATE inventory.stock_doc SET status = 'in_transit', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'not_required' WHERE id = d2;
  UPDATE inventory.stock_doc_line SET received_qty_base = 2 WHERE id = l2;
  PERFORM c_err(format($q$UPDATE inventory.stock_doc_line SET qty = 3, qty_base = 3 WHERE id = %L$q$, l2), 'HK_INV_DOC_IMMUTABLE', 'T13 in-transit lines: only received qty');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted' WHERE id = %L$q$, d2), 'stock_doc_two_step_posted', 'T13 receiving needs a received date');
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', received_date = '2026-04-22', received_at = now() WHERE id = %L$q$, d2),
                'HK_INV_DOC_STOCK_LINK', 'T13 receiving needs the transit-out/destination-in moves (no stock out of thin air)');
  o2 := c_mv('CA','WT','X','transfer_out',-2,'2026-04-22', jsonb_build_object('doc', d2, 'line', l2, 'doc_type', 'inventory.transfer'));
  PERFORM c_mv('CA','W2','X','transfer_in',2,'2026-04-22', jsonb_build_object('rule','source','src', o2, 'doc', d2, 'line', l2, 'doc_type', 'inventory.transfer'));
  UPDATE inventory.stock_doc SET status = 'posted', received_date = '2026-04-22', received_at = now() WHERE id = d2;
END $$;

-- ---------- T14 (INV-INV-30..32): انبارگردانی ----------
DO $$
DECLARE s uuid := uuidv7(); s2 uuid := uuidv7(); l uuid; n uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.count_session (tenant_id, id, company_id, branch_id, warehouse_id, count_date, rounds)
  VALUES (k('A'), s, k('CA'), k('BA'), k('W1'), '2026-04-30', 2);
  INSERT INTO inventory.count_line (tenant_id, id, session_id, line_no, item_id, variant_id, uom_id)
  VALUES (k('A'), uuidv7(), s, 1, k('I.X'), k('V.X'), k('PCS')) RETURNING id INTO l;
  PERFORM c_err(format($q$INSERT INTO inventory.count_entry (tenant_id, line_id, round_no, qty, qty_base, counted_by) VALUES (k('A'), %L, 1, 5, 5, k('U1'))$q$, l),
                'HK_INV_COUNT_STATE', 'T14 entries only while counting');
  PERFORM c_err(format($q$UPDATE inventory.count_session SET status = 'reviewing', reviewed_at = now(), started_at = now() WHERE id = %L$q$, s),
                'HK_INV_COUNT_STATE', 'T14 draft cannot jump to reviewing');
  UPDATE inventory.count_session SET status = 'counting', started_at = now() WHERE id = s;
  INSERT INTO inventory.count_session (tenant_id, id, company_id, warehouse_id, count_date) VALUES (k('A'), s2, k('CA'), k('W1'), '2026-04-30');
  PERFORM c_err(format($q$UPDATE inventory.count_session SET status = 'counting', started_at = now() WHERE id = %L$q$, s2), '23505', 'T14 one open count per warehouse');
  INSERT INTO inventory.count_entry (tenant_id, line_id, round_no, qty, qty_base, counted_by) VALUES (k('A'), l, 1, 20, 20, k('U1'));
  PERFORM c_err(format($q$INSERT INTO inventory.count_entry (tenant_id, line_id, round_no, qty, qty_base, counted_by) VALUES (k('A'), %L, 2, 20, 20, k('U1'))$q$, l),
                'HK_INV_COUNT_SAME_COUNTER', 'T14 second round by another counter');
  INSERT INTO inventory.count_entry (tenant_id, line_id, round_no, qty, qty_base, counted_by) VALUES (k('A'), l, 2, 20, 20, k('U2'));
  PERFORM c_err(format($q$UPDATE inventory.count_line SET system_qty_base = 30 WHERE id = %L$q$, l), 'HK_INV_COUNT_STATE', 'T14 system snapshot only in review');
  PERFORM c_err('UPDATE inventory.count_entry SET qty = 1', '42501', 'T14 count entries are append-only');
  UPDATE inventory.count_session SET status = 'reviewing', reviewed_at = now() WHERE id = s;
  UPDATE inventory.count_line SET system_qty_base = 30 WHERE id = l;
  n := c_num(k('CA'), 'inventory.count', s);
  PERFORM c_err(format($q$UPDATE inventory.count_session SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'x' WHERE id = %L$q$, n, s),
                'HK_INV_COUNT_INCOMPLETE', 'T14 every line needs an accepted count');
  UPDATE inventory.count_line SET counted_qty_base = 20 WHERE id = l;
  UPDATE inventory.count_session SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n) WHERE id = s;
  PERFORM c_err(format($q$UPDATE inventory.count_session SET blind = false WHERE id = %L$q$, s), 'HK_INV_COUNT_STATE', 'T14 posted count immutable');
  PERFORM c_err(format($q$UPDATE inventory.count_line SET counted_qty_base = 21 WHERE id = %L$q$, l), 'HK_INV_COUNT_STATE', 'T14 posted count lines immutable');
END $$;

-- ---------- T15 (INV-INV-33/34): بستن ادواری؛ سطرها، سند GL، حالت، هم‌پوشانی (RV-COM-07/08/09/17) ----------
DO $$
DECLARE pc uuid := uuidv7(); pc2 uuid := uuidv7(); op uuid := uuidv7(); fy uuid; fyca uuid; acc uuid; acca uuid; j uuid; l uuid; v_lines jsonb;
BEGIN
  PERFORM c_ctx('A');
  SELECT id INTO fy FROM ledger.fiscal_year WHERE company_id = k('CP');
  SELECT id INTO fyca FROM ledger.fiscal_year WHERE company_id = k('CA');
  SELECT id INTO acc FROM ledger.account WHERE company_id = k('CP') AND code = '1401';
  SELECT id INTO acca FROM ledger.account WHERE company_id = k('CA') AND code = '1401';
  -- ثبت ماندهٔ آغاز حالت ادواری (از افتتاحیهٔ GL): زیردفتر پیش از نخستین بستن خالی نیست
  INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis, opening_value, closing_value, cogs_value)
  VALUES (k('A'), op, k('CP'), fy, '2026-03-21', '2026-03-21', 'opening', 100, 100, 0);
  INSERT INTO inventory.periodic_close_line (tenant_id, close_id, company_id, asset_account_id, opening_value, closing_value)
  VALUES (k('A'), op, k('CP'), acc, 100, 100);
  UPDATE inventory.periodic_close SET status = 'posted', posted_at = now() WHERE id = op;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CP'), '2026-05-01') WHERE account_id = acc) = 100,
               'T15 periodic subledger starts from the registered opening, not empty');
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, company_id, fiscal_year_id, period_from, period_to, basis, opening_value, closing_value, cogs_value)
                         VALUES (k('A'), k('CP'), %L, '2026-03-21', '2026-03-21', 'opening', 100, 90, 10)$q$, fy),
                'periodic_close_opening_shape', 'T15 an opening registration has no movement');
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, company_id, fiscal_year_id, period_from, period_to, basis,
                         opening_value, purchases_value, purchase_returns_value, closing_value, cogs_value)
                         VALUES (k('A'), k('CP'), %L, '2026-03-21', '2026-06-21', 'valuation', 100, 1000, 50, 200, 1)$q$, fy),
                'periodic_close_cogs', 'T15 COGS = opening + purchases − returns − discounts − closing');
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, company_id, fiscal_year_id, period_from, period_to, basis,
                         opening_value, purchases_value, purchase_returns_value, purchase_discounts_value, closing_value, cogs_value)
                         VALUES (k('A'), k('CP'), %L, '2026-03-21', '2026-06-21', 'valuation', 100, 1000, 50, 30, 200, 850)$q$, fy),
                'periodic_close_cogs', 'T15 purchase discounts reduce COGS (RV-COM-09)');
  INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis,
                                        opening_value, purchases_value, purchase_returns_value, closing_value, cogs_value)
  VALUES (k('A'), pc, k('CP'), fy, '2026-03-22', '2026-06-21', 'valuation', 100, 1000, 50, 200, 850);
  INSERT INTO inventory.periodic_close_line (tenant_id, id, close_id, company_id, asset_account_id, opening_value, closing_value)
  VALUES (k('A'), uuidv7(), pc, k('CP'), acc, 100, 200) RETURNING id INTO l;
  -- ردیف کاملاً معتبرِ ثبت‌شده در درج: فقط نگهبان رد می‌کند
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, company_id, fiscal_year_id, period_from, period_to, basis, cogs_value, status, posted_at, gl_journal_id)
                         VALUES (k('A'), k('CP'), %L, '2026-06-22', '2026-07-21', 'valuation', 0, 'posted', now(),
                                 c_journal(k('CP'), '2026-07-21', 'inventory', 'inventory.periodic_close', uuidv7()))$q$, fy),
                'HK_INV_PERIODIC_STATE', 'T15 close starts as draft');
  -- قالب §۵-۶ (RV-COM-09): ابتدا از حساب موجودی (نه کلید هزینهٔ inventory.opening_stock)، خرید، برگشت، پایان
  v_lines := jsonb_build_array(
    jsonb_build_object('key','inventory.cogs','dr',100), jsonb_build_object('acct',acc,'key','inventory.asset','cr',100),
    jsonb_build_object('key','inventory.cogs','dr',1000), jsonb_build_object('key','purchase.purchases','cr',1000),
    jsonb_build_object('key','purchase.returns','dr',50), jsonb_build_object('key','inventory.cogs','cr',50),
    jsonb_build_object('acct',acc,'key','inventory.asset','dr',200), jsonb_build_object('key','inventory.cogs','cr',200));
  PERFORM c_err(format($q$UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                         gl_journal_id = c_jr(k('CP'), '2026-06-21', 'inventory', 'inventory.periodic_close', %L, 'post', %L::jsonb - 0 - 0) WHERE id = %L$q$, pc, v_lines, pc),
                'HK_COMMERCE_GL_AMOUNT', 'T15 close journal must relieve the opening from the inventory account (the old template left it there)');
  PERFORM c_err(format($q$UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                         gl_journal_id = c_journal(k('CP'), '2026-06-21', 'sales', 'sales.invoice', %L) WHERE id = %L$q$, pc, pc),
                'HK_COMMERCE_GL_LINK', 'T15 close journal originates from inventory/this close');
  PERFORM c_err(format($q$UPDATE inventory.periodic_close_line SET closing_value = 199 WHERE id = %L;
                         UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                         gl_journal_id = c_jr(k('CP'), '2026-06-21', 'inventory', 'inventory.periodic_close', %L, 'post', %L::jsonb) WHERE id = %L$q$, l, pc, v_lines, pc),
                'HK_INV_PERIODIC_LINES', 'T15 lines sum to the header opening/closing');
  -- بازماندهٔ جهش mutation:commerce: COGS درست ولی حساب موجودی به مانده پایان نمی‌رسد (ارزش پایان به حساب دیگری)
  PERFORM c_err(format($q$UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                         gl_journal_id = c_jr(k('CP'), '2026-06-21', 'inventory', 'inventory.periodic_close', %L, 'post', jsonb_build_array(
                           jsonb_build_object('key','inventory.cogs','dr',100), jsonb_build_object('key','purchase.purchases','cr',100),
                           jsonb_build_object('key','inventory.cogs','dr',1000), jsonb_build_object('key','purchase.purchases','cr',1000),
                           jsonb_build_object('key','purchase.returns','dr',50), jsonb_build_object('key','inventory.cogs','cr',50),
                           jsonb_build_object('key','purchase.purchases','dr',200), jsonb_build_object('key','inventory.cogs','cr',200))) WHERE id = %L$q$, pc, pc),
                'HK_COMMERCE_GL_AMOUNT', 'T15 the close journal moves each inventory account to its closing value, not just COGS');
  j := c_jr(k('CP'), '2026-06-21', 'inventory', 'inventory.periodic_close', pc, 'post', v_lines);
  UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(), gl_journal_id = j WHERE id = pc;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT sum(debit_base - credit_base) FROM ledger.journal_line WHERE journal_id = j AND account_id = acc) + 100 = 200,
               'T15 inventory account = closing value after the close (GL opening 100 + close journal)');
  PERFORM c_ok((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CP'), '2026-07-01') WHERE account_id = acc) = 200,
               'T15 periodic subledger = closing value');
  PERFORM c_err(format($q$UPDATE inventory.periodic_close SET closing_value = 300, cogs_value = 750 WHERE id = %L$q$, pc), 'HK_INV_PERIODIC_STATE', 'T15 posted close immutable');
  PERFORM c_err(format($q$UPDATE inventory.periodic_close_line SET closing_value = 999999 WHERE id = %L$q$, l), 'HK_INV_PERIODIC_STATE', 'T15 lines of a posted close immutable (RV-COM-07)');
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close_line (tenant_id, close_id, company_id, asset_account_id, posting_group_code, opening_value, closing_value)
                         VALUES (k('A'), %L, k('CP'), %L, 'X', 0, 5)$q$, pc, acc), 'HK_INV_PERIODIC_STATE', 'T15 no lines added to a posted close');
  PERFORM c_err(format($q$DELETE FROM inventory.periodic_close_line WHERE id = %L$q$, l), 'HK_INV_PERIODIC_STATE', 'T15 lines of a posted close cannot be deleted');
  -- بازماندهٔ جهش mutation:commerce: سطر بستن ثبت‌شده به بستن پیش‌نویس دیگری منتقل نمی‌شود
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis, cogs_value)
                         VALUES (k('A'), '30a00000-0000-7000-8000-0000000f1501', k('CP'), %L, '2026-06-22', '2026-07-21', 'valuation', 0);
                         UPDATE inventory.periodic_close_line SET close_id = '30a00000-0000-7000-8000-0000000f1501' WHERE id = %L$q$, fy, l),
                'HK_INV_PERIODIC_STATE', 'T15 a line never moves out of its close');
  PERFORM c_err(format($q$DELETE FROM inventory.periodic_close WHERE id = %L$q$, pc), 'HK_INV_PERIODIC_STATE', 'T15 posted close cannot be deleted');
  -- هم‌پوشانی (RV-COM-08): دو بستن ثبت‌شده برای همان ماه‌ها
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis, cogs_value)
                         VALUES (k('A'), %L, k('CP'), %L, '2026-03-22', '2026-09-21', 'valuation', 0);
                         INSERT INTO inventory.periodic_close_line (tenant_id, close_id, company_id, asset_account_id, opening_value, closing_value)
                         VALUES (k('A'), %L, k('CP'), %L, 0, 0);
                         UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                                gl_journal_id = c_journal(k('CP'), '2026-09-21', 'inventory', 'inventory.periodic_close', %L) WHERE id = %L$q$, pc2, fy, pc2, acc, pc2, pc2),
                '23P01', 'T15 overlapping posted closes are rejected');
  -- حالت (RV-COM-08): شرکت دائمی بستن ادواری ندارد (سند همان شرکت تا فقط نگهبان حالت رد کند)
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis, cogs_value)
                         VALUES (k('A'), %L, k('CA'), %L, '2026-03-21', '2026-06-21', 'valuation', 0);
                         INSERT INTO inventory.periodic_close_line (tenant_id, close_id, company_id, asset_account_id, opening_value, closing_value)
                         VALUES (k('A'), %L, k('CA'), %L, 0, 0);
                         UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                                gl_journal_id = c_journal(k('CA'), '2026-06-21', 'inventory', 'inventory.periodic_close', %L) WHERE id = %L$q$,
                       pc2, fyca, pc2, acca, pc2, pc2),
                'HK_INV_PERIODIC_MODE', 'T15 periodic close only in periodic mode');
  PERFORM c_err(format($q$INSERT INTO inventory.periodic_close (tenant_id, id, company_id, fiscal_year_id, period_from, period_to, basis, cogs_value)
                         VALUES (k('A'), %L, k('CP'), %L, '2026-06-22', '2027-04-21', 'valuation', 0);
                         UPDATE inventory.periodic_close SET status = 'posted', posted_at = now(),
                                gl_journal_id = c_journal(k('CP'), '2026-09-21', 'inventory', 'inventory.periodic_close', %L) WHERE id = %L$q$, pc2, fy, pc2, pc2),
                'HK_INV_PERIODIC_PERIOD', 'T15 close period lies inside its fiscal year');
  -- برگشت: سند برگشت = برگشت همان سند بستن
  PERFORM c_err(format($q$UPDATE inventory.periodic_close SET status = 'reversed',
                         reversal_journal_id = c_journal(k('CP'), '2026-06-22', 'inventory', 'inventory.periodic_close', %L, 'reverse') WHERE id = %L$q$, pc, pc),
                'HK_COMMERCE_GL_NOT_REVERSED', 'T15 reversal journal must reverse the close journal');
  UPDATE inventory.periodic_close SET status = 'reversed', reversal_journal_id = c_rev_jr(j, '2026-06-22', 'reverse') WHERE id = pc;
END $$;

-- ---------- T16 (INV-INV-02): سیاست تاریخ‌دار ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, valuation_method) VALUES (k('A'), k('CA'), '2027-03-21', 'fifo')$q$,
                'HK_INV_POLICY_METHOD_CHANGE', 'T16 valuation method change is v2');
  PERFORM c_err($q$INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, inventory_mode) VALUES (k('A'), k('CA'), '2026-04-01', 'periodic')$q$,
                'HK_INV_POLICY_RETROACTIVE', 'T16 no policy over existing moves');
  PERFORM c_err($q$UPDATE inventory.company_policy SET inventory_mode = 'periodic' WHERE company_id = k('CA')$q$, 'HK_INV_POLICY_LOCKED', 'T16 policy locked by moves');
  UPDATE inventory.company_policy SET negative_stock_default = 'allow' WHERE company_id = k('CA');
  INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, inventory_mode) VALUES (k('A'), k('CP'), '2027-03-21', 'perpetual');
  PERFORM c_err($q$INSERT INTO inventory.company_policy (tenant_id, company_id, effective_from, inventory_mode) VALUES (k('A'), k('CP'), '2026-12-01', 'perpetual')$q$,
                'HK_INV_POLICY_RETROACTIVE', 'T16 no policy before a later one');
END $$;

-- ---------- T17 (INV-INV-01): نگهبان انبار ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$UPDATE inventory.warehouse SET code = 'W1X' WHERE id = k('W1')$q$, 'HK_INV_WAREHOUSE_LOCKED', 'T17 warehouse code immutable');
  PERFORM c_err($q$UPDATE inventory.warehouse SET branch_id = NULL, kind = 'transit', negative_policy = 'block' WHERE id = k('W1')$q$,
                'HK_INV_WAREHOUSE_LOCKED', 'T17 kind fixed after moves');
  UPDATE inventory.warehouse SET name = 'انبار مرکزی' WHERE id = k('W1');
END $$;

-- ---------- T18 (INV-INV-35): زیردفتر موجودی برای تطبیق با GL ----------
DO $$
DECLARE acc uuid; r uuid; i uuid; v_before numeric; v_before_d numeric;
BEGIN
  PERFORM c_ctx('A');
  SELECT id INTO acc FROM ledger.account WHERE company_id = k('CF') AND code = '1401';
  v_before := coalesce((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CF'), '2026-12-31') WHERE account_id = acc), 0);
  v_before_d := coalesce((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CF'), '2026-05-01') WHERE account_id = acc), 0);
  r := c_mv('CF','F2','NOD','receipt',4,'2026-05-01', jsonb_build_object('value', 400, 'acct', acc));
  i := c_mv('CF','F2','NOD','sale_issue',-1,'2026-05-02', jsonb_build_object('acct', acc));
  PERFORM c_ok((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CF'), '2026-12-31') WHERE account_id = acc) = v_before + 300,
               'T18 subledger balance per GL account');
  PERFORM c_ok((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CF'), '2026-05-01') WHERE account_id = acc) = v_before_d + 400,
               'T18 subledger as-of date honoured');
  PERFORM c_ok((SELECT balance_base FROM inventory.ledger_subledger_stock(k('CF'), '2026-12-31') WHERE account_id = acc)
               = (SELECT sum(l.value) FROM inventory.valuation_layer l JOIN inventory.stock_move m ON m.id = l.move_id
                   WHERE m.company_id = k('CF') AND m.asset_account_id = acc AND l.gl_date <= '2026-12-31'),
               'T18 subledger = Σ layers of the account''s moves (every perpetual move carries its account; RV-COM-17)');
  PERFORM c_ok((SELECT currency FROM inventory.ledger_subledger_stock(k('CF'), '2026-12-31') WHERE account_id = acc) = 'IRR',
               'T18 inventory subledger is reported in base currency (inventory GL lines are base-only)');
  PERFORM c_ok(EXISTS (SELECT 1 FROM ledger.subledger_source WHERE subledger_kind = 'inventory' AND balance_function = 'inventory.ledger_subledger_stock'),
               'T18 subledger registered with ledger');
END $$;

-- ---------- T19 (INV-INV-36): انتقال با در راه (استخر انبار) ----------
DO $$
DECLARE o1 uuid; i1 uuid; o2 uuid; i2 uuid; doc uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  o1 := c_mv('CF','F1','X','transfer_out',-2,'2026-04-06', jsonb_build_object('doc', doc));
  i1 := c_mv('CF','FT','X','transfer_in',2,'2026-04-06', jsonb_build_object('rule','source','src', o1, 'doc', doc));
  PERFORM c_ok(c_mval(i1) = -c_mval(o1) AND c_mval(o1) = -600, 'T19 transit receives the source value (2 × 300)');
  o2 := c_mv('CF','FT','X','transfer_out',-2,'2026-04-07', jsonb_build_object('doc', doc));
  i2 := c_mv('CF','F2','X','transfer_in',2,'2026-04-07', jsonb_build_object('rule','source','src', o2, 'doc', doc));
  PERFORM c_ok(c_mval(i2) = 600 AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('FT') AND variant_id = k('V.X')) = 0,
               'T19 transit empties after receipt');
  PERFORM c_err(format($q$SELECT c_mv('CF','FT','X','transfer_in',1,'2026-04-07', jsonb_build_object('rule','source','src', %L::uuid))$q$, i1),
                'HK_INV_COST_SOURCE', 'T19 transfer_in must source a transfer_out');
  PERFORM c_err(format($q$SELECT c_mv('CF','F2','X','transfer_in',2,'2026-04-05', jsonb_build_object('rule','source','src', %L::uuid))$q$, o2),
                'HK_INV_COST_SOURCE', 'T19 receipt cannot predate the shipment');
  PERFORM c_err($q$SELECT c_mv('CF','FT','X','transfer_out',-1,'2026-04-08')$q$, 'HK_INV_NEGATIVE_STOCK', 'T19 transit cannot go negative');
END $$;

-- ---------- T20 (INV-INV-37): تولید داخلی (ارزش خروجی = Σ اجزا) ----------
DO $$
DECLARE doc uuid := uuidv7(); g uuid := uuidv7(); c1 uuid; o uuid;
BEGIN
  PERFORM c_ctx('A');
  c1 := c_mv('CA','W1','MILK','production_out',-1,'2026-04-12', jsonb_build_object('batch','30a00000-0000-7000-8000-0000000b0001','doc',doc,'group',g));
  o := c_mv('CA','W1','SYR','production_in',1,'2026-04-12', jsonb_build_object('rule','components','doc',doc,'group',g));
  PERFORM c_ok(c_mval(o) = -c_mval(c1) AND c_mval(o) > 0, 'T20 production output valued at its components');
  PERFORM c_err($q$SELECT c_mv('CA','W1','MILK','production_out',-1,'2026-04-12', jsonb_build_object('batch','30a00000-0000-7000-8000-0000000b0001'))$q$,
                'stock_move_production_group', 'T20 production moves carry a cost group');
END $$;

-- ---------- T21 (INV-INV-38): برگشت از فروش به بهای فروش اصلی ----------
DO $$
DECLARE i uuid; r uuid; rc uuid;
BEGIN
  PERFORM c_ctx('A');
  i := c_mv('CF','F1','X','sale_issue',-2,'2026-04-15');
  r := c_mv('CF','F1','X','sale_return',1,'2026-04-16', jsonb_build_object('rule','source','src', i));
  PERFORM c_ok(c_mval(r) = round(-c_mval(i) / 2, 0), 'T21 partial return at the original unit cost');
  rc := (SELECT id FROM inventory.stock_move WHERE company_id = k('CF') AND move_kind = 'receipt' ORDER BY posting_seq LIMIT 1);
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','X','sale_return',1,'2026-04-16', jsonb_build_object('rule','source','src', %L::uuid))$q$, rc),
                'HK_INV_COST_SOURCE', 'T21 sale return must source a sale issue');
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','X','sale_return',1,'2026-04-14', jsonb_build_object('rule','source','src', %L::uuid))$q$, i),
                'HK_INV_COST_SOURCE', 'T21 return cannot predate the sale');
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','X','sale_return',3,'2026-04-16', jsonb_build_object('rule','source','src', %L::uuid))$q$, i),
                'HK_INV_COST_SOURCE', 'T21 return cannot exceed the sale');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CF'))) AND NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CA'))),
               'T21 derived state consistent for both companies');
END $$;

-- ---------- T22 (INV-INV-39): بازسازی مشتق‌ها (قلاب درون‌ریزی) ----------
DO $$
DECLARE n int; v_bal numeric;
BEGIN
  PERFORM c_ctx('A');
  SELECT sum(qty) INTO v_bal FROM inventory.stock_balance WHERE company_id = k('CF');
  n := inventory.rebuild_derived(k('CF'));
  PERFORM c_ok(n > 0 AND (SELECT sum(qty) FROM inventory.stock_balance WHERE company_id = k('CF')) = v_bal, 'T22 rebuild reproduces balances and layers');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CF'))), 'T22 consistent after rebuild');
END $$;
-- RV-COM-18: صدورِ هنگام بازارزیابیِ در صف (استخر کثیف) درون‌ریزی را رد نمی‌کند؛ اصلاح‌های پس از نقطهٔ کثیف همان کار معوق‌اند
DO $$
DECLARE n int;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_mv('CF','F1','X','receipt',3,'2026-04-02','{"value":999}');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.cost_pool WHERE company_id = k('CF') AND dirty_from_date IS NOT NULL), 'T22 a backdated receipt leaves a dirty pool');
  n := inventory.rebuild_derived(k('CF'));
  PERFORM c_ok(n > 0 AND NOT EXISTS (SELECT 1 FROM inventory.cost_pool WHERE company_id = k('CF') AND dirty_from_date IS NOT NULL)
               AND NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CF'))), 'T22 rebuild of a dirty export completes the pending repost');
END $$;

-- ---------- T23 (INV-INV-40): نقطهٔ بازیابی و بازپخش از آن (FIFO) ----------
DO $$
DECLARE r1 uuid; i1 uuid; cp uuid; b uuid; run uuid; pid uuid;
BEGIN
  PERFORM c_ctx('A');
  r1 := c_mv('CF','F2','SYR','receipt',10,'2026-06-01','{"value":1000}');
  i1 := c_mv('CF','F2','SYR','sale_issue',-4,'2026-06-02');
  pid := (c_pool(r1)).id;
  cp := inventory.create_checkpoint(pid);
  PERFORM c_ok(cp IS NOT NULL AND (SELECT jsonb_array_length(fifo_state) FROM inventory.pool_checkpoint WHERE id = cp) = 1, 'T23 checkpoint captures the FIFO queue');
  PERFORM c_mv('CF','F2','SYR','receipt',5,'2026-06-05','{"value":1000}');
  PERFORM c_mv('CF','F2','SYR','sale_issue',-8,'2026-06-06');
  b := c_mv('CF','F2','SYR','receipt',2,'2026-06-03','{"value":600}');
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CF'), 'backdated', '2026-06-01')
  RETURNING id INTO run;
  PERFORM inventory.repost_pool(pid, run, '2026-06-01');
  PERFORM c_ok((SELECT count(*) FROM inventory.pool_checkpoint WHERE pool_id = pid) = 1, 'T23 checkpoint before the dirty point survives');
  PERFORM c_ok(inventory.verify_pool_replay(pid) = 0 AND NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CF'))), 'T23 replay from checkpoint = full replay');
  UPDATE inventory.warehouse SET is_active = false WHERE id = k('F2');
  PERFORM c_err($q$SELECT c_mv('CF','F2','SYR','receipt',1,'2026-06-07','{"value":1}')$q$, 'HK_INV_WAREHOUSE_INACTIVE', 'T23 inactive warehouse takes no new moves');
  UPDATE inventory.warehouse SET is_active = true WHERE id = k('F2');
  UPDATE inventory.stock_exception SET status = 'acknowledged' WHERE id = (SELECT id FROM inventory.stock_exception WHERE kind = 'negative_stock' ORDER BY created_at LIMIT 1);
  PERFORM c_err($q$UPDATE inventory.stock_exception SET status = 'open' WHERE status = 'acknowledged'$q$, 'HK_INV_EXCEPTION_STATE', 'T23 exceptions move forward only');
  PERFORM c_err($q$UPDATE inventory.stock_exception SET status = 'resolved' WHERE status = 'acknowledged'$q$, '23514', 'T23 resolution needs a note and time');
  UPDATE inventory.stock_exception SET status = 'resolved', resolved_at = now(), resolved_by = k('U1'), resolution_note = 'شمارش شد' WHERE status = 'acknowledged';
END $$;
DO $$
DECLARE s uuid := uuidv7(); l uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.count_session (tenant_id, id, company_id, warehouse_id, count_date, rounds) VALUES (k('A'), s, k('CA'), k('W2'), '2026-05-30', 1);
  INSERT INTO inventory.count_line (tenant_id, id, session_id, line_no, item_id, variant_id, uom_id) VALUES (k('A'), uuidv7(), s, 1, k('I.NOD'), k('V.NOD'), k('PCS')) RETURNING id INTO l;
  UPDATE inventory.count_session SET status = 'counting', started_at = now() WHERE id = s;
  PERFORM c_err(format($q$INSERT INTO inventory.count_entry (tenant_id, line_id, round_no, qty, qty_base, counted_by) VALUES (k('A'), %L, 2, 1, 1, k('U2'))$q$, l),
                'HK_INV_COUNT_ROUND', 'T23 single-round count has no round 2');
  UPDATE inventory.count_session SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'تکراری' WHERE id = s;
END $$;

-- ---------- T10b (RV-X2-05): برگشت سریال گارانتی و خریدار را پاک می‌کند؛ ابطال برگشت آن‌ها را بازمی‌گرداند ----------
DO $$
DECLARE i uuid; r uuid;
BEGIN
  PERFORM c_ctx('A');
  i := c_mv('CA','W1','TV','sale_issue',-1,'2026-06-01', jsonb_build_object('party', k('C1')));
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), i, '30a00000-0000-7000-8000-0000000e0002');
  r := c_mv('CA','W1','TV','sale_return',1,'2026-06-05', jsonb_build_object('rule','source','src', i, 'party', k('C1')));
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), r, '30a00000-0000-7000-8000-0000000e0002');
  PERFORM c_ok((SELECT status = 'in_stock' AND warranty_start IS NULL AND warranty_end IS NULL AND sold_to_party_id IS NULL
                  FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0002'), 'T10b returned serial has no warranty or buyer');
  i := c_mv('CA','W1','TV','sale_return',-1,'2026-06-05', jsonb_build_object('rev', r));
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), i, '30a00000-0000-7000-8000-0000000e0002');
  PERFORM c_ok((SELECT status = 'out' AND warranty_start = DATE '2026-06-01' AND warranty_end = DATE '2026-06-01' + 365 AND sold_to_party_id = k('C1')
                  FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0002'), 'T10b cancelling the return restores the sale''s warranty and buyer');
  PERFORM c_err($q$INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), uuidv7(), '30a00000-0000-7000-8000-0000000e0003')$q$,
                'HK_INV_MOVE_NOT_FOUND', 'T10b serial move needs its stock move');
END $$;

-- ---------- T24 (RV-COM-01): ارزیابی مستقل از ترتیب درج؛ وضعیت مؤثر حرکت ----------
-- (الف) سناریوی بازبین: A به ترتیب تاریخ، B با فروش آفلاینِ پیش از رسید و سپس بازارزیابی
DO $$
DECLARE a uuid[] := '{}'; b uuid[] := '{}'; run uuid; p record; pa inventory.cost_pool; pb inventory.cost_pool; v uuid;
BEGIN
  PERFORM c_ctx('A');
  a := a || c_mv('CA','W1','DA','receipt',1,'2026-07-01','{"value":1000}');
  a := a || c_mv('CA','W1','DA','sale_issue',-1,'2026-07-02');
  a := a || c_mv('CA','W1','DA','receipt',1,'2026-07-03','{"value":3000}');
  a := a || c_mv('CA','W1','DA','sale_issue',-1,'2026-07-04');
  a := a || c_mv('CA','W1','DA','sale_return',1,'2026-07-05', jsonb_build_object('rule','source','src', a[2]));
  a := a || c_mv('CA','W1','DA','sale_issue',-1,'2026-07-06');
  a := a || c_mv('CA','W1','DA','sale_issue',-1,'2026-07-07');
  v := c_mv('CA','W1','DB','sale_issue',-1,'2026-07-02');                       -- S1 پیش از R1 (همگام‌سازی آفلاین)
  b := ARRAY[c_mv('CA','W1','DB','receipt',1,'2026-07-01','{"value":1000}'), v];
  b := b || c_mv('CA','W1','DB','receipt',1,'2026-07-03','{"value":3000}');
  b := b || c_mv('CA','W1','DB','sale_issue',-1,'2026-07-04');
  b := b || c_mv('CA','W1','DB','sale_return',1,'2026-07-05', jsonb_build_object('rule','source','src', b[2]));
  b := b || c_mv('CA','W1','DB','sale_issue',-1,'2026-07-06');
  b := b || c_mv('CA','W1','DB','sale_issue',-1,'2026-07-07');
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CA'), 'backdated', '2026-07-01') RETURNING id INTO run;
  PERFORM inventory.repost_pool((c_pool(b[1])).id, run, '2026-07-01');
  pa := c_pool(a[1]); pb := c_pool(b[1]);
  PERFORM c_ok(c_mval(a[7]) = -1000 AND c_mval(b[7]) = -1000, format('T24 S4 is valued the same whatever the insert order (A %s, B %s)', c_mval(a[7]), c_mval(b[7])));
  PERFORM c_ok((SELECT cost_status FROM inventory.v_move_value WHERE move_id = b[2]) = 'known'
               AND (SELECT cost_status FROM inventory.v_move_value WHERE move_id = b[5]) = 'known',
               'T24 a resolved move (and the return sourced from it) is known after repost, not stuck at its first «unknown» layer');
  PERFORM c_ok(pa.value = pb.value AND pa.qty = pb.qty AND pa.last_unit_cost = pb.last_unit_cost,
               format('T24 pools equal (A %s/%s luc %s, B %s/%s luc %s)', pa.qty, pa.value, pa.last_unit_cost, pb.qty, pb.value, pb.last_unit_cost));
  PERFORM c_ok(inventory.verify_pool_replay(pa.id) = 0 AND inventory.verify_pool_replay(pb.id) = 0, 'T24 replay agrees for both pools');
END $$;

-- (ب) تفاضلی تصادفی قطعی: همان مجموعه حرکت (رسید، فروش، برگشت از فروش، انتقال) یک بار به ترتیب تاریخ و یک بار با ترتیب درج
-- تصادفیِ سازگار با وابستگی + بازارزیابی؛ ارزش و وضعیت هر حرکت و استخرها باید برابر باشند (میانگین و FIFO).
DO $$
DECLARE meth text; seed int; co uuid; whs uuid[]; ia uuid; ib uuid; va uuid; vb uuid; n int := 14; i int; r float8; q numeric;
        w uuid; w2 uuid; rem numeric; st record; run uuid; p record; loops int; v_bad int; d0 date := DATE '2026-08-01'; m uuid; v_msg text;
BEGIN
  PERFORM c_ctx('A');
  CREATE TEMP TABLE IF NOT EXISTS c24 (idx int, kind text, qty numeric, val numeric, wh uuid, dep int, a_id uuid, b_id uuid) ON COMMIT DROP;
  FOREACH meth IN ARRAY ARRAY['ma','fifo'] LOOP
    FOR seed IN 1..8 LOOP
      DELETE FROM c24;
      PERFORM setseed(seed / 100.0 + CASE meth WHEN 'ma' THEN 0 ELSE 0.5 END);
      co := CASE meth WHEN 'ma' THEN k('CA') ELSE k('CF') END;
      whs := CASE meth WHEN 'ma' THEN ARRAY[k('W1'), k('W9')] ELSE ARRAY[k('F1'), k('F2')] END;
      ia := uuidv7(); ib := uuidv7(); va := uuidv7(); vb := uuidv7();
      INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id) VALUES
        (k('A'), ia, 'D' || meth || seed || 'A', 'تفاضلی', 'stock', k('PCS')), (k('A'), ib, 'D' || meth || seed || 'B', 'تفاضلی', 'stock', k('PCS'));
      INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES (k('A'), ia, k('PCS'), 1, true), (k('A'), ib, k('PCS'), 1, true);
      INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES (k('A'), va, ia, 'D' || meth || seed || 'A', true), (k('A'), vb, ib, 'D' || meth || seed || 'B', true);
      i := 0;
      WHILE i < n LOOP
        r := random(); w := whs[1 + floor(random() * 2)::int];
        IF r < 0.35 OR i = 0 THEN
          q := 1 + floor(random() * 4);
          INSERT INTO c24 VALUES (i, 'receipt', q, q * (100 + floor(random() * 4900)), w, NULL);
        ELSIF r < 0.68 THEN
          INSERT INTO c24 VALUES (i, 'sale_issue', 1 + floor(random() * 3), NULL, w, NULL);
        ELSIF r < 0.84 THEN
          SELECT x.idx, x.wh, x.qty - coalesce((SELECT sum(y.qty) FROM c24 y WHERE y.dep = x.idx AND y.kind = 'sale_return'), 0) AS rem INTO st
            FROM c24 x WHERE x.kind = 'sale_issue'
             AND x.qty > coalesce((SELECT sum(y.qty) FROM c24 y WHERE y.dep = x.idx AND y.kind = 'sale_return'), 0)
           ORDER BY random() LIMIT 1;
          IF FOUND THEN
            INSERT INTO c24 VALUES (i, 'sale_return', 1 + floor(random() * st.rem), NULL, st.wh, st.idx);
          ELSE
            INSERT INTO c24 VALUES (i, 'receipt', 1, 100 + floor(random() * 4900), w, NULL);
          END IF;
        ELSIF i + 1 < n THEN
          w2 := CASE WHEN w = whs[1] THEN whs[2] ELSE whs[1] END; q := 1 + floor(random() * 2);
          INSERT INTO c24 VALUES (i, 'transfer_out', q, NULL, w, NULL), (i + 1, 'transfer_in', q, NULL, w2, i);
          i := i + 1;
        ELSE
          INSERT INTO c24 VALUES (i, 'sale_issue', 1, NULL, w, NULL);
        END IF;
        i := i + 1;
      END LOOP;
      -- A: به ترتیب تاریخ
      FOR st IN SELECT * FROM c24 ORDER BY idx LOOP
        m := c_move(jsonb_build_object('company', co, 'wh', st.wh, 'item', ia, 'variant', va, 'kind', st.kind, 'date', d0 + st.idx,
                                       'qty', CASE WHEN st.kind IN ('sale_issue','transfer_out') THEN -st.qty ELSE st.qty END)
                    || CASE st.kind WHEN 'receipt' THEN jsonb_build_object('value', st.val)
                                    WHEN 'sale_return' THEN jsonb_build_object('rule', 'source', 'src', (SELECT a_id FROM c24 x WHERE x.idx = st.dep))
                                    WHEN 'transfer_in' THEN jsonb_build_object('rule', 'source', 'src', (SELECT a_id FROM c24 x WHERE x.idx = st.dep))
                                    ELSE '{}'::jsonb END);
        UPDATE c24 SET a_id = m WHERE idx = st.idx;
      END LOOP;
      -- B: ترتیب تصادفی سازگار با وابستگی، سپس بازارزیابی همهٔ استخرهای کثیف تا پایدار شدن (مثل job)
      LOOP
        SELECT * INTO st FROM c24 x WHERE x.b_id IS NULL AND (x.dep IS NULL OR (SELECT y.b_id FROM c24 y WHERE y.idx = x.dep) IS NOT NULL)
         ORDER BY random() LIMIT 1;
        EXIT WHEN NOT FOUND;
        m := c_move(jsonb_build_object('company', co, 'wh', st.wh, 'item', ib, 'variant', vb, 'kind', st.kind, 'date', d0 + st.idx,
                                       'qty', CASE WHEN st.kind IN ('sale_issue','transfer_out') THEN -st.qty ELSE st.qty END)
                    || CASE st.kind WHEN 'receipt' THEN jsonb_build_object('value', st.val)
                                    WHEN 'sale_return' THEN jsonb_build_object('rule', 'source', 'src', (SELECT b_id FROM c24 x WHERE x.idx = st.dep))
                                    WHEN 'transfer_in' THEN jsonb_build_object('rule', 'source', 'src', (SELECT b_id FROM c24 x WHERE x.idx = st.dep))
                                    ELSE '{}'::jsonb END);
        UPDATE c24 SET b_id = m WHERE idx = st.idx;
      END LOOP;
      INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), co, 'backdated', d0) RETURNING id INTO run;
      loops := 0;
      LOOP
        loops := loops + 1;
        EXIT WHEN loops > 10 OR NOT EXISTS (SELECT 1 FROM inventory.cost_pool c WHERE c.item_id = ib AND c.dirty_from_date IS NOT NULL);
        FOR p IN SELECT c.id FROM inventory.cost_pool c WHERE c.item_id = ib AND c.dirty_from_date IS NOT NULL ORDER BY c.dirty_from_date, c.dirty_from_seq LOOP
          PERFORM inventory.repost_pool(p.id, run, d0);
        END LOOP;
      END LOOP;
      SELECT count(*) INTO v_bad FROM c24 x
        JOIN inventory.v_move_value ma ON ma.move_id = x.a_id JOIN inventory.v_move_value mb ON mb.move_id = x.b_id
       WHERE ma.total_value <> mb.total_value OR ma.cost_status <> mb.cost_status;
      PERFORM c_ok(v_bad = 0, format('T24 %s seed %s: %s moves valued differently after out-of-order insert + repost', meth, seed, v_bad));
      SELECT count(*), string_agg(format('A %s/%s/%s/%s luc %s B %s/%s/%s/%s luc %s', pa.qty, pa.value, pa.deficit_qty, pa.deficit_value, pa.last_unit_cost,
                                         pb.qty, pb.value, pb.deficit_qty, pb.deficit_value, pb.last_unit_cost), '; ')
        INTO v_bad, v_msg FROM inventory.cost_pool pa JOIN inventory.cost_pool pb
          ON pb.item_id = ib AND pb.warehouse_id IS NOT DISTINCT FROM pa.warehouse_id
       WHERE pa.item_id = ia AND ((pa.qty, pa.value, pa.deficit_qty, pa.deficit_value) IS DISTINCT FROM (pb.qty, pb.value, pb.deficit_qty, pb.deficit_value)
          OR pa.last_unit_cost IS DISTINCT FROM pb.last_unit_cost);
      PERFORM c_ok(v_bad = 0, format('T24 %s seed %s: pool states differ: %s', meth, seed, v_msg));
      SELECT count(*) INTO v_bad FROM inventory.cost_pool c WHERE c.item_id IN (ia, ib) AND inventory.verify_pool_replay(c.id) <> 0;
      PERFORM c_ok(v_bad = 0, format('T24 %s seed %s: replay disagrees', meth, seed));
    END LOOP;
  END LOOP;
END $$;

-- ---------- T25 (RV-COM-05): مصرف تجمعی مبدأ بها؛ مبدأ برگشت‌خورده ----------
DO $$
DECLARE o uuid; i1 uuid; s uuid; r1 uuid; r2 uuid; x uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_mv('CF','F1','NOD','receipt',20,'2026-07-01','{"value":20000}');
  o := c_mv('CF','F1','NOD','transfer_out',-10,'2026-07-02');
  i1 := c_mv('CF','F2','NOD','transfer_in',10,'2026-07-02', jsonb_build_object('rule','source','src', o));
  PERFORM c_err(format($q$SELECT c_mv('CF','F2','NOD','transfer_in',10,'2026-07-02', jsonb_build_object('rule','source','src', %L::uuid))$q$, o),
                'HK_INV_COST_SOURCE_EXHAUSTED', 'T25 one transfer_out cannot be received twice (no stock from thin air)');
  s := c_mv('CF','F1','NOD','sale_issue',-2,'2026-07-03');
  r1 := c_mv('CF','F1','NOD','sale_return',1,'2026-07-04', jsonb_build_object('rule','source','src', s));
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','NOD','sale_return',2,'2026-07-04', jsonb_build_object('rule','source','src', %L::uuid))$q$, s),
                'HK_INV_COST_SOURCE_EXHAUSTED', 'T25 returns cannot exceed the sale cumulatively (3 of 2)');
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','NOD','sale_issue',2,'2026-07-03', jsonb_build_object('rev', %L::uuid))$q$, s),
                'HK_INV_REVERSAL_HAS_DEPENDENTS', 'T25 a sale with a live return cannot be reversed');
  PERFORM c_mv('CF','F1','NOD','sale_return',-1,'2026-07-04', jsonb_build_object('rev', r1));
  r2 := c_mv('CF','F1','NOD','sale_return',2,'2026-07-05', jsonb_build_object('rule','source','src', s));
  PERFORM c_ok(c_mval(r2) = -c_mval(s), 'T25 reversing a return frees its share of the source');
  PERFORM c_mv('CF','F1','NOD','sale_return',-2,'2026-07-05', jsonb_build_object('rev', r2));
  x := c_mv('CF','F1','NOD','sale_issue',2,'2026-07-03', jsonb_build_object('rev', s));
  PERFORM c_err(format($q$SELECT c_mv('CF','F1','NOD','sale_return',1,'2026-07-06', jsonb_build_object('rule','source','src', %L::uuid))$q$, s),
                'HK_INV_COST_SOURCE', 'T25 a reversed (cancelled) move is no cost source');
END $$;

-- ---------- T26 (RV-COM-11): افتتاحیهٔ ابطال‌شده دوباره قابل ورود است؛ دو افتتاحیهٔ زنده نه ----------
DO $$
DECLARE o uuid; o2 uuid;
BEGIN
  PERFORM c_ctx('A');
  o := c_mv('CA','W9','LK','opening',7,'2026-03-21','{"value":700}');
  PERFORM c_err($q$SELECT c_mv('CA','W9','LK','opening',5,'2026-03-21','{"value":500}')$q$, 'HK_INV_OPENING_DUPLICATE', 'T26 one live opening per key');
  PERFORM c_mv('CA','W9','LK','opening',-7,'2026-03-21', jsonb_build_object('rev', o));
  o2 := c_mv('CA','W9','LK','opening',5,'2026-03-21','{"value":500}');
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W9') AND variant_id = k('V.LK')) = 5,
               'T26 corrected opening after cancelling the wrong one (migration rollback + re-run)');
  PERFORM c_err($q$SELECT c_mv('CA','W9','LK','receipt',1,'2026-03-20','{"value":1}')$q$, 'HK_INV_POLICY_MISSING', 'T26 no move before the first policy');
END $$;

-- ---------- T27 (RV-COM-17): حساب GL موجودی روی هر حرکت دائمی؛ هیچ‌کدام در ادواری ----------
DO $$
DECLARE m uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-07-10','{"value":1,"no_acct":true}')$q$,
                'HK_INV_ASSET_ACCOUNT_REQUIRED', 'T27 a perpetual move carries its resolved inventory account');
  PERFORM c_err($q$SELECT c_mv('CP','P1','X','receipt',1,'2026-07-10', jsonb_build_object('value', 1, 'acct', (SELECT id FROM ledger.account WHERE company_id = k('CP') AND code = '1401')))$q$,
                'HK_INV_PERIODIC_NO_GL', 'T27 a periodic move has no GL account');
  PERFORM c_err($q$SELECT c_mv('CP','P1','X','receipt',1,'2026-07-10','{"value":1,"contra":"purchase.grni"}')$q$,
                'HK_INV_PERIODIC_NO_GL', 'T27 a periodic move has no contra key');
  m := c_mv('CP','P1','X','receipt',1,'2026-07-10','{"value":100}');
  PERFORM c_ok((SELECT asset_account_id IS NULL AND contra_posting_key IS NULL FROM inventory.stock_move WHERE id = m), 'T27 periodic move accepted without GL fields');
  m := c_mv('CA','W1','X','sale_issue',-1,'2026-07-10');
  PERFORM c_ok((SELECT contra_posting_key FROM inventory.stock_move WHERE id = m) = 'inventory.cogs', 'T27 contra key defaults by move kind');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.stock_move s JOIN inventory.company_policy p ON p.company_id = s.company_id
                            WHERE p.inventory_mode = 'perpetual' AND s.move_date >= p.effective_from AND s.asset_account_id IS NULL
                              AND NOT EXISTS (SELECT 1 FROM inventory.company_policy p2 WHERE p2.company_id = s.company_id
                                                AND p2.effective_from > p.effective_from AND p2.effective_from <= s.move_date)),
               'T27 no perpetual move is invisible to the inventory subledger');
END $$;

-- ---------- T28 (RV-COM-20): فروش آفلاین فقط از دستگاه ثبت‌شده و برای سند فروش ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CA','W2','NOD','sale_issue',-50,'2026-07-11','{"origin":"offline_device","module":"inventory","doc_type":"inventory.test"}')$q$,
                'stock_move_offline_device', 'T28 offline exemption only for sales/POS documents');
  PERFORM c_err($q$SELECT c_mv('CA','W2','NOD','sale_issue',-50,'2026-07-11', jsonb_build_object('origin','offline_device','device',k('DEV2')))$q$,
                'HK_INV_OFFLINE_DEVICE', 'T28 offline exemption only for an enrolled device');
  PERFORM c_err($q$SELECT c_move(jsonb_build_object('company',k('CA'),'wh',k('W2'),'item',k('I.NOD'),'variant',k('V.NOD'),'kind','sale_issue','qty',-50,
                    'date','2026-07-11','module','sales'))$q$,
                'HK_INV_NEGATIVE_STOCK', 'T28 an online sale cannot bypass the block policy');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_move WHERE origin = 'offline_device' AND device_id = k('DEV1') AND source_module = 'sales'),
               'T28 the accepted offline sale names its device');
END $$;

-- ---------- T29 (RV-MD-01): نخستین حرکت یا فروش کالا را قفل می‌کند (واحد پایه، نوع، ردیابی) ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT usage_locked_at IS NOT NULL FROM catalog.item WHERE id = k('I.LK')), 'T29 first stock move locks the item');
  PERFORM c_err($q$UPDATE catalog.item SET item_type = 'service' WHERE id = k('I.LK')$q$, 'HK_CATALOG_ITEM_LOCKED', 'T29 a stocked item cannot become a service');
  PERFORM c_err($q$UPDATE catalog.item SET track_batch = true WHERE id = k('I.LK')$q$, 'HK_CATALOG_ITEM_LOCKED', 'T29 tracking is frozen after the first move');
  PERFORM c_err($q$UPDATE catalog.item_uom SET factor = 2 WHERE item_id = k('I.LK')$q$, 'HK_CATALOG_ITEM_LOCKED', 'T29 unit factors are frozen after the first move');
END $$;

-- ---------- T30 (INV-SAL-01..03): قاعدهٔ قیمت و تخفیف ----------
DO $$
DECLARE r uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.pricing_rule (tenant_id, id, code, name, kind, discount_percent, valid_from, category_id)
  VALUES (k('A'), r, 'SPRING', 'حراج بهار', 'line_discount', 10, '2026-04-01', NULL);
  UPDATE sales.pricing_rule SET status = 'active' WHERE id = r;
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_percent, discount_amount, currency, valid_from)
                  VALUES (k('A'), 'BAD1', 'بد', 'line_discount', 10, 1000, 'IRR', '2026-04-01')$q$, 'pricing_rule_kind_shape', 'T30 one discount value per line rule');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_percent, valid_from, item_id)
                  VALUES (k('A'), 'BAD2', 'بد', 'invoice_discount', 5, '2026-04-01', k('I.X'))$q$, 'pricing_rule_kind_shape', 'T30 invoice rule has no item scope');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_amount, valid_from)
                  VALUES (k('A'), 'BAD3', 'بد', 'line_discount', 1000, '2026-04-01')$q$, 'pricing_rule_currency', 'T30 amount needs currency');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, buy_qty, free_qty, valid_from)
                  VALUES (k('A'), 'BAD4', 'بد', 'free_item', 2, 1, '2026-04-01')$q$, 'pricing_rule_kind_shape', 'T30 free item needs its SKU and unit');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, version, name, kind, discount_percent, valid_from, status)
                  VALUES (k('A'), 'SPRING', 2, 'حراج بهار ۲', 'line_discount', 15, '2026-05-01', 'active')$q$, '23P01', 'T30 one active version per code and date');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_percent, valid_from, weekdays) VALUES (k('A'), 'BAD5', 'بد', 'line_discount', 5, '2026-04-01', '{7}')$q$,
                '23514', 'T30 weekdays are 0..6 (Saturday = 0)');
  PERFORM c_err(format($q$INSERT INTO sales.pricing_rule_tier (tenant_id, rule_id, min_qty, discount_percent) VALUES (k('A'), %L, 10, 5)$q$, r),
                'HK_SALES_RULE_USED', 'T30 tiers only on draft rules');
  UPDATE sales.pricing_rule SET first_used_at = now() WHERE id = r;
  PERFORM c_err(format($q$UPDATE sales.pricing_rule SET discount_percent = 20 WHERE id = %L$q$, r), 'HK_SALES_RULE_USED', 'T30 used rule content immutable');
  PERFORM c_err(format($q$UPDATE sales.pricing_rule SET first_used_at = now() + interval '1 day' WHERE id = %L$q$, r), 'HK_SALES_RULE_USED', 'T30 first_used_at write-once');
  PERFORM c_err(format($q$DELETE FROM sales.pricing_rule WHERE id = %L$q$, r), 'HK_SALES_RULE_USED', 'T30 used rule cannot be deleted');
  UPDATE sales.pricing_rule SET valid_to = '2026-06-30' WHERE id = r;
  PERFORM c_err(format($q$UPDATE sales.pricing_rule SET valid_to = '2026-07-30' WHERE id = %L$q$, r), 'HK_SALES_RULE_USED', 'T30 validity can only shorten');
  UPDATE sales.pricing_rule SET status = 'retired' WHERE id = r;
  PERFORM c_err(format($q$UPDATE sales.pricing_rule SET name = 'تغییر' WHERE id = %L$q$, r), 'HK_SALES_RULE_USED', 'T30 retired rules are immutable');
  -- بازماندهٔ جهش mutation:commerce: قاعدهٔ بازنشستهٔ هرگز‌استفاده‌نشده هم ثابت است
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, id, code, name, kind, discount_percent, valid_from)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f3001', 'UNUSED', 'بی‌استفاده', 'line_discount', 5, '2026-04-01');
                  UPDATE sales.pricing_rule SET status = 'retired' WHERE id = '30a00000-0000-7000-8000-0000000f3001';
                  UPDATE sales.pricing_rule SET discount_percent = 50 WHERE id = '30a00000-0000-7000-8000-0000000f3001'$q$,
                'HK_SALES_RULE_USED', 'T30 a retired rule is immutable even if it was never used');
  -- قاعدهٔ بستهٔ صنفی در هر شرکت جدا نصب می‌شود (RV-COM-21)
  INSERT INTO sales.pricing_rule (tenant_id, company_id, code, name, kind, discount_percent, valid_from, status, source_pack, source_pack_version)
  VALUES (k('A'), k('CA'), 'HAPPY_HOUR', 'ساعت خوش', 'line_discount', 10, '2026-04-01', 'active', 'cafe', '1.0.0'),
         (k('A'), k('CF'), 'HAPPY_HOUR', 'ساعت خوش', 'line_discount', 10, '2026-04-01', 'active', 'cafe', '1.0.0');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, company_id, code, name, kind, discount_percent, valid_from)
                  VALUES (k('A'), k('CA'), 'HAPPY_HOUR', 'تکراری', 'line_discount', 5, '2026-04-01')$q$, '23505', 'T30 code+version unique per company');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, company_id, code, version, name, kind, discount_percent, valid_from, status)
                  VALUES (k('A'), k('CA'), 'HAPPY_HOUR', 2, 'نسخهٔ ۲', 'line_discount', 5, '2026-05-01', 'active')$q$, '23P01', 'T30 one active version per company and code');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_percent, valid_from, first_used_at)
                  VALUES (k('A'), 'USEDNEW', 'بد', 'line_discount', 5, '2026-04-01', now())$q$, 'HK_SALES_RULE_USED', 'T30 first_used_at is set by posting only');
  INSERT INTO sales.pricing_rule (tenant_id, id, code, version, name, kind, valid_from) VALUES (k('A'), uuidv7(), 'TIER', 1, 'پلکانی', 'tiered', '2026-04-01');
  INSERT INTO sales.pricing_rule_tier (tenant_id, rule_id, min_qty, discount_percent)
  SELECT k('A'), id, 10, 5 FROM sales.pricing_rule WHERE code = 'TIER';
  PERFORM c_err($q$INSERT INTO sales.pricing_rule_tier (tenant_id, rule_id, min_qty, discount_percent, discount_amount)
                  SELECT k('A'), id, 20, 5, 100 FROM sales.pricing_rule WHERE code = 'TIER'$q$, '23514', 'T30 one benefit per tier');
END $$;

-- ---------- T31 (INV-SAL-04/05): پیش‌فاکتور و سفارش ----------
DO $$
DECLARE q uuid := uuidv7(); o uuid := uuidv7(); ol uuid; n uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales."order" (tenant_id, id, company_id, branch_id, kind, doc_date, valid_until, customer_party_id, currency)
  VALUES (k('A'), q, k('CA'), k('BA'), 'quotation', '2026-05-01', '2026-05-15', k('C2'), 'IRR');
  INSERT INTO sales.order_line (tenant_id, order_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, net_amount)
  VALUES (k('A'), q, 1, k('I.X'), k('V.X'), k('PCS'), 2, 2, 150000, 300000);
  n := c_num(k('CA'), 'sales.quotation', q);
  UPDATE sales."order" SET status = 'open', number_issued_id = n, doc_no = c_no(n) WHERE id = q;
  PERFORM c_err(format($q$UPDATE sales."order" SET status = 'confirmed', confirmed_at = now() WHERE id = %L$q$, q), 'HK_COMMERCE_DOC_TRANSITION', 'T31 quotation is never confirmed');
  PERFORM c_err(format($q$UPDATE sales."order" SET customer_party_id = k('C1') WHERE id = %L$q$, q), 'HK_COMMERCE_DOC_IMMUTABLE', 'T31 sent quotation immutable');
  UPDATE sales."order" SET notes = 'پیگیری تلفنی' WHERE id = q;
  INSERT INTO sales."order" (tenant_id, id, company_id, branch_id, kind, doc_date, customer_party_id, currency, quotation_id)
  VALUES (k('A'), o, k('CA'), k('BA'), 'order', '2026-05-02', k('C2'), 'IRR', q);
  INSERT INTO sales.order_line (tenant_id, id, order_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, net_amount)
  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f0101', o, 1, k('I.X'), k('V.X'), k('PCS'), 2, 2, 150000, 300000);
  n := c_num(k('CA'), 'sales.order', o);
  UPDATE sales."order" SET status = 'confirmed', confirmed_at = now(), number_issued_id = n, doc_no = c_no(n) WHERE id = o;
  UPDATE sales."order" SET status = 'won' WHERE id = q;
  PERFORM c_err(format($q$INSERT INTO sales.order_line (tenant_id, order_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, net_amount)
                         VALUES (k('A'), %L, 2, k('I.X'), k('V.X'), k('PCS'), 1, 1, 1, 1)$q$, o), 'HK_COMMERCE_DOC_IMMUTABLE', 'T31 confirmed order lines immutable');
  PERFORM c_err($q$INSERT INTO sales."order" (tenant_id, company_id, branch_id, kind, doc_date, customer_party_id, currency, status)
                  VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-02', k('C2'), 'IRR', 'confirmed')$q$, 'HK_COMMERCE_DOC_TRANSITION', 'T31 orders start as draft');
  PERFORM c_err($q$INSERT INTO sales."order" (tenant_id, company_id, branch_id, kind, doc_date, valid_until, customer_party_id, currency)
                  VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-02', '2026-05-20', k('C2'), 'IRR')$q$, 'order_valid_until', 'T31 validity only on quotations');
END $$;

-- ---------- T32 (INV-SAL-06..09): حساب سطر فاکتور (قواعد مؤدیان: قطع، نه گرد) ----------
DO $$
DECLARE i uuid;
BEGIN
  PERFORM c_ctx('A');
  i := c_inv('{"moadian":false}');
  -- نمونهٔ RC_TICS: am=2، fee=10000، dis=500، vra=9 ⇒ vam=1755، tsstam=21255
  PERFORM c_line(i, 1, 'SRV', 2, 10000, '{"ld":500,"vat":9}');
  PERFORM c_ok((SELECT vat_amount = 1755 AND line_total = 21255 FROM sales.invoice_line WHERE invoice_id = i AND line_no = 1), 'T32 RC_TICS golden vector');
  -- قطع: adis = 99999، vra = 10 ⇒ vam = 9999 (نه 10000)
  PERFORM c_line(i, 2, 'SRV', 1, 99999, '{"vat":10}');
  PERFORM c_ok((SELECT vat_amount FROM sales.invoice_line WHERE invoice_id = i AND line_no = 2) = 9999, 'T32 VAT is truncated');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 1, 99999, '{"vat":10,"vam":10000}')$q$, i), 'invoice_line_vat', 'T32 rounded VAT rejected');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 3, 5, '{"gross":16}')$q$, i), 'invoice_line_gross', 'T32 prdis = trunc(am × fee)');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 3, 0.5, '{"gross":1}')$q$, i), 'HK_SALES_UNIT_PRICE_MINOR', 'T32 rial fee is an integer (RV-COM-16)');
  PERFORM c_err($q$SELECT c_inv('{"currency":"IRR","minor":2}')$q$, 'HK_COMMERCE_CURRENCY_MINOR', 'T32 currency_minor snapshot = ref.currency minor unit');
  PERFORM c_err($q$SELECT c_inv('{"currency":"USD","minor":2}')$q$, 'HK_SALES_MOADIAN_CURRENCY', 'T32 v1 Moadian invoices are in rials');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 1, 100, '{"minor":2}')$q$, i), 'HK_SALES_LINE_MINOR', 'T32 line minor = invoice minor');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'NOD', 1, 100, '{"ld":10}')$q$, i), 'HK_SALES_DISCOUNT_NOT_ALLOWED', 'T32 item without discounts');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'NOD', 1, 100, '{"price_source":"manual"}')$q$, i), 'HK_SALES_PRICE_OVERRIDE_NOT_ALLOWED', 'T32 item without manual price');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 1, 100, jsonb_build_object('orig', (SELECT id FROM sales.invoice_line WHERE invoice_id = %L AND line_no = 1)))$q$, i, i),
                'HK_SALES_ORIGINAL_LINE_REQUIRED', 'T32 plain invoice has no original line');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'X', 1, 100, '{"line_kind":"service_charge"}')$q$, i), 'HK_SALES_SERVICE_CHARGE_LINE', 'T32 service charge is a non-stock line');
  PERFORM c_err(format($q$SELECT c_line(%L, 3, 'SRV', 1, 1000, '{"otr":5}')$q$, i), 'invoice_line_other_tax', 'T32 other tax needs its code');
  PERFORM c_line(i, 3, 'SRV', 1, 1000, '{"otr":5,"otc":"DUTY"}');
  PERFORM c_err(format($q$SELECT c_line(%L, 4, 'SRV', 1, 100, '{"ld":200}')$q$, i), '23514', 'T32 discount cannot exceed the line');
  DELETE FROM sales.invoice WHERE id = i;
END $$;

-- ---------- T33 (INV-SAL-10..17): ثبت فاکتور و راستی‌آزمایی‌های deferred ----------
DO $$
DECLARE i uuid := '30a00000-0000-7000-8000-0000000f0201'; v uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_inv(jsonb_build_object('id', i, 'order', (SELECT order_id FROM sales.order_line WHERE id = '30a00000-0000-7000-8000-0000000f0101')));
  PERFORM c_line(i, 1, 'X', 2, 150000, jsonb_build_object('ld', 10000, 'ia', 3000, 'id', '30a00000-0000-7000-8000-0000000f0211',
                                                            'order_line', '30a00000-0000-7000-8000-0000000f0101'));
  PERFORM c_line(i, 2, 'SRV', 1, 50000, jsonb_build_object('ia', 2000, 'id', '30a00000-0000-7000-8000-0000000f0212'));
  INSERT INTO sales.invoice_salesperson (tenant_id, invoice_id, party_id, share_percent) VALUES (k('A'), i, k('AG1'), 100);
  PERFORM c_post(i);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status = 'posted' AND total_amount = (290000 - 3000) + 28700 + (50000 - 2000) + 4800 FROM sales.invoice WHERE id = i),
               'T33 posted invoice totals');
  PERFORM c_ok((SELECT count(*) FROM inventory.stock_move WHERE source_doc_id = i) = 1, 'T33 stock line issued once; service has no move');
  PERFORM c_ok((SELECT current_total FROM sales.v_invoice_current WHERE invoice_id = i) = (SELECT total_amount FROM sales.invoice WHERE id = i),
               'T33 current total of an uncorrected invoice');
  PERFORM c_ok((SELECT invoiced_base FROM sales.v_order_line_progress WHERE order_line_id = '30a00000-0000-7000-8000-0000000f0101') = 2, 'T33 order progress');
  PERFORM c_ok((SELECT cost_amount > 0 FROM sales.v_invoice_line_margin WHERE line_id = '30a00000-0000-7000-8000-0000000f0211'), 'T33 margin from stock moves');
  -- منفی‌ها (هر کدام در زیرتراکنش)
  PERFORM c_err($q$SELECT c_post(c_inv('{}'), '{"dummy_gl":true}') $q$, 'HK_SALES_EMPTY', 'T33 empty invoice');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'X', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"adjust":5,"dummy_gl":true}') FROM h, l$q$,
                'HK_SALES_TOTALS', 'T33 header totals must match lines');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'X', 1, 1000, '{"ld":10,"no_trace":true}') FROM h) SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l$q$,
                'HK_SALES_DISCOUNT_TRACE', 'T33 discount trace must explain the discount');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'X', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"skip_stock":true}') FROM h, l$q$,
                'HK_SALES_STOCK_LINK', 'T33 stock line needs its stock move');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"gl_other":true}') FROM h, l$q$,
                'HK_COMMERCE_GL_LINK', 'T33 GL journal must originate from the invoice');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T33 GL journal amounts equal the invoice (receivable, revenue, VAT; RV-IT2-09)');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"gl_off":7}') FROM h, l$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T33 a balanced journal with a wrong receivable/revenue is rejected');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'X', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"no_stock_gl":true}') FROM h, l$q$,
                'HK_COMMERCE_STOCK_GL_MISSING', 'T33 COGS/inventory lines come in the inventory journal (RV-IT2-01)');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'X', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"stock_gl_off":3}') FROM h, l$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T33 inventory journal equals the issue value');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"num_other":true,"dummy_gl":true}') FROM h, l$q$,
                'HK_COMMERCE_NUMBER_LINK', 'T33 number must be issued to this invoice');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"no_gl":true}') FROM h, l$q$,
                'invoice_gl_shape', 'T33 per-document GL is mandatory');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{"customer":"30a00000-0000-7000-8000-00000000a101","buyer_type":"natural","buyer_eco":null}') AS id),
                       l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l$q$,
                'HK_SALES_MOADIAN_BUYER', 'T33 type-1 natural buyer needs economic code or national id + postal code');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{"no_sstid":true}') FROM h) SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l$q$,
                'HK_SALES_MOADIAN_FIELDS', 'T33 every line needs sstid');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{"inty":2}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h) SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l$q$,
                'HK_SALES_MOADIAN_SETTLEMENT', 'T33 type-2 is cash only');
  PERFORM c_err($q$SELECT c_inv('{"setm":"mixed","cash":100,"id":"30a00000-0000-7000-8000-0000000f02fe"}');
                   SELECT c_line('30a00000-0000-7000-8000-0000000f02fe', 1, 'SRV', 1, 1000, '{}');
                   SELECT c_totals('30a00000-0000-7000-8000-0000000f02fe');
                   UPDATE sales.invoice SET credit_amount = credit_amount + 1 WHERE id = '30a00000-0000-7000-8000-0000000f02fe'$q$,
                'invoice_settlement_split', 'T33 mixed settlement split checked on drafts too');
  PERFORM c_err($q$WITH h AS (SELECT c_inv('{}') AS id), l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000, '{}') FROM h),
                     s AS (INSERT INTO sales.invoice_salesperson (tenant_id, invoice_id, party_id, share_percent) SELECT k('A'), h.id, k('AG1'), 60 FROM h RETURNING 1)
                   SELECT c_post(h.id, '{"dummy_gl":true}') FROM h, l, s$q$, 'HK_SALES_SHARES', 'T33 salesperson shares sum to 100');
  PERFORM c_err($q$SELECT c_inv('{"id":"30a00000-0000-7000-8000-0000000f02ff"}'); UPDATE sales.invoice SET warehouse_id = NULL WHERE id = '30a00000-0000-7000-8000-0000000f02ff'$q$,
                'invoice_stock_mode', 'T33 immediate stock needs a warehouse');
END $$;

-- ---------- T34 (INV-SAL-18): تغییرناپذیری فاکتور ثبت‌شده ----------
DO $$
DECLARE i uuid := '30a00000-0000-7000-8000-0000000f0201';
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err(format($q$UPDATE sales.invoice SET notes = 'ویرایش' WHERE id = %L$q$, i), 'HK_COMMERCE_DOC_IMMUTABLE', 'T34 posted header immutable');
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'draft' WHERE id = %L$q$, i), 'HK_COMMERCE_DOC_TRANSITION', 'T34 posted → draft');
  PERFORM c_err(format($q$DELETE FROM sales.invoice WHERE id = %L$q$, i), 'HK_COMMERCE_DOC_IMMUTABLE', 'T34 posted cannot be deleted');
  PERFORM c_err($q$UPDATE sales.invoice_line SET description = 'x' WHERE id = '30a00000-0000-7000-8000-0000000f0211'$q$, 'HK_COMMERCE_DOC_IMMUTABLE', 'T34 posted lines immutable');
  PERFORM c_err($q$DELETE FROM sales.invoice_line_discount WHERE line_id = '30a00000-0000-7000-8000-0000000f0211'$q$, 'HK_COMMERCE_DOC_IMMUTABLE', 'T34 discount trace immutable');
  PERFORM c_err(format($q$UPDATE sales.invoice_salesperson SET share_percent = 50 WHERE invoice_id = %L$q$, i), 'HK_COMMERCE_DOC_IMMUTABLE', 'T34 shares immutable');
  PERFORM c_err($q$UPDATE sales."order" SET status = 'cancelled', cancel_reason = 'انصراف' WHERE id = (SELECT order_id FROM sales.order_line WHERE id = '30a00000-0000-7000-8000-0000000f0101')$q$,
                'HK_SALES_ORDER_FULFILLED', 'T34 invoiced order cannot be cancelled');
END $$;

-- ---------- T35 (INV-SAL-19..21): برگشت از فروش ----------
DO $$
DECLARE i uuid := '30a00000-0000-7000-8000-0000000f0201'; r uuid := '30a00000-0000-7000-8000-0000000f0301'; x uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_inv(jsonb_build_object('id', r, 'kind', 'return', 'original', i, 'date', '2026-05-12'));
  PERFORM c_line(r, 1, 'X', 1, 150000, jsonb_build_object('orig', '30a00000-0000-7000-8000-0000000f0211', 'ld', 5000, 'ia', 1500));
  PERFORM c_post(r);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT returned_qty FROM sales.v_line_returnable WHERE line_id = '30a00000-0000-7000-8000-0000000f0211') = 1, 'T35 returned qty tracked');
  PERFORM c_ok((SELECT move_kind = 'sale_return' AND qty_base = 1 FROM inventory.stock_move WHERE source_doc_id = r), 'T35 return restocks at source cost');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 2, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211','ld',10000,'ia',3000)) FROM h)
                         SELECT c_post(h.id, '{"skip_stock":true}') FROM h, l$q$, i), 'HK_SALES_RETURN_QTY', 'T35 cannot return more than remaining');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 2, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211','ld',10000,'ia',3000)) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i), 'HK_INV_COST_SOURCE_EXHAUSTED', 'T35 restock cannot exceed the issue move (cumulative; RV-COM-05)');
  -- تخفیف برگشت = سهم نسبی تخفیف سطر فروش (RV-X2-03): برگشت واحد آخر بی‌تخفیف بیش از پرداختی مشتری بستانکار می‌کند
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i), 'HK_SALES_RETURN_DISCOUNT', 'T35 return carries the proportional discount of the sold line');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211','ld',5000,'ia',1000)) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i), 'HK_SALES_RETURN_DISCOUNT', 'T35 invoice-discount share of the return is proportional too');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211','ld',5000,'ia',1500)) FROM h)
                         SELECT c_post(h.id, '{"rule":"input"}') FROM h, l$q$, i), 'HK_SALES_RETURN_COST', 'T35 return restocks at the original issue cost, not a typed cost');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211','ld',5000,'ia',1500,
                                                                                          'sstid','2710000999999')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i), 'HK_SALES_RETURN_LINE', 'T35 return keeps the Moadian item id (sstid)');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 140000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211')) FROM h)
                         SELECT c_post(h.id, '{"skip_stock":true}') FROM h, l$q$, i), 'HK_SALES_RETURN_PRICE', 'T35 return keeps the unit price (Moadian ins=4)');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12','customer','30a00000-0000-7000-8000-00000000a101')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211')) FROM h)
                         SELECT c_post(h.id, '{"skip_stock":true}') FROM h, l$q$, i), 'HK_SALES_ORIGINAL_INVOICE', 'T35 return for the same customer');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-01')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211')) FROM h)
                         SELECT c_post(h.id, '{"skip_stock":true}') FROM h, l$q$, i), 'HK_SALES_ORIGINAL_INVOICE', 'T35 return cannot predate the invoice');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-12')) AS id)
                         SELECT c_line(h.id, 1, 'X', 1, 150000, '{}') FROM h$q$, i), 'HK_SALES_ORIGINAL_LINE_REQUIRED', 'T35 return line references the sold line');
  PERFORM c_err($q$SELECT c_inv('{"kind":"return"}')$q$, 'invoice_chain_shape', 'T35 return needs the original invoice');
END $$;

-- ---------- T36 (INV-SAL-22..24): صورتحساب اصلاحی (ins=2) ----------
DO $$
DECLARE i uuid := '30a00000-0000-7000-8000-0000000f0201'; c uuid := '30a00000-0000-7000-8000-0000000f0401';
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_inv(jsonb_build_object('id', c, 'kind', 'correction', 'original', i, 'supersedes', i, 'date', '2026-05-13'));
  PERFORM c_line(c, 1, 'X', 2, 150000, jsonb_build_object('orig', '30a00000-0000-7000-8000-0000000f0211', 'ld', 10000, 'ia', 3000));
  PERFORM c_line(c, 2, 'SRV', 1, 40000, jsonb_build_object('orig', '30a00000-0000-7000-8000-0000000f0212', 'ia', 2000));
  PERFORM c_post(c);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((sales.current_line('30a00000-0000-7000-8000-0000000f0212')).unit_price = 40000, 'T36 current line follows the latest correction');
  PERFORM c_ok((SELECT current_total = (SELECT total_amount FROM sales.invoice WHERE id = c) AND current_version_id = c
                  FROM sales.v_invoice_current WHERE invoice_id = i), 'T36 current version follows the latest correction');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 30000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, i), '23505', 'T36 only the latest version can be corrected');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14','buyer_eco','10100302746')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 30000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, c), 'HK_SALES_CORRECTION_SCOPE', 'T36 correction keeps the buyer identity sent to Moadian (RV-COM-14)');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 30000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212','sstid','2710000999999')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, c), 'HK_SALES_CORRECTION_LINE', 'T36 correction keeps the Moadian item id (sstid)');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0211')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, c), 'HK_SALES_CORRECTION_LINE', 'T36 stock quantity changes only by return');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14','inty',2,'setm','cash')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 30000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, c), 'HK_SALES_CORRECTION_SCOPE', 'T36 correction keeps the invoice type');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'date','2026-05-14')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 30000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212','vat',9)) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i, c), 'HK_SALES_CORRECTION_LINE', 'T36 correction keeps the VAT rate');
  PERFORM c_err(format($q$SELECT c_inv(jsonb_build_object('kind','correction','original',%L::uuid,'supersedes',%L::uuid,'stock_mode','immediate'))$q$, i, c),
                'invoice_correction_no_stock', 'T36 correction moves no stock');
  -- برگشت پس از اصلاحی: قیمت جاری
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original',%L::uuid,'date','2026-05-14','stock_mode','none')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 50000, jsonb_build_object('orig','30a00000-0000-7000-8000-0000000f0212')) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, i), 'HK_SALES_RETURN_PRICE', 'T36 return after correction uses the corrected price');
END $$;

-- ---------- T38 (INV-SAL-26..28): ابطال فاکتور ----------
DO $$
DECLARE i uuid := '30a00000-0000-7000-8000-0000000f0201'; j uuid := '30a00000-0000-7000-8000-0000000f0501'; s uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err(format($q$SELECT c_cancel(%L, '{"skip_stock":true}')$q$, i), 'HK_SALES_CANCEL_HAS_DEPENDENTS', 'T38 cancel returns/corrections first');
  PERFORM c_err(format($q$SELECT c_cancel(%L)$q$, i), 'HK_INV_REVERSAL_HAS_DEPENDENTS', 'T38 the sold move cannot be reversed under a live return');
  PERFORM c_inv(jsonb_build_object('id', j, 'setm', 'cash', 'date', '2026-05-20'));
  PERFORM c_line(j, 1, 'X', 1, 150000);
  PERFORM c_post(j);
  PERFORM c_err(format($q$SELECT c_cancel(%L, '{"skip_stock":true}')$q$, j), 'HK_SALES_CANCEL_STOCK', 'T38 every stock move is reversed');
  PERFORM c_err(format($q$SELECT c_cancel(%L, '{"no_gl":true}')$q$, j), 'invoice_cancel_gl', 'T38 cancel needs its GL journal');
  PERFORM c_err(format($q$SELECT c_cancel(%L, '{"gl_other":true}')$q$, j), 'HK_COMMERCE_GL_LINK', 'T38 cancel journal must reference the invoice');
  PERFORM c_err(format($q$SELECT c_cancel(%L, '{"no_reverse":true}')$q$, j), 'HK_COMMERCE_GL_NOT_REVERSED', 'T38 the invoice journals are reversed on cancel');
  PERFORM c_cancel(j);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = j) = 'cancelled', 'T38 cancelled with reversal');
  PERFORM c_err(format($q$UPDATE sales.invoice SET cancel_reason = 'دیگر' WHERE id = %L$q$, j), 'HK_COMMERCE_DOC_TRANSITION', 'T38 cancelled is final');
END $$;

-- ---------- T39 (INV-SAL-29): ثبت کنترل اعتبار؛ مواجهه از ChequeExposure (RV-TP-22)؛ override با درخواست تأیید همین سند (RV-CORE-26) ----------
DO $$
DECLARE d uuid := uuidv7(); d2 uuid := uuidv7(); v_req uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                                  exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', d, 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'blocked');
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'ok')$q$,
                'credit_check_result', 'T39 over-limit block cannot be ok');
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 999, 'ok')$q$,
                'credit_check_total', 'T39 exposure is the sum of its parts');
  -- RV-TP-22: چک برگشتیِ بیرون از AR همیشه در جمع؛ وصول‌نشده فقط با تنظیم شخص؛ خرج‌شدهٔ احتمالی فقط هشدار
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, exposure_bounced_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 600000, 0, 0, false, 300000, 100000, 700000, 'ok')$q$,
                'credit_check_total', 'T39 RV-TP-22 bounced cheques outside AR always count in the exposure');
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 600000, 0, 50000, false, 100000, 750000, 'ok')$q$,
                'credit_check_uncleared_policy', 'T39 RV-TP-22 uncleared cheques count only when the party setting includes them');
  INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                                  exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, exposure_bounced_cheques,
                                  endorsed_contingent, doc_amount, total_exposure, result)
  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 600000, 0, 0, false, 300000, 900000, 100000, 1000000, 'ok');
  PERFORM c_ok((SELECT total_exposure FROM sales.credit_check WHERE endorsed_contingent = 900000) = 1000000,
               'T39 RV-TP-22 an endorsed (contingent) cheque is a warning only, not part of the exposure');
  -- override: نام تأییدکننده و درخواست تأیید approved همین سند (sales.credit_override، doc_id)
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'overridden')$q$,
                'credit_check_result', 'T39 override names the approver');
  PERFORM c_err(format($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result, override_by)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', %L, 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'overridden', k('U2'))$q$, d),
                'credit_check_result', 'T39 RV-CORE-26 an override without an approval request is rejected');
  v_req := c_approval(k('CA'), 'sales.credit_override', d, false);
  PERFORM c_err(format($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result, override_by, approval_request_id)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', %L, 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'overridden', k('U2'), %L)$q$, d, v_req),
                'HK_APPROVAL_REQUIRED', 'T39 RV-CORE-26 an override waits for its approval request to be approved');
  PERFORM c_err(format($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result, override_by, approval_request_id)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', %L, 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'overridden', k('U2'), %L)$q$, d2, v_req),
                'HK_APPROVAL_NOT_FOUND|credit_check_approval_subject_fk', 'T39 RV-CORE-26 the approval request of another document cannot authorise this override');
  INSERT INTO core.approval_decision (tenant_id, request_id, step_no, decided_by, decision) VALUES (k('A'), v_req, 1, k('U2'), 'approve');
  UPDATE core.approval_request SET status = 'approved' WHERE id = v_req;
  INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                                  exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result,
                                  override_by, approval_request_id)
  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', d, 'block', 1000000, 'IRR', 900000, 0, 50000, true, 100000, 1050000, 'overridden', k('U2'), v_req);
  PERFORM c_ok((SELECT approval_subject_type FROM sales.credit_check WHERE approval_request_id = v_req) = 'sales.credit_override',
               'T39 RV-CORE-26 an approved override of the same document is recorded');
  PERFORM c_err($q$UPDATE sales.credit_check SET result = 'ok'$q$, '42501', 'T39 credit checks are append-only');
  -- C-AS-02: override در تراکنش دستیار ثبت نمی‌شود
  PERFORM set_config('app.actor_via', 'assistant_confirm', true);
  PERFORM c_err($q$INSERT INTO sales.credit_check (tenant_id, company_id, party_id, doc_type, doc_id, policy, credit_limit, currency, exposure_receivable,
                     exposure_open_orders, exposure_uncleared_cheques, includes_uncleared_cheques, doc_amount, total_exposure, result)
                  VALUES (k('A'), k('CA'), k('C2'), 'sales.invoice', uuidv7(), 'none', NULL, 'IRR', 0, 0, 0, true, 100, 100, 'ok')$q$,
                'HK_CORE_ACTOR_VIA', 'T39 C-AS-02 the assistant cannot record a credit check');
  PERFORM set_config('app.actor_via', 'direct', true);
END $$;

-- ---------- T40 (INV-SAL-30): دستهٔ GL صندوق؛ مبالغ دسته و ابطال پس از ثبت دسته (RV-COM-02، RV-COM-15) ----------
DO $$
DECLARE b uuid := uuidv7(); i uuid; jb uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.gl_batch (tenant_id, id, company_id, branch_id, batch_date, source_kind) VALUES (k('A'), b, k('CA'), k('BA'), '2026-05-22', 'pos_shift');
  i := c_inv(jsonb_build_object('gl_mode', 'batched', 'batch', b, 'setm', 'cash', 'inty', 2, 'date', '2026-05-22'));
  PERFORM c_line(i, 1, 'SRV', 1, 1000);
  PERFORM c_post(i);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$UPDATE sales.gl_batch SET status = 'cancelled' WHERE id = %L$q$, b), 'HK_SALES_BATCH_CLOSED', 'T40 batch with invoices cannot be cancelled');
  PERFORM c_err(format($q$UPDATE sales.gl_batch SET status = 'posted', posted_at = now(), gl_journal_id = c_journal(k('CA'), '2026-05-22', 'sales', 'sales.gl_batch', uuidv7()) WHERE id = %L$q$, b),
                'HK_COMMERCE_GL_LINK', 'T40 batch journal must originate from the batch');
  PERFORM c_err(format($q$UPDATE sales.gl_batch SET status = 'posted', posted_at = now(), gl_journal_id = c_journal(k('CA'), '2026-05-22', 'sales', 'sales.gl_batch', %L) WHERE id = %L$q$, b, b),
                'HK_COMMERCE_GL_AMOUNT', 'T40 batch journal = Σ member invoices per posting key');
  jb := c_jr(k('CA'), '2026-05-22', 'sales', 'sales.gl_batch', b, 'post', jsonb_build_array(
          jsonb_build_object('key','sales.receivable','dr',1100,'party',k('C2')), jsonb_build_object('key','sales.revenue','cr',1000),
          jsonb_build_object('key','tax.vat_payable','cr',100)));
  UPDATE sales.gl_batch SET status = 'posted', posted_at = now(), gl_journal_id = jb WHERE id = b;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('gl_mode','batched','batch',%L::uuid,'setm','cash','inty',2)) AS id),
                         l AS (SELECT c_line(h.id, 1, 'SRV', 1, 1000) FROM h) SELECT c_post(h.id) FROM h, l$q$, b), 'HK_SALES_BATCH_CLOSED', 'T40 no invoice joins a posted batch');
  PERFORM c_err(format($q$UPDATE sales.gl_batch SET batch_date = '2026-05-23' WHERE id = %L$q$, b), 'HK_SALES_BATCH_CLOSED', 'T40 posted batch immutable');
  -- ابطال فاکتور دستهٔ ثبت‌شده: سند برگشت خودش لازم است (درآمد، مالیات و دریافتنی در GL نمی‌مانند)
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x' WHERE id = %L$q$, i),
                'HK_SALES_BATCH_CANCEL_GL', 'T40 cancelling an invoice of a posted batch needs its own reversing journal');
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_journal(k('CA'), '2026-05-22', 'sales', 'sales.invoice', %L, 'cancel') WHERE id = %L$q$, i, i),
                'HK_COMMERCE_GL_AMOUNT', 'T40 the reversing journal negates the invoice amounts');
  UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
         cancel_journal_id = c_jr(k('CA'), '2026-05-22', 'sales', 'sales.invoice', i, 'cancel', jsonb_build_array(
           jsonb_build_object('key','sales.receivable','cr',1100,'party',k('C2')), jsonb_build_object('key','sales.revenue','dr',1000),
           jsonb_build_object('key','tax.vat_payable','dr',100)))
   WHERE id = i;
END $$;
-- فاکتور دستهٔ باز ابطال می‌شود و فقط از سند دسته بیرون می‌ماند
DO $$
DECLARE b uuid := uuidv7(); i uuid; i2 uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.gl_batch (tenant_id, id, company_id, branch_id, batch_date, source_kind) VALUES (k('A'), b, k('CA'), k('BA'), '2026-05-23', 'pos_shift');
  i := c_inv(jsonb_build_object('gl_mode', 'batched', 'batch', b, 'setm', 'cash', 'inty', 2, 'date', '2026-05-23'));
  PERFORM c_line(i, 1, 'SRV', 1, 1000);
  PERFORM c_post(i);
  i2 := c_inv(jsonb_build_object('gl_mode', 'batched', 'batch', b, 'setm', 'cash', 'inty', 2, 'date', '2026-05-23'));
  PERFORM c_line(i2, 1, 'SRV', 2, 1000);
  PERFORM c_post(i2);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_journal(k('CA'), '2026-05-23', 'sales', 'sales.invoice', %L, 'cancel') WHERE id = %L$q$, i, i),
                'HK_SALES_BATCH_CANCEL_GL', 'T40 an invoice of an open batch has no own cancel journal');
  UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x' WHERE id = i;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$UPDATE sales.gl_batch SET status = 'posted', posted_at = now(), gl_journal_id = c_jr(k('CA'), '2026-05-23', 'sales', 'sales.gl_batch', %L, 'post',
                           jsonb_build_array(jsonb_build_object('key','sales.receivable','dr',3300,'party',k('C2')), jsonb_build_object('key','sales.revenue','cr',3000),
                                             jsonb_build_object('key','tax.vat_payable','cr',300))) WHERE id = %L$q$, b, b),
                'HK_COMMERCE_GL_AMOUNT', 'T40 a cancelled member is not in the batch journal');
  UPDATE sales.gl_batch SET status = 'posted', posted_at = now(), gl_journal_id = c_jr(k('CA'), '2026-05-23', 'sales', 'sales.gl_batch', b, 'post',
           jsonb_build_array(jsonb_build_object('key','sales.receivable','dr',2200,'party',k('C2')), jsonb_build_object('key','sales.revenue','cr',2000),
                             jsonb_build_object('key','tax.vat_payable','cr',200)))
   WHERE id = b;
END $$;

-- ---------- T41 (INV-SAL-31): پورسانت ----------
DO $$
DECLARE pl uuid := uuidv7(); e uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.commission_plan (tenant_id, id, company_id, code, name, basis, valid_from) VALUES (k('A'), pl, k('CA'), 'STD', 'پایه', 'net_revenue', '2026-03-21');
  INSERT INTO sales.commission_rule (tenant_id, plan_id, rate_percent) VALUES (k('A'), pl, 2);
  INSERT INTO sales.commission_assignment (tenant_id, plan_id, party_id, valid_from) VALUES (k('A'), pl, k('AG1'), '2026-03-21');
  PERFORM c_err(format($q$INSERT INTO sales.commission_assignment (tenant_id, plan_id, party_id, valid_from) VALUES (k('A'), %L, k('AG1'), '2026-06-01')$q$, pl),
                '23P01', 'T41 one plan per agent per date');
  INSERT INTO sales.commission_entry (tenant_id, id, company_id, party_id, plan_id, invoice_id, entry_date, basis_amount, rate_percent, amount)
  VALUES (k('A'), uuidv7(), k('CA'), k('AG1'), pl, '30a00000-0000-7000-8000-0000000f0201', '2026-05-10', 335000, 2, 6700) RETURNING id INTO e;
  PERFORM c_err(format($q$INSERT INTO sales.commission_entry (tenant_id, company_id, party_id, plan_id, invoice_id, entry_date, basis_amount, amount, reversal_of_id)
                         VALUES (k('A'), k('CA'), k('AG1'), %L, '30a00000-0000-7000-8000-0000000f0201', '2026-05-12', 0, -100, %L)$q$, pl, e),
                'HK_SALES_COMMISSION_REVERSAL', 'T41 reversal mirrors the entry');
  INSERT INTO sales.commission_entry (tenant_id, company_id, party_id, plan_id, invoice_id, entry_date, basis_amount, amount, reversal_of_id)
  VALUES (k('A'), k('CA'), k('AG1'), pl, '30a00000-0000-7000-8000-0000000f0201', '2026-05-12', 0, -6700, e);
  PERFORM c_err($q$UPDATE sales.commission_entry SET amount = 1$q$, '42501', 'T41 commission entries are append-only');
END $$;

-- ---------- T42 (INV-SAL-32): حوالهٔ تحویل؛ GL موجودی، رسید مرجوعی، فاکتور از حواله (RV-COM-04/05/22) ----------
DO $$
DECLARE d uuid := uuidv7(); l uuid; n uuid; mv uuid; rd uuid := uuidv7(); rl uuid; rmv uuid; inv uuid; rd2 uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, doc_date, customer_party_id, warehouse_id) VALUES (k('A'), d, k('CA'), k('BA'), '2026-05-23', k('C2'), k('W1'));
  INSERT INTO sales.delivery_line (tenant_id, id, delivery_id, line_no, item_id, variant_id, uom_id, qty, qty_base)
  VALUES (k('A'), uuidv7(), d, 1, k('I.X'), k('V.X'), k('PCS'), 2, 2) RETURNING id INTO l;
  n := c_num(k('CA'), 'sales.delivery', d);
  PERFORM c_err(format($q$UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'D', gl_status = 'not_required' WHERE id = %L$q$, n, d),
                'HK_SALES_STOCK_LINK', 'T42 delivery lines need stock moves');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','NOD','sale_issue',-2,'2026-05-23', jsonb_build_object('module','sales','doc_type','sales.delivery','doc', %L::uuid, 'line', %L::uuid));
                         UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'D', gl_status = 'posted',
                                gl_journal_id = c_stock_jr(k('CA'), '2026-05-23', 'sales.delivery', %L, ARRAY[%L::uuid]) WHERE id = %L$q$, d, l, n, d, d, d),
                'HK_SALES_STOCK_LINK', 'T42 a move of another SKU does not deliver the line');
  mv := c_mv('CA','W1','X','sale_issue',-2,'2026-05-23', jsonb_build_object('module','sales','doc_type','sales.delivery','doc', d, 'line', l));
  PERFORM c_err(format($q$UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'D', gl_status = 'not_required' WHERE id = %L$q$, n, d),
                'HK_COMMERCE_STOCK_GL_MISSING', 'T42 a perpetual delivery posts its COGS journal (RV-COM-22)');
  PERFORM c_err(format($q$UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'D', gl_status = 'deferred' WHERE id = %L$q$, n, d),
                'HK_SALES_DELIVERY_GL', 'T42 delivery GL is posted or (zero value) not required');
  PERFORM c_err(format($q$UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'D', gl_status = 'posted',
                         gl_journal_id = c_journal(k('CA'), '2026-05-23', 'sales', 'sales.delivery', %L) WHERE id = %L$q$, n, d, d),
                'HK_COMMERCE_GL_LINK', 'T42 delivery COGS journal comes from inventory');
  UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-05-23', 'sales.delivery', d, ARRAY[d]) WHERE id = d;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT sum(debit_base - credit_base) FROM ledger.journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.delivery WHERE id = d)
                 AND posting_key = 'inventory.cogs') = -c_mval(mv), 'T42 delivery journal: Dr COGS / Cr inventory at the issue value');
  PERFORM c_err($q$INSERT INTO sales.delivery (tenant_id, company_id, branch_id, direction, doc_date, customer_party_id, warehouse_id) VALUES (k('A'), k('CA'), k('BA'), 'return', '2026-05-23', k('C2'), k('W1'))$q$,
                'delivery_return_link', 'T42 return delivery references the original');
  -- بازماندهٔ جهش mutation:commerce: رسید مرجوعی مشتری دیگر از حوالهٔ این مشتری؛ حوالهٔ بی‌سطر
  PERFORM c_err(format($q$INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, direction, original_delivery_id, doc_date, customer_party_id, warehouse_id)
                         VALUES (k('A'), '30a00000-0000-7000-8000-0000000f4201', k('CA'), k('BA'), 'return', %L, '2026-05-24', k('C1'), k('W1'));
                         INSERT INTO sales.delivery_line (tenant_id, delivery_id, line_no, original_line_id, item_id, variant_id, uom_id, qty, qty_base)
                         VALUES (k('A'), '30a00000-0000-7000-8000-0000000f4201', 1, %L, k('I.X'), k('V.X'), k('PCS'), 1, 1);
                         UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = c_num(k('CA'), 'sales.delivery', id), doc_no = 'RDX',
                                gl_status = 'not_required' WHERE id = '30a00000-0000-7000-8000-0000000f4201'$q$, d, l),
                'HK_SALES_ORIGINAL_INVOICE', 'T42 a return delivery comes back from the same customer');
  PERFORM c_err($q$INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, doc_date, customer_party_id, warehouse_id)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f4202', k('CA'), k('BA'), '2026-05-23', k('C2'), k('W1'));
                  UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = c_num(k('CA'), 'sales.delivery', id), doc_no = 'DE',
                         gl_status = 'not_required' WHERE id = '30a00000-0000-7000-8000-0000000f4202'$q$,
                'HK_SALES_STOCK_LINK', 'T42 a posted delivery has at least one line');
  PERFORM c_err(format($q$UPDATE sales.delivery_line SET qty = 1, qty_base = 1 WHERE id = %L$q$, l), 'HK_COMMERCE_DOC_IMMUTABLE', 'T42 posted delivery lines immutable');
  -- رسید مرجوعی ۲ عدد از همان حواله (به بهای خروج)، سپس برگشت بیشتر رد می‌شود (RV-COM-05)
  INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, direction, original_delivery_id, doc_date, customer_party_id, warehouse_id)
  VALUES (k('A'), rd, k('CA'), k('BA'), 'return', d, '2026-05-24', k('C2'), k('W1'));
  INSERT INTO sales.delivery_line (tenant_id, id, delivery_id, line_no, original_line_id, item_id, variant_id, uom_id, qty, qty_base)
  VALUES (k('A'), uuidv7(), rd, 1, l, k('I.X'), k('V.X'), k('PCS'), 2, 2) RETURNING id INTO rl;
  rmv := c_mv('CA','W1','X','sale_return',2,'2026-05-24', jsonb_build_object('rule','source','src', mv, 'module','sales','doc_type','sales.delivery','doc', rd, 'line', rl));
  n := c_num(k('CA'), 'sales.delivery', rd);
  UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-05-24', 'sales.delivery', rd, ARRAY[rd]) WHERE id = rd;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok(c_mval(rmv) = -c_mval(mv), 'T42 returned goods come back at the delivery issue cost');
  PERFORM c_err(format($q$INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, direction, original_delivery_id, doc_date, customer_party_id, warehouse_id)
                         VALUES (k('A'), %L, k('CA'), k('BA'), 'return', %L, '2026-05-25', k('C2'), k('W1'));
                         INSERT INTO sales.delivery_line (tenant_id, delivery_id, line_no, original_line_id, item_id, variant_id, uom_id, qty, qty_base)
                         VALUES (k('A'), %L, 1, %L, k('I.X'), k('V.X'), k('PCS'), 1, 1);
                         UPDATE sales.delivery SET status = 'posted', posted_at = now(), number_issued_id = c_num(k('CA'), 'sales.delivery', %L), doc_no = 'RD2',
                                gl_status = 'not_required' WHERE id = %L$q$, rd2, d, rd2, l, rd2, rd2),
                'HK_SALES_RETURN_QTY', 'T42 return deliveries cannot exceed the original delivery line (cumulative)');
  -- فاکتور «از حواله»: سطر انباری به سطر حوالهٔ ثبت‌شدهٔ همان مشتری؛ بدون حرکت تازه
  inv := c_inv(jsonb_build_object('stock_mode', 'via_delivery', 'date', '2026-05-24'));
  PERFORM c_line(inv, 1, 'X', 2, 150000, jsonb_build_object('delivery_line', l));
  PERFORM c_post(inv);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv('{"stock_mode":"via_delivery","date":"2026-05-24"}') AS id),
                         x AS (SELECT c_line(h.id, 1, 'X', 2, 150000, jsonb_build_object('delivery_line', %L::uuid)) FROM h)
                         SELECT c_post(h.id) FROM h, x$q$, l), 'HK_SALES_DELIVERY_LINK', 'T42 a delivery line is billed at most once');
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv('{"stock_mode":"via_delivery","date":"2026-05-24","customer":"30a00000-0000-7000-8000-00000000a101","buyer_type":"natural","buyer_eco":"11111111111"}') AS id),
                         x AS (SELECT c_line(h.id, 1, 'X', 2, 150000, jsonb_build_object('delivery_line', %L::uuid)) FROM h)
                         SELECT c_post(h.id) FROM h, x$q$, rl), 'HK_SALES_DELIVERY_LINK', 'T42 bill only deliveries of the same customer and direction');
  PERFORM c_err(format($q$UPDATE sales.delivery SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-23') WHERE id = %L$q$, d),
                'HK_SALES_CANCEL_STOCK', 'T42 cancelling a delivery reverses its moves');
  -- بازماندهٔ جهش mutation:commerce: حوالهٔ تازه با فاکتور «از حواله»؛ حرکت برگشت خورده ولی فاکتور ثبت‌شدهٔ همین حواله هنوز زنده است
  PERFORM c_err($q$INSERT INTO sales.delivery (tenant_id, id, company_id, branch_id, doc_date, customer_party_id, warehouse_id)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f4203', k('CA'), k('BA'), '2026-05-23', k('C2'), k('W1'));
                  INSERT INTO sales.delivery_line (tenant_id, id, delivery_id, line_no, item_id, variant_id, uom_id, qty, qty_base)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f4204', '30a00000-0000-7000-8000-0000000f4203', 1, k('I.X'), k('V.X'), k('PCS'), 1, 1);
                  SELECT c_mv('CA','W1','X','sale_issue',-1,'2026-05-23', jsonb_build_object('id','30a00000-0000-7000-8000-0000000f4205','module','sales',
                              'doc_type','sales.delivery','doc','30a00000-0000-7000-8000-0000000f4203','line','30a00000-0000-7000-8000-0000000f4204'));
                  SELECT c_num(k('CA'), 'sales.delivery', '30a00000-0000-7000-8000-0000000f4203');
                  UPDATE sales.delivery d SET status = 'posted', posted_at = now(), number_issued_id = x.id, doc_no = x.formatted, gl_status = 'posted',
                         gl_journal_id = c_stock_jr(k('CA'), '2026-05-23', 'sales.delivery', d.id, ARRAY[d.id])
                    FROM core.number_issued x WHERE x.doc_id = d.id AND d.id = '30a00000-0000-7000-8000-0000000f4203';
                  WITH h AS (SELECT c_inv('{"stock_mode":"via_delivery","date":"2026-05-24"}') AS id),
                       x AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('delivery_line', '30a00000-0000-7000-8000-0000000f4204'::uuid)) FROM h)
                  SELECT c_post(h.id) FROM h, x;
                  SET CONSTRAINTS ALL IMMEDIATE;
                  SET CONSTRAINTS ALL DEFERRED;
                  SELECT c_mv('CA','W1','X','sale_issue',1,'2026-05-23', jsonb_build_object('rev','30a00000-0000-7000-8000-0000000f4205','module','sales',
                              'doc_type','sales.delivery','doc','30a00000-0000-7000-8000-0000000f4203','line','30a00000-0000-7000-8000-0000000f4204'));
                  UPDATE sales.delivery SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-23') WHERE id = '30a00000-0000-7000-8000-0000000f4203'$q$,
                'HK_SALES_CANCEL_HAS_DEPENDENTS', 'T42 cancel the invoices billed from a delivery first');
END $$;

-- ---------- T43 (INV-SAL-20): سطر برگشتی باید از فاکتور اصلی همان برگشت باشد ----------
DO $$
DECLARE i2 uuid := uuidv7(); l2 uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_inv(jsonb_build_object('id', i2, 'date', '2026-05-24'));
  PERFORM c_line(i2, 1, 'X', 1, 150000, jsonb_build_object('id', l2));
  PERFORM c_post(i2);
  PERFORM c_err(format($q$WITH h AS (SELECT c_inv(jsonb_build_object('kind','return','original','30a00000-0000-7000-8000-0000000f0201'::uuid,'date','2026-05-25','stock_mode','none')) AS id),
                         l AS (SELECT c_line(h.id, 1, 'X', 1, 150000, jsonb_build_object('orig', %L::uuid)) FROM h)
                         SELECT c_post(h.id) FROM h, l$q$, l2), 'HK_SALES_RETURN_LINE', 'T43 return line from another invoice');
END $$;

-- ---------- T44 (CR-06، RV-IT-04): شخص ادغام‌شده در سند تازه/پیش‌نویس رد می‌شود؛ سند ثبت‌شده و برگشت با جانشین آزاد ----------
DO $$
DECLARE i_old uuid; i_old2 uuid; d_before uuid; r uuid; l_old uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  i_old := c_inv(jsonb_build_object('customer', k('M2'), 'buyer_eco', NULL, 'moadian', false, 'date', '2026-06-10'));
  PERFORM c_line(i_old, 1, 'SRV', 1, 1000, jsonb_build_object('id', l_old));
  PERFORM c_post(i_old);
  i_old2 := c_inv(jsonb_build_object('customer', k('M2'), 'buyer_eco', NULL, 'moadian', false, 'date', '2026-06-10'));
  PERFORM c_line(i_old2, 1, 'SRV', 1, 2000);
  PERFORM c_post(i_old2);
  d_before := c_inv(jsonb_build_object('customer', k('M2'), 'buyer_eco', NULL, 'moadian', false, 'date', '2026-06-10'));
  PERFORM c_line(d_before, 1, 'SRV', 1, 3000);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM parties.merge_parties(k('M1'), k('M2'), 'مشتری تکراری است', k('U1'));
  PERFORM c_err($q$SELECT c_inv(jsonb_build_object('customer', k('M2'), 'buyer_eco', NULL, 'moadian', false))$q$, 'HK_PARTY_MERGED',
                'T44 a new invoice cannot name a merged party');
  PERFORM c_err(format($q$SELECT c_post(%L)$q$, d_before), 'HK_PARTY_MERGED', 'T44 a draft of a merged party cannot be posted (re-point it)');
  PERFORM c_err($q$INSERT INTO purchase.receipt (tenant_id, company_id, branch_id, doc_date, supplier_party_id, warehouse_id, currency)
                  VALUES (k('A'), k('CA'), k('BA'), '2026-06-10', k('M2'), k('W1'), 'IRR')$q$, 'HK_PARTY_MERGED', 'T44 purchase documents too');
  PERFORM c_err($q$INSERT INTO sales.pricing_rule (tenant_id, code, name, kind, discount_percent, valid_from, party_id)
                  VALUES (k('A'), 'M2ONLY', 'ویژه', 'line_discount', 5, '2026-06-10', k('M2'))$q$, 'HK_PARTY_MERGED', 'T44 and pricing rules');
  -- برگشت فاکتور قدیمِ بازنده با جانشین (M1) پذیرفته است؛ ابطال سند ثبت‌شدهٔ بازنده آزاد است
  r := c_inv(jsonb_build_object('kind', 'return', 'original', i_old, 'customer', k('M1'), 'buyer_eco', NULL, 'moadian', false, 'date', '2026-06-11'));
  PERFORM c_line(r, 1, 'SRV', 1, 1000, jsonb_build_object('orig', l_old));
  PERFORM c_post(r);
  PERFORM c_cancel(i_old2);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = r) = 'posted' AND (SELECT status FROM sales.invoice WHERE id = i_old2) = 'cancelled',
               'T44 return to the successor and cancel of the loser''s posted invoice are allowed');
END $$;

-- ---------- T45 (RV-COM-12): تاریخچهٔ مهاجرت با gl_mode='none'؛ فاکتور عادی بی‌GL نه ----------
DO $$
DECLARE h uuid;
BEGIN
  PERFORM c_ctx('A');
  h := c_inv('{"gl_mode":"none","stock_mode":"none","channel":"migration","moadian":false,"date":"2026-04-15"}');
  PERFORM c_line(h, 1, 'X', 2, 150000);
  PERFORM c_post(h);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status = 'posted' AND gl_journal_id IS NULL FROM sales.invoice WHERE id = h), 'T45 migrated history invoice without GL (GL from the ledger import)');
  PERFORM c_err($q$WITH x AS (SELECT c_inv('{"gl_mode":"none","stock_mode":"none","moadian":false}') AS id), l AS (SELECT c_line(x.id, 1, 'SRV', 1, 1000) FROM x)
                  SELECT c_post(x.id) FROM x, l$q$, 'invoice_gl_shape', 'T45 a live invoice with an amount has GL');
  PERFORM c_err($q$WITH x AS (SELECT c_inv('{"stock_mode":"none","moadian":false}') AS id), l AS (SELECT c_line(x.id, 1, 'X', 1, 1000) FROM x)
                  SELECT c_post(x.id) FROM x, l$q$, 'HK_SALES_STOCK_MODE', 'T45 an ordinary invoice of a stock item moves stock (RV-COM-04)');
END $$;

-- ---------- T46 (RV-IT2-06): فاکتور صندوق با شمارهٔ رسید دستگاه ----------
DO $$
DECLARE h uuid; tk uuid := uuidv7(); n uuid; h2 uuid; tk2 uuid := uuidv7(); n2 uuid; mv uuid; l uuid := uuidv7(); pl uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  n := core.number_record_external(k('NS.TICKET'), 'all', 101, 'D1-101', 'pos.ticket', tk, k('DEV1'));
  h := c_inv(jsonb_build_object('channel', 'pos', 'device', k('DEV1'), 'ticket', tk, 'setm', 'cash', 'inty', 2, 'date', '2026-06-12'));
  PERFORM c_line(h, 1, 'SRV', 1, 5000, jsonb_build_object('line_kind', 'service_charge'));
  PERFORM c_line(h, 2, 'SRV', 1, 20000, jsonb_build_object('pos_line', pl));
  PERFORM c_totals(h);
  -- شمارهٔ سرور برای فاکتور «دستگاهی» رد می‌شود؛ شمارهٔ رسید همان دستگاه پذیرفته
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'posted', number_issued_id = c_num(k('CA'), 'sales.invoice', %L), doc_no = 'X', issued_at = now(),
                         posted_at = now(), gl_journal_id = c_sales_jr(%L) WHERE id = %L$q$, h, h, h),
                'HK_COMMERCE_NUMBER_LINK', 'T46 a device-numbered invoice carries its POS ticket number, not a server number');
  -- بازماندهٔ جهش mutation:commerce: شمارهٔ سرور حتی با doc_no برابر با شمارهٔ قالب‌بندی‌شدهٔ خودش
  PERFORM c_err(format($q$SELECT c_num(k('CA'), 'sales.invoice', %L);
                         UPDATE sales.invoice i SET status = 'posted', number_issued_id = x.id, doc_no = x.formatted, issued_at = now(),
                         posted_at = now(), gl_journal_id = c_sales_jr(%L) FROM core.number_issued x WHERE x.doc_id = i.id AND x.doc_type = 'sales.invoice' AND i.id = %L$q$, h, h, h),
                'HK_COMMERCE_NUMBER_LINK', 'T46 a server number is refused on a device invoice even with its own formatted doc_no');
  PERFORM c_err(format($q$UPDATE sales.invoice SET status = 'posted', number_issued_id = %L, doc_no = 'D1-101', issued_at = now(), posted_at = now(),
                         gl_journal_id = c_jr(k('CA'), '2026-06-12', 'sales', 'sales.invoice', %L, 'post', jsonb_build_array(
                           jsonb_build_object('key','sales.receivable','dr',27500,'party',k('C2')), jsonb_build_object('key','sales.revenue','cr',25000),
                           jsonb_build_object('key','tax.vat_payable','cr',2500))) WHERE id = %L$q$, n, h, h),
                'HK_COMMERCE_GL_AMOUNT', 'T46 service charge revenue posts to sales.service_charge (CR-T07)');
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n, doc_no = 'D1-101', issued_at = now(), posted_at = now(), gl_journal_id = c_sales_jr(h)
   WHERE id = h;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT sum(credit_base) FROM ledger.journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = h)
                  AND posting_key = 'sales.service_charge') = 5000, 'T46 POS invoice posted with the device ticket number');
  PERFORM c_err($q$SELECT c_inv(jsonb_build_object('device', k('DEV1'), 'ticket', uuidv7()))$q$, 'invoice_device_number', 'T46 device numbers only on the POS channel');
  -- هر سطر رسید صندوق یک سطر فاکتور؛ فقط در فاکتور صندوق (RV-X2-04)
  PERFORM c_err(format($q$SELECT c_line(c_inv(jsonb_build_object('channel', 'pos', 'device', k('DEV1'), 'ticket', uuidv7(), 'setm', 'cash', 'date', '2026-06-12')),
                         1, 'SRV', 1, 100, jsonb_build_object('pos_line', %L::uuid))$q$, pl),
                'invoice_line_pos_line_uq', 'T46 a POS ticket line maps to one invoice line');
  PERFORM c_err(format($q$SELECT c_line(c_inv('{"date":"2026-06-12"}'), 1, 'SRV', 1, 100, jsonb_build_object('pos_line', %L::uuid))$q$, uuidv7()),
                'HK_SALES_POS_LINE', 'T46 POS ticket line ids only on POS invoices');
  -- فروش آفلاین فقط در فاکتور صندوق همان دستگاه (RV-COM-20)
  h2 := c_inv('{"date":"2026-06-12"}');
  PERFORM c_line(h2, 1, 'X', 1, 1000, jsonb_build_object('id', l));
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','sale_issue',-1,'2026-06-12', jsonb_build_object('origin','offline_device','doc', %L::uuid, 'line', %L::uuid));
                         SELECT c_post(%L, '{"skip_stock":true}')$q$, h2, l, h2),
                'HK_SALES_OFFLINE_ORIGIN', 'T46 offline-device moves belong only to POS invoices of the same device');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','NOD','sale_issue',-1,'2026-06-12', jsonb_build_object('module','sales','doc', %L::uuid, 'line', %L::uuid));
                         SELECT c_post(%L, '{"skip_stock":true}')$q$, h2, l, h2),
                'HK_SALES_STOCK_LINK', 'T46 a move of another SKU does not satisfy an invoice line (RV-COM-04)');
END $$;

-- ---------- T47 (RV-X3-03/04): فروش اقساطی؛ اقساط = کل فاکتور، اضافه‌بها در درآمد تحقق‌نیافته ----------
DO $$
DECLARE h uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_inv(jsonb_build_object('id', h, 'date', '2026-06-15', 'stock_mode', 'none'));
  PERFORM c_line(h, 1, 'SRV', 1, 9000000);
  PERFORM c_line(h, 2, 'SRV', 1, 900000, '{"line_kind":"installment_markup"}');
  INSERT INTO sales.invoice_installment (tenant_id, invoice_id, seq, due_date, amount, markup_amount) VALUES
    (k('A'), h, 1, '2026-06-15', 3630000, 300000), (k('A'), h, 2, '2026-07-15', 3630000, 300000), (k('A'), h, 3, '2026-08-15', 3630000, 300000);
  PERFORM c_err(format($q$UPDATE sales.invoice_installment SET amount = amount - 1 WHERE invoice_id = %L AND seq = 3; SELECT c_post(%L)$q$, h, h),
                'HK_SALES_INSTALLMENTS', 'T47 installments sum to the invoice total');
  PERFORM c_err(format($q$UPDATE sales.invoice_installment SET due_date = '2026-06-01' WHERE invoice_id = %L AND seq = 2; SELECT c_post(%L)$q$, h, h),
                'HK_SALES_INSTALLMENTS', 'T47 installment due dates are non-decreasing from the invoice date');
  PERFORM c_err(format($q$UPDATE sales.invoice_installment SET markup_amount = 0 WHERE invoice_id = %L AND seq = 3; SELECT c_post(%L)$q$, h, h),
                'HK_SALES_INSTALLMENTS', 'T47 installment markup shares sum to the markup lines');
  PERFORM c_err(format($q$UPDATE sales.invoice SET settlement_method = 'cash' WHERE id = %L; SELECT c_post(%L)$q$, h, h),
                'HK_SALES_INSTALLMENTS', 'T47 an installment sale is not a cash sale');
  PERFORM c_err(format($q$SELECT c_totals(%L);
                         SELECT set_config('c.t47_num', c_num(k('CA'), 'sales.invoice', %L)::text, true);
                         UPDATE sales.invoice SET status = 'posted', number_issued_id = current_setting('c.t47_num')::uuid,
                                doc_no = c_no(current_setting('c.t47_num')::uuid), issued_at = now(), posted_at = now(),
                                gl_journal_id = c_jr(k('CA'), '2026-06-15', 'sales', 'sales.invoice', %L, 'post', jsonb_build_array(
                                  jsonb_build_object('key','sales.receivable','dr',10890000,'party',k('C2')), jsonb_build_object('key','sales.revenue','cr',9900000),
                                  jsonb_build_object('key','tax.vat_payable','cr',990000))) WHERE id = %L$q$, h, h, h, h),
                'HK_COMMERCE_GL_AMOUNT', 'T47 installment markup is unearned income, not revenue at sale');
  PERFORM c_post(h);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT sum(credit_base) FROM ledger.journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = h)
                  AND posting_key = 'sales.installment_unearned') = 900000, 'T47 installment invoice posted with deferred markup');
  PERFORM c_err(format($q$DELETE FROM sales.invoice_installment WHERE invoice_id = %L$q$, h), 'HK_COMMERCE_DOC_IMMUTABLE', 'T47 a posted schedule is immutable');
END $$;

-- ---------- T50 (INV-PUR-01..05): فاکتور خرید، هزینهٔ جانبی، تکرار فاکتور تأمین‌کننده ----------
DO $$
DECLARE pi uuid := '30a00000-0000-7000-8000-0000000f0601'; v uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_pinv(jsonb_build_object('id', pi, 'line_id', '30a00000-0000-7000-8000-0000000f0611', 'supno', 'F-100', 'charge', 50000,
                                    'taxid', 'A1B2C3D4E5F6A7B8C9D0E1', 'post', true));
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT total_value FROM inventory.v_move_value WHERE source_doc_id = pi) = 1050000, 'T50 capitalized freight raises the stock value');
  PERFORM c_err($q$SELECT c_pinv('{"supno":"F-100"}')$q$, '23505', 'T50 same supplier invoice number entered twice');
  PERFORM c_err($q$SELECT c_pinv('{"taxid":"A1B2C3D4E5F6A7B8C9D0E1"}')$q$, '23505', 'T50 same Moadian taxid entered twice');
  PERFORM c_err($q$SELECT c_pinv('{"charge":1000,"no_alloc":true,"post":true}')$q$, 'HK_PUR_CHARGE_ALLOCATION', 'T50 capitalized charge fully allocated');
  PERFORM c_err($q$SELECT c_pinv('{"adjust":7,"post":true}')$q$, 'HK_PUR_TOTALS', 'T50 header totals equal lines + charges');
  PERFORM c_err($q$SELECT c_pinv('{"charge":1000,"alloc_line":"30a00000-0000-7000-8000-0000000f0611","post":true}')$q$, 'HK_PUR_CHARGE_ALLOCATION',
                'T50 allocate only to this invoice''s lines');
  PERFORM c_err($q$SELECT c_pinv('{"post":true,"skip_stock":true}')$q$, 'HK_PUR_STOCK_LINK', 'T50 stock lines need receipt moves');
  PERFORM c_err($q$SELECT c_pinv('{"charge":50000,"post":true,"value_off":-50000}')$q$, 'HK_PUR_STOCK_VALUE',
                'T50 capitalized freight must reach the receipt move value (RV-COM-04)');
  PERFORM c_err($q$SELECT c_pinv('{"post":true,"gl_off":5}')$q$, 'HK_COMMERCE_GL_AMOUNT', 'T50 payable equals the invoice total (RV-IT2-09)');
  PERFORM c_err($q$SELECT c_pinv('{"post":true,"no_stock_gl":true}')$q$, 'HK_COMMERCE_STOCK_GL_MISSING', 'T50 the receipt move has its inventory journal (RV-IT2-01)');
  PERFORM c_err($q$SELECT c_pinv('{}'); UPDATE purchase.invoice SET stock_mode = 'none', warehouse_id = NULL, status = 'posted', posted_at = now(),
                     number_issued_id = c_num(k('CA'), 'purchase.invoice', id), doc_no = 'PN', gl_status = 'posted',
                     gl_journal_id = c_jr(k('CA'), doc_date, 'purchase', 'purchase.invoice', id, 'post', jsonb_build_array(
                       jsonb_build_object('key','purchase.grni','dr',1000000), jsonb_build_object('key','tax.vat_receivable','dr',100000),
                       jsonb_build_object('key','purchase.payable','cr',1100000,'party',k('S1'))))
                   WHERE status = 'draft' AND supplier_invoice_no LIKE 'F-%' AND stock_mode = 'immediate' AND gross_amount = 1000000$q$,
                'HK_PUR_STOCK_MODE', 'T50 a purchase of stock items moves stock');
  PERFORM c_err($q$SELECT c_pinv('{}'); UPDATE purchase.invoice SET gl_status = 'not_required' WHERE status = 'draft' AND gross_amount = 1000000$q$,
                'pinv_gl_not_required', 'T50 only migrated history goes without GL (RV-COM-12)');
  PERFORM c_err($q$SELECT c_pinv('{"channel":"migration"}')$q$, 'pinv_migration_unit', 'T50 migrated purchase declares its amount unit');
  PERFORM c_err($q$UPDATE purchase.cost_allocation SET amount = 1 WHERE charge_id IN (SELECT id FROM purchase.invoice_charge WHERE invoice_id = '30a00000-0000-7000-8000-0000000f0601')$q$,
                'HK_COMMERCE_DOC_IMMUTABLE', 'T50 allocations of a posted invoice immutable');
  PERFORM c_err($q$INSERT INTO purchase.invoice_charge (tenant_id, invoice_id, line_no, charge_kind, amount, capitalize)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f0601', 2, 'other', 10, true)$q$, 'HK_COMMERCE_DOC_IMMUTABLE', 'T50 no charges after posting');
  v := c_pinv('{}');
  PERFORM c_err(format($q$INSERT INTO purchase.invoice_charge (tenant_id, invoice_id, line_no, charge_kind, amount, capitalize) VALUES (k('A'), %L, 1, 'other', 10, false)$q$, v),
                '23514', 'T50 expensed charge names its posting key');
  PERFORM c_err(format($q$UPDATE purchase.invoice SET supplier_invoice_no = 'F-101' WHERE id = %L$q$, '30a00000-0000-7000-8000-0000000f0601'), 'HK_COMMERCE_DOC_IMMUTABLE', 'T50 posted purchase invoice immutable');
END $$;

-- ---------- T51 (INV-PUR-06/07): رسید کالا، GRNI، پیوند فاکتور به رسید (RV-COM-02/04/06) ----------
DO $$
DECLARE r uuid := uuidv7(); rl uuid := uuidv7(); n uuid; pi uuid := uuidv7(); r2 uuid := uuidv7(); rl2 uuid := uuidv7(); mv uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO purchase.receipt (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, warehouse_id, currency)
  VALUES (k('A'), r, k('CA'), k('BA'), '2026-05-06', k('S2'), k('W1'), 'IRR');
  INSERT INTO purchase.receipt_line (tenant_id, id, receipt_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, value_txn, value_base)
  VALUES (k('A'), rl, r, 1, k('I.X'), k('V.X'), k('PCS'), 5, 5, 90000, 450000, 450000);
  n := c_num(k('CA'), 'purchase.receipt', r);
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'R', gl_status = 'not_required' WHERE id = %L$q$, n, r),
                'HK_PUR_STOCK_LINK', 'T51 receipt lines need receipt moves');
  PERFORM c_err(format($q$SELECT c_mv('CA','W1','X','receipt',5,'2026-05-06', jsonb_build_object('value', 450001, 'module','purchase','doc_type','purchase.receipt','doc', %L::uuid, 'line', %L::uuid));
                         UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'R', gl_status = 'posted',
                                gl_journal_id = c_stock_jr(k('CA'), '2026-05-06', 'purchase.receipt', %L, ARRAY[%L::uuid]) WHERE id = %L$q$, r, rl, n, r, r, r),
                'HK_PUR_STOCK_VALUE', 'T51 receipt move value = receipt line value');
  PERFORM c_err(format($q$SELECT c_mv('CA','W2','X','receipt',5,'2026-05-06', jsonb_build_object('value', 450000, 'module','purchase','doc_type','purchase.receipt','doc', %L::uuid, 'line', %L::uuid));
                         UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'R', gl_status = 'posted',
                                gl_journal_id = c_stock_jr(k('CA'), '2026-05-06', 'purchase.receipt', %L, ARRAY[%L::uuid]) WHERE id = %L$q$, r, rl, n, r, r, r),
                'HK_PUR_STOCK_LINK', 'T51 receipt move goes into the receipt warehouse');
  mv := c_mv('CA','W1','X','receipt',5,'2026-05-06', jsonb_build_object('value', 450000, 'module','purchase','doc_type','purchase.receipt','doc', r, 'line', rl));
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'R', gl_status = 'not_required' WHERE id = %L$q$, n, r),
                'HK_COMMERCE_STOCK_GL_MISSING', 'T51 a perpetual receipt posts Dr inventory / Cr GRNI');
  -- بازماندهٔ جهش mutation:commerce: GL رسید دائمی معوق نمی‌شود؛ رسید بی‌سطر؛ فاکتور «بر اساس رسید» بی پیوند رسید
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = c_no(%L), gl_status = 'deferred' WHERE id = %L$q$, n, n, r),
                'HK_PUR_RECEIPT_GL', 'T51 a perpetual receipt GL is posted or not required, never deferred');
  PERFORM c_err($q$INSERT INTO purchase.receipt (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, warehouse_id, currency)
                  VALUES (k('A'), '30a00000-0000-7000-8000-0000000f5101', k('CA'), k('BA'), '2026-05-06', k('S2'), k('W1'), 'IRR');
                  SELECT c_num(k('CA'), 'purchase.receipt', '30a00000-0000-7000-8000-0000000f5101');
                  UPDATE purchase.receipt h SET status = 'posted', posted_at = now(), number_issued_id = x.id, doc_no = x.formatted, gl_status = 'not_required'
                    FROM core.number_issued x WHERE x.doc_id = h.id AND h.id = '30a00000-0000-7000-8000-0000000f5101'$q$,
                'HK_PUR_STOCK_LINK', 'T51 a posted receipt has at least one line');
  UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-05-06', 'purchase.receipt', r, ARRAY[r]) WHERE id = r;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT received_base - invoiced_base FROM purchase.v_receipt_line_unbilled WHERE receipt_line_id = rl) = 5, 'T51 GRNI before invoice');
  PERFORM c_ok((SELECT sum(credit_base - debit_base) FROM ledger.journal_line WHERE journal_id = (SELECT gl_journal_id FROM purchase.receipt WHERE id = r)
                  AND posting_key = 'purchase.grni') = 450000, 'T51 receipt credits GRNI');
  -- فاکتور بر اساس رسید (بدون حرکت انبار تازه)
  INSERT INTO purchase.invoice (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, supplier_invoice_no, currency, currency_minor, stock_mode)
  VALUES (k('A'), pi, k('CA'), k('BA'), '2026-05-07', k('S2'), 'S2-77', 'IRR', 0, 'via_receipt');
  INSERT INTO purchase.invoice_line (tenant_id, invoice_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, gross_amount, net_amount, vat_rate, vat_amount, line_total, receipt_line_id)
  VALUES (k('A'), pi, 1, k('I.X'), k('V.X'), k('PCS'), 5, 5, 92000, 460000, 460000, 10, 46000, 506000, rl);
  UPDATE purchase.invoice SET gross_amount = 460000, net_amount = 460000, vat_amount = 46000, total_amount = 506000, total_base = 506000 WHERE id = pi;
  n := c_num(k('CA'), 'purchase.invoice', pi);
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'P', gl_status = 'posted',
                         gl_journal_id = c_jr(k('CA'), '2026-05-07', 'purchase', 'purchase.invoice', %L, 'post', jsonb_build_array(
                           jsonb_build_object('key','purchase.grni','dr',460000), jsonb_build_object('key','tax.vat_receivable','dr',46000),
                           jsonb_build_object('key','purchase.payable','cr',505000,'party',k('S2')), jsonb_build_object('key','purchase.price_difference','cr',1000)))
                         WHERE id = %L$q$, n, pi, pi),
                'HK_COMMERCE_GL_AMOUNT', 'T51 payable equals the invoice total (RV-IT2-09)');
  UPDATE purchase.invoice SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_jr(k('CA'), '2026-05-07', 'purchase', 'purchase.invoice', pi, 'post', jsonb_build_array(
           jsonb_build_object('key','purchase.grni','dr',460000), jsonb_build_object('key','tax.vat_receivable','dr',46000),
           jsonb_build_object('key','purchase.payable','cr',506000,'party',k('S2'))))
   WHERE id = pi;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT invoiced_base FROM purchase.v_receipt_line_unbilled WHERE receipt_line_id = rl) = 5, 'T51 GRNI cleared by the invoice');
  -- همان سطر رسید دوباره صورتحساب نمی‌شود؛ رسید پیش‌نویس یا رسید تأمین‌کنندهٔ دیگر هم نه (RV-COM-06)
  PERFORM c_err(format($q$SELECT c_pinv('{"supplier":"30a00000-0000-7000-8000-00000000a202","supno":"S2-78"}');
                         UPDATE purchase.invoice_line SET receipt_line_id = %L WHERE invoice_id = (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S2-78');
                         UPDATE purchase.invoice SET stock_mode = 'via_receipt', warehouse_id = NULL WHERE supplier_invoice_no = 'S2-78';
                         UPDATE purchase.invoice_line SET qty = 5, qty_base = 5, unit_price = 92000, gross_amount = 460000, net_amount = 460000, vat_amount = 46000, line_total = 506000
                          WHERE invoice_id = (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S2-78');
                         UPDATE purchase.invoice SET gross_amount = 460000, net_amount = 460000, vat_amount = 46000, total_amount = 506000, total_base = 506000,
                                status = 'posted', posted_at = now(), number_issued_id = c_num(k('CA'), 'purchase.invoice', id), doc_no = 'P2', gl_status = 'posted',
                                gl_journal_id = c_jr(k('CA'), '2026-05-07', 'purchase', 'purchase.invoice', id, 'post', jsonb_build_array(
                                  jsonb_build_object('key','purchase.grni','dr',460000), jsonb_build_object('key','tax.vat_receivable','dr',46000),
                                  jsonb_build_object('key','purchase.payable','cr',506000,'party',k('S2'))))
                          WHERE supplier_invoice_no = 'S2-78'$q$, rl),
                'HK_PUR_RECEIPT_OVERBILLED', 'T51 a receipt line is billed at most once (no double GRNI clearing)');
  INSERT INTO purchase.receipt (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, warehouse_id, currency)
  VALUES (k('A'), r2, k('CA'), k('BA'), '2026-05-06', k('S2'), k('W1'), 'IRR');
  INSERT INTO purchase.receipt_line (tenant_id, id, receipt_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, value_txn, value_base)
  VALUES (k('A'), rl2, r2, 1, k('I.X'), k('V.X'), k('PCS'), 1, 1, 90000, 90000, 90000);
  PERFORM c_err(format($q$SELECT c_pinv('{"supno":"S1-DRAFTRCPT","qty":1}');
                         UPDATE purchase.invoice_line SET receipt_line_id = %L WHERE invoice_id = (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S1-DRAFTRCPT');
                         UPDATE purchase.invoice SET stock_mode = 'via_receipt', warehouse_id = NULL, status = 'posted', posted_at = now(),
                                number_issued_id = c_num(k('CA'), 'purchase.invoice', id), doc_no = 'P3', gl_status = 'posted',
                                gl_journal_id = c_jr(k('CA'), '2026-05-05', 'purchase', 'purchase.invoice', id, 'post', jsonb_build_array(
                                  jsonb_build_object('key','purchase.grni','dr',100000), jsonb_build_object('key','tax.vat_receivable','dr',10000),
                                  jsonb_build_object('key','purchase.payable','cr',110000,'party',k('S1'))))
                          WHERE supplier_invoice_no = 'S1-DRAFTRCPT'$q$, rl2),
                'HK_PUR_RECEIPT_LINK', 'T51 bill only a posted receipt of the same supplier');
  PERFORM c_err($q$SELECT c_pinv('{"supno":"S1-NORCPT","qty":1}');
                  UPDATE purchase.invoice SET stock_mode = 'via_receipt', warehouse_id = NULL, status = 'posted', posted_at = now(),
                         number_issued_id = c_num(k('CA'), 'purchase.invoice', id), doc_no = 'P4', gl_status = 'posted',
                         gl_journal_id = c_jr(k('CA'), '2026-05-05', 'purchase', 'purchase.invoice', id, 'post', jsonb_build_array(
                           jsonb_build_object('key','purchase.grni','dr',100000), jsonb_build_object('key','tax.vat_receivable','dr',10000),
                           jsonb_build_object('key','purchase.payable','cr',110000,'party',k('S1'))))
                   WHERE supplier_invoice_no = 'S1-NORCPT'$q$,
                'HK_PUR_RECEIPT_LINK', 'T51 a via-receipt invoice bills every stock line against a receipt line');
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'اشتباه',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-06') WHERE id = %L$q$, r),
                'HK_PUR_CANCEL_HAS_DEPENDENTS', 'T51 invoiced receipt cannot be cancelled');
END $$;
-- ابطال رسید ثبت‌شده: حرکت‌ها برگردند و سند GL برگردد (RV-COM-02)
DO $$
DECLARE r uuid := uuidv7(); rl uuid := uuidv7(); n uuid; mv uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO purchase.receipt (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, warehouse_id, currency)
  VALUES (k('A'), r, k('CA'), k('BA'), '2026-05-09', k('S1'), k('W1'), 'IRR');
  INSERT INTO purchase.receipt_line (tenant_id, id, receipt_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, value_txn, value_base)
  VALUES (k('A'), rl, r, 1, k('I.X'), k('V.X'), k('PCS'), 1, 1, 90000, 90000, 90000);
  mv := c_mv('CA','W1','X','receipt',1,'2026-05-09', jsonb_build_object('value', 90000, 'module','purchase','doc_type','purchase.receipt','doc', r, 'line', rl));
  n := c_num(k('CA'), 'purchase.receipt', r);
  UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-05-09', 'purchase.receipt', r, ARRAY[r]) WHERE id = r;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-09') WHERE id = %L$q$, r), 'HK_PUR_CANCEL_STOCK', 'T51 cancel reverses the receipt move');
  PERFORM c_mv('CA','W1','X','receipt',-1,'2026-05-09', jsonb_build_object('rev', mv, 'module','purchase','doc_type','purchase.receipt','doc', r, 'line', rl));
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x' WHERE id = %L$q$, r),
                'receipt_cancel_gl', 'T51 a GL-posted receipt is cancelled with a cancel journal');
  PERFORM c_err(format($q$UPDATE purchase.receipt SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_journal(k('CA'), '2026-05-09', 'inventory', 'purchase.receipt', %L, 'cancel') WHERE id = %L$q$, r, r),
                'HK_COMMERCE_GL_NOT_REVERSED', 'T51 the receipt journal is reversed (Inventory/GRNI do not stay in GL)');
  UPDATE purchase.receipt SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-09') WHERE id = r;
END $$;

-- ---------- T52 (INV-PUR-08): برگشت از خرید ----------
DO $$
DECLARE pi uuid := '30a00000-0000-7000-8000-0000000f0601';
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'orig_line','30a00000-0000-7000-8000-0000000f0611','qty',11,'post',true,'date','2026-05-08'))$q$, pi),
                'HK_INV_COST_SOURCE', 'T52 a single return move cannot exceed its receipt move');
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'orig_line','30a00000-0000-7000-8000-0000000f0611','qty',2,'post',true,
                         'date','2026-05-08','rule','pool_out'))$q$, pi),
                'HK_PUR_RETURN_COST', 'T52 a purchase return relieves stock at the receipt cost, not pool average');
  PERFORM c_pinv(jsonb_build_object('id','30a00000-0000-7000-8000-0000000f0701','kind','return','original',pi,'orig_line','30a00000-0000-7000-8000-0000000f0611',
                                    'qty',2,'post',true,'date','2026-05-08'));
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'orig_line','30a00000-0000-7000-8000-0000000f0611','qty',9,'post',true,
                         'skip_stock',true,'date','2026-05-08'))$q$, pi),
                'HK_PUR_RETURN_QTY', 'T52 cannot return more than purchased (cumulative over returns)');
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'orig_line','30a00000-0000-7000-8000-0000000f0611','qty',9,'post',true,'date','2026-05-08'))$q$, pi),
                'HK_INV_COST_SOURCE_EXHAUSTED', 'T52 return moves cannot exceed the receipt move cumulatively (RV-COM-05)');
  PERFORM c_ok((SELECT move_kind = 'purchase_return' AND qty_base = -2 FROM inventory.stock_move WHERE source_doc_id = '30a00000-0000-7000-8000-0000000f0701'),
               'T52 return issues stock at the receipt cost');
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'qty',1,'post',true,'skip_stock',true,'date','2026-05-08'))$q$, pi),
                'HK_PUR_RETURN_LINE', 'T52 return line references the purchased line');
  PERFORM c_err(format($q$SELECT c_pinv(jsonb_build_object('kind','return','original',%L::uuid,'orig_line','30a00000-0000-7000-8000-0000000f0611','qty',1,'post',true,'skip_stock',true,'date','2026-05-08','supplier','30a00000-0000-7000-8000-00000000a202'))$q$, pi),
                'HK_PUR_ORIGINAL_INVOICE', 'T52 return to the same supplier');
END $$;

-- ---------- T53 (INV-PUR-09): ابطال فاکتور خرید با برگشت فعال ----------
DO $$
DECLARE pi uuid := '30a00000-0000-7000-8000-0000000f0601';
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-05') WHERE id = %L$q$, pi),
                'HK_PUR_CANCEL_HAS_DEPENDENTS', 'T53 returned invoice cannot be cancelled');
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x' WHERE id = %L$q$, pi),
                'pinv_cancel_gl', 'T53 cancel needs its GL journal');
END $$;
-- ابطال فاکتور خرید بدون برگشت: حرکت‌ها برگردند و سند ابطال برگشت اسناد خرید و موجودی همین فاکتور باشد (RV-COM-02)
DO $$
DECLARE pi uuid := uuidv7(); l uuid := uuidv7(); mv uuid; sj uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_pinv(jsonb_build_object('id', pi, 'line_id', l, 'qty', 1, 'post', true, 'date', '2026-05-09'));
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  SELECT stock_journal_id INTO sj FROM purchase.invoice WHERE id = pi;
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-09') WHERE id = %L$q$, pi),
                'HK_PUR_CANCEL_STOCK', 'T53 cancel reverses the stock moves first');
  SELECT id INTO mv FROM inventory.stock_move WHERE source_doc_id = pi;
  PERFORM c_mv('CA','W1','X','receipt',-1,'2026-05-09', jsonb_build_object('rev', mv, 'module','purchase','doc_type','purchase.invoice','doc', pi, 'line', l));
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_journal(k('CA'), '2026-05-09', 'sales', 'sales.invoice', uuidv7(), 'cancel') WHERE id = %L$q$, pi),
                'HK_COMMERCE_GL_LINK', 'T53 a sales journal is not the purchase cancel journal');
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x',
                         cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-09') WHERE id = %L$q$, pi),
                'HK_COMMERCE_GL_NOT_REVERSED', 'T53 the inventory journal is reversed too');
  PERFORM c_rev_jr(sj, '2026-05-09');
  UPDATE purchase.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x', cancel_journal_id = c_rev_jr(gl_journal_id, '2026-05-09')
   WHERE id = pi;
END $$;

-- ---------- T54 (INV-PUR-10..12): صورتحساب‌های خرید کارپوشه ----------
DO $$
DECLARE b uuid := uuidv7(); x uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO purchase.moadian_inbox_batch (tenant_id, id, company_id, attachment_id, file_sha256, format_version, amount_unit, row_count)
  VALUES (k('A'), b, k('CA'), '30a00000-0000-7000-8000-0000000a7001', sha256('file-1'::bytea), 'karpoosheh-xlsx-1404', 'IRR', 2);
  PERFORM c_err(format($q$INSERT INTO purchase.moadian_inbox_batch (tenant_id, company_id, attachment_id, file_sha256, format_version, amount_unit)
                         VALUES (k('A'), k('CA'), '30a00000-0000-7000-8000-0000000a7001', sha256('file-1'::bytea), 'karpoosheh-xlsx-1404', 'IRR')$q$),
                '23505', 'T54 same file imported twice');
  INSERT INTO purchase.moadian_inbox_invoice (tenant_id, id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, invoice_type,
                                              invoice_subject, total_amount, vat_amount, portal_status, raw_row, supplier_party_id)
  VALUES (k('A'), x, k('CA'), b, b, 'A1B2C3D4E5F6A7B8C9D0E1', '2026-05-05', '10101010101', 1, 1, 1150000, 100000, 'confirmed', '{"row":1}', k('S1'));
  PERFORM c_err(format($q$UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now() WHERE id = %L$q$, x),
                'inbox_match_shape', 'T54 matched row names the purchase invoice');
  PERFORM c_err(format($q$UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now(),
                         matched_invoice_id = (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S2-77') WHERE id = %L$q$, x),
                'HK_PUR_INBOX_MATCH', 'T54 match only the same supplier');
  UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now(), matched_by = k('U1'),
         matched_invoice_id = '30a00000-0000-7000-8000-0000000f0601', buyer_reaction = 'accepted' WHERE id = x;
  INSERT INTO purchase.moadian_inbox_invoice (tenant_id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, total_amount,
                                              portal_status, raw_row, match_status, matched_invoice_id, matched_at)
  VALUES (k('A'), k('CA'), b, b, 'ZZB2C3D4E5F6A7B8C9D0E1', '2026-05-07', '10101010102', 506000, 'confirmed', '{}', 'matched',
          (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S2-77'), now());
  PERFORM c_err(format($q$INSERT INTO purchase.moadian_inbox_invoice (tenant_id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, total_amount,
                         portal_status, raw_row, match_status, matched_invoice_id, matched_at)
                         VALUES (k('A'), k('CA'), %L, %L, 'YYB2C3D4E5F6A7B8C9D0E1', '2026-05-07', '10101010102', 1, 'confirmed', '{}', 'matched',
                                 (SELECT id FROM purchase.invoice WHERE supplier_invoice_no = 'S2-77'), now())$q$, b, b), '23505', 'T54 one inbox row per purchase invoice');
  PERFORM c_err(format($q$UPDATE purchase.moadian_inbox_invoice SET taxid = 'QQB2C3D4E5F6A7B8C9D0E1' WHERE id = %L$q$, x), 'HK_PUR_INBOX_IMMUTABLE', 'T54 taxid immutable');
  PERFORM c_err(format($q$INSERT INTO purchase.moadian_inbox_invoice (tenant_id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, total_amount,
                         portal_status, raw_row) VALUES (k('A'), k('CA'), %L, %L, 'A1B2C3D4E5F6A7B8C9D0E1', '2026-05-05', '10101010101', 1, 'confirmed', '{}')$q$, b, b),
                '23505', 'T54 one row per taxid (re-import updates it)');
  PERFORM c_err(format($q$INSERT INTO purchase.moadian_inbox_invoice (tenant_id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, total_amount,
                         portal_status, raw_row, invoice_subject) VALUES (k('A'), k('CA'), %L, %L, 'B1B2C3D4E5F6A7B8C9D0E1', '2026-05-05', '10101010101', 1, 'confirmed', '{}', 2)$q$, b, b),
                'inbox_reference', 'T54 corrective/return invoices reference their original taxid');
END $$;

-- ---------- T55 (INV-PUR-13): درخواست و سفارش خرید ----------
DO $$
DECLARE rq uuid := uuidv7(); po uuid := uuidv7(); n uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO purchase."order" (tenant_id, id, company_id, branch_id, kind, doc_date, currency) VALUES (k('A'), rq, k('CA'), k('BA'), 'requisition', '2026-05-01', 'IRR');
  n := c_num(k('CA'), 'purchase.requisition', rq);
  UPDATE purchase."order" SET status = 'submitted', number_issued_id = n, doc_no = c_no(n) WHERE id = rq;
  UPDATE purchase."order" SET status = 'approved' WHERE id = rq;
  PERFORM c_err(format($q$UPDATE purchase."order" SET status = 'confirmed' WHERE id = %L$q$, rq), 'HK_COMMERCE_DOC_TRANSITION|po_kind_status', 'T55 requisitions are not confirmed');
  INSERT INTO purchase."order" (tenant_id, id, company_id, branch_id, kind, doc_date, currency, supplier_party_id, requisition_id)
  VALUES (k('A'), po, k('CA'), k('BA'), 'order', '2026-05-02', 'IRR', k('S1'), rq);
  INSERT INTO purchase.order_line (tenant_id, order_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, net_amount)
  VALUES (k('A'), po, 1, k('I.X'), k('V.X'), k('PCS'), 5, 5, 100000, 500000);
  n := c_num(k('CA'), 'purchase.order', po);
  UPDATE purchase."order" SET status = 'confirmed', confirmed_at = now(), number_issued_id = n, doc_no = c_no(n) WHERE id = po;
  PERFORM c_err(format($q$UPDATE purchase."order" SET supplier_party_id = k('S2') WHERE id = %L$q$, po), 'HK_COMMERCE_DOC_IMMUTABLE', 'T55 confirmed PO immutable');
  PERFORM c_err(format($q$UPDATE purchase."order" SET status = 'draft' WHERE id = %L$q$, po), 'HK_COMMERCE_DOC_TRANSITION', 'T55 no way back to draft');
  PERFORM c_err($q$INSERT INTO purchase."order" (tenant_id, company_id, branch_id, kind, doc_date, currency, status) VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-02', 'IRR', 'confirmed')$q$,
                'HK_COMMERCE_DOC_TRANSITION', 'T55 POs start as draft');
  UPDATE purchase."order" SET status = 'closed', closed_at = now() WHERE id = po;
  PERFORM c_ok((SELECT origin FROM purchase."order" WHERE id = po) = 'manual', 'T55 purchase orders record their origin (C-AS-12)');
  INSERT INTO purchase."order" (tenant_id, company_id, branch_id, kind, doc_date, currency, supplier_party_id, origin)
  VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-03', 'IRR', k('S1'), 'assistant');
  PERFORM c_err($q$INSERT INTO purchase."order" (tenant_id, company_id, branch_id, kind, doc_date, currency, origin) VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-03', 'IRR', 'robot')$q$,
                '23514', 'T55 origin is a known source');
  PERFORM c_err($q$DELETE FROM purchase."order" WHERE status = 'closed'$q$, 'HK_COMMERCE_DOC_IMMUTABLE', 'T55 a non-draft purchase order cannot be deleted');
  -- دستیار (C-AS-02): پیش‌نویس سفارش در تراکنش assistant_confirm آزاد؛ حرکت انبار و گذار سند نه
  PERFORM set_config('app.actor_via', 'assistant_confirm', true);
  INSERT INTO purchase."order" (tenant_id, company_id, branch_id, kind, doc_date, currency, supplier_party_id, origin)
  VALUES (k('A'), k('CA'), k('BA'), 'order', '2026-05-04', 'IRR', k('S1'), 'assistant');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-05-04','{"value":1}')$q$, 'HK_CORE_ACTOR_VIA', 'T55 the assistant cannot move stock');
  PERFORM c_err($q$UPDATE purchase."order" SET status = 'submitted', number_issued_id = c_num(k('CA'), 'purchase.order', id), doc_no = 'PO-A'
                   WHERE origin = 'assistant' AND doc_date = '2026-05-04'$q$, 'HK_CORE_ACTOR_VIA', 'T55 the assistant cannot submit or post documents');
  PERFORM set_config('app.actor_via', 'direct', true);
END $$;

-- ---------- T56 (INV-PUR-14/15): فاکتور خرید خالی؛ لغو سفارش رسیده ----------
DO $$
DECLARE pi uuid := uuidv7(); po uuid := uuidv7(); ol uuid := uuidv7(); r uuid := uuidv7(); rl uuid := uuidv7(); n uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO purchase.invoice (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, supplier_invoice_no, currency, currency_minor, stock_mode)
  VALUES (k('A'), pi, k('CA'), k('BA'), '2026-05-07', k('S2'), 'S2-EMPTY', 'IRR', 0, 'none');
  n := c_num(k('CA'), 'purchase.invoice', pi);
  PERFORM c_err(format($q$UPDATE purchase.invoice SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'P', gl_status = 'posted',
                         gl_journal_id = c_journal(k('CA'), '2026-05-07', 'purchase', 'purchase.invoice', %L) WHERE id = %L$q$, n, pi, pi),
                'HK_PUR_EMPTY', 'T56 posted purchase invoice has lines');
  INSERT INTO purchase."order" (tenant_id, id, company_id, branch_id, kind, doc_date, currency, supplier_party_id) VALUES (k('A'), po, k('CA'), k('BA'), 'order', '2026-05-02', 'IRR', k('S1'));
  INSERT INTO purchase.order_line (tenant_id, id, order_id, line_no, item_id, variant_id, uom_id, qty, qty_base, unit_price, net_amount)
  VALUES (k('A'), ol, po, 1, k('I.X'), k('V.X'), k('PCS'), 1, 1, 100000, 100000);
  n := c_num(k('CA'), 'purchase.order', po);
  UPDATE purchase."order" SET status = 'confirmed', confirmed_at = now(), number_issued_id = n, doc_no = c_no(n) WHERE id = po;
  INSERT INTO purchase.receipt (tenant_id, id, company_id, branch_id, doc_date, supplier_party_id, order_id, warehouse_id, currency)
  VALUES (k('A'), r, k('CA'), k('BA'), '2026-05-08', k('S1'), po, k('W1'), 'IRR');
  INSERT INTO purchase.receipt_line (tenant_id, id, receipt_id, line_no, order_line_id, item_id, variant_id, uom_id, qty, qty_base, unit_price, value_txn, value_base)
  VALUES (k('A'), rl, r, 1, ol, k('I.X'), k('V.X'), k('PCS'), 1, 1, 100000, 100000, 100000);
  PERFORM c_mv('CA','W1','X','receipt',1,'2026-05-08', jsonb_build_object('value', 100000, 'module','purchase','doc_type','purchase.receipt','doc', r, 'line', rl));
  n := c_num(k('CA'), 'purchase.receipt', r);
  UPDATE purchase.receipt SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-05-08', 'purchase.receipt', r, ARRAY[r]) WHERE id = r;
  PERFORM c_err(format($q$UPDATE purchase."order" SET status = 'cancelled', cancel_reason = 'انصراف' WHERE id = %L$q$, po), 'HK_PUR_ORDER_RECEIVED', 'T56 received PO only closes');
END $$;

-- ---------- T60 (RV-COM-10): کدهای نگهبانی که پیش‌تر هیچ آزمونی نداشتند (هر ادعا فقط یک کد را می‌پذیرد) ----------
DO $$
DECLARE b uuid := uuidv7(); run uuid; s uuid := uuidv7(); it uuid := uuidv7(); va uuid := uuidv7(); sn uuid := uuidv7(); mv uuid;
BEGIN
  PERFORM c_ctx('A');
  -- bundle سریالی: یک سریال برای هر واحد
  INSERT INTO inventory.tracking_bundle (tenant_id, id, company_id, item_id, variant_id, warehouse_id, direction, total_qty_base)
  VALUES (k('A'), b, k('CA'), k('I.TV'), k('V.TV'), k('W1'), 'in', 2);
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, serial_no, qty_base) VALUES (k('A'), b, 'NEW-SN-1', 1);
  INSERT INTO inventory.tracking_bundle_entry (tenant_id, bundle_id, new_batch_no, qty_base) VALUES (k('A'), b, 'LOT1', 1);
  PERFORM c_err(format($q$UPDATE inventory.tracking_bundle SET status = 'posted', source_doc_type = 'purchase.receipt', source_doc_id = uuidv7() WHERE id = %L$q$, b),
                'HK_INV_BUNDLE_QTY', 'T60 serial-tracked bundle needs one serial per unit');
  -- بازارزیابی با run شرکت دیگر
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date) VALUES (k('A'), k('CF'), 'manual', '2026-04-01') RETURNING id INTO run;
  PERFORM c_err(format($q$SELECT inventory.repost_pool((SELECT id FROM inventory.cost_pool WHERE company_id = k('CA') LIMIT 1), %L, '2026-04-01')$q$, run),
                'HK_INV_REPOST_RUN', 'T60 a repost run serves only its own company');
  -- حرکت با بچ برای کالای بی‌بچ
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-04-20', jsonb_build_object('value',1,'batch','30a00000-0000-7000-8000-0000000b0001'))$q$,
                'HK_INV_BATCH_NOT_TRACKED', 'T60 a non-batch item moves without batch');
  -- سریال ثبت‌شده و سپس خاموش‌شدن ردیابی پیش از نخستین حرکت: حرکت با سریال رد می‌شود (stock_move_verify)
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, track_serial) VALUES (k('A'), it, 'SNX', 'سریالی موقت', 'stock', k('PCS'), true);
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES (k('A'), it, k('PCS'), 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default) VALUES (k('A'), va, it, 'SNX', true);
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES (k('A'), sn, it, va, 'SNX-1');
  UPDATE catalog.item SET track_serial = false WHERE id = it;
  PERFORM c_err(format($q$WITH m AS (SELECT c_move(jsonb_build_object('company',k('CA'),'wh',k('W1'),'item',%L::uuid,'variant',%L::uuid,'kind','receipt','qty',1,
                                                      'date','2026-07-20','value',1)) AS id)
                         INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) SELECT k('A'), m.id, %L FROM m$q$, it, va, sn),
                'HK_INV_SERIAL_NOT_TRACKED', 'T60 serial moves only for serial-tracked items');
  -- انبارگردانی: درج غیرپیش‌نویس، حذف غیرپیش‌نویس، انبار/تاریخ ثابت پس از آغاز شمارش
  PERFORM c_err($q$INSERT INTO inventory.count_session (tenant_id, company_id, warehouse_id, count_date, status, started_at) VALUES (k('A'), k('CA'), k('W9'), '2026-07-01', 'counting', now())$q$,
                'HK_INV_COUNT_STATE', 'T60 count sessions start as draft');
  INSERT INTO inventory.count_session (tenant_id, id, company_id, warehouse_id, count_date) VALUES (k('A'), s, k('CA'), k('W9'), '2026-07-01');
  UPDATE inventory.count_session SET status = 'counting', started_at = now() WHERE id = s;
  PERFORM c_err(format($q$UPDATE inventory.count_session SET count_date = '2026-07-02' WHERE id = %L$q$, s), 'HK_INV_COUNT_STATE', 'T60 count date fixed once counting starts');
  PERFORM c_err(format($q$DELETE FROM inventory.count_session WHERE id = %L$q$, s), 'HK_INV_COUNT_STATE', 'T60 only draft count sessions are deleted');
  UPDATE inventory.count_session SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون' WHERE id = s;
  -- سرسند ثبت‌شدنی و سفارش و دستهٔ GL
  PERFORM c_err($q$INSERT INTO sales.delivery (tenant_id, company_id, branch_id, doc_date, customer_party_id, warehouse_id, status, number_issued_id, doc_no, posted_at, gl_status)
                  VALUES (k('A'), k('CA'), k('BA'), '2026-07-01', k('C2'), k('W1'), 'posted', c_num(k('CA'), 'sales.delivery', uuidv7()), 'DX', now(), 'not_required')$q$,
                'HK_COMMERCE_DOC_TRANSITION', 'T60 deliveries start as draft');
  PERFORM c_err($q$DELETE FROM sales."order" WHERE status = 'confirmed'$q$, 'HK_COMMERCE_DOC_IMMUTABLE', 'T60 a confirmed sales order cannot be deleted');
  PERFORM c_err($q$DELETE FROM sales.gl_batch WHERE status = 'posted'$q$, 'HK_SALES_BATCH_CLOSED', 'T60 a posted GL batch cannot be deleted');
END $$;

-- ---------- T61 (INV-PCK-01..06، RV-COM-26): بستهٔ صنفی روی جدول‌های rules (فقط وقتی 50_compliance اعمال شده است) ----------
RESET ROLE;
DO $$
DECLARE tp uuid := uuidv7(); m jsonb := '{"format":"hkpack/1","pack":"zz_test","version":"1.0.0"}';
BEGIN
  IF to_regclass('rules.tenant_pack') IS NULL THEN
    RAISE NOTICE 'SKIP T61: rules pack tables (50_compliance.sql) are not in this database';
    RETURN;
  END IF;
  PERFORM c_ctx('A');
  BEGIN
    EXECUTE $q$INSERT INTO rules.industry_pack (code, name_fa, kind, introduced_in) VALUES ('zz_test', 'آزمون', 'industry', '1.0')$q$;
    PERFORM c_err($q$INSERT INTO rules.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version)
                    VALUES ('zz_test', '1.0.0', '{"format":"hkpack/1","pack":"other","version":"1.0.0"}', sha256('m'::bytea), '1.0')$q$,
                  '23514', 'T61 INV-PCK-01 manifest names its own pack/version');
    PERFORM c_err(format($q$INSERT INTO rules.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version, status, published_at)
                    VALUES ('zz_test', '1.0.0', %L, sha256('m'::bytea), '1.0', 'published', now())$q$, m),
                  '23514', 'T61 INV-PCK-02 publishing needs review and a signed HKSB hash');
    EXECUTE format($q$INSERT INTO rules.industry_pack_version (pack_code, version, manifest, manifest_sha256, hksb_sha256, min_app_version, status, published_at, reviewed_by)
                      VALUES ('zz_test', '1.0.0', %L, sha256('m'::bytea), sha256('h'::bytea), '1.0', 'published', now(), 'reviewer')$q$, m);
    EXECUTE format($q$INSERT INTO rules.tenant_pack (tenant_id, id, company_id, pack_code, installed_version, status) VALUES (%L, %L, %L, 'zz_test', '1.0.0', 'active')$q$,
                   k('A'), tp, k('CA'));
    PERFORM c_err(format($q$INSERT INTO rules.tenant_pack (tenant_id, company_id, pack_code, installed_version) VALUES (%L, %L, 'zz_test', '1.0.0')$q$, k('A'), k('CA')),
                  '23505', 'T61 INV-PCK-03 one install per company');
    EXECUTE format($q$INSERT INTO rules.tenant_pack (tenant_id, company_id, pack_code, installed_version) VALUES (%L, NULL, 'zz_test', '1.0.0')$q$, k('A'));
    PERFORM c_err(format($q$INSERT INTO rules.tenant_pack (tenant_id, company_id, pack_code, installed_version) VALUES (%L, NULL, 'zz_test', '1.0.0')$q$, k('A')),
                  '23505', 'T61 INV-PCK-03 one tenant-level install');
    PERFORM c_err(format($q$INSERT INTO rules.tenant_pack (tenant_id, company_id, pack_code, installed_version) VALUES (%L, %L, 'zz_test', '9.9.9')$q$, k('A'), k('CF')),
                  '23503', 'T61 INV-PCK-06 installed version exists');
    EXECUTE format($q$INSERT INTO rules.pack_artifact (tenant_id, tenant_pack_id, module, entity_type, artifact_key, entity_id, installed_version, content_sha256)
                      VALUES (%L, %L, 'sales', 'sales.pricing_rule', 'HAPPY_HOUR', %L, '1.0.0', sha256('a'::bytea))$q$, k('A'), tp, k('CA'));
    PERFORM c_err(format($q$INSERT INTO rules.pack_artifact (tenant_id, tenant_pack_id, module, entity_type, artifact_key, entity_id, installed_version, content_sha256)
                      VALUES (%L, %L, 'sales', 'sales.pricing_rule', 'HAPPY_HOUR2', %L, '1.0.0', sha256('b'::bytea))$q$, k('A'), tp, k('CA')),
                  '23505', 'T61 INV-PCK-04 one managing pack per entity');
    PERFORM c_err(format($q$INSERT INTO rules.pack_artifact (tenant_id, tenant_pack_id, module, entity_type, artifact_key, entity_id, installed_version, content_sha256)
                      VALUES (%L, %L, 'inventory', 'sales.pricing_rule', 'X', uuidv7(), '1.0.0', sha256('c'::bytea))$q$, k('A'), tp),
                  '23514', 'T61 INV-PCK-04 artifact entity belongs to its module');
    EXECUTE format($q$INSERT INTO rules.tenant_pack_event (tenant_id, tenant_pack_id, action, to_version, outcome, plan) VALUES (%L, %L, 'install', '1.0.0', 'succeeded', '{}')$q$, k('A'), tp);
    PERFORM c_err($q$UPDATE rules.tenant_pack_event SET outcome = 'failed'$q$, 'HK_IMMUTABLE|immutable|append', 'T61 INV-PCK-05 pack events are append-only');
    RAISE EXCEPTION USING ERRCODE = 'HKT61', MESSAGE = 'rollback T61';
  EXCEPTION WHEN SQLSTATE 'HKT61' THEN NULL;
  END;
END $$;
SET ROLE hk_app;

-- ---------- T62 (RV-CORE-26): درخواست تأیید فقط مال همین سند و approved در لحظهٔ قطعی‌شدن ----------
DO $$
DECLARE h uuid; h2 uuid; rq uuid := uuidv7(); n uuid; v_req uuid; v_other uuid;
BEGIN
  PERFORM c_ctx('A');
  h := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-05'));
  PERFORM c_line(h, 1, 'SRV', 1, 400000);
  h2 := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-05'));
  v_other := c_approval(k('CA'), 'sales.invoice', h2, true);
  PERFORM c_err(format($q$UPDATE sales.invoice SET approval_request_id = %L WHERE id = %L$q$, v_other, h),
                'invoice_approval_subject_fk', 'T62 RV-CORE-26 a document cannot borrow the approval request of another document');
  PERFORM c_err(format($q$UPDATE sales.invoice SET approval_request_id = %L WHERE id = %L$q$,
                       c_approval(k('CA'), 'sales.order', h, true), h),
                'invoice_approval_subject_fk', 'T62 RV-CORE-26 nor an approval of another subject type for the same id');
  PERFORM c_err(format($q$UPDATE sales.invoice SET approval_subject_type = 'sales.order' WHERE id = %L$q$, h),
                '428C9', 'T62 RV-CORE-26 the subject type is a generated constant');
  v_req := c_approval(k('CA'), 'sales.invoice', h, false);
  UPDATE sales.invoice SET approval_request_id = v_req WHERE id = h;          -- پیش‌نویس می‌تواند درخواست باز داشته باشد
  PERFORM c_err(format($q$SELECT c_post(%L)$q$, h), 'HK_APPROVAL_REQUIRED', 'T62 RV-CORE-26 an invoice with a pending approval request is not posted');
  INSERT INTO core.approval_decision (tenant_id, request_id, step_no, decided_by, decision) VALUES (k('A'), v_req, 1, k('U2'), 'approve');
  UPDATE core.approval_request SET status = 'approved' WHERE id = v_req;
  PERFORM c_post(h);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = h) = 'posted', 'T62 RV-CORE-26 posted once its own request is approved');
  -- درخواست خرید: submitted ← approved فقط با درخواست approved (اگر درخواستی دارد)
  INSERT INTO purchase."order" (tenant_id, id, company_id, branch_id, kind, doc_date, currency) VALUES (k('A'), rq, k('CA'), k('BA'), 'requisition', '2026-07-05', 'IRR');
  n := c_num(k('CA'), 'purchase.requisition', rq);
  v_req := c_approval(k('CA'), 'purchase.order', rq, false);
  UPDATE purchase."order" SET status = 'submitted', number_issued_id = n, doc_no = c_no(n), approval_request_id = v_req WHERE id = rq;
  PERFORM c_err(format($q$UPDATE purchase."order" SET status = 'approved' WHERE id = %L$q$, rq), 'HK_APPROVAL_REQUIRED',
                'T62 RV-CORE-26 a requisition is approved only after its approval request');
  INSERT INTO core.approval_decision (tenant_id, request_id, step_no, decided_by, decision) VALUES (k('A'), v_req, 1, k('U2'), 'approve');
  UPDATE core.approval_request SET status = 'approved' WHERE id = v_req;
  UPDATE purchase."order" SET status = 'approved' WHERE id = rq;
  PERFORM c_err(format($q$UPDATE purchase."order" SET approval_request_id = %L WHERE id = %L$q$, c_approval(k('CA'), 'purchase.order', rq, false), rq),
                'HK_APPROVAL_REQUIRED', 'T62 RV-CORE-26 an approved document cannot swap in a pending request');
END $$;

-- ---------- T63 (RV-X3-09، 07:CR-CMP-25): اشارهٔ فاکتور ثبت‌شده به سند مؤدیان فقط از سند withdrawn به سند تازه جابه‌جا می‌شود ----------
DO $$
DECLARE h uuid; d1 uuid := uuidv7();
BEGIN
  IF to_regclass('tax.invoice') IS NOT NULL THEN
    RAISE NOTICE 'SKIP T63: tax.invoice is installed (the integrated database checks it with fk_invoice__tax_invoice; 99 C7)';
    RETURN;
  END IF;
  PERFORM c_ctx('A');
  h := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-06'));
  PERFORM c_line(h, 1, 'SRV', 1, 500000);
  PERFORM c_post(h);
  UPDATE sales.invoice SET tax_document_id = d1 WHERE id = h;                -- سند مؤدیانی که دیرتر ساخته شد
  PERFORM c_err(format($q$UPDATE sales.invoice SET tax_document_id = uuidv7() WHERE id = %L$q$, h), 'HK_SALES_TAX_DOC_RELINK',
                'T63 RV-X3-09 a live tax document is not replaced');
  PERFORM c_err(format($q$UPDATE sales.invoice SET tax_document_id = NULL WHERE id = %L$q$, h), 'HK_SALES_TAX_DOC_RELINK',
                'T63 RV-X3-09 the tax document link is never cleared');
  PERFORM c_err(format($q$UPDATE sales.invoice SET notes = 'x' WHERE id = %L$q$, h), 'HK_COMMERCE_DOC_IMMUTABLE',
                'T63 only the tax document link may move on a posted invoice');
END $$;

-- ---------- T64 (D3-6): فاکتور صندوق شمارهٔ دستگاه را دارد؛ شمارهٔ چاپی = شمارهٔ صادرشده ----------
DO $$
DECLARE h uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_inv(jsonb_build_object('channel', 'pos', 'setm', 'cash', 'inty', 2, 'date', '2026-07-07'))$q$,
                'invoice_device_number', 'T64 D3-6 a POS invoice never takes a server number');
  h := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-07'));
  PERFORM c_line(h, 1, 'SRV', 1, 600000);
  PERFORM c_err(format($q$SELECT c_totals(%L);
                         SELECT set_config('c.t64_num', c_num(k('CA'), 'sales.invoice', %L)::text, true);
                         UPDATE sales.invoice SET status = 'posted', number_issued_id = current_setting('c.t64_num')::uuid, doc_no = 'SI-9999',
                                issued_at = now(), posted_at = now(), gl_journal_id = c_sales_jr(%L) WHERE id = %L$q$, h, h, h, h),
                'HK_COMMERCE_NUMBER_LINK', 'T64 D3-6 the printed invoice number is the issued number');
END $$;

-- ---------- T65 (05:CR-C08، RV-MG-26/CR-MG26): گارانتی از v_sku (مبنا و ضامن)، فعال‌سازی، تاریخچهٔ سریال مهاجرت ----------
DO $$
DECLARE r uuid; i uuid; r2 uuid; v_hist uuid := '30a00000-0000-7000-8000-0000000e0a09'; v_hist2 uuid := '30a00000-0000-7000-8000-0000000e0a10';
        v_qty numeric;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES
    (k('A'), '30a00000-0000-7000-8000-0000000e0a01', k('I.AC'), k('V.AC'), 'AC001'),
    (k('A'), '30a00000-0000-7000-8000-0000000e0a02', k('I.AC'), k('V.AC'), 'AC002');
  r := c_mv('CA','W1','AC','receipt',2,'2026-05-18','{"value":60000000}');
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES
    (k('A'), r, '30a00000-0000-7000-8000-0000000e0a01'), (k('A'), r, '30a00000-0000-7000-8000-0000000e0a02');
  i := c_mv('CA','W1','AC','sale_issue',-1,'2026-05-20', jsonb_build_object('party', k('C1')));
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), i, '30a00000-0000-7000-8000-0000000e0a01');
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT status = 'out' AND sold_to_party_id = k('C1') AND warranty_start IS NULL AND warranty_end IS NULL
                       AND warranty_provider_party_id = k('S1')
                  FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0a01'),
               'T65 CR-C08 an activation-based warranty waits for activation; the provider comes from catalog.v_sku');
  PERFORM c_ok((SELECT warranty_provider_party_id IS NULL AND warranty_start IS NOT NULL FROM inventory.serial WHERE serial_no = 'SN001'),
               'T65 CR-C08 a sale-date warranty starts at the sale and has no provider when the item names none');
  PERFORM c_err($q$UPDATE inventory.serial SET warranty_start = DATE '2026-05-19', warranty_end = DATE '2026-05-19' + 540
                   WHERE id = '30a00000-0000-7000-8000-0000000e0a01'$q$, 'HK_INV_SERIAL_WARRANTY', 'T65 CR-C08 activation is never before the sale');
  PERFORM c_err($q$UPDATE inventory.serial SET warranty_start = DATE '2026-05-25', warranty_end = DATE '2026-05-25' + 365
                   WHERE id = '30a00000-0000-7000-8000-0000000e0a01'$q$, 'HK_INV_SERIAL_WARRANTY', 'T65 CR-C08 activation keeps the item warranty length');
  PERFORM c_err($q$UPDATE inventory.serial SET warranty_start = DATE '2026-05-25', warranty_end = DATE '2026-05-25' + 540
                   WHERE id = '30a00000-0000-7000-8000-0000000e0a02'$q$, 'HK_INV_SERIAL_WARRANTY', 'T65 CR-C08 only a sold serial is activated');
  UPDATE inventory.serial SET warranty_start = DATE '2026-05-25', warranty_end = DATE '2026-05-25' + 540 WHERE id = '30a00000-0000-7000-8000-0000000e0a01';
  PERFORM c_ok((SELECT warranty_end FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0a01') = DATE '2026-05-25' + 540,
               'T65 CR-C08 activation is recorded on the sold serial');
  PERFORM c_err($q$UPDATE inventory.serial SET warranty_start = DATE '2026-05-26', warranty_end = DATE '2026-05-26' + 540
                   WHERE id = '30a00000-0000-7000-8000-0000000e0a01'$q$, 'HK_INV_SERIAL_WARRANTY', 'T65 CR-C08 a warranty is activated once');
  PERFORM c_err($q$UPDATE inventory.serial SET warranty_end = warranty_end + 10 WHERE serial_no = 'SN001'$q$, 'HK_INV_SERIAL_WARRANTY',
                'T65 CR-C08 a sale-date warranty is fixed by the sale');
  -- تاریخچهٔ مهاجرت (CR-MG26): سریال فروخته‌شده در نرم‌افزار قبلی، بی‌حرکت و بی‌GL
  SELECT coalesce(sum(qty_base), 0) INTO v_qty FROM inventory.stock_move WHERE variant_id = k('V.AC');
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no, status, company_id, sold_to_party_id, warranty_start, warranty_end,
                                warranty_provider_party_id, origin, history_sale_date, history_ref)
  VALUES (k('A'), v_hist, k('I.AC'), k('V.AC'), 'AC-OLD-9', 'out', k('CA'), k('C1'), DATE '2025-02-01', DATE '2025-02-01' + 540, k('S1'),
          'migration', DATE '2025-01-28', 'HOLOO-F-1203'),
         (k('A'), v_hist2, k('I.AC'), k('V.AC'), 'AC-OLD-10', 'out', k('CA'), k('C1'), NULL, NULL, k('S1'), 'migration', DATE '2025-03-01', 'HOLOO-F-1301');
  PERFORM c_ok((SELECT coalesce(sum(qty_base), 0) FROM inventory.stock_move WHERE variant_id = k('V.AC')) = v_qty
               AND NOT EXISTS (SELECT 1 FROM inventory.serial_move WHERE serial_id IN (v_hist, v_hist2)),
               'T65 CR-MG26 serial history adds no stock move and no GL');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no, status, company_id, warehouse_id, origin, history_sale_date)
                   VALUES (k('A'), k('I.AC'), k('V.AC'), 'AC-OLD-11', 'in_stock', k('CA'), k('W1'), 'migration', DATE '2025-01-01')$q$,
                'HK_INV_SERIAL_STATE', 'T65 CR-MG26 migrated history is a sold serial, never stock (stock comes from the opening)');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no, status, company_id, origin)
                   VALUES (k('A'), k('I.AC'), k('V.AC'), 'AC-OLD-12', 'out', k('CA'), 'migration')$q$,
                'serial_history_shape', 'T65 CR-MG26 migrated history keeps its sale date');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no, status, company_id, sold_to_party_id)
                   VALUES (k('A'), k('I.AC'), k('V.AC'), 'AC-NEW-1', 'out', k('CA'), k('C1'))$q$,
                'HK_INV_SERIAL_STATE', 'T65 CR-MG26 a native serial is sold only through a sale move');
  PERFORM c_err($q$INSERT INTO inventory.serial (tenant_id, item_id, variant_id, serial_no, status, company_id, sold_to_party_id, origin, history_sale_date)
                   VALUES (k('A'), k('I.AC'), k('V.AC'), 'AC-OLD-13', 'out', k('CA'), k('M2'), 'migration', DATE '2025-01-01')$q$,
                'HK_PARTY_MERGED', 'T65 CR-MG26 the history buyer is never a merged party');
  -- فعال‌سازی گارانتی سریال تاریخچه که مبدأ تاریخ آغاز نداشت
  UPDATE inventory.serial SET warranty_start = DATE '2025-03-05', warranty_end = DATE '2025-03-05' + 540 WHERE id = v_hist2;
  -- برگشت کالا (ورود سریال فروخته‌شده) ← دیگر قابل حذف نیست؛ ردیف بی‌حرکت با cancel_serial_history حذف می‌شود
  r2 := c_mv('CA','W1','AC','receipt',1,'2026-05-22','{"value":100}');
  INSERT INTO inventory.serial_move (tenant_id, move_id, serial_id) VALUES (k('A'), r2, v_hist2);
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_err(format($q$DELETE FROM inventory.serial WHERE id = %L$q$, v_hist2), 'HK_INV_SERIAL_IMMUTABLE|23503',
                'T65 CR-MG26 a migrated serial that has moved since is not removed');
  PERFORM c_err($q$DELETE FROM inventory.serial WHERE id = '30a00000-0000-7000-8000-0000000e0a02'$q$, 'HK_INV_SERIAL_IMMUTABLE',
                'T65 CR-MG26 native serials are never deleted');
  DELETE FROM inventory.serial WHERE id = v_hist;
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.serial WHERE id = v_hist), 'T65 CR-MG26 cancel_serial_history removes an unmoved history row');
END $$;

-- ---------- T66 (RV-X3-05، RV-ARCH-11، RV-IT2-03، 05:CR-C17): مدل‌های چاپ، مجوزهای بسته، کلید حق سرویس ----------
DO $$
DECLARE t uuid := uuidv7(); t2 uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT module = 'sales' AND allowed_papers = '{a4,a5}' AND read_permission = 'sales.invoice.read'
                  FROM core.print_model WHERE code = 'sales.invoice'), 'T66 RV-X3-05 sales publishes the A4/A5 invoice print model');
  PERFORM c_ok((SELECT module = 'inventory' AND 'card' = ANY (allowed_papers) FROM core.print_model WHERE code = 'inventory.warranty_card'),
               'T66 RV-X3-05 inventory publishes the warranty card print model');
  PERFORM c_ok(EXISTS (SELECT 1 FROM core.print_template_def WHERE code = 'sales.invoice.official_a4' AND model_code = 'sales.invoice'
                         AND is_official AND rules_param_key = 'tax.moadian.instruction_version'),
               'T66 RV-X3-05 the official e-invoice layout is keyed by a rules parameter');
  -- قالب بستهٔ صنفی (reports.print_templates ← core.print_template با source='pack')
  INSERT INTO core.print_template (tenant_id, id, company_id, model_code, code, name, paper, source, base_def_code, status)
  VALUES (k('A'), t, k('CA'), 'sales.invoice', 'cafe.invoice_a5', 'فاکتور کافه', 'a5', 'pack', 'sales.invoice.store_a5', 'active');
  PERFORM c_err($q$INSERT INTO core.print_template (tenant_id, company_id, model_code, code, name, paper, source, base_def_code)
                   VALUES (k('A'), k('CA'), 'sales.invoice', 'cafe.invoice_80', 'رسید', 'receipt_80', 'pack', 'sales.invoice.store_a5')$q$,
                'HK_PRINT_PAPER', 'T66 RV-X3-05 a sales invoice is not printed on a receipt roll');
  PERFORM c_err($q$INSERT INTO core.print_template (tenant_id, company_id, model_code, code, name, paper, source, base_def_code)
                   VALUES (k('A'), k('CA'), 'inventory.warranty_card', 'el.card', 'کارت', 'card', 'pack', 'sales.invoice.store_a5')$q$,
                'HK_PRINT_MODEL', 'T66 RV-X3-05 a pack template keeps its base layout''s model');
  INSERT INTO core.print_template (tenant_id, id, company_id, model_code, code, name, paper, source, base_def_code, status)
  VALUES (k('A'), t2, k('CA'), 'sales.invoice', 'official.a4', 'صورتحساب رسمی', 'a4', 'system', 'sales.invoice.official_a4', 'active');
  PERFORM c_err(format($q$INSERT INTO core.print_template_version (tenant_id, template_id, version_no, body, body_sha256)
                          VALUES (k('A'), %L, 1, '<p>x</p>', sha256('x'::bytea))$q$, t2),
                'HK_PRINT_OFFICIAL', 'T66 RV-X3-05 tenants do not version the official layout');
  PERFORM c_ok((SELECT count(*) FROM core.permission WHERE code IN ('packs.pack.read','packs.pack.manage') AND module = 'packs') = 2,
               'T66 RV-ARCH-11 pack permissions are registered');
  PERFORM c_ok((SELECT (owner_module, expected_account_types, is_required, name_fa, introduced_in)
                       = ('sales'::text, '{income}'::text[], false, 'حق سرویس (رستوران)'::text, '1.0'::text)
                  FROM ledger.posting_key WHERE key = 'sales.service_charge'), 'T66 RV-IT2-03 sales.service_charge has the agreed definition');
  PERFORM c_ok((SELECT string_agg(posting_key || '=' || account_code, ',' ORDER BY posting_key) FROM ledger.coa_template_posting_rule
                 WHERE template_code = 'ir.general' AND template_version = 1
                   AND posting_key IN ('sales.service_charge','sales.installment_unearned','sales.installment_income'))
               = 'sales.installment_income=6106,sales.installment_unearned=3302,sales.service_charge=6105',
               'T66 CR-C17 ir.general maps the service charge and installment keys (ledger-owned, D3-7)');
  -- D3-7: شرکت تازه با سرفصل پیش‌فرض برای هیچ کلید جریان‌های این بخش «کار راه‌اندازی» ندارد (SalesInvoiceService و دیگران پیش از
  -- شروع عملیات همین ledger.mapping_gaps را از راه MappingService.readiness می‌پرسند؛ ثبت هرگز با نبود نگاشت شکست نمی‌خورد)
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM ledger.mapping_gaps(k('CA'), DATE '2026-05-01',
                             (SELECT array_agg(key) FROM ledger.posting_key WHERE owner_module IN ('inventory','sales','purchase'))
                             || ARRAY['tax.vat_payable','tax.vat_receivable','tax.other_tax_payable','tax.levy_payable','sales.receivable',
                                      'purchase.payable','inventory.asset','inventory.cogs','inventory.adjustment','inventory.goods_in_transit',
                                      'sales.revenue','sales.returns','sales.discount'], NULL)),
               'T66 D3-7 the default chart maps every posting key of the commerce flows (no setup task on a fresh company)');
END $$;

-- ---------- T67 (RV-MD-10): سطرهای درآمد به تفکیک ویژگی کالا؛ راستی‌آزمایی مبالغ به تفکیک کلید ----------
DO $$
DECLARE h uuid; n uuid; j uuid;
BEGIN
  PERFORM c_ctx('A');
  h := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-08'));
  PERFORM c_line(h, 1, 'SRV', 1, 1000000);
  PERFORM c_line(h, 2, 'SRV', 2, 1000000);
  PERFORM c_totals(h);
  n := c_num(k('CA'), 'sales.invoice', h);
  -- دو سطر sales.revenue (در تولید با attributes سطر و حساب جدا) + دریافتنی و مالیات؛ Σ هر کلید = مبلغ فاکتور
  j := c_jr(k('CA'), '2026-07-08', 'sales', 'sales.invoice', h, 'post', jsonb_build_array(
         jsonb_build_object('key','sales.receivable','dr',3300000,'party',k('C2')),
         jsonb_build_object('key','sales.revenue','cr',1000000), jsonb_build_object('key','sales.revenue','cr',2000000),
         jsonb_build_object('key','tax.vat_payable','cr',300000)));
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n, doc_no = c_no(n), issued_at = now(), posted_at = now(), gl_journal_id = j
   WHERE id = h;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
  PERFORM c_ok((SELECT count(*) FROM ledger.journal_line WHERE journal_id = j AND posting_key = 'sales.revenue') = 2,
               'T67 RV-MD-10 revenue split per item attributes passes the per-key amount check');
END $$;

-- =====================================================================
-- بخش ۳: جداسازی مستأجر و نقش فقط‌خواندنی
-- =====================================================================
-- ---------- T90 (INV-COM-01/02/05): مستأجر B هیچ دادهٔ A را نمی‌بیند و به آن ارجاع نمی‌دهد ----------
DO $$
DECLARE n bigint; v_pool uuid; v_move uuid;
BEGIN
  PERFORM c_ctx('A');
  SELECT id INTO v_pool FROM inventory.cost_pool LIMIT 1;
  SELECT id INTO v_move FROM inventory.stock_move WHERE move_kind = 'receipt' AND valuation_rule = 'input' LIMIT 1;
  PERFORM set_config('hk.test_pool', v_pool::text, false);
  PERFORM set_config('hk.test_move', v_move::text, false);
END $$;
DO $$
DECLARE n bigint; v int;
BEGIN
  PERFORM c_ctx('B');
  SELECT count(*) INTO n FROM (
    SELECT id FROM inventory.company_policy WHERE company_id <> k('CB') UNION ALL SELECT id FROM inventory.warehouse UNION ALL SELECT id FROM inventory.stock_move
    UNION ALL SELECT id FROM inventory.valuation_layer UNION ALL SELECT id FROM inventory.cost_pool UNION ALL SELECT id FROM inventory.fifo_layer
    UNION ALL SELECT id FROM inventory.stock_balance UNION ALL SELECT id FROM inventory.serial UNION ALL SELECT id FROM inventory.serial_move
    UNION ALL SELECT id FROM inventory.batch UNION ALL SELECT id FROM inventory.stock_doc UNION ALL SELECT id FROM inventory.count_session
    UNION ALL SELECT id FROM inventory.stock_exception UNION ALL SELECT id FROM inventory.repost_run UNION ALL SELECT id FROM inventory.periodic_close
    UNION ALL SELECT id FROM inventory.tracking_bundle
    UNION ALL SELECT id FROM sales.invoice UNION ALL SELECT id FROM sales.invoice_line UNION ALL SELECT id FROM sales.invoice_line_discount
    UNION ALL SELECT id FROM sales."order" UNION ALL SELECT id FROM sales.pricing_rule UNION ALL SELECT id FROM sales.credit_check
    UNION ALL SELECT id FROM sales.delivery UNION ALL SELECT id FROM sales.commission_entry UNION ALL SELECT id FROM sales.gl_batch
    UNION ALL SELECT id FROM purchase.invoice UNION ALL SELECT id FROM purchase.receipt UNION ALL SELECT id FROM purchase."order"
    UNION ALL SELECT id FROM purchase.invoice_charge UNION ALL SELECT id FROM purchase.moadian_inbox_invoice UNION ALL SELECT id FROM purchase.cost_allocation) x;
  PERFORM c_ok(n = 0, 'T90 tenant B sees nothing of tenant A');
  PERFORM c_ok((SELECT count(*) FROM inventory.v_move_value) = 0 AND (SELECT count(*) FROM inventory.v_kardex) = 0
               AND (SELECT count(*) FROM inventory.v_stock_on_hand) = 0 AND (SELECT count(*) FROM sales.v_invoice_current) = 0
               AND (SELECT count(*) FROM sales.v_invoice_line_margin) = 0 AND (SELECT count(*) FROM purchase.v_receipt_line_unbilled) = 0,
               'T90 views are security_invoker');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.ledger_subledger_stock(k('CF'), '2026-12-31')), 'T90 subledger function respects RLS');
  PERFORM c_err(format($q$WITH r AS (INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date)
                                     VALUES (k('B'), k('CB'), 'manual', '2026-05-01') RETURNING id)
                         SELECT inventory.repost_pool(%L, r.id, %L) FROM r$q$, current_setting('hk.test_pool'), '2026-05-01'), 'HK_INV_POOL_NOT_FOUND',
                'T90 definer repost cannot reach another tenant''s pool');
  PERFORM c_err(format('SELECT inventory.verify_pool_replay(%L)', current_setting('hk.test_pool')), 'HK_INV_POOL_NOT_FOUND', 'T90 definer verify cannot reach another tenant');
  PERFORM c_err(format($q$SELECT inventory.add_cost_adjustment(%L, 10, 'landed_cost', 'purchase', 'purchase.invoice', uuidv7(), NULL)$q$, current_setting('hk.test_move')),
                'HK_INV_MOVE_NOT_FOUND', 'T90 definer adjustment cannot reach another tenant');
  PERFORM c_err(format('SELECT inventory.create_checkpoint(%L)', current_setting('hk.test_pool')), 'HK_INV_CHECKPOINT_STATE', 'T90 checkpoint cannot reach another tenant');
  PERFORM c_err($q$SELECT inventory.rebuild_derived(k('CA'))$q$, 'HK_INV_COMPANY_NOT_FOUND', 'T90 rebuild cannot reach another tenant''s company');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name) VALUES (k('A'), k('CA'), k('BA'), 'EV', 'نفوذ')$q$,
                '42501', 'T90 cannot write rows of another tenant');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name) VALUES (k('B'), k('CB'), k('BA'), 'EV', 'نفوذ')$q$,
                '23503', 'T90 cannot reference another tenant''s branch');
  INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name) VALUES (k('B'), '30b00000-0000-7000-8000-00000000d001', k('CB'), k('BB'), 'W1', 'انبار ب');
  PERFORM c_err($q$SELECT c_move(jsonb_build_object('company',k('CB'),'wh','30b00000-0000-7000-8000-00000000d001','item',k('I.X'),'variant',k('V.X'),
                    'kind','receipt','qty',1,'date','2026-04-01','value',1,'no_acct',true))$q$, 'HK_INV_SKU_NOT_FOUND', 'T90 cannot move another tenant''s SKU');
  PERFORM c_err($q$INSERT INTO sales.invoice (tenant_id, company_id, branch_id, doc_kind, doc_date, original_invoice_id, customer_party_id, currency, currency_minor, stock_mode)
                  VALUES (k('B'), k('CB'), k('BB'), 'return', '2026-05-20', '30a00000-0000-7000-8000-0000000f0201', k('C2'), 'IRR', 0, 'none')$q$,
                '23503', 'T90 cannot return another tenant''s invoice');
  UPDATE sales.invoice SET notes = 'hacked' WHERE id = '30a00000-0000-7000-8000-0000000f0201';
  GET DIAGNOSTICS v = ROW_COUNT;
  PERFORM c_ok(v = 0, 'T90 cross-tenant update affects no rows');
END $$;
DO $$
BEGIN
  PERFORM c_ctx('');
  PERFORM c_err($q$SELECT inventory.pool_acquire(uuidv7(), uuidv7(), uuidv7(), NULL, '2026-04-01')$q$, 'HK_TENANT_CONTEXT_MISSING', 'T90 no tenant context: engine refuses');
  PERFORM c_err($q$SELECT inventory.rebuild_derived(uuidv7())$q$, 'HK_TENANT_CONTEXT_MISSING', 'T90 no tenant context: rebuild refuses');
  PERFORM c_ok((SELECT count(*) FROM inventory.stock_move) = 0 AND (SELECT count(*) FROM sales.invoice) = 0, 'T90 no tenant context sees nothing');
END $$;

-- ---------- T91 (INV-COM-03): کاتالوگ‌ها و lint امنیتی ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT count(*) FROM ledger.posting_key WHERE key IN ('purchase.grni','purchase.price_difference','inventory.waste','sales.commission_payable')) = 4,
               'T91 posting keys registered');
  -- ۴۹ + ۷ مجوز امانی (D4-3: inventory.consignment.read/manage/post/cancel، purchase.consignment.settle/cancel، sales.consignee_report.post)
  PERFORM c_ok((SELECT count(*) FROM core.permission WHERE module IN ('inventory','sales','purchase')) = 56, 'T91 permissions registered (56)');
  PERFORM c_ok(EXISTS (SELECT 1 FROM ledger.posting_key WHERE key = 'sales.service_charge' AND owner_module = 'sales'), 'T91 sales.service_charge registered (CR-T07)');
  -- نام رویداد = نام منتشرشدهٔ مالک (fan-out تطبیق دقیق دارد؛ RV-LEDGER-10، RV-TP-14)
  PERFORM c_ok(EXISTS (SELECT 1 FROM core.event_subscription WHERE event_type = 'ledger.fiscal_year.closed' AND subscriber = 'inventory.year_close')
               AND NOT EXISTS (SELECT 1 FROM core.event_subscription WHERE event_type = 'ledger.year.closed' AND subscriber LIKE 'inventory.%')
               AND EXISTS (SELECT 1 FROM core.event_subscription WHERE event_type = 'pos.order.line_wasted' AND subscriber = 'inventory.pos_waste'),
               'T91 inventory subscribes to the published event names');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM core.security_lint() WHERE object ~ '^(inventory|sales|purchase)\.'), 'T91 security lint clean for commerce');
  PERFORM c_err($q$INSERT INTO ledger.posting_key (key, owner_module, name_fa, introduced_in) VALUES ('sales.x', 'sales', 'x', 't')$q$, '42501', 'T91 catalogs are read-only');
END $$;
RESET ROLE;

-- ---------- T92 (INV-COM-04): نقش فقط‌خواندنی ----------
SET ROLE hk_readonly;
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT count(*) FROM inventory.stock_move) > 10 AND (SELECT count(*) FROM sales.invoice) > 1 AND (SELECT count(*) FROM purchase.invoice) > 1,
               'T92 readonly can read');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name) VALUES (k('A'), k('CA'), k('BA'), 'RO', 'فقط‌خواندنی')$q$,
                '42501', 'T92 readonly cannot write');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','receipt',1,'2026-05-01','{"value":1}')$q$, '42501', 'T92 readonly cannot post stock');
END $$;
RESET ROLE;

-- ---------- T93 (INV-INV-39): دست‌کاری لایه با superuser کشف می‌شود (ROLLBACK) ----------
BEGIN;
SELECT set_config('app.tenant_id', '30a00000-0000-7000-8000-000000000001', true) \g /dev/null
ALTER TABLE inventory.valuation_layer DISABLE TRIGGER trg_immutable;
UPDATE inventory.valuation_layer SET value = value - 7
 WHERE id = (SELECT l.id FROM inventory.valuation_layer l JOIN inventory.stock_move m ON m.id = l.move_id
              WHERE m.company_id = '30a00000-0000-7000-8000-0000000000c2' AND l.layer_kind = 'initial' AND l.is_derived ORDER BY m.posting_seq LIMIT 1);
DO $$
DECLARE v_msg text;
BEGIN
  BEGIN
    PERFORM inventory.rebuild_derived('30a00000-0000-7000-8000-0000000000c2');
    RAISE EXCEPTION 'TEST FAILED: T93 tampered derived layer not detected';
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT;
    IF v_msg NOT LIKE 'HK_INV_REBUILD_MISMATCH%' THEN RAISE; END IF;
  END;
END $$;
ROLLBACK;

-- ---------- T94 (RV-COM-15): همروندی واقعی — فاکتوری که هم‌زمان با ثبت دسته به آن می‌پیوندد رد می‌شود (dblink) ----------
-- نشست ۱ دسته را ثبت می‌کند و تراکنشش باز است؛ نشست ۲ فاکتور دسته‌ای را commit می‌کند و باید روی FOR SHARE منتظر بماند؛ پس از commit
-- نشست ۱، نشست ۲ وضعیت posted را می‌بیند و با HK_SALES_BATCH_CLOSED رد می‌شود (پیش از رفع، هر دو commit می‌شدند).
RESET ROLE;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'dblink') THEN
    CREATE SCHEMA IF NOT EXISTS t94;
    CREATE EXTENSION IF NOT EXISTS dblink SCHEMA t94;
  ELSE
    RAISE NOTICE 'SKIP T94: the contrib extension dblink is not installed';
  END IF;
END $$;
SET ROLE hk_app;
DO $$
DECLARE b uuid := '30a00000-0000-7000-8000-0000000fb001'; i uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO sales.gl_batch (tenant_id, id, company_id, branch_id, batch_date, source_kind) VALUES (k('A'), b, k('CA'), k('BA'), '2026-06-20', 'pos_shift');
  i := c_inv(jsonb_build_object('gl_mode', 'batched', 'batch', b, 'setm', 'cash', 'inty', 2, 'date', '2026-06-20'));
  PERFORM c_line(i, 1, 'SRV', 1, 1000);
  PERFORM c_post(i);
END $$;
RESET ROLE;
DO $$
DECLARE v_pid int; v_res text; v_err text; v_conn text := format('dbname=%s user=%s host=%s port=%s', current_database(), current_user,
                                                   split_part(current_setting('unix_socket_directories'), ',', 1), current_setting('port'));
        v_blocked boolean := false;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM t94.dblink_connect('s1', v_conn);
  PERFORM t94.dblink_connect('s2', v_conn);
  PERFORM t94.dblink_exec('s1', 'SET ROLE hk_app');
  PERFORM t94.dblink_exec('s2', 'SET ROLE hk_app');
  PERFORM t94.dblink_exec('s1', 'BEGIN');
  PERFORM 1 FROM t94.dblink('s1', $q$SELECT 1 FROM (SELECT c_ctx('A')) x$q$) AS x(v int);
  PERFORM t94.dblink_exec('s1', $q$UPDATE sales.gl_batch SET status = 'posted', posted_at = now(),
                                    gl_journal_id = c_jr(k('CA'), '2026-06-20', 'sales', 'sales.gl_batch', '30a00000-0000-7000-8000-0000000fb001', 'post',
                                      jsonb_build_array(jsonb_build_object('key','sales.receivable','dr',1100,'party',k('C2')),
                                                        jsonb_build_object('key','sales.revenue','cr',1000), jsonb_build_object('key','tax.vat_payable','cr',100)))
                                  WHERE id = '30a00000-0000-7000-8000-0000000fb001'$q$);
  PERFORM t94.dblink_exec('s2', 'BEGIN');
  PERFORM 1 FROM t94.dblink('s2', $q$SELECT 1 FROM (SELECT c_ctx('A')) x$q$) AS x(v int);
  SELECT x.pid INTO v_pid FROM t94.dblink('s2', 'SELECT pg_backend_pid()') AS x(pid int);
  PERFORM 1 FROM t94.dblink('s2', $q$SELECT 1 FROM (SELECT c_post(i.id) FROM (SELECT c_inv(jsonb_build_object('gl_mode','batched','batch','30a00000-0000-7000-8000-0000000fb001'::uuid,
                                     'setm','cash','inty',2,'date','2026-06-20')) AS id) i, LATERAL (SELECT c_line(i.id, 1, 'SRV', 1, 5000000)) l) z$q$) AS x(v int);
  PERFORM t94.dblink_send_query('s2', 'COMMIT');
  FOR n IN 1..200 LOOP
    IF EXISTS (SELECT 1 FROM pg_locks WHERE pid = v_pid AND NOT granted) THEN v_blocked := true; EXIT; END IF;
    PERFORM pg_sleep(0.02);
  END LOOP;
  PERFORM c_ok(v_blocked, 'T94 the joining invoice waits for the batch being posted (FOR SHARE vs the posting UPDATE)');
  PERFORM t94.dblink_exec('s1', 'COMMIT');
  SELECT x.v INTO v_res FROM t94.dblink_get_result('s2', false) AS x(v text);
  v_err := t94.dblink_error_message('s2');
  PERFORM 1 FROM t94.dblink_get_result('s2', false) AS x(v text);
  PERFORM t94.dblink_disconnect('s1');
  PERFORM t94.dblink_disconnect('s2');
  PERFORM c_ok(v_err LIKE '%HK_SALES_BATCH_CLOSED%', 'T94 the late invoice is rejected instead of escaping the batch journal: ' || coalesce(v_err, '<null>'));
  PERFORM set_config('app.tenant_id', '30a00000-0000-7000-8000-000000000001', true);
  PERFORM c_ok((SELECT count(*) FROM sales.invoice WHERE gl_batch_id = '30a00000-0000-7000-8000-0000000fb001') = 1
               AND (SELECT status FROM sales.gl_batch WHERE id = '30a00000-0000-7000-8000-0000000fb001') = 'posted',
               'T94 the posted batch holds exactly the invoices its journal covers');
END $$;

-- ---------- T95 (D-C16، 05:CR-C25): فرمول برگشت با بردار مشترک دستگاه صندوق، پایتون و پایگاه داده ----------
-- sales.return_discount_share همان فرمولی است که sales.invoice_verify برای HK_SALES_RETURN_DISCOUNT به کار می‌برد؛ ناخالص، خالص و
-- مالیات هر بردار با قیدهای سطر (trunc(q × fee) و trunc(خالص × نرخ / 100)) هم‌خوان است. جمع سهم‌های یک دنبالهٔ کامل = تخفیف کل.
\if :{?pricing_returns_file}
\else
  \set pricing_returns_file docs/design/sql/tests/pricing_returns_v1.json
\endif
\set pricing_returns `cat :pricing_returns_file`
RESET ROLE;
CREATE TEMP TABLE t95_vec AS
  SELECT * FROM jsonb_to_recordset((:'pricing_returns')::jsonb -> 'vectors')
    AS x(id text, discount_total numeric, sold_qty numeric, prev_returned_qty numeric, return_qty numeric, minor_unit smallint,
         unit_fee numeric, vat_rate numeric, expected_discount_share numeric, expected_gross numeric, expected_net numeric, expected_vat numeric);
DO $$
DECLARE r record; v_share numeric; v_gross numeric; v_net numeric; v_vat numeric;
BEGIN
  PERFORM c_ok((SELECT count(*) FROM t95_vec) >= 10, 'T95 CR-C25 return vectors loaded');
  FOR r IN SELECT * FROM t95_vec LOOP
    v_share := sales.return_discount_share(r.discount_total, r.sold_qty, r.prev_returned_qty, r.return_qty, r.minor_unit);
    v_gross := trunc(r.return_qty * r.unit_fee, r.minor_unit);
    v_net := v_gross - v_share;
    v_vat := trunc(v_net * r.vat_rate / 100, r.minor_unit);
    PERFORM c_ok(v_share = r.expected_discount_share AND v_gross = r.expected_gross AND v_net = r.expected_net AND v_vat = r.expected_vat,
                 format('T95 CR-C25 return vector %s (share %s/%s, gross %s/%s, net %s/%s, vat %s/%s)', r.id, v_share, r.expected_discount_share,
                        v_gross, r.expected_gross, v_net, r.expected_net, v_vat, r.expected_vat));
  END LOOP;
  -- دنبالهٔ ۱+۱+۱ از ۳ (تخفیف ۱۰۰۰): ۳۳۳ + ۳۳۳ + ۳۳۴ = ۱۰۰۰؛ آخرین برگشت باقی‌مانده را می‌گیرد
  PERFORM c_ok(sales.return_discount_share(1000, 3, 0, 1, 0::smallint) + sales.return_discount_share(1000, 3, 1, 1, 0::smallint)
               + sales.return_discount_share(1000, 3, 2, 1, 0::smallint) = 1000
               AND sales.return_discount_share(1000, 3, 2, 1, 0::smallint) = 334,
               'T95 CR-C25 the shares of a complete return sequence add up to the line discount (last return takes the remainder)');
  PERFORM c_ok(pg_get_functiondef('sales.invoice_verify()'::regprocedure) LIKE '%sales.return_discount_share(%',
               'T95 CR-C25 sales.invoice_verify checks returns with the shared formula');
  -- مقایسهٔ مبلغ GL با سند فقط از ویوی منتشرشدهٔ ledger (قرارداد ۰۳؛ RV-IT2-09)
  PERFORM c_ok(pg_get_functiondef('inventory.assert_gl_amounts(uuid, jsonb, numeric)'::regprocedure) LIKE '%ledger.v_journal_line%'
               AND pg_get_functiondef('inventory.assert_gl_amounts(uuid, jsonb, numeric)'::regprocedure) NOT LIKE '%ledger.journal_line %',
               'T95 inventory.assert_gl_amounts reads only the published ledger.v_journal_line');
END $$;

-- =====================================================================
-- بخش ۴: امانی — کالای امانی نزد ما و نزد دیگران (تصمیم مالک D4-3؛ ۰۵ §۵-۱۸، INV-CSG-01..21): T96..T107 (و یافته‌های بازبینی: T108..T115)
--   fixture (postgres): کالاهای SH (کفش؛ هم خود فروشگاه هم امانی)، CO (کت؛ فقط امانی، حق‌العملی)، PH (گوشی سریالی امانی)؛
--   امانت‌گذار CS1 (خرید-فروش) و CS2 (حق‌العملی)، امانت‌گیر CE1 با انبار امانت‌گیر WC؛ سری شمارهٔ اسناد امانی.
--   قراردادها (hk_app): AGP (CS1، بهای توافقی، انتظامی، کسری با فروشگاه)، AGC (CS1، ۲۰٪ کمیسیون، کسری با مالک، برگشت پایان دوره)،
--   AGA (CS2، حق‌العملی ۱۵٪)، AGO (خروجی به CE1، انبار WC).
-- =====================================================================
RESET ROLE;
INSERT INTO public.c_key VALUES
  ('I.SH','30a00000-0000-7000-8000-00000000c5a1'), ('V.SH','30a00000-0000-7000-8000-00000000c5b1'),
  ('I.CO','30a00000-0000-7000-8000-00000000c5a2'), ('V.CO','30a00000-0000-7000-8000-00000000c5b2'),
  ('I.PH','30a00000-0000-7000-8000-00000000c5a3'), ('V.PH','30a00000-0000-7000-8000-00000000c5b3'),
  ('CS1','30a00000-0000-7000-8000-00000000a501'), ('CS2','30a00000-0000-7000-8000-00000000a502'),
  ('CE1','30a00000-0000-7000-8000-00000000a503'), ('WC','30a00000-0000-7000-8000-00000000d0c1'),
  ('AGP','30a00000-0000-7000-8000-00000000c601'), ('AGC','30a00000-0000-7000-8000-00000000c602'),
  ('AGA','30a00000-0000-7000-8000-00000000c603'), ('AGO','30a00000-0000-7000-8000-00000000c604'),
  ('AGD','30a00000-0000-7000-8000-00000000c605'),
  ('I.CO2','30a00000-0000-7000-8000-00000000c5a4'), ('V.CO2','30a00000-0000-7000-8000-00000000c5b4')
ON CONFLICT DO NOTHING;
DO $$
DECLARE t uuid := public.k('A');
BEGIN
  PERFORM public.c_ctx('A');
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, posting_group_id, sstid, sstid_kind, track_serial) VALUES
    (t, public.k('I.SH'), 'SH', 'کفش امانی', 'stock', public.k('PCS'), '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general', false),
    (t, public.k('I.CO'), 'CO', 'کت حق‌العملی', 'stock', public.k('PCS'), '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general', false),
    (t, public.k('I.PH'), 'PH', 'گوشی امانی', 'stock', public.k('PCS'), '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general', true),
    (t, public.k('I.CO2'), 'CO2', 'مانتو فقط امانی', 'stock', public.k('PCS'), '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general', false);
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES
    (t, public.k('I.SH'), public.k('PCS'), 1, true), (t, public.k('I.CO'), public.k('PCS'), 1, true), (t, public.k('I.PH'), public.k('PCS'), 1, true),
    (t, public.k('I.CO2'), public.k('PCS'), 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default, consignment_policy) VALUES
    (t, public.k('V.SH'), public.k('I.SH'), 'SH', true, 'allowed'),
    (t, public.k('V.CO'), public.k('I.CO'), 'CO', true, 'consigned_only'),
    (t, public.k('V.PH'), public.k('I.PH'), 'PH', true, 'allowed'),
    (t, public.k('V.CO2'), public.k('I.CO2'), 'CO2', true, 'consigned_only');
  INSERT INTO parties.party (tenant_id, id, code, person_type, name) VALUES
    (t, public.k('CS1'), 'CS1', 'legal', 'تولیدی کفش امانت‌گذار'), (t, public.k('CS2'), 'CS2', 'legal', 'پوشاک حق‌العملی'),
    (t, public.k('CE1'), 'CE1', 'legal', 'فروشگاه امانت‌گیر');
  INSERT INTO parties.party_role (tenant_id, party_id, role) VALUES
    (t, public.k('CS1'), 'consignor'), (t, public.k('CS2'), 'consignor'), (t, public.k('CE1'), 'consignee'),
    (t, public.k('CE1'), 'customer');
  INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name, source_module, source_entity_id)
  SELECT t, dt.id, dt.slot, p.code, p.name, 'parties', p.id
    FROM parties.party p CROSS JOIN ledger.dimension_type dt WHERE dt.code = 'party' AND dt.tenant_id = t AND p.tenant_id = t AND p.code IN ('CS1','CS2','CE1');
  INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name, kind, negative_policy, consignee_party_id) VALUES
    (t, public.k('WC'), public.k('CA'), public.k('BA'), 'WC', 'انبار امانت‌گیر', 'consignee', 'block', public.k('CE1'));
  INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, pattern, reset_policy)
  SELECT t, public.k('CA'), d, d, d, 'company', '{prefix}{seq}', 'never'
    FROM unnest(ARRAY['inventory.consignment_receipt','inventory.consignment_return','inventory.consignment_adjustment',
                      'inventory.consignment_transfer','purchase.consignment_settlement','sales.consignee_report']) d;
END $$;

-- ---------- کمکی‌های امانی (شبیه‌ساز سرویس ConsignmentService؛ SECURITY INVOKER) ----------
-- حساب طرف (شخص) کلیدهای امانی در سند GL
CREATE OR REPLACE FUNCTION public.cs_party_key(p_key text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$ SELECT p_key IN ('inventory.consignment_accrued','inventory.consigned_in_memo','inventory.consigned_in_memo_contra',
                                               'sales.consignment_agency_clearing','purchase.payable','sales.receivable') $$;
-- سطرهای سند GL از نگاشت کلید ← مبلغ (مثبت بدهکار)؛ p_off روی جفت بدهی امانی/طرف آن (تراز ولی نادرست)
CREATE OR REPLACE FUNCTION public.cs_lines(p_exp jsonb, p_party uuid, p_off numeric DEFAULT 0) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object('key', e.key,
           'dr', (e.value)::numeric + CASE WHEN p_off <> 0 AND e.key = 'inventory.consignment_accrued' THEN -p_off
                                           WHEN p_off <> 0 AND e.key IN ('inventory.consignment_cogs','inventory.consignment_shrinkage') THEN p_off ELSE 0 END)
         || CASE WHEN public.cs_party_key(e.key) THEN jsonb_build_object('party', p_party) ELSE '{}'::jsonb END), '[]'::jsonb)
    FROM jsonb_each_text(p_exp) e WHERE (e.value)::numeric <> 0
$$;

-- سند امانی: {"ag","type","date","wh","to_wh","origin","post","count_session","lines":[{"sku","qty","dir","serials":[..],"line_id"}],
--   گزینهٔ سطر: "moves":[..] (شکستن مقدار سطر در چند حرکت)، "batch". گزینه‌های منفی: "qty_off" (حرکت بیشتر)، "skip_moves"، "no_entry"، "no_recovery"،
--   "entry_off"، "gl_off"، "no_gl", "other_agreement", "move_date"، "recover_line" (سطر قرارداد نادرست بازیافت)}
CREATE OR REPLACE FUNCTION public.cs_doc(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid := uuidv7(); l jsonb; v_line uuid; ln int := 0; v_type text := p->>'type'; v_date date := (p->>'date')::date;
        v_wh uuid := coalesce((p->>'wh')::uuid, public.k('W1')); v_to uuid := (p->>'to_wh')::uuid; v_ag uuid := public.k(p->>'ag');
        v_mag uuid; v_dir text; v_q numeric; v_m uuid; s text; v_serial uuid; v_n uuid; v_j uuid; a inventory.consignment_agreement;
        v_exp jsonb; v_parts numeric[]; v_open numeric; v_done numeric; v_sg int; v_swh uuid;
        v_rec jsonb := '{}';     -- بازیافت‌شده تا اینجا در همین سند به تفکیک SKU
BEGIN
  SELECT * INTO a FROM inventory.consignment_agreement WHERE id = v_ag;
  v_mag := CASE WHEN p ? 'other_agreement' THEN public.k(p->>'other_agreement') ELSE v_ag END;
  INSERT INTO inventory.consignment_doc (tenant_id, id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, to_warehouse_id,
                                         origin, consignor_ref, count_session_id, created_by)
  VALUES (core.current_tenant_id(), d, public.k('CA'), public.k('BA'), v_ag, v_type, v_date, v_wh, v_to, coalesce(p->>'origin', 'online'),
          'HV-' || substr(d::text, 30), (p->>'count_session')::uuid, public.k('U1'));
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1; v_line := coalesce((l->>'line_id')::uuid, uuidv7());
    v_dir := coalesce(l->>'dir', CASE v_type WHEN 'receipt' THEN 'in' ELSE 'out' END);
    INSERT INTO inventory.consignment_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction, batch_id)
    VALUES (core.current_tenant_id(), v_line, d, ln, public.k('I.' || (l->>'sku')), public.k('V.' || (l->>'sku')), public.k('PCS'),
            (l->>'qty')::numeric, (l->>'qty')::numeric, v_dir, public.k(l->>'batch'));
    IF NOT p ? 'post' OR p ? 'skip_moves' THEN CONTINUE; END IF;
    v_q := (l->>'qty')::numeric + coalesce((p->>'qty_off')::numeric, 0);
    -- اضافی بیش از کسری باز (FLOW-02): حرکت بازیافت (با ردیف) و حرکت مازاد (بی ردیف) جدا هستند
    v_parts := ARRAY[v_q]; v_open := 0; v_done := coalesce((v_rec->>(l->>'sku'))::numeric, 0);
    IF v_type = 'adjustment' AND v_dir = 'in' AND a.shrinkage_bearer = 'holder' AND NOT p ? 'no_recovery' THEN
      SELECT o.qty INTO v_open FROM inventory.consignment_shrinkage_open(v_ag, public.k('V.' || (l->>'sku')), ARRAY[d]) o;
      IF v_open - v_done > 0 AND v_open - v_done < v_q THEN v_parts := ARRAY[v_open - v_done, v_q - v_open + v_done]; END IF;
    END IF;
    IF l ? 'moves' THEN v_parts := ARRAY(SELECT (z #>> '{}')::numeric FROM jsonb_array_elements(l->'moves') z); END IF;
    FOR v_m, s, v_q, v_sg, v_swh IN
      SELECT public.c_move(jsonb_build_object('company', public.k('CA'), 'wh', x.wh, 'item', public.k('I.' || (l->>'sku')),
               'variant', public.k('V.' || (l->>'sku')), 'kind', x.kind, 'qty', x.sg * w.q, 'date', coalesce((p->>'move_date')::date, v_date),
               'rule', 'none',
               'agreement', v_mag, 'batch', public.k(l->>'batch'), 'no_acct', true, 'module', 'inventory', 'doc_type', 'inventory.consignment_doc', 'doc', d, 'line', v_line,
               'origin', CASE WHEN p->>'origin' = 'migration' THEN 'migration' ELSE 'online' END)), x.kind, w.q, x.sg, x.wh
        FROM unnest(v_parts) WITH ORDINALITY w(q, ord) CROSS JOIN (SELECT * FROM (VALUES
                (v_wh, CASE v_type WHEN 'receipt' THEN 'consign_receipt' WHEN 'return' THEN 'consign_return' WHEN 'transfer' THEN 'transfer_out'
                                   ELSE CASE v_dir WHEN 'in' THEN 'adjust_in' ELSE 'adjust_out' END END,
                 CASE WHEN v_type = 'receipt' OR (v_type = 'adjustment' AND v_dir = 'in') THEN 1 ELSE -1 END),
                (v_to, 'transfer_in', 1)) y(wh, kind, sg)
               WHERE y.kind <> 'transfer_in' OR v_type = 'transfer') x
       ORDER BY w.ord, x.kind DESC
    LOOP
      IF l ? 'serials' THEN
        FOR s IN SELECT jsonb_array_elements_text(l->'serials') LOOP
          SELECT id INTO v_serial FROM inventory.serial WHERE item_id = public.k('I.' || (l->>'sku')) AND serial_no = s;
          IF v_serial IS NULL THEN
            v_serial := uuidv7();
            INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES
              (core.current_tenant_id(), v_serial, public.k('I.' || (l->>'sku')), public.k('V.' || (l->>'sku')), s);
          END IF;
          INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id)
          VALUES (core.current_tenant_id(), public.k('CA'), v_m, v_serial, v_sg, v_swh);
        END LOOP;
      END IF;
      -- بازیافت کسری (FLOW-02، RA-06): حرکت‌های اضافیِ قرارداد holder تا کسری باز، به ترتیب، ردیف shrinkage منفی به ارزش قدیمی‌ترین کسری‌ها
      IF v_done < v_open THEN
        INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                                                 liability_base, source_module, source_doc_type, source_doc_id)
        SELECT core.current_tenant_id(), v_ag, coalesce(public.k(p->>'recover_line'), b.next_line_id), a.party_id, 'shrinkage', v_m, v_date, 1,
               n.value - b.value + coalesce((p->>'entry_off')::numeric, 0), 'inventory', 'inventory.consignment_doc', d
          FROM inventory.consignment_shrinkage_open(v_ag, public.k('V.' || (l->>'sku')), ARRAY[d], v_done) b,
               inventory.consignment_shrinkage_open(v_ag, public.k('V.' || (l->>'sku')), ARRAY[d], v_done + v_q) n;
        v_done := v_done + v_q; v_rec := v_rec || jsonb_build_object(l->>'sku', v_done);
      END IF;
      -- کسری به عهدهٔ نگه‌دارنده: ردیف تعهد به ارزش تسویهٔ سطر مؤثر
      IF v_type = 'adjustment' AND v_dir = 'out' AND a.shrinkage_bearer = 'holder' AND NOT p ? 'no_entry' THEN
        INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                                                 liability_base, source_module, source_doc_type, source_doc_id)
        SELECT core.current_tenant_id(), v_ag, al.id, a.party_id, 'shrinkage', v_m, v_date, v_q,
               round(v_q * inventory.consignment_settle_unit(al), 0) + coalesce((p->>'entry_off')::numeric, 0),
               'inventory', 'inventory.consignment_doc', d
          FROM inventory.consignment_line_on(v_ag, public.k('V.' || (l->>'sku')), v_date) al;
      END IF;
    END LOOP;
  END LOOP;
  IF p ? 'post' THEN
    v_n := public.c_num(public.k('CA'), 'inventory.consignment_' || v_type, d);
    v_exp := inventory.consignment_gl_expected(ARRAY[d], false);
    IF NOT p ? 'no_gl' THEN
      v_j := public.c_jr(public.k('CA'), v_date, 'inventory', 'inventory.consignment_' || v_type, d, 'post',
                         public.cs_lines(v_exp, a.party_id, coalesce((p->>'gl_off')::numeric, 0)));
    END IF;
    UPDATE inventory.consignment_doc SET status = 'posted', number_issued_id = v_n, doc_no = public.c_no(v_n), posted_at = now(),
           posted_by = public.k('U1'), gl_journal_id = v_j WHERE id = d;
  END IF;
  RETURN d;
END $$;

-- فروش/برگشت با تخصیص مالکیت: {"kind":"invoice|return","date","original","wh","customer","lines":[{"sku","qty","price","ag" (مالکیت
--   اعلام‌شدهٔ سطر)،"orig" (سطر اصلی برگشت)،"alloc":[{"ag": null|key, "qty"}]}],
--   "hold": فقط سند پیش‌نویس، حرکت‌ها و ردیف‌ها (ثبت با cs_sale_post در همان تراکنش؛ آزمون همروندی)؛ "hdr": کلیدهای بیشتر c_inv (ارز، منشأ آفلاین) و سطر "ld" (تخفیف سطر)؛ "move_date".
--   گزینه‌های منفی: "no_entry"، "entry_off"، "commission_off"، "no_consign_gl"، "agency_as_revenue"، "agency_no_accrual"، "agency_gl_off"،
--   "consign_gl_off"}
CREATE OR REPLACE FUNCTION public.cs_sale(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid; l jsonb; al jsonb; v_lid uuid; ln int := 0; h sales.invoice; v_kind text := coalesce(p->>'kind', 'invoice');
        v_date date := coalesce((p->>'date')::date, DATE '2026-06-10'); v_m uuid; v_src uuid; x sales.invoice_line; v_ag uuid;
BEGIN
  v_inv := public.c_inv(jsonb_build_object('kind', v_kind, 'date', v_date, 'original', p->>'original', 'supersedes', p->>'supersedes',
                                           'customer', coalesce(p->>'customer', public.k('C2')::text)) || coalesce(p->'hdr', '{}'::jsonb)
                        || CASE WHEN v_kind = 'correction' THEN '{}'::jsonb ELSE jsonb_build_object('wh', coalesce(p->>'wh', public.k('W1')::text)) END);
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1;
    v_lid := public.c_line(v_inv, ln, l->>'sku', (l->>'qty')::numeric, (l->>'price')::numeric,
                           CASE WHEN l ? 'orig' THEN jsonb_build_object('orig', l->>'orig') ELSE '{}'::jsonb END
                           || CASE WHEN l ? 'ld' THEN jsonb_build_object('ld', l->'ld') ELSE '{}'::jsonb END
                           || CASE WHEN p->'hdr' ? 'currency' THEN '{"minor":2}'::jsonb ELSE '{}'::jsonb END);
    IF l ? 'ag' THEN UPDATE sales.invoice_line SET consignment_agreement_id = public.k(l->>'ag') WHERE id = v_lid; END IF;
    INSERT INTO public.c_key VALUES (coalesce(l->>'key', 'cs.line.' || v_lid), v_lid) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  END LOOP;
  PERFORM public.c_totals(v_inv);
  SELECT * INTO h FROM sales.invoice WHERE id = v_inv;
  ln := 0;
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1;
    SELECT * INTO x FROM sales.invoice_line WHERE invoice_id = v_inv AND line_no = ln;
    FOR al IN SELECT * FROM jsonb_array_elements(coalesce(l->'alloc', jsonb_build_array(jsonb_build_object('qty', (l->>'qty')::numeric))))
              WHERE v_kind <> 'correction'
    LOOP
      v_ag := CASE WHEN al ? 'ag' AND al->>'ag' IS NOT NULL THEN public.k(al->>'ag') END;
      IF v_ag IS NULL THEN
        IF v_kind = 'return' THEN
          SELECT m.id INTO v_src FROM inventory.stock_move m WHERE m.source_line_id = x.original_line_id AND m.move_kind = 'sale_issue'
             AND m.consignment_agreement_id IS NULL AND m.reversal_of_move_id IS NULL LIMIT 1;
        END IF;
        v_m := public.c_move(jsonb_build_object('company', h.company_id, 'wh', h.warehouse_id, 'item', x.item_id, 'variant', x.variant_id,
                 'kind', CASE v_kind WHEN 'return' THEN 'sale_return' ELSE 'sale_issue' END, 'qty', (al->>'qty')::numeric * CASE v_kind WHEN 'return' THEN 1 ELSE -1 END,
                 'date', v_date, 'module', 'sales', 'doc_type', 'sales.' || v_kind, 'doc', v_inv, 'line', x.id, 'party', h.customer_party_id)
                 || CASE WHEN v_kind = 'return' THEN jsonb_build_object('rule', 'source', 'src', v_src) ELSE '{}'::jsonb END);
      ELSE
        v_m := public.c_move(jsonb_build_object('company', h.company_id, 'wh', h.warehouse_id, 'item', x.item_id, 'variant', x.variant_id,
                 'kind', CASE v_kind WHEN 'return' THEN 'sale_return' ELSE 'sale_issue' END,
                 'qty', (al->>'qty')::numeric * CASE v_kind WHEN 'return' THEN 1 ELSE -1 END,
                 'date', coalesce((p->>'move_date')::date, v_date), 'rule', 'none', 'origin', coalesce(p->'hdr'->>'origin', 'online'),
                 'batch', public.k(al->>'batch'),
                 'agreement', v_ag, 'no_acct', true, 'module', 'sales', 'doc_type', 'sales.' || v_kind, 'doc', v_inv, 'line', x.id,
                 'party', h.customer_party_id));
      END IF;
    END LOOP;
  END LOOP;
  IF NOT p ? 'no_entry' THEN
    -- مبالغ ردیف = قاعدهٔ یگانهٔ سرور (sales.consignment_entry_rule)؛ انتظارهای عددی آزمون‌ها دستی حساب شده‌اند، نه با همین تابع
    INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                                             sale_net_base, sale_tax_base, commission_base, liability_base, source_module, source_doc_type,
                                             source_doc_id)
    SELECT core.current_tenant_id(), m.consignment_agreement_id, r.agreement_line_id,
           (SELECT party_id FROM inventory.consignment_agreement WHERE id = m.consignment_agreement_id),
           CASE v_kind WHEN 'return' THEN 'sale_return' ELSE 'sale' END, m.id, v_date, 1, r.sale_net_base, r.sale_tax_base,
           r.commission_base + coalesce((p->>'commission_off')::numeric, 0), r.liability_base + coalesce((p->>'entry_off')::numeric, 0),
           'sales', 'sales.' || v_kind, v_inv
      FROM sales.consignment_entry_rule(v_inv) r JOIN inventory.stock_move m ON m.id = r.move_id
     WHERE r.agreement_line_id IS NOT NULL ORDER BY m.posting_seq;
  END IF;
  IF NOT p ? 'hold' THEN PERFORM public.cs_sale_post(v_inv, p); END IF;
  RETURN v_inv;
END $$;
-- ثبت فاکتور/برگشت امانی: شماره، سند فروش و سند موجودی، وضعیت (گزینه‌ها همان cs_sale)
CREATE OR REPLACE FUNCTION public.cs_sale_post(v_inv uuid, p jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; v_kind text; v_date date; n uuid; j uuid; sj uuid; v_sl jsonb; v_exp jsonb; v_cparty uuid; v_aparty uuid; v_res numeric;
BEGIN
  SELECT * INTO h FROM sales.invoice WHERE id = v_inv;
  v_kind := h.doc_kind; v_date := h.doc_date;
  -- فروش صندوق (hdr: channel، device، ticket): شمارهٔ همان دستگاه؛ وگرنه شمارهٔ سرور
  n := CASE WHEN h.number_source = 'device' THEN core.number_record_external(public.k('NS.TICKET'), 'all', (p->>'ticket_no')::bigint, 'D1-' || (p->>'ticket_no'),
                                                                          'pos.ticket', h.pos_ticket_id, h.device_id)
            ELSE public.c_num(h.company_id, 'sales.' || v_kind, v_inv) END;
  -- سند فروش (سرویس از همان قاعدهٔ کلیدها؛ «agency_as_revenue» = سند قدیمی که سطر حق‌العملی را درآمد می‌گیرد)
  SELECT inventory.canonical_party(a.tenant_id, a.party_id) INTO v_aparty FROM inventory.consignment_agreement a
   WHERE a.tax_model = 'agency' AND a.id IN (SELECT m.consignment_agreement_id FROM inventory.stock_move m WHERE m.source_doc_id = v_inv) LIMIT 1;
  v_aparty := coalesce(v_aparty, public.k('CS2'));
  IF p ? 'agency_as_revenue' THEN
    j := public.c_sales_jr(v_inv);
  ELSE
    SELECT coalesce(jsonb_agg(jsonb_build_object('key', z.key, 'dr', (z.value)::numeric)
             || CASE z.key WHEN 'sales.receivable' THEN jsonb_build_object('party', h.customer_party_id)
                           WHEN 'sales.consignment_agency_clearing' THEN jsonb_build_object('party', v_aparty) ELSE '{}'::jsonb END), '[]')
      INTO v_sl FROM jsonb_each_text(CASE WHEN p ? 'agency_no_accrual'
                                        THEN sales.invoice_gl_expected(h) - 'sales.consignment_commission_income'
                                             || jsonb_build_object('sales.consignment_agency_clearing', -h.total_base)
                                        ELSE sales.invoice_gl_expected(h) END) z WHERE (z.value)::numeric <> 0;
    -- تفاوت گرد کردن ارز، کاوش agency_gl_off روی واسط، و اصلاحی سطر حق‌العملی (کاوش منفی) به کلید ledger.rounding تا سند تراز بماند
    SELECT coalesce(sum((z.value)::numeric), 0) INTO v_res FROM jsonb_each_text(sales.invoice_gl_expected(h)) z;
    IF p ? 'agency_no_accrual' THEN v_res := 0; END IF;
    v_sl := v_sl || CASE WHEN p ? 'agency_gl_off' THEN jsonb_build_array(jsonb_build_object('key', 'sales.consignment_agency_clearing', 'party', v_aparty,
              'dr', (p->>'agency_gl_off')::numeric)) ELSE '[]'::jsonb END;
    v_res := v_res + coalesce((p->>'agency_gl_off')::numeric, 0);
    IF v_res <> 0 THEN v_sl := v_sl || jsonb_build_array(jsonb_build_object('key', 'ledger.rounding', 'dr', -v_res)); END IF;
    j := public.c_jr(h.company_id, v_date, 'sales', 'sales.' || v_kind, v_inv, 'post', v_sl);
  END IF;
  -- سند موجودی: ارزش حرکت‌های خود فروشگاه + تعهد و انتظامی امانی (طرف = امانت‌گذار قرارداد)
  SELECT a.party_id INTO v_cparty FROM inventory.consignment_agreement a
   WHERE a.id IN (SELECT m.consignment_agreement_id FROM inventory.stock_move m WHERE m.source_doc_id = v_inv) LIMIT 1;
  v_exp := CASE WHEN p ? 'no_consign_gl' THEN '{}'::jsonb ELSE inventory.consignment_gl_expected(ARRAY[v_inv], false) END;
  SELECT coalesce(jsonb_agg(y), '[]'::jsonb) || public.cs_lines(v_exp, v_cparty, coalesce((p->>'consign_gl_off')::numeric, 0)) INTO v_sl FROM (
    SELECT jsonb_build_object('acct', m.asset_account_id, 'key', 'inventory.asset', 'dr', sum(lv.value)) AS y
      FROM inventory.stock_move m JOIN inventory.valuation_layer lv ON lv.move_id = m.id AND lv.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = v_inv AND m.asset_account_id IS NOT NULL GROUP BY m.asset_account_id
    UNION ALL
    SELECT jsonb_build_object('key', m.contra_posting_key, 'cr', sum(lv.value))
      FROM inventory.stock_move m JOIN inventory.valuation_layer lv ON lv.move_id = m.id AND lv.reason IN ('move','negative_settlement')
     WHERE m.source_doc_id = v_inv AND m.asset_account_id IS NOT NULL GROUP BY m.contra_posting_key) w;
  IF jsonb_array_length(v_sl) > 0 THEN
    sj := public.c_jr(h.company_id, v_date, 'inventory', 'sales.' || v_kind, v_inv, 'post', v_sl);
  END IF;
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n, doc_no = public.c_no(n), issued_at = now(), posted_at = now(),
         gl_journal_id = j, stock_journal_id = sj WHERE id = v_inv;
END $$;

-- ابطال فاکتور/برگشت امانی: برگشت حرکت‌ها (با همان قرارداد)، ردیف‌های تعهد قرینه، برگشت هر دو سند GL. گزینه: no_entry_rev، bad_rev
CREATE OR REPLACE FUNCTION public.cs_cancel(p_inv uuid, p jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; m inventory.stock_move; v_r uuid; o inventory.consignment_entry; j uuid;
BEGIN
  SELECT * INTO h FROM sales.invoice WHERE id = p_inv;
  FOR m IN SELECT * FROM inventory.stock_move WHERE source_doc_id = p_inv AND reversal_of_move_id IS NULL ORDER BY posting_seq DESC LOOP
    v_r := public.c_move(jsonb_build_object('company', m.company_id, 'wh', m.warehouse_id, 'item', m.item_id, 'variant', m.variant_id,
             'kind', m.move_kind, 'qty', -m.qty_base, 'date', m.move_date, 'rev', m.id, 'module', 'sales', 'doc_type', m.source_doc_type,
             'doc', m.source_doc_id, 'line', m.source_line_id, 'agreement', m.consignment_agreement_id));
    SELECT * INTO o FROM inventory.consignment_entry WHERE move_id = m.id;
    IF o.id IS NOT NULL AND NOT p ? 'no_entry_rev' THEN
      INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, reversal_of_entry_id,
                                               entry_date, qty_base, sale_net_base, sale_tax_base, commission_base, liability_base,
                                               source_module, source_doc_type, source_doc_id)
      VALUES (core.current_tenant_id(), o.agreement_id, o.agreement_line_id, o.party_id, o.entry_kind, v_r, o.id, o.entry_date, 1,
              -o.sale_net_base, -o.sale_tax_base, -o.commission_base, -o.liability_base + CASE WHEN p ? 'bad_rev' THEN 1 ELSE 0 END,
              o.source_module, o.source_doc_type, o.source_doc_id);
    END IF;
  END LOOP;
  j := public.c_rev_jr(h.gl_journal_id, h.doc_date);
  PERFORM public.c_rev_jr(h.stock_journal_id, h.doc_date);
  UPDATE sales.invoice SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'ابطال آزمون امانی', cancel_journal_id = j WHERE id = p_inv;
END $$;

-- صورت‌حساب تسویه: {"ag","date","period_to","entries": [uuid,...] (پیش‌فرض: همهٔ ردیف‌های تسویه‌نشدهٔ قرارداد تا period_to)،
--   "vat_input","post"} — گزینه‌های منفی: "totals_off"، "gl_off"، "party"، "model"
CREATE OR REPLACE FUNCTION public.cs_settle(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE s uuid := uuidv7(); a inventory.consignment_agreement; v_to date := (p->>'period_to')::date; v_date date := (p->>'date')::date;
        t record; v_vat numeric := coalesce((p->>'vat_input')::numeric, 0);
        v_pay numeric; n uuid; j uuid; v_off numeric := coalesce((p->>'gl_off')::numeric, 0); v_party uuid;
BEGIN
  SELECT * INTO a FROM inventory.consignment_agreement WHERE id = public.k(p->>'ag');
  v_party := coalesce(public.k(p->>'party'), a.party_id);
  INSERT INTO purchase.consignment_settlement (tenant_id, id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date, period_to,
                                               currency, currency_minor, created_by)
  VALUES (core.current_tenant_id(), s, a.company_id, public.k('BA'), a.id, v_party,
          coalesce(p->>'model', a.tax_model), v_date, v_to, 'IRR', 0, public.k('U1'));
  INSERT INTO purchase.consignment_settlement_line (tenant_id, settlement_id, entry_id)
  SELECT core.current_tenant_id(), s, e.id FROM inventory.consignment_entry e
   WHERE CASE WHEN p ? 'entries' THEN e.id IN (SELECT (jsonb_array_elements_text(p->'entries'))::uuid)
              ELSE e.agreement_id = a.id AND e.entry_date <= v_to
                   AND NOT EXISTS (SELECT 1 FROM purchase.consignment_settlement_line sl JOIN purchase.consignment_settlement x ON x.id = sl.settlement_id
                                    WHERE sl.entry_id = e.id AND x.status = 'posted') END;
  SELECT coalesce(sum(e.qty_base), 0) q, coalesce(sum(e.sale_net_base), 0) net, coalesce(sum(e.sale_tax_base), 0) tax,
         coalesce(sum(e.commission_base), 0) com,
         coalesce(sum(e.liability_base) FILTER (WHERE e.entry_kind = 'shrinkage' OR a.tax_model = 'principal'), 0) acc,
         coalesce(sum(e.liability_base) FILTER (WHERE e.entry_kind <> 'shrinkage' AND a.tax_model = 'agency'), 0) ag
    INTO t FROM purchase.consignment_settlement_line l JOIN inventory.consignment_entry e ON e.id = l.entry_id WHERE l.settlement_id = s;
  v_pay := t.acc + t.ag + v_vat;
  UPDATE purchase.consignment_settlement SET qty_total = t.q, sale_net_total = t.net, sale_tax_total = t.tax, commission_total = t.com,
         accrued_total = t.acc + coalesce((p->>'totals_off')::numeric, 0), agency_total = t.ag, vat_input_amount = v_vat,
         payable_amount = v_pay + coalesce((p->>'totals_off')::numeric, 0) WHERE id = s;
  IF p ? 'post' THEN
    n := public.c_num(a.company_id, 'purchase.consignment_settlement', s);
    -- تسویهٔ صفر (فروش و برگشت کامل در یک دوره) سند حسابداری ندارد؛ طرف سند = طرف تسویه (پس از ادغام: شخص برنده)
    IF NOT (t.acc = 0 AND t.ag = 0 AND v_vat = 0 AND NOT p ? 'totals_off' AND v_off = 0) THEN
      j := public.c_jr(a.company_id, v_date, 'purchase', 'purchase.consignment_settlement', s, 'post', jsonb_build_array(
             jsonb_build_object('key', 'inventory.consignment_accrued', 'dr', t.acc + coalesce((p->>'totals_off')::numeric, 0) + v_off, 'party', v_party),
             jsonb_build_object('key', 'sales.consignment_agency_clearing', 'dr', t.ag, 'party', v_party),
             jsonb_build_object('key', 'tax.vat_receivable', 'dr', v_vat),
             jsonb_build_object('key', 'purchase.payable', 'cr', v_pay + coalesce((p->>'totals_off')::numeric, 0) + v_off, 'party', v_party)));
    END IF;
    UPDATE purchase.consignment_settlement SET status = 'posted', number_issued_id = n, doc_no = public.c_no(n), posted_at = now(),
           posted_by = public.k('U1'), gl_journal_id = j, due_date = v_date + a.payment_days WHERE id = s;
  END IF;
  RETURN s;
END $$;
GRANT EXECUTE ON FUNCTION public.cs_party_key(text), public.cs_lines(jsonb, uuid, numeric), public.cs_doc(jsonb), public.cs_sale(jsonb),
  public.cs_sale_post(uuid, jsonb),
  public.cs_cancel(uuid, jsonb), public.cs_settle(jsonb) TO hk_app;
GRANT INSERT, UPDATE ON public.c_key TO hk_app;   -- کلیدهای اسناد امانی ساخته‌شده در آزمون
SET ROLE hk_app;

-- ---------- T96 (INV-CSG-12..14 پیش‌نیاز؛ INV-CSG-15): قرارداد، نقش طرف، سطر و واجد شرایط بودن variant ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  -- طرف بی‌نقش امانت‌گذار (S1 فقط تأمین‌کننده هم نیست) رد می‌شود
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency)
                   VALUES (k('A'), k('CA'), 'in', k('S1'), 'BAD', '2026-03-21', 'IRR')$q$, 'HK_INV_CONSIGN_PARTY_ROLE', 'T96 consignor role required');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, status, activated_at)
                   VALUES (k('A'), k('CA'), 'in', k('CS1'), 'BAD', '2026-03-21', 'IRR', 'active', now())$q$, 'HK_INV_CONSIGN_AGREEMENT',
                'T96 agreement starts as draft');
  -- قرارداد خروجی فقط با انبار امانت‌گیر همان شخص
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, warehouse_id)
                   VALUES (k('A'), k('CA'), 'out', k('CE1'), 'BADO', '2026-03-21', 'IRR', k('W1'))$q$, 'HK_INV_CONSIGN_WAREHOUSE',
                'T96 outbound agreement needs the consignee warehouse of the same party');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, tax_model)
                   VALUES (k('A'), k('CA'), 'in', k('CS2'), 'BADA', '2026-03-21', 'IRR', 'agency')$q$, 'consign_agreement_agency',
                'T96 agency model is commission-based');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, tax_model,
                                                                pricing_basis, commission_percent, warehouse_id)
                   VALUES (k('A'), k('CA'), 'out', k('CE1'), 'BADAO', '2026-03-21', 'IRR', 'agency', 'commission', 10, k('WC'))$q$,
                'consign_agreement_agency', 'T96 a consignee acting as our commission agent is not v1');
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, title, valid_from, currency, memo_tracking)
  VALUES (k('A'), k('AGP'), k('CA'), 'in', k('CS1'), 'AGP', 'قرارداد امانی کفش', '2026-03-21', 'IRR', true);
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency, pricing_basis,
                                               commission_percent, shrinkage_bearer, return_policy, valid_to)
  VALUES (k('A'), k('AGC'), k('CA'), 'in', k('CS1'), 'AGC', '2026-03-21', 'IRR', 'commission', 20, 'owner', 'period_end', '2026-12-30');
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency, tax_model, pricing_basis,
                                               commission_percent)
  VALUES (k('A'), k('AGA'), k('CA'), 'in', k('CS2'), 'AGA', '2026-03-21', 'IRR', 'agency', 'commission', 15);
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency, warehouse_id)
  VALUES (k('A'), k('AGO'), k('CA'), 'out', k('CE1'), 'AGO', '2026-03-21', 'IRR', k('WC'));
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency)
  VALUES (k('A'), k('AGD'), k('CA'), 'in', k('CS1'), 'AGD', '2026-03-21', 'IRR');
  -- سطرها: SH و PH بهای توافقی؛ CO حق‌العملی؛ X واجد شرایط نیست (consignment_policy = none)
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price) VALUES
    (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-03-21', 'agreed_cost', 600000, 1000000),
    (k('A'), k('AGP'), k('I.PH'), k('V.PH'), '2026-03-21', 'agreed_cost', 5000000, 8000000),
    (k('A'), k('AGD'), k('I.SH'), k('V.SH'), '2026-03-21', 'agreed_cost', 500000, NULL);
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent, reference_price) VALUES
    (k('A'), k('AGC'), k('I.SH'), k('V.SH'), '2026-03-21', 'commission', 20, 900000),
    (k('A'), k('AGA'), k('I.CO'), k('V.CO'), '2026-03-21', 'commission', 15, 2000000);
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost) VALUES
    (k('A'), k('AGO'), k('I.X'), k('V.X'), '2026-03-21', 'agreed_cost', 250000);
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent,
                                                    reference_price) VALUES
    (k('A'), k('AGO'), k('I.NOD'), k('V.NOD'), '2026-03-21', 'commission', 10, 300000);
  -- CSG-AT-11: سطر کمیسیونی بی قیمت مرجع (ارزش انتظامی، کسری، بازیافت، خرید و شمارش) رد می‌شود
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent)
                   VALUES (k('A'), k('AGC'), k('I.PH'), k('V.PH'), '2026-03-21', 'commission', 20)$q$, 'HK_INV_CONSIGN_LINE.*reference price',
                'T96 CSG-AT-11 a commission-based line names its reference price');
  -- CSG-AT-01، D4R-DB-07: قرارداد v1 به ارز پایهٔ شرکت (بهای توافقی و بدهی به ریال؛ قرارداد ارزی v1.1)
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency)
                   VALUES (k('A'), k('CA'), 'in', k('CS1'), 'AGUSD', '2026-03-21', 'USD')$q$, 'HK_INV_CONSIGN_CURRENCY',
                'T96 CSG-AT-01 a consignment agreement is in the company base currency');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET currency = 'USD' WHERE id = k('AGC')$q$, 'HK_INV_CONSIGN_CURRENCY',
                'T96 D4R-DB-07 a draft agreement cannot switch to a foreign currency');
  -- خط مقدار پس از آخرین نسخه (D4R-DB-05): نسخهٔ هم‌تاریخ یا پیش‌تر از نسخهٔ موجود رد می‌شود
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
                   VALUES (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-03-20', 'agreed_cost', 1)$q$, 'HK_INV_CONSIGN_LINE_DATE',
                'T96 D4R-DB-05 a new line version is dated after the last version');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
                   VALUES (k('A'), k('AGP'), k('I.X'), k('V.X'), '2026-03-21', 'agreed_cost', 1)$q$, 'HK_INV_CONSIGN_LINE',
                'T96 an inbound line needs a consignment-eligible variant');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent)
                   VALUES (k('A'), k('AGA'), k('I.SH'), k('V.SH'), '2026-03-21', 'commission', 15)$q$, 'HK_INV_CONSIGN_LINE',
                'T96 an agency line needs a consigned-only variant');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent)
                   VALUES (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-04-01', 'agreed_cost', 15)$q$, 'consign_line_basis',
                'T96 line basis shape');
  -- فعال‌سازی؛ حق‌العملی بی‌شناسهٔ قرارداد مؤدیان فعال نمی‌شود (⚠)
  UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = k('U1')
   WHERE id IN (k('AGP'), k('AGC'), k('AGO'), k('AGD'));
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now() WHERE id = k('AGA')$q$,
                'consign_agreement_agency_uid', 'T96 an inbound agency agreement needs the Moadian contract id');
  UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), moadian_contract_uid = 'CTR-0001' WHERE id = k('AGA');
  -- دومین قرارداد حق‌العملی زنده برای همان variant «فقط امانی» رد می‌شود
  PERFORM c_err($q$WITH a AS (INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency,
                                  tax_model, pricing_basis, commission_percent) VALUES (k('A'), k('CA'), 'in', k('CS1'), 'AGA2', '2026-03-21', 'IRR',
                                  'agency', 'commission', 10) RETURNING id)
                   INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent)
                   SELECT k('A'), a.id, k('I.CO'), k('V.CO'), '2026-03-21', 'commission', 10 FROM a$q$, 'HK_INV_CONSIGN_LINE',
                'T96 one live agency agreement per consigned-only variant');
  -- CSG-AT-08، FLOW-06: variant «فقط امانی» زیر قرارداد حق‌العملی زنده سطر فعال قرارداد خرید-فروش هم نمی‌گیرد (ترتیب ۱)...
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
                   VALUES (k('A'), k('AGD'), k('I.CO'), k('V.CO'), '2026-03-21', 'agreed_cost', 1)$q$, 'HK_INV_CONSIGN_LINE',
                'T96 CSG-AT-08 a principal line on a consigned-only variant of a live agency agreement is refused');
  -- ... و قرارداد حق‌العملی سطر variantی را که قرارداد خرید-فروش زنده دارد نمی‌گیرد (ترتیب ۲)
  INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency)
  VALUES (k('A'), k('CA'), 'in', k('CS1'), 'AGR', '2026-03-21', 'IRR');
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
  SELECT k('A'), id, k('I.CO2'), k('V.CO2'), '2026-03-21', 'agreed_cost', 700000 FROM inventory.consignment_agreement WHERE code = 'AGR';
  INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, tax_model, pricing_basis,
                                               commission_percent, moadian_contract_uid)
  VALUES (k('A'), k('CA'), 'in', k('CS2'), 'AGY', '2026-03-21', 'IRR', 'agency', 'commission', 10, 'CTR-0009');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis,
                                                                     commission_percent, reference_price)
                   SELECT k('A'), id, k('I.CO2'), k('V.CO2'), '2026-03-21', 'commission', 10, 2000000 FROM inventory.consignment_agreement WHERE code = 'AGY'$q$,
                'HK_INV_CONSIGN_LINE', 'T96 FLOW-06 an agency line on a consigned-only variant of another live agreement is refused');
  -- D4R-DB-04: مدل مالیاتی و جهت قرارداد پیش‌نویسِ دارای سطر ثابت‌اند (دور زدن قاعده‌های حق‌العملی با تغییر مدل)
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET tax_model = 'agency', pricing_basis = 'commission', commission_percent = 10
                    WHERE code = 'AGR'$q$, 'HK_INV_CONSIGN_AGREEMENT', 'T96 D4R-DB-04 a draft agreement with lines keeps its tax model');
  -- D4R-DB-04: فعال‌سازی همهٔ سطرها را با شرایط روز دوباره می‌سنجد (variant سطر حق‌العملی دیگر «فقط امانی» نیست)
  DELETE FROM inventory.consignment_agreement WHERE code = 'AGR';
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, commission_percent, reference_price)
  SELECT k('A'), id, k('I.CO2'), k('V.CO2'), '2026-03-21', 'commission', 10, 2000000 FROM inventory.consignment_agreement WHERE code = 'AGY';
  UPDATE catalog.item_variant SET consignment_policy = 'allowed' WHERE id = k('V.CO2');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now() WHERE code = 'AGY'$q$, 'HK_INV_CONSIGN_LINE',
                'T96 D4R-DB-04 activation re-checks every line against the final terms');
  UPDATE catalog.item_variant SET consignment_policy = 'consigned_only' WHERE id = k('V.CO2');
  DELETE FROM inventory.consignment_agreement WHERE code = 'AGY';
  -- پس از پیش‌نویس: شرایط مالی ثابت، گذار مجاز، حذف ممنوع؛ سطر فقط غیرفعال می‌شود
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET commission_percent = 25 WHERE id = k('AGC')$q$, 'HK_INV_CONSIGN_AGREEMENT',
                'T96 terms of an active agreement are fixed');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'draft', activated_at = NULL WHERE id = k('AGC')$q$, 'HK_INV_CONSIGN_AGREEMENT',
                'T96 active → draft is not allowed');
  PERFORM c_err($q$DELETE FROM inventory.consignment_agreement WHERE id = k('AGC')$q$, 'HK_INV_CONSIGN_AGREEMENT', 'T96 only a draft agreement can be deleted');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement_line SET agreed_unit_cost = 1 WHERE agreement_id = k('AGP') AND variant_id = k('V.SH')$q$,
                'HK_INV_CONSIGN_LINE', 'T96 an agreement line is immutable');
  PERFORM c_err($q$DELETE FROM inventory.consignment_agreement_line WHERE agreement_id = k('AGP') AND variant_id = k('V.SH')$q$,
                'HK_INV_CONSIGN_LINE', 'T96 lines of an active agreement are not deleted');
  UPDATE inventory.consignment_agreement SET payment_days = 15, notes = 'تسویهٔ ماهانه' WHERE id = k('AGP');
  PERFORM c_ok((SELECT payment_days FROM inventory.consignment_agreement WHERE id = k('AGP')) = 15, 'T96 operational terms stay editable');
END $$;

-- ---------- T97 (INV-CSG-01..04): رسید امانی فقط مقدار است؛ هرگز در ارزیابی، بهای تمام‌شده یا ترازنامه ----------
DO $$
DECLARE d uuid; v_pool_before numeric; v_layers bigint; v_sub numeric;
BEGIN
  PERFORM c_ctx('A');
  -- کالای خود فروشگاه SH (۳ عدد به ۴۰۰٬۰۰۰) برای موجودی مختلط
  PERFORM c_mv('CA','W1','SH','receipt',3,'2026-05-01','{"value":1200000}');
  SELECT qty INTO v_pool_before FROM inventory.cost_pool WHERE company_id = k('CA') AND variant_id = k('V.SH');
  SELECT count(*) INTO v_layers FROM inventory.valuation_layer;
  SELECT coalesce(sum(balance_base), 0) INTO v_sub FROM inventory.ledger_subledger_stock(k('CA'), '2026-12-31');
  d := cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"lines":[{"sku":"SH","qty":10},{"sku":"PH","qty":2,"serials":["PH-001","PH-002"]}]}');
  INSERT INTO public.c_key VALUES ('CSD.R1', d) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT status FROM inventory.consignment_doc WHERE id = d) = 'posted', 'T97 consignment receipt posted');
  PERFORM c_ok((SELECT qty FROM inventory.cost_pool WHERE company_id = k('CA') AND variant_id = k('V.SH')) = v_pool_before
               AND NOT EXISTS (SELECT 1 FROM inventory.cost_pool WHERE variant_id = k('V.PH'))
               AND (SELECT count(*) FROM inventory.valuation_layer) = v_layers
               AND NOT EXISTS (SELECT 1 FROM inventory.move_cost_state c JOIN inventory.stock_move m ON m.id = c.move_id WHERE m.source_doc_id = d),
               'T97 consigned stock never enters a cost pool, valuation layer or cost state (INV-CSG-01)');
  PERFORM c_ok((SELECT coalesce(sum(balance_base), 0) FROM inventory.ledger_subledger_stock(k('CA'), '2026-12-31')) = v_sub,
               'T97 consigned stock is not in the inventory subledger (balance sheet)');
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id IS NULL) = 3
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = 10,
               'T97 balances carry the ownership dimension');
  PERFORM c_ok((SELECT value IS NULL AND ownership = 'consigned_in' FROM inventory.v_stock_on_hand WHERE variant_id = k('V.SH') AND consignment_agreement_id = k('AGP'))
               AND (SELECT value = 1200000 AND ownership = 'own' FROM inventory.v_stock_on_hand WHERE variant_id = k('V.SH') AND warehouse_id = k('W1')
                      AND consignment_agreement_id IS NULL),
               'T97 on-hand view: consigned rows have no shop value');
  PERFORM c_ok((SELECT memo_value FROM inventory.v_consigned_stock WHERE agreement_id = k('AGP') AND variant_id = k('V.SH')) = 6000000,
               'T97 consigned stock view: memo value = qty × agreed cost');
  -- سند انتظامی (۸۱۰۳/۸۲۰۳) = ۱۰ × ۶۰۰٬۰۰۰ + ۲ × ۵٬۰۰۰٬۰۰۰
  PERFORM c_ok((SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)
                 AND posting_key = 'inventory.consigned_in_memo') = 16000000
               AND (SELECT bool_and(is_memo) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)),
               'T97 optional memo journal at agreed cost, memo accounts only');
  PERFORM c_ok((SELECT status = 'in_stock' FROM inventory.serial WHERE serial_no = 'PH-001'), 'T97 consigned serials are in stock');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.verify_derived(k('CA'))), 'T97 derived state verifies with the ownership dimension');
  -- نمی‌شود سند بی‌سطر یا با حرکت ناهمخوان یا بی‌GL انتظامی ثبت کرد
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"lines":[]}')$q$, 'HK_INV_CONSIGN_DOC_EMPTY',
                'T97 a posted consignment document has lines');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"qty_off":1,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_DOC_LINK', 'T97 moves equal the document lines');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"other_agreement":"AGD","lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_DOC_LINK', 'T97 moves carry the document''s agreement');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"no_gl":true,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T97 a memo-tracked receipt needs its memo journal');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"receipt","date":"2026-05-02","post":true,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}')$q$,
                'HK_INV_CONSIGN_DOC_LINK', 'T97 a receipt line is inbound');
END $$;

-- ---------- T98 (INV-CSG-01..05): نگهبان‌های موتور برای حرکت امانی ----------
DO $$
DECLARE v_src uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','receipt',1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_MOVE_KIND', 'T98 consigned stock never enters through a purchase receipt');
  PERFORM c_err($q$SELECT c_mv('CA','WT','SH','transfer_in',1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_MOVE_KIND', 'T98 consigned stock lives in standard warehouses only');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','consign_receipt',1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true}')$q$,
                'HK_INV_CONSIGN_MOVE_KIND', 'T98 consigned receipts come from a consignment document');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','sale_issue',-1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_MOVE_KIND', 'T98 consigned sales come from a sales invoice');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','consign_receipt',1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c604","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_MOVE_KIND', 'T98 consigned-in moves need an inbound agreement');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','consign_receipt',1,'2026-03-01','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_AGREEMENT_STATE', 'T98 a receipt before the agreement validity is refused');
  PERFORM c_err($q$SELECT c_mv('CA','W1','X','consign_receipt',1,'2026-05-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'HK_INV_CONSIGN_NOT_ELIGIBLE', 'T98 a non-eligible variant cannot be consigned');
  PERFORM c_err($q$SELECT c_mv('CA','W1','CO','receipt',1,'2026-05-03','{"value":1}')$q$, 'HK_INV_CONSIGN_ONLY_VARIANT',
                'T98 a consigned-only variant has no own-stock moves');
  PERFORM c_err($q$SELECT c_mv('CA','WC','SH','receipt',1,'2026-05-03','{"value":1}')$q$, 'HK_INV_CONSIGNEE_KIND',
                'T98 a consignee warehouse takes transfers and reported sales only');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','consign_receipt',1,'2026-05-03','{"rule":"input","value":1,"agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc"}')$q$,
                'stock_move_consignment_rule|stock_move_consignment_no_value', 'T98 a consigned move carries no value');
  PERFORM c_err($q$SELECT c_mv('CA','W1','SH','consign_receipt',1,'2026-05-03','{"rule":"input","value":1}')$q$, 'stock_move_consignment_no_value|HK_INV_MOVE_RULE',
                'T98 consign kinds need an agreement');
  -- ماندهٔ امانی منفی نمی‌شود (حتی آفلاین): برگشت ۱۱ از ۱۰
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"return","date":"2026-05-03","post":true,"lines":[{"sku":"SH","qty":11}]}')$q$,
                'HK_INV_CONSIGN_NEGATIVE', 'T98 consigned stock never goes negative');
  -- برگشت حرکت با مالکیت دیگر
  SELECT m.id INTO v_src FROM inventory.stock_move m WHERE m.source_doc_id = k('CSD.R1') AND m.variant_id = k('V.SH');
  PERFORM c_err(format($q$SELECT c_move(jsonb_build_object('company', k('CA'), 'wh', k('W1'), 'item', k('I.SH'), 'variant', k('V.SH'),
                         'kind', 'consign_receipt', 'qty', -10, 'date', '2026-05-02', 'rev', %L, 'doc_type', 'inventory.consignment_doc',
                         'agreement', k('AGC')))$q$, v_src),
                'HK_INV_REVERSAL_MISMATCH', 'T98 a reversal keeps the ownership of the move');
  -- سریال امانی با حرکت خود فروشگاه خارج نمی‌شود
  PERFORM c_err($q$WITH m AS (SELECT c_mv('CA','W1','PH','adjust_out',-1,'2026-05-03') AS id)
                   INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id)
                   SELECT k('A'), k('CA'), m.id, s.id, -1, k('W1') FROM m, inventory.serial s WHERE s.serial_no = 'PH-001'$q$,
                'HK_INV_CONSIGN_SERIAL_OWNER', 'T98 a consigned serial leaves only under its agreement');
END $$;

-- ---------- T99 (INV-CSG-06..08): فروش مختلط خود فروشگاه + امانی خرید-فروش؛ تعهد در لحظهٔ فروش ----------
DO $$
DECLARE i uuid; e inventory.consignment_entry; v_cogs numeric;
BEGIN
  PERFORM c_ctx('A');
  -- SH × ۳ به ۱٬۵۰۰٬۰۰۰: یکی از خود فروشگاه، دو تا از AGP (ترتیب owned_first)
  i := cs_sale('{"date":"2026-06-10","lines":[{"sku":"SH","qty":3,"price":1500000,"key":"CS.L1","alloc":[{"qty":1},{"ag":"AGP","qty":2}]}]}');
  INSERT INTO public.c_key VALUES ('CS.INV1', i) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = i) = 'posted', 'T99 mixed own/consigned sale posted');
  SELECT * INTO e FROM inventory.consignment_entry WHERE source_doc_id = i;
  PERFORM c_ok(e.entry_kind = 'sale' AND e.qty_base = 2 AND e.party_id = k('CS1') AND e.liability_base = 1200000
               AND e.sale_net_base = 3000000 AND e.sale_tax_base = 300000 AND e.commission_base = 0,
               'T99 liability arises at sale: 2 × agreed cost 600,000 (entry fields from the move)');
  SELECT sum(debit_base - credit_base) INTO v_cogs FROM ledger.v_journal_line
   WHERE journal_id = (SELECT stock_journal_id FROM sales.invoice WHERE id = i) AND posting_key = 'inventory.consignment_cogs';
  PERFORM c_ok(v_cogs = 1200000
               AND (SELECT sum(credit_base - debit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT stock_journal_id FROM sales.invoice WHERE id = i)
                      AND posting_key = 'inventory.consignment_accrued') = 1200000
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT stock_journal_id FROM sales.invoice WHERE id = i)
                      AND posting_key = 'inventory.asset') = 400000,
               'T99 stock journal: own COGS at moving average + consigned COGS/accrual at agreed cost');
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = 8
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id IS NULL) = 2,
               'T99 each ownership is consumed separately');
  -- فاکتور بی‌ردیف تعهد، با مبلغ نادرست، بی‌سند تعهد، یا سطر اعلام‌شده با مالکیت دیگر رد می‌شود
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}],"no_entry":true}')$q$,
                'HK_SALES_CONSIGN_ENTRY', 'T99 every consigned sale has its liability entry');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}],"entry_off":1}')$q$,
                'HK_SALES_CONSIGN_ENTRY', 'T99 the liability equals the agreement terms');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}],"no_consign_gl":true}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T99 the principal-model accrual is in the stock journal');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}],"consign_gl_off":5}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T99 the accrual amount is exact');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"ag":"AGC","alloc":[{"ag":"AGP","qty":1}]}]}')$q$,
                'HK_SALES_CONSIGN_LINE', 'T99 a declared line ownership matches its moves');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"SH","qty":1,"price":1500000,"ag":"AGO","alloc":[{"qty":1}]}]}')$q$,
                'HK_SALES_CONSIGN_LINE', 'T99 a declared ownership is an inbound agreement');
  -- ردیف تعهد فقط برای حرکت امانی فروش/برگشت/کسری با نوع درست
  PERFORM c_err($q$INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                       liability_base, source_module, source_doc_type, source_doc_id)
                   SELECT k('A'), e.agreement_id, e.agreement_line_id, e.party_id, 'shrinkage', m.id, e.entry_date, 1, 1, 'x', 'x.y', uuidv7()
                     FROM inventory.consignment_entry e, inventory.stock_move m
                    WHERE e.source_doc_id = k('CS.INV1') AND m.source_doc_id = k('CSD.R1') AND m.variant_id = k('V.SH')$q$,
                'HK_INV_CONSIGN_ENTRY', 'T99 a receipt never creates a liability entry');
  PERFORM c_err($q$UPDATE inventory.consignment_entry SET liability_base = 1 WHERE source_doc_id = k('CS.INV1')$q$, '42501|HK_IMMUTABLE',
                'T99 the liability ledger is append-only');
END $$;

-- ---------- T100 (INV-CSG-09): فروش حق‌العملی — پول امانت‌گذار، نه درآمد فروشگاه؛ حق‌العمل فقط با فاکتور حق‌العمل ----------
RESET ROLE;
-- فاکتور حق‌العمل به امانت‌گذار (شبیه سرویس ConsignmentFeeService): سطر خدمت SRV با نوع consignment_fee زیر قرارداد حق‌العملی، پیوند
-- ردیف‌های تعهد، ثبت با سند GL از sales.invoice_gl_expected. p: {"ag","date","entries":[..] (پیش‌فرض: ردیف‌های فروش/برگشت مطالبه‌نشدهٔ
-- قرارداد)، "customer"، "price_off"، "sku"، "no_ag"، "kind"، "gross"/"ld" (ناخالص و تخفیف سطر)، "supersedes"/"original" (اصلاحی)}
CREATE OR REPLACE FUNCTION public.cs_fee(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE v_inv uuid; v_lid uuid; a inventory.consignment_agreement; h sales.invoice; n uuid; j uuid; v_com numeric; v_sl jsonb;
        v_date date := coalesce((p->>'date')::date, DATE '2026-06-30');
BEGIN
  SELECT * INTO a FROM inventory.consignment_agreement WHERE id = public.k(p->>'ag');
  CREATE TEMP TABLE IF NOT EXISTS cs_fee_pick (entry_id uuid) ON COMMIT DROP;
  DELETE FROM cs_fee_pick;
  INSERT INTO cs_fee_pick
  SELECT e.id FROM inventory.consignment_entry e
   WHERE CASE WHEN p ? 'entries' THEN e.id IN (SELECT (jsonb_array_elements_text(p->'entries'))::uuid)
              ELSE e.agreement_id = a.id AND e.entry_kind <> 'shrinkage' AND e.entry_date <= v_date
                   AND NOT EXISTS (SELECT 1 FROM sales.consignment_fee_entry f JOIN sales.invoice i ON i.id = f.invoice_id AND i.status = 'posted'
                                    WHERE f.entry_id = e.id) END;
  SELECT coalesce(sum(e.commission_base), 0) INTO v_com FROM inventory.consignment_entry e WHERE e.id IN (SELECT entry_id FROM cs_fee_pick);
  v_inv := public.c_inv(jsonb_build_object('kind', coalesce(p->>'kind', 'invoice'), 'date', v_date,
                                           'customer', coalesce(public.k(p->>'customer'), a.party_id)::text, 'wh', public.k('W1')::text,
                                           'supersedes', p->>'supersedes', 'original', p->>'original'));
  v_lid := public.c_line(v_inv, 1, coalesce(p->>'sku', 'SRV'), 1, v_com + coalesce((p->>'price_off')::numeric, 0) + coalesce((p->>'ld')::numeric, 0),
                         jsonb_build_object('line_kind', 'consignment_fee', 'ld', coalesce(p->>'ld', '0'))
                         || CASE WHEN p ? 'supersedes' THEN jsonb_build_object('orig', (SELECT id FROM sales.invoice_line WHERE invoice_id = (p->>'original')::uuid)) ELSE '{}'::jsonb END || CASE WHEN p ? 'no_ag' THEN '{}'::jsonb ELSE jsonb_build_object('ag', a.id) END);
  INSERT INTO sales.consignment_fee_entry (tenant_id, invoice_id, invoice_line_id, entry_id)
  SELECT core.current_tenant_id(), v_inv, v_lid, entry_id FROM cs_fee_pick;
  PERFORM public.c_totals(v_inv);
  SELECT * INTO h FROM sales.invoice WHERE id = v_inv;
  n := public.c_num(h.company_id, 'sales.' || h.doc_kind, v_inv);
  SELECT coalesce(jsonb_agg(jsonb_build_object('key', z.key, 'dr', (z.value)::numeric)
           || CASE WHEN z.key IN ('sales.receivable','sales.consignment_agency_clearing') THEN jsonb_build_object('party', h.customer_party_id)
                   ELSE '{}'::jsonb END), '[]')
    INTO v_sl FROM jsonb_each_text(sales.invoice_gl_expected(h)) z WHERE (z.value)::numeric <> 0;
  j := public.c_jr(h.company_id, v_date, 'sales', 'sales.' || h.doc_kind, v_inv, 'post', v_sl);
  UPDATE sales.invoice SET status = 'posted', number_issued_id = n, doc_no = public.c_no(n), issued_at = now(), posted_at = now(),
         gl_journal_id = j WHERE id = v_inv;
  RETURN v_inv;
END $$;
GRANT EXECUTE ON FUNCTION public.cs_fee(jsonb) TO hk_app;
SET ROLE hk_app;
DO $$
DECLARE i uuid; j uuid; f uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM cs_doc('{"ag":"AGA","type":"receipt","date":"2026-05-05","post":true,"lines":[{"sku":"CO","qty":5}]}');
  -- CO × ۲ به ۲٬۰۰۰٬۰۰۰ (مالیات ۱۰٪): خالص ۴٬۰۰۰٬۰۰۰ + مالیات ۴۰۰٬۰۰۰ مال امانت‌گذار؛ حق‌العمل ۱۵٪ = ۶۰۰٬۰۰۰ همان لحظهٔ فروش درآمد
  -- فروشگاه است (تعهدی؛ CSG-AT-07) و از واسط امانت‌گذار کم می‌شود
  i := cs_sale('{"date":"2026-06-11","lines":[{"sku":"CO","qty":2,"price":2000000,"ag":"AGA","key":"CS.L2","alloc":[{"ag":"AGA","qty":2}]}]}');
  INSERT INTO public.c_key VALUES ('CS.INV2', i) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  j := (SELECT gl_journal_id FROM sales.invoice WHERE id = i);
  PERFORM c_ok((SELECT coalesce(sum(credit_base), 0) FROM ledger.v_journal_line WHERE journal_id = j
                  AND posting_key IN ('sales.revenue','tax.vat_payable')) = 0
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.consignment_commission_income') = 600000
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.consignment_agency_clearing') = 3800000
               AND (SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.receivable') = 4400000
               AND (SELECT stock_journal_id FROM sales.invoice WHERE id = i) IS NULL,
               'T100 agency sale: no goods revenue or VAT for the shop; commission is earned at sale (CSG-AT-07), the rest is the consignor''s clearing');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"CO","qty":1,"price":2000000,"ag":"AGA","alloc":[{"ag":"AGA","qty":1}]}],"agency_no_accrual":true}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T100 CSG-AT-07 an agency sale that leaves the commission in the consignor clearing is refused');
  PERFORM c_ok((SELECT commission_base = 600000 AND liability_base = 4400000 AND sale_tax_base = 400000 FROM inventory.consignment_entry WHERE source_doc_id = i),
               'T100 agency entry: commission on net recorded; liability = the whole sale money');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"CO","qty":1,"price":2000000,"ag":"AGA","alloc":[{"ag":"AGA","qty":1}]}],"agency_as_revenue":true}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T100 an agency line is never booked as shop revenue');
  PERFORM c_err($q$SELECT cs_sale('{"lines":[{"sku":"CO","qty":1,"price":2000000,"alloc":[{"ag":"AGA","qty":1}]}]}')$q$,
                'HK_SALES_CONSIGN_LINE', 'T100 an agency line declares its agreement');
  -- فاکتور حق‌العمل (INV-CSG-09): خدمت ۶۰۰٬۰۰۰ + مالیات به امانت‌گذار CS2؛ درآمد حق‌العمل فقط همین‌جا
  PERFORM c_err($q$SELECT cs_fee('{"ag":"AGA","price_off":1}')$q$, 'HK_SALES_CONSIGN_FEE:', 'T100 fee = Σ commission of the billed entries');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"AGA","customer":"CS1"}')$q$, 'HK_SALES_CONSIGN_FEE:', 'T100 the fee invoice bills the agreement''s consignor');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"AGA","sku":"X"}')$q$, 'HK_SALES_CONSIGN_FEE_LINE', 'T100 a fee line is a service line');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"AGA","no_ag":true}')$q$, 'HK_SALES_CONSIGN_FEE_LINE', 'T100 a fee line names its agency agreement');
  PERFORM c_err(format($q$SELECT cs_fee('{"ag":"AGA","price_off":1000,"entries":["%s"]}')$q$,
                       (SELECT id FROM inventory.consignment_entry WHERE source_doc_id = k('CS.INV1') LIMIT 1)),
                'HK_SALES_CONSIGN_FEE:', 'T100 only entries of the fee line''s agreement are billed');
  -- کسری به عهدهٔ فروشگاه زیر قرارداد حق‌العملی (پس از دورهٔ تسویهٔ T103) تعهد تسویه است، نه حق‌العمل
  PERFORM cs_doc('{"ag":"AGA","type":"adjustment","date":"2026-07-05","post":true,"lines":[{"sku":"CO","qty":1,"dir":"out"}]}');
  PERFORM c_err(format($q$SELECT cs_fee('{"ag":"AGA","date":"2026-07-06","price_off":1000,"entries":["%s"]}')$q$,
                       (SELECT id FROM inventory.consignment_entry WHERE agreement_id = k('AGA') AND entry_kind = 'shrinkage')),
                'HK_SALES_CONSIGN_FEE:', 'T100 a shortage entry is never billed as commission');
  f := cs_fee('{"ag":"AGA","date":"2026-06-30"}');
  INSERT INTO public.c_key VALUES ('CS.FEE1', f) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  j := (SELECT gl_journal_id FROM sales.invoice WHERE id = f);
  PERFORM c_ok((SELECT coalesce(sum(credit_base), 0) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.consignment_commission_income') = 0
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.consignment_agency_clearing') = 600000
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'tax.vat_payable') = 60000
               AND (SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = j AND posting_key = 'sales.receivable') = 660000
               AND (SELECT count(*) FROM sales.v_consignment_fee_status WHERE agreement_id = k('AGA') AND fee_invoice_id = f) = 1,
               'T100 the fee invoice bills the commission already earned (clearing back to the consignor''s receivable) plus its VAT');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"AGA","entries":[],"price_off":1000}')$q$, 'HK_SALES_CONSIGN_FEE:', 'T100 a fee line bills at least one entry');
  PERFORM c_err(format($q$SELECT cs_fee('{"ag":"AGA","entries":["%s"]}')$q$, (SELECT id FROM inventory.consignment_entry WHERE source_doc_id = k('CS.INV2'))),
                'HK_SALES_CONSIGN_FEE:', 'T100 an entry is billed by one posted fee invoice');
  PERFORM c_err(format($q$INSERT INTO sales.consignment_fee_entry (tenant_id, invoice_id, invoice_line_id, entry_id)
                          SELECT k('A'), %L, l.id, e.id FROM sales.invoice_line l, inventory.consignment_entry e
                           WHERE l.invoice_id = %L AND e.source_doc_id = k('CS.INV1') LIMIT 1$q$, f, f),
                'HK_COMMERCE_DOC_IMMUTABLE', 'T100 links of a posted fee invoice are immutable');
END $$;

-- ---------- T101 (INV-CSG-07، INV-CSG-10): برگشت امانی، سقف، ابطال و اصلاحی ----------
DO $$
DECLARE r uuid; c uuid;
BEGIN
  PERFORM c_ctx('A');
  -- برگشت یک عدد امانی از فاکتور ۱ به همان قرارداد (قرینهٔ تعهد با شرایط فروش اصلی)
  r := cs_sale(format('{"kind":"return","date":"2026-06-12","original":"%s","lines":[{"sku":"SH","qty":1,"price":1500000,"orig":"%s","alloc":[{"ag":"AGP","qty":1}]}]}',
                      k('CS.INV1'), k('CS.L1'))::jsonb);
  PERFORM c_ok((SELECT entry_kind = 'sale_return' AND qty_base = -1 AND liability_base = -600000 FROM inventory.consignment_entry WHERE source_doc_id = r),
               'T101 a consigned return reverses the liability at the original terms');
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = 9,
               'T101 the returned unit is consigned stock again');
  PERFORM c_err(format($q$SELECT cs_sale('{"kind":"return","date":"2026-06-12","original":"%s","lines":[{"sku":"SH","qty":2,"price":1500000,"orig":"%s","alloc":[{"ag":"AGP","qty":2}]}]}')$q$,
                       k('CS.INV1'), k('CS.L1')), 'HK_SALES_CONSIGN_RETURN', 'T101 consigned returns do not exceed what that agreement sold');
  PERFORM c_err(format($q$SELECT cs_sale('{"kind":"return","date":"2026-06-12","original":"%s","lines":[{"sku":"SH","qty":1,"price":1500000,"orig":"%s","alloc":[{"ag":"AGD","qty":1}]}]}')$q$,
                       k('CS.INV1'), k('CS.L1')), 'HK_SALES_RETURN_COST|HK_SALES_CONSIGN', 'T101 a return goes back to the agreement it was sold from');
  -- ابطال فاکتور امانی: هر حرکت و هر ردیف تعهد برگشت می‌خورد
  c := cs_sale('{"date":"2026-06-13","lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}]}');
  PERFORM c_err(format($q$SELECT cs_cancel(%L, '{"no_entry_rev":true}')$q$, c), 'HK_INV_CONSIGN_ENTRY_REVERSAL',
                'T101 cancelling reverses every liability entry');
  PERFORM c_err(format($q$SELECT cs_cancel(%L, '{"bad_rev":true}')$q$, c), 'HK_INV_CONSIGN_ENTRY', 'T101 the reversal entry mirrors the original');
  PERFORM cs_cancel(c);
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = c) = 'cancelled'
               AND (SELECT sum(liability_base) FROM inventory.consignment_entry WHERE source_doc_id = c) = 0,
               'T101 a cancelled consigned sale nets its liability to zero');
  -- اصلاحی فاکتور حق‌العملی ممنوع (برگشت و فروش دوباره)
  PERFORM c_err(format($q$SELECT cs_sale('{"kind":"correction","date":"2026-06-14","original":"%1$s","supersedes":"%1$s","lines":[{"sku":"CO","qty":2,"price":1900000,"ag":"AGA","orig":"%2$s"}]}')$q$,
                       k('CS.INV2'), k('CS.L2')),
                'HK_SALES_CONSIGN_CORRECTION', 'T101 agency/commission consigned lines are corrected by return and resale, not by a corrective invoice');
END $$;

-- ---------- T102 (INV-CSG-03، INV-CSG-11): برگشت به امانت‌گذار، کسری و اضافی، انتقال، ابطال سند امانی ----------
DO $$
DECLARE d uuid;
BEGIN
  PERFORM c_ctx('A');
  -- کسری با فروشگاه (AGP): ردیف تعهد به بهای توافقی و سند کسری
  d := cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-06-20","post":true,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}');
  INSERT INTO public.c_key VALUES ('CSD.ADJ', d) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT entry_kind = 'shrinkage' AND liability_base = 600000 FROM inventory.consignment_entry WHERE source_doc_id = d)
               AND (SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)
                      AND posting_key = 'inventory.consignment_shrinkage') = 600000,
               'T102 a holder-borne shortage is owed to the consignor and expensed');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-06-20","post":true,"no_entry":true,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}')$q$,
                'HK_INV_CONSIGN_SHRINKAGE', 'T102 a holder-borne shortage needs its liability entry');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-06-20","post":true,"entry_off":7,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}')$q$,
                'HK_INV_CONSIGN_SHRINKAGE', 'T102 the shortage is valued at the line''s settlement value');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-06-20","post":true,"gl_off":3,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T102 the shortage journal equals the liability');
  -- کسری با مالک (AGC، اضافی سپس کسری): بی‌تعهد؛ ثبت تعهد کسری برای آن رد می‌شود
  PERFORM cs_doc('{"ag":"AGC","type":"receipt","date":"2026-06-01","post":true,"lines":[{"sku":"SH","qty":4}]}');
  PERFORM cs_doc('{"ag":"AGC","type":"adjustment","date":"2026-06-21","post":true,"lines":[{"sku":"SH","qty":1,"dir":"in"}]}');
  d := cs_doc('{"ag":"AGC","type":"adjustment","date":"2026-06-21","post":true,"lines":[{"sku":"SH","qty":2,"dir":"out"}]}');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.consignment_entry WHERE source_doc_id = d)
               AND (SELECT qty FROM inventory.stock_balance WHERE variant_id = k('V.SH') AND consignment_agreement_id = k('AGC')) = 3,
               'T102 an owner-borne shortage only reduces consigned quantity');
  -- برگشت به امانت‌گذار: قاعدهٔ قرارداد (AGC فقط پایان دوره) و انتقال بین انبارها
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGC","type":"return","date":"2026-06-22","post":true,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_RETURN_POLICY', 'T102 the agreement return policy is enforced');
  d := cs_doc('{"ag":"AGP","type":"return","date":"2026-06-22","post":true,"lines":[{"sku":"SH","qty":2}]}');
  INSERT INTO public.c_key VALUES ('CSD.RET', d) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = 6,
               'T102 unsold goods returned to the consignor');
  d := cs_doc(format('{"ag":"AGP","type":"transfer","date":"2026-06-23","post":true,"to_wh":"%s","lines":[{"sku":"SH","qty":1}]}', k('W9'))::jsonb);
  PERFORM c_ok((SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W9') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = 1,
               'T102 consigned transfer keeps the ownership');
  -- ابطال سند امانی: حرکت‌ها و ردیف‌ها برگشت خورده باشند
  PERFORM c_err($q$UPDATE inventory.consignment_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون',
                       cancel_journal_id = gl_journal_id WHERE id = k('CSD.ADJ')$q$, 'HK_INV_CONSIGN_DOC_CANCEL',
                'T102 cancelling a consignment document needs every move reversed');
END $$;
-- همان در تراکنش بعدی: دیگر حرکت تازه‌ای در صف راستی‌آزمایی حرکت امانی نیست و فقط نگهبان خود سند آن را می‌گیرد
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$UPDATE inventory.consignment_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون',
                       cancel_journal_id = gl_journal_id WHERE id = k('CSD.ADJ')$q$,
                'HK_INV_CONSIGN_DOC_CANCEL: every stock move of a cancelled consignment document',
                'T102 cancelling a document of an earlier transaction needs every move reversed');
END $$;

-- ---------- T103 (INV-CSG-12..14): صورت‌حساب تسویهٔ امانی ----------
DO $$
DECLARE s uuid; v_e uuid;
BEGIN
  PERFORM c_ctx('A');
  -- AGP تا ۳۱ خرداد: فروش ۲ (۱٬۲۰۰٬۰۰۰) − برگشت ۱ (۶۰۰٬۰۰۰) + کسری ۱ (۶۰۰٬۰۰۰) + ابطال (خالص صفر) = ۱٬۲۰۰٬۰۰۰ + مالیات صورتحساب امانت‌گذار
  s := cs_settle('{"ag":"AGP","date":"2026-06-30","period_to":"2026-06-30","vat_input":120000,"post":true}');
  INSERT INTO public.c_key VALUES ('CS.SET1', s) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT accrued_total = 1200000 AND payable_amount = 1320000 AND status = 'posted' FROM purchase.consignment_settlement WHERE id = s),
               'T103 settlement turns sold, returned and shortage entries into one payable');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM purchase.v_consignment_aging WHERE agreement_id = k('AGP'))
               AND (SELECT count(*) FROM purchase.v_consignment_statement WHERE agreement_id = k('AGP') AND settlement_id = s) >= 3,
               'T103 statement and aging views follow settlements');
  -- هر ردیف یک‌بار؛ قرارداد/مدل/جمع‌ها/GL درست
  SELECT entry_id INTO v_e FROM purchase.consignment_settlement_line WHERE settlement_id = s LIMIT 1;
  PERFORM c_err(format($q$SELECT cs_settle('{"ag":"AGP","date":"2026-06-30","period_to":"2026-06-30","entries":["%s"],"post":true}')$q$, v_e),
                'HK_PUR_CONSIGN_SETTLEMENT_DUPLICATE', 'T103 an entry is settled once');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"AGP","date":"2026-06-30","period_to":"2026-06-30","vat_input":100,"post":true}')$q$, 'HK_PUR_CONSIGN_SETTLEMENT_EMPTY',
                'T103 a settlement without entries is refused');
  PERFORM c_err(format($q$SELECT cs_settle('{"ag":"AGD","date":"2026-06-30","period_to":"2026-06-30","entries":["%s"],"post":true}')$q$, v_e),
                'HK_PUR_CONSIGN_SETTLEMENT_ENTRY|HK_PUR_CONSIGN_SETTLEMENT_DUPLICATE', 'T103 entries of another agreement are refused');
  PERFORM c_err(format($q$SELECT cs_settle('{"ag":"AGA","date":"2026-06-10","period_to":"2026-06-10","post":true,"entries":["%s"]}')$q$,
                       (SELECT id FROM inventory.consignment_entry WHERE source_doc_id = k('CS.INV2'))),
                'HK_PUR_CONSIGN_SETTLEMENT_ENTRY', 'T103 entries after period_to are not settled');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"AGA","date":"2026-06-30","period_to":"2026-06-30","post":true,"party":"CS1"}')$q$,
                'HK_PUR_CONSIGN_SETTLEMENT_AGREEMENT', 'T103 the settlement party is the consignor of the agreement');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"AGA","date":"2026-06-30","period_to":"2026-06-30","post":true,"totals_off":5}')$q$,
                'HK_PUR_CONSIGN_SETTLEMENT_TOTALS', 'T103 settlement totals equal the entries');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"AGA","date":"2026-06-30","period_to":"2026-06-30","post":true,"gl_off":5}')$q$,
                'HK_COMMERCE_GL_AMOUNT', 'T103 settlement journal equals its amounts');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"AGA","date":"2026-06-30","period_to":"2026-06-30","vat_input":1,"post":true}')$q$,
                'csettle_model', 'T103 the agency model has no consignor VAT invoice (the goods VAT is the consignor''s, passed through)');
  -- تسویهٔ حق‌العملی: تمام پول فروش ۴٬۴۰۰٬۰۰۰ پرداختنی امانت‌گذار؛ حق‌العمل + مالیاتش (۶۶۰٬۰۰۰) دریافتنی فاکتور حق‌العمل است و
  -- treasury آن دو را تهاتر می‌کند (خالص پرداخت ۳٬۷۴۰٬۰۰۰)
  s := cs_settle('{"ag":"AGA","date":"2026-06-30","period_to":"2026-06-30","post":true}');
  INSERT INTO public.c_key VALUES ('CS.SET2', s) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT agency_total = 4400000 AND commission_total = 600000 AND payable_amount = 4400000 FROM purchase.consignment_settlement WHERE id = s)
               AND (SELECT sum(debit_base) - sum(credit_base) FROM ledger.v_journal_line
                     WHERE posting_key = 'sales.consignment_agency_clearing' AND company_id = k('CA')) = 0,
               'T103 agency settlement empties the consignor clearing account into one payable');
  -- ابطال تسویه فقط با سند برگشت
  PERFORM c_err(format($q$UPDATE purchase.consignment_settlement SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون',
                          cancel_journal_id = gl_journal_id WHERE id = %L$q$, s), 'HK_COMMERCE_GL_NOT_REVERSED|HK_COMMERCE_GL_LINK',
                'T103 a cancelled settlement reverses its journal');
END $$;

-- ---------- T104 (INV-CSG-15، INV-CSG-16): کالای ما نزد امانت‌گیر و گزارش فروش او ----------
RESET ROLE;
-- فاکتور فروش از انبار امانت‌گیر WC و گزارش امانت‌گیر AGO (شبیه سرویس ConsigneeReportService، در یک تراکنش):
-- {"ag","party","customer","date","report_date","lines":[{"sku","qty","price","ld","reported","commission","kind","unreported"}],"no_report",
--  "no_post","with_journal","commission_total"} — گزینه‌ها کاوش منفی‌اند؛ خروجی = شناسهٔ گزارش (یا فاکتور اگر no_report)
CREATE OR REPLACE FUNCTION public.cs_creport(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE i uuid; r uuid := uuidv7(); l jsonb; ln int := 0; v_l uuid; v_d date := coalesce((p->>'date')::date, DATE '2026-06-27');
BEGIN
  i := public.c_inv(jsonb_build_object('customer', coalesce(public.k(p->>'customer'), public.k('CE1')), 'wh', coalesce(public.k(p->>'wh'), public.k('WC')),
                                       'date', v_d));
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1;
    PERFORM public.c_line(i, ln, l->>'sku', (l->>'qty')::numeric, (l->>'price')::numeric, jsonb_build_object('ld', coalesce(l->>'ld', '0')));
  END LOOP;
  PERFORM public.c_post(i);
  IF p ? 'no_report' THEN RETURN i; END IF;
  INSERT INTO sales.consignee_report (tenant_id, id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to, sales_invoice_id,
                                      commission_total)
  VALUES (core.current_tenant_id(), r, public.k('CA'), public.k('BA'), coalesce(public.k(p->>'ag'), public.k('AGO')),
          coalesce(public.k(p->>'party'), public.k('CE1')), coalesce((p->>'report_date')::date, v_d), DATE '2026-06-01', v_d, i,
          coalesce((p->>'commission_total')::numeric,
                   (SELECT coalesce(sum((x->>'commission')::numeric), 0) FROM jsonb_array_elements(p->'lines') x)));
  ln := 0;
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1;
    CONTINUE WHEN l ? 'unreported';
    SELECT id INTO v_l FROM sales.invoice_line WHERE invoice_id = i AND line_no = ln;
    INSERT INTO sales.consignee_report_line (tenant_id, report_id, line_no, item_id, variant_id, qty_base, reported_unit_price, commission_amount,
                                             invoice_line_id, line_kind)
    VALUES (core.current_tenant_id(), r, ln, public.k('I.' || (l->>'sku')), public.k('V.' || (l->>'sku')), (l->>'qty')::numeric,
            coalesce((l->>'reported')::numeric, (l->>'price')::numeric), coalesce((l->>'commission')::numeric, 0), v_l, coalesce(l->>'kind', 'sale'));
  END LOOP;
  IF NOT p ? 'no_post' THEN
    PERFORM public.cs_report_post(r, CASE WHEN p ? 'with_journal' THEN '{"with_journal":true}'::jsonb ELSE '{}'::jsonb END);
  END IF;
  RETURN r;
END $$;
-- ثبت گزارش امانت‌گیر: شماره و وضعیت؛ حق‌العمل امانت‌گیر در قیمت فاکتور است و سند جدا ندارد (CSG-AT-12)؛ گزینهٔ منفی with_journal
CREATE OR REPLACE FUNCTION public.cs_report_post(p_report uuid, p jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql AS $$
DECLARE r sales.consignee_report; n uuid; j uuid;
BEGIN
  SELECT * INTO r FROM sales.consignee_report WHERE id = p_report;
  IF p ? 'with_journal' THEN
    j := public.c_jr(r.company_id, r.doc_date, 'sales', 'sales.consignee_report', r.id, 'post',
                     jsonb_build_array(jsonb_build_object('key', 'sales.consignment_commission_expense', 'dr', greatest(r.commission_total, 1)),
                                       jsonb_build_object('key', 'sales.receivable', 'cr', greatest(r.commission_total, 1), 'party', r.party_id)));
  END IF;
  n := public.c_num(r.company_id, 'sales.consignee_report', r.id);
  UPDATE sales.consignee_report SET status = 'posted', number_issued_id = n, doc_no = public.c_no(n), posted_at = now(),
         commission_journal_id = j WHERE id = p_report;
END $$;
GRANT EXECUTE ON FUNCTION public.cs_creport(jsonb), public.cs_report_post(uuid, jsonb) TO hk_app;
SET ROLE hk_app;
DO $$
DECLARE v_out uuid; v_in uuid; i uuid; r uuid; v_acct uuid; doc uuid := uuidv7(); v_l uuid;
BEGIN
  PERFORM c_ctx('A');
  -- انتقال ۶ عدد X از W1 به WC (کالای خودمان، به بها؛ حساب «کالای امانی نزد دیگران»)
  SELECT a.account_id INTO v_acct FROM ledger.resolve_account(k('CA'), 'inventory.consigned_out', '2026-06-01', '{}'::jsonb) a;
  PERFORM c_mv('CA','W1','X','receipt',6,'2026-06-01','{"value":1200000}');
  v_out := c_mv('CA','W1','X','transfer_out',-6,'2026-06-02', jsonb_build_object('doc', doc));
  v_in := c_mv('CA','WC','X','transfer_in',6,'2026-06-02', jsonb_build_object('doc', doc, 'rule', 'source', 'src', v_out, 'acct', v_acct));
  PERFORM c_ok((SELECT qty FROM sales.v_consignee_stock WHERE warehouse_id = k('WC') AND variant_id = k('V.X')) = 6
               AND (SELECT value FROM sales.v_consignee_stock WHERE warehouse_id = k('WC') AND variant_id = k('V.X')) > 0
               AND (SELECT code FROM ledger.account WHERE id = v_acct) = '1403',
               'T104 goods placed with the consignee stay our inventory at cost (1403)');
  PERFORM c_err(format($q$SELECT c_mv('CA','WC','X','transfer_in',1,'2026-06-02', jsonb_build_object('rule','source','src',%L,'acct',%L))$q$, v_out,
                       (SELECT a.account_id FROM ledger.resolve_account(k('CA'), 'inventory.asset', '2026-06-02', '{}'::jsonb) a)),
                'HK_INV_CONSIGNEE_ACCOUNT', 'T104 goods at a consignee sit on the consigned-out account, not the shop inventory account');
  PERFORM c_err($q$SELECT c_mv('CA','WC','X','sale_issue',-7,'2026-06-03','{"module":"sales","doc_type":"sales.invoice"}')$q$, 'HK_INV_NEGATIVE_STOCK',
                'T104 a consignee warehouse never goes negative');
  -- فاکتور به امانت‌گیر از WC به قیمت توافقی (۲ × ۲۵۰٬۰۰۰) و گزارش، در یک تراکنش
  r := cs_creport('{"date":"2026-06-25","lines":[{"sku":"X","qty":2,"price":250000,"reported":400000}]}');
  INSERT INTO public.c_key VALUES ('CS.REP1', r) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT status FROM sales.consignee_report WHERE id = r) = 'posted'
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('WC') AND variant_id = k('V.X')) = 4,
               'T104 consignee report bills the consignee at the agreed price from the consignee warehouse');
  -- پیش‌نویس کاوش منفی (ثبت در بلوک بعد): گزارش روی قرارداد ورودی
  r := uuidv7();
  INSERT INTO sales.consignee_report (tenant_id, id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to, sales_invoice_id)
  VALUES (k('A'), r, k('CA'), k('BA'), k('AGP'), k('CE1'), '2026-06-25', '2026-06-01', '2026-06-25', k('CS.INV1'));
  PERFORM set_config('hk.t104_bad_ag', r::text, false);
  -- کالای کمیسیونی NOD نزد امانت‌گیر
  PERFORM c_mv('CA','W1','NOD','receipt',3,'2026-06-01','{"value":300000}');
  PERFORM c_mv('CA','WC','NOD','transfer_in',3,'2026-06-02', jsonb_build_object('rule','source','src', c_mv('CA','W1','NOD','transfer_out',-3,'2026-06-02')));
END $$;
DO $$
DECLARE r uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT cs_report_post(current_setting('hk.t104_bad_ag')::uuid)$q$, 'HK_SALES_CONSIGNEE_REPORT_AGREEMENT',
                'T104 a report belongs to a live outbound agreement of the consignee');
  -- CSG-AT-15، D4R-DB-10: فروش از انبار امانت‌گیر فقط به خود امانت‌گیر و فقط با گزارش ثبت‌شده (INV-CSG-15)
  PERFORM c_err($q$SELECT cs_creport('{"customer":"C2","date":"2026-06-26","no_report":true,"lines":[{"sku":"X","qty":1,"price":250000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T104 CSG-AT-15 a consignee warehouse never sells to another customer');
  PERFORM c_err($q$SELECT cs_creport('{"date":"2026-06-26","no_report":true,"lines":[{"sku":"X","qty":1,"price":250000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T104 D4R-DB-10 a consignee sale needs a posted consignee report in the same transaction');
  -- جهش mutation:commerce: فاکتور مشتری امانت‌گیر از انبار خود فروشگاه (نه انبار امانت‌گیر قرارداد) پایهٔ گزارش نیست
  PERFORM c_err($q$SELECT cs_creport('{"wh":"W1","date":"2026-06-26","lines":[{"sku":"X","qty":1,"price":250000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T104 a report bills an invoice issued from the agreement''s consignee warehouse');
  PERFORM c_err($q$SELECT cs_creport('{"date":"2026-06-28","lines":[{"sku":"X","qty":1,"price":250000},{"sku":"X","qty":1,"price":250000,"unreported":true}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T104 every invoice line is reported');
  -- CSG-AT-12، FLOW-11: مبنای کمیسیونی — فاکتور به امانت‌گیر به خالص دریافتی ما (۳۰۰٬۰۰۰ × ۰٫۹ = ۲۷۰٬۰۰۰)، حق‌العمل فقط ثبت گزارش
  PERFORM c_err($q$SELECT cs_creport('{"lines":[{"sku":"NOD","qty":2,"price":300000,"reported":300000,"commission":60000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T104 CSG-AT-12 a commission-basis consignee is invoiced at the net price it pays');
  PERFORM c_err($q$SELECT cs_creport('{"lines":[{"sku":"NOD","qty":2,"price":270000,"reported":300000,"commission":60000}],"with_journal":true}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_COMMISSION', 'T104 CSG-AT-12 the consignee commission is not a separate expense journal');
  PERFORM c_err($q$SELECT cs_creport('{"lines":[{"sku":"NOD","qty":2,"price":270000,"reported":300000,"commission":59000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T104 commission = reported price × quantity × agreement percent');
  PERFORM c_err($q$SELECT cs_creport('{"lines":[{"sku":"NOD","qty":2,"price":270000,"reported":300000,"commission":60000}],"commission_total":1}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_COMMISSION', 'T104 report commission = Σ lines');
  r := cs_creport('{"lines":[{"sku":"NOD","qty":2,"price":270000,"reported":300000,"commission":60000}]}');
  PERFORM c_ok((SELECT status = 'posted' AND commission_total = 60000 AND commission_journal_id IS NULL FROM sales.consignee_report WHERE id = r)
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id =
                      (SELECT sales_invoice_id FROM sales.consignee_report WHERE id = r)) AND posting_key = 'sales.revenue') = 540000,
               'T104 commission-basis consignee report posted: revenue = the net price the consignee pays, no commission journal');
  -- CSG-AT-16: کسری نزد امانت‌گیری که کسری با اوست (AGO: holder) خروج تعدیل ما نیست؛ سطر «کسری» گزارش آن را به او می‌فروشد
  PERFORM c_err($q$SELECT c_mv('CA','WC','X','adjust_out',-1,'2026-06-29')$q$, 'HK_INV_CONSIGNEE_SHORTAGE',
                'T104 CSG-AT-16 a shortage at a holder-borne consignee is not written off');
  PERFORM c_err($q$SELECT cs_creport('{"date":"2026-06-29","lines":[{"sku":"X","qty":1,"price":200000,"kind":"shortage"}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T104 CSG-AT-16 a consignee shortage is billed at the agreed price');
  r := cs_creport('{"date":"2026-06-29","lines":[{"sku":"X","qty":1,"price":250000,"kind":"shortage"}]}');
  PERFORM c_ok((SELECT status FROM sales.consignee_report WHERE id = r) = 'posted'
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('WC') AND variant_id = k('V.X')) = 3,
               'T104 CSG-AT-16 the consignee buys its shortage through a shortage report line');
  -- ابطال: گزارش فقط همراه فاکتورش و فاکتور فقط همراه گزارشش (D4R-DB-11)
  PERFORM c_err($q$UPDATE sales.consignee_report SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون',
                   cancel_journal_id = NULL WHERE id = k('CS.REP1')$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T104 a report is cancelled with its invoice');
  PERFORM c_err($q$SELECT c_cancel((SELECT sales_invoice_id FROM sales.consignee_report WHERE id = k('CS.REP1')))$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T104 D4R-DB-11 a consignee invoice is cancelled with its report');
END $$;

-- ---------- T105 (INV-CSG-02): بستن قرارداد فقط با موجودی امانی صفر؛ گذار suspended ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('AGP')$q$, 'HK_INV_CONSIGN_AGREEMENT_CLOSE',
                'T105 an agreement with consigned stock cannot be closed');
  UPDATE inventory.consignment_agreement SET status = 'suspended' WHERE id = k('AGD');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGD","type":"receipt","date":"2026-07-01","post":true,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_AGREEMENT_STATE', 'T105 a suspended agreement takes no receipts');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('AGD');
  PERFORM c_ok((SELECT status FROM inventory.consignment_agreement WHERE id = k('AGD')) = 'closed', 'T105 an agreement without consigned stock closes');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active' WHERE id = k('AGD')$q$, 'HK_INV_CONSIGN_AGREEMENT', 'T105 closed is terminal');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
                   VALUES (k('A'), k('AGD'), k('I.SH'), k('V.SH'), '2026-07-01', 'agreed_cost', 1)$q$, 'HK_INV_CONSIGN_LINE', 'T105 no lines on a closed agreement');
  UPDATE inventory.consignment_agreement_line SET is_active = false WHERE agreement_id = k('AGC') AND variant_id = k('V.SH');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGC","type":"receipt","date":"2026-07-02","post":true,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_NOT_ELIGIBLE', 'T105 a deactivated line accepts no new consigned stock');
END $$;

-- ---------- T106 (INV-COM-01/03 برای امانی): کاتالوگ‌ها، جداسازی مستأجر، فقط‌خواندنی ----------
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT count(*) FROM ledger.posting_key WHERE key LIKE '%consign%') = 9, 'T106 consignment posting keys registered');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM ledger.mapping_gaps(k('CA'), '2026-06-30') g WHERE g.posting_key LIKE '%consign%'),
               'T106 the default chart maps every consignment key (D3-7)');
  PERFORM c_ok((SELECT count(*) FROM core.permission WHERE code LIKE '%consign%') = 7
               AND (SELECT count(*) FROM core.export_table_registry WHERE table_name LIKE 'consign%') = 10
               AND EXISTS (SELECT 1 FROM core.setting_def WHERE key = 'inventory.consignment.consume_order' AND default_value = '"owned_first"'),
               'T106 permissions, export registry and consume-order setting registered');
  PERFORM c_ok(EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'inventory.consignment_entry'::regclass AND tgname = '0_actor_via_guard')
               AND EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'purchase.consignment_settlement'::regclass AND tgname = '0_actor_via_guard'),
               'T106 the assistant cannot post consignment documents');
END $$;
DO $$
DECLARE n bigint;
BEGIN
  PERFORM c_ctx('B');
  SELECT count(*) INTO n FROM (
    SELECT id FROM inventory.consignment_agreement UNION ALL SELECT id FROM inventory.consignment_agreement_line
    UNION ALL SELECT id FROM inventory.consignment_doc UNION ALL SELECT id FROM inventory.consignment_doc_line
    UNION ALL SELECT id FROM inventory.consignment_entry UNION ALL SELECT id FROM purchase.consignment_settlement
    UNION ALL SELECT id FROM purchase.consignment_settlement_line UNION ALL SELECT id FROM sales.consignee_report
    UNION ALL SELECT id FROM sales.consignee_report_line UNION ALL SELECT agreement_id FROM inventory.v_consigned_stock
    UNION ALL SELECT entry_id FROM purchase.v_consignment_statement) x;
  PERFORM c_ok(n = 0, 'T106 tenant B sees no consignment data of tenant A');
  PERFORM c_err($q$INSERT INTO inventory.consignment_doc (tenant_id, company_id, agreement_id, doc_type, doc_date, warehouse_id)
                   VALUES (k('B'), k('CB'), k('AGP'), 'receipt', '2026-06-01', k('W1'))$q$, '23503', 'T106 cannot reference another tenant''s agreement');
  -- D3-7: شرکت بی‌سرفصل (CB) — فعال‌سازی قرارداد با کار راه‌اندازی پیشاپیش می‌ایستد
  INSERT INTO parties.party (tenant_id, id, code, person_type, name) VALUES (k('B'), '30b00000-0000-7000-8000-00000000a501', 'BCS', 'legal', 'امانت‌گذار ب');
  INSERT INTO parties.party_role (tenant_id, party_id, role) VALUES (k('B'), '30b00000-0000-7000-8000-00000000a501', 'consignor');
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency)
  VALUES (k('B'), '30b00000-0000-7000-8000-00000000c601', k('CB'), 'in', '30b00000-0000-7000-8000-00000000a501', 'BAG', '2026-03-21', 'IRR');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.consignment_setup_tasks(k('CB'), ARRAY['consignment.in.principal']) t
                        WHERE t.posting_key = 'inventory.consignment_accrued' AND t.problem = 'unmapped'),
               'T106 setup tasks name the unmapped consignment keys');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now() WHERE id = '30b00000-0000-7000-8000-00000000c601'$q$,
                'HK_INV_CONSIGN_SETUP', 'T106 a missing mapping blocks activation up front (D3-7)');
END $$;
RESET ROLE;
SET ROLE hk_readonly;
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_ok((SELECT count(*) FROM inventory.consignment_entry) > 0, 'T106 readonly reads consignment');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency)
                   VALUES (k('A'), k('CA'), 'in', k('CS1'), 'RO', '2026-03-21', 'IRR')$q$, '42501', 'T106 readonly cannot write consignment');
END $$;
RESET ROLE;

-- ---------- T107 (INV-CSG-06): تخصیص قطعی مالکیت در فروش و برگشت؛ فروش آفلاین بیش از موجودی امانی ----------
SET ROLE hk_app;
DO $$
DECLARE v_own numeric; v_tot numeric; v_n int; r record;
BEGIN
  PERFORM c_ctx('A');
  SELECT coalesce(sum(qty), 0) INTO v_own FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id IS NULL;
  PERFORM c_ok(v_own > 0, 'T107 fixture: own SH stock in W1');
  -- owned_first (پیش‌فرض): اول خود فروشگاه، بعد قراردادها به ترتیب FIFO قرارداد
  SELECT * INTO r FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, v_own + 1, '2026-07-10') LIMIT 1;
  SELECT sum(qty), count(*) INTO v_tot, v_n FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, v_own + 1, '2026-07-10');
  PERFORM c_ok(r.consignment_agreement_id IS NULL AND r.qty = v_own AND v_tot = v_own + 1 AND v_n = 2,
               'T107 owned_first consumes own stock first, then the oldest live agreement');
  -- AGC (سطر غیرفعال از T105 ولی ۳ عدد موجود؛ D4R-DB-03) با همان activated_at و کد کوچک‌تر، قدیمی‌ترین قرارداد است: موجودی سطر
  -- غیرفعال فروختنی می‌ماند
  SELECT * INTO r FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 1, '2026-07-10', NULL, 'consigned_first') LIMIT 1;
  PERFORM c_ok(r.consignment_agreement_id = k('AGC'), 'T107 consigned_first consumes the oldest agreement first (configurable), even one whose line was deactivated');
  PERFORM c_ok((SELECT count(*) = 1 AND bool_and(consignment_agreement_id = k('AGC'))
                  FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 50, '2026-07-10', k('AGC'))),
               'T107 a declared line ownership takes the whole quantity');
  PERFORM c_ok((SELECT count(*) = 1 AND bool_and(consignment_agreement_id IS NULL)
                  FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.X'), NULL, 3, '2026-07-10')),
               'T107 a non-eligible variant is always own stock');
  PERFORM c_ok((SELECT bool_and(consignment_agreement_id = k('AGA')) AND sum(qty) = 100
                  FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.CO'), NULL, 100, '2026-07-10')),
               'T107 a consigned-only variant never falls back to own stock (overflow stays on its agreement)');
  PERFORM c_ok((SELECT sum(qty) FILTER (WHERE consignment_agreement_id IS NULL) FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 1000, '2026-07-10'))
               >= 1000 - (SELECT coalesce(sum(qty), 0) FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH')
                           AND consignment_agreement_id IS NOT NULL),
               'T107 overflow of a mixed variant goes to own stock');
  PERFORM c_err($q$SELECT * FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 1, '2026-07-10', NULL, 'random')$q$,
                'HK_INV_CONSIGN_ALLOCATE', 'T107 the consume order is a closed set');
  PERFORM c_err($q$SELECT * FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 0, '2026-07-10')$q$,
                'HK_INV_CONSIGN_ALLOCATE', 'T107 allocation quantity is positive');
  -- برگشت: عکس ترتیب مصرف سطر فروش اصلی (CS.L1: ۱ خود فروشگاه سپس ۲ امانی AGP؛ ۱ امانی پیش‌تر برگشته)
  PERFORM c_ok((SELECT count(*) = 1 AND bool_and(consignment_agreement_id = k('AGP') AND qty = 1)
                  FROM inventory.consignment_return_allocate(k('CS.L1'), 1)),
               'T107 a return restores the last consumed ownership first');
  PERFORM c_ok((SELECT count(*) = 2 AND sum(qty) = 2 AND count(*) FILTER (WHERE consignment_agreement_id IS NULL) = 1
                  FROM inventory.consignment_return_allocate(k('CS.L1'), 2)),
               'T107 then the earlier ownership');
  PERFORM c_err($q$SELECT * FROM inventory.consignment_return_allocate(k('CS.L1'), 3)$q$, 'HK_INV_CONSIGN_ALLOCATE',
                'T107 a return never exceeds what the line still has to return');
  PERFORM c_err($q$SELECT * FROM inventory.consignment_return_allocate(k('CS.L1'), -1)$q$, 'HK_INV_CONSIGN_ALLOCATE',
                'T107 return quantity is positive');
  -- فروش آفلاین variant «فقط امانی» بیش از موجودی قرارداد: هرگز رد نمی‌شود؛ استثنای negative_stock با شناسهٔ قرارداد (برخط رد می‌شود)
  PERFORM c_err($q$SELECT c_mv('CA','W1','CO','sale_issue',-50,'2026-07-10','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c603","no_acct":true,"module":"sales","doc_type":"sales.invoice"}')$q$,
                'HK_INV_CONSIGN_NEGATIVE', 'T107 online sales never take consigned stock negative');
  BEGIN
    PERFORM c_mv('CA','W1','CO','sale_issue',-50,'2026-07-10','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c603","no_acct":true,"origin":"offline_device"}');
    PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_exception x WHERE x.kind = 'negative_stock' AND x.variant_id = k('V.CO')
                            AND x.detail->>'consignment_agreement_id' = k('AGA')::text AND x.qty_after < 0),
                 'T107 an offline consigned sale beyond stock is accepted with a negative-stock exception');
    RAISE EXCEPTION 'T107_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T107_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
END $$;
RESET ROLE;

-- =====================================================================
-- بخش ۴-ب: یافته‌های بازبینی امانی (CSG-AT-*، D4R-DB-*، FLOW-*؛ ۰۵ §۵-۱۸): T108..T115
-- =====================================================================
-- ---------- کمکی‌ها: سند reclass و شمارش با بُعد مالکیت (شبیه سرویس‌ها؛ SECURITY INVOKER) ----------
RESET ROLE;
-- سند reclass: {"ag","date","wh","post","lines":[{"sku","qty","dir"}]}؛ گزینه‌های منفی "bad_contra"، "value_off"، "no_own"
-- dir=in: مصرف امانی (خروج امانی با ردیف consumed + ورود کالای خود فروشگاه به بهای استخر با کلید طرف inventory.cogs)
-- dir=out: خرید کالای امانی (خروج امانی با ردیف buyout + ورود کالای خود فروشگاه به ارزش تسویه با کلید طرف inventory.consignment_accrued)
CREATE OR REPLACE FUNCTION public.cs_reclass(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid := uuidv7(); l jsonb; ln int := 0; v_line uuid; v_date date := (p->>'date')::date; v_wh uuid := coalesce((p->>'wh')::uuid, public.k('W1'));
        v_ag uuid := public.k(p->>'ag'); a inventory.consignment_agreement; v_q numeric; v_dir text; v_m uuid; v_liab numeric; v_n uuid; v_j uuid;
        v_lines jsonb := '[]';
BEGIN
  SELECT * INTO a FROM inventory.consignment_agreement WHERE id = v_ag;
  INSERT INTO inventory.consignment_doc (tenant_id, id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, created_by)
  VALUES (core.current_tenant_id(), d, public.k('CA'), public.k('BA'), v_ag, 'reclass', v_date, v_wh, public.k('U1'));
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    ln := ln + 1; v_line := uuidv7(); v_q := (l->>'qty')::numeric; v_dir := l->>'dir';
    INSERT INTO inventory.consignment_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
    VALUES (core.current_tenant_id(), v_line, d, ln, public.k('I.' || (l->>'sku')), public.k('V.' || (l->>'sku')), public.k('PCS'), v_q, v_q, v_dir);
    v_m := public.c_move(jsonb_build_object('company', public.k('CA'), 'wh', v_wh, 'item', public.k('I.' || (l->>'sku')),
             'variant', public.k('V.' || (l->>'sku')), 'kind', 'adjust_out', 'qty', -v_q, 'date', v_date, 'rule', 'none', 'agreement', v_ag,
             'no_acct', true, 'doc_type', 'inventory.consignment_doc', 'doc', d, 'line', v_line));
    SELECT round(v_q * inventory.consignment_settle_unit(al), 0) INTO v_liab
      FROM inventory.consignment_line_on(v_ag, public.k('V.' || (l->>'sku')), v_date) al;
    INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                                             liability_base, source_module, source_doc_type, source_doc_id)
    SELECT core.current_tenant_id(), v_ag, al.id, a.party_id, CASE v_dir WHEN 'in' THEN 'consumed' ELSE 'buyout' END, v_m, v_date, 1, v_liab,
           'inventory', 'inventory.consignment_doc', d
      FROM inventory.consignment_line_on(v_ag, public.k('V.' || (l->>'sku')), v_date) al;
    CONTINUE WHEN p ? 'no_own';   -- variant «فقط امانی» حرکت کالای خود فروشگاه ندارد؛ لایهٔ دوم = نگهبان سند
    PERFORM public.c_move(jsonb_build_object('company', public.k('CA'), 'wh', v_wh, 'item', public.k('I.' || (l->>'sku')),
             'variant', public.k('V.' || (l->>'sku')), 'kind', 'adjust_in', 'qty', v_q, 'date', v_date,
             'doc_type', 'inventory.consignment_doc', 'doc', d, 'line', v_line,
             'contra', CASE WHEN p ? 'bad_contra' THEN NULL WHEN v_dir = 'in' THEN 'inventory.cogs' ELSE 'inventory.consignment_accrued' END)
             || CASE WHEN v_dir = 'in' THEN jsonb_build_object('rule', 'pool_in')
                     ELSE jsonb_build_object('rule', 'input', 'value', v_liab + coalesce((p->>'value_off')::numeric, 0)) END);
  END LOOP;
  IF p ? 'post' THEN
    v_n := public.c_num(public.k('CA'), 'inventory.consignment_reclass', d);
    -- GL: ارزش حرکت‌های کالای خود فروشگاه (حساب موجودی / کلید طرف) + مبالغ امانی (بی کلید بدهی امانیِ buyout که کلید طرف حرکت است)
    SELECT coalesce(jsonb_agg(y), '[]'::jsonb) INTO v_lines FROM (
      SELECT jsonb_build_object('acct', m.asset_account_id, 'key', 'inventory.asset', 'dr', sum(lv.value)) AS y
        FROM inventory.stock_move m JOIN inventory.valuation_layer lv ON lv.move_id = m.id AND lv.reason IN ('move','negative_settlement')
       WHERE m.source_doc_id = d AND m.asset_account_id IS NOT NULL GROUP BY m.asset_account_id
      UNION ALL
      SELECT jsonb_build_object('key', m.contra_posting_key, 'cr', sum(lv.value))
               || CASE WHEN m.contra_posting_key = 'inventory.consignment_accrued' THEN jsonb_build_object('party', a.party_id) ELSE '{}'::jsonb END
        FROM inventory.stock_move m JOIN inventory.valuation_layer lv ON lv.move_id = m.id AND lv.reason IN ('move','negative_settlement')
       WHERE m.source_doc_id = d AND m.asset_account_id IS NOT NULL GROUP BY m.contra_posting_key) w;
    v_lines := v_lines || public.cs_lines(inventory.consignment_gl_expected(ARRAY[d], false)
                                          || CASE WHEN p ? 'no_own' THEN '{}'::jsonb ELSE jsonb_build_object('inventory.consignment_accrued',
                                               -coalesce((SELECT sum(e.liability_base) FROM inventory.consignment_entry e
                                                           WHERE e.source_doc_id = d AND e.entry_kind = 'consumed'), 0)) END, a.party_id);
    v_j := public.c_jr(public.k('CA'), v_date, 'inventory', 'inventory.consignment_reclass', d, 'post', v_lines);
    UPDATE inventory.consignment_doc SET status = 'posted', number_issued_id = v_n, doc_no = public.c_no(v_n), posted_at = now(),
           posted_by = public.k('U1'), gl_journal_id = v_j WHERE id = d;
  END IF;
  RETURN d;
END $$;

-- شمارش با بُعد مالکیت (شبیه InventoryCountService؛ D-C10 + INV-CSG-19): {"wh","date","order","post"} و یک سطر ("sku","counted") یا چند سطر
-- "lines":[{"sku","counted","batch","out":[سریال گم‌شده],"in":[سریال پیداشده]}] — تصویر مالکیت‌ها از inventory.count_owner_snapshot و سهم‌ها از
-- inventory.count_variance_allocate؛ سهم خود فروشگاه یک سند تعدیل (stock_doc) و سهم هر قرارداد یک سند امانی adjustment با همان
-- count_session_id. گزینه‌های منفی: "own_absorbs" (همهٔ اختلاف روی کالای خود فروشگاه)، "skip_consigned_owner"، "skip_docs" (بی سند تعدیل)
CREATE OR REPLACE FUNCTION public.cs_count(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE s uuid := uuidv7(); v_wh uuid := public.k(p->>'wh'); v_date date := (p->>'date')::date; v_lines jsonb; x jsonb; ln int := 0; l uuid;
        v_sys numeric; r record; v_sd uuid; v_sl uuid; v_n uuid; v_m uuid; v_serial boolean; v_out uuid[]; v_in uuid[];
BEGIN
  v_lines := coalesce(p->'lines', jsonb_build_array(jsonb_build_object('sku', p->>'sku', 'counted', p->>'counted')));
  CREATE TEMP TABLE IF NOT EXISTS cs_count_part (ln int, sku text, batch text, ag uuid, dir text, qty numeric, serials jsonb) ON COMMIT DROP;
  DELETE FROM cs_count_part;
  INSERT INTO inventory.count_session (tenant_id, id, company_id, branch_id, warehouse_id, count_date, rounds)
  VALUES (core.current_tenant_id(), s, public.k('CA'), public.k('BA'), v_wh, v_date, 1);
  FOR x IN SELECT * FROM jsonb_array_elements(v_lines) LOOP
    ln := ln + 1;
    INSERT INTO inventory.count_line (tenant_id, id, session_id, line_no, item_id, variant_id, uom_id, batch_id)
    VALUES (core.current_tenant_id(), uuidv7(), s, ln, public.k('I.' || (x->>'sku')), public.k('V.' || (x->>'sku')), public.k('PCS'), public.k(x->>'batch'));
  END LOOP;
  UPDATE inventory.count_session SET status = 'counting', started_at = now() WHERE id = s;
  UPDATE inventory.count_session SET status = 'reviewing', reviewed_at = now() WHERE id = s;
  FOR x, ln IN SELECT e, ord FROM jsonb_array_elements(v_lines) WITH ORDINALITY z(e, ord) LOOP
    SELECT id INTO l FROM inventory.count_line WHERE session_id = s AND line_no = ln;
    SELECT track_serial INTO v_serial FROM catalog.v_sku WHERE variant_id = public.k('V.' || (x->>'sku'));
    INSERT INTO inventory.count_line_owner (tenant_id, line_id, consignment_agreement_id, system_qty_base)
    SELECT core.current_tenant_id(), l, z.consignment_agreement_id, z.qty FROM inventory.count_owner_snapshot(l) z
     WHERE NOT (p ? 'skip_consigned_owner' AND z.consignment_agreement_id IS NOT NULL);
    SELECT sum(system_qty_base) INTO v_sys FROM inventory.count_line_owner WHERE line_id = l;
    UPDATE inventory.count_line SET system_qty_base = v_sys, counted_qty_base = (x->>'counted')::numeric WHERE id = l;
    IF p ? 'own_absorbs' THEN
      UPDATE inventory.count_line_owner SET adjust_qty_base = (x->>'counted')::numeric - v_sys WHERE line_id = l AND consignment_agreement_id IS NULL;
      INSERT INTO cs_count_part SELECT ln, x->>'sku', x->>'batch', NULL, CASE WHEN o.adjust_qty_base > 0 THEN 'in' ELSE 'out' END, abs(o.adjust_qty_base), NULL
        FROM inventory.count_line_owner o WHERE o.line_id = l AND o.adjust_qty_base <> 0;
      CONTINUE;
    END IF;
    IF v_serial THEN
      -- سریال پیداشدهٔ تازه پیش از سند شناسه می‌گیرد
      INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no)
      SELECT core.current_tenant_id(), uuidv7(), public.k('I.' || (x->>'sku')), public.k('V.' || (x->>'sku')), y
        FROM jsonb_array_elements_text(coalesce(x->'in', '[]')) y
       WHERE NOT EXISTS (SELECT 1 FROM inventory.serial z WHERE z.item_id = public.k('I.' || (x->>'sku')) AND z.serial_no = y);
      v_out := ARRAY(SELECT z.id FROM inventory.serial z WHERE z.item_id = public.k('I.' || (x->>'sku')) AND z.serial_no IN (SELECT jsonb_array_elements_text(x->'out')));
      v_in := ARRAY(SELECT z.id FROM inventory.serial z WHERE z.item_id = public.k('I.' || (x->>'sku')) AND z.serial_no IN (SELECT jsonb_array_elements_text(x->'in')));
      INSERT INTO inventory.count_line_owner AS o (tenant_id, line_id, consignment_agreement_id, system_qty_base, adjust_qty_base)
      SELECT core.current_tenant_id(), l, z.consignment_agreement_id, 0, z.adjust_qty FROM inventory.count_variance_allocate(l, p->>'order', v_out, v_in) z
      ON CONFLICT (tenant_id, line_id, consignment_agreement_id) DO UPDATE SET adjust_qty_base = EXCLUDED.adjust_qty_base;
      INSERT INTO cs_count_part
      SELECT ln, x->>'sku', x->>'batch', z.ag, z.dir, count(*), jsonb_agg(z.sn)
        FROM (SELECT inventory.serial_owner(i) AS ag, 'out' AS dir, (SELECT q.serial_no FROM inventory.serial q WHERE q.id = i) AS sn FROM unnest(v_out) i
              UNION ALL
              SELECT (SELECT a.id FROM inventory.consignment_agreement a WHERE a.id = inventory.serial_owner(i) AND a.status IN ('active','suspended')),
                     'in', (SELECT q.serial_no FROM inventory.serial q WHERE q.id = i) FROM unnest(v_in) i) z
       GROUP BY z.ag, z.dir;
    ELSE
      -- سهم‌ها؛ مالکیتی که در تصویر نبود (بازیافت کسری) ردیف تازه با تصویر صفر می‌گیرد
      INSERT INTO inventory.count_line_owner AS o (tenant_id, line_id, consignment_agreement_id, system_qty_base, adjust_qty_base)
      SELECT core.current_tenant_id(), l, z.consignment_agreement_id, 0, z.adjust_qty FROM inventory.count_variance_allocate(l, p->>'order') z
      ON CONFLICT (tenant_id, line_id, consignment_agreement_id) DO UPDATE SET adjust_qty_base = EXCLUDED.adjust_qty_base;
      INSERT INTO cs_count_part SELECT ln, x->>'sku', x->>'batch', o.consignment_agreement_id, CASE WHEN o.adjust_qty_base > 0 THEN 'in' ELSE 'out' END,
             abs(o.adjust_qty_base), NULL
        FROM inventory.count_line_owner o WHERE o.line_id = l AND o.adjust_qty_base <> 0;
    END IF;
  END LOOP;
  IF p ? 'skip_docs' THEN DELETE FROM cs_count_part; END IF;
  -- سهم خود فروشگاه: سند تعدیل عادی
  IF EXISTS (SELECT 1 FROM cs_count_part WHERE ag IS NULL) THEN
    v_sd := uuidv7();
    INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, reason_code, count_session_id)
    VALUES (core.current_tenant_id(), v_sd, public.k('CA'), public.k('BA'), 'adjustment', v_date, v_wh, 'count', s);
    ln := 0;
    FOR r IN SELECT * FROM cs_count_part WHERE ag IS NULL ORDER BY cs_count_part.ln, dir LOOP
      ln := ln + 1; v_sl := uuidv7();
      INSERT INTO inventory.stock_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction, reason_code, batch_id)
      VALUES (core.current_tenant_id(), v_sl, v_sd, ln, public.k('I.' || r.sku), public.k('V.' || r.sku), public.k('PCS'), r.qty, r.qty, r.dir, 'count', public.k(r.batch));
      v_m := public.c_mv('CA', p->>'wh', r.sku, 'adjust_' || r.dir, CASE r.dir WHEN 'in' THEN r.qty ELSE -r.qty END, v_date,
                         jsonb_build_object('doc', v_sd, 'line', v_sl, 'doc_type', 'inventory.adjustment', 'batch', public.k(r.batch))
                         || CASE r.dir WHEN 'in' THEN '{"rule":"pool_in"}'::jsonb ELSE '{}'::jsonb END);
      INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id)
      SELECT core.current_tenant_id(), public.k('CA'), v_m, z.id, CASE r.dir WHEN 'in' THEN 1 ELSE -1 END, v_wh
        FROM inventory.serial z WHERE z.item_id = public.k('I.' || r.sku) AND z.serial_no IN (SELECT jsonb_array_elements_text(r.serials));
    END LOOP;
    v_n := public.c_num(public.k('CA'), 'inventory.adjustment', v_sd);
    UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = v_n, doc_no = public.c_no(v_n), gl_status = 'posted',
           gl_journal_id = public.c_stock_jr(public.k('CA'), v_date, 'inventory.adjustment', v_sd, ARRAY[v_sd]) WHERE id = v_sd;
  END IF;
  -- سهم هر قرارداد: سند امانی adjustment با همان شمارش
  FOR r IN SELECT a.code, jsonb_agg(jsonb_build_object('sku', c.sku, 'qty', c.qty, 'dir', c.dir, 'batch', c.batch)
                                    || CASE WHEN c.serials IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('serials', c.serials) END ORDER BY c.ln, c.dir) AS ls
             FROM cs_count_part c JOIN inventory.consignment_agreement a ON a.id = c.ag GROUP BY a.code, a.activated_at ORDER BY a.activated_at, a.code LOOP
    PERFORM public.cs_doc(jsonb_build_object('ag', r.code, 'type', 'adjustment', 'date', v_date, 'wh', v_wh, 'post', true, 'count_session', s, 'lines', r.ls));
  END LOOP;
  IF p ? 'post' THEN
    v_n := public.c_num(public.k('CA'), 'inventory.count', s);
    UPDATE inventory.count_session SET status = 'posted', posted_at = now(), number_issued_id = v_n, doc_no = public.c_no(v_n) WHERE id = s;
  END IF;
  RETURN s;
END $$;
-- cs_doc با کد قرارداد کار می‌کند (k(code))؛ کلید کد قراردادهای تازهٔ این بخش
INSERT INTO public.c_key VALUES ('AGK','30a00000-0000-7000-8000-00000000c606') ON CONFLICT DO NOTHING;
DO $$
BEGIN
  PERFORM public.c_ctx('A');
  INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, pattern, reset_policy)
  SELECT core.current_tenant_id(), public.k('CA'), d, d, d, 'company', '{prefix}{seq}', 'never'
    FROM unnest(ARRAY['inventory.consignment_reclass']) d
   WHERE NOT EXISTS (SELECT 1 FROM core.number_series x WHERE x.company_id = public.k('CA') AND x.doc_type = d);
END $$;
GRANT EXECUTE ON FUNCTION public.cs_reclass(jsonb), public.cs_count(jsonb) TO hk_app;
SET ROLE hk_app;

-- ---------- T108 (CSG-AT-04، D4R-DB-03، FLOW-03، FLOW-07، FLOW-04، CSG-AT-05): سطر غیرفعال، بستن، برگشت پس از بستن، تسویهٔ اعتباری ----------
DO $$
DECLARE i uuid; r uuid; s uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency)
  VALUES (k('A'), k('AGK'), k('CA'), 'in', k('CS1'), 'AGK', '2026-03-21', 'IRR');
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price)
  VALUES (k('A'), k('AGK'), k('I.SH'), k('V.SH'), '2026-03-21', 'agreed_cost', 600000, 1000000);
  UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = k('U1') WHERE id = k('AGK');
  PERFORM cs_doc('{"ag":"AGK","type":"receipt","date":"2026-07-03","post":true,"lines":[{"sku":"SH","qty":4}]}');
  -- غیرفعال‌کردن سطر فقط رسید تازه را می‌بندد (§۵-۱۸ ج)
  UPDATE inventory.consignment_agreement_line SET is_active = false WHERE agreement_id = k('AGK');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGK","type":"receipt","date":"2026-07-04","post":true,"lines":[{"sku":"SH","qty":1}]}')$q$,
                'HK_INV_CONSIGN_NOT_ELIGIBLE', 'T108 a deactivated line takes no new receipt');
  i := cs_sale('{"date":"2026-07-04","lines":[{"sku":"SH","qty":1,"price":1500000,"key":"CS.K.L","alloc":[{"ag":"AGK","qty":1}]}]}');
  INSERT INTO public.c_key VALUES ('CS.K.INV', i) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  PERFORM c_ok((SELECT liability_base FROM inventory.consignment_entry WHERE source_doc_id = i) = 600000,
               'T108 D4R-DB-03 stock of a deactivated line is still sold, at the line''s terms');
  PERFORM cs_doc('{"ag":"AGK","type":"return","date":"2026-07-05","post":true,"lines":[{"sku":"SH","qty":1}]}');
  PERFORM cs_doc('{"ag":"AGK","type":"adjustment","date":"2026-07-06","post":true,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}');
  PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.consignment_allocate(k('CA'), k('W1'), k('V.SH'), NULL, 10000, '2026-07-06', NULL, 'consigned_first') x
                        WHERE x.consignment_agreement_id = k('AGK')),
               'T108 FLOW-07 allocation still consumes an agreement whose line was deactivated');
  -- D4R-DB-03: variant با موجودی امانی به none نمی‌رود
  PERFORM c_err($q$UPDATE catalog.item_variant SET consignment_policy = 'none' WHERE id = k('V.SH')$q$, 'HK_INV_CONSIGN_POLICY',
                'T108 D4R-DB-03 a variant with consigned stock stays consignment-eligible');
  PERFORM cs_doc('{"ag":"AGK","type":"return","date":"2026-07-07","post":true,"lines":[{"sku":"SH","qty":1}]}');
  -- FLOW-04: بستن با ردیف تسویه‌نشده رد می‌شود؛ پس از تسویه بسته می‌شود
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('AGK')$q$,
                'HK_INV_CONSIGN_AGREEMENT_CLOSE', 'T108 FLOW-04 an agreement with unsettled entries is not closed');
  s := cs_settle('{"ag":"AGK","date":"2026-07-08","period_to":"2026-07-08","vat_input":120000,"post":true}');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('AGK');
  PERFORM c_err($q$SELECT cs_sale('{"date":"2026-07-09","lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGK","qty":1}]}]}')$q$,
                'HK_INV_CONSIGN_AGREEMENT_STATE', 'T108 a closed agreement sells nothing online');
  -- FLOW-03، CSG-AT-04: مشتری پس از بستن قرارداد برمی‌گرداند؛ برگشت به همان قرارداد با قرینهٔ تعهد (برخط و رسید مرجوعی آفلاین)
  r := cs_sale(format('{"kind":"return","date":"2026-07-10","original":"%s","lines":[{"sku":"SH","qty":1,"price":1500000,"orig":"%s","alloc":[{"ag":"AGK","qty":1}]}]}',
                      k('CS.K.INV'), k('CS.K.L'))::jsonb);
  PERFORM c_ok((SELECT liability_base FROM inventory.consignment_entry WHERE source_doc_id = r) = -600000
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGK')) = 1,
               'T108 FLOW-03 a customer return after the agreement closed goes back to that agreement');
  BEGIN
    PERFORM c_mv('CA','W1','SH','sale_return',1,'2026-07-10','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c606","no_acct":true,"origin":"offline_device","doc_type":"sales.return"}');
    PERFORM cs_doc('{"ag":"AGK","type":"return","date":"2026-07-10","post":true,"lines":[{"sku":"SH","qty":1}]}');
    RAISE EXCEPTION 'T108_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T108_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
  -- CSG-AT-05، FLOW-04، D4R-DB-08: تسویهٔ اعتباری (برگشت تنها پس از تسویه): پرداختنی و مالیات خرید منفی = یادداشت بدهکار امانت‌گذار
  s := cs_settle('{"ag":"AGK","date":"2026-07-11","period_to":"2026-07-11","vat_input":-60000,"post":true}');
  PERFORM c_ok((SELECT payable_amount = -660000 AND accrued_total = -600000 AND status = 'posted' FROM purchase.consignment_settlement WHERE id = s)
               AND (SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM purchase.consignment_settlement WHERE id = s)
                      AND posting_key = 'purchase.payable') = 660000
               AND NOT EXISTS (SELECT 1 FROM purchase.v_consignment_aging WHERE agreement_id = k('AGK')),
               'T108 CSG-AT-05 a return-only period settles as a credit (debit note to the consignor, negative input VAT)');
END $$;

-- ---------- T109 (D4R-DB-02): مرجوعی سریالی به مالکیت فروش همان سریال ----------
DO $$
DECLARE v_own uuid := uuidv7(); m uuid; i uuid; v_mo uuid; v_mc uuid;
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES (k('A'), v_own, k('I.PH'), k('V.PH'), 'PH-OWN-1');
  m := c_mv('CA','W1','PH','receipt',1,'2026-07-01','{"value":4000000}');
  INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id) VALUES (k('A'), k('CA'), m, v_own, 1, k('W1'));
  -- یک سطر فروش ۲ گوشی: سریال خود فروشگاه PH-OWN-1 و سریال امانی PH-001 (AGP)
  i := cs_sale('{"date":"2026-07-02","lines":[{"sku":"PH","qty":2,"price":9000000,"key":"CS.PH.L","alloc":[{"qty":1},{"ag":"AGP","qty":1}]}]}');
  SELECT id INTO v_mo FROM inventory.stock_move WHERE source_doc_id = i AND consignment_agreement_id IS NULL;
  SELECT id INTO v_mc FROM inventory.stock_move WHERE source_doc_id = i AND consignment_agreement_id = k('AGP');
  INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id)
  SELECT k('A'), k('CA'), v_mo, v_own, -1, k('W1') UNION ALL
  SELECT k('A'), k('CA'), v_mc, (SELECT id FROM inventory.serial WHERE serial_no = 'PH-001'), -1, k('W1');
END $$;
DO $$
DECLARE v_own uuid; r record;
BEGIN
  PERFORM c_ctx('A');
  SELECT id INTO v_own FROM inventory.serial WHERE serial_no = 'PH-OWN-1';
  SELECT * INTO r FROM inventory.consignment_return_allocate(k('CS.PH.L'), 1, ARRAY[v_own]);
  PERFORM c_ok(r.consignment_agreement_id IS NULL AND r.qty = 1,
               'T109 D4R-DB-02 a returned serial goes back to the ownership it was sold from (own), not the last consumed share');
  PERFORM c_err(format($q$SELECT * FROM inventory.consignment_return_allocate(k('CS.PH.L'), 1, ARRAY[(SELECT id FROM inventory.serial WHERE serial_no = 'PH-002')])$q$),
                'HK_INV_CONSIGN_ALLOCATE', 'T109 a returned serial was sold out by the original line');
  PERFORM c_err(format($q$WITH m AS (SELECT c_mv('CA','W1','PH','sale_return',1,'2026-07-03',
                            '{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"module":"sales","doc_type":"sales.return"}') AS id)
                   INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id)
                   SELECT k('A'), k('CA'), m.id, %L, 1, k('W1') FROM m$q$, v_own),
                'HK_INV_CONSIGN_SERIAL_OWNER', 'T109 D4R-DB-02 an owned serial never comes back as the consignor''s stock');
END $$;

-- ---------- T110 (CSG-AT-13، FLOW-03): سند reclass — مصرف امانی پس از فروش آفلاین مازاد و خرید کالای امانی ----------
DO $$
DECLARE d uuid; v_own numeric; v_agp numeric;
BEGIN
  PERFORM c_ctx('A');
  SELECT qty INTO v_own FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id IS NULL;
  SELECT qty INTO v_agp FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP');
  PERFORM c_err($q$SELECT cs_reclass('{"ag":"AGA","date":"2026-07-12","post":true,"lines":[{"sku":"CO","qty":1,"dir":"in"}]}')$q$,
                'HK_INV_CONSIGN_ONLY_VARIANT', 'T110 a consigned-only (agency) unit never becomes own stock');
  PERFORM c_err($q$SELECT cs_reclass('{"ag":"AGA","date":"2026-07-12","post":true,"no_own":true,"lines":[{"sku":"CO","qty":1,"dir":"in"}]}')$q$,
                'HK_INV_CONSIGN_RECLASS', 'T110 reclass is for principal-model agreements only');
  PERFORM c_err($q$SELECT cs_reclass('{"ag":"AGP","date":"2026-07-12","post":true,"bad_contra":true,"lines":[{"sku":"SH","qty":1,"dir":"in"}]}')$q$,
                'HK_INV_CONSIGN_RECLASS', 'T110 a consumed unit returns its estimated own COGS (contra inventory.cogs)');
  -- مصرف امانی: فروش آفلاین مازاد به کالای خود فروشگاه خورد ولی واحد مال AGP بود
  d := cs_reclass('{"ag":"AGP","date":"2026-07-12","post":true,"lines":[{"sku":"SH","qty":1,"dir":"in"}]}');
  PERFORM c_ok((SELECT entry_kind = 'consumed' AND liability_base = 600000 FROM inventory.consignment_entry WHERE source_doc_id = d)
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id IS NULL) = v_own + 1
               AND (SELECT qty FROM inventory.stock_balance WHERE warehouse_id = k('W1') AND variant_id = k('V.SH') AND consignment_agreement_id = k('AGP')) = v_agp - 1
               AND (SELECT sum(debit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)
                      AND posting_key = 'inventory.consignment_cogs') = 600000,
               'T110 CSG-AT-13 reclass in: the oversold unit becomes the consignor''s sale (liability at agreed cost), own stock restored');
  -- خرید کالای امانی (buyout) پس از برگشت مشتری روی قرارداد بستهٔ AGK: واحد مال فروشگاه به ارزش تسویه
  PERFORM c_err($q$SELECT cs_reclass('{"ag":"AGK","date":"2026-07-13","post":true,"value_off":1,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}')$q$,
                'HK_INV_CONSIGN_RECLASS', 'T110 a bought-out unit enters own stock at the liability value');
  d := cs_reclass('{"ag":"AGK","date":"2026-07-13","post":true,"lines":[{"sku":"SH","qty":1,"dir":"out"}]}');
  PERFORM c_ok((SELECT entry_kind = 'buyout' AND liability_base = 600000 FROM inventory.consignment_entry WHERE source_doc_id = d)
               AND NOT EXISTS (SELECT 1 FROM inventory.stock_balance WHERE consignment_agreement_id = k('AGK') AND qty <> 0)
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)
                      AND posting_key = 'inventory.consignment_accrued') = 600000,
               'T110 FLOW-03 reclass out: the shop buys the consigned unit (own stock at settlement value, owed to the consignor)');
END $$;

-- ---------- T111 (FLOW-02، CSG-AT-03، FLOW-01): بازیافت کسری و انبارگردانی با بُعد مالکیت ----------
DO $$
DECLARE d uuid; s uuid;
BEGIN
  PERFORM c_ctx('A');
  -- AGP کسری بازیافت‌نشده دارد (T102): واحد پیداشده اول کسری را برمی‌گرداند
  PERFORM c_ok((SELECT o.qty FROM inventory.consignment_shrinkage_open(k('AGP'), k('V.SH')) o) = 1, 'T111 fixture: one unrecovered holder-borne shortage on AGP');
  PERFORM c_err($q$SELECT cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-07-20","post":true,"no_recovery":true,"lines":[{"sku":"SH","qty":1,"dir":"in"}]}')$q$,
                'HK_INV_CONSIGN_SHRINKAGE', 'T111 FLOW-02 a found unit recovers the paid shortage');
  d := cs_doc('{"ag":"AGP","type":"adjustment","date":"2026-07-20","post":true,"lines":[{"sku":"SH","qty":1,"dir":"in"}]}');
  PERFORM c_ok((SELECT entry_kind = 'shrinkage' AND qty_base = -1 AND liability_base = -600000 FROM inventory.consignment_entry WHERE source_doc_id = d)
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM inventory.consignment_doc WHERE id = d)
                      AND posting_key = 'inventory.consignment_shrinkage') = 600000
               AND (SELECT o.qty FROM inventory.consignment_shrinkage_open(k('AGP'), k('V.SH')) o) = 0,
               'T111 FLOW-02 recovery entry reverses the shortage liability (the unit is paid once when later sold)');
  -- انبارگردانی W9: خود فروشگاه ۲ + AGP ۱ روی یک قفسه؛ شمارش ۰ → کسری ۳: owned_first ← خود −۲، AGP −۱ (کسری با نگه‌دارنده)
  PERFORM c_mv('CA','W9','SH','receipt',2,'2026-07-25','{"value":800000}');
  PERFORM c_err($q$SELECT cs_count('{"wh":"W9","date":"2026-07-31","sku":"SH","counted":0,"own_absorbs":true,"post":true}')$q$,
                'HK_INV_COUNT_OWNERSHIP', 'T111 CSG-AT-03 a count never posts a consigned shortage as own shrinkage');
  PERFORM c_err($q$SELECT cs_count('{"wh":"W9","date":"2026-07-31","sku":"SH","counted":0,"skip_consigned_owner":true,"post":true}')$q$,
                'HK_INV_COUNT_OWNERSHIP', 'T111 FLOW-01 the ownership snapshot covers every agreement on the shelf');
  s := cs_count('{"wh":"W9","date":"2026-07-31","sku":"SH","counted":0,"post":true}');
  PERFORM c_ok((SELECT status FROM inventory.count_session WHERE id = s) = 'posted'
               AND (SELECT adjust_qty_base FROM inventory.v_count_ownership WHERE session_id = s AND owner_kind = 'own') = -2
               AND (SELECT adjust_qty_base FROM inventory.v_count_ownership WHERE session_id = s AND consignment_agreement_id = k('AGP')) = -1
               AND (SELECT liability_base FROM inventory.consignment_entry e JOIN inventory.consignment_doc x ON x.id = e.source_doc_id
                     WHERE x.count_session_id = s) = 600000
               AND NOT EXISTS (SELECT 1 FROM inventory.stock_balance WHERE warehouse_id = k('W9') AND variant_id = k('V.SH') AND qty <> 0),
               'T111 FLOW-01 a mixed-shelf count splits its shortage by the consume order (own first) and posts each owner''s share separately');
  -- جهش mutation:commerce: سهم مالکیت شمارش ثبت‌شده ثابت است؛ ترتیب مصرف شمارش مجموعهٔ بسته است
  PERFORM c_err(format($q$UPDATE inventory.count_line_owner o SET adjust_qty_base = o.adjust_qty_base - 1 FROM inventory.count_line l
                         WHERE l.id = o.line_id AND l.session_id = %L$q$, s),
                'HK_INV_COUNT_STATE', 'T111 FLOW-01 the ownership split of a posted count is immutable');
  PERFORM c_err(format($q$SELECT * FROM inventory.count_variance_allocate((SELECT id FROM inventory.count_line WHERE session_id = %L LIMIT 1), 'newest_first')$q$, s),
                'HK_INV_CONSIGN_ALLOCATE', 'T111 FLOW-01 the count consume order is a closed set');
  -- اضافی: کسری بازیافت‌نشدهٔ AGP (همین شمارش) اول برمی‌گردد (فقط تابع قاعده، در شمارش آزمایشی برگشت‌خورده)
  BEGIN
    PERFORM c_mv('CA','W9','SH','receipt',1,'2026-08-01','{"value":400000}');
    s := cs_count('{"wh":"W9","date":"2026-08-02","sku":"SH","counted":3}');
    PERFORM c_ok((SELECT adjust_qty_base FROM inventory.count_line_owner o JOIN inventory.count_line l ON l.id = o.line_id
                   WHERE l.session_id = s AND o.consignment_agreement_id = k('AGP')) = 1
                 AND (SELECT adjust_qty_base FROM inventory.count_line_owner o JOIN inventory.count_line l ON l.id = o.line_id
                       WHERE l.session_id = s AND o.consignment_agreement_id IS NULL) = 1,
                 'T111 FLOW-01/02 an overage first restores the unrecovered holder-borne shortage, the rest is own stock');
    RAISE EXCEPTION 'T111_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T111_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
END $$;

-- ---------- T112 (CSG-AT-09، CSG-AT-10، CSG-AT-17، D4R-DB-06، D4R-DB-05، D4R-DB-09، D4R-DB-14، CSG-AT-06): گزارش‌ها و نگهبان‌ها ----------
DO $$
DECLARE v_bad bigint; v_memo numeric; v_view numeric;
BEGIN
  PERFORM c_ctx('A');
  -- CSG-AT-09: حاشیهٔ سطر مختلط = خالص − بهای خود فروشگاه − بدهی امانی؛ سطر حق‌العملی درآمد فروشگاه = حق‌العمل
  PERFORM c_ok((SELECT net_amount = 4500000 AND cost_amount = 1600000 AND margin_amount = 2900000 AND ownership = 'mixed'
                  FROM sales.v_invoice_line_margin WHERE line_id = k('CS.L1')),
               'T112 CSG-AT-09 a mixed own/consigned line carries the consigned purchase cost in its margin');
  PERFORM c_ok((SELECT net_amount = 600000 AND cost_amount = 0 AND margin_amount = 600000 AND ownership = 'agency' AND line_net_amount = 4000000
                  FROM sales.v_invoice_line_margin WHERE line_id = k('CS.L2')),
               'T112 CSG-AT-09 an agency line earns only the commission');
  -- CSG-AT-10: کاردکس هر مالکیت جداست؛ ماندهٔ مقدار آخرین ردیف هر (انبار، SKU، مالکیت) = موجودی جاری همان مالکیت
  SELECT count(*) INTO v_bad FROM (
    SELECT DISTINCT ON (k.warehouse_id, k.variant_id, k.consignment_agreement_id) k.warehouse_id, k.variant_id, k.consignment_agreement_id, k.running_qty
      FROM inventory.v_kardex k WHERE k.variant_id IN (k('V.SH'), k('V.PH'))
     ORDER BY k.warehouse_id, k.variant_id, k.consignment_agreement_id, k.move_date DESC, k.posting_seq DESC) z
   WHERE z.running_qty <> (SELECT coalesce(sum(b.qty), 0) FROM inventory.stock_balance b WHERE b.warehouse_id = z.warehouse_id
                             AND b.variant_id = z.variant_id AND b.consignment_agreement_id IS NOT DISTINCT FROM z.consignment_agreement_id);
  PERFORM c_ok(v_bad = 0 AND NOT EXISTS (SELECT 1 FROM inventory.v_kardex WHERE consignment_agreement_id IS NOT NULL AND running_value <> 0),
               'T112 CSG-AT-10 the kardex runs per ownership: own running quantity matches own stock and value, consigned rows carry no value');
  -- D4R-DB-05: سطر تازه پیش از آخرین حرکت امانی همان variant تاریخ نمی‌خورد (شرایط تاریخچهٔ ثبت‌شده بازنویسی نمی‌شود)
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price)
                   VALUES (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-06-01', 'agreed_cost', 650000, 1000000)$q$, 'HK_INV_CONSIGN_LINE_DATE',
                'T112 D4R-DB-05 a line is never back-dated before posted consigned activity');
  -- D4R-DB-09: دستیار شرایط قیمت قرارداد را نمی‌نویسد
  PERFORM c_err($q$SELECT set_config('app.actor_via', 'assistant', true);
                   INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price)
                   VALUES (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-09-15', 'agreed_cost', 1, 1)$q$, 'HK_CORE_ACTOR_VIA',
                'T112 D4R-DB-09 the assistant cannot add an agreement line');
  PERFORM c_err($q$SELECT set_config('app.actor_via', 'assistant', true);
                   UPDATE inventory.consignment_agreement_line SET is_active = false WHERE agreement_id = k('AGP') AND variant_id = k('V.PH')$q$,
                'HK_CORE_ACTOR_VIA', 'T112 D4R-DB-09 the assistant cannot deactivate an agreement line');
  PERFORM set_config('app.actor_via', '', true);
  -- CSG-AT-17، D4R-DB-06: نسخهٔ تازهٔ شرایط پس از آخرین حرکت؛ فروش به شرایط تازه، انتظامی به سطر مرجع ثابت؛ Σ ۸۱۰۳ = Σ ارزش انتظامی موجودی
  INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost, reference_price)
  VALUES (k('A'), k('AGP'), k('I.SH'), k('V.SH'), '2026-08-03', 'agreed_cost', 650000, 1000000);
  PERFORM cs_sale('{"date":"2026-08-05","lines":[{"sku":"SH","qty":1,"price":1500000,"alloc":[{"ag":"AGP","qty":1}]}]}');
  PERFORM c_ok((SELECT liability_base FROM inventory.consignment_entry WHERE entry_date = '2026-08-05' AND agreement_id = k('AGP')) = 650000,
               'T112 a later line version prices later sales');
  SELECT coalesce(sum(debit_base - credit_base), 0) INTO v_memo FROM ledger.v_journal_line WHERE company_id = k('CA') AND posting_key = 'inventory.consigned_in_memo';
  SELECT coalesce(sum(memo_value), 0) INTO v_view FROM inventory.v_consigned_stock WHERE agreement_id = k('AGP');   -- تنها قرارداد انتظامی
  PERFORM c_ok(v_memo = v_view AND v_memo > 0,
               format('T112 CSG-AT-17 the memo accounts equal the memo value of consigned stock on hand after a price change (%s / %s)', v_memo, v_view));
  -- CSG-AT-06: کالای «فقط امانی» جزء BOM نمی‌شود و جزء BOM «فقط امانی» نمی‌شود
  PERFORM c_err($q$WITH b AS (INSERT INTO catalog.bom (tenant_id, item_id, kind, version_no, yield_qty, yield_uom_id)
                              VALUES (k('A'), '30a00000-0000-7000-8000-00000000c104', 'recipe', 9, 1, '30a00000-0000-7000-8000-00000000c006') RETURNING id)
                   INSERT INTO catalog.bom_line (tenant_id, bom_id, line_no, component_item_id, component_variant_id, qty, uom_id)
                   SELECT k('A'), b.id, 1, k('I.CO'), k('V.CO'), 1, k('PCS') FROM b$q$, 'HK_INV_CONSIGN_BOM',
                'T112 CSG-AT-06 a consigned-only variant is never a kit or recipe component');
  PERFORM c_err($q$UPDATE catalog.item_variant SET consignment_policy = 'consigned_only' WHERE id = k('V.MILK')$q$, 'HK_INV_CONSIGN_BOM',
                'T112 CSG-AT-06 a BOM component never becomes consigned-only');
  -- راه سوم ورود (جهش mutation:commerce؛ جای نگهبان فعال‌سازی BOM): variant تازهٔ «فقط امانی» برای کالایی که سطر BOM در سطح کالا دارد
  PERFORM c_err($q$INSERT INTO catalog.item_variant (tenant_id, item_id, code, consignment_policy)
                   VALUES (k('A'), k('I.MILK'), 'MILK-CO', 'consigned_only')$q$, 'HK_INV_CONSIGN_BOM',
                'T112 CSG-AT-06 a new consigned-only variant of an item-level BOM component is refused');
  -- D4R-DB-14: فروش بچ منقضی امانی هم استثنای expired_batch می‌سازد
  BEGIN
    UPDATE catalog.item_variant SET consignment_policy = 'allowed' WHERE id = k('V.MILK');
    INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
    VALUES (k('A'), k('AGP'), k('I.MILK'), k('V.MILK'), '2026-04-01', 'agreed_cost', 10000);
    PERFORM c_mv('CA','W1','MILK','consign_receipt',1,'2026-04-15','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"doc_type":"inventory.consignment_doc","batch":"30a00000-0000-7000-8000-0000000b0001"}');
    -- برخط فروش بچ منقضی بسته است (تنظیم inventory.expired_batch_sale)؛ صندوق آفلاین هرگز رد نمی‌شود و استثنا می‌سازد
    PERFORM c_mv('CA','W1','MILK','sale_issue',-1,'2026-07-03','{"rule":"none","agreement":"30a00000-0000-7000-8000-00000000c601","no_acct":true,"origin":"offline_device","batch":"30a00000-0000-7000-8000-0000000b0001"}');
    PERFORM c_ok(EXISTS (SELECT 1 FROM inventory.stock_exception x WHERE x.kind = 'expired_batch' AND x.variant_id = k('V.MILK')
                            AND x.detail->>'consignment_agreement_id' = k('AGP')::text),
                 'T112 D4R-DB-14 selling an expired consigned batch raises the expired-batch exception');
    RAISE EXCEPTION 'T112_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T112_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
  -- FLOW-12: بهای توافقی، بدهی و ارزش انتظامی امانی بی مجوز بها پنهان است (field_guard)
  PERFORM c_ok((SELECT count(*) FROM core.field_guard WHERE read_permission = 'inventory.cost.read'
                  AND resource IN ('inventory.consignment_agreement_line','inventory.consigned_stock','purchase.consignment_statement',
                                   'purchase.consignment_aging','purchase.consignment_settlement','sales.consignee_stock')) = 11,
               'T112 FLOW-12 consignment cost and liability fields need inventory.cost.read');
END $$;

-- ---------- T113 (FLOW-05، D4R-DB-13، CSG-AT-08): صندوق ورودی کارپوشه ↔ تسویه، راستی‌آزمایی درون‌ریزی ----------
DO $$
DECLARE b uuid; x uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  SELECT id INTO b FROM purchase.moadian_inbox_batch WHERE company_id = k('CA') LIMIT 1;
  INSERT INTO purchase.moadian_inbox_invoice (tenant_id, id, company_id, first_batch_id, last_batch_id, taxid, issue_date, seller_tin, invoice_type,
                                              total_amount, vat_amount, portal_status, raw_row, supplier_party_id)
  VALUES (k('A'), x, k('CA'), b, b, 'CSG0A1B2C3D4E5F6A7B8C9', '2026-06-30', '10101010101', 1, 1320000, 120000, 'confirmed', '{}', k('CS1'));
  PERFORM c_err(format($q$UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now(), matched_settlement_id = %L WHERE id = %L$q$,
                       k('CS.SET2'), x), 'HK_PUR_INBOX_MATCH', 'T113 FLOW-05 an agency settlement takes no consignor purchase invoice');
  PERFORM c_err(format($q$UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now(), matched_settlement_id = %L,
                          matched_invoice_id = (SELECT id FROM purchase.invoice WHERE status = 'posted' LIMIT 1) WHERE id = %L$q$, k('CS.SET1'), x),
                'inbox_match_shape|HK_PUR_INBOX_MATCH', 'T113 FLOW-05 an inbox row matches one document');
  UPDATE purchase.moadian_inbox_invoice SET match_status = 'matched', matched_at = now(), matched_by = k('U1'), matched_settlement_id = k('CS.SET1') WHERE id = x;
  PERFORM c_ok((SELECT matched_settlement_id FROM purchase.moadian_inbox_invoice WHERE id = x) = k('CS.SET1'),
               'T113 FLOW-05 the consignor''s Moadian invoice matches its consignment settlement, not a new purchase invoice');
  PERFORM c_err($q$INSERT INTO purchase.consignment_settlement (tenant_id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date, period_to,
                                                                currency, currency_minor, consignor_taxid)
                   SELECT k('A'), k('CA'), k('BA'), k('AGP'), k('CS1'), 'principal', '2026-07-01', '2026-07-01', 'IRR', 0, 'CSG0A1B2C3D4E5F6A7B8C9'
                     FROM generate_series(1, 2)$q$, 'csettle_taxid_uq', 'T113 FLOW-05 a consignor Moadian invoice is settled once');
  PERFORM c_ok(NOT EXISTS (SELECT 1 FROM inventory.consignment_verify_all(k('CA'))), 'T113 D4R-DB-13 consignment data verifies after the whole suite');
END $$;
RESET ROLE;
-- D4R-DB-13: بستهٔ نامعتبر درون‌ریزی (تریگرها خاموش، session_replication_role=replica) را inventory.consignment_verify_all می‌گیرد
DO $$
DECLARE v text;
BEGIN
  PERFORM public.c_ctx('A');
  BEGIN
    SET LOCAL session_replication_role = replica;
    INSERT INTO purchase.consignment_settlement_line (tenant_id, settlement_id, entry_id)
    SELECT public.k('A'), public.k('CS.SET2'), entry_id FROM purchase.consignment_settlement_line WHERE settlement_id = public.k('CS.SET1') LIMIT 1;
    INSERT INTO inventory.consignment_entry (tenant_id, company_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                                             liability_base, source_module, source_doc_type, source_doc_id)
    SELECT e.tenant_id, e.company_id, e.agreement_id, e.agreement_line_id, e.party_id, 'sale', m.id, m.move_date, 5, 1, 'sales', 'sales.invoice', m.source_doc_id
      FROM inventory.consignment_entry e, inventory.stock_move m
     WHERE e.source_doc_id = public.k('CS.INV1') AND m.source_doc_id = public.k('CSD.R1') AND m.variant_id = public.k('V.SH') LIMIT 1;
    SET LOCAL session_replication_role = origin;
    SELECT string_agg(DISTINCT problem, ',' ORDER BY problem) INTO v FROM inventory.consignment_verify_all(public.k('CA'));
    -- ردیف ساختگی بدهی ۱ ریالی بی سند GL هم دارد، پس ۳۱۰۵ دیگر با ردیف‌ها نمی‌خواند (RB-07)
    PERFORM public.c_ok(v = 'accrued_unreconciled,entry_move_mismatch,entry_settled_twice',
                        'T113 D4R-DB-13 the import hook catches an entry settled twice and an entry that does not mirror its move: ' || coalesce(v, '-'));
    RAISE EXCEPTION 'T113_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T113_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
END $$;
SET ROLE hk_app;

-- ---------- T114 (D4R-DB-12): هر قید CHECK و یکتای امانی آزمون منفی خودش را دارد ----------
DO $$
DECLARE d uuid := uuidv7(); q uuid := uuidv7();
BEGIN
  PERFORM c_ctx('A');
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency)
  VALUES (k('A'), q, k('CA'), 'in', k('CS1'), 'AGQ', '2026-03-21', 'IRR');
  INSERT INTO inventory.consignment_doc (tenant_id, id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, created_by)
  VALUES (k('A'), d, k('CA'), k('BA'), k('AGP'), 'receipt', '2026-07-01', k('W1'), k('U1'));
  PERFORM set_config('hk.t114_ag', q::text, false); PERFORM set_config('hk.t114_doc', d::text, false);
END $$;
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET valid_to = '2026-01-01' WHERE code = 'AGQ'$q$, 'consign_agreement_validity', 'T114 validity range');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET pricing_basis = 'commission' WHERE code = 'AGQ'$q$, 'consign_agreement_basis', 'T114 commission basis has a percent');
  PERFORM c_err($q$INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, warehouse_id, memo_tracking)
                   VALUES (k('A'), k('CA'), 'out', k('CE1'), 'AGOX', '2026-03-21', 'IRR', k('WC'), true)$q$, 'consign_agreement_out_shape',
                'T114 an outbound agreement has no memo tracking');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active' WHERE code = 'AGQ'$q$, 'consign_agreement_activation', 'T114 activation timestamp');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now() WHERE code = 'AGQ';
                   UPDATE inventory.consignment_agreement SET status = 'closed' WHERE code = 'AGQ'$q$, 'consign_agreement_closed', 'T114 closing timestamp');
  PERFORM c_err($q$UPDATE inventory.consignment_doc SET status = 'posted', posted_at = now() WHERE id = current_setting('hk.t114_doc')::uuid$q$,
                'consign_doc_number', 'T114 a posted consignment document has its number');
  PERFORM c_err($q$INSERT INTO inventory.consignment_doc (tenant_id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id)
                   VALUES (k('A'), k('CA'), k('BA'), k('AGP'), 'transfer', '2026-07-01', k('W1'))$q$, 'consign_doc_transfer', 'T114 a transfer names its target');
  PERFORM c_err($q$INSERT INTO inventory.consignment_doc (tenant_id, company_id, branch_id, agreement_id, doc_type, doc_date, warehouse_id, origin)
                   VALUES (k('A'), k('CA'), k('BA'), k('AGP'), 'return', '2026-07-01', k('W1'), 'migration')$q$, 'consign_doc_migration',
                'T114 migration brings only receipts');
  PERFORM c_err($q$UPDATE inventory.consignment_doc SET status = 'cancelled', cancelled_at = now() WHERE id = k('CSD.RET')$q$, 'consign_doc_cancel',
                'T114 a cancelled consignment document has a reason');
  PERFORM c_err($q$INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, entry_date, qty_base,
                       sale_net_base, liability_base, source_module, source_doc_type, source_doc_id)
                   SELECT k('A'), e.agreement_id, e.agreement_line_id, e.party_id, 'shrinkage', e.move_id, e.entry_date, 1, 5, 1, 'x', 'x.y', uuidv7()
                     FROM inventory.consignment_entry e WHERE e.source_doc_id = k('CSD.ADJ')$q$, 'consign_entry_shrinkage',
                'T114 a shrinkage entry carries no sale amounts');
  PERFORM c_err($q$UPDATE purchase.consignment_settlement SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'x' WHERE id = k('CS.SET1')$q$,
                'csettle_cancel', 'T114 a cancelled settlement has its reversing journal');
  PERFORM c_err($q$INSERT INTO purchase.consignment_settlement (tenant_id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date, period_to,
                                                                currency, currency_minor)
                   VALUES (k('A'), k('CA'), k('BA'), k('AGP'), k('CS1'), 'principal', '2026-07-01', '2026-07-05', 'IRR', 0)$q$, 'csettle_dates',
                'T114 a settlement period ends on or before its date');
  PERFORM c_err($q$INSERT INTO purchase.consignment_settlement (tenant_id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date, period_to,
                                                                currency, currency_minor, accrued_total, payable_amount)
                   VALUES (k('A'), k('CA'), k('BA'), k('AGP'), k('CS1'), 'principal', '2026-07-01', '2026-07-01', 'IRR', 0, 10, 11)$q$, 'csettle_payable',
                'T114 payable = accrued + agency + input VAT');
  PERFORM c_err($q$INSERT INTO purchase.consignment_settlement (tenant_id, id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date,
                                                                period_to, currency, currency_minor)
                   VALUES (k('A'), '30a00000-0000-7000-8000-0000000c5e71', k('CA'), k('BA'), k('AGP'), k('CS1'), 'principal', '2026-07-01', '2026-07-01', 'IRR', 0);
                   UPDATE purchase.consignment_settlement SET status = 'posted', posted_at = now(),
                          number_issued_id = c_num(k('CA'), 'purchase.consignment_settlement', '30a00000-0000-7000-8000-0000000c5e71')
                    WHERE id = '30a00000-0000-7000-8000-0000000c5e71'$q$,
                'csettle_number', 'T114 a posted settlement has its number');
  PERFORM c_err($q$INSERT INTO purchase.consignment_settlement (tenant_id, id, company_id, branch_id, agreement_id, party_id, tax_model, doc_date,
                                                                period_to, currency, currency_minor, accrued_total, payable_amount)
                   VALUES (k('A'), '30a00000-0000-7000-8000-0000000c5e71', k('CA'), k('BA'), k('AGP'), k('CS1'), 'principal', '2026-07-01', '2026-07-01', 'IRR', 0,
                           1000, 1000);
                   UPDATE purchase.consignment_settlement SET status = 'posted', posted_at = now(), doc_no = 'X',
                          number_issued_id = c_num(k('CA'), 'purchase.consignment_settlement', '30a00000-0000-7000-8000-0000000c5e71')
                    WHERE id = '30a00000-0000-7000-8000-0000000c5e71'$q$,
                'csettle_journal', 'T114 a posted settlement with an amount has its journal');
  PERFORM c_err($q$INSERT INTO sales.consignee_report (tenant_id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to)
                   VALUES (k('A'), k('CA'), k('BA'), k('AGO'), k('CE1'), '2026-07-01', '2026-07-05', '2026-07-01')$q$, 'creport_period',
                'T114 a consignee report period is a range up to its date');
  PERFORM c_err($q$INSERT INTO sales.consignee_report (tenant_id, id, company_id, branch_id, agreement_id, party_id, doc_date, period_from, period_to)
                   VALUES (k('A'), '30a00000-0000-7000-8000-0000000c5e72', k('CA'), k('BA'), k('AGO'), k('CE1'), '2026-07-01', '2026-07-01', '2026-07-01');
                   UPDATE sales.consignee_report SET status = 'posted', posted_at = now(), doc_no = 'X',
                          number_issued_id = c_num(k('CA'), 'sales.consignee_report', '30a00000-0000-7000-8000-0000000c5e72')
                    WHERE id = '30a00000-0000-7000-8000-0000000c5e72'$q$,
                'creport_number', 'T114 a posted consignee report bills an invoice');
  PERFORM c_err($q$UPDATE sales.consignee_report SET status = 'cancelled', cancelled_at = now() WHERE id = k('CS.REP1')$q$, 'creport_cancel',
                'T114 a cancelled consignee report has a reason');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name, kind, negative_policy, consignee_party_id)
                   VALUES (k('A'), k('CA'), k('BA'), 'WCX', 'امانت‌گیر', 'consignee', 'allow', k('CE1'))$q$, 'warehouse_consignee_shape',
                'T114 a consignee warehouse never goes negative');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name, kind, negative_policy)
                   VALUES (k('A'), k('CA'), k('BA'), 'WCY', 'امانت‌گیر', 'consignee', 'block')$q$, 'warehouse_consignee_shape',
                'T114 a consignee warehouse names its consignee');
END $$;
RESET ROLE;
DO $$
BEGIN
  PERFORM public.c_ctx('A');
  -- یکتای «یک برگشت برای هر ردیف» (بی نگهبان، مثل درون‌ریزی)
  PERFORM public.c_err($q$SET LOCAL session_replication_role = replica;
                          INSERT INTO inventory.consignment_entry (tenant_id, company_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id,
                                                                   reversal_of_entry_id, entry_date, qty_base, liability_base, source_module, source_doc_type, source_doc_id)
                          SELECT e.tenant_id, e.company_id, e.agreement_id, e.agreement_line_id, e.party_id, e.entry_kind, uuidv7(), e.reversal_of_entry_id,
                                 e.entry_date, e.qty_base, e.liability_base, e.source_module, e.source_doc_type, e.source_doc_id
                            FROM inventory.consignment_entry e WHERE e.reversal_of_entry_id IS NOT NULL LIMIT 1$q$,
                       'consign_entry_one_reversal', 'T114 an entry is reversed at most once');
  SET session_replication_role = origin;
END $$;
SET ROLE hk_app;
DO $$
BEGIN
  PERFORM c_ctx('A');
  DELETE FROM inventory.consignment_doc WHERE id = current_setting('hk.t114_doc')::uuid;
  -- پیش‌نویسِ کنارگذاشته بسته می‌شود (draft → closed؛ قید فعال‌سازی پیشین این گذار مجاز را ناممکن می‌کرد)
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = current_setting('hk.t114_ag')::uuid;
  PERFORM c_ok((SELECT status = 'closed' AND activated_at IS NULL FROM inventory.consignment_agreement WHERE id = current_setting('hk.t114_ag')::uuid),
               'T114 a draft agreement that was never activated can be closed');
END $$;
RESET ROLE;

-- ---------- T115 (D4R-DB-01، D4R-DB-04): همروندی واقعی با دو نشست (dblink؛ در نبود افزونه SKIP) ----------
-- افزونهٔ dblink همان طرح t94 (T94) است؛ در نبود آن SKIP
CREATE OR REPLACE FUNCTION public.c115_open(p_name text) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE v_pid integer;
BEGIN
  PERFORM t94.dblink_connect(p_name, format('dbname=%s user=%s host=%s port=%s', current_database(), current_user,
                                             split_part(current_setting('unix_socket_directories'), ',', 1), current_setting('port')));
  PERFORM t94.dblink_exec(p_name, 'SET ROLE hk_app');
  PERFORM t94.dblink_exec(p_name, 'BEGIN');
  PERFORM 1 FROM t94.dblink(p_name, $q$SELECT 1 FROM (SELECT c_ctx('A')) s$q$) AS x(v integer);
  SELECT x.pid INTO v_pid FROM t94.dblink(p_name, 'SELECT pg_backend_pid()') AS x(pid integer);
  RETURN v_pid;
END $$;
CREATE OR REPLACE FUNCTION public.c115_blocked(p_pid integer) RETURNS boolean
LANGUAGE plpgsql AS $$
BEGIN
  FOR i IN 1..200 LOOP
    IF EXISTS (SELECT 1 FROM pg_locks WHERE pid = p_pid AND NOT granted) THEN RETURN true; END IF;
    PERFORM pg_sleep(0.02);
  END LOOP;
  RETURN false;
END $$;
CREATE OR REPLACE FUNCTION public.c115_finish(p_name text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE v text; e text;
BEGIN
  SELECT x.v INTO v FROM t94.dblink_get_result(p_name, false) AS x(v text);
  e := t94.dblink_error_message(p_name);
  PERFORM 1 FROM t94.dblink_get_result(p_name, false) AS x(v text);
  RETURN CASE WHEN e = 'OK' THEN v ELSE 'ERROR: ' || regexp_replace(e, '^ERROR:\s+', '') END;
END $$;
-- قراردادهای تازه با موجودی صفر برای دو مسابقه
DO $$
DECLARE c text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c_ctx('A');
  FOREACH c IN ARRAY ARRAY['AGX1','AGX2','AGX3'] LOOP
    INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency)
    VALUES (public.k('A'), public.k('CA'), 'in', public.k('CS1'), c, '2026-03-21', 'IRR');
    INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
    SELECT public.k('A'), id, public.k('I.SH'), public.k('V.SH'), '2026-03-21', 'agreed_cost', 500000 FROM inventory.consignment_agreement WHERE code = c;
    UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = public.k('U1') WHERE code = c;
    INSERT INTO public.c_key SELECT c, id FROM inventory.consignment_agreement WHERE code = c ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  END LOOP;
  FOREACH c IN ARRAY ARRAY['AGY1','AGY2'] LOOP
    INSERT INTO inventory.consignment_agreement (tenant_id, company_id, direction, party_id, code, valid_from, currency, tax_model, pricing_basis,
                                                 commission_percent)
    VALUES (public.k('A'), public.k('CA'), 'in', public.k('CS2'), c, '2026-03-21', 'IRR', 'agency', 'commission', 10);
    INSERT INTO public.c_key SELECT c, id FROM inventory.consignment_agreement WHERE code = c ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  END LOOP;
END $$;
-- D4R-DB-01 (۱): بستن در جریان، رسید هم‌زمان منتظر قفل ردیف قرارداد می‌ماند و پس از commit بستن رد می‌شود
DO $$
DECLARE pid_r integer; v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c115_open('cl'); pid_r := public.c115_open('rc');
  PERFORM t94.dblink_exec('cl', $q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE code = 'AGX1'$q$);
  PERFORM t94.dblink_send_query('rc', $q$SELECT cs_doc('{"ag":"AGX1","type":"receipt","date":"2026-07-15","post":true,"lines":[{"sku":"SH","qty":5}]}')::text$q$);
  PERFORM public.c_ok(public.c115_blocked(pid_r), 'T115 D4R-DB-01 a receipt waits for an in-flight close of its agreement');
  PERFORM t94.dblink_exec('cl', 'COMMIT');
  v := public.c115_finish('rc');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_AGREEMENT_STATE', 'T115 D4R-DB-01 the receipt then sees the closed agreement: ' || coalesce(v, '-'));
  PERFORM t94.dblink_exec('rc', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('cl'); PERFORM t94.dblink_disconnect('rc');
END $$;
-- D4R-DB-01 (۲): رسید در جریان، بستن هم‌زمان منتظر می‌ماند و پس از commit رسید با موجودی ناصفر رد می‌شود
DO $$
DECLARE pid_c integer; v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c115_open('rc'); pid_c := public.c115_open('cl');
  PERFORM 1 FROM t94.dblink('rc', $q$SELECT cs_doc('{"ag":"AGX2","type":"receipt","date":"2026-07-15","post":true,"lines":[{"sku":"SH","qty":5}]}')::text$q$) AS x(v text);
  PERFORM t94.dblink_send_query('cl', $q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE code = 'AGX2' RETURNING code$q$);
  PERFORM public.c_ok(public.c115_blocked(pid_c), 'T115 D4R-DB-01 a close waits for an in-flight receipt of its agreement');
  PERFORM t94.dblink_exec('rc', 'COMMIT');
  v := public.c115_finish('cl');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_AGREEMENT_CLOSE', 'T115 D4R-DB-01 the close then sees the committed stock: ' || coalesce(v, '-'));
  PERFORM t94.dblink_exec('cl', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('cl'); PERFORM t94.dblink_disconnect('rc');
END $$;
-- D4R-DB-01 (۳): تعلیق در جریان؛ رسید هم‌زمان پس از commit رد می‌شود (رسید فقط در قرارداد فعال)
DO $$
DECLARE pid_r integer; v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c115_open('sp'); pid_r := public.c115_open('rc');
  PERFORM t94.dblink_exec('sp', $q$UPDATE inventory.consignment_agreement SET status = 'suspended' WHERE code = 'AGX3'$q$);
  PERFORM t94.dblink_send_query('rc', $q$SELECT cs_doc('{"ag":"AGX3","type":"receipt","date":"2026-07-15","post":true,"lines":[{"sku":"SH","qty":5}]}')::text$q$);
  PERFORM public.c_ok(public.c115_blocked(pid_r), 'T115 D4R-DB-01 a receipt waits for an in-flight suspension');
  PERFORM t94.dblink_exec('sp', 'COMMIT');
  v := public.c115_finish('rc');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_AGREEMENT_STATE', 'T115 D4R-DB-01 no receipt lands on a suspended agreement: ' || coalesce(v, '-'));
  PERFORM t94.dblink_exec('rc', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('sp'); PERFORM t94.dblink_disconnect('rc');
END $$;
-- D4R-DB-04: دو درج هم‌زمان سطر حق‌العملی یک variant «فقط امانی» در دو قرارداد؛ دومی پس از commit اولی رد می‌شود (قفل مشورتی variant)
DO $$
DECLARE pid_b integer; v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c115_open('la'); pid_b := public.c115_open('lb');
  PERFORM t94.dblink_exec('la', $q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis,
                                      commission_percent, reference_price) VALUES (k('A'), k('AGY1'), k('I.CO2'), k('V.CO2'), '2026-03-21', 'commission', 10, 2000000)$q$);
  PERFORM t94.dblink_send_query('lb', $q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis,
                                      commission_percent, reference_price) VALUES (k('A'), k('AGY2'), k('I.CO2'), k('V.CO2'), '2026-03-21', 'commission', 10, 2000000)
                                      RETURNING id::text$q$);
  PERFORM public.c_ok(public.c115_blocked(pid_b), 'T115 D4R-DB-04 a second agency line for the same consigned-only variant waits');
  PERFORM t94.dblink_exec('la', 'COMMIT');
  v := public.c115_finish('lb');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_LINE', 'T115 D4R-DB-04 the second agency line is refused after the first commits: ' || coalesce(v, '-'));
  PERFORM t94.dblink_exec('lb', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('la'); PERFORM t94.dblink_disconnect('lb');
END $$;

-- =====================================================================
-- بخش ۵: یافته‌های بازبینی دور چهارم (۰۵ §۱۳-۴؛ RA-xx و RB-xx): T117..T127
--   fixture جدا تا آزمون‌های پیشین دست‌نخورده بمانند: انبار W7؛ کالاهای R1 و R2 (بهای توافقی)، RS (سریالی)، RB (بچ‌دار)، RC (فقط امانی،
--   حق‌العملی)، RK (فقط امانی، کمیسیونی خرید-فروش)، RM (بهای کسری‌دار؛ انتظامی)، RO (فقط امانی، شرایط دیرتر)، RX و RY (کالای خودمان نزد
--   امانت‌گیر)؛ امانت‌گذار RP1 و RN1، امانت‌گیر RE1.
-- =====================================================================
RESET ROLE;
CREATE OR REPLACE FUNCTION public.c117_sku(p_code text, p_policy text, p_serial boolean DEFAULT false, p_batch boolean DEFAULT false) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE i uuid := uuidv7(); v uuid := uuidv7(); t uuid := core.current_tenant_id();
BEGIN
  INSERT INTO catalog.item (tenant_id, id, code, name, item_type, base_uom_id, posting_group_id, sstid, sstid_kind, track_serial, track_batch)
  VALUES (t, i, p_code, 'کالای آزمون ' || p_code, 'stock', public.k('PCS'), '30a00000-0000-7000-8000-00000000c041', '2710000138624', 'general', p_serial, p_batch);
  INSERT INTO catalog.item_uom (tenant_id, item_id, uom_id, factor, is_base) VALUES (t, i, public.k('PCS'), 1, true);
  INSERT INTO catalog.item_variant (tenant_id, id, item_id, code, is_default, consignment_policy) VALUES (t, v, i, p_code, true, p_policy);
  INSERT INTO public.c_key VALUES ('I.' || p_code, i), ('V.' || p_code, v);
END $$;
CREATE OR REPLACE FUNCTION public.c117_party(p_code text, p_roles text[]) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE p uuid := uuidv7(); t uuid := core.current_tenant_id();
BEGIN
  INSERT INTO parties.party (tenant_id, id, code, person_type, name) VALUES (t, p, p_code, 'legal', 'طرف آزمون ' || p_code);
  INSERT INTO parties.party_role (tenant_id, party_id, role) SELECT t, p, r FROM unnest(p_roles) r;
  INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name, source_module, source_entity_id)
  SELECT t, dt.id, dt.slot, p_code, 'طرف آزمون ' || p_code, 'parties', p FROM ledger.dimension_type dt WHERE dt.code = 'party' AND dt.tenant_id = t;
  INSERT INTO public.c_key VALUES (p_code, p);
END $$;
CREATE OR REPLACE FUNCTION public.c117_wh(p_code text, p_consignee text DEFAULT NULL) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE w uuid := uuidv7();
BEGIN
  INSERT INTO inventory.warehouse (tenant_id, id, company_id, branch_id, code, name, kind, negative_policy, consignee_party_id)
  VALUES (core.current_tenant_id(), w, public.k('CA'), public.k('BA'), p_code, 'انبار آزمون ' || p_code,
          CASE WHEN p_consignee IS NULL THEN 'standard' ELSE 'consignee' END, 'block', public.k(p_consignee));
  INSERT INTO public.c_key VALUES (p_code, w);
END $$;
-- قرارداد: {"party","model","basis","pct","bearer","memo","wh" (خروجی),"from","draft","lines":[{"sku","from","cost","pct","ref"}]}
CREATE OR REPLACE FUNCTION public.c117_ag(p_code text, p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE a uuid := uuidv7(); l jsonb;
BEGIN
  INSERT INTO inventory.consignment_agreement (tenant_id, id, company_id, direction, party_id, code, valid_from, currency, tax_model, pricing_basis,
                                               commission_percent, shrinkage_bearer, memo_tracking, warehouse_id, moadian_contract_uid)
  VALUES (core.current_tenant_id(), a, public.k('CA'), CASE WHEN p ? 'wh' THEN 'out' ELSE 'in' END, public.k(p->>'party'), p_code,
          coalesce((p->>'from')::date, DATE '2026-03-21'), 'IRR', coalesce(p->>'model', 'principal'), coalesce(p->>'basis', 'agreed_cost'),
          (p->>'pct')::numeric, coalesce(p->>'bearer', 'holder'), p ? 'memo', public.k(p->>'wh'),
          CASE WHEN p->>'model' = 'agency' THEN 'CONTRACT-' || p_code END);
  FOR l IN SELECT * FROM jsonb_array_elements(p->'lines') LOOP
    INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost,
                                                      commission_percent, reference_price)
    VALUES (core.current_tenant_id(), a, public.k('I.' || (l->>'sku')), public.k('V.' || (l->>'sku')),
            coalesce((l->>'from')::date, (p->>'from')::date, DATE '2026-03-21'), CASE WHEN l ? 'pct' THEN 'commission' ELSE 'agreed_cost' END,
            (l->>'cost')::numeric, (l->>'pct')::numeric, (l->>'ref')::numeric);
  END LOOP;
  IF NOT p ? 'draft' THEN
    UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now(), activated_by = public.k('U1') WHERE id = a;
  END IF;
  INSERT INTO public.c_key VALUES (p_code, a) ON CONFLICT (name) DO UPDATE SET id = EXCLUDED.id;
  RETURN a;
END $$;
-- ابطال سند امانی: قرینهٔ حرکت‌ها و ردیف‌های تعهد و سند GL
CREATE OR REPLACE FUNCTION public.c117_doc_cancel(p_doc uuid) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE h inventory.consignment_doc; m inventory.stock_move; o inventory.consignment_entry; v_r uuid;
BEGIN
  SELECT * INTO h FROM inventory.consignment_doc WHERE id = p_doc;
  FOR m IN SELECT * FROM inventory.stock_move WHERE source_doc_id = p_doc AND reversal_of_move_id IS NULL ORDER BY posting_seq DESC LOOP
    v_r := public.c_move(jsonb_build_object('company', m.company_id, 'wh', m.warehouse_id, 'item', m.item_id, 'variant', m.variant_id, 'batch', m.batch_id,
             'kind', m.move_kind, 'qty', -m.qty_base, 'date', m.move_date, 'rev', m.id, 'module', 'inventory', 'doc_type', m.source_doc_type,
             'doc', m.source_doc_id, 'line', m.source_line_id, 'agreement', m.consignment_agreement_id));
    SELECT * INTO o FROM inventory.consignment_entry WHERE move_id = m.id;
    IF o.id IS NOT NULL THEN
      INSERT INTO inventory.consignment_entry (tenant_id, agreement_id, agreement_line_id, party_id, entry_kind, move_id, reversal_of_entry_id,
                                               entry_date, qty_base, liability_base, source_module, source_doc_type, source_doc_id)
      VALUES (core.current_tenant_id(), o.agreement_id, o.agreement_line_id, o.party_id, o.entry_kind, v_r, o.id, o.entry_date, 1, -o.liability_base,
              o.source_module, o.source_doc_type, o.source_doc_id);
    END IF;
  END LOOP;
  UPDATE inventory.consignment_doc SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'ابطال آزمون',
         cancel_journal_id = public.c_rev_jr(h.gl_journal_id, h.doc_date) WHERE id = p_doc;
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
END $$;
-- انتقال کالای خودمان: {"sku","qty","from","to","date"} (به انبار امانت‌گیر با حساب consigned_out)
CREATE OR REPLACE FUNCTION public.c117_transfer(p jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid := uuidv7(); o uuid;
BEGIN
  o := public.c_mv('CA', p->>'from', p->>'sku', 'transfer_out', -(p->>'qty')::numeric, (p->>'date')::date, jsonb_build_object('doc', d));
  RETURN public.c_mv('CA', p->>'to', p->>'sku', 'transfer_in', (p->>'qty')::numeric, (p->>'date')::date, jsonb_build_object('doc', d, 'rule', 'source', 'src', o));
END $$;
-- پایان یک تراکنش سرویس: راستی‌آزمایی‌های deferred همان لحظه اجرا می‌شوند (هر سند در تراکنش خودش ثبت می‌شود)
CREATE OR REPLACE FUNCTION public.c117_now() RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  SET CONSTRAINTS ALL IMMEDIATE;
  SET CONSTRAINTS ALL DEFERRED;
END $$;
-- سند امانی، فروش/برگشت و شمارش ثبت‌شده، هر کدام در پایان تراکنش خودش سنجیده؛ گزینه‌ها همان cs_doc، cs_sale و cs_count (انبار پیش‌فرض W7)
CREATE OR REPLACE FUNCTION public.c117_doc(p_ag text, p_type text, p_date text, p_lines jsonb, p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid;
BEGIN
  d := public.cs_doc(jsonb_build_object('ag', p_ag, 'type', p_type, 'date', p_date, 'wh', public.k('W7'), 'post', true, 'lines', p_lines) || p);
  PERFORM public.c117_now();
  RETURN d;
END $$;
CREATE OR REPLACE FUNCTION public.c117_sale(p_date text, p_lines jsonb, p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid;
BEGIN
  d := public.cs_sale(jsonb_build_object('date', p_date, 'wh', public.k('W7'), 'lines', p_lines) || p);
  PERFORM public.c117_now();
  RETURN d;
END $$;
-- برگشت از سطر فروش با کلید p_line (همان SKU و قیمت سطر اصلی)؛ p_alloc: [{"ag","qty"}]
CREATE OR REPLACE FUNCTION public.c117_return(p_date text, p_line text, p_alloc jsonb, p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE x sales.invoice_line;
BEGIN
  SELECT * INTO x FROM sales.invoice_line WHERE id = public.k(p_line);
  RETURN public.c117_sale(p_date, jsonb_build_array(jsonb_build_object('sku', (SELECT v.code FROM catalog.item_variant v WHERE v.id = x.variant_id),
           'qty', (SELECT sum((a->>'qty')::numeric) FROM jsonb_array_elements(p_alloc) a), 'price', x.unit_price, 'orig', x.id, 'alloc', p_alloc)
           || CASE WHEN x.consignment_agreement_id IS NULL THEN '{}'::jsonb
                   ELSE jsonb_build_object('ag', (SELECT a.code FROM inventory.consignment_agreement a WHERE a.id = x.consignment_agreement_id)) END),
         jsonb_build_object('kind', 'return', 'original', x.invoice_id) || p);
END $$;
CREATE OR REPLACE FUNCTION public.c117_count(p_date text, p_lines jsonb, p jsonb DEFAULT '{}') RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE d uuid;
BEGIN
  d := public.cs_count(jsonb_build_object('wh', 'W7', 'date', p_date, 'post', true, 'lines', p_lines) || p);
  PERFORM public.c117_now();
  RETURN d;
END $$;
-- مانده‌ها: بدهکار منهای بستانکار یک کلید برای یک طرف
CREATE OR REPLACE FUNCTION public.c117_gl(p_key text, p_party text DEFAULT NULL) RETURNS numeric
LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(jl.debit_base - jl.credit_base), 0) FROM ledger.v_journal_line jl
   WHERE jl.company_id = public.k('CA') AND jl.posting_key = p_key AND jl.status <> 'voided'
     AND (p_party IS NULL OR jl.dim1_id IN (SELECT dv.id FROM ledger.dimension_value dv WHERE dv.party_id = public.k(p_party)))
$$;
CREATE OR REPLACE FUNCTION public.c117_qty(p_wh text, p_sku text, p_ag text DEFAULT NULL) RETURNS numeric
LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(b.qty), 0) FROM inventory.stock_balance b
   WHERE b.warehouse_id = public.k(p_wh) AND b.variant_id = public.k('V.' || p_sku) AND b.consignment_agreement_id IS NOT DISTINCT FROM public.k(p_ag)
$$;
GRANT EXECUTE ON FUNCTION public.c117_ag(text, jsonb), public.c117_doc_cancel(uuid), public.c117_transfer(jsonb), public.c117_gl(text, text),
  public.c117_qty(text, text, text), public.c117_now(), public.c117_doc(text, text, text, jsonb, jsonb), public.c117_sale(text, jsonb, jsonb),
  public.c117_count(text, jsonb, jsonb), public.c117_return(text, text, jsonb, jsonb) TO hk_app;
DO $$
DECLARE b text;
BEGIN
  PERFORM public.c_ctx('A');
  PERFORM public.c117_sku(s, 'allowed') FROM unnest(ARRAY['R1','R2','RM','RQ','RT','RF1','RF2','RF3','RF4']) s;
  PERFORM public.c117_sku(s, 'consigned_only') FROM unnest(ARRAY['RC','RK','RO']) s;
  PERFORM public.c117_sku(s, 'none') FROM unnest(ARRAY['RX','RY','RZ']) s;
  PERFORM public.c117_sku('RS', 'allowed', true);
  PERFORM public.c117_sku('RB', 'allowed', false, true);
  FOREACH b IN ARRAY ARRAY['B1','B2'] LOOP
    WITH x AS (INSERT INTO inventory.batch (tenant_id, item_id, batch_no) VALUES (public.k('A'), public.k('I.RB'), 'RB-' || b) RETURNING id)
    INSERT INTO public.c_key SELECT 'RB.' || b, id FROM x;
  END LOOP;
  PERFORM public.c117_party(s, ARRAY['consignor','customer']) FROM unnest(ARRAY['RP1','RP2','RN1','RN2','RP3']) s;
  PERFORM public.c117_party(s, ARRAY['consignee','customer']) FROM unnest(ARRAY['RE1','RE2']) s;
  PERFORM public.c117_wh('W7'); PERFORM public.c117_wh('WE1', 'RE1'); PERFORM public.c117_wh('WE2', 'RE2');
END $$;
SET ROLE hk_app;

-- ---------- T117 (RA-06، RB-06؛ INV-CSG-11): بازیافت کسری به ارزش خود همان کسری‌ها (FIFO)، جزئی و پس از ابطال ----------
DO $$
DECLARE d uuid; r uuid; r2 uuid;
BEGIN
  PERFORM c_ctx('A');
  -- دو نسخهٔ قیمت: ۶۰۰٬۰۰۰ و از ۲۴ مرداد ۶۵۰٬۰۰۰؛ R2 با بهای ۳۳۳٫۵ (گرد کردن سهم لات)
  PERFORM c117_ag('ARH', '{"party":"RP1","lines":[{"sku":"R1","cost":600000},{"sku":"R1","from":"2026-08-15","cost":650000},{"sku":"R2","cost":333.5},
                                                  {"sku":"RS","cost":5000000},{"sku":"RB","cost":1000}]}');
  PERFORM c117_doc('ARH', 'receipt', '2026-08-10', '[{"sku":"R1","qty":20},{"sku":"R2","qty":10}]');
  d := c117_doc('ARH', 'adjustment', '2026-08-11', '[{"sku":"R1","qty":2}]');
  PERFORM c117_doc('ARH', 'adjustment', '2026-08-16', '[{"sku":"R1","qty":1}]');
  PERFORM c_ok((SELECT qty = 3 AND value = 1850000 FROM inventory.consignment_shrinkage_open(k('ARH'), k('V.R1'))),
               'T117 fixture: 2 units short at 600,000 and one at 650,000');
  -- یک واحد پیدا شد: قدیمی‌ترین کسری به بهای خودش برمی‌گردد، نه بهای آخرین نسخه
  r := c117_doc('ARH', 'adjustment', '2026-08-17', '[{"sku":"R1","qty":1,"dir":"in"}]');
  PERFORM c_ok((SELECT e.liability_base = -600000 AND l.agreed_unit_cost = 600000 FROM inventory.consignment_entry e
                  JOIN inventory.consignment_agreement_line l ON l.id = e.agreement_line_id WHERE e.source_doc_id = r),
               'T117 RA-06 a found unit recovers the oldest shortage at the price it was charged');
  PERFORM c_err($q$SELECT c117_doc('ARH', 'adjustment', '2026-08-17', '[{"sku":"R1","qty":1,"dir":"in"}]', '{"entry_off":-50000}')$q$,
                'HK_INV_CONSIGN_SHRINKAGE', 'T117 RA-06 recovering at the latest price instead of the shortage''s own price is refused');
  PERFORM c_err($q$SELECT c117_doc('ARH', 'adjustment', '2026-08-17', '[{"sku":"R1","qty":1,"dir":"in"}]', '{"no_recovery":true}')$q$,
                'HK_INV_CONSIGN_SHRINKAGE', 'T117 RA-06 a found unit cannot skip the open shortage');
  -- ۳ واحد با ۲ کسری باز: دو حرکت بازیافت (هر کدام به بهای خودش) و مازاد بی ردیف
  r2 := c117_doc('ARH', 'adjustment', '2026-08-18', '[{"sku":"R1","qty":3,"dir":"in","moves":[1,1,1]}]');
  PERFORM c_ok((SELECT array_agg(e.liability_base::numeric ORDER BY m.posting_seq) = ARRAY[-600000,-650000]::numeric[]
                  FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id WHERE e.source_doc_id = r2)
               AND (SELECT count(*) FROM inventory.stock_move WHERE source_doc_id = r2) = 3
               AND (SELECT sum(liability_base) FROM inventory.consignment_entry WHERE agreement_id = k('ARH')) = 0
               AND c117_gl('inventory.consignment_accrued', 'RP1') = 0,
               'T117 RA-06 recovering every short unit brings the shortage liability back to exactly zero');
  -- ابطال کسری‌ای که بعداً بازیافت شده رد می‌شود؛ اول بازیافت بعدی باطل می‌شود
  PERFORM c_err(format('SELECT c117_doc_cancel(%L)', d), 'HK_INV_CONSIGN_DOC_CANCEL', 'T117 RA-06 a shortage is not cancelled under its later recovery');
  PERFORM c117_doc_cancel(r2);
  PERFORM c_ok((SELECT qty = 2 AND value = 1250000 FROM inventory.consignment_shrinkage_open(k('ARH'), k('V.R1')))
               AND c117_gl('inventory.consignment_accrued', 'RP1') = -1250000,
               'T117 RA-06 cancelling the recovery opens the same shortages again');
  PERFORM c117_doc_cancel(r);
  PERFORM c117_doc_cancel(d);
  PERFORM c_ok((SELECT qty = 1 AND value = 650000 FROM inventory.consignment_shrinkage_open(k('ARH'), k('V.R1')))
               AND c117_gl('inventory.consignment_accrued', 'RP1') = -650000,
               'T117 RA-06 a cancelled shortage is no longer open');
  -- بازیافت جزئی یک کسری گردشده: ۳ × ۳۳۳٫۵ = ۱٬۰۰۱؛ سه بازیافت یکی‌یکی ۳۳۴ + ۳۳۳ + ۳۳۴
  PERFORM c117_doc('ARH', 'adjustment', '2026-08-12', '[{"sku":"R2","qty":3}]');
  PERFORM c117_doc('ARH', 'adjustment', ('2026-08-' || x)::text, '[{"sku":"R2","qty":1,"dir":"in"}]') FROM generate_series(13, 15) x;
  PERFORM c_ok((SELECT array_agg(e.liability_base::numeric ORDER BY m.posting_seq) = ARRAY[1001,-334,-333,-334]::numeric[]
                  FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id WHERE m.variant_id = k('V.R2')),
               'T117 RA-06 a partly recovered shortage keeps no rounding residue');
END $$;

-- ---------- T118 (RA-01، RA-03؛ INV-CSG-19): شمارش — کسری پیداشده و کالای سریالی با دو مالکیت ----------
DO $$
DECLARE s uuid;
BEGIN
  PERFORM c_ctx('A');
  -- RA-01: کسری باز R1 = ۱ (از T117)؛ یک R1 مال خود فروشگاه هم هست (بهای استخر)
  PERFORM c_mv('CA','W7','R1','receipt',1,'2026-08-10','{"value":400000}');
  PERFORM c_mv('CA','W7','RB','receipt',1,'2026-08-10', jsonb_build_object('value', 800, 'batch', k('RB.B1')));
  s := c117_count('2026-08-20', jsonb_build_array(jsonb_build_object('sku', 'R1', 'counted', c117_qty('W7','R1','ARH') + 2)));
  PERFORM c_ok((SELECT status FROM inventory.count_session WHERE id = s) = 'posted'
               AND (SELECT adjust_qty_base FROM inventory.count_line_owner o JOIN inventory.count_line l ON l.id = o.line_id
                     WHERE l.session_id = s AND o.consignment_agreement_id = k('ARH')) = 1
               AND (SELECT qty FROM inventory.consignment_shrinkage_open(k('ARH'), k('V.R1'))) = 0,
               'T118 RA-01 a count that finds exactly the missing unit posts and recovers the shortage');
  -- کسری ۲، سپس اضافی ۳: دو واحد به امانت‌گذار، یکی مال فروشگاه
  PERFORM c117_doc('ARH', 'adjustment', '2026-08-21', '[{"sku":"R1","qty":2}]');
  s := c117_count('2026-08-22', jsonb_build_array(jsonb_build_object('sku', 'R1', 'counted', c117_qty('W7','R1','ARH') + 4)));
  PERFORM c_ok((SELECT adjust_qty_base FROM inventory.count_line_owner o JOIN inventory.count_line l ON l.id = o.line_id
                 WHERE l.session_id = s AND o.consignment_agreement_id = k('ARH')) = 2
               AND c117_qty('W7','R1') = 2
               AND (SELECT sum(liability_base) FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id
                     WHERE e.agreement_id = k('ARH') AND m.variant_id = k('V.R1')) = 0,
               'T118 RA-01 a count that finds more than the missing units posts: the shortage first, the rest is own stock');
  -- دو سطر بچ یک کالا در یک شمارش: یک کسری باز فقط یک بار بازیافت می‌شود
  PERFORM c117_doc('ARH', 'receipt', '2026-08-10', '[{"sku":"RB","qty":5,"batch":"RB.B1"},{"sku":"RB","qty":5,"batch":"RB.B2"}]');
  PERFORM c117_doc('ARH', 'adjustment', '2026-08-21', '[{"sku":"RB","qty":1,"batch":"RB.B1"}]');
  s := c117_count('2026-08-22', '[{"sku":"RB","batch":"RB.B1","counted":6},{"sku":"RB","batch":"RB.B2","counted":6}]');
  PERFORM c_ok((SELECT array_agg(coalesce(o.adjust_qty_base, 0)::numeric ORDER BY l.line_no) = ARRAY[1,0]::numeric[] FROM inventory.count_line l
                  LEFT JOIN inventory.count_line_owner o ON o.line_id = l.id AND o.consignment_agreement_id = k('ARH') WHERE l.session_id = s)
               AND c117_qty('W7','RB') = 2
               AND (SELECT sum(liability_base) FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id
                     WHERE m.variant_id = k('V.RB')) = 0,
               'T118 RA-01 two batch lines of one count recover one shortage once');
END $$;
DO $$
DECLARE s uuid; v_own uuid := uuidv7(); m uuid;
BEGIN
  PERFORM c_ctx('A');
  -- RA-03: سه گوشی در W7: RS-O مال فروشگاه، RS-C1 و RS-C2 مال ARH
  m := c_mv('CA','W7','RS','receipt',1,'2026-08-10','{"value":4000000}');
  INSERT INTO inventory.serial (tenant_id, id, item_id, variant_id, serial_no) VALUES (k('A'), v_own, k('I.RS'), k('V.RS'), 'RS-O');
  INSERT INTO inventory.serial_move (tenant_id, company_id, move_id, serial_id, qty_sign, warehouse_id) VALUES (k('A'), k('CA'), m, v_own, 1, k('W7'));
  PERFORM c117_doc('ARH', 'receipt', '2026-08-10', '[{"sku":"RS","qty":2,"serials":["RS-C1","RS-C2"]}]');
  -- گوشی گم‌شده مال امانت‌گذار است، هر چند ترتیب مصرف «اول کالای خود» باشد
  s := c117_count('2026-08-20', '[{"sku":"RS","counted":2,"out":["RS-C1"]}]');
  PERFORM c_ok((SELECT adjust_qty_base FROM inventory.count_line_owner o JOIN inventory.count_line l ON l.id = o.line_id
                 WHERE l.session_id = s AND o.consignment_agreement_id = k('ARH')) = -1
               AND c117_qty('W7','RS') = 1 AND c117_qty('W7','RS','ARH') = 1
               AND (SELECT liability_base FROM inventory.consignment_entry e JOIN inventory.stock_move x ON x.id = e.move_id WHERE x.variant_id = k('V.RS')) = 5000000,
               'T118 RA-03 a missing consigned serial is the consignor''s shortage, whatever the consume order says');
  -- جابه‌جایی: RS-C1 پیدا شد و RS-O گم؛ اختلاف صفر ولی مالکیت‌ها عوض می‌شوند
  s := c117_count('2026-08-21', '[{"sku":"RS","counted":2,"out":["RS-O"],"in":["RS-C1"]}]');
  PERFORM c_ok((SELECT status FROM inventory.count_session WHERE id = s) = 'posted'
               AND c117_qty('W7','RS') = 0 AND c117_qty('W7','RS','ARH') = 2
               AND (SELECT sum(e.liability_base) FROM inventory.consignment_entry e JOIN inventory.stock_move x ON x.id = e.move_id WHERE x.variant_id = k('V.RS')) = 0,
               'T118 RA-03 a zero-variance count with one found and one missing serial moves each serial''s own ownership');
  -- سریال ناشناختهٔ پیداشده مال فروشگاه است
  s := c117_count('2026-08-22', '[{"sku":"RS","counted":3,"in":["RS-NEW"]}]');
  PERFORM c_ok(c117_qty('W7','RS') = 1 AND c117_qty('W7','RS','ARH') = 2, 'T118 RA-03 a found serial nobody knew is own stock');
  PERFORM c_err($q$SELECT c117_count('2026-08-23', '[{"sku":"RS","counted":2}]')$q$, 'HK_INV_CONSIGN_ALLOCATE',
                'T118 RA-03 a serial-tracked variance is split only by its serials');
  PERFORM c_err($q$SELECT c117_count('2026-08-23', '[{"sku":"RS","counted":2,"out":["RS-C2"]}]', '{"skip_docs":true}')$q$,
                'HK_INV_COUNT_OWNERSHIP', 'T118 RA-03 a missing serial leaves stock through the adjustment documents of its count');
END $$;

-- ---------- T119 (RA-02، RA-07؛ INV-CSG-05، INV-CSG-09): سطر خدمت با برچسب قرارداد و تخفیف روی سطر حق‌العمل ----------
DO $$
DECLARE f uuid; h uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c117_ag('ARG', '{"party":"RN1","model":"agency","basis":"commission","pct":15,"lines":[{"sku":"RC","pct":15,"ref":30000}]}');
  -- سطر خدمت (یا کالای بی‌حرکت) که قرارداد حق‌العملی را نام می‌برد نه درآمد می‌ساخت و نه تعهد؛ حالا همان لحظهٔ درج رد می‌شود
  h := c_inv(jsonb_build_object('date', '2026-08-11'));
  PERFORM c_err(format($q$SELECT c_line(%L, 1, 'SRV', 1, 500000, jsonb_build_object('ag', k('ARG')))$q$, h), 'HK_SALES_CONSIGN_LINE',
                'T119 RA-02 a service line never names a consignment agreement (only a commission fee line does)');
  PERFORM c_err(format($q$SELECT c_line(%L, 1, 'SRV', 1, 500000, jsonb_build_object('ag', k('AGD')))$q$, h), 'HK_SALES_CONSIGN_LINE',
                'T119 RA-02 not even a closed or principal agreement');
  -- RA-07: تخفیف سطر حق‌العمل: خالص سطر = Σ حق‌العمل؛ ناخالص و تخفیف درآمد یا تخفیف فروش نمی‌سازند
  PERFORM c117_doc('ARG', 'receipt', '2026-08-10', '[{"sku":"RC","qty":50}]');
  PERFORM c117_sale('2026-08-11', '[{"sku":"RC","qty":1,"price":2000000,"ag":"ARG","alloc":[{"ag":"ARG","qty":1}]}]');
  f := cs_fee('{"ag":"ARG","date":"2026-08-12","ld":50000}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT gross_amount = 350000 AND discount_amount = 50000 AND net_amount = 300000 AND vat_amount = 30000
                  FROM sales.invoice_line WHERE invoice_id = f)
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = f)
                      AND posting_key = 'sales.consignment_agency_clearing') = 300000
               AND NOT EXISTS (SELECT 1 FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = f)
                                  AND posting_key IN ('sales.discount','sales.revenue','sales.consignment_commission_income')),
               'T119 RA-07 a discounted fee line posts: the consignor pays the net commission, no discount or income is booked twice');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"ARG","date":"2026-08-12","ld":50000,"price_off":50000}')$q$, 'HK_SALES_CONSIGN_FEE:',
                'T119 RA-07 the net (not the gross) of a fee line equals the commission');
END $$;

-- ---------- T120 (RA-05، RA-09، RB-09؛ INV-CSG-07، INV-CSG-09): گرد کردن تجمعی، برگشت پس از فاکتور حق‌العمل، فاکتور ارزی ----------
DO $$
DECLARE i uuid; r uuid; f1 uuid; f2 uuid; f3 uuid; e0 uuid; v_ids jsonb;
BEGIN
  PERFORM c_ctx('A');
  -- RA-09: یک سطر ۲ عددی با دو حرکت (دو بچ یا دو جعبه): خالص ۲٬۰۰۱ و مالیات ۲۰۰؛ سهم حرکت‌ها دقیقاً همان سطر است
  i := c117_sale('2026-08-13', '[{"sku":"RC","qty":2,"price":1001,"ld":1,"ag":"ARG","alloc":[{"ag":"ARG","qty":1},{"ag":"ARG","qty":1}]}]');
  PERFORM c_ok((SELECT array_agg(e.sale_net_base::numeric ORDER BY m.posting_seq) = ARRAY[1001,1000]::numeric[] AND sum(e.sale_tax_base) = 200
                       AND array_agg(e.commission_base::numeric ORDER BY m.posting_seq) = ARRAY[150,150]::numeric[] AND sum(e.liability_base) = 2201
                  FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id WHERE e.source_doc_id = i)
               AND (SELECT sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = i)
                      AND posting_key = 'sales.consignment_agency_clearing') = 1901,
               'T120 RA-09 the entries of a line that leaves in two moves add up to the line, and the clearing equals the entries');
  PERFORM c_err($q$SELECT c117_sale('2026-08-13', '[{"sku":"RC","qty":1,"price":2000,"ag":"ARG","alloc":[{"ag":"ARG","qty":1}]}]', '{"commission_off":1}')$q$,
                'HK_SALES_CONSIGN_ENTRY', 'T120 the commission of an entry follows the rule');
  -- RA-05: فروش ۳ × ۱۰٬۰۰۳: حق‌العمل ۴٬۵۰۱؛ سه برگشت یکی‌یکی: ۱٬۵۰۰ + ۱٬۵۰۱ + ۱٬۵۰۰
  i := c117_sale('2026-08-14', '[{"sku":"RC","qty":3,"price":10003,"ag":"ARG","key":"CS.RG.L","alloc":[{"ag":"ARG","qty":3}]}]');
  SELECT id INTO e0 FROM inventory.consignment_entry WHERE source_doc_id = i;
  f1 := cs_fee(jsonb_build_object('ag', 'ARG', 'date', '2026-08-14', 'entries', jsonb_build_array(e0)));
  PERFORM c117_now();
  r := c117_return('2026-08-15', 'CS.RG.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c_ok((SELECT commission_base = -1500 FROM inventory.consignment_entry WHERE source_doc_id = r), 'T120 RA-05 first return takes back its share');
  -- برگشت پس از فاکتور حق‌العمل: اصلاحی همان فاکتور همهٔ ردیف‌های پیشین و ردیف برگشت را نام می‌برد
  v_ids := (SELECT jsonb_agg(id) FROM inventory.consignment_entry WHERE source_doc_id IN (i, r));
  PERFORM c_err(format($q$SELECT cs_fee(jsonb_build_object('ag','ARG','date','2026-08-16','kind','correction','original',%1$L,'supersedes',%1$L,
                          'price_off',3001 + 1500,'entries',%2$L::jsonb))$q$, f1, (SELECT jsonb_agg(id) FROM inventory.consignment_entry WHERE source_doc_id = r)),
                'HK_SALES_CONSIGN_FEE:.*names every entry', 'T120 RA-05 the correction of a fee invoice never drops an entry already billed');
  f2 := cs_fee(jsonb_build_object('ag','ARG','date','2026-08-16','kind','correction','original',f1,'supersedes',f1,'entries',v_ids));
  PERFORM c117_now();
  PERFORM c_ok((SELECT net_amount FROM sales.invoice WHERE id = f2) = 3001
               AND (SELECT bool_and(fee_invoice_id = f2) AND count(*) = 2 FROM sales.v_consignment_fee_status WHERE entry_id IN (SELECT id FROM inventory.consignment_entry WHERE source_doc_id IN (i, r)))
               AND (SELECT sum(debit_base) - sum(credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = f2)
                      AND posting_key = 'sales.consignment_agency_clearing') = 1500,
               'T120 RA-05 a return after the fee invoice is billed as a negative commission by correcting that invoice');
  PERFORM c_err(format($q$SELECT cs_fee('{"ag":"ARG","date":"2026-08-16","entries":["%s"]}')$q$, e0), 'HK_SALES_CONSIGN_FEE:',
                'T120 RA-05 an entry billed by the current version is not billed again by another fee invoice');
  PERFORM c117_return('2026-08-17', 'CS.RG.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c117_return('2026-08-18', 'CS.RG.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c_ok((SELECT sum(e.commission_base) = 0 AND sum(e.liability_base) = 0 AND sum(e.sale_net_base) = 0 AND sum(e.sale_tax_base) = 0
                       AND array_agg(e.commission_base::numeric ORDER BY m.posting_seq) = ARRAY[4501,-1500,-1501,-1500]::numeric[]
                  FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id JOIN sales.invoice_line l ON l.id = e.source_line_id
                 WHERE k('CS.RG.L') IN (l.id, l.original_line_id)),
               'T120 RA-05 the whole sale returned one by one nets commission and liability to exactly zero');
  v_ids := (SELECT jsonb_agg(e.id) FROM inventory.consignment_entry e JOIN sales.invoice_line l ON l.id = e.source_line_id WHERE k('CS.RG.L') IN (l.id, l.original_line_id));
  f3 := cs_fee(jsonb_build_object('ag','ARG','date','2026-08-19','kind','correction','original',f1,'supersedes',f2,'entries',v_ids));
  PERFORM c117_now();
  PERFORM c_ok((SELECT net_amount = 0 AND total_amount = 0 AND status = 'posted' FROM sales.invoice WHERE id = f3), 'T120 RA-05 the last correction brings the fee to zero');
END $$;
-- RA-05: ابطال برگشت میانی. برگشت‌های ۱٬۵۰۰ و ۱٬۵۰۱؛ اولی باطل می‌شود؛ برگشت بعدی از «آنچه واقعاً برگشته» (۱٬۵۰۱) می‌شمارد، نه از گرد کردن ۱ از ۳
DO $$
DECLARE r1 uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c117_sale('2026-08-14', '[{"sku":"RC","qty":3,"price":10003,"ag":"ARG","key":"CS.RM.L","alloc":[{"ag":"ARG","qty":3}]}]');
  r1 := c117_return('2026-08-15', 'CS.RM.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c117_return('2026-08-15', 'CS.RM.L', '[{"ag":"ARG","qty":1}]');
  PERFORM cs_cancel(r1);
  PERFORM c117_now();
  PERFORM c117_return('2026-08-16', 'CS.RM.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c117_return('2026-08-17', 'CS.RM.L', '[{"ag":"ARG","qty":1}]');
  PERFORM c_ok((SELECT sum(e.commission_base) = 0 AND sum(e.liability_base) = 0
                       AND array_agg(e.commission_base::numeric ORDER BY m.posting_seq) = ARRAY[4501,-1500,-1501,1500,-1500,-1500]::numeric[]
                  FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.id = e.move_id JOIN sales.invoice_line l ON l.id = e.source_line_id
                 WHERE k('CS.RM.L') IN (l.id, l.original_line_id)),
               'T120 RA-05 a cancelled return between other returns still lets the sale net to exactly zero');
END $$;
DO $$
DECLARE i uuid; r uuid;
BEGIN
  PERFORM c_ctx('A');
  -- قرارداد خرید-فروش کمیسیونی: بدهی هم با همان قاعدهٔ تجمعی صفر می‌شود
  PERFORM c117_ag('ARK', '{"party":"RP1","basis":"commission","pct":15,"lines":[{"sku":"RK","pct":15,"ref":30000}]}');
  PERFORM c117_doc('ARK', 'receipt', '2026-08-10', '[{"sku":"RK","qty":10}]');
  PERFORM c117_sale('2026-08-14', '[{"sku":"RK","qty":3,"price":10003,"key":"CS.RK.L","alloc":[{"ag":"ARK","qty":3}]}]');
  PERFORM c117_return('2026-08-15', 'CS.RK.L', '[{"ag":"ARK","qty":1}]');
  PERFORM c117_return('2026-08-16', 'CS.RK.L', '[{"ag":"ARK","qty":2}]');
  PERFORM c_ok((SELECT sum(e.commission_base) = 0 AND sum(e.liability_base) = 0 AND min(e.liability_base) < 0 FROM inventory.consignment_entry e
                 WHERE e.agreement_id = k('ARK')),
               'T120 RA-05 a commission-basis principal sale returned in parts nets its liability to zero');
  -- فاکتور ارزی: واسط امانت‌گذار بی رواداری = ردیف‌ها؛ تفاوت گرد کردن در ledger.rounding
  i := c117_sale('2026-08-21', '[{"sku":"RC","qty":1,"price":330,"ag":"ARG","alloc":[{"ag":"ARG","qty":1}]}]', '{"hdr":{"currency":"USD","minor":2,"moadian":false,"rate":61234.02}}');
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = i) = 'posted'
               AND (SELECT sum(e.commission_base - e.liability_base) FROM inventory.consignment_entry e WHERE e.source_doc_id = i)
                   = (SELECT sum(debit_base - credit_base) FROM ledger.v_journal_line WHERE journal_id = (SELECT gl_journal_id FROM sales.invoice WHERE id = i)
                        AND posting_key = 'sales.consignment_agency_clearing'),
               'T120 RA-09 a foreign-currency agency sale posts the clearing exactly as its entries');
  PERFORM c_err($q$SELECT c117_sale('2026-08-21', '[{"sku":"RC","qty":1,"price":330,"ag":"ARG","alloc":[{"ag":"ARG","qty":1}]}]',
                                    '{"hdr":{"currency":"USD","minor":2,"moadian":false,"rate":61234.02},"agency_gl_off":1}')$q$, 'HK_COMMERCE_GL_AMOUNT',
                'T120 RA-09 the currency tolerance never hides a difference in the consignor clearing');
END $$;

-- ---------- T121 (RA-10، RA-11، RB-07؛ INV-CSG-22): حرکت امانی بی سند، افزوده به سند ثبت‌شده، یا با تاریخ دیگر ----------
DO $$
DECLARE d uuid; i uuid; c uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$SELECT c_mv('CA','W7','R1','consign_receipt',5,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                                                                                              'doc_type','inventory.consignment_doc'))$q$,
                'HK_INV_CONSIGN_MOVE_DOC', 'T121 RA-10 a consigned receipt without its document changes nothing');
  PERFORM c_err($q$SELECT c_mv('CA','W7','R1','sale_issue',-1,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                                                                                          'module','sales','doc_type','sales.invoice'))$q$,
                'HK_INV_CONSIGN_MOVE_DOC', 'T121 RA-10 a consigned sale move without its invoice is refused');
  PERFORM c_err($q$SELECT cs_doc(jsonb_build_object('ag','ARH','type','receipt','date','2026-08-24','wh',k('W7'),'lines','[{"sku":"R1","qty":1}]'::jsonb));
                   SELECT c_mv('CA','W7','R1','consign_receipt',1,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                          'doc_type','inventory.consignment_doc','doc',(SELECT id FROM inventory.consignment_doc WHERE status = 'draft' ORDER BY id DESC LIMIT 1)))$q$,
                'HK_INV_CONSIGN_MOVE_DOC', 'T121 RA-10 a draft document moves no consigned stock');
  -- حرکت دوم روی سند ثبت‌شده در تراکنشی دیگر
  d := c117_doc('ARH', 'receipt', '2026-08-24', '[{"sku":"R1","qty":3}]');
  PERFORM c_err(format($q$SELECT c_mv('CA','W7','R1','consign_receipt',7,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                            'doc_type','inventory.consignment_doc','doc',%L::uuid,'line',(SELECT id FROM inventory.consignment_doc_line WHERE doc_id = %L)))$q$, d, d),
                'HK_INV_CONSIGN_DOC_LINK', 'T121 RA-10 a posted receipt takes no second move');
  i := c117_sale('2026-08-24', '[{"sku":"R1","qty":1,"price":900000,"alloc":[{"ag":"ARH","qty":1}]}]');
  PERFORM c_err(format($q$SELECT c_mv('CA','W7','R1','sale_issue',-1,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                            'module','sales','doc_type','sales.invoice','doc',%L::uuid,'line',(SELECT id FROM sales.invoice_line WHERE invoice_id = %L)))$q$, i, i),
                'HK_SALES_STOCK_LINK', 'T121 RA-10 a posted invoice takes no second consigned move');
  PERFORM c_err(format($q$SELECT c_mv('CA','W7','R1','sale_issue',1,'2026-08-24', jsonb_build_object('rev',m.id,'agreement',k('ARH'),'module','sales',
                            'doc_type','sales.invoice','doc',%L::uuid,'line',m.source_line_id)) FROM inventory.stock_move m WHERE m.source_doc_id = %L$q$, i, i),
                'HK_INV_CONSIGN_MOVE_DOC', 'T121 RA-10 a move is reversed only when its document is cancelled');
  -- حرکت تازه روی سند باطل‌شده
  c := c117_doc('ARH', 'receipt', '2026-08-24', '[{"sku":"R1","qty":2}]');
  PERFORM c117_doc_cancel(c);
  PERFORM c_err(format($q$SELECT c_mv('CA','W7','R1','consign_receipt',2,'2026-08-24', jsonb_build_object('rule','none','agreement',k('ARH'),'no_acct',true,
                            'doc_type','inventory.consignment_doc','doc',%L::uuid,'line',(SELECT id FROM inventory.consignment_doc_line WHERE doc_id = %L)))$q$, c, c),
                'HK_INV_CONSIGN_DOC_CANCEL', 'T121 RA-10 a cancelled document takes no new move');
  -- RA-11: تاریخ حرکت = تاریخ سند (وگرنه نسخهٔ قیمت و دورهٔ تسویهٔ دیگری می‌گیرد)
  PERFORM c_err($q$SELECT c117_doc('ARH', 'receipt', '2026-08-24', '[{"sku":"R1","qty":1}]', '{"move_date":"2026-08-23"}')$q$, 'HK_INV_CONSIGN_MOVE_DOC',
                'T121 RA-11 a consigned receipt moves on its document date');
  PERFORM c_err($q$SELECT c117_sale('2026-08-24', '[{"sku":"R1","qty":1,"price":900000,"alloc":[{"ag":"ARH","qty":1}]}]', '{"move_date":"2026-08-14"}')$q$,
                'HK_INV_CONSIGN_MOVE_DOC', 'T121 RA-11 a consigned sale is priced on its invoice date, not on an earlier move date');
END $$;

-- ---------- T122 (RA-08، RA-12، RB-03، RB-04، RB-08؛ INV-CSG-02، INV-CSG-15، INV-CSG-16): کالای ما نزد امانت‌گیر ----------
DO $$
DECLARE r uuid; m uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c117_ag('ARO', '{"party":"RE1","wh":"WE1","lines":[{"sku":"RX","cost":250000}]}');
  PERFORM c117_ag('ARP', '{"party":"RE1","wh":"WE1","basis":"commission","pct":10,"lines":[{"sku":"RY","pct":10,"ref":1999995}]}');
  PERFORM c_mv('CA','W7','RX','receipt',10,'2026-08-10','{"value":1000000}');
  PERFORM c_mv('CA','W7','RY','receipt',10,'2026-08-10','{"value":5000000}');
  PERFORM c117_transfer('{"sku":"RX","qty":4,"from":"W7","to":"WE1","date":"2026-08-11"}');
  PERFORM c117_transfer('{"sku":"RY","qty":4,"from":"W7","to":"WE1","date":"2026-08-11"}');
  -- RB-04: ۱۰٪ از قیمت ۱٬۹۹۹٬۹۹۵ = ۱۹۹٬۹۹۹٫۵؛ قیمت فاکتور به ریال گرد می‌شود (۱٬۷۹۹٬۹۹۶) و حق‌العمل باقی قیمت گزارش است (۱۹۹٬۹۹۹)
  r := cs_creport('{"ag":"ARP","party":"RE1","customer":"RE1","wh":"WE1","date":"2026-08-12","lines":[{"sku":"RY","qty":2,"price":1799996,"reported":1999995,"commission":399998}]}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT status = 'posted' AND commission_total = 399998 FROM sales.consignee_report WHERE id = r)
               AND (SELECT net_amount FROM sales.invoice WHERE id = (SELECT sales_invoice_id FROM sales.consignee_report WHERE id = r)) + 399998 = 2 * 1999995,
               'T122 RB-04 a report whose net price is not a whole rial posts; invoice + commission = reported sales');
  PERFORM c_err($q$SELECT cs_creport('{"ag":"ARP","party":"RE1","customer":"RE1","wh":"WE1","date":"2026-08-12","lines":[{"sku":"RY","qty":1,"price":1799995,"reported":1999995,"commission":200000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T122 RB-04 the net price is rounded half up, not down');
  r := cs_creport('{"ag":"ARP","party":"RE1","customer":"RE1","wh":"WE1","date":"2026-08-12","lines":[{"sku":"RY","qty":1,"price":1799996,"kind":"shortage"}]}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT status FROM sales.consignee_report WHERE id = r) = 'posted', 'T122 RB-04 a shortage at the reference price rounds the same way');
  -- RA-08: تخفیف پنهان روی فاکتور گزارش
  PERFORM c_err($q$SELECT cs_creport('{"ag":"ARO","party":"RE1","customer":"RE1","wh":"WE1","date":"2026-08-12","lines":[{"sku":"RX","qty":1,"price":250000,"ld":100000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_LINE', 'T122 RA-08 a consignee report invoice carries no discount');
  -- RB-08: تاریخ گزارش = تاریخ فاکتور
  PERFORM c_err($q$SELECT cs_creport('{"ag":"ARO","party":"RE1","customer":"RE1","wh":"WE1","date":"2026-08-12","report_date":"2026-08-13","lines":[{"sku":"RX","qty":1,"price":250000}]}')$q$,
                'HK_SALES_CONSIGNEE_REPORT_INVOICE', 'T122 RB-08 the report and its invoice have the same date');
  -- RA-12: بستن قرارداد خروجی با کالای ما نزد امانت‌گیر
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARO')$q$, 'HK_INV_CONSIGN_AGREEMENT_CLOSE',
                'T122 RA-12 an outbound agreement with goods at the consignee is not closed');
  PERFORM c117_ag('ARO2', '{"party":"RE1","wh":"WE1","draft":true,"lines":[{"sku":"RX","cost":260000}]}');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARO2');   -- پیش‌نویس کالایی نگه نمی‌دارد
  PERFORM c117_ag('ARO3', '{"party":"RE1","wh":"WE1","bearer":"owner","from":"2026-08-13","lines":[{"sku":"RX","cost":260000}]}');
  -- هر دو قرارداد زنده: قرارداد مؤثر تاریخ (تازه‌تر) می‌گوید کسری با کیست
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARO');
  PERFORM c_ok((SELECT status FROM inventory.consignment_agreement WHERE id = k('ARO')) = 'closed',
               'T122 RA-12 the agreement closes when a successor of the same warehouse covers the goods');
  -- قرارداد بستهٔ «کسری با امانت‌گیر» دیگر جلو ثبت کسری ما را نمی‌گیرد؛ قرارداد زنده (کسری با مالک) داور است
  m := c_mv('CA','WE1','RX','adjust_out',-1,'2026-08-14');
  PERFORM c_ok(c117_qty('WE1','RX') = 3, 'T122 RA-12 a closed holder-borne agreement no longer blocks our write-off at the consignee');
  -- حتی در تاریخی که فقط بازهٔ قرارداد بسته آن را می‌پوشاند (پیش از شروع جانشین): قرارداد بسته داور نیست
  m := c_mv('CA','WE1','RX','adjust_out',-1,'2026-08-12');
  PERFORM c_ok(c117_qty('WE1','RX') = 2, 'T122 RA-12 a closed agreement never decides who bears a shortage, not even on a date only it covers');
  PERFORM c_err($q$SELECT c_mv('CA','WE1','RY','adjust_out',-1,'2026-08-14')$q$, 'HK_INV_CONSIGNEE_SHORTAGE',
                'T122 RA-12 the live holder-borne agreement of the item still bills its shortage');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARO3')$q$, 'HK_INV_CONSIGN_AGREEMENT_CLOSE',
                'T122 RA-12 the successor in turn stays open while it holds goods');
  -- کالا برگردد، سپس همه بسته شوند؛ انبار بی قرارداد زنده کالای تازه نمی‌گیرد
  PERFORM c117_transfer('{"sku":"RX","qty":2,"from":"WE1","to":"W7","date":"2026-08-15"}');
  PERFORM c117_transfer('{"sku":"RY","qty":1,"from":"WE1","to":"W7","date":"2026-08-15"}');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id IN (k('ARO3'), k('ARP'));
  PERFORM c_err($q$SELECT c117_transfer('{"sku":"RX","qty":1,"from":"W7","to":"WE1","date":"2026-08-16"}')$q$, 'HK_INV_CONSIGN_WAREHOUSE',
                'T122 RA-12 goods go to a consignee warehouse only under a live outbound agreement');
  PERFORM c_ok(c117_qty('W7','RX') = 8 AND c117_qty('WE1','RY') = 0, 'T122 fixture: the goods are back');
END $$;

-- ---------- T123 (RA-04، RB-02؛ INV-CSG-23): ادغام یا غیرفعال‌شدن نقش طرف، قرارداد زنده را قفل نمی‌کند ----------
DO $$
DECLARE i uuid; f uuid; s uuid;
BEGIN
  PERFORM c_ctx('A');
  -- امانت‌گذار RN2 (حق‌العملی) و RP2 (خرید-فروش) و امانت‌گیر RE2 هر کدام قرارداد زنده دارند، سپس در RN1، RP1 و RE1 ادغام می‌شوند
  UPDATE inventory.consignment_agreement SET status = 'suspended' WHERE id = k('ARG');   -- «فقط امانی» حق‌العملی مال یک قرارداد زنده است
  PERFORM c117_ag('ARM', '{"party":"RP2","lines":[{"sku":"R1","cost":500000}]}');
  PERFORM c117_ag('ARD', '{"party":"RP2","draft":true,"lines":[{"sku":"R1","cost":500000}]}');
  PERFORM c117_ag('ARD2', '{"party":"RP2","draft":true,"lines":[{"sku":"R1","cost":500000}]}');
  PERFORM c117_ag('ARN', '{"party":"RN2","model":"agency","basis":"commission","pct":10,"lines":[{"sku":"RO","pct":10,"ref":1000000}]}');
  PERFORM c117_ag('ARE', '{"party":"RE2","wh":"WE2","lines":[{"sku":"RX","cost":250000}]}');
  PERFORM c117_doc('ARM', 'receipt', '2026-08-10', '[{"sku":"R1","qty":5}]');
  PERFORM c117_doc('ARN', 'receipt', '2026-08-10', '[{"sku":"RO","qty":5}]');
  PERFORM c117_transfer('{"sku":"RX","qty":2,"from":"W7","to":"WE2","date":"2026-08-16"}');
  PERFORM c117_sale('2026-08-17', '[{"sku":"R1","qty":1,"price":900000,"alloc":[{"ag":"ARM","qty":1}]}]');
  PERFORM c117_sale('2026-08-17', '[{"sku":"RO","qty":1,"price":1000000,"ag":"ARN","alloc":[{"ag":"ARN","qty":1}]}]');
  -- پیش‌نویس تسویه پیش از ادغام
  s := cs_settle('{"ag":"ARM","date":"2026-08-18","period_to":"2026-08-18"}');
  INSERT INTO public.c_key VALUES ('CS.SETD', s);
  PERFORM c117_now();
  PERFORM parties.merge_parties(k('RP1'), k('RP2'), 'امانت‌گذار تکراری است', k('U1'));
  PERFORM parties.merge_parties(k('RN1'), k('RN2'), 'امانت‌گذار تکراری است', k('U1'));
  PERFORM parties.merge_parties(k('RE1'), k('RE2'), 'امانت‌گیر تکراری است', k('U1'));
  -- سند تازه یا پیش‌نویس با شخص بازنده رد می‌شود
  PERFORM c_err($q$SELECT c117_ag('ARZ', '{"party":"RP2","draft":true,"lines":[]}')$q$, 'HK_PARTY_MERGED', 'T123 RA-04 a new agreement never names a merged party');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active', activated_at = now() WHERE id = k('ARD')$q$, 'HK_PARTY_MERGED',
                'T123 RA-04 a draft agreement of a merged party is re-pointed before activation');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARD');
  UPDATE inventory.consignment_agreement SET party_id = k('RP1') WHERE id = k('ARD2');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARD2');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"ARM","party":"RP2","date":"2026-08-18","period_to":"2026-08-18"}')$q$, 'HK_PARTY_MERGED',
                'T123 RA-04 a new settlement names the surviving party');
  PERFORM c_err($q$UPDATE purchase.consignment_settlement SET notes = 'پیش‌نویس' WHERE id = k('CS.SETD')$q$, 'HK_PARTY_MERGED',
                'T123 RA-04 a draft settlement of a merged party is re-pointed first');
  PERFORM c_err($q$INSERT INTO inventory.warehouse (tenant_id, company_id, branch_id, code, name, kind, negative_policy, consignee_party_id)
                   VALUES (k('A'), k('CA'), k('BA'), 'WEZ', 'انبار امانت‌گیر بازنده', 'consignee', 'block', k('RE2'))$q$, 'HK_PARTY_MERGED',
                'T123 RA-04 a new consignee warehouse names the surviving party');
  -- خرید-فروش: تسویهٔ قرارداد طرف بازنده با شخص برنده
  UPDATE purchase.consignment_settlement SET party_id = k('RP1') WHERE id = k('CS.SETD');
  PERFORM c_err($q$SELECT cs_settle('{"ag":"ARM","party":"RN1","date":"2026-08-18","period_to":"2026-08-18","post":true}')$q$, 'HK_PUR_CONSIGN_SETTLEMENT',
                'T123 the settlement still belongs to the consignor of its agreement');
  s := cs_settle('{"ag":"ARM","party":"RP1","date":"2026-08-18","period_to":"2026-08-18","post":true}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT status = 'posted' AND payable_amount = 500000 FROM purchase.consignment_settlement WHERE id = s),
               'T123 RA-04 the agreement of a merged consignor is settled with the surviving party');
  -- حق‌العملی: فروش، فاکتور حق‌العمل و تسویه پس از ادغام
  i := c117_sale('2026-08-18', '[{"sku":"RO","qty":1,"price":1000000,"ag":"ARN","alloc":[{"ag":"ARN","qty":1}]}]');
  PERFORM c_err($q$SELECT cs_fee('{"ag":"ARN","customer":"RP1","date":"2026-08-19"}')$q$, 'HK_SALES_CONSIGN_FEE:',
                'T123 another party is still refused');
  f := cs_fee('{"ag":"ARN","customer":"RN1","date":"2026-08-19"}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT net_amount FROM sales.invoice WHERE id = f) = 200000, 'T123 RA-04 the fee invoice of a merged consignor bills the surviving party');
  s := cs_settle('{"ag":"ARN","party":"RN1","date":"2026-08-19","period_to":"2026-08-19","post":true}');
  PERFORM c117_now();
  -- بیرونی: گزارش امانت‌گیر بازنده با شخص برنده
  i := cs_creport('{"ag":"ARE","party":"RE1","customer":"RE1","wh":"WE2","date":"2026-08-19","lines":[{"sku":"RX","qty":2,"price":250000}]}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT status FROM sales.consignee_report WHERE id = i) = 'posted', 'T123 RA-04 the report of a merged consignee names the surviving party');
  -- تعلیق و بستن بی مانع؛ فعال‌سازی دوباره نقش فعال می‌خواهد
  PERFORM c117_doc('ARM', 'return', '2026-08-20', '[{"sku":"R1","qty":4}]');
  UPDATE inventory.consignment_agreement SET status = 'suspended' WHERE id IN (k('ARM'), k('ARE'), k('ARN'));
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id IN (k('ARM'), k('ARE'));
  PERFORM c_ok((SELECT bool_and(status = 'closed') FROM inventory.consignment_agreement WHERE id IN (k('ARM'), k('ARE'))),
               'T123 RA-04 an agreement of a merged party is suspended and closed');
  UPDATE inventory.consignment_agreement SET status = 'active' WHERE id = k('ARN');
  PERFORM c_ok((SELECT status FROM inventory.consignment_agreement WHERE id = k('ARN')) = 'active',
               'T123 RA-04 the surviving party''s role carries a merged party''s agreement');
  -- نقش غیرفعال: تعلیق آزاد، فعال‌سازی دوباره رد
  UPDATE parties.party_role SET is_active = false WHERE party_id = k('RN1') AND role = 'consignor';
  UPDATE inventory.consignment_agreement SET status = 'suspended' WHERE id = k('ARN');
  PERFORM c_err($q$UPDATE inventory.consignment_agreement SET status = 'active' WHERE id = k('ARN')$q$, 'HK_INV_CONSIGN_PARTY_ROLE',
                'T123 RA-04 a suspended agreement is resumed only with an active consignor role');
  PERFORM c117_doc('ARN', 'return', '2026-08-20', '[{"sku":"RO","qty":3}]');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARN');
  PERFORM c_ok((SELECT status FROM inventory.consignment_agreement WHERE id = k('ARN')) = 'closed', 'T123 RA-04 a consignor without the role can be closed out');
  UPDATE parties.party_role SET is_active = true WHERE party_id = k('RN1') AND role = 'consignor';
  UPDATE inventory.consignment_agreement SET status = 'active' WHERE id = k('ARG');
  DELETE FROM purchase.consignment_settlement WHERE id = k('CS.SETD');
END $$;

-- ---------- T124 (RA-14، RA-15، RA-16): گرد کردن انتظامی، فروش آفلاین پیش از شرایط قرارداد، تسویهٔ صفر ----------
DO $$
DECLARE v_memo numeric; i uuid; s uuid; r uuid;
BEGIN
  PERFORM c_ctx('A');
  v_memo := c117_gl('inventory.consigned_in_memo');
  -- RA-14: بهای ۳۳۳ ریال، رسید ۱ و دو فروش ۰٫۵؛ ۱۶۶ + ۱۶۷ = ۳۳۳ (نه ۱۶۷ + ۱۶۷)
  PERFORM c117_ag('ARI', '{"party":"RP3","memo":true,"lines":[{"sku":"RM","cost":333}]}');
  PERFORM c117_doc('ARI', 'receipt', '2026-08-10', '[{"sku":"RM","qty":1}]');
  PERFORM c_ok(c117_gl('inventory.consigned_in_memo') - v_memo = 333, 'T124 fixture: one unit is in the memorandum');
  PERFORM c117_sale('2026-08-11', '[{"sku":"RM","qty":0.5,"price":1000,"alloc":[{"ag":"ARI","qty":0.5}]}]');
  PERFORM c117_sale('2026-08-12', '[{"sku":"RM","qty":0.5,"price":1000,"alloc":[{"ag":"ARI","qty":0.5}]}]');
  PERFORM c_ok(c117_qty('W7','RM','ARI') = 0 AND c117_gl('inventory.consigned_in_memo') = v_memo
               AND (SELECT array_agg(memo_value::numeric ORDER BY posting_seq) = ARRAY[333,-166,-167]::numeric[] FROM inventory.stock_move
                     WHERE consignment_agreement_id = k('ARI')),
               'T124 RA-14 the memorandum returns to zero with the stock');
  -- RA-15: قرارداد «فقط امانی» از ۲۰۲۶-۰۸-۱۰؛ صندوق آفلاین با ساعت عقب، فروشی با تاریخ یک روز پیش از آن آورده است
  PERFORM c117_ag('ART', '{"party":"RP3","from":"2026-08-10","lines":[{"sku":"RT","cost":70000}]}');
  PERFORM c117_doc('ART', 'receipt', '2026-08-10', '[{"sku":"RT","qty":5}]');
  PERFORM c_err($q$SELECT c117_sale('2026-08-09', '[{"sku":"RT","qty":1,"price":100000,"alloc":[{"ag":"ART","qty":1}]}]')$q$, 'HK_INV_CONSIGN_',
                'T124 RA-15 an online sale before the agreement terms is refused');
  i := c117_sale('2026-08-09', '[{"sku":"RT","qty":1,"price":100000,"alloc":[{"ag":"ART","qty":1}]}]', jsonb_build_object('ticket_no', 9101, 'hdr', jsonb_build_object('origin', 'offline_device', 'channel', 'pos',
                  'device', k('DEV1'), 'ticket', uuidv7(), 'setm', 'cash', 'inty', 2)));
  PERFORM c_ok((SELECT status FROM sales.invoice WHERE id = i) = 'posted'
               AND (SELECT liability_base FROM inventory.consignment_entry WHERE source_doc_id = i) = 70000
               AND (SELECT count(*) FROM inventory.stock_exception x JOIN inventory.stock_move m ON m.id = x.move_id
                     WHERE m.source_doc_id = i AND x.kind = 'consignment_terms' AND x.status = 'open') = 1,
               'T124 RA-15 an offline sale before the agreement terms is accepted on the first terms and raised as an exception');
  -- RA-16: فروش و برگشت کامل در یک دوره
  PERFORM c117_ag('ARQ', '{"party":"RP3","lines":[{"sku":"RQ","cost":80000}]}');
  PERFORM c117_doc('ARQ', 'receipt', '2026-08-10', '[{"sku":"RQ","qty":2}]');
  PERFORM c117_sale('2026-08-11', '[{"sku":"RQ","qty":1,"price":100000,"key":"CS.RQ.L","alloc":[{"ag":"ARQ","qty":1}]}]');
  r := c117_return('2026-08-12', 'CS.RQ.L', '[{"ag":"ARQ","qty":1}]');
  s := cs_settle('{"ag":"ARQ","date":"2026-08-13","period_to":"2026-08-13","post":true}');
  PERFORM c117_now();
  PERFORM c_ok((SELECT status = 'posted' AND gl_journal_id IS NULL AND payable_amount = 0 AND qty_total = 0 FROM purchase.consignment_settlement WHERE id = s),
               'T124 RA-16 a settlement of a sale returned in the same period nets to zero and needs no journal');
  UPDATE purchase.consignment_settlement SET status = 'cancelled', cancelled_at = now(), cancel_reason = 'آزمون' WHERE id = s;
  PERFORM c117_now();
  PERFORM c_ok((SELECT status = 'cancelled' AND cancel_journal_id IS NULL FROM purchase.consignment_settlement WHERE id = s),
               'T124 RA-16 a zero settlement is cancelled without a reversal journal');
  s := cs_settle('{"ag":"ARQ","date":"2026-08-13","period_to":"2026-08-13","post":true}');
  PERFORM c117_doc('ARQ', 'return', '2026-08-14', '[{"sku":"RQ","qty":2}]');
  UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARQ');
  PERFORM c_ok((SELECT status FROM inventory.consignment_agreement WHERE id = k('ARQ')) = 'closed', 'T124 RA-16 the agreement closes after the zero settlement');
  -- مبلغ ناصفر بی سند نمی‌ماند
  PERFORM c117_sale('2026-08-14', '[{"sku":"RT","qty":1,"price":100000,"alloc":[{"ag":"ART","qty":1}]}]');
  s := cs_settle('{"ag":"ART","date":"2026-08-14","period_to":"2026-08-14"}');
  PERFORM c_err(format($q$UPDATE purchase.consignment_settlement SET status = 'posted', number_issued_id = c_num(company_id, 'purchase.consignment_settlement', id),
                            doc_no = 'X', posted_at = now(), due_date = doc_date WHERE id = %L$q$, s), 'csettle_journal|HK_PUR_CONSIGN_',
                'T124 RA-16 a settlement with money always has its journal');
  DELETE FROM purchase.consignment_settlement WHERE id = s;
END $$;

-- ---------- T125 (RA-13، RA-05، RA-06، RA-12): همروندی واقعی (dblink؛ در نبود افزونه SKIP) ----------
RESET ROLE;
-- دو نشست: اولی p_first را اجرا می‌کند و باز می‌ماند؛ دومی p_second را می‌فرستد و باید منتظر بماند؛ پس از commit اولی نتیجهٔ دومی برمی‌گردد
CREATE OR REPLACE FUNCTION public.c125_race(p_first text, p_second text, p_label text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE pid integer; v text;
BEGIN
  PERFORM public.c115_open('r1'); pid := public.c115_open('r2');
  PERFORM 1 FROM t94.dblink('r1', p_first) AS x(v text);
  PERFORM t94.dblink_send_query('r2', p_second);
  PERFORM public.c_ok(public.c115_blocked(pid), p_label || ' (the second session waits)');
  PERFORM t94.dblink_exec('r1', 'COMMIT');
  v := public.c115_finish('r2');
  PERFORM t94.dblink_exec('r2', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('r1'); PERFORM t94.dblink_disconnect('r2');
  RETURN v;
END $$;
DO $$
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RAISE NOTICE 'SKIP T125 races: dblink is not available'; END IF;
  PERFORM public.c_ctx('A');
  PERFORM public.c117_ag('ARF', '{"party":"RP3","draft":true,"lines":[]}');
  PERFORM public.c117_ag('ARW', '{"party":"RE1","wh":"WE2","lines":[{"sku":"RX","cost":250000}]}');
  PERFORM public.c117_ag('ARV', '{"party":"RP3","lines":[{"sku":"RF4","cost":40000}]}');
  PERFORM public.c117_doc('ARV', 'receipt', '2026-08-20', '[{"sku":"RF4","qty":5}]');
  PERFORM public.c117_doc('ARV', 'adjustment', '2026-08-21', '[{"sku":"RF4","qty":2,"dir":"out"}]');
  PERFORM public.c117_doc('ARV', 'adjustment', '2026-08-21', '[{"sku":"RF4","qty":1,"dir":"in"}]');   -- یکی از دو کسری پیدا شد
END $$;
-- RA-13: پذیرش variant ↔ سطر قرارداد
DO $$
DECLARE v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  v := public.c125_race($q$UPDATE catalog.item_variant SET consignment_policy = 'none' WHERE id = k('V.RF1') RETURNING code$q$,
         $q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
            VALUES (k('A'), k('ARF'), k('I.RF1'), k('V.RF1'), '2026-03-21', 'agreed_cost', 1000) RETURNING id::text$q$, 'T125 RA-13 policy to none, then a line');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_LINE', 'T125 RA-13 no agreement line lands on a variant that just left consignment: ' || coalesce(v, '-'));
  v := public.c125_race($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
            VALUES (k('A'), k('ARF'), k('I.RF2'), k('V.RF2'), '2026-03-21', 'agreed_cost', 1000) RETURNING id::text$q$,
         $q$UPDATE catalog.item_variant SET consignment_policy = 'none' WHERE id = k('V.RF2') RETURNING code$q$, 'T125 RA-13 a line, then policy to none');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_POLICY', 'T125 RA-13 a variant that just got an agreement line stays eligible: ' || coalesce(v, '-'));
END $$;
-- RA-13: «فقط امانی» ↔ سطر BOM
DO $$
DECLARE v text; b text := $q$WITH b AS (INSERT INTO catalog.bom (tenant_id, item_id, kind, version_no, yield_qty, yield_uom_id)
                                        VALUES (k('A'), k('I.LATTE'), 'recipe', %s, 1, k('CUP')) RETURNING id)
                             INSERT INTO catalog.bom_line (tenant_id, bom_id, line_no, component_item_id, qty, uom_id)
                             SELECT k('A'), b.id, 1, k('I.%s'), 1, k('PCS') FROM b RETURNING id::text$q$;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  v := public.c125_race($q$UPDATE catalog.item_variant SET consignment_policy = 'consigned_only' WHERE id = k('V.RF1') RETURNING code$q$, format(b, 21, 'RF1'),
                        'T125 RA-13 consigned-only, then a BOM line');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_BOM', 'T125 RA-13 a variant that just became consigned-only is no component: ' || coalesce(v, '-'));
  v := public.c125_race(format(b, 22, 'RF3'), $q$UPDATE catalog.item_variant SET consignment_policy = 'consigned_only' WHERE id = k('V.RF3') RETURNING code$q$,
                        'T125 RA-13 a BOM line, then consigned-only');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_BOM', 'T125 RA-13 a component that was just added is not made consigned-only: ' || coalesce(v, '-'));
END $$;
-- RA-12: بستن قرارداد خروجی ↔ انتقال کالا به انبار امانت‌گیر
DO $$
DECLARE v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  v := public.c125_race($q$UPDATE inventory.consignment_agreement SET status = 'closed', closed_at = now() WHERE id = k('ARW') RETURNING code$q$,
                        $q$SELECT c117_transfer('{"sku":"RX","qty":1,"from":"W7","to":"WE2","date":"2026-08-22"}')::text$q$, 'T125 RA-12 close, then transfer');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_WAREHOUSE', 'T125 RA-12 no goods land in the warehouse of an agreement that just closed: ' || coalesce(v, '-'));
END $$;
-- RA-06: دو سند پیداشدن هم‌زمان یک کسری (در دو انبار، پس قفل ماندهٔ انبار آن‌ها را سریال نمی‌کند)
DO $$
DECLARE v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  v := public.c125_race($q$SELECT c117_doc('ARV', 'adjustment', '2026-08-22', '[{"sku":"RF4","qty":1,"dir":"in"}]')::text$q$,
                        $q$SELECT c117_doc('ARV', 'adjustment', '2026-08-22', '[{"sku":"RF4","qty":1,"dir":"in"}]', jsonb_build_object('wh', k('W1')))::text$q$,
                        'T125 RA-06 two recoveries of one shortage');
  PERFORM public.c_ok(v ~ 'HK_INV_CONSIGN_SHRINKAGE|HK_INV_CONSIGN_DOC_ENTRY', 'T125 RA-06 one shortage is recovered once: ' || coalesce(v, '-'));
END $$;
-- RA-05: دو برگشت آخر که همدیگر را ندیده‌اند (دو انبار): هر کدام سهم «باقیمانده» را برداشته است؛ دومی رد می‌شود و سرویس دوباره حساب می‌کند
DO $$
DECLARE v text; r uuid;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c_ctx('A');
  PERFORM public.c117_sale('2026-08-20', '[{"sku":"RC","qty":3,"price":10003,"ag":"ARG","key":"CS.RJ.L","alloc":[{"ag":"ARG","qty":3}]}]');
  PERFORM public.c117_return('2026-08-21', 'CS.RJ.L', '[{"ag":"ARG","qty":1}]');
END $$;
DO $$
DECLARE v text; r uuid;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM public.c_ctx('A');
  PERFORM public.c115_open('r1');
  SELECT x.v INTO r FROM t94.dblink('r1', $q$SELECT cs_sale(jsonb_build_object('kind','return','date','2026-08-22','wh',k('W7'),'hold',true,
              'original',(SELECT invoice_id FROM sales.invoice_line WHERE id = k('CS.RJ.L')),
              'lines',jsonb_build_array(jsonb_build_object('sku','RC','qty',1,'price',10003,'orig',k('CS.RJ.L'),'ag','ARG','alloc','[{"ag":"ARG","qty":1}]'::jsonb))))$q$) AS x(v uuid);
  PERFORM public.c117_return('2026-08-22', 'CS.RJ.L', '[{"ag":"ARG","qty":1}]', jsonb_build_object('wh', public.k('W1')));
  PERFORM set_config('hk.t125_ret', r::text, false);
END $$;
DO $$
DECLARE v text;
BEGIN
  IF to_regnamespace('t94') IS NULL THEN RETURN; END IF;
  PERFORM t94.dblink_send_query('r1', format($q$SELECT 'ok' FROM (SELECT cs_sale_post(%L), c117_now()) x$q$, current_setting('hk.t125_ret')));
  v := public.c115_finish('r1');
  PERFORM public.c_ok(v ~ 'HK_SALES_CONSIGN_RETURN.*commission left', 'T125 RA-05 the last of two concurrent returns leaves no commission behind: ' || coalesce(v, '-'));
  PERFORM t94.dblink_exec('r1', 'ROLLBACK');
  PERFORM t94.dblink_disconnect('r1');
  PERFORM public.c_ctx('A');
  PERFORM public.c117_return('2026-08-22', 'CS.RJ.L', '[{"ag":"ARG","qty":1}]');
  PERFORM public.c_ok((SELECT sum(e.commission_base) = 0 FROM inventory.consignment_entry e JOIN sales.invoice_line l ON l.id = e.source_line_id
                        WHERE public.k('CS.RJ.L') IN (l.id, l.original_line_id)), 'T125 RA-05 the retried return brings the commission to zero');
END $$;

-- ---------- T126 (RB-10؛ ۰۸ §۵-۴): مهاجرت کالای خودمان نزد امانت‌گیر — افتتاحیه در انبار خودمان و انتقال در همان تاریخ ----------
DO $$
DECLARE op uuid := uuidv7(); tr uuid := uuidv7(); ol uuid; tl uuid; n uuid; o uuid; m uuid; v uuid;
BEGIN
  PERFORM c_ctx('A');
  PERFORM c117_sku('MG1', 'none'); PERFORM c117_wh('WM0'); PERFORM c117_wh('WM1', 'RE1');
  -- انبار امانت‌گیر و قرارداد خروجی را T04b می‌سازد؛ T12: ۴ عدد در انبار خودمان و ۶ عدد نزد امانت‌گیر، هر کدام ۵۰۰٬۰۰۰
  PERFORM c117_ag('AGMG', '{"party":"RE1","wh":"WM1","lines":[{"sku":"MG1","cost":700000}]}');
  PERFORM c_err($q$SELECT c_mv('CA','WM1','MG1','opening',6,'2026-03-21','{"value":3000000,"origin":"migration"}')$q$, 'HK_INV_CONSIGNEE_KIND',
                'T126 RB-10 no opening goes straight into a consignee warehouse');
  -- (۱) سند افتتاحیه، بی سند حسابداری: جمع هر دو ردیف T12 در انبار خودمان
  INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, amount_unit, origin)
  VALUES (k('A'), op, k('CA'), k('BA'), 'opening', '2026-03-21', k('WM0'), 'IRR', 'migration');
  INSERT INTO inventory.stock_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction, input_value)
  VALUES (k('A'), uuidv7(), op, 1, k('I.MG1'), k('V.MG1'), k('PCS'), 10, 10, 'in', 5000000) RETURNING id INTO ol;
  PERFORM c_mv('CA','WM0','MG1','opening',10,'2026-03-21', jsonb_build_object('value', 5000000, 'origin', 'migration', 'doc', op, 'line', ol,
                                                                              'doc_type', 'inventory.opening'));
  n := c_num(k('CA'), 'inventory.opening', op);
  UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'not_required' WHERE id = op;
  PERFORM c117_now();
  -- (۲) انتقال یک‌مرحله‌ای همان تاریخ به انبار امانت‌گیر، با سند حسابداری ۱۴۰۳ در برابر ۱۴۰۱
  INSERT INTO inventory.stock_doc (tenant_id, id, company_id, branch_id, doc_type, doc_date, warehouse_id, to_warehouse_id, origin)
  VALUES (k('A'), tr, k('CA'), k('BA'), 'transfer', '2026-03-21', k('WM0'), k('WM1'), 'migration');
  INSERT INTO inventory.stock_doc_line (tenant_id, id, doc_id, line_no, item_id, variant_id, uom_id, qty, qty_base, direction)
  VALUES (k('A'), uuidv7(), tr, 1, k('I.MG1'), k('V.MG1'), k('PCS'), 6, 6, 'out') RETURNING id INTO tl;
  o := c_mv('CA','WM0','MG1','transfer_out',-6,'2026-03-21', jsonb_build_object('doc', tr, 'line', tl, 'doc_type', 'inventory.transfer', 'origin', 'migration'));
  m := c_mv('CA','WM1','MG1','transfer_in',6,'2026-03-21', jsonb_build_object('rule', 'source', 'src', o, 'doc', tr, 'line', tl,
                                                                             'doc_type', 'inventory.transfer', 'origin', 'migration'));
  n := c_num(k('CA'), 'inventory.transfer', tr);
  PERFORM c_err(format($q$UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = %L, doc_no = 'T', gl_status = 'not_required'
                           WHERE id = %L$q$, n, tr), 'HK_COMMERCE_STOCK_GL_MISSING',
                'T126 RB-10 the transfer moves value to the consigned-out account, so it has a journal even in a migration');
  UPDATE inventory.stock_doc SET status = 'posted', posted_at = now(), number_issued_id = n, doc_no = c_no(n), gl_status = 'posted',
         gl_journal_id = c_stock_jr(k('CA'), '2026-03-21', 'inventory.transfer', tr, ARRAY[tr]) WHERE id = tr;
  PERFORM c117_now();
  PERFORM c_ok((SELECT s.qty = 4 FROM inventory.stock_balance s WHERE s.warehouse_id = k('WM0') AND s.variant_id = k('V.MG1'))
               AND (SELECT s.qty = 6 FROM inventory.stock_balance s WHERE s.warehouse_id = k('WM1') AND s.variant_id = k('V.MG1')),
               'T126 RB-10 opening in our own warehouse plus a transfer on the cutover date gives both balances');
  PERFORM c_ok(c_mval(m) = 3000000
               AND (SELECT sum(l.debit_base - l.credit_base) = 3000000 FROM ledger.journal_line l WHERE l.journal_id = (SELECT gl_journal_id FROM inventory.stock_doc WHERE id = tr)
                      AND l.account_id = (SELECT asset_account_id FROM inventory.stock_move WHERE id = m)),
               'T126 RB-10 the goods at the consignee keep their cost, on the consigned-out account');
  -- ابطال کار مهاجرت: اول انتقال، سپس افتتاحیه
  PERFORM c_err(format($q$SELECT c_mv('CA','WM0','MG1','opening',-10,'2026-03-21', jsonb_build_object('rev', (SELECT id FROM inventory.stock_move WHERE source_doc_id = %L)))$q$, op),
                'HK_INV_NEGATIVE_STOCK', 'T126 RB-10 the opening is not undone while the consignee still holds its goods');
END $$;

-- ---------- T127 (RA-10، RB-07، RA-05، RA-14؛ INV-CSG-22..24): راستی‌آزمایی کامل پس از همهٔ آزمون‌ها، و گرفتن هر خرابی یک بستهٔ درون‌ریزی ----------
DO $$
DECLARE v text;
BEGIN
  PERFORM public.c_ctx('A');
  SELECT string_agg(problem || ' ' || coalesce(detail, ''), '; ') INTO v FROM inventory.consignment_verify_all(public.k('CA'));
  PERFORM public.c_ok(v IS NULL, 'T127 moves, entries, settlements and the ledger reconcile after the whole suite: ' || coalesce(v, '-'));
END $$;
-- هر خرابی با تریگرهای خاموش (session_replication_role = replica، مثل درون‌ریزی) ساخته، سنجیده و برگردانده می‌شود
CREATE OR REPLACE FUNCTION public.c127_probe(p_sql text, p_expected text, p_label text) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v text; n integer;
BEGIN
  BEGIN
    SET LOCAL session_replication_role = replica;
    EXECUTE p_sql;
    GET DIAGNOSTICS n = ROW_COUNT;
    SET LOCAL session_replication_role = origin;
    SELECT string_agg(DISTINCT problem, ',' ORDER BY problem) INTO v FROM inventory.consignment_verify_all(public.k('CA'));
    RAISE EXCEPTION 'T127_PROBE_ROLLBACK';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'T127_PROBE_ROLLBACK' THEN RAISE; END IF;
  END;
  PERFORM public.c_ok(n = 1, p_label || ' — the probe changes one row: ' || coalesce(n, -1));
  PERFORM public.c_ok(v = p_expected, p_label || ' — found: ' || coalesce(v, '-'));
END $$;
DO $$
BEGIN
  PERFORM public.c_ctx('A');
  PERFORM public.c127_probe($q$UPDATE inventory.stock_move SET move_date = move_date - 1 WHERE id = (SELECT m.id FROM inventory.stock_move m
                                 WHERE m.consignment_agreement_id = k('ART') AND m.move_kind = 'consign_receipt')$q$,
                            'consigned_move_undocumented', 'T127 RA-10 a move that does not match its document');
  PERFORM public.c127_probe($q$DELETE FROM inventory.consignment_entry WHERE id = (SELECT e.id FROM inventory.consignment_entry e
                                 WHERE e.agreement_id = k('ART') AND e.entry_kind = 'sale' ORDER BY e.id DESC LIMIT 1)$q$,
                            'accrued_unreconciled,consigned_move_without_entry', 'T127 RB-07 a sale whose liability entry is missing');
  PERFORM public.c127_probe($q$DELETE FROM inventory.consignment_entry WHERE agreement_id = k('ARV') AND entry_kind = 'shrinkage' AND qty_base > 0$q$,
                            'accrued_unreconciled,consigned_move_without_entry,shrinkage_unbalanced', 'T127 RB-07 a shortage whose liability entry is missing');
  PERFORM public.c127_probe($q$UPDATE inventory.consignment_entry SET liability_base = liability_base + 1 WHERE id = (SELECT e.id FROM inventory.consignment_entry e
                                 WHERE e.agreement_id = k('ART') AND e.entry_kind = 'sale' ORDER BY e.id DESC LIMIT 1)$q$,
                            'accrued_unreconciled,entry_amount_mismatch', 'T127 RB-07 a sale entry with another amount');
  PERFORM public.c127_probe($q$UPDATE inventory.consignment_entry SET commission_base = commission_base + 1 WHERE id = (SELECT e.id FROM inventory.consignment_entry e
                                 WHERE e.agreement_id = k('ARG') AND e.entry_kind = 'sale_return' ORDER BY e.id DESC LIMIT 1)$q$,
                            'agency_clearing_unreconciled,entry_amount_mismatch', 'T127 RA-05 a return entry with another commission');
  PERFORM public.c127_probe($q$UPDATE inventory.consignment_entry SET liability_base = liability_base + 1
                                WHERE agreement_id = k('ARV') AND entry_kind = 'shrinkage' AND qty_base > 0$q$,
                            'accrued_unreconciled,entry_amount_mismatch,shrinkage_unbalanced', 'T127 RA-06 a shortage entry with another amount');
  PERFORM public.c127_probe($q$UPDATE inventory.consignment_entry SET liability_base = liability_base + 1 WHERE id = (SELECT e.id FROM inventory.consignment_entry e
                                 WHERE e.agreement_id = k('ARV') AND e.entry_kind = 'shrinkage' AND e.qty_base < 0 ORDER BY e.id LIMIT 1)$q$,
                            'accrued_unreconciled,shrinkage_unbalanced', 'T127 RA-06 a recovery that does not mirror its shortage');
  PERFORM public.c127_probe($q$UPDATE ledger.journal_line SET credit_base = credit_base + 1 WHERE (journal_id, line_no) = (SELECT l.journal_id, l.line_no FROM ledger.v_journal_line l
                                 WHERE l.company_id = k('CA') AND l.posting_key = 'inventory.consignment_accrued' AND l.credit_base > 0 AND l.status <> 'voided' LIMIT 1)$q$,
                            'accrued_unreconciled', 'T127 RB-07 a ledger balance of the accrued liability that no entry explains');
  PERFORM public.c127_probe($q$UPDATE ledger.journal_line SET credit_base = credit_base + 1 WHERE (journal_id, line_no) = (SELECT l.journal_id, l.line_no FROM ledger.v_journal_line l
                                 WHERE l.company_id = k('CA') AND l.posting_key = 'sales.consignment_agency_clearing' AND l.credit_base > 0 AND l.status <> 'voided' LIMIT 1)$q$,
                            'agency_clearing_unreconciled', 'T127 RB-07 a ledger balance of the consignor clearing that no entry explains');
  PERFORM public.c127_probe($q$UPDATE ledger.journal_line SET debit_base = debit_base + 1 WHERE (journal_id, line_no) = (SELECT l.journal_id, l.line_no FROM ledger.v_journal_line l
                                 WHERE l.company_id = k('CA') AND l.posting_key = 'inventory.consigned_in_memo' AND l.debit_base > 0 AND l.status <> 'voided' LIMIT 1)$q$,
                            'memo_unreconciled', 'T127 RB-07 a memorandum balance that no stock explains');
  PERFORM public.c127_probe($q$UPDATE inventory.stock_move SET memo_value = memo_value + 1 WHERE id = (SELECT m.id FROM inventory.stock_move m
                                 WHERE m.consignment_agreement_id = k('ARI') ORDER BY m.posting_seq DESC LIMIT 1)$q$,
                            'memo_unreconciled,memo_value_mismatch', 'T127 RA-14 a memorandum value outside the rounding rule');
  PERFORM public.c127_probe($q$UPDATE inventory.consignment_entry SET sale_tax_base = sale_tax_base + 1 WHERE id = (SELECT e.id FROM inventory.consignment_entry e
                                 WHERE e.company_id = k('CA') AND e.reversal_of_entry_id IS NOT NULL AND e.entry_kind = 'sale' LIMIT 1)$q$,
                            'reversal_not_mirrored', 'T127 a reversal entry mirrors the tax of the sale too');
  PERFORM public.c127_probe($q$INSERT INTO sales.consignment_fee_entry (tenant_id, invoice_id, invoice_line_id, entry_id)
                               SELECT f.tenant_id, x.invoice_id, x.invoice_line_id, f.entry_id
                                 FROM (SELECT f0.* FROM sales.consignment_fee_entry f0 JOIN inventory.consignment_entry e ON e.id = f0.entry_id
                                        WHERE sales.is_current_version(f0.invoice_id) AND e.agreement_id = k('ARN') LIMIT 1) f,
                                      (SELECT f0.* FROM sales.consignment_fee_entry f0 JOIN inventory.consignment_entry e ON e.id = f0.entry_id
                                        WHERE sales.is_current_version(f0.invoice_id) AND e.agreement_id = k('ARG') LIMIT 1) x$q$,
                            'commission_billed_twice', 'T127 RA-05 an entry billed by two live fee invoices');
  PERFORM public.c127_probe($q$UPDATE inventory.stock_balance SET qty = -1 WHERE id = (SELECT b.id FROM inventory.stock_balance b
                                 WHERE b.consignment_agreement_id = k('ARV') ORDER BY b.id LIMIT 1)$q$,
                            'consigned_balance_negative', 'T127 a negative consigned balance that no offline sale explains');
  PERFORM public.c127_probe($q$INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value, cost_status, gl_date)
                               SELECT m.tenant_id, m.company_id, (SELECT p.id FROM inventory.cost_pool p WHERE p.company_id = m.company_id ORDER BY p.id LIMIT 1), m.id,
                                      'initial', false, 'move', 1, 'known', m.move_date
                                 FROM inventory.stock_move m WHERE m.consignment_agreement_id = k('ART') AND m.move_kind = 'consign_receipt'
                                ORDER BY m.posting_seq LIMIT 1$q$,
                            'consigned_move_valued', 'T127 a consigned move never carries a value');
  PERFORM public.c127_probe($q$INSERT INTO inventory.consignment_agreement_line (tenant_id, agreement_id, item_id, variant_id, effective_from, pricing_basis, agreed_unit_cost)
                               VALUES (k('A'), k('ART'), k('I.RC'), k('V.RC'), DATE '2026-03-21', 'agreed_cost', 1)$q$,
                            'agency_variant_shared', 'T127 a consigned-only item of an agency agreement belongs to one live agreement');
END $$;

-- ---------- T116 (بازماندهٔ جهش mutation:commerce): پیوند سند مؤدیان با جدول خُرد tax.invoice (فقط زنجیرهٔ مستقل؛ پایگاه یکپارچه را 99 C7 می‌سنجد) ----------
DO $$
DECLARE h uuid; d1 uuid := uuidv7(); d2 uuid := uuidv7(); d3 uuid := uuidv7(); v_schema boolean := to_regnamespace('tax') IS NULL;
BEGIN
  IF to_regclass('tax.invoice') IS NOT NULL THEN
    RAISE NOTICE 'SKIP T116: tax.invoice is installed';
    RETURN;
  END IF;
  IF v_schema THEN CREATE SCHEMA tax; END IF;
  CREATE TABLE tax.invoice (tenant_id uuid NOT NULL, id uuid PRIMARY KEY, status text NOT NULL);
  PERFORM c_ctx('A');
  h := c_inv(jsonb_build_object('moadian', false, 'date', '2026-07-06'));
  PERFORM c_line(h, 1, 'SRV', 1, 500000);
  PERFORM c_post(h);
  INSERT INTO tax.invoice VALUES (k('A'), d1, 'sent'), (k('A'), d2, 'withdrawn'), (k('A'), d3, 'sent');
  UPDATE sales.invoice SET tax_document_id = d1 WHERE id = h;                -- سند نخست
  UPDATE tax.invoice SET status = 'withdrawn' WHERE id = d1;                 -- ابطال آن در سامانه
  PERFORM c_err(format($q$UPDATE sales.invoice SET tax_document_id = NULL WHERE id = %L$q$, h), 'HK_SALES_TAX_DOC_RELINK',
                'T116 the link is never cleared, even from a withdrawn tax document');
  PERFORM c_err(format($q$UPDATE sales.invoice SET tax_document_id = %L WHERE id = %L$q$, d2, h), 'HK_SALES_TAX_DOC_RELINK',
                'T116 the replacement tax document is not itself withdrawn');
  UPDATE sales.invoice SET tax_document_id = d3 WHERE id = h;                -- جایگزینی مجاز: withdrawn ← زنده
  SET CONSTRAINTS ALL IMMEDIATE;
  PERFORM c_ok((SELECT tax_document_id FROM sales.invoice WHERE id = h) = d3, 'T116 a withdrawn tax document is replaced by a live one');
  DROP TABLE tax.invoice;
  IF v_schema THEN DROP SCHEMA tax; END IF;
END $$;
-- T116 (ادامه، نقش ممتاز): hk_app اصلاً UPDATE ستون‌های هویت سریال را ندارد (GRANT)؛ لایهٔ دوم، نگهبان، برای تابع‌های definer و مهاجرت
DO $$
BEGIN
  PERFORM c_ctx('A');
  PERFORM c_err($q$UPDATE inventory.serial SET serial_no = serial_no || '-X' WHERE id = '30a00000-0000-7000-8000-0000000e0a02'$q$, 'HK_INV_SERIAL_IMMUTABLE',
                'T116 a serial number is never renamed, even by a privileged role');
END $$;

\echo 'ALL 30_commerce TESTS PASSED'
