-- =====================================================================
-- آزمون پایگاه داده‌ای 70_platform.sql (صفحهٔ کنترل؛ سند: docs/design/09-owner-platform.md §۷ و §۹)
--
-- اجرا (از ریشهٔ مخزن؛ پایگاه دادهٔ «جدا»؛ 00_foundation روی آن اجرا نمی‌شود):
--   export PGPASSWORD=postgres
--   psql -h localhost -p 5433 -U postgres -d postgres -c "DROP DATABASE IF EXISTS ds_platform"
--   psql -h localhost -p 5433 -U postgres -d postgres -c "CREATE DATABASE ds_platform ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'"
--   psql -h localhost -p 5433 -U postgres -d ds_platform -v ON_ERROR_STOP=1 -q -f docs/design/sql/70_platform.sql
--   psql -h localhost -p 5433 -U postgres -d ds_platform -v ON_ERROR_STOP=1 -f docs/design/sql/tests/70_platform_test.sql
--
-- ساختار (یک نشست psql با superuser؛ نقش با SET ROLE عوض می‌شود):
--   بخش ۱ (fixture، نقش postgres): اسکیمای کمکی plt_t (شناسه‌ها، توابع کمکی SECURITY INVOKER)، جغرافیا، کارکنان،
--          انتساب نقش راه‌اندازی، نشست با MFA تازه، سطح و نماینده، سلول‌ها، مستأجر خانه، کاتالوگ کلید قواعد.
--   بخش ۲ (SET ROLE hk_platform_app؛ نه مالک، NOBYPASSRLS): T01..T25، T29 (دستیار، C-AS-07)، T30 (پیامک)، T31 (پلن دورهٔ بعد) و T33 (پوشش جهش: پیام دقیق هر نگهبان). هر DO block کنشگر را با
--          set_config('app.staff_id'/'app.staff_session_id', ..., true) تنظیم می‌کند (plt_t.as_staff).
--   بخش ۳ (SET ROLE hk_platform_ingest): بخش‌های uplink در T09، T18، T19، T22، T24 و T26.
--   بخش ۴ (SET ROLE hk_partner_app): T26 جداسازی نماینده‌ها با RLS (app.reseller_id) — همتای «جداسازی بین‌مستأجری».
--   بخش ۵ (SET ROLE hk_platform_readonly): T27 ستون‌های راز.
--   بخش ۶ (postgres): T28 lint امنیتی، تغییرناپذیری حتی برای مالک، تشخیص دستکاری زنجیرهٔ ممیزی، بی‌فاصلگی شماره‌ها.
--          T32: حذف ممنوع حتی برای مالک، و شاخه‌های دفاع در عمق (فقط با دور زدن آگاهانه؛ همه در تراکنش rollback‌شده).
-- آزمون جهش (سند §۹-۱): هر PERFORM platform.fail با NULL جایگزین شد (دور پیش: ۳۷۰ از ۳۷۰ کشته)؛ در دور بازبینی ۳۰ جهش
-- شرطی روی اصلاح‌ها (شرط ← true/false، حذف قفل یا تریگر) اجرا شد و هر ۳۰ کشته شدند. سه آزمون هم‌روندی با دو نشست واقعی
-- (dblink در اسکیمای plt_t): T02c آخرین owner، T05b idempotency در جریان، T16b تسویهٔ هم‌زمان.
-- هر ادعای منفی الگوی دقیق پیام خطا (کد HK_PLT_* یا نام قید) را بررسی می‌کند (plt_t.fails).
-- خروجی موفق با «ALL 70_platform TESTS PASSED» پایان می‌یابد؛ هر شکست «TEST FAILED [...]» می‌دهد و psql با کد ≠ ۰ خارج می‌شود.
-- =====================================================================
\set ON_ERROR_STOP 1
\set QUIET 1
\pset tuples_only on
\pset format unaligned
SET client_min_messages = warning;
-- بردار مشترک اثرانگشت دستیار hkllm2 (RV-AST-16؛ همان فایل 80_assistant_test و پایتون). مسیر نسبت به ریشهٔ مخزن است.
\if :{?fp_vectors_file}
\else
  \set fp_vectors_file docs/design/sql/tests/assistant_fingerprint_v2.json
\endif
\set fp_vectors `cat :fp_vectors_file`

-- =====================================================================
-- بخش ۱: fixture (postgres)
-- =====================================================================
RESET ROLE;
DROP SCHEMA IF EXISTS plt_t CASCADE;
CREATE SCHEMA plt_t;
GRANT USAGE ON SCHEMA plt_t TO hk_platform_app, hk_platform_ingest, hk_partner_app, hk_platform_readonly;

-- dblink فقط برای آزمون‌های هم‌روندی با دو نشست واقعی (در اسکیمای آزمون؛ با DROP SCHEMA حذف می‌شود)
CREATE EXTENSION IF NOT EXISTS dblink SCHEMA plt_t;
CREATE TABLE plt_t.ids (name text PRIMARY KEY, id uuid NOT NULL UNIQUE);
CREATE TABLE plt_t.fp_vec (doc jsonb NOT NULL);
INSERT INTO plt_t.fp_vec (doc) VALUES ((:'fp_vectors')::jsonb);
GRANT SELECT ON plt_t.fp_vec TO hk_platform_app;
CREATE TABLE plt_t.sess (staff_id uuid PRIMARY KEY, session_id uuid NOT NULL);
GRANT SELECT ON plt_t.ids, plt_t.sess TO hk_platform_app, hk_platform_ingest, hk_partner_app, hk_platform_readonly;

INSERT INTO plt_t.ids (name, id)
SELECT n, ('70000000-0000-7000-8000-' || lpad(h, 12, '0'))::uuid FROM (VALUES
  ('O','a001'),('A','a002'),('F','a003'),('S','a004'),('T','a005'),('P','a006'),('R','a007'),('M','a008'),('I','a009'),
  ('F2','a00a'),('SL','a00b'),('T2','a00c'),
  ('R1','c001'),('R2','c002'),('RU1','c101'),('RU2','c102'),
  ('TA','0001'),('TB','0002'),('TC','0003'),('TH','0004'),('TD','0005'),('TE','0006'),('TF','0007'),
  ('PV1','d001'),('PV2','d002'),('PV3','d003'),('PV4','d004'),('PV5','d005'),
  ('BA_A','e001'),('BA_B','e002'),('BA_C','e003'),('BA_R1','e004'),
  ('SUB_A','f001'),('SUB_B','f002'),
  ('INV1','1001'),('INV2','1002'),('INV4','1004'),('INV5','1005'),('INV6','1006'),('INV7','1007'),('INV8','1008'),('INV9','1009'),
  ('INV0','1010'),('INVR','1011'),('CN1','1101'),
  ('L1','2001'),('L2','2002'),('L4','2004'),('L6','2006'),('L7','2007'),('L8','2008'),('L9','2009'),('L0','2010'),('LR','2011'),('CL1','2101'),
  ('GW1','3901'),('GW2','3902'),
  ('PAY1','3001'),('PAY2','3002'),('PAY3','3003'),('PAY4','3004'),('PAY5','3005'),
  ('INST1','5001'),('INST2','5002'),
  ('LIC1','4001'),('LIC2','4002'),('LIC3','4003'),('LIC4','4004'),('LIC5','4005'),('LICT','4006'),
  ('RP1','6001'),('RP2','6002'),
  ('G1','7001'),('G2','7002'),('G3','7003'),('G4','7004'),
  ('IMP1','7101'),('IMP2','7102'),('IMP3','7103'),
  ('TK1','7201'),('TK2','7202'),('AN1','7301'),('AN2','7302'),
  ('SO1','7401'),('C1','7501'),('DR1','7601'),('DR2','7602'),
  ('UB1','8001'),('UB2','8002'),('UB3','8003'),('UB4','8004'),('UB5','8005'),('PO1','8101'),('PO2','8102'),('RF1','8201'),('RF2','8202'),
  ('U1','9001'),('ACT1','9101'),('ACT2','9102'),
  ('TG','0008'),('CMD1','8301'),('UB6','8006'),('UB7','8007'),('UB8','8008'),('G9','7009'),('G10','7010'),('G11','7011')
) v(n, h);

CREATE FUNCTION plt_t.u(p text) RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT id FROM plt_t.ids WHERE name = p $$;

CREATE FUNCTION plt_t.as_staff(p uuid) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('app.staff_id', coalesce(p::text, ''), true);
  PERFORM set_config('app.staff_session_id', coalesce((SELECT session_id::text FROM plt_t.sess WHERE staff_id = p), ''), true);
END $$;

CREATE FUNCTION plt_t.fails(p_label text, p_sql text, p_pattern text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  v_msg text; v_state text;
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_msg = MESSAGE_TEXT, v_state = RETURNED_SQLSTATE;
    IF v_msg NOT LIKE p_pattern THEN
      RAISE EXCEPTION 'TEST FAILED [%]: expected error like "%" but got "%" (SQLSTATE %)', p_label, p_pattern, v_msg, v_state;
    END IF;
    RETURN;
  END;
  RAISE EXCEPTION 'TEST FAILED [%]: statement succeeded but must fail', p_label;
END $$;

CREATE FUNCTION plt_t.ok(p_label text, p_cond boolean) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF p_cond IS NOT TRUE THEN
    RAISE EXCEPTION 'TEST FAILED [%]', p_label;
  END IF;
END $$;

-- درخواست تأیید چهارچشمی و تصمیم آن (کنشگر جاری را برمی‌گرداند). p_op: سطر عملیاتی که اجرا خواهد شد (jsonb)؛
-- payload = platform.approval_binding(کنش، p_op) همان‌طور که سرویس می‌سازد (RV-PLT-04)
CREATE FUNCTION plt_t.approve(p_action text, p_subject_type text, p_subject uuid, p_requester uuid, p_approver uuid,
                              p_op jsonb DEFAULT '{}'::jsonb) RETURNS uuid
LANGUAGE plpgsql AS $$
DECLARE
  v uuid;
  v_prev text := current_setting('app.staff_id', true);
BEGIN
  PERFORM plt_t.as_staff(p_requester);
  INSERT INTO platform.approval_request (action, subject_type, subject_id, payload, requested_by, reason)
  VALUES (p_action, p_subject_type, p_subject, platform.approval_binding(p_action, p_op), p_requester, 'test approval reason') RETURNING id INTO v;
  PERFORM plt_t.as_staff(p_approver);
  UPDATE platform.approval_request SET status = 'approved', decided_by = p_approver WHERE id = v;
  PERFORM plt_t.as_staff(NULLIF(v_prev, '')::uuid);
  RETURN v;
END $$;

-- ارجاع نرخ مالیات بر ارزش افزوده به مقدار منتشرشدهٔ موتور قواعد (RV-PLT-11)
CREATE FUNCTION plt_t.vat_ref() RETURNS text LANGUAGE sql STABLE AS $$ SELECT 'ir.tax@1405.0#tax.vat.standard_rate' $$;
-- سال جلالی امروزِ تهران (سری شماره‌ها؛ RV-PLT-14) — آزمون به سال اجرا وابسته نیست
CREATE FUNCTION plt_t.yy() RETURNS text LANGUAGE sql STABLE AS $$ SELECT platform.jalali_year(platform.tehran_today())::text $$;
CREATE FUNCTION plt_t.jy() RETURNS text LANGUAGE sql STABLE AS $$ SELECT 'jy:' || plt_t.yy() $$;
CREATE FUNCTION plt_t.sig() RETURNS bytea LANGUAGE sql IMMUTABLE AS $$ SELECT decode(repeat('ab', 64), 'hex') $$;
CREATE FUNCTION plt_t.h(p text) RETURNS bytea LANGUAGE sql IMMUTABLE AS $$ SELECT sha256(convert_to(p, 'UTF8')) $$;
CREATE FUNCTION plt_t.fp(p text) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
  SELECT jsonb_build_object('dmi_uuid', encode(sha256(convert_to(p || 'd', 'UTF8')), 'hex'),
                            'machine_id', encode(sha256(convert_to(p || 'm', 'UTF8')), 'hex'),
                            'pg_sysid', encode(sha256(convert_to(p || 'p', 'UTF8')), 'hex'),
                            'rootfs_uuid', encode(sha256(convert_to(p || 'r', 'UTF8')), 'hex'),
                            'primary_mac', encode(sha256(convert_to(p || 'n', 'UTF8')), 'hex'))
$$;

BEGIN;
INSERT INTO platform.geo_province (code, name_fa) VALUES ('THR', 'تهران'), ('ESF', 'اصفهان');
INSERT INTO platform.geo_city (province_code, code, name_fa) VALUES ('THR', '01', 'تهران'), ('THR', '02', 'شمیرانات'), ('ESF', '01', 'اصفهان');

INSERT INTO platform.staff (id, oidc_subject, email, display_name, status, mfa_methods, mfa_enrolled_at)
SELECT plt_t.u(n), 'kc-' || lower(n), lower(n) || '@hk.test', 'کارمند ' || n, 'active', '{webauthn}', now()
  FROM unnest(ARRAY['O','A','F','S','T','P','R','M','F2','SL','T2']) n;
INSERT INTO platform.staff (id, email, display_name, status) VALUES (plt_t.u('I'), 'i@hk.test', 'دعوت‌شده', 'invited');

INSERT INTO platform.staff_role_assignment (staff_id, role_code) VALUES
  (plt_t.u('O'), 'owner'), (plt_t.u('A'), 'admin'), (plt_t.u('F'), 'finance'), (plt_t.u('S'), 'support'),
  (plt_t.u('T'), 'compliance_tax'), (plt_t.u('P'), 'compliance_payroll'), (plt_t.u('R'), 'read_only'),
  (plt_t.u('M'), 'release_manager'), (plt_t.u('F2'), 'finance'), (plt_t.u('SL'), 'sales'), (plt_t.u('T2'), 'compliance_tax');

INSERT INTO platform.staff_session (id, staff_id, token_hash, amr, mfa_at, expires_at)
SELECT ('70000000-0000-7000-8000-00000000b' || substr(i.id::text, 34, 3))::uuid, i.id, plt_t.h(i.name), '{hwk}', now(), now() + interval '8 hours'
  FROM plt_t.ids i WHERE i.name IN ('O','A','F','S','T','P','R','M','F2','SL','T2');
INSERT INTO plt_t.sess (staff_id, session_id)
SELECT s.staff_id, s.id FROM platform.staff_session s;

INSERT INTO platform.reseller_tier (code, name_fa, rank) VALUES ('gold', 'طلایی', 1), ('silver', 'نقره‌ای', 2);
INSERT INTO platform.reseller (id, code, legal_name, person_type, national_id, kinds, tier_code, status, contract_ref,
                               contract_valid_from, referral_code, sheba, is_taxpayer) VALUES
  (plt_t.u('R1'), 'R-ONE', 'نمایندگی یک', 'legal', '10101010101', '{sales,support,migration,onprem_install}', 'gold', 'active',
   'CT-1', '2026-01-01', 'rone', 'IR000000000000000000000001', true),
  (plt_t.u('R2'), 'R-TWO', 'نمایندگی دو', 'natural', '0012345678', '{sales}', 'silver', 'active',
   'CT-2', '2026-01-01', 'rtwo', 'IR000000000000000000000002', false);
INSERT INTO platform.reseller_user (id, reseller_id, oidc_subject, display_name, mobile, role, status, mfa_enrolled_at) VALUES
  (plt_t.u('RU1'), plt_t.u('R1'), 'kc-ru1', 'کاربر یک', '09120000001', 'reseller_admin', 'active', now()),
  (plt_t.u('RU2'), plt_t.u('R2'), 'kc-ru2', 'کاربر دو', '09120000002', 'reseller_admin', 'active', now());

INSERT INTO platform.cell (id, kind, provider, region, status, dsn_ref, control_pubkey, control_kid, app_version) VALUES
  ('cell-01', 'pooled', 'prov-a', 'thr', 'active', 'openbao://kv/cells/cell-01/dsn', decode(repeat('11', 32), 'hex'), 'cell-01-k1', '2026.11.0'),
  ('cell-02', 'pooled', 'prov-b', 'tbz', 'active', 'openbao://kv/cells/cell-02/dsn', decode(repeat('12', 32), 'hex'), 'cell-02-k1', '2026.11.0'),
  ('cell-ded', 'dedicated', 'prov-a', 'thr', 'provisioning', 'openbao://kv/cells/cell-ded/dsn', NULL, NULL, NULL);

INSERT INTO platform.tenant (id, slug, display_name, deployment, is_internal, is_house)
VALUES (plt_t.u('TH'), 'hesabketab-co', 'شرکت حساب‌کتاب', 'saas_shared', true, true);

INSERT INTO platform.rules_param_catalog (key, value_type, unit, package_code, qualifier_kind, enum_values, introduced_in) VALUES
  ('tax.vat.standard_rate', 'percent', 'percent', 'ir.tax', 'none', NULL, '2026.11.0'),
  ('tax.threshold.article6', 'money', 'IRR', 'ir.tax', 'none', NULL, '2026.11.0'),
  ('tax.vat.rounding', 'enum', NULL, 'ir.tax', 'none', ARRAY['trunc','round'], '2026.11.0'),
  ('payroll.wage.min_daily', 'money', 'IRR', 'ir.payroll', 'none', NULL, '2026.11.0');
-- بستهٔ قواعد منتشرشدهٔ نرخ ارزش افزوده برای صدور صورتحساب (RV-PLT-11). در تولید این بسته از جریان تألیف و انتشار T21
-- می‌آید؛ این‌جا همان داده مانند بار اولیهٔ migration با session_replication_role=replica (بدون نگهبان‌ها) بار می‌شود.
SET LOCAL session_replication_role = replica;
INSERT INTO platform.rules_package (id, code, version, seq, covers_from, min_engine_version, changelog_fa, status, authored_by,
                                    payload_sha256, hksb_sha256, signer_kid, published_at, published_by)
VALUES ('70000000-0000-7000-8000-000000006000', 'ir.tax', '1405.0', 1, '2025-03-21', '2026.11.0', 'نرخ ارزش افزوده (بار اولیه)', 'published',
        plt_t.u('T'), plt_t.h('rp0'), plt_t.h('rh0'), 'rules-2026a', now(), plt_t.u('A'));
INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES
  ('70000000-0000-7000-8000-000000006000', 'tax.vat.standard_rate', '2025-03-21', '"10"', 'قانون مالیات بر ارزش افزوده', 'medium'),
  ('70000000-0000-7000-8000-000000006000', 'tax.threshold.article6', '2025-03-21', '{"amount": "10000000000", "unit": "IRR"}', 'ماده ۶', 'low');
SET LOCAL session_replication_role = origin;
COMMIT;

-- =====================================================================
-- بخش ۲: ادعاها با hk_platform_app
-- =====================================================================
SET ROLE hk_platform_app;

-- T01 کارکنان، ۲FA اجباری، نشست
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('O'));
  PERFORM plt_t.fails('T01 active staff without MFA',
    $q$INSERT INTO platform.staff (email, display_name, status, oidc_subject) VALUES ('x@hk.test', 'بدون MFA', 'active', 'kc-x')$q$,
    '%staff_active_requires_mfa%');
  PERFORM plt_t.fails('T01 non-invited staff needs OIDC subject',
    $q$INSERT INTO platform.staff (email, display_name, status) VALUES ('y@hk.test', 'بدون شناسه', 'suspended')$q$,
    '%staff_non_invited_has_subject%');
  PERFORM plt_t.fails('T01 session for invited staff',
    format($q$INSERT INTO platform.staff_session (staff_id, token_hash, amr, mfa_at, expires_at)
              VALUES (%L, plt_t.h('i1'), '{hwk}', now(), now() + interval '1 hour')$q$, plt_t.u('I')),
    'HK_PLT_STAFF_NOT_ACTIVE%');
  PERFORM plt_t.fails('T01 session longer than 12h',
    format($q$INSERT INTO platform.staff_session (staff_id, token_hash, amr, mfa_at, expires_at)
              VALUES (%L, plt_t.h('a13'), '{hwk}', now(), now() + interval '13 hours')$q$, plt_t.u('A')),
    '%staff_session_lifetime%');
  PERFORM plt_t.fails('T01 session without MFA method',
    format($q$INSERT INTO platform.staff_session (staff_id, token_hash, amr, mfa_at, expires_at)
              VALUES (%L, plt_t.h('apwd'), '{pwd}', now(), now() + interval '1 hour')$q$, plt_t.u('A')),
    '%staff_session_mfa%');
  PERFORM plt_t.fails('T01 session cannot be extended',
    format($q$UPDATE platform.staff_session SET expires_at = expires_at + interval '1 hour' WHERE staff_id = %L$q$, plt_t.u('A')),
    'HK_PLT_SESSION_EXTEND%');
  -- نشست MFA کهنه برای F2 (در T03 به کار می‌رود)
  INSERT INTO platform.staff_session (id, staff_id, token_hash, amr, mfa_at, expires_at, created_at)
  VALUES ('70000000-0000-7000-8000-00000000bfaa', plt_t.u('F2'), plt_t.h('f2-stale'), '{otp}', now() - interval '1 hour', now() + interval '6 hours', now());
  PERFORM plt_t.ok('T01 staff_has_permission owner grants all', platform.staff_has_permission(plt_t.u('O'), 'platform.tenant.purge.approve'));
  PERFORM plt_t.ok('T01 support lacks purge approval', NOT platform.staff_has_permission(plt_t.u('S'), 'platform.tenant.purge.approve'));
END $$;

-- T02 نقش‌ها: بدون خوداعطا، نقش ممتاز با تأیید دونفره، راه‌اندازی فقط با مالک پایگاه داده، آخرین owner
DO $$
DECLARE
  v_appr uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T02 self grant',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'support', %L)$q$, plt_t.u('A'), plt_t.u('A')),
    '%role_assignment_no_self_grant%');
  PERFORM plt_t.fails('T02 bootstrap by app role',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code) VALUES (%L, 'support')$q$, plt_t.u('F')),
    'HK_PLT_BOOTSTRAP_ONLY%');
  PERFORM plt_t.fails('T02 granted_by must be actor',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'support', %L)$q$, plt_t.u('F'), plt_t.u('O')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T02 privileged role without approval',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'admin', %L)$q$, plt_t.u('S'), plt_t.u('A')),
    'HK_PLT_APPROVAL_REQUIRED%');
  -- admin لازم دارد owner تأیید کند (admin مجوز platform.staff.role.approve ندارد)
  PERFORM plt_t.fails('T02 admin cannot approve privileged grant',
    format($q$SELECT plt_t.approve('staff.grant_privileged_role', 'staff', %L, %L, %L)$q$, plt_t.u('S'), plt_t.u('F'), plt_t.u('A')),
    'HK_PLT_APPROVER_NOT_ELIGIBLE%');
  v_appr := plt_t.approve('staff.grant_privileged_role', 'staff', plt_t.u('S'), plt_t.u('A'), plt_t.u('O'), '{"role_code": "admin"}');
  INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, approval_id) VALUES (plt_t.u('S'), 'admin', plt_t.u('A'), v_appr);
  PERFORM plt_t.ok('T02 approval consumed', (SELECT status = 'consumed' FROM platform.approval_request WHERE id = v_appr));
  PERFORM plt_t.fails('T02 approval reuse',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, approval_id) VALUES (%L, 'admin', %L, %L)$q$,
           plt_t.u('F'), plt_t.u('A'), v_appr),
    'HK_PLT_APPROVAL_%');
  PERFORM plt_t.fails('T02 approval for another subject',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, approval_id) VALUES (%L, 'owner', %L, %L)$q$,
           plt_t.u('F'), plt_t.u('A'), plt_t.approve('staff.grant_privileged_role', 'staff', plt_t.u('M'), plt_t.u('A'), plt_t.u('O'))),
    'HK_PLT_APPROVAL_MISMATCH%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T02 grantor without staff.manage',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'read_only', %L)$q$,
           plt_t.u('M'), plt_t.u('F')),
    'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('O'));
  PERFORM plt_t.fails('T02 last owner cannot be revoked',
    format($q$UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = %L, revoke_reason = 'leaving company'
              WHERE staff_id = %L AND role_code = 'owner'$q$, plt_t.u('O'), plt_t.u('O')),
    'HK_PLT_LAST_OWNER%');
  -- لغو عادی: نقش admin کارمند S
  UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = plt_t.u('O'), revoke_reason = 'temporary only'
   WHERE staff_id = plt_t.u('S') AND role_code = 'admin';
  PERFORM plt_t.fails('T02 revoked assignment is final',
    format($q$UPDATE platform.staff_role_assignment SET revoked_at = NULL, revoked_by = NULL, revoke_reason = NULL
              WHERE staff_id = %L AND role_code = 'admin'$q$, plt_t.u('S')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T02 assignment identity immutable',
    format($q$UPDATE platform.staff_role_assignment SET role_code = 'owner' WHERE staff_id = %L AND role_code = 'support'$q$, plt_t.u('S')),
    'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T02 delete assignment', $q$DELETE FROM platform.staff_role_assignment$q$, '%permission denied%');
END $$;

-- T02b (RV-PLT-18) هر نقش دارای مجوز critical ممتاز است: admin بی‌تأیید دوم نمی‌تواند نقش finance/release_manager/
-- reseller_manager را (مثلاً به حساب دوم خودش) بدهد. (RV-PLT-08) غیرفعال‌کردن آخرین مالک فعال ممنوع است.
DO $$
DECLARE
  v uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.ok('T02b approver roles are privileged',
    platform.role_is_privileged('finance') AND platform.role_is_privileged('release_manager') AND platform.role_is_privileged('reseller_manager')
    AND platform.role_is_privileged('owner') AND NOT platform.role_is_privileged('support') AND NOT platform.role_is_privileged('read_only'));
  PERFORM plt_t.fails('T02b granting finance needs four-eyes',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'finance', %L)$q$, plt_t.u('R'), plt_t.u('A')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T02b granting release_manager needs four-eyes',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'release_manager', %L)$q$, plt_t.u('R'), plt_t.u('A')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T02b granting reseller_manager needs four-eyes',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by) VALUES (%L, 'reseller_manager', %L)$q$, plt_t.u('R'), plt_t.u('A')),
    'HK_PLT_APPROVAL_REQUIRED%');
  v := plt_t.approve('staff.grant_privileged_role', 'staff', plt_t.u('R'), plt_t.u('A'), plt_t.u('O'), '{"role_code": "finance"}');
  INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, approval_id) VALUES (plt_t.u('R'), 'finance', plt_t.u('A'), v);
  UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = plt_t.u('A'), revoke_reason = 'test grant only'
   WHERE staff_id = plt_t.u('R') AND role_code = 'finance' AND revoked_at IS NULL;
  PERFORM plt_t.fails('T02b last active owner cannot be disabled',
    format($q$UPDATE platform.staff SET status = 'disabled' WHERE id = %L$q$, plt_t.u('O')), 'HK_PLT_LAST_OWNER: the last active owner cannot be disabled%');
  PERFORM plt_t.fails('T02b last active owner cannot be suspended',
    format($q$UPDATE platform.staff SET status = 'suspended' WHERE id = %L$q$, plt_t.u('O')), 'HK_PLT_LAST_OWNER: the last active owner cannot be disabled%');
END $$;

-- T02c (RV-PLT-08) دو لغو هم‌زمان دو مالک آخر: دومی پشت قفل مجموعهٔ مالکان منتظر می‌ماند و پس از commit اولی رد می‌شود.
-- دو نشست واقعی با dblink؛ مالک دوم O2 با راه‌اندازی (نقش مالک پایگاه داده) ساخته می‌شود.
RESET ROLE;
INSERT INTO plt_t.ids (name, id) VALUES ('O2', '70000000-0000-7000-8000-00000000a0aa');
INSERT INTO platform.staff (id, oidc_subject, email, display_name, status, mfa_methods, mfa_enrolled_at)
VALUES (plt_t.u('O2'), 'kc-o2', 'o2@hk.test', 'مالک دوم', 'active', '{webauthn}', now());
INSERT INTO platform.staff_role_assignment (staff_id, role_code) VALUES (plt_t.u('O2'), 'owner');
SELECT plt_t.dblink_connect('own1', format('dbname=%s port=%s user=postgres', current_database(), current_setting('port'))) \gset
SELECT plt_t.dblink_connect('own2', format('dbname=%s port=%s user=postgres', current_database(), current_setting('port'))) \gset
SELECT plt_t.dblink_exec('own1', 'BEGIN') \gset
SELECT plt_t.dblink_exec('own1', 'SET LOCAL ROLE hk_platform_app') \gset
SELECT plt_t.dblink_exec('own1', format('SET LOCAL app.staff_id = %L', plt_t.u('O'))) \gset
SELECT plt_t.dblink_exec('own1', format($q$UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = %L, revoke_reason = 'concurrent revoke one'
                                          WHERE staff_id = %L AND role_code = 'owner' AND revoked_at IS NULL$q$, plt_t.u('O'), plt_t.u('O2'))) \gset
SELECT plt_t.dblink_exec('own2', 'BEGIN') \gset
SELECT plt_t.dblink_exec('own2', 'SET LOCAL ROLE hk_platform_app') \gset
SELECT plt_t.dblink_exec('own2', format('SET LOCAL app.staff_id = %L', plt_t.u('O2'))) \gset
SELECT plt_t.dblink_send_query('own2', format($q$UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = %L, revoke_reason = 'concurrent revoke two'
                                                WHERE staff_id = %L AND role_code = 'owner' AND revoked_at IS NULL$q$, plt_t.u('O2'), plt_t.u('O'))) \gset
SELECT pg_sleep(0.5) \gset
SELECT plt_t.ok('T02c second owner revocation waits for the first', plt_t.dblink_is_busy('own2') = 1) \gset
SELECT plt_t.dblink_exec('own1', 'COMMIT') \gset
SELECT count(*) AS own2_rows FROM plt_t.dblink_get_result('own2', false) AS t(x text) \gset
SELECT plt_t.ok('T02c concurrent revocation of the last owner is rejected after the first commits',
                plt_t.dblink_error_message('own2') LIKE '%HK_PLT_LAST_OWNER%') \gset
SELECT count(*) AS own2_drain FROM plt_t.dblink_get_result('own2', false) AS t(x text) \gset
SELECT plt_t.dblink_exec('own2', 'ROLLBACK') \gset
SELECT plt_t.dblink_disconnect('own1') \gset
SELECT plt_t.dblink_disconnect('own2') \gset
SELECT plt_t.ok('T02c exactly one live owner remains',
  (SELECT count(*) = 1 FROM platform.staff_role_assignment a JOIN platform.staff s ON s.id = a.staff_id
    WHERE a.role_code = 'owner' AND a.revoked_at IS NULL AND s.status = 'active' AND a.staff_id = plt_t.u('O'))) \gset
SET ROLE hk_platform_app;

-- T03 تأیید چهارچشمی
DO $$
DECLARE
  v uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T03 requester must be actor',
    format($q$INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
              VALUES ('refund.execute', 'refund', gen_random_uuid(), %L, 'some long reason')$q$, plt_t.u('A')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T03 reason too short',
    format($q$INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
              VALUES ('refund.execute', 'refund', gen_random_uuid(), %L, 'short')$q$, plt_t.u('F')),
    '%approval_request_reason_check%');
  PERFORM plt_t.fails('T03 subject type must match action',
    format($q$INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
              VALUES ('refund.execute', 'tenant', gen_random_uuid(), %L, 'some long reason')$q$, plt_t.u('F')),
    'HK_PLT_APPROVAL_MISMATCH%');
  INSERT INTO platform.approval_request (action, subject_type, subject_id, payload, requested_by, reason)
  VALUES ('refund.execute', 'refund', plt_t.u('RF1'), '{"amount": "1000"}', plt_t.u('F'), 'refund to customer card') RETURNING id INTO v;
  PERFORM plt_t.ok('T03 payload hash computed', (SELECT payload_sha256 = sha256(convert_to(payload::text, 'UTF8'))
                                                   AND expires_at = created_at + interval '24 hours' FROM platform.approval_request WHERE id = v));
  PERFORM plt_t.fails('T03 self approval',
    format($q$UPDATE platform.approval_request SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('F'), v),
    'HK_PLT_FOUR_EYES%');
  PERFORM plt_t.fails('T03 payload immutable',
    format($q$UPDATE platform.approval_request SET payload = '{"amount": "9999"}' WHERE id = %L$q$, v),
    'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T03 decider without approver permission',
    format($q$UPDATE platform.approval_request SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('S'), v),
    'HK_PLT_APPROVER_NOT_ELIGIBLE%');
  PERFORM plt_t.fails('T03 decided_by must be actor',
    format($q$UPDATE platform.approval_request SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('F2'), v),
    'HK_PLT_ACTOR_MISMATCH%');
  -- F2 با نشست MFA کهنه
  PERFORM set_config('app.staff_id', plt_t.u('F2')::text, true);
  PERFORM set_config('app.staff_session_id', '70000000-0000-7000-8000-00000000bfaa', true);
  PERFORM plt_t.fails('T03 stale MFA',
    format($q$UPDATE platform.approval_request SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('F2'), v),
    'HK_PLT_MFA_STALE%');
  PERFORM plt_t.as_staff(plt_t.u('F2'));
  PERFORM plt_t.fails('T03 reject needs a note',
    format($q$UPDATE platform.approval_request SET status = 'rejected', decided_by = %L WHERE id = %L$q$, plt_t.u('F2'), v),
    '%approval_reject_note%');
  UPDATE platform.approval_request SET status = 'approved', decided_by = plt_t.u('F2') WHERE id = v;
  PERFORM plt_t.ok('T03 decided_at set', (SELECT decided_at IS NOT NULL FROM platform.approval_request WHERE id = v));
  PERFORM plt_t.fails('T03 direct consume',
    format($q$UPDATE platform.approval_request SET status = 'consumed', consumed_at = now(), consumed_ref = 'x' WHERE id = %L$q$, v),
    'HK_PLT_APPROVAL_CONSUME_DIRECT%');
  PERFORM plt_t.fails('T03 approved -> pending', format($q$UPDATE platform.approval_request SET status = 'pending' WHERE id = %L$q$, v),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T03 not yet expired', format($q$UPDATE platform.approval_request SET status = 'expired' WHERE id = %L$q$, v),
    'HK_PLT_APPROVAL_STATE%');
  PERFORM plt_t.fails('T03 delete approval', format($q$DELETE FROM platform.approval_request WHERE id = %L$q$, v), '%permission denied%');
  PERFORM plt_t.fails('T03 direct consume_approval call',
    format($q$SELECT platform.consume_approval(%L, 'refund.execute', 'refund', %L, 'direct')$q$, v, plt_t.u('RF1')),
    'HK_PLT_APPROVAL_CONSUME_DIRECT%');
  -- لغو توسط درخواست‌دهنده
  PERFORM plt_t.as_staff(plt_t.u('F'));
  INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
  VALUES ('refund.execute', 'refund', plt_t.u('RF2'), plt_t.u('F'), 'second refund request') RETURNING id INTO v;
  PERFORM plt_t.as_staff(plt_t.u('F2'));
  PERFORM plt_t.fails('T03 only requester cancels', format($q$UPDATE platform.approval_request SET status = 'cancelled' WHERE id = %L$q$, v),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  UPDATE platform.approval_request SET status = 'cancelled' WHERE id = v;
END $$;

-- T03b (RV-PLT-04) تأیید به عملیات اجراشده پیوند دارد، نه فقط به موضوع: payload تأییدشده باید با سطر اجراشده بخواند
DO $$
DECLARE
  v uuid;
  v_w uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  v := plt_t.approve('staff.grant_privileged_role', 'staff', plt_t.u('R'), plt_t.u('A'), plt_t.u('O'), '{"role_code": "admin"}');
  PERFORM plt_t.fails('T03b approval for admin cannot grant owner',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, approval_id) VALUES (%L, 'owner', %L, %L)$q$,
           plt_t.u('R'), plt_t.u('A'), v),
    'HK_PLT_APPROVAL_MISMATCH: approved role_code differs from the executed operation%');
  PERFORM plt_t.ok('T03b mismatched approval stays approved (not consumed)', (SELECT status = 'approved' FROM platform.approval_request WHERE id = v));
  SELECT platform.wallet_for('tenant', plt_t.u('TH')) INTO v_w;
  PERFORM plt_t.as_staff(plt_t.u('F'));
  v := plt_t.approve('wallet.manual_adjustment', 'wallet', v_w, plt_t.u('F'), plt_t.u('F2'), '{"amount": 10000}');
  PERFORM plt_t.fails('T03b wallet adjustment of another amount',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', 999999999999, 0, 't03b-adj-0001', %L)$q$,
           v_w, v),
    'HK_PLT_APPROVAL_MISMATCH: approved amount differs from the executed operation%');
  PERFORM plt_t.ok('T03b approval payload is the binding of the operation',
    platform.approval_binding('wallet.manual_adjustment', '{"amount": 10000, "memo": "x"}') = '{"amount": "10000"}'::jsonb
    AND platform.approval_binding('staff.grant_privileged_role', '{"role_code": "admin", "staff_id": "z"}') = '{"role_code": "admin"}'::jsonb
    AND platform.approval_binding('invoice.void', '{"id": "z"}') = '{}'::jsonb);
END $$;

-- T04 ممیزی پلتفرم: فقط‌افزودنی، زنجیرهٔ hash، کنشگر = کنشگر جاری
DO $$
DECLARE
  v_head bigint;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  SELECT coalesce(max(seq), 0) INTO v_head FROM platform.audit_log;
  INSERT INTO platform.audit_log (actor_kind, actor_id, action, subject_type, subject_id, details)
  VALUES ('staff', plt_t.u('A'), 'platform.tenant.viewed', 'tenant', 'x', '{"k": 1}'),
         ('staff', plt_t.u('A'), 'platform.tenant.updated', 'tenant', 'x', '{"k": 2, "note": "سلام"}'),
         ('system', NULL, 'platform.job.finished', 'job', 'j', '{}');
  PERFORM plt_t.ok('T04 seq contiguous', (SELECT array_agg(seq ORDER BY seq) = ARRAY[v_head + 1, v_head + 2, v_head + 3]
                                            FROM platform.audit_log WHERE seq > v_head));
  PERFORM plt_t.ok('T04 chain links', (SELECT bool_and(a.prev_hash = b.row_hash) FROM platform.audit_log a
                                         JOIN platform.audit_log b ON b.seq = a.seq - 1 WHERE a.seq > v_head + 1));
  PERFORM plt_t.ok('T04 verify clean', NOT EXISTS (SELECT 1 FROM platform.audit_verify()));
  PERFORM plt_t.fails('T04 actor must be acting staff',
    format($q$INSERT INTO platform.audit_log (actor_kind, actor_id, action) VALUES ('staff', %L, 'platform.x.y')$q$, plt_t.u('O')),
    'HK_PLT_AUDIT_ACTOR%');
  PERFORM plt_t.fails('T04 details must be a JSON object',
    $q$INSERT INTO platform.audit_log (actor_kind, action, details) VALUES ('system', 'platform.x.y', '[1]')$q$,
    '%audit_log_details_check%');
  PERFORM plt_t.fails('T04 non-system actor needs id',
    $q$INSERT INTO platform.audit_log (actor_kind, action) VALUES ('cell', 'platform.x.y')$q$, '%audit_log_check%');
  PERFORM plt_t.fails('T04 app cannot update audit', $q$UPDATE platform.audit_log SET reason = 'x'$q$, '%permission denied%');
  PERFORM plt_t.fails('T04 app cannot move the chain head', $q$UPDATE platform.audit_chain_head SET last_seq = last_seq + 1$q$, '%permission denied%');
  PERFORM plt_t.fails('T04 app cannot truncate audit', $q$TRUNCATE platform.audit_log$q$, '%permission denied%');
  INSERT INTO platform.audit_checkpoint (verified_to_seq, head_hash, result, problems)
  SELECT last_seq, last_hash, 'ok', '[]' FROM platform.audit_chain_head;
  PERFORM plt_t.fails('T04 checkpoint result consistency',
    $q$INSERT INTO platform.audit_checkpoint (verified_to_seq, head_hash, result, problems) VALUES (1, decode(repeat('00',32),'hex'), 'ok', '["gap"]')$q$,
    '%audit_checkpoint_check%');
END $$;

-- T05 idempotency
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  BEGIN
    SET CONSTRAINTS ALL IMMEDIATE;
    INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at)
    VALUES ('staff', plt_t.u('F'), 'key-without-response-01', 'POST', '/platform/v1/refunds', plt_t.h('r'), now() + interval '1 day');
    RAISE EXCEPTION 'TEST FAILED [T05 key without response committed]';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM NOT LIKE 'HK_PLT_IDEMPOTENCY_INCOMPLETE%' THEN RAISE; END IF;
  END;
  SET CONSTRAINTS ALL DEFERRED;
  INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status, response_body)
  VALUES ('staff', plt_t.u('F'), 'key-with-response-0001', 'POST', '/platform/v1/refunds', plt_t.h('r'), now() + interval '1 day', 201, '{"id": 1}');
  PERFORM plt_t.fails('T05 completed record immutable',
    $q$UPDATE platform.idempotency_key SET response_status = 500 WHERE key = 'key-with-response-0001'$q$,
    'HK_PLT_IDEMPOTENCY_COMPLETED%');
  PERFORM plt_t.fails('T05 expiry at most 7 days',
    format($q$INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status)
              VALUES ('staff', %L, 'key-long-expiry-00001', 'POST', '/x', plt_t.h('r'), now() + interval '8 days', 200)$q$, plt_t.u('F')),
    '%idempotency_key_check%');
  PERFORM plt_t.fails('T05 key format',
    format($q$INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status)
              VALUES ('staff', %L, 'short', 'POST', '/x', plt_t.h('r'), now() + interval '1 day', 200)$q$, plt_t.u('F')),
    '%idempotency_key_key_check%');
END $$;

-- T05b idempotency هم‌زمان (R-IDEM؛ RV-PLT-20): درخواست دوم با همان کلید منتظر نمی‌ماند و «در جریان» می‌گیرد؛
-- پس از commit اولی پاسخ بازپخش می‌شود و همان کلید با بدنهٔ دیگر key_reused است. دو نشست واقعی با dblink.
RESET ROLE;
SELECT plt_t.dblink_connect('idem2', format('dbname=%s port=%s user=postgres', current_database(), current_setting('port'))) \gset
SELECT plt_t.dblink_exec('idem2', 'BEGIN') \gset
SELECT plt_t.dblink_exec('idem2', 'SET LOCAL ROLE hk_platform_app') \gset
SELECT o AS idem_first FROM plt_t.dblink('idem2', format($q$SELECT outcome FROM platform.idempotency_begin('staff', %L, 'key-concurrent-00001', 'POST', '/platform/v1/refunds', plt_t.h('body-1'))$q$, plt_t.u('F'))) AS t(o text) \gset
SET ROLE hk_platform_app;
SELECT plt_t.ok('T05b first request claims the key', :'idem_first' = 'new') \gset
DO $$
DECLARE r record;
BEGIN
  SELECT * INTO r FROM platform.idempotency_begin('staff', plt_t.u('F'), 'key-concurrent-00001', 'POST', '/platform/v1/refunds', plt_t.h('body-1'));
  PERFORM plt_t.ok('T05b concurrent duplicate gets in_progress at once (409 + Retry-After)', r.outcome = 'in_progress');
  SELECT * INTO r FROM platform.idempotency_begin('staff', plt_t.u('F'), 'bad key', 'POST', '/platform/v1/refunds', plt_t.h('body-1'));
  PERFORM plt_t.ok('T05b malformed key is key_invalid (400)', r.outcome = 'key_invalid');
END $$;
RESET ROLE;
SELECT plt_t.dblink_exec('idem2', format($q$INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status, response_body)
  VALUES ('staff', %L, 'key-concurrent-00001', 'POST', '/platform/v1/refunds', plt_t.h('body-1'), now() + interval '1 day', 201, '{"id": 7}')$q$, plt_t.u('F'))) \gset
SELECT plt_t.dblink_exec('idem2', 'COMMIT') \gset
SELECT plt_t.dblink_disconnect('idem2') \gset
SET ROLE hk_platform_app;
DO $$
DECLARE r record;
BEGIN
  SELECT * INTO r FROM platform.idempotency_begin('staff', plt_t.u('F'), 'key-concurrent-00001', 'POST', '/platform/v1/refunds', plt_t.h('body-1'));
  PERFORM plt_t.ok('T05b after commit the stored response is replayed', r.outcome = 'replay' AND r.response_status = 201 AND r.response_body = '{"id": 7}');
  SELECT * INTO r FROM platform.idempotency_begin('staff', plt_t.u('F'), 'key-concurrent-00001', 'POST', '/platform/v1/refunds', plt_t.h('body-2'));
  PERFORM plt_t.ok('T05b same key with another body is key_reused (422)', r.outcome = 'key_reused');
  SELECT * INTO r FROM platform.idempotency_begin('staff', plt_t.u('F'), 'key-concurrent-00002', 'POST', '/platform/v1/refunds', plt_t.h('body-1'));
  PERFORM plt_t.ok('T05b unknown key is new', r.outcome = 'new');
END $$;

-- T06 سلول، مستأجر، جای‌گذاری، چرخهٔ عمر
DO $$
DECLARE
  v_jobs int;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T06 raw DSN in cell',
    $q$INSERT INTO platform.cell (id, kind, provider, region, dsn_ref) VALUES ('cell-bad', 'pooled', 'p', 'r', 'postgres://u:p@h/db')$q$,
    '%cell_dsn_ref_check%');
  PERFORM plt_t.fails('T06 active cell needs control key',
    $q$INSERT INTO platform.cell (id, kind, provider, region, status, dsn_ref) VALUES ('cell-nokey', 'pooled', 'p', 'r', 'active', 'openbao://kv/x')$q$,
    '%cell_active_has_key%');
  INSERT INTO platform.tenant (id, slug, display_name, deployment, reseller_id, reseller_attributed_at, attribution_source, province_code, city_code)
  VALUES (plt_t.u('TA'), 'cafe-a', 'کافه الف', 'saas_shared', plt_t.u('R1'), now(), 'referral_code', 'THR', '01'),
         (plt_t.u('TB'), 'shoes-b', 'کفش ب', 'saas_shared', plt_t.u('R2'), now(), 'reseller_portal', 'ESF', '01'),
         (plt_t.u('TC'), 'elec-c', 'برق ج', 'onprem', plt_t.u('R1'), now(), 'staff', 'THR', '02'),
         (plt_t.u('TD'), 'gone-d', 'خروجی د', 'saas_shared', NULL, NULL, NULL, NULL, NULL),
         (plt_t.u('TE'), 'big-e', 'شرکت بزرگ ه', 'saas_shared', NULL, NULL, NULL, NULL, NULL),
         (plt_t.u('TF'), 'elec-f', 'برق و', 'onprem', plt_t.u('R2'), now(), 'reseller_portal', NULL, NULL);
  PERFORM plt_t.ok('T06 creation event + runtime', (SELECT count(*) = 6 FROM platform.tenant_lifecycle_event e JOIN platform.tenant_runtime r USING (tenant_id)
                                                     WHERE e.seq = 1 AND e.to_status = 'provisioning' AND e.from_status IS NULL
                                                       AND tenant_id IN (SELECT id FROM plt_t.ids WHERE name IN ('TA','TB','TC','TD','TE','TF'))));
  -- RV-X2-11: سند hkstate/1 هرگز provisioning ندارد؛ رویداد ساخت بازسازی حالت مطلوب صف نمی‌کند (نخستین سند پس از ack فرمان)
  PERFORM plt_t.ok('T06 creation enqueues no desired-state build (hkstate never carries provisioning)',
    NOT EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND dedupe_key LIKE 'lifecycle:%:1'));
  -- RV-ARCH-21: برچسب‌های میزبان پلتفرم و پیشوندهای رزرو slug مستأجر نمی‌شوند
  PERFORM plt_t.fails('T06 reserved slug billing', $q$INSERT INTO platform.tenant (slug, display_name, deployment) VALUES ('billing', 'x', 'saas_shared')$q$,
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 reserved slug activate', $q$INSERT INTO platform.tenant (slug, display_name, deployment) VALUES ('activate', 'x', 'saas_shared')$q$,
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 reserved slug partner', $q$INSERT INTO platform.tenant (slug, display_name, deployment) VALUES ('partner', 'x', 'saas_shared')$q$,
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 reserved slug prefix hk-', $q$INSERT INTO platform.tenant (slug, display_name, deployment) VALUES ('hk-internal', 'x', 'saas_shared')$q$,
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 reserved slug punycode prefix', $q$INSERT INTO platform.tenant (slug, display_name, deployment) VALUES ('xn--mgba3a4f16a', 'x', 'saas_shared')$q$,
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 rename to a reserved slug', format($q$UPDATE platform.tenant SET slug = 'api' WHERE id = %L$q$, plt_t.u('TA')),
    '%tenant_slug_not_reserved%');
  PERFORM plt_t.fails('T06 tenant created active', $q$INSERT INTO platform.tenant (slug, display_name, deployment, status) VALUES ('x-active', 'x', 'saas_shared', 'active')$q$,
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06 app cannot create the house tenant', $q$INSERT INTO platform.tenant (slug, display_name, deployment, is_internal, is_house) VALUES ('x-house', 'x', 'saas_shared', true, true)$q$,
    'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T06 reseller attribution complete', format($q$INSERT INTO platform.tenant (slug, display_name, deployment, reseller_id) VALUES ('x-attr', 'x', 'saas_shared', %L)$q$, plt_t.u('R1')),
    '%tenant_check%');
  PERFORM plt_t.fails('T06 status only via lifecycle event', format($q$UPDATE platform.tenant SET status = 'active' WHERE id = %L$q$, plt_t.u('TA')),
    'HK_PLT_STATUS_VIA_EVENT%');
  PERFORM plt_t.fails('T06 deployment only via placement', format($q$UPDATE platform.tenant SET deployment = 'onprem' WHERE id = %L$q$, plt_t.u('TA')),
    'HK_PLT_DEPLOYMENT_VIA_PLACEMENT%');
  PERFORM plt_t.fails('T06 tenants are never deleted', format($q$DELETE FROM platform.tenant WHERE id = %L$q$, plt_t.u('TA')), '%permission denied%');

  -- جای‌گذاری
  INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES
    (plt_t.u('TA'), 'cafe-a', 'cell-01', 'pooled'), (plt_t.u('TB'), 'shoes-b', 'cell-01', 'pooled'),
    (plt_t.u('TC'), 'elec-c', NULL, 'onprem'), (plt_t.u('TD'), 'gone-d', 'cell-01', 'pooled'),
    (plt_t.u('TF'), 'elec-f', NULL, 'onprem');
  PERFORM plt_t.fails('T06 placement starts pending', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode, state) VALUES (%L, 'big-e', 'cell-01', 'pooled', 'active')$q$, plt_t.u('TE')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06 SaaS placement needs a cell', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 'big-e', NULL, 'pooled')$q$, plt_t.u('TE')),
    '%placement_onprem_no_cell%');
  PERFORM plt_t.fails('T06 onprem placement cannot use a cell', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 'big-e', 'cell-01', 'onprem')$q$, plt_t.u('TE')),
    'HK_PLT_PLACEMENT_CELL_KIND%');
  PERFORM plt_t.fails('T06 slug must match tenant', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 'other-slug', 'cell-01', 'pooled')$q$, plt_t.u('TE')),
    '%tenant_placement_tenant_id_slug_fkey%');
  PERFORM plt_t.fails('T06 dedicated mode on pooled cell', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 'big-e', 'cell-01', 'dedicated')$q$, plt_t.u('TE')),
    'HK_PLT_PLACEMENT_CELL_KIND%');
  PERFORM plt_t.fails('T06 dedicated cell of another tenant', format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 'big-e', 'cell-ded', 'dedicated')$q$, plt_t.u('TE')),
    'HK_PLT_PLACEMENT_CELL_KIND%');
  UPDATE platform.cell SET dedicated_tenant_id = plt_t.u('TE') WHERE id = 'cell-ded';
  INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (plt_t.u('TE'), 'big-e', 'cell-ded', 'dedicated');
  PERFORM plt_t.ok('T06 deployment mirrors placement mode',
    (SELECT deployment = 'saas_dedicated' FROM platform.tenant WHERE id = plt_t.u('TE')));
  UPDATE platform.tenant_placement SET state = 'active' WHERE tenant_id IN (plt_t.u('TA'), plt_t.u('TB'), plt_t.u('TC'), plt_t.u('TD'), plt_t.u('TE'), plt_t.u('TF'));
  PERFORM plt_t.fails('T06 cell change without move', format($q$UPDATE platform.tenant_placement SET cell_id = 'cell-02' WHERE tenant_id = %L$q$, plt_t.u('TA')),
    'HK_PLT_PLACEMENT_MOVE%');
  PERFORM plt_t.fails('T06 moving needs a target', format($q$UPDATE platform.tenant_placement SET state = 'moving' WHERE tenant_id = %L$q$, plt_t.u('TA')),
    '%placement_moving_target%');
  PERFORM plt_t.fails('T06 move target must accept tenant', format($q$UPDATE platform.tenant_placement SET state = 'moving', move_target_mode = 'pooled', move_target_cell_id = 'cell-ded' WHERE tenant_id = %L$q$, plt_t.u('TA')),
    'HK_PLT_PLACEMENT_CELL_KIND%');
  UPDATE platform.tenant_placement SET state = 'moving', move_target_mode = 'pooled', move_target_cell_id = 'cell-02' WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.fails('T06 complete move to undeclared cell', format($q$UPDATE platform.tenant_placement SET state = 'active', cell_id = 'cell-ded', mode = 'dedicated' WHERE tenant_id = %L$q$, plt_t.u('TA')),
    'HK_PLT_PLACEMENT_MOVE%');
  SELECT count(*) INTO v_jobs FROM platform.job WHERE kind = 'control.routing_snapshot.build';
  UPDATE platform.tenant_placement SET state = 'active', cell_id = 'cell-02' WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.ok('T06 move completed', (SELECT cell_id = 'cell-02' AND move_target_cell_id IS NULL AND move_target_mode IS NULL
                                           FROM platform.tenant_placement WHERE tenant_id = plt_t.u('TA')));
  PERFORM plt_t.ok('T06 placement change enqueues routing snapshot', (SELECT count(*) > v_jobs FROM platform.job WHERE kind = 'control.routing_snapshot.build'));
  PERFORM plt_t.fails('T06 placement never deleted', format($q$DELETE FROM platform.tenant_placement WHERE tenant_id = %L$q$, plt_t.u('TA')), '%permission denied%');
END $$;

-- T06b چرخهٔ عمر: کاتالوگ گذار، کنشگر، دلیل، خروج، توقیف قانونی، پاک‌سازی با تأیید دونفره
DO $$
DECLARE
  v_appr uuid;
  v_hold uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code)
  SELECT id, 0, 'trial', 'system', 'provisioned' FROM plt_t.ids WHERE name IN ('TA','TB','TD');
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason)
  SELECT id, 0, 'active', 'staff', plt_t.u('A'), 'onprem_sold', 'on-prem license sold by reseller' FROM plt_t.ids WHERE name IN ('TC','TE','TF');
  PERFORM plt_t.ok('T06b status applied by event', (SELECT status = 'trial' FROM platform.tenant WHERE id = plt_t.u('TA'))
                                                    AND (SELECT status = 'active' FROM platform.tenant WHERE id = plt_t.u('TC')));
  PERFORM plt_t.ok('T06b event seq and from_status', (SELECT seq = 2 AND from_status = 'provisioning' FROM platform.tenant_lifecycle_event
                                                       WHERE tenant_id = plt_t.u('TA') AND to_status = 'trial'));
  PERFORM plt_t.ok('T06b lifecycle enqueues desired-state build', EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build'
                                                                          AND dedupe_key = 'lifecycle:' || plt_t.u('TA') || ':2'));
  PERFORM plt_t.fails('T06b transition not in catalog',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'purged', 'system', 'x_reason')$q$, plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06b actor not allowed for transition',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'suspended', 'tenant', 'abuse')$q$, plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06b staff event needs a reason',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason) VALUES (%L, 0, 'suspended', 'staff', %L, 'abuse', 'short')$q$, plt_t.u('TA'), plt_t.u('A')),
    '%lifecycle_staff_reason%');
  PERFORM plt_t.fails('T06b staff event actor must be acting staff',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason) VALUES (%L, 0, 'suspended', 'staff', %L, 'abuse', 'abusive usage of sms')$q$, plt_t.u('TA'), plt_t.u('O')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T06b approval on a transition without approval',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code, approval_id) VALUES (%L, 0, 'cancelled', 'tenant', 'customer_request', %L)$q$,
           plt_t.u('TA'), plt_t.approve('tenant.purge', 'tenant', plt_t.u('TA'), plt_t.u('A'), plt_t.u('O'))),
    'HK_PLT_APPROVAL_MISMATCH%');
  PERFORM plt_t.fails('T06b creation event only by trigger',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'provisioning', 'system', 'created')$q$, plt_t.u('TH')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06b events are append-only', $q$UPDATE platform.tenant_lifecycle_event SET reason = 'x'$q$, '%permission denied%');

  -- TD: خروج، بایگانی و پاک‌سازی
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (plt_t.u('TD'), 0, 'cancelled', 'tenant', 'customer_request');
  PERFORM plt_t.fails('T06b archive needs offboarding record',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'archived', 'system', 'window_over')$q$, plt_t.u('TD')),
    'HK_PLT_OFFBOARDING_REQUIRED%');
  INSERT INTO platform.tenant_offboarding (tenant_id, requested_via, export_window_ends, retention_until)
  VALUES (plt_t.u('TD'), 'tenant_owner', now() + interval '90 days', current_date + 3650);
  PERFORM plt_t.fails('T06b archive while export window open',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'archived', 'system', 'window_over')$q$, plt_t.u('TD')),
    'HK_PLT_EXPORT_WINDOW_OPEN%');
  PERFORM plt_t.fails('T06b delivered export needs its hash',
    format($q$UPDATE platform.tenant_offboarding SET export_delivered_at = now() WHERE tenant_id = %L$q$, plt_t.u('TD')),
    '%tenant_offboarding_check%');
  UPDATE platform.tenant_offboarding SET export_delivered_at = now(), export_sha256 = plt_t.h('hkx-td') WHERE tenant_id = plt_t.u('TD');
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (plt_t.u('TD'), 0, 'archived', 'system', 'export_delivered');
  PERFORM plt_t.fails('T06b purge without approval',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason) VALUES (%L, 0, 'purging', 'staff', %L, 'retention_done', 'customer asked in writing')$q$, plt_t.u('TD'), plt_t.u('A')),
    'HK_PLT_APPROVAL_REQUIRED%');
  INSERT INTO platform.tenant_legal_hold (tenant_id, case_ref, reason, placed_by)
  VALUES (plt_t.u('TD'), 'CASE-77', 'court order for tax audit', plt_t.u('A')) RETURNING id INTO v_hold;
  v_appr := plt_t.approve('tenant.purge', 'tenant', plt_t.u('TD'), plt_t.u('A'), plt_t.u('O'));
  PERFORM plt_t.fails('T06b purge under legal hold',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason, approval_id) VALUES (%L, 0, 'purging', 'staff', %L, 'retention_done', 'customer asked in writing', %L)$q$, plt_t.u('TD'), plt_t.u('A'), v_appr),
    'HK_PLT_LEGAL_HOLD%');
  PERFORM plt_t.ok('T06b failed purge did not consume approval', (SELECT status = 'approved' FROM platform.approval_request WHERE id = v_appr));
  PERFORM plt_t.fails('T06b legal hold content immutable', format($q$UPDATE platform.tenant_legal_hold SET case_ref = 'X' WHERE id = %L$q$, v_hold), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T06b legal hold release needs approval',
    format($q$UPDATE platform.tenant_legal_hold SET released_at = now(), released_by = %L WHERE id = %L$q$, plt_t.u('A'), v_hold),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T06b legal hold release approval must be approved',
    format($q$UPDATE platform.tenant_legal_hold SET released_at = now(), released_by = %L, release_approval_id = %L WHERE id = %L$q$, plt_t.u('A'), v_appr, v_hold),
    'HK_PLT_APPROVAL_MISMATCH%');
  UPDATE platform.tenant_legal_hold SET released_at = now(), released_by = plt_t.u('A'),
         release_approval_id = plt_t.approve('tenant.legal_hold_release', 'legal_hold', v_hold, plt_t.u('A'), plt_t.u('O'))
   WHERE id = v_hold;
  PERFORM plt_t.fails('T06b released hold is final', format($q$UPDATE platform.tenant_legal_hold SET released_at = now() + interval '1 day' WHERE id = %L$q$, v_hold),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T06b hold never deleted', format($q$DELETE FROM platform.tenant_legal_hold WHERE id = %L$q$, v_hold), '%permission denied%');
  -- خروجی تحویل شده ولی نامهٔ کتبی و بایگانی تأییدشده نیست
  PERFORM plt_t.fails('T06b purge precondition',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason, approval_id) VALUES (%L, 0, 'purging', 'staff', %L, 'retention_done', 'customer asked in writing', %L)$q$, plt_t.u('TD'), plt_t.u('A'), v_appr),
    'HK_PLT_PURGE_PRECONDITION%');
  UPDATE platform.tenant_offboarding SET written_request_ref = 'LETTER-1405-12' WHERE tenant_id = plt_t.u('TD');
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, actor_staff_id, reason_code, reason, approval_id)
  VALUES (plt_t.u('TD'), 0, 'purging', 'staff', plt_t.u('A'), 'retention_done', 'customer asked in writing', v_appr);
  PERFORM plt_t.ok('T06b purge consumed approval', (SELECT status = 'consumed' FROM platform.approval_request WHERE id = v_appr)
                                                   AND (SELECT status = 'purging' FROM platform.tenant WHERE id = plt_t.u('TD')));
END $$;

-- T07 کانال کنترل: حالت مطلوب، runtime، نمای مسیریابی، حالت سلول، نگاشت وضعیت صفحهٔ داده
DO $$
DECLARE
  v_doc jsonb;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  v_doc := jsonb_build_object('format', 'hkstate/1', 'version', 1, 'tenant_id', plt_t.u('TA'), 'status', 'active',
                              'entitlements', '[]'::jsonb);
  INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
  VALUES (plt_t.u('TA'), 1, v_doc, plt_t.h(v_doc::text), plt_t.sig(), 'control-2026a', 'lifecycle');
  PERFORM plt_t.ok('T07 runtime follows desired state', (SELECT desired_version = 1 FROM platform.tenant_runtime WHERE tenant_id = plt_t.u('TA')));
  PERFORM plt_t.fails('T07 version gap',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, 3, jsonb_build_object('format','hkstate/1','version',3,'tenant_id',%L,'status','active','entitlements','[]'::jsonb), plt_t.h('x'), plt_t.sig(), 'k', 'manual')$q$,
           plt_t.u('TA'), plt_t.u('TA')),
    'HK_PLT_VERSION_SEQUENCE%');
  PERFORM plt_t.fails('T07 document must name the tenant',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, 2, jsonb_build_object('format','hkstate/1','version',2,'tenant_id',%L,'status','active','entitlements','[]'::jsonb), plt_t.h('x'), plt_t.sig(), 'k', 'manual')$q$,
           plt_t.u('TA'), plt_t.u('TB')),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T07 desired status must be a data-plane status',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, 2, jsonb_build_object('format','hkstate/1','version',2,'tenant_id',%L,'status','trial','entitlements','[]'::jsonb), plt_t.h('x'), plt_t.sig(), 'k', 'manual')$q$,
           plt_t.u('TA'), plt_t.u('TA')),
    'HK_PLT_DOCUMENT_MISMATCH%');
  PERFORM plt_t.fails('T07 signature length',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, 2, jsonb_build_object('format','hkstate/1','version',2,'tenant_id',%L,'status','active','entitlements','[]'::jsonb), plt_t.h('x'), '\x00', 'k', 'manual')$q$,
           plt_t.u('TA'), plt_t.u('TA')),
    '%desired_state_signature_check%');
  PERFORM plt_t.fails('T07 desired state append-only', $q$UPDATE platform.desired_state SET kid = 'x'$q$, '%permission denied%');
  PERFORM plt_t.fails('T07 desired_version is derived', format($q$UPDATE platform.tenant_runtime SET desired_version = 5 WHERE tenant_id = %L$q$, plt_t.u('TA')),
    'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T07 applied <= desired', format($q$UPDATE platform.tenant_runtime SET applied_version = 2 WHERE tenant_id = %L$q$, plt_t.u('TA')),
    '%runtime_applied_le_desired%');
  UPDATE platform.tenant_runtime SET applied_version = 1, applied_at = now() WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.fails('T07 stale ack', format($q$UPDATE platform.tenant_runtime SET applied_version = 0 WHERE tenant_id = %L$q$, plt_t.u('TA')),
    'HK_PLT_STALE_ACK%');
  -- نگاشت وضعیت به core.tenant.status
  PERFORM plt_t.ok('T07 data-plane status mapping',
       platform.data_plane_status('trial', 'active') = 'active' AND platform.data_plane_status('past_due', 'active') = 'active'
   AND platform.data_plane_status('cancelled', 'active') = 'read_only' AND platform.data_plane_status('read_only', 'active') = 'read_only'
   AND platform.data_plane_status('suspended', 'active') = 'suspended' AND platform.data_plane_status('archived', 'active') = 'archived'
   AND platform.data_plane_status('active', 'moving') = 'exporting' AND platform.data_plane_status('provisioning', 'pending') = 'provisioning'
   AND platform.data_plane_status('purging', 'active') = 'archived' AND platform.data_plane_status('purged', 'retired') = 'archived');
  -- RV-PLT-17: نگاشت کامل است و خروجی همیشه یکی از وضعیت‌های core.tenant.status (= CHECK ستون tenant_runtime.data_plane_status)
  PERFORM plt_t.ok('T07 data-plane status mapping is total and within core.tenant.status',
    NOT EXISTS (SELECT 1 FROM unnest(ARRAY['provisioning','trial','active','past_due','read_only','suspended','cancelled','archived','purging','purged']) st
                CROSS JOIN unnest(ARRAY['pending','active','moving','frozen','retired']) ps
                WHERE platform.data_plane_status(st, ps) IS NULL
                   OR platform.data_plane_status(st, ps) NOT IN ('provisioning','active','read_only','suspended','exporting','archived')));
  PERFORM plt_t.fails('T07 purge is not a desired data-plane status (RV-PLT-17)',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, 2, jsonb_build_object('format','hkstate/1','version',2,'tenant_id',%L,'status','purge','entitlements','[]'::jsonb), plt_t.h('x'), plt_t.sig(), 'k', 'manual')$q$,
           plt_t.u('TA'), plt_t.u('TA')),
    'HK_PLT_DOCUMENT_MISMATCH%');
  -- نمای مسیریابی
  INSERT INTO platform.routing_snapshot (version, entries, document, sha256, signature, kid)
  VALUES (1, 1, jsonb_build_object('format','hkroute/1','version',1,'entries', jsonb_build_object('cafe-a', jsonb_build_object('cell','cell-02'))),
          plt_t.h('r1'), plt_t.sig(), 'control-2026a');
  PERFORM plt_t.fails('T07 routing version gap',
    $q$INSERT INTO platform.routing_snapshot (version, entries, document, sha256, signature, kid)
       VALUES (3, 0, jsonb_build_object('format','hkroute/1','version',3,'entries','{}'::jsonb), plt_t.h('r3'), plt_t.sig(), 'k')$q$,
    'HK_PLT_VERSION_SEQUENCE%');
  PERFORM plt_t.fails('T07 routing entry count',
    $q$INSERT INTO platform.routing_snapshot (version, entries, document, sha256, signature, kid)
       VALUES (2, 5, jsonb_build_object('format','hkroute/1','version',2,'entries','{}'::jsonb), plt_t.h('r2'), plt_t.sig(), 'k')$q$,
    'HK_PLT_DOCUMENT_MISMATCH%');
  -- حالت سلول
  INSERT INTO platform.cell_state (cell_id, version, document, document_sha256, signature, kid)
  VALUES ('cell-01', 1, jsonb_build_object('format','hkcellstate/1','version',1,'cell_id','cell-01','rules_packages','[]'::jsonb), plt_t.h('c1'), plt_t.sig(), 'control-2026a');
  PERFORM plt_t.fails('T07 cell state version gap',
    $q$INSERT INTO platform.cell_state (cell_id, version, document, document_sha256, signature, kid)
       VALUES ('cell-01', 5, jsonb_build_object('format','hkcellstate/1','version',5,'cell_id','cell-01'), plt_t.h('c5'), plt_t.sig(), 'k')$q$,
    'HK_PLT_VERSION_SEQUENCE%');
  PERFORM plt_t.fails('T07 cell state names its cell',
    $q$INSERT INTO platform.cell_state (cell_id, version, document, document_sha256, signature, kid)
       VALUES ('cell-01', 2, jsonb_build_object('format','hkcellstate/1','version',2,'cell_id','cell-02'), plt_t.h('c2'), plt_t.sig(), 'k')$q$,
    '%cell_state_check%');
END $$;

-- T08 فرمان سلول
DO $$
DECLARE
  v uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T08 command must target tenant cell',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TA')),
    'HK_PLT_COMMAND_WRONG_CELL%');
  PERFORM plt_t.fails('T08 provision only for provisioning tenant',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-02', %L, 'tenant.provision', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T08 purge only for purging tenant',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-02', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TA')),
    'HK_PLT_PURGE_PRECONDITION%');
  PERFORM plt_t.fails('T08 tenant command needs tenant',
    $q$INSERT INTO platform.cell_command (cell_id, kind, signature, kid, expires_at) VALUES ('cell-01', 'tenant.export', plt_t.sig(), 'k', now() + interval '1 day')$q$,
    '%cell_command_check%');
  INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at, created_by)
  VALUES ('cell-01', plt_t.u('TD'), 'tenant.purge', '{"crypto_shred": true}', plt_t.sig(), 'control-2026a', now() + interval '1 day', plt_t.u('A'))
  RETURNING id INTO v;
  PERFORM plt_t.fails('T08 one open command per tenant/kind',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TD')),
    '%cell_command_one_open%');
  PERFORM plt_t.fails('T08 signed payload immutable', format($q$UPDATE platform.cell_command SET payload = '{}' WHERE id = %L$q$, v), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T08 queued -> succeeded', format($q$UPDATE platform.cell_command SET status = 'succeeded' WHERE id = %L$q$, v), 'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.cell_command SET status = 'delivered' WHERE id = v;
  UPDATE platform.cell_command SET status = 'succeeded', result = '{"rows_deleted": 1234}' WHERE id = v;
  PERFORM plt_t.ok('T08 command timestamps', (SELECT delivered_at IS NOT NULL AND finished_at IS NOT NULL FROM platform.cell_command WHERE id = v));
  PERFORM plt_t.fails('T08 finished command final', format($q$UPDATE platform.cell_command SET status = 'delivered' WHERE id = %L$q$, v), 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T08 failed needs error',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at, status) VALUES ('cell-02', %L, 'tenant.export', plt_t.sig(), 'k', now() + interval '1 day', 'failed')$q$, plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION%');
  -- پایان پاک‌سازی: purging → purged و انجماد رکورد
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (plt_t.u('TD'), 0, 'purged', 'system', 'purge_confirmed');
  UPDATE platform.tenant_placement SET state = 'retired' WHERE tenant_id = plt_t.u('TD');
  PERFORM plt_t.fails('T08 purged tenant frozen', format($q$UPDATE platform.tenant SET display_name = 'x' WHERE id = %L$q$, plt_t.u('TD')), 'HK_PLT_TENANT_PURGED%');
  -- RV-PLT-17: purged سند حالت مطلوب ندارد (نه در صف و نه در جدول)
  PERFORM plt_t.ok('T08 purged lifecycle event enqueues no desired-state build',
    NOT EXISTS (SELECT 1 FROM platform.job j WHERE j.kind = 'control.desired_state.build' AND j.payload->>'tenant_id' = plt_t.u('TD')::text
                  AND (j.payload->>'event_seq')::int = (SELECT max(seq) FROM platform.tenant_lifecycle_event WHERE tenant_id = plt_t.u('TD'))));
  PERFORM plt_t.ok('T08 purging lifecycle event did enqueue a build with the per-tenant concurrency key',
    EXISTS (SELECT 1 FROM platform.job j WHERE j.kind = 'control.desired_state.build' AND j.payload->>'tenant_id' = plt_t.u('TD')::text
              AND j.concurrency_key = 'ds:' || plt_t.u('TD')::text));
  PERFORM plt_t.fails('T08 no desired state for a purged tenant',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
              VALUES (%L, (SELECT desired_version + 1 FROM platform.tenant_runtime WHERE tenant_id = %L),
                      jsonb_build_object('format','hkstate/1','version',(SELECT desired_version + 1 FROM platform.tenant_runtime WHERE tenant_id = %L),
                                         'tenant_id',%L,'status','archived','entitlements','[]'::jsonb), plt_t.h('x'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TD'), plt_t.u('TD'), plt_t.u('TD'), plt_t.u('TD')),
    'HK_PLT_TENANT_PURGED%');
END $$;

-- T09 انتشار، rollout، نسخهٔ کلاینت
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('M'));
  PERFORM plt_t.fails('T09 min_from after version',
    $q$INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256)
       VALUES ('2026.12.0', 'stable', '2026-12-01', '2027.1.0', '{"data_plane":"a","control_plane":"b"}', plt_t.h('m'))$q$,
    '%release_min_from_le_version%');
  PERFORM plt_t.fails('T09 published release must be signed',
    $q$INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256, status)
       VALUES ('2026.12.0', 'stable', '2026-12-01', '2026.9.0', '{"data_plane":"a","control_plane":"b"}', plt_t.h('m'), 'published')$q$,
    '%release_check%');
  PERFORM plt_t.fails('T09 lts needs lts_until',
    $q$INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256)
       VALUES ('2026.12.1', 'lts', '2026-12-01', '2026.9.0', '{"data_plane":"a","control_plane":"b"}', plt_t.h('m'))$q$,
    '%release_check%');
  INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256)
  VALUES ('2026.12.0', 'stable', current_date, '2026.9.0', '{"data_plane":"a1","control_plane":"b1"}', plt_t.h('m12'));
  INSERT INTO platform.cell_rollout (release_version, cell_id, ring) VALUES ('2026.12.0', 'cell-01', 0), ('2026.12.0', 'cell-02', 2);
  PERFORM plt_t.fails('T09 rollout of unpublished release',
    $q$UPDATE platform.cell_rollout SET state = 'expanding' WHERE cell_id = 'cell-01'$q$, 'HK_PLT_RELEASE_NOT_PUBLISHED%');
  UPDATE platform.release SET status = 'published', released_at = now(), signature = plt_t.sig(), kid = 'release-2026a' WHERE version = '2026.12.0';
  UPDATE platform.cell_rollout SET state = 'expanding' WHERE release_version = '2026.12.0';
  UPDATE platform.cell_rollout SET state = 'expanded' WHERE cell_id = 'cell-01';
  PERFORM plt_t.fails('T09 roll before every cell expanded',
    $q$UPDATE platform.cell_rollout SET state = 'rolling' WHERE cell_id = 'cell-01'$q$, 'HK_PLT_ROLLOUT_ORDER%');
  UPDATE platform.cell_rollout SET state = 'expanded' WHERE cell_id = 'cell-02';
  PERFORM plt_t.fails('T09 higher ring before lower ring done',
    $q$UPDATE platform.cell_rollout SET state = 'rolling' WHERE cell_id = 'cell-02'$q$, 'HK_PLT_ROLLOUT_ORDER%');
  PERFORM plt_t.fails('T09 skip states', $q$UPDATE platform.cell_rollout SET state = 'done' WHERE cell_id = 'cell-01'$q$, 'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.cell_rollout SET state = 'rolling' WHERE cell_id = 'cell-01';
  UPDATE platform.cell_rollout SET state = 'paused' WHERE cell_id = 'cell-01';
  PERFORM plt_t.ok('T09 pause remembers state', (SELECT paused_from = 'rolling' FROM platform.cell_rollout WHERE cell_id = 'cell-01'));
  PERFORM plt_t.fails('T09 resume to other state', $q$UPDATE platform.cell_rollout SET state = 'rolled' WHERE cell_id = 'cell-01'$q$, 'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.cell_rollout SET state = 'rolling' WHERE cell_id = 'cell-01';
  UPDATE platform.cell_rollout SET state = 'rolled' WHERE cell_id = 'cell-01';
  UPDATE platform.cell_rollout SET state = 'verifying' WHERE cell_id = 'cell-01';
  UPDATE platform.cell_rollout SET state = 'done' WHERE cell_id = 'cell-01';
  UPDATE platform.cell_rollout SET state = 'rolling' WHERE cell_id = 'cell-02';
  UPDATE platform.cell_rollout SET state = 'rolled' WHERE cell_id = 'cell-02';
  UPDATE platform.cell_rollout SET state = 'verifying' WHERE cell_id = 'cell-02';
  PERFORM plt_t.fails('T09 ring 2 needs manual approval',
    $q$UPDATE platform.cell_rollout SET state = 'done' WHERE cell_id = 'cell-02'$q$, 'HK_PLT_ROLLOUT_MANUAL_APPROVAL%');
  PERFORM plt_t.fails('T09 manual approver must be acting release approver',
    format($q$UPDATE platform.cell_rollout SET state = 'done', manual_approved_by = %L WHERE cell_id = 'cell-02'$q$, plt_t.u('O')),
    'HK_PLT_ROLLOUT_MANUAL_APPROVAL%');
  UPDATE platform.cell_rollout SET state = 'done', manual_approved_by = plt_t.u('M') WHERE cell_id = 'cell-02';
  PERFORM plt_t.fails('T09 done is final', $q$UPDATE platform.cell_rollout SET state = 'paused' WHERE cell_id = 'cell-02'$q$, 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T09 client min_supported after version',
    $q$INSERT INTO platform.client_release (app, platform, channel, version, min_supported_version, artifact_ref, sha256, size_bytes, signature, kid)
       VALUES ('pos', 'android', 'stable', '2026.12.0', '2027.1.0', 'files/x.apk', plt_t.h('a'), 100, plt_t.sig(), 'release-2026a')$q$,
    '%client_release_check%');
  INSERT INTO platform.client_release (app, platform, flavor, channel, version, min_supported_version, artifact_ref, sha256, size_bytes, signature, kid, status, released_at, rollout_percent)
  VALUES ('pos', 'android', 'direct', 'stable', '2026.12.0', '2026.10.0', 'files/pos.apk', plt_t.h('apk'), 41234567, plt_t.sig(), 'release-2026a', 'published', now(), 25);
  PERFORM plt_t.fails('T09 rollout percent range',
    $q$UPDATE platform.client_release SET rollout_percent = 150$q$, '%client_release_rollout_percent_check%');
END $$;

-- T10 کاتالوگ: پلن، افزونه، لایسنس، خدمت؛ پیش‌نویس → بازبینی → انتشار با تأیید «تغییر قیمت»
DO $$
DECLARE
  v_price uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  INSERT INTO platform.product (code, kind, name_fa, deployment, sstid) VALUES
    ('pro', 'plan', 'پلن حرفه‌ای', 'saas', '2710000138624'),
    ('extra_pos', 'addon', 'صندوق اضافه', 'saas', '2710000138624'),
    ('onprem_pro', 'license', 'لایسنس نصبی حرفه‌ای', 'onprem', '2710000138624'),
    ('assisted_migration', 'service', 'انتقال همراه کارشناس', 'any', '2710000138624'),
    ('sms_pack', 'credit_pack', 'بستهٔ پیامک', 'saas', NULL);
  PERFORM plt_t.fails('T10 license product must be onprem',
    $q$INSERT INTO platform.product (code, kind, name_fa, deployment) VALUES ('bad_lic', 'license', 'x', 'saas')$q$, '%product_check%');
  INSERT INTO platform.product_version (id, product_code, version, available_from, trial_days, created_by) VALUES
    (plt_t.u('PV1'), 'pro', 1, current_date - 30, 14, plt_t.u('SL')),
    (plt_t.u('PV2'), 'extra_pos', 1, current_date - 30, 0, plt_t.u('SL')),
    (plt_t.u('PV4'), 'assisted_migration', 1, current_date - 30, 0, plt_t.u('SL')),
    (plt_t.u('PV5'), 'pro', 2, current_date + 30, 14, plt_t.u('SL'));
  INSERT INTO platform.product_version (id, product_code, version, available_from, license_model, updates_months, created_by)
  VALUES (plt_t.u('PV3'), 'onprem_pro', 1, current_date - 30, 'perpetual', 12, plt_t.u('SL'));
  PERFORM plt_t.fails('T10 license version needs license model',
    $q$INSERT INTO platform.product_version (product_code, version, available_from) VALUES ('onprem_pro', 9, current_date)$q$, 'HK_PLT_PRODUCT_SHAPE%');
  PERFORM plt_t.fails('T10 only plans have trials',
    $q$INSERT INTO platform.product_version (product_code, version, available_from, trial_days) VALUES ('extra_pos', 9, current_date, 7)$q$, 'HK_PLT_PRODUCT_SHAPE%');
  PERFORM plt_t.fails('T10 versions start as draft',
    $q$INSERT INTO platform.product_version (product_code, version, available_from, status) VALUES ('pro', 9, current_date, 'published')$q$, 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T10 review needs a price', format($q$UPDATE platform.product_version SET status = 'in_review' WHERE id = %L$q$, plt_t.u('PV1')), 'HK_PLT_PRODUCT_SHAPE%');
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (plt_t.u('PV1'), 'P1M') RETURNING id INTO v_price;
  PERFORM plt_t.fails('T10 price needs a component', format($q$UPDATE platform.product_version SET status = 'in_review' WHERE id = %L$q$, plt_t.u('PV1')), 'HK_PLT_PRODUCT_SHAPE%');
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_price, 1, 'flat', 10000000);
  PERFORM plt_t.fails('T10 tiers ascending',
    format($q$INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, tiers)
              VALUES (%L, 2, 'tiered', 'limit.users', '[{"up_to": 10, "unit_amount": "500000"}, {"up_to": 5, "unit_amount": "400000"}, {"up_to": null, "unit_amount": "300000"}]')$q$, v_price),
    'HK_PLT_PRICE_SHAPE%');
  PERFORM plt_t.fails('T10 last tier open-ended',
    format($q$INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, tiers)
              VALUES (%L, 2, 'tiered', 'limit.users', '[{"up_to": 10, "unit_amount": "500000"}]')$q$, v_price),
    'HK_PLT_PRICE_SHAPE%');
  PERFORM plt_t.fails('T10 tier amount is an integer-rial string',
    format($q$INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, tiers)
              VALUES (%L, 2, 'tiered', 'limit.users', '[{"up_to": null, "unit_amount": 300000.5}]')$q$, v_price),
    'HK_PLT_PRICE_SHAPE%');
  PERFORM plt_t.fails('T10 pricing metric not a flag',
    format($q$INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, unit_amount) VALUES (%L, 2, 'per_unit', 'module.pos', 1000)$q$, v_price),
    'HK_PLT_PRICE_SHAPE%');
  INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, included_qty, tiers) VALUES
    (v_price, 2, 'tiered', 'limit.users', 5, '[{"up_to": 10, "unit_amount": "500000"}, {"up_to": null, "unit_amount": "300000"}]');
  PERFORM plt_t.fails('T10 flag entitlement shape',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled, limit_value) VALUES (%L, 'module.pos', true, 3)$q$, plt_t.u('PV1')),
    'HK_PLT_ENTITLEMENT_SHAPE%');
  PERFORM plt_t.fails('T10 plan entitlements are set',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value, combine) VALUES (%L, 'limit.users', 3, 'add')$q$, plt_t.u('PV1')),
    'HK_PLT_ENTITLEMENT_SHAPE%');
  PERFORM plt_t.fails('T10 a platform setting is never sold in a plan (D3-3)',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value) VALUES (%L, 'migration.rehearsal.retention_days', 90)$q$, plt_t.u('PV1')),
    'HK_PLT_ENTITLEMENT_SHAPE: migration.rehearsal.retention_days is a platform setting or platform cost, never sold in a product%');
  PERFORM plt_t.fails('T10 security SMS is never sold in an addon (D3-5)',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value, combine) VALUES (%L, 'meter.sms_security_parts', 100, 'add')$q$, plt_t.u('PV2')),
    'HK_PLT_ENTITLEMENT_SHAPE: meter.sms_security_parts is a platform setting or platform cost%');
  INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled, limit_value, enforcement, overage_pct) VALUES
    (plt_t.u('PV1'), 'module.accounting', true, NULL, 'hard', 0), (plt_t.u('PV1'), 'module.pos', true, NULL, 'hard', 0),
    (plt_t.u('PV1'), 'limit.users', NULL, 5, 'soft', 10), (plt_t.u('PV1'), 'limit.pos_devices', NULL, 2, 'hard', 0),
    (plt_t.u('PV1'), 'limit.companies', NULL, 1, 'hard', 0), (plt_t.u('PV1'), 'limit.invoices_per_month', NULL, NULL, 'hard', 0);
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (plt_t.u('PV2'), 'P1M') RETURNING id INTO v_price;
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_price, 1, 'flat', 2000000);
  PERFORM plt_t.fails('T10 addon limits add',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value, combine) VALUES (%L, 'limit.pos_devices', 1, 'set')$q$, plt_t.u('PV2')),
    'HK_PLT_ENTITLEMENT_SHAPE%');
  INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value, combine) VALUES (plt_t.u('PV2'), 'limit.pos_devices', 1, 'add_per_unit');
  PERFORM plt_t.fails('T10 services carry no entitlements',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled) VALUES (%L, 'module.pos', true)$q$, plt_t.u('PV4')),
    'HK_PLT_ENTITLEMENT_SHAPE%');
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (plt_t.u('PV3'), 'ONCE') RETURNING id INTO v_price;
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_price, 1, 'flat', 500000000);
  INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value) VALUES (plt_t.u('PV3'), 'limit.users', 10),
    (plt_t.u('PV3'), 'limit.companies', 2), (plt_t.u('PV3'), 'limit.pos_devices', 3);
  INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled) VALUES (plt_t.u('PV3'), 'module.accounting', true), (plt_t.u('PV3'), 'module.pos', true);
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (plt_t.u('PV4'), 'ONCE') RETURNING id INTO v_price;
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_price, 1, 'flat', 30000000);

  UPDATE platform.product_version SET status = 'in_review' WHERE id IN (plt_t.u('PV1'), plt_t.u('PV2'), plt_t.u('PV3'), plt_t.u('PV4'));
  PERFORM plt_t.fails('T10 price frozen in review', format($q$UPDATE platform.price_component SET unit_amount = 1 WHERE price_id IN (SELECT id FROM platform.price WHERE product_version_id = %L)$q$, plt_t.u('PV1')),
    'HK_PLT_PRODUCT_FROZEN%');
  PERFORM plt_t.fails('T10 entitlement frozen in review', format($q$DELETE FROM platform.product_entitlement WHERE product_version_id = %L$q$, plt_t.u('PV1')),
    'HK_PLT_PRODUCT_FROZEN%');
  PERFORM plt_t.fails('T10 version content frozen in review', format($q$UPDATE platform.product_version SET grace_days = 1 WHERE id = %L$q$, plt_t.u('PV1')),
    'HK_PLT_PRODUCT_FROZEN%');
  PERFORM plt_t.fails('T10 publish without approval',
    format($q$UPDATE platform.product_version SET status = 'published', published_by = %L WHERE id = %L$q$, plt_t.u('SL'), plt_t.u('PV1')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T10 published_by must be actor',
    format($q$UPDATE platform.product_version SET status = 'published', published_by = %L WHERE id = %L$q$, plt_t.u('O'), plt_t.u('PV1')),
    'HK_PLT_ACTOR_MISMATCH%');
  UPDATE platform.product_version SET status = 'published', published_by = plt_t.u('SL'),
         approval_id = plt_t.approve('price.publish', 'product_version', id, plt_t.u('SL'), plt_t.u('A'))
   WHERE id IN (plt_t.u('PV1'), plt_t.u('PV2'), plt_t.u('PV3'), plt_t.u('PV4'));
  PERFORM plt_t.ok('T10 published', (SELECT count(*) = 4 FROM platform.product_version WHERE status = 'published' AND published_at IS NOT NULL));
  PERFORM plt_t.fails('T10 published version frozen', format($q$UPDATE platform.product_version SET trial_days = 30 WHERE id = %L$q$, plt_t.u('PV1')),
    'HK_PLT_PRODUCT_FROZEN%');
  PERFORM plt_t.fails('T10 published price frozen', format($q$INSERT INTO platform.price (product_version_id, billing_period) VALUES (%L, 'P1Y')$q$, plt_t.u('PV1')),
    'HK_PLT_PRODUCT_FROZEN%');
  PERFORM plt_t.fails('T10 published version not deletable', format($q$DELETE FROM platform.product_version WHERE id = %L$q$, plt_t.u('PV1')),
    'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T10 published -> draft', format($q$UPDATE platform.product_version SET status = 'draft' WHERE id = %L$q$, plt_t.u('PV1')),
    'HK_PLT_INVALID_TRANSITION%');
END $$;

-- T10b (RV-PLT-04) تأیید «انتشار قیمت» به محتوای منجمد همان بازبینی گره خورده است: درخواست روی پیش‌نویس رد می‌شود، و تأییدی
-- که پیش از آخرین ورود به بازبینی ثبت شده (محتوا پس از آن عوض شده) مصرف نمی‌شود. دو تراکنش جدا (now() متفاوت).
DO $$
DECLARE
  v_pv uuid := uuidv7();
  v_price uuid;
  v_ap uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  INSERT INTO platform.product_version (id, product_code, version, available_from, created_by) VALUES (v_pv, 'assisted_migration', 7, current_date, plt_t.u('SL'));
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (v_pv, 'ONCE') RETURNING id INTO v_price;
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_price, 1, 'flat', 30000000);
  PERFORM plt_t.fails('T10b price approval only for a version in review',
    format($q$SELECT plt_t.approve('price.publish', 'product_version', %L, %L, %L)$q$, v_pv, plt_t.u('SL'), plt_t.u('A')),
    'HK_PLT_APPROVAL_MISMATCH: price approvals are requested only for a version in review%');
  UPDATE platform.product_version SET status = 'in_review' WHERE id = v_pv;
  v_ap := plt_t.approve('price.publish', 'product_version', v_pv, plt_t.u('SL'), plt_t.u('A'));
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  UPDATE platform.product_version SET status = 'draft' WHERE id = v_pv;
  PERFORM set_config('plt.t10b_pv', v_pv::text, false);
  PERFORM set_config('plt.t10b_ap', v_ap::text, false);
END $$;
DO $$
DECLARE
  v_pv uuid := current_setting('plt.t10b_pv')::uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  -- محتوا پس از تأیید عوض می‌شود (قیمت ده برابر) و دوباره به بازبینی می‌رود
  UPDATE platform.price_component SET unit_amount = 300000000 WHERE price_id IN (SELECT id FROM platform.price WHERE product_version_id = v_pv);
  UPDATE platform.product_version SET status = 'in_review' WHERE id = v_pv;
  PERFORM plt_t.fails('T10b approval predating the current review is not consumed',
    format($q$UPDATE platform.product_version SET status = 'published', published_by = %L, approval_id = %L WHERE id = %L$q$,
           plt_t.u('SL'), current_setting('plt.t10b_ap'), v_pv),
    'HK_PLT_APPROVAL_MISMATCH: price approval predates the current review%');
  UPDATE platform.product_version SET status = 'published', published_by = plt_t.u('SL'),
         approval_id = plt_t.approve('price.publish', 'product_version', v_pv, plt_t.u('SL'), plt_t.u('A'))
   WHERE id = v_pv;
  PERFORM plt_t.ok('T10b fresh approval of the frozen content publishes', (SELECT status = 'published' FROM platform.product_version WHERE id = v_pv));
END $$;

-- T11 حساب صورتحساب، اشتراک، دورهٔ آزمایشی، اقلام
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  INSERT INTO platform.billing_account (id, owner_kind, tenant_id, reseller_id, buyer_type, legal_name, national_id, economic_code, postal_code, billing_mobile) VALUES
    (plt_t.u('BA_A'), 'tenant', plt_t.u('TA'), NULL, 'legal', 'کافه الف', '10320000001', '411111111111', '1234567890', '09121111111'),
    (plt_t.u('BA_B'), 'tenant', plt_t.u('TB'), NULL, 'unregistered', 'کفش ب', NULL, NULL, NULL, '09122222222'),
    (plt_t.u('BA_C'), 'tenant', plt_t.u('TC'), NULL, 'natural', 'برق ج', '0012345679', NULL, NULL, '09123333333'),
    (plt_t.u('BA_R1'), 'reseller', NULL, plt_t.u('R1'), 'legal', 'نمایندگی یک', '10101010101', NULL, NULL, '09124444444');
  PERFORM plt_t.fails('T11 legal buyer needs 11-digit national id',
    format($q$INSERT INTO platform.billing_account (owner_kind, tenant_id, buyer_type, legal_name, national_id, billing_mobile) VALUES ('tenant', %L, 'legal', 'x', '0012345679', '09120000000')$q$, plt_t.u('TE')),
    '%billing_buyer_identity%');
  PERFORM plt_t.fails('T11 single owner',
    format($q$INSERT INTO platform.billing_account (owner_kind, tenant_id, reseller_id, buyer_type, legal_name, billing_mobile) VALUES ('tenant', %L, %L, 'unregistered', 'x', '09120000000')$q$, plt_t.u('TE'), plt_t.u('R2')),
    '%billing_account_check%');
  PERFORM plt_t.fails('T11 plan not yet available',
    format($q$INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on) VALUES (%L, %L, %L, 'P1M', current_date)$q$, plt_t.u('TA'), plt_t.u('BA_A'), plt_t.u('PV5')),
    'HK_PLT_PLAN_NOT_AVAILABLE%');
  PERFORM plt_t.fails('T11 addon is not a plan',
    format($q$INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on) VALUES (%L, %L, %L, 'P1M', current_date)$q$, plt_t.u('TA'), plt_t.u('BA_A'), plt_t.u('PV2')),
    'HK_PLT_PLAN_NOT_AVAILABLE%');
  PERFORM plt_t.fails('T11 billing account of another tenant',
    format($q$INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on) VALUES (%L, %L, %L, 'P1M', current_date)$q$, plt_t.u('TA'), plt_t.u('BA_B'), plt_t.u('PV1')),
    'HK_PLT_BILLING_ACCOUNT_MISMATCH%');
  INSERT INTO platform.subscription (id, tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on, reseller_id) VALUES
    (plt_t.u('SUB_A'), plt_t.u('TA'), plt_t.u('BA_A'), plt_t.u('PV1'), 'P1M', current_date, plt_t.u('R1')),
    (plt_t.u('SUB_B'), plt_t.u('TB'), plt_t.u('BA_B'), plt_t.u('PV1'), 'P1M', current_date + 14, plt_t.u('R2'));
  PERFORM plt_t.fails('T11 one live subscription per tenant',
    format($q$INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on) VALUES (%L, %L, %L, 'P1M', current_date)$q$, plt_t.u('TA'), plt_t.u('BA_A'), plt_t.u('PV1')),
    '%subscription_one_live%');
  PERFORM plt_t.fails('T11 trial needs a claim',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end) VALUES (%L, 'trial', current_date - 14, current_date)$q$, plt_t.u('SUB_A')),
    'HK_PLT_TRIAL_CLAIM_REQUIRED%');
  INSERT INTO platform.trial_claim (identity_kind, identity_hmac, tenant_id) VALUES ('mobile', plt_t.h('09121111111'), plt_t.u('TA'));
  PERFORM plt_t.fails('T11 one trial per identity',
    format($q$INSERT INTO platform.trial_claim (identity_kind, identity_hmac, tenant_id) VALUES ('mobile', plt_t.h('09121111111'), %L)$q$, plt_t.u('TB')),
    '%trial_claim_pkey%');
  PERFORM plt_t.fails('T11 trial too long',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end) VALUES (%L, 'trial', current_date - 20, current_date)$q$, plt_t.u('SUB_A')),
    'HK_PLT_TRIAL_TOO_LONG%');
  INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end) VALUES (plt_t.u('SUB_A'), 'trial', current_date - 14, current_date);
  PERFORM plt_t.ok('T11 trial active and covered', (SELECT covered_through = current_date FROM platform.subscription WHERE id = plt_t.u('SUB_A'))
                                                   AND (SELECT status = 'active' FROM platform.subscription_term WHERE subscription_id = plt_t.u('SUB_A') AND kind = 'trial'));
  INSERT INTO platform.trial_claim (identity_kind, identity_hmac, tenant_id) VALUES ('national_id', plt_t.h('10320000001'), plt_t.u('TA'));
  PERFORM plt_t.fails('T11 second trial for tenant',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end) VALUES (%L, 'trial', current_date + 100, current_date + 101)$q$, plt_t.u('SUB_A')),
    'HK_PLT_TRIAL_USED%');
  PERFORM plt_t.fails('T11 covered_through is derived', format($q$UPDATE platform.subscription SET covered_through = current_date + 365 WHERE id = %L$q$, plt_t.u('SUB_A')),
    'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T11 comp term needs approval',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end) VALUES (%L, 'comp', current_date + 200, current_date + 230)$q$, plt_t.u('SUB_B')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T11 subscription owner immutable', format($q$UPDATE platform.subscription SET tenant_id = %L WHERE id = %L$q$, plt_t.u('TB'), plt_t.u('SUB_A')),
    'HK_PLT_IMMUTABLE_FIELD%');
  -- اقلام: افزونه و واحد اضافهٔ پلن
  PERFORM plt_t.fails('T11 metric item must be own plan',
    format($q$INSERT INTO platform.subscription_item (subscription_id, product_version_id, metric_key, quantity, valid_from) VALUES (%L, %L, 'limit.users', 2, current_date)$q$, plt_t.u('SUB_A'), plt_t.u('PV2')),
    'HK_PLT_ITEM_SHAPE%');
  PERFORM plt_t.fails('T11 non-metric item must be addon',
    format($q$INSERT INTO platform.subscription_item (subscription_id, product_version_id, quantity, valid_from) VALUES (%L, %L, 1, current_date)$q$, plt_t.u('SUB_A'), plt_t.u('PV4')),
    'HK_PLT_ITEM_SHAPE%');
  INSERT INTO platform.subscription_item (subscription_id, product_version_id, metric_key, quantity, valid_from) VALUES
    (plt_t.u('SUB_A'), plt_t.u('PV2'), NULL, 3, current_date - 1), (plt_t.u('SUB_A'), plt_t.u('PV1'), 'limit.users', 2, current_date - 1);
  PERFORM plt_t.fails('T11 items do not overlap',
    format($q$INSERT INTO platform.subscription_item (subscription_id, product_version_id, quantity, valid_from) VALUES (%L, %L, 1, current_date + 5)$q$, plt_t.u('SUB_A'), plt_t.u('PV2')),
    '%subscription_item_no_overlap%');
  PERFORM plt_t.fails('T11 items change only by closing',
    format($q$UPDATE platform.subscription_item SET quantity = 9 WHERE subscription_id = %L AND metric_key IS NULL$q$, plt_t.u('SUB_A')),
    'HK_PLT_IMMUTABLE_FIELD%');
  -- RV-PLT-19: افزودن قلم و دوره در همان تراکنش بازسازی حالت مطلوب را با کلید هم‌روندی مستأجر صف می‌کند
  PERFORM plt_t.ok('T11 subscription item enqueues desired-state build',
    EXISTS (SELECT 1 FROM platform.job j JOIN platform.subscription_item i ON j.dedupe_key = 'subscription_item:' || i.id::text || ':open'
             WHERE i.subscription_id = plt_t.u('SUB_A') AND j.kind = 'control.desired_state.build'
               AND j.concurrency_key = 'ds:' || plt_t.u('TA')::text AND j.payload->>'cause' = 'subscription'));
  PERFORM plt_t.ok('T11 subscription term enqueues desired-state build',
    EXISTS (SELECT 1 FROM platform.job j JOIN platform.subscription_term t ON j.dedupe_key = 'subscription_term:' || t.id::text || ':active'
             WHERE t.subscription_id = plt_t.u('SUB_A') AND t.kind = 'trial' AND j.kind = 'control.desired_state.build'
               AND j.concurrency_key = 'ds:' || plt_t.u('TA')::text));
END $$;

-- T12 صورتحساب، شماره‌گذاری بی‌فاصله، پیش‌پرداخت، پرداخت درگاه (زرین‌پال، ملت ۴۸، دیرهنگام، بانکی)، ابطال، یادداشت اعتباری
DO $$
DECLARE
  v_n int;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  INSERT INTO platform.gateway_account (id, provider, role, merchant_secret_ref, callback_base_url, api_amount_unit) VALUES
    (plt_t.u('GW1'), 'zarinpal', 'primary', 'openbao://kv/platform/gw/zarinpal', 'https://pay.hk.test/cb', 'IRT'),
    (plt_t.u('GW2'), 'mellat', 'fallback', 'openbao://kv/platform/gw/mellat', 'https://pay.hk.test/cb', 'IRR');
  PERFORM plt_t.fails('T12 one primary gateway',
    $q$INSERT INTO platform.gateway_account (provider, role, merchant_secret_ref, callback_base_url, api_amount_unit) VALUES ('zibal', 'primary', 'openbao://kv/platform/gw/zibal', 'https://pay.hk.test/cb', 'IRR')$q$,
    '%gateway_one_primary%');
  PERFORM plt_t.fails('T12 gateway secret is a reference',
    $q$INSERT INTO platform.gateway_account (provider, role, merchant_secret_ref, callback_base_url, api_amount_unit) VALUES ('zibal', 'fallback', 'merchant-xyz-secret', 'https://pay.hk.test/cb', 'IRR')$q$,
    '%gateway_account_merchant_secret_ref_check%');

  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, period_key, due_date, vat_rule_ref) VALUES
    (plt_t.u('INV1'), plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), current_date + 3, plt_t.vat_ref()),
    (plt_t.u('INV2'), plt_t.u('BA_A'), plt_t.u('TA'), NULL, current_date + 3, plt_t.vat_ref()),
    (plt_t.u('INV8'), plt_t.u('BA_B'), plt_t.u('TB'), plt_t.jy(), current_date + 3, plt_t.vat_ref()),
    (plt_t.u('INV6'), plt_t.u('BA_B'), plt_t.u('TB'), plt_t.jy(), current_date + 3, plt_t.vat_ref()),
    (plt_t.u('INV9'), plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), current_date + 3, plt_t.vat_ref());
  PERFORM plt_t.fails('T12 invoice billing account must match tenant',
    format($q$INSERT INTO platform.invoice (billing_account_id, tenant_id) VALUES (%L, %L)$q$, plt_t.u('BA_B'), plt_t.u('TA')),
    'HK_PLT_BILLING_ACCOUNT_MISMATCH%');
  PERFORM plt_t.fails('T12 invoices start as drafts',
    format($q$INSERT INTO platform.invoice (billing_account_id, tenant_id, status) VALUES (%L, %L, 'issued')$q$, plt_t.u('BA_A'), plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T12 line amount = trunc(qty x unit)',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', 'x', 1, 10000000, 9000000, 10, 900000, 9900000)$q$, plt_t.u('INV1')),
    '%invoice_line_amount%');
  PERFORM plt_t.fails('T12 VAT is truncated, never rounded up',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', 'x', 1, 999, 999, 10, 100, 1099)$q$, plt_t.u('INV1')),
    '%invoice_line_vat%');
  PERFORM plt_t.fails('T12 line total',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', 'x', 1, 999, 999, 10, 99, 1000)$q$, plt_t.u('INV1')),
    '%invoice_line_total%');
  PERFORM plt_t.fails('T12 discount at most amount',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, quantity, unit_amount, amount, discount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', 'x', 1, 999, 999, 1000, 10, 0, -1)$q$, plt_t.u('INV1')),
    '%invoice_line_discount%');
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, period_start, period_end,
                                     quantity, unit_amount, amount, discount, vat_rate_pct, vat_amount, total) VALUES
    (plt_t.u('L1'), plt_t.u('INV1'), 1, 'subscription', plt_t.u('PV1'), 'اشتراک ماهانهٔ پلن حرفه‌ای', '2710000138624', current_date, current_date + 30,
     1, 10000000, 10000000, 0, 10, 1000000, 11000000),
    (plt_t.u('L2'), plt_t.u('INV2'), 1, 'adjustment', NULL, 'تعدیل', '2710000138624', NULL, NULL, 1, 1000000, 1000000, 0, 10, 100000, 1100000);
  PERFORM plt_t.fails('T12 header totals equal lines',
    format($q$UPDATE platform.invoice SET status = 'issued', issued_by = %L WHERE id = %L$q$, plt_t.u('F'), plt_t.u('INV1')),
    'HK_PLT_INVOICE_TOTALS%');
  PERFORM plt_t.fails('T12 header arithmetic',
    format($q$UPDATE platform.invoice SET subtotal = 10000000, vat_total = 1000000, total = 1 WHERE id = %L$q$, plt_t.u('INV1')),
    '%invoice_totals%');
  UPDATE platform.invoice SET subtotal = 10000000, vat_total = 1000000, total = 11000000 WHERE id = plt_t.u('INV1');
  UPDATE platform.invoice SET subtotal = 1000000, vat_total = 100000, total = 1100000 WHERE id = plt_t.u('INV2');
  PERFORM plt_t.fails('T12 empty invoice', format($q$UPDATE platform.invoice SET status = 'issued' WHERE id = %L$q$, plt_t.u('INV9')), 'HK_PLT_INVOICE_EMPTY%');
  -- RV-PLT-14: سال سری = سال جلالی تاریخ صدور؛ تاریخ صدور = امروزِ تهران (بدون پس/پیش‌تاریخ)
  PERFORM plt_t.fails('T12 period must be the Jalali year of the issue date',
    format($q$UPDATE platform.invoice SET status = 'issued', period_key = 'jy:1399' WHERE id = %L$q$, plt_t.u('INV2')),
    'HK_PLT_INVOICE_PERIOD: period_key must be jy:' || plt_t.yy() || ', the Jalali year of the issue date%');
  PERFORM plt_t.fails('T12 backdated invoice rejected',
    format($q$UPDATE platform.invoice SET status = 'issued', issue_date = '2020-01-01' WHERE id = %L$q$, plt_t.u('INV2')),
    'HK_PLT_INVOICE_DATE%');
  PERFORM plt_t.fails('T12 future-dated invoice rejected',
    format($q$UPDATE platform.invoice SET status = 'issued', issue_date = platform.tehran_today() + 10 WHERE id = %L$q$, plt_t.u('INV2')),
    'HK_PLT_INVOICE_DATE%');
  -- RV-PLT-11: نرخ هر سطر از مقدار منتشرشدهٔ موتور قواعد؛ شناسهٔ کالا/خدمت برای مستأجر خانه اجباری
  PERFORM plt_t.fails('T12 VAT rule reference required',
    format($q$UPDATE platform.invoice SET status = 'issued', vat_rule_ref = NULL WHERE id = %L$q$, plt_t.u('INV2')), 'HK_PLT_VAT_RULE%');
  PERFORM plt_t.fails('T12 VAT rule must be published',
    format($q$UPDATE platform.invoice SET status = 'issued', vat_rule_ref = 'ir.tax@1405.9#tax.vat.standard_rate' WHERE id = %L$q$, plt_t.u('INV2')), 'HK_PLT_VAT_RULE%');
  PERFORM plt_t.fails('T12 VAT rule must name a percent key',
    format($q$UPDATE platform.invoice SET status = 'issued', vat_rule_ref = 'ir.tax@1405.0#tax.threshold.article6' WHERE id = %L$q$, plt_t.u('INV2')), 'HK_PLT_VAT_RULE%');
  UPDATE platform.invoice_line SET vat_rate_pct = 3.7, vat_amount = 37000, total = 1037000 WHERE id = plt_t.u('L2');
  UPDATE platform.invoice SET vat_total = 37000, total = 1037000 WHERE id = plt_t.u('INV2');
  PERFORM plt_t.fails('T12 line VAT rate must equal the rules value',
    format($q$UPDATE platform.invoice SET status = 'issued' WHERE id = %L$q$, plt_t.u('INV2')), 'HK_PLT_VAT_RULE: each line VAT rate must equal%');
  UPDATE platform.invoice_line SET vat_rate_pct = 10, vat_amount = 100000, total = 1100000, sstid = NULL WHERE id = plt_t.u('L2');
  UPDATE platform.invoice SET vat_total = 100000, total = 1100000 WHERE id = plt_t.u('INV2');
  PERFORM plt_t.fails('T12 house-tenant invoice lines need sstid',
    format($q$UPDATE platform.invoice SET status = 'issued' WHERE id = %L$q$, plt_t.u('INV2')), 'HK_PLT_INVOICE_SSTID%');
  UPDATE platform.invoice_line SET sstid = '2710000138624' WHERE id = plt_t.u('L2');
  PERFORM plt_t.fails('T12 issued_by must be actor', format($q$UPDATE platform.invoice SET status = 'issued', issued_by = %L WHERE id = %L$q$, plt_t.u('O'), plt_t.u('INV1')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T12 direct number draw', $q$SELECT platform.number_next('invoice', plt_t.jy(), 'INV-' || plt_t.yy() || '-')$q$, 'HK_PLT_NUMBER_DIRECT%');
  UPDATE platform.invoice SET status = 'issued', issued_by = plt_t.u('F') WHERE id = plt_t.u('INV1');
  PERFORM plt_t.ok('T12 issued fields', (SELECT number = 'INV-' || plt_t.yy() || '-000001' AND issued_at IS NOT NULL AND issue_date = platform.tehran_today()
                                           AND period_key = plt_t.jy()
                                           AND reseller_id = plt_t.u('R1') AND buyer_snapshot->>'legal_name' = 'کافه الف'
                                           FROM platform.invoice WHERE id = plt_t.u('INV1')));
  PERFORM plt_t.ok('T12 issue creates house sync + job', EXISTS (SELECT 1 FROM platform.house_sync WHERE doc_type = 'invoice' AND doc_id = plt_t.u('INV1')
                                                                   AND status = 'pending' AND house_tenant_id = plt_t.u('TH'))
                                                        AND EXISTS (SELECT 1 FROM platform.job WHERE kind = 'billing.house_sync' AND dedupe_key = 'house:' || plt_t.u('INV1')));
  PERFORM plt_t.fails('T12 direct counter move', $q$UPDATE platform.number_counter SET next_value = next_value + 1$q$, 'HK_PLT_NUMBER_DIRECT%');
  -- یک صدور که rollback می‌شود شماره را نمی‌سوزاند
  UPDATE platform.invoice SET period_key = plt_t.jy() WHERE id = plt_t.u('INV2');
  BEGIN
    UPDATE platform.invoice SET status = 'issued' WHERE id = plt_t.u('INV2');
    RAISE EXCEPTION 'rollback-probe';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'rollback-probe' THEN RAISE; END IF;
  END;
  UPDATE platform.invoice SET status = 'issued' WHERE id = plt_t.u('INV2');
  PERFORM plt_t.ok('T12 gapless after rollback', (SELECT number = 'INV-' || plt_t.yy() || '-000002' FROM platform.invoice WHERE id = plt_t.u('INV2')));
  PERFORM plt_t.fails('T12 issued line frozen', format($q$UPDATE platform.invoice_line SET description = 'x' WHERE id = %L$q$, plt_t.u('L1')), 'HK_PLT_INVOICE_FROZEN%');
  PERFORM plt_t.fails('T12 issued header frozen', format($q$UPDATE platform.invoice SET due_date = current_date + 30 WHERE id = %L$q$, plt_t.u('INV1')), 'HK_PLT_INVOICE_FROZEN%');
  PERFORM plt_t.fails('T12 paid_amount derived', format($q$UPDATE platform.invoice SET paid_amount = 11000000 WHERE id = %L$q$, plt_t.u('INV1')), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T12 paid only via settlement', format($q$UPDATE platform.invoice SET status = 'paid' WHERE id = %L$q$, plt_t.u('INV1')), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T12 issued invoice not deletable', format($q$DELETE FROM platform.invoice WHERE id = %L$q$, plt_t.u('INV1')), 'HK_PLT_IMMUTABLE%');

  -- دورهٔ پرداختی (پیش‌پرداخت)
  INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, invoice_id)
  VALUES (plt_t.u('SUB_A'), 'paid', current_date, current_date + 30, plt_t.u('INV1'));
  PERFORM plt_t.ok('T12 paid term pending until payment', (SELECT status = 'pending' FROM platform.subscription_term WHERE invoice_id = plt_t.u('INV1')));
  PERFORM plt_t.fails('T12 terms do not overlap',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, invoice_id) VALUES (%L, 'paid', current_date + 20, current_date + 50, %L)$q$, plt_t.u('SUB_A'), plt_t.u('INV2')),
    '%term_no_overlap%');
  PERFORM plt_t.fails('T12 term invoice of another tenant',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, invoice_id) VALUES (%L, 'paid', current_date + 60, current_date + 90, %L)$q$, plt_t.u('SUB_A'), plt_t.u('INV8')),
    'HK_PLT_TERM_INVOICE%');
  PERFORM plt_t.fails('T12 prepaid only',
    format($q$UPDATE platform.subscription_term SET status = 'active' WHERE invoice_id = %L$q$, plt_t.u('INV1')), 'HK_PLT_PREPAID_ONLY%');

  -- پرداخت درگاه
  PERFORM plt_t.fails('T12 payment amount = outstanding',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'invoice', %L, 'gateway', %L, 'zarinpal', 'ORD-BAD-1', 10, 1, 'IRT', now() + interval '30 minutes')$q$,
           plt_t.u('BA_A'), plt_t.u('TA'), plt_t.u('INV1'), plt_t.u('GW1')),
    'HK_PLT_PAYMENT_AMOUNT%');
  PERFORM plt_t.fails('T12 toman conversion exact',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'invoice', %L, 'gateway', %L, 'zarinpal', 'ORD-BAD-2', 11000000, 11000000, 'IRT', now() + interval '30 minutes')$q$,
           plt_t.u('BA_A'), plt_t.u('TA'), plt_t.u('INV1'), plt_t.u('GW1')),
    '%payment_api_unit%');
  PERFORM plt_t.fails('T12 gateway unit mismatch',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'invoice', %L, 'gateway', %L, 'zarinpal', 'ORD-BAD-3', 11000000, 11000000, 'IRR', now() + interval '30 minutes')$q$,
           plt_t.u('BA_A'), plt_t.u('TA'), plt_t.u('INV1'), plt_t.u('GW1')),
    'HK_PLT_GATEWAY_MISMATCH%');
  PERFORM plt_t.fails('T12 payment for draft invoice',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'invoice', %L, 'gateway', %L, 'mellat', 'ORD-BAD-4', 1, 1, 'IRR', now() + interval '30 minutes')$q$,
           plt_t.u('BA_B'), plt_t.u('TB'), plt_t.u('INV8'), plt_t.u('GW2')),
    'HK_PLT_PAYMENT_TARGET%');
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id,
                                amount, api_amount, api_amount_unit, expires_at)
  VALUES (plt_t.u('PAY1'), 'tenant', plt_t.u('BA_A'), plt_t.u('TA'), 'invoice', plt_t.u('INV1'), 'gateway', plt_t.u('GW1'), 'zarinpal', 'ORD-000001',
          11000000, 1100000, 'IRT', now() + interval '30 minutes');
  PERFORM plt_t.fails('T12 gateway payment cannot skip verify', format($q$UPDATE platform.payment SET state = 'verified', verified_amount = amount, provider_txn_ref = 'x' WHERE id = %L$q$, plt_t.u('PAY1')),
    'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.payment SET state = 'redirected', provider_ref = 'A00000000000000000000000000000000001' WHERE id = plt_t.u('PAY1');
  UPDATE platform.payment SET state = 'callback_received' WHERE id = plt_t.u('PAY1');
  PERFORM plt_t.fails('T12 verified amount must equal amount',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 10000000, provider_txn_ref = 'ZP1' WHERE id = %L$q$, plt_t.u('PAY1')),
    'HK_PLT_AMOUNT_MISMATCH%');
  PERFORM plt_t.fails('T12 verified needs txn ref',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 11000000 WHERE id = %L$q$, plt_t.u('PAY1')),
    '%payment_verified_fields%');
  UPDATE platform.payment SET state = 'verified', verified_amount = 11000000, provider_txn_ref = 'ZP-REF-1', card_masked = '603799******1234',
                              last_response_code = '100' WHERE id = plt_t.u('PAY1');
  PERFORM plt_t.ok('T12 verify settles invoice', (SELECT status = 'paid' AND paid_amount = 11000000 FROM platform.invoice WHERE id = plt_t.u('INV1'))
                                                AND (SELECT count(*) = 1 FROM platform.invoice_settlement WHERE payment_id = plt_t.u('PAY1')));
  PERFORM plt_t.ok('T12 payment activates prepaid term and subscription',
    (SELECT status = 'active' FROM platform.subscription_term WHERE invoice_id = plt_t.u('INV1'))
    AND (SELECT status = 'active' AND covered_through = current_date + 30 FROM platform.subscription WHERE id = plt_t.u('SUB_A')));
  PERFORM plt_t.ok('T12 payment restores tenant access', (SELECT status = 'active' FROM platform.tenant WHERE id = plt_t.u('TA'))
                                                        AND EXISTS (SELECT 1 FROM platform.tenant_lifecycle_event WHERE tenant_id = plt_t.u('TA')
                                                                    AND reason_code = 'payment_received' AND from_status = 'trial' AND to_status = 'active'));
  PERFORM plt_t.fails('T12 provider_ref set once', format($q$UPDATE platform.payment SET provider_ref = 'other' WHERE id = %L$q$, plt_t.u('PAY1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T12 verified -> redirected', format($q$UPDATE platform.payment SET state = 'redirected' WHERE id = %L$q$, plt_t.u('PAY1')), 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T12 payment amount immutable', format($q$UPDATE platform.payment SET amount = 1, api_amount = 1 WHERE id = %L$q$, plt_t.u('PAY1')), 'HK_PLT_IMMUTABLE_FIELD%');

  -- INV4 (افزونه): ملت ۴۸، تکراری، دیرهنگام، واریز بانکی
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, period_key, subtotal, vat_total, total, vat_rule_ref) VALUES
    (plt_t.u('INV4'), plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), 6000000, 600000, 6600000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('L4'), plt_t.u('INV4'), 1, 'addon', plt_t.u('PV2'), 'سه صندوق اضافه', '2710000138624', 3, 2000000, 6000000, 10, 600000, 6600000);
  UPDATE platform.invoice SET status = 'issued', issued_by = plt_t.u('F') WHERE id = plt_t.u('INV4');
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at) VALUES
    (plt_t.u('PAY2'), 'tenant', plt_t.u('BA_A'), plt_t.u('TA'), 'invoice', plt_t.u('INV4'), 'gateway', plt_t.u('GW1'), 'zarinpal', 'ORD-000002', 6600000, 660000, 'IRT', now() + interval '30 minutes'),
    (plt_t.u('PAY3'), 'tenant', plt_t.u('BA_A'), plt_t.u('TA'), 'invoice', plt_t.u('INV4'), 'gateway', plt_t.u('GW2'), 'mellat', 'ORD-000003', 6600000, 6600000, 'IRR', now() + interval '30 minutes');
  PERFORM plt_t.fails('T12 unique (provider, provider_ref)',
    format($q$UPDATE platform.payment SET state = 'redirected', provider_ref = 'A00000000000000000000000000000000001' WHERE id = %L$q$, plt_t.u('PAY2')),
    '%payment_provider_ref_unique%');
  UPDATE platform.payment SET state = 'redirected', provider_ref = 'A00000000000000000000000000000000002' WHERE id = plt_t.u('PAY2');
  UPDATE platform.payment SET state = 'redirected', provider_ref = 'MELLAT-REF-1' WHERE id = plt_t.u('PAY3');
  UPDATE platform.payment SET state = 'callback_received' WHERE id = plt_t.u('PAY3');
  -- RV-PLT-05: ملت پس از verify باید settle شود؛ verify بدون settle «پرداخت‌شده» نیست
  PERFORM plt_t.fails('T12 Mellat verify without settle is not paid',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 6600000, provider_txn_ref = 'M48' WHERE id = %L$q$, plt_t.u('PAY3')),
    'HK_PLT_SETTLE_REQUIRED%');
  PERFORM plt_t.fails('T12 settling needs a verify of the exact amount',
    format($q$UPDATE platform.payment SET state = 'settling', verified_amount = 6500000, provider_txn_ref = 'M48' WHERE id = %L$q$, plt_t.u('PAY3')),
    'HK_PLT_AMOUNT_MISMATCH%');
  PERFORM plt_t.fails('T12 only settle-requiring gateways settle',
    format($q$UPDATE platform.payment SET state = 'settling', verified_amount = 6600000, provider_txn_ref = 'ZP-X' WHERE id = %L$q$, plt_t.u('PAY2')),
    'HK_PLT_INVALID_TRANSITION: provider zarinpal has no settle step%');
  UPDATE platform.payment SET state = 'settling', verified_amount = 6600000, provider_txn_ref = 'M48' WHERE id = plt_t.u('PAY3');
  PERFORM plt_t.ok('T12 settling does not settle the invoice', (SELECT status = 'issued' AND paid_amount = 0 FROM platform.invoice WHERE id = plt_t.u('INV4')));
  PERFORM plt_t.fails('T12 Mellat 48 is never paid',
    format($q$UPDATE platform.payment SET state = 'verified', last_response_code = '48' WHERE id = %L$q$, plt_t.u('PAY3')),
    '%payment_mellat_48%');
  -- کد ۴۸ در settle: برگشت، بدون اعتبار اشتراک و بدون شارژ کیف پول
  UPDATE platform.payment SET state = 'reversed', last_response_code = '48' WHERE id = plt_t.u('PAY3');
  PERFORM plt_t.ok('T12 Mellat 48 at settle leaves the invoice unpaid',
    (SELECT status = 'issued' AND paid_amount = 0 FROM platform.invoice WHERE id = plt_t.u('INV4'))
    AND NOT EXISTS (SELECT 1 FROM platform.invoice_settlement WHERE payment_id = plt_t.u('PAY3'))
    AND NOT EXISTS (SELECT 1 FROM platform.wallet_entry WHERE payment_id = plt_t.u('PAY3')));
  UPDATE platform.payment SET state = 'expired' WHERE id = plt_t.u('PAY2');
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, order_id, amount, api_amount, api_amount_unit, expires_at)
  VALUES (plt_t.u('PAY5'), 'tenant', plt_t.u('BA_A'), plt_t.u('TA'), 'invoice', plt_t.u('INV4'), 'bank_transfer', 'ORD-000005', 6600000, 6600000, 'IRR', now() + interval '7 days');
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T12 bank transfer recorded by finance only',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 6600000, bank_ref = 'BT-1' WHERE id = %L$q$, plt_t.u('PAY5')),
    'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T12 bank transfer needs bank ref',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 6600000 WHERE id = %L$q$, plt_t.u('PAY5')),
    '%payment_check%');
  UPDATE platform.payment SET state = 'verified', verified_amount = 6600000, bank_ref = 'BT-1' WHERE id = plt_t.u('PAY5');
  PERFORM plt_t.ok('T12 bank transfer settles', (SELECT status = 'paid' FROM platform.invoice WHERE id = plt_t.u('INV4')));
  PERFORM plt_t.fails('T12 late verify needs flag',
    format($q$UPDATE platform.payment SET state = 'verified', verified_amount = 6600000, provider_txn_ref = 'ZP-REF-2' WHERE id = %L$q$, plt_t.u('PAY2')),
    'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.payment SET state = 'verified', verified_amount = 6600000, provider_txn_ref = 'ZP-REF-2', late_verification = true WHERE id = plt_t.u('PAY2');
  PERFORM plt_t.ok('T12 late money goes to wallet', (SELECT balance = 6600000 FROM platform.wallet WHERE tenant_id = plt_t.u('TA'))
                                                   AND NOT EXISTS (SELECT 1 FROM platform.invoice_settlement WHERE payment_id = plt_t.u('PAY2'))
                                                   AND EXISTS (SELECT 1 FROM platform.wallet_entry WHERE payment_id = plt_t.u('PAY2') AND kind = 'overpayment'));
  -- تسویه فقط از جریان پرداخت/کیف پول/یادداشت اعتباری؛ برنامه نمی‌تواند با پرداخت برگشت‌خورده (PAY3) صورتحساب ببندد
  PERFORM plt_t.fails('T12 settlements only from their owning flows',
    format($q$INSERT INTO platform.invoice_settlement (invoice_id, source_kind, payment_id, amount) VALUES (%L, 'payment', %L, 2000000)$q$, plt_t.u('INV2'), plt_t.u('PAY3')),
    'HK_PLT_DERIVED_COLUMN: settlements are written by payment, wallet and credit-note flows only%');
  PERFORM plt_t.fails('T12 settlement of a draft',
    format($q$INSERT INTO platform.invoice_settlement (invoice_id, source_kind, payment_id, amount) VALUES (%L, 'payment', %L, 1)$q$, plt_t.u('INV8'), plt_t.u('PAY3')),
    'HK_PLT_SETTLEMENT_STATE%');
  PERFORM plt_t.fails('T12 settlements append-only', $q$DELETE FROM platform.invoice_settlement$q$, '%permission denied%');

  -- ابطال صورتحساب پرداخت‌نشده با تأیید دونفره
  PERFORM plt_t.fails('T12 paid invoice cannot be voided',
    format($q$UPDATE platform.invoice SET status = 'void', void_reason = 'mistake', void_approval_id = %L WHERE id = %L$q$,
           plt_t.approve('invoice.void', 'invoice', plt_t.u('INV1'), plt_t.u('F'), plt_t.u('F2')), plt_t.u('INV1')),
    'HK_PLT_INVALID_TRANSITION%');
  -- صورتحساب بخشی پرداخت‌شده هم باطل نمی‌شود (یادداشت اعتباری لازم است)
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, period_key, subtotal, vat_total, total, vat_rule_ref)
  VALUES (plt_t.u('INV5'), plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), 1000000, 100000, 1100000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('INV5'), 1, 'service', 'آموزش', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = plt_t.u('INV5');
  INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key)
  SELECT id, 0, 'invoice_payment', -100000, 0, plt_t.u('INV5'), 'partial-inv5' FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.ok('T12 partial settlement', (SELECT status = 'issued' AND paid_amount = 100000 FROM platform.invoice WHERE id = plt_t.u('INV5')));
  PERFORM plt_t.fails('T12 settlement over outstanding',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key)
              SELECT id, 0, 'invoice_payment', -2000000, 0, %L, 'over-inv5-01' FROM platform.wallet WHERE tenant_id = %L$q$, plt_t.u('INV5'), plt_t.u('TA')),
    'HK_PLT_OVERPAYMENT%');
  PERFORM plt_t.fails('T12 partially paid invoice cannot be voided',
    format($q$UPDATE platform.invoice SET status = 'void', void_reason = 'mistake', void_approval_id = %L WHERE id = %L$q$,
           plt_t.approve('invoice.void', 'invoice', plt_t.u('INV5'), plt_t.u('F'), plt_t.u('F2')), plt_t.u('INV5')),
    'HK_PLT_INVOICE_VOID%');
  PERFORM plt_t.fails('T12 void needs approval',
    format($q$UPDATE platform.invoice SET status = 'void', void_reason = 'duplicate' WHERE id = %L$q$, plt_t.u('INV2')),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.invoice SET status = 'void', void_reason = 'duplicate invoice',
         void_approval_id = plt_t.approve('invoice.void', 'invoice', plt_t.u('INV2'), plt_t.u('F'), plt_t.u('F2'))
   WHERE id = plt_t.u('INV2');

  -- یادداشت اعتباری
  INSERT INTO platform.invoice (id, kind, billing_account_id, tenant_id, period_key, original_invoice_id, subtotal, vat_total, total)
  VALUES (plt_t.u('CN1'), 'credit_note', plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), plt_t.u('INV1'), 5000000, 500000, 5500000);
  PERFORM plt_t.fails('T12 credit line from original invoice',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'addon', %L, 'x', 1, 1000, 1000, 10, 100, 1100)$q$, plt_t.u('CN1'), plt_t.u('L4')),
    'HK_PLT_CREDIT_NOTE_LINE%');
  PERFORM plt_t.fails('T12 credit not above original',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', %L, 'x', 1, 20000000, 20000000, 10, 2000000, 22000000)$q$, plt_t.u('CN1'), plt_t.u('L1')),
    'HK_PLT_CREDIT_EXCEEDS_ORIGINAL%');
  PERFORM plt_t.fails('T12 credit keeps VAT rate',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', %L, 'x', 1, 1000, 1000, 9, 90, 1090)$q$, plt_t.u('CN1'), plt_t.u('L1')),
    'HK_PLT_CREDIT_NOTE_LINE%');
  PERFORM plt_t.fails('T12 invoice lines do not reference originals',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', %L, 'x', 1, 1000, 1000, 10, 100, 1100)$q$, plt_t.u('INV9'), plt_t.u('L1')),
    'HK_PLT_CREDIT_NOTE_LINE%');
  PERFORM plt_t.fails('T12 credit note line keeps the original sstid',
    format($q$INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
              VALUES (%L, 1, 'subscription', %L, 'x', '1111111111111', 1, 1000, 1000, 10, 100, 1100)$q$, plt_t.u('CN1'), plt_t.u('L1')),
    'HK_PLT_CREDIT_NOTE_LINE: credit note line keeps the original sstid%');
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('CL1'), plt_t.u('CN1'), 1, 'subscription', plt_t.u('PV1'), plt_t.u('L1'), 'برگشت بخشی اشتراک', '2710000138624', 1, 5000000, 5000000, 10, 500000, 5500000);
  UPDATE platform.invoice SET status = 'issued', issued_by = plt_t.u('F') WHERE id = plt_t.u('CN1');
  PERFORM plt_t.ok('T12 credit note numbered and credited to wallet',
    (SELECT number = 'CN-' || plt_t.yy() || '-000001' FROM platform.invoice WHERE id = plt_t.u('CN1'))
    AND (SELECT balance = 12000000 FROM platform.wallet WHERE tenant_id = plt_t.u('TA'))
    AND EXISTS (SELECT 1 FROM platform.house_sync WHERE doc_type = 'credit_note' AND doc_id = plt_t.u('CN1')));
  INSERT INTO platform.invoice (id, kind, billing_account_id, tenant_id, period_key, original_invoice_id, subtotal, vat_total, total)
  VALUES (plt_t.u('INVR'), 'credit_note', plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), plt_t.u('INV2'), 1000, 100, 1100);
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('INVR'), 1, 'adjustment', plt_t.u('L2'), 'x', '2710000138624', 1, 1000, 1000, 10, 100, 1100);
  PERFORM plt_t.fails('T12 credit note of a void invoice',
    format($q$UPDATE platform.invoice SET status = 'issued' WHERE id = %L$q$, plt_t.u('INVR')), 'HK_PLT_CREDIT_NOTE_ORIGINAL%');
  DELETE FROM platform.invoice_line WHERE invoice_id = plt_t.u('INVR');
  DELETE FROM platform.invoice WHERE id = plt_t.u('INVR');
  UPDATE platform.subscription_term SET status = 'void' WHERE invoice_id = plt_t.u('INV1');
  PERFORM plt_t.ok('T12 voiding the term recomputes coverage', (SELECT covered_through = current_date FROM platform.subscription WHERE id = plt_t.u('SUB_A')));

  -- صورتحساب صفر (تخفیف کامل) بلافاصله پرداخت‌شده
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, period_key, subtotal, discount_total, vat_total, total, vat_rule_ref)
  VALUES (plt_t.u('INV0'), plt_t.u('BA_B'), plt_t.u('TB'), plt_t.jy(), 1000000, 1000000, 0, 0, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, quantity, unit_amount, amount, discount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('L0'), plt_t.u('INV0'), 1, 'service', plt_t.u('PV4'), 'مشاورهٔ رایگان', '2710000138624', 1, 1000000, 1000000, 1000000, 10, 0, 0);
  UPDATE platform.invoice SET status = 'issued', issued_by = plt_t.u('F') WHERE id = plt_t.u('INV0');
  PERFORM plt_t.ok('T12 zero invoice paid on issue', (SELECT status = 'paid' AND number = 'INV-' || plt_t.yy() || '-000005' FROM platform.invoice WHERE id = plt_t.u('INV0')));
  PERFORM plt_t.ok('T12 invoice numbers contiguous',
    (SELECT array_agg(number ORDER BY number) = ARRAY['INV-' || plt_t.yy() || '-000001','INV-' || plt_t.yy() || '-000002','INV-' || plt_t.yy() || '-000003','INV-' || plt_t.yy() || '-000004','INV-' || plt_t.yy() || '-000005']
       FROM platform.invoice WHERE kind = 'invoice' AND number IS NOT NULL));
END $$;

-- T13 حق استفادهٔ مؤثر، جایگزین مستأجر، پرچم ویژگی
DO $$
DECLARE
  r record;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  -- پایه: users 5 + واحد اضافه 2؛ pos_devices 2 + افزونه 3×1
  SELECT * INTO r FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'limit.users';
  PERFORM plt_t.ok('T13 users = plan + extra units', r.limit_value = 7 AND NOT r.unlimited AND r.enforcement = 'soft' AND r.overage_pct = 10);
  SELECT * INTO r FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'limit.pos_devices';
  PERFORM plt_t.ok('T13 pos devices = plan + addon x qty', r.limit_value = 5);
  SELECT * INTO r FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'limit.invoices_per_month';
  PERFORM plt_t.ok('T13 unlimited limit', r.unlimited AND r.limit_value IS NULL);
  SELECT * INTO r FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'module.pos';
  PERFORM plt_t.ok('T13 flag enabled', r.enabled);
  PERFORM plt_t.fails('T13 override shape',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, enabled, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'module.pos', 'set', true, 3, now() + interval '30 days', 'gift for pilot customer', %L)$q$, plt_t.u('TA'), plt_t.u('SL')),
    'HK_PLT_ENTITLEMENT_SHAPE%');
  PERFORM plt_t.fails('T13 override granted by actor',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'limit.companies', 'set', 3, now() + interval '30 days', 'gift for pilot customer', %L)$q$, plt_t.u('TA'), plt_t.u('O')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T13 override at most 400 days',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'limit.companies', 'set', 3, now() + interval '500 days', 'gift for pilot customer', %L)$q$, plt_t.u('TA'), plt_t.u('SL')),
    '%tenant_entitlement_override_check%');
  INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_from, valid_to, reason, granted_by) VALUES
    (plt_t.u('TA'), 'limit.companies', 'set', 3, now() - interval '1 day', now() + interval '30 days', 'pilot customer needs three companies', plt_t.u('SL')),
    (plt_t.u('TA'), 'limit.users', 'add', 1, now() - interval '1 day', now() + interval '30 days', 'one extra seat for the accountant', plt_t.u('SL'));
  INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, enabled, valid_from, valid_to, reason, granted_by) VALUES
    (plt_t.u('TA'), 'module.pos', 'set', false, now() - interval '1 day', now() + interval '30 days', 'pos disabled during dispute', plt_t.u('SL'));
  PERFORM plt_t.ok('T13 entitlement override enqueues desired-state build (RV-PLT-19)',
    (SELECT count(*) = 3 FROM platform.job j JOIN platform.tenant_entitlement_override o ON j.dedupe_key = 'ent_override:' || o.id::text || ':set'
      WHERE o.tenant_id = plt_t.u('TA') AND j.kind = 'control.desired_state.build' AND j.concurrency_key = 'ds:' || plt_t.u('TA')::text
        AND j.payload->>'cause' = 'override'));
  PERFORM plt_t.fails('T13 overrides do not overlap',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'limit.companies', 'add', 1, now() + interval '10 days', 'another overlapping gift', %L)$q$, plt_t.u('TA'), plt_t.u('SL')),
    '%override_no_overlap%');
  PERFORM plt_t.ok('T13 override set replaces base',
    (SELECT limit_value = 3 FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'limit.companies'));
  PERFORM plt_t.ok('T13 override add accumulates',
    (SELECT limit_value = 8 FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'limit.users'));
  PERFORM plt_t.ok('T13 flag override wins',
    (SELECT enabled = false FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'module.pos'));
  PERFORM plt_t.fails('T13 overrides change only by revocation',
    format($q$UPDATE platform.tenant_entitlement_override SET limit_value = 99 WHERE tenant_id = %L AND feature_key = 'limit.companies'$q$, plt_t.u('TA')),
    'HK_PLT_IMMUTABLE_FIELD%');
  UPDATE platform.tenant_entitlement_override SET revoked_at = now(), revoked_by = plt_t.u('SL')
   WHERE tenant_id = plt_t.u('TA') AND feature_key = 'module.pos';
  PERFORM plt_t.ok('T13 revoked override ignored',
    (SELECT enabled FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'module.pos'));
  PERFORM plt_t.fails('T13 overrides never deleted', $q$DELETE FROM platform.tenant_entitlement_override$q$, '%permission denied%');
  -- پرچم ویژگی
  INSERT INTO platform.feature_flag (key, description, kind, default_on, rollout_percent, created_by) VALUES
    ('ff.new_dashboard', 'داشبورد تازه', 'release', false, 0, plt_t.u('SL')),
    ('ff.fast_sync', 'همگام‌سازی سریع', 'release', true, 0, plt_t.u('SL'));
  INSERT INTO platform.feature_flag_target (flag_key, target_kind, target_id, is_on) VALUES
    ('ff.new_dashboard', 'tenant', plt_t.u('TA')::text, true), ('ff.new_dashboard', 'plan', 'pro', false);
  PERFORM plt_t.ok('T13 tenant target wins', platform.flag_on_for_tenant('ff.new_dashboard', plt_t.u('TA'), 'pro'));
  PERFORM plt_t.ok('T13 plan target', NOT platform.flag_on_for_tenant('ff.new_dashboard', plt_t.u('TB'), 'pro'));
  PERFORM plt_t.ok('T13 default', platform.flag_on_for_tenant('ff.fast_sync', plt_t.u('TB'), NULL));
  UPDATE platform.feature_flag SET rollout_percent = 100, default_on = false WHERE key = 'ff.fast_sync';
  PERFORM plt_t.ok('T13 rollout 100%', platform.flag_on_for_tenant('ff.fast_sync', plt_t.u('TB'), NULL));
  UPDATE platform.feature_flag SET kill_switch = true WHERE key = 'ff.new_dashboard';
  PERFORM plt_t.ok('T13 kill switch beats targets', NOT platform.flag_on_for_tenant('ff.new_dashboard', plt_t.u('TA'), 'pro'));
  PERFORM plt_t.fails('T13 flag key pattern', $q$INSERT INTO platform.feature_flag (key, description, kind) VALUES ('newdash', 'x', 'release')$q$,
    '%feature_flag_key_check%');
END $$;

-- T14 کیف پول، بازپرداخت، رزرو اعتبار، کوپن
DO $$
DECLARE
  v_wa uuid;
  v_wb uuid;
  v_n int;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  SELECT id INTO v_wa FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.fails('T14 balance only via entries', format($q$UPDATE platform.wallet SET balance = 999999999 WHERE id = %L$q$, v_wa), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T14 wallets start empty',
    format($q$INSERT INTO platform.wallet (owner_kind, tenant_id, balance) VALUES ('tenant', %L, 100)$q$, plt_t.u('TE')), 'HK_PLT_DERIVED_COLUMN%');
  -- RV-PLT-02: هر نوع ردیف فقط از جریان مالکش؛ برنامه مستقیم فقط invoice_payment و adjustment می‌نویسد
  PERFORM plt_t.fails('T14 reservation entries only from credit_reservation',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'credit_reservation', -100, 0, 'direct-res-001')$q$, v_wa),
    'HK_PLT_WALLET_ENTRY_SOURCE: credit_reservation entries are written only by their owning flow%');
  PERFORM plt_t.fails('T14 commission cannot be minted into a wallet',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'commission', 1000000000000, 0, 'direct-com-001')$q$, v_wa),
    'HK_PLT_WALLET_ENTRY_SOURCE: commission entries are written only by their owning flow%');
  PERFORM plt_t.fails('T14 release without reservation',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'reservation_release', 5000000, 0, 'direct-rel-001')$q$, v_wa),
    'HK_PLT_WALLET_ENTRY_SOURCE%');
  PERFORM plt_t.fails('T14 credit-note entry only from the credit note',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key) VALUES (%L, 0, 'credit_note', 50000000, 0, %L, 'direct-cn-0001')$q$, v_wa, plt_t.u('INV1')),
    'HK_PLT_WALLET_ENTRY_SOURCE%');
  PERFORM plt_t.fails('T14 refund entry only from the refund',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'refund_out', -1, 0, 'direct-rfd-001')$q$, v_wa),
    'HK_PLT_WALLET_ENTRY_SOURCE%');
  PERFORM plt_t.fails('T14 top-up only from a verified payment',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, payment_id, idempotency_key) VALUES (%L, 0, 'topup', 1000, 0, %L, 'direct-top-001')$q$, v_wa, plt_t.u('PAY1')),
    'HK_PLT_WALLET_ENTRY_SOURCE%');
  PERFORM plt_t.fails('T14 adjustment needs approval',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'adjustment', 1000, 0, 'adj-0000001')$q$, v_wa),
    'HK_PLT_APPROVAL_REQUIRED%');
  INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id, memo, created_by_staff)
  VALUES (v_wa, 0, 'adjustment', 1000, 0, 'adj-0000001', plt_t.approve('wallet.manual_adjustment', 'wallet', v_wa, plt_t.u('F'), plt_t.u('F2'), '{"amount": 1000}'), 'goodwill', plt_t.u('F'));
  PERFORM plt_t.fails('T14 idempotent entry key',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', 5, 0, 'adj-0000001', %L)$q$,
           v_wa, plt_t.approve('wallet.manual_adjustment', 'wallet', v_wa, plt_t.u('F'), plt_t.u('F2'), '{"amount": 5}')),
    '%wallet_entry_wallet_id_idempotency_key_key%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T14 insufficient balance',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', -100000000, 0, 'big-out-001', %L)$q$,
           v_wa, plt_t.approve('wallet.manual_adjustment', 'wallet', v_wa, plt_t.u('F'), plt_t.u('F2'), '{"amount": -100000000}')),
    'HK_PLT_INSUFFICIENT_BALANCE%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  -- پرداخت صورتحساب از کیف پول
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, period_key, subtotal, vat_total, total, vat_rule_ref)
  VALUES (plt_t.u('INV7'), plt_t.u('BA_A'), plt_t.u('TA'), plt_t.jy(), 1000000, 100000, 1100000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (plt_t.u('L7'), plt_t.u('INV7'), 1, 'credit_pack', 'بستهٔ پیامک', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = plt_t.u('INV7');
  PERFORM plt_t.fails('T14 entry sign by kind',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key) VALUES (%L, 0, 'invoice_payment', 100, 0, %L, 'bad-sign-0001')$q$, v_wa, plt_t.u('INV7')),
    '%wallet_entry_sign%');
  -- RV-PLT-03: کیف پول فقط صورتحساب صادرشدهٔ پرداخت‌نشدهٔ همان مالک را می‌پردازد
  PERFORM plt_t.fails('T14 wallet cannot pay another tenant''s invoice',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key)
              VALUES (platform.wallet_for('tenant', %L), 0, 'invoice_payment', -1100000, 0, %L, 'pay-inv7-by-tc')$q$, plt_t.u('TC'), plt_t.u('INV7')),
    'HK_PLT_PAYMENT_TARGET%');
  PERFORM plt_t.fails('T14 wallet cannot pay a credit note',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key) VALUES (%L, 0, 'invoice_payment', -1, 0, %L, 'pay-cn1-00001')$q$, v_wa, plt_t.u('CN1')),
    'HK_PLT_PAYMENT_TARGET%');
  INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key) VALUES (v_wa, 0, 'invoice_payment', -1100000, 0, plt_t.u('INV7'), 'pay-inv7-0001');
  PERFORM plt_t.ok('T14 wallet pays invoice', (SELECT status = 'paid' FROM platform.invoice WHERE id = plt_t.u('INV7')));
  PERFORM plt_t.ok('T14 wallet ledger consistent', NOT EXISTS (SELECT 1 FROM platform.v_wallet_integrity)
                                                   AND (SELECT balance = 12000000 + 1000 - 1100000 FROM platform.wallet WHERE id = v_wa));
  PERFORM plt_t.ok('T14 seq gapless', (SELECT bool_and(seq = rn) FROM (SELECT seq, row_number() OVER (ORDER BY seq) AS rn
                                                                         FROM platform.wallet_entry WHERE wallet_id = v_wa) x));
  PERFORM plt_t.fails('T14 entries append-only', $q$UPDATE platform.wallet_entry SET memo = 'x'$q$, '%permission denied%');
  INSERT INTO platform.wallet (owner_kind, tenant_id, status) VALUES ('tenant', plt_t.u('TB'), 'frozen') RETURNING id INTO v_wb;
  PERFORM plt_t.fails('T14 frozen wallet cannot pay out',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'adjustment', -1, 0, 'frozen-out-01')$q$, v_wb),
    'HK_PLT_WALLET_NOT_ACTIVE%');
  PERFORM plt_t.fails('T14 tenant credit limit', format($q$UPDATE platform.wallet SET credit_limit = -1 WHERE id = %L$q$, v_wb), '%wallet_credit_limit%');

  -- بازپرداخت
  PERFORM plt_t.fails('T14 refund requester is actor',
    format($q$INSERT INTO platform.refund (wallet_id, amount, method, destination_sheba, requested_by) VALUES (%L, 1000000, 'paya', 'IR000000000000000000000009', %L)$q$, v_wa, plt_t.u('F2')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T14 paya refund needs sheba',
    format($q$INSERT INTO platform.refund (wallet_id, amount, method, requested_by) VALUES (%L, 1000000, 'paya', %L)$q$, v_wa, plt_t.u('F')),
    '%refund_check%');
  INSERT INTO platform.refund (id, wallet_id, amount, method, destination_sheba, requested_by)
  VALUES (plt_t.u('RF1'), v_wa, 1000000, 'paya', 'IR000000000000000000000009', plt_t.u('F'));
  PERFORM plt_t.fails('T14 gateway refund above refundable',
    format($q$INSERT INTO platform.refund (wallet_id, payment_id, amount, method, requested_by) VALUES (%L, %L, 20000000, 'gateway_refund', %L)$q$, v_wa, plt_t.u('PAY1'), plt_t.u('F')),
    'HK_PLT_REFUND_EXCEEDS%');
  INSERT INTO platform.refund (id, wallet_id, payment_id, amount, method, requested_by)
  VALUES (plt_t.u('RF2'), v_wa, plt_t.u('PAY1'), 2000000, 'gateway_refund', plt_t.u('F'));
  PERFORM plt_t.fails('T14 refund approval required', format($q$UPDATE platform.refund SET status = 'approved' WHERE id = %L$q$, plt_t.u('RF1')), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.refund SET status = 'approved', approval_id = plt_t.approve('refund.execute', 'refund', id, plt_t.u('F'), plt_t.u('F2'))
   WHERE id IN (plt_t.u('RF1'), plt_t.u('RF2'));
  PERFORM plt_t.fails('T14 refund content immutable', format($q$UPDATE platform.refund SET amount = 5 WHERE id = %L$q$, plt_t.u('RF1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T14 completed refund needs bank ref', format($q$UPDATE platform.refund SET status = 'completed' WHERE id = %L$q$, plt_t.u('RF1')), '%refund_check%');
  UPDATE platform.refund SET status = 'completed', bank_ref = 'PAYA-778899' WHERE id = plt_t.u('RF1');
  UPDATE platform.refund SET status = 'completed', bank_ref = 'ZP-RFD-1' WHERE id = plt_t.u('RF2');
  PERFORM plt_t.ok('T14 refunds debit wallet and mark payment',
    (SELECT balance = 12000000 + 1000 - 1100000 - 1000000 - 2000000 FROM platform.wallet WHERE id = v_wa)
    AND (SELECT state = 'partially_refunded' AND refunded_amount = 2000000 FROM platform.payment WHERE id = plt_t.u('PAY1')));
  PERFORM plt_t.fails('T14 refunded_amount derived', format($q$UPDATE platform.payment SET refunded_amount = 11000000 WHERE id = %L$q$, plt_t.u('PAY1')), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T14 completed refund final', format($q$UPDATE platform.refund SET status = 'cancelled' WHERE id = %L$q$, plt_t.u('RF1')), 'HK_PLT_INVALID_TRANSITION%');
  -- RV-PLT-10: بازپرداخت هنگام درخواست وجه را در تعهد می‌گیرد؛ همان مانده دو بار بازپرداخت یا خرج نمی‌شود
  INSERT INTO platform.refund (id, wallet_id, amount, method, destination_sheba, requested_by)
  SELECT uuidv7(), v_wa, balance, 'paya', 'IR000000000000000000000009', plt_t.u('F') FROM platform.wallet WHERE id = v_wa;
  PERFORM plt_t.fails('T14 second refund of the same balance rejected at request',
    format($q$INSERT INTO platform.refund (wallet_id, amount, method, destination_sheba, requested_by) VALUES (%L, 1, 'paya', 'IR000000000000000000000009', %L)$q$, v_wa, plt_t.u('F')),
    'HK_PLT_INSUFFICIENT_BALANCE: refund 1 exceeds the available wallet balance 0%');
  PERFORM plt_t.fails('T14 encumbered balance cannot be spent',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', -1, 0, 't14-enc-adj-1', %L)$q$,
           v_wa, plt_t.approve('wallet.manual_adjustment', 'wallet', v_wa, plt_t.u('F'), plt_t.u('F2'), '{"amount": -1}')),
    'HK_PLT_INSUFFICIENT_BALANCE%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.ok('T14 encumbrance = open refunds', platform.wallet_encumbered(v_wa) = (SELECT balance FROM platform.wallet WHERE id = v_wa));
  UPDATE platform.refund SET status = 'cancelled' WHERE wallet_id = v_wa AND status = 'requested';
  PERFORM plt_t.ok('T14 cancelled refund releases the encumbrance', platform.wallet_encumbered(v_wa) = 0);

  -- رزرو اعتبار پیامک از کیف پول
  INSERT INTO platform.service_tariff (service_key, unit_amount, valid_from, created_by) VALUES ('meter.sms_parts', 500, now() - interval '1 day', plt_t.u('F'));
  PERFORM plt_t.fails('T14 tariffs do not overlap',
    $q$INSERT INTO platform.service_tariff (service_key, unit_amount, valid_from) VALUES ('meter.sms_parts', 600, now())$q$, '%tariff_no_overlap%');
  PERFORM plt_t.fails('T14 reservation at current tariff',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (%L, 'meter.sms_parts', 0, 'reserve', 1000, 400, 0)$q$, plt_t.u('TA')),
    'HK_PLT_TARIFF_MISMATCH%');
  PERFORM plt_t.fails('T14 reservations are for meters',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (%L, 'module.pos', 0, 'reserve', 1, 1, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RESERVATION_SHAPE%');
  INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (plt_t.u('TA'), 'meter.sms_parts', 0, 'reserve', 1000, 500, 0);
  PERFORM plt_t.ok('T14 reservation debits wallet',
    (SELECT cumulative_units = 1000 AND seq = 1 FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA'))
    AND EXISTS (SELECT 1 FROM platform.wallet_entry WHERE wallet_id = v_wa AND kind = 'credit_reservation' AND amount = -500000));
  PERFORM plt_t.fails('T14 release at most unused',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (%L, 'meter.sms_parts', 0, 'release', 2000, 500, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RELEASE_EXCEEDS%');
  INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (plt_t.u('TA'), 'meter.sms_parts', 0, 'release', 100, 500, 0);
  PERFORM plt_t.ok('T14 release credits wallet', (SELECT cumulative_units = 900 FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA') AND seq = 2));

  -- کوپن
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  INSERT INTO platform.coupon (code, kind, percent_off, duration, max_redemptions, created_by) VALUES ('WELCOME50', 'percent', 50, 'once', 1, plt_t.u('SL'));
  INSERT INTO platform.coupon (code, kind, amount_off, duration, max_redemptions, per_tenant_limit, created_by) VALUES ('MINUS1000', 'amount', 1000, 'once', 10, 1, plt_t.u('SL'));
  INSERT INTO platform.coupon (code, kind, percent_off, duration, reseller_id, created_by) VALUES ('RONE10', 'percent', 10, 'once', plt_t.u('R1'), plt_t.u('SL'));
  INSERT INTO platform.coupon (code, kind, percent_off, duration, first_purchase_only, created_by) VALUES ('FIRST20', 'percent', 20, 'once', true, plt_t.u('SL'));
  PERFORM plt_t.fails('T14 coupon shape', $q$INSERT INTO platform.coupon (code, kind, percent_off, amount_off, duration) VALUES ('BADSHAPE', 'percent', 10, 100, 'once')$q$, '%coupon_check%');
  PERFORM plt_t.fails('T14 repeating needs periods', $q$INSERT INTO platform.coupon (code, kind, percent_off, duration) VALUES ('BADREPEAT', 'percent', 10, 'repeating')$q$, '%coupon_check%');
  INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, plt_t.u('TB'), plt_t.u('INV8') FROM platform.coupon WHERE code = 'WELCOME50';
  PERFORM plt_t.ok('T14 redemption counted', (SELECT redemptions_count = 1 FROM platform.coupon WHERE code = 'WELCOME50'));
  PERFORM plt_t.fails('T14 coupon cap', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'WELCOME50'$q$, plt_t.u('TA'), plt_t.u('INV9')),
    'HK_PLT_COUPON_EXHAUSTED%');
  INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, plt_t.u('TB'), plt_t.u('INV8') FROM platform.coupon WHERE code = 'MINUS1000';
  PERFORM plt_t.fails('T14 coupon per tenant', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'MINUS1000'$q$, plt_t.u('TB'), plt_t.u('INV6')),
    'HK_PLT_COUPON_PER_TENANT%');
  PERFORM plt_t.fails('T14 reseller coupon for other reseller''s tenant', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'RONE10'$q$, plt_t.u('TB'), plt_t.u('INV6')),
    'HK_PLT_COUPON_INVALID%');
  PERFORM plt_t.fails('T14 first purchase only', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'FIRST20'$q$, plt_t.u('TA'), plt_t.u('INV9')),
    'HK_PLT_COUPON_INVALID%');
  PERFORM plt_t.fails('T14 coupons apply to drafts', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'RONE10'$q$, plt_t.u('TA'), plt_t.u('INV7')),
    'HK_PLT_COUPON_INVALID%');
  PERFORM plt_t.fails('T14 redemption count derived', $q$UPDATE platform.coupon SET redemptions_count = 0 WHERE code = 'WELCOME50'$q$, 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T14 coupon terms immutable', $q$UPDATE platform.coupon SET percent_off = 90 WHERE code = 'RONE10'$q$, 'HK_PLT_IMMUTABLE_FIELD%');
  UPDATE platform.coupon SET status = 'disabled' WHERE code = 'RONE10';
  PERFORM plt_t.fails('T14 disabled coupon', format($q$INSERT INTO platform.coupon_redemption (coupon_id, tenant_id, invoice_id) SELECT id, %L, %L FROM platform.coupon WHERE code = 'RONE10'$q$, plt_t.u('TA'), plt_t.u('INV9')),
    'HK_PLT_COUPON_INVALID%');
END $$;

-- T14c (RV-PLT-15) یادداشت اعتباری نخست ماندهٔ پرداخت‌نشدهٔ صورتحساب اصلی را می‌بندد؛ فقط بخشِ پرداخت‌شده به کیف پول برمی‌گردد،
-- و اعتبار کامل دورهٔ در انتظار را باطل می‌کند (نه فعال)
DO $$
DECLARE
  v_wa uuid; v_before numeric;
  v_i1 uuid := uuidv7(); v_l1 uuid := uuidv7(); v_c1 uuid := uuidv7();
  v_i2 uuid := uuidv7(); v_l2 uuid := uuidv7(); v_c2 uuid := uuidv7();
  v_term uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  SELECT id, balance INTO v_wa, v_before FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  -- ۱) صورتحساب پرداخت‌نشده با دورهٔ در انتظار، اعتبار کامل
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, subtotal, vat_total, total, vat_rule_ref)
  VALUES (v_i1, plt_t.u('BA_A'), plt_t.u('TA'), 1000000, 100000, 1100000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_l1, v_i1, 1, 'subscription', plt_t.u('PV1'), 'اشتراک', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_i1;
  INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, invoice_id)
  VALUES (plt_t.u('SUB_A'), 'paid', current_date + 600, current_date + 630, v_i1) RETURNING id INTO v_term;
  INSERT INTO platform.invoice (id, kind, billing_account_id, tenant_id, original_invoice_id, subtotal, vat_total, total)
  VALUES (v_c1, 'credit_note', plt_t.u('BA_A'), plt_t.u('TA'), v_i1, 1000000, 100000, 1100000);
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_c1, 1, 'subscription', v_l1, 'ابطال اشتراک', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_c1;
  PERFORM plt_t.ok('T14c credit note closes the unpaid original, not the wallet',
    (SELECT paid_amount = total FROM platform.invoice WHERE id = v_i1)
    AND NOT EXISTS (SELECT 1 FROM platform.v_invoice_outstanding o WHERE o.invoice_id = v_i1)
    AND (SELECT balance = v_before FROM platform.wallet WHERE id = v_wa)
    AND NOT EXISTS (SELECT 1 FROM platform.wallet_entry WHERE invoice_id = v_c1)
    AND EXISTS (SELECT 1 FROM platform.invoice_settlement WHERE credit_note_id = v_c1 AND invoice_id = v_i1 AND amount = 1100000));
  PERFORM plt_t.ok('T14c fully credited invoice never activates its pending term', (SELECT status = 'void' FROM platform.subscription_term WHERE id = v_term));
  -- ۲) صورتحساب بخشی پرداخت‌شده، اعتبار کامل: مانده بسته و فقط بخش پرداخت‌شده به کیف پول
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, subtotal, vat_total, total, vat_rule_ref)
  VALUES (v_i2, plt_t.u('BA_A'), plt_t.u('TA'), 1000000, 100000, 1100000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_l2, v_i2, 1, 'service', plt_t.u('PV4'), 'خدمت', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_i2;
  INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key) VALUES (v_wa, 0, 'invoice_payment', -100000, 0, v_i2, 't14c-partial-1');
  INSERT INTO platform.invoice (id, kind, billing_account_id, tenant_id, original_invoice_id, subtotal, vat_total, total)
  VALUES (v_c2, 'credit_note', plt_t.u('BA_A'), plt_t.u('TA'), v_i2, 1000000, 100000, 1100000);
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_c2, 1, 'service', v_l2, 'ابطال خدمت', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_c2;
  PERFORM plt_t.ok('T14c only the paid part returns to the wallet',
    (SELECT balance = v_before FROM platform.wallet WHERE id = v_wa)
    AND (SELECT amount = 100000 FROM platform.wallet_entry WHERE invoice_id = v_c2 AND kind = 'credit_note')
    AND (SELECT paid_amount = total FROM platform.invoice WHERE id = v_i2));
  PERFORM plt_t.fails('T14c one settlement per credit note',
    format($q$INSERT INTO platform.invoice_settlement (invoice_id, source_kind, credit_note_id, amount) VALUES (%L, 'credit_note', %L, 1)$q$, v_i2, v_c2),
    '%invoice_settlement_one_per_credit_note%');
  PERFORM plt_t.ok('T14c wallet ledger consistent', NOT EXISTS (SELECT 1 FROM platform.v_wallet_integrity));
  -- RV-PLT-05: مسیر موفق ملت: verify ← settling (بدون اثر) ← settle موفق ← verified و شارژ کیف پول
  SELECT balance INTO v_before FROM platform.wallet WHERE id = v_wa;
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, tenant_id, purpose, wallet_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
  VALUES (v_i1, 'tenant', plt_t.u('BA_A'), plt_t.u('TA'), 'wallet_topup', v_wa, 'gateway', plt_t.u('GW2'), 'mellat', 'ORD-MELLAT-OK', 500000, 500000, 'IRR', now() + interval '30 minutes');
  UPDATE platform.payment SET state = 'redirected', provider_ref = 'MELLAT-REF-2' WHERE id = v_i1;
  UPDATE platform.payment SET state = 'callback_received' WHERE id = v_i1;
  UPDATE platform.payment SET state = 'settling', verified_amount = 500000, provider_txn_ref = 'M-SALE-2' WHERE id = v_i1;
  PERFORM plt_t.ok('T14c Mellat top-up not credited before settle', (SELECT balance = v_before FROM platform.wallet WHERE id = v_wa));
  UPDATE platform.payment SET state = 'verified', last_response_code = '0' WHERE id = v_i1;
  PERFORM plt_t.ok('T14c Mellat top-up credited after settle',
    (SELECT balance = v_before + 500000 FROM platform.wallet WHERE id = v_wa)
    AND (SELECT settled_at IS NOT NULL AND verified_at IS NOT NULL FROM platform.payment WHERE id = v_i1));
END $$;

-- T15 همگام‌سازی با مستأجر خانه و یادآور
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.ok('T15 one house-sync row per issued document',
    (SELECT count(*) FROM platform.house_sync WHERE doc_type IN ('invoice','credit_note'))
    = (SELECT count(*) FROM platform.invoice WHERE status <> 'draft'));
  PERFORM plt_t.fails('T15 pending -> confirmed', format($q$UPDATE platform.house_sync SET status = 'confirmed', house_ref = 'X' WHERE doc_id = %L$q$, plt_t.u('INV1')),
    'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.house_sync SET status = 'sent', attempts = 1 WHERE doc_id = plt_t.u('INV1');
  PERFORM plt_t.fails('T15 confirmed needs house ref', format($q$UPDATE platform.house_sync SET status = 'confirmed' WHERE doc_id = %L$q$, plt_t.u('INV1')),
    '%house_sync_check%');
  UPDATE platform.house_sync SET status = 'confirmed', house_ref = 'sales.invoice:0193f0', moadian_status = 'accepted',
         moadian_taxid = 'A11111111111111111111A' WHERE doc_id = plt_t.u('INV1');
  PERFORM plt_t.fails('T15 house ref set once', format($q$UPDATE platform.house_sync SET house_ref = 'other' WHERE doc_id = %L$q$, plt_t.u('INV1')),
    'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T15 house sync kept', $q$DELETE FROM platform.house_sync$q$, '%permission denied%');
  INSERT INTO platform.reminder (subject_type, subject_id, tenant_id, kind, anchor_date, channel, scheduled_for)
  VALUES ('subscription', plt_t.u('SUB_A'), plt_t.u('TA'), 'renewal_7d', current_date + 30, 'sms', now() + interval '23 days');
  PERFORM plt_t.fails('T15 reminder at most once',
    format($q$INSERT INTO platform.reminder (subject_type, subject_id, tenant_id, kind, anchor_date, channel, scheduled_for) VALUES ('subscription', %L, %L, 'renewal_7d', current_date + 30, 'sms', now())$q$,
           plt_t.u('SUB_A'), plt_t.u('TA')),
    '%reminder_once%');
END $$;

-- T16 نمایندگان: قلمرو، قاعدهٔ کمیسیون، تعهد کمیسیون، تسویه، سهمیهٔ لایسنس
DO $$
DECLARE
  v_rule_tier uuid;
  v_rule_res uuid;
  v_ce uuid;
  v_w uuid;
  v_inv uuid := uuidv7();
  v_line uuid := uuidv7();
  v_pay uuid := uuidv7();
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T16 active reseller needs contract',
    $q$INSERT INTO platform.reseller (code, legal_name, person_type, national_id, kinds, tier_code, status, referral_code) VALUES ('R-BAD', 'x', 'natural', '0012345678', '{sales}', 'gold', 'active', 'rbad')$q$,
    '%reseller_active_has_contract%');
  PERFORM plt_t.fails('T16 reseller user active needs MFA',
    format($q$INSERT INTO platform.reseller_user (reseller_id, oidc_subject, display_name, mobile, role, status) VALUES (%L, 'kc-x', 'x', '09120000009', 'reseller_agent', 'active')$q$, plt_t.u('R1')),
    '%reseller_user_active_requires_mfa%');
  INSERT INTO platform.reseller_territory (reseller_id, province_code, city_code, exclusive, valid_from) VALUES (plt_t.u('R1'), 'THR', '01', true, '2026-01-01');
  PERFORM plt_t.fails('T16 exclusive territory overlap',
    format($q$INSERT INTO platform.reseller_territory (reseller_id, province_code, city_code, exclusive, valid_from) VALUES (%L, 'THR', '01', true, '2026-06-01')$q$, plt_t.u('R2')),
    '%reseller_territory_exclusive%');
  PERFORM plt_t.fails('T16 province exclusivity vs city exclusivity',
    format($q$INSERT INTO platform.reseller_territory (reseller_id, province_code, exclusive, valid_from) VALUES (%L, 'THR', true, '2026-06-01')$q$, plt_t.u('R2')),
    'HK_PLT_TERRITORY_CONFLICT%');
  INSERT INTO platform.reseller_territory (reseller_id, province_code, city_code, exclusive, valid_from) VALUES (plt_t.u('R2'), 'THR', '01', false, '2026-06-01');
  INSERT INTO platform.reseller_territory (reseller_id, province_code, exclusive, valid_from) VALUES (plt_t.u('R2'), 'ESF', true, '2026-01-01');

  INSERT INTO platform.commission_rule (scope, tier_code, event, rate_pct, valid_from, created_by) VALUES
    ('tier', 'gold', 'first_sale', 20, '2026-01-01', plt_t.u('A')), ('tier', 'gold', 'renewal', 10, '2026-01-01', plt_t.u('A')),
    ('tier', 'gold', 'addon', 10, '2026-01-01', plt_t.u('A'));
  SELECT id INTO v_rule_tier FROM platform.commission_rule WHERE tier_code = 'gold' AND event = 'first_sale';
  INSERT INTO platform.commission_rule (scope, reseller_id, product_code, event, rate_pct, valid_from, created_by)
  VALUES ('reseller', plt_t.u('R1'), 'pro', 'first_sale', 25, '2026-01-01', plt_t.u('A')) RETURNING id INTO v_rule_res;
  PERFORM plt_t.fails('T16 commission rules do not overlap',
    $q$INSERT INTO platform.commission_rule (scope, tier_code, event, rate_pct, valid_from) VALUES ('tier', 'gold', 'first_sale', 30, '2026-06-01')$q$,
    '%commission_rule_no_overlap%');
  PERFORM plt_t.fails('T16 commission rule immutable', format($q$UPDATE platform.commission_rule SET rate_pct = 50 WHERE id = %L$q$, v_rule_tier), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T16 close only from today', format($q$UPDATE platform.commission_rule SET valid_to = current_date - 1 WHERE id = %L$q$, v_rule_tier), 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.ok('T16 most specific rule chosen', platform.commission_rule_for(plt_t.u('R1'), 'first_sale', 'pro', current_date) = v_rule_res
                                                    AND platform.commission_rule_for(plt_t.u('R1'), 'first_sale', 'extra_pos', current_date) = v_rule_tier);
  PERFORM plt_t.fails('T16 accrual must use applicable rule',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R1'), plt_t.u('INV1'), plt_t.u('L1'), v_rule_tier),
    'HK_PLT_COMMISSION_RULE%');
  PERFORM plt_t.fails('T16 accrual on unpaid invoice',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R1'), plt_t.u('INV2'), plt_t.u('L2'), v_rule_tier),
    'HK_PLT_COMMISSION_BASIS%');
  PERFORM plt_t.fails('T16 accrual for unattributed reseller',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R2'), plt_t.u('INV1'), plt_t.u('L1'), v_rule_res),
    'HK_PLT_COMMISSION_BASIS%');
  INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount)
  VALUES (plt_t.u('R1'), 'first_sale', plt_t.u('INV1'), plt_t.u('L1'), v_rule_res, 0, 0, 1) RETURNING id INTO v_ce;
  PERFORM plt_t.ok('T16 accrual = trunc(net x rate)', (SELECT amount = 2500000 AND basis_amount = 10000000 AND rate_pct = 25 FROM platform.commission_entry WHERE id = v_ce));
  SELECT id INTO v_w FROM platform.wallet WHERE reseller_id = plt_t.u('R1');
  PERFORM plt_t.ok('T16 accrual credits reseller wallet', (SELECT balance = 2500000 FROM platform.wallet WHERE id = v_w));
  PERFORM plt_t.fails('T16 one accrual per line',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R1'), plt_t.u('INV1'), plt_t.u('L1'), v_rule_res),
    '%commission_one_accrual_per_line%');
  PERFORM plt_t.fails('T16 reversal above original',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (%L, 'reversal', %L, -3000000)$q$, plt_t.u('R1'), v_ce),
    'HK_PLT_COMMISSION_REVERSAL%');
  INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (plt_t.u('R1'), 'reversal', v_ce, -1000000);
  INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (plt_t.u('R1'), 'reversal', v_ce, -1500000);
  PERFORM plt_t.fails('T16 total reversals bounded',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (%L, 'reversal', %L, -1)$q$, plt_t.u('R1'), v_ce),
    'HK_PLT_COMMISSION_REVERSAL%');
  PERFORM plt_t.fails('T16 reversal must be negative',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (%L, 'reversal', %L, 5)$q$, plt_t.u('R1'), v_ce),
    '%commission_entry_check%');
  PERFORM plt_t.fails('T16 adjustment needs approval',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, amount, reason) VALUES (%L, 'adjustment', 4000000, 'manual bonus for Q3 targets')$q$, plt_t.u('R1')),
    'HK_PLT_APPROVAL_REQUIRED%');
  INSERT INTO platform.commission_entry (reseller_id, event, amount, reason, approval_id)
  VALUES (plt_t.u('R1'), 'adjustment', 4000000, 'manual bonus for Q3 targets', plt_t.approve('commission.adjustment', 'reseller', plt_t.u('R1'), plt_t.u('A'), plt_t.u('F'), '{"amount": 4000000}'));
  PERFORM plt_t.ok('T16 reseller wallet = net commissions', (SELECT balance = 4000000 FROM platform.wallet WHERE id = v_w));
  PERFORM plt_t.fails('T16 commission entries append-only', $q$UPDATE platform.commission_entry SET reason = 'x'$q$, '%permission denied%');

  -- تسویه
  PERFORM plt_t.fails('T16 payout wallet must be reseller''s',
    format($q$INSERT INTO platform.payout (reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id) VALUES (%L, %L, 1, 'IR000000000000000000000001', 'staff', %L)$q$,
           plt_t.u('R2'), v_w, plt_t.u('A')),
    'HK_PLT_PAYOUT_WALLET%');
  INSERT INTO platform.payout (id, reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id) VALUES
    (plt_t.u('PO1'), plt_t.u('R1'), v_w, 5000000, 'IR000000000000000000000001', 'staff', plt_t.u('A')),
    (plt_t.u('PO2'), plt_t.u('R1'), v_w, 3000000, 'IR000000000000000000000001', 'staff', plt_t.u('A'));
  PERFORM plt_t.fails('T16 payout above balance', format($q$UPDATE platform.payout SET status = 'submitted' WHERE id = %L$q$, plt_t.u('PO1')), 'HK_PLT_INSUFFICIENT_BALANCE%');
  UPDATE platform.payout SET status = 'submitted' WHERE id = plt_t.u('PO2');
  PERFORM plt_t.fails('T16 pending payouts reserve balance',
    format($q$UPDATE platform.payout SET status = 'submitted', amount = 2000000 WHERE id = %L$q$, plt_t.u('PO1')), 'HK_PLT_INSUFFICIENT_BALANCE%');
  PERFORM plt_t.fails('T16 submitted payout frozen', format($q$UPDATE platform.payout SET amount = 1 WHERE id = %L$q$, plt_t.u('PO2')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T16 payout approval required', format($q$UPDATE platform.payout SET status = 'approved' WHERE id = %L$q$, plt_t.u('PO2')), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.payout SET status = 'approved', approval_id = plt_t.approve('payout.approve', 'payout', plt_t.u('PO2'), plt_t.u('A'), plt_t.u('F'),
                                                                               (SELECT to_jsonb(p) FROM platform.payout p WHERE p.id = plt_t.u('PO2'))) WHERE id = plt_t.u('PO2');
  PERFORM plt_t.fails('T16 taxpayer reseller e-invoice before paying',
    format($q$UPDATE platform.payout SET status = 'paid', bank_ref = 'SATNA-1' WHERE id = %L$q$, plt_t.u('PO2')), 'HK_PLT_PAYOUT_TAX_INVOICE%');
  UPDATE platform.payout SET status = 'paid', bank_ref = 'SATNA-1', reseller_invoice_taxid = 'B22222222222222222222B' WHERE id = plt_t.u('PO2');
  PERFORM plt_t.ok('T16 payout debits wallet once', (SELECT balance = 1000000 FROM platform.wallet WHERE id = v_w)
                                                  AND (SELECT wallet_entry_id IS NOT NULL AND paid_at IS NOT NULL FROM platform.payout WHERE id = plt_t.u('PO2')));
  UPDATE platform.payout SET status = 'cancelled' WHERE id = plt_t.u('PO1');
  PERFORM plt_t.fails('T16 paid payout final', format($q$UPDATE platform.payout SET status = 'failed', failure_reason = 'x' WHERE id = %L$q$, plt_t.u('PO2')), 'HK_PLT_INVALID_TRANSITION%');
  -- بازپس‌گیری کمیسیون پس از تسویه می‌تواند کیف پول نماینده را منفی کند (بدهی به پلتفرم)
  -- RV-PLT-16: رویداد از نوع سطر مشتق می‌شود؛ سطر افزونه با نرخ «نخستین فروش» تعهد نمی‌شود، بستهٔ اعتبار کمیسیون ندارد
  PERFORM plt_t.fails('T16 commission event is derived from the line kind',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R1'), plt_t.u('INV4'), plt_t.u('L4'), platform.commission_rule_for(plt_t.u('R1'), 'first_sale', 'extra_pos', current_date)),
    'HK_PLT_COMMISSION_RULE: event for this line is addon, not first_sale%');
  PERFORM plt_t.fails('T16 credit_pack lines earn no commission',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount) VALUES (%L, 'first_sale', %L, %L, %L, 0, 0, 1)$q$,
           plt_t.u('R1'), plt_t.u('INV7'), plt_t.u('L7'), v_rule_tier),
    'HK_PLT_COMMISSION_BASIS: credit_pack lines earn no commission%');
  PERFORM plt_t.ok('T16 event derivation',
    platform.commission_event_for(plt_t.u('L1')) = 'first_sale' AND platform.commission_event_for(plt_t.u('L4')) = 'addon'
    AND platform.commission_event_for(plt_t.u('L7')) IS NULL);
  INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount)
  VALUES (plt_t.u('R1'), 'addon', plt_t.u('INV4'), plt_t.u('L4'), platform.commission_rule_for(plt_t.u('R1'), 'addon', 'extra_pos', current_date), 0, 0, 1)
  RETURNING id INTO v_ce;
  PERFORM plt_t.ok('T16 addon accrual 10%', (SELECT amount = 600000 FROM platform.commission_entry WHERE id = v_ce));
  INSERT INTO platform.payout (id, reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id)
  VALUES (plt_t.u('U1'), plt_t.u('R1'), v_w, 1600000, 'IR000000000000000000000001', 'staff', plt_t.u('A'));
  UPDATE platform.payout SET status = 'submitted' WHERE id = plt_t.u('U1');
  UPDATE platform.payout SET status = 'approved', approval_id = plt_t.approve('payout.approve', 'payout', plt_t.u('U1'), plt_t.u('A'), plt_t.u('F'),
                                                                               (SELECT to_jsonb(p) FROM platform.payout p WHERE p.id = plt_t.u('U1'))) WHERE id = plt_t.u('U1');
  UPDATE platform.payout SET status = 'paid', bank_ref = 'SATNA-2', reseller_invoice_taxid = 'B33333333333333333333B' WHERE id = plt_t.u('U1');
  INSERT INTO platform.commission_entry (reseller_id, event, reverses_entry_id, amount) VALUES (plt_t.u('R1'), 'reversal', v_ce, -600000);
  PERFORM plt_t.ok('T16 clawback leaves reseller debt', (SELECT balance = -600000 FROM platform.wallet WHERE id = v_w));
  -- RV-PLT-09: کف مانده فقط برای برداشت است؛ تعهد کمیسیون تازه و شارژ تأییدشده بدهی نماینده را کم می‌کنند
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, subtotal, vat_total, total, vat_rule_ref)
  VALUES (v_inv, plt_t.u('BA_A'), plt_t.u('TA'), 1000000, 100000, 1100000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_line, v_inv, 1, 'addon', plt_t.u('PV2'), 'صندوق اضافه', '2710000138624', 1, 1000000, 1000000, 10, 100000, 1100000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_inv;
  INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, invoice_id, idempotency_key)
  SELECT id, 0, 'invoice_payment', -1100000, 0, v_inv, 't16-pay-addon-1' FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  INSERT INTO platform.commission_entry (reseller_id, event, invoice_id, invoice_line_id, rule_id, basis_amount, rate_pct, amount)
  VALUES (plt_t.u('R1'), 'addon', v_inv, v_line, platform.commission_rule_for(plt_t.u('R1'), 'addon', 'extra_pos', current_date), 0, 0, 1);
  PERFORM plt_t.ok('T16 accrual after clawback reduces debt', (SELECT balance = -500000 FROM platform.wallet WHERE id = v_w));
  PERFORM plt_t.as_staff(plt_t.u('F'));
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, reseller_id, purpose, wallet_id, method, order_id, amount, api_amount, api_amount_unit, expires_at)
  VALUES (v_pay, 'reseller', plt_t.u('BA_R1'), plt_t.u('R1'), 'wallet_topup', v_w, 'bank_transfer', 'ORD-R1-TOPUP-1', 200000, 200000, 'IRR', now() + interval '1 day');
  UPDATE platform.payment SET state = 'verified', verified_amount = 200000, bank_ref = 'BT-R1-1' WHERE id = v_pay;
  PERFORM plt_t.ok('T16 reseller top-up while in debt is recorded', (SELECT balance = -300000 FROM platform.wallet WHERE id = v_w));
  PERFORM plt_t.fails('T16 indebted reseller cannot be paid out',
    format($q$INSERT INTO platform.payout (reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id, status) VALUES (%L, %L, 1, 'IR000000000000000000000001', 'staff', %L, 'draft');
              UPDATE platform.payout SET status = 'submitted' WHERE reseller_id = %L AND status = 'draft' AND amount = 1$q$, plt_t.u('R1'), v_w, plt_t.u('A'), plt_t.u('R1')),
    'HK_PLT_INSUFFICIENT_BALANCE%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.ok('T16 reseller wallet consistent', NOT EXISTS (SELECT 1 FROM platform.v_wallet_integrity));
  -- سهمیهٔ لایسنس
  PERFORM plt_t.fails('T16 quota purchase needs paid reseller invoice',
    format($q$INSERT INTO platform.reseller_quota_entry (reseller_id, product_code, seq, kind, delta, balance_after, invoice_id) VALUES (%L, 'onprem_pro', 0, 'purchase', 5, 0, %L)$q$, plt_t.u('R1'), plt_t.u('INV1')),
    'HK_PLT_QUOTA_SHAPE%');
  PERFORM plt_t.fails('T16 quota per license product',
    format($q$INSERT INTO platform.reseller_quota_entry (reseller_id, product_code, seq, kind, delta, balance_after, approval_id) VALUES (%L, 'pro', 0, 'adjustment', 5, 0, %L)$q$, plt_t.u('R1'), plt_t.u('PO2')),
    'HK_PLT_QUOTA_SHAPE%');
  INSERT INTO platform.reseller_quota_entry (reseller_id, product_code, seq, kind, delta, balance_after, approval_id)
  VALUES (plt_t.u('R1'), 'onprem_pro', 0, 'adjustment', 2, 0, plt_t.approve('reseller.quota_adjustment', 'reseller', plt_t.u('R1'), plt_t.u('F'), plt_t.u('A'),
                                                                              '{"product_code": "onprem_pro", "delta": 2}'));
  PERFORM plt_t.ok('T16 quota balance', (SELECT balance_after = 2 AND seq = 1 FROM platform.reseller_quota_entry WHERE reseller_id = plt_t.u('R1')));
  PERFORM plt_t.fails('T16 quota never negative',
    format($q$INSERT INTO platform.reseller_quota_entry (reseller_id, product_code, seq, kind, delta, balance_after, approval_id) VALUES (%L, 'onprem_pro', 0, 'adjustment', -3, 0, %L)$q$,
           plt_t.u('R1'), plt_t.approve('reseller.quota_adjustment', 'reseller', plt_t.u('R1'), plt_t.u('F'), plt_t.u('A'),
                                        '{"product_code": "onprem_pro", "delta": -3}')),
    'HK_PLT_QUOTA_EXHAUSTED%');
END $$;

-- T16b (RV-PLT-10) دو ارسال هم‌زمان تسویه از یک مانده: دومی پشت قفل کیف پول منتظر می‌ماند و پس از commit اولی رد می‌شود
RESET ROLE;
INSERT INTO plt_t.ids (name, id) VALUES ('PR1', '70000000-0000-7000-8000-00000000810a'), ('PR2', '70000000-0000-7000-8000-00000000810b');
SET ROLE hk_platform_app;
DO $$
DECLARE v_w uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  SELECT id INTO v_w FROM platform.wallet WHERE reseller_id = plt_t.u('R1');
  INSERT INTO platform.commission_entry (reseller_id, event, amount, reason, approval_id)
  VALUES (plt_t.u('R1'), 'adjustment', 2000000, 'settle Q4 bonus for the race test', plt_t.approve('commission.adjustment', 'reseller', plt_t.u('R1'), plt_t.u('A'), plt_t.u('F'), '{"amount": 2000000}'));
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.payout (id, reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id) VALUES
    (plt_t.u('PR1'), plt_t.u('R1'), v_w, 1000000, 'IR000000000000000000000001', 'staff', plt_t.u('A')),
    (plt_t.u('PR2'), plt_t.u('R1'), v_w, 1000000, 'IR000000000000000000000001', 'staff', plt_t.u('A'));
  PERFORM plt_t.ok('T16b balance 1700000', (SELECT balance = 1700000 FROM platform.wallet WHERE id = v_w));
END $$;
RESET ROLE;
SELECT plt_t.dblink_connect('po1', format('dbname=%s port=%s user=postgres', current_database(), current_setting('port'))) \gset
SELECT plt_t.dblink_connect('po2', format('dbname=%s port=%s user=postgres', current_database(), current_setting('port'))) \gset
SELECT plt_t.dblink_exec('po1', 'BEGIN') \gset
SELECT plt_t.dblink_exec('po1', 'SET LOCAL ROLE hk_platform_app') \gset
SELECT plt_t.dblink_exec('po1', format($q$UPDATE platform.payout SET status = 'submitted' WHERE id = %L$q$, plt_t.u('PR1'))) \gset
SELECT plt_t.dblink_exec('po2', 'BEGIN') \gset
SELECT plt_t.dblink_exec('po2', 'SET LOCAL ROLE hk_platform_app') \gset
SELECT plt_t.dblink_send_query('po2', format($q$UPDATE platform.payout SET status = 'submitted' WHERE id = %L$q$, plt_t.u('PR2'))) \gset
SELECT pg_sleep(0.5) \gset
SELECT plt_t.ok('T16b second payout submission waits on the wallet lock', plt_t.dblink_is_busy('po2') = 1) \gset
SELECT plt_t.dblink_exec('po1', 'COMMIT') \gset
SELECT count(*) AS po2_rows FROM plt_t.dblink_get_result('po2', false) AS t(x text) \gset
SELECT plt_t.ok('T16b concurrent payout over the same balance is rejected', plt_t.dblink_error_message('po2') LIKE '%HK_PLT_INSUFFICIENT_BALANCE%') \gset
SELECT count(*) AS po2_drain FROM plt_t.dblink_get_result('po2', false) AS t(x text) \gset
SELECT plt_t.dblink_exec('po2', 'ROLLBACK') \gset
SELECT plt_t.dblink_disconnect('po1') \gset
SELECT plt_t.dblink_disconnect('po2') \gset
SET ROLE hk_platform_app;
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.ok('T16b one payout submitted, the other still draft',
    (SELECT status = 'submitted' FROM platform.payout WHERE id = plt_t.u('PR1')) AND (SELECT status = 'draft' FROM platform.payout WHERE id = plt_t.u('PR2')));
  UPDATE platform.payout SET status = 'cancelled' WHERE id IN (plt_t.u('PR1'), plt_t.u('PR2'));
END $$;

-- T17 سفارش خدمت (مهاجرت همراه، نصب On-prem)
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T17 assisted migration names the source',
    format($q$INSERT INTO platform.service_order (tenant_id, kind, number) VALUES (%L, 'assisted_migration', 'x')$q$, plt_t.u('TA')),
    '%service_order_check%');
  INSERT INTO platform.service_order (id, tenant_id, kind, product_version_id, source_system, number, created_by)
  VALUES (plt_t.u('SO1'), plt_t.u('TA'), 'assisted_migration', plt_t.u('PV4'), 'holoo', 'placeholder', plt_t.u('A'));
  PERFORM plt_t.ok('T17 service order numbered', (SELECT number = 'SO-000001' FROM platform.service_order WHERE id = plt_t.u('SO1')));
  PERFORM plt_t.fails('T17 unqualified reseller',
    format($q$UPDATE platform.service_order SET assignee_kind = 'reseller', assignee_reseller_id = %L WHERE id = %L$q$, plt_t.u('R2'), plt_t.u('SO1')),
    'HK_PLT_RESELLER_NOT_QUALIFIED%');
  UPDATE platform.service_order SET assignee_kind = 'reseller', assignee_reseller_id = plt_t.u('R1') WHERE id = plt_t.u('SO1');
  PERFORM plt_t.fails('T17 skip states', format($q$UPDATE platform.service_order SET status = 'in_progress' WHERE id = %L$q$, plt_t.u('SO1')), 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T17 quote needs price', format($q$UPDATE platform.service_order SET status = 'quoted' WHERE id = %L$q$, plt_t.u('SO1')), 'HK_PLT_SERVICE_ORDER_QUOTE%');
  UPDATE platform.service_order SET status = 'quoted', quote_amount = 30000000 WHERE id = plt_t.u('SO1');
  UPDATE platform.service_order SET status = 'accepted' WHERE id = plt_t.u('SO1');
  UPDATE platform.service_order SET status = 'scheduled' WHERE id = plt_t.u('SO1');
  PERFORM plt_t.fails('T17 work needs tenant consent', format($q$UPDATE platform.service_order SET status = 'in_progress' WHERE id = %L$q$, plt_t.u('SO1')),
    '%service_order_consent%');
  UPDATE platform.service_order SET status = 'in_progress', consent_ref = plt_t.u('G1') WHERE id = plt_t.u('SO1');
  PERFORM plt_t.fails('T17 identity immutable', format($q$UPDATE platform.service_order SET kind = 'training' WHERE id = %L$q$, plt_t.u('SO1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T17 never deleted', $q$DELETE FROM platform.service_order$q$, '%permission denied%');
END $$;

-- T18 سنجش مصرف و uplink (نقش ingest)
RESET ROLE;
SET ROLE hk_platform_ingest;
DO $$
BEGIN
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (plt_t.u('UB1'), 'cell', 'cell-02', plt_t.u('TA'), 'usage', 6, plt_t.h('ub1'));
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (plt_t.u('UB1'), 'cell', 'cell-02', plt_t.u('TA'), 'usage', 6, plt_t.h('ub1')) ON CONFLICT (batch_id) DO NOTHING;
  PERFORM plt_t.ok('T18 duplicate batch is a no-op', (SELECT count(*) = 1 FROM platform.uplink_batch WHERE batch_id = plt_t.u('UB1')));
  -- دستهٔ سلولی دوم (cell-01: مستأجر TB و سلامت cell-01)
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (plt_t.u('UB3'), 'cell', 'cell-01', NULL, 'events', 3, plt_t.h('ub3'));
  -- RV-X4-02: فرستنده باید مالک مستأجر اعلام‌شده باشد
  PERFORM plt_t.fails('T18 batch tenant must be owned by the sending cell',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256) VALUES (gen_random_uuid(), 'cell', 'cell-01', %L, 'usage', 1, plt_t.h('x1'))$q$, plt_t.u('TA')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM plt_t.fails('T18 unknown uplink source',
    $q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, kind, item_count, payload_sha256) VALUES (gen_random_uuid(), 'cell', 'cell-zz', 'usage', 1, plt_t.h('x2'))$q$,
    'HK_PLT_UPLINK_FOREIGN_SOURCE%');
  PERFORM plt_t.fails('T18 ingest writes are bound to a batch',
    format($q$INSERT INTO platform.moadian_tenant_stat (tenant_id, day, batch_id) VALUES (%L, current_date - 3, NULL)$q$, plt_t.u('TA')),
    'HK_PLT_UPLINK_BATCH_REQUIRED%');
  PERFORM plt_t.fails('T18 a cell cannot write another cell''s tenant',
    format($q$INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES (%L, gen_random_uuid(), 'meter.sms_parts', 999, now(), current_date, %L)$q$,
           plt_t.u('TA'), plt_t.u('UB3')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB1')::text, true);
  PERFORM plt_t.fails('T18 same batch id with other payload',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256) VALUES (%L, 'cell', 'cell-02', %L, 'usage', 6, plt_t.h('other')) ON CONFLICT (batch_id) DO NOTHING$q$,
           plt_t.u('UB1'), plt_t.u('TA')),
    'HK_PLT_UPLINK_BATCH_CONFLICT%');
  PERFORM plt_t.fails('T18 batch size bounded',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, kind, item_count, payload_sha256) VALUES (%L, 'cell', 'cell-02', 'usage', 6000, plt_t.h('big'))$q$, plt_t.u('UB2')),
    '%uplink_batch_item_count_check%');
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000e101', 'meter.sms_parts', 10, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000e102', 'meter.sms_parts', 5, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000e103', 'limit.users', 3, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000e104', 'limit.users', 5, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000e105', 'limit.users', 4, now(), current_date, plt_t.u('UB1'));
  PERFORM plt_t.ok('T18 meter summed', (SELECT quantity = 15 AND event_count = 2 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'meter.sms_parts'));
  PERFORM plt_t.ok('T18 gauge is daily max', (SELECT quantity = 5 AND event_count = 3 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'limit.users'));
  PERFORM plt_t.fails('T18 usage idempotent per event',
    format($q$INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES (%L, '70000000-0000-7000-8000-00000000e101', 'meter.sms_parts', 10, now(), current_date, %L)$q$,
           plt_t.u('TA'), plt_t.u('UB1')),
    '%usage_event_pkey%');
  -- RV-PLT-06: یک رویداد assistant.run.metered سه meter می‌دهد؛ بازپخش همان رویداد با ON CONFLICT بی‌اثر است
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.tokens', 12000, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.cost', 3500, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.runs', 1, now(), current_date, plt_t.u('UB1'));
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.tokens', 12000, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.cost', 3500, now(), current_date, plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000ee01', 'ai.runs', 1, now(), current_date, plt_t.u('UB1'))
  ON CONFLICT DO NOTHING;
  PERFORM plt_t.ok('T18 one metered event = three meters, replay is a no-op',
    (SELECT count(*) = 3 FROM platform.usage_event WHERE event_id = '70000000-0000-7000-8000-00000000ee01')
    AND (SELECT quantity = 12000 AND event_count = 1 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'ai.tokens')
    AND (SELECT quantity = 3500 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'ai.cost')
    AND (SELECT quantity = 1 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'ai.runs'));
  PERFORM plt_t.fails('T18 flags are not usage metrics',
    format($q$INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES (%L, gen_random_uuid(), 'module.pos', 1, now(), current_date, %L)$q$,
           plt_t.u('TA'), plt_t.u('UB1')),
    'HK_PLT_USAGE_METRIC%');
  PERFORM plt_t.fails('T18 local day near occurrence',
    format($q$INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES (%L, gen_random_uuid(), 'meter.sms_parts', 1, now(), current_date - 5, %L)$q$,
           plt_t.u('TA'), plt_t.u('UB1')),
    '%usage_event_check%');
  PERFORM plt_t.fails('T18 usage daily derived', format($q$UPDATE platform.usage_daily SET quantity = 0 WHERE tenant_id = %L$q$, plt_t.u('TA')), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T18 events append-only', $q$UPDATE platform.usage_event SET quantity = 0$q$, '%permission denied%');
  -- آینهٔ رضایت پشتیبانی مستأجر
  INSERT INTO platform.support_consent (tenant_id, grant_id, grantee_kind, reseller_id, access_mode, max_session_minutes, starts_at, expires_at, batch_id) VALUES
    (plt_t.u('TA'), plt_t.u('G1'), 'platform_support', NULL, 'read_only', 60, now() - interval '1 hour', now() + interval '23 hours', plt_t.u('UB1')),
    (plt_t.u('TA'), plt_t.u('G2'), 'platform_support', NULL, 'read_write', 120, now() - interval '1 hour', now() + interval '23 hours', plt_t.u('UB1')),
    (plt_t.u('TA'), plt_t.u('G3'), 'reseller', plt_t.u('R1'), 'read_only', 60, now() - interval '1 hour', now() + interval '23 hours', plt_t.u('UB1')),
    (plt_t.u('TA'), plt_t.u('G4'), 'platform_support', NULL, 'read_only', 60, now() - interval '3 days', now() - interval '2 days', plt_t.u('UB1'));
  PERFORM plt_t.fails('T18 consent cannot be extended',
    format($q$UPDATE platform.support_consent SET expires_at = expires_at + interval '1 day' WHERE grant_id = %L$q$, plt_t.u('G1')), 'HK_PLT_CONSENT_EXTEND%');
  PERFORM plt_t.fails('T18 consent content immutable',
    format($q$UPDATE platform.support_consent SET access_mode = 'read_write' WHERE grant_id = %L$q$, plt_t.u('G1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T18 consent window at most 7 days',
    format($q$INSERT INTO platform.support_consent (tenant_id, grant_id, grantee_kind, access_mode, max_session_minutes, starts_at, expires_at, batch_id) VALUES (%L, gen_random_uuid(), 'platform_support', 'read_only', 60, now(), now() + interval '8 days', %L)$q$, plt_t.u('TA'), plt_t.u('UB1')),
    '%support_consent_check%');
  -- لنگر ممیزی مستأجر (T24)
  INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES
    (plt_t.u('TA'), 0, 10, plt_t.h('a10'), gen_random_uuid(), now(), plt_t.u('UB1'));
  PERFORM plt_t.fails('T24 audit fork detected',
    format($q$INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES (%L, 0, 10, plt_t.h('forged'), gen_random_uuid(), now(), %L)$q$, plt_t.u('TA'), plt_t.u('UB1')),
    'HK_PLT_AUDIT_FORK%');
  PERFORM plt_t.fails('T24 audit rollback detected',
    format($q$INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES (%L, 0, 5, plt_t.h('a5'), gen_random_uuid(), now(), %L)$q$, plt_t.u('TA'), plt_t.u('UB1')),
    'HK_PLT_AUDIT_ROLLBACK%');
  PERFORM plt_t.fails('T24 another cell cannot anchor this tenant (forged far-future seq)',
    format($q$INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES (%L, 0, 9000000000000000, plt_t.h('forged'), gen_random_uuid(), now(), %L)$q$, plt_t.u('TA'), plt_t.u('UB3')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES (plt_t.u('TA'), 0, 20, plt_t.h('a20'), gen_random_uuid(), now(), plt_t.u('UB1'));
  -- مرکز مهاجرت: نامزد فرهنگ و رأی مستأجرها
  INSERT INTO platform.migration_dictionary_candidate (id, source_system, dict_kind, source_text_norm, target_key)
  VALUES (plt_t.u('C1'), 'holoo', 'header_synonym', 'کد کالا', 'item.code');
  INSERT INTO platform.migration_dictionary_vote (candidate_id, tenant_id, batch_id) VALUES (plt_t.u('C1'), plt_t.u('TA'), plt_t.u('UB1')), (plt_t.u('C1'), plt_t.u('TB'), plt_t.u('UB3'));
  PERFORM plt_t.ok('T22 dict kind mapping', platform.migration_dict_kind('column') = 'header_synonym' AND platform.migration_dict_kind('value_unit') = 'value_alias'
                                            AND platform.migration_dict_kind('row') IS NULL);
  PERFORM plt_t.ok('T22 votes counted', (SELECT distinct_tenants = 2 AND status = 'collecting' FROM platform.migration_dictionary_candidate WHERE id = plt_t.u('C1')));
  PERFORM plt_t.fails('T22 one vote per tenant',
    format($q$INSERT INTO platform.migration_dictionary_vote (candidate_id, tenant_id, batch_id) VALUES (%L, %L, %L)$q$, plt_t.u('C1'), plt_t.u('TA'), plt_t.u('UB1')),
    '%migration_dictionary_vote_pkey%');
  -- RV-MG-10: واژگان همان migration.job سلول (بکاپ هلو، قالب اکسل، ...) و «همراه کارشناس» پرچم جدا
  INSERT INTO platform.migration_job_stat (tenant_id, job_id, source_system, channel, assisted, status, rows_total, issues_by_code, source_event_at, batch_id) VALUES
    (plt_t.u('TA'), plt_t.u('U1'), 'holoo', 'agent', false, 'running', 1000, '{"MIG_UNIT_MISSING": 3}', now(), plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000c0b1', 'sepidar', 'backup', true, 'staged', 50, '{}', now(), plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000c0b2', 'template', 'file', false, 'staged', 20, '{}', now(), plt_t.u('UB1')),
    (plt_t.u('TA'), '70000000-0000-7000-8000-00000000c0b3', 'generic_tb', 'file', false, 'staged', 20, '{}', now(), plt_t.u('UB1'));
  PERFORM plt_t.fails('T22 assisted is a flag, not a channel',
    format($q$INSERT INTO platform.migration_job_stat (tenant_id, job_id, source_system, channel, status, source_event_at, batch_id) VALUES (%L, gen_random_uuid(), 'holoo', 'assisted', 'x', now(), %L)$q$, plt_t.u('TA'), plt_t.u('UB1')),
    '%migration_job_stat_channel_check%');

  UPDATE platform.migration_job_stat SET status = 'queued', source_event_at = now() - interval '1 hour' WHERE job_id = plt_t.u('U1');
  PERFORM plt_t.ok('T22 stale job event ignored', (SELECT status = 'running' FROM platform.migration_job_stat WHERE job_id = plt_t.u('U1')));
  UPDATE platform.migration_job_stat SET status = 'committed', issues_by_code = '{"MIG_UNIT_MISSING": 4, "MIG_DUP_CODE": 1}', source_event_at = now() + interval '1 minute' WHERE job_id = plt_t.u('U1');
  -- آمار مؤدیان
  INSERT INTO platform.moadian_tenant_stat (tenant_id, day, sent, accepted, rejected, pending, near_deadline, signer_mode, signer_online, cert_expires_on, batch_id)
  VALUES (plt_t.u('TA'), current_date, 40, 37, 1, 2, 1, 'device_agent', false, current_date + 10, plt_t.u('UB1'));
  -- RV-AST-18: آینهٔ رضایت دستیار؛ رویداد کهنه‌تر بی‌اثر
  INSERT INTO platform.ai_tenant_consent (tenant_id, action, text_code, purposes, fingerprints, source_event_at, batch_id)
  VALUES (plt_t.u('TA'), 'granted', 'ai-consent-v1', '{chat}', '{}', now(), plt_t.u('UB1'));
  UPDATE platform.ai_tenant_consent SET action = 'revoked', source_event_at = now() - interval '1 hour', batch_id = plt_t.u('UB1') WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.ok('T18 stale consent event ignored', (SELECT action = 'granted' FROM platform.ai_tenant_consent WHERE tenant_id = plt_t.u('TA')));
  PERFORM plt_t.ok('T18 uplink event catalog uses producer names (three segments)',
    (SELECT count(*) = 0 FROM platform.uplink_event_type WHERE event_type IN ('core.support.grant.changed','core.audit.checkpoint','core.support.ticket.opened'))
    AND EXISTS (SELECT 1 FROM platform.uplink_event_type WHERE event_type = 'core.support_access.granted')
    AND EXISTS (SELECT 1 FROM platform.uplink_event_type WHERE event_type = 'core.audit.checkpoint_created')
    AND EXISTS (SELECT 1 FROM platform.uplink_event_type WHERE event_type = 'assistant.consent.changed'));
  PERFORM plt_t.fails('T26 ingest cannot read billing', $q$SELECT count(*) FROM platform.invoice$q$, '%permission denied%');
  PERFORM plt_t.fails('T26 ingest cannot write tenants', $q$UPDATE platform.tenant SET display_name = 'x'$q$, '%permission denied%');
  PERFORM plt_t.fails('T26 ingest audit actor', format($q$INSERT INTO platform.audit_log (actor_kind, actor_id, action) VALUES ('staff', %L, 'platform.x.y')$q$, plt_t.u('A')),
    'HK_PLT_AUDIT_ACTOR%');
  INSERT INTO platform.audit_log (actor_kind, actor_id, actor_label, action, tenant_id) VALUES ('cell', gen_random_uuid(), 'cell-02', 'platform.uplink.batch_received', plt_t.u('TA'));
  -- تمرین بازیابی گزارش‌شده (سلامت cell-01 از دستهٔ cell-01)
  PERFORM plt_t.fails('T09 a cell reports only its own health',
    $q$INSERT INTO platform.backup_drill (cell_id, repo, backup_label, started_at) VALUES ('cell-01', 'repo9', 'b9', now())$q$,
    'HK_PLT_UPLINK_FOREIGN_SOURCE%');
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB3')::text, true);
  PERFORM plt_t.fails('T09 successful drill needs equal control totals',
    $q$INSERT INTO platform.backup_drill (cell_id, repo, backup_label, started_at, finished_at, outcome, control_totals_match) VALUES ('cell-01', 'repo1', 'b1', now() - interval '1 hour', now(), 'succeeded', false)$q$,
    '%drill_success_requires_totals%');
  INSERT INTO platform.backup_drill (cell_id, repo, backup_label, started_at) VALUES ('cell-01', 'repo2', 'weekly-49', now() - interval '1 hour');
  UPDATE platform.backup_drill SET finished_at = now(), outcome = 'succeeded', control_totals_match = true WHERE backup_label = 'weekly-49';
  PERFORM plt_t.fails('T09 finished drill immutable', $q$UPDATE platform.backup_drill SET outcome = 'failed' WHERE backup_label = 'weekly-49'$q$, 'HK_PLT_IMMUTABLE%');
  INSERT INTO platform.cell_backup_status (cell_id, repo, last_full_at, wal_archive_age_s) VALUES ('cell-01', 'repo1', now() - interval '1 day', 40);
END $$;
RESET ROLE;
SET ROLE hk_platform_app;

DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T18 app cannot write usage_daily',
    format($q$INSERT INTO platform.usage_daily (tenant_id, metric, day, quantity) VALUES (%L, 'meter.sms_parts', current_date - 1, 1)$q$, plt_t.u('TB')),
    'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T18 app cannot insert uplink batches',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, kind, item_count, payload_sha256) VALUES (%L, 'cell', 'x', 'usage', 1, plt_t.h('x'))$q$, plt_t.u('UB2')),
    '%permission denied%');
  UPDATE platform.uplink_batch SET processed_at = now() WHERE batch_id = plt_t.u('UB1');
  PERFORM plt_t.fails('T18 batch identity immutable', format($q$UPDATE platform.uplink_batch SET item_count = 1 WHERE batch_id = %L$q$, plt_t.u('UB1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.ok('T22 top issues view', (SELECT occurrences = 4 FROM platform.v_migration_top_issues WHERE source_system = 'holoo' AND issue_code = 'MIG_UNIT_MISSING'));
  PERFORM plt_t.ok('T18 Moadian attention list', EXISTS (SELECT 1 FROM platform.v_moadian_attention WHERE tenant_id = plt_t.u('TA')));
  PERFORM plt_t.ok('T09 backup status view', (SELECT last_drill_ok AND cell_last_full_at IS NOT NULL FROM platform.v_tenant_backup_status WHERE tenant_id = plt_t.u('TB')));
  -- فرهنگ مهاجرت
  PERFORM plt_t.fails('T22 promotion below threshold',
    format($q$UPDATE platform.migration_dictionary_candidate SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('A'), plt_t.u('C1')),
    '%dictionary_threshold%');
  PERFORM plt_t.fails('T22 tenant count derived',
    format($q$UPDATE platform.migration_dictionary_candidate SET distinct_tenants = 9 WHERE id = %L$q$, plt_t.u('C1')), 'HK_PLT_DERIVED_COLUMN%');
END $$;

-- T14b (RV-PLT-01) آزادسازی اعتبار پس از مصرف: از ردیف آخر، حداکثر «رزرو باز − مصرف»، به قیمت پرداخت‌شده؛ تکرار همان واحدها ممکن نیست
DO $$
DECLARE
  v_wa uuid;
  v_before numeric;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  SELECT id, balance INTO v_wa, v_before FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  -- وضع: رزرو ۱۰۰۰ به ۵۰۰، آزادسازی ۱۰۰ (T14)؛ مصرف ۱۵ واحد (T18)
  PERFORM plt_t.ok('T14b state before', (SELECT cumulative_units = 900 AND cumulative_amount = 450000 FROM platform.credit_reservation
                                          WHERE tenant_id = plt_t.u('TA') AND service_key = 'meter.sms_parts' ORDER BY seq DESC LIMIT 1));
  PERFORM plt_t.fails('T14b release after usage cannot exceed reserved - used',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, cumulative_units, cumulative_amount, amount) VALUES (%L, 'meter.sms_parts', 0, 'release', 886, 0, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RELEASE_EXCEEDS: cannot release 886 units: open reservation 900, used 15%');
  INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, cumulative_units, cumulative_amount, amount) VALUES (plt_t.u('TA'), 'meter.sms_parts', 0, 'release', 885, 0, 0, 0);
  PERFORM plt_t.ok('T14b release priced at the reserved price', (SELECT unit_amount = 500 AND amount = 442500 AND cumulative_units = 15 AND cumulative_amount = 7500
                                                                  FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA') AND seq = 3));
  PERFORM plt_t.ok('T14b wallet credited once', (SELECT balance = v_before + 442500 FROM platform.wallet WHERE id = v_wa));
  PERFORM plt_t.fails('T14b second release of the same units rejected',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, cumulative_units, cumulative_amount, amount) VALUES (%L, 'meter.sms_parts', 0, 'release', 885, 0, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RELEASE_EXCEEDS%');
  PERFORM plt_t.fails('T14b any further release of consumed units rejected',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, cumulative_units, cumulative_amount, amount) VALUES (%L, 'meter.sms_parts', 0, 'release', 1, 0, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RELEASE_EXCEEDS%');
  INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units, cumulative_amount, amount) VALUES (plt_t.u('TA'), 'meter.sms_parts', 0, 'reserve', 100, 500, 0, 0, 0);
  PERFORM plt_t.fails('T14b release priced above the reservation rejected',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units, cumulative_amount, amount) VALUES (%L, 'meter.sms_parts', 0, 'release', 50, 1000000, 0, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_TARIFF_MISMATCH: release is priced at the reserved price 500%');
  INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, cumulative_units, cumulative_amount, amount) VALUES (plt_t.u('TA'), 'meter.sms_parts', 0, 'release', 50, 0, 0, 0);
  PERFORM plt_t.ok('T14b money conserved: reserved - released = open amount',
    (SELECT sum(CASE kind WHEN 'reserve' THEN amount ELSE -amount END) FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA') AND service_key = 'meter.sms_parts')
    = (SELECT cumulative_amount FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA') AND service_key = 'meter.sms_parts' ORDER BY seq DESC LIMIT 1)
    AND (SELECT cumulative_units = 65 AND cumulative_amount = 32500 FROM platform.credit_reservation WHERE tenant_id = plt_t.u('TA') AND service_key = 'meter.sms_parts' ORDER BY seq DESC LIMIT 1));
  PERFORM plt_t.ok('T14b wallet ledger consistent', NOT EXISTS (SELECT 1 FROM platform.v_wallet_integrity));
END $$;
RESET ROLE;
SET ROLE hk_platform_ingest;
-- رأی مستأجر سوم (TE روی سلول اختصاصی cell-ded) از دستهٔ همان سلول
INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
VALUES ('70000000-0000-7000-8000-000000008004', 'cell', 'cell-ded', '70000000-0000-7000-8000-000000000006', 'events', 1, sha256('ub4'::bytea));
INSERT INTO platform.migration_dictionary_vote (candidate_id, tenant_id, batch_id)
VALUES ('70000000-0000-7000-8000-000000007501', '70000000-0000-7000-8000-000000000006', '70000000-0000-7000-8000-000000008004');
RESET ROLE;
SET ROLE hk_platform_app;

-- T19 پشتیبانی: ورود به‌جای کاربر، تیکت، اطلاعیه؛ T22 ادامه؛ T25 درخواست داده
DO $$
DECLARE
  v uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.ok('T22 eligible at threshold', (SELECT status = 'eligible' AND distinct_tenants = 3 FROM platform.migration_dictionary_candidate WHERE id = plt_t.u('C1')));
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T22 decision needs permission',
    format($q$UPDATE platform.migration_dictionary_candidate SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('S'), plt_t.u('C1')), 'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  UPDATE platform.migration_dictionary_candidate SET status = 'approved', decided_by = plt_t.u('A') WHERE id = plt_t.u('C1');
  PERFORM plt_t.fails('T22 dictionary release four eyes',
    format($q$INSERT INTO platform.migration_dictionary_release (version, status, entries, hksb_sha256, created_by, approved_by, published_at) VALUES (1, 'published', 1, plt_t.h('d'), %L, %L, now())$q$, plt_t.u('A'), plt_t.u('A')),
    '%dictionary_release_four_eyes%');
  INSERT INTO platform.migration_dictionary_release (version, status, entries, payload_sha256, hksb_sha256, created_by, approved_by, published_at)
  VALUES (1, 'published', 1, plt_t.h('dp'), plt_t.h('d'), plt_t.u('A'), plt_t.u('O'), now());
  PERFORM plt_t.fails('T22 profile beta needs golden dataset',
    $q$INSERT INTO platform.migration_profile_release (profile_code, version, source_system, status, hksb_sha256) VALUES ('holoo_sqlserver', 1, 'holoo', 'beta', plt_t.h('p'))$q$,
    '%profile_beta_gate%');
  PERFORM plt_t.fails('T22 real sample needs written consent',
    $q$INSERT INTO platform.migration_profile_release (profile_code, version, source_system, golden_dataset_passed, real_sample_passed) VALUES ('holoo_sqlserver', 1, 'holoo', true, true)$q$,
    '%profile_sample_consent%');
  PERFORM plt_t.fails('T22 publish needs real sample',
    format($q$INSERT INTO platform.migration_profile_release (profile_code, version, source_system, status, golden_dataset_passed, hksb_sha256, published_by, published_at) VALUES ('holoo_sqlserver', 1, 'holoo', 'published', true, plt_t.h('p'), %L, now())$q$, plt_t.u('A')),
    '%profile_published_gate%');
  INSERT INTO platform.migration_profile_release (profile_code, version, source_system, status, golden_dataset_passed, real_sample_passed, sample_consent_ref, hksb_sha256, published_by, published_at)
  VALUES ('holoo_sqlserver', 1, 'holoo', 'published', true, true, 'CONSENT-PILOT-1', plt_t.h('p'), plt_t.u('A'), now());
  -- RV-MG-10: کد و نسخهٔ پروفایل همان migration.profile سلول (کد بی‌نقطه، نسخهٔ صحیح)
  PERFORM plt_t.fails('T22 profile code follows the cell catalog',
    $q$INSERT INTO platform.migration_profile_release (profile_code, version, source_system) VALUES ('holoo.sqlserver', 2, 'holoo')$q$,
    '%migration_profile_release_profile_code_check%');
  PERFORM plt_t.fails('T22 profile source system follows the cell catalog',
    $q$INSERT INTO platform.migration_profile_release (profile_code, version, source_system) VALUES ('holoo_sqlserver', 3, 'Holoo 2026')$q$,
    '%migration_profile_release_source_system_check%');

  -- ورود به‌جای کاربر
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T19 consent must be active',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_only', 'customer reports wrong totals', 'T-1', 30)$q$,
           plt_t.u('TA'), plt_t.u('G4'), plt_t.u('S')),
    'HK_PLT_CONSENT_INACTIVE%');
  PERFORM plt_t.fails('T19 consent mode',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, target_user_id, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_write', gen_random_uuid(), 'customer reports wrong totals', 'T-1', 30)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('S')),
    'HK_PLT_CONSENT_MODE%');
  PERFORM plt_t.fails('T19 consent duration',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_only', 'customer reports wrong totals', 'T-1', 90)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('S')),
    'HK_PLT_CONSENT_DURATION%');
  PERFORM plt_t.fails('T19 consent grantee',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_only', 'customer reports wrong totals', 'T-1', 30)$q$,
           plt_t.u('TA'), plt_t.u('G3'), plt_t.u('S')),
    'HK_PLT_CONSENT_GRANTEE%');
  PERFORM plt_t.fails('T19 reason at least 10 chars',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_only', 'check', 'T-1', 30)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('S')),
    '%impersonation_request_reason_check%');
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T19 impersonation permission',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'staff', %L, 'read_only', 'customer reports wrong totals', 'T-1', 30)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('F')),
    'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('S'));
  INSERT INTO platform.impersonation_request (id, tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('IMP1'), plt_t.u('TA'), plt_t.u('G1'), 'staff', plt_t.u('S'), 'read_only', 'customer reports wrong totals', 'T-000001', 30);
  PERFORM plt_t.ok('T19 read-only auto-approved', (SELECT status = 'approved' FROM platform.impersonation_request WHERE id = plt_t.u('IMP1')));
  PERFORM plt_t.fails('T19 assertion lifetime at most 2 minutes',
    format($q$UPDATE platform.impersonation_request SET status = 'issued', assertion_jti = gen_random_uuid(), assertion_expires_at = now() + interval '5 minutes' WHERE id = %L$q$, plt_t.u('IMP1')),
    '%impersonation_assertion_ttl%');
  UPDATE platform.impersonation_request SET status = 'issued', assertion_jti = plt_t.u('IMP3'), assertion_expires_at = now() + interval '60 seconds' WHERE id = plt_t.u('IMP1');
  PERFORM plt_t.fails('T19 assertion issued once',
    format($q$UPDATE platform.impersonation_request SET assertion_jti = gen_random_uuid() WHERE id = %L$q$, plt_t.u('IMP1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T19 content immutable',
    format($q$UPDATE platform.impersonation_request SET reason = 'changed the reason text' WHERE id = %L$q$, plt_t.u('IMP1')), 'HK_PLT_IMMUTABLE_FIELD%');
END $$;

-- T19b ورود نوشتنی (تأیید دوم + کاربر هدف)، تیکت، اطلاعیه
DO $$
DECLARE
  v_ticket uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('S'));
  INSERT INTO platform.impersonation_request (id, tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('IMP2'), plt_t.u('TA'), plt_t.u('G2'), 'staff', plt_t.u('S'), 'read_write', 'fix a wrong opening balance', 'T-000002', 60);
  PERFORM plt_t.fails('T19 write impersonation cannot start approved',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, target_user_id, reason, ticket_ref, max_minutes, status) VALUES (%L, %L, 'staff', %L, 'read_write', gen_random_uuid(), 'fix a wrong opening balance', 'T-2', 60, 'approved')$q$,
           plt_t.u('TA'), plt_t.u('G2'), plt_t.u('S')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T19 write approval required',
    format($q$UPDATE platform.impersonation_request SET status = 'approved' WHERE id = %L$q$, plt_t.u('IMP2')), 'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T19 write needs a target user',
    format($q$UPDATE platform.impersonation_request SET status = 'approved', write_approval_id = %L WHERE id = %L$q$,
           plt_t.approve('impersonation.write', 'impersonation_request', plt_t.u('IMP2'), plt_t.u('S'), plt_t.u('A')), plt_t.u('IMP2')),
    '%impersonation_write_needs_approval%');
  INSERT INTO platform.impersonation_request (id, tenant_id, grant_id, requester_kind, staff_id, mode, target_user_id, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('U1'), plt_t.u('TA'), plt_t.u('G2'), 'staff', plt_t.u('S'), 'read_write', gen_random_uuid(), 'fix a wrong opening balance', 'T-000002', 60);
  UPDATE platform.impersonation_request SET status = 'approved',
         write_approval_id = plt_t.approve('impersonation.write', 'impersonation_request', plt_t.u('U1'), plt_t.u('S'), plt_t.u('A'))
   WHERE id = plt_t.u('U1');
  UPDATE platform.impersonation_request SET status = 'cancelled' WHERE id = plt_t.u('IMP2');

  -- تیکت
  INSERT INTO platform.ticket (id, tenant_id, opened_by_kind, opener_name, subject, category, sla_hours, number)
  VALUES (plt_t.u('TK1'), plt_t.u('TA'), 'tenant_user', 'مالک کافه', 'جمع فاکتورها اشتباه است', 'technical', 8, 'x');
  INSERT INTO platform.ticket (id, tenant_id, opened_by_kind, subject, category, assigned_level, assigned_reseller_id, number)
  VALUES (plt_t.u('TK2'), plt_t.u('TC'), 'reseller_user', 'نصب سرور جدید', 'onprem', 'l1_reseller', plt_t.u('R1'), 'x');
  PERFORM plt_t.ok('T19 ticket numbered with SLA', (SELECT number = 'T-000001' AND sla_due_at = created_at + interval '8 hours' FROM platform.ticket WHERE id = plt_t.u('TK1')));
  PERFORM plt_t.fails('T19 SLA deadline immutable', format($q$UPDATE platform.ticket SET sla_due_at = now() + interval '1 year' WHERE id = %L$q$, plt_t.u('TK1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T19 L1 tickets name a reseller',
    format($q$INSERT INTO platform.ticket (tenant_id, opened_by_kind, subject, category, assigned_level, number) VALUES (%L, 'staff', 'xyz', 'other', 'l1_reseller', 'x')$q$, plt_t.u('TA')),
    '%ticket_check%');
  PERFORM plt_t.fails('T19 tenants cannot write internal notes',
    format($q$INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, visibility, body) VALUES (%L, 0, 'tenant_user', 'internal', 'x')$q$, plt_t.u('TK1')),
    '%ticket_message_check%');
  INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_name, visibility, body) VALUES (plt_t.u('TK1'), 0, 'tenant_user', 'مالک کافه', 'public', 'سلام، جمع فاکتور ۱۲ اشتباه است');
  INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (plt_t.u('TK1'), 0, 'staff', plt_t.u('S'), 'internal', 'probably rounding');
  PERFORM plt_t.ok('T19 internal note is not a first response', (SELECT first_response_at IS NULL FROM platform.ticket WHERE id = plt_t.u('TK1')));
  INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (plt_t.u('TK1'), 0, 'staff', plt_t.u('S'), 'public', 'در حال بررسی هستیم');
  PERFORM plt_t.ok('T19 first response derived', (SELECT first_response_at IS NOT NULL FROM platform.ticket WHERE id = plt_t.u('TK1'))
                                                 AND (SELECT array_agg(seq ORDER BY seq) = ARRAY[1,2,3] FROM platform.ticket_message WHERE ticket_id = plt_t.u('TK1')));
  PERFORM plt_t.fails('T19 first response not settable', format($q$UPDATE platform.ticket SET first_response_at = now() - interval '1 day' WHERE id = %L$q$, plt_t.u('TK1')),
    'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T19 messages append-only', $q$UPDATE platform.ticket_message SET body = 'x'$q$, '%permission denied%');
  UPDATE platform.ticket SET status = 'resolved', resolved_at = now() WHERE id = plt_t.u('TK1');
  UPDATE platform.ticket SET status = 'closed', closed_at = now() WHERE id = plt_t.u('TK1');
  PERFORM plt_t.fails('T19 closed ticket takes no messages',
    format($q$INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, visibility, body) VALUES (%L, 0, 'tenant_user', 'public', 'هنوز درست نشده')$q$, plt_t.u('TK1')),
    'HK_PLT_TICKET_CLOSED%');
  PERFORM plt_t.fails('T19 closed is final', format($q$UPDATE platform.ticket SET status = 'open', closed_at = NULL WHERE id = %L$q$, plt_t.u('TK1')), 'HK_PLT_INVALID_TRANSITION%');

  -- اطلاعیه
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T19 targeting keys allowlisted',
    $q$INSERT INTO platform.announcement (kind, title_fa, body_fa, targeting, starts_at, ends_at) VALUES ('banner', 'x', 'y', '{"city_secret": 1}', now(), now() + interval '1 day')$q$,
    'HK_PLT_ANNOUNCEMENT_TARGETING%');
  INSERT INTO platform.announcement (id, kind, severity, title_fa, body_fa, targeting, starts_at, ends_at, created_by) VALUES
    (plt_t.u('AN1'), 'legal_notice', 'warning', 'تغییر نرخ مالیات', 'از اول دی نرخ ارزش افزوده تغییر می‌کند', '{"plans": ["pro"], "deployments": ["saas_shared"]}', now(), now() + interval '30 days', plt_t.u('A')),
    (plt_t.u('AN2'), 'maintenance', 'info', 'به‌روزرسانی', 'ساعت ۲ بامداد سرویس به‌روز می‌شود', '{}', now(), now() + interval '1 day', plt_t.u('A'));
  UPDATE platform.announcement SET sms_broadcast = true, sms_pattern_code = 'hk-maint' WHERE id = plt_t.u('AN2');
  PERFORM plt_t.fails('T19 SMS broadcast needs approval',
    format($q$UPDATE platform.announcement SET status = 'published', published_by = %L WHERE id = %L$q$, plt_t.u('A'), plt_t.u('AN2')), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.announcement SET status = 'published', published_by = plt_t.u('A'),
         sms_approval_id = plt_t.approve('announcement.sms_broadcast', 'announcement', plt_t.u('AN2'), plt_t.u('A'), plt_t.u('O'),
                                         (SELECT to_jsonb(a) FROM platform.announcement a WHERE a.id = plt_t.u('AN2')))
   WHERE id = plt_t.u('AN2');
  UPDATE platform.announcement SET status = 'published', published_by = plt_t.u('A') WHERE id = plt_t.u('AN1');
  PERFORM plt_t.fails('T19 published announcement immutable', format($q$UPDATE platform.announcement SET body_fa = 'z' WHERE id = %L$q$, plt_t.u('AN1')), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T19 published end cannot be extended', format($q$UPDATE platform.announcement SET ends_at = ends_at + interval '1 day' WHERE id = %L$q$, plt_t.u('AN1')), 'HK_PLT_IMMUTABLE_FIELD%');
  UPDATE platform.announcement SET ends_at = now() + interval '10 days' WHERE id = plt_t.u('AN1');
  UPDATE platform.announcement SET status = 'withdrawn' WHERE id = plt_t.u('AN1');
  PERFORM plt_t.fails('T19 withdrawn final', format($q$UPDATE platform.announcement SET status = 'published' WHERE id = %L$q$, plt_t.u('AN1')), 'HK_PLT_INVALID_TRANSITION%');
END $$;

RESET ROLE;
SET ROLE hk_platform_ingest;
BEGIN;
SELECT set_config('app.uplink_batch_id', '70000000-0000-7000-8000-000000008001', true) \gset
UPDATE platform.impersonation_request SET status = 'used', session_started_at = now() WHERE id = '70000000-0000-7000-8000-000000007101';
COMMIT;
DO $$
BEGIN
  PERFORM plt_t.fails('T19 ingest cannot change request content',
    format($q$UPDATE platform.impersonation_request SET reason = 'changed by a cell' WHERE id = %L$q$, plt_t.u('IMP1')), '%permission denied%');
END $$;
RESET ROLE;
SET ROLE hk_platform_app;

-- T20 لایسنس On-prem
DO $$
DECLARE
  v_fp jsonb := plt_t.fp('server-1');
  v_fp2 jsonb := plt_t.fp('server-2');
  v_lic jsonb;
  v_rinv uuid := uuidv7(); v_rline uuid := uuidv7(); v_rpay uuid := uuidv7();
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  PERFORM plt_t.fails('T20 installations are on-prem only',
    format($q$INSERT INTO platform.installation (id, tenant_id, install_pubkey, fingerprint) VALUES (gen_random_uuid(), %L, decode(repeat('01',32),'hex'), %L)$q$, plt_t.u('TA'), v_fp),
    'HK_PLT_NOT_ONPREM%');
  PERFORM plt_t.fails('T20 fingerprint components allowlisted',
    format($q$INSERT INTO platform.installation (id, tenant_id, install_pubkey, fingerprint) VALUES (gen_random_uuid(), %L, decode(repeat('01',32),'hex'), %L)$q$, plt_t.u('TC'), v_fp || '{"cpu_serial": "aa"}'),
    'HK_PLT_FINGERPRINT_SHAPE%');
  PERFORM plt_t.fails('T20 fingerprint has min_match components',
    format($q$INSERT INTO platform.installation (id, tenant_id, install_pubkey, fingerprint) VALUES (gen_random_uuid(), %L, decode(repeat('01',32),'hex'), %L)$q$, plt_t.u('TC'), v_fp - 'dmi_uuid' - 'machine_id' - 'pg_sysid'),
    'HK_PLT_FINGERPRINT_SHAPE%');
  INSERT INTO platform.installation (id, tenant_id, reseller_id, install_pubkey, fingerprint, app_version)
  VALUES (plt_t.u('INST1'), plt_t.u('TC'), plt_t.u('R1'), decode(repeat('01', 32), 'hex'), v_fp, '2026.12.0'),
         (plt_t.u('INST2'), plt_t.u('TF'), plt_t.u('R2'), decode(repeat('02', 32), 'hex'), plt_t.fp('server-f'), '2026.12.0');
  PERFORM plt_t.fails('T20 activation only by license', format($q$UPDATE platform.installation SET status = 'active' WHERE id = %L$q$, plt_t.u('INST1')), 'HK_PLT_DERIVED_COLUMN%');
  -- لایسنس
  PERFORM plt_t.fails('T20 license product kind',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, number) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '{}', current_date, current_date + 365, current_date + 365, 'x')$q$, plt_t.u('TC'), plt_t.u('PV1')),
    'HK_PLT_LICENSE_SHAPE%');
  PERFORM plt_t.fails('T20 perpetual has no expiry',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, valid_until, updates_until, support_until, number) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '{}', current_date, current_date + 10, current_date + 365, current_date + 365, 'x')$q$, plt_t.u('TC'), plt_t.u('PV3')),
    '%license_perpetual_no_expiry%');
  PERFORM plt_t.fails('T20 trial at most 60 days',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, valid_until, updates_until, support_until, number) VALUES (%L, %L, 'trial', 'pro', '{accounting}', '{}', current_date, current_date + 90, current_date + 90, current_date + 90, 'x')$q$, plt_t.u('TC'), plt_t.u('PV3')),
    '%license_trial_short%');
  PERFORM plt_t.fails('T20 license limits allowlisted',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, number) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '{"cpus": 4}', current_date, current_date + 365, current_date + 365, 'x')$q$, plt_t.u('TC'), plt_t.u('PV3')),
    'HK_PLT_LICENSE_SHAPE%');
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, reseller_id, number)
  VALUES (plt_t.u('LIC1'), plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting,pos}', '{"users": 10, "companies": 2, "pos_devices": 3}',
          current_date, current_date + 365, current_date + 365, plt_t.u('R1'), 'x');
  PERFORM plt_t.ok('T20 license numbered', (SELECT number = 'LIC-000001' FROM platform.license WHERE id = plt_t.u('LIC1')));
  UPDATE platform.license SET status = 'pending_approval' WHERE id = plt_t.u('LIC1');
  PERFORM plt_t.fails('T20 terms frozen while pending approval', format($q$UPDATE platform.license SET limits = '{"users": 99}' WHERE id = %L$q$, plt_t.u('LIC1')), 'HK_PLT_LICENSE_FROZEN%');
  v_lic := jsonb_build_object('format', 'lic/1', 'license_id', plt_t.u('LIC1'), 'install_id', plt_t.u('INST1'), 'tenant_id', plt_t.u('TC'),
                              'license_model', 'perpetual', 'limits', '{"users": 10, "companies": 2, "pos_devices": 3}'::jsonb,
                              'updates_until', (current_date + 365)::text, 'valid_until', NULL, 'binding', jsonb_build_object('fingerprint', v_fp, 'min_match', 3));
  PERFORM plt_t.fails('T20 binding must equal installation fingerprint',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_fp2, v_lic, plt_t.u('SL'), plt_t.u('LIC1')),
    'HK_PLT_LICENSE_BINDING%');
  PERFORM plt_t.fails('T20 issue needs four-eyes approval',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_fp, v_lic, plt_t.u('SL'), plt_t.u('LIC1')),
    'HK_PLT_APPROVAL_REQUIRED%');
  PERFORM plt_t.fails('T20 signed payload equals registry',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L, approval_id = %L WHERE id = %L$q$,
           v_fp, jsonb_set(v_lic, '{limits,users}', '50'), plt_t.u('SL'),
           plt_t.approve('license.issue', 'license', plt_t.u('LIC1'), plt_t.u('SL'), plt_t.u('A'), (SELECT to_jsonb(l) FROM platform.license l WHERE l.id = plt_t.u('LIC1'))),
           plt_t.u('LIC1')),
    '%license_payload_matches%');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_fp, binding_min_match = 3, payload = v_lic, payload_sha256 = plt_t.h('p1'),
         file_sha256 = plt_t.h('f1'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = plt_t.u('SL'),
         approval_id = plt_t.approve('license.issue', 'license', plt_t.u('LIC1'), plt_t.u('SL'), plt_t.u('A'),
                                     (SELECT to_jsonb(l) FROM platform.license l WHERE l.id = plt_t.u('LIC1')))
   WHERE id = plt_t.u('LIC1');
  PERFORM plt_t.ok('T20 issue activates installation', (SELECT status = 'active' AND first_activated_at IS NOT NULL FROM platform.installation WHERE id = plt_t.u('INST1'))
                                                     AND (SELECT issue_seq = 1 AND issued_at IS NOT NULL FROM platform.license WHERE id = plt_t.u('LIC1')));
  PERFORM plt_t.fails('T20 issued license file immutable', format($q$UPDATE platform.license SET signature = plt_t.sig() || '\x00'::bytea WHERE id = %L$q$, plt_t.u('LIC1')),
    'HK_PLT_LICENSE_FROZEN%');
  PERFORM plt_t.fails('T20 issued license terms frozen', format($q$UPDATE platform.license SET updates_until = current_date + 900 WHERE id = %L$q$, plt_t.u('LIC1')),
    'HK_PLT_LICENSE_FROZEN%');
  -- تمدید پشتیبانی پرداخت‌شده: صورتحساب سطر لایسنس برای سال دوم (RV-PLT-12)
  PERFORM plt_t.as_staff(plt_t.u('F'));
  INSERT INTO platform.invoice (id, billing_account_id, tenant_id, subtotal, vat_total, total, vat_rule_ref)
  VALUES (v_rinv, plt_t.u('BA_C'), plt_t.u('TC'), 100000000, 10000000, 110000000, plt_t.vat_ref());
  INSERT INTO platform.invoice_line (id, invoice_id, line_no, line_kind, product_version_id, description, sstid, period_start, period_end,
                                     quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_rline, v_rinv, 1, 'license', plt_t.u('PV3'), 'تمدید به‌روزرسانی و پشتیبانی سال دوم', '2710000138624', current_date + 365, current_date + 730,
          1, 100000000, 100000000, 10, 10000000, 110000000);
  UPDATE platform.invoice SET status = 'issued' WHERE id = v_rinv;
  INSERT INTO platform.payment (id, payer_kind, billing_account_id, tenant_id, purpose, invoice_id, method, order_id, amount, api_amount, api_amount_unit, expires_at)
  VALUES (v_rpay, 'tenant', plt_t.u('BA_C'), plt_t.u('TC'), 'invoice', v_rinv, 'bank_transfer', 'ORD-TC-LIC-RENEW', 110000000, 110000000, 'IRR', now() + interval '1 day');
  UPDATE platform.payment SET state = 'verified', verified_amount = 110000000, bank_ref = 'BT-TC-1' WHERE id = v_rpay;
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  -- لایسنس دوم بدون جایگزینی
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, issued_via, number)
  VALUES (plt_t.u('LIC2'), plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting,pos}', '{"users": 10, "companies": 2, "pos_devices": 3}',
          current_date, current_date + 730, current_date + 730, 'renewal_auto', 'x');
  v_lic := jsonb_set(jsonb_set(v_lic, '{license_id}', to_jsonb(plt_t.u('LIC2')::text)), '{updates_until}', to_jsonb((current_date + 730)::text));
  PERFORM plt_t.fails('T20 one issued license per installation',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system' WHERE id = %L$q$,
           v_fp, v_lic, plt_t.u('LIC2')),
    'HK_PLT_LICENSE_SUPERSEDE%');
  -- تمدید پشتیبانی با شرایط یکسان: بدون تأیید دونفره، فقط با سطر لایسنس پرداخت‌شده‌ای که تمدید را می‌پوشاند (RV-PLT-12)
  UPDATE platform.license SET supersedes_license_id = plt_t.u('LIC1') WHERE id = plt_t.u('LIC2');
  PERFORM plt_t.fails('T20 renewal_auto without a paid renewal needs four-eyes',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system' WHERE id = %L$q$,
           v_fp, v_lic, plt_t.u('LIC2')),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET renewal_invoice_line_id = v_rline WHERE id = plt_t.u('LIC2');
  PERFORM plt_t.fails('T20 renewal_auto beyond the paid period needs four-eyes',
    format($q$UPDATE platform.license SET status = 'issued', support_until = '2099-12-31', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system' WHERE id = %L$q$,
           v_fp, v_lic, plt_t.u('LIC2')),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_fp, binding_min_match = 3, payload = v_lic, payload_sha256 = plt_t.h('p2'),
         file_sha256 = plt_t.h('f2'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system'
   WHERE id = plt_t.u('LIC2');
  PERFORM plt_t.ok('T20 renewal supersedes', (SELECT status = 'superseded' FROM platform.license WHERE id = plt_t.u('LIC1'))
                                            AND (SELECT issue_seq = 2 FROM platform.license WHERE id = plt_t.u('LIC2')));
  PERFORM plt_t.fails('T20 supersede only by successor', format($q$UPDATE platform.license SET status = 'superseded' WHERE id = %L$q$, plt_t.u('LIC2')), 'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T20 perpetual never expires', format($q$UPDATE platform.license SET status = 'expired' WHERE id = %L$q$, plt_t.u('LIC2')), 'HK_PLT_INVALID_TRANSITION%');
  -- جابه‌جایی سخت‌افزار (rehost)
  UPDATE platform.installation SET fingerprint = v_fp2 WHERE id = plt_t.u('INST1');
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, supersedes_license_id, number)
  VALUES (plt_t.u('LIC3'), plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting,pos}', '{"users": 10, "companies": 2, "pos_devices": 3}',
          current_date, current_date + 730, current_date + 730, plt_t.u('LIC2'), 'x');
  v_lic := jsonb_set(jsonb_set(v_lic, '{license_id}', to_jsonb(plt_t.u('LIC3')::text)), '{binding}', jsonb_build_object('fingerprint', v_fp2, 'min_match', 3));
  PERFORM plt_t.fails('T20 binding change must be declared as rehost',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3, payload = %L, payload_sha256 = plt_t.h('p'), file_sha256 = plt_t.h('f'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_fp2, v_lic, plt_t.u('SL'), plt_t.u('LIC3')),
    'HK_PLT_LICENSE_REHOST%');
  UPDATE platform.license SET issued_via = 'rehost' WHERE id = plt_t.u('LIC3');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_fp2, binding_min_match = 3, payload = v_lic, payload_sha256 = plt_t.h('p3'),
         file_sha256 = plt_t.h('f3'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = plt_t.u('SL')
   WHERE id = plt_t.u('LIC3');
  PERFORM plt_t.ok('T20 rehost revokes predecessor', (SELECT status = 'revoked' AND revoke_reason = 'rehost' FROM platform.license WHERE id = plt_t.u('LIC2'))
                                                    AND EXISTS (SELECT 1 FROM platform.license_revocation WHERE license_id = plt_t.u('LIC2') AND reason = 'rehost'));
  -- ابطال با تأیید دونفره
  PERFORM plt_t.fails('T20 revoke needs approval',
    format($q$UPDATE platform.license SET status = 'revoked', revoke_reason = 'fraud' WHERE id = %L$q$, plt_t.u('LIC3')), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET status = 'revoked', revoke_reason = 'fraud',
         revoke_approval_id = plt_t.approve('license.revoke', 'license', plt_t.u('LIC3'), plt_t.u('SL'), plt_t.u('A'))
   WHERE id = plt_t.u('LIC3');
  PERFORM plt_t.fails('T20 revocation reason enum',
    format($q$INSERT INTO platform.license_revocation (license_id, reason) VALUES (%L, 'because')$q$, plt_t.u('LIC1')), '%license_revocation_reason_check%');
  -- CRL
  PERFORM plt_t.fails('T20 CRL lists every revocation',
    format($q$INSERT INTO platform.license_crl (version, entries, document, sha256, signature, kid) VALUES (1, 1, jsonb_build_object('format','hkcrl/1','version',1,'revoked', jsonb_build_array(%L)), plt_t.h('c'), plt_t.sig(), 'license-2026a')$q$,
           plt_t.u('LIC2')::text),
    'HK_PLT_CRL_INCOMPLETE%');
  PERFORM plt_t.fails('T20 CRL lists only revocations',
    format($q$INSERT INTO platform.license_crl (version, entries, document, sha256, signature, kid) VALUES (1, 3, jsonb_build_object('format','hkcrl/1','version',1,'revoked', jsonb_build_array(%L, %L, %L)), plt_t.h('c'), plt_t.sig(), 'license-2026a')$q$,
           plt_t.u('LIC2')::text, plt_t.u('LIC3')::text, plt_t.u('LIC1')::text),
    'HK_PLT_CRL_INCOMPLETE%');
  INSERT INTO platform.license_crl (version, entries, document, sha256, signature, kid)
  VALUES (1, 2, jsonb_build_object('format','hkcrl/1','version',1,'revoked', jsonb_build_array(plt_t.u('LIC2')::text, plt_t.u('LIC3')::text)), plt_t.h('c1'), plt_t.sig(), 'license-2026a');
  PERFORM plt_t.fails('T20 CRL version sequence',
    format($q$INSERT INTO platform.license_crl (version, entries, document, sha256, signature, kid) VALUES (3, 2, jsonb_build_object('format','hkcrl/1','version',3,'revoked', jsonb_build_array(%L, %L)), plt_t.h('c3'), plt_t.sig(), 'license-2026a')$q$,
           plt_t.u('LIC2')::text, plt_t.u('LIC3')::text),
    'HK_PLT_VERSION_SEQUENCE%');
  -- صدور از سهمیهٔ نماینده
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, reseller_id, issued_via, number)
  VALUES (plt_t.u('LIC4'), plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 365, current_date + 365, plt_t.u('R1'), 'reseller_quota', 'x'),
         (plt_t.u('LIC5'), plt_t.u('TF'), plt_t.u('INST2'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 365, current_date + 365, plt_t.u('R2'), 'reseller_quota', 'x');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_fp2, binding_min_match = 3,
         payload = jsonb_build_object('format','lic/1','license_id',plt_t.u('LIC4'),'install_id',plt_t.u('INST1'),'tenant_id',plt_t.u('TC'),'license_model','perpetual',
                                      'limits','{"users": 5}'::jsonb,'updates_until',(current_date + 365)::text,'valid_until',NULL,'binding',jsonb_build_object('fingerprint',v_fp2)),
         payload_sha256 = plt_t.h('p4'), file_sha256 = plt_t.h('f4'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = plt_t.u('SL')
   WHERE id = plt_t.u('LIC4');
  PERFORM plt_t.ok('T20 quota consumed', (SELECT balance_after = 1 FROM platform.reseller_quota_entry WHERE reseller_id = plt_t.u('R1') AND license_id = plt_t.u('LIC4')));
  PERFORM plt_t.fails('T20 no quota, no license',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3,
              payload = jsonb_build_object('format','lic/1','license_id',%L,'install_id',%L,'tenant_id',%L,'license_model','perpetual','limits','{"users": 5}'::jsonb,'updates_until',(current_date + 365)::text,'valid_until',NULL,'binding',jsonb_build_object('fingerprint',%L::jsonb)),
              payload_sha256 = plt_t.h('p5'), file_sha256 = plt_t.h('f5'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           plt_t.fp('server-f'), plt_t.u('LIC5'), plt_t.u('INST2'), plt_t.u('TF'), plt_t.fp('server-f'), plt_t.u('SL'), plt_t.u('LIC5')),
    'HK_PLT_QUOTA_EXHAUSTED%');
  -- درخواست فعال‌سازی آفلاین
  PERFORM plt_t.fails('T20 activation request names its installation',
    format($q$INSERT INTO platform.license_activation (installation_id, request, request_sha256, received_via, received_by_staff) VALUES (%L, jsonb_build_object('format','actreq/1','install_id',%L,'install_pubkey','x','fingerprint','{}'::jsonb,'nonce','n'), plt_t.h('rq0'), 'panel_upload', %L)$q$,
           plt_t.u('INST1'), plt_t.u('INST2'), plt_t.u('SL')),
    '%activation_request_shape%');
  INSERT INTO platform.license_activation (id, installation_id, tenant_id, reseller_id, request, request_sha256, received_via, received_by_staff)
  VALUES (plt_t.u('ACT1'), plt_t.u('INST1'), plt_t.u('TC'), plt_t.u('R1'),
          jsonb_build_object('format','actreq/1','install_id',plt_t.u('INST1'),'install_pubkey','AQEB','fingerprint',v_fp2,'nonce','n-1'), plt_t.h('rq1'), 'panel_upload', plt_t.u('SL'));
  PERFORM plt_t.fails('T20 duplicate activation request',
    format($q$INSERT INTO platform.license_activation (installation_id, request, request_sha256, received_via) VALUES (%L, jsonb_build_object('format','actreq/1','install_id',%L,'install_pubkey','x','fingerprint','{}'::jsonb,'nonce','n'), plt_t.h('rq1'), 'phone')$q$,
           plt_t.u('INST1'), plt_t.u('INST1')),
    '%license_activation_request_sha256_key%');
  PERFORM plt_t.fails('T20 activation skips verification', format($q$UPDATE platform.license_activation SET status = 'issued', license_id = %L WHERE id = %L$q$, plt_t.u('LIC4'), plt_t.u('ACT1')),
    'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.license_activation SET status = 'verified' WHERE id = plt_t.u('ACT1');
  PERFORM plt_t.fails('T20 activation answered with live license of same installation',
    format($q$UPDATE platform.license_activation SET status = 'issued', license_id = %L WHERE id = %L$q$, plt_t.u('LIC3'), plt_t.u('ACT1')), 'HK_PLT_LICENSE_BINDING%');
  UPDATE platform.license_activation SET status = 'issued', license_id = plt_t.u('LIC4') WHERE id = plt_t.u('ACT1');
  PERFORM plt_t.fails('T20 request immutable', format($q$UPDATE platform.license_activation SET request = request || '{"x": 1}' WHERE id = %L$q$, plt_t.u('ACT1')), 'HK_PLT_IMMUTABLE_FIELD%');
  -- گزارش مصرف ماهانه و ساعت
  PERFORM plt_t.fails('T20 usage report must be signature-verified',
    format($q$INSERT INTO platform.license_usage_report (installation_id, period, report, report_sha256, signature_ok, received_via) VALUES (%L, 'jy:1405-08', '{"format":"usage/1"}', plt_t.h('u0'), false, 'panel_upload')$q$, plt_t.u('INST1')),
    '%usage_report_signed%');
  INSERT INTO platform.license_usage_report (installation_id, period, report, report_sha256, signature_ok, users_active, received_via)
  VALUES (plt_t.u('INST1'), 'jy:1405-08', '{"format":"usage/1"}', plt_t.h('u1'), true, 4, 'panel_upload');
  PERFORM plt_t.fails('T20 one report per period',
    format($q$INSERT INTO platform.license_usage_report (installation_id, period, report, report_sha256, signature_ok, received_via) VALUES (%L, 'jy:1405-08', '{"format":"usage/1"}', plt_t.h('u2'), true, 'online')$q$, plt_t.u('INST1')),
    '%license_usage_report_installation_id_period_key%');
  UPDATE platform.installation SET max_seen_at = now() WHERE id = plt_t.u('INST1');
  PERFORM plt_t.fails('T20 clock rollback detected', format($q$UPDATE platform.installation SET max_seen_at = now() - interval '3 days' WHERE id = %L$q$, plt_t.u('INST1')),
    'HK_PLT_CLOCK_ROLLBACK%');
  PERFORM plt_t.ok('T20 update eligibility view', (SELECT latest_allowed_version = '2026.12.0' FROM platform.v_installation_update_eligibility WHERE installation_id = plt_t.u('INST1')));
END $$;

-- T20 D3-2 (۰۱ §۵-۱۴-۳ بند ۵، INV-OPS-08): انتشار legal_only (فقط موتور قواعد و migration قانون تازه) از updates_until معاف است؛
-- انتشار عادی پس از updates_until نه؛ پرچم پس از انتشار ثابت است
DO $$
DECLARE v_until date;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('M'));
  SELECT e.updates_until INTO v_until FROM platform.v_installation_update_eligibility e WHERE e.installation_id = plt_t.u('INST1');
  INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256, status, released_at, signature, kid)
  VALUES ('2030.1.0', 'stable', v_until + 30, '2026.9.0', '{"data_plane":"a30","control_plane":"b30"}', plt_t.h('m30'), 'published', now(), plt_t.sig(), 'release-2026a');
  PERFORM plt_t.ok('T20 D3-2 a feature release after updates_until is not offered',
    (SELECT latest_allowed_version = '2026.12.0' AND latest_legal_only_version IS NULL
       FROM platform.v_installation_update_eligibility WHERE installation_id = plt_t.u('INST1')));
  INSERT INTO platform.release (version, channel, release_date, min_from_version, schema_heads, manifest_sha256, legal_only)
  VALUES ('2030.1.1', 'stable', v_until + 40, '2026.9.0', '{"data_plane":"a31","control_plane":"b31"}', plt_t.h('m31'), true);
  UPDATE platform.release SET status = 'published', released_at = now(), signature = plt_t.sig(), kid = 'release-2026a' WHERE version = '2030.1.1';
  PERFORM plt_t.ok('T20 D3-2 a legal_only release reaches an installation past updates_until',
    (SELECT latest_allowed_version = '2030.1.1' AND latest_legal_only_version = '2030.1.1'
       FROM platform.v_installation_update_eligibility WHERE installation_id = plt_t.u('INST1')));
  PERFORM plt_t.fails('T20 D3-2 legal_only is fixed once published',
    $q$UPDATE platform.release SET legal_only = false WHERE version = '2030.1.1'$q$, 'HK_PLT_IMMUTABLE_FIELD%');
  -- انتشارهای آزمایشی پس از این بررسی‌ها پس گرفته می‌شوند تا بقیهٔ آزمون همان وضعیت پیشین را ببیند
  UPDATE platform.release SET status = 'withdrawn' WHERE version IN ('2030.1.0','2030.1.1');
  PERFORM plt_t.ok('T20 D3-2 withdrawn releases are never offered',
    (SELECT latest_allowed_version = '2026.12.0' AND latest_legal_only_version IS NULL
       FROM platform.v_installation_update_eligibility WHERE installation_id = plt_t.u('INST1')));
END $$;

-- T20b (RV-PLT-12/13) معافیت‌های محدود: سهمیهٔ نماینده و آزمایشی فقط تا حق استفادهٔ محصول؛ فقط نخستین آزمایشی؛
-- rehost بی‌تأیید حداکثر دو بار در ۳۶۵ روز؛ یک سطر پرداخت‌شده فقط یک تمدید
DO $$
DECLARE
  v_fp3 jsonb := plt_t.fp('server-3');
  v_fp4 jsonb := plt_t.fp('server-4');
  v_ff jsonb := plt_t.fp('server-f');
  v_l6 uuid := uuidv7(); v_l7 uuid := uuidv7(); v_t2 uuid := uuidv7(); v_q uuid := uuidv7();
  v_rline uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  SELECT renewal_invoice_line_id INTO v_rline FROM platform.license WHERE id = plt_t.u('LIC2');
  PERFORM plt_t.fails('T20b one paid renewal line renews once',
    format($q$INSERT INTO platform.license (tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, issued_via, renewal_invoice_line_id, number)
              VALUES (%L, %L, %L, 'perpetual', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 730, current_date + 730, 'renewal_auto', %L, 'x')$q$,
           plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), v_rline),
    '%license_renewal_invoice_line_id_key%');
  -- سهمیهٔ نماینده بیش از حق استفاده صادر نمی‌شود (یک واحد سهمیهٔ ارزان با کاربر نامحدود)
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, reseller_id, issued_via, number)
  VALUES (v_q, plt_t.u('TF'), plt_t.u('INST2'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting,payroll}', '{"users": 500}', current_date, current_date + 365, current_date + 365, plt_t.u('R1'), 'reseller_quota', 'x');
  PERFORM plt_t.fails('T20b reseller-quota license bounded by product entitlements',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3,
              payload = jsonb_build_object('format','lic/1','license_id',%L,'install_id',%L,'tenant_id',%L,'license_model','perpetual','limits','{"users": 500}'::jsonb,'updates_until',(current_date + 365)::text,'valid_until',NULL,'binding',jsonb_build_object('fingerprint',%L::jsonb)),
              payload_sha256 = plt_t.h('pq'), file_sha256 = plt_t.h('fq'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_ff, v_q, plt_t.u('INST2'), plt_t.u('TF'), v_ff, plt_t.u('SL'), v_q),
    'HK_PLT_LICENSE_ENTITLEMENT%');
  UPDATE platform.license SET status = 'cancelled' WHERE id = v_q;
  -- آزمایشی: بیش از حق استفاده تأیید می‌خواهد؛ نخستین آزمایشی در حد حق استفاده بی‌تأیید؛ آزمایشی دوم تأیید می‌خواهد
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, valid_until, updates_until, support_until, number)
  VALUES (plt_t.u('LICT'), plt_t.u('TF'), plt_t.u('INST2'), plt_t.u('PV3'), 'trial', 'pro', '{accounting}', '{"users": 50}', current_date, current_date + 30, current_date + 30, current_date + 30, 'x');
  PERFORM plt_t.fails('T20b trial above entitlements needs four-eyes',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3,
              payload = jsonb_build_object('format','lic/1','license_id',%L,'install_id',%L,'tenant_id',%L,'license_model','trial','limits','{"users": 50}'::jsonb,'updates_until',(current_date + 30)::text,'valid_until',(current_date + 30)::text,'binding',jsonb_build_object('fingerprint',%L::jsonb)),
              payload_sha256 = plt_t.h('pt'), file_sha256 = plt_t.h('ft'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system' WHERE id = %L$q$,
           v_ff, plt_t.u('LICT'), plt_t.u('INST2'), plt_t.u('TF'), v_ff, plt_t.u('LICT')),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET limits = '{"users": 5}' WHERE id = plt_t.u('LICT');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_ff, binding_min_match = 3,
         payload = jsonb_build_object('format','lic/1','license_id',plt_t.u('LICT'),'install_id',plt_t.u('INST2'),'tenant_id',plt_t.u('TF'),'license_model','trial',
                                      'limits','{"users": 5}'::jsonb,'updates_until',(current_date + 30)::text,'valid_until',(current_date + 30)::text,'binding',jsonb_build_object('fingerprint',v_ff)),
         payload_sha256 = plt_t.h('pt1'), file_sha256 = plt_t.h('ft1'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system'
   WHERE id = plt_t.u('LICT');
  PERFORM plt_t.ok('T20b first trial within entitlements issued without approval', (SELECT status = 'issued' AND approval_id IS NULL FROM platform.license WHERE id = plt_t.u('LICT')));
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, valid_until, updates_until, support_until, supersedes_license_id, number)
  VALUES (v_t2, plt_t.u('TF'), plt_t.u('INST2'), plt_t.u('PV3'), 'trial', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 30, current_date + 30, current_date + 30, plt_t.u('LICT'), 'x');
  PERFORM plt_t.fails('T20b rolling trials need four-eyes',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3,
              payload = jsonb_build_object('format','lic/1','license_id',%L,'install_id',%L,'tenant_id',%L,'license_model','trial','limits','{"users": 5}'::jsonb,'updates_until',(current_date + 30)::text,'valid_until',(current_date + 30)::text,'binding',jsonb_build_object('fingerprint',%L::jsonb)),
              payload_sha256 = plt_t.h('pt2'), file_sha256 = plt_t.h('ft2'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'system' WHERE id = %L$q$,
           v_ff, v_t2, plt_t.u('INST2'), plt_t.u('TF'), v_ff, v_t2),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET status = 'cancelled' WHERE id = v_t2;
  -- rehost دوم در ۳۶۵ روز بی‌تأیید (نخستین LIC3 بود)؛ سومی تأیید می‌خواهد
  UPDATE platform.installation SET fingerprint = v_fp3 WHERE id = plt_t.u('INST1');
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, supersedes_license_id, issued_via, number)
  VALUES (v_l6, plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 365, current_date + 365, plt_t.u('LIC4'), 'rehost', 'x');
  UPDATE platform.license SET status = 'issued', binding_fingerprint = v_fp3, binding_min_match = 3,
         payload = jsonb_build_object('format','lic/1','license_id',v_l6,'install_id',plt_t.u('INST1'),'tenant_id',plt_t.u('TC'),'license_model','perpetual',
                                      'limits','{"users": 5}'::jsonb,'updates_until',(current_date + 365)::text,'valid_until',NULL,'binding',jsonb_build_object('fingerprint',v_fp3)),
         payload_sha256 = plt_t.h('p6'), file_sha256 = plt_t.h('f6'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = plt_t.u('SL')
   WHERE id = v_l6;
  PERFORM plt_t.ok('T20b second rehost within a year issued without approval', (SELECT status = 'issued' AND approval_id IS NULL FROM platform.license WHERE id = v_l6));
  UPDATE platform.installation SET fingerprint = v_fp4 WHERE id = plt_t.u('INST1');
  INSERT INTO platform.license (id, tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, supersedes_license_id, issued_via, number)
  VALUES (v_l7, plt_t.u('TC'), plt_t.u('INST1'), plt_t.u('PV3'), 'perpetual', 'pro', '{accounting}', '{"users": 5}', current_date, current_date + 365, current_date + 365, v_l6, 'rehost', 'x');
  PERFORM plt_t.fails('T20b third rehost within 365 days needs four-eyes',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = 3,
              payload = jsonb_build_object('format','lic/1','license_id',%L,'install_id',%L,'tenant_id',%L,'license_model','perpetual','limits','{"users": 5}'::jsonb,'updates_until',(current_date + 365)::text,'valid_until',NULL,'binding',jsonb_build_object('fingerprint',%L::jsonb)),
              payload_sha256 = plt_t.h('p7'), file_sha256 = plt_t.h('f7'), signature = plt_t.sig(), kid = 'license-2026a', issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_fp4, v_l7, plt_t.u('INST1'), plt_t.u('TC'), v_fp4, plt_t.u('SL'), v_l7),
    'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.license SET status = 'cancelled' WHERE id = v_l7;
  UPDATE platform.installation SET fingerprint = v_fp3 WHERE id = plt_t.u('INST1');
  PERFORM plt_t.ok('T20b license entitlement bounds', platform.license_within_entitlements(plt_t.u('PV3'), '{"users": 10, "companies": 2}', '{accounting,pos}')
                                                 AND NOT platform.license_within_entitlements(plt_t.u('PV3'), '{"users": 11}', '{accounting}')
                                                 AND NOT platform.license_within_entitlements(plt_t.u('PV3'), '{"warehouses": 1}', '{accounting}')
                                                 AND NOT platform.license_within_entitlements(plt_t.u('PV3'), '{}', '{payroll}'));
END $$;

-- T20c (RV-X4-02؛ INV-PCTL-13) uplink نصب On-prem فقط دادهٔ مستأجر خودش را می‌نویسد: مصرف، لنگر ممیزی و runtime مستأجر
-- دیگر با دستهٔ امضاشدهٔ یک نصب رد می‌شود
RESET ROLE;
SET ROLE hk_platform_ingest;
DO $$
BEGIN
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (plt_t.u('UB5'), 'installation', plt_t.u('INST1')::text, NULL, 'usage_report_file', 3, plt_t.h('ub5'));
  PERFORM plt_t.fails('T20c installation batch cannot declare another tenant',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256) VALUES (gen_random_uuid(), 'installation', %L, %L, 'usage', 1, plt_t.h('x5'))$q$,
           plt_t.u('INST1')::text, plt_t.u('TE')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM plt_t.fails('T20c installation cannot inflate another tenant''s billed usage',
    format($q$INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id) VALUES (%L, gen_random_uuid(), 'limit.users', 999, now(), current_date, %L)$q$,
           plt_t.u('TE'), plt_t.u('UB5')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM plt_t.fails('T20c installation cannot wedge another tenant''s audit witness',
    format($q$INSERT INTO platform.tenant_audit_anchor (tenant_id, chain_no, seq, hash, checkpoint_id, checkpoint_at, batch_id) VALUES (%L, 0, 9000000000000000, plt_t.h('forged'), gen_random_uuid(), now(), %L)$q$,
           plt_t.u('TA'), plt_t.u('UB5')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB5')::text, true);
  PERFORM plt_t.fails('T20c installation cannot rewrite another tenant''s runtime',
    format($q$UPDATE platform.tenant_runtime SET active_users = 1 WHERE tenant_id = %L$q$, plt_t.u('TA')), 'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM plt_t.fails('T20c installation cannot delete another tenant''s login directory entries',
    format($q$INSERT INTO platform.login_directory (mobile_hmac, tenant_id, batch_id) VALUES (plt_t.h('m-ta'), %L, %L)$q$, plt_t.u('TA'), plt_t.u('UB5')),
    'HK_PLT_UPLINK_FOREIGN_TENANT%');
  PERFORM plt_t.fails('T20c installation cannot ack a cell command',
    $q$UPDATE platform.cell_command SET attempts = attempts + 1 WHERE cell_id = 'cell-01'$q$, 'HK_PLT_UPLINK_FOREIGN_SOURCE%');
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id)
  VALUES (plt_t.u('TC'), gen_random_uuid(), 'limit.users', 4, now(), current_date, plt_t.u('UB5'));
  INSERT INTO platform.login_directory (mobile_hmac, tenant_id, batch_id) VALUES (plt_t.h('m-tc'), plt_t.u('TC'), plt_t.u('UB5'));
  UPDATE platform.tenant_runtime SET active_users = 4 WHERE tenant_id = plt_t.u('TC');
  UPDATE platform.installation SET last_checkin_at = now() WHERE id = plt_t.u('INST1');
  PERFORM plt_t.ok('T20c own tenant data accepted', (SELECT active_users = 4 FROM platform.tenant_runtime WHERE tenant_id = plt_t.u('TC'))
                                                  AND EXISTS (SELECT 1 FROM platform.login_directory WHERE tenant_id = plt_t.u('TC')));
END $$;
RESET ROLE;
SET ROLE hk_platform_app;

-- T21 انتشار قواعد قانونی
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T21 author needs permission',
    format($q$INSERT INTO platform.rules_package (code, version, seq, covers_from, min_engine_version, changelog_fa, authored_by) VALUES ('ir.tax', '1405.1', 1, '2026-03-21', '2026.11.0', 'x', %L)$q$, plt_t.u('F')),
    'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('T'));
  INSERT INTO platform.rules_package (id, code, version, seq, covers_from, min_engine_version, changelog_fa, authored_by)
  VALUES (plt_t.u('RP1'), 'ir.tax', '1405.1', 2, '2026-03-21', '2026.11.0', 'نرخ استاندارد ارزش افزوده ۱۴۰۵', plt_t.u('T'));
  PERFORM plt_t.fails('T21 seq strictly increasing',
    format($q$INSERT INTO platform.rules_package (code, version, seq, covers_from, min_engine_version, changelog_fa, authored_by) VALUES ('ir.tax', '1405.9', 2, '2026-03-21', '2026.11.0', 'x', %L)$q$, plt_t.u('T')),
    'HK_PLT_RULES_SEQ%');
  PERFORM plt_t.fails('T21 key owned by package code',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'payroll.wage.min_daily', '2026-03-21', '{"amount": "1000", "unit": "IRR"}', 'بخشنامه', 'high')$q$, plt_t.u('RP1')),
    'HK_PLT_RULES_KEY_OWNER%');
  PERFORM plt_t.fails('T21 percent value is a decimal string',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.vat.standard_rate', '2026-03-21', '10', 'قانون بودجه', 'medium')$q$, plt_t.u('RP1')),
    'HK_PLT_RULES_VALUE_SHAPE%');
  PERFORM plt_t.fails('T21 money needs explicit unit',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.threshold.article6', '2026-03-21', '{"amount": "1000"}', 'ماده ۶', 'low')$q$, plt_t.u('RP1')),
    'HK_PLT_RULES_VALUE_SHAPE%');
  PERFORM plt_t.fails('T21 money amount is a string',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.threshold.article6', '2026-03-21', '{"amount": 1000, "unit": "IRR"}', 'ماده ۶', 'low')$q$, plt_t.u('RP1')),
    'HK_PLT_RULES_VALUE_SHAPE%');
  PERFORM plt_t.fails('T21 enum value allowlisted',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.vat.rounding', '2026-03-21', '"ceil"', 'دستورالعمل', 'high')$q$, plt_t.u('RP1')),
    'HK_PLT_RULES_VALUE_SHAPE%');
  PERFORM plt_t.fails('T21 official verification needs the document hash',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence, verified_official) VALUES (%L, 'tax.vat.rounding', '2026-03-21', '"trunc"', 'دستورالعمل', 'high', true)$q$, plt_t.u('RP1')),
    '%rules_value_check%');
  PERFORM plt_t.fails('T21 an official value is always high confidence',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, source_doc_sha256, confidence, verified_official) VALUES (%L, 'tax.vat.rounding', '2026-03-21', '"trunc"', 'دستورالعمل', plt_t.h('doc'), 'medium', true)$q$, plt_t.u('RP1')),
    '%rules_value_official_is_high%');
  INSERT INTO platform.rules_value (package_id, key, effective_from, value, approved_on, source_ref, source_doc_sha256, confidence, verified_official) VALUES
    (plt_t.u('RP1'), 'tax.vat.standard_rate', '2026-03-21', '"10"', '2026-03-01', 'قانون بودجهٔ ۱۴۰۵', plt_t.h('budget'), 'high', true),
    (plt_t.u('RP1'), 'tax.threshold.article6', '2026-03-21', '{"amount": "10000000000", "unit": "IRR"}', NULL, 'ماده ۶', NULL, 'low', false),
    (plt_t.u('RP1'), 'tax.vat.rounding', '2026-03-21', '"trunc"', NULL, 'دستورالعمل V7.8', NULL, 'high', false);
  PERFORM plt_t.fails('T21 value ranges do not overlap',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.vat.standard_rate', '2026-06-01', '"12"', 'مصوبهٔ دوم', 'low')$q$, plt_t.u('RP1')),
    '%rules_value_no_overlap%');
  PERFORM plt_t.fails('T21 review needs golden tests', format($q$UPDATE platform.rules_package SET status = 'in_review' WHERE id = %L$q$, plt_t.u('RP1')), 'HK_PLT_RULES_INCOMPLETE%');
  INSERT INTO platform.rules_golden_test (package_id, code, calculator, as_of, input, expected, signed_by) VALUES
    (plt_t.u('RP1'), 'vat-10-trunc', 'tax.vat_line', '2026-04-01', '{"base": "999"}', '{"vat": "99"}', 'حسابدار رسمی');
  UPDATE platform.rules_package SET status = 'in_review' WHERE id = plt_t.u('RP1');
  PERFORM plt_t.ok('T21 review round advanced', (SELECT review_round = 1 FROM platform.rules_package WHERE id = plt_t.u('RP1')));
  PERFORM plt_t.fails('T21 content frozen in review',
    format($q$UPDATE platform.rules_value SET value = '"9"' WHERE package_id = %L AND key = 'tax.vat.standard_rate'$q$, plt_t.u('RP1')), 'HK_PLT_RULES_FROZEN%');
  PERFORM plt_t.fails('T21 package header frozen in review',
    format($q$UPDATE platform.rules_package SET min_engine_version = '2026.1.0' WHERE id = %L$q$, plt_t.u('RP1')), 'HK_PLT_RULES_FROZEN%');
  PERFORM plt_t.fails('T21 approval needs a review', format($q$UPDATE platform.rules_package SET status = 'approved' WHERE id = %L$q$, plt_t.u('RP1')), 'HK_PLT_RULES_NOT_REVIEWED%');
  PERFORM plt_t.fails('T21 author cannot review',
    format($q$INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision) VALUES (%L, 1, %L, 'compliance_tax', 'approve')$q$, plt_t.u('RP1'), plt_t.u('T')),
    'HK_PLT_FOUR_EYES%');
  PERFORM plt_t.as_staff(plt_t.u('P'));
  PERFORM plt_t.fails('T21 reviewer must hold the qualification',
    format($q$INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision) VALUES (%L, 1, %L, 'compliance_tax', 'approve')$q$, plt_t.u('RP1'), plt_t.u('P')),
    'HK_PLT_APPROVER_NOT_ELIGIBLE%');
  PERFORM plt_t.fails('T21 qualification matches domain',
    format($q$INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision) VALUES (%L, 1, %L, 'compliance_payroll', 'approve')$q$, plt_t.u('RP1'), plt_t.u('P')),
    'HK_PLT_APPROVER_NOT_ELIGIBLE%');
  PERFORM plt_t.as_staff(plt_t.u('T2'));
  PERFORM plt_t.fails('T21 review of a past round',
    format($q$INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision) VALUES (%L, 2, %L, 'compliance_tax', 'approve')$q$, plt_t.u('RP1'), plt_t.u('T2')),
    'HK_PLT_RULES_REVIEW_STATE%');
  INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision, comment)
  VALUES (plt_t.u('RP1'), 1, plt_t.u('T2'), 'compliance_tax', 'approve', 'با متن قانون بودجه تطبیق داده شد');
  UPDATE platform.rules_package SET status = 'approved' WHERE id = plt_t.u('RP1');
  PERFORM plt_t.fails('T21 CI must run every golden test',
    format($q$INSERT INTO platform.rules_golden_ci_run (package_id, engine_version, total, passed, failed, outcome) VALUES (%L, '2026.11.0', 5, 5, 0, 'passed')$q$, plt_t.u('RP1')),
    'HK_PLT_GOLDEN_INCOMPLETE%');
  PERFORM plt_t.fails('T21 CI outcome consistent',
    format($q$INSERT INTO platform.rules_golden_ci_run (package_id, engine_version, total, passed, failed, outcome) VALUES (%L, '2026.11.0', 1, 0, 1, 'passed')$q$, plt_t.u('RP1')),
    '%golden_ci_outcome%');
  INSERT INTO platform.rules_golden_ci_run (package_id, engine_version, total, passed, failed, outcome) VALUES (plt_t.u('RP1'), '2026.11.0', 1, 1, 0, 'passed');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T21 golden tests on every supported engine',
    format($q$UPDATE platform.rules_package SET status = 'published', published_by = %L, payload_sha256 = plt_t.h('rp'), hksb_sha256 = plt_t.h('rh'), signer_kid = 'rules-2026a' WHERE id = %L$q$, plt_t.u('A'), plt_t.u('RP1')),
    'HK_PLT_GOLDEN_NOT_PASSED%');
  INSERT INTO platform.rules_golden_ci_run (package_id, engine_version, total, passed, failed, outcome) VALUES (plt_t.u('RP1'), '2026.12.0', 1, 1, 0, 'passed');
  PERFORM plt_t.as_staff(plt_t.u('T2'));
  PERFORM plt_t.fails('T21 publisher needs permission',
    format($q$UPDATE platform.rules_package SET status = 'published', published_by = %L, payload_sha256 = plt_t.h('rp'), hksb_sha256 = plt_t.h('rh'), signer_kid = 'rules-2026a' WHERE id = %L$q$, plt_t.u('T2'), plt_t.u('RP1')),
    'HK_PLT_PERMISSION%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  UPDATE platform.rules_package SET status = 'published', published_by = plt_t.u('A'), payload_sha256 = plt_t.h('rp'), hksb_sha256 = plt_t.h('rh'), signer_kid = 'rules-2026a'
   WHERE id = plt_t.u('RP1');
  PERFORM plt_t.fails('T21 published package immutable', format($q$UPDATE platform.rules_package SET hksb_sha256 = plt_t.h('other') WHERE id = %L$q$, plt_t.u('RP1')), 'HK_PLT_RULES_FROZEN%');
  PERFORM plt_t.fails('T21 withdraw needs reason', format($q$UPDATE platform.rules_package SET status = 'withdrawn' WHERE id = %L$q$, plt_t.u('RP1')), '%rules_package_check%');
  INSERT INTO platform.rules_distribution (package_id, target_kind, target_id, status) VALUES (plt_t.u('RP1'), 'cell', 'cell-01', 'pending');
END $$;

-- T22b بستهٔ صنفی
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('T'));
  INSERT INTO platform.industry_pack (code, name_fa, kind, introduced_in) VALUES ('cafe', 'کافه و رستوران', 'industry', '2026.11.0');
  PERFORM plt_t.fails('T22 manifest matches pack/version',
    format($q$INSERT INTO platform.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version, authored_by) VALUES ('cafe', '1.0.0', '{"format":"hkpack/1","pack":"retail","version":"1.0.0"}', plt_t.h('m'), '2026.11', %L)$q$, plt_t.u('T')),
    '%industry_pack_version_check%');
  INSERT INTO platform.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version, confidence, authored_by)
  VALUES ('cafe', '1.0.0', '{"format":"hkpack/1","pack":"cafe","version":"1.0.0"}', plt_t.h('m'), '2026.11', 'medium', plt_t.u('T'));
  UPDATE platform.industry_pack_version SET status = 'in_review' WHERE pack_code = 'cafe';
  PERFORM plt_t.fails('T22 pack frozen in review', $q$UPDATE platform.industry_pack_version SET confidence = 'high' WHERE pack_code = 'cafe'$q$, 'HK_PLT_PACK_FROZEN%');
  PERFORM plt_t.fails('T22 author cannot publish own pack',
    format($q$UPDATE platform.industry_pack_version SET status = 'published', reviewed_by = %L, gate_passed = true, hksb_sha256 = plt_t.h('h') WHERE pack_code = 'cafe'$q$, plt_t.u('T')),
    '%pack_reviewer_not_author%');
  PERFORM plt_t.as_staff(plt_t.u('T2'));
  PERFORM plt_t.fails('T22 publish needs passed gate',
    format($q$UPDATE platform.industry_pack_version SET status = 'published', reviewed_by = %L, hksb_sha256 = plt_t.h('h') WHERE pack_code = 'cafe'$q$, plt_t.u('T2')),
    '%pack_published_fields%');
  UPDATE platform.industry_pack_version SET status = 'published', reviewed_by = plt_t.u('T2'), gate_passed = true, hksb_sha256 = plt_t.h('h'),
         gate_report = '{"report_coverage_empty": true, "control_rows_zero": true}' WHERE pack_code = 'cafe';
  PERFORM plt_t.fails('T22 published pack immutable', $q$UPDATE platform.industry_pack_version SET hksb_sha256 = plt_t.h('x') WHERE pack_code = 'cafe'$q$, 'HK_PLT_PACK_FROZEN%');
  PERFORM plt_t.fails('T22 published pack not deletable', $q$DELETE FROM platform.industry_pack_version WHERE pack_code = 'cafe'$q$, 'HK_PLT_IMMUTABLE%');
END $$;

-- T25 درخواست داده
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('S'));
  INSERT INTO platform.data_request (id, tenant_id, kind, requested_via, requester_name, created_by_staff, due_by)
  VALUES (plt_t.u('DR1'), plt_t.u('TA'), 'personal_data_erasure', 'data_subject', 'مشتری کافه', plt_t.u('S'), current_date + 30);
  PERFORM plt_t.fails('T25 created by acting staff',
    format($q$INSERT INTO platform.data_request (tenant_id, kind, requested_via, requester_name, created_by_staff, due_by) VALUES (%L, 'full_export', 'tenant_owner', 'x', %L, current_date)$q$, plt_t.u('TA'), plt_t.u('A')),
    'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T25 skip review', format($q$UPDATE platform.data_request SET status = 'completed', result_sha256 = plt_t.h('r') WHERE id = %L$q$, plt_t.u('DR1')), 'HK_PLT_INVALID_TRANSITION%');
  UPDATE platform.data_request SET status = 'in_review' WHERE id = plt_t.u('DR1');
  INSERT INTO platform.data_request (id, tenant_id, kind, requested_via, requester_name, created_by_staff, due_by, status)
  VALUES (plt_t.u('DR2'), plt_t.u('TA'), 'full_export', 'tenant_owner', 'مالک کافه', plt_t.u('S'), current_date + 30, 'received');
  UPDATE platform.data_request SET status = 'in_review' WHERE id = plt_t.u('DR2');
  PERFORM plt_t.fails('T25 reviewer is not the creator',
    format($q$UPDATE platform.data_request SET status = 'approved', reviewer_staff_id = %L WHERE id = %L$q$, plt_t.u('S'), plt_t.u('DR2')), '%data_request_reviewer_distinct%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T25 erasure needs four-eyes approval',
    format($q$UPDATE platform.data_request SET status = 'approved', reviewer_staff_id = %L WHERE id = %L$q$, plt_t.u('A'), plt_t.u('DR1')), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.data_request SET status = 'approved', reviewer_staff_id = plt_t.u('A'),
         approval_id = plt_t.approve('data_request.erasure', 'data_request', plt_t.u('DR1'), plt_t.u('A'), plt_t.u('O'))
   WHERE id = plt_t.u('DR1');
  UPDATE platform.data_request SET status = 'in_progress' WHERE id = plt_t.u('DR1');
  PERFORM plt_t.fails('T25 completion needs result hash', format($q$UPDATE platform.data_request SET status = 'completed' WHERE id = %L$q$, plt_t.u('DR1')), '%data_request_check%');
  UPDATE platform.data_request SET status = 'completed', result_sha256 = plt_t.h('erasure-report') WHERE id = plt_t.u('DR1');
END $$;

-- T29 دستیار (C-AS-07 بخش ۱۰): ارائه‌دهنده، ارزیابی، قیمت، سیاست پلن، استثنای مستأجر، پرچم قطع
DO $$
DECLARE
  v_p uuid; v_p2 uuid; v_eval uuid; v_eval_bad uuid; v_ap uuid; v_pvs uuid; v_vec jsonb; v_fp text;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  -- اثرانگشت مقصد hkllm2 (RV-AST-16، C-AS-21): بردار مشترک با assistant.provider_fingerprint و پایتون
  -- (tests/assistant_fingerprint_v2.json؛ ۷ بردار و ۳ نام اپراتور ردشدنی)
  PERFORM plt_t.ok('T29 shared vectors are hkllm2 (7 vectors, 3 rejected operators)',
    (SELECT doc->>'version' = 'hkllm2' AND jsonb_array_length(doc->'vectors') = 7 AND jsonb_array_length(doc->'rejected_operators') = 3
       FROM plt_t.fp_vec));
  FOR v_vec IN SELECT x FROM plt_t.fp_vec, jsonb_array_elements(doc->'vectors') x LOOP
    PERFORM plt_t.ok('T29 fingerprint vector ' || (v_vec->>'operator') || ' / ' || (v_vec->>'model'),
      platform.ai_provider_fingerprint(v_vec->>'operator', v_vec->>'base_url', v_vec->>'data_location', v_vec->>'model') = v_vec->>'expected'
      AND platform.ai_is_clean_operator(v_vec->>'operator'));
  END LOOP;
  FOR v_vec IN SELECT x FROM plt_t.fp_vec, jsonb_array_elements(doc->'rejected_operators') x LOOP
    PERFORM plt_t.ok('T29 operator rejected before hashing: ' || (v_vec->>'reason'), NOT platform.ai_is_clean_operator(v_vec->>'operator'));
    PERFORM plt_t.fails('T29 CHECK rejects operator with ' || (v_vec->>'reason'),
      format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by)
                VALUES ('bad-op', 'bad provider', %L, 'iran', 'public', 'https://api.example.ir/v1', 'm1', 'openbao://kv/ai/x', %L)$q$,
             v_vec->>'operator', plt_t.u('A')),
      '%ai_provider_operator_clean%');
  END LOOP;
  PERFORM plt_t.ok('T29 ZWNJ is allowed in an operator name', platform.ai_is_clean_operator('شرکت هوش' || chr(8204) || 'ایران'));
  PERFORM plt_t.ok('T29 only ASCII spaces are stripped and only A-Z lowered',
    platform.ai_canon_operator('  İSTANBUL AI ') = 'İstanbul ai');
  PERFORM plt_t.ok('T29 model is part of the destination except cell_private',
    platform.ai_provider_fingerprint('Op', 'https://h.ir/v1', 'iran', 'm1') <> platform.ai_provider_fingerprint('Op', 'https://h.ir/v1', 'iran', 'm2')
    AND platform.ai_provider_fingerprint('Op', 'https://h.ir/v1', 'other', 'm1') <> platform.ai_provider_fingerprint('Op', 'https://h.ir/v1', 'other', 'm2')
    AND platform.ai_provider_fingerprint('Op', 'http://10.0.0.5:8000/v1', 'cell_private', 'm1')
        = platform.ai_provider_fingerprint('Op', 'http://10.0.0.5:9000/v2', 'cell_private', 'm2'));
  PERFORM plt_t.ok('T29 the hkllm1 three-argument formula is gone',
    NOT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = 'platform' AND p.proname = 'ai_provider_fingerprint' AND p.pronargs = 3));
  PERFORM plt_t.fails('T29 http only inside the cell network',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by)
              VALUES ('bad-http', 'bad provider', 'Op Co', 'iran', 'public', 'http://api.example.ir/v1', 'm1', 'openbao://kv/ai/x', %L)$q$, plt_t.u('A')),
    '%ai_provider_http_private%');
  PERFORM plt_t.fails('T29 cell-private network means cell-private data',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, auth_header, created_by)
              VALUES ('bad-net', 'bad provider', 'Op Co', 'iran', 'cell_private', 'http://10.0.0.5:8000/v1', 'm1', 'none', %L)$q$, plt_t.u('A')),
    '%ai_provider_private_location%');
  PERFORM plt_t.fails('T29 auth none carries no secret',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, auth_header, secret_ref, created_by)
              VALUES ('bad-auth', 'bad provider', 'Op Co', 'iran', 'public', 'https://api.example.ir/v1', 'm1', 'none', 'openbao://kv/ai/x', %L)$q$, plt_t.u('A')),
    '%ai_provider_auth_secret%');
  PERFORM plt_t.fails('T29 no credentials in URL',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by)
              VALUES ('bad-url', 'bad provider', 'Op Co', 'iran', 'public', 'https://u:p@api.example.ir/v1', 'm1', 'openbao://kv/ai/x', %L)$q$, plt_t.u('A')),
    '%ai_provider_base_url_check%');
  PERFORM plt_t.fails('T29 created by acting staff',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by)
              VALUES ('bad-actor', 'bad provider', 'Op Co', 'iran', 'public', 'https://api.example.ir/v1', 'm1', 'openbao://kv/ai/x', %L)$q$, plt_t.u('O')),
    'HK_PLT_ACTOR_MISMATCH%');
  PERFORM plt_t.fails('T29 providers start as drafts',
    format($q$INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by, status)
              VALUES ('bad-status', 'bad provider', 'Op Co', 'iran', 'public', 'https://api.example.ir/v1', 'm1', 'openbao://kv/ai/x', %L, 'active')$q$, plt_t.u('A')),
    'HK_PLT_INVALID_TRANSITION%');
  INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, secret_ref, created_by)
  VALUES ('ir-llm', 'سرویس مدل ایرانی', 'Iranian AI Co', 'iran', 'public', 'https://API.Example.ir/v1', 'hoosh-7b-instruct',
          'openbao://kv/ai/ir-llm', plt_t.u('A'))
  RETURNING id INTO v_p;
  INSERT INTO platform.ai_provider (code, name, operator, data_location, network, base_url, model, auth_header, created_by)
  VALUES ('lan-vllm', 'مدل خودمیزبان سلول', 'Hesabketab Ops', 'cell_private', 'cell_private', 'http://10.0.0.5:8000/v1', 'llama-70b',
          'none', plt_t.u('A'))
  RETURNING id INTO v_p2;
  PERFORM plt_t.ok('T29 generated fingerprint = shared formula',
    (SELECT fingerprint = 'f5b6e6f06e2c7d0dddfa64b83db5f78f01da920132494f4a37e830806829a34a' FROM platform.ai_provider WHERE id = v_p));
  PERFORM plt_t.fails('T29 validation needs probe and eval',
    format($q$UPDATE platform.ai_provider SET status = 'validated' WHERE id = %L$q$, v_p), 'HK_PLT_AI_EVAL_REQUIRED%');
  UPDATE platform.ai_provider SET last_probe_at = now(), last_probe_ok = true, capabilities = '{"tools": true, "json_mode": true}' WHERE id = v_p;
  PERFORM plt_t.fails('T29 eval belongs to the current version',
    format($q$INSERT INTO platform.ai_eval_run (provider_id, provider_version, prompt_version, toolset_sha256, suite, suite_version,
                started_at, finished_at, cases, passed_cases, threshold_version, passed, executed_by_kind, executed_by)
              VALUES (%L, 2, '2026.11.0', plt_t.h('tools'), 'assistant.golden', '1', now() - interval '5 minutes', now(), 40, 39, 't1', true, 'staff', %L)$q$,
           v_p, plt_t.u('A')), 'HK_PLT_AI_EVAL_MISMATCH%');
  INSERT INTO platform.ai_eval_run (provider_id, provider_version, prompt_version, toolset_sha256, suite, suite_version,
                                    started_at, finished_at, cases, passed_cases, threshold_version, passed, executed_by_kind, executed_by)
  VALUES (v_p, 1, '2026.11.0', plt_t.h('tools'), 'assistant.golden', '1', now() - interval '9 minutes', now() - interval '6 minutes',
          40, 30, 't1', false, 'staff', plt_t.u('A'))
  RETURNING id INTO v_eval_bad;
  UPDATE platform.ai_provider SET last_eval_run_id = v_eval_bad WHERE id = v_p;
  PERFORM plt_t.fails('T29 failed eval does not validate',
    format($q$UPDATE platform.ai_provider SET status = 'validated' WHERE id = %L$q$, v_p), 'HK_PLT_AI_EVAL_REQUIRED%');
  INSERT INTO platform.ai_eval_run (provider_id, provider_version, prompt_version, toolset_sha256, suite, suite_version,
                                    started_at, finished_at, cases, passed_cases, threshold_version, passed, executed_by_kind, executed_by)
  VALUES (v_p, 1, '2026.11.0', plt_t.h('tools'), 'assistant.golden', '1', now() - interval '5 minutes', now(),
          40, 39, 't1', true, 'staff', plt_t.u('A'))
  RETURNING id INTO v_eval;
  UPDATE platform.ai_provider SET last_eval_run_id = v_eval, status = 'validated' WHERE id = v_p;
  PERFORM plt_t.fails('T29 eval runs append-only', format($q$UPDATE platform.ai_eval_run SET passed = true WHERE id = %L$q$, v_eval_bad), '%permission denied%');
  PERFORM plt_t.fails('T29 activation needs four-eyes',
    format($q$UPDATE platform.ai_provider SET status = 'active' WHERE id = %L$q$, v_p), 'HK_PLT_APPROVAL_REQUIRED%');
  UPDATE platform.ai_provider SET status = 'active',
         activation_approval_id = plt_t.approve('ai_provider.activate', 'ai_provider', v_p, plt_t.u('A'), plt_t.u('O'))
   WHERE id = v_p;
  UPDATE platform.ai_provider SET is_default = true WHERE id = v_p;
  PERFORM plt_t.ok('T29 activation queues a cell-state build',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.cell_state.build' AND payload->>'provider_id' = v_p::text));
  PERFORM plt_t.fails('T29 active destination frozen',
    format($q$UPDATE platform.ai_provider SET base_url = 'https://other.example.ir/v1' WHERE id = %L$q$, v_p), 'HK_PLT_AI_PROVIDER_FROZEN%');
  PERFORM plt_t.fails('T29 version is derived',
    format($q$UPDATE platform.ai_provider SET version = 7 WHERE id = %L$q$, v_p), 'HK_PLT_DERIVED_COLUMN%');
  UPDATE platform.ai_provider SET rpm = 120 WHERE id = v_p;
  PERFORM plt_t.ok('T29 limit change bumps version and stays active',
    (SELECT version = 2 AND status = 'active' FROM platform.ai_provider WHERE id = v_p));
  PERFORM plt_t.fails('T29 the default provider stays active',
    format($q$UPDATE platform.ai_provider SET status = 'disabled', disabled_reason = 'provider outage' WHERE id = %L$q$, v_p),
    '%ai_provider_default_active%');
  UPDATE platform.ai_provider SET status = 'disabled', disabled_reason = 'provider outage', is_default = false WHERE id = v_p;
  UPDATE platform.ai_provider SET base_url = 'https://llm2.example.ir/v1' WHERE id = v_p;
  PERFORM plt_t.ok('T29 destination change resets validation',
    (SELECT status = 'draft' AND version = 3 AND last_eval_run_id IS NULL AND last_probe_ok IS NULL AND disabled_reason IS NULL
            AND fingerprint = platform.ai_provider_fingerprint(operator, base_url, data_location, model)
       FROM platform.ai_provider WHERE id = v_p));
  -- RV-AST-16: مدل جزء مقصد hkllm2 است؛ ویرایشی که فقط مدل را عوض کند اثرانگشت و نسخه را عوض می‌کند (رضایت دوباره)
  SELECT fingerprint INTO v_fp FROM platform.ai_provider WHERE id = v_p;
  UPDATE platform.ai_provider SET model = 'hoosh-fa-8b' WHERE id = v_p;
  PERFORM plt_t.ok('T29 a model-only edit is a destination change (new fingerprint, new version, draft)',
    (SELECT status = 'draft' AND version = 4 AND fingerprint <> v_fp
            AND fingerprint = platform.ai_provider_fingerprint(operator, base_url, data_location, model)
       FROM platform.ai_provider WHERE id = v_p));
  UPDATE platform.ai_provider SET model = 'llama-8b' WHERE id = v_p2;
  PERFORM plt_t.ok('T29 a model-only edit of a cell-private provider keeps its fingerprint',
    (SELECT version = 2 AND fingerprint = platform.ai_provider_fingerprint(operator, base_url, data_location, 'llama-70b')
       FROM platform.ai_provider WHERE id = v_p2));
  PERFORM plt_t.fails('T29 draft cannot jump to active',
    format($q$UPDATE platform.ai_provider SET status = 'active' WHERE id = %L$q$, v_p), 'HK_PLT_INVALID_TRANSITION%');
  PERFORM plt_t.fails('T29 providers never deleted', format($q$DELETE FROM platform.ai_provider WHERE id = %L$q$, v_p2), '%permission denied%');
  UPDATE platform.ai_provider SET status = 'retired' WHERE id = v_p2;
  PERFORM plt_t.fails('T29 retired provider frozen',
    format($q$UPDATE platform.ai_provider SET name = 'renamed provider' WHERE id = %L$q$, v_p2), 'HK_PLT_AI_PROVIDER_FROZEN%');
  -- قیمت خرید توکن
  INSERT INTO platform.ai_provider_price (provider_id, valid_from, input_per_mtok, output_per_mtok, created_by)
  VALUES (v_p, now() - interval '1 day', 1500000, 4500000, plt_t.u('A'));
  PERFORM plt_t.fails('T29 prices do not overlap',
    format($q$INSERT INTO platform.ai_provider_price (provider_id, valid_from, input_per_mtok, output_per_mtok) VALUES (%L, now(), 1, 1)$q$, v_p),
    '%ai_price_no_overlap%');
  PERFORM plt_t.fails('T29 price content immutable',
    format($q$UPDATE platform.ai_provider_price SET input_per_mtok = 1 WHERE provider_id = %L$q$, v_p), 'HK_PLT_IMMUTABLE_FIELD%');
  PERFORM plt_t.fails('T29 effective price not deletable',
    format($q$DELETE FROM platform.ai_provider_price WHERE provider_id = %L$q$, v_p), 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.ok('T29 price at now', (SELECT input_per_mtok = 1500000 FROM platform.ai_price_at(v_p, now())));
  UPDATE platform.ai_provider_price SET valid_to = now() + interval '1 hour' WHERE provider_id = v_p;
  INSERT INTO platform.ai_provider_price (provider_id, valid_from, input_per_mtok, output_per_mtok, created_by)
  VALUES (v_p, now() + interval '1 hour', 1800000, 5000000, plt_t.u('A'));
  PERFORM plt_t.ok('T29 next price after close', (SELECT input_per_mtok = 1800000 FROM platform.ai_price_at(v_p, now() + interval '2 hours')));
  -- سیاست پلن (نسخهٔ پیش‌نویس PV5)
  PERFORM plt_t.fails('T29 policy needs the ai.assistant entitlement',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features) VALUES (%L, '{chat}')$q$, plt_t.u('PV5')),
    'HK_PLT_AI_POLICY_SHAPE%');
  INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled) VALUES (plt_t.u('PV5'), 'ai.assistant', true);
  PERFORM plt_t.fails('T29 policy features from the catalog',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features) VALUES (%L, '{chat,telepathy}')$q$, plt_t.u('PV5')),
    '%ai_plan_policy_features_check%');
  PERFORM plt_t.fails('T29 secondary providers exist',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features, secondary_provider_ids) VALUES (%L, '{chat}', ARRAY[uuidv7()])$q$, plt_t.u('PV5')),
    'HK_PLT_AI_POLICY_SHAPE%');
  PERFORM plt_t.fails('T29 user quota within tenant quota',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features, tenant_monthly_tokens, user_monthly_tokens) VALUES (%L, '{chat}', 1000, 2000)$q$, plt_t.u('PV5')),
    '%ai_plan_policy_check%');
  INSERT INTO platform.ai_plan_policy (product_version_id, features, provider_id, tenant_monthly_tokens, user_monthly_tokens, tenant_monthly_cost)
  VALUES (plt_t.u('PV5'), '{chat,proposals}', v_p, 2000000, 500000, 30000000);
  PERFORM plt_t.fails('T29 policy of a published version is frozen',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features) VALUES (%L, '{chat}')$q$, plt_t.u('PV1')), 'HK_PLT_PRODUCT_FROZEN%');
  INSERT INTO platform.product_version (product_code, version, available_from, created_by)
  VALUES ('assisted_migration', 2, current_date, plt_t.u('A')) RETURNING id INTO v_pvs;
  PERFORM plt_t.fails('T29 policies belong to plans or addons',
    format($q$INSERT INTO platform.ai_plan_policy (product_version_id, features) VALUES (%L, '{chat}')$q$, v_pvs), 'HK_PLT_AI_POLICY_SHAPE: assistant policies belong to plans or addons%');
  -- استثنای مستأجر: خاموش‌کردن خالص بی‌تأیید؛ روشن‌کردن یا افزایش سقف با تأیید دونفره
  INSERT INTO platform.ai_tenant_override (tenant_id, enabled, kill_reason, reason, created_by)
  VALUES (plt_t.u('TA'), false, 'abuse investigation', 'kill during an abuse investigation', plt_t.u('A'));
  PERFORM plt_t.ok('T29 kill queues a desired-state build',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND payload->>'cause' = 'override'
            AND payload->>'tenant_id' = plt_t.u('TA')::text AND payload ? 'ai_override_id'));
  PERFORM plt_t.fails('T29 one live override per tenant',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, kill_reason, reason, created_by)
              VALUES (%L, false, 'second kill', 'a second overlapping kill', %L)$q$, plt_t.u('TA'), plt_t.u('A')), '%ai_override_one_live%');
  PERFORM plt_t.fails('T29 kill needs a reason',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, reason, created_by)
              VALUES (%L, false, 'kill without a kill reason', %L)$q$, plt_t.u('TB'), plt_t.u('A')), '%ai_override_kill_reason%');
  PERFORM plt_t.fails('T29 override content immutable',
    format($q$UPDATE platform.ai_tenant_override SET reason = 'changed reason text' WHERE tenant_id = %L$q$, plt_t.u('TA')), 'HK_PLT_IMMUTABLE_FIELD%');
  UPDATE platform.ai_tenant_override SET revoked_at = now(), revoked_by = plt_t.u('A') WHERE tenant_id = plt_t.u('TA') AND revoked_at IS NULL;
  PERFORM plt_t.fails('T29 enabling needs four-eyes',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, tenant_monthly_tokens, reason, created_by)
              VALUES (%L, true, 5000000, 'pilot customer needs more tokens', %L)$q$, plt_t.u('TA'), plt_t.u('A')), 'HK_PLT_APPROVAL_REQUIRED%');
  v_ap := plt_t.approve('ai.tenant_override', 'tenant', plt_t.u('TA'), plt_t.u('A'), plt_t.u('O'),
                        jsonb_build_object('enabled', true, 'kill_reason', NULL, 'features', NULL, 'provider_id', NULL,
                                           'tenant_monthly_tokens', 5000000, 'tenant_monthly_cost', NULL, 'user_monthly_tokens', NULL,
                                           'max_concurrent_runs', NULL, 'allow_tenant_provider', NULL,
                                           'expires_at', to_jsonb(now() + interval '30 days')));
  PERFORM plt_t.fails('T29 a pure kill takes no approval',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, kill_reason, reason, created_by, approval_id)
              VALUES (%L, false, 'kill', 'kill with a stray approval', %L, %L)$q$, plt_t.u('TA'), plt_t.u('A'), v_ap), 'HK_PLT_APPROVAL_MISMATCH%');
  INSERT INTO platform.ai_tenant_override (tenant_id, enabled, tenant_monthly_tokens, reason, created_by, approval_id, expires_at)
  VALUES (plt_t.u('TA'), true, 5000000, 'pilot customer needs more tokens', plt_t.u('A'), v_ap, now() + interval '30 days');
  PERFORM plt_t.ok('T29 approval consumed by the override',
    (SELECT status = 'consumed' FROM platform.approval_request WHERE id = v_ap));
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  PERFORM plt_t.fails('T29 override creator needs platform.ai.manage',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, kill_reason, reason, created_by)
              VALUES (%L, false, 'kill', 'sales tries to kill the assistant', %L)$q$, plt_t.u('TB'), plt_t.u('SL')), 'HK_PLT_PERMISSION%');
  PERFORM plt_t.fails('T29 overrides never deleted', $q$DELETE FROM platform.ai_tenant_override$q$, '%permission denied%');
  -- کلید قطع سراسری ff.ai.assistant (ops_kill_switch): خاموشی هر هدف منطبق غالب است
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.ok('T29 assistant kill switch seeded on', platform.flag_on_for_tenant('ff.ai.assistant', plt_t.u('TA'), 'pro', 'cell-01'));
  INSERT INTO platform.feature_flag_target (flag_key, target_kind, target_id, is_on) VALUES
    ('ff.ai.assistant', 'cell', 'cell-01', false), ('ff.ai.assistant', 'tenant', plt_t.u('TA')::text, true);
  PERFORM plt_t.ok('T29 ops kill: an off target wins over an on target',
    NOT platform.flag_on_for_tenant('ff.ai.assistant', plt_t.u('TA'), 'pro', 'cell-01'));
  PERFORM plt_t.ok('T29 ops kill: other cells unaffected', platform.flag_on_for_tenant('ff.ai.assistant', plt_t.u('TB'), 'pro', 'cell-02'));
  PERFORM plt_t.ok('T29 flag change queues propagation',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.flag.propagate' AND payload->>'flag_key' = 'ff.ai.assistant'));
  INSERT INTO platform.feature_flag_target (flag_key, target_kind, target_id, is_on) VALUES ('ff.fast_sync', 'cell', 'cell-02', false);
  PERFORM plt_t.ok('T29 release flag: cell target beats rollout', NOT platform.flag_on_for_tenant('ff.fast_sync', plt_t.u('TB'), NULL, 'cell-02'));
  INSERT INTO platform.feature_flag_target (flag_key, target_kind, target_id, is_on) VALUES ('ff.fast_sync', 'tenant', plt_t.u('TB')::text, true);
  PERFORM plt_t.ok('T29 release flag: tenant target beats cell target', platform.flag_on_for_tenant('ff.fast_sync', plt_t.u('TB'), NULL, 'cell-02'));
  PERFORM plt_t.ok('T29 assistant meters in the catalog',
    (SELECT count(*) = 3 FROM platform.feature WHERE key IN ('ai.tokens','ai.cost','ai.runs') AND kind = 'meter'));
END $$;

-- T30 پیامک خط پلتفرم: حساب سرویس‌دهنده، الگو، نگاشت کد
DO $$
DECLARE
  v_a1 uuid; v_a2 uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.sms_provider_account (provider, role, sender_line, secret_ref)
  VALUES ('kavenegar', 'primary', '10004346', 'openbao://kv/sms/kavenegar') RETURNING id INTO v_a1;
  INSERT INTO platform.sms_provider_account (provider, role, sender_line, secret_ref, single_part_chars, multi_part_chars)
  VALUES ('smsir', 'fallback', '30007732', 'openbao://kv/sms/smsir', 70, 66) RETURNING id INTO v_a2;
  PERFORM plt_t.fails('T30 one active primary account',
    $q$INSERT INTO platform.sms_provider_account (provider, role, sender_line, secret_ref) VALUES ('melipayamak', 'primary', '50001', 'openbao://kv/sms/mp')$q$,
    '%sms_one_primary%');
  PERFORM plt_t.fails('T30 multipart part not longer than single',
    $q$INSERT INTO platform.sms_provider_account (provider, role, sender_line, secret_ref, single_part_chars, multi_part_chars)
       VALUES ('ippanel', 'fallback', '30001', 'openbao://kv/sms/ip', 70, 71)$q$,
    '%sms_provider_account_check%');
  PERFORM plt_t.fails('T30 body placeholder must be declared',
    $q$INSERT INTO platform.sms_template (key, purpose, body_fa, variables) VALUES ('hk-otp', 'otp', 'کد ورود شما: {code}', '{}')$q$,
    'HK_PLT_SMS_TEMPLATE_VARS%');
  PERFORM plt_t.fails('T30 declared variable must appear in the body',
    $q$INSERT INTO platform.sms_template (key, purpose, body_fa, variables) VALUES ('hk-otp', 'otp', 'کد ورود شما', '{code}')$q$,
    'HK_PLT_SMS_TEMPLATE_VARS%');
  INSERT INTO platform.sms_template (key, purpose, body_fa, variables) VALUES
    ('hk-otp', 'otp', 'کد ورود شما: {code}', '{code}'),
    ('hk-renewal', 'billing', 'اشتراک {tenant} تا {days} روز دیگر تمام می‌شود', '{tenant,days}');
  INSERT INTO platform.sms_template_code (template_key, provider_account_id, provider_code, approval_status) VALUES
    ('hk-otp', v_a1, 'otp-login', 'approved'), ('hk-otp', v_a2, '100200', 'pending');
  PERFORM plt_t.ok('T30 coverage lists pending and missing codes', (SELECT count(*) = 3 FROM platform.v_sms_template_coverage));
  PERFORM plt_t.fails('T30 template purpose immutable',
    $q$UPDATE platform.sms_template SET purpose = 'marketing' WHERE key = 'hk-otp'$q$, 'HK_PLT_IMMUTABLE_FIELD%');
END $$;

-- T31 تغییر پلن از دورهٔ بعد (تنزل یا تغییر دوره؛ ارتقای فوری با صورتحساب تناسبی در سرویس)
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.fails('T31 next plan must be a published plan',
    format($q$UPDATE platform.subscription SET next_plan_version_id = %L WHERE tenant_id = %L AND status <> 'cancelled'$q$, plt_t.u('PV5'), plt_t.u('TA')),
    'HK_PLT_PLAN_NOT_AVAILABLE%');
  PERFORM plt_t.fails('T31 next plan cannot be an addon',
    format($q$UPDATE platform.subscription SET next_plan_version_id = %L WHERE tenant_id = %L AND status <> 'cancelled'$q$, plt_t.u('PV2'), plt_t.u('TA')),
    'HK_PLT_PLAN_NOT_AVAILABLE%');
  UPDATE platform.subscription SET next_plan_version_id = plt_t.u('PV1'), next_billing_period = 'P1Y'
   WHERE tenant_id = plt_t.u('TA') AND status <> 'cancelled';
  PERFORM plt_t.fails('T31 next billing period from the catalog',
    format($q$UPDATE platform.subscription SET next_billing_period = 'P5Y' WHERE tenant_id = %L AND status <> 'cancelled'$q$, plt_t.u('TA')),
    '%subscription_next_billing_period_check%');
END $$;

-- =====================================================================
-- T34 دور آشتی بخش‌ها و تصمیم‌های دور سوم مالک (RV-X2-11، RV-ARCH-07، RV-CORE-21، RV-X1-12، RV-X1-06، D3-1، D3-2، D3-3، D3-5)
-- =====================================================================
-- T34a (hk_platform_app) قرارداد provisioning و hkstate/1، تنظیم پلتفرم، جابه‌جایی با حصار و نسخهٔ بازنشسته، کمینهٔ سیستم‌عامل
DO $$
DECLARE
  v_doc jsonb; v_ents jsonb; v_exp uuid; v_rc platform.tenant_retired_copy%ROWTYPE; v_cmd uuid := plt_t.u('CMD1');
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  -- RV-X2-11: کلیدهای شمارشی صفحهٔ داده همان کلیدهای سقف سخت هسته‌اند و هر کلید صفحهٔ داده نقطه‌دار است
  PERFORM plt_t.ok('T34 data-plane keys of the counted limits are the core hard-cap keys',
    (SELECT array_agg(data_plane_key ORDER BY key) FROM platform.feature
      WHERE key IN ('limit.branches','limit.companies','limit.pos_devices','limit.users'))
    = ARRAY['core.branches','core.companies','core.devices.active','core.members.active']
    AND NOT EXISTS (SELECT 1 FROM platform.feature WHERE data_plane_key !~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$'));
  -- مستأجر تازه: هیچ سند حالت مطلوبی پیش از ack فرمان tenant.provision
  INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES (plt_t.u('TG'), 'new-g', 'فروشگاه تازه', 'saas_shared');
  INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (plt_t.u('TG'), 'new-g', 'cell-01', 'pooled');
  PERFORM plt_t.ok('T34 creation of a provisioning tenant queues no desired-state build',
    NOT EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND payload->>'tenant_id' = plt_t.u('TG')::text));
  v_doc := jsonb_build_object('format','hkstate/1','version',1,'tenant_id',plt_t.u('TG'),'status','active','entitlements','[]'::jsonb);
  PERFORM plt_t.fails('T34 no desired state before the provision ack',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc),
    'HK_PLT_DOCUMENT_MISMATCH: no desired state before the provisioning command is acknowledged%');
  -- فرمان tenant.provision: payload همان آرگومان‌های core.provision_tenant و command_id = شناسهٔ فرمان (02 §۵.۲۱)
  PERFORM plt_t.fails('T34 provision payload carries every core.provision_tenant argument',
    format($q$INSERT INTO platform.cell_command (id, cell_id, tenant_id, kind, payload, signature, kid, expires_at)
              VALUES (%L, 'cell-01', %L, 'tenant.provision', jsonb_build_object('command_id', %L, 'slug', 'new-g'), plt_t.sig(), 'k', now() + interval '1 hour')$q$,
           v_cmd, plt_t.u('TG'), v_cmd),
    'HK_PLT_DOCUMENT_MISMATCH: tenant.provision payload%');
  PERFORM plt_t.fails('T34 provision command_id is the command id (idempotency key)',
    format($q$INSERT INTO platform.cell_command (id, cell_id, tenant_id, kind, payload, signature, kid, expires_at)
              VALUES (%L, 'cell-01', %L, 'tenant.provision', jsonb_build_object('command_id', gen_random_uuid(), 'slug', 'new-g', 'display_name', 'فروشگاه تازه',
                      'owner_mobile', '09120000009', 'owner_name', 'مالک', 'company_code', 'main', 'company_name', 'فروشگاه تازه', 'locale', 'fa-IR',
                      'timezone', 'Asia/Tehran', 'deployment', 'saas_shared'), plt_t.sig(), 'k', now() + interval '1 hour')$q$,
           v_cmd, plt_t.u('TG')),
    'HK_PLT_DOCUMENT_MISMATCH: tenant.provision payload%');
  PERFORM plt_t.fails('T34 provision slug and deployment are the registry''s',
    format($q$INSERT INTO platform.cell_command (id, cell_id, tenant_id, kind, payload, signature, kid, expires_at)
              VALUES (%L, 'cell-01', %L, 'tenant.provision', jsonb_build_object('command_id', %L, 'slug', 'new-g', 'display_name', 'فروشگاه تازه',
                      'owner_mobile', '09120000009', 'owner_name', 'مالک', 'company_code', 'main', 'company_name', 'فروشگاه تازه', 'locale', 'fa-IR',
                      'timezone', 'Asia/Tehran', 'deployment', 'onprem'), plt_t.sig(), 'k', now() + interval '1 hour')$q$,
           v_cmd, plt_t.u('TG'), v_cmd),
    'HK_PLT_DOCUMENT_MISMATCH: tenant.provision payload%');
  INSERT INTO platform.cell_command (id, cell_id, tenant_id, kind, payload, signature, kid, expires_at, created_by)
  VALUES (v_cmd, 'cell-01', plt_t.u('TG'), 'tenant.provision',
          jsonb_build_object('command_id', v_cmd, 'slug', 'new-g', 'display_name', 'فروشگاه تازه', 'owner_mobile', '09120000009',
                             'owner_name', 'مالک', 'company_code', 'main', 'company_name', 'فروشگاه تازه', 'locale', 'fa-IR',
                             'timezone', 'Asia/Tehran', 'deployment', 'saas_shared', 'industry_packs', jsonb_build_array('general')),
          plt_t.sig(), 'control-2026a', now() + interval '1 hour', plt_t.u('A'));
  UPDATE platform.cell_command SET status = 'delivered' WHERE id = v_cmd;
  UPDATE platform.cell_command SET status = 'succeeded', result = jsonb_build_object('core_tenant_id', plt_t.u('TG')) WHERE id = v_cmd;
  UPDATE platform.tenant_placement SET state = 'active' WHERE tenant_id = plt_t.u('TG');
  PERFORM plt_t.ok('T34 a placement change of a provisioning tenant queues no desired-state build',
    NOT EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND payload->>'tenant_id' = plt_t.u('TG')::text));
  INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (plt_t.u('TG'), 0, 'trial', 'system', 'provisioned');
  PERFORM plt_t.ok('T34 the provision ack transition queues the first desired-state build',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND dedupe_key = 'lifecycle:' || plt_t.u('TG') || ':2'));
  PERFORM plt_t.ok('T34 core.tenant.provisioned is the provision ack on the uplink catalog',
    EXISTS (SELECT 1 FROM platform.uplink_event_type WHERE event_type = 'core.tenant.provisioned' AND producer = 'core' AND scope = 'tenant'));
  -- hkstate/1: entitlements آرایهٔ {key, enabled, limit, enforcement} و هرگز provisioning
  v_ents := platform.hkstate_entitlements(plt_t.u('TG'));
  PERFORM plt_t.ok('T34 entitlements of a tenant without a plan carry the platform settings only (D3-3 retention, D4-4 POS offline cap)',
    v_ents = '[{"key": "migration.rehearsal.retention_days", "limit": 30, "enabled": true, "enforcement": "hard"},
               {"key": "pos.offline.max_hours", "limit": 72, "enabled": true, "enforcement": "hard"}]'::jsonb);
  v_doc := jsonb_build_object('format','hkstate/1','version',1,'tenant_id',plt_t.u('TG'),'status','provisioning','entitlements',v_ents);
  PERFORM plt_t.fails('T34 hkstate never carries provisioning',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc),
    'HK_PLT_DOCUMENT_MISMATCH: desired status must be a data-plane status other than provisioning%');
  PERFORM plt_t.fails('T34 entitlements is an array, not an object',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','{"core.companies": {"limit": 1}}'::jsonb)),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T34 entitlement keys are core feature keys (dotted)',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','[{"key": "users", "enabled": true, "limit": 5, "enforcement": "hard"}]'::jsonb)),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T34 entitlement element has exactly key, enabled, limit, enforcement',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','[{"key": "core.companies", "enabled": true, "limit": 1, "enforcement": "hard", "overage_pct": 10}]'::jsonb)),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T34 entitlement enforcement is hard or soft',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','[{"key": "core.companies", "enabled": true, "limit": 1, "enforcement": "strict"}]'::jsonb)),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T34 entitlement limit is a non-negative integer or null',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','[{"key": "core.companies", "enabled": true, "limit": -1, "enforcement": "hard"}]'::jsonb)),
    '%desired_state_document_shape%');
  PERFORM plt_t.fails('T34 entitlement keys are unique',
    format($q$INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause) VALUES (%L, 1, %L, plt_t.h('g1'), plt_t.sig(), 'k', 'lifecycle')$q$,
           plt_t.u('TG'), v_doc || jsonb_build_object('status','active','entitlements','[{"key": "core.companies", "enabled": true, "limit": 1, "enforcement": "hard"}, {"key": "core.companies", "enabled": true, "limit": 2, "enforcement": "soft"}]'::jsonb)),
    '%desired_state_document_shape%');
  v_doc := v_doc || jsonb_build_object('status','active');
  INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
  VALUES (plt_t.u('TG'), 1, v_doc, plt_t.h(v_doc::text), plt_t.sig(), 'control-2026a', 'lifecycle');
  v_ents := platform.hkstate_entitlements(plt_t.u('TA'));
  PERFORM plt_t.ok('T34 plan entitlements map to core keys and pass the hkstate shape',
    platform.hkstate_entitlements_valid(v_ents)
    AND EXISTS (SELECT 1 FROM jsonb_array_elements(v_ents) e WHERE e->>'key' = 'core.members.active' AND jsonb_typeof(e->'limit') = 'number')
    AND EXISTS (SELECT 1 FROM jsonb_array_elements(v_ents) e WHERE e->>'key' = 'modules.pos')
    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v_ents) e WHERE e->>'key' IN ('users','companies','credit.sms_parts')));
  -- D3-3: مدت نگهداری شرکت آزمایشی تنظیم پلتفرم است (بازهٔ ۱..۳۶۵، مجوز جدا)، قابل‌فروش نیست و به همهٔ مستأجرها می‌رسد
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T34 changing a platform setting needs platform.settings.manage',
    format($q$UPDATE platform.platform_setting SET limit_value = 45, updated_by = %L WHERE feature_key = 'migration.rehearsal.retention_days'$q$, plt_t.u('S')),
    'HK_PLT_PERMISSION: changing a platform setting needs platform.settings.manage%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T34 rehearsal retention stays within 1..365 days',
    format($q$UPDATE platform.platform_setting SET limit_value = 400, updated_by = %L WHERE feature_key = 'migration.rehearsal.retention_days'$q$, plt_t.u('A')),
    '%platform_setting_bounds%');
  PERFORM plt_t.fails('T34 setting bounds change only by migration',
    format($q$UPDATE platform.platform_setting SET limit_value = 45, updated_by = %L, max_value = 9999 WHERE feature_key = 'migration.rehearsal.retention_days'$q$, plt_t.u('A')),
    '%permission denied%');
  UPDATE platform.platform_setting SET limit_value = 45, updated_by = plt_t.u('A') WHERE feature_key = 'migration.rehearsal.retention_days';
  PERFORM plt_t.ok('T34 the setting reaches every tenant entitlement and queues their desired-state builds',
    (SELECT limit_value = 45 AND enforcement = 'hard' FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'migration.rehearsal.retention_days')
    AND EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND dedupe_key = 'setting:migration.rehearsal.retention_days:2:' || plt_t.u('TB')));
  PERFORM plt_t.fails('T34 platform settings are never deleted', $q$DELETE FROM platform.platform_setting$q$, '%permission denied%');
  PERFORM plt_t.fails('T34 a platform setting is never a pricing basis',
    format($q$WITH p AS (INSERT INTO platform.price (product_version_id, billing_period) VALUES (%L, 'P2Y') RETURNING id)
              INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, unit_amount) SELECT id, 1, 'per_unit', 'migration.rehearsal.retention_days', 1 FROM p$q$,
           plt_t.u('PV5')),
    'HK_PLT_PRICE_SHAPE: migration.rehearsal.retention_days is a platform setting or platform cost%');
  -- D3-5: پیامک امنیتی هزینهٔ پلتفرم است و هرگز رزرو اعتبار مستأجر نیست؛ سنجهٔ صفحهٔ کنترل هم رزرو نمی‌شود
  PERFORM plt_t.fails('T34 security SMS is never a tenant credit reservation',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (%L, 'meter.sms_security_parts', 0, 'reserve', 10, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RESERVATION_SHAPE: meter.sms_security_parts is not a prepaid credit distributed to the cell%');
  PERFORM plt_t.fails('T34 a control-plane meter is never reserved',
    format($q$INSERT INTO platform.credit_reservation (tenant_id, service_key, seq, kind, units, unit_amount, cumulative_units) VALUES (%L, 'meter.invoices_issued', 0, 'reserve', 10, 0, 0)$q$, plt_t.u('TA')),
    'HK_PLT_RESERVATION_SHAPE: meter.invoices_issued is not a prepaid credit%');
  PERFORM plt_t.ok('T34 security SMS meter is platform cost, not billable, never on the cell cap',
    (SELECT kind = 'meter' AND NOT billable AND data_plane_key IS NULL AND enforcement = 'control_plane' FROM platform.feature WHERE key = 'meter.sms_security_parts'));
  INSERT INTO platform.reminder (subject_type, subject_id, tenant_id, kind, anchor_date, channel, scheduled_for)
  VALUES ('wallet', platform.wallet_for('tenant', plt_t.u('TA')), plt_t.u('TA'), 'sms_credit_low', current_date, 'email', now());
  -- D3-1: ابزار انتقال دادهٔ ویندوز هرگز کمینه‌ای بالاتر از Windows 10 / Server 2016 (NT 10.0، ساخت ۱۰۲۴۰) نمی‌خواهد
  PERFORM plt_t.fails('T34 migration agent declares its minimum Windows build',
    $q$INSERT INTO platform.client_release (app, platform, channel, version, min_supported_version, artifact_ref, sha256, size_bytes, signature, kid)
       VALUES ('migration_agent', 'windows', 'stable', '2026.12.0', '2026.12.0', 'files/agent.msi', plt_t.h('ma'), 100, plt_t.sig(), 'release-2026a')$q$,
    '%client_release_migration_agent_min_os%');
  PERFORM plt_t.fails('T34 migration agent never drops early Windows 10 builds',
    $q$INSERT INTO platform.client_release (app, platform, channel, version, min_supported_version, artifact_ref, sha256, size_bytes, signature, kid, min_os_build)
       VALUES ('migration_agent', 'windows', 'stable', '2026.12.0', '2026.12.0', 'files/agent.msi', plt_t.h('ma'), 100, plt_t.sig(), 'release-2026a', 14393)$q$,
    '%client_release_migration_agent_min_os%');
  INSERT INTO platform.client_release (app, platform, channel, version, min_supported_version, artifact_ref, sha256, size_bytes, signature, kid, min_os_build)
  VALUES ('migration_agent', 'windows', 'stable', '2026.12.0', '2026.12.0', 'files/agent.msi', plt_t.h('ma'), 100, plt_t.sig(), 'release-2026a', 10240);
  -- D3-2: بستهٔ قواعد قانونی به هر نصب زنده، بی هیچ شرط پشتیبانی یا لایسنس
  PERFORM plt_t.ok('T34 no support-gated rules distribution remains',
    NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'platform' AND table_name = 'rules_package' AND column_name = 'distribution'));
  PERFORM plt_t.ok('T34 every live installation is eligible for every published rules package',
    (SELECT count(*) FROM platform.v_installation_rules_eligibility)
    = (SELECT count(*) FROM platform.installation WHERE status IN ('pending_activation','active'))
      * (SELECT count(*) FROM platform.rules_package WHERE status = 'published')
    AND (SELECT count(*) FROM platform.v_installation_rules_eligibility) > 0
    AND pg_get_viewdef('platform.v_installation_rules_eligibility'::regclass) NOT LIKE '%license%');
  -- RV-X1-06: نگاشت نوع نگاشت سلول به نوع فرهنگ همان جدول 60 است
  PERFORM plt_t.ok('T34 migration mapping kinds map like migration.mapping_dict_kind',
    (SELECT bool_and(platform.migration_dict_kind(k) IS NOT DISTINCT FROM e)
       FROM (VALUES ('column','header_synonym'), ('value_unit','value_alias'), ('value_tax_rate','value_alias'),
                    ('value_person_type','value_alias'), ('value_cheque_status','value_alias'), ('value_bool','value_alias'),
                    ('account',NULL), ('dimension',NULL), ('party_link',NULL), ('item_link',NULL), ('bank_account',NULL),
                    ('cash_box',NULL), ('warehouse',NULL), ('currency',NULL)) v(k, e)));
  -- RV-ARCH-07: صدور جابه‌جایی فقط پس از اعمال exporting در سلول و با تخلیه؛ نسخهٔ مبدأ بازنشسته در exporting می‌ماند
  UPDATE platform.tenant_placement SET state = 'moving', move_target_mode = 'pooled', move_target_cell_id = 'cell-02', move_keep_source_days = 30
   WHERE tenant_id = plt_t.u('TB');
  -- گام ۱: شروع جابه‌جایی در همان تراکنش ساخت سند exporting را صف می‌کند (وضعیت صفحهٔ داده به state جای‌گذاری بسته است)
  PERFORM plt_t.ok('T34 starting a move queues the exporting desired-state build in the same transaction',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND payload->>'tenant_id' = plt_t.u('TB')::text
                                         AND payload->>'cause' = 'placement' AND payload->>'placement_state' = 'moving'
                                         AND concurrency_key = 'ds:' || plt_t.u('TB')::text)
    AND platform.data_plane_status((SELECT status FROM platform.tenant WHERE id = plt_t.u('TB')), 'moving') = 'exporting');
  PERFORM plt_t.fails('T34 export purpose from the core vocabulary',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', '{"purpose": "data_request"}', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_DOCUMENT_MISMATCH: tenant.export purpose%');
  PERFORM plt_t.fails('T34 move export waits until the cell applied exporting',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', '{"purpose": "move_placement", "drain": true}', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_EXPORT_NOT_FENCED: the cell has not applied the exporting desired state yet%');
  v_doc := jsonb_build_object('format','hkstate/1','version',1,'tenant_id',plt_t.u('TB'),'status','exporting','entitlements',platform.hkstate_entitlements(plt_t.u('TB')));
  INSERT INTO platform.desired_state (tenant_id, version, document, document_sha256, signature, kid, cause)
  VALUES (plt_t.u('TB'), 1, v_doc, plt_t.h(v_doc::text), plt_t.sig(), 'control-2026a', 'placement');
  PERFORM plt_t.fails('T34 a published but unapplied exporting document is not enough',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', '{"purpose": "move_placement", "drain": true}', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_EXPORT_NOT_FENCED: the cell has not applied the exporting desired state yet%');
  UPDATE platform.tenant_runtime SET applied_version = 1, applied_at = now() WHERE tenant_id = plt_t.u('TB');
  PERFORM plt_t.fails('T34 move export drains older writers before the snapshot',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', '{"purpose": "move_placement"}', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_EXPORT_NOT_FENCED: a move export drains older writers%');
  PERFORM plt_t.fails('T34 move export purpose matches the declared move',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.export', '{"purpose": "move_to_onprem", "drain": true}', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_EXPORT_NOT_FENCED: a move export needs a declared move%');
  INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at, created_by)
  VALUES ('cell-01', plt_t.u('TB'), 'tenant.export', '{"purpose": "move_placement", "drain": true}', plt_t.sig(), 'control-2026a', now() + interval '1 day', plt_t.u('A'))
  RETURNING id INTO v_exp;
  UPDATE platform.cell_command SET status = 'delivered' WHERE id = v_exp;
  UPDATE platform.cell_command SET status = 'succeeded', result = '{"export_id": "x", "control_totals": {}}' WHERE id = v_exp;
  PERFORM plt_t.ok('T34 an offboarding export needs no move',
    platform.data_plane_status('cancelled', 'active') = 'read_only');
  UPDATE platform.tenant_placement SET state = 'active', cell_id = 'cell-02' WHERE tenant_id = plt_t.u('TB');
  -- گام ۵: پایان جابه‌جایی سند active را برای سلول مقصد صف می‌کند
  PERFORM plt_t.ok('T34 completing the move queues the active desired-state build for the target cell',
    EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build' AND payload->>'tenant_id' = plt_t.u('TB')::text
                                         AND payload->>'cause' = 'placement' AND payload->>'placement_state' = 'active'));
  SELECT * INTO v_rc FROM platform.tenant_retired_copy WHERE tenant_id = plt_t.u('TB') AND cell_id = 'cell-01';
  PERFORM plt_t.ok('T34 completing the move retires the source copy for the keep-source period',
    v_rc.id IS NOT NULL AND v_rc.purged_at IS NULL AND v_rc.purge_after BETWEEN now() + interval '29 days' AND now() + interval '31 days');
  PERFORM plt_t.ok('T34 the retired source copy is a cell tombstone kept in exporting',
    EXISTS (SELECT 1 FROM platform.v_tenant_tombstone WHERE tenant_id = plt_t.u('TB') AND scope = 'cell_copy' AND cell_id = 'cell-01'
                                                         AND action = 'keep_exporting'));
  PERFORM plt_t.ok('T34 a purged tenant is a tenant-wide tombstone',
    EXISTS (SELECT 1 FROM platform.v_tenant_tombstone WHERE tenant_id = plt_t.u('TD') AND scope = 'tenant' AND action = 'purge' AND since IS NOT NULL));
  PERFORM plt_t.fails('T34 the retired copy is kept until purge_after',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_PURGE_PRECONDITION: the retired copy is kept until%');
  PERFORM plt_t.fails('T34 purge targets the live cell or a retired copy only',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-ded', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_COMMAND_WRONG_CELL: purge targets%');
  PERFORM plt_t.fails('T34 a cell holding an unpurged copy is no move target',
    format($q$UPDATE platform.tenant_placement SET state = 'moving', move_target_mode = 'pooled', move_target_cell_id = 'cell-01' WHERE tenant_id = %L$q$, plt_t.u('TB')),
    'HK_PLT_PLACEMENT_MOVE: the move target still holds an unpurged retired copy%');
  PERFORM plt_t.fails('T34 retired copies follow the placement only',
    format($q$INSERT INTO platform.tenant_retired_copy (tenant_id, cell_id, purge_after) VALUES (%L, 'cell-01', now() + interval '1 day')$q$, plt_t.u('TA')),
    'HK_PLT_DERIVED_COLUMN: retired copies follow the placement and the purge command%');
  PERFORM plt_t.fails('T34 a retired copy is not marked purged by hand',
    format($q$UPDATE platform.tenant_retired_copy SET purged_at = now(), purge_command_id = %L WHERE id = %L$q$, v_exp, v_rc.id),
    'HK_PLT_DERIVED_COLUMN%');
  PERFORM plt_t.fails('T34 retired copies are never deleted', $q$DELETE FROM platform.tenant_retired_copy$q$, '%permission denied%');
END $$;

-- T34b (hk_platform_ingest) آینهٔ رضایت از payload سه‌بخشی core.support_access.*، وضعیت توزیع قواعد فقط از دستهٔ سلولی،
-- کار تمرینی و شمار شرکت آزمایشی، پیامک امنیتی
RESET ROLE;
SET ROLE hk_platform_ingest;
DO $$
DECLARE
  v_g uuid := plt_t.u('G9'); v_r uuid := plt_t.u('G10'); v_t0 timestamptz := date_trunc('second', now());
BEGIN
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (plt_t.u('UB6'), 'cell', 'cell-02', plt_t.u('TA'), 'events', 8, plt_t.h('ub6')),
         (plt_t.u('UB7'), 'cell', 'cell-ded', plt_t.u('TE'), 'events', 1, plt_t.h('ub7')),
         (plt_t.u('UB8'), 'cell', 'cell-02', NULL, 'events', 2, plt_t.h('ub8'));
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB6')::text, true);
  PERFORM plt_t.fails('T34 consent payload carries all seven grant fields',
    format($q$SELECT platform.support_consent_mirror(%L, jsonb_build_object('grant_id', %L, 'grantee_kind', 'platform_support', 'access_mode', 'read_only'))$q$,
           plt_t.u('TA'), v_g),
    'HK_PLT_DOCUMENT_MISMATCH: core.support_access payload%');
  -- uplink نامرتب: «کوتاه شد» پیش از «داده شد» می‌رسد
  PERFORM platform.support_consent_mirror(plt_t.u('TA'), jsonb_build_object('grant_id', v_g, 'grantee_kind', 'platform_support',
            'access_mode', 'read_only', 'starts_at', v_t0, 'expires_at', v_t0 + interval '1 day', 'max_session_minutes', 60, 'revoked_at', NULL));
  PERFORM platform.support_consent_mirror(plt_t.u('TA'), jsonb_build_object('grant_id', v_g, 'grantee_kind', 'platform_support',
            'access_mode', 'read_only', 'starts_at', v_t0, 'expires_at', v_t0 + interval '2 days', 'max_session_minutes', 60, 'revoked_at', NULL));
  PERFORM plt_t.ok('T34 a late granted event never extends the mirrored consent',
    (SELECT expires_at = v_t0 + interval '1 day' AND revoked_at IS NULL AND reseller_id IS NULL AND batch_id = plt_t.u('UB6')
       FROM platform.support_consent WHERE tenant_id = plt_t.u('TA') AND grant_id = v_g));
  PERFORM platform.support_consent_mirror(plt_t.u('TA'), jsonb_build_object('grant_id', v_g, 'grantee_kind', 'platform_support',
            'access_mode', 'read_only', 'starts_at', v_t0, 'expires_at', v_t0 + interval '1 day', 'max_session_minutes', 60, 'revoked_at', v_t0 + interval '1 hour'));
  PERFORM platform.support_consent_mirror(plt_t.u('TA'), jsonb_build_object('grant_id', v_g, 'grantee_kind', 'platform_support',
            'access_mode', 'read_only', 'starts_at', v_t0, 'expires_at', v_t0 + interval '1 day', 'max_session_minutes', 60, 'revoked_at', v_t0 + interval '2 hours'));
  PERFORM plt_t.ok('T34 the first revocation sticks (replay is idempotent)',
    (SELECT revoked_at = v_t0 + interval '1 hour' FROM platform.support_consent WHERE tenant_id = plt_t.u('TA') AND grant_id = v_g));
  PERFORM plt_t.fails('T34 consent content must match the mirrored grant',
    format($q$SELECT platform.support_consent_mirror(%L, jsonb_build_object('grant_id', %L, 'grantee_kind', 'platform_support',
              'access_mode', 'read_write', 'starts_at', %L::timestamptz, 'expires_at', %L::timestamptz, 'max_session_minutes', 60, 'revoked_at', NULL))$q$,
           plt_t.u('TA'), v_g, v_t0, v_t0 + interval '1 day'),
    'HK_PLT_IMMUTABLE_FIELD: consent event content differs from the mirrored grant%');
  PERFORM platform.support_consent_mirror(plt_t.u('TA'), jsonb_build_object('grant_id', v_r, 'grantee_kind', 'reseller',
            'access_mode', 'read_only', 'starts_at', v_t0, 'expires_at', v_t0 + interval '3 days', 'max_session_minutes', 120, 'revoked_at', NULL));
  PERFORM plt_t.ok('T34 a reseller consent is for the tenant''s reseller of record',
    (SELECT reseller_id = plt_t.u('R1') FROM platform.support_consent WHERE tenant_id = plt_t.u('TA') AND grant_id = v_r));
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB7')::text, true);
  PERFORM plt_t.fails('T34 no reseller consent without a reseller of record',
    format($q$SELECT platform.support_consent_mirror(%L, jsonb_build_object('grant_id', %L, 'grantee_kind', 'reseller',
              'access_mode', 'read_only', 'starts_at', now(), 'expires_at', now() + interval '1 day', 'max_session_minutes', 60, 'revoked_at', NULL))$q$,
           plt_t.u('TE'), plt_t.u('G11')),
    'HK_PLT_CONSENT_GRANTEE: a reseller consent needs a reseller of record%');
  -- RV-X1-12: وضعیت توزیع قواعد فقط از دستهٔ سطح سلول (tenant_id NULL)
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB6')::text, true);
  PERFORM plt_t.fails('T34 a tenant batch never writes rules distribution status',
    $q$INSERT INTO platform.rules_distribution (package_id, target_kind, target_id, status) VALUES ('70000000-0000-7000-8000-000000006000', 'cell', 'cell-02', 'active')$q$,
    'HK_PLT_UPLINK_FOREIGN_TENANT: rules distribution status comes only from cell-level batches%');
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB8')::text, true);
  INSERT INTO platform.rules_distribution (package_id, target_kind, target_id, status, golden_ok)
  VALUES ('70000000-0000-7000-8000-000000006000', 'cell', 'cell-02', 'active', true)
  ON CONFLICT (package_id, target_kind, target_id) DO UPDATE SET status = EXCLUDED.status, golden_ok = EXCLUDED.golden_ok, reported_at = now();
  UPDATE platform.rules_distribution SET status = 'superseded', reported_at = now()
   WHERE package_id = '70000000-0000-7000-8000-000000006000' AND target_kind = 'cell' AND target_id = 'cell-02';
  PERFORM plt_t.ok('T34 cell-level rules.package events set distribution status (superseded included)',
    (SELECT status = 'superseded' AND golden_ok FROM platform.rules_distribution
      WHERE package_id = '70000000-0000-7000-8000-000000006000' AND target_kind = 'cell' AND target_id = 'cell-02'));
  PERFORM plt_t.ok('T34 rules.package.* are cell-scoped catalog events; tenant events are tenant-scoped',
    NOT EXISTS (SELECT 1 FROM platform.uplink_event_type WHERE (event_type LIKE 'rules.package.%') <> (scope = 'cell')));
  -- D3-3: کار تمرینی رایگان و پرچمش ثابت؛ شمار شرکت آزمایشی فقط برای نمایش
  PERFORM set_config('app.uplink_batch_id', plt_t.u('UB6')::text, true);
  INSERT INTO platform.migration_job_stat (tenant_id, job_id, source_system, channel, rehearsal, batch_id, status, source_event_at)
  VALUES (plt_t.u('TA'), plt_t.u('G11'), 'sepidar', 'backup', true, plt_t.u('UB6'), 'running', now());
  PERFORM plt_t.fails('T34 a rehearsal job stays a rehearsal job',
    format($q$UPDATE platform.migration_job_stat SET rehearsal = false WHERE job_id = %L$q$, plt_t.u('G11')),
    'HK_PLT_IMMUTABLE_FIELD: a rehearsal job stays a rehearsal job%');
  PERFORM plt_t.fails('T34 a rehearsal job is never tied to a paid service order',
    format($q$UPDATE platform.migration_job_stat SET service_order_id = %L WHERE tenant_id = %L AND job_id = %L$q$, plt_t.u('SO1'), plt_t.u('TA'), plt_t.u('G11')),
    '%migration_job_stat_rehearsal_unbilled%');
  UPDATE platform.tenant_runtime SET rehearsal_companies = 1 WHERE tenant_id = plt_t.u('TA');
  -- D3-5: پیامک امنیتی پس از تمام شدن اعتبار هم می‌رود و جدا سنجیده می‌شود
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id)
  VALUES (plt_t.u('TA'), plt_t.u('G10'), 'meter.sms_security_parts', 3, now(), current_date, plt_t.u('UB6'));
END $$;
RESET ROLE;
SET ROLE hk_platform_app;

-- T34d (hk_platform_app) نمای اعتبار پیامک: پیامک امنیتی هزینهٔ پلتفرم است و از اعتبار مستأجر کم نمی‌کند (D3-5)
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  PERFORM plt_t.ok('T34 security SMS is counted apart from the tenant credit',
    (SELECT security_parts_platform_cost = 3 AND remaining_parts = reserved_parts - used_parts AND reserved_parts = 65
       FROM platform.v_sms_credit_status WHERE tenant_id = plt_t.u('TA'))
    AND (SELECT used_parts FROM platform.v_sms_credit_status WHERE tenant_id = plt_t.u('TA'))
        = (SELECT coalesce(sum(quantity), 0) FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'meter.sms_parts'));
  PERFORM plt_t.ok('T34 the rehearsal company count is shown but never billed',
    (SELECT rehearsal_companies = 1 FROM platform.tenant_runtime WHERE tenant_id = plt_t.u('TA'))
    AND NOT EXISTS (SELECT 1 FROM platform.feature WHERE key LIKE '%rehearsal%' AND billable));
  -- D3-3 (08:CR-MG31): سفارش خدمت پولی فقط به کار زنده بسته می‌شود، نه به کار تمرینی شرکت آزمایشی
  PERFORM plt_t.fails('T34 a paid service order never links a rehearsal job',
    format($q$UPDATE platform.service_order SET migration_job_ref = %L WHERE id = %L$q$, plt_t.u('G11'), plt_t.u('SO1')),
    'HK_PLT_SERVICE_ORDER_REHEARSAL: a rehearsal migration job is free%');
  UPDATE platform.service_order SET migration_job_ref = '70000000-0000-7000-8000-00000000701f' WHERE id = plt_t.u('SO1');
  PERFORM plt_t.ok('T34 a paid service order links the live migration job',
    (SELECT migration_job_ref = '70000000-0000-7000-8000-00000000701f' FROM platform.service_order WHERE id = plt_t.u('SO1')));
END $$;

-- T36 (hk_platform_app) دور چهارم تصمیم‌های مالک، D4-4: «حداکثر کار صندوق بدون اینترنت پیش‌فرض ۷۲ ساعت؛ صاحب پلتفرم بعداً از پنل
-- تغییرش می‌دهد». تنظیم پلتفرم با بازهٔ امن، جایگزین مستأجر در همان بازه، رسیدن به حالت مطلوب، و ممیزی هر تغییر با کنشگر و قبلی/تازه.
DO $$
DECLARE v_seq bigint; a platform.audit_log%ROWTYPE; v_o uuid;
BEGIN
  PERFORM plt_t.ok('T36 D4-4 the POS offline cap is a non-billable data-plane platform setting, default 72 hours within 1..168',
    (SELECT limit_value = 72 AND min_value = 1 AND max_value = 168 FROM platform.platform_setting WHERE feature_key = 'pos.offline.max_hours')
    AND (SELECT NOT billable AND kind = 'limit' AND unit = 'hours' AND enforcement = 'data_plane' AND data_plane_key = 'pos.offline.max_hours'
           FROM platform.feature WHERE key = 'pos.offline.max_hours'));
  PERFORM plt_t.ok('T36 D4-4 every tenant gets the cap in its signed desired state (hard)',
    EXISTS (SELECT 1 FROM jsonb_array_elements(platform.hkstate_entitlements(plt_t.u('TA'))) e
             WHERE e->>'key' = 'pos.offline.max_hours' AND (e->>'limit')::int = 72 AND e->>'enforcement' = 'hard' AND (e->>'enabled')::boolean));
  PERFORM plt_t.fails('T36 D4-4 the cap is never sold in a plan',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, limit_value) VALUES (%L, 'pos.offline.max_hours', 240)$q$, plt_t.u('PV5')),
    'HK_PLT_ENTITLEMENT_SHAPE: pos.offline.max_hours is a platform setting or platform cost, never sold in a product%');
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T36 D4-4 changing the cap needs platform.settings.manage',
    format($q$UPDATE platform.platform_setting SET limit_value = 96, updated_by = %L WHERE feature_key = 'pos.offline.max_hours'$q$, plt_t.u('S')),
    'HK_PLT_PERMISSION: changing a platform setting needs platform.settings.manage%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T36 D4-4 the cap stays within the safe range (at most one week)',
    format($q$UPDATE platform.platform_setting SET limit_value = 169, updated_by = %L WHERE feature_key = 'pos.offline.max_hours'$q$, plt_t.u('A')),
    '%platform_setting_bounds%');
  PERFORM plt_t.fails('T36 D4-4 the cap is at least one hour',
    format($q$UPDATE platform.platform_setting SET limit_value = 0, updated_by = %L WHERE feature_key = 'pos.offline.max_hours'$q$, plt_t.u('A')),
    '%platform_setting_bounds%');
  SELECT coalesce(max(seq), 0) INTO v_seq FROM platform.audit_log;
  UPDATE platform.platform_setting SET limit_value = 96, updated_by = plt_t.u('A') WHERE feature_key = 'pos.offline.max_hours';
  SELECT * INTO a FROM platform.audit_log WHERE seq > v_seq AND action = 'platform.setting.changed';
  PERFORM plt_t.ok('T36 D4-4 changing the cap is audited in the platform chain: who, old and new',
    a.actor_kind = 'staff' AND a.actor_id = plt_t.u('A') AND a.subject_type = 'platform_setting' AND a.subject_id = 'pos.offline.max_hours'
    AND (a.details::jsonb->>'old_value')::int = 72 AND (a.details::jsonb->>'new_value')::int = 96
    AND NOT EXISTS (SELECT 1 FROM platform.audit_verify()));
  PERFORM plt_t.ok('T36 D4-4 the new cap reaches every tenant and queues their desired-state builds',
    (SELECT limit_value = 96 FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'pos.offline.max_hours')
    AND EXISTS (SELECT 1 FROM platform.job WHERE kind = 'control.desired_state.build'
                                             AND dedupe_key = 'setting:pos.offline.max_hours:2:' || plt_t.u('TA')));
  -- جایگزین یک مستأجر (مثلاً شعبهٔ پرریسک: حداکثر یک روز)
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T36 D4-4 a tenant override of the cap needs platform.settings.manage',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'pos.offline.max_hours', 'set', 24, now() + interval '90 days', 'high-risk branch: one day offline at most', %L)$q$,
           plt_t.u('TA'), plt_t.u('S')),
    'HK_PLT_PERMISSION: a tenant override of a platform setting needs platform.settings.manage%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T36 D4-4 a tenant override stays within the safe range',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'pos.offline.max_hours', 'set', 200, now() + interval '90 days', 'remote branch with weekly visits', %L)$q$,
           plt_t.u('TA'), plt_t.u('A')),
    'HK_PLT_SETTING_RANGE: a tenant override of pos.offline.max_hours sets one value within 1..168%');
  PERFORM plt_t.fails('T36 D4-4 a tenant override of the cap sets one value (never adds)',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by)
              VALUES (%L, 'pos.offline.max_hours', 'add', 10, now() + interval '90 days', 'remote branch with weekly visits', %L)$q$,
           plt_t.u('TA'), plt_t.u('A')),
    'HK_PLT_SETTING_RANGE%');
  SELECT coalesce(max(seq), 0) INTO v_seq FROM platform.audit_log;
  INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_from, valid_to, reason, granted_by)
  VALUES (plt_t.u('TA'), 'pos.offline.max_hours', 'set', 24, now() - interval '1 day', now() + interval '90 days',
          'high-risk branch: one day offline at most', plt_t.u('A'))
  RETURNING id INTO v_o;
  PERFORM plt_t.ok('T36 D4-4 the per-tenant override wins over the platform value for that tenant only',
    (SELECT limit_value = 24 FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'pos.offline.max_hours')
    AND (SELECT limit_value = 96 FROM platform.effective_entitlements(plt_t.u('TC')) WHERE feature_key = 'pos.offline.max_hours')
    AND EXISTS (SELECT 1 FROM jsonb_array_elements(platform.hkstate_entitlements(plt_t.u('TA'))) e
                 WHERE e->>'key' = 'pos.offline.max_hours' AND (e->>'limit')::int = 24));
  SELECT * INTO a FROM platform.audit_log WHERE seq > v_seq AND action = 'platform.entitlement_override.granted';
  PERFORM plt_t.ok('T36 D4-4 granting the override is audited: who, tenant, reason, old and new',
    a.actor_kind = 'staff' AND a.actor_id = plt_t.u('A') AND a.tenant_id = plt_t.u('TA') AND a.subject_id = v_o::text
    AND a.reason = 'high-risk branch: one day offline at most'
    AND (a.details::jsonb->>'old_value')::int = 96 AND (a.details::jsonb->>'new_value')::int = 24);
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T36 D4-4 revoking the override needs platform.settings.manage',
    format($q$UPDATE platform.tenant_entitlement_override SET revoked_at = now(), revoked_by = %L WHERE id = %L$q$, plt_t.u('S'), v_o),
    'HK_PLT_PERMISSION: revoking a tenant override of a platform setting%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T36 D4-4 the override is revoked by the acting staff member',
    format($q$UPDATE platform.tenant_entitlement_override SET revoked_at = now(), revoked_by = %L WHERE id = %L$q$, plt_t.u('O'), v_o),
    'HK_PLT_PERMISSION: revoking a tenant override of a platform setting%');
  SELECT coalesce(max(seq), 0) INTO v_seq FROM platform.audit_log;
  UPDATE platform.tenant_entitlement_override SET revoked_at = now(), revoked_by = plt_t.u('A') WHERE id = v_o;
  SELECT * INTO a FROM platform.audit_log WHERE seq > v_seq AND action = 'platform.entitlement_override.revoked';
  PERFORM plt_t.ok('T36 D4-4 revoking the override is audited (24 -> platform value) and the platform value applies again',
    a.actor_id = plt_t.u('A') AND (a.details::jsonb->>'old_value')::int = 24 AND (a.details::jsonb->>'new_value')::int = 96
    AND (SELECT limit_value = 96 FROM platform.effective_entitlements(plt_t.u('TA')) WHERE feature_key = 'pos.offline.max_hours'));
  UPDATE platform.platform_setting SET limit_value = 72, updated_by = plt_t.u('A') WHERE feature_key = 'pos.offline.max_hours';
  PERFORM plt_t.ok('T36 D4-4 the owner can set the default back to 72',
    (SELECT limit_value = 72 FROM platform.platform_setting WHERE feature_key = 'pos.offline.max_hours'));
END $$;

-- =====================================================================
-- T33 پوشش جهش (هر شاخهٔ نگهبان با پیام دقیق؛ آزمون جهش §۹-۱ سند)
-- =====================================================================
RESET ROLE;
INSERT INTO platform.rules_param_catalog (key, value_type, unit, package_code, qualifier_kind, introduced_in, deprecated_in)
VALUES ('tax.vat.legacy_rate', 'percent', 'percent', 'ir.tax', 'none', '2026.11.0', '2026.11.0') ON CONFLICT DO NOTHING;
SET ROLE hk_platform_app;

-- T33a کارکنان، تأیید، نقش، idempotency، چرخهٔ عمر، جای‌گذاری، rollout
DO $$
DECLARE
  v_sess uuid; v_ap uuid; v_asg uuid; v_t uuid := uuidv7(); v_t2 uuid := uuidv7(); v_w uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.staff_session (staff_id, token_hash, amr, mfa_at, expires_at)
  VALUES (plt_t.u('R'), plt_t.h('t33-session'), '{otp}', now(), now() + interval '1 hour') RETURNING id INTO v_sess;
  PERFORM plt_t.fails('T33 session identity immutable',
    format($q$UPDATE platform.staff_session SET amr = '{hwk}' WHERE id = %L$q$, v_sess), 'HK_PLT_IMMUTABLE_FIELD: session identity columns are immutable%');
  UPDATE platform.staff_session SET revoked_at = now(), revoke_reason = 't33 revoke' WHERE id = v_sess;
  PERFORM plt_t.fails('T33 revoked session revocation is final',
    format($q$UPDATE platform.staff_session SET revoked_at = now() + interval '1 second' WHERE id = %L$q$, v_sess), 'HK_PLT_SESSION_REVOKED: revoked session cannot be changed%');
  PERFORM plt_t.fails('T33 revoked session takes no step-up',
    format($q$UPDATE platform.staff_session SET mfa_at = now() - interval '1 minute' WHERE id = %L$q$, v_sess), 'HK_PLT_SESSION_REVOKED: revoked session cannot be changed%');

  PERFORM plt_t.fails('T33 approvals start pending',
    format($q$INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason, status) VALUES ('invoice.void', 'invoice', %L, %L, 'start approved directly', 'approved')$q$, uuidv7(), plt_t.u('A')),
    'HK_PLT_APPROVAL_STATE: approval requests start as pending%');
  v_ap := plt_t.approve('invoice.void', 'invoice', uuidv7(), plt_t.u('A'), plt_t.u('O'));
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T33 decision fields change only with a transition',
    format($q$UPDATE platform.approval_request SET decided_at = now() - interval '1 hour' WHERE id = %L$q$, v_ap), 'HK_PLT_IMMUTABLE_FIELD: decision fields change only with a transition%');

  SELECT id INTO v_w FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.fails('T33 missing approval names the action',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key) VALUES (%L, 0, 'adjustment', 1, 0, 't33-adj-null')$q$, v_w),
    'HK_PLT_APPROVAL_REQUIRED: action wallet.manual_adjustment requires an approved four-eyes request%');
  PERFORM plt_t.fails('T33 unknown approval',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', 1, 0, 't33-adj-unknown', %L)$q$, v_w, uuidv7()),
    'HK_PLT_APPROVAL_REQUIRED: approval request not found%');
  INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
  VALUES ('wallet.manual_adjustment', 'wallet', v_w, plt_t.u('A'), 'pending adjustment request') RETURNING id INTO v_ap;
  PERFORM plt_t.fails('T33 pending approval cannot be consumed',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', 1, 0, 't33-adj-pending', %L)$q$, v_w, v_ap),
    'HK_PLT_APPROVAL_NOT_APPROVED: approval status is pending%');
  UPDATE platform.approval_request SET status = 'cancelled' WHERE id = v_ap;

  PERFORM plt_t.fails('T33 assignment cannot be created revoked',
    format($q$INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, revoked_at, revoked_by, revoke_reason) VALUES (%L, 'sales', %L, now(), %L, 'created revoked')$q$, plt_t.u('S'), plt_t.u('A'), plt_t.u('A')),
    'HK_PLT_INVALID_TRANSITION: assignment cannot be created revoked%');
  INSERT INTO platform.staff_role_assignment (staff_id, role_code, granted_by, valid_to)
  VALUES (plt_t.u('S'), 'sales', plt_t.u('A'), now() + interval '10 days') RETURNING id INTO v_asg;
  PERFORM plt_t.fails('T33 assignment can only be shortened',
    format($q$UPDATE platform.staff_role_assignment SET valid_to = NULL WHERE id = %L$q$, v_asg), 'HK_PLT_INVALID_TRANSITION: assignment can only be shortened%');
  PERFORM plt_t.fails('T33 revoked_by is the acting staff member',
    format($q$UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = %L, revoke_reason = 'not me at all' WHERE id = %L$q$, plt_t.u('O'), v_asg),
    'HK_PLT_ACTOR_MISMATCH: revoked_by must be the acting staff member%');
  UPDATE platform.staff_role_assignment SET revoked_at = now(), revoked_by = plt_t.u('A'), revoke_reason = 't33 cleanup' WHERE id = v_asg;

  INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at)
  VALUES ('staff', plt_t.u('A'), 't33-idem-key-0001', 'POST', '/x', plt_t.h('req'), now() + interval '1 day');
  PERFORM plt_t.fails('T33 idempotency identity immutable',
    $q$UPDATE platform.idempotency_key SET request_sha256 = plt_t.h('other') WHERE key = 't33-idem-key-0001'$q$, 'HK_PLT_IMMUTABLE_FIELD: idempotency identity is immutable%');
  UPDATE platform.idempotency_key SET response_status = 201, response_body = '{}' WHERE key = 't33-idem-key-0001';

  PERFORM plt_t.fails('T33 effective commission rule not deletable',
    $q$DELETE FROM platform.commission_rule WHERE valid_from <= current_date$q$, 'HK_PLT_IMMUTABLE: an effective commission rule cannot be deleted%');
  PERFORM plt_t.fails('T33 legal hold cannot be created released',
    format($q$INSERT INTO platform.tenant_legal_hold (tenant_id, case_ref, reason, placed_by, released_at, released_by, release_approval_id)
              VALUES (%L, 'C-33', 'created already released', %L, now(), %L, (SELECT id FROM platform.approval_request LIMIT 1))$q$, plt_t.u('TA'), plt_t.u('A'), plt_t.u('A')),
    'HK_PLT_INVALID_TRANSITION: hold cannot be created released%');
  PERFORM plt_t.fails('T33 house flag not changeable by app',
    format($q$UPDATE platform.tenant SET is_house = false WHERE id = %L$q$, plt_t.u('TH')), 'HK_PLT_IMMUTABLE_FIELD: house tenant flag is set by migration only%');

  INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES (v_t, 't33-a', 'مستأجر آزمون ۳۳', 'saas_shared');
  INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (v_t, 't33-a', 'cell-01', 'pooled');
  PERFORM plt_t.fails('T33 placement pending -> frozen',
    format($q$UPDATE platform.tenant_placement SET state = 'frozen' WHERE tenant_id = %L$q$, v_t), 'HK_PLT_INVALID_TRANSITION: placement pending -> frozen%');
  INSERT INTO platform.cell (id, kind, provider, region, status, dsn_ref, control_pubkey, control_kid)
  VALUES ('cell-drain', 'pooled', 'prov-a', 'thr', 'draining', 'openbao://kv/cells/cell-drain/dsn', decode(repeat('13', 32), 'hex'), 'cell-drain-k1');
  INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES (v_t2, 't33-b', 'مستأجر آزمون ۳۳ب', 'saas_shared');
  PERFORM plt_t.fails('T33 draining cell accepts no tenant',
    format($q$INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode) VALUES (%L, 't33-b', 'cell-drain', 'pooled')$q$, v_t2),
    'HK_PLT_CELL_NOT_ACCEPTING: cell cell-drain is draining%');

  PERFORM plt_t.fails('T33 rollout starts pending',
    $q$INSERT INTO platform.cell_rollout (release_version, cell_id, ring, state) VALUES ('2026.12.0', 'cell-ded', 1, 'expanding')$q$,
    'HK_PLT_INVALID_TRANSITION: rollout starts pending%');
  PERFORM plt_t.fails('T33 rollout identity immutable',
    $q$UPDATE platform.cell_rollout SET ring = 1 WHERE release_version = '2026.12.0' AND cell_id = 'cell-01'$q$, 'HK_PLT_IMMUTABLE_FIELD: rollout identity is immutable%');
END $$;

-- T33b کاتالوگ، جایگزین، دستیار
DO $$
DECLARE
  v_pv uuid; v_p1 uuid; v_p2 uuid; v_c uuid; v_prov uuid; v_eval uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('SL'));
  PERFORM plt_t.fails('T33 availability end only when retiring',
    format($q$UPDATE platform.product_version SET available_to = current_date + 100 WHERE id = %L$q$, plt_t.u('PV1')), 'HK_PLT_PRODUCT_FROZEN: availability end is set when retiring%');
  PERFORM plt_t.fails('T33 publication fields only when publishing',
    format($q$UPDATE platform.product_version SET published_at = now() - interval '1 day' WHERE id = %L$q$, plt_t.u('PV1')), 'HK_PLT_IMMUTABLE_FIELD: publication fields change only when publishing%');
  INSERT INTO platform.product_version (product_code, version, available_from, created_by) VALUES ('pro', 3, current_date, plt_t.u('SL')) RETURNING id INTO v_pv;
  PERFORM plt_t.fails('T33 review needs a price (exact)',
    format($q$UPDATE platform.product_version SET status = 'in_review' WHERE id = %L$q$, v_pv), 'HK_PLT_PRODUCT_SHAPE: a product version needs at least one price%');
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (v_pv, 'P1M') RETURNING id INTO v_p1;
  PERFORM plt_t.fails('T33 every price needs a component (exact)',
    format($q$UPDATE platform.product_version SET status = 'in_review' WHERE id = %L$q$, v_pv), 'HK_PLT_PRODUCT_SHAPE: every price needs at least one component%');
  INSERT INTO platform.price_component (price_id, line_no, kind, unit_amount) VALUES (v_p1, 1, 'flat', 1000) RETURNING id INTO v_c;
  PERFORM plt_t.fails('T33 plans need entitlements (exact)',
    format($q$UPDATE platform.product_version SET status = 'in_review' WHERE id = %L$q$, v_pv), 'HK_PLT_PRODUCT_SHAPE: plans and licenses need entitlements%');
  INSERT INTO platform.price (product_version_id, billing_period) VALUES (v_pv, 'P1Y') RETURNING id INTO v_p2;
  PERFORM plt_t.fails('T33 component cannot move between prices',
    format($q$UPDATE platform.price_component SET price_id = %L WHERE id = %L$q$, v_p2, v_c), 'HK_PLT_IMMUTABLE_FIELD: component cannot move between prices%');
  PERFORM plt_t.fails('T33 price cannot move between versions',
    format($q$UPDATE platform.price SET product_version_id = %L WHERE id = %L$q$, plt_t.u('PV5'), v_p2), 'HK_PLT_IMMUTABLE_FIELD: child rows cannot move between product versions%');
  PERFORM plt_t.fails('T33 tiers must be a non-empty array',
    format($q$INSERT INTO platform.price_component (price_id, line_no, kind, metric_key, tiers) VALUES (%L, 2, 'tiered', 'limit.users', '[]')$q$, v_p1),
    'HK_PLT_PRICE_SHAPE: tiers must be a non-empty array%');
  PERFORM plt_t.fails('T33 limit entitlement sets limit only',
    format($q$INSERT INTO platform.product_entitlement (product_version_id, feature_key, enabled, limit_value) VALUES (%L, 'limit.users', true, 5)$q$, v_pv),
    'HK_PLT_ENTITLEMENT_SHAPE: limit/meter entitlements set limit_value only%');
  DELETE FROM platform.price_component WHERE price_id IN (v_p1, v_p2);
  DELETE FROM platform.price WHERE product_version_id = v_pv;
  DELETE FROM platform.product_version WHERE id = v_pv;
  PERFORM plt_t.fails('T33 entitlement override cannot be created revoked',
    format($q$INSERT INTO platform.tenant_entitlement_override (tenant_id, feature_key, mode, limit_value, valid_to, reason, granted_by, revoked_at, revoked_by)
              VALUES (%L, 'limit.branches', 'add', 1, now() + interval '5 days', 'created revoked override', %L, now(), %L)$q$, plt_t.u('TB'), plt_t.u('SL'), plt_t.u('SL')),
    'HK_PLT_INVALID_TRANSITION: override cannot be created revoked%');

  PERFORM plt_t.as_staff(plt_t.u('A'));
  SELECT id INTO v_prov FROM platform.ai_provider WHERE code = 'ir-llm';
  PERFORM plt_t.fails('T33 AI provider identity immutable',
    format($q$UPDATE platform.ai_provider SET code = 'ir-llm-2' WHERE id = %L$q$, v_prov), 'HK_PLT_IMMUTABLE_FIELD: provider identity is immutable%');
  PERFORM plt_t.fails('T33 destination and status change in separate steps',
    format($q$UPDATE platform.ai_provider SET base_url = 'https://x3.example.ir/v1', status = 'retired' WHERE id = %L$q$, v_prov),
    'HK_PLT_INVALID_TRANSITION: change the destination and the status in separate steps%');
  SELECT id INTO v_eval FROM platform.ai_eval_run WHERE provider_id = v_prov AND provider_version = 1 AND passed;
  PERFORM plt_t.fails('T33 eval of an older version cannot be attached',
    format($q$UPDATE platform.ai_provider SET last_eval_run_id = %L WHERE id = %L$q$, v_eval, v_prov), 'HK_PLT_AI_EVAL_MISMATCH: the eval run must belong to this provider version%');
  PERFORM plt_t.fails('T33 eval executed_by is the actor',
    format($q$INSERT INTO platform.ai_eval_run (provider_id, provider_version, prompt_version, toolset_sha256, suite, suite_version,
                started_at, finished_at, cases, passed_cases, threshold_version, passed, executed_by_kind, executed_by)
              VALUES (%L, (SELECT version FROM platform.ai_provider WHERE id = %L), '2026.11.0', plt_t.h('tools'), 'assistant.golden', '1', now() - interval '1 minute', now(), 10, 10, 't1', true, 'staff', %L)$q$,
           v_prov, v_prov, plt_t.u('O')),
    'HK_PLT_ACTOR_MISMATCH: executed_by must be the acting staff member%');
  PERFORM plt_t.fails('T33 AI price closed only from now on',
    format($q$UPDATE platform.ai_provider_price SET valid_to = now() - interval '1 day' WHERE provider_id = %L AND valid_from < now()$q$, v_prov),
    'HK_PLT_INVALID_TRANSITION: an AI price can only be closed from now on%');
  PERFORM plt_t.fails('T33 AI override cannot be created revoked',
    format($q$INSERT INTO platform.ai_tenant_override (tenant_id, enabled, kill_reason, reason, created_by, revoked_at, revoked_by)
              VALUES (%L, false, 'kill', 'created revoked override', %L, now(), %L)$q$, plt_t.u('TB'), plt_t.u('A'), plt_t.u('A')),
    'HK_PLT_INVALID_TRANSITION: override cannot be created revoked%');
  PERFORM plt_t.fails('T33 AI override revoked_by is the actor',
    format($q$UPDATE platform.ai_tenant_override SET revoked_at = now(), revoked_by = %L WHERE tenant_id = %L AND revoked_at IS NULL$q$, plt_t.u('O'), plt_t.u('TA')),
    'HK_PLT_ACTOR_MISMATCH: revoked_by must be the acting staff member%');
END $$;

-- T33c اشتراک، دوره، صورتحساب، پرداخت، بازپرداخت، نماینده، سفارش، اطلاعیه
DO $$
DECLARE
  v_t uuid := uuidv7(); v_ba uuid; v_sub uuid; v_sub_a uuid; v_inv uuid; v_inv2 uuid; v_line uuid; v_term uuid; v_cn uuid;
  v_orig_line record; v_w uuid; v_ann uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  SELECT id INTO v_sub_a FROM platform.subscription WHERE tenant_id = plt_t.u('TA') AND status <> 'cancelled';
  INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES (v_t, 't33-c', 'مستأجر آزمون ۳۳ج', 'saas_shared');
  INSERT INTO platform.billing_account (owner_kind, tenant_id, buyer_type, legal_name, billing_mobile)
  VALUES ('tenant', v_t, 'unregistered', 'خریدار آزمون', '09124444444') RETURNING id INTO v_ba;
  PERFORM plt_t.fails('T33 subscription starts without coverage',
    format($q$INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, status, covered_through) VALUES (%L, %L, %L, 'P1M', 'active', current_date)$q$, v_t, v_ba, plt_t.u('PV1')),
    'HK_PLT_INVALID_TRANSITION: subscription starts trialing/active without coverage%');
  PERFORM plt_t.fails('T33 subscription active -> trialing',
    format($q$UPDATE platform.subscription SET status = 'trialing' WHERE id = %L$q$, v_sub_a), 'HK_PLT_INVALID_TRANSITION: subscription active -> trialing%');
  INSERT INTO platform.subscription (tenant_id, billing_account_id, plan_version_id, billing_period, trial_ends_on)
  VALUES (v_t, v_ba, plt_t.u('PV1'), 'P1M', current_date + 7) RETURNING id INTO v_sub;
  UPDATE platform.subscription SET status = 'cancelled', cancelled_at = now(), cancel_reason = 't33' WHERE id = v_sub;
  PERFORM plt_t.fails('T33 cancelled subscription is final',
    format($q$UPDATE platform.subscription SET cancel_reason = 'changed' WHERE id = %L$q$, v_sub), 'HK_PLT_INVALID_TRANSITION: cancelled subscription is final%');
  PERFORM plt_t.fails('T33 cancelled subscription takes no terms',
    format($q$INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, approval_id) VALUES (%L, 'comp', current_date, current_date + 5, (SELECT id FROM platform.approval_request LIMIT 1))$q$, v_sub),
    'HK_PLT_INVALID_TRANSITION: cancelled subscription takes no terms%');
  PERFORM plt_t.fails('T33 items use published versions',
    format($q$INSERT INTO platform.subscription_item (subscription_id, product_version_id, metric_key, quantity, valid_from) VALUES (%L, %L, 'limit.users', 1, current_date)$q$, v_sub_a, plt_t.u('PV5')),
    'HK_PLT_PLAN_NOT_AVAILABLE: items use published product versions%');

  -- دو پیش‌نویس: سطر بین صورتحساب‌ها جابه‌جا نمی‌شود
  INSERT INTO platform.invoice (billing_account_id, tenant_id, vat_rule_ref) VALUES (plt_t.u('BA_A'), plt_t.u('TA'), plt_t.vat_ref()) RETURNING id INTO v_inv;
  INSERT INTO platform.invoice (billing_account_id, tenant_id, vat_rule_ref) VALUES (plt_t.u('BA_A'), plt_t.u('TA'), plt_t.vat_ref()) RETURNING id INTO v_inv2;
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_inv, 1, 'service', 'خدمت صفر', '2710000138624', 1, 0, 0, 10, 0, 0) RETURNING id INTO v_line;
  PERFORM plt_t.fails('T33 line cannot move between invoices',
    format($q$UPDATE platform.invoice_line SET invoice_id = %L WHERE id = %L$q$, v_inv2, v_line), 'HK_PLT_IMMUTABLE_FIELD: line cannot move between invoices%');
  DELETE FROM platform.invoice WHERE id = v_inv2;
  -- صورتحساب صفر ← پرداخت‌شده ← دورهٔ فعال پرداخت‌شده؛ ابطال آن بدون یادداشت اعتباری ممنوع
  UPDATE platform.invoice SET status = 'issued', period_key = plt_t.jy() WHERE id = v_inv;
  INSERT INTO platform.subscription_term (subscription_id, kind, period_start, period_end, invoice_id)
  VALUES (v_sub_a, 'paid', current_date + 400, current_date + 430, v_inv) RETURNING id INTO v_term;
  PERFORM plt_t.ok('T33 zero-invoice term active', (SELECT status = 'active' FROM platform.subscription_term WHERE id = v_term));
  PERFORM plt_t.fails('T33 active paid term voided only after a credit note',
    format($q$UPDATE platform.subscription_term SET status = 'void' WHERE id = %L$q$, v_term), 'HK_PLT_TERM_VOID: an active paid term is voided only after a credit note%');
  PERFORM plt_t.fails('T33 term content immutable',
    format($q$UPDATE platform.subscription_term SET period_end = period_end + 1 WHERE id = %L$q$, v_term), 'HK_PLT_IMMUTABLE_FIELD: term content is immutable%');
  PERFORM plt_t.fails('T33 term active -> pending',
    format($q$UPDATE platform.subscription_term SET status = 'pending' WHERE id = %L$q$, v_term), 'HK_PLT_INVALID_TRANSITION: term active -> pending%');
  -- یادداشت اعتباری صفر
  SELECT l.* INTO v_orig_line FROM platform.invoice_line l JOIN platform.invoice i ON i.id = l.invoice_id
   WHERE i.kind = 'invoice' AND i.status IN ('issued','paid') AND i.billing_account_id = plt_t.u('BA_A') AND l.total > 0 LIMIT 1;
  INSERT INTO platform.invoice (kind, billing_account_id, tenant_id, original_invoice_id)
  VALUES ('credit_note', plt_t.u('BA_A'), plt_t.u('TA'), v_orig_line.invoice_id) RETURNING id INTO v_cn;
  INSERT INTO platform.invoice_line (invoice_id, line_no, line_kind, original_line_id, description, sstid, quantity, unit_amount, amount, vat_rate_pct, vat_amount, total)
  VALUES (v_cn, 1, 'adjustment', v_orig_line.id, 'برگشت صفر', v_orig_line.sstid, 1, 0, 0, v_orig_line.vat_rate_pct, 0, 0);
  PERFORM plt_t.fails('T33 credit note total must be positive',
    format($q$UPDATE platform.invoice SET status = 'issued', period_key = plt_t.jy() WHERE id = %L$q$, v_cn), 'HK_PLT_INVOICE_TOTALS: credit note total must be positive%');
  DELETE FROM platform.invoice_line WHERE invoice_id = v_cn;
  DELETE FROM platform.invoice WHERE id = v_cn;
  PERFORM plt_t.fails('T33 house sync identity immutable',
    format($q$UPDATE platform.house_sync SET doc_id = %L WHERE doc_id = %L$q$, uuidv7(), v_inv), 'HK_PLT_IMMUTABLE_FIELD: house sync identity is immutable%');
  SELECT id INTO v_w FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  PERFORM plt_t.fails('T33 wallet owner immutable',
    format($q$UPDATE platform.wallet SET tenant_id = %L WHERE id = %L$q$, v_t, v_w), 'HK_PLT_IMMUTABLE_FIELD: wallet owner is immutable%');

  -- پرداخت
  PERFORM plt_t.fails('T33 payments start as created',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, wallet_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at, state)
              VALUES ('tenant', %L, %L, 'wallet_topup', %L, 'gateway', %L, 'zarinpal', 'T33-ORDER-1', 1000, 1000, 'IRR', now() + interval '20 minutes', 'verified')$q$,
           plt_t.u('BA_A'), plt_t.u('TA'), v_w, plt_t.u('GW1')),
    'HK_PLT_INVALID_TRANSITION: payments start as created%');
  PERFORM plt_t.fails('T33 billing account belongs to payer',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, wallet_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'wallet_topup', %L, 'gateway', %L, 'zarinpal', 'T33-ORDER-2', 1000, 1000, 'IRR', now() + interval '20 minutes')$q$,
           plt_t.u('BA_A'), plt_t.u('TB'), v_w, plt_t.u('GW1')),
    'HK_PLT_BILLING_ACCOUNT_MISMATCH: billing account does not belong to payer%');
  PERFORM plt_t.fails('T33 top-up wallet belongs to payer',
    format($q$INSERT INTO platform.payment (payer_kind, billing_account_id, tenant_id, purpose, wallet_id, method, gateway_account_id, provider, order_id, amount, api_amount, api_amount_unit, expires_at)
              VALUES ('tenant', %L, %L, 'wallet_topup', (SELECT id FROM platform.wallet WHERE reseller_id = %L), 'gateway', %L, 'zarinpal', 'T33-ORDER-3', 1000, 1000, 'IRR', now() + interval '20 minutes')$q$,
           plt_t.u('BA_A'), plt_t.u('TA'), plt_t.u('R1'), plt_t.u('GW1')),
    'HK_PLT_PAYMENT_TARGET: top-up wallet does not belong to payer%');
  PERFORM plt_t.fails('T33 provider_txn_ref set once',
    $q$UPDATE platform.payment SET provider_txn_ref = 'other-txn' WHERE provider_txn_ref IS NOT NULL AND provider = 'zarinpal'$q$, 'HK_PLT_IMMUTABLE_FIELD: provider_txn_ref is set once%');
  PERFORM plt_t.fails('T33 refunds start as requested',
    format($q$INSERT INTO platform.refund (wallet_id, amount, method, destination_sheba, status, requested_by, approval_id) VALUES (%L, 10, 'paya', 'IR000000000000000000000009', 'approved', %L, (SELECT id FROM platform.approval_request LIMIT 1))$q$, v_w, plt_t.u('F')),
    'HK_PLT_INVALID_TRANSITION: refunds start as requested%');
  PERFORM plt_t.fails('T33 gateway refund needs a verified payment of the owner',
    format($q$INSERT INTO platform.refund (wallet_id, payment_id, amount, method, requested_by) VALUES (%L, (SELECT id FROM platform.payment WHERE state = 'reversed' LIMIT 1), 10, 'gateway_refund', %L)$q$, v_w, plt_t.u('F')),
    'HK_PLT_REFUND_SOURCE: gateway refund needs a verified payment of the wallet owner%');

  -- نماینده
  PERFORM plt_t.fails('T33 reversal of a reversal',
    format($q$INSERT INTO platform.commission_entry (reseller_id, event, amount, reverses_entry_id) VALUES (%L, 'reversal', -1, (SELECT id FROM platform.commission_entry WHERE event = 'reversal' AND reseller_id = %L LIMIT 1))$q$, plt_t.u('R1'), plt_t.u('R1')),
    'HK_PLT_COMMISSION_REVERSAL: reversals target an accrual of the same reseller%');
  PERFORM plt_t.fails('T33 payouts start as draft',
    format($q$INSERT INTO platform.payout (reseller_id, wallet_id, amount, sheba, status, requested_by_kind, requested_by_id) VALUES (%L, (SELECT id FROM platform.wallet WHERE reseller_id = %L), 1, 'IR000000000000000000000001', 'submitted', 'staff', %L)$q$,
           plt_t.u('R1'), plt_t.u('R1'), plt_t.u('F')),
    'HK_PLT_INVALID_TRANSITION: payouts start as draft%');
  PERFORM plt_t.fails('T33 payout owner immutable',
    format($q$UPDATE platform.payout SET reseller_id = %L WHERE reseller_id = %L$q$, plt_t.u('R2'), plt_t.u('R1')), 'HK_PLT_IMMUTABLE_FIELD: payout owner is immutable%');
  PERFORM plt_t.fails('T33 service orders start as requested',
    format($q$INSERT INTO platform.service_order (tenant_id, kind, status, quote_amount) VALUES (%L, 'training', 'quoted', 1)$q$, plt_t.u('TA')),
    'HK_PLT_INVALID_TRANSITION: service orders start as requested%');

  -- پشتیبانی و اطلاعیه
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T33 impersonation starts requested or approved',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes, status) VALUES (%L, %L, 'staff', %L, 'read_only', 'check the closing balances', 'T-000001', 30, 'issued')$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('S')),
    'HK_PLT_INVALID_TRANSITION: impersonation starts as requested (write) or approved (read-only)%');
  PERFORM plt_t.fails('T33 impersonation approved -> used',
    $q$UPDATE platform.impersonation_request SET status = 'used' WHERE status = 'approved'$q$, 'HK_PLT_INVALID_TRANSITION: impersonation approved -> used%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T33 announcements start as draft',
    $q$INSERT INTO platform.announcement (kind, title_fa, body_fa, starts_at, ends_at, status, published_at, published_by) VALUES ('banner', 't', 'b', now(), now() + interval '1 day', 'published', now(), plt_t.u('A'))$q$,
    'HK_PLT_INVALID_TRANSITION: announcements start as draft%');
  INSERT INTO platform.announcement (kind, title_fa, body_fa, starts_at, ends_at, created_by) VALUES ('banner', 'آزمون', 'متن', now(), now() + interval '1 day', plt_t.u('A')) RETURNING id INTO v_ann;
  PERFORM plt_t.fails('T33 announcement published_by is the actor',
    format($q$UPDATE platform.announcement SET status = 'published', published_by = %L WHERE id = %L$q$, plt_t.u('O'), v_ann), 'HK_PLT_ACTOR_MISMATCH: published_by must be the acting staff member%');
END $$;

-- T33d نصب و لایسنس
DO $$
DECLARE
  v_lic uuid; v_inst platform.installation%ROWTYPE; v_prev uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  SELECT * INTO v_inst FROM platform.installation WHERE id = plt_t.u('INST1');
  PERFORM plt_t.fails('T33 fingerprint must be an object',
    format($q$INSERT INTO platform.installation (id, tenant_id, install_pubkey, fingerprint) VALUES (%L, %L, decode(repeat('3a', 32), 'hex'), '[]')$q$, uuidv7(), v_inst.tenant_id),
    'HK_PLT_FINGERPRINT_SHAPE: fingerprint must be an object%');
  PERFORM plt_t.fails('T33 installations start pending activation',
    format($q$INSERT INTO platform.installation (id, tenant_id, install_pubkey, fingerprint, status) VALUES (%L, %L, decode(repeat('3b', 32), 'hex'), plt_t.fp('t33'), 'active')$q$, uuidv7(), v_inst.tenant_id),
    'HK_PLT_INVALID_TRANSITION: installations start pending activation%');
  PERFORM plt_t.fails('T33 installation identity immutable',
    format($q$UPDATE platform.installation SET install_pubkey = decode(repeat('3c', 32), 'hex') WHERE id = %L$q$, v_inst.id), 'HK_PLT_IMMUTABLE_FIELD: installation identity is immutable%');
  PERFORM plt_t.fails('T33 installation active -> pending',
    format($q$UPDATE platform.installation SET status = 'pending_activation' WHERE id = %L$q$, v_inst.id), 'HK_PLT_INVALID_TRANSITION: installation active -> pending_activation%');
  PERFORM plt_t.fails('T33 licenses start as drafts (exact)',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until, status) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '{"users": 1}', current_date, current_date + 10, current_date + 10, 'issued')$q$,
           v_inst.tenant_id, plt_t.u('PV3')),
    'HK_PLT_INVALID_TRANSITION: licenses start as unsigned drafts%');
  PERFORM plt_t.fails('T33 license limits must be an object',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '[]', current_date, current_date + 10, current_date + 10)$q$,
           v_inst.tenant_id, plt_t.u('PV3')),
    'HK_PLT_LICENSE_SHAPE: limits must be an object%');
  PERFORM plt_t.fails('T33 licenses for on-prem tenants only',
    format($q$INSERT INTO platform.license (tenant_id, product_version_id, license_model, edition, modules, limits, not_before, updates_until, support_until) VALUES (%L, %L, 'perpetual', 'pro', '{accounting}', '{"users": 1}', current_date, current_date + 10, current_date + 10)$q$,
           plt_t.u('TA'), plt_t.u('PV3')),
    'HK_PLT_NOT_ONPREM: licenses are for on-prem tenants%');
  INSERT INTO platform.license (tenant_id, installation_id, product_version_id, license_model, edition, modules, limits, not_before, valid_until, updates_until, support_until)
  VALUES (v_inst.tenant_id, v_inst.id, plt_t.u('PV3'), 'trial', 'pro', '{accounting}', '{"users": 1}', current_date, current_date + 20, current_date + 20, current_date + 20)
  RETURNING id INTO v_lic;
  SELECT id INTO v_prev FROM platform.license WHERE installation_id = v_inst.id AND status = 'issued';
  PERFORM plt_t.fails('T33 license binds to a live installation',
    format($q$UPDATE platform.license SET status = 'issued', installation_id = %L WHERE id = %L$q$, uuidv7(), v_lic), 'HK_PLT_LICENSE_BINDING: license must bind to a live installation of the same tenant%');
  PERFORM plt_t.fails('T33 successor replaces the issued license',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = %s, supersedes_license_id = (SELECT id FROM platform.license WHERE installation_id = %L AND status = 'revoked' LIMIT 1) WHERE id = %L$q$,
           v_inst.fingerprint, v_inst.min_match, v_inst.id, v_lic),
    'HK_PLT_LICENSE_SUPERSEDE: successor must replace the issued license of the same installation%');
  PERFORM plt_t.fails('T33 license issued_by is the actor',
    format($q$UPDATE platform.license SET status = 'issued', binding_fingerprint = %L, binding_min_match = %s, supersedes_license_id = %L, issued_by_kind = 'staff', issued_by_id = %L WHERE id = %L$q$,
           v_inst.fingerprint, v_inst.min_match, v_prev, plt_t.u('O'), v_lic),
    'HK_PLT_ACTOR_MISMATCH: issued_by must be the acting staff member%');
  PERFORM plt_t.fails('T33 license draft -> expired',
    format($q$UPDATE platform.license SET status = 'expired' WHERE id = %L$q$, v_lic), 'HK_PLT_INVALID_TRANSITION: license draft -> expired%');
  UPDATE platform.license SET status = 'cancelled' WHERE id = v_lic;
END $$;

-- T33e قواعد، بستهٔ صنفی، درخواست داده
DO $$
DECLARE
  v_pkg uuid; v_pub uuid; v_dr uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('T'));
  SELECT id INTO v_pub FROM platform.rules_package WHERE code = 'ir.tax' AND status = 'published';
  PERFORM plt_t.fails('T33 rules packages start as draft',
    format($q$INSERT INTO platform.rules_package (code, version, seq, covers_from, min_engine_version, changelog_fa, authored_by, status) VALUES ('ir.tax', '1405.8', 8, current_date, '2026.11.0', 'x', %L, 'approved')$q$, plt_t.u('T')),
    'HK_PLT_INVALID_TRANSITION: rules packages start as draft%');
  INSERT INTO platform.rules_package (code, version, seq, covers_from, min_engine_version, changelog_fa, authored_by)
  VALUES ('ir.tax', '1405.9', 9, current_date, '2026.11.0', 'بستهٔ آزمون ۳۳', plt_t.u('T')) RETURNING id INTO v_pkg;
  PERFORM plt_t.fails('T33 content cannot move between packages',
    format($q$UPDATE platform.rules_value SET package_id = %L WHERE package_id = %L$q$, v_pkg, v_pub), 'HK_PLT_IMMUTABLE_FIELD: content cannot move between packages%');
  PERFORM plt_t.fails('T33 deprecated key takes no value',
    format($q$INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence) VALUES (%L, 'tax.vat.legacy_rate', current_date, '"9"', 'بخشنامه', 'high')$q$, v_pkg),
    'HK_PLT_RULES_KEY_DEPRECATED: key tax.vat.legacy_rate is deprecated%');
  INSERT INTO platform.rules_value (package_id, key, effective_from, value, source_ref, confidence)
  VALUES (v_pkg, 'tax.vat.standard_rate', current_date, '"10"', 'قانون بودجه', 'high');
  INSERT INTO platform.rules_golden_test (package_id, code, calculator, as_of, input, expected, signed_by)
  VALUES (v_pkg, 'vat-10', 'tax.vat_line', current_date, '{"amount": "100"}', '{"vat": "10"}', 'staff:t');
  UPDATE platform.rules_package SET status = 'in_review' WHERE id = v_pkg;
  PERFORM plt_t.fails('T33 review round advances only on submission',
    format($q$UPDATE platform.rules_package SET review_round = 7 WHERE id = %L$q$, v_pkg), 'HK_PLT_IMMUTABLE_FIELD: review round advances only on submission%');
  PERFORM plt_t.fails('T33 rules package in_review -> published',
    format($q$UPDATE platform.rules_package SET status = 'published' WHERE id = %L$q$, v_pkg), 'HK_PLT_INVALID_TRANSITION: rules package in_review -> published%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T33 reviewer is the acting staff member',
    format($q$INSERT INTO platform.rules_review (package_id, round, reviewer_staff_id, qualification_role, decision) VALUES (%L, 1, %L, 'compliance_tax', 'approve')$q$, v_pkg, plt_t.u('T2')),
    'HK_PLT_ACTOR_MISMATCH: reviewer must be the acting staff member%');
  PERFORM plt_t.as_staff(plt_t.u('T'));
  UPDATE platform.rules_package SET status = 'abandoned' WHERE id = v_pkg;

  PERFORM plt_t.fails('T33 pack versions start as draft',
    format($q$INSERT INTO platform.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version, authored_by, status) VALUES ('cafe', '8.0.0', '{"format":"hkpack/1","pack":"cafe","version":"8.0.0"}', plt_t.h('m8'), '2026.11.0', %L, 'in_review')$q$, plt_t.u('T')),
    'HK_PLT_INVALID_TRANSITION: pack versions start as draft%');
  INSERT INTO platform.industry_pack_version (pack_code, version, manifest, manifest_sha256, min_app_version, authored_by)
  VALUES ('cafe', '9.0.0', '{"format":"hkpack/1","pack":"cafe","version":"9.0.0"}', plt_t.h('m9'), '2026.11.0', plt_t.u('T')),
         ('cafe', '9.1.0', '{"format":"hkpack/1","pack":"cafe","version":"9.1.0"}', plt_t.h('m91'), '2026.11.0', plt_t.u('T'));
  PERFORM plt_t.fails('T33 pack version draft -> published',
    $q$UPDATE platform.industry_pack_version SET status = 'published' WHERE pack_code = 'cafe' AND version = '9.1.0'$q$, 'HK_PLT_INVALID_TRANSITION: pack version draft -> published%');
  UPDATE platform.industry_pack_version SET status = 'in_review' WHERE pack_code = 'cafe' AND version = '9.0.0';
  PERFORM plt_t.fails('T33 pack reviewer is the acting staff member',
    format($q$UPDATE platform.industry_pack_version SET status = 'published', reviewed_by = %L, gate_passed = true, hksb_sha256 = plt_t.h('h9') WHERE pack_code = 'cafe' AND version = '9.0.0'$q$, plt_t.u('O')),
    'HK_PLT_APPROVER_NOT_ELIGIBLE: reviewer must be the acting staff member with platform.pack.review%');
  DELETE FROM platform.industry_pack_version WHERE pack_code = 'cafe' AND version = '9.1.0';

  PERFORM plt_t.as_staff(plt_t.u('S'));
  INSERT INTO platform.data_request (tenant_id, kind, requested_via, requester_name, created_by_staff, due_by)
  VALUES (plt_t.u('TB'), 'full_export', 'tenant_owner', 'مالک کفش', plt_t.u('S'), current_date + 30) RETURNING id INTO v_dr;
  UPDATE platform.data_request SET status = 'in_review' WHERE id = v_dr;
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T33 data request reviewer is the actor',
    format($q$UPDATE platform.data_request SET status = 'approved', reviewer_staff_id = %L WHERE id = %L$q$, plt_t.u('O'), v_dr), 'HK_PLT_ACTOR_MISMATCH: reviewer must be the acting staff member%');
  PERFORM plt_t.fails('T33 data request identity immutable',
    format($q$UPDATE platform.data_request SET kind = 'personal_data_export' WHERE id = %L$q$, v_dr), 'HK_PLT_IMMUTABLE_FIELD: data request identity is immutable%');
END $$;

-- =====================================================================
-- بخش ۴: جداسازی نماینده‌ها با RLS (hk_partner_app)
-- =====================================================================
RESET ROLE;
SET ROLE hk_partner_app;
DO $$
DECLARE
  v_w uuid;
BEGIN
  PERFORM set_config('app.reseller_id', plt_t.u('R1')::text, true);
  PERFORM set_config('app.reseller_user_id', plt_t.u('RU1')::text, true);
  PERFORM plt_t.ok('T26 partner sees own tenants only',
    (SELECT array_agg(slug ORDER BY slug) = ARRAY['cafe-a','elec-c'] FROM platform.tenant));
  PERFORM plt_t.ok('T26 partner sees own invoices only', (SELECT count(*) > 0 AND bool_and(reseller_id = plt_t.u('R1')) FROM platform.invoice));
  PERFORM plt_t.ok('T26 invoice lines through visible invoices', (SELECT bool_and(i.reseller_id = plt_t.u('R1')) FROM platform.invoice_line l JOIN platform.invoice i ON i.id = l.invoice_id));
  PERFORM plt_t.ok('T26 partner sees own wallet only', (SELECT count(*) = 1 FROM platform.wallet) AND (SELECT bool_and(reseller_id = plt_t.u('R1')) FROM platform.wallet));
  PERFORM plt_t.ok('T26 reseller row', (SELECT count(*) = 1 FROM platform.reseller));
  PERFORM plt_t.ok('T26 tier commission rules visible', (SELECT count(*) = 4 FROM platform.commission_rule));
  -- دو رضایت نمایندهٔ R1: T19 و آینهٔ RV-CORE-21 در T34 (هر دو برای مستأجرهای R1)
  PERFORM plt_t.ok('T26 consent visible only for own grants',
    (SELECT count(*) = 2 AND bool_and(reseller_id = plt_t.u('R1')) FROM platform.support_consent));
  PERFORM plt_t.ok('T26 installations and licenses own', (SELECT count(*) = 1 FROM platform.installation) AND (SELECT bool_and(reseller_id = plt_t.u('R1')) FROM platform.license));
  PERFORM plt_t.ok('T26 tickets assigned to reseller', (SELECT array_agg(number) = ARRAY['T-000002'] FROM platform.ticket));
  PERFORM plt_t.fails('T26 partner cannot read staff', $q$SELECT count(*) FROM platform.staff$q$, '%permission denied%');
  PERFORM plt_t.fails('T26 partner cannot read approvals', $q$SELECT count(*) FROM platform.approval_request$q$, '%permission denied%');
  SELECT id INTO v_w FROM platform.wallet;
  PERFORM plt_t.fails('T26 payout for another reseller',
    format($q$INSERT INTO platform.payout (reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id) VALUES (%L, %L, 1, 'IR000000000000000000000001', 'reseller_user', %L)$q$,
           plt_t.u('R2'), v_w, plt_t.u('RU1')),
    'HK_PLT_PAYOUT_WALLET%');
  PERFORM plt_t.fails('T26 partner update of invisible row is a no-op then RLS on insert',
    format($q$INSERT INTO platform.service_order (tenant_id, kind, number) VALUES (%L, 'training', 'x')$q$, plt_t.u('TA')),
    '%permission denied%');
  PERFORM plt_t.fails('T26 payout requested by another user',
    format($q$INSERT INTO platform.payout (reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id) VALUES (%L, %L, 1, 'IR000000000000000000000001', 'reseller_user', %L)$q$,
           plt_t.u('R1'), v_w, plt_t.u('RU2')),
    'HK_PLT_PARTNER_SCOPE%');
  INSERT INTO platform.payout (id, reseller_id, wallet_id, amount, sheba, requested_by_kind, requested_by_id)
  VALUES ('70000000-0000-7000-8000-00000000f0f0', plt_t.u('R1'), v_w, 1, 'IR000000000000000000000001', 'reseller_user', plt_t.u('RU1'));
  PERFORM plt_t.fails('T26 partner cannot approve payouts',
    $q$UPDATE platform.payout SET status = 'approved' WHERE id = '70000000-0000-7000-8000-00000000f0f0'$q$, 'HK_PLT_PARTNER_SCOPE%');
  PERFORM plt_t.fails('T26 partner job kinds',
    $q$INSERT INTO platform.job (kind, payload) VALUES ('billing.house_sync', '{}')$q$, 'HK_PLT_PARTNER_SCOPE%');
  INSERT INTO platform.job (kind, payload) VALUES ('partner.report.monthly', '{}');
  PERFORM plt_t.fails('T26 partner audit actor',
    format($q$INSERT INTO platform.audit_log (actor_kind, actor_id, action, reseller_id) VALUES ('staff', %L, 'platform.x.y', %L)$q$, plt_t.u('A'), plt_t.u('R1')),
    'HK_PLT_AUDIT_ACTOR%');
  INSERT INTO platform.audit_log (actor_kind, actor_id, action, reseller_id) VALUES ('reseller_user', plt_t.u('RU1'), 'partner.payout.requested', plt_t.u('R1'));
  PERFORM plt_t.fails('T26 message on a ticket not assigned to reseller',
    format($q$INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (%L, 0, 'reseller_user', %L, 'public', 'x')$q$, plt_t.u('TK1'), plt_t.u('RU1')),
    '%row-level security%');
  INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (plt_t.u('TK2'), 0, 'reseller_user', plt_t.u('RU1'), 'partner', 'نصب انجام شد');
  PERFORM plt_t.fails('T26 partner cannot write internal notes',
    format($q$INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (%L, 0, 'reseller_user', %L, 'internal', 'x')$q$, plt_t.u('TK2'), plt_t.u('RU1')),
    '%row-level security%');
  PERFORM plt_t.fails('T26 partner activation by acting user only',
    format($q$INSERT INTO platform.license_activation (installation_id, reseller_id, request, request_sha256, received_via, received_by_reseller_user) VALUES (%L, %L, jsonb_build_object('format','actreq/1','install_id',%L,'install_pubkey','x','fingerprint','{}'::jsonb,'nonce','p'), plt_t.h('rq-p'), 'partner_portal', %L)$q$,
           plt_t.u('INST1'), plt_t.u('R1'), plt_t.u('INST1'), plt_t.u('RU2')),
    'HK_PLT_PARTNER_SCOPE%');
  INSERT INTO platform.license_activation (installation_id, reseller_id, request, request_sha256, received_via, received_by_reseller_user)
  VALUES (plt_t.u('INST1'), plt_t.u('R1'), jsonb_build_object('format','actreq/1','install_id',plt_t.u('INST1'),'install_pubkey','x','fingerprint','{}'::jsonb,'nonce','p'), plt_t.h('rq-p'), 'partner_portal', plt_t.u('RU1'));
  PERFORM plt_t.fails('T26 partner impersonation consent grantee',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, reseller_user_id, reseller_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'reseller_user', %L, %L, 'read_only', 'help with the opening balance', 'T-000002', 30)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('RU1'), plt_t.u('R1')),
    'HK_PLT_CONSENT_GRANTEE%');
  INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, reseller_user_id, reseller_id, mode, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('TA'), plt_t.u('G3'), 'reseller_user', plt_t.u('RU1'), plt_t.u('R1'), 'read_only', 'help with the opening balance', 'T-000002', 30);
  INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status)
  VALUES ('reseller_user', plt_t.u('RU1'), 'partner-key-000000001', 'POST', '/partner/v1/payouts', plt_t.h('x'), now() + interval '1 day', 201);
  PERFORM plt_t.ok('T26 idempotency keys isolated', (SELECT count(*) = 1 FROM platform.idempotency_key));
  PERFORM plt_t.fails('T26 partner cannot write keys of others',
    format($q$INSERT INTO platform.idempotency_key (principal_kind, principal_id, key, method, path, request_sha256, expires_at, response_status) VALUES ('staff', %L, 'stolen-key-000000001', 'POST', '/x', plt_t.h('x'), now() + interval '1 day', 200)$q$, plt_t.u('A')),
    '%row-level security%');
  PERFORM plt_t.fails('T26 partner impersonation by the acting user only',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, reseller_user_id, reseller_id, mode, reason, ticket_ref, max_minutes) VALUES (%L, %L, 'reseller_user', %L, %L, 'read_only', 'help with the opening balance', 'T-000002', 30)$q$,
           plt_t.u('TA'), plt_t.u('G3'), plt_t.u('RU2'), plt_t.u('R1')),
    'HK_PLT_PARTNER_SCOPE: partner impersonation is requested by the acting reseller user%');
  PERFORM plt_t.fails('T26 partner messages authored by the acting user',
    format($q$INSERT INTO platform.ticket_message (ticket_id, seq, author_kind, author_ref, visibility, body) VALUES (%L, 0, 'reseller_user', %L, 'partner', 'x')$q$, plt_t.u('TK2'), plt_t.u('RU2')),
    'HK_PLT_PARTNER_SCOPE: partner messages are authored by the acting reseller user%');
  -- بدون زمینه: هیچ سطری
  PERFORM set_config('app.reseller_id', '', true);
  PERFORM plt_t.ok('T26 no context, no rows', (SELECT count(*) = 0 FROM platform.tenant) AND (SELECT count(*) = 0 FROM platform.invoice));
  -- نمایندهٔ دوم
  PERFORM set_config('app.reseller_id', plt_t.u('R2')::text, true);
  PERFORM set_config('app.reseller_user_id', plt_t.u('RU2')::text, true);
  PERFORM plt_t.ok('T26 second reseller isolated', (SELECT array_agg(slug ORDER BY slug) = ARRAY['elec-f','shoes-b'] FROM platform.tenant)
                                                  AND (SELECT count(*) = 0 FROM platform.commission_entry) AND (SELECT count(*) = 0 FROM platform.ticket));
END $$;

-- =====================================================================
-- بخش ۵: hk_platform_readonly
-- =====================================================================
RESET ROLE;
SET ROLE hk_platform_readonly;
DO $$
BEGIN
  PERFORM plt_t.fails('T27 readonly cannot read session token hash', $q$SELECT token_hash FROM platform.staff_session$q$, '%permission denied%');
  PERFORM plt_t.fails('T27 readonly cannot read idempotent responses', $q$SELECT response_body FROM platform.idempotency_key$q$, '%permission denied%');
  PERFORM plt_t.ok('T27 readonly reads safe columns', (SELECT count(*) > 0 FROM (SELECT id, staff_id, mfa_at FROM platform.staff_session) x));
  PERFORM plt_t.ok('T27 readonly reads registry', (SELECT count(*) >= 7 FROM platform.tenant));
  PERFORM plt_t.fails('T27 readonly cannot write', $q$UPDATE platform.tenant SET display_name = 'x'$q$, '%permission denied%');
END $$;

-- =====================================================================
-- بخش ۶: postgres — lint، تغییرناپذیری برای مالک، دستکاری زنجیره، جمع‌بندی
-- =====================================================================
RESET ROLE;
-- RV-IT-14 (R-ROLE): فایل DDL صفحهٔ کنترل هرگز رمز نقش نمی‌نویسد و نقش‌ها را NOLOGIN می‌سازد (ورود فقط با ابزار استقرار
-- یا dev_roles.sql). آزمون از ریشهٔ مخزن اجرا می‌شود (هارنس cd می‌کند).
\set plt_pw_lines `grep -cE "PASSWORD +'" docs/design/sql/70_platform.sql`
\set plt_nologin_lines `grep -cF "CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS" docs/design/sql/70_platform.sql`
SELECT plt_t.ok('T28 70_platform.sql writes no role password (RV-IT-14)', :'plt_pw_lines' = '0') \gset
SELECT plt_t.ok('T28 70_platform.sql creates its roles NOLOGIN (RV-IT-14)', :'plt_nologin_lines' = '1') \gset
SELECT plt_t.ok('T28 audit writer never logs in', NOT rolcanlogin) FROM pg_roles WHERE rolname = 'hk_platform_audit_writer' \gset
DO $$
BEGIN
  PERFORM plt_t.ok('T28 security lint clean', NOT EXISTS (SELECT 1 FROM platform.security_lint()));
  PERFORM plt_t.fails('T28 audit append-only even for owner', $q$UPDATE platform.audit_log SET reason = 'x' WHERE seq = 1$q$, 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T28 audit truncate blocked even for owner', $q$TRUNCATE platform.audit_log$q$, 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T28 desired state append-only even for owner', $q$DELETE FROM platform.desired_state$q$, 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T28 wallet entries append-only even for owner', $q$UPDATE platform.wallet_entry SET amount = 1$q$, 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T28 lifecycle events append-only even for owner', $q$DELETE FROM platform.tenant_lifecycle_event$q$, 'HK_PLT_IMMUTABLE%');
  PERFORM plt_t.fails('T28 chain head advances by one', $q$UPDATE platform.audit_chain_head SET last_seq = last_seq + 2$q$, 'HK_PLT_AUDIT_HEAD%');
  PERFORM plt_t.ok('T28 audit chain verifies', NOT EXISTS (SELECT 1 FROM platform.audit_verify()));
  PERFORM plt_t.ok('T28 lifecycle seq gapless per tenant',
    NOT EXISTS (SELECT 1 FROM (SELECT tenant_id, seq, row_number() OVER (PARTITION BY tenant_id ORDER BY seq) rn FROM platform.tenant_lifecycle_event) x WHERE seq <> rn));
  PERFORM plt_t.ok('T28 every status matches the last event',
    NOT EXISTS (SELECT 1 FROM platform.tenant t JOIN LATERAL (SELECT e.to_status FROM platform.tenant_lifecycle_event e WHERE e.tenant_id = t.id ORDER BY seq DESC LIMIT 1) l ON true
                WHERE l.to_status <> t.status));
  PERFORM plt_t.ok('T28 wallets consistent', NOT EXISTS (SELECT 1 FROM platform.v_wallet_integrity));
  PERFORM plt_t.ok('T28 invoice paid_amount = settlements',
    NOT EXISTS (SELECT 1 FROM platform.invoice i WHERE i.paid_amount <> coalesce((SELECT sum(amount) FROM platform.invoice_settlement s WHERE s.invoice_id = i.id), 0)));
  PERFORM plt_t.ok('T28 verified payments are fully accounted',
    NOT EXISTS (SELECT 1 FROM platform.payment p WHERE p.state IN ('verified','partially_refunded','refunded')
                AND p.amount <> coalesce((SELECT sum(amount) FROM platform.invoice_settlement s WHERE s.payment_id = p.id), 0)
                              + coalesce((SELECT sum(amount) FROM platform.wallet_entry e WHERE e.payment_id = p.id AND e.kind IN ('topup','overpayment')), 0)));
  PERFORM plt_t.ok('T28 consumed approvals are decided by someone else',
    NOT EXISTS (SELECT 1 FROM platform.approval_request WHERE status = 'consumed' AND (decided_by IS NULL OR decided_by = requested_by)));
END $$;

-- دستکاری مستقیم (با دور زدن تریگرها) توسط راستی‌آزمای زنجیره کشف می‌شود؛ سپس rollback
BEGIN;
SET LOCAL session_replication_role = replica;
UPDATE platform.audit_log SET reason = 'tampered' WHERE seq = 2;
DO $$
BEGIN
  PERFORM plt_t.ok('T28 tamper detected', EXISTS (SELECT 1 FROM platform.audit_verify() WHERE seq = 2 AND problem = 'row_hash'));
END $$;
ROLLBACK;

-- T32 حذف حتی برای مالک پایگاه داده ممنوع است (لایهٔ دوم پشت GRANT؛ پیام دقیق هر نگهبان)
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
    ('audit_chain_head',        'audit chain head cannot be deleted'),
    ('number_counter',          'number counters are never deleted'),
    ('tenant_legal_hold',       'legal holds are released, never deleted'),
    ('tenant',                  'tenants are purged by lifecycle, never deleted'),
    ('tenant_placement',        'placements are retired, never deleted'),
    ('cell_command',            'commands are never deleted'),
    ('uplink_batch',            'uplink batches are kept for dedupe'),
    ('tenant_entitlement_override', 'overrides are revoked, never deleted'),
    ('ai_provider',             'AI providers are retired, never deleted'),
    ('ai_tenant_override',      'AI overrides are revoked, never deleted'),
    ('subscription',            'subscriptions are cancelled, never deleted'),
    ('house_sync',              'house sync records are kept'),
    ('wallet',                  'wallets are closed, never deleted'),
    ('subscription_term',       'terms are voided, never deleted'),
    ('payment',                 'payments are never deleted'),
    ('refund',                  'refunds are cancelled, never deleted'),
    ('payout',                  'payouts are cancelled, never deleted'),
    ('support_consent',         'consent mirror rows are kept'),
    ('impersonation_request',   'impersonation requests are kept'),
    ('installation',            'installations are deactivated, never deleted'),
    ('license',                 'licenses are cancelled or revoked, never deleted'),
    ('license_activation',      'activation requests are kept'),
    ('backup_drill',            'a finished drill is immutable; a running drill only finishes'),
    ('rules_package',           'rules packages are abandoned, never deleted'),
    ('approval_request',        'DELETE on platform.approval_request is not allowed'),
    ('staff_role_assignment',   'DELETE on platform.staff_role_assignment is not allowed'),
    ('service_order',           'DELETE on platform.service_order is not allowed'),
    ('ticket',                  'DELETE on platform.ticket is not allowed'),
    ('tenant_retired_copy',     'retired copies are tombstones and are kept'),
    ('platform_setting',        'platform settings are changed, never deleted')
  ) v(tbl, msg) LOOP
    PERFORM plt_t.fails('T32 owner cannot delete ' || r.tbl, format('DELETE FROM platform.%I', r.tbl), 'HK_PLT_IMMUTABLE: ' || r.msg || '%');
  END LOOP;
END $$;

-- T32b شاخه‌های دفاع در عمق که از مسیر عادی برنامه دسترس‌پذیر نیستند: با دور زدن آگاهانه (نقش مالک) بررسی می‌شوند؛ همه rollback
BEGIN;
CREATE TABLE plt_t.poke (n int);
CREATE FUNCTION plt_t.poke_fn() RETURNS trigger LANGUAGE plpgsql AS $f$
BEGIN
  UPDATE platform.number_counter SET next_value = next_value + 2 WHERE series = 'ticket';
  RETURN NULL;
END $f$;
CREATE TRIGGER poke AFTER INSERT ON plt_t.poke FOR EACH ROW EXECUTE FUNCTION plt_t.poke_fn();
-- RV-PLT-18: نقشی که migration بعدی با مجوز critical ولی بدون پرچم بسازد باز هم ممتاز است و lint آن را گزارش می‌کند
INSERT INTO platform.staff_role (code, name_fa, name_en, is_privileged) VALUES ('x_approver', 'تأییدکنندهٔ آزمون', 'Test approver', false);
INSERT INTO platform.staff_role_permission (role_code, permission_code) VALUES ('x_approver', 'platform.billing.refund.approve');
DO $$
BEGIN
  PERFORM plt_t.ok('T32 a role holding a critical permission is privileged even without the flag', platform.role_is_privileged('x_approver'));
  PERFORM plt_t.ok('T32 lint flags an unmarked approver role',
    EXISTS (SELECT 1 FROM platform.security_lint() WHERE problem = 'role with a critical permission is not marked privileged' AND object = 'platform.staff_role.x_approver'));
END $$;
DO $$
BEGIN
  PERFORM plt_t.fails('T32 counter advances by exactly one even from a trigger', $q$INSERT INTO plt_t.poke VALUES (1)$q$,
    'HK_PLT_NUMBER_COUNTER: counter only advances by one%');
END $$;
ROLLBACK;

BEGIN;
SET LOCAL session_replication_role = replica;
INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES ('70000000-0000-7000-8000-00000000ffff', 't32-orphan', 'بدون رویداد', 'saas_shared');
SET LOCAL session_replication_role = origin;
DO $$
BEGIN
  PERFORM plt_t.fails('T32 first lifecycle event is the creation event',
    $q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES ('70000000-0000-7000-8000-00000000ffff', 0, 'trial', 'system', 'manual_test')$q$,
    'HK_PLT_INVALID_TRANSITION: first lifecycle event is the creation event%');
END $$;
ROLLBACK;

BEGIN;
DO $$
DECLARE
  v_p uuid; v_a uuid; v_w uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.approval_request (action, subject_type, subject_id, requested_by, reason)
  VALUES ('invoice.void', 'invoice', uuidv7(), plt_t.u('A'), 'request that will expire') RETURNING id INTO v_p;
  SELECT id INTO v_w FROM platform.wallet WHERE tenant_id = plt_t.u('TA');
  v_a := plt_t.approve('wallet.manual_adjustment', 'wallet', v_w, plt_t.u('A'), plt_t.u('O'));
  PERFORM set_config('session_replication_role', 'replica', true);
  UPDATE platform.approval_request SET expires_at = now() - interval '1 minute' WHERE id IN (v_p, v_a);
  PERFORM set_config('session_replication_role', 'origin', true);
  PERFORM plt_t.as_staff(plt_t.u('O'));
  PERFORM plt_t.fails('T32 expired request cannot be decided',
    format($q$UPDATE platform.approval_request SET status = 'approved', decided_by = %L WHERE id = %L$q$, plt_t.u('O'), v_p),
    'HK_PLT_APPROVAL_EXPIRED: approval request has expired%');
  PERFORM plt_t.as_staff(plt_t.u('A'));
  PERFORM plt_t.fails('T32 expired approval cannot be consumed',
    format($q$INSERT INTO platform.wallet_entry (wallet_id, seq, kind, amount, balance_after, idempotency_key, approval_id) VALUES (%L, 0, 'adjustment', 1, 0, 't32-adj-exp', %L)$q$, v_w, v_a),
    'HK_PLT_APPROVAL_EXPIRED: approval has expired%');
END $$;
ROLLBACK;

BEGIN;
DO $$
DECLARE
  v_p platform.payment%ROWTYPE; v_w uuid; v_r uuid := uuidv7();
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('F'));
  SELECT * INTO v_p FROM platform.payment WHERE state = 'verified' AND method = 'gateway' LIMIT 1;
  SELECT id INTO v_w FROM platform.wallet WHERE tenant_id = v_p.tenant_id;
  PERFORM set_config('session_replication_role', 'replica', true);
  INSERT INTO platform.refund (id, wallet_id, payment_id, amount, method, status, approval_id, requested_by)
  VALUES (v_r, v_w, v_p.id, v_p.verified_amount + 1, 'gateway_refund', 'approved', (SELECT id FROM platform.approval_request LIMIT 1), plt_t.u('F'));
  UPDATE platform.wallet SET balance = 1000000000000000 WHERE id = v_w;
  PERFORM set_config('session_replication_role', 'origin', true);
  PERFORM plt_t.fails('T32 refund never exceeds the verified amount (concurrency guard)',
    format($q$UPDATE platform.refund SET status = 'completed', bank_ref = 'B-32' WHERE id = %L$q$, v_r),
    'HK_PLT_REFUND_EXCEEDS: refund exceeds the verified amount%');
END $$;
ROLLBACK;

BEGIN;
DO $$
DECLARE
  v_g uuid := uuidv7(); v_req uuid;
BEGIN
  INSERT INTO platform.support_consent (tenant_id, grant_id, grantee_kind, access_mode, max_session_minutes, starts_at, expires_at, batch_id)
  VALUES (plt_t.u('TA'), v_g, 'platform_support', 'read_only', 60, now() - interval '1 minute', now() + interval '1 day', plt_t.u('UB1'));
  PERFORM plt_t.as_staff(plt_t.u('S'));
  INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('TA'), v_g, 'staff', plt_t.u('S'), 'read_only', 'check the closing balances', 'T-000001', 30) RETURNING id INTO v_req;
  UPDATE platform.support_consent SET revoked_at = now() WHERE grant_id = v_g;
  PERFORM plt_t.fails('T32 consent revoked before the assertion is issued',
    format($q$UPDATE platform.impersonation_request SET status = 'issued', assertion_jti = %L, issued_at = now(), assertion_expires_at = now() + interval '1 minute' WHERE id = %L$q$, uuidv7(), v_req),
    'HK_PLT_CONSENT_INACTIVE: tenant consent ended before the assertion was issued%');
END $$;
ROLLBACK;

-- T34e شاخه‌های دفاع در عمق دور آشتی (فقط با دور زدن آگاهانه با نقش مالک دسترس‌پذیرند؛ همه rollback)
BEGIN;
CREATE TABLE plt_t.nest (tenant_id uuid NOT NULL, mode text NOT NULL);
CREATE FUNCTION plt_t.nest_apply() RETURNS trigger LANGUAGE plpgsql AS $n$
BEGIN
  IF NEW.mode = 'move_copy' THEN
    UPDATE platform.tenant_retired_copy SET cell_id = 'cell-ded' WHERE tenant_id = NEW.tenant_id;
  END IF;
  RETURN NULL;
END $n$;
CREATE TRIGGER trg_nest AFTER INSERT ON plt_t.nest FOR EACH ROW EXECUTE FUNCTION plt_t.nest_apply();
DO $$
BEGIN
  PERFORM plt_t.fails('T34 even a nested writer cannot rewrite a retired copy',
    format($q$INSERT INTO plt_t.nest VALUES (%L, 'move_copy')$q$, plt_t.u('TB')),
    'HK_PLT_IMMUTABLE_FIELD: a retired copy is marked purged once%');
  PERFORM plt_t.fails('T34 a platform setting is a non-billable data-plane limit',
    $q$INSERT INTO platform.platform_setting (feature_key, limit_value, min_value, max_value, description) VALUES ('limit.users', 1, 0, 10, 'not a setting')$q$,
    'HK_PLT_ENTITLEMENT_SHAPE: a platform setting is a non-billable data-plane limit feature%');
  PERFORM plt_t.fails('T34 setting bounds are fixed outside migrations',
    $q$UPDATE platform.platform_setting SET max_value = 999 WHERE feature_key = 'migration.rehearsal.retention_days'$q$,
    'HK_PLT_IMMUTABLE_FIELD: setting identity and bounds change only by migration%');
END $$;
ROLLBACK;

-- T34f پاک‌سازی نسخهٔ بازنشسته زیر توقیف قانونی ممنوع است (rollback)
BEGIN;
SET LOCAL session_replication_role = replica;
UPDATE platform.tenant_retired_copy SET retired_at = now() - interval '31 days', purge_after = now() - interval '1 day'
 WHERE tenant_id = (SELECT plt_t.u('TB'));
SET LOCAL session_replication_role = origin;
SET LOCAL ROLE hk_platform_app;
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.tenant_legal_hold (tenant_id, case_ref, reason, placed_by)
  VALUES (plt_t.u('TB'), 'CASE-91', 'court order covers every copy of the books', plt_t.u('A'));
  PERFORM plt_t.fails('T34 a retired copy under legal hold is not purged',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_LEGAL_HOLD: tenant is under legal hold%');
END $$;
ROLLBACK;

-- T34c (RV-ARCH-07، RV-X4-10، D3-2) نسخهٔ بازنشسته پس از purge_after پاک و سنگ قبر «purge» می‌شود؛ «پاک‌شده» یعنی همه‌جا؛
-- بستهٔ قواعد بی پشتیبانی فعال هم می‌رسد. برای رسیدن به زمان‌های آینده، تاریخ‌ها با دور زدن آگاهانه (replica) جابه‌جا می‌شوند؛ همه rollback.
BEGIN;
SET LOCAL session_replication_role = replica;
UPDATE platform.tenant_retired_copy SET retired_at = now() - interval '31 days', purge_after = now() - interval '1 day'
 WHERE tenant_id = (SELECT plt_t.u('TB'));
UPDATE platform.tenant SET status = 'purging' WHERE id = (SELECT plt_t.u('TB'));
UPDATE platform.license SET not_before = current_date - 30, support_until = current_date - 1 WHERE status = 'issued';
SET LOCAL session_replication_role = origin;
DO $$
BEGIN
  PERFORM plt_t.fails('T34 purged means purged everywhere: an unpurged retired copy blocks it',
    format($q$INSERT INTO platform.tenant_lifecycle_event (tenant_id, seq, to_status, actor_kind, reason_code) VALUES (%L, 0, 'purged', 'system', 'purge_confirmed')$q$, plt_t.u('TB')),
    'HK_PLT_PURGE_PRECONDITION: a retired copy of this tenant on another cell is not purged yet%');
  PERFORM plt_t.ok('T34 D3-2: an installation whose support ended still gets every published rules package',
    NOT EXISTS (SELECT 1 FROM platform.license WHERE status = 'issued' AND support_until >= current_date)
    AND (SELECT count(*) FROM platform.v_installation_rules_eligibility)
        = (SELECT count(*) FROM platform.installation WHERE status IN ('pending_activation','active'))
          * (SELECT count(*) FROM platform.rules_package WHERE status = 'published'));
END $$;
SET LOCAL ROLE hk_platform_app;
DO $$
DECLARE v_cmd uuid;
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('A'));
  INSERT INTO platform.cell_command (cell_id, tenant_id, kind, payload, signature, kid, expires_at, created_by)
  VALUES ('cell-01', plt_t.u('TB'), 'tenant.purge', '{"retired_copy": true}', plt_t.sig(), 'control-2026a', now() + interval '1 day', plt_t.u('A'))
  RETURNING id INTO v_cmd;
  UPDATE platform.cell_command SET status = 'delivered' WHERE id = v_cmd;
  UPDATE platform.cell_command SET status = 'succeeded', result = '{"deleted_rows": 42}' WHERE id = v_cmd;
  PERFORM plt_t.ok('T34 the purge ack marks the retired copy purged',
    (SELECT purged_at IS NOT NULL AND purge_command_id = v_cmd FROM platform.tenant_retired_copy WHERE tenant_id = plt_t.u('TB') AND cell_id = 'cell-01'));
  PERFORM plt_t.ok('T34 a purged retired copy is a purge tombstone of its cell only',
    EXISTS (SELECT 1 FROM platform.v_tenant_tombstone WHERE tenant_id = plt_t.u('TB') AND scope = 'cell_copy' AND cell_id = 'cell-01' AND action = 'purge')
    AND NOT EXISTS (SELECT 1 FROM platform.v_tenant_tombstone WHERE tenant_id = plt_t.u('TB') AND scope = 'tenant'));
  PERFORM plt_t.fails('T34 a retired copy is purged once',
    format($q$INSERT INTO platform.cell_command (cell_id, tenant_id, kind, signature, kid, expires_at) VALUES ('cell-01', %L, 'tenant.purge', plt_t.sig(), 'k', now() + interval '1 day')$q$, plt_t.u('TB')),
    'HK_PLT_COMMAND_WRONG_CELL: purge targets%');
END $$;
ROLLBACK;

-- T36b D4-2 (rollback): ورود پشتیبانی فقط برای مستأجری که صفحهٔ داده‌اش active، read_only یا suspended است؛ در read_only و
-- suspended فقط فقط‌خواندنی («فقط کمک»)؛ هرگز در جابه‌جایی یا خروج (exporting). وضعیت با دور زدن آگاهانه (نقش مالک) چیده می‌شود.
BEGIN;
SET LOCAL session_replication_role = replica;
UPDATE platform.tenant SET status = 'suspended' WHERE id = plt_t.u('TA');
SET LOCAL session_replication_role = origin;
SET LOCAL ROLE hk_platform_app;
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T36 D4-2 a suspended tenant gets no read_write impersonation (help only)',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, target_user_id, reason, ticket_ref, max_minutes)
              VALUES (%L, %L, 'staff', %L, 'read_write', gen_random_uuid(), 'fix a wrong opening balance', 'T-36', 60)$q$,
           plt_t.u('TA'), plt_t.u('G2'), plt_t.u('S')),
    'HK_PLT_IMPERSONATION_TENANT: no read_write impersonation for a tenant whose data plane is suspended%');
  INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes)
  VALUES (plt_t.u('TA'), plt_t.u('G1'), 'staff', plt_t.u('S'), 'read_only', 'help the customer pay the overdue invoice', 'T-36', 30);
  PERFORM plt_t.ok('T36 D4-2 a suspended tenant can still get read-only help',
    (SELECT status = 'approved' FROM platform.impersonation_request WHERE reason = 'help the customer pay the overdue invoice'));
END $$;
RESET ROLE;
SET LOCAL session_replication_role = replica;
UPDATE platform.tenant SET status = 'active' WHERE id = plt_t.u('TA');
UPDATE platform.tenant_placement SET state = 'frozen' WHERE tenant_id = plt_t.u('TA');
SET LOCAL session_replication_role = origin;
SET LOCAL ROLE hk_platform_app;
DO $$
BEGIN
  PERFORM plt_t.as_staff(plt_t.u('S'));
  PERFORM plt_t.fails('T36 D4-2 never an impersonation for a tenant whose data plane is exporting (frozen placement)',
    format($q$INSERT INTO platform.impersonation_request (tenant_id, grant_id, requester_kind, staff_id, mode, reason, ticket_ref, max_minutes)
              VALUES (%L, %L, 'staff', %L, 'read_only', 'help the customer pay the overdue invoice', 'T-36', 30)$q$,
           plt_t.u('TA'), plt_t.u('G1'), plt_t.u('S')),
    'HK_PLT_IMPERSONATION_TENANT: no read_only impersonation for a tenant whose data plane is exporting%');
END $$;
ROLLBACK;

-- T35 (RV-ARCH-06؛ ۰۱ §۵-۷، INV-OPS-14) دو پایگاه داده: سلول (پایگاه موقت) و صفحهٔ کنترل (همین پایگاه). batch_id = UUIDv5 روی
-- (مستأجر، نوع، مجموعهٔ مرتب شناسهٔ رویدادها) و هر تحویل پیش از POST claim می‌شود. «POST موفق، commit سلول ناموفق»: claim دوباره
-- مجموعهٔ تازه‌ای می‌سازد که شناسهٔ دیگری دارد، پس HK_PLT_UPLINK_BATCH_CONFLICT رخ نمی‌دهد و اقلام تکراری با کلید هر قلم
-- (tenant_id, event_id, metric) بی‌اثرند؛ همان مجموعه همان شناسه و hash را دارد و بی‌اثر پذیرفته می‌شود. فرمول پیشین
-- (UUIDv5 نخستین رویداد) برای دو مجموعهٔ متفاوت یک شناسه می‌داد و همین سناریو را با conflict می‌شکست.
CREATE TABLE plt_t.t35 (k text PRIMARY KEY, batch_id uuid, payload_sha256 bytea, items jsonb, n integer);
GRANT SELECT ON plt_t.t35 TO hk_platform_ingest;
SELECT current_database() || '_cell' AS t35_celldb \gset
SELECT format('dbname=postgres port=%s user=postgres', current_setting('port')) AS t35_admin \gset
SELECT plt_t.dblink_exec(:'t35_admin', format('DROP DATABASE IF EXISTS %I WITH (FORCE)', :'t35_celldb')) \gset
SELECT plt_t.dblink_exec(:'t35_admin', format('CREATE DATABASE %I ENCODING ''UTF8'' TEMPLATE template0 LC_COLLATE ''C'' LC_CTYPE ''C.UTF-8''', :'t35_celldb')) \gset
SELECT plt_t.dblink_connect('cell', format('dbname=%s port=%s user=postgres', :'t35_celldb', current_setting('port'))) \gset
SELECT plt_t.dblink_exec('cell', $cell$
  SET client_min_messages = warning;
  CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
  -- مدل کمینهٔ تحویل‌های مشترک uplink در سلول (همان ستون‌های لازم core.outbox_delivery)
  CREATE TABLE delivery (event_id uuid PRIMARY KEY, event_seq bigint NOT NULL UNIQUE, metric text NOT NULL, qty integer NOT NULL,
                         status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done')), lease_owner text,
                         CHECK ((status = 'running') = (lease_owner IS NOT NULL)));
  -- قرارداد ۰۱ §۵-۷ و ۰۹ §۵-۶-۳: name = tenant_id|kind|شناسه‌های مرتب با «,»؛ فضای نام NS_HK_UPLINK (ثابت contracts)
  CREATE FUNCTION uplink_batch_id(p_tenant uuid, p_kind text, p_ids uuid[]) RETURNS uuid LANGUAGE sql IMMUTABLE AS $f$
    SELECT uuid_generate_v5(uuid_generate_v5(uuid_ns_url(), 'urn:hesabketab:uplink'),
                            p_tenant::text || '|' || p_kind || '|' || (SELECT string_agg(x::text, ',' ORDER BY x) FROM unnest(p_ids) x)) $f$;
  -- فرمول کنارگذاشته (فقط برای نمایش شکست پیشین)
  CREATE FUNCTION uplink_batch_id_first_event(p_ids uuid[]) RETURNS uuid LANGUAGE sql IMMUTABLE AS $f$
    SELECT uuid_generate_v5(uuid_generate_v5(uuid_ns_url(), 'urn:hesabketab:uplink'), p_ids[1]::text) $f$;
  -- دسته دقیقاً از مجموعهٔ claim‌شده، به ترتیب event_seq، بی زمان ارسال
  CREATE FUNCTION batch_of(p_tenant uuid, p_worker text) RETURNS TABLE (batch_id uuid, first_event_batch_id uuid, payload_sha256 bytea, items jsonb, n integer)
  LANGUAGE sql STABLE AS $f$
    SELECT uplink_batch_id(p_tenant, 'usage', array_agg(event_id)), uplink_batch_id_first_event(array_agg(event_id ORDER BY event_seq)),
           sha256(convert_to(jsonb_agg(jsonb_build_object('event_id', event_id, 'metric', metric, 'qty', qty) ORDER BY event_seq)::text, 'UTF8')),
           jsonb_agg(jsonb_build_object('event_id', event_id, 'metric', metric, 'qty', qty) ORDER BY event_seq), count(*)::integer
      FROM delivery WHERE status = 'running' AND lease_owner = p_worker $f$;
  INSERT INTO delivery (event_id, event_seq, metric, qty) VALUES
    ('70000000-0000-7000-8000-00000000f351', 1, 'meter.moadian_sent', 1),
    ('70000000-0000-7000-8000-00000000f352', 2, 'meter.moadian_sent', 1),
    ('70000000-0000-7000-8000-00000000f353', 3, 'meter.moadian_sent', 1);
$cell$) \gset
-- ۱) سلول: claim هر سه تحویل پیش از POST (تراکنش باز)
SELECT plt_t.dblink_exec('cell', 'BEGIN') \gset
SELECT plt_t.dblink_exec('cell', $c$UPDATE delivery SET status = 'running', lease_owner = 'w1' WHERE status = 'pending'$c$) \gset
INSERT INTO plt_t.t35 (k, batch_id, payload_sha256, items, n)
SELECT 'set1', b.batch_id, b.payload_sha256, b.items, b.n
  FROM plt_t.dblink('cell', format($c$SELECT * FROM batch_of(%L, 'w1')$c$, plt_t.u('TA'))) AS b(batch_id uuid, first_event_batch_id uuid, payload_sha256 bytea, items jsonb, n integer);
INSERT INTO plt_t.t35 (k, batch_id, payload_sha256)
SELECT 'set1_first', b.first_event_batch_id, b.payload_sha256
  FROM plt_t.dblink('cell', format($c$SELECT * FROM batch_of(%L, 'w1')$c$, plt_t.u('TA'))) AS b(batch_id uuid, first_event_batch_id uuid, payload_sha256 bytea, items jsonb, n integer);
-- ۲) صفحهٔ کنترل: POST پذیرفته و commit می‌شود (نقش ingest)
SET ROLE hk_platform_ingest;
DO $$
DECLARE b plt_t.t35%ROWTYPE;
BEGIN
  SELECT * INTO b FROM plt_t.t35 WHERE k = 'set1';
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (b.batch_id, 'cell', 'cell-02', plt_t.u('TA'), 'usage', b.n, b.payload_sha256) ON CONFLICT (batch_id) DO NOTHING;
  PERFORM set_config('app.uplink_batch_id', b.batch_id::text, true);
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id)
  SELECT plt_t.u('TA'), (i->>'event_id')::uuid, i->>'metric', (i->>'qty')::numeric, now(), current_date, b.batch_id
    FROM jsonb_array_elements(b.items) i
  ON CONFLICT (tenant_id, event_id, metric) DO NOTHING;
END $$;
RESET ROLE;
-- ۳) سلول: commit ناموفق (lease منقضی؛ تحویل‌ها pending می‌مانند) و رویداد تازه‌ای commit می‌شود
SELECT plt_t.dblink_exec('cell', 'ROLLBACK') \gset
SELECT plt_t.dblink_exec('cell', $c$INSERT INTO delivery (event_id, event_seq, metric, qty) VALUES ('70000000-0000-7000-8000-00000000f354', 4, 'meter.moadian_sent', 1)$c$) \gset
-- ۴) claim دوباره: مجموعهٔ تازه {۱..۴}
SELECT plt_t.dblink_exec('cell', 'BEGIN') \gset
SELECT plt_t.dblink_exec('cell', $c$UPDATE delivery SET status = 'running', lease_owner = 'w2' WHERE status = 'pending'$c$) \gset
INSERT INTO plt_t.t35 (k, batch_id, payload_sha256, items, n)
SELECT 'set2', b.batch_id, b.payload_sha256, b.items, b.n
  FROM plt_t.dblink('cell', format($c$SELECT * FROM batch_of(%L, 'w2')$c$, plt_t.u('TA'))) AS b(batch_id uuid, first_event_batch_id uuid, payload_sha256 bytea, items jsonb, n integer);
INSERT INTO plt_t.t35 (k, batch_id, payload_sha256)
SELECT 'set2_first', b.first_event_batch_id, b.payload_sha256
  FROM plt_t.dblink('cell', format($c$SELECT * FROM batch_of(%L, 'w2')$c$, plt_t.u('TA'))) AS b(batch_id uuid, first_event_batch_id uuid, payload_sha256 bytea, items jsonb, n integer);
SET ROLE hk_platform_ingest;
DO $$
DECLARE b1 plt_t.t35%ROWTYPE; b2 plt_t.t35%ROWTYPE;
BEGIN
  SELECT * INTO b1 FROM plt_t.t35 WHERE k = 'set1';
  SELECT * INTO b2 FROM plt_t.t35 WHERE k = 'set2';
  PERFORM plt_t.ok('T35 a different claimed set has a different batch id and hash', b2.n = 4 AND b2.batch_id <> b1.batch_id AND b2.payload_sha256 <> b1.payload_sha256);
  -- POST دستهٔ تازه: هیچ conflict؛ سه قلم تکراری بی‌اثر، قلم چهارم تازه
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (b2.batch_id, 'cell', 'cell-02', plt_t.u('TA'), 'usage', b2.n, b2.payload_sha256) ON CONFLICT (batch_id) DO NOTHING;
  PERFORM set_config('app.uplink_batch_id', b2.batch_id::text, true);
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id)
  SELECT plt_t.u('TA'), (i->>'event_id')::uuid, i->>'metric', (i->>'qty')::numeric, now(), current_date, b2.batch_id
    FROM jsonb_array_elements(b2.items) i
  ON CONFLICT (tenant_id, event_id, metric) DO NOTHING;
END $$;
RESET ROLE;
-- ۵) سلول: این بار commit موفق
SELECT plt_t.dblink_exec('cell', $c$UPDATE delivery SET status = 'done', lease_owner = NULL WHERE status = 'running' AND lease_owner = 'w2'$c$) \gset
SELECT plt_t.dblink_exec('cell', 'COMMIT') \gset
-- ۶) تکرار همان مجموعه (مثلاً پاسخ ۲xx گم شده): همان شناسه و hash ← بی‌اثر
SET ROLE hk_platform_ingest;
DO $$
DECLARE b2 plt_t.t35%ROWTYPE;
BEGIN
  SELECT * INTO b2 FROM plt_t.t35 WHERE k = 'set2';
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (b2.batch_id, 'cell', 'cell-02', plt_t.u('TA'), 'usage', b2.n, b2.payload_sha256) ON CONFLICT (batch_id) DO NOTHING;
  PERFORM set_config('app.uplink_batch_id', b2.batch_id::text, true);
  INSERT INTO platform.usage_event (tenant_id, event_id, metric, quantity, occurred_at, day, batch_id)
  SELECT plt_t.u('TA'), (i->>'event_id')::uuid, i->>'metric', (i->>'qty')::numeric, now(), current_date, b2.batch_id
    FROM jsonb_array_elements(b2.items) i
  ON CONFLICT (tenant_id, event_id, metric) DO NOTHING;
END $$;
RESET ROLE;
DO $$
DECLARE b1 plt_t.t35%ROWTYPE; b2 plt_t.t35%ROWTYPE; f1 plt_t.t35%ROWTYPE; f2 plt_t.t35%ROWTYPE;
BEGIN
  SELECT * INTO b1 FROM plt_t.t35 WHERE k = 'set1';  SELECT * INTO b2 FROM plt_t.t35 WHERE k = 'set2';
  SELECT * INTO f1 FROM plt_t.t35 WHERE k = 'set1_first';  SELECT * INTO f2 FROM plt_t.t35 WHERE k = 'set2_first';
  PERFORM plt_t.ok('T35 retry after a failed cell commit: both batches accepted, each item counted once',
    (SELECT count(*) = 2 FROM platform.uplink_batch WHERE batch_id IN (b1.batch_id, b2.batch_id))
    AND (SELECT count(*) = 4 FROM platform.usage_event WHERE tenant_id = plt_t.u('TA') AND metric = 'meter.moadian_sent'
                                                         AND event_id::text LIKE '70000000-0000-7000-8000-00000000f35_')
    AND (SELECT quantity = 4 FROM platform.usage_daily WHERE tenant_id = plt_t.u('TA') AND metric = 'meter.moadian_sent' AND day = current_date));
  PERFORM plt_t.ok('T35 the same set again is a no-op', (SELECT count(*) = 1 FROM platform.uplink_batch WHERE batch_id = b2.batch_id));
  PERFORM plt_t.ok('T35 the cell marked done only its own claimed deliveries',
    (SELECT n = 4 FROM plt_t.dblink('cell', $c$SELECT count(*)::integer FROM delivery WHERE status = 'done'$c$) AS d(n integer)));
  -- چرا فرمول پیشین شکست می‌خورد: هر دو مجموعه یک شناسه می‌گرفتند و hash متفاوت ← conflict
  PERFORM plt_t.ok('T35 the retired first-event formula gives two different sets one id', f1.batch_id = f2.batch_id);
  SET LOCAL ROLE hk_platform_ingest;
  INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
  VALUES (f1.batch_id, 'cell', 'cell-02', plt_t.u('TA'), 'usage', 3, f1.payload_sha256);
  PERFORM plt_t.fails('T35 the first-event formula would turn the retry into HK_PLT_UPLINK_BATCH_CONFLICT',
    format($q$INSERT INTO platform.uplink_batch (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)
              VALUES (%L, 'cell', 'cell-02', %L, 'usage', 4, %L) ON CONFLICT (batch_id) DO NOTHING$q$, f2.batch_id, plt_t.u('TA'), f2.payload_sha256),
    'HK_PLT_UPLINK_BATCH_CONFLICT%');
  RESET ROLE;
END $$;
SELECT plt_t.dblink_disconnect('cell') \gset
SELECT plt_t.dblink_exec(:'t35_admin', format('DROP DATABASE IF EXISTS %I WITH (FORCE)', :'t35_celldb')) \gset
DROP TABLE plt_t.t35;

SELECT 'ALL 70_platform TESTS PASSED';
