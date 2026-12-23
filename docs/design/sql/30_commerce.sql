-- =====================================================================
-- حساب‌کتاب — 30_commerce.sql   (سند طراحی: docs/design/05-commerce.md)
-- بازرگانی: انبار و ارزیابی (inventory)، فروش (sales)، خرید (purchase).
--
-- پیش‌نیاز (به همین ترتیب): 00_foundation.sql → 10_core.sql → 20_ledger.sql → 25_masterdata.sql.
-- اجرا با نقش migrator/superuser روی پایگاه دادهٔ UTF8.
-- قواعد مشترک: PK = id uuid DEFAULT uuidv7()؛ هر جدول مستأجری tenant_id NOT NULL،
-- UNIQUE (tenant_id, id) و core.enable_tenant_rls؛ ارجاع بین جدول‌های مستأجری همیشه FK ترکیبی
-- (tenant_id, x_id). ارجاع به ماژول‌های بیرون از وابستگی‌ها (treasury، tax، rules، pos) فقط ستون uuid
-- است و FKهایشان در سند §۱۲ آمده‌اند (99_cross_fk.sql).
--
-- موتور ارزیابی (inventory) در پایگاه داده است: درج stock_move با تریگر ارزیابی می‌شود؛ لایه‌های
-- ارزش (valuation_layer) و وضعیت‌های مشتق (cost_pool، fifo_layer، stock_balance، pool_checkpoint)
-- فقط با توابع SECURITY DEFINER مالکِ hk_inventory_definer نوشته می‌شوند. hk_app روی آن‌ها فقط SELECT دارد.
-- =====================================================================

-- ---------- پیش‌شرط‌ها ----------
DO $$
BEGIN
  IF current_setting('server_encoding') <> 'UTF8' THEN
    RAISE EXCEPTION 'HK_ENCODING: data-plane database must be UTF8 (found %)', current_setting('server_encoding');
  END IF;
  IF to_regprocedure('core.number_next(uuid,text,text,text,uuid)') IS NULL
     OR to_regclass('ledger.journal') IS NULL OR to_regclass('catalog.item_variant') IS NULL THEN
    RAISE EXCEPTION 'HK_PREREQ: apply 10_core.sql, 20_ledger.sql and 25_masterdata.sql first';
  END IF;
END $$;

-- ---------- نقش مالک توابع definer موتور ارزیابی: فقط 00_foundation.sql آن را می‌سازد (R-ROLE؛ RV-IT-15، CR-C03) ----------
-- این فایل هیچ نقشی نمی‌سازد؛ فقط وجود نقش (NOLOGIN، NOBYPASSRLS) را assert و دسترسی اسکیما را می‌دهد.
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'hk_inventory_definer' AND NOT rolcanlogin AND NOT rolbypassrls AND NOT rolsuper) THEN
    RAISE EXCEPTION 'HK_PREREQ: 30_commerce.sql needs role hk_inventory_definer (NOLOGIN NOBYPASSRLS) from 00_foundation.sql';
  END IF;
END $$;
GRANT USAGE ON SCHEMA core, ref, ledger, catalog, parties, inventory TO hk_inventory_definer;

-- ترتیب سراسری حرکت‌های انبار (فقط ترتیب؛ پس از درون‌ریزی .hkx با setval هم‌تراز می‌شود)
CREATE SEQUENCE IF NOT EXISTS inventory.posting_seq AS bigint;

-- =====================================================================
-- ۱. inventory — پیکربندی
-- =====================================================================

-- سیاست موجودی شرکت (تاریخ‌دار). v1: روش ارزیابی و دامنهٔ استخر پس از اولین حرکت ثابت‌اند؛
-- فقط حالت دائمی/ادواری می‌تواند در ردیف تازه از آغاز سال مالی بعد عوض شود.
CREATE TABLE IF NOT EXISTS inventory.company_policy (
  tenant_id                uuid NOT NULL REFERENCES core.tenant(id),
  id                       uuid NOT NULL DEFAULT uuidv7(),
  company_id               uuid NOT NULL,
  effective_from           date NOT NULL,
  valuation_method         text NOT NULL DEFAULT 'moving_average' CHECK (valuation_method IN ('moving_average','fifo')),
  inventory_mode           text NOT NULL DEFAULT 'perpetual' CHECK (inventory_mode IN ('perpetual','periodic')),
  cost_pool_scope          text NOT NULL DEFAULT 'company' CHECK (cost_pool_scope IN ('company','warehouse')),
  negative_stock_default   text NOT NULL DEFAULT 'allow_warn' CHECK (negative_stock_default IN ('allow','allow_warn','block')),
  price_difference_policy  text NOT NULL DEFAULT 'revalue_stock' CHECK (price_difference_policy IN ('revalue_stock','price_difference_account')),
  source_pack              text,
  source_pack_version      text,
  created_by               uuid,
  created_at               timestamptz NOT NULL DEFAULT now(),
  updated_at               timestamptz NOT NULL DEFAULT now(),
  row_version              integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, effective_from),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((source_pack IS NULL) = (source_pack_version IS NULL))
);
SELECT core.enable_tenant_rls('inventory.company_policy');

CREATE TABLE IF NOT EXISTS inventory.warehouse (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  branch_id            uuid,
  code                 text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$'),
  name                 text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  name_search          text GENERATED ALWAYS AS (core.fa_search_key(name)) STORED,
  kind                 text NOT NULL DEFAULT 'standard' CHECK (kind IN ('standard','transit','consignee')),   -- consignee: انبار امانت‌گیر (§۵-۱۸)
  negative_policy      text NOT NULL DEFAULT 'inherit' CHECK (negative_policy IN ('inherit','allow','allow_warn','block')),
  is_default_transit   boolean NOT NULL DEFAULT false,
  is_active            boolean NOT NULL DEFAULT true,
  address              text CHECK (address = core.fa_normalize_text(address)),
  source_pack          text,
  source_pack_version  text,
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
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT warehouse_branch_required CHECK (kind = 'transit' OR branch_id IS NOT NULL),
  CONSTRAINT warehouse_transit_blocks_negative CHECK (kind <> 'transit' OR negative_policy = 'block'),
  CONSTRAINT warehouse_default_transit_kind CHECK (NOT is_default_transit OR kind = 'transit'),
  CHECK ((source_pack IS NULL) = (source_pack_version IS NULL))
);
SELECT core.enable_tenant_rls('inventory.warehouse');
ALTER TABLE inventory.warehouse ADD COLUMN IF NOT EXISTS consignee_party_id uuid;            -- امانت‌گیر (kind=consignee؛ D4-3، قیدها در §۲۲-ب)
CREATE UNIQUE INDEX IF NOT EXISTS warehouse_one_default_transit ON inventory.warehouse (tenant_id, company_id)
  WHERE is_default_transit AND is_active;

-- مکان/قفسه (v2؛ مدل داده آماده)
CREATE TABLE IF NOT EXISTS inventory.location (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  company_id    uuid NOT NULL,
  warehouse_id  uuid NOT NULL,
  parent_id     uuid,
  code          text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$'),
  name          text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 120),
  is_active     boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  row_version   integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, warehouse_id, id),
  UNIQUE (tenant_id, warehouse_id, code),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, warehouse_id, parent_id) REFERENCES inventory.location(tenant_id, warehouse_id, id),
  CHECK (parent_id IS NULL OR parent_id <> id)
);
SELECT core.enable_tenant_rls('inventory.location');

-- انبار پیش‌فرض هر شعبه (فروش، دریافت، مصرف دستور پخت)
CREATE TABLE IF NOT EXISTS inventory.branch_default (
  tenant_id                 uuid NOT NULL REFERENCES core.tenant(id),
  id                        uuid NOT NULL DEFAULT uuidv7(),
  company_id                uuid NOT NULL,
  branch_id                 uuid NOT NULL,
  sales_warehouse_id        uuid,
  receipt_warehouse_id      uuid,
  consumption_warehouse_id  uuid,
  updated_at                timestamptz NOT NULL DEFAULT now(),
  row_version               integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, branch_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, sales_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, receipt_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, consumption_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('inventory.branch_default');

-- حداقل/حداکثر موجودی (v1 هشدار؛ v2 پیشنهاد سفارش)
CREATE TABLE IF NOT EXISTS inventory.reorder_rule (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  company_id    uuid NOT NULL,
  warehouse_id  uuid NOT NULL,
  item_id       uuid NOT NULL,
  variant_id    uuid NOT NULL,
  min_qty       core.qty NOT NULL CHECK (min_qty >= 0),
  max_qty       core.qty,
  reorder_qty   core.qty CHECK (reorder_qty > 0),
  is_active     boolean NOT NULL DEFAULT true,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  row_version   integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, warehouse_id, variant_id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  CHECK (max_qty IS NULL OR max_qty >= min_qty)
);
SELECT core.enable_tenant_rls('inventory.reorder_rule');

-- =====================================================================
-- ۲. inventory — بچ، سریال، bundle ردیابی
-- =====================================================================
CREATE TABLE IF NOT EXISTS inventory.batch (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  item_id            uuid NOT NULL,
  variant_id         uuid,
  batch_no           text NOT NULL CHECK (batch_no = core.fa_normalize_ident(batch_no) AND char_length(batch_no) BETWEEN 1 AND 60),
  mfg_date           date,
  expiry_date        date,
  supplier_party_id  uuid,
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active','blocked','recalled')),
  notes              text CHECK (notes = core.fa_normalize_text(notes)),
  created_by         uuid,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, item_id, id),
  UNIQUE (tenant_id, item_id, batch_no),
  FOREIGN KEY (tenant_id, item_id) REFERENCES catalog.item(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, supplier_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK (expiry_date IS NULL OR mfg_date IS NULL OR expiry_date >= mfg_date)
);
SELECT core.enable_tenant_rls('inventory.batch');
CREATE INDEX IF NOT EXISTS batch_expiry_idx ON inventory.batch (tenant_id, item_id, expiry_date) WHERE status = 'active';

-- سریال: وضعیت جاری فقط با تریگر serial_move (definer) تغییر می‌کند.
CREATE TABLE IF NOT EXISTS inventory.serial (
  tenant_id                   uuid NOT NULL REFERENCES core.tenant(id),
  id                          uuid NOT NULL DEFAULT uuidv7(),
  item_id                     uuid NOT NULL,
  variant_id                  uuid NOT NULL,
  serial_no                   text NOT NULL CHECK (serial_no = core.fa_normalize_ident(serial_no) AND char_length(serial_no) BETWEEN 1 AND 80),
  batch_id                    uuid,
  status                      text NOT NULL DEFAULT 'registered' CHECK (status IN ('registered','in_stock','out')),
  company_id                  uuid,
  warehouse_id                uuid,
  last_move_id                uuid,
  last_move_kind              text,
  warranty_start              date,
  warranty_end                date,
  warranty_provider_party_id  uuid,
  sold_to_party_id            uuid,
  -- تاریخچهٔ مهاجرت (RV-MG-26، CR-MG26؛ InventoryImportService.serial_history): سریال فروخته‌شده در نرم‌افزار قبلی با status='out'،
  -- بی‌حرکت انبار و بی‌GL؛ فروش و گارانتی از منبع. lineage در migration.id_map است (idempotency)؛ history_ref شمارهٔ فاکتور مبدأ
  origin                      text NOT NULL DEFAULT 'native' CHECK (origin IN ('native','migration')),
  history_sale_date           date,
  history_ref                 text CHECK (char_length(history_ref) BETWEEN 1 AND 200),
  notes                       text CHECK (notes = core.fa_normalize_text(notes)),
  created_at                  timestamptz NOT NULL DEFAULT now(),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  row_version                 integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, item_id, id),
  UNIQUE (tenant_id, item_id, serial_no),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, warranty_provider_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, sold_to_party_id) REFERENCES parties.party(tenant_id, id),
  CONSTRAINT serial_location_shape CHECK ((status = 'in_stock') = (warehouse_id IS NOT NULL)),
  CONSTRAINT serial_company_shape CHECK (warehouse_id IS NULL OR company_id IS NOT NULL),
  CONSTRAINT serial_warranty_shape CHECK (warranty_end IS NULL OR (warranty_start IS NOT NULL AND warranty_end >= warranty_start)),
  CONSTRAINT serial_history_shape CHECK ((origin = 'migration') = (history_sale_date IS NOT NULL)
                                         AND (origin = 'migration' OR history_ref IS NULL))
);
SELECT core.enable_tenant_rls('inventory.serial');
CREATE INDEX IF NOT EXISTS serial_location_idx ON inventory.serial (tenant_id, warehouse_id, variant_id) WHERE status = 'in_stock';

-- bundle ردیابی (سریال/بچ جدا از سطر سند؛ الگوی Serial and Batch Bundle)
CREATE TABLE IF NOT EXISTS inventory.tracking_bundle (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  item_id          uuid NOT NULL,
  variant_id       uuid NOT NULL,
  warehouse_id     uuid NOT NULL,
  direction        text NOT NULL CHECK (direction IN ('in','out')),
  total_qty_base   core.qty NOT NULL CHECK (total_qty_base > 0),
  status           text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  source_module    text CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type  text CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id    uuid,
  source_line_id   uuid,
  created_by       uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((source_doc_type IS NULL) = (source_doc_id IS NULL)),
  CHECK (status = 'draft' OR source_doc_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('inventory.tracking_bundle');

CREATE TABLE IF NOT EXISTS inventory.tracking_bundle_entry (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  bundle_id         uuid NOT NULL,
  serial_id         uuid,
  serial_no         text CHECK (serial_no = core.fa_normalize_ident(serial_no) AND char_length(serial_no) BETWEEN 1 AND 80),
  batch_id          uuid,
  new_batch_no      text CHECK (new_batch_no = core.fa_normalize_ident(new_batch_no) AND char_length(new_batch_no) BETWEEN 1 AND 60),
  new_batch_mfg     date,
  new_batch_expiry  date,
  qty_base          core.qty NOT NULL CHECK (qty_base > 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, bundle_id, serial_id),
  UNIQUE (tenant_id, bundle_id, serial_no),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, serial_id) REFERENCES inventory.serial(tenant_id, id),
  FOREIGN KEY (tenant_id, batch_id) REFERENCES inventory.batch(tenant_id, id),
  CONSTRAINT bundle_entry_one_serial CHECK (num_nonnulls(serial_id, serial_no) <= 1),
  CONSTRAINT bundle_entry_one_batch CHECK (num_nonnulls(batch_id, new_batch_no) <= 1),
  CONSTRAINT bundle_entry_serial_qty CHECK ((serial_id IS NULL AND serial_no IS NULL) OR qty_base = 1),
  CONSTRAINT bundle_entry_new_batch_dates CHECK (new_batch_no IS NOT NULL OR (new_batch_mfg IS NULL AND new_batch_expiry IS NULL)),
  CONSTRAINT bundle_entry_not_empty CHECK (num_nonnulls(serial_id, serial_no, batch_id, new_batch_no) >= 1)
);
SELECT core.enable_tenant_rls('inventory.tracking_bundle_entry');

-- =====================================================================
-- ۳. inventory — اسناد انبار (انتقال، تعدیل/ضایعات/مصرف، تولید داخلی، افتتاحیه)
-- =====================================================================
CREATE TABLE IF NOT EXISTS inventory.stock_doc (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,
  branch_id              uuid,
  doc_type               text NOT NULL CHECK (doc_type IN ('transfer','adjustment','production','opening')),
  status                 text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','in_transit','posted','cancelled')),
  doc_date               date NOT NULL,
  received_date          date,
  number_issued_id       uuid,
  doc_no                 text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  warehouse_id           uuid NOT NULL,
  to_warehouse_id        uuid,
  transit_warehouse_id   uuid,
  two_step               boolean NOT NULL DEFAULT false,
  count_session_id       uuid,
  bom_id                 uuid,
  reason_code            text CHECK (reason_code ~ '^[a-z][a-z0-9_]{1,40}$'),
  amount_unit            core.amount_unit,
  origin                 text NOT NULL DEFAULT 'online' CHECK (origin IN ('online','offline_device','migration','system')),
  description            text CHECK (description = core.fa_normalize_text(description)),
  gl_status              text NOT NULL DEFAULT 'pending' CHECK (gl_status IN ('pending','posted','not_required','deferred')),
  gl_journal_id          uuid,
  gl_receive_journal_id  uuid,
  cancel_journal_id      uuid,
  approval_request_id    uuid,
  approval_subject_type  text GENERATED ALWAYS AS ('inventory.stock_doc') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  posted_by              uuid,
  posted_at              timestamptz,
  received_by            uuid,
  received_at            timestamptz,
  cancelled_by           uuid,
  cancelled_at           timestamptz,
  cancel_reason          text,
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  row_version            integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, to_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, transit_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, bom_id) REFERENCES catalog.bom(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_receive_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT stock_doc_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, received_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT stock_doc_number_when_issued CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL)),
  CONSTRAINT stock_doc_posted_meta CHECK (status = 'draft' OR posted_at IS NOT NULL),
  CONSTRAINT stock_doc_cancel_meta CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT stock_doc_transfer_shape CHECK (
        (doc_type = 'transfer' AND to_warehouse_id IS NOT NULL AND warehouse_id <> to_warehouse_id
           AND (two_step = (transit_warehouse_id IS NOT NULL)))
     OR (doc_type <> 'transfer' AND transit_warehouse_id IS NULL AND NOT two_step AND to_warehouse_id IS NULL)),
  CONSTRAINT stock_doc_in_transit_shape CHECK (status <> 'in_transit' OR two_step),
  CONSTRAINT stock_doc_received_shape CHECK (received_date IS NULL OR two_step),
  CONSTRAINT stock_doc_received_meta CHECK ((received_at IS NULL) = (received_date IS NULL)),
  CONSTRAINT stock_doc_two_step_posted CHECK (NOT (two_step AND status = 'posted') OR received_date IS NOT NULL),
  CONSTRAINT stock_doc_received_after CHECK (received_date IS NULL OR received_date >= doc_date),
  CONSTRAINT stock_doc_opening_unit CHECK (doc_type <> 'opening' OR amount_unit IS NOT NULL),
  CONSTRAINT stock_doc_gl_link CHECK ((gl_status = 'posted') = (gl_journal_id IS NOT NULL)),
  CONSTRAINT stock_doc_gl_when_posted CHECK (status = 'draft' OR gl_status <> 'pending'),
  CONSTRAINT stock_doc_cancel_gl CHECK (status <> 'cancelled' OR gl_status <> 'posted' OR cancel_journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('inventory.stock_doc');
CREATE INDEX IF NOT EXISTS stock_doc_date_idx ON inventory.stock_doc (tenant_id, company_id, doc_type, doc_date);

CREATE TABLE IF NOT EXISTS inventory.stock_doc_line (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  doc_id              uuid NOT NULL,
  line_no             integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id             uuid NOT NULL,
  variant_id          uuid NOT NULL,
  uom_id              uuid NOT NULL,
  qty                 core.qty NOT NULL CHECK (qty > 0),
  qty_base            core.qty NOT NULL CHECK (qty_base > 0),
  direction           text NOT NULL CHECK (direction IN ('in','out')),
  role                text NOT NULL DEFAULT 'normal' CHECK (role IN ('normal','output','component')),
  cost_group_id       uuid,
  batch_id            uuid,
  bundle_id           uuid,
  input_unit_cost     core.rate CHECK (input_unit_cost >= 0),
  input_value         core.amount CHECK (input_value >= 0),
  input_cost_status   text NOT NULL DEFAULT 'known' CHECK (input_cost_status IN ('known','unknown')),
  received_qty_base   core.qty,
  reason_code         text CHECK (reason_code ~ '^[a-z][a-z0-9_]{1,40}$'),
  description         text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, doc_id, line_no),
  FOREIGN KEY (tenant_id, doc_id) REFERENCES inventory.stock_doc(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id),
  CONSTRAINT stock_doc_line_unknown_cost CHECK (input_cost_status = 'known' OR (input_value IS NULL AND input_unit_cost IS NULL)),
  CONSTRAINT stock_doc_line_received CHECK (received_qty_base IS NULL OR (received_qty_base >= 0 AND received_qty_base <= qty_base)),
  CONSTRAINT stock_doc_line_role_group CHECK ((role = 'normal') = (cost_group_id IS NULL)),
  CONSTRAINT stock_doc_line_role_direction CHECK (role = 'normal' OR (role = 'output') = (direction = 'in'))
);
SELECT core.enable_tenant_rls('inventory.stock_doc_line');

-- =====================================================================
-- ۴. inventory — دفتر موجودی و ارزیابی
-- =====================================================================

-- استخر بها (مشتق؛ فقط موتور definer می‌نویسد). کلید: (شرکت، SKU) یا (شرکت، SKU، انبار) طبق cost_pool_scope.
CREATE TABLE IF NOT EXISTS inventory.cost_pool (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  item_id          uuid NOT NULL,
  variant_id       uuid NOT NULL,
  warehouse_id     uuid,                       -- NULL = دامنهٔ شرکت
  method           text NOT NULL CHECK (method IN ('moving_average','fifo')),
  minor_unit       smallint NOT NULL CHECK (minor_unit BETWEEN 0 AND 4),
  qty              core.qty NOT NULL DEFAULT 0,
  value            core.amount NOT NULL DEFAULT 0,
  deficit_qty      core.qty NOT NULL DEFAULT 0 CHECK (deficit_qty >= 0),       -- فقط FIFO: مقدار صادرشده بیش از موجودی
  deficit_value    core.amount NOT NULL DEFAULT 0 CHECK (deficit_value >= 0),  -- ارزش برآوردی همان مقدار
  last_unit_cost   core.rate,
  last_date        date,
  last_seq         bigint,
  dirty_from_date  date,
  dirty_from_seq   bigint,
  dirty_since      timestamptz,
  move_count       bigint NOT NULL DEFAULT 0,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, company_id, variant_id, warehouse_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  CHECK ((dirty_from_date IS NULL) = (dirty_from_seq IS NULL)),
  CHECK ((dirty_from_date IS NULL) = (dirty_since IS NULL)),
  CHECK (method = 'fifo' OR (deficit_qty = 0 AND deficit_value = 0))
);
SELECT core.enable_tenant_rls('inventory.cost_pool');
CREATE INDEX IF NOT EXISTS cost_pool_dirty_idx ON inventory.cost_pool (tenant_id, company_id, dirty_from_date) WHERE dirty_from_date IS NOT NULL;

CREATE TABLE IF NOT EXISTS inventory.repost_run (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  trigger_reason   text NOT NULL CHECK (trigger_reason IN ('backdated','cost_adjustment','cascade','manual','integrity')),
  status           text NOT NULL DEFAULT 'running' CHECK (status IN ('running','completed','failed')),
  gl_floor_date    date NOT NULL,
  pools_processed  integer NOT NULL DEFAULT 0 CHECK (pools_processed >= 0),
  moves_scanned    integer NOT NULL DEFAULT 0 CHECK (moves_scanned >= 0),
  layers_added     integer NOT NULL DEFAULT 0 CHECK (layers_added >= 0),
  total_delta      core.amount NOT NULL DEFAULT 0,
  journal_count    integer NOT NULL DEFAULT 0 CHECK (journal_count >= 0),
  error            text,
  requested_by     uuid,
  started_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, requested_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((status = 'running') = (finished_at IS NULL)),
  CHECK (status <> 'failed' OR error IS NOT NULL)
);
SELECT core.enable_tenant_rls('inventory.repost_run');

-- حرکت انبار: فقط‌افزودنی؛ یک سطر برای هر (سطر سند، انبار، SKU، بچ). سریال‌ها در serial_move.
CREATE TABLE IF NOT EXISTS inventory.stock_move (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  branch_id            uuid,
  warehouse_id         uuid NOT NULL,
  location_id          uuid,
  item_id              uuid NOT NULL,
  variant_id           uuid NOT NULL,
  batch_id             uuid,
  move_date            date NOT NULL,
  posting_seq          bigint NOT NULL,
  move_kind            text NOT NULL CHECK (move_kind IN (
                         'receipt','purchase_return','sale_issue','sale_return','transfer_out','transfer_in',
                         'adjust_in','adjust_out','production_in','production_out','backflush','consumption','waste','opening',
                         'consign_receipt','consign_return')),     -- رسید و برگشت کالای امانی نزد ما (D4-3؛ §۵-۱۸)
  qty_base             core.qty NOT NULL CHECK (qty_base <> 0),
  uom_id               uuid NOT NULL,
  qty_uom              core.qty NOT NULL CHECK (qty_uom > 0),
  valuation_rule       text NOT NULL CHECK (valuation_rule IN ('input','pool_out','pool_in','source','reverse','components','none')),  -- none: امانی، بی‌ارزش
  input_value          core.amount CHECK (input_value >= 0),
  input_unit_cost      core.rate CHECK (input_unit_cost >= 0),
  input_cost_status    text NOT NULL DEFAULT 'known' CHECK (input_cost_status IN ('known','unknown')),
  cost_source_move_id  uuid,
  reversal_of_move_id  uuid,
  cost_group_id        uuid,
  pool_id              uuid NOT NULL,
  party_id             uuid,
  bom_id               uuid,
  bundle_id            uuid,
  asset_account_id     uuid,                -- حساب موجودی ثبت‌شده در GL (حالت دائمی)؛ مبنای تطبیق زیردفتر
  contra_posting_key   text,
  source_module        text NOT NULL CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type      text NOT NULL CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id        uuid NOT NULL,
  source_line_id       uuid,
  origin               text NOT NULL DEFAULT 'online' CHECK (origin IN ('online','offline_device','migration','system')),
  device_id            uuid,                -- دستگاه صندوق برای فروش آفلاین (RV-COM-20)
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, warehouse_id, location_id) REFERENCES inventory.location(tenant_id, warehouse_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, company_id, cost_source_move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reversal_of_move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, pool_id) REFERENCES inventory.cost_pool(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, bom_id) REFERENCES catalog.bom(tenant_id, id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, asset_account_id) REFERENCES ledger.account(tenant_id, company_id, id),
  FOREIGN KEY (contra_posting_key) REFERENCES ledger.posting_key(key),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT stock_move_input_shape CHECK (valuation_rule <> 'input' OR input_cost_status = 'unknown'
                                           OR num_nonnulls(input_value, input_unit_cost) >= 1),
  CONSTRAINT stock_move_input_only CHECK (valuation_rule = 'input'
                                          OR (input_value IS NULL AND input_unit_cost IS NULL AND input_cost_status = 'known')),
  CONSTRAINT stock_move_unknown_cost CHECK (input_cost_status = 'known' OR (input_value IS NULL AND input_unit_cost IS NULL)),
  CONSTRAINT stock_move_source_shape CHECK ((valuation_rule = 'source') = (cost_source_move_id IS NOT NULL AND reversal_of_move_id IS NULL)),
  CONSTRAINT stock_move_reverse_shape CHECK ((valuation_rule = 'reverse') = (reversal_of_move_id IS NOT NULL)),
  CONSTRAINT stock_move_reverse_source CHECK (reversal_of_move_id IS NULL OR cost_source_move_id IS NULL),
  CONSTRAINT stock_move_components_shape CHECK (valuation_rule <> 'components' OR cost_group_id IS NOT NULL),
  CONSTRAINT stock_move_production_group CHECK (move_kind NOT IN ('production_in','production_out') OR cost_group_id IS NOT NULL),
  -- استثنای «صندوق آفلاین هرگز رد نمی‌شود» فقط برای فروش ثبت‌شده از دستگاه (RV-COM-20)
  CONSTRAINT stock_move_offline_device CHECK ((origin = 'offline_device') = (device_id IS NOT NULL)
                                              AND (origin <> 'offline_device' OR source_module IN ('pos','sales')))
);
SELECT core.enable_tenant_rls('inventory.stock_move');
ALTER TABLE inventory.stock_move ADD COLUMN IF NOT EXISTS consignment_agreement_id uuid;     -- بُعد مالکیت: NULL = مال فروشگاه (D4-3؛ §۲۲-ب)
ALTER TABLE inventory.stock_move ADD COLUMN IF NOT EXISTS memo_value core.amount;            -- ارزش انتظامی حرکت امانی (RA-14؛ فقط موتور؛ §۲۲-ب)
CREATE UNIQUE INDEX IF NOT EXISTS stock_move_seq_uq ON inventory.stock_move (tenant_id, posting_seq);
CREATE UNIQUE INDEX IF NOT EXISTS stock_move_one_reversal ON inventory.stock_move (tenant_id, reversal_of_move_id) WHERE reversal_of_move_id IS NOT NULL;
-- تلهٔ «تکرار افتتاحیهٔ انبار» (پژوهش ۰۱): یک افتتاحیهٔ «زنده» برای هر (شرکت، انبار، SKU، بچ) — در stock_move_before زیر قفل
-- مشورتی کلید سنجیده می‌شود تا افتتاحیهٔ برگشت‌خورده (ابطال/بازگشت مهاجرت) دوباره قابل ورود باشد (RV-COM-11).
DROP INDEX IF EXISTS inventory.stock_move_one_opening;
CREATE INDEX IF NOT EXISTS stock_move_pool_point ON inventory.stock_move (tenant_id, pool_id, move_date, posting_seq);
CREATE INDEX IF NOT EXISTS stock_move_wh_point ON inventory.stock_move (tenant_id, warehouse_id, variant_id, move_date, posting_seq);
-- بررسی‌های افتتاحیه روی هر حرکت (یکتایی و «پیش از افتتاحیه نیست») نباید کل تاریخچهٔ کالا را بپیماید (RV-COM-19)
CREATE INDEX IF NOT EXISTS stock_move_opening_idx ON inventory.stock_move (tenant_id, company_id, warehouse_id, variant_id, move_date)
  WHERE move_kind = 'opening';
CREATE INDEX IF NOT EXISTS stock_move_source_idx ON inventory.stock_move (tenant_id, source_doc_id);
CREATE INDEX IF NOT EXISTS stock_move_cost_source_idx ON inventory.stock_move (tenant_id, cost_source_move_id) WHERE cost_source_move_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS stock_move_group_idx ON inventory.stock_move (tenant_id, cost_group_id) WHERE cost_group_id IS NOT NULL;

ALTER TABLE inventory.serial DROP CONSTRAINT IF EXISTS serial_last_move_fk;
ALTER TABLE inventory.serial ADD CONSTRAINT serial_last_move_fk
  FOREIGN KEY (tenant_id, last_move_id) REFERENCES inventory.stock_move(tenant_id, id);

-- حرکت سریال (bundle حرکت): فقط‌افزودنی
CREATE TABLE IF NOT EXISTS inventory.serial_move (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  company_id    uuid NOT NULL,
  move_id       uuid NOT NULL,
  serial_id     uuid NOT NULL,
  qty_sign      smallint NOT NULL CHECK (qty_sign IN (1,-1)),
  warehouse_id  uuid NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, move_id, serial_id),
  FOREIGN KEY (tenant_id, company_id, move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, serial_id) REFERENCES inventory.serial(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('inventory.serial_move');
CREATE INDEX IF NOT EXISTS serial_move_serial_idx ON inventory.serial_move (tenant_id, serial_id, created_at);

-- لایهٔ ارزش: فقط‌افزودنی؛ ارزش حرکت = Σ لایه‌ها. ثابت (is_derived=false) = ورودی بیرونی؛ مشتق = محاسبهٔ موتور.
CREATE TABLE IF NOT EXISTS inventory.valuation_layer (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  pool_id          uuid NOT NULL,
  move_id          uuid NOT NULL,
  layer_kind       text NOT NULL CHECK (layer_kind IN ('initial','settlement','adjustment')),
  is_derived       boolean NOT NULL,
  reason           text NOT NULL CHECK (reason IN ('move','negative_settlement','repost','landed_cost','price_difference',
                                                   'cost_resolution','redenomination','manual_revaluation')),
  value            core.amount NOT NULL,
  cost_status      text NOT NULL CHECK (cost_status IN ('known','estimated','unknown')),
  unit_cost        core.rate,
  gl_date          date NOT NULL,
  fifo_detail      jsonb CHECK (fifo_detail IS NULL OR jsonb_typeof(fifo_detail) = 'array'),
  repost_run_id    uuid,
  source_module    text CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type  text CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id    uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, pool_id) REFERENCES inventory.cost_pool(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, repost_run_id) REFERENCES inventory.repost_run(tenant_id, company_id, id),
  CONSTRAINT layer_initial_reason CHECK ((layer_kind = 'initial') = (reason = 'move')),
  CONSTRAINT layer_settlement_shape CHECK ((layer_kind = 'settlement') = (reason = 'negative_settlement')),
  CONSTRAINT layer_nonzero CHECK (layer_kind = 'initial' OR value <> 0),
  CONSTRAINT layer_derived_reasons CHECK (is_derived = (reason IN ('negative_settlement','repost')) OR reason = 'move'),
  CONSTRAINT layer_repost_run CHECK ((reason = 'repost') = (repost_run_id IS NOT NULL)),
  CONSTRAINT layer_fixed_source CHECK ((reason IN ('landed_cost','price_difference','cost_resolution','manual_revaluation'))
                                       = (source_doc_id IS NOT NULL AND source_doc_type IS NOT NULL AND source_module IS NOT NULL))
);
SELECT core.enable_tenant_rls('inventory.valuation_layer');
CREATE UNIQUE INDEX IF NOT EXISTS valuation_layer_one_initial ON inventory.valuation_layer (tenant_id, move_id) WHERE layer_kind = 'initial';
CREATE INDEX IF NOT EXISTS valuation_layer_move_idx ON inventory.valuation_layer (tenant_id, move_id);
CREATE INDEX IF NOT EXISTS valuation_layer_gl_idx ON inventory.valuation_layer (tenant_id, company_id, gl_date);
CREATE INDEX IF NOT EXISTS valuation_layer_run_idx ON inventory.valuation_layer (tenant_id, repost_run_id) WHERE repost_run_id IS NOT NULL;

-- وضعیت بهای جاری هر حرکت (مشتق؛ فقط موتور definer می‌نویسد؛ RV-COM-01). وضعیت مؤثر حرکت فقط از آخرین ارزیابی خود حرکت
-- (اولیه یا بازپخش) می‌آید، نه از «بدترین» لایه‌ها: لایهٔ اولیهٔ «نامعلوم» حرکتی که بعداً با بازارزیابی معلوم شده، دیگر
-- last_unit_cost استخر یا وضعیت حرکت‌های وابسته (برگشت، ورود انتقال، خروجی تولید) را تعیین نمی‌کند.
CREATE TABLE IF NOT EXISTS inventory.move_cost_state (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  company_id   uuid NOT NULL,
  move_id      uuid NOT NULL,
  pool_id      uuid NOT NULL,
  cost_status  text NOT NULL CHECK (cost_status IN ('known','estimated','unknown')),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, move_id),
  FOREIGN KEY (tenant_id, company_id, move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, pool_id) REFERENCES inventory.cost_pool(tenant_id, id)
);
SELECT core.enable_tenant_rls('inventory.move_cost_state');

-- صف FIFO (مشتق): باقی‌ماندهٔ هر لایهٔ ورودی
CREATE TABLE IF NOT EXISTS inventory.fifo_layer (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  pool_id          uuid NOT NULL,
  move_id          uuid NOT NULL,
  point_date       date NOT NULL,
  point_seq        bigint NOT NULL,
  qty_in           core.qty NOT NULL CHECK (qty_in > 0),
  qty_remaining    core.qty NOT NULL CHECK (qty_remaining >= 0),
  value_remaining  core.amount NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, pool_id, move_id),
  FOREIGN KEY (tenant_id, pool_id) REFERENCES inventory.cost_pool(tenant_id, id),
  FOREIGN KEY (tenant_id, move_id) REFERENCES inventory.stock_move(tenant_id, id),
  CHECK (qty_remaining <= qty_in),
  CHECK (qty_remaining > 0 OR value_remaining = 0)
);
SELECT core.enable_tenant_rls('inventory.fifo_layer');
CREATE INDEX IF NOT EXISTS fifo_layer_head ON inventory.fifo_layer (tenant_id, pool_id, point_date, point_seq) WHERE qty_remaining > 0;

-- نقطهٔ بازیابی استخر (مشتق؛ برای کوتاه کردن بازپخش)
CREATE TABLE IF NOT EXISTS inventory.pool_checkpoint (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  pool_id         uuid NOT NULL,
  point_date      date NOT NULL,
  point_seq       bigint NOT NULL,
  qty             core.qty NOT NULL,
  value           core.amount NOT NULL,
  deficit_qty     core.qty NOT NULL,
  deficit_value   core.amount NOT NULL,
  last_unit_cost  core.rate,
  fifo_state      jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(fifo_state) = 'array'),
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, pool_id, point_date, point_seq),
  FOREIGN KEY (tenant_id, pool_id) REFERENCES inventory.cost_pool(tenant_id, id)
);
SELECT core.enable_tenant_rls('inventory.pool_checkpoint');

-- موجودی جاری (مشتق) برای (انبار، SKU، بچ)
CREATE TABLE IF NOT EXISTS inventory.stock_balance (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  company_id      uuid NOT NULL,
  warehouse_id    uuid NOT NULL,
  item_id         uuid NOT NULL,
  variant_id      uuid NOT NULL,
  batch_id        uuid,
  qty             core.qty NOT NULL DEFAULT 0,
  last_move_date  date,
  updated_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, warehouse_id, variant_id, batch_id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id)
);
SELECT core.enable_tenant_rls('inventory.stock_balance');
ALTER TABLE inventory.stock_balance ADD COLUMN IF NOT EXISTS consignment_agreement_id uuid;  -- بُعد مالکیت در کلید موجودی (D4-3؛ §۲۲-ب)

-- استثنای انبار (موجودی منفی، تعارض سریال، فروش بچ منقضی، بهای نامعلوم، فروش آفلاین امانی پیش از شروع شرایط قرارداد) — درج فقط
-- موتور؛ رسیدگی با برنامه
CREATE TABLE IF NOT EXISTS inventory.stock_exception (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  kind             text NOT NULL CHECK (kind IN ('negative_stock','serial_conflict','expired_batch','unknown_cost','consignment_terms')),
  move_id          uuid NOT NULL,
  warehouse_id     uuid NOT NULL,
  variant_id       uuid NOT NULL,
  serial_id        uuid,
  qty_after        core.qty,
  detail           jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(detail) = 'object'),
  status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','resolved')),
  resolved_by      uuid,
  resolved_at      timestamptz,
  resolution_note  text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, serial_id) REFERENCES inventory.serial(tenant_id, id),
  FOREIGN KEY (tenant_id, resolved_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((status = 'resolved') = (resolved_at IS NOT NULL AND resolution_note IS NOT NULL))
);
SELECT core.enable_tenant_rls('inventory.stock_exception');
CREATE INDEX IF NOT EXISTS stock_exception_open ON inventory.stock_exception (tenant_id, company_id, kind) WHERE status <> 'resolved';
-- ارتقا (idempotent): نوع تازهٔ consignment_terms (RA-15)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_exception'::regclass AND conname = 'stock_exception_kind_check'
                    AND pg_get_constraintdef(oid) LIKE '%consignment_terms%') THEN
    ALTER TABLE inventory.stock_exception DROP CONSTRAINT IF EXISTS stock_exception_kind_check;
    ALTER TABLE inventory.stock_exception ADD CONSTRAINT stock_exception_kind_check
      CHECK (kind IN ('negative_stock','serial_conflict','expired_batch','unknown_cost','consignment_terms'));
  END IF;
END $$;

-- =====================================================================
-- ۵. inventory — انبارگردانی و بستن ادواری
-- =====================================================================
CREATE TABLE IF NOT EXISTS inventory.count_session (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  branch_id           uuid,
  warehouse_id        uuid NOT NULL,
  count_date          date NOT NULL,
  status              text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','counting','reviewing','posted','cancelled')),
  scope               text NOT NULL DEFAULT 'full' CHECK (scope IN ('full','category','selected')),
  category_id         uuid,
  blind               boolean NOT NULL DEFAULT true,
  rounds              smallint NOT NULL DEFAULT 1 CHECK (rounds IN (1,2)),
  number_issued_id    uuid,
  doc_no              text,
  adjustment_doc_id   uuid,
  started_at          timestamptz,
  reviewed_at         timestamptz,
  posted_at           timestamptz,
  posted_by           uuid,
  cancelled_at        timestamptz,
  cancel_reason       text,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, category_id) REFERENCES catalog.item_category(tenant_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, adjustment_doc_id) REFERENCES inventory.stock_doc(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((scope = 'category') = (category_id IS NOT NULL)),
  CHECK ((status = 'posted') = (posted_at IS NOT NULL AND number_issued_id IS NOT NULL)),
  CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CHECK (status IN ('draft','cancelled') OR started_at IS NOT NULL),
  CHECK (status NOT IN ('reviewing','posted') OR reviewed_at IS NOT NULL)
);
SELECT core.enable_tenant_rls('inventory.count_session');
-- یک انبارگردانی باز برای هر انبار
CREATE UNIQUE INDEX IF NOT EXISTS count_session_one_open ON inventory.count_session (tenant_id, warehouse_id)
  WHERE status IN ('counting','reviewing');

ALTER TABLE inventory.stock_doc DROP CONSTRAINT IF EXISTS stock_doc_count_session_fk;
ALTER TABLE inventory.stock_doc ADD CONSTRAINT stock_doc_count_session_fk
  FOREIGN KEY (tenant_id, company_id, count_session_id) REFERENCES inventory.count_session(tenant_id, company_id, id);

CREATE TABLE IF NOT EXISTS inventory.count_line (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  session_id          uuid NOT NULL,
  line_no             integer NOT NULL CHECK (line_no BETWEEN 1 AND 1000000),
  item_id             uuid NOT NULL,
  variant_id          uuid NOT NULL,
  batch_id            uuid,
  uom_id              uuid NOT NULL,
  system_qty_base     core.qty,                 -- تصویر موجودی سیستم در پایان روز شمارش (هنگام ورود به reviewing)
  counted_qty_base    core.qty CHECK (counted_qty_base >= 0),   -- مقدار پذیرفته‌شدهٔ نهایی
  unit_cost_snapshot  core.rate,
  note                text CHECK (note = core.fa_normalize_text(note)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, session_id, line_no),
  UNIQUE NULLS NOT DISTINCT (tenant_id, session_id, variant_id, batch_id),
  FOREIGN KEY (tenant_id, session_id) REFERENCES inventory.count_session(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id)
);
SELECT core.enable_tenant_rls('inventory.count_line');

-- شمارش‌های تکی (دو دور، شمارندهٔ متفاوت)؛ فقط‌افزودنی
CREATE TABLE IF NOT EXISTS inventory.count_entry (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  line_id       uuid NOT NULL,
  round_no      smallint NOT NULL CHECK (round_no IN (1,2)),
  qty           core.qty NOT NULL CHECK (qty >= 0),
  qty_base      core.qty NOT NULL CHECK (qty_base >= 0),
  counted_by    uuid NOT NULL,
  device_id     uuid,
  counted_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, line_id) REFERENCES inventory.count_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, counted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id)
);
SELECT core.enable_tenant_rls('inventory.count_entry');

-- بستن ادواری: بهای تمام‌شده = موجودی ابتدا + خرید − برگشت از خرید − موجودی پایان
CREATE TABLE IF NOT EXISTS inventory.periodic_close (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL DEFAULT uuidv7(),
  company_id              uuid NOT NULL,
  fiscal_year_id          uuid NOT NULL,
  period_from             date NOT NULL,
  period_to               date NOT NULL,
  basis                   text NOT NULL CHECK (basis IN ('valuation','count','manual','opening')),   -- opening: ثبت ماندهٔ آغاز حالت ادواری (RV-COM-17)
  status                  text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','reversed')),
  opening_value           core.amount NOT NULL DEFAULT 0 CHECK (opening_value >= 0),
  purchases_value         core.amount NOT NULL DEFAULT 0 CHECK (purchases_value >= 0),
  purchase_returns_value  core.amount NOT NULL DEFAULT 0 CHECK (purchase_returns_value >= 0),
  purchase_discounts_value core.amount NOT NULL DEFAULT 0 CHECK (purchase_discounts_value >= 0),   -- RV-COM-09
  closing_value           core.amount NOT NULL DEFAULT 0 CHECK (closing_value >= 0),
  cogs_value              core.amount NOT NULL,
  count_session_id        uuid,
  gl_journal_id           uuid,
  reversal_journal_id     uuid,
  posted_by               uuid,
  posted_at               timestamptz,
  created_by              uuid,
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now(),
  row_version             integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, fiscal_year_id) REFERENCES ledger.fiscal_year(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, count_session_id) REFERENCES inventory.count_session(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, reversal_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT periodic_close_cogs CHECK (cogs_value = opening_value + purchases_value - purchase_returns_value - purchase_discounts_value
                                                      - closing_value),
  CONSTRAINT periodic_close_range CHECK (period_to >= period_from),
  -- بستن عادی سند GL دارد؛ ثبت آغاز (opening) فقط ماندهٔ افتتاحیهٔ GL را به زیردفتر می‌دهد و سند ندارد
  CONSTRAINT periodic_close_posted CHECK ((status <> 'draft') = (posted_at IS NOT NULL)
                                          AND (basis = 'opening' OR (status <> 'draft') = (gl_journal_id IS NOT NULL))
                                          AND (basis <> 'opening' OR (gl_journal_id IS NULL AND reversal_journal_id IS NULL))),
  CONSTRAINT periodic_close_reversed CHECK (basis = 'opening' OR (status = 'reversed') = (reversal_journal_id IS NOT NULL)),
  CONSTRAINT periodic_close_count_basis CHECK ((basis = 'count') = (count_session_id IS NOT NULL)),
  CONSTRAINT periodic_close_opening_shape CHECK (basis <> 'opening' OR (period_from = period_to AND purchases_value = 0
                                                 AND purchase_returns_value = 0 AND purchase_discounts_value = 0 AND closing_value = opening_value)),
  -- دو بستن ثبت‌شدهٔ هم‌پوشان یعنی دو بار COGS همان ماه‌ها (RV-COM-08)
  CONSTRAINT periodic_close_no_overlap EXCLUDE USING gist (tenant_id WITH =, company_id WITH =,
    daterange(period_from, period_to, '[]') WITH &&) WHERE (status = 'posted' AND basis <> 'opening')
);
SELECT core.enable_tenant_rls('inventory.periodic_close');
CREATE UNIQUE INDEX IF NOT EXISTS periodic_close_one_posted ON inventory.periodic_close (tenant_id, company_id, period_to) WHERE status = 'posted';

CREATE TABLE IF NOT EXISTS inventory.periodic_close_line (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  close_id            uuid NOT NULL,
  company_id          uuid NOT NULL,
  asset_account_id    uuid NOT NULL,
  posting_group_code  text,
  opening_value       core.amount NOT NULL CHECK (opening_value >= 0),
  closing_value       core.amount NOT NULL CHECK (closing_value >= 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, close_id, asset_account_id, posting_group_code),
  FOREIGN KEY (tenant_id, close_id) REFERENCES inventory.periodic_close(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, company_id, asset_account_id) REFERENCES ledger.account(tenant_id, company_id, id)
);
SELECT core.enable_tenant_rls('inventory.periodic_close_line');

-- =====================================================================
-- ۶. inventory — توابع کمکی
-- =====================================================================
CREATE OR REPLACE FUNCTION inventory.require_tenant() RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE v uuid := core.current_tenant_id();
BEGIN
  IF v IS NULL THEN
    RAISE EXCEPTION 'HK_TENANT_CONTEXT_MISSING: app.tenant_id is not set' USING ERRCODE = 'P0001';
  END IF;
  RETURN v;
END $$;

-- رقم اعشار ارز پایهٔ شرکت (IRR = 0)
CREATE OR REPLACE FUNCTION inventory.company_minor(p_company_id uuid) RETURNS smallint
LANGUAGE sql STABLE AS $$
  SELECT c.minor_unit FROM core.company co JOIN ref.currency c ON c.code = co.base_currency WHERE co.id = p_company_id
$$;

-- علامت طبیعی هر نوع حرکت: +۱ ورود، −۱ خروج
CREATE OR REPLACE FUNCTION inventory.kind_sign(p_kind text) RETURNS smallint
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN p_kind IN ('receipt','sale_return','transfer_in','adjust_in','production_in','opening','consign_receipt') THEN 1::smallint
              WHEN p_kind IN ('purchase_return','sale_issue','transfer_out','adjust_out','production_out','backflush','consumption','waste',
                              'consign_return') THEN -1::smallint
         END
$$;

-- قاعدهٔ ارزیابی مجاز برای هر نوع حرکت (reverse برای همه)
CREATE OR REPLACE FUNCTION inventory.rule_allowed(p_kind text, p_rule text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_rule = 'reverse' OR CASE p_kind
    WHEN 'receipt'         THEN p_rule = 'input'
    WHEN 'opening'         THEN p_rule = 'input'
    WHEN 'adjust_in'       THEN p_rule IN ('input','pool_in')
    WHEN 'production_in'   THEN p_rule IN ('components','input')
    WHEN 'sale_return'     THEN p_rule IN ('source','input')     -- input: برگشتِ فروشِ بی‌حرکت (تاریخچهٔ مهاجرت) با بهای صریح
    WHEN 'transfer_in'     THEN p_rule = 'source'
    WHEN 'purchase_return' THEN p_rule IN ('source','pool_out')
    ELSE p_rule = 'pool_out' END
$$;

-- کلید طرف مقابل پیش‌فرض حرکت دائمی (اگر سرویس کلید دقیق‌تری نداده باشد؛ RV-COM-17): لایه‌های مشتق بعدی
-- (تسویهٔ کسری، بازارزیابی) در برابر همین کلید ثبت می‌شوند.
CREATE OR REPLACE FUNCTION inventory.default_contra_key(p_kind text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_kind
    WHEN 'receipt'         THEN 'purchase.grni'
    WHEN 'purchase_return' THEN 'purchase.grni'
    WHEN 'sale_issue'      THEN 'inventory.cogs'
    WHEN 'sale_return'     THEN 'inventory.cogs'
    WHEN 'backflush'       THEN 'inventory.cogs'
    WHEN 'waste'           THEN 'inventory.waste'
    WHEN 'consumption'     THEN 'inventory.internal_consumption'
    WHEN 'adjust_in'       THEN 'inventory.adjustment'
    WHEN 'adjust_out'      THEN 'inventory.adjustment'
    WHEN 'transfer_out'    THEN 'inventory.goods_in_transit'
    WHEN 'transfer_in'     THEN 'inventory.goods_in_transit'
    WHEN 'production_out'  THEN 'inventory.asset'
    WHEN 'production_in'   THEN 'inventory.asset'
    WHEN 'opening'         THEN 'ledger.opening_balance_clearing'
  END
$$;

-- سیاست مؤثر شرکت در یک تاریخ
CREATE OR REPLACE FUNCTION inventory.policy_on(p_company_id uuid, p_date date) RETURNS inventory.company_policy
LANGUAGE plpgsql STABLE AS $$
DECLARE r inventory.company_policy;
BEGIN
  SELECT * INTO r FROM inventory.company_policy p
   WHERE p.company_id = p_company_id AND p.effective_from <= p_date
   ORDER BY p.effective_from DESC LIMIT 1;
  IF NOT FOUND THEN
    PERFORM core.raise_hk('HK_INV_POLICY_MISSING', format('no inventory policy for company %s on %s', p_company_id, p_date));
  END IF;
  RETURN r;
END $$;

-- ستون‌های تغییرکرده بین دو نسخهٔ ردیف (برای نگهبان‌های تغییرناپذیری)
-- ستون تولیدی STORED (approval_subject_type، name_search) در NEW تریگر BEFORE هنوز NULL است و تغییر کاربر نیست؛ شمرده نمی‌شود
CREATE OR REPLACE FUNCTION inventory.changed_columns(p_old jsonb, p_new jsonb) RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(array_agg(k ORDER BY k), '{}') FROM jsonb_object_keys(p_new) k
   WHERE p_new -> k IS DISTINCT FROM p_old -> k AND k NOT IN ('approval_subject_type','name_search')
$$;

-- بدترین وضعیت بها
CREATE OR REPLACE FUNCTION inventory.worse_status(a text, b text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN 'unknown' IN (a, b) THEN 'unknown' WHEN 'estimated' IN (a, b) THEN 'estimated' ELSE 'known' END
$$;

-- ارزش کل یک حرکت (Σ لایه‌ها) و بدترین وضعیت
CREATE OR REPLACE FUNCTION inventory.move_value(p_move_id uuid) RETURNS numeric
LANGUAGE sql STABLE AS $$
  SELECT coalesce(sum(l.value), 0) FROM inventory.valuation_layer l WHERE l.move_id = p_move_id
$$;

-- پیوند سند با شمارهٔ صادرشده (core.number_issued؛ قرارداد خواندن CR-C07): همین سند و همین نوع
CREATE OR REPLACE FUNCTION inventory.assert_number_link(p_number_issued_id uuid, p_doc_type text, p_doc_id uuid) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_number_issued_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM core.number_issued n
        WHERE n.id = p_number_issued_id AND n.status = 'used' AND n.doc_type = p_doc_type AND n.doc_id = p_doc_id) THEN
    PERFORM core.raise_hk('HK_COMMERCE_NUMBER_LINK', format('number %s was not issued to %s %s', p_number_issued_id, p_doc_type, p_doc_id));
  END IF;
END $$;

-- شخص نهایی (جانشین) یک شخص پس از ادغام (parties.v_party_canonical؛ RA-04، RB-02): هر مقایسهٔ «همان شخص» قرارداد امانی با این
-- تابع است، چون قرارداد ثبت‌شده به شخص بازنده اشاره می‌ماند و سند تازه فقط با جانشین او ثبت می‌شود (HK_PARTY_MERGED)
CREATE OR REPLACE FUNCTION inventory.canonical_party(p_tenant_id uuid, p_party_id uuid) RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT c.canonical_party_id FROM parties.v_party_canonical c WHERE c.tenant_id = p_tenant_id AND c.party_id = p_party_id),
                  p_party_id)
$$;

-- پیوند سند با GL: سند حسابداری باید مبدأش همین سند باشد (ویوی منتشرشدهٔ ledger.v_journal_line). p_must_be_reversed: سند
-- باید برگشت خورده باشد (ابطال).
CREATE OR REPLACE FUNCTION inventory.assert_gl_link(p_journal_id uuid, p_module text, p_doc_id uuid, p_must_be_reversed boolean DEFAULT false)
RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_journal_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM ledger.v_journal_line v
        WHERE v.journal_id = p_journal_id AND v.source_module = p_module AND v.source_doc_id = p_doc_id) THEN
    PERFORM core.raise_hk('HK_COMMERCE_GL_LINK', format('journal %s does not originate from %s document %s', p_journal_id, p_module, p_doc_id));
  END IF;
  IF p_must_be_reversed AND p_journal_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM ledger.v_journal_line v WHERE v.journal_id = p_journal_id AND v.is_reversed) THEN
    PERFORM core.raise_hk('HK_COMMERCE_GL_NOT_REVERSED', format('journal %s of cancelled document %s is not reversed', p_journal_id, p_doc_id));
  END IF;
END $$;

-- ارزش موجودی حرکت‌های زندهٔ سندها به تفکیک حساب GL موجودی (لایه‌های move و تسویهٔ کسری؛ لایه‌های بعدی سند خودشان را دارند).
-- p_reversals: فقط حرکت‌های برگشت (ابطال) به‌جای حرکت‌های اصلی.
CREATE OR REPLACE FUNCTION inventory.doc_stock_values(p_doc_ids uuid[], p_reversals boolean DEFAULT false)
RETURNS TABLE (account_id uuid, value numeric)
LANGUAGE sql STABLE AS $$
  SELECT m.asset_account_id, sum(l.value)
    FROM inventory.stock_move m
    JOIN inventory.valuation_layer l ON l.tenant_id = m.tenant_id AND l.move_id = m.id AND l.reason IN ('move','negative_settlement')
   WHERE m.source_doc_id = ANY (p_doc_ids) AND m.asset_account_id IS NOT NULL
     AND (m.reversal_of_move_id IS NOT NULL) = p_reversals
   GROUP BY m.asset_account_id
$$;

-- سند(های) GL موجودی (source_module='inventory') = ارزش حرکت‌ها برای هر حساب موجودی (RV-IT2-01، RV-IT2-09). اگر ارزشی هست
-- سند لازم است. چند سند (ارسال و دریافت انتقال دومرحله‌ای) با هم سنجیده می‌شوند.
CREATE OR REPLACE FUNCTION inventory.assert_stock_journals(p_journal_ids uuid[], p_doc_ids uuid[], p_reversals boolean DEFAULT false)
RETURNS void
LANGUAGE plpgsql STABLE AS $$
DECLARE v_bad text; v_j uuid[] := array_remove(p_journal_ids, NULL);
BEGIN
  IF cardinality(v_j) = 0 THEN
    IF EXISTS (SELECT 1 FROM inventory.doc_stock_values(p_doc_ids, p_reversals) x WHERE x.value <> 0) THEN
      PERFORM core.raise_hk('HK_COMMERCE_STOCK_GL_MISSING', 'stock moves with a value need an inventory journal (source_module=inventory)');
    END IF;
    RETURN;
  END IF;
  SELECT string_agg(coalesce(x.account_id, g.account_id)::text || ':' || coalesce(x.value, 0) || '<>' || coalesce(g.net, 0), ', ') INTO v_bad
    FROM inventory.doc_stock_values(p_doc_ids, p_reversals) x
    FULL JOIN (SELECT v.account_id, sum(v.debit_base - v.credit_base) AS net FROM ledger.v_journal_line v
                WHERE v.journal_id = ANY (v_j)
                  AND v.account_id IN (SELECT y.account_id FROM inventory.doc_stock_values(p_doc_ids, p_reversals) y)
                GROUP BY v.account_id) g ON g.account_id = x.account_id
   WHERE coalesce(x.value, 0) <> coalesce(g.net, 0);
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_COMMERCE_GL_AMOUNT', 'inventory journal does not equal the stock move values per account: ' || v_bad);
  END IF;
END $$;
CREATE OR REPLACE FUNCTION inventory.assert_stock_journal(p_journal_id uuid, p_doc_ids uuid[], p_reversals boolean DEFAULT false)
RETURNS void
LANGUAGE sql STABLE AS $$ SELECT inventory.assert_stock_journals(ARRAY[p_journal_id], p_doc_ids, p_reversals) $$;

-- =====================================================================
-- ۷. inventory — موتور ارزیابی (SECURITY DEFINER؛ مالک hk_inventory_definer؛ فهرست مجاز D-32)
-- =====================================================================

-- استخر بهای حرکت را می‌یابد/می‌سازد و قفل می‌کند (FOR UPDATE تا پایان تراکنش).
CREATE OR REPLACE FUNCTION inventory.pool_acquire(p_company_id uuid, p_item_id uuid, p_variant_id uuid, p_warehouse_id uuid, p_date date)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_t uuid := inventory.require_tenant(); pol inventory.company_policy; v_wh uuid; v_id uuid;
BEGIN
  pol := inventory.policy_on(p_company_id, p_date);
  v_wh := CASE WHEN pol.cost_pool_scope = 'warehouse' THEN p_warehouse_id END;
  INSERT INTO inventory.cost_pool (tenant_id, company_id, item_id, variant_id, warehouse_id, method, minor_unit)
  VALUES (v_t, p_company_id, p_item_id, p_variant_id, v_wh, pol.valuation_method, inventory.company_minor(p_company_id))
  ON CONFLICT (tenant_id, company_id, variant_id, warehouse_id) DO NOTHING;
  SELECT c.id INTO v_id FROM inventory.cost_pool c
   WHERE c.tenant_id = v_t AND c.company_id = p_company_id AND c.variant_id = p_variant_id
     AND c.warehouse_id IS NOT DISTINCT FROM v_wh
   FOR UPDATE;
  RETURN v_id;
END $$;

-- مصرف از صف FIFO (اول لایهٔ ترجیحی، سپس سر صف؛ کسری با بهای برآوردی). استخر قفل است؛
-- خروجی: ارزش کل، وضعیت، جزئیات، و مقدار/ارزش کسری تازه (که فراخوان روی استخر اعمال می‌کند).
CREATE OR REPLACE FUNCTION inventory.fifo_take(p_tenant uuid, p_pool_id uuid, p_qty numeric, p_prefer_move uuid,
                                               p_minor smallint, p_last_unit_cost numeric)
RETURNS TABLE (total numeric, status text, detail jsonb, deficit_qty numeric, deficit_value numeric)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE need numeric := p_qty; f record; take numeric; portion numeric; est numeric;
BEGIN
  total := 0; status := 'known'; detail := '[]'::jsonb; deficit_qty := 0; deficit_value := 0;
  FOR f IN SELECT * FROM inventory.fifo_layer l
            WHERE l.tenant_id = p_tenant AND l.pool_id = p_pool_id AND l.qty_remaining > 0
            ORDER BY (l.move_id = p_prefer_move) DESC NULLS LAST, l.point_date, l.point_seq, l.id
            FOR UPDATE LOOP
    EXIT WHEN need <= 0;
    take := least(need, f.qty_remaining);
    portion := CASE WHEN take = f.qty_remaining THEN f.value_remaining
                    ELSE round(f.value_remaining * take / f.qty_remaining, p_minor) END;
    UPDATE inventory.fifo_layer SET qty_remaining = qty_remaining - take, value_remaining = value_remaining - portion
     WHERE id = f.id;
    total := total + portion; need := need - take;
    detail := detail || jsonb_build_object('move_id', f.move_id, 'qty', take, 'value', portion);
  END LOOP;
  IF need > 0 THEN
    est := round(coalesce(p_last_unit_cost, 0) * need, p_minor);
    deficit_qty := need; deficit_value := est;
    total := total + est;
    status := CASE WHEN p_last_unit_cost IS NULL THEN 'unknown' ELSE 'estimated' END;
    detail := detail || jsonb_build_object('deficit_qty', need, 'value', est);
  END IF;
  RETURN NEXT;
END $$;

-- یک گام ارزیابی برای یک حرکت روی استخر قفل‌شده.
--   p_mode = 'initial': لایهٔ اولیه (و تسویهٔ کسری) را درج می‌کند.
--   p_mode = 'replay' : ارزش مشتق مورد انتظار را با Σ لایه‌های مشتق مقایسه و فقط تفاوت را با لایهٔ repost درج می‌کند.
-- خروجی: تعداد لایه‌های درج‌شده.
CREATE OR REPLACE FUNCTION inventory.valuate(p_move inventory.stock_move, p_mode text, p_run uuid, p_gl_floor date)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  p inventory.cost_pool; q numeric := p_move.qty_base; m smallint;
  fixed_total numeric := 0; in_val numeric; dv numeric := 0; sv numeric := 0; st text := 'known';
  detail jsonb; src inventory.stock_move; src_total numeric; src_st text; avg numeric;
  cover numeric; est numeric; actual numeric; remaining numeric; rem_val numeric; outq numeric; val numeric;
  cur_derived numeric; delta numeric; n integer := 0; ft record; prefer uuid; prev_st text; v_state_changed boolean := false;
BEGIN
  SELECT * INTO p FROM inventory.cost_pool c WHERE c.id = p_move.pool_id;
  m := p.minor_unit;
  IF p_move.valuation_rule = 'input' THEN
    IF p_mode = 'initial' THEN
      fixed_total := CASE WHEN p_move.input_cost_status = 'unknown' THEN 0
                          ELSE coalesce(p_move.input_value, round(abs(q) * p_move.input_unit_cost, m)) END;
    ELSE
      SELECT coalesce(sum(l.value), 0) INTO fixed_total FROM inventory.valuation_layer l
       WHERE l.tenant_id = p_move.tenant_id AND l.move_id = p_move.id AND NOT l.is_derived;
    END IF;
    st := CASE WHEN p_move.input_cost_status = 'unknown' AND fixed_total = 0 THEN 'unknown' ELSE 'known' END;
  END IF;

  IF q > 0 THEN
    -- ---------- ورود ----------
    IF p_move.valuation_rule = 'input' THEN
      in_val := fixed_total;
    ELSIF p_move.valuation_rule IN ('source','reverse') THEN
      SELECT * INTO src FROM inventory.stock_move s
       WHERE s.tenant_id = p_move.tenant_id AND s.id = coalesce(p_move.reversal_of_move_id, p_move.cost_source_move_id);
      SELECT coalesce(sum(l.value), 0) INTO src_total
        FROM inventory.valuation_layer l WHERE l.tenant_id = p_move.tenant_id AND l.move_id = src.id;
      -- وضعیت مؤثر مبدأ = آخرین ارزیابی خود آن (نه بدترین لایهٔ تاریخی؛ RV-COM-01)
      SELECT c.cost_status INTO src_st FROM inventory.move_cost_state c WHERE c.tenant_id = p_move.tenant_id AND c.move_id = src.id;
      in_val := CASE WHEN p_move.valuation_rule = 'reverse' OR q = abs(src.qty_base) THEN -src_total
                     ELSE round(-src_total * q / abs(src.qty_base), m) END;
      st := coalesce(src_st, 'known'); dv := in_val;
    ELSIF p_move.valuation_rule = 'components' THEN
      SELECT coalesce(-sum(l.value), 0) INTO in_val
        FROM inventory.stock_move s JOIN inventory.valuation_layer l ON l.tenant_id = s.tenant_id AND l.move_id = s.id
       WHERE s.tenant_id = p_move.tenant_id AND s.cost_group_id = p_move.cost_group_id
         AND s.source_doc_id = p_move.source_doc_id AND s.qty_base < 0;
      SELECT CASE WHEN bool_or(c.cost_status = 'unknown') THEN 'unknown' WHEN bool_or(c.cost_status = 'estimated') THEN 'estimated' ELSE 'known' END
        INTO src_st
        FROM inventory.stock_move s JOIN inventory.move_cost_state c ON c.tenant_id = s.tenant_id AND c.move_id = s.id
       WHERE s.tenant_id = p_move.tenant_id AND s.cost_group_id = p_move.cost_group_id
         AND s.source_doc_id = p_move.source_doc_id AND s.qty_base < 0;
      st := coalesce(src_st, 'known'); dv := in_val;
    ELSE -- pool_in: به بهای جاری استخر
      avg := CASE WHEN p.qty > 0 THEN p.value / p.qty ELSE p.last_unit_cost END;
      in_val := round(coalesce(avg, 0) * q, m);
      st := CASE WHEN p.qty > 0 THEN 'known' WHEN p.last_unit_cost IS NOT NULL THEN 'estimated' ELSE 'unknown' END;
      dv := in_val;
    END IF;
    -- تسویهٔ کسری (ورود پس از موجودی منفی)
    IF p.method = 'moving_average' THEN
      IF p.qty < 0 THEN
        cover := least(q, -p.qty);
        est := CASE WHEN cover = -p.qty THEN -p.value ELSE round(p.value * cover / p.qty, m) END;
        actual := CASE WHEN cover = q THEN in_val ELSE round(in_val * cover / q, m) END;
        sv := est - actual;
      END IF;
    ELSE
      remaining := q; rem_val := in_val;
      IF p.deficit_qty > 0 THEN
        cover := least(q, p.deficit_qty);
        est := CASE WHEN cover = p.deficit_qty THEN p.deficit_value ELSE round(p.deficit_value * cover / p.deficit_qty, m) END;
        actual := CASE WHEN cover = q THEN in_val ELSE round(in_val * cover / q, m) END;
        sv := est - actual;
        p.deficit_qty := p.deficit_qty - cover; p.deficit_value := p.deficit_value - est;
        remaining := q - cover; rem_val := in_val - actual;
      END IF;
      IF remaining > 0 THEN
        INSERT INTO inventory.fifo_layer (tenant_id, pool_id, move_id, point_date, point_seq, qty_in, qty_remaining, value_remaining)
        VALUES (p.tenant_id, p.id, p_move.id, p_move.move_date, p_move.posting_seq, q, remaining, rem_val);
      END IF;
    END IF;
    p.qty := p.qty + q;
    p.value := p.value + in_val + sv;
    IF in_val > 0 AND st = 'known' THEN p.last_unit_cost := round(in_val / q, 12); END IF;
  ELSE
    -- ---------- خروج ----------
    outq := -q;
    IF p_move.valuation_rule IN ('source','reverse') THEN
      SELECT * INTO src FROM inventory.stock_move s
       WHERE s.tenant_id = p_move.tenant_id AND s.id = coalesce(p_move.reversal_of_move_id, p_move.cost_source_move_id);
      prefer := src.id;
    END IF;
    IF p.method = 'fifo' THEN
      SELECT x.total, x.status, x.detail, x.deficit_qty, x.deficit_value INTO val, st, detail, cover, est
        FROM inventory.fifo_take(p.tenant_id, p.id, outq, prefer, m, p.last_unit_cost) x;
      p.deficit_qty := p.deficit_qty + cover; p.deficit_value := p.deficit_value + est;
    ELSIF p_move.valuation_rule IN ('source','reverse') THEN
      src_total := inventory.move_value(src.id);
      val := CASE WHEN p_move.valuation_rule = 'reverse' OR outq = abs(src.qty_base) THEN src_total
                  ELSE round(src_total * outq / abs(src.qty_base), m) END;
      SELECT c.cost_status INTO st FROM inventory.move_cost_state c WHERE c.tenant_id = p_move.tenant_id AND c.move_id = src.id;
      st := coalesce(st, 'known');
    ELSIF p.qty > 0 THEN
      val := CASE WHEN outq = p.qty THEN p.value ELSE round(p.value * outq / p.qty, m) END;
      st := CASE WHEN outq > p.qty THEN 'estimated' ELSE 'known' END;
    ELSE
      val := round(coalesce(p.last_unit_cost, 0) * outq, m);
      st := CASE WHEN p.last_unit_cost IS NULL THEN 'unknown' ELSE 'estimated' END;
    END IF;
    dv := -val;
    p.qty := p.qty - outq;
    p.value := p.value - val;
  END IF;

  IF p_mode = 'initial' THEN
    INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value,
                                           cost_status, unit_cost, gl_date, fifo_detail)
    VALUES (p_move.tenant_id, p_move.company_id, p.id, p_move.id, 'initial', p_move.valuation_rule <> 'input', 'move',
            CASE WHEN p_move.valuation_rule = 'input' THEN fixed_total ELSE dv END, st,
            round(abs(CASE WHEN p_move.valuation_rule = 'input' THEN fixed_total ELSE dv END) / abs(q), 12),
            p_move.move_date, CASE WHEN detail IS NOT NULL AND detail <> '[]'::jsonb THEN detail END);
    n := 1;
    IF sv <> 0 THEN
      INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value,
                                             cost_status, gl_date)
      VALUES (p_move.tenant_id, p_move.company_id, p.id, p_move.id, 'settlement', true, 'negative_settlement', sv, st, p_move.move_date);
      n := 2;
    END IF;
  ELSE
    SELECT coalesce(sum(l.value), 0) INTO cur_derived FROM inventory.valuation_layer l
     WHERE l.tenant_id = p_move.tenant_id AND l.move_id = p_move.id AND l.is_derived;
    delta := (dv + sv) - cur_derived;
    SELECT c.cost_status INTO prev_st FROM inventory.move_cost_state c WHERE c.tenant_id = p_move.tenant_id AND c.move_id = p_move.id;
    v_state_changed := prev_st IS DISTINCT FROM st;
    IF delta <> 0 THEN
      INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value,
                                             cost_status, gl_date, fifo_detail, repost_run_id)
      VALUES (p_move.tenant_id, p_move.company_id, p.id, p_move.id, 'adjustment', true, 'repost', delta, st,
              greatest(p_move.move_date, coalesce(p_gl_floor, p_move.move_date)),
              CASE WHEN detail IS NOT NULL AND detail <> '[]'::jsonb THEN detail END, p_run);
      n := 1;
    END IF;
    -- تغییر وضعیت بدون تغییر مبلغ هم اصلاح است (verify_pool_replay آن را می‌بیند) و وابسته‌ها را کثیف می‌کند (RV-COM-01)
    IF v_state_changed THEN n := n + 1; END IF;
    IF delta <> 0 OR v_state_changed THEN
      -- وابسته‌ها در استخرهای دیگر (بازگشت فروش، ورود انتقال، خروجی تولید، برگشت حرکت) کثیف می‌شوند
      UPDATE inventory.cost_pool c
         SET dirty_from_date = d.move_date, dirty_from_seq = d.posting_seq, dirty_since = coalesce(c.dirty_since, now())
        FROM (SELECT DISTINCT ON (s.pool_id) s.pool_id, s.move_date, s.posting_seq
                FROM inventory.stock_move s
               WHERE s.tenant_id = p_move.tenant_id AND s.pool_id <> p.id
                 AND (s.cost_source_move_id = p_move.id OR s.reversal_of_move_id = p_move.id
                      OR (p_move.cost_group_id IS NOT NULL AND s.cost_group_id = p_move.cost_group_id
                          AND s.valuation_rule = 'components'))
               ORDER BY s.pool_id, s.move_date, s.posting_seq) d
       WHERE c.tenant_id = p_move.tenant_id AND c.id = d.pool_id
         AND (c.dirty_from_date IS NULL OR (d.move_date, d.posting_seq) < (c.dirty_from_date, c.dirty_from_seq));
    END IF;
  END IF;

  -- وضعیت جاری حرکت (اولیه: درج؛ بازپخش: بازنویسی اگر عوض شده)
  INSERT INTO inventory.move_cost_state AS x (tenant_id, company_id, move_id, pool_id, cost_status)
  VALUES (p_move.tenant_id, p_move.company_id, p_move.id, p.id, st)
  ON CONFLICT (tenant_id, move_id) DO UPDATE SET cost_status = EXCLUDED.cost_status, pool_id = EXCLUDED.pool_id, updated_at = now()
   WHERE x.cost_status IS DISTINCT FROM EXCLUDED.cost_status OR x.pool_id IS DISTINCT FROM EXCLUDED.pool_id;
  UPDATE inventory.cost_pool c
     SET qty = p.qty, value = p.value, deficit_qty = p.deficit_qty, deficit_value = p.deficit_value,
         last_unit_cost = p.last_unit_cost, updated_at = now()
   WHERE c.id = p.id;
  RETURN n;
END $$;

-- ---------- تریگر BEFORE INSERT روی stock_move (invoker): اعتبارسنجی، استخر، ترتیب ----------
CREATE OR REPLACE FUNCTION inventory.stock_move_before() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_t uuid := inventory.require_tenant(); sku record; wh inventory.warehouse; src inventory.stock_move; pol inventory.company_policy;
  v_expect smallint; v_base_qty numeric; v_open date; v_bstatus text; v_bno text; v_bexp date; v_used numeric; dev record;
  ag record;   -- قرارداد امانی (جدولش در بخش ۲۲-ب ساخته می‌شود)؛ فقط برای حرکت امانی پر می‌شود
BEGIN
  SELECT s.item_type, s.track_batch, s.base_uom_id, s.item_id INTO sku FROM catalog.v_sku s WHERE s.variant_id = NEW.variant_id;
  IF NOT FOUND OR sku.item_id <> NEW.item_id THEN
    PERFORM core.raise_hk('HK_INV_SKU_NOT_FOUND', 'variant does not belong to item');
  END IF;
  IF sku.item_type <> 'stock' THEN
    PERFORM core.raise_hk('HK_INV_NOT_STOCK_ITEM', 'only stock items have stock moves');
  END IF;
  IF sku.track_batch AND NEW.batch_id IS NULL THEN
    PERFORM core.raise_hk('HK_INV_BATCH_REQUIRED', 'batch-tracked item needs batch_id');
  ELSIF NOT sku.track_batch AND NEW.batch_id IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_BATCH_NOT_TRACKED', 'item is not batch-tracked');
  END IF;
  -- حرکت امانی قاعدهٔ ارزیابی ندارد (none، یا reverse برای برگشت)؛ CHECK stock_move_consignment_rule (D4-3)
  IF NEW.consignment_agreement_id IS NULL AND NOT inventory.rule_allowed(NEW.move_kind, NEW.valuation_rule) THEN
    PERFORM core.raise_hk('HK_INV_MOVE_RULE', format('valuation rule %s not allowed for %s', NEW.valuation_rule, NEW.move_kind));
  END IF;
  v_expect := inventory.kind_sign(NEW.move_kind) * CASE WHEN NEW.reversal_of_move_id IS NULL THEN 1 ELSE -1 END;
  IF sign(NEW.qty_base) <> v_expect THEN
    PERFORM core.raise_hk('HK_INV_MOVE_SIGN', format('%s quantity must be %s', NEW.move_kind, CASE WHEN v_expect > 0 THEN 'positive' ELSE 'negative' END));
  END IF;
  v_base_qty := catalog.convert_qty(NEW.item_id, NEW.qty_uom, NEW.uom_id, sku.base_uom_id);
  IF v_base_qty IS NULL OR v_base_qty <> abs(NEW.qty_base) THEN
    PERFORM core.raise_hk('HK_INV_MOVE_UOM', format('qty_base %s does not match %s in uom', NEW.qty_base, NEW.qty_uom));
  END IF;
  SELECT * INTO wh FROM inventory.warehouse w WHERE w.tenant_id = v_t AND w.id = NEW.warehouse_id;
  IF wh.kind = 'transit' AND NEW.move_kind NOT IN ('transfer_out','transfer_in') THEN
    PERFORM core.raise_hk('HK_INV_TRANSIT_KIND', 'transit warehouse accepts only transfer moves');
  END IF;
  IF NOT wh.is_active AND NEW.reversal_of_move_id IS NULL THEN
    PERFORM core.raise_hk('HK_INV_WAREHOUSE_INACTIVE', 'warehouse is inactive');
  END IF;
  NEW.branch_id := wh.branch_id;
  -- امانی (D4-3؛ §۵-۱۸، INV-CSG-01..04): انبار امانت‌گیر فقط کالای خودمان را که نزد او گذاشته‌ایم نگه می‌دارد (انتقال، فروش و برگشت
  -- گزارش‌شده، شمارش؛ هرگز صندوق یا کالای امانی دیگران). کالای امانی نزد ما فقط در انبار عادی، فقط با قرارداد ورودی همان شرکت،
  -- فقط انواع مجاز، فقط variant واجد شرایط با سطر مؤثر قرارداد؛ رسید فقط در قرارداد فعال و در بازهٔ اعتبار. variant «فقط امانی»
  -- حرکت مالکیت خود فروشگاه نمی‌پذیرد (صندوق آفلاین مالکیت را از همان variant می‌داند).
  IF wh.kind = 'consignee' AND (NEW.move_kind NOT IN ('transfer_out','transfer_in','sale_issue','sale_return','adjust_in','adjust_out')
                                OR NEW.origin = 'offline_device' OR NEW.consignment_agreement_id IS NOT NULL) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGNEE_KIND',
      'a consignee warehouse holds our own goods placed with an agent: transfers, reported sales/returns and counts only (no POS, no consigned-in stock)');
  END IF;
  -- کالا فقط زیر یک قرارداد خروجی زنده نزد امانت‌گیر می‌رود. FOR SHARE با بستن قرارداد (UPDATE) سریال می‌شود، پس کنار بستن هم‌زمان
  -- قراردادی با انبار خالی کالایی به آن انبار نمی‌نشیند (RA-12، RB-03؛ هم‌الگوی D4R-DB-01)
  IF wh.kind = 'consignee' AND NEW.move_kind IN ('transfer_in','sale_return') AND NEW.reversal_of_move_id IS NULL THEN
    PERFORM 1 FROM inventory.consignment_agreement a
     WHERE a.tenant_id = v_t AND a.warehouse_id = wh.id AND a.direction = 'out' AND a.status IN ('active','suspended') FOR SHARE;
    IF NOT FOUND THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_WAREHOUSE', 'goods go to a consignee warehouse only under a live outbound agreement of that warehouse');
    END IF;
  END IF;
  -- کسری نزد امانت‌گیری که کسری با اوست (قرارداد خروجی holder) هزینهٔ ما نیست: سطر «کسری» گزارش امانت‌گیر آن را به او می‌فروشد
  -- (CSG-AT-16؛ §۵-۱۸ د-۹)؛ کسری نزد امانت‌گیر با قرارداد owner خروج عادی موجودی ماست. تحمل‌کنندهٔ کسری را قرارداد زندهٔ (فعال یا
  -- معلق) همان انبار در تاریخ حرکت تعیین می‌کند (اول قرارداد دارای سطر همان variant، سپس درون اعتبار، سپس تازه‌ترین)؛ قرارداد بسته
  -- دیگر چیزی را نمی‌بندد (RA-12)
  IF wh.kind = 'consignee' AND NEW.move_kind = 'adjust_out' AND NEW.reversal_of_move_id IS NULL
     AND (SELECT a.shrinkage_bearer FROM inventory.consignment_agreement a
           WHERE a.tenant_id = v_t AND a.warehouse_id = wh.id AND a.direction = 'out' AND a.status IN ('active','suspended')
           ORDER BY EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l WHERE l.tenant_id = a.tenant_id AND l.agreement_id = a.id
                              AND l.variant_id = NEW.variant_id) DESC,
                    NEW.move_date BETWEEN a.valid_from AND coalesce(a.valid_to, NEW.move_date) DESC, a.valid_from DESC, a.activated_at DESC, a.code
           LIMIT 1) = 'holder' THEN
    PERFORM core.raise_hk('HK_INV_CONSIGNEE_SHORTAGE',
      'a shortage at a consignee who bears shrinkage is billed to the consignee (shortage line of a consignee report), not written off');
  END IF;
  IF NEW.consignment_agreement_id IS NOT NULL THEN
    -- FOR SHARE (D4R-DB-01): با بستن/تعلیق قرارداد (UPDATE) و درج یا غیرفعال‌کردن سطرش (FOR NO KEY UPDATE در نگهبان سطر) سریال
    -- می‌شود؛ پس هیچ رسیدی کنار بستن هم‌زمان قراردادی با موجودی صفر نمی‌نشیند
    SELECT * INTO ag FROM inventory.consignment_agreement a WHERE a.tenant_id = v_t AND a.id = NEW.consignment_agreement_id FOR SHARE;
    IF ag.direction <> 'in' OR ag.company_id <> NEW.company_id OR wh.kind <> 'standard'
       OR NEW.move_kind NOT IN ('consign_receipt','consign_return','sale_issue','sale_return','transfer_out','transfer_in','adjust_in','adjust_out')
       OR (NEW.move_kind IN ('sale_issue','sale_return')) <> (NEW.source_doc_type IN ('sales.invoice','sales.return'))
       OR (NEW.move_kind NOT IN ('sale_issue','sale_return') AND NEW.source_doc_type <> 'inventory.consignment_doc') THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_MOVE_KIND',
        format('consigned-in stock moves only as %s of a sales invoice/return or a consignment document, under an inbound agreement of the same company in a standard warehouse',
               'consign_receipt/consign_return/sale/return/transfer/adjust'));
    END IF;
    -- وضعیت (CSG-AT-04، D4R-DB-03، FLOW-03، FLOW-07): رسید فقط در قرارداد فعال و درون اعتبار؛ فروش در فعال یا معلق (فروش صندوق
    -- آفلاین هرگز رد نمی‌شود، INV-INV-16)؛ برگشت از فروش، برگشت به امانت‌گذار، تعدیل/کسری و انتقال در هر قرارداد غیرپیش‌نویس، حتی
    -- بسته (کالای برگشتی مشتری پس از بستن به همان قرارداد برمی‌گردد و از آنجا به امانت‌گذار یا با سند reclass به خود فروشگاه می‌رود)
    IF NEW.reversal_of_move_id IS NULL AND (ag.status = 'draft'
         OR (NEW.move_kind = 'consign_receipt' AND (ag.status <> 'active' OR NEW.move_date < ag.valid_from
                                                    OR NEW.move_date > coalesce(ag.valid_to, NEW.move_date)))
         OR (NEW.move_kind = 'sale_issue' AND ag.status = 'closed' AND NEW.origin <> 'offline_device')) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT_STATE',
        format('agreement %s is %s (valid %s..%s): receipts need an active agreement within its validity, sales an active or suspended one, other moves a non-draft one',
               ag.code, ag.status, ag.valid_from, ag.valid_to));
    END IF;
    -- سطر: رسید سطر فعال مؤثر و variant واجد شرایط می‌خواهد؛ بقیهٔ حرکت‌ها فقط سطر مؤثر (فعال یا غیرفعال؛ غیرفعال‌کردن سطر یا
    -- policy=none فقط رسید تازه را می‌بندد و موجودی مانده فروختنی، برگشتنی و شمردنی می‌ماند)؛ صندوق آفلاین معاف
    IF NEW.reversal_of_move_id IS NULL AND (
         (NEW.move_kind = 'consign_receipt' AND (
            NOT EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l
                         WHERE l.tenant_id = v_t AND l.agreement_id = ag.id AND l.variant_id = NEW.variant_id AND l.is_active
                           AND l.effective_from <= NEW.move_date)
            OR EXISTS (SELECT 1 FROM catalog.item_variant v WHERE v.tenant_id = v_t AND v.id = NEW.variant_id AND v.consignment_policy = 'none')))
         OR (NEW.move_kind <> 'consign_receipt' AND NEW.origin <> 'offline_device'
             AND (inventory.consignment_line_on(ag.id, NEW.variant_id, NEW.move_date)).id IS NULL)) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_NOT_ELIGIBLE', 'the variant is not eligible for consignment or has no effective line in the agreement');
    END IF;
  ELSIF NEW.reversal_of_move_id IS NULL AND NEW.origin <> 'offline_device'
        AND EXISTS (SELECT 1 FROM catalog.item_variant v WHERE v.tenant_id = v_t AND v.id = NEW.variant_id AND v.consignment_policy = 'consigned_only') THEN
    -- صندوق آفلاین معاف (INV-INV-16): مازاد موجودی خود فروشگاه را منفی و استثنای negative_stock می‌سازد و سند reclass آن را به قرارداد می‌برد
    PERFORM core.raise_hk('HK_INV_CONSIGN_ONLY_VARIANT', 'this variant is stocked only on consignment; own-stock moves are refused');
  END IF;
  -- حساب GL موجودی روی حرکت (D-C13، RV-COM-17): دائمی ← الزامی و کلید طرف مقابل (پیش‌فرض نوع حرکت)؛ ادواری ← هیچ‌کدام.
  -- کالای امانی نزد ما هرگز در ترازنامه نیست: بی حساب و بی کلید (CHECK stock_move_consignment_no_value)
  pol := inventory.policy_on(NEW.company_id, NEW.move_date);
  IF NEW.consignment_agreement_id IS NOT NULL THEN
    NULL;
  ELSIF pol.inventory_mode = 'perpetual' THEN
    IF NEW.asset_account_id IS NULL THEN
      PERFORM core.raise_hk('HK_INV_ASSET_ACCOUNT_REQUIRED', 'perpetual-mode moves carry the resolved inventory GL account');
    END IF;
    -- کالای ما نزد امانت‌گیر (D4-3؛ INV-CSG-15): هنوز موجودی ماست ولی جدا در حساب نگاشت‌شدهٔ inventory.consigned_out (پیش‌فرض ۱۴۰۳)
    IF wh.kind = 'consignee' AND NOT EXISTS (
         SELECT 1 FROM ledger.posting_rule r
          WHERE r.company_id = NEW.company_id AND r.posting_key = 'inventory.consigned_out' AND r.account_id = NEW.asset_account_id
            AND r.is_active AND NEW.move_date BETWEEN r.valid_from AND r.valid_to) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGNEE_ACCOUNT', 'stock in a consignee warehouse sits on an account mapped for inventory.consigned_out');
    END IF;
    NEW.contra_posting_key := coalesce(NEW.contra_posting_key, inventory.default_contra_key(NEW.move_kind));
  ELSIF NEW.asset_account_id IS NOT NULL OR NEW.contra_posting_key IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_PERIODIC_NO_GL', 'periodic-mode moves have no GL account; GL comes from the periodic close');
  END IF;
  -- فروش آفلاین (D-C06، RV-COM-20): فقط از دستگاه فعال همان شرکت و فقط برای سند فروش/صندوق
  IF NEW.origin = 'offline_device' THEN
    SELECT d.status, d.company_id INTO dev FROM core.device d WHERE d.tenant_id = v_t AND d.id = NEW.device_id;
    IF NOT FOUND OR dev.company_id <> NEW.company_id OR dev.status NOT IN ('active','lost','revoked') THEN
      PERFORM core.raise_hk('HK_INV_OFFLINE_DEVICE', 'offline moves need an enrolled device of the same company');
    END IF;
  END IF;
  -- برگشت (ابطال): همان کلید، مقدار قرینه، همان تاریخ، همان حساب
  IF NEW.reversal_of_move_id IS NOT NULL THEN
    SELECT * INTO src FROM inventory.stock_move s WHERE s.tenant_id = v_t AND s.id = NEW.reversal_of_move_id;
    IF src.reversal_of_move_id IS NOT NULL OR src.variant_id <> NEW.variant_id OR src.warehouse_id <> NEW.warehouse_id
       OR src.batch_id IS DISTINCT FROM NEW.batch_id OR src.move_kind <> NEW.move_kind OR src.qty_base <> -NEW.qty_base
       OR src.move_date <> NEW.move_date OR src.asset_account_id IS DISTINCT FROM NEW.asset_account_id
       OR src.consignment_agreement_id IS DISTINCT FROM NEW.consignment_agreement_id THEN
      PERFORM core.raise_hk('HK_INV_REVERSAL_MISMATCH', 'reversal must mirror the original move (same key, kind, date, account; negated qty)');
    END IF;
    -- حرکتی که مبدأ بهای حرکت زنده‌ای است (برگشت از فروش، ورود انتقال، برگشت از خرید) پیش از آن وابسته‌ها برنمی‌گردد
    IF EXISTS (SELECT 1 FROM inventory.stock_move d WHERE d.tenant_id = v_t AND d.cost_source_move_id = src.id
                 AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = d.tenant_id AND r.reversal_of_move_id = d.id)) THEN
      PERFORM core.raise_hk('HK_INV_REVERSAL_HAS_DEPENDENTS', 'reverse the moves that take their cost from this move first');
    END IF;
  END IF;
  -- منبع بها: حرکت متناظر پیشین همان SKU که برگشت نخورده؛ جمع مصرف‌کننده‌های زنده ≤ مقدار مبدأ (RV-COM-05).
  -- قفل مشورتی روی شناسهٔ مبدأ: دو برگشت/ورود هم‌زمان از یک مبدأ سریال می‌شوند.
  IF NEW.cost_source_move_id IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('inventory.cost_source:' || NEW.cost_source_move_id::text, 0));
    SELECT * INTO src FROM inventory.stock_move s WHERE s.tenant_id = v_t AND s.id = NEW.cost_source_move_id;
    IF src.variant_id <> NEW.variant_id OR src.reversal_of_move_id IS NOT NULL OR NEW.move_date < src.move_date
       OR abs(NEW.qty_base) > abs(src.qty_base)
       OR EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = v_t AND r.reversal_of_move_id = src.id)
       OR NOT ((NEW.move_kind = 'transfer_in' AND src.move_kind = 'transfer_out')
            OR (NEW.move_kind = 'sale_return' AND src.move_kind = 'sale_issue')
            OR (NEW.move_kind = 'purchase_return' AND src.move_kind IN ('receipt','opening'))) THEN
      PERFORM core.raise_hk('HK_INV_COST_SOURCE', 'cost source must be the matching earlier live move of the same SKU');
    END IF;
    SELECT coalesce(sum(abs(s.qty_base)), 0) INTO v_used FROM inventory.stock_move s
     WHERE s.tenant_id = v_t AND s.cost_source_move_id = NEW.cost_source_move_id AND s.reversal_of_move_id IS NULL
       AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = s.tenant_id AND r.reversal_of_move_id = s.id);
    IF v_used + abs(NEW.qty_base) > abs(src.qty_base) THEN
      PERFORM core.raise_hk('HK_INV_COST_SOURCE_EXHAUSTED',
                            format('source move %s has %s left, %s requested', src.id, abs(src.qty_base) - v_used, abs(NEW.qty_base)));
    END IF;
  END IF;
  -- افتتاحیه: یک افتتاحیهٔ زنده برای هر کلید (افتتاحیهٔ برگشت‌خورده دوباره قابل ورود است؛ RV-COM-11) و نخستین حرکت کلید
  IF NEW.move_kind = 'opening' AND NEW.reversal_of_move_id IS NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended(format('inventory.opening:%s:%s:%s:%s', NEW.company_id, NEW.warehouse_id,
                                                          NEW.variant_id, NEW.batch_id), 0));
    IF EXISTS (SELECT 1 FROM inventory.stock_move s
                WHERE s.tenant_id = v_t AND s.company_id = NEW.company_id AND s.warehouse_id = NEW.warehouse_id
                  AND s.variant_id = NEW.variant_id AND s.batch_id IS NOT DISTINCT FROM NEW.batch_id
                  AND s.move_kind = 'opening' AND s.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = s.tenant_id AND r.reversal_of_move_id = s.id)) THEN
      PERFORM core.raise_hk('HK_INV_OPENING_DUPLICATE', 'a live opening already exists for this warehouse/SKU/batch (cancel it first)');
    END IF;
    IF EXISTS (SELECT 1 FROM inventory.stock_move s
                WHERE s.tenant_id = v_t AND s.company_id = NEW.company_id AND s.warehouse_id = NEW.warehouse_id
                  AND s.variant_id = NEW.variant_id AND s.batch_id IS NOT DISTINCT FROM NEW.batch_id
                  AND s.move_kind <> 'opening' AND s.move_date < NEW.move_date) THEN
      PERFORM core.raise_hk('HK_INV_OPENING_NOT_FIRST', 'opening must precede every other move of the same key');
    END IF;
  ELSIF NEW.reversal_of_move_id IS NULL THEN
    SELECT min(s.move_date) INTO v_open FROM inventory.stock_move s
     WHERE s.tenant_id = v_t AND s.company_id = NEW.company_id AND s.warehouse_id = NEW.warehouse_id
       AND s.variant_id = NEW.variant_id AND s.batch_id IS NOT DISTINCT FROM NEW.batch_id
       AND s.move_kind = 'opening' AND s.reversal_of_move_id IS NULL
       AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = s.tenant_id AND r.reversal_of_move_id = s.id);
    IF v_open IS NOT NULL AND NEW.move_date < v_open THEN
      PERFORM core.raise_hk('HK_INV_BEFORE_OPENING', format('move dated before the opening balance (%s)', v_open));
    END IF;
  END IF;
  -- بچ مسدود/فراخوان‌شده و بچ منقضی در فروش (سیاست از تنظیمات؛ صندوق آفلاین فقط استثنا ثبت می‌کند)
  IF NEW.batch_id IS NOT NULL AND NEW.move_kind IN ('sale_issue','backflush') AND NEW.reversal_of_move_id IS NULL THEN
    SELECT x.status, x.batch_no, x.expiry_date INTO v_bstatus, v_bno, v_bexp FROM inventory.batch x WHERE x.tenant_id = v_t AND x.id = NEW.batch_id;
    IF v_bstatus <> 'active' AND NEW.origin <> 'offline_device' THEN
      PERFORM core.raise_hk('HK_INV_BATCH_BLOCKED', format('batch %s is %s', v_bno, v_bstatus));
    END IF;
    IF v_bexp IS NOT NULL AND v_bexp < NEW.move_date AND NEW.origin <> 'offline_device'
       AND core.setting_effective('inventory.expired_batch_sale', NEW.company_id, wh.branch_id, NULL) = '"block"'::jsonb THEN
      PERFORM core.raise_hk('HK_INV_BATCH_EXPIRED', format('batch %s expired on %s', v_bno, v_bexp));
    END IF;
  END IF;
  -- قفل کاربرد کالا (D-M18 بخش ۰۴، RV-MD-01): نخستین حرکت، واحد پایه/نوع/ردیابی/ضریب واحدها را ثابت می‌کند
  UPDATE catalog.item i SET usage_locked_at = now()
   WHERE i.tenant_id = v_t AND i.id = NEW.item_id AND i.usage_locked_at IS NULL;
  -- کالای امانی استخر بها ندارد و هرگز به میانگین/FIFO و بهای تمام‌شدهٔ فروشگاه نمی‌رسد (INV-CSG-01)
  NEW.pool_id := CASE WHEN NEW.consignment_agreement_id IS NULL
                      THEN inventory.pool_acquire(NEW.company_id, NEW.item_id, NEW.variant_id, NEW.warehouse_id, NEW.move_date) END;
  -- ارزش انتظامی حرکت (RA-14؛ INV-CSG-21): فقط قرارداد دارای ردیابی انتظامی و جز انتقال = round(ماندهٔ پس از حرکت × ارزش واحد) منهای
  -- جمع ارزش حرکت‌های پیشین همان قرارداد و variant؛ پس با مقدار کسری هم با موجودی صفر دقیقاً صفر می‌شود. برگشتِ ابطال قرینهٔ حرکت
  -- اصلی است (سند معکوس همان مبلغ را دارد). قفل مشورتی حرکت‌های هم‌زمان همان جفت را سریال می‌کند.
  NEW.memo_value := NULL;
  IF NEW.consignment_agreement_id IS NOT NULL THEN
    IF NOT ag.memo_tracking THEN
      NULL;
    ELSIF NEW.reversal_of_move_id IS NOT NULL THEN
      NEW.memo_value := -src.memo_value;
    ELSIF NEW.move_kind IN ('transfer_out','transfer_in') THEN
      NEW.memo_value := 0;
    ELSE
      PERFORM pg_advisory_xact_lock(hashtextextended(format('inventory.consignment_memo:%s:%s', ag.id, NEW.variant_id), 0));
      SELECT round((coalesce(sum(s.qty_base), 0) + NEW.qty_base) * inventory.consignment_memo_unit(inventory.consignment_memo_line(ag.id, NEW.variant_id)),
                   inventory.company_minor(NEW.company_id)) - coalesce(sum(s.memo_value), 0)
        INTO NEW.memo_value
        FROM inventory.stock_move s
       WHERE s.tenant_id = v_t AND s.consignment_agreement_id = ag.id AND s.variant_id = NEW.variant_id
         AND s.move_kind NOT IN ('transfer_out','transfer_in');
    END IF;
  END IF;
  NEW.posting_seq := nextval('inventory.posting_seq');
  NEW.created_at := now();
  RETURN NEW;
END $$;

-- ---------- تریگر AFTER INSERT روی stock_move (definer): موجودی، سیاست منفی، ارزیابی ----------
CREATE OR REPLACE FUNCTION inventory.stock_move_after() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  wh inventory.warehouse; pol inventory.company_policy; p inventory.cost_pool; v_bal numeric; v_min numeric;
  v_eff text; v_backdated boolean; v_status text; b inventory.batch;
BEGIN
  SELECT * INTO wh FROM inventory.warehouse w WHERE w.tenant_id = NEW.tenant_id AND w.id = NEW.warehouse_id;
  -- کالای امانی نزد ما (D4-3؛ INV-CSG-01/02): فقط مقدار، در بُعد مالکیت (قرارداد)؛ بی‌ارزیابی و بی‌استخر. ماندهٔ امانی هیچ نقطه‌ای
  -- منفی نمی‌شود (همیشه block)، جز فروش صندوق آفلاین که هرگز رد نمی‌شود (INV-INV-16): تخصیص مالکیت در سرور (consignment_allocate)
  -- مازاد variant «هم خود فروشگاه هم امانی» را به کالای خود فروشگاه می‌دهد؛ مازاد variant «فقط امانی» روی قرارداد خودش منفی می‌شود و
  -- مثل موجودی خود فروشگاه استثنای negative_stock می‌سازد (کالا فروخته شده، پس رسید امانی دیررس است و تعهد همان لحظه برپاست).
  IF NEW.consignment_agreement_id IS NOT NULL THEN
    INSERT INTO inventory.stock_balance AS sb (tenant_id, company_id, warehouse_id, item_id, variant_id, batch_id, consignment_agreement_id,
                                               qty, last_move_date)
    VALUES (NEW.tenant_id, NEW.company_id, NEW.warehouse_id, NEW.item_id, NEW.variant_id, NEW.batch_id, NEW.consignment_agreement_id,
            NEW.qty_base, NEW.move_date)
    ON CONFLICT (tenant_id, warehouse_id, variant_id, batch_id, consignment_agreement_id)
    DO UPDATE SET qty = sb.qty + EXCLUDED.qty, last_move_date = greatest(sb.last_move_date, EXCLUDED.last_move_date), updated_at = now()
    RETURNING sb.qty INTO v_bal;
    IF NEW.qty_base < 0 THEN
      SELECT min(v_bal - coalesce(x.after_qty, 0)) INTO v_min FROM (
        SELECT sum(s.qty_base) OVER (ORDER BY s.move_date DESC, s.posting_seq DESC
                                     ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS after_qty
          FROM inventory.stock_move s
         WHERE s.tenant_id = NEW.tenant_id AND s.warehouse_id = NEW.warehouse_id AND s.variant_id = NEW.variant_id
           AND s.batch_id IS NOT DISTINCT FROM NEW.batch_id AND s.consignment_agreement_id = NEW.consignment_agreement_id
           AND (s.move_date, s.posting_seq) >= (NEW.move_date, NEW.posting_seq)) x;
      IF least(v_bal, coalesce(v_min, v_bal)) < 0 AND NEW.origin <> 'offline_device' THEN
        PERFORM core.raise_hk('HK_INV_CONSIGN_NEGATIVE', format('consigned stock of agreement %s in warehouse %s would go negative (%s)',
                                                                NEW.consignment_agreement_id, wh.code, least(v_bal, coalesce(v_min, v_bal))));
      ELSIF least(v_bal, coalesce(v_min, v_bal)) < 0 THEN
        INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, qty_after, detail)
        VALUES (NEW.tenant_id, NEW.company_id, 'negative_stock', NEW.id, NEW.warehouse_id, NEW.variant_id, least(v_bal, coalesce(v_min, v_bal)),
                jsonb_build_object('policy', 'block', 'origin', NEW.origin, 'consignment_agreement_id', NEW.consignment_agreement_id));
      END IF;
    END IF;
    -- فروش آفلاین پیش از شروع شرایط قرارداد (ساعت نادرست دستگاه یا نیمه‌شب؛ RA-15): رد نمی‌شود، تعهد با قدیمی‌ترین سطر قرارداد
    -- حساب می‌شود (sales.consignment_entry_rule) و برای رسیدگی استثنا می‌سازد
    IF NEW.move_kind = 'sale_issue' AND NEW.origin = 'offline_device' AND NEW.reversal_of_move_id IS NULL
       AND (inventory.consignment_line_on(NEW.consignment_agreement_id, NEW.variant_id, NEW.move_date)).id IS NULL THEN
      INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, detail)
      VALUES (NEW.tenant_id, NEW.company_id, 'consignment_terms', NEW.id, NEW.warehouse_id, NEW.variant_id,
              jsonb_build_object('consignment_agreement_id', NEW.consignment_agreement_id, 'move_date', NEW.move_date,
                                 'agreement_line_id', (inventory.consignment_memo_line(NEW.consignment_agreement_id, NEW.variant_id)).id));
    END IF;
    -- بچ منقضی در فروش امانی هم استثنا می‌سازد (D4R-DB-14؛ همان قاعدهٔ کالای خود فروشگاه در ادامه)
    IF NEW.batch_id IS NOT NULL AND NEW.move_kind = 'sale_issue' AND NEW.reversal_of_move_id IS NULL THEN
      SELECT * INTO b FROM inventory.batch x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.batch_id;
      IF b.expiry_date IS NOT NULL AND b.expiry_date < NEW.move_date THEN
        INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, detail)
        VALUES (NEW.tenant_id, NEW.company_id, 'expired_batch', NEW.id, NEW.warehouse_id, NEW.variant_id,
                jsonb_build_object('batch_no', b.batch_no, 'expiry_date', b.expiry_date, 'consignment_agreement_id', NEW.consignment_agreement_id));
      END IF;
    END IF;
    RETURN NULL;
  END IF;
  pol := inventory.policy_on(NEW.company_id, NEW.move_date);
  SELECT * INTO p FROM inventory.cost_pool c WHERE c.tenant_id = NEW.tenant_id AND c.id = NEW.pool_id;
  v_backdated := p.last_date IS NOT NULL AND (NEW.move_date, NEW.posting_seq) < (p.last_date, p.last_seq);

  -- موجودی جاری
  INSERT INTO inventory.stock_balance AS sb (tenant_id, company_id, warehouse_id, item_id, variant_id, batch_id, qty, last_move_date)
  VALUES (NEW.tenant_id, NEW.company_id, NEW.warehouse_id, NEW.item_id, NEW.variant_id, NEW.batch_id, NEW.qty_base, NEW.move_date)
  ON CONFLICT (tenant_id, warehouse_id, variant_id, batch_id, consignment_agreement_id)
  DO UPDATE SET qty = sb.qty + EXCLUDED.qty, last_move_date = greatest(sb.last_move_date, EXCLUDED.last_move_date), updated_at = now()
  RETURNING sb.qty INTO v_bal;

  -- سیاست موجودی منفی (انبار در راه و انبار امانت‌گیر همیشه block؛ صندوق آفلاین هرگز رد نمی‌شود ولی استثنا ثبت می‌کند)
  IF NEW.qty_base < 0 THEN
    v_eff := CASE WHEN wh.kind IN ('transit','consignee') THEN 'block' WHEN wh.negative_policy = 'inherit' THEN pol.negative_stock_default
                  ELSE wh.negative_policy END;
    v_min := v_bal;
    IF v_eff = 'block' AND v_backdated THEN
      -- کمینهٔ ماندهٔ جاری از نقطهٔ این حرکت به بعد = ماندهٔ فعلی − بیشینهٔ «جمع حرکت‌های پس از هر نقطه». فقط بازهٔ پس از
      -- نقطهٔ حرکت پیمایش می‌شود (نمایهٔ stock_move_wh_point)، نه کل تاریخچهٔ کالا (RV-COM-19).
      SELECT min(v_bal - coalesce(x.after_qty, 0)) INTO v_min FROM (
        SELECT sum(s.qty_base) OVER (ORDER BY s.move_date DESC, s.posting_seq DESC
                                     ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS after_qty
          FROM inventory.stock_move s
         WHERE s.tenant_id = NEW.tenant_id AND s.warehouse_id = NEW.warehouse_id AND s.variant_id = NEW.variant_id
           AND s.batch_id IS NOT DISTINCT FROM NEW.batch_id AND s.consignment_agreement_id IS NULL
           AND (s.move_date, s.posting_seq) >= (NEW.move_date, NEW.posting_seq)) x;
    END IF;
    IF v_min < 0 THEN
      IF v_eff = 'block' AND NOT (NEW.origin = 'offline_device' AND wh.kind <> 'transit') THEN
        PERFORM core.raise_hk('HK_INV_NEGATIVE_STOCK', format('warehouse %s would go negative (%s)', wh.code, v_min));
      ELSIF v_eff IN ('allow_warn','block') THEN
        INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, qty_after, detail)
        VALUES (NEW.tenant_id, NEW.company_id, 'negative_stock', NEW.id, NEW.warehouse_id, NEW.variant_id, v_min,
                jsonb_build_object('policy', v_eff, 'origin', NEW.origin, 'backdated', v_backdated));
      END IF;
    END IF;
  END IF;

  -- بچ منقضی در فروش
  IF NEW.batch_id IS NOT NULL AND NEW.move_kind IN ('sale_issue','backflush') AND NEW.reversal_of_move_id IS NULL THEN
    SELECT * INTO b FROM inventory.batch x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.batch_id;
    IF b.expiry_date IS NOT NULL AND b.expiry_date < NEW.move_date THEN
      INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, detail)
      VALUES (NEW.tenant_id, NEW.company_id, 'expired_batch', NEW.id, NEW.warehouse_id, NEW.variant_id,
              jsonb_build_object('batch_no', b.batch_no, 'expiry_date', b.expiry_date));
    END IF;
  END IF;

  -- ارزیابی
  PERFORM inventory.valuate(NEW, 'initial', NULL, NULL);
  SELECT l.cost_status INTO v_status FROM inventory.valuation_layer l
   WHERE l.tenant_id = NEW.tenant_id AND l.move_id = NEW.id AND l.layer_kind = 'initial';
  IF v_status = 'unknown' THEN
    INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, detail)
    VALUES (NEW.tenant_id, NEW.company_id, 'unknown_cost', NEW.id, NEW.warehouse_id, NEW.variant_id, '{}'::jsonb);
  END IF;
  IF v_backdated THEN
    UPDATE inventory.cost_pool c
       SET move_count = c.move_count + 1, dirty_since = coalesce(c.dirty_since, now()),
           dirty_from_date = CASE WHEN c.dirty_from_date IS NULL OR (NEW.move_date, NEW.posting_seq) < (c.dirty_from_date, c.dirty_from_seq)
                                  THEN NEW.move_date ELSE c.dirty_from_date END,
           dirty_from_seq  = CASE WHEN c.dirty_from_date IS NULL OR (NEW.move_date, NEW.posting_seq) < (c.dirty_from_date, c.dirty_from_seq)
                                  THEN NEW.posting_seq ELSE c.dirty_from_seq END
     WHERE c.id = NEW.pool_id;
  ELSE
    UPDATE inventory.cost_pool c SET last_date = NEW.move_date, last_seq = NEW.posting_seq, move_count = c.move_count + 1
     WHERE c.id = NEW.pool_id;
  END IF;
  RETURN NULL;
END $$;

-- ---------- پس از درج همهٔ سریال‌ها (deferred): تعداد سریال = مقدار حرکت ----------
CREATE OR REPLACE FUNCTION inventory.stock_move_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_serial boolean; v_n bigint;
BEGIN
  SELECT s.track_serial INTO v_serial FROM catalog.v_sku s WHERE s.variant_id = NEW.variant_id;
  SELECT count(*) INTO v_n FROM inventory.serial_move x WHERE x.tenant_id = NEW.tenant_id AND x.move_id = NEW.id;
  IF v_serial AND v_n <> abs(NEW.qty_base) THEN
    PERFORM core.raise_hk('HK_INV_SERIAL_COUNT', format('serial-tracked move needs %s serials, got %s', abs(NEW.qty_base), v_n));
  ELSIF NOT v_serial AND v_n > 0 THEN
    PERFORM core.raise_hk('HK_INV_SERIAL_NOT_TRACKED', 'item is not serial-tracked');
  END IF;
  RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS trg_stock_move_before ON inventory.stock_move;
CREATE TRIGGER trg_stock_move_before BEFORE INSERT ON inventory.stock_move
  FOR EACH ROW EXECUTE FUNCTION inventory.stock_move_before();
DROP TRIGGER IF EXISTS trg_stock_move_after ON inventory.stock_move;
CREATE TRIGGER trg_stock_move_after AFTER INSERT ON inventory.stock_move
  FOR EACH ROW EXECUTE FUNCTION inventory.stock_move_after();
DROP TRIGGER IF EXISTS trg_stock_move_verify ON inventory.stock_move;
CREATE CONSTRAINT TRIGGER trg_stock_move_verify AFTER INSERT ON inventory.stock_move
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inventory.stock_move_verify();
DROP TRIGGER IF EXISTS trg_immutable ON inventory.stock_move;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON inventory.stock_move
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

-- ---------- سریال ----------
CREATE OR REPLACE FUNCTION inventory.serial_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_track boolean; v_days integer; v_basis text; v_sale date;
BEGIN
  IF TG_OP = 'DELETE' THEN
    -- فقط بازگشت تاریخچهٔ مهاجرت (cancel_serial_history): ردیفی که هرگز در این سامانه جابه‌جا نشده است (CR-MG26)
    IF OLD.origin <> 'migration' OR OLD.last_move_id IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_SERIAL_IMMUTABLE', 'only an unmoved migrated serial history row can be removed');
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT bool_or(s.track_serial) INTO v_track FROM catalog.v_sku s WHERE s.variant_id = NEW.variant_id AND s.item_id = NEW.item_id;
    IF NOT coalesce(v_track, false) THEN
      PERFORM core.raise_hk('HK_INV_SERIAL_NOT_TRACKED', 'item is not serial-tracked');
    END IF;
    IF NEW.origin = 'migration' THEN
      -- تاریخچهٔ مهاجرت: سریال فروخته‌شدهٔ یک شرکت، بی‌حرکت و بی‌انبار؛ خریدار و گارانتی از منبع (RV-MG-26)
      IF NEW.status <> 'out' OR NEW.warehouse_id IS NOT NULL OR NEW.last_move_id IS NOT NULL OR NEW.company_id IS NULL THEN
        PERFORM core.raise_hk('HK_INV_SERIAL_STATE', 'a migrated serial history row is a sold (out) serial of one company without moves');
      END IF;
    ELSIF NEW.status <> 'registered' OR NEW.warehouse_id IS NOT NULL OR NEW.last_move_id IS NOT NULL
          OR NEW.warranty_start IS NOT NULL OR NEW.sold_to_party_id IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_SERIAL_STATE', 'a new serial starts as registered; its state changes only through moves');
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.item_id <> OLD.item_id OR NEW.variant_id <> OLD.variant_id OR NEW.serial_no <> OLD.serial_no
     OR NEW.origin <> OLD.origin OR NEW.history_sale_date IS DISTINCT FROM OLD.history_sale_date
     OR NEW.history_ref IS DISTINCT FROM OLD.history_ref THEN
    PERFORM core.raise_hk('HK_INV_SERIAL_IMMUTABLE', 'serial identity and migrated history are immutable');
  END IF;
  -- ثبت فعال‌سازی گارانتی (05:CR-C08): فقط کالای warranty_basis='activation'، فقط یک بار، روی سریال فروخته‌شده و نه پیش از فروش؛
  -- پایان = آغاز + روزهای گارانتی کالا. موتور (هر تغییر last_move_id) از این مسیر نمی‌گذرد.
  IF NEW.last_move_id IS NOT DISTINCT FROM OLD.last_move_id
     AND (NEW.warranty_start, NEW.warranty_end) IS DISTINCT FROM (OLD.warranty_start, OLD.warranty_end) THEN
    SELECT s.warranty_days, s.warranty_basis INTO v_days, v_basis FROM catalog.v_sku s
     WHERE s.tenant_id = NEW.tenant_id AND s.variant_id = NEW.variant_id;
    IF OLD.last_move_id IS NULL AND OLD.origin = 'migration' THEN
      v_sale := OLD.history_sale_date;
    ELSIF OLD.last_move_kind = 'sale_issue' THEN
      SELECT m.move_date INTO v_sale FROM inventory.stock_move m WHERE m.tenant_id = OLD.tenant_id AND m.id = OLD.last_move_id;
    END IF;
    IF v_basis IS DISTINCT FROM 'activation' OR v_days IS NULL OR OLD.status <> 'out' OR v_sale IS NULL
       OR OLD.warranty_start IS NOT NULL OR NEW.warranty_start IS NULL OR NEW.warranty_start < v_sale
       OR NEW.warranty_end IS DISTINCT FROM NEW.warranty_start + v_days THEN
      PERFORM core.raise_hk('HK_INV_SERIAL_WARRANTY',
        'warranty dates are set by the sale; only an activation-based warranty of a sold serial is activated once, on or after the sale');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_serial_guard ON inventory.serial;
CREATE TRIGGER trg_serial_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.serial
  FOR EACH ROW EXECUTE FUNCTION inventory.serial_guard();
DROP TRIGGER IF EXISTS trg_touch ON inventory.serial;
CREATE TRIGGER trg_touch BEFORE UPDATE ON inventory.serial FOR EACH ROW EXECUTE FUNCTION core.touch_row();

CREATE OR REPLACE FUNCTION inventory.serial_move_before() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE mv inventory.stock_move; s inventory.serial;
BEGIN
  SELECT * INTO mv FROM inventory.stock_move x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.move_id;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_INV_MOVE_NOT_FOUND', 'stock move not found'); END IF;
  SELECT * INTO s FROM inventory.serial x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.serial_id;
  IF s.variant_id <> mv.variant_id OR s.item_id <> mv.item_id OR s.batch_id IS DISTINCT FROM coalesce(mv.batch_id, s.batch_id) THEN
    PERFORM core.raise_hk('HK_INV_SERIAL_SKU', 'serial does not belong to the moved SKU/batch');
  END IF;
  -- مالکیت سریال موجود = مالکیت آخرین حرکت ورودش (D4-3؛ INV-CSG-05): سریال امانی فقط با حرکت همان قرارداد و سریال خود فروشگاه
  -- فقط با حرکت بی‌قرارداد خارج می‌شود (حتی آفلاین؛ تخصیص مالکیت سریال در سرور از همین سریال است)
  IF mv.qty_base < 0 AND s.status = 'in_stock'
     AND (SELECT m.consignment_agreement_id FROM inventory.stock_move m WHERE m.tenant_id = s.tenant_id AND m.id = s.last_move_id)
         IS DISTINCT FROM mv.consignment_agreement_id THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_SERIAL_OWNER', format('serial %s is held under another ownership than this move''s', s.serial_no));
  END IF;
  -- مرجوعی سریال فروخته‌شده به همان مالکیتی برمی‌گردد که با آن فروخته شد (D4R-DB-02؛ INV-CSG-05/07): سریال خود فروشگاه هرگز به
  -- قرارداد امانت‌گذار برنمی‌گردد و برعکس (تخصیص برگشت سریالی از خود سریال است: consignment_return_allocate با p_serial_ids)
  IF mv.qty_base > 0 AND mv.move_kind = 'sale_return' AND mv.reversal_of_move_id IS NULL AND s.status = 'out'
     AND EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = s.tenant_id AND m.id = s.last_move_id AND m.move_kind = 'sale_issue'
                   AND m.consignment_agreement_id IS DISTINCT FROM mv.consignment_agreement_id) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_SERIAL_OWNER', format('serial %s returns under the ownership it was sold from', s.serial_no));
  END IF;
  NEW.company_id := mv.company_id;
  NEW.qty_sign := sign(mv.qty_base)::smallint;
  NEW.warehouse_id := mv.warehouse_id;
  NEW.created_at := now();
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION inventory.serial_move_after() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE mv inventory.stock_move; s inventory.serial; v_ok boolean; v_wdays integer; v_wbasis text; v_wprov uuid;
        orig inventory.stock_move; v_sale inventory.stock_move;
BEGIN
  SELECT * INTO mv FROM inventory.stock_move x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.move_id;
  SELECT * INTO s FROM inventory.serial x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.serial_id FOR UPDATE;
  IF NEW.qty_sign > 0 THEN
    v_ok := s.status IN ('registered','out');
  ELSE
    v_ok := s.status = 'in_stock' AND s.warehouse_id = NEW.warehouse_id;
  END IF;
  IF NOT v_ok THEN
    IF mv.origin <> 'offline_device' THEN
      PERFORM core.raise_hk('HK_INV_SERIAL_STATE', format('serial %s is %s and cannot move %s here', s.serial_no, s.status,
                            CASE WHEN NEW.qty_sign > 0 THEN 'in' ELSE 'out' END));
    END IF;
    -- تعارض آفلاین: خریدار و گارانتی قبلی حفظ و در استثنا ثبت می‌شوند (RV-X2-05)
    INSERT INTO inventory.stock_exception (tenant_id, company_id, kind, move_id, warehouse_id, variant_id, serial_id, detail)
    VALUES (NEW.tenant_id, NEW.company_id, 'serial_conflict', NEW.move_id, NEW.warehouse_id, mv.variant_id, NEW.serial_id,
            jsonb_build_object('status_before', s.status, 'warehouse_before', s.warehouse_id, 'sold_to_before', s.sold_to_party_id,
                               'warranty_start_before', s.warranty_start, 'warranty_end_before', s.warranty_end,
                               'conflicting_party', mv.party_id));
  END IF;
  -- گارانتی از قرارداد خواندن catalog.v_sku (05:CR-C08): روزها، ضامن، و مبنا ('sale_date' ← از تاریخ فروش؛ 'activation' ← خالی تا ثبت فعال‌سازی)
  SELECT k.warranty_days, k.warranty_basis, k.warranty_provider_party_id INTO v_wdays, v_wbasis, v_wprov
    FROM catalog.v_sku k WHERE k.tenant_id = NEW.tenant_id AND k.variant_id = mv.variant_id;
  IF NEW.qty_sign > 0 THEN
    -- بازگشت کالای فروخته‌شده (برگشت از فروش یا ابطال فروش): گارانتی و خریدار پاک می‌شوند؛ تاریخچه در serial_move می‌ماند
    UPDATE inventory.serial SET status = 'in_stock', company_id = NEW.company_id, warehouse_id = NEW.warehouse_id,
           last_move_id = NEW.move_id, last_move_kind = mv.move_kind,
           batch_id = coalesce(batch_id, mv.batch_id),
           warranty_start = CASE WHEN mv.move_kind IN ('sale_return','sale_issue') THEN NULL ELSE warranty_start END,
           warranty_end   = CASE WHEN mv.move_kind IN ('sale_return','sale_issue') THEN NULL ELSE warranty_end END,
           sold_to_party_id = CASE WHEN mv.move_kind IN ('sale_return','sale_issue') THEN NULL ELSE sold_to_party_id END
     WHERE id = s.id;
  ELSIF NOT v_ok THEN
    UPDATE inventory.serial SET status = 'out', warehouse_id = NULL, last_move_id = NEW.move_id, last_move_kind = mv.move_kind
     WHERE id = s.id;
  ELSE
    -- فروش تازه: گارانتی و خریدار؛ ابطال یک برگشت از فروش: گارانتی و خریدار فروش اصلی بازمی‌گردند
    IF mv.move_kind = 'sale_issue' AND mv.reversal_of_move_id IS NULL THEN
      v_sale := mv;
    ELSIF mv.move_kind = 'sale_return' AND mv.reversal_of_move_id IS NOT NULL THEN
      SELECT * INTO orig FROM inventory.stock_move x WHERE x.tenant_id = NEW.tenant_id AND x.id = mv.reversal_of_move_id;
      SELECT * INTO v_sale FROM inventory.stock_move x WHERE x.tenant_id = NEW.tenant_id AND x.id = orig.cost_source_move_id;
    END IF;
    UPDATE inventory.serial SET status = 'out', warehouse_id = NULL, last_move_id = NEW.move_id, last_move_kind = mv.move_kind,
           warranty_start = CASE WHEN v_sale.id IS NOT NULL AND v_wdays IS NOT NULL
                                 THEN CASE WHEN v_wbasis = 'sale_date' THEN v_sale.move_date END ELSE warranty_start END,
           warranty_end   = CASE WHEN v_sale.id IS NOT NULL AND v_wdays IS NOT NULL
                                 THEN CASE WHEN v_wbasis = 'sale_date' THEN v_sale.move_date + v_wdays END ELSE warranty_end END,
           warranty_provider_party_id = CASE WHEN v_sale.id IS NOT NULL AND v_wdays IS NOT NULL THEN v_wprov
                                             ELSE warranty_provider_party_id END,
           sold_to_party_id = CASE WHEN v_sale.id IS NOT NULL THEN v_sale.party_id ELSE sold_to_party_id END
     WHERE id = s.id;
  END IF;
  RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS trg_serial_move_before ON inventory.serial_move;
CREATE TRIGGER trg_serial_move_before BEFORE INSERT ON inventory.serial_move
  FOR EACH ROW EXECUTE FUNCTION inventory.serial_move_before();
DROP TRIGGER IF EXISTS trg_serial_move_after ON inventory.serial_move;
CREATE TRIGGER trg_serial_move_after AFTER INSERT ON inventory.serial_move
  FOR EACH ROW EXECUTE FUNCTION inventory.serial_move_after();
DROP TRIGGER IF EXISTS trg_immutable ON inventory.serial_move;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON inventory.serial_move
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

DROP TRIGGER IF EXISTS trg_immutable ON inventory.valuation_layer;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON inventory.valuation_layer
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

-- ---------- تعدیل بهای ثابت (هزینهٔ جانبی، تفاوت قیمت، تعیین بهای نامعلوم، تجدید ارزیابی دستی) ----------
CREATE OR REPLACE FUNCTION inventory.add_cost_adjustment(p_move_id uuid, p_delta numeric, p_reason text,
                                                         p_source_module text, p_source_doc_type text, p_source_doc_id uuid,
                                                         p_gl_date date)
RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_t uuid := inventory.require_tenant(); mv inventory.stock_move; v_id uuid; v_minor smallint; v_fixed numeric;
BEGIN
  IF p_reason NOT IN ('landed_cost','price_difference','cost_resolution','manual_revaluation') THEN
    PERFORM core.raise_hk('HK_INV_ADJUST_REASON', 'invalid fixed-cost adjustment reason');
  END IF;
  SELECT * INTO mv FROM inventory.stock_move s WHERE s.tenant_id = v_t AND s.id = p_move_id;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_INV_MOVE_NOT_FOUND', 'stock move not found'); END IF;
  IF mv.valuation_rule <> 'input' OR mv.qty_base < 0 OR mv.reversal_of_move_id IS NOT NULL
     OR EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = v_t AND r.reversal_of_move_id = mv.id) THEN
    PERFORM core.raise_hk('HK_INV_ADJUST_TARGET', 'fixed cost adjustments apply only to live incoming moves with an input cost');
  END IF;
  v_minor := inventory.company_minor(mv.company_id);
  IF p_delta = 0 OR p_delta <> round(p_delta, v_minor) THEN
    PERFORM core.raise_hk('HK_INV_ADJUST_AMOUNT', 'delta must be non-zero and rounded to the currency minor unit');
  END IF;
  SELECT coalesce(sum(l.value), 0) INTO v_fixed FROM inventory.valuation_layer l
   WHERE l.tenant_id = v_t AND l.move_id = mv.id AND NOT l.is_derived;
  IF v_fixed + p_delta < 0 THEN
    PERFORM core.raise_hk('HK_INV_ADJUST_NEGATIVE', 'incoming value cannot become negative');
  END IF;
  PERFORM 1 FROM inventory.cost_pool c WHERE c.id = mv.pool_id FOR UPDATE;
  INSERT INTO inventory.valuation_layer (tenant_id, company_id, pool_id, move_id, layer_kind, is_derived, reason, value, cost_status,
                                         gl_date, source_module, source_doc_type, source_doc_id)
  VALUES (v_t, mv.company_id, mv.pool_id, mv.id, 'adjustment', false, p_reason, p_delta, 'known',
          greatest(mv.move_date, coalesce(p_gl_date, mv.move_date)), p_source_module, p_source_doc_type, p_source_doc_id)
  RETURNING id INTO v_id;
  UPDATE inventory.cost_pool c
     SET dirty_from_date = mv.move_date, dirty_from_seq = mv.posting_seq, dirty_since = coalesce(c.dirty_since, now())
   WHERE c.id = mv.pool_id
     AND (c.dirty_from_date IS NULL OR (mv.move_date, mv.posting_seq) < (c.dirty_from_date, c.dirty_from_seq));
  RETURN v_id;
END $$;

-- ---------- بازارزیابی (repost) یک استخر از نقطهٔ کثیف؛ idempotent: استخر تمیز ← ۰ ----------
CREATE OR REPLACE FUNCTION inventory.repost_pool(p_pool_id uuid, p_run_id uuid, p_gl_floor date) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_t uuid := inventory.require_tenant(); p inventory.cost_pool; cp inventory.pool_checkpoint; mv inventory.stock_move;
  v_layers integer := 0; v_scanned integer := 0; v_last_date date; v_last_seq bigint; v_run inventory.repost_run;
BEGIN
  SELECT * INTO v_run FROM inventory.repost_run r WHERE r.tenant_id = v_t AND r.id = p_run_id;
  IF NOT FOUND OR v_run.status <> 'running' THEN
    PERFORM core.raise_hk('HK_INV_REPOST_RUN', 'repost run must exist and be running');
  END IF;
  SELECT * INTO p FROM inventory.cost_pool c WHERE c.tenant_id = v_t AND c.id = p_pool_id FOR UPDATE;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_INV_POOL_NOT_FOUND', 'cost pool not found'); END IF;
  IF p.company_id <> v_run.company_id THEN PERFORM core.raise_hk('HK_INV_REPOST_RUN', 'run belongs to another company'); END IF;
  IF p.dirty_from_date IS NULL THEN RETURN 0; END IF;
  SELECT * INTO cp FROM inventory.pool_checkpoint k
   WHERE k.tenant_id = v_t AND k.pool_id = p.id AND (k.point_date, k.point_seq) < (p.dirty_from_date, p.dirty_from_seq)
   ORDER BY k.point_date DESC, k.point_seq DESC LIMIT 1;
  DELETE FROM inventory.pool_checkpoint k
   WHERE k.tenant_id = v_t AND k.pool_id = p.id AND (k.point_date, k.point_seq) >= (p.dirty_from_date, p.dirty_from_seq);
  DELETE FROM inventory.fifo_layer f WHERE f.tenant_id = v_t AND f.pool_id = p.id;
  IF cp.id IS NOT NULL THEN
    UPDATE inventory.cost_pool SET qty = cp.qty, value = cp.value, deficit_qty = cp.deficit_qty, deficit_value = cp.deficit_value,
           last_unit_cost = cp.last_unit_cost WHERE id = p.id;
    INSERT INTO inventory.fifo_layer (tenant_id, pool_id, move_id, point_date, point_seq, qty_in, qty_remaining, value_remaining)
    SELECT v_t, p.id, (e->>'move_id')::uuid, (e->>'point_date')::date, (e->>'point_seq')::bigint,
           (e->>'qty_in')::numeric, (e->>'qty_remaining')::numeric, (e->>'value_remaining')::numeric
      FROM jsonb_array_elements(cp.fifo_state) e;
  ELSE
    UPDATE inventory.cost_pool SET qty = 0, value = 0, deficit_qty = 0, deficit_value = 0, last_unit_cost = NULL WHERE id = p.id;
  END IF;
  FOR mv IN SELECT * FROM inventory.stock_move s
             WHERE s.tenant_id = v_t AND s.pool_id = p.id
               AND (cp.id IS NULL OR (s.move_date, s.posting_seq) > (cp.point_date, cp.point_seq))
             ORDER BY s.move_date, s.posting_seq LOOP
    v_layers := v_layers + inventory.valuate(mv, 'replay', p_run_id, p_gl_floor);
    v_scanned := v_scanned + 1;
    v_last_date := mv.move_date; v_last_seq := mv.posting_seq;
  END LOOP;
  UPDATE inventory.cost_pool
     SET dirty_from_date = NULL, dirty_from_seq = NULL, dirty_since = NULL,
         last_date = coalesce(v_last_date, cp.point_date, last_date), last_seq = coalesce(v_last_seq, cp.point_seq, last_seq),
         updated_at = now()
   WHERE id = p.id;
  UPDATE inventory.repost_run r
     SET pools_processed = r.pools_processed + 1, moves_scanned = r.moves_scanned + v_scanned, layers_added = r.layers_added + v_layers,
         total_delta = r.total_delta + coalesce((SELECT sum(l.value) FROM inventory.valuation_layer l
                                                  WHERE l.tenant_id = v_t AND l.repost_run_id = p_run_id AND l.pool_id = p.id), 0)
   WHERE r.id = p_run_id;
  RETURN v_layers;
END $$;

-- ---------- نقطهٔ بازیابی (فقط استخر تمیز) ----------
CREATE OR REPLACE FUNCTION inventory.create_checkpoint(p_pool_id uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_t uuid := inventory.require_tenant(); p inventory.cost_pool; v_id uuid;
BEGIN
  SELECT * INTO p FROM inventory.cost_pool c WHERE c.tenant_id = v_t AND c.id = p_pool_id FOR UPDATE;
  IF NOT FOUND OR p.dirty_from_date IS NOT NULL OR p.last_date IS NULL THEN
    PERFORM core.raise_hk('HK_INV_CHECKPOINT_STATE', 'checkpoint needs a clean pool with moves');
  END IF;
  INSERT INTO inventory.pool_checkpoint (tenant_id, pool_id, point_date, point_seq, qty, value, deficit_qty, deficit_value, last_unit_cost, fifo_state)
  SELECT v_t, p.id, p.last_date, p.last_seq, p.qty, p.value, p.deficit_qty, p.deficit_value, p.last_unit_cost,
         coalesce((SELECT jsonb_agg(jsonb_build_object('move_id', f.move_id, 'point_date', f.point_date, 'point_seq', f.point_seq,
                                                       'qty_in', f.qty_in, 'qty_remaining', f.qty_remaining, 'value_remaining', f.value_remaining)
                                    ORDER BY f.point_date, f.point_seq)
                     FROM inventory.fifo_layer f WHERE f.tenant_id = v_t AND f.pool_id = p.id AND f.qty_remaining > 0), '[]'::jsonb)
  ON CONFLICT (tenant_id, pool_id, point_date, point_seq) DO NOTHING
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- ---------- راستی‌آزمایی بدون اثر: بازپخش کامل در زیرتراکنش و برگرداندن تعداد لایه‌های اصلاحی (۰ = سازگار) ----------
CREATE OR REPLACE FUNCTION inventory.verify_pool_replay(p_pool_id uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_t uuid := inventory.require_tenant(); p inventory.cost_pool; v_run uuid; n integer; v_first record;
BEGIN
  SELECT * INTO p FROM inventory.cost_pool c WHERE c.tenant_id = v_t AND c.id = p_pool_id;
  IF NOT FOUND THEN PERFORM core.raise_hk('HK_INV_POOL_NOT_FOUND', 'cost pool not found'); END IF;
  SELECT s.move_date, s.posting_seq INTO v_first FROM inventory.stock_move s
   WHERE s.tenant_id = v_t AND s.pool_id = p.id ORDER BY s.move_date, s.posting_seq LIMIT 1;
  IF NOT FOUND THEN RETURN 0; END IF;
  BEGIN
    INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date)
    VALUES (v_t, p.company_id, 'integrity', v_first.move_date) RETURNING id INTO v_run;
    DELETE FROM inventory.pool_checkpoint k WHERE k.tenant_id = v_t AND k.pool_id = p.id;
    UPDATE inventory.cost_pool SET dirty_from_date = v_first.move_date, dirty_from_seq = v_first.posting_seq, dirty_since = now()
     WHERE id = p.id;
    n := inventory.repost_pool(p.id, v_run, v_first.move_date);
    RAISE EXCEPTION USING ERRCODE = 'HKV01', MESSAGE = n::text;
  EXCEPTION WHEN SQLSTATE 'HKV01' THEN
    n := SQLERRM::integer;
  END;
  RETURN n;
END $$;

-- مالکیت و بازبینی توابع definer (D-32: مالک NOLOGIN NOBYPASSRLS، search_path ثابت، فهرست مجاز)
ALTER FUNCTION inventory.pool_acquire(uuid, uuid, uuid, uuid, date) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.fifo_take(uuid, uuid, numeric, uuid, smallint, numeric) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.valuate(inventory.stock_move, text, uuid, date) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.stock_move_after() OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.serial_move_after() OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.add_cost_adjustment(uuid, numeric, text, text, text, uuid, date) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.repost_pool(uuid, uuid, date) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.create_checkpoint(uuid) OWNER TO hk_inventory_definer;
ALTER FUNCTION inventory.verify_pool_replay(uuid) OWNER TO hk_inventory_definer;
COMMENT ON FUNCTION inventory.pool_acquire(uuid, uuid, uuid, uuid, date) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; creates/locks the caller tenant''s cost pool only';
COMMENT ON FUNCTION inventory.fifo_take(uuid, uuid, numeric, uuid, smallint, numeric) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; internal, not executable by hk_app';
COMMENT ON FUNCTION inventory.valuate(inventory.stock_move, text, uuid, date) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; internal, not executable by hk_app';
COMMENT ON FUNCTION inventory.stock_move_after() IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; trigger on inventory.stock_move';
COMMENT ON FUNCTION inventory.serial_move_after() IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; trigger on inventory.serial_move';
COMMENT ON FUNCTION inventory.add_cost_adjustment(uuid, numeric, text, text, text, uuid, date) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; RLS-bound to app.tenant_id';
COMMENT ON FUNCTION inventory.repost_pool(uuid, uuid, date) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; RLS-bound to app.tenant_id';
COMMENT ON FUNCTION inventory.create_checkpoint(uuid) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; RLS-bound to app.tenant_id';
COMMENT ON FUNCTION inventory.verify_pool_replay(uuid) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; side-effect free (subtransaction rolled back)';
REVOKE ALL ON FUNCTION inventory.fifo_take(uuid, uuid, numeric, uuid, smallint, numeric) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.valuate(inventory.stock_move, text, uuid, date) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.stock_move_after() FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.serial_move_after() FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.pool_acquire(uuid, uuid, uuid, uuid, date) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.add_cost_adjustment(uuid, numeric, text, text, text, uuid, date) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.repost_pool(uuid, uuid, date) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.create_checkpoint(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION inventory.verify_pool_replay(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION inventory.pool_acquire(uuid, uuid, uuid, uuid, date),
                          inventory.add_cost_adjustment(uuid, numeric, text, text, text, uuid, date),
                          inventory.repost_pool(uuid, uuid, date), inventory.create_checkpoint(uuid),
                          inventory.verify_pool_replay(uuid) TO hk_app;

-- =====================================================================
-- ۸. inventory — نگهبان‌های پیکربندی و اسناد
-- =====================================================================

-- سیاست: v1 روش و دامنهٔ استخر را عوض نمی‌کند؛ تغییر حالت فقط از تاریخی که حرکتی پس از آن نیست.
CREATE OR REPLACE FUNCTION inventory.company_policy_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE prev inventory.company_policy; v_moves boolean;
BEGIN
  IF TG_OP IN ('UPDATE','DELETE') THEN
    SELECT EXISTS (SELECT 1 FROM inventory.stock_move s WHERE s.tenant_id = OLD.tenant_id AND s.company_id = OLD.company_id
                                                         AND s.move_date >= OLD.effective_from) INTO v_moves;
    IF v_moves AND (TG_OP = 'DELETE' OR NEW.valuation_method <> OLD.valuation_method OR NEW.inventory_mode <> OLD.inventory_mode
                    OR NEW.cost_pool_scope <> OLD.cost_pool_scope OR NEW.effective_from <> OLD.effective_from
                    OR NEW.company_id <> OLD.company_id) THEN
      PERFORM core.raise_hk('HK_INV_POLICY_LOCKED', 'policy fields are fixed once stock moves exist in its period');
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF EXISTS (SELECT 1 FROM inventory.company_policy p WHERE p.tenant_id = NEW.tenant_id AND p.company_id = NEW.company_id
                                                          AND p.effective_from > NEW.effective_from) THEN
      PERFORM core.raise_hk('HK_INV_POLICY_RETROACTIVE', 'a policy cannot be inserted before a later one');
    END IF;
    SELECT * INTO prev FROM inventory.company_policy p WHERE p.tenant_id = NEW.tenant_id AND p.company_id = NEW.company_id
     ORDER BY p.effective_from DESC LIMIT 1;
    IF FOUND AND (prev.valuation_method <> NEW.valuation_method OR prev.cost_pool_scope <> NEW.cost_pool_scope) THEN
      PERFORM core.raise_hk('HK_INV_POLICY_METHOD_CHANGE', 'changing valuation method or pool scope is a v2 procedure');
    END IF;
    IF EXISTS (SELECT 1 FROM inventory.stock_move s WHERE s.tenant_id = NEW.tenant_id AND s.company_id = NEW.company_id
                                                     AND s.move_date >= NEW.effective_from) THEN
      PERFORM core.raise_hk('HK_INV_POLICY_RETROACTIVE', 'stock moves already exist on or after effective_from');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_policy_guard ON inventory.company_policy;
CREATE TRIGGER trg_policy_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.company_policy
  FOR EACH ROW EXECUTE FUNCTION inventory.company_policy_guard();

CREATE OR REPLACE FUNCTION inventory.warehouse_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.company_id <> OLD.company_id OR NEW.code <> OLD.code
     OR ((NEW.kind <> OLD.kind OR NEW.branch_id IS DISTINCT FROM OLD.branch_id)
         AND EXISTS (SELECT 1 FROM inventory.stock_move s WHERE s.tenant_id = OLD.tenant_id AND s.warehouse_id = OLD.id)) THEN
    PERFORM core.raise_hk('HK_INV_WAREHOUSE_LOCKED', 'company and code are immutable; kind and branch are fixed after first move');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_warehouse_guard ON inventory.warehouse;
CREATE TRIGGER trg_warehouse_guard BEFORE UPDATE ON inventory.warehouse
  FOR EACH ROW EXECUTE FUNCTION inventory.warehouse_guard();

CREATE OR REPLACE FUNCTION inventory.batch_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_batch boolean; v_expiry boolean;
BEGIN
  SELECT bool_or(s.track_batch), bool_or(s.track_expiry) INTO v_batch, v_expiry FROM catalog.v_sku s WHERE s.item_id = NEW.item_id;
  IF NOT coalesce(v_batch, false) THEN
    PERFORM core.raise_hk('HK_INV_BATCH_NOT_TRACKED', 'item is not batch-tracked');
  END IF;
  IF v_expiry AND NEW.expiry_date IS NULL THEN
    PERFORM core.raise_hk('HK_INV_BATCH_EXPIRY_REQUIRED', 'expiry-tracked item needs expiry_date');
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.item_id <> OLD.item_id OR NEW.batch_no <> OLD.batch_no
       OR NEW.variant_id IS DISTINCT FROM OLD.variant_id
       OR ((NEW.expiry_date IS DISTINCT FROM OLD.expiry_date OR NEW.mfg_date IS DISTINCT FROM OLD.mfg_date)
           AND EXISTS (SELECT 1 FROM inventory.stock_move s WHERE s.tenant_id = OLD.tenant_id AND s.batch_id = OLD.id))) THEN
    PERFORM core.raise_hk('HK_INV_BATCH_LOCKED', 'batch identity is immutable; dates are fixed after first move');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_batch_guard ON inventory.batch;
CREATE TRIGGER trg_batch_guard BEFORE INSERT OR UPDATE ON inventory.batch
  FOR EACH ROW EXECUTE FUNCTION inventory.batch_guard();

-- bundle: ورودی‌ها فقط در پیش‌نویس؛ ارسال با جمع برابر؛ bundle خروجی سریال/بچ تازه نمی‌سازد.
CREATE OR REPLACE FUNCTION inventory.bundle_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_sum numeric; v_new boolean; v_serial boolean; v_nser bigint;
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_INV_BUNDLE_LOCKED', 'only draft bundles can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status <> 'draft' THEN
    PERFORM core.raise_hk('HK_INV_BUNDLE_LOCKED', 'posted/cancelled bundles are immutable');
  END IF;
  IF NEW.status = 'posted' THEN
    SELECT coalesce(sum(e.qty_base), 0), bool_or(e.serial_no IS NOT NULL OR e.new_batch_no IS NOT NULL), count(*) FILTER (WHERE e.serial_id IS NOT NULL OR e.serial_no IS NOT NULL)
      INTO v_sum, v_new, v_nser
      FROM inventory.tracking_bundle_entry e WHERE e.tenant_id = NEW.tenant_id AND e.bundle_id = NEW.id;
    SELECT s.track_serial INTO v_serial FROM catalog.v_sku s WHERE s.variant_id = NEW.variant_id;
    IF v_sum <> NEW.total_qty_base THEN
      PERFORM core.raise_hk('HK_INV_BUNDLE_QTY', format('bundle entries sum to %s, expected %s', v_sum, NEW.total_qty_base));
    END IF;
    IF v_serial AND v_nser <> NEW.total_qty_base THEN
      PERFORM core.raise_hk('HK_INV_BUNDLE_QTY', 'serial-tracked bundle needs one serial per unit');
    END IF;
    IF NEW.direction = 'out' AND coalesce(v_new, false) THEN
      PERFORM core.raise_hk('HK_INV_BUNDLE_OUT_NEW', 'outgoing bundle must reference existing serials/batches');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_bundle_guard ON inventory.tracking_bundle;
CREATE TRIGGER trg_bundle_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.tracking_bundle
  FOR EACH ROW EXECUTE FUNCTION inventory.bundle_guard();

CREATE OR REPLACE FUNCTION inventory.bundle_entry_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text; r record;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT b.status INTO v_status FROM inventory.tracking_bundle b WHERE b.tenant_id = r.tenant_id AND b.id = r.bundle_id;
  IF v_status IS DISTINCT FROM 'draft' AND v_status IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_BUNDLE_LOCKED', 'entries of a posted bundle are immutable');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_bundle_entry_guard ON inventory.tracking_bundle_entry;
CREATE TRIGGER trg_bundle_entry_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.tracking_bundle_entry
  FOR EACH ROW EXECUTE FUNCTION inventory.bundle_entry_guard();

-- سند انبار: ماشین حالت و تغییرناپذیری پس از پیش‌نویس
CREATE OR REPLACE FUNCTION inventory.stock_doc_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[]; v_allowed text[];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_INV_DOC_IMMUTABLE', 'only draft documents can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' AND NEW.origin NOT IN ('migration','offline_device','system') THEN
      PERFORM core.raise_hk('HK_INV_DOC_TRANSITION', 'documents start as draft');
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = NEW.status AND OLD.status = 'draft' THEN RETURN NEW; END IF;
  IF NEW.status <> OLD.status AND NOT ((OLD.status, NEW.status) IN (('draft','posted'),('draft','in_transit'),('in_transit','posted'),
                                       ('in_transit','cancelled'),('posted','cancelled'))) THEN
    PERFORM core.raise_hk('HK_INV_DOC_TRANSITION', format('%s → %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF OLD.status = 'draft' THEN RETURN NEW; END IF;
  v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
  v_allowed := ARRAY['status','updated_at','row_version']
            || CASE WHEN (OLD.status, NEW.status) = ('in_transit','posted')
                    THEN ARRAY['received_date','received_at','received_by','gl_receive_journal_id'] ELSE ARRAY[]::text[] END
            || CASE WHEN NEW.status = 'cancelled' THEN ARRAY['cancelled_at','cancelled_by','cancel_reason','cancel_journal_id']
                    ELSE ARRAY[]::text[] END;
  IF NOT (v_changed <@ v_allowed) THEN
    PERFORM core.raise_hk('HK_INV_DOC_IMMUTABLE', format('cannot change %s after posting', array_to_string(v_changed, ',')));
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_stock_doc_guard ON inventory.stock_doc;
CREATE TRIGGER trg_stock_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.stock_doc
  FOR EACH ROW EXECUTE FUNCTION inventory.stock_doc_guard();

-- سطر سند: فقط در پیش‌نویس؛ received_qty_base فقط در in_transit
CREATE OR REPLACE FUNCTION inventory.stock_doc_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text; r record;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT d.status INTO v_status FROM inventory.stock_doc d WHERE d.tenant_id = r.tenant_id AND d.id = r.doc_id;
  IF v_status IS NULL OR v_status = 'draft' THEN RETURN r; END IF;
  IF TG_OP = 'UPDATE' AND v_status = 'in_transit'
     AND inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW)) <@ ARRAY['received_qty_base'] THEN
    RETURN NEW;
  END IF;
  PERFORM core.raise_hk('HK_INV_DOC_IMMUTABLE', 'lines can change only while the document is a draft');
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_stock_doc_line_guard ON inventory.stock_doc_line;
CREATE TRIGGER trg_stock_doc_line_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.stock_doc_line
  FOR EACH ROW EXECUTE FUNCTION inventory.stock_doc_line_guard();

-- سند انبار هنگام ثبت/ارسال/دریافت/ابطال (deferred؛ INV-INV-29، RV-COM-03): شمارهٔ همین سند، GL موجودی همین سند با مبلغ حرکت‌ها
-- (دائمی)، و برای هر سطر حرکت‌های زندهٔ همان SKU، انبار و نوع به اندازهٔ مقدار سطر؛ ورود انتقال از خروج همان سطر.
CREATE OR REPLACE FUNCTION inventory.stock_doc_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_bad text; v_mode text;
BEGIN
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status IN ('posted','in_transit') THEN
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_INV_CANCEL_STOCK', 'every stock move of a cancelled stock document must be reversed');
    END IF;
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id, true);
    PERFORM inventory.assert_gl_link(NEW.gl_receive_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NOT (NEW.status IN ('in_transit','posted') AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM NEW.status)) THEN RETURN NULL; END IF;
  -- رویداد کهنه (ارسال و دریافت در یک تراکنش): رویداد بعدی همان سند وضعیت نهایی را می‌سنجد
  IF NOT EXISTS (SELECT 1 FROM inventory.stock_doc x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.id AND x.status = NEW.status) THEN
    RETURN NULL;
  END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'inventory.' || NEW.doc_type, NEW.id);
  IF NOT EXISTS (SELECT 1 FROM inventory.stock_doc_line l WHERE l.tenant_id = NEW.tenant_id AND l.doc_id = NEW.id) THEN
    PERFORM core.raise_hk('HK_INV_DOC_EMPTY', 'a posted stock document needs at least one line');
  END IF;
  -- GL: دائمی ← سند(های) موجودی همین سند با مبلغ حرکت‌ها؛ افتتاحیهٔ مهاجرت بی‌GL (CR-MG01)؛ ادواری ← بی‌سند
  v_mode := (inventory.policy_on(NEW.company_id, NEW.doc_date)).inventory_mode;
  IF NOT ((v_mode = 'perpetual' AND NEW.gl_status IN ('posted','not_required')) OR (v_mode = 'periodic' AND NEW.gl_status = 'not_required')) THEN
    PERFORM core.raise_hk('HK_INV_DOC_GL', format('a %s-mode stock document cannot have gl_status %s', v_mode, NEW.gl_status));
  END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id);
  PERFORM inventory.assert_gl_link(NEW.gl_receive_journal_id, 'inventory', NEW.id);
  IF v_mode = 'perpetual' AND NOT (NEW.doc_type = 'opening' AND NEW.origin = 'migration' AND NEW.gl_status = 'not_required') THEN
    PERFORM inventory.assert_stock_journals(ARRAY[NEW.gl_journal_id, NEW.gl_receive_journal_id], ARRAY[NEW.id]);
  END IF;
  -- سطر ↔ حرکت
  WITH l AS (SELECT * FROM inventory.stock_doc_line x WHERE x.tenant_id = NEW.tenant_id AND x.doc_id = NEW.id),
  e AS (
    SELECT l.id AS line_id, l.variant_id, NEW.warehouse_id AS wh,
           CASE WHEN NEW.doc_type = 'opening' THEN ARRAY['opening']
                WHEN NEW.doc_type = 'production' AND l.direction = 'out' THEN ARRAY['production_out']
                WHEN NEW.doc_type = 'production' THEN ARRAY['production_in']
                WHEN l.direction = 'out' THEN ARRAY['adjust_out','waste','consumption']
                ELSE ARRAY['adjust_in'] END AS kinds, l.qty_base AS q
      FROM l WHERE NEW.doc_type <> 'transfer'
    UNION ALL SELECT l.id, l.variant_id, NEW.warehouse_id, ARRAY['transfer_out'], l.qty_base FROM l WHERE NEW.doc_type = 'transfer'
    UNION ALL SELECT l.id, l.variant_id, coalesce(NEW.transit_warehouse_id, NEW.to_warehouse_id), ARRAY['transfer_in'], l.qty_base
                FROM l WHERE NEW.doc_type = 'transfer'
    UNION ALL SELECT l.id, l.variant_id, NEW.transit_warehouse_id, ARRAY['transfer_out'], coalesce(l.received_qty_base, l.qty_base)
                FROM l WHERE NEW.doc_type = 'transfer' AND NEW.two_step AND NEW.status = 'posted'
    UNION ALL SELECT l.id, l.variant_id, NEW.to_warehouse_id, ARRAY['transfer_in'], coalesce(l.received_qty_base, l.qty_base)
                FROM l WHERE NEW.doc_type = 'transfer' AND NEW.two_step AND NEW.status = 'posted'),
  m AS (SELECT s.* FROM inventory.stock_move s WHERE s.tenant_id = NEW.tenant_id AND s.source_doc_id = NEW.id AND s.reversal_of_move_id IS NULL)
  SELECT string_agg(x, '; ') INTO v_bad FROM (
    SELECT format('line %s %s@%s: moved %s of %s', e.line_id, array_to_string(e.kinds, '/'), e.wh,
                  coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = e.line_id AND m.variant_id = e.variant_id
                              AND m.warehouse_id = e.wh AND m.move_kind = ANY (e.kinds) AND m.company_id = NEW.company_id), 0), e.q) AS x
      FROM e
     WHERE e.q <> coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = e.line_id AND m.variant_id = e.variant_id
                              AND m.warehouse_id = e.wh AND m.move_kind = ANY (e.kinds) AND m.company_id = NEW.company_id), 0)
    UNION ALL
    SELECT format('move %s (%s) matches no line', m.id, m.move_kind) FROM m
     WHERE NOT EXISTS (SELECT 1 FROM e WHERE e.line_id = m.source_line_id AND e.variant_id = m.variant_id AND e.wh = m.warehouse_id
                         AND m.move_kind = ANY (e.kinds) AND m.company_id = NEW.company_id)
    UNION ALL
    SELECT format('transfer_in %s is not valued from its line''s transfer_out', m.id) FROM m
     WHERE m.move_kind = 'transfer_in' AND NOT EXISTS (
             SELECT 1 FROM inventory.stock_move o WHERE o.tenant_id = m.tenant_id AND o.id = m.cost_source_move_id
                AND o.source_doc_id = NEW.id AND o.source_line_id = m.source_line_id AND o.move_kind = 'transfer_out')) z;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_DOC_STOCK_LINK', 'stock moves do not match the document lines: ' || v_bad);
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_stock_doc_verify ON inventory.stock_doc;
CREATE CONSTRAINT TRIGGER trg_stock_doc_verify AFTER INSERT OR UPDATE ON inventory.stock_doc
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inventory.stock_doc_verify();

-- انبارگردانی: draft → counting → reviewing → posted؛ لغو پیش از ثبت
CREATE OR REPLACE FUNCTION inventory.count_session_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'only draft count sessions can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' THEN PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'count sessions start as draft'); END IF;
    RETURN NEW;
  END IF;
  IF OLD.status IN ('posted','cancelled') THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'posted/cancelled count sessions are immutable');
  END IF;
  IF NEW.status <> OLD.status AND NOT ((OLD.status, NEW.status) IN
       (('draft','counting'),('counting','reviewing'),('reviewing','counting'),('reviewing','posted'),
        ('draft','cancelled'),('counting','cancelled'),('reviewing','cancelled'))) THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', format('%s → %s is not allowed', OLD.status, NEW.status));
  END IF;
  IF OLD.status <> 'draft' AND (NEW.warehouse_id <> OLD.warehouse_id OR NEW.count_date <> OLD.count_date
                                OR NEW.scope <> OLD.scope OR NEW.category_id IS DISTINCT FROM OLD.category_id) THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'warehouse, date and scope are fixed once counting starts');
  END IF;
  IF NEW.status = 'posted' AND EXISTS (SELECT 1 FROM inventory.count_line l WHERE l.tenant_id = NEW.tenant_id AND l.session_id = NEW.id
                                                                        AND (l.system_qty_base IS NULL OR l.counted_qty_base IS NULL)) THEN
    PERFORM core.raise_hk('HK_INV_COUNT_INCOMPLETE', 'every line needs a system snapshot and an accepted count');
  END IF;
  IF NEW.status = 'posted' THEN
    PERFORM inventory.assert_number_link(NEW.number_issued_id, 'inventory.count', NEW.id);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_count_session_guard ON inventory.count_session;
CREATE TRIGGER trg_count_session_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.count_session
  FOR EACH ROW EXECUTE FUNCTION inventory.count_session_guard();

CREATE OR REPLACE FUNCTION inventory.count_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_status text; r record;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT s.status INTO v_status FROM inventory.count_session s WHERE s.tenant_id = r.tenant_id AND s.id = r.session_id;
  IF v_status IN ('posted','cancelled') THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'lines of a posted/cancelled count are immutable');
  END IF;
  IF TG_OP <> 'DELETE' AND v_status IN ('draft','counting') AND NEW.system_qty_base IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'system snapshot is taken only when the session moves to reviewing');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_count_line_guard ON inventory.count_line;
CREATE TRIGGER trg_count_line_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.count_line
  FOR EACH ROW EXECUTE FUNCTION inventory.count_line_guard();

CREATE OR REPLACE FUNCTION inventory.count_entry_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE s inventory.count_session; v_first uuid;
BEGIN
  SELECT cs.* INTO s FROM inventory.count_line l JOIN inventory.count_session cs ON cs.tenant_id = l.tenant_id AND cs.id = l.session_id
   WHERE l.tenant_id = NEW.tenant_id AND l.id = NEW.line_id;
  IF s.status <> 'counting' AND NOT (s.status = 'reviewing' AND NEW.round_no = 2) THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'entries are accepted only while counting (round 2 also in review)');
  END IF;
  IF NEW.round_no > s.rounds THEN
    PERFORM core.raise_hk('HK_INV_COUNT_ROUND', 'session does not have this round');
  END IF;
  IF NEW.round_no = 2 THEN
    SELECT e.counted_by INTO v_first FROM inventory.count_entry e
     WHERE e.tenant_id = NEW.tenant_id AND e.line_id = NEW.line_id AND e.round_no = 1 LIMIT 1;
    IF v_first IS NOT NULL AND v_first = NEW.counted_by THEN
      PERFORM core.raise_hk('HK_INV_COUNT_SAME_COUNTER', 'round 2 must be counted by a different person');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_count_entry_guard ON inventory.count_entry;
CREATE TRIGGER trg_count_entry_guard BEFORE INSERT ON inventory.count_entry
  FOR EACH ROW EXECUTE FUNCTION inventory.count_entry_guard();
DROP TRIGGER IF EXISTS trg_immutable ON inventory.count_entry;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON inventory.count_entry
  FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

CREATE OR REPLACE FUNCTION inventory.periodic_close_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_INV_PERIODIC_STATE', 'only draft closes can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' AND NEW.status <> 'draft' THEN
    PERFORM core.raise_hk('HK_INV_PERIODIC_STATE', 'periodic close starts as draft');
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.status <> 'draft' THEN
    IF NOT (OLD.status = 'posted' AND NEW.status = 'reversed'
            AND inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW)) <@ ARRAY['status','reversal_journal_id','updated_at','row_version']) THEN
      PERFORM core.raise_hk('HK_INV_PERIODIC_STATE', 'posted periodic close can only be reversed');
    END IF;
  END IF;
  -- حالت ادواری در تمام دوره (یک ردیف سیاست از آغاز تا پایان؛ RV-COM-08) و دوره درون سال مالی ارجاع‌شده
  IF NEW.status = 'posted' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
    IF (inventory.policy_on(NEW.company_id, NEW.period_from)).inventory_mode <> 'periodic'
       OR (inventory.policy_on(NEW.company_id, NEW.period_from)).id <> (inventory.policy_on(NEW.company_id, NEW.period_to)).id THEN
      PERFORM core.raise_hk('HK_INV_PERIODIC_MODE', 'company is not in periodic mode for the whole period');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM ledger.fiscal_year f WHERE f.tenant_id = NEW.tenant_id AND f.id = NEW.fiscal_year_id
                     AND NEW.period_from >= f.start_date AND NEW.period_to <= f.end_date) THEN
      PERFORM core.raise_hk('HK_INV_PERIODIC_PERIOD', 'the close period must lie inside its fiscal year');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_periodic_close_guard ON inventory.periodic_close;
CREATE TRIGGER trg_periodic_close_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.periodic_close
  FOR EACH ROW EXECUTE FUNCTION inventory.periodic_close_guard();

-- سطرهای بستن ادواری فقط در پیش‌نویس تغییر می‌کنند (RV-COM-07؛ تنها ورودی بخش ادواری زیردفتر)
CREATE OR REPLACE FUNCTION inventory.periodic_close_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_status text;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT c.status INTO v_status FROM inventory.periodic_close c WHERE c.tenant_id = r.tenant_id AND c.id = r.close_id;
  IF v_status IS NOT NULL AND v_status <> 'draft' THEN
    PERFORM core.raise_hk('HK_INV_PERIODIC_STATE', 'lines of a posted periodic close are immutable');
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.close_id <> OLD.close_id) THEN
    PERFORM core.raise_hk('HK_INV_PERIODIC_STATE', 'a periodic close line cannot move to another close');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_periodic_close_line_guard ON inventory.periodic_close_line;
CREATE TRIGGER trg_periodic_close_line_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.periodic_close_line
  FOR EACH ROW EXECUTE FUNCTION inventory.periodic_close_line_guard();

-- ثبت/برگشت بستن ادواری (deferred؛ RV-COM-07، RV-COM-08، RV-COM-09): Σ سطرها = سرسند؛ سند GL از همین بستن با
-- خالص حساب موجودی هر سطر = پایان − ابتدا و خالص inventory.cogs = cogs_value؛ برگشت = برگشت همان سند.
CREATE OR REPLACE FUNCTION inventory.periodic_close_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t record; v_bad text;
BEGIN
  IF NEW.status = 'reversed' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    PERFORM inventory.assert_gl_link(NEW.reversal_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  SELECT count(*) AS n, coalesce(sum(l.opening_value), 0) AS o, coalesce(sum(l.closing_value), 0) AS c
    INTO t FROM inventory.periodic_close_line l WHERE l.tenant_id = NEW.tenant_id AND l.close_id = NEW.id;
  IF t.n = 0 OR t.o <> NEW.opening_value OR t.c <> NEW.closing_value THEN
    PERFORM core.raise_hk('HK_INV_PERIODIC_LINES', format('lines sum to opening %s / closing %s, header has %s / %s',
                          t.o, t.c, NEW.opening_value, NEW.closing_value));
  END IF;
  IF NEW.basis = 'opening' THEN RETURN NULL; END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id);
  SELECT string_agg(format('%s: journal %s expected %s', x.account_id, coalesce(x.net, 0), x.expected), ', ') INTO v_bad FROM (
    SELECT l.asset_account_id AS account_id, sum(l.closing_value - l.opening_value) AS expected,
           (SELECT sum(v.debit_base - v.credit_base) FROM ledger.v_journal_line v
             WHERE v.journal_id = NEW.gl_journal_id AND v.account_id = l.asset_account_id) AS net
      FROM inventory.periodic_close_line l WHERE l.tenant_id = NEW.tenant_id AND l.close_id = NEW.id
     GROUP BY l.asset_account_id) x
   WHERE coalesce(x.net, 0) <> x.expected;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_COMMERCE_GL_AMOUNT', 'periodic close journal does not move each inventory account to its closing value: ' || v_bad);
  END IF;
  PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, jsonb_build_object('inventory.cogs', NEW.cogs_value), 0);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_periodic_close_verify ON inventory.periodic_close;
CREATE CONSTRAINT TRIGGER trg_periodic_close_verify AFTER INSERT OR UPDATE ON inventory.periodic_close
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inventory.periodic_close_verify();

CREATE OR REPLACE FUNCTION inventory.stock_exception_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status = 'resolved' OR (OLD.status = 'acknowledged' AND NEW.status = 'open') THEN
    PERFORM core.raise_hk('HK_INV_EXCEPTION_STATE', 'exceptions move forward only (open → acknowledged → resolved)');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_stock_exception_guard ON inventory.stock_exception;
CREATE TRIGGER trg_stock_exception_guard BEFORE UPDATE ON inventory.stock_exception
  FOR EACH ROW EXECUTE FUNCTION inventory.stock_exception_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['company_policy','warehouse','location','branch_default','reorder_rule','batch','tracking_bundle',
                           'stock_doc','count_session','periodic_close','stock_exception'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON inventory.%I', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON inventory.%I FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- =====================================================================
-- ۹. inventory — ویوها، زیردفتر، راستی‌آزمایی
-- =====================================================================
-- ارزش هر حرکت (Σ لایه‌ها) و بدترین وضعیت
CREATE OR REPLACE VIEW inventory.v_move_value WITH (security_invoker = true) AS
SELECT m.tenant_id, m.id AS move_id, m.company_id, m.warehouse_id, m.item_id, m.variant_id, m.batch_id, m.move_date, m.posting_seq,
       m.move_kind, m.qty_base, m.pool_id, m.source_module, m.source_doc_type, m.source_doc_id, m.source_line_id,
       coalesce(sum(l.value) FILTER (WHERE NOT l.is_derived), 0) AS fixed_value,
       coalesce(sum(l.value) FILTER (WHERE l.is_derived), 0) AS derived_value,
       coalesce(sum(l.value), 0) AS total_value,
       -- وضعیت جاری حرکت از آخرین ارزیابی (RV-COM-01)، نه بدترین لایهٔ تاریخی
       coalesce(min(c.cost_status),
                CASE WHEN bool_or(l.cost_status = 'unknown') THEN 'unknown' WHEN bool_or(l.cost_status = 'estimated') THEN 'estimated'
                     ELSE 'known' END) AS cost_status,
       m.consignment_agreement_id   -- بُعد مالکیت (D4-3؛ CSG-AT-10)؛ ستون تازه در انتها (ارتقای امن ویو)
  FROM inventory.stock_move m
  LEFT JOIN inventory.move_cost_state c ON c.tenant_id = m.tenant_id AND c.move_id = m.id
  LEFT JOIN inventory.valuation_layer l ON l.tenant_id = m.tenant_id AND l.move_id = m.id
 GROUP BY m.tenant_id, m.id;

-- کاردکس: گردش مقدار و ریالی با ماندهٔ جاری برای هر (انبار، SKU، مالکیت). ماندهٔ مقدار کالای خود فروشگاه با ماندهٔ ریالی همان
-- مالکیت هم‌دوره است (کارت کالای قانونی؛ CSG-AT-10)؛ ردیف‌های امانی کارت جدای هر قرارداد‌اند (ارزش صفر، هرگز در بهای واحد فروشگاه).
-- ستون‌ها صریح‌اند تا ستون تازهٔ v_move_value جای ستون‌های کهنه را عوض نکند (CREATE OR REPLACE روی پایگاه نسخهٔ پیشین).
CREATE OR REPLACE VIEW inventory.v_kardex WITH (security_invoker = true) AS
SELECT v.tenant_id, v.move_id, v.company_id, v.warehouse_id, v.item_id, v.variant_id, v.batch_id, v.move_date, v.posting_seq, v.move_kind,
       v.qty_base, v.pool_id, v.source_module, v.source_doc_type, v.source_doc_id, v.source_line_id, v.fixed_value, v.derived_value,
       v.total_value, v.cost_status, sum(v.qty_base) OVER w AS running_qty, sum(v.total_value) OVER w AS running_value,
       v.consignment_agreement_id, CASE WHEN v.consignment_agreement_id IS NULL THEN 'own' ELSE 'consigned_in' END AS ownership
  FROM inventory.v_move_value v
WINDOW w AS (PARTITION BY v.tenant_id, v.warehouse_id, v.variant_id, v.consignment_agreement_id ORDER BY v.move_date, v.posting_seq
             ROWS UNBOUNDED PRECEDING);

-- موجودی جاری با بهای استخر (دامنهٔ شرکت: مقدار × میانگین استخر؛ دامنهٔ انبار: ارزش دقیق استخر)
-- بُعد مالکیت (D4-3): ستون‌های تازه در انتها؛ ردیف امانی نزد ما بها و ارزش فروشگاه ندارد (INV-CSG-01؛ ارزش انتظامی در v_consigned_stock)
CREATE OR REPLACE VIEW inventory.v_stock_on_hand WITH (security_invoker = true) AS
SELECT b.tenant_id, b.company_id, b.warehouse_id, b.item_id, b.variant_id, b.batch_id, b.qty, p.id AS pool_id, p.method,
       CASE WHEN p.qty > 0 THEN round(p.value / p.qty, 12) ELSE p.last_unit_cost END AS unit_cost,
       CASE WHEN b.consignment_agreement_id IS NOT NULL THEN NULL
            WHEN p.warehouse_id IS NOT NULL AND b.batch_id IS NULL
            THEN p.value
            ELSE round(b.qty * coalesce(CASE WHEN p.qty > 0 THEN p.value / p.qty ELSE p.last_unit_cost END, 0), 4) END AS value,
       (p.dirty_from_date IS NOT NULL) AS valuation_pending,
       b.consignment_agreement_id,
       CASE WHEN b.consignment_agreement_id IS NOT NULL THEN 'consigned_in'
            WHEN w.kind = 'consignee' THEN 'consigned_out' ELSE 'own' END AS ownership
  FROM inventory.stock_balance b
  JOIN inventory.warehouse w ON w.tenant_id = b.tenant_id AND w.id = b.warehouse_id
  LEFT JOIN inventory.cost_pool p ON b.consignment_agreement_id IS NULL
                                  AND p.tenant_id = b.tenant_id AND p.company_id = b.company_id AND p.variant_id = b.variant_id
                                  AND (p.warehouse_id = b.warehouse_id OR p.warehouse_id IS NULL);

-- دسترس‌پذیری بچ برای FEFO
CREATE OR REPLACE VIEW inventory.v_batch_availability WITH (security_invoker = true) AS
SELECT b.tenant_id, b.company_id, b.warehouse_id, b.variant_id, b.batch_id, x.batch_no, x.expiry_date, x.status, b.qty
  FROM inventory.stock_balance b JOIN inventory.batch x ON x.tenant_id = b.tenant_id AND x.id = b.batch_id
 WHERE b.qty > 0;

-- پیشنهاد FEFO: بچ‌های فعال به ترتیب انقضا (نامنقضی اول، سپس بی‌انقضا) تا پوشش مقدار
CREATE OR REPLACE FUNCTION inventory.fefo_candidates(p_warehouse_id uuid, p_variant_id uuid, p_qty numeric, p_on date)
RETURNS TABLE (batch_id uuid, batch_no text, expiry_date date, available numeric, take numeric)
LANGUAGE sql STABLE AS $$
  WITH c AS (
    SELECT a.batch_id, a.batch_no, a.expiry_date, a.qty AS available,
           sum(a.qty) OVER (ORDER BY a.expiry_date NULLS LAST, a.batch_no ROWS UNBOUNDED PRECEDING) AS cum
      FROM inventory.v_batch_availability a
     WHERE a.warehouse_id = p_warehouse_id AND a.variant_id = p_variant_id AND a.status = 'active'
       AND (a.expiry_date IS NULL OR a.expiry_date >= p_on))
  SELECT c.batch_id, c.batch_no, c.expiry_date, c.available,
         least(c.available, p_qty - (c.cum - c.available)) AS take
    FROM c WHERE c.cum - c.available < p_qty
   ORDER BY c.expiry_date NULLS LAST, c.batch_no
$$;

-- قرارداد زیردفتر ledger (§۵-۱۴ بخش ۰۳): ماندهٔ موجودی به تفکیک حساب GL ثبت‌شده
CREATE OR REPLACE FUNCTION inventory.ledger_subledger_stock(p_company_id uuid, p_as_of date)
RETURNS TABLE (account_id uuid, dim_value_id uuid, currency char(3), balance_base numeric, balance_txn numeric)
LANGUAGE sql STABLE AS $$
  WITH perpetual AS (
    SELECT m.asset_account_id AS account_id, sum(l.value) AS bal
      FROM inventory.valuation_layer l
      JOIN inventory.stock_move m ON m.tenant_id = l.tenant_id AND m.id = l.move_id
     WHERE m.company_id = p_company_id AND m.asset_account_id IS NOT NULL AND l.gl_date <= p_as_of
     GROUP BY m.asset_account_id),
  periodic AS (
    SELECT cl.asset_account_id AS account_id, cl.closing_value AS bal
      FROM inventory.periodic_close c
      JOIN inventory.periodic_close_line cl ON cl.tenant_id = c.tenant_id AND cl.close_id = c.id
     WHERE c.company_id = p_company_id AND c.status = 'posted'
       AND c.period_to = (SELECT max(c2.period_to) FROM inventory.periodic_close c2
                           WHERE c2.company_id = p_company_id AND c2.status = 'posted' AND c2.period_to <= p_as_of))
  SELECT x.account_id, NULL::uuid, (SELECT co.base_currency FROM core.company co WHERE co.id = p_company_id), sum(x.bal), sum(x.bal)
    FROM (SELECT * FROM perpetual UNION ALL SELECT * FROM periodic) x
   GROUP BY x.account_id
$$;

-- سازگاری مشتق‌ها: مقدار استخر = Σ حرکت؛ ارزش استخر تمیز = Σ لایه؛ موجودی انبار = Σ حرکت
CREATE OR REPLACE FUNCTION inventory.verify_derived(p_company_id uuid)
RETURNS TABLE (object_id uuid, problem text)
LANGUAGE sql STABLE AS $$
  SELECT p.id, format('pool qty %s <> moves %s', p.qty, coalesce(m.q, 0))
    FROM inventory.cost_pool p
    LEFT JOIN (SELECT pool_id, sum(qty_base) q FROM inventory.stock_move WHERE company_id = p_company_id GROUP BY pool_id) m ON m.pool_id = p.id
   WHERE p.company_id = p_company_id AND p.qty <> coalesce(m.q, 0)
  UNION ALL
  SELECT p.id, format('clean pool value %s <> layers %s', p.value, coalesce(l.v, 0))
    FROM inventory.cost_pool p
    LEFT JOIN (SELECT pool_id, sum(value) v FROM inventory.valuation_layer WHERE company_id = p_company_id GROUP BY pool_id) l ON l.pool_id = p.id
   WHERE p.company_id = p_company_id AND p.dirty_from_date IS NULL AND p.value <> coalesce(l.v, 0)
  UNION ALL
  SELECT b.id, format('balance %s <> moves %s', b.qty, coalesce(m.q, 0))
    FROM inventory.stock_balance b
    LEFT JOIN (SELECT warehouse_id, variant_id, batch_id, consignment_agreement_id, sum(qty_base) q FROM inventory.stock_move
                WHERE company_id = p_company_id GROUP BY 1, 2, 3, 4) m
      ON m.warehouse_id = b.warehouse_id AND m.variant_id = b.variant_id AND m.batch_id IS NOT DISTINCT FROM b.batch_id
     AND m.consignment_agreement_id IS NOT DISTINCT FROM b.consignment_agreement_id
   WHERE b.company_id = p_company_id AND b.qty <> coalesce(m.q, 0)
  UNION ALL
  SELECT s.id, format('serial %s state %s disagrees with last move', s.serial_no, s.status)
    FROM inventory.serial s
    JOIN LATERAL (SELECT sm.qty_sign, sm.warehouse_id FROM inventory.serial_move sm
                   WHERE sm.tenant_id = s.tenant_id AND sm.serial_id = s.id ORDER BY sm.created_at DESC, sm.id DESC LIMIT 1) x ON true
   WHERE s.company_id = p_company_id
     AND ((x.qty_sign = 1 AND (s.status <> 'in_stock' OR s.warehouse_id <> x.warehouse_id)) OR (x.qty_sign = -1 AND s.status <> 'out'))
  UNION ALL
  SELECT m.id, 'move has no current cost state'
    FROM inventory.stock_move m
   WHERE m.company_id = p_company_id AND m.consignment_agreement_id IS NULL
     AND NOT EXISTS (SELECT 1 FROM inventory.move_cost_state c WHERE c.tenant_id = m.tenant_id AND c.move_id = m.id)
$$;

-- =====================================================================
-- ۱۰. sales — قیمت و تخفیف (موتور قاعده؛ قیمت پایه از catalog.resolve_price)
-- =====================================================================
-- مالیات یک ردیف با روش گرد کردن snapshot شده از قاعدهٔ مالیات (RC_IITP: truncate)
CREATE OR REPLACE FUNCTION sales.tax_part(p_base numeric, p_rate numeric, p_mode text, p_minor smallint) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_mode WHEN 'truncate' THEN trunc(p_base * p_rate / 100, p_minor)
                     WHEN 'half_up'  THEN round(p_base * p_rate / 100, p_minor) END
$$;

CREATE TABLE IF NOT EXISTS sales.pricing_rule (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid,
  code                 text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'),
  version              integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  name                 text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  status               text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','retired')),
  kind                 text NOT NULL CHECK (kind IN ('line_discount','price_override','tiered','invoice_discount','free_item')),
  priority             smallint NOT NULL DEFAULT 100 CHECK (priority BETWEEN 0 AND 1000),
  stack_group          text CHECK (stack_group ~ '^[a-z][a-z0-9_]{0,30}$'),
  exclusive            boolean NOT NULL DEFAULT false,
  item_id              uuid,
  variant_id           uuid,
  category_id          uuid,
  brand_id             uuid,
  posting_group_id     uuid,
  party_id             uuid,
  party_group_id       uuid,
  branch_id            uuid,
  channel              text CHECK (channel IN ('pos','invoice','online')),
  price_list_id        uuid,
  valid_from           date NOT NULL,
  valid_to             date,
  weekdays             smallint[] CHECK (weekdays <@ ARRAY[0,1,2,3,4,5,6]::smallint[] AND cardinality(weekdays) >= 1),   -- ۰ = شنبه
  time_from            time,
  time_to              time,
  min_qty              core.qty CHECK (min_qty > 0),
  min_amount           core.amount CHECK (min_amount > 0),
  currency             char(3) REFERENCES ref.currency(code),
  discount_percent     numeric(9,6) CHECK (discount_percent > 0 AND discount_percent <= 100),
  discount_amount      core.amount CHECK (discount_amount > 0),
  override_price       core.rate CHECK (override_price >= 0),
  buy_qty              core.qty CHECK (buy_qty > 0),
  free_item_id         uuid,
  free_variant_id      uuid,
  free_uom_id          uuid,
  free_qty             core.qty CHECK (free_qty > 0),
  max_discount_amount  core.amount CHECK (max_discount_amount > 0),
  requires_approval    boolean NOT NULL DEFAULT false,
  first_used_at        timestamptz,
  source_pack          text,
  source_pack_version  text,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, company_id, code, version),          -- کد هر شرکت (یا سطح مستأجر)؛ RV-COM-21
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id) REFERENCES catalog.item(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, category_id) REFERENCES catalog.item_category(tenant_id, id),
  FOREIGN KEY (tenant_id, brand_id) REFERENCES catalog.brand(tenant_id, id),
  FOREIGN KEY (tenant_id, posting_group_id) REFERENCES catalog.item_posting_group(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, party_group_id) REFERENCES parties.party_group(tenant_id, id),
  FOREIGN KEY (tenant_id, branch_id) REFERENCES core.branch(tenant_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, free_item_id, free_variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, free_item_id, free_uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT pricing_rule_window CHECK (valid_to IS NULL OR valid_to >= valid_from),
  CONSTRAINT pricing_rule_time_pair CHECK ((time_from IS NULL) = (time_to IS NULL)),
  CONSTRAINT pricing_rule_party_one CHECK (num_nonnulls(party_id, party_group_id) <= 1),
  CONSTRAINT pricing_rule_currency CHECK (num_nonnulls(discount_amount, min_amount, override_price, max_discount_amount) = 0 OR currency IS NOT NULL),
  CONSTRAINT pricing_rule_kind_shape CHECK (
       (kind = 'line_discount'    AND num_nonnulls(discount_percent, discount_amount) = 1 AND override_price IS NULL AND free_qty IS NULL)
    OR (kind = 'price_override'   AND override_price IS NOT NULL AND num_nonnulls(discount_percent, discount_amount, free_qty) = 0)
    OR (kind = 'tiered'           AND num_nonnulls(discount_percent, discount_amount, override_price, free_qty) = 0)
    OR (kind = 'invoice_discount' AND num_nonnulls(discount_percent, discount_amount) = 1 AND override_price IS NULL AND free_qty IS NULL
                                  AND num_nonnulls(item_id, variant_id, category_id, brand_id, posting_group_id) = 0)
    OR (kind = 'free_item'        AND num_nonnulls(buy_qty, free_variant_id, free_uom_id, free_qty) = 4
                                  AND num_nonnulls(discount_percent, discount_amount, override_price) = 0)),
  CONSTRAINT pricing_rule_item_scope CHECK (variant_id IS NULL OR item_id IS NOT NULL),
  CHECK ((source_pack IS NULL) = (source_pack_version IS NULL)),
  -- یک نسخهٔ فعال برای هر (شرکت یا سطح مستأجر، کد) در هر بازه (RV-COM-21: بستهٔ صنفی در هر شرکت نصب می‌شود)
  CONSTRAINT pricing_rule_one_active EXCLUDE USING gist (tenant_id WITH =,
    (coalesce(company_id, '00000000-0000-0000-0000-000000000000'::uuid)) WITH =, code WITH =,
    daterange(valid_from, valid_to, '[]') WITH &&) WHERE (status = 'active')
);
SELECT core.enable_tenant_rls('sales.pricing_rule');
CREATE INDEX IF NOT EXISTS pricing_rule_active_idx ON sales.pricing_rule (tenant_id, kind, valid_from) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS sales.pricing_rule_tier (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  rule_id           uuid NOT NULL,
  min_qty           core.qty NOT NULL CHECK (min_qty > 0),
  discount_percent  numeric(9,6) CHECK (discount_percent > 0 AND discount_percent <= 100),
  discount_amount   core.amount CHECK (discount_amount > 0),
  override_price    core.rate CHECK (override_price >= 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, rule_id, min_qty),
  FOREIGN KEY (tenant_id, rule_id) REFERENCES sales.pricing_rule(tenant_id, id) ON DELETE CASCADE,
  CHECK (num_nonnulls(discount_percent, discount_amount, override_price) = 1)
);
SELECT core.enable_tenant_rls('sales.pricing_rule_tier');

-- =====================================================================
-- ۱۱. sales — پیش‌فاکتور و سفارش
-- =====================================================================
CREATE TABLE IF NOT EXISTS sales."order" (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  branch_id             uuid NOT NULL,
  kind                  text NOT NULL CHECK (kind IN ('quotation','order')),
  status                text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','open','won','lost','expired','confirmed','closed','cancelled')),
  doc_date              date NOT NULL,
  valid_until           date,
  number_issued_id      uuid,
  doc_no                text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  customer_party_id     uuid NOT NULL,
  quotation_id          uuid,
  price_list_id         uuid,
  currency              char(3) NOT NULL REFERENCES ref.currency(code),
  exchange_rate         core.rate NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  prices_include_tax    boolean NOT NULL DEFAULT false,
  payment_term_id       uuid,
  salesperson_party_id  uuid,
  delivery_date         date,
  warehouse_id          uuid,
  gross_amount          core.amount NOT NULL DEFAULT 0 CHECK (gross_amount >= 0),
  discount_amount       core.amount NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  tax_amount            core.amount NOT NULL DEFAULT 0 CHECK (tax_amount >= 0),
  total_amount          core.amount NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
  credit_check_id       uuid,
  approval_request_id   uuid,
  approval_subject_type text GENERATED ALWAYS AS ('sales.order') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  notes                 text CHECK (notes = core.fa_normalize_text(notes)),
  custom                jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(custom) = 'object'),
  confirmed_by          uuid,
  confirmed_at          timestamptz,
  closed_at             timestamptz,
  cancel_reason         text,
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, customer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, quotation_id) REFERENCES sales."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, payment_term_id) REFERENCES parties.payment_term(tenant_id, id),
  FOREIGN KEY (tenant_id, salesperson_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT order_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, confirmed_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT order_kind_status CHECK (
       (kind = 'quotation' AND status IN ('draft','open','won','lost','expired','cancelled'))
    OR (kind = 'order'     AND status IN ('draft','confirmed','closed','cancelled'))),
  CONSTRAINT order_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL)),
  CONSTRAINT order_quotation_link CHECK (quotation_id IS NULL OR kind = 'order'),
  CONSTRAINT order_valid_until CHECK (valid_until IS NULL OR (kind = 'quotation' AND valid_until >= doc_date)),
  CONSTRAINT order_confirmed_meta CHECK (kind = 'quotation' OR (status IN ('confirmed','closed')) = (confirmed_at IS NOT NULL)
                                         OR (status = 'cancelled')),
  CONSTRAINT order_cancel_reason CHECK ((status = 'cancelled') = (cancel_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('sales."order"');
SELECT core.attach_custom_fields('sales."order"', 'sales.order');

CREATE TABLE IF NOT EXISTS sales.order_line (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  order_id              uuid NOT NULL,
  line_no               integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id               uuid NOT NULL,
  variant_id            uuid NOT NULL,
  uom_id                uuid NOT NULL,
  qty                   core.qty NOT NULL CHECK (qty > 0),
  qty_base              core.qty NOT NULL CHECK (qty_base > 0),
  unit_price            core.rate NOT NULL CHECK (unit_price >= 0),
  line_discount_amount  core.amount NOT NULL DEFAULT 0 CHECK (line_discount_amount >= 0),
  net_amount            core.amount NOT NULL CHECK (net_amount >= 0),
  tax_amount            core.amount NOT NULL DEFAULT 0 CHECK (tax_amount >= 0),
  warehouse_id          uuid,
  delivery_date         date,
  description           text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, order_id, line_no),
  FOREIGN KEY (tenant_id, order_id) REFERENCES sales."order"(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.order_line');

-- =====================================================================
-- ۱۲. sales — حوالهٔ تحویل (و رسید مرجوعی)
-- =====================================================================
CREATE TABLE IF NOT EXISTS sales.delivery (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  branch_id             uuid NOT NULL,
  direction             text NOT NULL DEFAULT 'out' CHECK (direction IN ('out','return')),
  status                text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date              date NOT NULL,
  number_issued_id      uuid,
  doc_no                text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  customer_party_id     uuid NOT NULL,
  order_id              uuid,
  original_delivery_id  uuid,
  warehouse_id          uuid NOT NULL,
  shipping_address      text CHECK (shipping_address = core.fa_normalize_text(shipping_address)),
  carrier               text CHECK (carrier = core.fa_normalize_text(carrier)),
  gl_status             text NOT NULL DEFAULT 'pending' CHECK (gl_status IN ('pending','posted','not_required','deferred')),
  gl_journal_id         uuid,
  cancel_journal_id     uuid,
  posted_by             uuid,
  posted_at             timestamptz,
  cancelled_by          uuid,
  cancelled_at          timestamptz,
  cancel_reason         text,
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, customer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, order_id) REFERENCES sales."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, original_delivery_id) REFERENCES sales.delivery(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT delivery_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CONSTRAINT delivery_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT delivery_return_link CHECK ((direction = 'return') = (original_delivery_id IS NOT NULL)),
  CONSTRAINT delivery_gl_link CHECK ((gl_status = 'posted') = (gl_journal_id IS NOT NULL)),
  CONSTRAINT delivery_gl_when_posted CHECK (status = 'draft' OR gl_status <> 'pending'),
  CONSTRAINT delivery_cancel_gl CHECK (status <> 'cancelled' OR gl_status <> 'posted' OR cancel_journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('sales.delivery');

CREATE TABLE IF NOT EXISTS sales.delivery_line (
  tenant_id         uuid NOT NULL REFERENCES core.tenant(id),
  id                uuid NOT NULL DEFAULT uuidv7(),
  delivery_id       uuid NOT NULL,
  line_no           integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  order_line_id     uuid,
  original_line_id  uuid,
  item_id           uuid NOT NULL,
  variant_id        uuid NOT NULL,
  uom_id            uuid NOT NULL,
  qty               core.qty NOT NULL CHECK (qty > 0),
  qty_base          core.qty NOT NULL CHECK (qty_base > 0),
  bundle_id         uuid,
  description       text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, delivery_id, line_no),
  FOREIGN KEY (tenant_id, delivery_id) REFERENCES sales.delivery(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, order_line_id) REFERENCES sales.order_line(tenant_id, id),
  FOREIGN KEY (tenant_id, original_line_id) REFERENCES sales.delivery_line(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.delivery_line');

-- =====================================================================
-- ۱۳. sales — فاکتور، برگشت از فروش، اصلاحی
-- =====================================================================
CREATE TABLE IF NOT EXISTS sales.gl_batch (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  branch_id        uuid NOT NULL,
  batch_date       date NOT NULL,
  source_kind      text NOT NULL CHECK (source_kind IN ('pos_shift','manual')),
  source_ref       uuid,                 -- pos.shift (FK بین‌ماژولی در جهت pos → sales ممکن نیست؛ ارجاع نرم)
  status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open','posted','cancelled')),
  gl_journal_id    uuid,                 -- سند فروش دسته (source_module='sales'): دریافتنی، درآمد، تخفیف، مالیات
  stock_journal_id uuid,                 -- سند موجودی دسته (source_module='inventory'): بهای تمام‌شده / موجودی (RV-IT2-01)
  posted_at        timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, stock_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  CHECK ((status = 'posted') = (gl_journal_id IS NOT NULL AND posted_at IS NOT NULL))
);
SELECT core.enable_tenant_rls('sales.gl_batch');

CREATE TABLE IF NOT EXISTS sales.invoice (
  tenant_id                uuid NOT NULL REFERENCES core.tenant(id),
  id                       uuid NOT NULL DEFAULT uuidv7(),
  company_id               uuid NOT NULL,
  branch_id                uuid NOT NULL,
  doc_kind                 text NOT NULL DEFAULT 'invoice' CHECK (doc_kind IN ('invoice','return','correction')),
  status                   text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date                 date NOT NULL,
  issued_at                timestamptz,
  number_issued_id         uuid,
  doc_no                   text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  number_source            text NOT NULL DEFAULT 'server' CHECK (number_source IN ('server','device')),
  device_id                uuid,
  pos_ticket_id            uuid,                  -- رسید صندوقی که شماره‌اش شمارهٔ این فاکتور است (ارجاع نرم؛ pos در L6؛ RV-IT2-06)
  original_invoice_id      uuid,                  -- ریشهٔ زنجیره (فاکتور اصلی) برای برگشت و اصلاحی
  supersedes_invoice_id    uuid,                  -- اصلاحی: نسخهٔ قبلی (اصلی یا اصلاحی قبلی)
  order_id                 uuid,
  customer_party_id        uuid NOT NULL,
  buyer_name               text CHECK (buyer_name = core.fa_normalize_text(buyer_name)),
  buyer_person_type        text CHECK (buyer_person_type IN ('natural','legal','civil_partnership','foreign_natural','foreign_legal')),
  buyer_national_id        text CHECK (buyer_national_id ~ '^[0-9]{10,12}$'),
  buyer_economic_code      text CHECK (buyer_economic_code ~ '^([0-9]{11}|[0-9]{14})$'),
  buyer_postal_code        text CHECK (buyer_postal_code ~ '^[0-9]{10}$'),
  buyer_branch_code        text CHECK (buyer_branch_code ~ '^[0-9]{4}$'),
  buyer_passport_no        text CHECK (buyer_passport_no ~ '^[A-Z0-9]{5,20}$'),
  currency                 char(3) NOT NULL REFERENCES ref.currency(code),
  currency_minor           smallint NOT NULL CHECK (currency_minor BETWEEN 0 AND 4),
  exchange_rate            core.rate NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  price_list_id            uuid,
  prices_include_tax       boolean NOT NULL DEFAULT false,
  pricing_date             date,
  settlement_method        text NOT NULL DEFAULT 'cash' CHECK (settlement_method IN ('cash','credit','mixed')),
  cash_amount              core.amount CHECK (cash_amount >= 0),
  credit_amount            core.amount CHECK (credit_amount >= 0),
  payment_term_id          uuid,
  due_date                 date,
  stock_mode               text NOT NULL DEFAULT 'immediate' CHECK (stock_mode IN ('none','immediate','via_delivery')),
  warehouse_id             uuid,
  gross_amount             core.amount NOT NULL DEFAULT 0 CHECK (gross_amount >= 0),
  line_discount_total      core.amount NOT NULL DEFAULT 0 CHECK (line_discount_total >= 0),
  invoice_discount_mode    text NOT NULL DEFAULT 'none' CHECK (invoice_discount_mode IN ('none','percent','amount')),
  invoice_discount_percent numeric(9,6) CHECK (invoice_discount_percent > 0 AND invoice_discount_percent <= 100),
  invoice_discount_amount  core.amount NOT NULL DEFAULT 0 CHECK (invoice_discount_amount >= 0),
  net_amount               core.amount NOT NULL DEFAULT 0 CHECK (net_amount >= 0),
  vat_amount               core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  other_tax_amount         core.amount NOT NULL DEFAULT 0 CHECK (other_tax_amount >= 0),
  other_levy_amount        core.amount NOT NULL DEFAULT 0 CHECK (other_levy_amount >= 0),
  total_amount             core.amount NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
  total_base               core.amount NOT NULL DEFAULT 0 CHECK (total_base >= 0),
  moadian_required         boolean NOT NULL DEFAULT false,
  moadian_type             smallint CHECK (moadian_type IN (1,2,3)),
  moadian_pattern          smallint CHECK (moadian_pattern IN (1,2,3,4,5,6,7,8,9,11,13,14)),
  moadian_extra            jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(moadian_extra) = 'object'),
  tax_snapshot             jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(tax_snapshot) = 'object'),
  tax_document_id          uuid,                  -- tax.* (FK بین‌ماژولی §۱۲)
  channel                  text NOT NULL DEFAULT 'invoice' CHECK (channel IN ('invoice','pos','online','migration')),
  source_ref               text CHECK (char_length(source_ref) <= 200),
  salesperson_party_id     uuid,
  gl_mode                  text NOT NULL DEFAULT 'per_document' CHECK (gl_mode IN ('per_document','batched','none')),
  gl_journal_id            uuid,                  -- سند فروش (source_module='sales')
  stock_journal_id         uuid,                  -- سند موجودی همین فاکتور (source_module='inventory'؛ RV-IT2-01)
  gl_batch_id              uuid,
  cancel_journal_id        uuid,
  cancel_stock_journal_id  uuid,                  -- فقط فاکتور دسته‌ای که دسته‌اش پیش‌تر ثبت شده: سند موجودی حرکت‌های برگشت
  credit_check_id          uuid,
  approval_request_id      uuid,
  approval_subject_type    text GENERATED ALWAYS AS ('sales.invoice') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  posted_by                uuid,
  posted_at                timestamptz,
  cancelled_by             uuid,
  cancelled_at             timestamptz,
  cancel_reason            text,
  notes                    text CHECK (notes = core.fa_normalize_text(notes)),
  custom                   jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(custom) = 'object'),
  created_by               uuid,
  created_at               timestamptz NOT NULL DEFAULT now(),
  updated_at               timestamptz NOT NULL DEFAULT now(),
  row_version              integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, device_id) REFERENCES core.device(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, original_invoice_id) REFERENCES sales.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, supersedes_invoice_id) REFERENCES sales.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, order_id) REFERENCES sales."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, customer_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, payment_term_id) REFERENCES parties.payment_term(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, salesperson_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, stock_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_batch_id) REFERENCES sales.gl_batch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_stock_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT invoice_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT invoice_chain_shape CHECK ((doc_kind = 'invoice') = (original_invoice_id IS NULL)
                                       AND (doc_kind = 'correction') = (supersedes_invoice_id IS NOT NULL)),
  CONSTRAINT invoice_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL
                                                           AND posted_at IS NOT NULL AND issued_at IS NOT NULL)),
  -- شمارهٔ دستگاه = شمارهٔ رسید صندوق (RV-IT2-06)، با دستگاه و رسید مبدأ. تصمیم مالک D3-6: شمارهٔ چاپ‌شده روی رسید صندوق
  -- همان شمارهٔ فاکتور در دفاتر و مؤدیان است، پس هر فاکتور کانال pos شمارهٔ سری بی‌فاصلهٔ همان دستگاه را دارد و هرگز شمارهٔ سرور
  CONSTRAINT invoice_device_number CHECK ((number_source = 'device') = (device_id IS NOT NULL)
                                          AND (number_source = 'device') = (pos_ticket_id IS NOT NULL)
                                          AND (number_source = 'device') = (channel = 'pos')),
  CONSTRAINT invoice_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT invoice_totals CHECK (net_amount = gross_amount - line_discount_total - invoice_discount_amount
                                   AND total_amount = net_amount + vat_amount + other_tax_amount + other_levy_amount),
  CONSTRAINT invoice_discount_mode_shape CHECK (
       (invoice_discount_mode = 'none'    AND invoice_discount_percent IS NULL AND invoice_discount_amount = 0)
    OR (invoice_discount_mode = 'percent' AND invoice_discount_percent IS NOT NULL)
    OR (invoice_discount_mode = 'amount'  AND invoice_discount_percent IS NULL)),
  -- مؤدیان: setm=3 ⇒ cap + insp = tbill − tvam − todam
  CONSTRAINT invoice_settlement_split CHECK ((settlement_method = 'mixed') = (cash_amount IS NOT NULL AND credit_amount IS NOT NULL)
                                             AND (settlement_method <> 'mixed'
                                                  OR cash_amount + credit_amount = total_amount - vat_amount - other_tax_amount)),
  CONSTRAINT invoice_stock_mode CHECK (stock_mode <> 'immediate' OR warehouse_id IS NOT NULL OR doc_kind = 'correction'),
  CONSTRAINT invoice_due_date CHECK (due_date IS NULL OR due_date >= doc_date),
  -- gl_mode='none': فاکتور صفر، یا تاریخچهٔ مهاجرت که GL آن از افتتاحیه/تاریخچهٔ ledger می‌آید (RV-COM-12، CR-MG15)
  CONSTRAINT invoice_gl_shape CHECK (status = 'draft'
       OR (gl_mode = 'per_document' AND gl_journal_id IS NOT NULL AND gl_batch_id IS NULL)
       OR (gl_mode = 'batched' AND gl_batch_id IS NOT NULL AND gl_journal_id IS NULL AND stock_journal_id IS NULL)
       OR (gl_mode = 'none' AND (total_amount = 0 OR channel = 'migration') AND gl_journal_id IS NULL AND gl_batch_id IS NULL
           AND stock_journal_id IS NULL)),
  CONSTRAINT invoice_cancel_gl CHECK (status <> 'cancelled' OR gl_mode <> 'per_document' OR cancel_journal_id IS NOT NULL),
  CONSTRAINT invoice_cancel_stock_gl CHECK (cancel_stock_journal_id IS NULL OR (status = 'cancelled' AND gl_mode = 'batched')),
  CONSTRAINT invoice_moadian_shape CHECK (NOT moadian_required OR status = 'draft'
                                          OR (moadian_type IS NOT NULL AND moadian_pattern IS NOT NULL AND buyer_person_type IS NOT NULL))
);
SELECT core.enable_tenant_rls('sales.invoice');
SELECT core.attach_custom_fields('sales.invoice', 'sales.invoice');
-- زنجیرهٔ اصلاحی خطی است: هر نسخه حداکثر یک اصلاحی ثبت‌شده دارد
CREATE UNIQUE INDEX IF NOT EXISTS invoice_one_correction ON sales.invoice (tenant_id, supersedes_invoice_id)
  WHERE supersedes_invoice_id IS NOT NULL AND status = 'posted';
CREATE INDEX IF NOT EXISTS invoice_customer_idx ON sales.invoice (tenant_id, company_id, customer_party_id, doc_date);
CREATE INDEX IF NOT EXISTS invoice_original_idx ON sales.invoice (tenant_id, original_invoice_id) WHERE original_invoice_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS invoice_batch_idx ON sales.invoice (tenant_id, gl_batch_id) WHERE gl_batch_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS sales.invoice_line (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL DEFAULT uuidv7(),
  invoice_id              uuid NOT NULL,
  line_no                 integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id                 uuid NOT NULL,
  variant_id              uuid NOT NULL,
  uom_id                  uuid NOT NULL,
  qty                     core.qty NOT NULL CHECK (qty > 0),                  -- am
  qty_base                core.qty NOT NULL CHECK (qty_base > 0),
  unit_price              core.rate NOT NULL CHECK (unit_price >= 0),         -- fee
  currency_minor          smallint NOT NULL CHECK (currency_minor BETWEEN 0 AND 4),
  gross_amount            core.amount NOT NULL CHECK (gross_amount >= 0),     -- prdis
  line_discount_amount    core.amount NOT NULL DEFAULT 0 CHECK (line_discount_amount >= 0),
  invoice_discount_alloc  core.amount NOT NULL DEFAULT 0 CHECK (invoice_discount_alloc >= 0),
  discount_amount         core.amount NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),   -- dis
  net_amount              core.amount NOT NULL CHECK (net_amount >= 0),       -- adis
  tax_rounding            text NOT NULL DEFAULT 'truncate' CHECK (tax_rounding IN ('truncate','half_up')),
  vat_rate                numeric(7,4) NOT NULL DEFAULT 0 CHECK (vat_rate >= 0 AND vat_rate <= 100),   -- vra
  vat_amount              core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),                   -- vam
  other_tax_code          text CHECK (other_tax_code ~ '^[A-Za-z0-9._-]{1,40}$'),                    -- odt
  other_tax_rate          numeric(7,4) NOT NULL DEFAULT 0 CHECK (other_tax_rate >= 0 AND other_tax_rate <= 100),
  other_tax_amount        core.amount NOT NULL DEFAULT 0 CHECK (other_tax_amount >= 0),             -- odam
  other_levy_code         text CHECK (other_levy_code ~ '^[A-Za-z0-9._-]{1,40}$'),                   -- olt
  other_levy_rate         numeric(7,4) NOT NULL DEFAULT 0 CHECK (other_levy_rate >= 0 AND other_levy_rate <= 100),
  other_levy_amount       core.amount NOT NULL DEFAULT 0 CHECK (other_levy_amount >= 0),            -- olam
  line_total              core.amount NOT NULL CHECK (line_total >= 0),       -- tsstam
  tax_category_code       text CHECK (tax_category_code ~ '^[a-z][a-z0-9_.]{1,63}$'),
  sstid                   text CHECK (sstid ~ '^[0-9]{13}$'),
  moadian_unit_code       text REFERENCES ref.moadian_unit(code),
  item_title              text CHECK (item_title = core.fa_normalize_text(item_title) AND char_length(item_title) BETWEEN 1 AND 400),  -- sstt
  price_source            text NOT NULL DEFAULT 'price_list' CHECK (price_source IN ('price_list','manual','rule','contract','barcode','migration')),
  line_kind               text NOT NULL DEFAULT 'goods' CHECK (line_kind IN ('goods','service_charge','installment_markup','consignment_fee')),   -- حق سرویس (CR-T07)، اضافه‌بهای اقساط (RV-X3-04)، حق‌العمل امانی (D4-3)
  pos_ticket_line_id      uuid,                 -- سطر رسید صندوق مبدأ (ارجاع نرم؛ برگشت صندوق سطر فروش را با آن می‌یابد؛ RV-X2-04)
  price_list_id           uuid,
  price_entry_id          uuid,
  original_line_id        uuid,                 -- برگشت/اصلاحی ← سطر فاکتور اصلی (ریشه)
  order_line_id           uuid,
  delivery_line_id        uuid,
  warehouse_id            uuid,
  bundle_id               uuid,
  bom_id                  uuid,                 -- کیت/دستور پخت مصرف‌شده (snapshot نسخه)
  cost_center_dim_id      uuid,
  project_dim_id          uuid,
  salesperson_party_id    uuid,
  moadian_extra           jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(moadian_extra) = 'object'),
  description             text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, line_no),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES sales.invoice(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, price_entry_id) REFERENCES catalog.price_list_item(tenant_id, id),
  FOREIGN KEY (tenant_id, original_line_id) REFERENCES sales.invoice_line(tenant_id, id),
  FOREIGN KEY (tenant_id, order_line_id) REFERENCES sales.order_line(tenant_id, id),
  FOREIGN KEY (tenant_id, delivery_line_id) REFERENCES sales.delivery_line(tenant_id, id),
  FOREIGN KEY (tenant_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id),
  FOREIGN KEY (tenant_id, bom_id) REFERENCES catalog.bom(tenant_id, id),
  FOREIGN KEY (tenant_id, cost_center_dim_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, project_dim_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, salesperson_party_id) REFERENCES parties.party(tenant_id, id),
  -- حساب سطر مؤدیان (RC_IITP): prdis = trunc(am × fee)؛ adis = prdis − dis؛ vam = trunc(adis × vra / 100)؛ tsstam = adis + vam + odam + olam
  CONSTRAINT invoice_line_gross CHECK (gross_amount = trunc(qty * unit_price, currency_minor)),
  CONSTRAINT invoice_line_discount_sum CHECK (discount_amount = line_discount_amount + invoice_discount_alloc),
  CONSTRAINT invoice_line_net CHECK (net_amount = gross_amount - discount_amount),
  CONSTRAINT invoice_line_vat CHECK (vat_amount = sales.tax_part(net_amount, vat_rate, tax_rounding, currency_minor)),
  CONSTRAINT invoice_line_other_tax CHECK (other_tax_amount = sales.tax_part(net_amount, other_tax_rate, tax_rounding, currency_minor)
                                           AND (other_tax_rate = 0 OR other_tax_code IS NOT NULL)),
  CONSTRAINT invoice_line_other_levy CHECK (other_levy_amount = sales.tax_part(net_amount, other_levy_rate, tax_rounding, currency_minor)
                                            AND (other_levy_rate = 0 OR other_levy_code IS NOT NULL)),
  CONSTRAINT invoice_line_total CHECK (line_total = net_amount + vat_amount + other_tax_amount + other_levy_amount)
);
SELECT core.enable_tenant_rls('sales.invoice_line');
ALTER TABLE sales.invoice_line ADD COLUMN IF NOT EXISTS consignment_agreement_id uuid;       -- مالکیت اعلام‌شدهٔ سطر (D4-3؛ §۲۲-ب)
CREATE INDEX IF NOT EXISTS invoice_line_original_idx ON sales.invoice_line (tenant_id, original_line_id) WHERE original_line_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS invoice_line_pos_line_uq ON sales.invoice_line (tenant_id, pos_ticket_line_id) WHERE pos_ticket_line_id IS NOT NULL;

-- ردپای تخفیف هر سطر (قطعی و قابل ممیزی؛ همان ترتیب موتور قیمت آفلاین)
CREATE TABLE IF NOT EXISTS sales.invoice_line_discount (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  line_id               uuid NOT NULL,
  seq                   smallint NOT NULL CHECK (seq BETWEEN 1 AND 50),
  source                text NOT NULL CHECK (source IN ('manual','rule','invoice','rounding','coupon')),
  pricing_rule_id       uuid,
  basis                 text NOT NULL CHECK (basis IN ('percent','amount','price_override','free_item')),
  percent               numeric(9,6) CHECK (percent > 0 AND percent <= 100),
  amount                core.amount NOT NULL CHECK (amount > 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, line_id, seq),
  FOREIGN KEY (tenant_id, line_id) REFERENCES sales.invoice_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, pricing_rule_id) REFERENCES sales.pricing_rule(tenant_id, id),
  CHECK ((source = 'rule') = (pricing_rule_id IS NOT NULL)),
  CHECK ((basis = 'percent') = (percent IS NOT NULL))
);
SELECT core.enable_tenant_rls('sales.invoice_line_discount');

-- جدول اقساط فاکتور (RV-X3-03، RV-X3-04): سرویس آن را از شرایط پرداخت (parties.payment_term_line، تقویم جلالی در لایهٔ برنامه) یا
-- طرح اقساط دستی می‌سازد؛ قسط ۱ می‌تواند پیش‌پرداخت (سررسید = تاریخ فاکتور) باشد. treasury برای هر قسط یک قلم باز با
-- source_line_key = 'inst:<seq>' ثبت می‌کند. markup_amount سهم اضافه‌بهای اقساط در همان قسط است که در سررسید از
-- sales.installment_unearned به sales.installment_income شناسایی می‌شود.
CREATE TABLE IF NOT EXISTS sales.invoice_installment (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  invoice_id     uuid NOT NULL,
  seq            smallint NOT NULL CHECK (seq BETWEEN 1 AND 360),
  due_date       date NOT NULL,
  amount         core.amount NOT NULL CHECK (amount > 0),
  markup_amount  core.amount NOT NULL DEFAULT 0 CHECK (markup_amount >= 0),
  cheque_ref     uuid,                 -- چک دریافتی همین قسط (ارجاع نرم به treasury؛ اختیاری)
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, seq),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES sales.invoice(tenant_id, id) ON DELETE CASCADE,
  CHECK (markup_amount <= amount)
);
SELECT core.enable_tenant_rls('sales.invoice_installment');

-- سهم فروشندگان از فاکتور (پورسانت)
CREATE TABLE IF NOT EXISTS sales.invoice_salesperson (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  invoice_id     uuid NOT NULL,
  party_id       uuid NOT NULL,
  share_percent  numeric(9,6) NOT NULL CHECK (share_percent > 0 AND share_percent <= 100),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, party_id),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES sales.invoice(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.invoice_salesperson');

-- =====================================================================
-- ۱۴. sales — اعتبار مشتری و پورسانت
-- =====================================================================
CREATE TABLE IF NOT EXISTS sales.credit_check (
  tenant_id                    uuid NOT NULL REFERENCES core.tenant(id),
  id                           uuid NOT NULL DEFAULT uuidv7(),
  company_id                   uuid NOT NULL,
  party_id                     uuid NOT NULL,
  doc_type                     text NOT NULL CHECK (doc_type IN ('sales.order','sales.invoice')),
  doc_id                       uuid NOT NULL,
  policy                       text NOT NULL CHECK (policy IN ('none','warn','block')),
  credit_limit                 core.amount CHECK (credit_limit >= 0),
  currency                     char(3) NOT NULL REFERENCES ref.currency(code),
  exposure_receivable          core.amount NOT NULL,
  exposure_open_orders         core.amount NOT NULL CHECK (exposure_open_orders >= 0),
  exposure_uncleared_cheques   core.amount NOT NULL CHECK (exposure_uncleared_cheques >= 0),
  -- ChequeQuery.party_exposure (RV-TP-22، CR-T19(3)): برگشتیِ بیرون از AR همیشه جزء مواجهه؛ وصول‌نشده فقط با تنظیم شخص؛
  -- چک خرج‌شدهٔ احتمالاً برگشتی فقط هشدار (جزء جمع نیست). برگشتیِ داخل AR (bounce_target=party_receivable) در exposure_receivable است
  includes_uncleared_cheques   boolean NOT NULL,                 -- snapshot «credit_includes_uncleared_cheques» شخص در لحظهٔ بررسی
  exposure_bounced_cheques     core.amount NOT NULL DEFAULT 0 CHECK (exposure_bounced_cheques >= 0),
  endorsed_contingent          core.amount NOT NULL DEFAULT 0 CHECK (endorsed_contingent >= 0),
  doc_amount                   core.amount NOT NULL CHECK (doc_amount >= 0),
  total_exposure               core.amount NOT NULL,
  result                       text NOT NULL CHECK (result IN ('ok','warn','blocked','overridden')),
  approval_request_id          uuid,
  approval_subject_type        text GENERATED ALWAYS AS ('sales.credit_override') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  override_by                  uuid,
  checked_by                   uuid,
  checked_at                   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT credit_check_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, doc_id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, override_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, checked_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT credit_check_total CHECK (total_exposure = exposure_receivable + exposure_open_orders + exposure_uncleared_cheques
                                                       + exposure_bounced_cheques + doc_amount),
  CONSTRAINT credit_check_uncleared_policy CHECK (includes_uncleared_cheques OR exposure_uncleared_cheques = 0),
  CONSTRAINT credit_check_limit CHECK (policy = 'none' OR credit_limit IS NOT NULL),
  CONSTRAINT credit_check_result CHECK (
       (result = 'ok'         AND (policy = 'none' OR total_exposure <= credit_limit))
    OR (result = 'warn'       AND policy = 'warn' AND total_exposure > credit_limit)
    OR (result = 'blocked'    AND policy = 'block' AND total_exposure > credit_limit)
    OR (result = 'overridden' AND policy = 'block' AND total_exposure > credit_limit AND override_by IS NOT NULL
        AND approval_request_id IS NOT NULL))
);
SELECT core.enable_tenant_rls('sales.credit_check');
DROP TRIGGER IF EXISTS trg_immutable ON sales.credit_check;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON sales.credit_check FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

ALTER TABLE sales."order" DROP CONSTRAINT IF EXISTS order_credit_check_fk;
ALTER TABLE sales."order" ADD CONSTRAINT order_credit_check_fk FOREIGN KEY (tenant_id, credit_check_id) REFERENCES sales.credit_check(tenant_id, id);
ALTER TABLE sales.invoice DROP CONSTRAINT IF EXISTS invoice_credit_check_fk;
ALTER TABLE sales.invoice ADD CONSTRAINT invoice_credit_check_fk FOREIGN KEY (tenant_id, credit_check_id) REFERENCES sales.credit_check(tenant_id, id);

-- اقلام باز و تسویه در زیردفتر treasury.open_item / treasury.allocation است (بخش ۰۶). sales در همان تراکنش ثبت،
-- OpenItemService.register را صدا می‌زند؛ این بخش جدول تسویهٔ جدا ندارد (یک منبع حقیقت).

-- پورسانت (مدل داده v1؛ محاسبه v2)
CREATE TABLE IF NOT EXISTS sales.commission_plan (
  tenant_id    uuid NOT NULL REFERENCES core.tenant(id),
  id           uuid NOT NULL DEFAULT uuidv7(),
  company_id   uuid NOT NULL,
  code         text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$'),
  name         text NOT NULL CHECK (name = core.fa_normalize_text(name) AND char_length(name) BETWEEN 1 AND 200),
  basis        text NOT NULL CHECK (basis IN ('net_revenue','gross_profit','collected')),
  status       text NOT NULL DEFAULT 'active' CHECK (status IN ('draft','active','retired')),
  valid_from   date NOT NULL,
  valid_to     date,
  source_pack  text,
  source_pack_version text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  row_version  integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  CHECK (valid_to IS NULL OR valid_to >= valid_from),
  CHECK ((source_pack IS NULL) = (source_pack_version IS NULL))
);
SELECT core.enable_tenant_rls('sales.commission_plan');

CREATE TABLE IF NOT EXISTS sales.commission_rule (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  plan_id       uuid NOT NULL,
  category_id   uuid,
  item_id       uuid,
  min_amount    core.amount NOT NULL DEFAULT 0 CHECK (min_amount >= 0),
  rate_percent  numeric(9,6) CHECK (rate_percent > 0 AND rate_percent <= 100),
  fixed_amount  core.amount CHECK (fixed_amount > 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, plan_id, category_id, item_id, min_amount),
  FOREIGN KEY (tenant_id, plan_id) REFERENCES sales.commission_plan(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, category_id) REFERENCES catalog.item_category(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id) REFERENCES catalog.item(tenant_id, id),
  CHECK (num_nonnulls(rate_percent, fixed_amount) = 1),
  CHECK (num_nonnulls(category_id, item_id) <= 1)
);
SELECT core.enable_tenant_rls('sales.commission_rule');

CREATE TABLE IF NOT EXISTS sales.commission_assignment (
  tenant_id   uuid NOT NULL REFERENCES core.tenant(id),
  id          uuid NOT NULL DEFAULT uuidv7(),
  plan_id     uuid NOT NULL,
  party_id    uuid NOT NULL,
  valid_from  date NOT NULL,
  valid_to    date,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, plan_id) REFERENCES sales.commission_plan(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  CHECK (valid_to IS NULL OR valid_to >= valid_from),
  CONSTRAINT commission_assignment_no_overlap EXCLUDE USING gist (tenant_id WITH =, party_id WITH =,
    daterange(valid_from, valid_to, '[]') WITH &&)
);
SELECT core.enable_tenant_rls('sales.commission_assignment');

CREATE TABLE IF NOT EXISTS sales.commission_entry (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  party_id         uuid NOT NULL,
  plan_id          uuid NOT NULL,
  invoice_id       uuid NOT NULL,
  invoice_line_id  uuid,
  entry_date       date NOT NULL,
  basis_amount     core.amount NOT NULL,
  rate_percent     numeric(9,6),
  amount           core.amount NOT NULL CHECK (amount <> 0),
  reversal_of_id   uuid,
  settled_ref      uuid,                 -- payroll/treasury (v2؛ ارجاع نرم)
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, invoice_id) REFERENCES sales.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, invoice_line_id) REFERENCES sales.invoice_line(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, plan_id) REFERENCES sales.commission_plan(tenant_id, id),
  FOREIGN KEY (tenant_id, reversal_of_id) REFERENCES sales.commission_entry(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.commission_entry');
CREATE UNIQUE INDEX IF NOT EXISTS commission_entry_one_reversal ON sales.commission_entry (tenant_id, reversal_of_id) WHERE reversal_of_id IS NOT NULL;
DROP TRIGGER IF EXISTS trg_immutable ON sales.commission_entry;
CREATE TRIGGER trg_immutable BEFORE UPDATE OR DELETE ON sales.commission_entry FOR EACH ROW EXECUTE FUNCTION core.forbid_mutation();

ALTER TABLE sales.invoice DROP CONSTRAINT IF EXISTS invoice_correction_no_stock;
ALTER TABLE sales.invoice ADD CONSTRAINT invoice_correction_no_stock CHECK (doc_kind <> 'correction' OR stock_mode = 'none');

-- =====================================================================
-- ۱۵. sales — نگهبان‌ها و راستی‌آزمایی‌ها
-- =====================================================================

-- پیوند سند با GL: سند حسابداری باید مبدأش همین سند (یا دستهٔ آن) باشد (ویوی منتشرشدهٔ ledger)
CREATE OR REPLACE FUNCTION sales.assert_gl_link(p_journal_id uuid, p_module text, p_doc_id uuid) RETURNS void
LANGUAGE sql STABLE AS $$ SELECT inventory.assert_gl_link(p_journal_id, p_module, p_doc_id, false) $$;

-- پیوند سند با شمارهٔ صادرشده (core.number_issued): همین سند و همین نوع
CREATE OR REPLACE FUNCTION sales.assert_number_link(p_number_issued_id uuid, p_doc_type text, p_doc_id uuid) RETURNS void
LANGUAGE sql STABLE AS $$ SELECT inventory.assert_number_link(p_number_issued_id, p_doc_type, p_doc_id) $$;

-- مبالغ سند GL به تفکیک کلید ثبت (journal_line.posting_key): خالص بدهکار − بستانکار ارزی پایه = مقدار مورد انتظار
-- (RV-IT2-09). p_tolerance برای سند ارزی (گرد کردن نرخ هر کلید)؛ سند ریالی دقیق است.
CREATE OR REPLACE FUNCTION inventory.assert_gl_amounts(p_journal_id uuid, p_expected jsonb, p_tolerance numeric) RETURNS void
LANGUAGE plpgsql STABLE AS $$
DECLARE k text; v_act numeric; v_bad text;
BEGIN
  FOR k IN SELECT jsonb_object_keys(p_expected) LOOP
    -- فقط از ویوی منتشرشدهٔ ledger (05:CR-C16 بند ۴؛ ستون posting_key در ledger.v_journal_line)، نه جدول داخلی
    SELECT coalesce(sum(l.debit_base - l.credit_base), 0) INTO v_act FROM ledger.v_journal_line l
     WHERE l.journal_id = p_journal_id AND l.posting_key = k;
    IF abs(v_act - (p_expected ->> k)::numeric) > p_tolerance THEN
      v_bad := concat_ws(', ', v_bad, format('%s: journal %s expected %s', k, v_act, p_expected ->> k));
    END IF;
  END LOOP;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_COMMERCE_GL_AMOUNT', 'journal amounts differ from the document: ' || v_bad);
  END IF;
END $$;

-- قاعدهٔ قیمت: پس از نخستین استفاده محتوا ثابت است (نسخهٔ تازه بسازید)؛ فقط بازنشستگی و کوتاه‌کردن بازه
CREATE OR REPLACE FUNCTION sales.pricing_rule_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.first_used_at IS NOT NULL THEN PERFORM core.raise_hk('HK_SALES_RULE_USED', 'a used pricing rule cannot be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.first_used_at IS NOT NULL THEN PERFORM core.raise_hk('HK_SALES_RULE_USED', 'first_used_at is set by posting'); END IF;
    RETURN NEW;
  END IF;
  IF OLD.first_used_at IS NOT NULL AND NEW.first_used_at IS DISTINCT FROM OLD.first_used_at THEN
    PERFORM core.raise_hk('HK_SALES_RULE_USED', 'first_used_at is write-once');
  END IF;
  IF OLD.status = 'retired' THEN PERFORM core.raise_hk('HK_SALES_RULE_USED', 'retired rules are immutable'); END IF;
  IF OLD.first_used_at IS NOT NULL OR OLD.status = 'active' THEN
    v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
    IF NOT (v_changed <@ ARRAY['status','valid_to','first_used_at','updated_at','row_version'])
       OR (NEW.status = 'draft')
       OR (NEW.valid_to IS DISTINCT FROM OLD.valid_to AND (NEW.valid_to IS NULL OR (OLD.valid_to IS NOT NULL AND NEW.valid_to > OLD.valid_to))) THEN
      PERFORM core.raise_hk('HK_SALES_RULE_USED', 'active/used rules only retire or shorten; create a new version instead');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_pricing_rule_guard ON sales.pricing_rule;
CREATE TRIGGER trg_pricing_rule_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.pricing_rule
  FOR EACH ROW EXECUTE FUNCTION sales.pricing_rule_guard();

CREATE OR REPLACE FUNCTION sales.pricing_rule_tier_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_status text; v_used timestamptz;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT p.status, p.first_used_at INTO v_status, v_used FROM sales.pricing_rule p WHERE p.tenant_id = r.tenant_id AND p.id = r.rule_id;
  IF v_status IS NOT NULL AND (v_status <> 'draft' OR v_used IS NOT NULL) THEN
    PERFORM core.raise_hk('HK_SALES_RULE_USED', 'tiers change only on draft rules');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_pricing_rule_tier_guard ON sales.pricing_rule_tier;
CREATE TRIGGER trg_pricing_rule_tier_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.pricing_rule_tier
  FOR EACH ROW EXECUTE FUNCTION sales.pricing_rule_tier_guard();

-- نگهبان عمومی سطر: والد باید پیش‌نویس باشد. TG_ARGV[0] = جدول والد، TG_ARGV[1] = ستون FK
CREATE OR REPLACE FUNCTION inventory.child_of_draft_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r jsonb; v_status text;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
  EXECUTE format('SELECT status FROM %s WHERE tenant_id = $1 AND id = $2', TG_ARGV[0])
     INTO v_status USING (r->>'tenant_id')::uuid, (r->>TG_ARGV[1])::uuid;
  IF v_status IS NOT NULL AND v_status <> 'draft' THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', format('lines of a %s document are immutable', v_status));
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;

-- پیش‌فاکتور/سفارش
CREATE OR REPLACE FUNCTION sales.order_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', 'only drafts can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', 'documents start as draft'); END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'draft' AND NEW.status = 'draft' THEN RETURN NEW; END IF;
  IF NEW.status <> OLD.status AND NOT ((OLD.kind, OLD.status, NEW.status) IN (
        ('quotation','draft','open'),('quotation','open','won'),('quotation','open','lost'),('quotation','open','expired'),
        ('quotation','open','cancelled'),('order','draft','confirmed'),('order','confirmed','closed'),('order','confirmed','cancelled'))) THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', format('%s %s → %s is not allowed', OLD.kind, OLD.status, NEW.status));
  END IF;
  IF OLD.status <> 'draft' THEN
    v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
    IF NOT (v_changed <@ ARRAY['status','closed_at','cancel_reason','notes','approval_request_id','credit_check_id','custom','updated_at','row_version']) THEN
      PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', format('cannot change %s after the document left draft', array_to_string(v_changed, ',')));
    END IF;
  END IF;
  IF NEW.kind = 'order' AND NEW.status = 'cancelled' AND (
       EXISTS (SELECT 1 FROM sales.delivery_line dl JOIN sales.order_line ol ON ol.tenant_id = dl.tenant_id AND ol.id = dl.order_line_id
                 JOIN sales.delivery d ON d.tenant_id = dl.tenant_id AND d.id = dl.delivery_id
                WHERE ol.tenant_id = NEW.tenant_id AND ol.order_id = NEW.id AND d.status = 'posted')
    OR EXISTS (SELECT 1 FROM sales.invoice_line il JOIN sales.order_line ol ON ol.tenant_id = il.tenant_id AND ol.id = il.order_line_id
                 JOIN sales.invoice i ON i.tenant_id = il.tenant_id AND i.id = il.invoice_id
                WHERE ol.tenant_id = NEW.tenant_id AND ol.order_id = NEW.id AND i.status = 'posted')) THEN
    PERFORM core.raise_hk('HK_SALES_ORDER_FULFILLED', 'an order with posted deliveries or invoices can only be closed');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_order_guard ON sales."order";
CREATE TRIGGER trg_order_guard BEFORE INSERT OR UPDATE OR DELETE ON sales."order"
  FOR EACH ROW EXECUTE FUNCTION sales.order_guard();
DROP TRIGGER IF EXISTS trg_line_guard ON sales.order_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.order_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales."order"', 'order_id');

-- نگهبان عمومی سرسند ثبت‌شدنی (حواله، فاکتور، رسید، فاکتور خرید): draft → posted → cancelled؛
-- پس از پیش‌نویس فقط ستون‌های لغو تغییر می‌کنند. TG_ARGV: ستون‌های مجاز اضافه (کاما-جدا)
CREATE OR REPLACE FUNCTION inventory.posted_doc_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[]; v_allowed text[];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', 'only drafts can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', 'documents start as draft'); END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'draft' AND NEW.status IN ('draft','posted') THEN RETURN NEW; END IF;
  IF NOT (OLD.status = 'posted' AND NEW.status IN ('posted','cancelled')) THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', format('%s → %s is not allowed', OLD.status, NEW.status));
  END IF;
  v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
  v_allowed := ARRAY['status','cancelled_at','cancelled_by','cancel_reason','cancel_journal_id','updated_at','row_version']
               || string_to_array(coalesce(TG_ARGV[0], ''), ',');
  IF NEW.status = 'posted' THEN v_allowed := ARRAY['updated_at','row_version'] || string_to_array(coalesce(TG_ARGV[0], ''), ','); END IF;
  IF NOT (v_changed <@ v_allowed) THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', format('cannot change %s on a posted document', array_to_string(v_changed, ',')));
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS trg_doc_guard ON sales.delivery;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.delivery
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON sales.delivery_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.delivery_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.delivery', 'delivery_id');

-- فاکتور: پیش‌شرط لغو (بدون برگشت/اصلاحی فعال). تسویهٔ باز را treasury.open_item رد می‌کند (open_item_cancel).
CREATE OR REPLACE FUNCTION sales.invoice_cancel_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status = 'posted' AND NEW.status = 'cancelled' THEN
    IF EXISTS (SELECT 1 FROM sales.invoice x WHERE x.tenant_id = OLD.tenant_id AND x.status = 'posted'
                 AND (x.original_invoice_id = OLD.id OR x.supersedes_invoice_id = OLD.id)) THEN
      PERFORM core.raise_hk('HK_SALES_CANCEL_HAS_DEPENDENTS', 'cancel its posted returns/corrections first');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_doc_guard ON sales.invoice;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.invoice
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('tax_document_id');
DROP TRIGGER IF EXISTS trg_invoice_cancel_guard ON sales.invoice;
CREATE TRIGGER trg_invoice_cancel_guard BEFORE UPDATE ON sales.invoice
  FOR EACH ROW EXECUTE FUNCTION sales.invoice_cancel_guard();

-- پیوند فاکتور ثبت‌شده به سند مؤدیان (RV-X3-09، 07:CR-CMP-25): FK چهارستونی 99 (fk_invoice__tax_invoice) تضمین می‌کند که
-- tax_document_id همیشه سندی با sales_invoice_id همین فاکتور است. پس از ثبت، اشاره فقط در یک حالت جابه‌جا می‌شود:
-- SalesInvoiceService.reissue_tax_document سند قبلی را withdraw و سند تازه را در همان UoW می‌سازد ← اشاره از سند withdrawn
-- (یا خالی) به سندی زنده. هیچ جابه‌جایی دیگری، پاک‌کردن اشاره، یا جابه‌جایی پس از ابطال پذیرفته نیست (HK_SALES_TAX_DOC_RELINK).
-- tax در لایهٔ پایین‌تر است ولی در ترتیب فایل‌ها پس از این فایل می‌آید؛ وضعیت سند با SQL پویا و فقط اگر tax.invoice نصب است خوانده می‌شود.
CREATE OR REPLACE FUNCTION sales.invoice_tax_doc_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_old_status text; v_new_status text;
BEGIN
  IF OLD.status = 'draft' OR NEW.tax_document_id IS NOT DISTINCT FROM OLD.tax_document_id THEN RETURN NEW; END IF;
  IF NEW.status <> 'posted' OR OLD.status <> 'posted' OR NEW.tax_document_id IS NULL THEN
    PERFORM core.raise_hk('HK_SALES_TAX_DOC_RELINK', 'a posted invoice only moves to a new tax document of its own, never clears it');
  END IF;
  IF OLD.tax_document_id IS NOT NULL THEN
    IF to_regclass('tax.invoice') IS NOT NULL THEN
      EXECUTE 'SELECT status FROM tax.invoice WHERE tenant_id = $1 AND id = $2' INTO v_old_status USING OLD.tenant_id, OLD.tax_document_id;
    END IF;
    IF v_old_status IS DISTINCT FROM 'withdrawn' THEN
      PERFORM core.raise_hk('HK_SALES_TAX_DOC_RELINK', format('tax document %s is %s; only a withdrawn tax document is replaced',
                            OLD.tax_document_id, coalesce(v_old_status, 'unknown')));
    END IF;
  END IF;
  IF to_regclass('tax.invoice') IS NOT NULL THEN
    EXECUTE 'SELECT status FROM tax.invoice WHERE tenant_id = $1 AND id = $2' INTO v_new_status USING NEW.tenant_id, NEW.tax_document_id;
    IF v_new_status = 'withdrawn' THEN
      PERFORM core.raise_hk('HK_SALES_TAX_DOC_RELINK', 'the replacement tax document is itself withdrawn');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_tax_doc_guard ON sales.invoice;
CREATE TRIGGER trg_tax_doc_guard BEFORE UPDATE OF tax_document_id ON sales.invoice
  FOR EACH ROW EXECUTE FUNCTION sales.invoice_tax_doc_guard();

-- رقم اعشار snapshot سند = رقم اعشار ارز در ref.currency؛ صورتحساب مؤدیان v1 فقط ریالی (مبالغ ریالی عدد صحیح؛ RV-COM-16)
CREATE OR REPLACE FUNCTION inventory.doc_currency_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_minor smallint;
BEGIN
  SELECT c.minor_unit INTO v_minor FROM ref.currency c WHERE c.code = NEW.currency;
  IF NEW.currency_minor IS DISTINCT FROM v_minor THEN
    PERFORM core.raise_hk('HK_COMMERCE_CURRENCY_MINOR', format('currency_minor %s does not match %s (%s)', NEW.currency_minor, NEW.currency, v_minor));
  END IF;
  IF TG_TABLE_SCHEMA = 'sales' AND (to_jsonb(NEW) ->> 'moadian_required')::boolean AND NEW.currency <> 'IRR' THEN
    PERFORM core.raise_hk('HK_SALES_MOADIAN_CURRENCY', 'v1 Moadian invoices are issued in rials (IRR); foreign-currency Moadian bodies are v2');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_currency_guard ON sales.invoice;
CREATE TRIGGER trg_currency_guard BEFORE INSERT OR UPDATE OF currency, currency_minor, moadian_required ON sales.invoice
  FOR EACH ROW EXECUTE FUNCTION inventory.doc_currency_guard();

-- سطر فاکتور: فقط در پیش‌نویس؛ رقم اعشار = سرسند؛ اجازهٔ تخفیف/تغییر قیمت از کالا
CREATE OR REPLACE FUNCTION sales.invoice_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE h sales.invoice; sku record;
BEGIN
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  SELECT * INTO h FROM sales.invoice i WHERE i.tenant_id = NEW.tenant_id AND i.id = NEW.invoice_id;
  IF NEW.currency_minor <> h.currency_minor THEN
    PERFORM core.raise_hk('HK_SALES_LINE_MINOR', 'line currency_minor must equal the invoice');
  END IF;
  -- مبلغ واحد (fee) با دقت ارز: ریال عدد صحیح است (RV-COM-16)
  IF NEW.unit_price <> trunc(NEW.unit_price, NEW.currency_minor) THEN
    PERFORM core.raise_hk('HK_SALES_UNIT_PRICE_MINOR', format('unit price %s has more decimals than %s allows', NEW.unit_price, h.currency));
  END IF;
  SELECT s.allow_discount, s.allow_price_override, s.item_type INTO sku FROM catalog.v_sku s WHERE s.variant_id = NEW.variant_id;
  IF NOT sku.allow_discount AND NEW.discount_amount > 0 THEN
    PERFORM core.raise_hk('HK_SALES_DISCOUNT_NOT_ALLOWED', 'item does not allow discounts');
  END IF;
  IF NOT sku.allow_price_override AND NEW.price_source = 'manual' THEN
    PERFORM core.raise_hk('HK_SALES_PRICE_OVERRIDE_NOT_ALLOWED', 'item does not allow manual prices');
  END IF;
  IF h.doc_kind <> 'invoice' AND NEW.original_line_id IS NULL THEN
    PERFORM core.raise_hk('HK_SALES_ORIGINAL_LINE_REQUIRED', 'return/correction lines must reference the original line');
  END IF;
  IF h.doc_kind = 'invoice' AND NEW.original_line_id IS NOT NULL THEN
    PERFORM core.raise_hk('HK_SALES_ORIGINAL_LINE_REQUIRED', 'original_line_id is only for returns/corrections');
  END IF;
  -- حق سرویس (CR-T07): سطر کالای غیرانباری (خدمت) که درآمدش در کلید sales.service_charge ثبت می‌شود
  IF NEW.line_kind = 'service_charge' AND sku.item_type = 'stock' THEN
    PERFORM core.raise_hk('HK_SALES_SERVICE_CHARGE_LINE', 'a service-charge line uses a non-stock (service) item');
  END IF;
  -- حق‌العمل امانی (D4-3؛ INV-CSG-09): سطر فاکتور حق‌العمل به امانت‌گذار = خدمت (کالای غیرانباری) زیر قرارداد حق‌العملی، در فاکتور
  -- اصلی یا اصلاحی همان فاکتور (حق‌العمل منفی برگشت مشتری پس از صدور؛ RA-05، RB-09)؛ در برگشت از فروش نه
  IF NEW.line_kind = 'consignment_fee' AND (sku.item_type = 'stock' OR h.doc_kind NOT IN ('invoice','correction')
                                            OR NOT sales.is_agency_line(NEW.consignment_agreement_id)) THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGN_FEE_LINE',
      'a consignment-fee line is a service line of an ordinary invoice (or its correction) under an agency agreement');
  END IF;
  -- مالکیت امانی فقط روی سطر کالای انباری معنا دارد (RA-02): سطر خدمت، حق سرویس یا اضافه‌بهای اقساط با برچسب قرارداد حق‌العملی
  -- درآمد و مالیات فروشگاه را بی هیچ ردیف تعهدی به واسط امانت‌گذار می‌برد
  IF NEW.consignment_agreement_id IS NOT NULL AND NEW.line_kind <> 'consignment_fee' AND (sku.item_type <> 'stock' OR NEW.line_kind <> 'goods') THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGN_LINE', 'only a goods line of a stock item carries a consignment ownership');
  END IF;
  -- سطر رسید صندوق فقط در فاکتور صندوق (RV-X2-04): برگشت صندوق سطر فروش را با همین ارجاع می‌یابد
  IF NEW.pos_ticket_line_id IS NOT NULL AND h.channel <> 'pos' THEN
    PERFORM core.raise_hk('HK_SALES_POS_LINE', 'pos_ticket_line_id is only for POS-channel invoices');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_line_guard ON sales.invoice_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.invoice_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.invoice', 'invoice_id');
DROP TRIGGER IF EXISTS trg_line_rules ON sales.invoice_line;
CREATE TRIGGER trg_line_rules BEFORE INSERT OR UPDATE ON sales.invoice_line
  FOR EACH ROW EXECUTE FUNCTION sales.invoice_line_guard();

CREATE OR REPLACE FUNCTION sales.invoice_line_child_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r jsonb; v_status text;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
  SELECT i.status INTO v_status FROM sales.invoice_line l JOIN sales.invoice i ON i.tenant_id = l.tenant_id AND i.id = l.invoice_id
   WHERE l.tenant_id = (r->>'tenant_id')::uuid AND l.id = (r->>'line_id')::uuid;
  IF v_status IS NOT NULL AND v_status <> 'draft' THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', 'discount trace of a posted invoice is immutable');
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_line_guard ON sales.invoice_line_discount;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.invoice_line_discount
  FOR EACH ROW EXECUTE FUNCTION sales.invoice_line_child_guard();
DROP TRIGGER IF EXISTS trg_line_guard ON sales.invoice_salesperson;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.invoice_salesperson
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.invoice', 'invoice_id');
DROP TRIGGER IF EXISTS trg_line_guard ON sales.invoice_installment;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.invoice_installment
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.invoice', 'invoice_id');

-- سطر جاری یک سطر اصلی (پس از آخرین اصلاحی ثبت‌شده)
CREATE OR REPLACE FUNCTION sales.current_line(p_original_line_id uuid) RETURNS sales.invoice_line
LANGUAGE plpgsql STABLE AS $$
DECLARE r sales.invoice_line;
BEGIN
  SELECT l.* INTO r FROM sales.invoice_line l JOIN sales.invoice i ON i.tenant_id = l.tenant_id AND i.id = l.invoice_id
   WHERE l.original_line_id = p_original_line_id AND i.doc_kind = 'correction' AND i.status = 'posted'
     AND NOT EXISTS (SELECT 1 FROM sales.invoice d WHERE d.tenant_id = i.tenant_id AND d.supersedes_invoice_id = i.id AND d.status = 'posted')
   LIMIT 1;
  IF NOT FOUND THEN
    SELECT l.* INTO r FROM sales.invoice_line l WHERE l.id = p_original_line_id;
  END IF;
  RETURN r;
END $$;

-- سطر یک نسخهٔ مشخص (فاکتور اصلی یا یک اصلاحی) برای یک سطر اصلی
CREATE OR REPLACE FUNCTION sales.version_line(p_invoice_id uuid, p_original_line_id uuid) RETURNS sales.invoice_line
LANGUAGE sql STABLE AS $$
  SELECT l.* FROM sales.invoice_line l
   WHERE l.invoice_id = p_invoice_id AND (l.id = p_original_line_id OR l.original_line_id = p_original_line_id)
   LIMIT 1
$$;

-- نسخهٔ جاری: سند ثبت‌شده‌ای که اصلاحی ثبت‌شده‌ای جایش را نگرفته است
CREATE OR REPLACE FUNCTION sales.is_current_version(p_invoice_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM sales.invoice i WHERE i.id = p_invoice_id AND i.status = 'posted'
                    AND NOT EXISTS (SELECT 1 FROM sales.invoice d WHERE d.tenant_id = i.tenant_id AND d.supersedes_invoice_id = i.id AND d.status = 'posted'))
$$;

-- فاکتوری که سند GL آن هنوز نیامده: عضو دستهٔ ثبت‌نشده، یا باطل‌شده پیش از ثبت دسته (از سند دسته کنار گذاشته شده)
CREATE OR REPLACE FUNCTION sales.awaits_gl_batch(p_doc_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM sales.invoice i LEFT JOIN sales.gl_batch b ON b.tenant_id = i.tenant_id AND b.id = i.gl_batch_id
                  WHERE i.id = p_doc_id AND i.gl_mode = 'batched'
                    AND (b.status IS DISTINCT FROM 'posted' OR (i.status = 'cancelled' AND i.cancel_journal_id IS NULL)))
$$;

-- مبالغ مورد انتظار سند GL فروش یک فاکتور به تفکیک کلید ثبت (خالص بدهکار − بستانکار، ارز پایه؛ ۰۵ §۵-۶؛ RV-IT2-09).
-- سطرهای موجودی و بهای تمام‌شده در سند جدای inventory می‌آیند (RV-IT2-01).
CREATE OR REPLACE FUNCTION sales.invoice_gl_expected(p_inv sales.invoice) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE r numeric := p_inv.exchange_rate; bm smallint := inventory.company_minor(p_inv.company_id); a record; b record; prev sales.invoice;
        v_res jsonb;
BEGIN
  -- سطرهای امانی مدل حق‌العملی (D4-3؛ INV-CSG-09) درآمد، تخفیف و مالیات فروشگاه نیستند: جدا می‌شوند و در sales.consignment_gl_part
  -- به حساب واسط سهم امانت‌گذار می‌روند و حق‌العمل فروشگاه همان لحظهٔ فروش درآمد می‌شود (تعهدی؛ CSG-AT-07). فاکتور حق‌العمل (سطر
  -- consignment_fee، فاکتور اصلی یا اصلاحی‌اش) درآمد تازه نمی‌سازد: حق‌العمل شناسایی‌شده را از واسط به دریافتنی امانت‌گذار می‌برد و مالیاتش
  -- را می‌افزاید؛ مبلغ آن خالص سطر است و تخفیفش تخفیف فروش نیست (RA-07)
  SELECT coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'goods'), 0) AS g,
         coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'service_charge'), 0) AS sc,
         coalesce(sum(net_amount) FILTER (WHERE line_kind = 'installment_markup'), 0) AS mk,
         coalesce(sum(round(net_amount * r, bm)) FILTER (WHERE line_kind = 'consignment_fee'), 0) AS cf,
         coalesce(sum(discount_amount) FILTER (WHERE line_kind NOT IN ('installment_markup','consignment_fee')), 0) AS d,
         coalesce(sum(vat_amount), 0) AS v,
         coalesce(sum(other_tax_amount), 0) AS ot, coalesce(sum(other_levy_amount), 0) AS ol
    INTO a FROM sales.invoice_line WHERE tenant_id = p_inv.tenant_id AND invoice_id = p_inv.id
     AND (line_kind = 'consignment_fee' OR NOT sales.is_agency_line(consignment_agreement_id));
  IF p_inv.doc_kind = 'correction' THEN
    SELECT * INTO prev FROM sales.invoice WHERE tenant_id = p_inv.tenant_id AND id = p_inv.supersedes_invoice_id;
    SELECT coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'goods'), 0) AS g,
           coalesce(sum(gross_amount) FILTER (WHERE line_kind = 'service_charge'), 0) AS sc,
           coalesce(sum(net_amount) FILTER (WHERE line_kind = 'installment_markup'), 0) AS mk,
           coalesce(sum(round(net_amount * r, bm)) FILTER (WHERE line_kind = 'consignment_fee'), 0) AS cf,
           coalesce(sum(discount_amount) FILTER (WHERE line_kind NOT IN ('installment_markup','consignment_fee')), 0) AS d,
           coalesce(sum(vat_amount), 0) AS v,
           coalesce(sum(other_tax_amount), 0) AS ot, coalesce(sum(other_levy_amount), 0) AS ol
      INTO b FROM sales.invoice_line WHERE tenant_id = prev.tenant_id AND invoice_id = prev.id
       AND (line_kind = 'consignment_fee' OR NOT sales.is_agency_line(consignment_agreement_id));
    RETURN jsonb_build_object('sales.receivable', p_inv.total_base - prev.total_base, 'sales.returns', 0,
             'sales.revenue', -round((a.g - b.g) * r, bm), 'sales.service_charge', -round((a.sc - b.sc) * r, bm),
             'sales.installment_unearned', -round((a.mk - b.mk) * r, bm), 'sales.consignment_agency_clearing', -(a.cf - b.cf),
             'sales.discount', round((a.d - b.d) * r, bm), 'tax.vat_payable', -round((a.v - b.v) * r, bm),
             'tax.other_tax_payable', -round((a.ot - b.ot) * r, bm), 'tax.levy_payable', -round((a.ol - b.ol) * r, bm));
  ELSIF p_inv.doc_kind = 'return' THEN
    v_res := jsonb_build_object('sales.receivable', -p_inv.total_base, 'sales.revenue', 0,
             'sales.returns', round(a.g * r, bm), 'sales.service_charge', round(a.sc * r, bm),
             'sales.installment_unearned', round(a.mk * r, bm),
             'sales.discount', -round(a.d * r, bm), 'tax.vat_payable', round(a.v * r, bm),
             'tax.other_tax_payable', round(a.ot * r, bm), 'tax.levy_payable', round(a.ol * r, bm));
    RETURN sales.gl_add(v_res, sales.consignment_gl_part(p_inv));
  END IF;
  v_res := jsonb_build_object('sales.receivable', p_inv.total_base, 'sales.returns', 0,
           'sales.revenue', -round(a.g * r, bm), 'sales.service_charge', -round(a.sc * r, bm),
           'sales.installment_unearned', -round(a.mk * r, bm), 'sales.consignment_agency_clearing', -a.cf,
           'sales.discount', round(a.d * r, bm), 'tax.vat_payable', -round(a.v * r, bm),
           'tax.other_tax_payable', -round(a.ot * r, bm), 'tax.levy_payable', -round(a.ol * r, bm));
  RETURN sales.gl_add(v_res, sales.consignment_gl_part(p_inv));
END $$;

-- جمع و قرینهٔ نگاشت‌های کلید ← مبلغ
CREATE OR REPLACE FUNCTION sales.gl_negate(p jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$ SELECT coalesce(jsonb_object_agg(e.key, -(e.value::numeric)), '{}'::jsonb) FROM jsonb_each_text(p) e $$;
CREATE OR REPLACE FUNCTION sales.gl_add(a jsonb, b jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(jsonb_object_agg(k, coalesce((a ->> k)::numeric, 0) + coalesce((b ->> k)::numeric, 0)), '{}'::jsonb)
    FROM (SELECT jsonb_object_keys(coalesce(a, '{}'::jsonb)) AS k UNION SELECT jsonb_object_keys(coalesce(b, '{}'::jsonb))) x
$$;

-- رواداری مبلغ GL: سند به ارز پایه دقیق؛ سند ارزی یک واحد خرد پایه برای هر کلید (گرد کردن تبدیل)
CREATE OR REPLACE FUNCTION inventory.gl_tolerance(p_company_id uuid, p_currency char(3)) RETURNS numeric
LANGUAGE sql STABLE AS $$
  SELECT CASE WHEN co.base_currency = p_currency THEN 0 ELSE power(10::numeric, -inventory.company_minor(p_company_id)) END
    FROM core.company co WHERE co.id = p_company_id
$$;

-- حرکت انبار سطرهای کالای انباری یک سند فروش/خرید: نوع، SKU، انبار و شرکت درست و جمع مقدار = مقدار سطر؛ هیچ حرکت بی‌سطر
-- (RV-COM-04). p_lines: jsonb آرایهٔ {id, variant_id, warehouse_id, qty_base, stock(bool), bom(bool)}.
CREATE OR REPLACE FUNCTION inventory.assert_doc_moves(p_doc_id uuid, p_company_id uuid, p_kind text, p_lines jsonb, p_code text)
RETURNS void
LANGUAGE plpgsql STABLE AS $$
DECLARE v_bad text;
BEGIN
  WITH l AS (SELECT (x->>'id')::uuid AS id, (x->>'variant_id')::uuid AS variant_id, (x->>'warehouse_id')::uuid AS warehouse_id,
                    (x->>'qty_base')::numeric AS qty_base, (x->>'stock')::boolean AS stock, coalesce((x->>'bom')::boolean, false) AS bom
               FROM jsonb_array_elements(p_lines) x),
       m AS (SELECT s.* FROM inventory.stock_move s
              WHERE s.source_doc_id = p_doc_id AND s.reversal_of_move_id IS NULL)
  SELECT string_agg(e, '; ') INTO v_bad FROM (
    SELECT format('line %s: moved %s of %s', l.id,
                  coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = l.id AND m.move_kind = p_kind
                              AND m.variant_id = l.variant_id AND m.warehouse_id = l.warehouse_id AND m.company_id = p_company_id), 0),
                  l.qty_base) AS e
      FROM l WHERE l.stock
       AND l.qty_base <> coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = l.id AND m.move_kind = p_kind
                                    AND m.variant_id = l.variant_id AND m.warehouse_id = l.warehouse_id AND m.company_id = p_company_id), 0)
    UNION ALL
    SELECT format('move %s (%s) matches no line of the document', m.id, m.move_kind)
      FROM m
     WHERE NOT EXISTS (SELECT 1 FROM l WHERE l.id = m.source_line_id AND m.company_id = p_company_id
                         AND ((l.stock AND m.move_kind = p_kind AND m.variant_id = l.variant_id AND m.warehouse_id = l.warehouse_id)
                              OR (NOT l.stock AND l.bom AND m.move_kind = 'backflush' AND p_kind = 'sale_issue')))) x;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk(p_code, 'stock moves do not match the document lines: ' || v_bad);
  END IF;
END $$;

-- سهم تخفیف یک برگشت (D-C16؛ 05:CR-C25): f(Qp+q) − f(Qp) با f(x) = D اگر x = Q وگرنه trunc(D·x/Q) در واحد خرد ارز؛ جدا برای
-- تخفیف سطری و سهم تخفیف فاکتوری. جمع سهم‌های همهٔ برگشت‌های یک سطر دقیقاً D است و هیچ برگشتی بیش از سهمش نمی‌گیرد. همین
-- فرمول در دستگاه صندوق (frontend/packages/pricing) و پایتون اجرا می‌شود و بردار مشترک آن tests/pricing_returns_v1.json است (T95).
CREATE OR REPLACE FUNCTION sales.return_discount_share(p_total numeric, p_sold_qty numeric, p_prev_qty numeric, p_ret_qty numeric,
                                                       p_minor smallint) RETURNS numeric
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
  SELECT CASE WHEN p_prev_qty + p_ret_qty = p_sold_qty THEN p_total ELSE trunc(p_total * (p_prev_qty + p_ret_qty) / p_sold_qty, p_minor) END
       - CASE WHEN p_prev_qty = p_sold_qty THEN p_total ELSE trunc(p_total * p_prev_qty / p_sold_qty, p_minor) END
$$;

-- راستی‌آزمایی هنگام ثبت (deferred؛ پس از درج همهٔ سطرها، تخفیف‌ها، حرکت‌ها و سند GL در همان تراکنش)
CREATE OR REPLACE FUNCTION sales.invoice_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  t record; root sales.invoice; prev sales.invoice; rl record; ol sales.invoice_line; cur sales.invoice_line; g record;
  v_sum numeric; v_bad integer; v_batch text; v_share numeric; v_tol numeric; v_bm smallint; v_lines jsonb;
  v_prev_q numeric; v_prev_ld numeric; v_prev_ia numeric; v_exp_ld numeric; v_exp_ia numeric;
BEGIN
  v_tol := inventory.gl_tolerance(NEW.company_id, NEW.currency);
  v_bm := inventory.company_minor(NEW.company_id);
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    -- ابطال: هر حرکت انبار سند برگشت خورده باشد و GL برگردد (RV-COM-02)
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_SALES_CANCEL_STOCK', 'every stock move of a cancelled invoice must be reversed');
    END IF;
    -- تعهد امانی هر حرکت برگشت‌خورده هم برگشت خورده است (D4-3؛ INV-CSG-07)
    PERFORM inventory.assert_consignment_reversals(NEW.id);
    -- فاکتور گزارش امانت‌گیر فقط همراه گزارشش باطل می‌شود (D4R-DB-11؛ INV-CSG-16؛ هر دو راستی‌آزمایی deferred‌اند)
    IF EXISTS (SELECT 1 FROM sales.consignee_report r WHERE r.tenant_id = NEW.tenant_id AND r.sales_invoice_id = NEW.id AND r.status = 'posted') THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_INVOICE', 'cancel the consignee report together with its sales invoice');
    END IF;
    IF NEW.gl_mode = 'per_document' THEN
      PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'sales', NEW.id);
      PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'sales', NEW.id, true);
      PERFORM inventory.assert_gl_link(NEW.stock_journal_id, 'inventory', NEW.id, true);
    ELSIF NEW.gl_mode = 'batched' THEN
      SELECT b.status INTO v_batch FROM sales.gl_batch b WHERE b.tenant_id = NEW.tenant_id AND b.id = NEW.gl_batch_id FOR SHARE;
      IF v_batch = 'posted' THEN
        -- دستهٔ ثبت‌شده برگشت‌پذیر نیست: فاکتور سند فروش و موجودی برگشتی خودش را می‌خواهد
        IF NEW.cancel_journal_id IS NULL THEN
          PERFORM core.raise_hk('HK_SALES_BATCH_CANCEL_GL', 'cancelling an invoice of a posted GL batch needs its own reversing journal');
        END IF;
        PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'sales', NEW.id);
        PERFORM inventory.assert_gl_amounts(NEW.cancel_journal_id, sales.gl_negate(sales.invoice_gl_expected(NEW)), v_tol);
        PERFORM inventory.assert_gl_link(NEW.cancel_stock_journal_id, 'inventory', NEW.id);
        PERFORM inventory.assert_stock_journal(NEW.cancel_stock_journal_id, ARRAY[NEW.id], true);
        PERFORM inventory.assert_gl_amounts(NEW.cancel_stock_journal_id, inventory.consignment_gl_expected(ARRAY[NEW.id], true), 0);
      ELSIF NEW.cancel_journal_id IS NOT NULL OR NEW.cancel_stock_journal_id IS NOT NULL THEN
        PERFORM core.raise_hk('HK_SALES_BATCH_CANCEL_GL', 'an invoice of an open batch is simply left out of the batch journal');
      END IF;
    END IF;
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;

  -- جمع‌های سرسند = Σ سطرها
  SELECT count(*) AS n, coalesce(sum(gross_amount), 0) AS gross, coalesce(sum(line_discount_amount), 0) AS ld,
         coalesce(sum(invoice_discount_alloc), 0) AS ia, coalesce(sum(vat_amount), 0) AS vat,
         coalesce(sum(other_tax_amount), 0) AS ot, coalesce(sum(other_levy_amount), 0) AS ol,
         coalesce(sum(line_total), 0) AS tot,
         count(*) FILTER (WHERE sstid IS NULL OR moadian_unit_code IS NULL) AS missing_moadian
    INTO t FROM sales.invoice_line WHERE tenant_id = NEW.tenant_id AND invoice_id = NEW.id;
  IF t.n = 0 THEN PERFORM core.raise_hk('HK_SALES_EMPTY', 'a posted invoice needs at least one line'); END IF;
  IF t.gross <> NEW.gross_amount OR t.ld <> NEW.line_discount_total OR t.ia <> NEW.invoice_discount_amount
     OR t.vat <> NEW.vat_amount OR t.ot <> NEW.other_tax_amount OR t.ol <> NEW.other_levy_amount OR t.tot <> NEW.total_amount
     OR NEW.total_base <> round(NEW.total_amount * NEW.exchange_rate, v_bm) THEN
    PERFORM core.raise_hk('HK_SALES_TOTALS', 'header totals must equal the sum of lines (including allocated invoice discount) and total_base its conversion');
  END IF;
  -- ردپای تخفیف = تخفیف سطر
  SELECT count(*) INTO v_bad FROM sales.invoice_line l
   WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id
     AND (l.line_discount_amount <> coalesce((SELECT sum(d.amount) FROM sales.invoice_line_discount d
                                               WHERE d.tenant_id = l.tenant_id AND d.line_id = l.id AND d.source IN ('manual','rule','coupon')), 0)
       OR l.invoice_discount_alloc <> coalesce((SELECT sum(d.amount) FROM sales.invoice_line_discount d
                                               WHERE d.tenant_id = l.tenant_id AND d.line_id = l.id AND d.source IN ('invoice','rounding')), 0));
  IF v_bad > 0 THEN PERFORM core.raise_hk('HK_SALES_DISCOUNT_TRACE', 'discount trace must explain every line discount'); END IF;
  -- سهم فروشندگان
  SELECT sum(share_percent) INTO v_share FROM sales.invoice_salesperson WHERE tenant_id = NEW.tenant_id AND invoice_id = NEW.id;
  IF v_share IS NOT NULL AND v_share <> 100 THEN PERFORM core.raise_hk('HK_SALES_SHARES', 'salesperson shares must sum to 100'); END IF;
  -- اقساط (RV-X3-03/04): Σ اقساط = کل فاکتور؛ سررسیدها نه پیش از فاکتور و غیرنزولی؛ Σ اضافه‌بها = خالص سطرهای اضافه‌بهای اقساط
  IF EXISTS (SELECT 1 FROM sales.invoice_installment x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id)
     OR EXISTS (SELECT 1 FROM sales.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id AND x.line_kind = 'installment_markup') THEN
    IF NEW.settlement_method = 'cash'
       OR (SELECT coalesce(sum(x.amount), 0) FROM sales.invoice_installment x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id) <> NEW.total_amount
       OR (SELECT coalesce(sum(x.markup_amount), 0) FROM sales.invoice_installment x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id)
          <> (SELECT coalesce(sum(x.net_amount), 0) FROM sales.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id
                AND x.line_kind = 'installment_markup')
       OR EXISTS (SELECT 1 FROM sales.invoice_installment x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id
                    AND (x.due_date < NEW.doc_date
                         OR x.due_date < (SELECT max(y.due_date) FROM sales.invoice_installment y
                                           WHERE y.tenant_id = x.tenant_id AND y.invoice_id = x.invoice_id AND y.seq < x.seq))) THEN
      PERFORM core.raise_hk('HK_SALES_INSTALLMENTS', 'installments must sum to the invoice total (and its markup lines), on non-decreasing dates from the invoice date');
    END IF;
  END IF;
  -- مؤدیان: شناسهٔ کالا و واحد هر سطر؛ خریدار نوع ۱
  IF NEW.moadian_required THEN
    IF t.missing_moadian > 0 THEN PERFORM core.raise_hk('HK_SALES_MOADIAN_FIELDS', 'every line needs sstid and moadian unit code'); END IF;
    IF NEW.moadian_type = 1 AND NOT (
         (NEW.buyer_person_type IN ('legal','civil_partnership','foreign_legal') AND NEW.buyer_economic_code IS NOT NULL)
      OR (NEW.buyer_person_type IN ('natural','foreign_natural')
          AND (NEW.buyer_economic_code IS NOT NULL OR (NEW.buyer_national_id IS NOT NULL AND NEW.buyer_postal_code IS NOT NULL)))) THEN
      PERFORM core.raise_hk('HK_SALES_MOADIAN_BUYER', 'type-1 invoice needs buyer economic code (or national id + postal code for natural persons)');
    END IF;
    IF NEW.moadian_type IN (2,3) AND NEW.settlement_method <> 'cash' THEN
      PERFORM core.raise_hk('HK_SALES_MOADIAN_SETTLEMENT', 'type-2/3 invoices are cash only');
    END IF;
  END IF;
  -- شماره: سرور ← سری sales.<نوع> همین فاکتور؛ دستگاه ← شمارهٔ رسید صندوق مبدأ از همان دستگاه (RV-IT2-06)
  IF NEW.number_source = 'device' THEN
    IF NOT EXISTS (SELECT 1 FROM core.number_issued n
                    WHERE n.id = NEW.number_issued_id AND n.status = 'used' AND n.doc_type = 'pos.ticket'
                      AND n.doc_id = NEW.pos_ticket_id AND n.device_id = NEW.device_id) THEN
      PERFORM core.raise_hk('HK_COMMERCE_NUMBER_LINK', format('device number %s was not issued by device %s to POS ticket %s',
                            NEW.number_issued_id, NEW.device_id, NEW.pos_ticket_id));
    END IF;
  ELSE
    PERFORM inventory.assert_number_link(NEW.number_issued_id, 'sales.' || NEW.doc_kind, NEW.id);
  END IF;
  -- D3-6: شمارهٔ چاپ‌شده (رسید صندوق یا فاکتور) همان شمارهٔ صادرشده است؛ doc_no دفاتر و مؤدیان چیز دیگری نیست
  IF NOT EXISTS (SELECT 1 FROM core.number_issued n WHERE n.id = NEW.number_issued_id AND n.formatted = NEW.doc_no) THEN
    PERFORM core.raise_hk('HK_COMMERCE_NUMBER_LINK', format('doc_no %s is not the issued number %s', NEW.doc_no, NEW.number_issued_id));
  END IF;
  -- GL: سند فروش (مبالغ به تفکیک کلید) و سند موجودی جدا (RV-IT2-01، RV-IT2-09)
  IF NEW.gl_mode = 'per_document' THEN
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'sales', NEW.id);
    PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, sales.invoice_gl_expected(NEW), v_tol);
    PERFORM inventory.assert_gl_link(NEW.stock_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_stock_journal(NEW.stock_journal_id, ARRAY[NEW.id]);
    -- تعهد امانی مدل خرید-فروش و ارزش انتظامی در همان سند موجودی (D4-3؛ INV-CSG-08)
    PERFORM inventory.assert_gl_amounts(NEW.stock_journal_id, inventory.consignment_gl_expected(ARRAY[NEW.id], false), 0);
  ELSIF NEW.gl_mode = 'batched' THEN
    -- FOR SHARE با UPDATE ثبت دسته تعارض دارد و وضعیت متعهدشده را دوباره می‌خواند (RV-COM-15)
    SELECT b.status INTO v_batch FROM sales.gl_batch b WHERE b.tenant_id = NEW.tenant_id AND b.id = NEW.gl_batch_id FOR SHARE;
    IF v_batch <> 'open' THEN PERFORM core.raise_hk('HK_SALES_BATCH_CLOSED', 'invoice can join only an open GL batch'); END IF;
  END IF;
  -- برگشت و اصلاحی: مرجع فاکتور اصلی ثبت‌شدهٔ همان مشتری (یا جانشین ادغام او)، همان ارز، تاریخ نه پیش‌تر
  IF NEW.doc_kind IN ('return','correction') THEN
    SELECT * INTO root FROM sales.invoice r WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.original_invoice_id;
    IF root.doc_kind <> 'invoice' OR root.status <> 'posted' OR root.currency <> NEW.currency OR NEW.doc_date < root.doc_date
       OR (root.customer_party_id <> NEW.customer_party_id
           AND NOT EXISTS (SELECT 1 FROM parties.party p WHERE p.tenant_id = NEW.tenant_id AND p.id = root.customer_party_id
                             AND p.merged_into_id = NEW.customer_party_id)) THEN
      PERFORM core.raise_hk('HK_SALES_ORIGINAL_INVOICE', 'reference must be a posted original invoice of the same customer and currency, dated earlier');
    END IF;
  END IF;
  -- برگشت از فروش (مؤدیان ins=4): همان SKU، واحد، قیمت واحد، نرخ، شناسهٔ کالا و واحد مؤدیان؛ مقدار ≤ باقی‌مانده؛ تخفیف = سهم
  -- نسبی تخفیف سطر جاری (قطع به رقم ارز؛ باقیماندهٔ آخرین برگشت؛ RV-X2-03)
  IF NEW.doc_kind = 'return' THEN
    FOR g IN SELECT x.original_line_id, sum(x.qty) AS q, sum(x.line_discount_amount) AS ld, sum(x.invoice_discount_alloc) AS ia
               FROM sales.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id GROUP BY x.original_line_id LOOP
      SELECT * INTO ol FROM sales.invoice_line o WHERE o.tenant_id = NEW.tenant_id AND o.id = g.original_line_id FOR NO KEY UPDATE;
      IF ol.invoice_id IS DISTINCT FROM root.id THEN
        PERFORM core.raise_hk('HK_SALES_RETURN_LINE', 'return line must reference a line of the original invoice with the same SKU and unit');
      END IF;
      cur := sales.current_line(ol.id);
      FOR rl IN SELECT * FROM sales.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id AND x.original_line_id = ol.id LOOP
        IF ol.variant_id <> rl.variant_id OR ol.uom_id <> rl.uom_id OR rl.line_kind <> ol.line_kind
           OR cur.sstid IS DISTINCT FROM rl.sstid OR cur.moadian_unit_code IS DISTINCT FROM rl.moadian_unit_code THEN
          PERFORM core.raise_hk('HK_SALES_RETURN_LINE', 'return line must reference a line of the original invoice with the same SKU, unit and Moadian item id');
        END IF;
        IF cur.unit_price <> rl.unit_price OR cur.vat_rate <> rl.vat_rate THEN
          PERFORM core.raise_hk('HK_SALES_RETURN_PRICE', 'return keeps the current unit price and VAT rate of the sold line');
        END IF;
      END LOOP;
      SELECT coalesce(sum(x.qty), 0), coalesce(sum(x.line_discount_amount), 0), coalesce(sum(x.invoice_discount_alloc), 0)
        INTO v_prev_q, v_prev_ld, v_prev_ia
        FROM sales.invoice_line x JOIN sales.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id
       WHERE x.tenant_id = NEW.tenant_id AND x.original_line_id = ol.id AND i.doc_kind = 'return' AND i.status = 'posted' AND i.id <> NEW.id;
      IF v_prev_q + g.q > cur.qty THEN
        PERFORM core.raise_hk('HK_SALES_RETURN_QTY', format('returned %s exceeds sold %s', v_prev_q + g.q, cur.qty));
      END IF;
      v_exp_ld := sales.return_discount_share(cur.line_discount_amount, cur.qty, v_prev_q, g.q, cur.currency_minor);
      v_exp_ia := sales.return_discount_share(cur.invoice_discount_alloc, cur.qty, v_prev_q, g.q, cur.currency_minor);
      IF g.ld <> v_exp_ld OR g.ia <> v_exp_ia THEN
        PERFORM core.raise_hk('HK_SALES_RETURN_DISCOUNT',
                              format('return discount must be the proportional share of the sold line (line %s/%s, invoice %s/%s)',
                                     g.ld, v_exp_ld, g.ia, v_exp_ia));
      END IF;
    END LOOP;
  END IF;
  -- اصلاحی (ins=2): نسخهٔ قبلی ثبت‌شده و آخرین؛ خریدار (شخص و تصویر هویتی ارسالی)، نوع، الگو، شناسهٔ کالا، واحد و نرخ ثابت؛
  -- مقدار کالای انباری ثابت (RV-COM-14)
  IF NEW.doc_kind = 'correction' THEN
    SELECT * INTO prev FROM sales.invoice p WHERE p.tenant_id = NEW.tenant_id AND p.id = NEW.supersedes_invoice_id;
    IF prev.status <> 'posted' OR coalesce(prev.original_invoice_id, prev.id) <> NEW.original_invoice_id
       OR (prev.customer_party_id <> NEW.customer_party_id
           AND NOT EXISTS (SELECT 1 FROM parties.party p WHERE p.tenant_id = NEW.tenant_id AND p.id = prev.customer_party_id
                             AND p.merged_into_id = NEW.customer_party_id))
       OR prev.moadian_type IS DISTINCT FROM NEW.moadian_type OR prev.moadian_pattern IS DISTINCT FROM NEW.moadian_pattern
       OR prev.buyer_person_type IS DISTINCT FROM NEW.buyer_person_type OR prev.buyer_economic_code IS DISTINCT FROM NEW.buyer_economic_code
       OR prev.buyer_national_id IS DISTINCT FROM NEW.buyer_national_id OR prev.buyer_postal_code IS DISTINCT FROM NEW.buyer_postal_code
       OR prev.buyer_branch_code IS DISTINCT FROM NEW.buyer_branch_code OR prev.buyer_passport_no IS DISTINCT FROM NEW.buyer_passport_no THEN
      PERFORM core.raise_hk('HK_SALES_CORRECTION_SCOPE', 'correction keeps buyer (party and identity snapshot), type and pattern of the latest posted version');
    END IF;
    FOR rl IN SELECT x.*, s.item_type FROM sales.invoice_line x JOIN catalog.v_sku s ON s.variant_id = x.variant_id
              WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id LOOP
      cur := sales.version_line(prev.id, rl.original_line_id);
      SELECT * INTO ol FROM sales.invoice_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id;
      IF ol.invoice_id <> root.id OR cur.id IS NULL OR cur.variant_id <> rl.variant_id OR cur.vat_rate <> rl.vat_rate
         OR cur.sstid IS DISTINCT FROM rl.sstid OR cur.moadian_unit_code IS DISTINCT FROM rl.moadian_unit_code
         OR cur.line_kind <> rl.line_kind OR (rl.item_type = 'stock' AND cur.qty <> rl.qty)
         OR cur.consignment_agreement_id IS DISTINCT FROM rl.consignment_agreement_id THEN
        PERFORM core.raise_hk('HK_SALES_CORRECTION_LINE',
          'correction keeps SKU, Moadian item id/unit, VAT rate and consignment ownership; quantity of stock items changes only by return');
      END IF;
    END LOOP;
  END IF;
  -- انبار (RV-COM-04): کالای انباری بدون حرکت فقط در اصلاحی و تاریخچهٔ مهاجرت؛ حرکت هر سطر با همان SKU، انبار و نوع
  SELECT jsonb_agg(jsonb_build_object('id', l.id, 'variant_id', l.variant_id, 'warehouse_id', coalesce(l.warehouse_id, NEW.warehouse_id),
                                      'qty_base', l.qty_base, 'stock', s.item_type = 'stock', 'bom', l.bom_id IS NOT NULL))
    INTO v_lines FROM sales.invoice_line l JOIN catalog.v_sku s ON s.variant_id = l.variant_id
   WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id;
  IF NEW.stock_mode = 'none' AND NEW.doc_kind <> 'correction' AND NEW.channel <> 'migration'
     AND EXISTS (SELECT 1 FROM jsonb_array_elements(v_lines) x WHERE (x->>'stock')::boolean) THEN
    PERFORM core.raise_hk('HK_SALES_STOCK_MODE', 'stock items move stock: stock_mode none is only for corrections and migrated history');
  END IF;
  IF NEW.stock_mode = 'immediate' THEN
    PERFORM inventory.assert_doc_moves(NEW.id, NEW.company_id, CASE WHEN NEW.doc_kind = 'return' THEN 'sale_return' ELSE 'sale_issue' END,
                                       v_lines, 'HK_SALES_STOCK_LINK');
    -- برگشت به بهای خروج اصلی: مبدأ بها = حرکت خروج زندهٔ سطر اصلی (اگر بود)؛ وگرنه بهای صریح (input)
    IF NEW.doc_kind = 'return' AND EXISTS (
         SELECT 1 FROM inventory.stock_move m JOIN sales.invoice_line x ON x.tenant_id = m.tenant_id AND x.id = m.source_line_id
          WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL
            AND NOT (
                  (m.valuation_rule = 'source' AND EXISTS (
                     SELECT 1 FROM inventory.stock_move o WHERE o.tenant_id = m.tenant_id AND o.id = m.cost_source_move_id
                        AND o.source_line_id = x.original_line_id AND o.move_kind = 'sale_issue'))
               OR (m.valuation_rule = 'input' AND NOT EXISTS (
                     SELECT 1 FROM inventory.stock_move o WHERE o.tenant_id = m.tenant_id AND o.source_line_id = x.original_line_id
                        AND o.move_kind = 'sale_issue' AND o.reversal_of_move_id IS NULL))
               -- کالای امانی (D4-3): بی‌بها؛ به همان قرارداد خروج سطر اصلی برمی‌گردد (سقف در sales.consignment_verify)
               OR (m.valuation_rule = 'none' AND EXISTS (
                     SELECT 1 FROM inventory.stock_move o WHERE o.tenant_id = m.tenant_id AND o.source_line_id = x.original_line_id
                        AND o.move_kind = 'sale_issue' AND o.consignment_agreement_id = m.consignment_agreement_id)))) THEN
      PERFORM core.raise_hk('HK_SALES_RETURN_COST', 'a sales return restocks at the original issue cost (cost source = the sold line''s issue move)');
    END IF;
  ELSIF NEW.stock_mode = 'via_delivery' THEN
    -- هر سطر کالای انباری از سطر حوالهٔ ثبت‌شدهٔ همین مشتری و SKU؛ جمع فاکتورشده ≤ تحویل‌شده
    FOR rl IN SELECT x.* FROM sales.invoice_line x JOIN catalog.v_sku s ON s.variant_id = x.variant_id
               WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id AND s.item_type = 'stock' LOOP
      PERFORM 1 FROM sales.delivery_line dl WHERE dl.tenant_id = rl.tenant_id AND dl.id = rl.delivery_line_id FOR NO KEY UPDATE;
      IF NOT EXISTS (SELECT 1 FROM sales.delivery_line dl JOIN sales.delivery d ON d.tenant_id = dl.tenant_id AND d.id = dl.delivery_id
                      WHERE dl.tenant_id = rl.tenant_id AND dl.id = rl.delivery_line_id AND d.status = 'posted'
                        AND d.company_id = NEW.company_id AND dl.variant_id = rl.variant_id
                        AND d.direction = CASE WHEN NEW.doc_kind = 'return' THEN 'return' ELSE 'out' END
                        AND (d.customer_party_id = NEW.customer_party_id
                             OR EXISTS (SELECT 1 FROM parties.party p WHERE p.tenant_id = d.tenant_id AND p.id = d.customer_party_id
                                          AND p.merged_into_id = NEW.customer_party_id)))
         OR (SELECT coalesce(sum(x.qty_base), 0) FROM sales.invoice_line x JOIN sales.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id
              WHERE x.tenant_id = rl.tenant_id AND x.delivery_line_id = rl.delivery_line_id AND i.status = 'posted')
            > (SELECT dl.qty_base FROM sales.delivery_line dl WHERE dl.tenant_id = rl.tenant_id AND dl.id = rl.delivery_line_id) THEN
        PERFORM core.raise_hk('HK_SALES_DELIVERY_LINK', 'via-delivery lines bill posted delivery lines of the same customer and SKU, at most once');
      END IF;
    END LOOP;
  END IF;
  -- امانی (D4-3؛ INV-CSG-06..10): سطر و حرکت امانی، ردیف تعهد هر حرکت، سقف برگشت امانی، اصلاحی
  PERFORM sales.consignment_verify(NEW);
  -- انبار امانت‌گیر (INV-CSG-15؛ CSG-AT-15، D4R-DB-10): فقط فروش گزارش‌شده به خود امانت‌گیر (فاکتور یک گزارش ثبت‌شده) و برگشت همان فاکتور
  IF EXISTS (SELECT 1 FROM inventory.stock_move m JOIN inventory.warehouse w ON w.tenant_id = m.tenant_id AND w.id = m.warehouse_id
              WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND w.kind = 'consignee'
                AND (inventory.canonical_party(w.tenant_id, w.consignee_party_id) IS DISTINCT FROM inventory.canonical_party(NEW.tenant_id, NEW.customer_party_id)
                     OR NOT EXISTS (SELECT 1 FROM sales.consignee_report r
                                     WHERE r.tenant_id = NEW.tenant_id AND r.status = 'posted'
                                       AND r.sales_invoice_id = CASE WHEN NEW.doc_kind = 'invoice' THEN NEW.id ELSE NEW.original_invoice_id END))) THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_INVOICE',
      'goods in a consignee warehouse are sold only to that consignee through a posted consignee report (or returned against its invoice)');
  END IF;
  -- فروش آفلاین فقط از کانال صندوق و همان دستگاه (RV-COM-20)
  IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                AND m.origin = 'offline_device' AND (NEW.channel <> 'pos' OR m.device_id IS DISTINCT FROM NEW.device_id)) THEN
    PERFORM core.raise_hk('HK_SALES_OFFLINE_ORIGIN', 'offline-device stock moves belong only to POS invoices of the same device');
  END IF;
  -- قفل کاربرد کالا (D-M18، RV-MD-01): فروش کالای غیرانباری (خدمت، منو) هم کالا را قفل می‌کند
  UPDATE catalog.item i SET usage_locked_at = now()
   WHERE i.tenant_id = NEW.tenant_id AND i.usage_locked_at IS NULL
     AND i.id IN (SELECT l.item_id FROM sales.invoice_line l WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_invoice_verify ON sales.invoice;
CREATE CONSTRAINT TRIGGER trg_invoice_verify AFTER INSERT OR UPDATE ON sales.invoice
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION sales.invoice_verify();

-- حواله: شماره، GL موجودی (دائمی)، حرکت انبار، سقف برگشت (RV-COM-04، RV-COM-05، RV-COM-22)
CREATE OR REPLACE FUNCTION sales.delivery_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_lines jsonb; v_mode text; rl record;
BEGIN
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_SALES_CANCEL_STOCK', 'every stock move of a cancelled delivery must be reversed');
    END IF;
    IF EXISTS (SELECT 1 FROM sales.invoice_line x JOIN sales.delivery_line dl ON dl.tenant_id = x.tenant_id AND dl.id = x.delivery_line_id
                 JOIN sales.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id
                WHERE dl.tenant_id = NEW.tenant_id AND dl.delivery_id = NEW.id AND i.status = 'posted') THEN
      PERFORM core.raise_hk('HK_SALES_CANCEL_HAS_DEPENDENTS', 'cancel the invoices of this delivery first');
    END IF;
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'sales.delivery', NEW.id);
  -- دائمی: بهای تمام‌شده هنگام تحویل شناسایی می‌شود (سند موجودی همین حواله)؛ ادواری: بی‌سند
  v_mode := (inventory.policy_on(NEW.company_id, NEW.doc_date)).inventory_mode;
  IF NOT ((v_mode = 'perpetual' AND NEW.gl_status IN ('posted','not_required')) OR (v_mode = 'periodic' AND NEW.gl_status = 'not_required')) THEN
    PERFORM core.raise_hk('HK_SALES_DELIVERY_GL', format('a %s-mode delivery cannot have gl_status %s', v_mode, NEW.gl_status));
  END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id);
  -- دائمی: سند موجودی = ارزش خروج‌ها (بی‌سند فقط اگر ارزش صفر است)
  IF v_mode = 'perpetual' THEN PERFORM inventory.assert_stock_journal(NEW.gl_journal_id, ARRAY[NEW.id]); END IF;
  -- رسید مرجوعی: هر سطر از سطر حوالهٔ اصلی همان حواله و SKU؛ جمع برگشت‌ها ≤ تحویل‌شده
  IF NEW.direction = 'return' THEN
    FOR rl IN SELECT * FROM sales.delivery_line x WHERE x.tenant_id = NEW.tenant_id AND x.delivery_id = NEW.id LOOP
      PERFORM 1 FROM sales.delivery_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id FOR NO KEY UPDATE;
      IF NOT EXISTS (SELECT 1 FROM sales.delivery_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id
                       AND o.delivery_id = NEW.original_delivery_id AND o.variant_id = rl.variant_id)
         OR (SELECT coalesce(sum(x.qty_base), 0) FROM sales.delivery_line x JOIN sales.delivery d ON d.tenant_id = x.tenant_id AND d.id = x.delivery_id
              WHERE x.tenant_id = rl.tenant_id AND x.original_line_id = rl.original_line_id AND d.status = 'posted' AND d.direction = 'return')
            > (SELECT o.qty_base FROM sales.delivery_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id) THEN
        PERFORM core.raise_hk('HK_SALES_RETURN_QTY', 'a return delivery references lines of its original delivery and cannot exceed them');
      END IF;
    END LOOP;
    IF NOT EXISTS (SELECT 1 FROM sales.delivery o WHERE o.tenant_id = NEW.tenant_id AND o.id = NEW.original_delivery_id
                     AND o.status = 'posted' AND o.direction = 'out' AND o.customer_party_id = NEW.customer_party_id) THEN
      PERFORM core.raise_hk('HK_SALES_ORIGINAL_INVOICE', 'a return delivery references a posted delivery of the same customer');
    END IF;
  END IF;
  SELECT jsonb_agg(jsonb_build_object('id', l.id, 'variant_id', l.variant_id, 'warehouse_id', NEW.warehouse_id, 'qty_base', l.qty_base,
                                      'stock', true))
    INTO v_lines FROM sales.delivery_line l WHERE l.tenant_id = NEW.tenant_id AND l.delivery_id = NEW.id;
  IF v_lines IS NULL THEN
    PERFORM core.raise_hk('HK_SALES_STOCK_LINK', 'each delivery line needs stock moves of the same quantity');
  END IF;
  PERFORM inventory.assert_doc_moves(NEW.id, NEW.company_id, CASE WHEN NEW.direction = 'return' THEN 'sale_return' ELSE 'sale_issue' END,
                                     v_lines, 'HK_SALES_STOCK_LINK');
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_delivery_verify ON sales.delivery;
CREATE CONSTRAINT TRIGGER trg_delivery_verify AFTER INSERT OR UPDATE ON sales.delivery
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION sales.delivery_verify();

CREATE OR REPLACE FUNCTION sales.gl_batch_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'open' OR EXISTS (SELECT 1 FROM sales.invoice i WHERE i.tenant_id = OLD.tenant_id AND i.gl_batch_id = OLD.id) THEN
      PERFORM core.raise_hk('HK_SALES_BATCH_CLOSED', 'only empty open batches can be deleted');
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status <> 'open' THEN PERFORM core.raise_hk('HK_SALES_BATCH_CLOSED', 'posted/cancelled batches are immutable'); END IF;
  IF NEW.status = 'cancelled' AND EXISTS (SELECT 1 FROM sales.invoice i WHERE i.tenant_id = OLD.tenant_id AND i.gl_batch_id = OLD.id
                                            AND i.status <> 'cancelled') THEN
    PERFORM core.raise_hk('HK_SALES_BATCH_CLOSED', 'a batch with live invoices cannot be cancelled; post it');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_gl_batch_guard ON sales.gl_batch;
CREATE TRIGGER trg_gl_batch_guard BEFORE UPDATE OR DELETE ON sales.gl_batch
  FOR EACH ROW EXECUTE FUNCTION sales.gl_batch_guard();

-- ثبت دسته (deferred؛ RV-COM-15): سند فروش دسته = Σ مبالغ فاکتورهای ثبت‌شدهٔ عضو (هر کلید)، سند موجودی = ارزش حرکت‌های آن‌ها.
-- فاکتوری که هم‌زمان به دسته می‌پیوندد یا پیش از این بررسی متعهد شده (و در Σ می‌آید) یا روی FOR SHARE منتظر می‌ماند و رد می‌شود.
CREATE OR REPLACE FUNCTION sales.gl_batch_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_exp jsonb := '{}'::jsonb; v_ids uuid[]; i sales.invoice; v_tol numeric := 0;
BEGIN
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'sales', NEW.id);
  FOR i IN SELECT * FROM sales.invoice x WHERE x.tenant_id = NEW.tenant_id AND x.gl_batch_id = NEW.id AND x.status = 'posted' LOOP
    v_exp := sales.gl_add(v_exp, sales.invoice_gl_expected(i));
    v_ids := v_ids || i.id;
    v_tol := greatest(v_tol, inventory.gl_tolerance(i.company_id, i.currency));
  END LOOP;
  PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, v_exp, v_tol * greatest(cardinality(v_ids), 1));
  PERFORM inventory.assert_gl_link(NEW.stock_journal_id, 'inventory', NEW.id);
  PERFORM inventory.assert_stock_journal(NEW.stock_journal_id, coalesce(v_ids, '{}'::uuid[]));
  -- تعهد امانی و ارزش انتظامی فاکتورهای عضو در سند موجودی دسته (D4-3؛ INV-CSG-08)
  PERFORM inventory.assert_gl_amounts(NEW.stock_journal_id, inventory.consignment_gl_expected(coalesce(v_ids, '{}'::uuid[]), false), 0);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_gl_batch_verify ON sales.gl_batch;
CREATE CONSTRAINT TRIGGER trg_gl_batch_verify AFTER INSERT OR UPDATE ON sales.gl_batch
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION sales.gl_batch_verify();

CREATE OR REPLACE FUNCTION sales.commission_entry_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE o sales.commission_entry;
BEGIN
  IF NEW.reversal_of_id IS NOT NULL THEN
    SELECT * INTO o FROM sales.commission_entry e WHERE e.tenant_id = NEW.tenant_id AND e.id = NEW.reversal_of_id;
    IF o.reversal_of_id IS NOT NULL OR o.amount <> -NEW.amount OR o.party_id <> NEW.party_id OR o.invoice_id <> NEW.invoice_id THEN
      PERFORM core.raise_hk('HK_SALES_COMMISSION_REVERSAL', 'reversal must mirror the original commission entry');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_commission_entry_guard ON sales.commission_entry;
CREATE TRIGGER trg_commission_entry_guard BEFORE INSERT ON sales.commission_entry
  FOR EACH ROW EXECUTE FUNCTION sales.commission_entry_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['pricing_rule','"order"','delivery','invoice','gl_batch','commission_plan'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON sales.%s', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON sales.%s FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- =====================================================================
-- ۱۶. sales — ویوهای منتشرشده
-- =====================================================================
-- مبلغ نسخهٔ جاری هر فاکتور اصلی (اصلی یا آخرین اصلاحی ثبت‌شده) — مبنای قلم باز treasury و پیش‌نمایش مؤدیان
CREATE OR REPLACE VIEW sales.v_invoice_current WITH (security_invoker = true) AS
SELECT i.tenant_id, i.company_id, i.id AS invoice_id, i.doc_no, i.doc_date, i.due_date, i.customer_party_id, i.currency,
       coalesce(c.id, i.id) AS current_version_id, coalesce(c.total_amount, i.total_amount) AS current_total,
       coalesce(c.vat_amount, i.vat_amount) AS current_vat
  FROM sales.invoice i
  LEFT JOIN LATERAL (
    SELECT x.id, x.total_amount, x.vat_amount FROM sales.invoice x
     WHERE x.tenant_id = i.tenant_id AND x.original_invoice_id = i.id AND x.doc_kind = 'correction' AND x.status = 'posted'
       AND NOT EXISTS (SELECT 1 FROM sales.invoice d WHERE d.tenant_id = x.tenant_id AND d.supersedes_invoice_id = x.id AND d.status = 'posted')
     LIMIT 1) c ON true
 WHERE i.doc_kind = 'invoice' AND i.status = 'posted';

-- مقدار قابل برگشت هر سطر فروش
CREATE OR REPLACE VIEW sales.v_line_returnable WITH (security_invoker = true) AS
SELECT l.tenant_id, l.invoice_id, l.id AS line_id, l.variant_id, l.qty AS sold_qty,
       coalesce((SELECT sum(x.qty) FROM sales.invoice_line x JOIN sales.invoice r ON r.tenant_id = x.tenant_id AND r.id = x.invoice_id
                  WHERE x.tenant_id = l.tenant_id AND x.original_line_id = l.id AND r.doc_kind = 'return' AND r.status = 'posted'), 0) AS returned_qty
  FROM sales.invoice_line l JOIN sales.invoice i ON i.tenant_id = l.tenant_id AND i.id = l.invoice_id
 WHERE i.doc_kind = 'invoice' AND i.status = 'posted';

-- پیشرفت سفارش: سفارش‌شده / تحویل‌شده / فاکتورشده (به واحد پایه)
CREATE OR REPLACE VIEW sales.v_order_line_progress WITH (security_invoker = true) AS
SELECT ol.tenant_id, ol.order_id, ol.id AS order_line_id, ol.variant_id, ol.qty_base AS ordered_base,
       coalesce((SELECT sum(dl.qty_base) FROM sales.delivery_line dl JOIN sales.delivery d ON d.tenant_id = dl.tenant_id AND d.id = dl.delivery_id
                  WHERE dl.tenant_id = ol.tenant_id AND dl.order_line_id = ol.id AND d.status = 'posted' AND d.direction = 'out'), 0) AS delivered_base,
       coalesce((SELECT sum(il.qty_base) FROM sales.invoice_line il JOIN sales.invoice i ON i.tenant_id = il.tenant_id AND i.id = il.invoice_id
                  WHERE il.tenant_id = ol.tenant_id AND il.order_line_id = ol.id AND i.status = 'posted' AND i.doc_kind = 'invoice'), 0) AS invoiced_base
  FROM sales.order_line ol;

-- حاشیهٔ سود سطر فاکتور (sales.v_invoice_line_margin): پس از جدول‌های امانی در بخش ۲۲-ب تعریف می‌شود (بُعد مالکیت؛ CSG-AT-09).

-- =====================================================================
-- ۱۷. purchase — درخواست و سفارش خرید
-- =====================================================================
CREATE TABLE IF NOT EXISTS purchase."order" (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  branch_id            uuid NOT NULL,
  kind                 text NOT NULL CHECK (kind IN ('requisition','order')),
  status               text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','submitted','approved','confirmed','closed','cancelled')),
  doc_date             date NOT NULL,
  number_issued_id     uuid,
  doc_no               text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  supplier_party_id    uuid,
  requisition_id       uuid,
  price_list_id        uuid,
  currency             char(3) NOT NULL REFERENCES ref.currency(code),
  exchange_rate        core.rate NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  payment_term_id      uuid,
  expected_date        date,
  warehouse_id         uuid,
  total_amount         core.amount NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
  origin               text NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','api','assistant','migration','reorder')),   -- C-AS-12
  approval_request_id  uuid,
  approval_subject_type text GENERATED ALWAYS AS ('purchase.order') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  notes                text CHECK (notes = core.fa_normalize_text(notes)),
  confirmed_at         timestamptz,
  closed_at            timestamptz,
  cancel_reason        text,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, supplier_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, requisition_id) REFERENCES purchase."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, price_list_id) REFERENCES catalog.price_list(tenant_id, id),
  FOREIGN KEY (tenant_id, payment_term_id) REFERENCES parties.payment_term(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT po_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT po_kind_status CHECK (
       (kind = 'requisition' AND status IN ('draft','submitted','approved','closed','cancelled'))
    OR (kind = 'order'       AND status IN ('draft','submitted','approved','confirmed','closed','cancelled'))),
  CONSTRAINT po_supplier CHECK (kind = 'requisition' OR status = 'draft' OR supplier_party_id IS NOT NULL),
  CONSTRAINT po_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL)),
  CONSTRAINT po_requisition_link CHECK (requisition_id IS NULL OR kind = 'order'),
  CONSTRAINT po_cancel_reason CHECK ((status = 'cancelled') = (cancel_reason IS NOT NULL))
);
SELECT core.enable_tenant_rls('purchase."order"');

CREATE TABLE IF NOT EXISTS purchase.order_line (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  order_id             uuid NOT NULL,
  line_no              integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id              uuid NOT NULL,
  variant_id           uuid NOT NULL,
  uom_id               uuid NOT NULL,
  qty                  core.qty NOT NULL CHECK (qty > 0),
  qty_base             core.qty NOT NULL CHECK (qty_base > 0),
  unit_price           core.rate CHECK (unit_price >= 0),
  discount_amount      core.amount NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  net_amount           core.amount CHECK (net_amount >= 0),
  vat_rate             numeric(7,4) NOT NULL DEFAULT 0 CHECK (vat_rate >= 0 AND vat_rate <= 100),
  requisition_line_id  uuid,
  expected_date        date,
  description          text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, order_id, line_no),
  FOREIGN KEY (tenant_id, order_id) REFERENCES purchase."order"(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, requisition_line_id) REFERENCES purchase.order_line(tenant_id, id),
  CHECK ((unit_price IS NULL) = (net_amount IS NULL))
);
SELECT core.enable_tenant_rls('purchase.order_line');

-- =====================================================================
-- ۱۸. purchase — رسید کالا (GRN)
-- =====================================================================
CREATE TABLE IF NOT EXISTS purchase.receipt (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,
  branch_id              uuid NOT NULL,
  status                 text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date               date NOT NULL,
  number_issued_id       uuid,
  doc_no                 text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  supplier_party_id      uuid NOT NULL,
  order_id               uuid,
  warehouse_id           uuid NOT NULL,
  supplier_delivery_no   text CHECK (supplier_delivery_no = core.fa_normalize_ident(supplier_delivery_no)),
  currency               char(3) NOT NULL REFERENCES ref.currency(code),
  exchange_rate          core.rate NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  gl_status              text NOT NULL DEFAULT 'pending' CHECK (gl_status IN ('pending','posted','not_required','deferred')),
  gl_journal_id          uuid,
  cancel_journal_id      uuid,
  posted_by              uuid,
  posted_at              timestamptz,
  cancelled_by           uuid,
  cancelled_at           timestamptz,
  cancel_reason          text,
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  row_version            integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, supplier_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, order_id) REFERENCES purchase."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT receipt_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CONSTRAINT receipt_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT receipt_gl_link CHECK ((gl_status = 'posted') = (gl_journal_id IS NOT NULL)),
  CONSTRAINT receipt_gl_when_posted CHECK (status = 'draft' OR gl_status <> 'pending'),
  CONSTRAINT receipt_cancel_gl CHECK (status <> 'cancelled' OR gl_status <> 'posted' OR cancel_journal_id IS NOT NULL)
);
SELECT core.enable_tenant_rls('purchase.receipt');

CREATE TABLE IF NOT EXISTS purchase.receipt_line (
  tenant_id       uuid NOT NULL REFERENCES core.tenant(id),
  id              uuid NOT NULL DEFAULT uuidv7(),
  receipt_id      uuid NOT NULL,
  line_no         integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  order_line_id   uuid,
  item_id         uuid NOT NULL,
  variant_id      uuid NOT NULL,
  uom_id          uuid NOT NULL,
  qty             core.qty NOT NULL CHECK (qty > 0),
  qty_base        core.qty NOT NULL CHECK (qty_base > 0),
  unit_price      core.rate NOT NULL CHECK (unit_price >= 0),          -- قیمت مورد انتظار (سفارش/فهرست)
  value_txn       core.amount NOT NULL CHECK (value_txn >= 0),
  value_base      core.amount NOT NULL CHECK (value_base >= 0),
  bundle_id       uuid,
  description     text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, receipt_id, line_no),
  FOREIGN KEY (tenant_id, receipt_id) REFERENCES purchase.receipt(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, order_line_id) REFERENCES purchase.order_line(tenant_id, id),
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id)
);
SELECT core.enable_tenant_rls('purchase.receipt_line');

-- =====================================================================
-- ۱۹. purchase — فاکتور خرید و برگشت از خرید، هزینهٔ جانبی
-- =====================================================================
CREATE TABLE IF NOT EXISTS purchase.invoice (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,
  branch_id              uuid NOT NULL,
  doc_kind               text NOT NULL DEFAULT 'invoice' CHECK (doc_kind IN ('invoice','return')),
  status                 text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date               date NOT NULL,
  number_issued_id       uuid,
  doc_no                 text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  supplier_party_id      uuid NOT NULL,
  supplier_invoice_no    text CHECK (supplier_invoice_no = core.fa_normalize_ident(supplier_invoice_no) AND char_length(supplier_invoice_no) BETWEEN 1 AND 60),
  supplier_invoice_date  date,
  supplier_taxid         text CHECK (supplier_taxid ~ '^[A-Za-z0-9]{22}$'),
  original_invoice_id    uuid,
  order_id               uuid,
  currency               char(3) NOT NULL REFERENCES ref.currency(code),
  currency_minor         smallint NOT NULL CHECK (currency_minor BETWEEN 0 AND 4),
  exchange_rate          core.rate NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
  stock_mode             text NOT NULL DEFAULT 'immediate' CHECK (stock_mode IN ('none','immediate','via_receipt')),
  warehouse_id           uuid,
  settlement_method      text NOT NULL DEFAULT 'credit' CHECK (settlement_method IN ('cash','credit','mixed')),
  payment_term_id        uuid,
  due_date               date,
  gross_amount           core.amount NOT NULL DEFAULT 0 CHECK (gross_amount >= 0),
  discount_amount        core.amount NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  net_amount             core.amount NOT NULL DEFAULT 0 CHECK (net_amount >= 0),
  vat_amount             core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  other_tax_amount       core.amount NOT NULL DEFAULT 0 CHECK (other_tax_amount >= 0),
  charges_amount         core.amount NOT NULL DEFAULT 0 CHECK (charges_amount >= 0),
  charges_vat_amount     core.amount NOT NULL DEFAULT 0 CHECK (charges_vat_amount >= 0),
  total_amount           core.amount NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
  total_base             core.amount NOT NULL DEFAULT 0 CHECK (total_base >= 0),
  amount_unit            core.amount_unit,                  -- واحد ورودی برای ورود از مهاجرت/Excel
  channel                text NOT NULL DEFAULT 'manual' CHECK (channel IN ('manual','moadian_inbox','migration','api')),
  gl_status              text NOT NULL DEFAULT 'pending' CHECK (gl_status IN ('pending','posted','not_required')),
  gl_journal_id          uuid,                  -- سند خرید (source_module='purchase'): پرداختنی، مالیات خرید، GRNI/هزینه
  stock_journal_id       uuid,                  -- سند موجودی حرکت‌های همین فاکتور (source_module='inventory'؛ RV-IT2-01)
  cancel_journal_id      uuid,
  approval_request_id    uuid,
  approval_subject_type  text GENERATED ALWAYS AS ('purchase.invoice') STORED,   -- نوع موضوع ثابت درخواست تأیید (RV-CORE-26)
  posted_by              uuid,
  posted_at              timestamptz,
  cancelled_by           uuid,
  cancelled_at           timestamptz,
  cancel_reason          text,
  notes                  text CHECK (notes = core.fa_normalize_text(notes)),
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  row_version            integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, supplier_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, original_invoice_id) REFERENCES purchase.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, order_id) REFERENCES purchase."order"(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, payment_term_id) REFERENCES parties.payment_term(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, stock_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  -- درخواست تأیید فقط «همین سند» (RV-CORE-26): FK چهارستونی روی approval_request_subject_key؛ approved در قطعی‌شدن
  CONSTRAINT pinv_approval_subject_fk FOREIGN KEY (tenant_id, approval_request_id, approval_subject_type, id)
    REFERENCES core.approval_request(tenant_id, id, subject_type, subject_id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  -- بی‌سند GL فقط تاریخچهٔ مهاجرت یا فاکتور صفر (RV-COM-12)
  CONSTRAINT pinv_gl_not_required CHECK (gl_status <> 'not_required' OR channel = 'migration' OR total_amount = 0),
  CONSTRAINT pinv_return_link CHECK ((doc_kind = 'return') = (original_invoice_id IS NOT NULL)),
  CONSTRAINT pinv_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CONSTRAINT pinv_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CONSTRAINT pinv_totals CHECK (net_amount = gross_amount - discount_amount
                                AND total_amount = net_amount + vat_amount + other_tax_amount + charges_amount + charges_vat_amount),
  CONSTRAINT pinv_stock_mode CHECK (stock_mode <> 'immediate' OR warehouse_id IS NOT NULL),
  CONSTRAINT pinv_gl_link CHECK ((gl_status = 'posted') = (gl_journal_id IS NOT NULL)),
  CONSTRAINT pinv_gl_when_posted CHECK (status = 'draft' OR gl_status <> 'pending'),
  CONSTRAINT pinv_cancel_gl CHECK (status <> 'cancelled' OR gl_journal_id IS NULL OR cancel_journal_id IS NOT NULL),
  CONSTRAINT pinv_migration_unit CHECK (channel NOT IN ('migration','moadian_inbox') OR amount_unit IS NOT NULL),
  CONSTRAINT pinv_due_date CHECK (due_date IS NULL OR due_date >= doc_date)
);
SELECT core.enable_tenant_rls('purchase.invoice');
-- تلهٔ «ورود دوبارهٔ فاکتور تأمین‌کننده»: یک فاکتور خرید فعال برای هر (شرکت، تأمین‌کننده، شمارهٔ فاکتور او) و هر taxid
CREATE UNIQUE INDEX IF NOT EXISTS pinv_supplier_no_uq ON purchase.invoice (tenant_id, company_id, supplier_party_id, supplier_invoice_no)
  WHERE doc_kind = 'invoice' AND status <> 'cancelled' AND supplier_invoice_no IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS pinv_taxid_uq ON purchase.invoice (tenant_id, supplier_taxid)
  WHERE status <> 'cancelled' AND supplier_taxid IS NOT NULL;

CREATE TABLE IF NOT EXISTS purchase.invoice_line (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  invoice_id           uuid NOT NULL,
  line_no              integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id              uuid NOT NULL,
  variant_id           uuid NOT NULL,
  uom_id               uuid NOT NULL,
  qty                  core.qty NOT NULL CHECK (qty > 0),
  qty_base             core.qty NOT NULL CHECK (qty_base > 0),
  unit_price           core.rate NOT NULL CHECK (unit_price >= 0),
  gross_amount         core.amount NOT NULL CHECK (gross_amount >= 0),
  discount_amount      core.amount NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  net_amount           core.amount NOT NULL CHECK (net_amount >= 0),
  vat_rate             numeric(7,4) NOT NULL DEFAULT 0 CHECK (vat_rate >= 0 AND vat_rate <= 100),
  vat_amount           core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  other_tax_amount     core.amount NOT NULL DEFAULT 0 CHECK (other_tax_amount >= 0),
  line_total           core.amount NOT NULL CHECK (line_total >= 0),
  sstid                text CHECK (sstid ~ '^[0-9]{13}$'),
  receipt_line_id      uuid,
  order_line_id        uuid,
  original_line_id     uuid,
  warehouse_id         uuid,
  bundle_id            uuid,
  expense_posting_key  text REFERENCES ledger.posting_key(key),     -- برای کالای غیرانباری/خدمت
  cost_center_dim_id   uuid,
  project_dim_id       uuid,
  description          text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, line_no),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES purchase.invoice(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, receipt_line_id) REFERENCES purchase.receipt_line(tenant_id, id),
  FOREIGN KEY (tenant_id, order_line_id) REFERENCES purchase.order_line(tenant_id, id),
  FOREIGN KEY (tenant_id, original_line_id) REFERENCES purchase.invoice_line(tenant_id, id),
  FOREIGN KEY (tenant_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id),
  FOREIGN KEY (tenant_id, cost_center_dim_id) REFERENCES ledger.dimension_value(tenant_id, id),
  FOREIGN KEY (tenant_id, project_dim_id) REFERENCES ledger.dimension_value(tenant_id, id),
  CONSTRAINT pinv_line_net CHECK (net_amount = gross_amount - discount_amount),
  CONSTRAINT pinv_line_total CHECK (line_total = net_amount + vat_amount + other_tax_amount)
);
SELECT core.enable_tenant_rls('purchase.invoice_line');
CREATE INDEX IF NOT EXISTS pinv_line_receipt_idx ON purchase.invoice_line (tenant_id, receipt_line_id) WHERE receipt_line_id IS NOT NULL;

-- هزینهٔ جانبی روی فاکتور خرید (کرایه، بیمه، گمرک)؛ سرمایه‌ای ← تسهیم روی سطرهای کالا
CREATE TABLE IF NOT EXISTS purchase.invoice_charge (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  invoice_id           uuid NOT NULL,
  line_no              integer NOT NULL CHECK (line_no BETWEEN 1 AND 1000),
  charge_kind          text NOT NULL CHECK (charge_kind IN ('freight','insurance','customs','handling','other')),
  description          text CHECK (description = core.fa_normalize_text(description)),
  amount               core.amount NOT NULL CHECK (amount > 0),
  vat_amount           core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  capitalize           boolean NOT NULL DEFAULT true,
  allocation_basis     text NOT NULL DEFAULT 'value' CHECK (allocation_basis IN ('value','qty','weight','volume','manual')),
  expense_posting_key  text REFERENCES ledger.posting_key(key),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, line_no),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES purchase.invoice(tenant_id, id) ON DELETE CASCADE,
  CHECK (capitalize OR expense_posting_key IS NOT NULL)
);
SELECT core.enable_tenant_rls('purchase.invoice_charge');

-- سند هزینهٔ جانبی مستقل (v2؛ مدل داده آماده): هزینهٔ فاکتور دیگری روی رسیدهای پیشین
CREATE TABLE IF NOT EXISTS purchase.landed_cost_voucher (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  company_id           uuid NOT NULL,
  status               text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date             date NOT NULL,
  number_issued_id     uuid,
  doc_no               text,
  source_invoice_id    uuid,
  allocation_basis     text NOT NULL DEFAULT 'value' CHECK (allocation_basis IN ('value','qty','weight','volume','manual')),
  gl_status            text NOT NULL DEFAULT 'pending' CHECK (gl_status IN ('pending','posted','not_required')),
  gl_journal_id        uuid,
  cancel_journal_id    uuid,
  posted_at            timestamptz,
  cancelled_at         timestamptz,
  cancel_reason        text,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  row_version          integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, source_invoice_id) REFERENCES purchase.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)),
  CHECK ((gl_status = 'posted') = (gl_journal_id IS NOT NULL)),
  CHECK (status = 'draft' OR gl_status <> 'pending')
);
SELECT core.enable_tenant_rls('purchase.landed_cost_voucher');

CREATE TABLE IF NOT EXISTS purchase.landed_cost_line (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  voucher_id    uuid NOT NULL,
  line_no       integer NOT NULL CHECK (line_no BETWEEN 1 AND 1000),
  charge_kind   text NOT NULL CHECK (charge_kind IN ('freight','insurance','customs','handling','other')),
  amount        core.amount NOT NULL CHECK (amount > 0),
  description   text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, voucher_id, line_no),
  FOREIGN KEY (tenant_id, voucher_id) REFERENCES purchase.landed_cost_voucher(tenant_id, id) ON DELETE CASCADE
);
SELECT core.enable_tenant_rls('purchase.landed_cost_line');

-- تسهیم هزینهٔ جانبی (هزینهٔ فاکتور یا سطر سند هزینهٔ جانبی) روی سطر فاکتور یا سطر رسید
CREATE TABLE IF NOT EXISTS purchase.cost_allocation (
  tenant_id               uuid NOT NULL REFERENCES core.tenant(id),
  id                      uuid NOT NULL DEFAULT uuidv7(),
  charge_id               uuid,
  landed_cost_line_id     uuid,
  target_invoice_line_id  uuid,
  target_receipt_line_id  uuid,
  basis_value             core.amount NOT NULL CHECK (basis_value >= 0),
  amount                  core.amount NOT NULL CHECK (amount >= 0),
  amount_base             core.amount NOT NULL CHECK (amount_base >= 0),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, charge_id) REFERENCES purchase.invoice_charge(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, landed_cost_line_id) REFERENCES purchase.landed_cost_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, target_invoice_line_id) REFERENCES purchase.invoice_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, target_receipt_line_id) REFERENCES purchase.receipt_line(tenant_id, id),
  CHECK (num_nonnulls(charge_id, landed_cost_line_id) = 1),
  CHECK (num_nonnulls(target_invoice_line_id, target_receipt_line_id) = 1)
);
SELECT core.enable_tenant_rls('purchase.cost_allocation');
CREATE UNIQUE INDEX IF NOT EXISTS cost_allocation_uq ON purchase.cost_allocation
  (tenant_id, coalesce(charge_id, landed_cost_line_id), coalesce(target_invoice_line_id, target_receipt_line_id));

-- اقلام باز و تسویهٔ فاکتور خرید در treasury.open_item / treasury.allocation (بخش ۰۶)؛ purchase در همان تراکنش ثبت
-- OpenItemService.register را صدا می‌زند.

-- =====================================================================
-- ۲۰. purchase — صورتحساب‌های خرید از Excel کارپوشهٔ مؤدیان و تطبیق
-- =====================================================================
CREATE TABLE IF NOT EXISTS purchase.moadian_inbox_batch (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  company_id       uuid NOT NULL,
  attachment_id    uuid NOT NULL,
  file_sha256      bytea NOT NULL CHECK (octet_length(file_sha256) = 32),
  format_version   text NOT NULL CHECK (format_version ~ '^[a-z0-9][a-z0-9._-]{1,40}$'),
  amount_unit      core.amount_unit NOT NULL,
  period_from      date,
  period_to        date,
  row_count        integer NOT NULL DEFAULT 0 CHECK (row_count >= 0),
  parsed_count     integer NOT NULL DEFAULT 0 CHECK (parsed_count >= 0),
  error_count      integer NOT NULL DEFAULT 0 CHECK (error_count >= 0),
  status           text NOT NULL DEFAULT 'uploaded' CHECK (status IN ('uploaded','parsed','failed')),
  errors           jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(errors) = 'array'),
  uploaded_by      uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  row_version      integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, file_sha256),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, attachment_id) REFERENCES core.attachment(tenant_id, id),
  FOREIGN KEY (tenant_id, uploaded_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CHECK (parsed_count + error_count <= row_count),
  CHECK (period_to IS NULL OR period_from IS NULL OR period_to >= period_from)
);
SELECT core.enable_tenant_rls('purchase.moadian_inbox_batch');

CREATE TABLE IF NOT EXISTS purchase.moadian_inbox_invoice (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  company_id          uuid NOT NULL,
  first_batch_id      uuid NOT NULL,
  last_batch_id       uuid NOT NULL,
  taxid               text NOT NULL CHECK (taxid ~ '^[A-Za-z0-9]{22}$'),
  reference_taxid     text CHECK (reference_taxid ~ '^[A-Za-z0-9]{22}$'),    -- irtaxid برای اصلاحی/ابطالی/برگشتی
  issue_date          date NOT NULL,
  seller_tin          text NOT NULL CHECK (seller_tin ~ '^[0-9]{10,14}$'),
  seller_name         text CHECK (seller_name = core.fa_normalize_text(seller_name)),
  invoice_type        smallint CHECK (invoice_type IN (1,2,3)),
  invoice_pattern     smallint,
  invoice_subject     smallint CHECK (invoice_subject IN (1,2,3,4)),
  total_amount        core.amount NOT NULL CHECK (total_amount >= 0),   -- ریال (پس از تبدیل صریح amount_unit دسته)
  vat_amount          core.amount NOT NULL DEFAULT 0 CHECK (vat_amount >= 0),
  portal_status       text NOT NULL CHECK (portal_status ~ '^[a-z][a-z0-9_]{1,30}$'),
  buyer_reaction      text NOT NULL DEFAULT 'none' CHECK (buyer_reaction IN ('none','accepted','rejected','auto_accepted')),
  raw_row             jsonb NOT NULL CHECK (jsonb_typeof(raw_row) = 'object'),
  supplier_party_id   uuid,
  match_status        text NOT NULL DEFAULT 'unmatched' CHECK (match_status IN ('unmatched','candidate','matched','ignored')),
  matched_invoice_id  uuid,
  match_score         numeric(5,4) CHECK (match_score BETWEEN 0 AND 1),
  matched_by          uuid,
  matched_at          timestamptz,
  ignore_reason       text,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  row_version         integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, taxid),
  FOREIGN KEY (tenant_id, company_id, first_batch_id) REFERENCES purchase.moadian_inbox_batch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, last_batch_id) REFERENCES purchase.moadian_inbox_batch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, supplier_party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, matched_invoice_id) REFERENCES purchase.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, matched_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT inbox_match_shape CHECK (
       (match_status = 'matched' AND matched_invoice_id IS NOT NULL AND matched_at IS NOT NULL)
    OR (match_status = 'candidate' AND matched_invoice_id IS NOT NULL AND matched_at IS NULL)
    OR (match_status = 'ignored' AND matched_invoice_id IS NULL AND ignore_reason IS NOT NULL)
    OR (match_status = 'unmatched' AND matched_invoice_id IS NULL)),
  CONSTRAINT inbox_reference CHECK (invoice_subject IS NULL OR (invoice_subject = 1) = (reference_taxid IS NULL))
);
SELECT core.enable_tenant_rls('purchase.moadian_inbox_invoice');
CREATE UNIQUE INDEX IF NOT EXISTS inbox_one_match ON purchase.moadian_inbox_invoice (tenant_id, matched_invoice_id) WHERE match_status = 'matched';
CREATE INDEX IF NOT EXISTS inbox_seller_idx ON purchase.moadian_inbox_invoice (tenant_id, company_id, seller_tin, issue_date);

-- =====================================================================
-- ۲۱. purchase — نگهبان‌ها و راستی‌آزمایی
-- =====================================================================
CREATE OR REPLACE FUNCTION purchase.order_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[];
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', 'only drafts can be deleted'); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' THEN PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', 'documents start as draft'); END IF;
    RETURN NEW;
  END IF;
  IF OLD.status = 'draft' AND NEW.status = 'draft' THEN RETURN NEW; END IF;
  IF NEW.status <> OLD.status AND NOT ((OLD.status, NEW.status) IN (
       ('draft','submitted'),('submitted','approved'),('submitted','cancelled'),('approved','confirmed'),('approved','closed'),
       ('approved','cancelled'),('confirmed','closed'),('confirmed','cancelled'),('draft','confirmed'))
       AND NOT (OLD.kind = 'requisition' AND NEW.status = 'confirmed')) THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_TRANSITION', format('%s %s → %s is not allowed', OLD.kind, OLD.status, NEW.status));
  END IF;
  IF OLD.status <> 'draft' THEN
    v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
    IF NOT (v_changed <@ ARRAY['status','confirmed_at','closed_at','cancel_reason','notes','approval_request_id','updated_at','row_version']) THEN
      PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', format('cannot change %s after the document left draft', array_to_string(v_changed, ',')));
    END IF;
  END IF;
  IF NEW.status = 'cancelled' AND EXISTS (
       SELECT 1 FROM purchase.receipt_line rl JOIN purchase.order_line ol ON ol.tenant_id = rl.tenant_id AND ol.id = rl.order_line_id
         JOIN purchase.receipt r ON r.tenant_id = rl.tenant_id AND r.id = rl.receipt_id
        WHERE ol.tenant_id = NEW.tenant_id AND ol.order_id = NEW.id AND r.status = 'posted') THEN
    PERFORM core.raise_hk('HK_PUR_ORDER_RECEIVED', 'an order with posted receipts can only be closed');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_order_guard ON purchase."order";
CREATE TRIGGER trg_order_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase."order"
  FOR EACH ROW EXECUTE FUNCTION purchase.order_guard();
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.order_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.order_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase."order"', 'order_id');

DROP TRIGGER IF EXISTS trg_doc_guard ON purchase.receipt;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.receipt
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.receipt_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.receipt_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase.receipt', 'receipt_id');
DROP TRIGGER IF EXISTS trg_doc_guard ON purchase.invoice;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.invoice
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_currency_guard ON purchase.invoice;
CREATE TRIGGER trg_currency_guard BEFORE INSERT OR UPDATE OF currency, currency_minor ON purchase.invoice
  FOR EACH ROW EXECUTE FUNCTION inventory.doc_currency_guard();
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.invoice_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.invoice_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase.invoice', 'invoice_id');
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.invoice_charge;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.invoice_charge
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase.invoice', 'invoice_id');
DROP TRIGGER IF EXISTS trg_doc_guard ON purchase.landed_cost_voucher;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.landed_cost_voucher
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.landed_cost_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.landed_cost_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase.landed_cost_voucher', 'voucher_id');

-- تسهیم: فقط وقتی سند مادرِ هزینه پیش‌نویس است
CREATE OR REPLACE FUNCTION purchase.cost_allocation_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r purchase.cost_allocation; v_status text;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  IF r.charge_id IS NOT NULL THEN
    SELECT i.status INTO v_status FROM purchase.invoice_charge c JOIN purchase.invoice i ON i.tenant_id = c.tenant_id AND i.id = c.invoice_id
     WHERE c.tenant_id = r.tenant_id AND c.id = r.charge_id;
  ELSE
    SELECT v.status INTO v_status FROM purchase.landed_cost_line l JOIN purchase.landed_cost_voucher v ON v.tenant_id = l.tenant_id AND v.id = l.voucher_id
     WHERE l.tenant_id = r.tenant_id AND l.id = r.landed_cost_line_id;
  END IF;
  IF v_status IS NOT NULL AND v_status <> 'draft' THEN
    PERFORM core.raise_hk('HK_COMMERCE_DOC_IMMUTABLE', 'allocations of a posted document are immutable');
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_cost_allocation_guard ON purchase.cost_allocation;
CREATE TRIGGER trg_cost_allocation_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.cost_allocation
  FOR EACH ROW EXECUTE FUNCTION purchase.cost_allocation_guard();

-- فاکتور خرید هنگام ثبت: جمع‌ها، تسهیم کامل هزینه‌های سرمایه‌ای، برگشت ≤ خرید، پیوند رسید، شماره، GL، حرکت انبار
CREATE OR REPLACE FUNCTION purchase.invoice_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE t record; v_bad integer; orig purchase.invoice; rl record; v_sum numeric; v_tol numeric; v_bm smallint; v_s int; v_lines jsonb;
        v_recv numeric; v_inv numeric; v_ret numeric;
BEGIN
  v_tol := inventory.gl_tolerance(NEW.company_id, NEW.currency);
  v_bm := inventory.company_minor(NEW.company_id);
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    IF EXISTS (SELECT 1 FROM purchase.invoice x WHERE x.tenant_id = NEW.tenant_id AND x.original_invoice_id = NEW.id AND x.status = 'posted') THEN
      PERFORM core.raise_hk('HK_PUR_CANCEL_HAS_DEPENDENTS', 'cancel its posted returns first');
    END IF;
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_PUR_CANCEL_STOCK', 'every stock move of a cancelled invoice must be reversed');
    END IF;
    -- ابطال: سند ابطال از همین فاکتور و اسناد خرید و موجودی آن برگشت خورده‌اند (RV-COM-02)
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'purchase', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'purchase', NEW.id, true);
    PERFORM inventory.assert_gl_link(NEW.stock_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  SELECT count(*) AS n, coalesce(sum(gross_amount), 0) AS gross, coalesce(sum(discount_amount), 0) AS disc,
         coalesce(sum(vat_amount), 0) AS vat, coalesce(sum(other_tax_amount), 0) AS ot
    INTO t FROM purchase.invoice_line WHERE tenant_id = NEW.tenant_id AND invoice_id = NEW.id;
  IF t.n = 0 THEN PERFORM core.raise_hk('HK_PUR_EMPTY', 'a posted purchase invoice needs at least one line'); END IF;
  IF t.gross <> NEW.gross_amount OR t.disc <> NEW.discount_amount OR t.vat <> NEW.vat_amount OR t.ot <> NEW.other_tax_amount
     OR NEW.charges_amount <> coalesce((SELECT sum(c.amount) FROM purchase.invoice_charge c WHERE c.tenant_id = NEW.tenant_id AND c.invoice_id = NEW.id), 0)
     OR NEW.charges_vat_amount <> coalesce((SELECT sum(c.vat_amount) FROM purchase.invoice_charge c WHERE c.tenant_id = NEW.tenant_id AND c.invoice_id = NEW.id), 0)
     OR NEW.total_base <> round(NEW.total_amount * NEW.exchange_rate, v_bm) THEN
    PERFORM core.raise_hk('HK_PUR_TOTALS', 'header totals must equal the sum of lines and charges, and total_base its conversion');
  END IF;
  -- هزینهٔ سرمایه‌ای کامل تسهیم شود و فقط روی سطرهای همین فاکتور یا رسیدهای آن
  SELECT count(*) INTO v_bad FROM purchase.invoice_charge c
   WHERE c.tenant_id = NEW.tenant_id AND c.invoice_id = NEW.id
     AND ((c.capitalize AND c.amount <> coalesce((SELECT sum(a.amount) FROM purchase.cost_allocation a
                                                   WHERE a.tenant_id = c.tenant_id AND a.charge_id = c.id), 0))
       OR (NOT c.capitalize AND EXISTS (SELECT 1 FROM purchase.cost_allocation a WHERE a.tenant_id = c.tenant_id AND a.charge_id = c.id)));
  IF v_bad > 0 THEN PERFORM core.raise_hk('HK_PUR_CHARGE_ALLOCATION', 'capitalized charges must be fully allocated; expensed charges not at all'); END IF;
  IF EXISTS (SELECT 1 FROM purchase.cost_allocation a JOIN purchase.invoice_charge c ON c.tenant_id = a.tenant_id AND c.id = a.charge_id
              LEFT JOIN purchase.invoice_line il ON il.tenant_id = a.tenant_id AND il.id = a.target_invoice_line_id
              LEFT JOIN purchase.invoice_line rcl ON rcl.tenant_id = a.tenant_id AND rcl.receipt_line_id = a.target_receipt_line_id AND rcl.invoice_id = NEW.id
             WHERE c.tenant_id = NEW.tenant_id AND c.invoice_id = NEW.id
               AND coalesce(il.invoice_id, rcl.invoice_id) IS DISTINCT FROM NEW.id) THEN
    PERFORM core.raise_hk('HK_PUR_CHARGE_ALLOCATION', 'charges can be allocated only to this invoice''s lines or their receipts');
  END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'purchase.' || NEW.doc_kind, NEW.id);
  -- GL: سند خرید با پرداختنی (= کل) و مالیات خرید (= مالیات سطرها + هزینه‌ها) به تفکیک کلید (RV-IT2-09)؛ سند موجودی جدا (RV-IT2-01)
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'purchase', NEW.id);
  IF NEW.gl_status = 'posted' THEN
    v_s := CASE WHEN NEW.doc_kind = 'return' THEN -1 ELSE 1 END;
    PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id,
              jsonb_build_object('purchase.payable', -v_s * NEW.total_base,
                                 'tax.vat_receivable', v_s * round((NEW.vat_amount + NEW.charges_vat_amount) * NEW.exchange_rate, v_bm)),
              v_tol);
  END IF;
  PERFORM inventory.assert_gl_link(NEW.stock_journal_id, 'inventory', NEW.id);
  IF NEW.gl_status = 'posted' THEN PERFORM inventory.assert_stock_journal(NEW.stock_journal_id, ARRAY[NEW.id]); END IF;
  IF NEW.doc_kind = 'return' THEN
    SELECT * INTO orig FROM purchase.invoice o WHERE o.tenant_id = NEW.tenant_id AND o.id = NEW.original_invoice_id;
    IF orig.doc_kind <> 'invoice' OR orig.status <> 'posted' OR orig.currency <> NEW.currency OR NEW.doc_date < orig.doc_date
       OR (orig.supplier_party_id <> NEW.supplier_party_id
           AND NOT EXISTS (SELECT 1 FROM parties.party p WHERE p.tenant_id = NEW.tenant_id AND p.id = orig.supplier_party_id
                             AND p.merged_into_id = NEW.supplier_party_id)) THEN
      PERFORM core.raise_hk('HK_PUR_ORIGINAL_INVOICE', 'return must reference a posted purchase invoice of the same supplier and currency');
    END IF;
    FOR rl IN SELECT * FROM purchase.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id LOOP
      IF rl.original_line_id IS NULL OR NOT EXISTS (SELECT 1 FROM purchase.invoice_line o
                                                   WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id AND o.invoice_id = orig.id
                                                     AND o.variant_id = rl.variant_id) THEN
        PERFORM core.raise_hk('HK_PUR_RETURN_LINE', 'return lines must reference the original invoice line of the same SKU');
      END IF;
      PERFORM 1 FROM purchase.invoice_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id FOR NO KEY UPDATE;
      SELECT coalesce(sum(x.qty_base), 0) INTO v_sum FROM purchase.invoice_line x JOIN purchase.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id
       WHERE x.tenant_id = rl.tenant_id AND x.original_line_id = rl.original_line_id AND i.doc_kind = 'return' AND i.status = 'posted';
      IF v_sum > (SELECT o.qty_base FROM purchase.invoice_line o WHERE o.tenant_id = rl.tenant_id AND o.id = rl.original_line_id) THEN
        PERFORM core.raise_hk('HK_PUR_RETURN_QTY', 'returned quantity exceeds purchased quantity');
      END IF;
    END LOOP;
  END IF;
  -- پیوند رسید (D-C21، RV-COM-06): سطر فاکتور از رسید ثبت‌شدهٔ همان شرکت، تأمین‌کننده، ارز و SKU؛ Σ صورتحساب‌شده (منهای برگشت‌ها)
  -- ≤ دریافت‌شده؛ قفل سطر رسید هم‌زمانی دو فاکتور را سریال می‌کند
  IF NEW.doc_kind = 'invoice' THEN
    FOR rl IN SELECT * FROM purchase.invoice_line x WHERE x.tenant_id = NEW.tenant_id AND x.invoice_id = NEW.id AND x.receipt_line_id IS NOT NULL LOOP
      PERFORM 1 FROM purchase.receipt_line r WHERE r.tenant_id = rl.tenant_id AND r.id = rl.receipt_line_id FOR NO KEY UPDATE;
      IF NOT EXISTS (SELECT 1 FROM purchase.receipt_line r JOIN purchase.receipt h ON h.tenant_id = r.tenant_id AND h.id = r.receipt_id
                      WHERE r.tenant_id = rl.tenant_id AND r.id = rl.receipt_line_id AND h.status = 'posted'
                        AND h.company_id = NEW.company_id AND h.currency = NEW.currency AND r.variant_id = rl.variant_id
                        AND (h.supplier_party_id = NEW.supplier_party_id
                             OR EXISTS (SELECT 1 FROM parties.party p WHERE p.tenant_id = h.tenant_id AND p.id = h.supplier_party_id
                                          AND p.merged_into_id = NEW.supplier_party_id))) THEN
        PERFORM core.raise_hk('HK_PUR_RECEIPT_LINK', 'an invoice line bills a posted receipt line of the same company, supplier, currency and SKU');
      END IF;
      SELECT r.qty_base INTO v_recv FROM purchase.receipt_line r WHERE r.tenant_id = rl.tenant_id AND r.id = rl.receipt_line_id;
      SELECT coalesce(sum(x.qty_base), 0) INTO v_inv FROM purchase.invoice_line x JOIN purchase.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id
       WHERE x.tenant_id = rl.tenant_id AND x.receipt_line_id = rl.receipt_line_id AND i.status = 'posted' AND i.doc_kind = 'invoice';
      SELECT coalesce(sum(y.qty_base), 0) INTO v_ret FROM purchase.invoice_line y JOIN purchase.invoice j ON j.tenant_id = y.tenant_id AND j.id = y.invoice_id
        JOIN purchase.invoice_line x ON x.tenant_id = y.tenant_id AND x.id = y.original_line_id
       WHERE y.tenant_id = rl.tenant_id AND x.receipt_line_id = rl.receipt_line_id AND j.status = 'posted' AND j.doc_kind = 'return';
      IF v_inv - v_ret > v_recv THEN
        PERFORM core.raise_hk('HK_PUR_RECEIPT_OVERBILLED', format('receipt line billed %s of %s received', v_inv - v_ret, v_recv));
      END IF;
    END LOOP;
  END IF;
  -- انبار (RV-COM-04)
  SELECT jsonb_agg(jsonb_build_object('id', l.id, 'variant_id', l.variant_id, 'warehouse_id', coalesce(l.warehouse_id, NEW.warehouse_id),
                                      'qty_base', l.qty_base, 'stock', s.item_type = 'stock' AND NEW.stock_mode = 'immediate'))
    INTO v_lines FROM purchase.invoice_line l JOIN catalog.v_sku s ON s.variant_id = l.variant_id
   WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id;
  IF NEW.stock_mode = 'none' AND NEW.channel <> 'migration' AND EXISTS (
       SELECT 1 FROM purchase.invoice_line l JOIN catalog.v_sku s ON s.variant_id = l.variant_id
        WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id AND s.item_type = 'stock') THEN
    PERFORM core.raise_hk('HK_PUR_STOCK_MODE', 'stock items move stock: stock_mode none is only for migrated history');
  END IF;
  IF NEW.stock_mode = 'via_receipt' AND EXISTS (
       SELECT 1 FROM purchase.invoice_line l JOIN catalog.v_sku s ON s.variant_id = l.variant_id
        WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id AND s.item_type = 'stock' AND l.receipt_line_id IS NULL
          AND NEW.doc_kind = 'invoice') THEN
    PERFORM core.raise_hk('HK_PUR_RECEIPT_LINK', 'a via-receipt invoice bills every stock line against a receipt line');
  END IF;
  PERFORM inventory.assert_doc_moves(NEW.id, NEW.company_id, CASE WHEN NEW.doc_kind = 'return' THEN 'purchase_return' ELSE 'receipt' END,
                                     v_lines, 'HK_PUR_STOCK_LINK');
  IF NEW.stock_mode = 'immediate' AND NEW.doc_kind = 'invoice' THEN
    -- خرید مستقیم: ارزش ورود = خالص سطر به ارز پایه + هزینه‌های سرمایه‌ای تسهیم‌شده به همان سطر
    SELECT count(*) INTO v_bad FROM purchase.invoice_line l JOIN catalog.v_sku s ON s.variant_id = l.variant_id
     WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id AND s.item_type = 'stock'
       AND round(l.net_amount * NEW.exchange_rate, v_bm)
           + coalesce((SELECT sum(a.amount_base) FROM purchase.cost_allocation a WHERE a.tenant_id = l.tenant_id AND a.target_invoice_line_id = l.id), 0)
           <> coalesce((SELECT sum(v.value) FROM inventory.stock_move m JOIN inventory.valuation_layer v ON v.tenant_id = m.tenant_id AND v.move_id = m.id
                         WHERE m.tenant_id = l.tenant_id AND m.source_doc_id = NEW.id AND m.source_line_id = l.id
                           AND m.reversal_of_move_id IS NULL AND v.reason = 'move'), 0);
    IF v_bad > 0 THEN
      PERFORM core.raise_hk('HK_PUR_STOCK_VALUE', 'receipt move value must equal the line net plus its capitalized charges (base currency)');
    END IF;
  END IF;
  IF NEW.stock_mode = 'immediate' AND NEW.doc_kind = 'return' AND EXISTS (
       SELECT 1 FROM inventory.stock_move m JOIN purchase.invoice_line x ON x.tenant_id = m.tenant_id AND x.id = m.source_line_id
         JOIN purchase.invoice_line o ON o.tenant_id = x.tenant_id AND o.id = x.original_line_id
        WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL
          AND NOT (
                (m.valuation_rule = 'source' AND EXISTS (
                   SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.id = m.cost_source_move_id
                      AND r.move_kind = 'receipt' AND r.source_line_id IN (o.id, o.receipt_line_id)))
             OR (m.valuation_rule = 'pool_out' AND NOT EXISTS (
                   SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.move_kind = 'receipt'
                      AND r.source_line_id IN (o.id, o.receipt_line_id) AND r.reversal_of_move_id IS NULL)))) THEN
    PERFORM core.raise_hk('HK_PUR_RETURN_COST', 'a purchase return relieves stock at the receipt cost (cost source = the purchased line''s receipt move)');
  END IF;
  UPDATE catalog.item i SET usage_locked_at = now()
   WHERE i.tenant_id = NEW.tenant_id AND i.usage_locked_at IS NULL
     AND i.id IN (SELECT l.item_id FROM purchase.invoice_line l WHERE l.tenant_id = NEW.tenant_id AND l.invoice_id = NEW.id);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_invoice_verify ON purchase.invoice;
CREATE CONSTRAINT TRIGGER trg_invoice_verify AFTER INSERT OR UPDATE ON purchase.invoice
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION purchase.invoice_verify();

CREATE OR REPLACE FUNCTION purchase.receipt_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_bad integer; v_lines jsonb; v_mode text;
BEGIN
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    IF EXISTS (SELECT 1 FROM purchase.invoice_line il JOIN purchase.receipt_line rl ON rl.tenant_id = il.tenant_id AND rl.id = il.receipt_line_id
                 JOIN purchase.invoice i ON i.tenant_id = il.tenant_id AND i.id = il.invoice_id
                WHERE rl.tenant_id = NEW.tenant_id AND rl.receipt_id = NEW.id AND i.status = 'posted') THEN
      PERFORM core.raise_hk('HK_PUR_CANCEL_HAS_DEPENDENTS', 'cancel the invoices of this receipt first');
    END IF;
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_PUR_CANCEL_STOCK', 'reverse every stock move of this receipt first');
    END IF;
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'purchase.receipt', NEW.id);
  -- دائمی: سند موجودی (بد موجودی / بس GRNI) = ارزش رسید؛ ادواری: بی‌سند
  v_mode := (inventory.policy_on(NEW.company_id, NEW.doc_date)).inventory_mode;
  IF NOT ((v_mode = 'perpetual' AND NEW.gl_status IN ('posted','not_required')) OR (v_mode = 'periodic' AND NEW.gl_status = 'not_required')) THEN
    PERFORM core.raise_hk('HK_PUR_RECEIPT_GL', format('a %s-mode receipt cannot have gl_status %s', v_mode, NEW.gl_status));
  END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id);
  IF v_mode = 'perpetual' THEN PERFORM inventory.assert_stock_journal(NEW.gl_journal_id, ARRAY[NEW.id]); END IF;
  SELECT jsonb_agg(jsonb_build_object('id', l.id, 'variant_id', l.variant_id, 'warehouse_id', NEW.warehouse_id, 'qty_base', l.qty_base,
                                      'stock', true))
    INTO v_lines FROM purchase.receipt_line l WHERE l.tenant_id = NEW.tenant_id AND l.receipt_id = NEW.id;
  IF v_lines IS NULL THEN
    PERFORM core.raise_hk('HK_PUR_STOCK_LINK', 'each receipt line needs a receipt stock move of the same quantity');
  END IF;
  PERFORM inventory.assert_doc_moves(NEW.id, NEW.company_id, 'receipt', v_lines, 'HK_PUR_STOCK_LINK');
  -- ارزش ورود = ارزش پایهٔ سطر رسید
  SELECT count(*) INTO v_bad FROM purchase.receipt_line l
   WHERE l.tenant_id = NEW.tenant_id AND l.receipt_id = NEW.id
     AND l.value_base <> coalesce((SELECT sum(v.value) FROM inventory.stock_move m JOIN inventory.valuation_layer v ON v.tenant_id = m.tenant_id AND v.move_id = m.id
                                    WHERE m.tenant_id = l.tenant_id AND m.source_doc_id = NEW.id AND m.source_line_id = l.id
                                      AND m.reversal_of_move_id IS NULL AND v.reason = 'move'), 0);
  IF v_bad > 0 THEN PERFORM core.raise_hk('HK_PUR_STOCK_VALUE', 'receipt move value must equal the receipt line base value'); END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_receipt_verify ON purchase.receipt;
CREATE CONSTRAINT TRIGGER trg_receipt_verify AFTER INSERT OR UPDATE ON purchase.receipt
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION purchase.receipt_verify();

-- تطبیق صورتحساب کارپوشه با فاکتور خرید یا صورت‌حساب تسویهٔ امانی (D4-3؛ FLOW-05): همان تأمین‌کننده/امانت‌گذار و taxid سازگار
CREATE OR REPLACE FUNCTION purchase.inbox_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE inv purchase.invoice; cs record;
BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.taxid <> OLD.taxid OR NEW.company_id <> OLD.company_id OR NEW.first_batch_id <> OLD.first_batch_id) THEN
    PERFORM core.raise_hk('HK_PUR_INBOX_IMMUTABLE', 'taxid, company and first batch are immutable');
  END IF;
  IF NEW.matched_invoice_id IS NOT NULL THEN
    SELECT * INTO inv FROM purchase.invoice i WHERE i.tenant_id = NEW.tenant_id AND i.id = NEW.matched_invoice_id;
    IF inv.status <> 'posted' OR (NEW.supplier_party_id IS NOT NULL AND inv.supplier_party_id <> NEW.supplier_party_id)
       OR (inv.supplier_taxid IS NOT NULL AND inv.supplier_taxid <> NEW.taxid) THEN
      PERFORM core.raise_hk('HK_PUR_INBOX_MATCH', 'match only a posted purchase invoice of the same supplier and taxid');
    END IF;
  END IF;
  -- صورتحساب امانت‌گذار برای مقدار فروش‌رفته (مدل خرید-فروش): فقط با صورت‌حساب تسویهٔ ثبت‌شدهٔ همان امانت‌گذار؛ هرگز فاکتور خرید تازه
  -- (پرداختنی دوبار)؛ اعتبار مالیات خرید ثبت tax.purchase_entry همان تسویه با این تطبیق «واجد شرایط» می‌شود (۰۷ §۵-۹-ب)
  IF to_jsonb(NEW) ? 'matched_settlement_id' AND (to_jsonb(NEW) ->> 'matched_settlement_id') IS NOT NULL THEN
    SELECT x.status, x.tax_model, x.party_id, x.consignor_taxid INTO cs FROM purchase.consignment_settlement x
     WHERE x.tenant_id = NEW.tenant_id AND x.id = (to_jsonb(NEW) ->> 'matched_settlement_id')::uuid;
    IF cs.status IS DISTINCT FROM 'posted' OR cs.tax_model <> 'principal' OR (NEW.supplier_party_id IS NOT NULL AND cs.party_id <> NEW.supplier_party_id)
       OR (cs.consignor_taxid IS NOT NULL AND cs.consignor_taxid <> NEW.taxid) THEN
      PERFORM core.raise_hk('HK_PUR_INBOX_MATCH', 'match only a posted principal-model consignment settlement of the same consignor and taxid');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_inbox_guard ON purchase.moadian_inbox_invoice;
CREATE TRIGGER trg_inbox_guard BEFORE INSERT OR UPDATE ON purchase.moadian_inbox_invoice
  FOR EACH ROW EXECUTE FUNCTION purchase.inbox_guard();

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['"order"','receipt','invoice','landed_cost_voucher','moadian_inbox_batch','moadian_inbox_invoice'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON purchase.%s', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON purchase.%s FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- ---------- شخص ادغام‌شده (CR-06 بخش ۰۴؛ RV-IT-04) ----------
-- سند تازه یا پیش‌نویس (و ثبت پیش‌نویس) به شخص بازنده اشاره نمی‌کند (HK_PARTY_MERGED)؛ سند ثبت‌شده به بازنده اشاره می‌ماند و ابطال،
-- برگشت‌حرکت و برگشت پورسانت آن آزاد است. برگشت/اصلاحی سند بازنده با جانشین او ثبت می‌شود (invoice_verify).
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('sales','order','customer_party_id','draft'), ('sales','order','salesperson_party_id','draft'),
      ('sales','delivery','customer_party_id','draft'), ('sales','invoice','customer_party_id','draft'),
      ('sales','invoice','salesperson_party_id','draft'), ('purchase','order','supplier_party_id','draft'),
      ('purchase','receipt','supplier_party_id','draft'), ('purchase','invoice','supplier_party_id','draft'),
      ('sales','invoice_line','salesperson_party_id','always'), ('sales','invoice_salesperson','party_id','always'),
      ('sales','pricing_rule','party_id','not_retired'), ('sales','commission_assignment','party_id','insert'),
      ('sales','commission_entry','party_id','not_reversal'), ('sales','credit_check','party_id','insert'),
      ('purchase','moadian_inbox_invoice','supplier_party_id','changed'), ('inventory','batch','supplier_party_id','changed'),
      ('inventory','serial','warranty_provider_party_id','changed_manual'), ('inventory','stock_move','party_id','not_reversal'),
      ('inventory','serial','sold_to_party_id','insert')       -- خریدار تاریخچهٔ مهاجرت (CR-MG26)
    ) AS v(sch, tbl, col, mode) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I.%I', 'trg_party_guard_' || r.col, r.sch, r.tbl);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %I.%I', 'trg_party_guard_upd_' || r.col, r.sch, r.tbl);
    EXECUTE format('CREATE TRIGGER %I BEFORE INSERT ON %I.%I FOR EACH ROW %s EXECUTE FUNCTION parties.child_party_guard(%L)',
                   'trg_party_guard_' || r.col, r.sch, r.tbl,
                   CASE WHEN r.mode = 'not_reversal' AND r.tbl = 'stock_move' THEN 'WHEN (NEW.reversal_of_move_id IS NULL)'
                        WHEN r.mode = 'not_reversal' THEN 'WHEN (NEW.reversal_of_id IS NULL)' ELSE '' END, r.col);
    -- changed_manual: فقط تغییر دستی (نه موتور سریال که ضامن را از catalog.v_sku کپی می‌کند و کالا خودش نگهبان شخص ادغام‌شده را دارد)
    IF r.mode IN ('draft','always','not_retired','changed','changed_manual') THEN
      EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON %I.%I FOR EACH ROW %s EXECUTE FUNCTION parties.child_party_guard(%L)',
                     'trg_party_guard_upd_' || r.col, r.sch, r.tbl,
                     CASE r.mode WHEN 'draft' THEN 'WHEN (OLD.status = ''draft'')'
                                 WHEN 'not_retired' THEN 'WHEN (NEW.status <> ''retired'')'
                                 WHEN 'changed' THEN format('WHEN (NEW.%I IS DISTINCT FROM OLD.%I)', r.col, r.col)
                                 WHEN 'changed_manual' THEN format('WHEN (NEW.%I IS DISTINCT FROM OLD.%I AND NEW.last_move_id IS NOT DISTINCT FROM OLD.last_move_id)',
                                                                   r.col, r.col)
                                 ELSE '' END, r.col);
    END IF;
  END LOOP;
END $$;

-- ---------- دفاع لایهٔ دوم دستیار (10:C-AS-02، C-AS-11): ثبت قطعی در تراکنش assistant/assistant_confirm رد می‌شود ----------
-- پیش‌نویس (مثلاً سفارش خرید با origin='assistant') آزاد است؛ درج حرکت/پورسانت و هر گذار سند به غیرپیش‌نویس نه.
-- جدول‌های فقط‌افزودنیِ ثبت قطعی با کمک‌تابع هسته core.attach_actor_via_guard (همان تریگر "0_actor_via_guard"؛ BEFORE INSERT).
-- override کنترل اعتبار (sales.credit_check) هم ثبت قطعی است. سرسندهای دارای گذار وضعیت همان تابع را با رویداد گسترده‌تر نگه
-- می‌دارند (کمک‌تابع فقط INSERT می‌گذارد و گذار پیش‌نویس ← ثبت‌شده را بی‌نگهبان می‌کرد؛ هم‌راستا با 20_ledger).
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES ('inventory.stock_move'), ('inventory.serial_move'), ('sales.commission_entry'),
                                 ('sales.credit_check')) v(tbl) LOOP
    PERFORM core.attach_actor_via_guard(r.tbl::regclass);
  END LOOP;
  FOR r IN SELECT * FROM (VALUES ('inventory.stock_doc'), ('inventory.count_session'), ('inventory.periodic_close'), ('sales.delivery'),
                                 ('sales.invoice'), ('sales."order"'), ('sales.gl_batch'), ('purchase."order"'), ('purchase.receipt'),
                                 ('purchase.invoice')) v(tbl) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS "0_actor_via_guard" ON %s', r.tbl);
    EXECUTE format('CREATE TRIGGER "0_actor_via_guard" BEFORE INSERT OR UPDATE ON %s FOR EACH ROW WHEN (NEW.status NOT IN (''draft'',''open'')) '
                   'EXECUTE FUNCTION core.forbid_actor_via()', r.tbl);
  END LOOP;
END $$;

-- ---------- درخواست تأیید در لحظهٔ قطعی‌شدن (RV-CORE-26؛ قرارداد core.approval_assert_approved) ----------
-- FK چهارستونی (approval_request_id, approval_subject_type, id) تضمین می‌کند درخواست مال «همین سند» است؛ این تریگر
-- تضمین می‌کند اگر سندی درخواست تأیید دارد، در گذار به وضعیت قطعی (یا تعویض درخواست در همان وضعیت) آن درخواست approved است.
-- TG_ARGV: [0] نوع موضوع، [1] ستون شناسهٔ موضوع، [2] ستون وضعیت، [3..] وضعیت‌های قطعی.
CREATE OR REPLACE FUNCTION inventory.approval_finalize_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE n jsonb := to_jsonb(NEW); v_req uuid; v_state text;
BEGIN
  v_req := (n ->> 'approval_request_id')::uuid;
  v_state := n ->> TG_ARGV[2];
  IF v_req IS NULL OR NOT (v_state = ANY (TG_ARGV[3:TG_NARGS - 1])) THEN RETURN NEW; END IF;
  IF TG_OP = 'UPDATE' AND (to_jsonb(OLD) ->> TG_ARGV[2]) IS NOT DISTINCT FROM v_state
     AND (to_jsonb(OLD) ->> 'approval_request_id')::uuid IS NOT DISTINCT FROM v_req THEN
    RETURN NEW;
  END IF;
  PERFORM core.approval_assert_approved(v_req, TG_ARGV[0], (n ->> TG_ARGV[1])::uuid);
  RETURN NEW;
END $$;
DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('inventory.stock_doc', 'INSERT OR UPDATE', '''inventory.stock_doc'', ''id'', ''status'', ''in_transit'', ''posted'''),
      ('sales."order"',       'INSERT OR UPDATE', '''sales.order'', ''id'', ''status'', ''open'', ''confirmed'''),
      ('sales.invoice',       'INSERT OR UPDATE', '''sales.invoice'', ''id'', ''status'', ''posted'''),
      ('sales.credit_check',  'INSERT',           '''sales.credit_override'', ''doc_id'', ''result'', ''overridden'''),
      ('purchase."order"',    'INSERT OR UPDATE', '''purchase.order'', ''id'', ''status'', ''approved'', ''confirmed'''),
      ('purchase.invoice',    'INSERT OR UPDATE', '''purchase.invoice'', ''id'', ''status'', ''posted''')) v(tbl, ev, args) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_approval_guard ON %s', r.tbl);
    EXECUTE format('CREATE TRIGGER trg_approval_guard BEFORE %s ON %s FOR EACH ROW EXECUTE FUNCTION inventory.approval_finalize_guard(%s)',
                   r.ev, r.tbl, r.args);
  END LOOP;
END $$;

-- ویو: کالای دریافتی صورتحساب‌نشده (GRNI)
CREATE OR REPLACE VIEW purchase.v_receipt_line_unbilled WITH (security_invoker = true) AS
SELECT rl.tenant_id, r.company_id, r.id AS receipt_id, rl.id AS receipt_line_id, r.supplier_party_id, rl.variant_id,
       rl.qty_base AS received_base,
       coalesce((SELECT sum(il.qty_base) FROM purchase.invoice_line il JOIN purchase.invoice i ON i.tenant_id = il.tenant_id AND i.id = il.invoice_id
                  WHERE il.tenant_id = rl.tenant_id AND il.receipt_line_id = rl.id AND i.status = 'posted' AND i.doc_kind = 'invoice'), 0) AS invoiced_base,
       rl.value_base
  FROM purchase.receipt_line rl JOIN purchase.receipt r ON r.tenant_id = rl.tenant_id AND r.id = rl.receipt_id
 WHERE r.status = 'posted';

-- =====================================================================
-- ۲۲. inventory — بازسازی مشتق‌ها پس از درون‌ریزی .hkx (قلاب صدور/ورود) و تعمیر
-- =====================================================================
CREATE OR REPLACE FUNCTION inventory.rebuild_derived(p_company_id uuid) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_t uuid := inventory.require_tenant(); v_run uuid; p record; v_first record; n integer := 0; v_added integer;
        v_snap jsonb; v_bad integer;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM core.company c WHERE c.tenant_id = v_t AND c.id = p_company_id) THEN
    PERFORM core.raise_hk('HK_INV_COMPANY_NOT_FOUND', 'company not found in the current tenant');
  END IF;
  DELETE FROM inventory.stock_balance b WHERE b.tenant_id = v_t AND b.company_id = p_company_id;
  INSERT INTO inventory.stock_balance (tenant_id, company_id, warehouse_id, item_id, variant_id, batch_id, consignment_agreement_id,
                                       qty, last_move_date)
  SELECT v_t, m.company_id, m.warehouse_id, m.item_id, m.variant_id, m.batch_id, m.consignment_agreement_id, sum(m.qty_base), max(m.move_date)
    FROM inventory.stock_move m WHERE m.tenant_id = v_t AND m.company_id = p_company_id
   GROUP BY m.company_id, m.warehouse_id, m.item_id, m.variant_id, m.batch_id, m.consignment_agreement_id;
  SELECT min(m.move_date) AS d INTO v_first FROM inventory.stock_move m WHERE m.tenant_id = v_t AND m.company_id = p_company_id;
  INSERT INTO inventory.repost_run (tenant_id, company_id, trigger_reason, gl_floor_date)
  VALUES (v_t, p_company_id, 'integrity', coalesce(v_first.d, current_date)) RETURNING id INTO v_run;
  -- استخرهای «کثیف» هنگام صدور (بازارزیابی در صف بود؛ RV-COM-18): فقط حرکت‌های پیش از نقطهٔ کثیف باید بی‌اصلاح بازتولید شوند؛
  -- اصلاح‌های از نقطهٔ کثیف به بعد همان کار معوق job است که این‌جا در همین run انجام می‌شود (سرویس قلاب، GL لایه‌های run را مثل
  -- ValuationService.repost ثبت می‌کند).
  FOR p IN SELECT c.id, c.dirty_from_date, c.dirty_from_seq FROM inventory.cost_pool c
            WHERE c.tenant_id = v_t AND c.company_id = p_company_id ORDER BY c.id LOOP
    DELETE FROM inventory.pool_checkpoint k WHERE k.tenant_id = v_t AND k.pool_id = p.id;
    SELECT s.move_date, s.posting_seq INTO v_first FROM inventory.stock_move s
     WHERE s.tenant_id = v_t AND s.pool_id = p.id ORDER BY s.move_date, s.posting_seq LIMIT 1;
    IF FOUND THEN
      SELECT coalesce(jsonb_object_agg(c.move_id::text, c.cost_status), '{}'::jsonb) INTO v_snap
        FROM inventory.move_cost_state c JOIN inventory.stock_move s ON s.tenant_id = c.tenant_id AND s.id = c.move_id
       WHERE c.tenant_id = v_t AND s.pool_id = p.id
         AND (p.dirty_from_date IS NULL OR (s.move_date, s.posting_seq) < (p.dirty_from_date, p.dirty_from_seq));
      UPDATE inventory.cost_pool SET dirty_from_date = v_first.move_date, dirty_from_seq = v_first.posting_seq, dirty_since = now()
       WHERE id = p.id;
      v_added := inventory.repost_pool(p.id, v_run, v_first.move_date);
      SELECT (SELECT count(*) FROM inventory.valuation_layer l JOIN inventory.stock_move s ON s.tenant_id = l.tenant_id AND s.id = l.move_id
               WHERE l.tenant_id = v_t AND l.repost_run_id = v_run AND l.pool_id = p.id
                 AND (p.dirty_from_date IS NULL OR (s.move_date, s.posting_seq) < (p.dirty_from_date, p.dirty_from_seq)))
           + (SELECT count(*) FROM inventory.stock_move s
               LEFT JOIN inventory.move_cost_state c ON c.tenant_id = s.tenant_id AND c.move_id = s.id
               WHERE s.tenant_id = v_t AND s.pool_id = p.id
                 AND (p.dirty_from_date IS NULL OR (s.move_date, s.posting_seq) < (p.dirty_from_date, p.dirty_from_seq))
                 AND (v_snap ->> s.id::text) IS DISTINCT FROM c.cost_status)
        INTO v_bad;
      IF v_bad > 0 THEN
        PERFORM core.raise_hk('HK_INV_REBUILD_MISMATCH', format('pool %s replay disagrees with imported layers (%s corrections)', p.id, v_bad));
      END IF;
    END IF;
    n := n + 1;
  END LOOP;
  UPDATE inventory.repost_run SET status = 'completed', finished_at = now() WHERE id = v_run;
  RETURN n;
END $$;
ALTER FUNCTION inventory.rebuild_derived(uuid) OWNER TO hk_inventory_definer;
COMMENT ON FUNCTION inventory.rebuild_derived(uuid) IS 'HK_DEFINER_REVIEWED: 05-commerce §5-3; import hook / repair, RLS-bound to app.tenant_id';
REVOKE ALL ON FUNCTION inventory.rebuild_derived(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION inventory.rebuild_derived(uuid) TO hk_app;

-- =====================================================================
-- ۲۲-ب. امانی — کالای امانی نزد ما (امانت‌گذار؛ consignment-in) و کالای ما نزد دیگران (امانت‌گیر؛ consignment-out)
--       تصمیم مالک D4-3 (docs/00-decisions.md، دور چهارم): کالا مال امانت‌گذار است و فروشگاه پس از فروش سهم او را تسویه
--       می‌کند؛ کالای امانی جزو دارایی و بهای موجودی فروشگاه نیست. سند: 05-commerce.md §۵-۱۸ (D-C33)، ناورداها INV-CSG-01..25.
--   * قرارداد (consignment_agreement + سطر تاریخ‌دار هر variant): جهت، مدل مالیاتی (خرید-فروش/حق‌العملی)، مبنای قیمت (بهای
--     توافقی یا درصد حق‌العمل از خالص فروش)، دورهٔ تسویه، قاعدهٔ برگشت، تحمل‌کنندهٔ کسری، ردیابی انتظامی.
--   * بُعد مالکیت در دفتر موجودی: stock_move.consignment_agreement_id (NULL = مال خود فروشگاه). حرکت امانی استخر، لایهٔ ارزش،
--     حساب موجودی و بهای تمام‌شدهٔ میانگین/FIFO ندارد (valuation_rule = 'none')؛ موجودی جاری کلید مالکیت دارد.
--   * سند امانی (رسید، برگشت به امانت‌گذار، تعدیل/کسری، انتقال) و ردیف تعهد (consignment_entry، فقط‌افزودنی) برای هر حرکت
--     امانی فروش، برگشت از فروش و کسری به عهدهٔ نگه‌دارنده؛ صورت‌حساب تسویه (purchase) ردیف‌های تعهد را به قلم پرداختنی
--     تأمین‌کننده تبدیل می‌کند؛ گزارش فروش امانت‌گیر (sales) فاکتور فروش به امانت‌گیر را می‌سازد.
-- =====================================================================

-- ---------- قرارداد امانی ----------
CREATE TABLE IF NOT EXISTS inventory.consignment_agreement (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  direction             text NOT NULL CHECK (direction IN ('in','out')),      -- in: کالای امانی نزد ما؛ out: کالای ما نزد امانت‌گیر
  party_id              uuid NOT NULL,                                        -- امانت‌گذار (in) یا امانت‌گیر (out)
  code                  text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{0,39}$'),
  title                 text CHECK (title = core.fa_normalize_text(title) AND char_length(title) BETWEEN 1 AND 200),
  status                text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','active','suspended','closed')),
  valid_from            date NOT NULL,
  valid_to              date,
  -- principal: فروشگاه به نام خود می‌فروشد و امانت‌گذار به فروشگاه صورتحساب می‌دهد (پیش‌فرض)؛ agency: حق‌العمل‌کاری (⚠ مشاور)
  tax_model             text NOT NULL DEFAULT 'principal' CHECK (tax_model IN ('principal','agency')),
  pricing_basis         text NOT NULL DEFAULT 'agreed_cost' CHECK (pricing_basis IN ('agreed_cost','commission')),   -- پیش‌فرض سطرها
  commission_percent    numeric(9,6) CHECK (commission_percent >= 0 AND commission_percent < 100),
  currency              char(3) NOT NULL REFERENCES ref.currency(code),
  settlement_period     text NOT NULL DEFAULT 'monthly' CHECK (settlement_period IN ('weekly','biweekly','monthly','quarterly','on_demand')),
  payment_days          smallint NOT NULL DEFAULT 0 CHECK (payment_days BETWEEN 0 AND 365),
  return_policy         text NOT NULL DEFAULT 'any_time' CHECK (return_policy IN ('any_time','period_end','not_allowed')),
  -- کسری انبارگردانی: holder = نگه‌دارنده (فروشگاه برای in، امانت‌گیر برای out) می‌پردازد؛ owner = مالک کالا تحمل می‌کند
  shrinkage_bearer      text NOT NULL DEFAULT 'holder' CHECK (shrinkage_bearer IN ('holder','owner')),
  memo_tracking         boolean NOT NULL DEFAULT false,                       -- ثبت انتظامی (۸۱۰۳/۸۲۰۳) به ارزش مرجع
  warehouse_id          uuid,                                                 -- out: انبار امانت‌گیر (kind=consignee)؛ in: انبار پیش‌فرض دریافت
  moadian_contract_uid  text CHECK (moadian_contract_uid ~ '^[0-9A-Za-z-]{4,64}$'),   -- ⚠ شناسهٔ یکتای قرارداد حق‌العمل‌کاری در کارپوشه
  notes                 text CHECK (notes = core.fa_normalize_text(notes)),
  activated_at          timestamptz,
  activated_by          uuid,
  closed_at             timestamptz,
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  row_version           integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, company_id, code),
  FOREIGN KEY (tenant_id, company_id) REFERENCES core.company(tenant_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, activated_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT consign_agreement_validity CHECK (valid_to IS NULL OR valid_to >= valid_from),
  CONSTRAINT consign_agreement_basis CHECK ((pricing_basis = 'commission') = (commission_percent IS NOT NULL)),
  -- حق‌العمل‌کاری فقط کالای امانی نزد ما با مبنای کمیسیونی؛ امانت‌گیرِ حق‌العمل‌کارِ ما (out + agency) در v1 نیست (⚠ §۵-۱۸)
  CONSTRAINT consign_agreement_agency CHECK (tax_model <> 'agency' OR (pricing_basis = 'commission' AND direction = 'in')),
  CONSTRAINT consign_agreement_out_shape CHECK ((direction = 'in' OR warehouse_id IS NOT NULL) AND (direction = 'in' OR NOT memo_tracking)),
  -- حق‌العمل‌کاری نزد ما: صورتحساب مؤدیان شناسهٔ قرارداد ثبت‌شده در کارپوشه را می‌خواهد (⚠ پژوهش §۵-۱۸؛ مشاور مالیاتی)
  CONSTRAINT consign_agreement_agency_uid CHECK (status = 'draft' OR tax_model <> 'agency' OR direction <> 'in' OR moadian_contract_uid IS NOT NULL),
  -- پیش‌نویس هرگز فعال نشده؛ فعال/معلق فعال شده؛ بسته یا پس از فعالیت یا پیش‌نویسِ کنارگذاشته (draft → closed)
  CONSTRAINT consign_agreement_activation CHECK ((status = 'draft' AND activated_at IS NULL) OR (status IN ('active','suspended') AND activated_at IS NOT NULL)
                                                 OR status = 'closed'),
  CONSTRAINT consign_agreement_closed CHECK ((status = 'closed') = (closed_at IS NOT NULL))
);
SELECT core.enable_tenant_rls('inventory.consignment_agreement');
-- ارتقا: قید نسخهٔ پیشین گذار مجاز draft → closed را ناممکن می‌کرد (بسته بی activated_at)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.consignment_agreement'::regclass AND conname = 'consign_agreement_activation'
                    AND pg_get_constraintdef(oid) LIKE '%closed%') THEN
    ALTER TABLE inventory.consignment_agreement DROP CONSTRAINT IF EXISTS consign_agreement_activation;
    ALTER TABLE inventory.consignment_agreement ADD CONSTRAINT consign_agreement_activation
      CHECK ((status = 'draft' AND activated_at IS NULL) OR (status IN ('active','suspended') AND activated_at IS NOT NULL) OR status = 'closed');
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS consign_agreement_party_idx ON inventory.consignment_agreement (tenant_id, company_id, party_id, direction, status);

-- سطر قرارداد: شرایط هر variant از تاریخ مؤثر (نسخهٔ تازه = سطر تازه با تاریخ بعدی؛ سطر پس از درج فقط غیرفعال می‌شود)
CREATE TABLE IF NOT EXISTS inventory.consignment_agreement_line (
  tenant_id           uuid NOT NULL REFERENCES core.tenant(id),
  id                  uuid NOT NULL DEFAULT uuidv7(),
  agreement_id        uuid NOT NULL,
  item_id             uuid NOT NULL,
  variant_id          uuid NOT NULL,
  effective_from      date NOT NULL,
  pricing_basis       text NOT NULL CHECK (pricing_basis IN ('agreed_cost','commission')),
  agreed_unit_cost    core.rate CHECK (agreed_unit_cost >= 0),        -- هر واحد پایه به ارز قرارداد؛ out: قیمت توافقی فروش به امانت‌گیر
  commission_percent  numeric(9,6) CHECK (commission_percent >= 0 AND commission_percent < 100),
  reference_price     core.rate CHECK (reference_price >= 0),         -- قیمت فروش پیشنهادی امانت‌گذار (ارزش انتظامی و کسری کمیسیونی)
  is_active           boolean NOT NULL DEFAULT true,
  created_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, agreement_id, id),
  UNIQUE (tenant_id, agreement_id, variant_id, effective_from),
  FOREIGN KEY (tenant_id, agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  CONSTRAINT consign_line_basis CHECK ((pricing_basis = 'agreed_cost') = (agreed_unit_cost IS NOT NULL)
                                       AND (pricing_basis = 'commission') = (commission_percent IS NOT NULL))
);
SELECT core.enable_tenant_rls('inventory.consignment_agreement_line');
CREATE INDEX IF NOT EXISTS consign_line_variant_idx ON inventory.consignment_agreement_line (tenant_id, variant_id, effective_from);

-- ---------- بُعد مالکیت روی جدول‌های موجود (ارتقای امن و idempotent؛ ستون‌ها کنار CREATE TABLE هر جدول افزوده می‌شوند) ----------
-- انبار امانت‌گیر (out): کالای خودمان نزد عامل؛ همیشه block؛ شخص امانت‌گیر
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.warehouse'::regclass AND conname = 'warehouse_kind_check'
                    AND pg_get_constraintdef(oid) LIKE '%consignee%') THEN
    ALTER TABLE inventory.warehouse DROP CONSTRAINT IF EXISTS warehouse_kind_check;
    ALTER TABLE inventory.warehouse ADD CONSTRAINT warehouse_kind_check CHECK (kind IN ('standard','transit','consignee'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.warehouse'::regclass AND conname = 'warehouse_consignee_shape') THEN
    ALTER TABLE inventory.warehouse ADD CONSTRAINT warehouse_consignee_shape
      CHECK ((kind = 'consignee') = (consignee_party_id IS NOT NULL) AND (kind <> 'consignee' OR negative_policy = 'block'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.warehouse'::regclass AND conname = 'warehouse_consignee_party_fk') THEN
    ALTER TABLE inventory.warehouse ADD CONSTRAINT warehouse_consignee_party_fk
      FOREIGN KEY (tenant_id, consignee_party_id) REFERENCES parties.party(tenant_id, id);
  END IF;
END $$;

-- حرکت: مالکیت = قرارداد ورودی (NULL = مال فروشگاه)؛ حرکت امانی بی‌استخر، بی‌قاعدهٔ ارزیابی (none) و بی‌حساب GL
ALTER TABLE inventory.stock_move ALTER COLUMN pool_id DROP NOT NULL;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_move'::regclass AND conname = 'stock_move_move_kind_check'
                    AND pg_get_constraintdef(oid) LIKE '%consign_receipt%') THEN
    ALTER TABLE inventory.stock_move DROP CONSTRAINT IF EXISTS stock_move_move_kind_check;
    ALTER TABLE inventory.stock_move ADD CONSTRAINT stock_move_move_kind_check CHECK (move_kind IN (
      'receipt','purchase_return','sale_issue','sale_return','transfer_out','transfer_in','adjust_in','adjust_out','production_in',
      'production_out','backflush','consumption','waste','opening','consign_receipt','consign_return'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_move'::regclass AND conname = 'stock_move_valuation_rule_check'
                    AND pg_get_constraintdef(oid) LIKE '%''none''%') THEN
    ALTER TABLE inventory.stock_move DROP CONSTRAINT IF EXISTS stock_move_valuation_rule_check;
    ALTER TABLE inventory.stock_move ADD CONSTRAINT stock_move_valuation_rule_check
      CHECK (valuation_rule IN ('input','pool_out','pool_in','source','reverse','components','none'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_move'::regclass AND conname = 'stock_move_consignment_rule') THEN
    -- INV-CSG-01: حرکت امانی (جز برگشتِ برگشت‌خورده‌ها) none و حرکت خود فروشگاه هرگز none؛ استخر فقط برای کالای خود فروشگاه
    ALTER TABLE inventory.stock_move ADD CONSTRAINT stock_move_consignment_rule
      CHECK ((valuation_rule = 'none') = (consignment_agreement_id IS NOT NULL AND reversal_of_move_id IS NULL)
             AND (pool_id IS NULL) = (consignment_agreement_id IS NOT NULL));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_move'::regclass AND conname = 'stock_move_consignment_no_value') THEN
    ALTER TABLE inventory.stock_move ADD CONSTRAINT stock_move_consignment_no_value
      CHECK ((consignment_agreement_id IS NULL OR (asset_account_id IS NULL AND contra_posting_key IS NULL AND input_value IS NULL
                                                   AND input_unit_cost IS NULL AND cost_source_move_id IS NULL AND cost_group_id IS NULL))
             AND (move_kind NOT IN ('consign_receipt','consign_return') OR consignment_agreement_id IS NOT NULL));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_move'::regclass AND conname = 'stock_move_consignment_agreement_fk') THEN
    ALTER TABLE inventory.stock_move ADD CONSTRAINT stock_move_consignment_agreement_fk
      FOREIGN KEY (tenant_id, company_id, consignment_agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id);
  END IF;
END $$;
CREATE INDEX IF NOT EXISTS stock_move_consignment_idx ON inventory.stock_move (tenant_id, consignment_agreement_id, variant_id, move_date)
  WHERE consignment_agreement_id IS NOT NULL;

-- موجودی جاری: کلید (انبار، SKU، بچ، مالکیت)
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_balance'::regclass
                AND conname = 'stock_balance_tenant_id_warehouse_id_variant_id_batch_id_key') THEN
    ALTER TABLE inventory.stock_balance DROP CONSTRAINT stock_balance_tenant_id_warehouse_id_variant_id_batch_id_key;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_balance'::regclass AND conname = 'stock_balance_key') THEN
    ALTER TABLE inventory.stock_balance ADD CONSTRAINT stock_balance_key
      UNIQUE NULLS NOT DISTINCT (tenant_id, warehouse_id, variant_id, batch_id, consignment_agreement_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.stock_balance'::regclass AND conname = 'stock_balance_consignment_agreement_fk') THEN
    ALTER TABLE inventory.stock_balance ADD CONSTRAINT stock_balance_consignment_agreement_fk
      FOREIGN KEY (tenant_id, company_id, consignment_agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id);
  END IF;
END $$;

-- سطر فاکتور: مالکیتی که هنگام قیمت‌گذاری/صدور معلوم است (variant «فقط امانی»؛ اجباری برای قرارداد حق‌العملی؛ INV-CSG-06)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'sales.invoice_line'::regclass AND conname = 'invoice_line_consignment_agreement_fk') THEN
    ALTER TABLE sales.invoice_line ADD CONSTRAINT invoice_line_consignment_agreement_fk
      FOREIGN KEY (tenant_id, consignment_agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, id);
  END IF;
  -- نوع سطر حق‌العمل امانی (فاکتور حق‌العمل به امانت‌گذار؛ INV-CSG-09): قید هم‌نام پایگاه نسخهٔ پیشین با فهرست تازه بازساخته می‌شود
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'sales.invoice_line'::regclass AND conname = 'invoice_line_line_kind_check'
                    AND pg_get_constraintdef(oid) LIKE '%consignment_fee%') THEN
    ALTER TABLE sales.invoice_line DROP CONSTRAINT IF EXISTS invoice_line_line_kind_check;
    ALTER TABLE sales.invoice_line ADD CONSTRAINT invoice_line_line_kind_check
      CHECK (line_kind IN ('goods','service_charge','installment_markup','consignment_fee'));
  END IF;
END $$;

-- ---------- سند امانی: رسید از امانت‌گذار، برگشت به امانت‌گذار، تعدیل/کسری، انتقال بین انبارهای خودمان ----------
CREATE TABLE IF NOT EXISTS inventory.consignment_doc (
  tenant_id          uuid NOT NULL REFERENCES core.tenant(id),
  id                 uuid NOT NULL DEFAULT uuidv7(),
  company_id         uuid NOT NULL,
  branch_id          uuid,
  agreement_id       uuid NOT NULL,
  -- reclass (CSG-AT-13، FLOW-03): جابه‌جایی مالکیت بی جابه‌جایی کالا — in: فروش آفلاین مازاد variant مختلط که به کالای خود فروشگاه
  -- خورد ولی کالای امانت‌گذار بود (مصرف امانی)؛ out: خرید کالای امانی مانده به‌دست فروشگاه (buyout). فقط مدل خرید-فروش.
  doc_type           text NOT NULL CHECK (doc_type IN ('receipt','return','adjustment','transfer','reclass')),
  status             text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date           date NOT NULL,
  number_issued_id   uuid,
  doc_no             text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  warehouse_id       uuid NOT NULL,
  to_warehouse_id    uuid,
  origin             text NOT NULL DEFAULT 'online' CHECK (origin IN ('online','migration')),   -- migration: افتتاحیهٔ کالای امانی
  consignor_ref      text CHECK (char_length(consignor_ref) BETWEEN 1 AND 100),               -- شمارهٔ حواله/بارنامهٔ امانت‌گذار
  count_session_id   uuid,
  reason_code        text CHECK (reason_code ~ '^[a-z][a-z0-9_]{1,40}$'),
  gl_journal_id      uuid,          -- سند انتظامی و تعهد کسری (source_module='inventory')؛ فقط اگر مبلغی هست
  cancel_journal_id  uuid,
  description        text CHECK (description = core.fa_normalize_text(description)),
  posted_by          uuid,
  posted_at          timestamptz,
  cancelled_by       uuid,
  cancelled_at       timestamptz,
  cancel_reason      text,
  created_by         uuid,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  row_version        integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, to_warehouse_id) REFERENCES inventory.warehouse(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, count_session_id) REFERENCES inventory.count_session(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT consign_doc_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  CONSTRAINT consign_doc_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)
                                       AND (status <> 'cancelled' OR gl_journal_id IS NULL OR cancel_journal_id IS NOT NULL)),
  CONSTRAINT consign_doc_transfer CHECK ((doc_type = 'transfer') = (to_warehouse_id IS NOT NULL)
                                         AND (to_warehouse_id IS NULL OR to_warehouse_id <> warehouse_id)),
  CONSTRAINT consign_doc_migration CHECK (origin = 'online' OR doc_type = 'receipt')
);
SELECT core.enable_tenant_rls('inventory.consignment_doc');
CREATE INDEX IF NOT EXISTS consign_doc_agreement_idx ON inventory.consignment_doc (tenant_id, agreement_id, doc_date);

CREATE TABLE IF NOT EXISTS inventory.consignment_doc_line (
  tenant_id     uuid NOT NULL REFERENCES core.tenant(id),
  id            uuid NOT NULL DEFAULT uuidv7(),
  doc_id        uuid NOT NULL,
  line_no       integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id       uuid NOT NULL,
  variant_id    uuid NOT NULL,
  uom_id        uuid NOT NULL,
  qty           core.qty NOT NULL CHECK (qty > 0),
  qty_base      core.qty NOT NULL CHECK (qty_base > 0),
  direction     text NOT NULL CHECK (direction IN ('in','out')),     -- رسید in؛ برگشت و انتقال out؛ تعدیل هر دو
  batch_id      uuid,
  bundle_id     uuid,
  reason_code   text CHECK (reason_code ~ '^[a-z][a-z0-9_]{1,40}$'),
  description   text CHECK (description = core.fa_normalize_text(description)),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, doc_id, line_no),
  FOREIGN KEY (tenant_id, doc_id) REFERENCES inventory.consignment_doc(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, item_id, uom_id) REFERENCES catalog.item_uom(tenant_id, item_id, uom_id),
  FOREIGN KEY (tenant_id, item_id, batch_id) REFERENCES inventory.batch(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, bundle_id) REFERENCES inventory.tracking_bundle(tenant_id, id)
);
SELECT core.enable_tenant_rls('inventory.consignment_doc_line');

-- ---------- ردیف تعهد به امانت‌گذار (فقط‌افزودنی): یکی برای هر حرکت امانی فروش، برگشت از فروش یا کسری به عهدهٔ نگه‌دارنده ----------
-- مبالغ به ارز پایه و علامت‌دار (فروش مثبت، برگشت و برگشتِ ابطال منفی). liability_base = مبلغی که صورت‌حساب تسویه به پرداختنی
-- امانت‌گذار تبدیل می‌کند: مدل خرید-فروش = بهای توافقی × مقدار یا خالص فروش منهای حق‌العمل (پیش از مالیات صورتحساب امانت‌گذار)؛ مدل
-- حق‌العملی = تمام پول فروش (خالص + مالیات) که حق‌العمل آن را فاکتور حق‌العمل جدا مطالبه می‌کند؛ کسری = ارزش تسویهٔ سطر.
CREATE TABLE IF NOT EXISTS inventory.consignment_entry (
  tenant_id             uuid NOT NULL REFERENCES core.tenant(id),
  id                    uuid NOT NULL DEFAULT uuidv7(),
  company_id            uuid NOT NULL,
  agreement_id          uuid NOT NULL,
  agreement_line_id     uuid NOT NULL,
  party_id              uuid NOT NULL,
  -- consumed/buyout: سند reclass (مصرف امانی پس از فروش آفلاین مازاد؛ خرید کالای امانی به‌دست فروشگاه)؛ shrinkage منفی = بازیافت کسری
  entry_kind            text NOT NULL CHECK (entry_kind IN ('sale','sale_return','shrinkage','consumed','buyout')),
  move_id               uuid NOT NULL,
  reversal_of_entry_id  uuid,
  entry_date            date NOT NULL,
  qty_base              core.qty NOT NULL CHECK (qty_base <> 0),
  sale_net_base         core.amount NOT NULL DEFAULT 0,
  sale_tax_base         core.amount NOT NULL DEFAULT 0,
  commission_base       core.amount NOT NULL DEFAULT 0,
  liability_base        core.amount NOT NULL,
  source_module         text NOT NULL CHECK (source_module ~ '^[a-z][a-z0-9_]{1,30}$'),
  source_doc_type       text NOT NULL CHECK (source_doc_type ~ '^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$'),
  source_doc_id         uuid NOT NULL,
  source_line_id        uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, move_id),
  FOREIGN KEY (tenant_id, company_id, agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, agreement_id, agreement_line_id) REFERENCES inventory.consignment_agreement_line(tenant_id, agreement_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, move_id) REFERENCES inventory.stock_move(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, reversal_of_entry_id) REFERENCES inventory.consignment_entry(tenant_id, id),
  CONSTRAINT consign_entry_shrinkage CHECK (entry_kind IN ('sale','sale_return') OR (sale_net_base = 0 AND sale_tax_base = 0 AND commission_base = 0))
);
SELECT core.enable_tenant_rls('inventory.consignment_entry');
SELECT core.make_append_only('inventory.consignment_entry');
CREATE UNIQUE INDEX IF NOT EXISTS consign_entry_one_reversal ON inventory.consignment_entry (tenant_id, reversal_of_entry_id)
  WHERE reversal_of_entry_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS consign_entry_doc_idx ON inventory.consignment_entry (tenant_id, source_doc_id);
CREATE INDEX IF NOT EXISTS consign_entry_agreement_idx ON inventory.consignment_entry (tenant_id, agreement_id, entry_date);
CREATE INDEX IF NOT EXISTS consign_entry_line_idx ON inventory.consignment_entry (tenant_id, source_line_id) WHERE source_line_id IS NOT NULL;
-- ارتقای پایگاه نسخهٔ پیشین (idempotent): فهرست تازهٔ نوع سند و نوع ردیف (reclass، consumed، buyout)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.consignment_doc'::regclass AND conname = 'consignment_doc_doc_type_check'
                    AND pg_get_constraintdef(oid) LIKE '%reclass%') THEN
    ALTER TABLE inventory.consignment_doc DROP CONSTRAINT IF EXISTS consignment_doc_doc_type_check;
    ALTER TABLE inventory.consignment_doc ADD CONSTRAINT consignment_doc_doc_type_check
      CHECK (doc_type IN ('receipt','return','adjustment','transfer','reclass'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.consignment_entry'::regclass AND conname = 'consignment_entry_entry_kind_check'
                    AND pg_get_constraintdef(oid) LIKE '%buyout%') THEN
    ALTER TABLE inventory.consignment_entry DROP CONSTRAINT IF EXISTS consignment_entry_entry_kind_check;
    ALTER TABLE inventory.consignment_entry ADD CONSTRAINT consignment_entry_entry_kind_check
      CHECK (entry_kind IN ('sale','sale_return','shrinkage','consumed','buyout'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'inventory.consignment_entry'::regclass AND conname = 'consign_entry_shrinkage'
                    AND pg_get_constraintdef(oid) LIKE '%sale_return%') THEN
    ALTER TABLE inventory.consignment_entry DROP CONSTRAINT IF EXISTS consign_entry_shrinkage;
    ALTER TABLE inventory.consignment_entry ADD CONSTRAINT consign_entry_shrinkage
      CHECK (entry_kind IN ('sale','sale_return') OR (sale_net_base = 0 AND sale_tax_base = 0 AND commission_base = 0));
  END IF;
END $$;

-- ---------- توابع کمکی امانی ----------
-- سطر مؤثر قرارداد برای یک variant در یک تاریخ (آخرین effective_from ≤ تاریخ؛ فعال یا غیرفعال: مبالغ همیشه از همان سطر)
CREATE OR REPLACE FUNCTION inventory.consignment_line_on(p_agreement_id uuid, p_variant_id uuid, p_date date)
RETURNS inventory.consignment_agreement_line
LANGUAGE sql STABLE AS $$
  SELECT l.* FROM inventory.consignment_agreement_line l
   WHERE l.agreement_id = p_agreement_id AND l.variant_id = p_variant_id AND l.effective_from <= p_date
   ORDER BY l.effective_from DESC LIMIT 1
$$;

-- ارزش انتظامی هر واحد (بهای توافقی؛ در مبنای کمیسیونی قیمت مرجع) و ارزش تسویهٔ هر واحد کسری (بهای توافقی؛ در مبنای
-- کمیسیونی قیمت مرجع منهای حق‌العمل)
CREATE OR REPLACE FUNCTION inventory.consignment_memo_unit(l inventory.consignment_agreement_line) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
  SELECT coalesce(CASE l.pricing_basis WHEN 'agreed_cost' THEN l.agreed_unit_cost ELSE l.reference_price END, 0)
$$;
CREATE OR REPLACE FUNCTION inventory.consignment_settle_unit(l inventory.consignment_agreement_line) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE l.pricing_basis WHEN 'agreed_cost' THEN l.agreed_unit_cost
              ELSE round(coalesce(l.reference_price, 0) * (100 - l.commission_percent) / 100, 6) END
$$;

-- سطر مرجع انتظامی (CSG-AT-17، D4R-DB-06): نخستین سطر (کوچک‌ترین effective_from) قرارداد برای variant. حساب‌های انتظامی هر حرکت
-- ورود و خروج کالای امانی را به همین یک ارزش ثابت می‌سنجند، پس ۸۱۰۳/۸۲۰۳ با موجودی صفر صفر می‌شود و همیشه برابر
-- Σ v_consigned_stock.memo_value است؛ نسخهٔ تازهٔ شرایط مبالغ تعهد و تسویه را عوض می‌کند، نه ارزش انتظامی (اطلاعاتی، بیرون از ترازنامه).
-- سطر پس از درج تغییر نمی‌کند و تاریخ‌گذشته درج نمی‌شود (نگهبان سطر)، پس این سطر برای همیشه ثابت است.
CREATE OR REPLACE FUNCTION inventory.consignment_memo_line(p_agreement_id uuid, p_variant_id uuid)
RETURNS inventory.consignment_agreement_line
LANGUAGE sql STABLE AS $$
  SELECT l.* FROM inventory.consignment_agreement_line l
   WHERE l.agreement_id = p_agreement_id AND l.variant_id = p_variant_id
   ORDER BY l.effective_from LIMIT 1
$$;

-- کسری به عهدهٔ نگه‌دارندهٔ هنوز بازیافت‌نشده (FLOW-02، RA-06؛ INV-CSG-11): هر ردیف کسری زندهٔ قرارداد و variant یک «لات» با مقدار و ارزش
-- تسویهٔ خودش است و هر بازیافت زنده لات‌ها را به ترتیب ثبت (FIFO، posting_seq) مصرف می‌کند؛ کسری یا بازیافت ابطال‌شده شمرده نمی‌شود.
-- خروجی: مقدار باز، ارزش باز (سهم لات نیمه‌مصرف با گرد کردن به واحد خرد) و سطر قرارداد قدیمی‌ترین لات باز. p_except_doc_ids: سندهایی که
-- راستی‌آزمایی می‌شوند؛ p_recover: مقداری که فرض می‌شود همین حالا بازیافت شده (ارزش بازیافت = ارزش باز پیش از آن منهای پس از آن)
DROP FUNCTION IF EXISTS inventory.consignment_shrinkage_outstanding(uuid, uuid, uuid);
DROP FUNCTION IF EXISTS inventory.consignment_shrinkage_line(uuid, uuid, uuid);
CREATE OR REPLACE FUNCTION inventory.consignment_shrinkage_open(p_agreement_id uuid, p_variant_id uuid, p_except_doc_ids uuid[] DEFAULT '{}',
                                                                p_recover numeric DEFAULT 0)
RETURNS TABLE (qty numeric, value numeric, next_line_id uuid)
LANGUAGE sql STABLE AS $$
  WITH e AS (
    SELECT x.agreement_line_id, x.qty_base, x.liability_base, m.posting_seq, inventory.company_minor(x.company_id) AS bm
      FROM inventory.consignment_entry x JOIN inventory.stock_move m ON m.tenant_id = x.tenant_id AND m.id = x.move_id
     WHERE x.agreement_id = p_agreement_id AND m.variant_id = p_variant_id AND x.entry_kind = 'shrinkage' AND x.reversal_of_entry_id IS NULL
       AND x.source_doc_id <> ALL (p_except_doc_ids)
       AND NOT EXISTS (SELECT 1 FROM inventory.consignment_entry r WHERE r.tenant_id = x.tenant_id AND r.reversal_of_entry_id = x.id)),
  u AS (SELECT coalesce(-sum(e.qty_base) FILTER (WHERE e.qty_base < 0), 0) + p_recover AS q FROM e),
  lot AS (
    SELECT s.*, least(s.qty_base, greatest(s.cum - u.q, 0)) AS open_q
      FROM (SELECT e.*, sum(e.qty_base) OVER (ORDER BY e.posting_seq) AS cum FROM e WHERE e.qty_base > 0) s, u)
  SELECT coalesce(sum(lot.open_q), 0), coalesce(sum(round(lot.liability_base * lot.open_q / lot.qty_base, lot.bm)), 0),
         (array_agg(lot.agreement_line_id ORDER BY lot.posting_seq) FILTER (WHERE lot.open_q > 0))[1]
    FROM lot
$$;

-- ناوردای کسری (RA-06؛ INV-CSG-11): جمع مقدار و بدهی ردیف‌های زندهٔ کسری و بازیافت = مقدار و ارزش باز لات‌ها (پس مقدار باز صفر ⇒ بدهی کسری
-- صفر). خروجی NULL = درست
CREATE OR REPLACE FUNCTION inventory.consignment_shrinkage_problem(p_agreement_id uuid, p_variant_id uuid) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT format('live shortage entries %s worth %s, open shortage %s worth %s', t.q, t.v, o.qty, o.value)
    FROM (SELECT coalesce(sum(e.qty_base), 0) AS q, coalesce(sum(e.liability_base), 0) AS v
            FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
           WHERE e.agreement_id = p_agreement_id AND m.variant_id = p_variant_id AND e.entry_kind = 'shrinkage') t,
         inventory.consignment_shrinkage_open(p_agreement_id, p_variant_id) o
   WHERE (t.q, t.v) IS DISTINCT FROM (o.qty, o.value)
$$;

-- مبالغ GL امانی سند(ها) به تفکیک کلید (D4-3؛ INV-CSG-08): تعهد مدل خرید-فروش (بد بهای تمام‌شدهٔ کالای امانی / بس بدهی کالای امانی
-- فروش‌رفته؛ فروش، برگشت و مصرف امانی سند reclass)، کسری به عهدهٔ نگه‌دارنده (بد کسری / بس همان بدهی؛ بازیافت قرینه)، خرید کالای
-- امانی (buyout: فقط بس بدهی؛ بدهکار موجودی خود فروشگاه از حرکت ورود همان سند) و ارزش انتظامی حرکت‌های قراردادهای دارای ردیابی
-- انتظامی (stock_move.memo_value: تغییر «موجودی × ارزش ثابت سطر مرجع انتظامی»؛ RA-14). مدل حق‌العملی در سند فروش است
-- (sales.consignment_gl_part). p_reversals: فقط ردیف‌ها و حرکت‌های برگشت (ابطال).
CREATE OR REPLACE FUNCTION inventory.consignment_gl_expected(p_doc_ids uuid[], p_reversals boolean) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  WITH e AS (
    SELECT x.entry_kind, x.liability_base, a.tax_model
      FROM inventory.consignment_entry x
      JOIN inventory.consignment_agreement a ON a.tenant_id = x.tenant_id AND a.id = x.agreement_id
     WHERE x.source_doc_id = ANY (p_doc_ids) AND (x.reversal_of_entry_id IS NOT NULL) = p_reversals),
  m AS (
    SELECT s.memo_value AS v
      FROM inventory.stock_move s
     WHERE s.source_doc_id = ANY (p_doc_ids) AND (s.reversal_of_move_id IS NOT NULL) = p_reversals AND s.memo_value IS NOT NULL)
  SELECT jsonb_build_object(
    'inventory.consignment_cogs',      coalesce((SELECT sum(liability_base) FROM e WHERE entry_kind IN ('sale','sale_return','consumed')
                                                                                AND tax_model = 'principal'), 0),
    'inventory.consignment_shrinkage', coalesce((SELECT sum(liability_base) FROM e WHERE entry_kind = 'shrinkage'), 0),
    'inventory.consignment_accrued',  -coalesce((SELECT sum(liability_base) FROM e WHERE entry_kind IN ('shrinkage','buyout') OR tax_model = 'principal'), 0),
    'inventory.consigned_in_memo',        coalesce((SELECT sum(v) FROM m), 0),
    'inventory.consigned_in_memo_contra', -coalesce((SELECT sum(v) FROM m), 0))
$$;

-- ابطال: هر ردیف تعهدِ سند برگشت خورده باشد (INV-CSG-07)
CREATE OR REPLACE FUNCTION inventory.assert_consignment_reversals(p_doc_id uuid) RETURNS void
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM inventory.consignment_entry e
              WHERE e.source_doc_id = p_doc_id AND e.reversal_of_entry_id IS NULL
                AND NOT EXISTS (SELECT 1 FROM inventory.consignment_entry r WHERE r.tenant_id = e.tenant_id AND r.reversal_of_entry_id = e.id)) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ENTRY_REVERSAL', 'every consignment liability entry of a cancelled document must be reversed');
  END IF;
END $$;

-- ---------- تخصیص مالکیت در فروش (قطعی؛ D4-3، INV-CSG-06) ----------
-- variant که هم موجودی خود فروشگاه و هم موجودی امانی دارد: سرویس فروش و ثبت رسید صندوق (سرور، نه دستگاه) مقدار هر سطر را با این تابع
-- میان مالکیت‌ها پخش می‌کند و برای هر سهم یک حرکت می‌سازد. ترتیب = تنظیم inventory.consignment.consume_order (پیش‌فرض owned_first)؛
-- قراردادها به ترتیب FIFO قرارداد (activated_at، سپس code). مالکیت اعلام‌شدهٔ سطر (variant «فقط امانی» حق‌العملی) همهٔ مقدار را
-- می‌برد. قرارداد ورودی فعال یا معلق همان شرکت مصرف می‌شود اگر سطر فعال مؤثر دارد یا هنوز موجودی دارد (سطر غیرفعال فقط رسید تازه را
-- می‌بندد؛ D4R-DB-03، FLOW-07). مازاد بر موجودی: variant «فقط امانی» ← قدیمی‌ترین قرارداد دارای سطر فعال (وگرنه قدیمی‌ترین قرارداد دارای
-- موجودی)؛ بقیه ← کالای خود فروشگاه (NULL؛ سند reclass بعداً مالکیت را درست می‌کند). موجودی = ماندهٔ جاری همان انبار، variant و بچ.
CREATE OR REPLACE FUNCTION inventory.consignment_allocate(p_company_id uuid, p_warehouse_id uuid, p_variant_id uuid, p_batch_id uuid,
                                                         p_qty numeric, p_date date, p_declared_agreement_id uuid DEFAULT NULL,
                                                         p_order text DEFAULT NULL)
RETURNS TABLE (consignment_agreement_id uuid, qty numeric)
LANGUAGE plpgsql STABLE AS $$
DECLARE v_policy text; v_order text; v_left numeric := p_qty; v_take numeric; v_own numeric; r record; v_first uuid; v_any uuid;
BEGIN
  IF p_qty IS NULL OR p_qty <= 0 THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', 'allocation quantity must be positive');
  END IF;
  IF p_declared_agreement_id IS NOT NULL THEN
    consignment_agreement_id := p_declared_agreement_id; qty := p_qty; RETURN NEXT; RETURN;
  END IF;
  SELECT v.consignment_policy INTO v_policy FROM catalog.item_variant v WHERE v.id = p_variant_id;
  -- variant ناواجد هرگز موجودی امانی ندارد (گذار به none با موجودی یا سطر زنده بسته است؛ inventory.variant_consignment_guard)
  IF v_policy IS NULL OR v_policy = 'none' THEN
    consignment_agreement_id := NULL; qty := p_qty; RETURN NEXT; RETURN;
  END IF;
  v_order := coalesce(p_order, 'owned_first');
  IF v_order NOT IN ('owned_first','consigned_first') THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', format('unknown consume order %s', v_order));
  END IF;
  SELECT greatest(coalesce(sum(b.qty), 0), 0) INTO v_own FROM inventory.stock_balance b
   WHERE b.warehouse_id = p_warehouse_id AND b.variant_id = p_variant_id AND b.batch_id IS NOT DISTINCT FROM p_batch_id
     AND b.consignment_agreement_id IS NULL;
  IF v_policy <> 'consigned_only' AND v_order = 'owned_first' AND v_own > 0 THEN
    v_take := least(v_own, v_left);
    consignment_agreement_id := NULL; qty := v_take; RETURN NEXT; v_left := v_left - v_take;
  END IF;
  FOR r IN SELECT a.id, greatest(coalesce(b.qty, 0), 0) AS avail,
                  EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l WHERE l.tenant_id = a.tenant_id AND l.agreement_id = a.id
                            AND l.variant_id = p_variant_id AND l.is_active AND l.effective_from <= p_date) AS has_active
             FROM inventory.consignment_agreement a
             LEFT JOIN inventory.stock_balance b ON b.tenant_id = a.tenant_id AND b.consignment_agreement_id = a.id
                  AND b.warehouse_id = p_warehouse_id AND b.variant_id = p_variant_id AND b.batch_id IS NOT DISTINCT FROM p_batch_id
            WHERE a.company_id = p_company_id AND a.direction = 'in' AND a.status IN ('active','suspended')
              AND (coalesce(b.qty, 0) > 0
                   OR EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l WHERE l.tenant_id = a.tenant_id AND l.agreement_id = a.id
                                AND l.variant_id = p_variant_id AND l.is_active AND l.effective_from <= p_date))
            ORDER BY a.activated_at, a.code LOOP
    v_first := coalesce(v_first, CASE WHEN r.has_active THEN r.id END);
    v_any := coalesce(v_any, r.id);
    EXIT WHEN v_left <= 0;
    IF r.avail > 0 THEN
      v_take := least(r.avail, v_left);
      consignment_agreement_id := r.id; qty := v_take; RETURN NEXT; v_left := v_left - v_take;
    END IF;
  END LOOP;
  IF v_left > 0 AND v_policy <> 'consigned_only' AND v_order = 'consigned_first' AND v_own > 0 THEN
    v_take := least(v_own, v_left);
    consignment_agreement_id := NULL; qty := v_take; RETURN NEXT; v_left := v_left - v_take;
  END IF;
  IF v_left > 0 THEN
    -- مازاد (فروش آفلاین یا انبار allow): «فقط امانی» روی قدیمی‌ترین قرارداد، بقیه روی کالای خود فروشگاه. فروش آفلاین پیش از شروع شرایط
    -- همهٔ قراردادها (RA-15): قدیمی‌ترین قرارداد زندهٔ دارای سطر همان variant در هر تاریخ
    IF v_policy = 'consigned_only' AND v_first IS NULL AND v_any IS NULL THEN
      SELECT a.id INTO v_any FROM inventory.consignment_agreement a
       WHERE a.company_id = p_company_id AND a.direction = 'in' AND a.status IN ('active','suspended')
         AND EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l WHERE l.tenant_id = a.tenant_id AND l.agreement_id = a.id
                       AND l.variant_id = p_variant_id AND l.is_active)
       ORDER BY a.activated_at, a.code LIMIT 1;
    END IF;
    consignment_agreement_id := CASE WHEN v_policy = 'consigned_only' THEN coalesce(v_first, v_any) END; qty := v_left; RETURN NEXT;
  END IF;
END $$;

-- مالکیت برگشت از فروش (قطعی): برگشتی سطر فروش اصلی به همان مالکیت‌هایی برمی‌گردد که فروخته شد، به ترتیب عکس مصرف (آخرین سهم
-- مصرف‌شده اول)، با کسر برگشت‌های زندهٔ پیشین هر مالکیت. کالای سریالی (D4R-DB-02): مالکیت هر سریال برگشتی همان مالکیت حرکت فروشی
-- است که آن سریال را از این سطر بیرون برد (p_serial_ids)، نه ترتیب مقدار. مازاد بر فروش اصلی خطاست (سقف را invoice_verify هم می‌سنجد).
-- مستقل از وضعیت قرارداد (برگشت مشتری پس از بستن قرارداد هم به همان قرارداد برمی‌گردد؛ FLOW-03).
DROP FUNCTION IF EXISTS inventory.consignment_return_allocate(uuid, numeric);
CREATE OR REPLACE FUNCTION inventory.consignment_return_allocate(p_original_line_id uuid, p_qty numeric, p_serial_ids uuid[] DEFAULT NULL)
RETURNS TABLE (consignment_agreement_id uuid, qty numeric)
LANGUAGE plpgsql STABLE AS $$
DECLARE v_left numeric := p_qty; v_take numeric; r record; v_n integer;
BEGIN
  IF p_qty IS NULL OR p_qty <= 0 THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', 'allocation quantity must be positive');
  END IF;
  IF p_serial_ids IS NOT NULL THEN
    SELECT count(DISTINCT x) INTO v_n FROM unnest(p_serial_ids) x;
    IF v_n <> p_qty OR cardinality(p_serial_ids) <> v_n OR EXISTS (
         SELECT 1 FROM unnest(p_serial_ids) x
          WHERE NOT EXISTS (SELECT 1 FROM inventory.serial s JOIN inventory.stock_move m ON m.tenant_id = s.tenant_id AND m.id = s.last_move_id
                             WHERE s.id = x AND s.status = 'out' AND m.source_line_id = p_original_line_id AND m.move_kind = 'sale_issue'
                               AND m.reversal_of_move_id IS NULL)) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', 'returned serials must be distinct serials sold out by the original line, one per unit');
    END IF;
    FOR r IN SELECT m.consignment_agreement_id AS ag, count(*)::numeric AS q
               FROM unnest(p_serial_ids) x JOIN inventory.serial s ON s.id = x
               JOIN inventory.stock_move m ON m.tenant_id = s.tenant_id AND m.id = s.last_move_id
              GROUP BY m.consignment_agreement_id ORDER BY 1 NULLS FIRST LOOP
      consignment_agreement_id := r.ag; qty := r.q; RETURN NEXT;
    END LOOP;
    RETURN;
  END IF;
  FOR r IN WITH iss AS (
             SELECT m.consignment_agreement_id AS ag, -sum(m.qty_base) AS q, max(m.posting_seq) AS seq
               FROM inventory.stock_move m
              WHERE m.source_line_id = p_original_line_id AND m.move_kind = 'sale_issue' AND m.reversal_of_move_id IS NULL
                AND NOT EXISTS (SELECT 1 FROM inventory.stock_move v WHERE v.tenant_id = m.tenant_id AND v.reversal_of_move_id = m.id)
              GROUP BY 1),
           ret AS (
             SELECT m.consignment_agreement_id AS ag, sum(m.qty_base) AS q
               FROM inventory.stock_move m
               JOIN sales.invoice_line x ON x.tenant_id = m.tenant_id AND x.id = m.source_line_id
              WHERE x.original_line_id = p_original_line_id AND m.move_kind = 'sale_return' AND m.reversal_of_move_id IS NULL
                AND NOT EXISTS (SELECT 1 FROM inventory.stock_move v WHERE v.tenant_id = m.tenant_id AND v.reversal_of_move_id = m.id)
              GROUP BY 1)
           SELECT iss.ag, iss.q - coalesce(ret.q, 0) AS avail FROM iss LEFT JOIN ret ON ret.ag IS NOT DISTINCT FROM iss.ag
            ORDER BY iss.seq DESC LOOP
    EXIT WHEN v_left <= 0;
    IF r.avail > 0 THEN
      v_take := least(r.avail, v_left);
      consignment_agreement_id := r.ag; qty := v_take; RETURN NEXT; v_left := v_left - v_take;
    END IF;
  END LOOP;
  IF v_left > 0 THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', format('return of %s exceeds what the original line still has to return', p_qty));
  END IF;
END $$;

-- ---------- انبارگردانی با بُعد مالکیت (D-C10؛ CSG-AT-03، FLOW-01؛ INV-CSG-19) ----------
-- شمارش فیزیکی است (یک سطر برای هر انبار، variant و بچ؛ شمارنده مالکیت را نمی‌بیند)؛ system_qty_base سطر = جمع همهٔ مالکیت‌ها. هنگام
-- ورود به بازبینی، تصویر هر مالکیت (کالای خود فروشگاه و هر قرارداد) در پایان روز شمارش در count_line_owner می‌نشیند و هنگام ثبت اختلاف
-- با قاعدهٔ قطعی inventory.count_variance_allocate میان مالکیت‌ها پخش می‌شود: کسری به ترتیب مصرف فروش (تنظیم consume_order)، اضافی
-- اول کسری بازیافت‌نشدهٔ به عهدهٔ نگه‌دارندهٔ قراردادهای زنده را برمی‌گرداند (FIFO قرارداد) و بقیه مال فروشگاه است (variant «فقط امانی»: قدیمی‌ترین
-- قرارداد). سهم خود فروشگاه سند تعدیل عادی (stock_doc، count_session_id) و سهم هر قرارداد سند امانی adjustment با همان count_session_id
-- است؛ هیچ اختلاف امانی به ارزیابی فروشگاه نمی‌رسد و بستن ادواری بر مبنای شمارش فقط ردیف‌های خود فروشگاه را ارزش‌گذاری می‌کند.
CREATE TABLE IF NOT EXISTS inventory.count_line_owner (
  tenant_id                 uuid NOT NULL REFERENCES core.tenant(id),
  id                        uuid NOT NULL DEFAULT uuidv7(),
  line_id                   uuid NOT NULL,
  consignment_agreement_id  uuid,                    -- NULL = کالای خود فروشگاه
  system_qty_base           core.qty NOT NULL,       -- تصویر همین مالکیت در پایان روز شمارش
  adjust_qty_base           core.qty NOT NULL DEFAULT 0,   -- سهم این مالکیت از اختلاف (علامت‌دار)
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE NULLS NOT DISTINCT (tenant_id, line_id, consignment_agreement_id),
  FOREIGN KEY (tenant_id, line_id) REFERENCES inventory.count_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, consignment_agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, id)
);
SELECT core.enable_tenant_rls('inventory.count_line_owner');

CREATE OR REPLACE FUNCTION inventory.count_line_owner_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_status text;
BEGIN
  r := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  SELECT s.status INTO v_status FROM inventory.count_line l JOIN inventory.count_session s ON s.tenant_id = l.tenant_id AND s.id = l.session_id
   WHERE l.tenant_id = r.tenant_id AND l.id = r.line_id;
  IF v_status IN ('posted','cancelled') OR (TG_OP <> 'DELETE' AND v_status IS DISTINCT FROM 'reviewing') THEN
    PERFORM core.raise_hk('HK_INV_COUNT_STATE', 'the ownership split of a count line is set while reviewing and is immutable once posted');
  END IF;
  RETURN r;
END $$;
DROP TRIGGER IF EXISTS trg_count_line_owner_guard ON inventory.count_line_owner;
CREATE TRIGGER trg_count_line_owner_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.count_line_owner
  FOR EACH ROW EXECUTE FUNCTION inventory.count_line_owner_guard();

-- تصویر مالکیت‌ها در پایان روز شمارش (بی حرکت‌های سندهای تعدیل همین شمارش): کالای خود فروشگاه همیشه، هر قرارداد اگر ناصفر
CREATE OR REPLACE FUNCTION inventory.count_owner_snapshot(p_line_id uuid)
RETURNS TABLE (consignment_agreement_id uuid, qty numeric)
LANGUAGE sql STABLE AS $$
  WITH x AS (SELECT l.tenant_id, l.variant_id, l.batch_id, s.id AS session_id, s.warehouse_id, s.count_date
               FROM inventory.count_line l JOIN inventory.count_session s ON s.tenant_id = l.tenant_id AND s.id = l.session_id
              WHERE l.id = p_line_id),
  mv AS (SELECT m.consignment_agreement_id AS ag, m.qty_base
           FROM inventory.stock_move m, x
          WHERE m.tenant_id = x.tenant_id AND m.warehouse_id = x.warehouse_id AND m.variant_id = x.variant_id
            AND m.batch_id IS NOT DISTINCT FROM x.batch_id AND m.move_date <= x.count_date
            AND m.source_doc_id NOT IN (SELECT d.id FROM inventory.stock_doc d WHERE d.tenant_id = x.tenant_id AND d.count_session_id = x.session_id
                                        UNION ALL
                                        SELECT d.id FROM inventory.consignment_doc d WHERE d.tenant_id = x.tenant_id AND d.count_session_id = x.session_id))
  SELECT NULL::uuid, coalesce((SELECT sum(mv.qty_base) FROM mv WHERE mv.ag IS NULL), 0)
  UNION ALL
  SELECT mv.ag, sum(mv.qty_base) FROM mv WHERE mv.ag IS NOT NULL GROUP BY mv.ag HAVING sum(mv.qty_base) <> 0
$$;

-- مالکیت یک سریال پیش از سندهای یک شمارش (RA-03): قرارداد آخرین حرکت آن سریال، بی حرکت سندهای p_except_doc_ids. NULL = مال خود فروشگاه
-- (حرکت بی‌قرارداد یا سریال تازه‌ثبت‌شده)
CREATE OR REPLACE FUNCTION inventory.serial_owner(p_serial_id uuid, p_except_doc_ids uuid[] DEFAULT '{}') RETURNS uuid
LANGUAGE sql STABLE AS $$
  SELECT m.consignment_agreement_id
    FROM inventory.serial_move x JOIN inventory.stock_move m ON m.tenant_id = x.tenant_id AND m.id = x.move_id
   WHERE x.serial_id = p_serial_id AND m.source_doc_id <> ALL (p_except_doc_ids)
   ORDER BY m.posting_seq DESC LIMIT 1
$$;

-- پخش قطعی اختلاف شمارش میان مالکیت‌ها (از count_line_owner همان سطر؛ p_order پیش‌فرض: تنظیم inventory.consignment.consume_order شعبه).
-- سندهای تعدیل خود همین شمارش و سهم بازیافت سطرهای پیشین همین شمارش (بچ دیگر همان variant) از کسری بازیافت‌نشده کنار گذاشته
-- می‌شوند، پس پاسخ پیش و پس از ثبت یکی است و یک کسری دوبار مصرف نمی‌شود (RA-01).
-- کالای سریالی (RA-03): سهم هر مالکیت از خود سریال‌هاست، نه ترتیب مصرف: p_out_serials سریال‌های گم‌شده (موجود در سامانه و نادیده در
-- شمارش) و p_in_serials سریال‌های پیداشده؛ سریال پیداشده به قرارداد آخرین حرکتش برمی‌گردد اگر آن قرارداد زنده است، وگرنه مال فروشگاه
-- (variant «فقط امانی»: قدیمی‌ترین قرارداد زنده)
DROP FUNCTION IF EXISTS inventory.count_variance_allocate(uuid, text);
CREATE OR REPLACE FUNCTION inventory.count_variance_allocate(p_line_id uuid, p_order text DEFAULT NULL, p_out_serials uuid[] DEFAULT NULL,
                                                             p_in_serials uuid[] DEFAULT NULL)
RETURNS TABLE (consignment_agreement_id uuid, adjust_qty numeric)
LANGUAGE plpgsql STABLE AS $$
DECLARE l record; v_policy text; v_order text; v_d numeric; v_left numeric; v_take numeric; r record; v_ags uuid[] := '{}'; v_qs numeric[] := '{}';
        v_first uuid; v_docs uuid[]; v_serial boolean;
BEGIN
  SELECT x.*, s.company_id, s.branch_id INTO l
    FROM inventory.count_line x JOIN inventory.count_session s ON s.tenant_id = x.tenant_id AND s.id = x.session_id WHERE x.id = p_line_id;
  SELECT v.consignment_policy INTO v_policy FROM catalog.item_variant v WHERE v.tenant_id = l.tenant_id AND v.id = l.variant_id;
  SELECT k.track_serial INTO v_serial FROM catalog.v_sku k WHERE k.tenant_id = l.tenant_id AND k.variant_id = l.variant_id;
  v_order := coalesce(p_order, core.setting_effective('inventory.consignment.consume_order', l.company_id, l.branch_id) #>> '{}', 'owned_first');
  IF v_order NOT IN ('owned_first','consigned_first') THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE', format('unknown consume order %s', v_order));
  END IF;
  v_d := l.counted_qty_base - (SELECT coalesce(sum(o.system_qty_base), 0) FROM inventory.count_line_owner o
                                WHERE o.tenant_id = l.tenant_id AND o.line_id = p_line_id);
  IF v_d IS NULL OR (v_d = 0 AND NOT v_serial) THEN RETURN; END IF;
  -- این شمارش: سندهای تعدیل خودش (برای راستی‌آزمایی پس از ثبت)
  v_docs := ARRAY(SELECT d.id FROM inventory.stock_doc d WHERE d.tenant_id = l.tenant_id AND d.count_session_id = l.session_id
                  UNION ALL
                  SELECT d.id FROM inventory.consignment_doc d WHERE d.tenant_id = l.tenant_id AND d.count_session_id = l.session_id);
  IF v_policy = 'consigned_only' THEN
    SELECT a.id INTO v_first FROM inventory.consignment_agreement a
     WHERE a.tenant_id = l.tenant_id AND a.company_id = l.company_id AND a.direction = 'in' AND a.status IN ('active','suspended')
       AND EXISTS (SELECT 1 FROM inventory.consignment_agreement_line x WHERE x.tenant_id = a.tenant_id AND x.agreement_id = a.id
                     AND x.variant_id = l.variant_id)
     ORDER BY a.activated_at, a.code LIMIT 1;
  END IF;
  IF v_serial THEN
    IF coalesce(cardinality(p_in_serials), 0) - coalesce(cardinality(p_out_serials), 0) <> v_d THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_ALLOCATE',
        format('a serial-tracked count is split by its missing and found serials: %s missing, %s found, variance %s',
               coalesce(cardinality(p_out_serials), 0), coalesce(cardinality(p_in_serials), 0), v_d));
    END IF;
    RETURN QUERY
      SELECT z.ag, sum(z.q) FROM (
        SELECT inventory.serial_owner(x, v_docs) AS ag, -1::numeric AS q FROM unnest(p_out_serials) x
        UNION ALL
        SELECT coalesce((SELECT a.id FROM inventory.consignment_agreement a WHERE a.tenant_id = l.tenant_id AND a.id = inventory.serial_owner(x, v_docs)
                            AND a.status IN ('active','suspended')), v_first), 1::numeric FROM unnest(p_in_serials) x) z
       GROUP BY z.ag;
    RETURN;
  END IF;
  IF v_d < 0 THEN
    -- کسری: همان ترتیب مصرف فروش (خود فروشگاه اول با owned_first، آخر با consigned_first؛ قراردادها FIFO)
    v_left := -v_d;
    FOR r IN SELECT o.consignment_agreement_id AS ag, greatest(o.system_qty_base, 0) AS avail
               FROM inventory.count_line_owner o
               LEFT JOIN inventory.consignment_agreement a ON a.tenant_id = o.tenant_id AND a.id = o.consignment_agreement_id
              WHERE o.tenant_id = l.tenant_id AND o.line_id = p_line_id
              ORDER BY CASE WHEN o.consignment_agreement_id IS NOT NULL THEN 1 WHEN v_order = 'owned_first' THEN 0 ELSE 2 END,
                       a.activated_at, a.code LOOP
      EXIT WHEN v_left <= 0;
      IF r.avail > 0 THEN
        v_take := least(r.avail, v_left); v_ags := v_ags || r.ag; v_qs := v_qs || -v_take; v_left := v_left - v_take;
      END IF;
    END LOOP;
    IF v_left > 0 THEN v_ags := v_ags || NULL::uuid; v_qs := v_qs || -v_left; END IF;
  ELSE
    -- اضافی: اول بازیافت کسری بازیافت‌نشدهٔ به عهدهٔ نگه‌دارنده (FIFO قرارداد)، سپس خود فروشگاه (یا قدیمی‌ترین قرارداد «فقط امانی»)
    v_left := v_d;
    FOR r IN SELECT a.id AS ag, so.qty
                    - (SELECT coalesce(sum(o.adjust_qty_base), 0) FROM inventory.count_line_owner o
                         JOIN inventory.count_line x ON x.tenant_id = o.tenant_id AND x.id = o.line_id
                        WHERE o.tenant_id = l.tenant_id AND x.session_id = l.session_id AND x.variant_id = l.variant_id AND x.line_no < l.line_no
                          AND o.consignment_agreement_id = a.id AND o.adjust_qty_base > 0) AS outst
               FROM inventory.consignment_agreement a CROSS JOIN LATERAL inventory.consignment_shrinkage_open(a.id, l.variant_id, v_docs) so
              WHERE a.tenant_id = l.tenant_id AND a.company_id = l.company_id AND a.direction = 'in' AND a.shrinkage_bearer = 'holder'
                AND a.status IN ('active','suspended')   -- قرارداد بسته تسویه شده: واحد پیداشده مال فروشگاه است (کسری را پرداخته)
                AND EXISTS (SELECT 1 FROM inventory.consignment_agreement_line x WHERE x.tenant_id = a.tenant_id AND x.agreement_id = a.id
                              AND x.variant_id = l.variant_id)
              ORDER BY a.activated_at, a.code LOOP
      EXIT WHEN v_left <= 0;
      IF r.outst > 0 THEN
        v_take := least(r.outst, v_left); v_ags := v_ags || r.ag; v_qs := v_qs || v_take; v_left := v_left - v_take;
      END IF;
    END LOOP;
    IF v_left > 0 THEN v_ags := v_ags || v_first; v_qs := v_qs || v_left; END IF;
  END IF;
  RETURN QUERY SELECT z.ag, sum(z.q) FROM unnest(v_ags, v_qs) z(ag, q) GROUP BY z.ag;
END $$;

-- راستی‌آزمایی ثبت شمارش (deferred): برای هر سطر variant واجد امانی یا دارای موجودی امانی — تصویر مالکیت‌ها = موجودی پایان روز، Σ = تصویر
-- سطر، سهم هر مالکیت = پخش قطعی، و حرکت‌های سندهای تعدیل همین شمارش (خود فروشگاه: stock_doc؛ هر قرارداد: سند امانی adjustment) = همان سهم.
-- کالای سریالی: سریال‌های گم‌شده و پیداشده همان سریال‌های حرکت‌های سندهای همین شمارش‌اند (RA-03)
CREATE OR REPLACE FUNCTION inventory.count_session_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r record; v_bad text; v_docs uuid[]; v_out uuid[]; v_in uuid[];
BEGIN
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  v_docs := ARRAY(SELECT d.id FROM inventory.stock_doc d WHERE d.tenant_id = NEW.tenant_id AND d.count_session_id = NEW.id AND d.status = 'posted'
                  UNION ALL
                  SELECT d.id FROM inventory.consignment_doc d WHERE d.tenant_id = NEW.tenant_id AND d.count_session_id = NEW.id
                     AND d.status = 'posted' AND d.doc_type = 'adjustment');
  FOR r IN SELECT l.*, (SELECT k.track_serial FROM catalog.v_sku k WHERE k.tenant_id = l.tenant_id AND k.variant_id = l.variant_id) AS track_serial
             FROM inventory.count_line l JOIN catalog.item_variant v ON v.tenant_id = l.tenant_id AND v.id = l.variant_id
            WHERE l.tenant_id = NEW.tenant_id AND l.session_id = NEW.id
              AND (v.consignment_policy <> 'none'
                   OR EXISTS (SELECT 1 FROM inventory.count_line_owner o WHERE o.tenant_id = l.tenant_id AND o.line_id = l.id)
                   OR EXISTS (SELECT 1 FROM inventory.count_owner_snapshot(l.id) x WHERE x.consignment_agreement_id IS NOT NULL)) LOOP
    v_out := NULL; v_in := NULL;
    IF r.track_serial THEN
      SELECT array_agg(x.serial_id) FILTER (WHERE x.qty_sign < 0), array_agg(x.serial_id) FILTER (WHERE x.qty_sign > 0) INTO v_out, v_in
        FROM inventory.serial_move x JOIN inventory.stock_move m ON m.tenant_id = x.tenant_id AND m.id = x.move_id
       WHERE m.tenant_id = r.tenant_id AND m.source_doc_id = ANY (v_docs) AND m.warehouse_id = NEW.warehouse_id AND m.variant_id = r.variant_id
         AND m.batch_id IS NOT DISTINCT FROM r.batch_id AND m.reversal_of_move_id IS NULL;
      IF coalesce(cardinality(v_in), 0) - coalesce(cardinality(v_out), 0) IS DISTINCT FROM r.counted_qty_base - r.system_qty_base THEN
        PERFORM core.raise_hk('HK_INV_COUNT_OWNERSHIP', format('line %s: the adjustment moves %s missing and %s found serials, the variance is %s',
                              r.line_no, coalesce(cardinality(v_out), 0), coalesce(cardinality(v_in), 0), r.counted_qty_base - r.system_qty_base));
      END IF;
    END IF;
    WITH o AS (SELECT * FROM inventory.count_line_owner x WHERE x.tenant_id = r.tenant_id AND x.line_id = r.id),
         sn AS (SELECT * FROM inventory.count_owner_snapshot(r.id)),
         al AS (SELECT * FROM inventory.count_variance_allocate(r.id, NULL, v_out, v_in)),
         mv AS (SELECT m.consignment_agreement_id AS ag, sum(m.qty_base) AS q
                  FROM inventory.stock_move m
                 WHERE m.tenant_id = r.tenant_id AND m.warehouse_id = NEW.warehouse_id AND m.variant_id = r.variant_id
                   AND m.batch_id IS NOT DISTINCT FROM r.batch_id AND m.move_kind IN ('adjust_in','adjust_out') AND m.reversal_of_move_id IS NULL
                   AND m.source_doc_id = ANY (v_docs)
                 GROUP BY 1)
    SELECT string_agg(z, '; ') INTO v_bad FROM (
      SELECT format('line %s owner %s: snapshot %s, system %s', r.line_no, coalesce(o.consignment_agreement_id, sn.consignment_agreement_id),
                    sn.qty, o.system_qty_base) AS z
        FROM o FULL JOIN sn ON coalesce(sn.consignment_agreement_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(o.consignment_agreement_id, '00000000-0000-0000-0000-000000000000'::uuid)
       WHERE coalesce(sn.qty, 0) <> coalesce(o.system_qty_base, 0) OR (o.id IS NULL AND sn.qty IS NOT NULL)
      UNION ALL
      SELECT format('line %s: owners sum to %s, the line snapshot is %s', r.line_no, (SELECT sum(system_qty_base) FROM o), r.system_qty_base)
       WHERE (SELECT coalesce(sum(system_qty_base), 0) FROM o) <> r.system_qty_base
      UNION ALL
      SELECT format('line %s owner %s: adjust %s, rule %s', r.line_no, coalesce(o.consignment_agreement_id, al.consignment_agreement_id),
                    o.adjust_qty_base, al.adjust_qty)
        FROM o FULL JOIN al ON coalesce(al.consignment_agreement_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(o.consignment_agreement_id, '00000000-0000-0000-0000-000000000000'::uuid)
       WHERE coalesce(al.adjust_qty, 0) <> coalesce(o.adjust_qty_base, 0) OR (o.id IS NULL AND al.adjust_qty IS NOT NULL)
      UNION ALL
      SELECT format('line %s owner %s: posted %s, share %s', r.line_no, coalesce(o.consignment_agreement_id, mv.ag), mv.q, o.adjust_qty_base)
        FROM o FULL JOIN mv ON coalesce(mv.ag, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(o.consignment_agreement_id, '00000000-0000-0000-0000-000000000000'::uuid)
       WHERE coalesce(mv.q, 0) <> coalesce(o.adjust_qty_base, 0)) x;
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_COUNT_OWNERSHIP', 'the count variance is not split by ownership as the rule says: ' || v_bad);
    END IF;
  END LOOP;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_count_session_verify ON inventory.count_session;
CREATE CONSTRAINT TRIGGER trg_count_session_verify AFTER INSERT OR UPDATE ON inventory.count_session
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inventory.count_session_verify();

-- شمارش به تفکیک مالکیت (برای بستن ادواری بر مبنای شمارش فقط ردیف‌های owner_kind='own' ارزش‌گذاری می‌شوند؛ کالای امانی هرگز موجودی پایان دوره نیست)
CREATE OR REPLACE VIEW inventory.v_count_ownership WITH (security_invoker = true) AS
SELECT l.tenant_id, s.company_id, s.id AS session_id, s.warehouse_id, s.count_date, s.status, l.id AS line_id, l.item_id, l.variant_id, l.batch_id,
       o.consignment_agreement_id, CASE WHEN o.consignment_agreement_id IS NULL THEN 'own' ELSE 'consigned_in' END AS owner_kind,
       o.system_qty_base, o.adjust_qty_base, o.system_qty_base + o.adjust_qty_base AS counted_qty_base
  FROM inventory.count_line_owner o
  JOIN inventory.count_line l ON l.tenant_id = o.tenant_id AND l.id = o.line_id
  JOIN inventory.count_session s ON s.tenant_id = l.tenant_id AND s.id = l.session_id;

-- ---------- جریان‌های ثبت امانی و آمادگی نگاشت (D3-7؛ الگوی treasury.posting_flows) ----------
-- هر جریان امانی با سرفصل پیش‌فرض ir.general بی‌تنظیم ثبت می‌شود (آزمون T106)؛ نگاشت غایب عملیات را پیشاپیش با «کار راه‌اندازی»
-- متوقف می‌کند: فعال‌سازی قرارداد (نگهبان قرارداد) و سرویس هر عملیات پیش از شروع همین تابع را می‌خوانند.
CREATE OR REPLACE FUNCTION inventory.consignment_posting_flows() RETURNS TABLE (flow text, posting_keys text[])
LANGUAGE sql IMMUTABLE AS $$
  VALUES
    ('consignment.in.memo',        ARRAY['inventory.consigned_in_memo','inventory.consigned_in_memo_contra']),
    ('consignment.in.principal',   ARRAY['inventory.consignment_cogs','inventory.consignment_accrued','purchase.payable','tax.vat_receivable',
                                         'sales.receivable','sales.revenue','tax.vat_payable']),
    ('consignment.in.agency',      ARRAY['sales.consignment_agency_clearing','sales.consignment_commission_income','sales.receivable',
                                         'purchase.payable','tax.vat_payable']),
    ('consignment.in.shrinkage',   ARRAY['inventory.consignment_shrinkage','inventory.consignment_accrued']),
    -- سند reclass (فقط خرید-فروش): مصرف امانی (بد ۷۱۰۹ / بس ۳۱۰۵ و ورود کالای خود فروشگاه بد ۱۴۰۱ / بس بهای تمام‌شده) و خرید کالای امانی
    -- (بد ۱۴۰۱ / بس ۳۱۰۵)
    ('consignment.in.reclass',     ARRAY['inventory.consignment_cogs','inventory.consignment_accrued','inventory.asset','inventory.cogs']),
    -- کالای ما نزد امانت‌گیر: انتقال به بها (۱۴۰۱ → ۱۴۰۳) و فروش گزارش‌شده؛ حق‌العمل امانت‌گیر کاهش قیمت فاکتور به اوست، نه هزینهٔ جدا
    -- (CSG-AT-12)؛ کلید sales.consignment_commission_expense برای صورتحساب خدمت حق‌العمل امانت‌گیر در v1.1 ثبت مانده است
    ('consignment.out',            ARRAY['inventory.consigned_out','inventory.asset','inventory.cogs','sales.receivable','sales.revenue',
                                         'tax.vat_payable'])
$$;

CREATE OR REPLACE FUNCTION inventory.consignment_setup_tasks(p_company_id uuid, p_flows text[] DEFAULT NULL, p_on date DEFAULT current_date)
RETURNS TABLE (flow text, posting_key text, problem text, detail text)
LANGUAGE sql STABLE AS $$
  SELECT f.flow, g.posting_key, g.problem, g.detail
    FROM inventory.consignment_posting_flows() f
    CROSS JOIN LATERAL ledger.mapping_gaps(p_company_id, p_on, f.posting_keys) g
   WHERE p_flows IS NULL OR f.flow = ANY (p_flows)
  ORDER BY 1, 2, 3
$$;

-- جریان‌های یک قرارداد (جهت، مدل، ردیابی انتظامی، تحمل‌کنندهٔ کسری)
CREATE OR REPLACE FUNCTION inventory.consignment_agreement_flows(a inventory.consignment_agreement) RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN a.direction = 'out' THEN ARRAY['consignment.out']
              ELSE ARRAY['consignment.in.' || a.tax_model]
                   || CASE WHEN a.tax_model = 'principal' THEN ARRAY['consignment.in.reclass'] ELSE '{}'::text[] END
                   || CASE WHEN a.memo_tracking THEN ARRAY['consignment.in.memo'] ELSE '{}'::text[] END
                   || CASE WHEN a.shrinkage_bearer = 'holder' THEN ARRAY['consignment.in.shrinkage'] ELSE '{}'::text[] END END
$$;

-- ---------- نگهبان‌های قرارداد ----------
-- قاعده‌های ایستای هر سطر (هنگام درج سطر و دوباره هنگام فعال‌سازی، چون شرایط قرارداد در پیش‌نویس هنوز عوض می‌شود؛ D4R-DB-04):
-- ورودی فقط variant واجد شرایط؛ حق‌العملی فقط مبنای کمیسیونی روی variant «فقط امانی»؛ هر سطر کمیسیونی قیمت مرجع دارد (ارزش انتظامی،
-- کسری، بازیافت، خرید و شمارش؛ CSG-AT-11)؛ variant «فقط امانی» زیر یک قرارداد حق‌العملی زنده مال همان یک قرارداد است و قرارداد زندهٔ
-- دیگری (حق‌العملی یا خرید-فروش) سطر فعال آن را نمی‌گیرد، در هر دو ترتیب درج (CSG-AT-08، FLOW-06). بررسی یکتایی زیر قفل مشورتی
-- variant است تا دو درج هم‌زمان هر دو نگذرند (write skew؛ D4R-DB-04). پذیرش امانی variant با FOR SHARE خوانده می‌شود: تغییر هم‌زمان
-- consignment_policy منتظر می‌ماند و سپس سطر تازه را می‌بیند (RA-13).
CREATE OR REPLACE FUNCTION inventory.consignment_line_problem(a inventory.consignment_agreement, l inventory.consignment_agreement_line)
RETURNS text
LANGUAGE plpgsql AS $$
DECLARE v_policy text;
BEGIN
  SELECT v.consignment_policy INTO v_policy FROM catalog.item_variant v WHERE v.tenant_id = l.tenant_id AND v.id = l.variant_id FOR SHARE;
  IF a.direction = 'in' AND v_policy NOT IN ('allowed','consigned_only') THEN
    RETURN format('variant %s is not consignment-eligible', l.variant_id);
  END IF;
  IF a.tax_model = 'agency' AND (l.pricing_basis <> 'commission' OR v_policy <> 'consigned_only') THEN
    RETURN 'an agency line is commission-based on a consigned-only variant';
  END IF;
  IF l.pricing_basis = 'commission' AND l.reference_price IS NULL THEN
    RETURN 'a commission-based line needs a reference price (memo, shortage, recovery, buyout and count value)';
  END IF;
  IF a.direction = 'in' AND v_policy = 'consigned_only' AND l.is_active THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('inventory.consignment_variant:' || l.variant_id::text, 0));
    IF EXISTS (SELECT 1 FROM inventory.consignment_agreement_line x
                 JOIN inventory.consignment_agreement o ON o.tenant_id = x.tenant_id AND o.id = x.agreement_id
                WHERE x.tenant_id = l.tenant_id AND x.variant_id = l.variant_id AND x.is_active AND o.id <> a.id
                  AND o.direction = 'in' AND o.status <> 'closed' AND (a.tax_model = 'agency' OR o.tax_model = 'agency')) THEN
      RETURN 'a consigned-only variant under a live agency agreement belongs to that agreement alone';
    END IF;
  END IF;
  RETURN NULL;
END $$;

-- draft → active ↔ suspended → closed؛ پس از پیش‌نویس شرایط مالی، طرف، جهت و انبار ثابت‌اند (نسخهٔ تازه = سطر یا قرارداد تازه)؛ جهت و
-- مدل مالیاتی از نخستین سطر حتی در پیش‌نویس ثابت‌اند؛ ارز قرارداد = ارز پایهٔ شرکت (v1؛ قرارداد ارزی v1.1؛ CSG-AT-01، D4R-DB-07)؛
-- طرف (یا جانشین ادغام او) هنگام درج، تغییر طرف و فعال‌سازی (از جمله معلق ← فعال) نقش فعال امانت‌گذار/امانت‌گیر همان شرکت را دارد؛ تعلیق و
-- بستن نقش نمی‌خواهد تا قرارداد طرف ادغام‌شده یا بی‌نقش هم بسته شود (RA-04، RB-02)؛ انبار قرارداد خروجی انبار امانت‌گیر همان شخص است؛
-- فعال‌سازی همهٔ سطرها را دوباره می‌سنجد؛ بستن فقط با موجودی امانی صفر و بی ردیف تعهد تسویه‌نشده یا حق‌العمل مطالبه‌نشده (FLOW-04)؛ بستن
-- قرارداد خروجی فقط وقتی کالای ما نزد امانت‌گیر نیست یا قرارداد زندهٔ دیگری روی همان انبار همان variantها را پوشش می‌دهد (RA-12، RB-03).
-- قفل ردیف UPDATE با FOR SHARE حرکت‌ها تعارض دارد (D4R-DB-01)، پس شمارش موجودی پس از قفل همهٔ حرکت‌های متعهدشده را می‌بیند.
CREATE OR REPLACE FUNCTION inventory.consignment_agreement_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_changed text[]; l inventory.consignment_agreement_line; v_bad text;
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT', 'only a draft consignment agreement can be deleted');
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' AND NEW.status <> 'draft' THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT', 'a consignment agreement starts as draft');
  END IF;
  IF (TG_OP = 'INSERT' OR NEW.currency IS DISTINCT FROM OLD.currency)
     AND NEW.currency IS DISTINCT FROM (SELECT co.base_currency FROM core.company co WHERE co.tenant_id = NEW.tenant_id AND co.id = NEW.company_id) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_CURRENCY',
      'a v1 consignment agreement is in the company base currency (agreed costs, liabilities and settlements are base amounts)');
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF NEW.status <> OLD.status AND NOT ((OLD.status, NEW.status) IN (('draft','active'),('active','suspended'),('suspended','active'),
                                                                      ('active','closed'),('suspended','closed'),('draft','closed'))) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT', format('%s → %s is not allowed', OLD.status, NEW.status));
    END IF;
    v_changed := inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW));
    IF OLD.status <> 'draft' AND NOT (v_changed <@ ARRAY['status','valid_to','settlement_period','payment_days','return_policy','title','notes',
                                                         'closed_at','updated_at','row_version']) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT',
        format('cannot change %s of a non-draft agreement (new terms = a new agreement line or agreement)', array_to_string(v_changed, ',')));
    END IF;
    IF OLD.status = 'draft' AND v_changed && ARRAY['direction','tax_model','company_id']
       AND EXISTS (SELECT 1 FROM inventory.consignment_agreement_line x WHERE x.tenant_id = NEW.tenant_id AND x.agreement_id = NEW.id) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT', 'direction, tax model and company are fixed once the agreement has lines');
    END IF;
    IF NEW.status = 'closed' AND OLD.status <> 'closed' THEN
      IF EXISTS (SELECT 1 FROM inventory.stock_balance b WHERE b.tenant_id = NEW.tenant_id AND b.consignment_agreement_id = NEW.id AND b.qty <> 0) THEN
        PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT_CLOSE', 'return or settle every consigned unit before closing the agreement');
      END IF;
      IF NEW.direction = 'out' AND OLD.status <> 'draft' AND EXISTS (
           SELECT 1 FROM inventory.stock_balance b
            WHERE b.tenant_id = NEW.tenant_id AND b.warehouse_id = NEW.warehouse_id AND b.qty <> 0
              AND NOT EXISTS (SELECT 1 FROM inventory.consignment_agreement o
                                JOIN inventory.consignment_agreement_line ol ON ol.tenant_id = o.tenant_id AND ol.agreement_id = o.id
                               WHERE o.tenant_id = NEW.tenant_id AND o.id <> NEW.id AND o.direction = 'out' AND o.status IN ('active','suspended')
                                 AND o.warehouse_id = NEW.warehouse_id AND ol.variant_id = b.variant_id)) THEN
        PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT_CLOSE',
          'bring our goods back from the consignee, bill them, or cover them by another live agreement of the same warehouse before closing');
      END IF;
      IF coalesce((SELECT sum(e.liability_base) FROM inventory.consignment_entry e
                    WHERE e.tenant_id = NEW.tenant_id AND e.agreement_id = NEW.id
                      AND NOT EXISTS (SELECT 1 FROM purchase.consignment_settlement_line sl
                                        JOIN purchase.consignment_settlement x ON x.tenant_id = sl.tenant_id AND x.id = sl.settlement_id AND x.status = 'posted'
                                       WHERE sl.tenant_id = e.tenant_id AND sl.entry_id = e.id)), 0) <> 0
         OR (NEW.tax_model = 'agency' AND coalesce((SELECT sum(f.commission_base) FROM sales.v_consignment_fee_status f
                                                     WHERE f.tenant_id = NEW.tenant_id AND f.agreement_id = NEW.id AND f.fee_invoice_id IS NULL), 0) <> 0) THEN
        PERFORM core.raise_hk('HK_INV_CONSIGN_AGREEMENT_CLOSE', 'settle every liability entry (and bill every agency commission) before closing the agreement');
      END IF;
    END IF;
  END IF;
  IF (TG_OP = 'INSERT' OR NEW.party_id <> OLD.party_id OR (NEW.status = 'active' AND OLD.status <> 'active'))
     AND NOT EXISTS (SELECT 1 FROM parties.party_role r
                      WHERE r.tenant_id = NEW.tenant_id AND r.party_id = inventory.canonical_party(NEW.tenant_id, NEW.party_id) AND r.is_active
                        AND r.role = CASE NEW.direction WHEN 'in' THEN 'consignor' ELSE 'consignee' END
                        AND (r.company_id IS NULL OR r.company_id = NEW.company_id)) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_PARTY_ROLE',
      format('party needs an active %s role in this company', CASE NEW.direction WHEN 'in' THEN 'consignor' ELSE 'consignee' END));
  END IF;
  IF NEW.direction = 'out' AND NOT EXISTS (SELECT 1 FROM inventory.warehouse w WHERE w.tenant_id = NEW.tenant_id AND w.id = NEW.warehouse_id
                                               AND w.kind = 'consignee' AND inventory.canonical_party(w.tenant_id, w.consignee_party_id)
                                                                            = inventory.canonical_party(NEW.tenant_id, NEW.party_id)) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_WAREHOUSE', 'an outbound agreement places goods in the consignee warehouse of the same party');
  END IF;
  IF NEW.status = 'active' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
    -- سطرها با شرایط نهایی قرارداد دوباره سنجیده می‌شوند (مدل، کسری و ردیابی انتظامی در پیش‌نویس عوض‌شدنی‌اند)
    FOR l IN SELECT x.* FROM inventory.consignment_agreement_line x WHERE x.tenant_id = NEW.tenant_id AND x.agreement_id = NEW.id
              ORDER BY x.variant_id, x.effective_from LOOP
      v_bad := concat_ws('; ', v_bad, inventory.consignment_line_problem(NEW, l));
    END LOOP;
    IF v_bad IS NOT NULL AND v_bad <> '' THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_LINE', 'agreement lines break the agreement terms: ' || v_bad);
    END IF;
    -- D3-7: فعال‌سازی پیشاپیش می‌ایستد اگر نگاشت کلیدهای جریان‌های این قرارداد غایب است (کار راه‌اندازی = consignment_setup_tasks)
    IF EXISTS (SELECT 1 FROM inventory.consignment_setup_tasks(NEW.company_id, inventory.consignment_agreement_flows(NEW), NEW.valid_from)) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_SETUP', (SELECT format('posting setup missing for %s', string_agg(t.flow || ':' || t.posting_key || ':' || t.problem, ', '))
                                                      FROM inventory.consignment_setup_tasks(NEW.company_id, inventory.consignment_agreement_flows(NEW),
                                                                                             NEW.valid_from) t));
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_consign_agreement_guard ON inventory.consignment_agreement;
CREATE TRIGGER trg_consign_agreement_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.consignment_agreement
  FOR EACH ROW EXECUTE FUNCTION inventory.consignment_agreement_guard();

-- سطر: فقط در قرارداد بسته‌نشده؛ قاعده‌های ایستا (inventory.consignment_line_problem)؛ پس از درج فقط غیرفعال‌شدن؛ حذف فقط در پیش‌نویس.
-- نسخهٔ تازه همیشه پس از آخرین نسخه و، در قرارداد غیرپیش‌نویس، پس از آخرین حرکت امانی (یا گزارش امانت‌گیر) همان variant تاریخ می‌خورد،
-- پس شرایط تاریخچهٔ ثبت‌شده هرگز بازنویسی نمی‌شود (D4R-DB-05). قفل ردیف قرارداد (FOR NO KEY UPDATE) درج/غیرفعال‌کردن سطر را با حرکت‌های
-- امانی (FOR SHARE) و بستن قرارداد سریال می‌کند (D4R-DB-01).
CREATE OR REPLACE FUNCTION inventory.consignment_line_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a inventory.consignment_agreement; v_problem text; v_last date;
BEGIN
  IF TG_OP = 'DELETE' THEN
    SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = OLD.tenant_id AND x.id = OLD.agreement_id;
    IF FOUND AND a.status <> 'draft' THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_LINE', 'lines of a non-draft agreement are deactivated, never deleted');
    END IF;
    RETURN OLD;
  END IF;
  SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.agreement_id FOR NO KEY UPDATE;
  IF TG_OP = 'UPDATE' THEN
    IF inventory.changed_columns(to_jsonb(OLD), to_jsonb(NEW)) <> ARRAY['is_active'] OR NEW.is_active THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_LINE', 'an agreement line is immutable; only deactivation is allowed (new terms = a new line)');
    END IF;
    RETURN NEW;
  END IF;
  IF a.status = 'closed' THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_LINE', 'a closed agreement takes no lines');
  END IF;
  SELECT max(x.effective_from) INTO v_last FROM inventory.consignment_agreement_line x
   WHERE x.tenant_id = NEW.tenant_id AND x.agreement_id = NEW.agreement_id AND x.variant_id = NEW.variant_id;
  IF a.status <> 'draft' THEN
    v_last := greatest(v_last,
                       (SELECT max(m.move_date) FROM inventory.stock_move m
                         WHERE m.tenant_id = NEW.tenant_id AND m.consignment_agreement_id = a.id AND m.variant_id = NEW.variant_id),
                       (SELECT max(r.doc_date) FROM sales.consignee_report r JOIN sales.consignee_report_line rl ON rl.tenant_id = r.tenant_id
                                                                                                                AND rl.report_id = r.id
                         WHERE r.tenant_id = NEW.tenant_id AND r.agreement_id = a.id AND r.status = 'posted' AND rl.variant_id = NEW.variant_id));
  END IF;
  IF NEW.effective_from <= v_last THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_LINE_DATE',
      format('a new line takes effect after %s (the last line version or posted consigned activity of this variant)', v_last));
  END IF;
  v_problem := inventory.consignment_line_problem(a, NEW);
  IF v_problem IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_LINE', v_problem);
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_consign_line_guard ON inventory.consignment_agreement_line;
CREATE TRIGGER trg_consign_line_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.consignment_agreement_line
  FOR EACH ROW EXECUTE FUNCTION inventory.consignment_line_guard();

-- پذیرش امانی variant و BOM (D4R-DB-03، CSG-AT-06؛ تریگر 30 روی جدول‌های catalog): گذار consignment_policy به none تا وقتی موجودی امانی
-- یا سطر فعال قرارداد زنده هست بسته است؛ variant «فقط امانی» جزء کیت/دستور پخت/تولید نمی‌شود (مصرف خودکار backflush همیشه از کالای
-- خود فروشگاه است؛ جزء «هم خود هم امانی» فقط کالای خود فروشگاه را مصرف می‌کند و کمبودش استثنای منفی عادی است). هر سه راه ورود بسته است:
-- درج/ویرایش سطر BOM، گذار پذیرش variant، و درج variant تازهٔ «فقط امانی» برای کالایی که سطر BOM در سطح کالا (بی variant) دارد؛
-- پس فعال‌سازی BOM نگهبان جدا نمی‌خواهد (BOM بایگانی‌شده هرگز دوباره فعال نمی‌شود؛ HK_CATALOG_BOM_TRANSITION). دو نگهبان جدول یکدیگر را
-- می‌خوانند، پس قفل مشورتی کالا (اشتراکی برای سطر BOM، انحصاری برای «فقط امانی» شدن variant) آن‌ها را سریال می‌کند (RA-13).
CREATE OR REPLACE FUNCTION inventory.variant_consignment_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.consignment_policy = 'none' AND OLD.consignment_policy <> 'none'
     AND (EXISTS (SELECT 1 FROM inventory.stock_balance b WHERE b.tenant_id = NEW.tenant_id AND b.variant_id = NEW.id
                    AND b.consignment_agreement_id IS NOT NULL AND b.qty <> 0)
          OR EXISTS (SELECT 1 FROM inventory.consignment_agreement_line l JOIN inventory.consignment_agreement a ON a.tenant_id = l.tenant_id
                                                                                                                 AND a.id = l.agreement_id
                      WHERE l.tenant_id = NEW.tenant_id AND l.variant_id = NEW.id AND l.is_active AND a.direction = 'in'
                        AND a.status <> 'closed')) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_POLICY', 'a variant with consigned stock or a live agreement line stays consignment-eligible');
  END IF;
  IF NEW.consignment_policy = 'consigned_only' AND (TG_OP = 'INSERT' OR OLD.consignment_policy <> 'consigned_only') THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('inventory.consignment_bom_item:' || NEW.item_id::text, 0));
    IF EXISTS (SELECT 1 FROM catalog.bom_line bl JOIN catalog.bom b ON b.tenant_id = bl.tenant_id AND b.id = bl.bom_id
                WHERE bl.tenant_id = NEW.tenant_id AND b.status <> 'archived'
                  AND (bl.component_variant_id = NEW.id OR (bl.component_variant_id IS NULL AND bl.component_item_id = NEW.item_id))) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_BOM', 'a component of a kit, recipe or production BOM cannot become consigned-only');
    END IF;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_variant_consignment_guard ON catalog.item_variant;
CREATE TRIGGER trg_variant_consignment_guard BEFORE INSERT OR UPDATE OF consignment_policy ON catalog.item_variant
  FOR EACH ROW EXECUTE FUNCTION inventory.variant_consignment_guard();

CREATE OR REPLACE FUNCTION inventory.bom_consignment_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_advisory_xact_lock_shared(hashtextextended('inventory.consignment_bom_item:' || NEW.component_item_id::text, 0));
  IF EXISTS (SELECT 1 FROM catalog.item_variant v
              WHERE v.tenant_id = NEW.tenant_id AND v.consignment_policy = 'consigned_only'
                AND (v.id = NEW.component_variant_id OR (NEW.component_variant_id IS NULL AND v.item_id = NEW.component_item_id))) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_BOM', 'a consigned-only variant is never a BOM component (backflush consumes own stock)');
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_bom_line_consignment_guard ON catalog.bom_line;
CREATE TRIGGER trg_bom_line_consignment_guard BEFORE INSERT OR UPDATE ON catalog.bom_line
  FOR EACH ROW EXECUTE FUNCTION inventory.bom_consignment_guard();
-- ارتقا: تریگر فعال‌سازی BOM نسخهٔ پیشین (لایهٔ دسترس‌ناپذیر پس از بستن درج variant؛ جهش mutation:commerce) برداشته می‌شود
DROP TRIGGER IF EXISTS trg_bom_consignment_guard ON catalog.bom;

-- ---------- نگهبان ردیف تعهد ----------
-- فیلدهای ساختاری از حرکت پر می‌شوند (شرکت، قرارداد، امانت‌گذار، تاریخ، مبدأ، مقدار = −مقدار حرکت)؛ نوع ردیف همان نوع حرکت است
-- (sale_issue ← sale، sale_return ← sale_return، adjust_out با کسری به عهدهٔ نگه‌دارنده ← shrinkage)؛ ردیف حرکتِ برگشت (ابطال) قرینهٔ
-- دقیق ردیف حرکت اصلی است. مبالغ را راستی‌آزمایی سند (sales.consignment_verify، inventory.consignment_doc_verify) می‌سنجد.
CREATE OR REPLACE FUNCTION inventory.consignment_entry_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE m inventory.stock_move; o inventory.consignment_entry; a inventory.consignment_agreement; v_doc_type text; v_dir text;
BEGIN
  SELECT * INTO m FROM inventory.stock_move x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.move_id;
  SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = NEW.tenant_id AND x.id = m.consignment_agreement_id;
  IF m.source_doc_type = 'inventory.consignment_doc' THEN
    SELECT d.doc_type INTO v_doc_type FROM inventory.consignment_doc d WHERE d.tenant_id = NEW.tenant_id AND d.id = m.source_doc_id;
    SELECT l.direction INTO v_dir FROM inventory.consignment_doc_line l WHERE l.tenant_id = NEW.tenant_id AND l.id = m.source_line_id;
  END IF;
  IF m.reversal_of_move_id IS NOT NULL THEN
    SELECT * INTO o FROM inventory.consignment_entry x WHERE x.tenant_id = NEW.tenant_id AND x.move_id = m.reversal_of_move_id;
    IF o.id IS NULL OR NEW.reversal_of_entry_id IS DISTINCT FROM o.id OR NEW.entry_kind <> o.entry_kind
       OR NEW.agreement_line_id IS DISTINCT FROM o.agreement_line_id OR NEW.sale_net_base <> -o.sale_net_base
       OR NEW.sale_tax_base <> -o.sale_tax_base OR NEW.commission_base <> -o.commission_base OR NEW.liability_base <> -o.liability_base THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_ENTRY', 'the entry of a reversal move mirrors the entry of the reversed move exactly');
    END IF;
  ELSIF a.id IS NULL OR NEW.reversal_of_entry_id IS NOT NULL
        OR NEW.entry_kind IS DISTINCT FROM (CASE
             WHEN v_doc_type = 'reclass' AND m.move_kind = 'adjust_out' THEN CASE v_dir WHEN 'in' THEN 'consumed' ELSE 'buyout' END
             WHEN m.move_kind = 'sale_issue' THEN 'sale' WHEN m.move_kind = 'sale_return' THEN 'sale_return'
             -- کسری به عهدهٔ نگه‌دارنده و بازیافت همان کسری با اضافی بعدی (ردیف منفی؛ FLOW-02)
             WHEN m.move_kind IN ('adjust_out','adjust_in') AND v_doc_type = 'adjustment' AND a.shrinkage_bearer = 'holder' THEN 'shrinkage' END) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_ENTRY',
      'only consigned sales, sales returns, holder-borne shortages and their recovery, and reclass moves create a liability entry of that kind');
  END IF;
  NEW.company_id := m.company_id; NEW.agreement_id := m.consignment_agreement_id; NEW.party_id := a.party_id;
  NEW.entry_date := m.move_date; NEW.qty_base := -m.qty_base;
  NEW.source_module := m.source_module; NEW.source_doc_type := m.source_doc_type; NEW.source_doc_id := m.source_doc_id;
  NEW.source_line_id := m.source_line_id; NEW.created_at := now();
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_consign_entry_guard ON inventory.consignment_entry;
CREATE TRIGGER trg_consign_entry_guard BEFORE INSERT ON inventory.consignment_entry
  FOR EACH ROW EXECUTE FUNCTION inventory.consignment_entry_guard();

-- ---------- سند امانی: نگهبان وضعیت (همان الگوی سند ثبت‌شده) و راستی‌آزمایی deferred ----------
DROP TRIGGER IF EXISTS trg_doc_guard ON inventory.consignment_doc;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.consignment_doc
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON inventory.consignment_doc_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON inventory.consignment_doc_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('inventory.consignment_doc', 'doc_id');

-- ثبت: شمارهٔ همین سند؛ دست‌کم یک سطر؛ قاعدهٔ برگشت قرارداد؛ هر سطر ↔ حرکت‌های همان قرارداد (و در reclass حرکت کالای خود فروشگاه)،
-- SKU، انبار و نوع؛ ردیف تعهد هر کسری به عهدهٔ نگه‌دارنده با ارزش تسویهٔ سطر مؤثر و بازیافت کسری بازیافت‌نشده با اضافی (FLOW-02)؛
-- reclass فقط خرید-فروش با ردیف consumed/buyout به ارزش تسویه، کلید طرف حرکت خود فروشگاه (بهای تمام‌شده یا بدهی امانی) و ارزش خرید
-- = بدهی؛ سند GL انتظامی، کسری و reclass = مبالغ امانی و ارزش حرکت‌های خود فروشگاه. ابطال: هر حرکت و ردیف برگشت خورده و سند GL برگشت
-- خورده باشد (INV-CSG-03، INV-CSG-07، INV-CSG-11، INV-CSG-20).
CREATE OR REPLACE FUNCTION inventory.consignment_doc_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a inventory.consignment_agreement; v_bad text; v_bm smallint := inventory.company_minor(NEW.company_id);
BEGIN
  -- کسری و بازیافت یک قرارداد یکی‌یکی راستی‌آزمایی می‌شوند (دو سند هم‌زمان یک کسری را دوبار بازیافت نمی‌کنند؛ RA-06)
  IF NEW.doc_type = 'adjustment' AND NEW.status IN ('posted','cancelled') THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('inventory.consignment_shrinkage:' || NEW.agreement_id::text, 0));
  END IF;
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    IF EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id
                  AND m.reversal_of_move_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id)) THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_DOC_CANCEL', 'every stock move of a cancelled consignment document must be reversed');
    END IF;
    PERFORM inventory.assert_consignment_reversals(NEW.id);
    -- ابطال کسری یا بازیافتی که ردیف‌های بعدی به آن تکیه دارند ارزش باز را به هم می‌زند (RA-06): اول سند بعدی باطل می‌شود
    SELECT string_agg(format('variant %s: %s', z.variant_id, z.problem), '; ') INTO v_bad
      FROM (SELECT DISTINCT l.variant_id, inventory.consignment_shrinkage_problem(NEW.agreement_id, l.variant_id) AS problem
              FROM inventory.consignment_doc_line l WHERE l.tenant_id = NEW.tenant_id AND l.doc_id = NEW.id) z
     WHERE z.problem IS NOT NULL;
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_DOC_CANCEL', 'cancel the later recovery of this shortage first: ' || v_bad);
    END IF;
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'inventory', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.agreement_id;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'inventory.consignment_' || NEW.doc_type, NEW.id);
  IF NOT EXISTS (SELECT 1 FROM inventory.consignment_doc_line l WHERE l.tenant_id = NEW.tenant_id AND l.doc_id = NEW.id) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_DOC_EMPTY', 'a posted consignment document needs at least one line');
  END IF;
  IF NEW.doc_type = 'return' AND (a.return_policy = 'not_allowed'
       OR (a.return_policy = 'period_end' AND a.status = 'active' AND NEW.doc_date < coalesce(a.valid_to, 'infinity'::date))) THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_RETURN_POLICY', format('the agreement''s return policy (%s) does not allow returning goods on %s',
                                                                  a.return_policy, NEW.doc_date));
  END IF;
  IF NEW.doc_type = 'reclass' AND a.tax_model <> 'principal' THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_RECLASS', 'ownership reclass is for principal-model agreements (an agency consignor''s goods go back to the consignor)');
  END IF;
  -- سطر ↔ حرکت (ag = مالکیت مورد انتظار: قرارداد سند، یا NULL برای حرکت کالای خود فروشگاه در reclass)
  WITH l AS (SELECT * FROM inventory.consignment_doc_line x WHERE x.tenant_id = NEW.tenant_id AND x.doc_id = NEW.id),
  e AS (
    SELECT l.id AS line_id, l.variant_id, NEW.warehouse_id AS wh,
           CASE NEW.doc_type WHEN 'receipt' THEN 'consign_receipt' WHEN 'return' THEN 'consign_return'
                             ELSE CASE l.direction WHEN 'in' THEN 'adjust_in' ELSE 'adjust_out' END END AS kind, l.qty_base AS q, l.direction,
           CASE NEW.doc_type WHEN 'receipt' THEN 'in' WHEN 'adjustment' THEN l.direction ELSE 'out' END AS dir_ok, NEW.agreement_id AS ag
      FROM l WHERE NEW.doc_type NOT IN ('transfer','reclass')
    UNION ALL SELECT l.id, l.variant_id, NEW.warehouse_id, 'transfer_out', l.qty_base, l.direction, 'out', NEW.agreement_id
                FROM l WHERE NEW.doc_type = 'transfer'
    UNION ALL SELECT l.id, l.variant_id, NEW.to_warehouse_id, 'transfer_in', l.qty_base, l.direction, 'out', NEW.agreement_id
                FROM l WHERE NEW.doc_type = 'transfer'
    UNION ALL SELECT l.id, l.variant_id, NEW.warehouse_id, 'adjust_out', l.qty_base, l.direction, l.direction, NEW.agreement_id
                FROM l WHERE NEW.doc_type = 'reclass'
    UNION ALL SELECT l.id, l.variant_id, NEW.warehouse_id, 'adjust_in', l.qty_base, l.direction, l.direction, NULL::uuid
                FROM l WHERE NEW.doc_type = 'reclass'),
  m AS (SELECT s.* FROM inventory.stock_move s WHERE s.tenant_id = NEW.tenant_id AND s.source_doc_id = NEW.id AND s.reversal_of_move_id IS NULL)
  SELECT string_agg(z, '; ') INTO v_bad FROM (
    SELECT format('line %s %s@%s: moved %s of %s', e.line_id, e.kind, e.wh,
                  coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = e.line_id AND m.variant_id = e.variant_id
                              AND m.warehouse_id = e.wh AND m.move_kind = e.kind AND m.consignment_agreement_id IS NOT DISTINCT FROM e.ag), 0), e.q) AS z
      FROM e
     WHERE e.direction <> e.dir_ok
        OR e.q <> coalesce((SELECT sum(abs(m.qty_base)) FROM m WHERE m.source_line_id = e.line_id AND m.variant_id = e.variant_id
                              AND m.warehouse_id = e.wh AND m.move_kind = e.kind AND m.consignment_agreement_id IS NOT DISTINCT FROM e.ag), 0)
    UNION ALL
    SELECT format('move %s (%s) matches no line of the document', m.id, m.move_kind) FROM m
     WHERE NOT EXISTS (SELECT 1 FROM e WHERE e.line_id = m.source_line_id AND e.variant_id = m.variant_id AND e.wh = m.warehouse_id
                         AND m.move_kind = e.kind AND m.consignment_agreement_id IS NOT DISTINCT FROM e.ag)) x;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_DOC_LINK', 'consignment moves do not match the document lines: ' || v_bad);
  END IF;
  -- کسری به عهدهٔ نگه‌دارنده: ردیف تعهد هر خروج تعدیل به ارزش تسویهٔ سطر مؤثر قرارداد (INV-CSG-11)
  SELECT string_agg(format('move %s: entry %s', m.id, coalesce(e.liability_base::text, 'missing')), '; ') INTO v_bad
    FROM inventory.stock_move m
    LEFT JOIN inventory.consignment_entry e ON e.tenant_id = m.tenant_id AND e.move_id = m.id
   WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL AND m.move_kind = 'adjust_out'
     AND NEW.doc_type = 'adjustment' AND a.shrinkage_bearer = 'holder'
     AND (e.id IS NULL
          OR e.agreement_line_id IS DISTINCT FROM (inventory.consignment_line_on(m.consignment_agreement_id, m.variant_id, m.move_date)).id
          OR e.liability_base <> round(abs(m.qty_base) * inventory.consignment_settle_unit(
                                   inventory.consignment_line_on(m.consignment_agreement_id, m.variant_id, m.move_date)), v_bm));
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_INV_CONSIGN_SHRINKAGE', 'a holder-borne shortage is owed to the consignor at the line''s settlement value: ' || v_bad);
  END IF;
  -- بازیافت کسری (FLOW-02، RA-06): اضافیِ variant با کسری بازیافت‌نشدهٔ به عهدهٔ نگه‌دارنده تا همان مقدار ردیف shrinkage منفی می‌سازد، تا
  -- یک واحدِ پیداشده دوبار به امانت‌گذار پرداخت نشود (کسری + فروش بعدی). هر حرکت بازیافت به ترتیب ثبت قدیمی‌ترین کسری‌های باز را به ارزش
  -- خودشان برمی‌گرداند (ارزش = ارزش باز پیش منهای پس از آن؛ سطر قرارداد = سطر قدیمی‌ترین کسری باز)، پس مقدار باز صفر یعنی بدهی کسری صفر
  IF NEW.doc_type = 'adjustment' AND a.shrinkage_bearer = 'holder' THEN
    WITH r AS (
      SELECT m.id, m.variant_id, m.qty_base AS q, e.agreement_line_id, e.liability_base,
             sum(CASE WHEN e.id IS NOT NULL THEN m.qty_base ELSE 0 END) OVER (PARTITION BY m.variant_id ORDER BY m.posting_seq) AS cum,
             e.id AS entry_id
        FROM inventory.stock_move m
        LEFT JOIN inventory.consignment_entry e ON e.tenant_id = m.tenant_id AND e.move_id = m.id
       WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL AND m.move_kind = 'adjust_in')
    SELECT string_agg(z, '; ') INTO v_bad FROM (
      SELECT format('variant %s: recovered %s of %s', v.variant_id, v.recovered, least(v.q_in, o.qty)) AS z
        FROM (SELECT r.variant_id, sum(r.q) AS q_in, coalesce(sum(r.q) FILTER (WHERE r.entry_id IS NOT NULL), 0) AS recovered FROM r GROUP BY 1) v
        CROSS JOIN LATERAL inventory.consignment_shrinkage_open(NEW.agreement_id, v.variant_id, ARRAY[NEW.id]) o
       WHERE v.recovered <> least(v.q_in, o.qty)
      UNION ALL
      SELECT format('move %s: recovery entry %s (line %s), rule %s (line %s)', r.id, r.liability_base, r.agreement_line_id, p.value - b.value,
                    b.next_line_id)
        FROM r
        CROSS JOIN LATERAL inventory.consignment_shrinkage_open(NEW.agreement_id, r.variant_id, ARRAY[NEW.id], r.cum - r.q) b
        CROSS JOIN LATERAL inventory.consignment_shrinkage_open(NEW.agreement_id, r.variant_id, ARRAY[NEW.id], r.cum) p
       WHERE r.entry_id IS NOT NULL
         AND (r.agreement_line_id IS DISTINCT FROM b.next_line_id OR r.liability_base <> p.value - b.value)
      UNION ALL
      -- ثبت هم‌زمان با شمارهٔ ترتیب پیش‌تر (posting_seq) هم ناوردای کسری را نمی‌شکند
      SELECT DISTINCT inventory.consignment_shrinkage_problem(NEW.agreement_id, l.variant_id)
        FROM inventory.consignment_doc_line l WHERE l.tenant_id = NEW.tenant_id AND l.doc_id = NEW.id) x;
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_SHRINKAGE', 'a found unit first recovers the oldest open holder-borne shortage at its own value: ' || v_bad);
    END IF;
  END IF;
  -- reclass (CSG-AT-13، FLOW-03): ردیف consumed/buyout هر خروج امانی به ارزش تسویهٔ سطر مؤثر؛ ورود کالای خود فروشگاه با کلید طرف
  -- inventory.cogs (مصرف امانی: بهای تمام‌شدهٔ برآوردی فروش مازاد برمی‌گردد) یا inventory.consignment_accrued و ارزش = بدهی (buyout)
  IF NEW.doc_type = 'reclass' THEN
    SELECT string_agg(z, '; ') INTO v_bad FROM (
      SELECT format('move %s: entry %s', m.id, coalesce(e.liability_base::text, 'missing')) AS z
        FROM inventory.stock_move m
        JOIN inventory.consignment_doc_line dl ON dl.tenant_id = m.tenant_id AND dl.id = m.source_line_id
        LEFT JOIN inventory.consignment_entry e ON e.tenant_id = m.tenant_id AND e.move_id = m.id
       WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL AND m.move_kind = 'adjust_out'
         AND (e.id IS NULL
              OR e.agreement_line_id IS DISTINCT FROM (inventory.consignment_line_on(m.consignment_agreement_id, m.variant_id, m.move_date)).id
              OR e.liability_base <> round(abs(m.qty_base) * inventory.consignment_settle_unit(
                                       inventory.consignment_line_on(m.consignment_agreement_id, m.variant_id, m.move_date)), v_bm))
      UNION ALL
      SELECT format('own move %s: contra %s, value %s', m.id, m.contra_posting_key, m.input_value)
        FROM inventory.stock_move m
        JOIN inventory.consignment_doc_line dl ON dl.tenant_id = m.tenant_id AND dl.id = m.source_line_id
       WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL AND m.move_kind = 'adjust_in'
         AND (m.contra_posting_key IS DISTINCT FROM CASE dl.direction WHEN 'in' THEN 'inventory.cogs' ELSE 'inventory.consignment_accrued' END
                AND (inventory.policy_on(NEW.company_id, NEW.doc_date)).inventory_mode = 'perpetual'
              OR (dl.direction = 'out' AND (m.valuation_rule <> 'input' OR m.input_value IS DISTINCT FROM (
                    SELECT sum(e.liability_base) FROM inventory.consignment_entry e JOIN inventory.stock_move c ON c.tenant_id = e.tenant_id
                                                                                                                AND c.id = e.move_id
                     WHERE e.tenant_id = m.tenant_id AND c.source_doc_id = NEW.id AND c.source_line_id = m.source_line_id))))) x;
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_INV_CONSIGN_RECLASS', 'reclass moves and entries do not follow the reclass rules: ' || v_bad);
    END IF;
    IF (inventory.policy_on(NEW.company_id, NEW.doc_date)).inventory_mode = 'perpetual' THEN
      PERFORM inventory.assert_stock_journal(NEW.gl_journal_id, ARRAY[NEW.id]);
      PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, jsonb_build_object('inventory.cogs',
                -coalesce((SELECT sum(l.value) FROM inventory.stock_move m
                             JOIN inventory.consignment_doc_line dl ON dl.tenant_id = m.tenant_id AND dl.id = m.source_line_id AND dl.direction = 'in'
                             JOIN inventory.valuation_layer l ON l.tenant_id = m.tenant_id AND l.move_id = m.id AND l.reason IN ('move','negative_settlement')
                            WHERE m.tenant_id = NEW.tenant_id AND m.source_doc_id = NEW.id AND m.reversal_of_move_id IS NULL
                              AND m.consignment_agreement_id IS NULL), 0)), 0);
    END IF;
  END IF;
  -- GL انتظامی، کسری، بازیافت و reclass
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'inventory', NEW.id);
  PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, inventory.consignment_gl_expected(ARRAY[NEW.id], false), 0);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_consign_doc_verify ON inventory.consignment_doc;
CREATE CONSTRAINT TRIGGER trg_consign_doc_verify AFTER INSERT OR UPDATE ON inventory.consignment_doc
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION inventory.consignment_doc_verify();

-- ---------- حرکت امانی ↔ سند (deferred؛ RA-10، RA-11؛ INV-CSG-22) ----------
-- راستی‌آزمایی سند فقط هنگام ثبت یا ابطال همان سند اجرا می‌شود؛ حرکتی که بعداً به سند ثبت‌شده یا ناموجود افزوده شود از آن رد می‌شد و مقدار
-- امانی را بی هیچ سند و تعهدی عوض می‌کرد. اینجا هر حرکت امانی در پایان تراکنش سنجیده می‌شود: سند ثبت‌شده (یا همراه حرکت باطل‌شده)، سطر
-- همان variant، نوع، انبار و قرارداد، تاریخ حرکت = تاریخ سند (نسخهٔ قیمت و دورهٔ تسویه از همان تاریخ)، و جمع حرکت‌های سطر = مقدار سطر.
-- خروجی خالی = درست؛ همین تابع در inventory.consignment_verify_all بر دادهٔ درون‌ریزی اجرا می‌شود.
CREATE OR REPLACE FUNCTION inventory.consigned_move_problem(p_move_id uuid) RETURNS TABLE (code text, detail text)
LANGUAGE plpgsql STABLE AS $$
DECLARE m inventory.stock_move; d record; v_moved numeric;
BEGIN
  SELECT * INTO m FROM inventory.stock_move x WHERE x.id = p_move_id;
  IF m.source_doc_type = 'inventory.consignment_doc' THEN
    SELECT x.status, x.doc_date, 'HK_INV_CONSIGN_DOC_LINK' AS link_code, 'HK_INV_CONSIGN_DOC_CANCEL' AS cancel_code,
           (SELECT l.qty_base FROM inventory.consignment_doc_line l
             WHERE l.tenant_id = x.tenant_id AND l.doc_id = x.id AND l.id = m.source_line_id AND l.variant_id = m.variant_id
               AND x.agreement_id = m.consignment_agreement_id
               AND m.warehouse_id = CASE WHEN m.move_kind = 'transfer_in' THEN x.to_warehouse_id ELSE x.warehouse_id END
               AND m.move_kind IN (CASE x.doc_type WHEN 'receipt' THEN 'consign_receipt' WHEN 'return' THEN 'consign_return' WHEN 'transfer' THEN 'transfer_out'
                                                   WHEN 'reclass' THEN 'adjust_out' ELSE 'adjust_' || l.direction END,
                                   CASE x.doc_type WHEN 'transfer' THEN 'transfer_in' END)) AS line_q
      INTO d FROM inventory.consignment_doc x WHERE x.tenant_id = m.tenant_id AND x.company_id = m.company_id AND x.id = m.source_doc_id;
  ELSE
    SELECT x.status, x.doc_date, 'HK_SALES_STOCK_LINK' AS link_code, 'HK_SALES_CANCEL_STOCK' AS cancel_code,
           (SELECT l.qty_base FROM sales.invoice_line l
             WHERE l.tenant_id = x.tenant_id AND l.invoice_id = x.id AND l.id = m.source_line_id AND l.variant_id = m.variant_id
               AND m.warehouse_id = coalesce(l.warehouse_id, x.warehouse_id)
               AND m.move_kind = CASE x.doc_kind WHEN 'invoice' THEN 'sale_issue' WHEN 'return' THEN 'sale_return' END) AS line_q
      INTO d FROM sales.invoice x WHERE x.tenant_id = m.tenant_id AND x.company_id = m.company_id AND x.id = m.source_doc_id;
  END IF;
  IF d.status IS NULL OR d.status = 'draft' THEN
    RETURN QUERY SELECT 'HK_INV_CONSIGN_MOVE_DOC', format('move %s belongs to no posted document (%s %s)', m.id, m.source_doc_type, m.source_doc_id);
    RETURN;
  END IF;
  IF m.reversal_of_move_id IS NOT NULL THEN
    IF d.status <> 'cancelled' THEN
      RETURN QUERY SELECT 'HK_INV_CONSIGN_MOVE_DOC', format('move %s reverses a move of a document that is not cancelled', m.id);
    END IF;
    RETURN;
  END IF;
  IF d.status = 'cancelled' AND NOT EXISTS (SELECT 1 FROM inventory.stock_move r WHERE r.tenant_id = m.tenant_id AND r.reversal_of_move_id = m.id) THEN
    RETURN QUERY SELECT d.cancel_code, format('move %s of a cancelled document is not reversed', m.id);
  END IF;
  IF m.move_date <> d.doc_date THEN
    RETURN QUERY SELECT 'HK_INV_CONSIGN_MOVE_DOC', format('move %s is dated %s, its document %s', m.id, m.move_date, d.doc_date);
  END IF;
  SELECT sum(abs(s.qty_base)) INTO v_moved FROM inventory.stock_move s
   WHERE s.tenant_id = m.tenant_id AND s.source_doc_id = m.source_doc_id AND s.source_line_id IS NOT DISTINCT FROM m.source_line_id
     AND s.move_kind = m.move_kind AND s.reversal_of_move_id IS NULL;
  IF d.line_q IS DISTINCT FROM v_moved THEN
    RETURN QUERY SELECT d.link_code, format('move %s (%s): the line moves %s, the document line has %s', m.id, m.move_kind, v_moved,
                                            coalesce(d.line_q::text, 'no such line'));
  END IF;
END $$;

CREATE OR REPLACE FUNCTION inventory.consigned_move_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE p record;
BEGIN
  SELECT * INTO p FROM inventory.consigned_move_problem(NEW.id) LIMIT 1;
  IF p.code IS NOT NULL THEN
    PERFORM core.raise_hk(p.code, 'a consigned move belongs to a line of its posted document: ' || p.detail);
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_consigned_move_verify ON inventory.stock_move;
CREATE CONSTRAINT TRIGGER trg_consigned_move_verify AFTER INSERT ON inventory.stock_move
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.consignment_agreement_id IS NOT NULL) EXECUTE FUNCTION inventory.consigned_move_verify();

-- ---------- فروش و برگشت امانی (sales) ----------
-- سطر مدل حق‌العملی: پول امانت‌گذار است، نه درآمد فروشگاه (sales.invoice_gl_expected آن را از درآمد، تخفیف و مالیات جدا می‌کند)
CREATE OR REPLACE FUNCTION sales.is_agency_line(p_agreement_id uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT a.tax_model = 'agency' FROM inventory.consignment_agreement a WHERE a.id = p_agreement_id), false)
$$;

-- قاعدهٔ یگانهٔ مبالغ ردیف تعهد فروش و برگشت امانی (INV-CSG-07؛ RA-05، RA-09، RA-15): سرویس فروش ردیف‌ها را با همین تابع می‌سازد، راستی‌آزمایی
-- سند و consignment_verify_all آن‌ها را با همین می‌سنجند و سند GL حق‌العملی از همین می‌آید.
--   * خالص و مالیات هر حرکت = سهم تجمعی سطر به ترتیب ثبت حرکت‌ها: round(N × تجمعی ÷ Q) منهای همان برای حرکت پیشین؛ پس جمع سهم حرکت‌های یک
--     سطر دقیقاً مبلغ سطر است، هر چند حرکت داشته باشد.
--   * فروش: سطر قرارداد = سطر مؤثر تاریخ حرکت؛ فروش آفلاین پیش از شروع شرایط = قدیمی‌ترین سطر. حق‌العمل = خالص × درصد. بدهی: حق‌العملی =
--     خالص + مالیات؛ خرید-فروش کمیسیونی = خالص − حق‌العمل؛ بهای توافقی = بها × مقدار.
--   * برگشت: سطر قرارداد فروش اصلی. حق‌العمل (و در خرید-فروش بدهی) = سهم تجمعی همان مبلغ فروش اصلی منهای آنچه برگشت‌های زندهٔ پیشین (تا
--     لحظهٔ ثبت همین حرکت) برگردانده‌اند؛ پس برگشت کامل، در هر چند نوبت، دقیقاً صفر می‌شود و یک ریال معلق نمی‌ماند.
CREATE OR REPLACE FUNCTION sales.consignment_entry_rule(p_invoice_id uuid)
RETURNS TABLE (move_id uuid, agreement_line_id uuid, sale_net_base numeric, sale_tax_base numeric, commission_base numeric, liability_base numeric)
LANGUAGE sql STABLE AS $$
  WITH mv AS (
    SELECT s.id, s.tenant_id, s.move_kind, s.variant_id, s.move_date, s.origin, s.posting_seq, s.consignment_agreement_id AS ag, abs(s.qty_base) AS q,
           sum(abs(s.qty_base)) OVER (PARTITION BY s.source_line_id, s.variant_id ORDER BY s.posting_seq) AS cum,
           x.qty_base AS line_q, x.net_amount * i.exchange_rate AS net,
           (x.vat_amount + x.other_tax_amount + x.other_levy_amount) * i.exchange_rate AS tax, x.original_line_id,
           inventory.company_minor(s.company_id) AS bm
      FROM sales.invoice i
      JOIN inventory.stock_move s ON s.tenant_id = i.tenant_id AND s.source_doc_id = i.id AND s.reversal_of_move_id IS NULL
      JOIN sales.invoice_line x ON x.tenant_id = s.tenant_id AND x.id = s.source_line_id
     WHERE i.id = p_invoice_id),
  sh AS (
    SELECT mv.*, a.tax_model,
           (CASE WHEN mv.move_kind = 'sale_return' THEN -1 ELSE 1 END)
             * (round(mv.net * mv.cum / mv.line_q, mv.bm) - round(mv.net * (mv.cum - mv.q) / mv.line_q, mv.bm)) AS v_net,
           (CASE WHEN mv.move_kind = 'sale_return' THEN -1 ELSE 1 END)
             * (round(mv.tax * mv.cum / mv.line_q, mv.bm) - round(mv.tax * (mv.cum - mv.q) / mv.line_q, mv.bm)) AS v_tax,
           min(mv.posting_seq) OVER w AS first_seq, sum(mv.q) OVER (w ORDER BY mv.posting_seq) AS ret_cum
      FROM mv JOIN inventory.consignment_agreement a ON a.tenant_id = mv.tenant_id AND a.id = mv.ag
    WINDOW w AS (PARTITION BY mv.original_line_id, mv.ag)),
  sale AS (
    SELECT sh.id, l.id AS line_id, sh.v_net, sh.v_tax, c.com,
           CASE WHEN sh.tax_model = 'agency' THEN sh.v_net + sh.v_tax WHEN l.pricing_basis = 'commission' THEN sh.v_net - c.com
                ELSE round(l.agreed_unit_cost * sh.q, sh.bm) END AS liab
      FROM sh
      LEFT JOIN inventory.consignment_agreement_line l ON l.tenant_id = sh.tenant_id
           AND l.id = coalesce((inventory.consignment_line_on(sh.ag, sh.variant_id, sh.move_date)).id,
                               CASE WHEN sh.origin = 'offline_device' THEN (inventory.consignment_memo_line(sh.ag, sh.variant_id)).id END)
      CROSS JOIN LATERAL (SELECT CASE WHEN l.pricing_basis = 'commission' THEN round(sh.v_net * l.commission_percent / 100, sh.bm) ELSE 0 END AS com) c
     WHERE sh.move_kind = 'sale_issue'),
  ret AS (
    SELECT sh.id, o.line_id, sh.v_net, sh.v_tax,
           -(round(o.com * (p.q + sh.ret_cum) / o.q, sh.bm)
             - CASE WHEN sh.ret_cum = sh.q THEN p.com ELSE round(o.com * (p.q + sh.ret_cum - sh.q) / o.q, sh.bm) END) AS com,
           CASE WHEN sh.tax_model = 'agency' THEN sh.v_net + sh.v_tax
                ELSE -(round(o.liab * (p.q + sh.ret_cum) / o.q, sh.bm)
                       - CASE WHEN sh.ret_cum = sh.q THEN p.liab ELSE round(o.liab * (p.q + sh.ret_cum - sh.q) / o.q, sh.bm) END) END AS liab
      FROM sh
      -- فروش اصلی همان سطر از همان قرارداد
      LEFT JOIN LATERAL (
        SELECT (array_agg(e.agreement_line_id ORDER BY m.posting_seq))[1] AS line_id, sum(e.qty_base) AS q, sum(e.commission_base) AS com,
               sum(e.liability_base) AS liab
          FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
         WHERE e.tenant_id = sh.tenant_id AND e.source_line_id = sh.original_line_id AND e.agreement_id = sh.ag AND e.entry_kind = 'sale'
           AND e.reversal_of_entry_id IS NULL) o ON true
      -- برگشت‌های پیشین همان سطر و قرارداد که هنگام ثبت این برگشت زنده بودند
      LEFT JOIN LATERAL (
        SELECT coalesce(-sum(e.qty_base), 0) AS q, coalesce(-sum(e.commission_base), 0) AS com, coalesce(-sum(e.liability_base), 0) AS liab
          FROM inventory.consignment_entry e
          JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
          JOIN sales.invoice_line x ON x.tenant_id = e.tenant_id AND x.id = e.source_line_id AND x.original_line_id = sh.original_line_id
         WHERE e.tenant_id = sh.tenant_id AND e.agreement_id = sh.ag AND e.entry_kind = 'sale_return' AND e.reversal_of_entry_id IS NULL
           AND e.source_doc_id <> p_invoice_id AND m.posting_seq < sh.first_seq
           AND NOT EXISTS (SELECT 1 FROM inventory.stock_move v WHERE v.tenant_id = m.tenant_id AND v.reversal_of_move_id = m.id
                              AND v.posting_seq < sh.first_seq)) p ON true
     WHERE sh.move_kind = 'sale_return')
  SELECT sale.id, sale.line_id, sale.v_net, sale.v_tax, sale.com, sale.liab FROM sale
  UNION ALL SELECT ret.id, ret.line_id, ret.v_net, ret.v_tax, ret.com, ret.liab FROM ret
$$;

-- سهم GL سطرهای حق‌العملی یک فاکتور/برگشت (INV-CSG-09): پول امانت‌گذار است، نه درآمد فروشگاه — بس واسط سهم امانت‌گذار = بدهی (خالص +
-- مالیات‌ها) منهای حق‌العمل ردیف‌های حق‌العملی همین سند، پس واسط همیشه با ردیف‌های تعهد برابر است (RA-09)؛ حق‌العمل همان لحظهٔ فروش درآمد
-- فروشگاه است (شناسایی تعهدی درآمد عامل، استاندارد درآمد/IFRS 15؛ CSG-AT-07). برگشت قرینه. فاکتور حق‌العمل بعداً همان حق‌العمل را از
-- واسط به دریافتنی امانت‌گذار می‌برد (sales.invoice_gl_expected)، پس واسط پس از فاکتور حق‌العمل = تمام پول فروش و تسویه آن را صفر می‌کند.
CREATE OR REPLACE FUNCTION sales.consignment_gl_part(p_inv sales.invoice) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT jsonb_build_object('sales.consignment_agency_clearing', coalesce(sum(e.commission_base - e.liability_base), 0),
                            'sales.consignment_commission_income', -coalesce(sum(e.commission_base), 0))
    FROM sales.consignment_entry_rule(p_inv.id) e
    JOIN inventory.stock_move m ON m.tenant_id = p_inv.tenant_id AND m.id = e.move_id
   WHERE sales.is_agency_line(m.consignment_agreement_id)
$$;

-- راستی‌آزمایی امانی فاکتور/برگشت ثبت‌شده (از sales.invoice_verify؛ INV-CSG-06..10)
CREATE OR REPLACE FUNCTION sales.consignment_verify(p_inv sales.invoice) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE v_bad text; v_bm smallint := inventory.company_minor(p_inv.company_id); r numeric := p_inv.exchange_rate;
BEGIN
  -- اصلاحی (ins=2): قیمت سطر امانی کمیسیونی یا حق‌العملی مبنای تعهد است؛ فقط برگشت و فروش دوباره (INV-CSG-10)
  IF p_inv.doc_kind = 'correction' THEN
    IF EXISTS (SELECT 1 FROM inventory.consignment_entry x
                 JOIN inventory.consignment_agreement a ON a.tenant_id = x.tenant_id AND a.id = x.agreement_id
                 JOIN inventory.consignment_agreement_line l ON l.tenant_id = x.tenant_id AND l.id = x.agreement_line_id
                WHERE x.tenant_id = p_inv.tenant_id AND x.source_doc_id = p_inv.original_invoice_id
                  AND (a.tax_model = 'agency' OR l.pricing_basis = 'commission')) THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGN_CORRECTION',
        'an invoice with commission-based or agency consigned lines is corrected by a return and a new sale, not by a corrective invoice');
    END IF;
    -- اصلاحی فاکتور حق‌العمل (RA-05، RB-09): همهٔ ردیف‌های نسخهٔ پیشین را دوباره نام می‌برد و ردیف‌های تازه (معمولاً حق‌العمل منفی برگشت‌ها)
    -- را می‌افزاید؛ پس نسخهٔ جاری همیشه فهرست کامل ردیف‌های مطالبه‌شده است و ابطال اصلاحی هیچ ردیفی را دوباره‌مطالبه یا گم نمی‌کند
    IF EXISTS (SELECT 1 FROM sales.consignment_fee_entry f
                WHERE f.tenant_id = p_inv.tenant_id AND f.invoice_id = p_inv.supersedes_invoice_id
                  AND NOT EXISTS (SELECT 1 FROM sales.consignment_fee_entry n WHERE n.tenant_id = f.tenant_id AND n.invoice_id = p_inv.id
                                     AND n.entry_id = f.entry_id)) THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGN_FEE', 'the correction of a fee invoice names every entry of the version it replaces, plus the new ones');
    END IF;
  END IF;
  -- سطر ↔ مالکیت: سطر دارای قرارداد فقط از همان قرارداد ورودی همان شرکت مصرف می‌کند (فقط فروش مستقیم/صندوق)؛ هر حرکت قرارداد
  -- حق‌العملی روی سطری با همان قرارداد است (تا مبالغ آن سطر به واسط امانت‌گذار برود) (INV-CSG-06)
  SELECT string_agg(format('line %s', l.line_no), ', ' ORDER BY l.line_no) INTO v_bad
    FROM sales.invoice_line l
    LEFT JOIN inventory.consignment_agreement la ON la.tenant_id = l.tenant_id AND la.id = l.consignment_agreement_id
   WHERE l.tenant_id = p_inv.tenant_id AND l.invoice_id = p_inv.id AND p_inv.doc_kind <> 'correction'
     AND ((l.consignment_agreement_id IS NOT NULL AND l.line_kind <> 'consignment_fee'
           AND (la.direction <> 'in' OR la.company_id <> p_inv.company_id OR p_inv.stock_mode <> 'immediate'
                OR EXISTS (SELECT 1 FROM inventory.stock_move s WHERE s.tenant_id = l.tenant_id AND s.source_doc_id = p_inv.id
                             AND s.source_line_id = l.id AND s.reversal_of_move_id IS NULL
                             AND s.consignment_agreement_id IS DISTINCT FROM l.consignment_agreement_id)))
          OR EXISTS (SELECT 1 FROM inventory.stock_move s
                       JOIN inventory.consignment_agreement a ON a.tenant_id = s.tenant_id AND a.id = s.consignment_agreement_id
                      WHERE s.tenant_id = l.tenant_id AND s.source_doc_id = p_inv.id AND s.source_line_id = l.id
                        AND s.reversal_of_move_id IS NULL AND a.tax_model = 'agency' AND l.consignment_agreement_id IS DISTINCT FROM a.id));
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGN_LINE', 'consigned line ownership does not match its stock moves: ' || v_bad);
  END IF;
  -- فاکتور حق‌العمل به امانت‌گذار (INV-CSG-09): خالص هر سطر consignment_fee = Σ حق‌العمل ردیف‌های پیوندش در sales.consignment_fee_entry (ارز
  -- پایه)؛ ردیف‌ها فروش/برگشت همان قرارداد حق‌العملی همان شرکت‌اند که امانت‌گذارش (یا جانشین ادغام او؛ RA-04) مشتری فاکتور است؛ هیچ ردیفی
  -- در دو فاکتور حق‌العمل جاری (ثبت‌شده و جایگزین‌نشده با اصلاحی) نیست (قفل مشورتی امانت‌گذار)
  IF EXISTS (SELECT 1 FROM sales.invoice_line l WHERE l.tenant_id = p_inv.tenant_id AND l.invoice_id = p_inv.id AND l.line_kind = 'consignment_fee')
     OR EXISTS (SELECT 1 FROM sales.consignment_fee_entry f WHERE f.tenant_id = p_inv.tenant_id AND f.invoice_id = p_inv.id) THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('sales.consignment_fee:'
              || inventory.canonical_party(p_inv.tenant_id, p_inv.customer_party_id)::text, 0));
    SELECT string_agg(z, '; ') INTO v_bad FROM (
      SELECT format('fee line %s', l.line_no) AS z
        FROM sales.invoice_line l
        JOIN inventory.consignment_agreement a ON a.tenant_id = l.tenant_id AND a.id = l.consignment_agreement_id
       WHERE l.tenant_id = p_inv.tenant_id AND l.invoice_id = p_inv.id AND l.line_kind = 'consignment_fee'
         AND (inventory.canonical_party(a.tenant_id, a.party_id) <> inventory.canonical_party(p_inv.tenant_id, p_inv.customer_party_id)
              OR a.company_id <> p_inv.company_id
              OR NOT EXISTS (SELECT 1 FROM sales.consignment_fee_entry f WHERE f.tenant_id = l.tenant_id AND f.invoice_line_id = l.id)
              OR round(l.net_amount * r, v_bm) <> (SELECT coalesce(sum(x.commission_base), 0) FROM sales.consignment_fee_entry f
                                                     JOIN inventory.consignment_entry x ON x.tenant_id = f.tenant_id AND x.id = f.entry_id
                                                    WHERE f.tenant_id = l.tenant_id AND f.invoice_line_id = l.id))
      UNION ALL
      SELECT format('fee entry %s', f.entry_id)
        FROM sales.consignment_fee_entry f
        JOIN inventory.consignment_entry x ON x.tenant_id = f.tenant_id AND x.id = f.entry_id
        LEFT JOIN sales.invoice_line l ON l.tenant_id = f.tenant_id AND l.id = f.invoice_line_id
       WHERE f.tenant_id = p_inv.tenant_id AND f.invoice_id = p_inv.id
         AND (l.invoice_id IS DISTINCT FROM p_inv.id OR l.line_kind <> 'consignment_fee' OR x.agreement_id <> l.consignment_agreement_id
              OR x.entry_kind = 'shrinkage'
              OR EXISTS (SELECT 1 FROM sales.consignment_fee_entry o
                          WHERE o.tenant_id = f.tenant_id AND o.entry_id = f.entry_id AND o.invoice_id <> p_inv.id
                            AND sales.is_current_version(o.invoice_id)))) q;
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGN_FEE', 'a fee invoice bills each agency commission entry of its consignor once, at the entries'' total: ' || v_bad);
    END IF;
  END IF;
  -- ردیف تعهد هر حرکت امانی (INV-CSG-07) = قاعدهٔ یگانهٔ sales.consignment_entry_rule
  SELECT string_agg(format('move %s needs a liability entry (line %s, net %s, tax %s, commission %s, liability %s); found %s', x.move_id,
                           x.agreement_line_id, x.sale_net_base, x.sale_tax_base, x.commission_base, x.liability_base,
                           CASE WHEN e.id IS NULL THEN 'none'
                                ELSE format('line %s, net %s, tax %s, commission %s, liability %s', e.agreement_line_id, e.sale_net_base,
                                            e.sale_tax_base, e.commission_base, e.liability_base) END), '; ') INTO v_bad
    FROM sales.consignment_entry_rule(p_inv.id) x
    LEFT JOIN inventory.consignment_entry e ON e.tenant_id = p_inv.tenant_id AND e.move_id = x.move_id
   WHERE e.id IS NULL OR x.agreement_line_id IS NULL
      OR (e.agreement_line_id, e.sale_net_base, e.sale_tax_base, e.commission_base, e.liability_base)
         IS DISTINCT FROM (x.agreement_line_id, x.sale_net_base, x.sale_tax_base, x.commission_base, x.liability_base);
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGN_ENTRY', v_bad);
  END IF;
  -- واسط سهم امانت‌گذار در فاکتور ارزی هم بی رواداری = ردیف‌های تعهد و فاکتور حق‌العمل (RA-09)؛ تفاوت گرد کردن ارز به کلید ledger.rounding می‌رود
  IF p_inv.gl_mode = 'per_document' AND inventory.gl_tolerance(p_inv.company_id, p_inv.currency) > 0 THEN
    PERFORM inventory.assert_gl_amounts(p_inv.gl_journal_id, jsonb_build_object('sales.consignment_agency_clearing',
              coalesce((sales.invoice_gl_expected(p_inv) ->> 'sales.consignment_agency_clearing')::numeric, 0)), 0);
  END IF;
  -- سقف برگشت امانی: برای هر (سطر فروش اصلی، قرارداد) برگشت زنده ≤ خروج زنده؛ و برگشت کامل یعنی حق‌العمل (و در خرید-فروش بدهی) زندهٔ آن
  -- فروش دقیقاً صفر (INV-CSG-07؛ RA-05). دو برگشت هم‌زمان که همدیگر را ندیده‌اند اینجا گرفته می‌شوند (سطر اصلی را invoice_verify قفل کرده است)
  IF p_inv.doc_kind = 'return' THEN
    SELECT string_agg(format('line %s agreement %s: returned %s of %s, commission left %s, liability left %s', z.ol, z.ag, z.ret, z.iss, z.com, z.liab),
                      '; ') INTO v_bad FROM (
      SELECT x.original_line_id AS ol, s.consignment_agreement_id AS ag,
             (SELECT coalesce(sum(r2.qty_base), 0) FROM inventory.stock_move r2 JOIN sales.invoice_line x2 ON x2.tenant_id = r2.tenant_id AND x2.id = r2.source_line_id
               WHERE r2.tenant_id = p_inv.tenant_id AND x2.original_line_id = x.original_line_id AND r2.move_kind = 'sale_return'
                 AND r2.consignment_agreement_id = s.consignment_agreement_id AND r2.reversal_of_move_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM inventory.stock_move v WHERE v.tenant_id = r2.tenant_id AND v.reversal_of_move_id = r2.id)) AS ret,
             (SELECT coalesce(sum(-i2.qty_base), 0) FROM inventory.stock_move i2
               WHERE i2.tenant_id = p_inv.tenant_id AND i2.source_line_id = x.original_line_id AND i2.move_kind = 'sale_issue'
                 AND i2.consignment_agreement_id = s.consignment_agreement_id AND i2.reversal_of_move_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM inventory.stock_move v WHERE v.tenant_id = i2.tenant_id AND v.reversal_of_move_id = i2.id)) AS iss,
             (SELECT coalesce(sum(e.commission_base), 0) FROM inventory.consignment_entry e JOIN sales.invoice_line x3 ON x3.tenant_id = e.tenant_id AND x3.id = e.source_line_id
               WHERE e.tenant_id = p_inv.tenant_id AND e.agreement_id = s.consignment_agreement_id
                 AND (x3.id = x.original_line_id OR x3.original_line_id = x.original_line_id)) AS com,
             (SELECT coalesce(sum(e.liability_base), 0) FROM inventory.consignment_entry e JOIN sales.invoice_line x3 ON x3.tenant_id = e.tenant_id AND x3.id = e.source_line_id
               WHERE e.tenant_id = p_inv.tenant_id AND e.agreement_id = s.consignment_agreement_id AND NOT sales.is_agency_line(e.agreement_id)
                 AND (x3.id = x.original_line_id OR x3.original_line_id = x.original_line_id)) AS liab
        FROM inventory.stock_move s JOIN sales.invoice_line x ON x.tenant_id = s.tenant_id AND x.id = s.source_line_id
       WHERE s.tenant_id = p_inv.tenant_id AND s.source_doc_id = p_inv.id AND s.reversal_of_move_id IS NULL
         AND s.consignment_agreement_id IS NOT NULL
       GROUP BY x.original_line_id, s.consignment_agreement_id) z
     WHERE z.ret > z.iss OR (z.ret = z.iss AND (z.com <> 0 OR z.liab <> 0));
    IF v_bad IS NOT NULL THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGN_RETURN', 'consigned returns exceed what was sold from that agreement or leave commission or liability behind: ' || v_bad);
    END IF;
  END IF;
END $$;

-- ---------- فاکتور حق‌العمل به امانت‌گذار (sales؛ مدل حق‌العملی؛ INV-CSG-09) ----------
-- فاکتور فروش عادی خدمت به امانت‌گذار با سطرهای consignment_fee؛ هر سطر ردیف‌های تعهدی را که حق‌العملشان را مطالبه می‌کند نام می‌برد.
-- ردیف تکراری در دو فاکتور حق‌العمل ثبت‌شده را sales.consignment_verify رد می‌کند (ابطال فاکتور ردیف‌ها را برای فاکتور تازه آزاد می‌کند).
CREATE TABLE IF NOT EXISTS sales.consignment_fee_entry (
  tenant_id        uuid NOT NULL REFERENCES core.tenant(id),
  id               uuid NOT NULL DEFAULT uuidv7(),
  invoice_id       uuid NOT NULL,
  invoice_line_id  uuid NOT NULL,
  entry_id         uuid NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, invoice_id, entry_id),
  FOREIGN KEY (tenant_id, invoice_id) REFERENCES sales.invoice(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, invoice_line_id) REFERENCES sales.invoice_line(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, entry_id) REFERENCES inventory.consignment_entry(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.consignment_fee_entry');
CREATE INDEX IF NOT EXISTS consign_fee_entry_entry_idx ON sales.consignment_fee_entry (tenant_id, entry_id);
CREATE INDEX IF NOT EXISTS consign_fee_entry_line_idx ON sales.consignment_fee_entry (tenant_id, invoice_line_id);
DROP TRIGGER IF EXISTS trg_line_guard ON sales.consignment_fee_entry;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.consignment_fee_entry
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.invoice', 'invoice_id');

-- ---------- صورت‌حساب تسویهٔ امانی (purchase) ----------
-- ردیف‌های تعهد یک قرارداد ورودی تا period_to را (هر ردیف یک‌بار؛ تسویهٔ جزئی آزاد) به قلم پرداختنی امانت‌گذار تبدیل می‌کند:
--   accrued_total = Σ بدهی ردیف‌های مدل خرید-فروش و کسری؛ agency_total = Σ (خالص + مالیات) ردیف‌های فروش حق‌العملی؛
--   payable = accrued + agency + مالیات صورتحساب امانت‌گذار (فقط خرید-فروش؛ اعتبار مالیاتی با رسیدن صورتحساب مؤدیان او، ۰۷).
-- سند GL (source_module='purchase'): بد بدهی امانی / بد واسط حق‌العملی / بد مالیات خرید / بس پرداختنی [امانت‌گذار].
-- حق‌العمل‌کاری: حق‌العمل فروشگاه = Σ حق‌العمل ردیف‌ها، با «فاکتور حق‌العمل» sales (فاکتور فروش عادی خدمت به امانت‌گذار، سطر
-- consignment_fee با پیوند ردیف‌ها در sales.consignment_fee_entry؛ مالیات و صورتحساب مؤدیانش مثل هر فروش) مطالبه می‌شود و treasury
-- دریافتنی آن را با پرداختنی همین تسویه تهاتر می‌کند (تخصیص offset). purchase و sales هم‌لایه‌اند و یکدیگر را نمی‌شناسند (R-XFK).
CREATE TABLE IF NOT EXISTS purchase.consignment_settlement (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,
  branch_id              uuid NOT NULL,
  agreement_id           uuid NOT NULL,
  party_id               uuid NOT NULL,
  tax_model              text NOT NULL CHECK (tax_model IN ('principal','agency')),
  status                 text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date               date NOT NULL,
  period_to              date NOT NULL,
  due_date               date,
  number_issued_id       uuid,
  doc_no                 text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  currency               char(3) NOT NULL REFERENCES ref.currency(code),
  currency_minor         smallint NOT NULL CHECK (currency_minor BETWEEN 0 AND 4),
  qty_total              core.qty NOT NULL DEFAULT 0,
  sale_net_total         core.amount NOT NULL DEFAULT 0,
  sale_tax_total         core.amount NOT NULL DEFAULT 0,
  commission_total       core.amount NOT NULL DEFAULT 0,
  accrued_total          core.amount NOT NULL DEFAULT 0,
  agency_total           core.amount NOT NULL DEFAULT 0,
  -- علامت‌دار (CSG-AT-05، FLOW-04، D4R-DB-08): دوره‌ای که برگشت‌ها بر فروش می‌چربد پرداختنی منفی دارد = یادداشت بدهکار امانت‌گذار (قلم باز
  -- دریافتنی‌گونهٔ treasury با party_role='supplier'، direction='debit')؛ مالیات منفی = صورتحساب برگشتی/اصلاحی مؤدیان امانت‌گذار
  -- (tax.purchase_entry با reverses_entry_id، علامت −۱)
  vat_input_amount       core.amount NOT NULL DEFAULT 0,
  payable_amount         core.amount NOT NULL DEFAULT 0,
  consignor_invoice_no   text CHECK (consignor_invoice_no = core.fa_normalize_ident(consignor_invoice_no) AND char_length(consignor_invoice_no) BETWEEN 1 AND 60),
  consignor_invoice_date date,
  consignor_taxid        text CHECK (consignor_taxid ~ '^[A-Za-z0-9]{22}$'),
  tax_snapshot           jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(tax_snapshot) = 'object'),
  gl_journal_id          uuid,
  cancel_journal_id      uuid,
  notes                  text CHECK (notes = core.fa_normalize_text(notes)),
  posted_by              uuid,
  posted_at              timestamptz,
  cancelled_by           uuid,
  cancelled_at           timestamptz,
  cancel_reason          text,
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  row_version            integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  FOREIGN KEY (tenant_id, company_id, agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, gl_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT csettle_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL)),
  -- سند GL لازم است مگر وقتی همهٔ مبالغ صفرند (فروش و برگشت کاملش؛ RA-16)
  CONSTRAINT csettle_journal CHECK (status = 'draft' OR gl_journal_id IS NOT NULL
                                    OR (accrued_total = 0 AND agency_total = 0 AND vat_input_amount = 0 AND payable_amount = 0)),
  CONSTRAINT csettle_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)
                                   AND (status <> 'cancelled' OR gl_journal_id IS NULL OR cancel_journal_id IS NOT NULL)),
  CONSTRAINT csettle_dates CHECK (period_to <= doc_date AND (due_date IS NULL OR due_date >= doc_date)),
  -- خرید-فروش: بی واسط حق‌العملی؛ حق‌العملی: بی صورتحساب خرید (مالیات فروش کالا مال امانت‌گذار است و از واسط به او می‌رسد)
  CONSTRAINT csettle_model CHECK ((tax_model = 'principal' AND agency_total = 0) OR (tax_model = 'agency' AND vat_input_amount = 0)),
  CONSTRAINT csettle_payable CHECK (payable_amount = accrued_total + agency_total + vat_input_amount)
);
SELECT core.enable_tenant_rls('purchase.consignment_settlement');
CREATE INDEX IF NOT EXISTS csettle_agreement_idx ON purchase.consignment_settlement (tenant_id, agreement_id, period_to);
-- ارتقا: قیدهای نامنفی نسخهٔ پیشین برداشته می‌شوند (تسویهٔ اعتباری)
ALTER TABLE purchase.consignment_settlement DROP CONSTRAINT IF EXISTS consignment_settlement_vat_input_amount_check;
ALTER TABLE purchase.consignment_settlement DROP CONSTRAINT IF EXISTS consignment_settlement_payable_amount_check;
-- ارتقا (idempotent): تسویهٔ صفر بی سند GL (RA-16)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'purchase.consignment_settlement'::regclass AND conname = 'csettle_journal') THEN
    ALTER TABLE purchase.consignment_settlement DROP CONSTRAINT IF EXISTS csettle_number;
    ALTER TABLE purchase.consignment_settlement ADD CONSTRAINT csettle_number
      CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL));
    ALTER TABLE purchase.consignment_settlement ADD CONSTRAINT csettle_journal
      CHECK (status = 'draft' OR gl_journal_id IS NOT NULL OR (accrued_total = 0 AND agency_total = 0 AND vat_input_amount = 0 AND payable_amount = 0));
    ALTER TABLE purchase.consignment_settlement DROP CONSTRAINT IF EXISTS csettle_cancel;
    ALTER TABLE purchase.consignment_settlement ADD CONSTRAINT csettle_cancel
      CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)
             AND (status <> 'cancelled' OR gl_journal_id IS NULL OR cancel_journal_id IS NOT NULL));
  END IF;
END $$;
-- صورتحساب مؤدیان امانت‌گذار یک‌بار (FLOW-05؛ هم‌الگوی pinv_taxid_uq و pinv_supplier_no_uq فاکتور خرید)
CREATE UNIQUE INDEX IF NOT EXISTS csettle_taxid_uq ON purchase.consignment_settlement (tenant_id, consignor_taxid)
  WHERE consignor_taxid IS NOT NULL AND status <> 'cancelled';
CREATE UNIQUE INDEX IF NOT EXISTS csettle_consignor_no_uq ON purchase.consignment_settlement (tenant_id, company_id, party_id, consignor_invoice_no)
  WHERE consignor_invoice_no IS NOT NULL AND status <> 'cancelled';

-- صندوق ورودی کارپوشه ↔ صورت‌حساب تسویه (FLOW-05): صورتحساب مؤدیان امانت‌گذار برای مقدار فروش‌رفته با تسویه تطبیق می‌شود، نه با فاکتور خرید
ALTER TABLE purchase.moadian_inbox_invoice ADD COLUMN IF NOT EXISTS matched_settlement_id uuid;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'purchase.moadian_inbox_invoice'::regclass AND conname = 'inbox_matched_settlement_fk') THEN
    ALTER TABLE purchase.moadian_inbox_invoice ADD CONSTRAINT inbox_matched_settlement_fk
      FOREIGN KEY (tenant_id, company_id, matched_settlement_id) REFERENCES purchase.consignment_settlement(tenant_id, company_id, id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'purchase.moadian_inbox_invoice'::regclass AND conname = 'inbox_match_shape'
                    AND pg_get_constraintdef(oid) LIKE '%matched_settlement_id%') THEN
    ALTER TABLE purchase.moadian_inbox_invoice DROP CONSTRAINT IF EXISTS inbox_match_shape;
    ALTER TABLE purchase.moadian_inbox_invoice ADD CONSTRAINT inbox_match_shape CHECK (
         (match_status = 'matched' AND num_nonnulls(matched_invoice_id, matched_settlement_id) = 1 AND matched_at IS NOT NULL)
      OR (match_status = 'candidate' AND num_nonnulls(matched_invoice_id, matched_settlement_id) = 1 AND matched_at IS NULL)
      OR (match_status = 'ignored' AND num_nonnulls(matched_invoice_id, matched_settlement_id) = 0 AND ignore_reason IS NOT NULL)
      OR (match_status = 'unmatched' AND num_nonnulls(matched_invoice_id, matched_settlement_id) = 0));
  END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS inbox_one_settlement_match ON purchase.moadian_inbox_invoice (tenant_id, matched_settlement_id)
  WHERE match_status = 'matched' AND matched_settlement_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS purchase.consignment_settlement_line (
  tenant_id      uuid NOT NULL REFERENCES core.tenant(id),
  id             uuid NOT NULL DEFAULT uuidv7(),
  settlement_id  uuid NOT NULL,
  entry_id       uuid NOT NULL,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, settlement_id, entry_id),
  FOREIGN KEY (tenant_id, settlement_id) REFERENCES purchase.consignment_settlement(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, entry_id) REFERENCES inventory.consignment_entry(tenant_id, id)
);
SELECT core.enable_tenant_rls('purchase.consignment_settlement_line');
CREATE INDEX IF NOT EXISTS csettle_line_entry_idx ON purchase.consignment_settlement_line (tenant_id, entry_id);

DROP TRIGGER IF EXISTS trg_doc_guard ON purchase.consignment_settlement;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.consignment_settlement
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON purchase.consignment_settlement_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON purchase.consignment_settlement_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('purchase.consignment_settlement', 'settlement_id');

-- راستی‌آزمایی تسویه (deferred؛ INV-CSG-12..14): قرارداد ورودی همان امانت‌گذار (یا جانشین ادغام او؛ RA-04) و مدل؛ شماره؛ ردیف‌های همان قرارداد تا period_to؛
-- هیچ ردیف در دو تسویهٔ ثبت‌شده (قفل مشورتی قرارداد)؛ جمع‌ها = Σ ردیف‌ها؛ سند GL به تفکیک کلید. ابطال: GL برگشت خورده.
CREATE OR REPLACE FUNCTION purchase.consignment_settlement_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a inventory.consignment_agreement; t record;
BEGIN
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'purchase', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'purchase', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended('purchase.consignment_settlement:' || NEW.agreement_id::text, 0));
  SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.agreement_id;
  IF a.direction <> 'in' OR inventory.canonical_party(a.tenant_id, a.party_id) <> inventory.canonical_party(NEW.tenant_id, NEW.party_id)
     OR a.tax_model <> NEW.tax_model OR a.currency <> NEW.currency THEN
    PERFORM core.raise_hk('HK_PUR_CONSIGN_SETTLEMENT_AGREEMENT',
      'a settlement belongs to an inbound agreement of the same consignor, tax model and currency');
  END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'purchase.consignment_settlement', NEW.id);
  SELECT count(*) AS n, coalesce(sum(e.qty_base), 0) AS q, coalesce(sum(e.sale_net_base), 0) AS net, coalesce(sum(e.sale_tax_base), 0) AS tax,
         coalesce(sum(e.commission_base), 0) AS com,
         coalesce(sum(e.liability_base) FILTER (WHERE e.entry_kind = 'shrinkage' OR a.tax_model = 'principal'), 0) AS accrued,
         coalesce(sum(e.liability_base) FILTER (WHERE e.entry_kind <> 'shrinkage' AND a.tax_model = 'agency'), 0) AS agency,
         bool_or(e.agreement_id <> NEW.agreement_id OR e.entry_date > NEW.period_to) AS foreign_or_late
    INTO t
    FROM purchase.consignment_settlement_line l JOIN inventory.consignment_entry e ON e.tenant_id = l.tenant_id AND e.id = l.entry_id
   WHERE l.tenant_id = NEW.tenant_id AND l.settlement_id = NEW.id;
  IF t.n = 0 THEN
    PERFORM core.raise_hk('HK_PUR_CONSIGN_SETTLEMENT_EMPTY', 'a posted consignment settlement needs at least one liability entry');
  END IF;
  IF t.foreign_or_late THEN
    PERFORM core.raise_hk('HK_PUR_CONSIGN_SETTLEMENT_ENTRY', 'settled entries belong to this agreement and are dated on or before period_to');
  END IF;
  IF EXISTS (SELECT 1 FROM purchase.consignment_settlement_line l
               JOIN purchase.consignment_settlement_line o ON o.tenant_id = l.tenant_id AND o.entry_id = l.entry_id AND o.settlement_id <> NEW.id
               JOIN purchase.consignment_settlement s ON s.tenant_id = o.tenant_id AND s.id = o.settlement_id AND s.status = 'posted'
              WHERE l.tenant_id = NEW.tenant_id AND l.settlement_id = NEW.id) THEN
    PERFORM core.raise_hk('HK_PUR_CONSIGN_SETTLEMENT_DUPLICATE', 'a liability entry is settled at most once');
  END IF;
  IF (NEW.qty_total, NEW.sale_net_total, NEW.sale_tax_total, NEW.commission_total, NEW.accrued_total, NEW.agency_total)
     IS DISTINCT FROM (t.q, t.net, t.tax, t.com, t.accrued, t.agency) THEN
    PERFORM core.raise_hk('HK_PUR_CONSIGN_SETTLEMENT_TOTALS',
      format('settlement totals must equal its entries (qty %s, net %s, tax %s, commission %s, accrued %s, agency %s)',
             t.q, t.net, t.tax, t.com, t.accrued, t.agency));
  END IF;
  PERFORM inventory.assert_gl_link(NEW.gl_journal_id, 'purchase', NEW.id);
  PERFORM inventory.assert_gl_amounts(NEW.gl_journal_id, jsonb_build_object(
            'inventory.consignment_accrued', NEW.accrued_total, 'sales.consignment_agency_clearing', NEW.agency_total,
            'tax.vat_receivable', NEW.vat_input_amount, 'purchase.payable', -NEW.payable_amount), 0);
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_csettle_verify ON purchase.consignment_settlement;
CREATE CONSTRAINT TRIGGER trg_csettle_verify AFTER INSERT OR UPDATE ON purchase.consignment_settlement
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION purchase.consignment_settlement_verify();

-- ---------- گزارش فروش امانت‌گیر (consignment-out؛ sales) ----------
-- امانت‌گیر فروش دوره را گزارش می‌کند؛ گزارش یک فاکتور فروش به خود امانت‌گیر از انبار امانت‌گیر را پشتیبانی می‌کند (درآمد و
-- بهای تمام‌شده همان‌جا). امانت‌گیر خریدار ماست (مدل خرید-فروش)، پس قیمت فاکتور = آنچه او واقعاً می‌پردازد (CSG-AT-12، FLOW-11):
-- بهای توافقی (مبنای بهای توافقی) یا قیمت فروش گزارش‌شده × (۱ − درصد حق‌العمل) (مبنای کمیسیونی)؛ حق‌العمل او کاهش قیمت است، نه هزینه با
-- سند جدا (commission_amount فقط برای صورت‌حساب امانت‌گیر ثبت می‌شود؛ ⚠ Q-CMP-26). سطر «کسری» (shortage) کسری کالای ما نزد امانت‌گیری را که
-- کسری با اوست به بهای توافقی (یا قیمت مرجع × (۱ − درصد)) به او می‌فروشد (CSG-AT-16).
-- گرد کردن (RB-04): قیمت واحد فاکتور = خالص واحد گردشده به واحد خرد ارز فاکتور (نیم به بالا)؛ حق‌العمل سطر = مقدار × (قیمت گزارش‌شده − قیمت
-- فاکتور)، پس «گزارش = فاکتور + حق‌العمل» بی یک ریال اختلاف. فاکتور گزارش تخفیف سطری یا فاکتوری ندارد (RA-08، RB-05) و تاریخ گزارش همان
-- تاریخ فاکتور است، پس قیمت از سطر مؤثر همان تاریخ می‌آید (RB-08).
CREATE TABLE IF NOT EXISTS sales.consignee_report (
  tenant_id              uuid NOT NULL REFERENCES core.tenant(id),
  id                     uuid NOT NULL DEFAULT uuidv7(),
  company_id             uuid NOT NULL,
  branch_id              uuid NOT NULL,
  agreement_id           uuid NOT NULL,
  party_id               uuid NOT NULL,
  status                 text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','posted','cancelled')),
  doc_date               date NOT NULL,
  period_from            date NOT NULL,
  period_to              date NOT NULL,
  number_issued_id       uuid,
  doc_no                 text CHECK (char_length(doc_no) BETWEEN 1 AND 100),
  consignee_ref          text CHECK (char_length(consignee_ref) BETWEEN 1 AND 100),
  sales_invoice_id       uuid,
  commission_total       core.amount NOT NULL DEFAULT 0 CHECK (commission_total >= 0),
  commission_journal_id  uuid,
  cancel_journal_id      uuid,
  posted_by              uuid,
  posted_at              timestamptz,
  cancelled_by           uuid,
  cancelled_at           timestamptz,
  cancel_reason          text,
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  row_version            integer NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, company_id, id),
  UNIQUE (tenant_id, number_issued_id),
  UNIQUE (tenant_id, sales_invoice_id),
  FOREIGN KEY (tenant_id, company_id, agreement_id) REFERENCES inventory.consignment_agreement(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, branch_id) REFERENCES core.branch(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, party_id) REFERENCES parties.party(tenant_id, id),
  FOREIGN KEY (tenant_id, number_issued_id) REFERENCES core.number_issued(tenant_id, id),
  FOREIGN KEY (tenant_id, company_id, sales_invoice_id) REFERENCES sales.invoice(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, commission_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, company_id, cancel_journal_id) REFERENCES ledger.journal(tenant_id, company_id, id),
  FOREIGN KEY (tenant_id, posted_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, cancelled_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES core.tenant_membership(tenant_id, user_id),
  CONSTRAINT creport_number CHECK ((status <> 'draft') = (number_issued_id IS NOT NULL AND doc_no IS NOT NULL AND posted_at IS NOT NULL
                                                          AND sales_invoice_id IS NOT NULL)),
  CONSTRAINT creport_cancel CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)
                                   AND (status <> 'cancelled' OR commission_journal_id IS NULL OR cancel_journal_id IS NOT NULL)),
  CONSTRAINT creport_period CHECK (period_to >= period_from AND period_to <= doc_date)
);
SELECT core.enable_tenant_rls('sales.consignee_report');

CREATE TABLE IF NOT EXISTS sales.consignee_report_line (
  tenant_id            uuid NOT NULL REFERENCES core.tenant(id),
  id                   uuid NOT NULL DEFAULT uuidv7(),
  report_id            uuid NOT NULL,
  line_no              integer NOT NULL CHECK (line_no BETWEEN 1 AND 100000),
  item_id              uuid NOT NULL,
  variant_id           uuid NOT NULL,
  qty_base             core.qty NOT NULL CHECK (qty_base > 0),
  reported_unit_price  core.rate NOT NULL CHECK (reported_unit_price >= 0),   -- قیمت فروش امانت‌گیر به مشتری نهایی (گزارش او)؛ کسری: قیمت فاکتور
  line_kind            text NOT NULL DEFAULT 'sale' CHECK (line_kind IN ('sale','shortage')),
  commission_amount    core.amount NOT NULL DEFAULT 0 CHECK (commission_amount >= 0),
  invoice_line_id      uuid,
  PRIMARY KEY (id),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, report_id, line_no),
  UNIQUE (tenant_id, invoice_line_id),
  FOREIGN KEY (tenant_id, report_id) REFERENCES sales.consignee_report(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, item_id, variant_id) REFERENCES catalog.item_variant(tenant_id, item_id, id),
  FOREIGN KEY (tenant_id, invoice_line_id) REFERENCES sales.invoice_line(tenant_id, id)
);
SELECT core.enable_tenant_rls('sales.consignee_report_line');
ALTER TABLE sales.consignee_report_line ADD COLUMN IF NOT EXISTS line_kind text NOT NULL DEFAULT 'sale';
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'sales.consignee_report_line'::regclass AND conname = 'consignee_report_line_line_kind_check') THEN
    ALTER TABLE sales.consignee_report_line ADD CONSTRAINT consignee_report_line_line_kind_check CHECK (line_kind IN ('sale','shortage'));
  END IF;
END $$;

DROP TRIGGER IF EXISTS trg_doc_guard ON sales.consignee_report;
CREATE TRIGGER trg_doc_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.consignee_report
  FOR EACH ROW EXECUTE FUNCTION inventory.posted_doc_guard('');
DROP TRIGGER IF EXISTS trg_line_guard ON sales.consignee_report_line;
CREATE TRIGGER trg_line_guard BEFORE INSERT OR UPDATE OR DELETE ON sales.consignee_report_line
  FOR EACH ROW EXECUTE FUNCTION inventory.child_of_draft_guard('sales.consignee_report', 'report_id');

-- راستی‌آزمایی گزارش امانت‌گیر (deferred؛ INV-CSG-15، INV-CSG-16)
CREATE OR REPLACE FUNCTION sales.consignee_report_verify() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a inventory.consignment_agreement; i sales.invoice; v_bad text; v_bm smallint := inventory.company_minor(NEW.company_id);
BEGIN
  IF NEW.status = 'cancelled' AND TG_OP = 'UPDATE' AND OLD.status = 'posted' THEN
    IF (SELECT x.status FROM sales.invoice x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.sales_invoice_id) <> 'cancelled' THEN
      PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_INVOICE', 'cancel the consignee''s sales invoice together with its report');
    END IF;
    PERFORM inventory.assert_gl_link(NEW.cancel_journal_id, 'sales', NEW.id);
    PERFORM inventory.assert_gl_link(NEW.commission_journal_id, 'sales', NEW.id, true);
    RETURN NULL;
  END IF;
  IF NEW.status <> 'posted' OR (TG_OP = 'UPDATE' AND OLD.status = 'posted') THEN RETURN NULL; END IF;
  SELECT * INTO a FROM inventory.consignment_agreement x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.agreement_id;
  IF a.direction <> 'out' OR inventory.canonical_party(a.tenant_id, a.party_id) <> inventory.canonical_party(NEW.tenant_id, NEW.party_id)
     OR a.status NOT IN ('active','suspended') THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_AGREEMENT', 'a consignee report belongs to a live outbound agreement of the same consignee');
  END IF;
  PERFORM inventory.assert_number_link(NEW.number_issued_id, 'sales.consignee_report', NEW.id);
  SELECT * INTO i FROM sales.invoice x WHERE x.tenant_id = NEW.tenant_id AND x.id = NEW.sales_invoice_id;
  IF i.status <> 'posted' OR i.doc_kind <> 'invoice' OR i.stock_mode <> 'immediate' OR i.currency <> a.currency OR i.doc_date <> NEW.doc_date
     OR inventory.canonical_party(i.tenant_id, i.customer_party_id) <> inventory.canonical_party(NEW.tenant_id, NEW.party_id)
     OR EXISTS (SELECT 1 FROM inventory.stock_move m WHERE m.tenant_id = i.tenant_id AND m.source_doc_id = i.id
                  AND m.warehouse_id IS DISTINCT FROM a.warehouse_id) THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_INVOICE',
      'the report bills the consignee with a posted invoice of the same date in the agreement currency issued from the agreement''s consignee warehouse');
  END IF;
  -- سطر گزارش ↔ سطر فاکتور: همان SKU و مقدار، بی تخفیف؛ قیمت فاکتور = خالص دریافتی ما (بهای توافقی، یا قیمت گزارش‌شده × (۱ − درصد)؛ کسری:
  -- بهای توافقی یا قیمت مرجع × (۱ − درصد)) گردشده به واحد خرد ارز فاکتور؛ حق‌العمل = مقدار × (قیمت گزارش‌شده − قیمت فاکتور) (فقط فروش
  -- کمیسیونی)؛ همهٔ سطرها گزارش شده‌اند
  SELECT string_agg(z, '; ') INTO v_bad FROM (
    SELECT format('report line %s', r.line_no) AS z
      FROM sales.consignee_report_line r
      LEFT JOIN sales.invoice_line il ON il.tenant_id = r.tenant_id AND il.id = r.invoice_line_id AND il.invoice_id = i.id
      LEFT JOIN LATERAL (SELECT (inventory.consignment_line_on(a.id, r.variant_id, NEW.doc_date)).*) al ON true
     WHERE r.tenant_id = NEW.tenant_id AND r.report_id = NEW.id
       AND (il.id IS NULL OR il.variant_id <> r.variant_id OR il.qty_base <> r.qty_base OR al.id IS NULL OR il.discount_amount <> 0
            OR il.unit_price <> round(CASE WHEN al.pricing_basis = 'agreed_cost' THEN al.agreed_unit_cost
                                           WHEN r.line_kind = 'shortage' THEN al.reference_price * (100 - al.commission_percent) / 100
                                           ELSE r.reported_unit_price * (100 - al.commission_percent) / 100 END, i.currency_minor)
            OR (r.line_kind = 'shortage' AND (a.shrinkage_bearer <> 'holder' OR r.reported_unit_price <> il.unit_price))
            OR r.commission_amount <> CASE WHEN al.pricing_basis = 'commission' AND r.line_kind = 'sale'
                                           THEN greatest(round(r.qty_base * (r.reported_unit_price - il.unit_price) * i.exchange_rate, v_bm), 0)
                                           ELSE 0 END)
    UNION ALL
    SELECT format('invoice line %s is not reported', il.line_no)
      FROM sales.invoice_line il
     WHERE il.tenant_id = NEW.tenant_id AND il.invoice_id = i.id
       AND NOT EXISTS (SELECT 1 FROM sales.consignee_report_line r WHERE r.tenant_id = il.tenant_id AND r.report_id = NEW.id
                         AND r.invoice_line_id = il.id)) x;
  IF v_bad IS NOT NULL THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_LINE', 'report lines and the consignee invoice lines differ: ' || v_bad);
  END IF;
  IF NEW.commission_total <> (SELECT coalesce(sum(r.commission_amount), 0) FROM sales.consignee_report_line r
                               WHERE r.tenant_id = NEW.tenant_id AND r.report_id = NEW.id) THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_COMMISSION', 'report commission must equal the sum of its lines');
  END IF;
  -- حق‌العمل امانت‌گیر در قیمت فاکتور است، نه سند هزینهٔ جدا (CSG-AT-12): commission_journal_id خالی می‌ماند
  IF NEW.commission_journal_id IS NOT NULL THEN
    PERFORM core.raise_hk('HK_SALES_CONSIGNEE_REPORT_COMMISSION',
      'the consignee''s commission is the price reduction on its invoice, not a separate expense journal');
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS trg_creport_verify ON sales.consignee_report;
CREATE CONSTRAINT TRIGGER trg_creport_verify AFTER INSERT OR UPDATE ON sales.consignee_report
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION sales.consignee_report_verify();

-- ---------- ویوهای منتشرشده (گزارش‌ها؛ فقط‌خواندنی؛ دستیار هم فقط همین‌ها را می‌خواند) ----------
-- موجودی امانی نزد ما: مقدار به تفکیک قرارداد/امانت‌گذار/انبار/SKU/بچ با شرایط سطر مؤثر امروز و ارزش انتظامی به سطر مرجع انتظامی
-- (همان ارزش ثابتی که سند انتظامی هر ورود و خروج دارد؛ پس Σ memo_value = ماندهٔ ۸۱۰۳ هر امانت‌گذار؛ CSG-AT-17) — هرگز در ترازنامه. سهم هر
-- انبار و بچ با گرد کردن تجمعی است تا جمع ردیف‌های یک قرارداد و variant = round(موجودی کل × ارزش واحد) بماند (RA-14)
CREATE OR REPLACE VIEW inventory.v_consigned_stock WITH (security_invoker = true) AS
SELECT b.tenant_id, b.company_id, b.warehouse_id, a.id AS agreement_id, a.code AS agreement_code, a.party_id AS consignor_party_id,
       a.tax_model, a.status AS agreement_status, b.item_id, b.variant_id, b.batch_id, b.qty,
       l.id AS agreement_line_id, l.pricing_basis, l.agreed_unit_cost, l.commission_percent, l.reference_price,
       round(sum(b.qty) OVER w * inventory.consignment_memo_unit(inventory.consignment_memo_line(a.id, b.variant_id)),
             inventory.company_minor(b.company_id))
         - round((sum(b.qty) OVER w - b.qty) * inventory.consignment_memo_unit(inventory.consignment_memo_line(a.id, b.variant_id)),
                 inventory.company_minor(b.company_id)) AS memo_value
  FROM inventory.stock_balance b
  JOIN inventory.consignment_agreement a ON a.tenant_id = b.tenant_id AND a.id = b.consignment_agreement_id
  LEFT JOIN LATERAL (SELECT x.id, x.pricing_basis, x.agreed_unit_cost, x.commission_percent, x.reference_price
                       FROM inventory.consignment_agreement_line x
                      WHERE x.tenant_id = b.tenant_id AND x.agreement_id = a.id AND x.variant_id = b.variant_id AND x.effective_from <= current_date
                      ORDER BY x.effective_from DESC LIMIT 1) l ON true
WINDOW w AS (PARTITION BY b.consignment_agreement_id, b.variant_id ORDER BY b.id);

-- صورت‌حساب امانت‌گذار: هر ردیف تعهد با مبلغ تسویه و تسویهٔ ثبت‌شده‌اش (اگر هست)
CREATE OR REPLACE VIEW purchase.v_consignment_statement WITH (security_invoker = true) AS
SELECT e.tenant_id, e.company_id, e.agreement_id, a.code AS agreement_code, a.tax_model, e.party_id AS consignor_party_id,
       e.id AS entry_id, e.entry_kind, e.entry_date, m.warehouse_id, m.item_id, m.variant_id, e.qty_base,
       e.sale_net_base, e.sale_tax_base, e.commission_base, e.liability_base,
       e.liability_base AS settle_amount,
       e.reversal_of_entry_id, e.source_doc_type, e.source_doc_id, e.source_line_id,
       s.id AS settlement_id, s.doc_no AS settlement_no, s.doc_date AS settlement_date
  FROM inventory.consignment_entry e
  JOIN inventory.consignment_agreement a ON a.tenant_id = e.tenant_id AND a.id = e.agreement_id
  JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
  LEFT JOIN LATERAL (SELECT x.id, x.doc_no, x.doc_date FROM purchase.consignment_settlement_line sl
                       JOIN purchase.consignment_settlement x ON x.tenant_id = sl.tenant_id AND x.id = sl.settlement_id AND x.status = 'posted'
                      WHERE sl.tenant_id = e.tenant_id AND sl.entry_id = e.id LIMIT 1) s ON true;

-- سنی بدهی تسویه‌نشده به امانت‌گذاران (از تاریخ فروش؛ پرداخت پس از تسویه سنی اقلام باز treasury است)
CREATE OR REPLACE VIEW purchase.v_consignment_aging WITH (security_invoker = true) AS
SELECT v.tenant_id, v.company_id, v.agreement_id, v.agreement_code, v.consignor_party_id,
       sum(v.settle_amount) AS unsettled_total,
       sum(v.settle_amount) FILTER (WHERE current_date - v.entry_date <= 30) AS age_0_30,
       sum(v.settle_amount) FILTER (WHERE current_date - v.entry_date BETWEEN 31 AND 60) AS age_31_60,
       sum(v.settle_amount) FILTER (WHERE current_date - v.entry_date BETWEEN 61 AND 90) AS age_61_90,
       sum(v.settle_amount) FILTER (WHERE current_date - v.entry_date > 90) AS age_over_90,
       min(v.entry_date) AS oldest_entry_date
  FROM purchase.v_consignment_statement v
 WHERE v.settlement_id IS NULL
 GROUP BY v.tenant_id, v.company_id, v.agreement_id, v.agreement_code, v.consignor_party_id;

-- حاشیهٔ سود سطر فاکتور (ارزش حرکت‌های انبار سطر، شامل اجزای کیت و مواد دستور پخت). امانی (D4-3؛ CSG-AT-09): بهای سهم امانی
-- مدل خرید-فروش = بدهی ردیف‌های تعهد همان سطر (بهای توافقی یا خالص − حق‌العمل)؛ سطر حق‌العملی درآمد فروشگاه = فقط حق‌العمل (پول
-- فروش مال امانت‌گذار است) و بهای صفر. net_amount = درآمد فروشگاه از سطر؛ ستون‌های تازه در انتها (ارتقای امن ویو).
CREATE OR REPLACE VIEW sales.v_invoice_line_margin WITH (security_invoker = true) AS
SELECT l.tenant_id, l.invoice_id, l.id AS line_id,
       (CASE WHEN x.agency THEN x.commission ELSE l.net_amount END)::core.amount AS net_amount,
       -coalesce(mv.v, 0) + coalesce(x.principal_liab, 0) AS cost_amount,
       (CASE WHEN x.agency THEN x.commission ELSE l.net_amount END) + coalesce(mv.v, 0) - coalesce(x.principal_liab, 0) AS margin_amount,
       coalesce(mv.st, 'known') AS cost_status,
       CASE WHEN x.agency THEN 'agency' WHEN coalesce(x.n, 0) = 0 THEN 'own' WHEN coalesce(mv.n_own, 0) = 0 THEN 'consigned' ELSE 'mixed' END
         AS ownership,
       l.net_amount AS line_net_amount,
       coalesce(x.principal_liab, 0) AS consigned_cost_amount
  FROM sales.invoice_line l
  JOIN sales.invoice i ON i.tenant_id = l.tenant_id AND i.id = l.invoice_id
  LEFT JOIN LATERAL (
    SELECT sum(v.total_value) AS v, count(*) FILTER (WHERE v.consignment_agreement_id IS NULL) AS n_own,
           CASE WHEN bool_or(v.cost_status = 'unknown') THEN 'unknown' WHEN bool_or(v.cost_status = 'estimated') THEN 'estimated'
                ELSE 'known' END AS st
      FROM inventory.v_move_value v WHERE v.tenant_id = l.tenant_id AND v.source_line_id = l.id) mv ON true
  LEFT JOIN LATERAL (
    SELECT count(*) AS n, coalesce(bool_or(a.tax_model = 'agency'), false) AS agency,
           sum(e.liability_base) FILTER (WHERE a.tax_model = 'principal') AS principal_liab,
           -- حق‌العمل ردیف برگشت منفی است؛ علامت هم‌سان net سطر برگشت (مثبت)
           (CASE WHEN i.doc_kind = 'return' THEN -1 ELSE 1 END) * coalesce(sum(e.commission_base) FILTER (WHERE a.tax_model = 'agency'), 0)
             AS commission
      FROM inventory.consignment_entry e
      JOIN inventory.consignment_agreement a ON a.tenant_id = e.tenant_id AND a.id = e.agreement_id
     WHERE e.tenant_id = l.tenant_id AND e.source_line_id = l.id) x ON true;

-- کالای ما نزد امانت‌گیران (consignment-out): مقدار و ارزش به بهای خودمان در انبار امانت‌گیر
CREATE OR REPLACE VIEW sales.v_consignee_stock WITH (security_invoker = true) AS
SELECT s.tenant_id, s.company_id, s.warehouse_id, w.consignee_party_id, s.item_id, s.variant_id, s.batch_id, s.qty, s.unit_cost, s.value
  FROM inventory.v_stock_on_hand s
  JOIN inventory.warehouse w ON w.tenant_id = s.tenant_id AND w.id = s.warehouse_id AND w.kind = 'consignee';

-- حق‌العمل‌های مطالبه‌نشده و مطالبه‌شدهٔ قراردادهای حق‌العملی (ردیف فروش/برگشت با نسخهٔ جاری فاکتور حق‌العملش، اگر هست)
CREATE OR REPLACE VIEW sales.v_consignment_fee_status WITH (security_invoker = true) AS
SELECT e.tenant_id, e.company_id, e.agreement_id, a.code AS agreement_code, e.party_id AS consignor_party_id, e.id AS entry_id,
       e.entry_kind, e.entry_date, e.qty_base, e.sale_net_base, e.commission_base, e.source_doc_id,
       f.invoice_id AS fee_invoice_id, f.doc_no AS fee_invoice_no, f.doc_date AS fee_invoice_date
  FROM inventory.consignment_entry e
  JOIN inventory.consignment_agreement a ON a.tenant_id = e.tenant_id AND a.id = e.agreement_id AND a.tax_model = 'agency'
  LEFT JOIN LATERAL (SELECT x.invoice_id, i.doc_no, i.doc_date FROM sales.consignment_fee_entry x
                       JOIN sales.invoice i ON i.tenant_id = x.tenant_id AND i.id = x.invoice_id AND i.status = 'posted'
                      WHERE x.tenant_id = e.tenant_id AND x.entry_id = e.id AND sales.is_current_version(i.id) LIMIT 1) f ON true
 WHERE e.entry_kind <> 'shrinkage';

-- ---------- دفاع لایهٔ دوم دستیار (C-AS-02): ثبت قطعی امانی در تراکنش دستیار رد می‌شود ----------
DO $$
DECLARE r record;
BEGIN
  PERFORM core.attach_actor_via_guard('inventory.consignment_entry'::regclass);
  FOR r IN SELECT * FROM (VALUES ('inventory.consignment_doc'), ('purchase.consignment_settlement'), ('sales.consignee_report')) v(tbl) LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS "0_actor_via_guard" ON %s', r.tbl);
    EXECUTE format('CREATE TRIGGER "0_actor_via_guard" BEFORE INSERT OR UPDATE ON %s FOR EACH ROW WHEN (NEW.status NOT IN (''draft'',''open'')) '
                   'EXECUTE FUNCTION core.forbid_actor_via()', r.tbl);
  END LOOP;
  -- فعال‌سازی قرارداد هم تصمیم مالی است (فقط کاربر)
  DROP TRIGGER IF EXISTS "0_actor_via_guard" ON inventory.consignment_agreement;
  CREATE TRIGGER "0_actor_via_guard" BEFORE INSERT OR UPDATE ON inventory.consignment_agreement FOR EACH ROW WHEN (NEW.status <> 'draft')
    EXECUTE FUNCTION core.forbid_actor_via();
  -- سطر قرارداد شرایط قیمت است (بهای توافقی، درصد، قیمت مرجع): درج، غیرفعال‌سازی و حذف فقط با کاربر (D4R-DB-09؛ INV-CSG-18)
  DROP TRIGGER IF EXISTS "0_actor_via_guard" ON inventory.consignment_agreement_line;
  CREATE TRIGGER "0_actor_via_guard" BEFORE INSERT OR UPDATE OR DELETE ON inventory.consignment_agreement_line FOR EACH ROW
    EXECUTE FUNCTION core.forbid_actor_via();
END $$;

-- ---------- شخص ادغام‌شده در امانی (RA-04، RB-02؛ همان قاعدهٔ §۲۱ «شخص ادغام‌شده» برای سندهای دیگر) ----------
-- قرارداد، تسویه و گزارش تازه یا پیش‌نویس و انبار امانت‌گیر تازه به شخص بازنده اشاره نمی‌کند (HK_PARTY_MERGED). قرارداد ثبت‌شده به بازنده اشاره
-- می‌ماند و همهٔ مقایسه‌ها با inventory.canonical_party است: حرکت، فاکتور حق‌العمل، تسویه و گزارش بعدی با جانشین او ثبت می‌شود و تعلیق و
-- بستن قرارداد آزاد است. پیش‌نویس قرارداد طرف ادغام‌شده یا طرفش عوض می‌شود یا بسته می‌شود.
DROP TRIGGER IF EXISTS trg_party_guard_party_id ON inventory.consignment_agreement;
CREATE TRIGGER trg_party_guard_party_id BEFORE INSERT ON inventory.consignment_agreement
  FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_upd_party_id ON inventory.consignment_agreement;
CREATE TRIGGER trg_party_guard_upd_party_id BEFORE UPDATE ON inventory.consignment_agreement
  FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status <> 'closed') EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_party_id ON purchase.consignment_settlement;
CREATE TRIGGER trg_party_guard_party_id BEFORE INSERT ON purchase.consignment_settlement
  FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_upd_party_id ON purchase.consignment_settlement;
CREATE TRIGGER trg_party_guard_upd_party_id BEFORE UPDATE ON purchase.consignment_settlement
  FOR EACH ROW WHEN (OLD.status = 'draft') EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_party_id ON sales.consignee_report;
CREATE TRIGGER trg_party_guard_party_id BEFORE INSERT ON sales.consignee_report
  FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_upd_party_id ON sales.consignee_report;
CREATE TRIGGER trg_party_guard_upd_party_id BEFORE UPDATE ON sales.consignee_report
  FOR EACH ROW WHEN (OLD.status = 'draft') EXECUTE FUNCTION parties.child_party_guard('party_id');
DROP TRIGGER IF EXISTS trg_party_guard_consignee ON inventory.warehouse;
CREATE TRIGGER trg_party_guard_consignee BEFORE INSERT ON inventory.warehouse
  FOR EACH ROW EXECUTE FUNCTION parties.child_party_guard('consignee_party_id');
DROP TRIGGER IF EXISTS trg_party_guard_upd_consignee ON inventory.warehouse;
CREATE TRIGGER trg_party_guard_upd_consignee BEFORE UPDATE ON inventory.warehouse
  FOR EACH ROW WHEN (NEW.consignee_party_id IS DISTINCT FROM OLD.consignee_party_id) EXECUTE FUNCTION parties.child_party_guard('consignee_party_id');

-- ---------- راستی‌آزمایی کامل امانی پس از درون‌ریزی .hkx (D4R-DB-13؛ ۰۲ §درون‌ریزی: تریگرها و RI خاموش‌اند) ----------
-- قلاب درون‌ریزی inventory پس از rebuild_derived و پیش از core.import_verify این تابع را می‌خواند و هر ردیف خروجی درون‌ریزی را رد می‌کند:
-- ردیف تعهد ↔ حرکت (قرارداد، امانت‌گذار، تاریخ، مقدار، نوع، قرینهٔ ابطال)، هر ردیف در حداکثر یک تسویهٔ ثبت‌شده و یک فاکتور حق‌العمل
-- جاری، ماندهٔ امانی منفی فقط با استثنای آفلاین، variant «فقط امانی» حق‌العملی مال یک قرارداد زنده، و حرکت امانی هرگز با ارزش.
-- از سوی حرکت هم می‌سنجد (RA-10، RB-07؛ INV-CSG-22..24): هر حرکت امانی سند و سطر خودش را دارد؛ هر فروش، برگشت، کسری به عهدهٔ نگه‌دارنده و
-- خروج reclass ردیف تعهد خودش را دارد و مبلغش همان قاعده است؛ کسری باز = جمع ردیف‌ها؛ و ماندهٔ دفتر کل با کلید ثبت برای هر امانت‌گذار:
-- ۳۱۰۵ = بدهی تسویه‌نشدهٔ خرید-فروش و کسری؛ ۳۱۰۶ = بدهی تسویه‌نشدهٔ حق‌العملی منهای حق‌العمل مطالبه‌نشده؛ ۸۱۰۳ = ارزش انتظامی موجودی.
-- سهم فاکتوری که دستهٔ GL آن هنوز ثبت نشده از این سه مانده کنار گذاشته می‌شود.
CREATE OR REPLACE FUNCTION inventory.consignment_verify_all(p_company_id uuid)
RETURNS TABLE (problem text, object_id uuid, detail text)
LANGUAGE sql STABLE AS $$
  SELECT 'entry_move_mismatch', e.id, format('move %s', e.move_id)
    FROM inventory.consignment_entry e LEFT JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
    LEFT JOIN inventory.consignment_agreement a ON a.tenant_id = e.tenant_id AND a.id = e.agreement_id
   WHERE e.company_id = p_company_id
     AND (m.id IS NULL OR m.consignment_agreement_id IS DISTINCT FROM e.agreement_id OR a.party_id IS DISTINCT FROM e.party_id
          OR e.entry_date <> m.move_date OR e.qty_base <> -m.qty_base OR (m.reversal_of_move_id IS NULL) <> (e.reversal_of_entry_id IS NULL)
          OR e.entry_kind <> CASE m.move_kind WHEN 'sale_issue' THEN 'sale' WHEN 'sale_return' THEN 'sale_return' ELSE e.entry_kind END)
  UNION ALL
  SELECT 'reversal_not_mirrored', e.id, format('of %s', e.reversal_of_entry_id)
    FROM inventory.consignment_entry e JOIN inventory.consignment_entry o ON o.tenant_id = e.tenant_id AND o.id = e.reversal_of_entry_id
   WHERE e.company_id = p_company_id
     AND (e.liability_base <> -o.liability_base OR e.sale_net_base <> -o.sale_net_base OR e.sale_tax_base <> -o.sale_tax_base
          OR e.commission_base <> -o.commission_base OR e.entry_kind <> o.entry_kind)
  UNION ALL
  SELECT 'entry_settled_twice', sl.entry_id, string_agg(s.id::text, ',')
    FROM purchase.consignment_settlement_line sl JOIN purchase.consignment_settlement s ON s.tenant_id = sl.tenant_id AND s.id = sl.settlement_id
   WHERE s.company_id = p_company_id AND s.status = 'posted'
   GROUP BY sl.entry_id HAVING count(*) > 1
  UNION ALL
  SELECT 'commission_billed_twice', f.entry_id, string_agg(i.id::text, ',')
    FROM sales.consignment_fee_entry f JOIN sales.invoice i ON i.tenant_id = f.tenant_id AND i.id = f.invoice_id
   WHERE i.company_id = p_company_id AND sales.is_current_version(i.id)
   GROUP BY f.entry_id HAVING count(*) > 1
  UNION ALL
  SELECT 'consigned_balance_negative', b.consignment_agreement_id, format('warehouse %s variant %s qty %s', b.warehouse_id, b.variant_id, b.qty)
    FROM inventory.stock_balance b
   WHERE b.company_id = p_company_id AND b.consignment_agreement_id IS NOT NULL AND b.qty < 0
     AND NOT EXISTS (SELECT 1 FROM inventory.stock_exception x JOIN inventory.stock_move m ON m.tenant_id = x.tenant_id AND m.id = x.move_id
                      WHERE x.tenant_id = b.tenant_id AND x.kind = 'negative_stock' AND x.warehouse_id = b.warehouse_id
                        AND x.variant_id = b.variant_id AND m.consignment_agreement_id = b.consignment_agreement_id AND m.origin = 'offline_device')
  UNION ALL
  SELECT 'consigned_move_valued', m.id, m.move_kind
    FROM inventory.stock_move m
   WHERE m.company_id = p_company_id AND m.consignment_agreement_id IS NOT NULL
     AND (m.pool_id IS NOT NULL OR m.asset_account_id IS NOT NULL
          OR EXISTS (SELECT 1 FROM inventory.valuation_layer l WHERE l.tenant_id = m.tenant_id AND l.move_id = m.id))
  UNION ALL
  SELECT 'agency_variant_shared', l.variant_id, string_agg(a.code, ',')
    FROM inventory.consignment_agreement_line l JOIN inventory.consignment_agreement a ON a.tenant_id = l.tenant_id AND a.id = l.agreement_id
   WHERE a.company_id = p_company_id AND a.direction = 'in' AND a.status <> 'closed' AND l.is_active
     AND EXISTS (SELECT 1 FROM catalog.item_variant v WHERE v.tenant_id = l.tenant_id AND v.id = l.variant_id AND v.consignment_policy = 'consigned_only')
   GROUP BY l.variant_id HAVING count(DISTINCT a.id) > 1 AND bool_or(a.tax_model = 'agency')
  UNION ALL
  SELECT 'consigned_move_undocumented', m.id, string_agg(p.detail, '; ')
    FROM inventory.stock_move m CROSS JOIN LATERAL inventory.consigned_move_problem(m.id) p
   WHERE m.company_id = p_company_id AND m.consignment_agreement_id IS NOT NULL
   GROUP BY m.id
  UNION ALL
  -- حرکت بی ردیف تعهد (ردیف گم‌شده بدهی به امانت‌گذار را پاک می‌کند)
  SELECT 'consigned_move_without_entry', m.id, m.move_kind
    FROM inventory.stock_move m
    JOIN inventory.consignment_agreement a ON a.tenant_id = m.tenant_id AND a.id = m.consignment_agreement_id
    LEFT JOIN inventory.consignment_doc d ON d.tenant_id = m.tenant_id AND d.id = m.source_doc_id AND m.source_doc_type = 'inventory.consignment_doc'
   WHERE m.company_id = p_company_id
     AND (m.move_kind IN ('sale_issue','sale_return')
          OR (m.move_kind = 'adjust_out' AND (d.doc_type = 'reclass' OR (d.doc_type = 'adjustment' AND a.shrinkage_bearer = 'holder'))))
     AND NOT EXISTS (SELECT 1 FROM inventory.consignment_entry e WHERE e.tenant_id = m.tenant_id AND e.move_id = m.id)
  UNION ALL
  -- مبلغ ردیف ≠ قاعده: فروش و برگشت (sales.consignment_entry_rule)، کسری و reclass (ارزش تسویهٔ سطر مؤثر)
  SELECT 'entry_amount_mismatch', e.id, format('move %s: liability %s', e.move_id, e.liability_base)
    FROM (SELECT DISTINCT x.source_doc_id FROM inventory.consignment_entry x WHERE x.company_id = p_company_id AND x.entry_kind IN ('sale','sale_return')) s
    CROSS JOIN LATERAL sales.consignment_entry_rule(s.source_doc_id) r
    JOIN inventory.consignment_entry e ON e.move_id = r.move_id
   WHERE (e.agreement_line_id, e.sale_net_base, e.sale_tax_base, e.commission_base, e.liability_base)
         IS DISTINCT FROM (r.agreement_line_id, r.sale_net_base, r.sale_tax_base, r.commission_base, r.liability_base)
  UNION ALL
  SELECT 'entry_amount_mismatch', e.id, format('move %s: liability %s', e.move_id, e.liability_base)
    FROM inventory.consignment_entry e JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
   WHERE e.company_id = p_company_id AND e.reversal_of_entry_id IS NULL AND m.move_kind = 'adjust_out'
     AND (e.agreement_line_id IS DISTINCT FROM (inventory.consignment_line_on(e.agreement_id, m.variant_id, m.move_date)).id
          OR e.liability_base <> round(e.qty_base * inventory.consignment_settle_unit(
                                   inventory.consignment_line_on(e.agreement_id, m.variant_id, m.move_date)), inventory.company_minor(e.company_id)))
  UNION ALL
  SELECT 'shrinkage_unbalanced', s.agreement_id, format('variant %s: %s', s.variant_id, s.problem)
    FROM (SELECT x.agreement_id, x.variant_id, inventory.consignment_shrinkage_problem(x.agreement_id, x.variant_id) AS problem
            FROM (SELECT DISTINCT e.agreement_id, m.variant_id FROM inventory.consignment_entry e
                    JOIN inventory.stock_move m ON m.tenant_id = e.tenant_id AND m.id = e.move_id
                   WHERE e.company_id = p_company_id AND e.entry_kind = 'shrinkage') x) s
   WHERE s.problem IS NOT NULL
  UNION ALL
  -- تطبیق با دفتر کل برای هر امانت‌گذار (شخص نهایی)
  SELECT z.problem, z.party_id, format('ledger %s, entries %s', z.gl, z.exp)
    FROM (SELECT t.problem, t.party_id, sum(t.gl) AS gl, sum(t.exp) AS exp
            FROM (SELECT CASE jl.posting_key WHEN 'inventory.consignment_accrued' THEN 'accrued_unreconciled'
                              WHEN 'sales.consignment_agency_clearing' THEN 'agency_clearing_unreconciled' ELSE 'memo_unreconciled' END AS problem,
                         inventory.canonical_party(jl.tenant_id, dv.party_id) AS party_id,
                         CASE WHEN jl.posting_key = 'inventory.consigned_in_memo' THEN 1 ELSE -1 END * (jl.debit_base - jl.credit_base) AS gl, 0::numeric AS exp
                    FROM ledger.v_journal_line jl
                    LEFT JOIN LATERAL (SELECT v.party_id FROM ledger.dimension_value v
                                        WHERE v.tenant_id = jl.tenant_id AND v.party_id IS NOT NULL
                                          AND v.id IN (jl.dim1_id, jl.dim2_id, jl.dim3_id, jl.dim4_id, jl.dim5_id, jl.dim6_id) LIMIT 1) dv ON true
                   WHERE jl.company_id = p_company_id AND jl.status <> 'voided'
                     AND jl.posting_key IN ('inventory.consignment_accrued','sales.consignment_agency_clearing','inventory.consigned_in_memo')
                  UNION ALL
                  SELECT CASE WHEN a.tax_model = 'agency' AND e.entry_kind <> 'shrinkage' THEN 'agency_clearing_unreconciled' ELSE 'accrued_unreconciled' END,
                         inventory.canonical_party(e.tenant_id, e.party_id), 0,
                         CASE WHEN v.settlement_id IS NULL THEN e.liability_base ELSE 0 END
                           - CASE WHEN fs.entry_id IS NOT NULL AND fs.fee_invoice_id IS NULL THEN e.commission_base ELSE 0 END
                           - CASE WHEN sales.awaits_gl_batch(e.source_doc_id)
                                  THEN e.liability_base - CASE WHEN fs.entry_id IS NOT NULL THEN e.commission_base ELSE 0 END ELSE 0 END
                    FROM inventory.consignment_entry e
                    JOIN inventory.consignment_agreement a ON a.tenant_id = e.tenant_id AND a.id = e.agreement_id
                    JOIN purchase.v_consignment_statement v ON v.tenant_id = e.tenant_id AND v.entry_id = e.id
                    LEFT JOIN sales.v_consignment_fee_status fs ON fs.tenant_id = e.tenant_id AND fs.entry_id = e.id
                   WHERE e.company_id = p_company_id
                  UNION ALL
                  SELECT 'memo_unreconciled', inventory.canonical_party(a.tenant_id, a.party_id), 0, m.memo_value
                    FROM inventory.stock_move m JOIN inventory.consignment_agreement a ON a.tenant_id = m.tenant_id AND a.id = m.consignment_agreement_id
                   WHERE m.company_id = p_company_id AND m.memo_value IS NOT NULL AND NOT sales.awaits_gl_batch(m.source_doc_id)) t
           GROUP BY t.problem, t.party_id) z
   WHERE z.gl <> z.exp
  UNION ALL
  -- ارزش انتظامی هر حرکت = تغییر round(موجودی × ارزش واحد)؛ برگشت = قرینهٔ حرکت اصلی (RA-14؛ INV-CSG-21)
  SELECT 'memo_value_mismatch', w.id, format('memo %s, rule %s', w.memo_value, w.exp)
    FROM (SELECT m.id, m.memo_value,
                 CASE WHEN o.id IS NOT NULL THEN -o.memo_value
                      ELSE round(sum(m.qty_base) OVER p * inventory.consignment_memo_unit(inventory.consignment_memo_line(m.consignment_agreement_id, m.variant_id)),
                                 inventory.company_minor(m.company_id)) - (sum(m.memo_value) OVER p - m.memo_value) END AS exp
            FROM inventory.stock_move m
            JOIN inventory.consignment_agreement a ON a.tenant_id = m.tenant_id AND a.id = m.consignment_agreement_id AND a.memo_tracking
            LEFT JOIN inventory.stock_move o ON o.tenant_id = m.tenant_id AND o.id = m.reversal_of_move_id
           WHERE m.company_id = p_company_id AND m.move_kind NOT IN ('transfer_out','transfer_in')
          WINDOW p AS (PARTITION BY m.consignment_agreement_id, m.variant_id ORDER BY m.posting_seq)) w
   WHERE w.memo_value IS DISTINCT FROM w.exp
$$;

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['inventory.consignment_agreement','inventory.consignment_doc','purchase.consignment_settlement',
                           'sales.consignee_report'] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_touch ON %s', t);
    EXECUTE format('CREATE TRIGGER trg_touch BEFORE UPDATE ON %s FOR EACH ROW EXECUTE FUNCTION core.touch_row()', t);
  END LOOP;
END $$;

-- ---------- دسترسی‌ها و کاتالوگ‌های امانی ----------
GRANT SELECT, INSERT, UPDATE, DELETE ON inventory.consignment_agreement, inventory.consignment_agreement_line, inventory.consignment_doc,
  inventory.consignment_doc_line, purchase.consignment_settlement, purchase.consignment_settlement_line, sales.consignee_report,
  sales.consignee_report_line, sales.consignment_fee_entry TO hk_app;
GRANT SELECT, INSERT ON inventory.consignment_entry TO hk_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON inventory.count_line_owner TO hk_app;
GRANT SELECT ON inventory.v_consigned_stock, purchase.v_consignment_statement, purchase.v_consignment_aging, sales.v_consignee_stock,
  sales.v_consignment_fee_status, inventory.v_count_ownership TO hk_app;

-- کلیدهای ثبت (تعریف هم‌سان با 20_ledger که نگاشت ir.general و افزونهٔ پوشاک را دارد؛ D3-7)
INSERT INTO ledger.posting_key (key, owner_module, expected_account_types, is_required, name_fa, introduced_in) VALUES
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

INSERT INTO core.permission (code, module, scope_dimensions, risk, allow_service_account, allow_impersonation_write, description_key, introduced_in) VALUES
  ('inventory.consignment.read',    'inventory', '{company,branch,warehouse}', 'normal',    true,  false, 'perm.inventory.consignment.read', '1.0'),
  ('inventory.consignment.manage',  'inventory', '{company}',                  'sensitive', false, false, 'perm.inventory.consignment.manage', '1.0'),
  ('inventory.consignment.post',    'inventory', '{company,branch,warehouse}', 'sensitive', true,  false, 'perm.inventory.consignment.post', '1.0'),
  ('inventory.consignment.cancel',  'inventory', '{company,branch,warehouse}', 'sensitive', false, false, 'perm.inventory.consignment.cancel', '1.0'),
  ('purchase.consignment.settle',   'purchase',  '{company}',                  'sensitive', true,  false, 'perm.purchase.consignment.settle', '1.0'),
  ('purchase.consignment.cancel',   'purchase',  '{company}',                  'critical',  false, false, 'perm.purchase.consignment.cancel', '1.0'),
  ('sales.consignee_report.post',   'sales',     '{company,branch}',           'sensitive', true,  false, 'perm.sales.consignee_report.post', '1.0')
ON CONFLICT (code) DO NOTHING;
INSERT INTO core.role_template_permission (template_code, permission_code)
SELECT 'warehouse_keeper', code FROM core.permission WHERE code IN ('inventory.consignment.read','inventory.consignment.post')
UNION ALL SELECT 'purchaser', code FROM core.permission WHERE code IN
  ('inventory.consignment.read','inventory.consignment.manage','inventory.consignment.post','purchase.consignment.settle')
UNION ALL SELECT 'sales_clerk', code FROM core.permission WHERE code IN ('inventory.consignment.read','sales.consignee_report.post')
UNION ALL SELECT 'cashier', code FROM core.permission WHERE code IN ('inventory.consignment.read')
UNION ALL SELECT 'auditor', code FROM core.permission WHERE code IN ('inventory.consignment.read')
ON CONFLICT DO NOTHING;

-- ترتیب مصرف وقتی variant هم موجودی خود فروشگاه و هم موجودی امانی دارد (تخصیص در سرور؛ قطعی): پیش‌فرض اول کالای خود فروشگاه،
-- سپس امانی به ترتیب قدیمی‌ترین قرارداد فعال (FIFO قرارداد)؛ variant «فقط امانی» همیشه از قرارداد خودش (§۵-۱۸)
INSERT INTO core.setting_def (key, module, value_type, enum_values, min_value, max_value, allowed_levels, default_value,
                              read_permission, write_permission, description_key, introduced_in) VALUES
  ('inventory.consignment.consume_order', 'inventory', 'enum', '{owned_first,consigned_first}', NULL, NULL, '{tenant,company,branch}',
   '"owned_first"', NULL, 'inventory.consignment.manage', 'setting.inventory.consignment.consume_order', '1.0')
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.export_table_registry (schema_name, table_name, module, mode, export_order, pii_columns, secret_columns, note) VALUES
  ('inventory','consignment_agreement',      'inventory', 'rows', 517, '{}', '{}', NULL),
  ('inventory','consignment_agreement_line', 'inventory', 'rows', 519, '{}', '{}', NULL),
  ('inventory','consignment_doc',            'inventory', 'rows', 521, '{}', '{}', NULL),
  ('inventory','consignment_doc_line',       'inventory', 'rows', 523, '{}', '{}', NULL),
  ('inventory','consignment_entry',          'inventory', 'rows', 529, '{}', '{}', 'verbatim after stock_move; liability ledger of consigned sales'),
  ('sales','consignee_report',               'sales',     'rows', 634, '{}', '{}', NULL),
  ('sales','consignee_report_line',          'sales',     'rows', 636, '{}', '{}', NULL),
  ('sales','consignment_fee_entry',          'sales',     'rows', 637, '{}', '{}', 'fee invoice lines ↔ agency commission entries'),
  ('purchase','consignment_settlement',      'purchase',  'rows', 726, '{}', '{}', NULL),
  ('purchase','consignment_settlement_line', 'purchase',  'rows', 728, '{}', '{}', NULL),
  ('inventory','count_line_owner',           'inventory', 'rows', 537, '{}', '{}', 'ownership split of a count line (after count_line)')
ON CONFLICT DO NOTHING;


-- =====================================================================
-- ۲۳. دسترسی‌ها (grant)
-- =====================================================================
-- hk_app: پیکربندی و اسناد کامل؛ دفتر موجودی فقط‌افزودنی؛ مشتق‌ها فقط خواندنی
GRANT SELECT, INSERT, UPDATE, DELETE ON inventory.company_policy, inventory.warehouse, inventory.location, inventory.branch_default,
  inventory.reorder_rule, inventory.batch, inventory.tracking_bundle, inventory.tracking_bundle_entry, inventory.stock_doc,
  inventory.stock_doc_line, inventory.count_session, inventory.count_line, inventory.periodic_close, inventory.periodic_close_line TO hk_app;
GRANT SELECT, INSERT ON inventory.stock_move, inventory.serial_move, inventory.count_entry, inventory.serial TO hk_app;
-- فعال‌سازی گارانتی (CR-C08) و بازگشت تاریخچهٔ مهاجرت (CR-MG26) فقط زیر نگهبان serial_guard
GRANT UPDATE (notes, warranty_provider_party_id, warranty_start, warranty_end) ON inventory.serial TO hk_app;
GRANT DELETE ON inventory.serial TO hk_app;
GRANT SELECT, INSERT, UPDATE ON inventory.repost_run TO hk_app;
GRANT SELECT ON inventory.valuation_layer, inventory.cost_pool, inventory.fifo_layer, inventory.pool_checkpoint,
  inventory.stock_balance, inventory.stock_exception, inventory.move_cost_state TO hk_app;
GRANT UPDATE (status, resolved_by, resolved_at, resolution_note) ON inventory.stock_exception TO hk_app;
GRANT USAGE ON SEQUENCE inventory.posting_seq TO hk_app;

-- hk_inventory_definer: کمینهٔ لازم برای موتور
GRANT SELECT ON ALL TABLES IN SCHEMA inventory TO hk_inventory_definer;
GRANT INSERT, UPDATE, DELETE ON inventory.cost_pool, inventory.fifo_layer, inventory.pool_checkpoint, inventory.stock_balance,
  inventory.move_cost_state TO hk_inventory_definer;
GRANT INSERT ON inventory.valuation_layer, inventory.stock_exception TO hk_inventory_definer;
GRANT INSERT, UPDATE ON inventory.repost_run TO hk_inventory_definer;
GRANT UPDATE ON inventory.serial TO hk_inventory_definer;
GRANT SELECT ON core.company, ref.currency, catalog.item, catalog.item_variant, catalog.item_category, catalog.v_sku TO hk_inventory_definer;

GRANT SELECT, INSERT, UPDATE, DELETE ON sales.pricing_rule, sales.pricing_rule_tier, sales."order", sales.order_line, sales.delivery,
  sales.delivery_line, sales.gl_batch, sales.invoice, sales.invoice_line, sales.invoice_line_discount, sales.invoice_salesperson,
  sales.commission_plan, sales.commission_rule, sales.commission_assignment, sales.invoice_installment TO hk_app;
GRANT SELECT, INSERT ON sales.credit_check, sales.commission_entry TO hk_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON purchase."order", purchase.order_line, purchase.receipt, purchase.receipt_line, purchase.invoice,
  purchase.invoice_line, purchase.invoice_charge, purchase.landed_cost_voucher, purchase.landed_cost_line, purchase.cost_allocation,
  purchase.moadian_inbox_batch, purchase.moadian_inbox_invoice TO hk_app;

GRANT SELECT ON inventory.v_move_value, inventory.v_kardex, inventory.v_stock_on_hand, inventory.v_batch_availability,
  sales.v_invoice_current, sales.v_line_returnable, sales.v_order_line_progress, sales.v_invoice_line_margin,
  purchase.v_receipt_line_unbilled TO hk_app;
GRANT SELECT ON ALL TABLES IN SCHEMA inventory, sales, purchase TO hk_readonly;

-- =====================================================================
-- ۲۴. ثبت در کاتالوگ‌های ماژول‌های پایه (کلید نگاشت، زیردفتر، مجوز، تنظیم، رویداد، صدور، فیلد سفارشی)
-- =====================================================================
INSERT INTO ledger.posting_key (key, owner_module, expected_account_types, is_required, name_fa, introduced_in) VALUES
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
  ('sales.service_charge',           'sales',     '{income}',           false, 'حق سرویس (رستوران)', '1.0'),   -- CR-T07
  ('sales.installment_unearned',     'sales',     '{liability}',        false, 'درآمد اقساطی تحقق‌نیافته', '1.0'),   -- RV-X3-04
  ('sales.installment_income',       'sales',     '{income}',           false, 'درآمد فروش اقساطی', '1.0')
ON CONFLICT (key) DO NOTHING;

-- نگاشت ir.general کلیدهای فروش اقساطی را ledger مالک است (3302/6106؛ 05:CR-C17(1) انجام‌شده در 20_ledger). نگاشت موقت 3301/6101
-- این فایل حذف شد؛ چون 20 همیشه پیش از 30 اعمال می‌شود، کلیدهای این بخش بی‌تنظیم ثبت می‌شوند (D3-7).

INSERT INTO ledger.subledger_source (subledger_kind, owner_module, balance_function, dim_slot, compare_txn, introduced_in)
VALUES ('inventory', 'inventory', 'inventory.ledger_subledger_stock', NULL, false, '1.0')
ON CONFLICT (subledger_kind) DO NOTHING;

INSERT INTO core.permission (code, module, scope_dimensions, risk, allow_service_account, allow_impersonation_write, description_key, introduced_in) VALUES
  ('inventory.warehouse.read',     'inventory', '{company,warehouse}',         'normal',    true,  false, 'perm.inventory.warehouse.read', '1.0'),
  ('inventory.warehouse.manage',   'inventory', '{company}',                   'sensitive', false, false, 'perm.inventory.warehouse.manage', '1.0'),
  ('inventory.policy.manage',      'inventory', '{company}',                   'critical',  false, false, 'perm.inventory.policy.manage', '1.0'),
  ('inventory.stock.read',         'inventory', '{company,branch,warehouse}',  'normal',    true,  false, 'perm.inventory.stock.read', '1.0'),
  ('inventory.cost.read',          'inventory', '{company,warehouse}',         'sensitive', true,  false, 'perm.inventory.cost.read', '1.0'),
  ('inventory.doc.create',         'inventory', '{company,branch,warehouse}',  'normal',    true,  false, 'perm.inventory.doc.create', '1.0'),
  ('inventory.doc.post',           'inventory', '{company,branch,warehouse}',  'sensitive', true,  false, 'perm.inventory.doc.post', '1.0'),
  ('inventory.doc.cancel',         'inventory', '{company,branch,warehouse}',  'sensitive', false, false, 'perm.inventory.doc.cancel', '1.0'),
  ('inventory.count.manage',       'inventory', '{company,warehouse}',         'normal',    true,  false, 'perm.inventory.count.manage', '1.0'),
  ('inventory.count.post',         'inventory', '{company,warehouse}',         'sensitive', false, false, 'perm.inventory.count.post', '1.0'),
  ('inventory.cost.adjust',        'inventory', '{company}',                   'critical',  false, false, 'perm.inventory.cost.adjust', '1.0'),
  ('inventory.valuation.repost',   'inventory', '{company}',                   'sensitive', true,  false, 'perm.inventory.valuation.repost', '1.0'),
  ('inventory.serial.manage',      'inventory', '{company,warehouse}',         'normal',    true,  false, 'perm.inventory.serial.manage', '1.0'),
  ('inventory.exception.resolve',  'inventory', '{company,warehouse}',         'sensitive', false, false, 'perm.inventory.exception.resolve', '1.0'),
  ('inventory.periodic.close',     'inventory', '{company}',                   'critical',  false, false, 'perm.inventory.periodic.close', '1.0'),
  ('inventory.opening.import',     'inventory', '{company}',                   'critical',  true,  false, 'perm.inventory.opening.import', '1.0'),
  ('sales.pricing.read',           'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.pricing.read', '1.0'),
  ('sales.pricing.manage',         'sales',     '{company}',                   'sensitive', false, false, 'perm.sales.pricing.manage', '1.0'),
  ('sales.order.create',           'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.order.create', '1.0'),
  ('sales.order.confirm',          'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.order.confirm', '1.0'),
  ('sales.order.cancel',           'sales',     '{company,branch}',            'sensitive', false, false, 'perm.sales.order.cancel', '1.0'),
  ('sales.delivery.post',          'sales',     '{company,branch,warehouse}',  'normal',    true,  false, 'perm.sales.delivery.post', '1.0'),
  ('sales.delivery.cancel',        'sales',     '{company,branch,warehouse}',  'sensitive', false, false, 'perm.sales.delivery.cancel', '1.0'),
  ('sales.invoice.read',           'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.invoice.read', '1.0'),
  ('sales.invoice.create',         'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.invoice.create', '1.0'),
  ('sales.invoice.post',           'sales',     '{company,branch}',            'sensitive', true,  false, 'perm.sales.invoice.post', '1.0'),
  ('sales.invoice.cancel',         'sales',     '{company,branch}',            'critical',  false, false, 'perm.sales.invoice.cancel', '1.0'),
  ('sales.return.post',            'sales',     '{company,branch}',            'sensitive', true,  false, 'perm.sales.return.post', '1.0'),
  ('sales.correction.post',        'sales',     '{company,branch}',            'sensitive', false, false, 'perm.sales.correction.post', '1.0'),
  ('sales.price.override',         'sales',     '{company,branch}',            'sensitive', false, false, 'perm.sales.price.override', '1.0'),
  ('sales.discount.manual',        'sales',     '{company,branch}',            'normal',    false, false, 'perm.sales.discount.manual', '1.0'),
  ('sales.credit.override',        'sales',     '{company}',                   'critical',  false, false, 'perm.sales.credit.override', '1.0'),
  ('sales.commission.read',        'sales',     '{company}',                   'normal',    true,  false, 'perm.sales.commission.read', '1.0'),
  ('sales.commission.manage',      'sales',     '{company}',                   'sensitive', false, false, 'perm.sales.commission.manage', '1.0'),
  ('sales.report.read',            'sales',     '{company,branch}',            'normal',    true,  false, 'perm.sales.report.read', '1.0'),
  ('sales.history.import',         'sales',     '{company}',                   'critical',  true,  false, 'perm.sales.history.import', '1.0'),
  ('purchase.order.create',        'purchase',  '{company,branch}',            'normal',    true,  false, 'perm.purchase.order.create', '1.0'),
  ('purchase.order.approve',       'purchase',  '{company,branch}',            'sensitive', false, false, 'perm.purchase.order.approve', '1.0'),
  ('purchase.order.cancel',        'purchase',  '{company,branch}',            'sensitive', false, false, 'perm.purchase.order.cancel', '1.0'),
  ('purchase.receipt.post',        'purchase',  '{company,branch,warehouse}',  'normal',    true,  false, 'perm.purchase.receipt.post', '1.0'),
  ('purchase.receipt.cancel',      'purchase',  '{company,branch,warehouse}',  'sensitive', false, false, 'perm.purchase.receipt.cancel', '1.0'),
  ('purchase.invoice.read',        'purchase',  '{company,branch}',            'normal',    true,  false, 'perm.purchase.invoice.read', '1.0'),
  ('purchase.invoice.create',      'purchase',  '{company,branch}',            'normal',    true,  false, 'perm.purchase.invoice.create', '1.0'),
  ('purchase.invoice.post',        'purchase',  '{company,branch}',            'sensitive', true,  false, 'perm.purchase.invoice.post', '1.0'),
  ('purchase.invoice.cancel',      'purchase',  '{company,branch}',            'critical',  false, false, 'perm.purchase.invoice.cancel', '1.0'),
  ('purchase.return.post',         'purchase',  '{company,branch}',            'sensitive', true,  false, 'perm.purchase.return.post', '1.0'),
  ('purchase.landed_cost.post',    'purchase',  '{company}',                   'sensitive', false, false, 'perm.purchase.landed_cost.post', '1.0'),
  ('purchase.inbox.import',        'purchase',  '{company}',                   'sensitive', true,  false, 'perm.purchase.inbox.import', '1.0'),
  ('purchase.inbox.match',         'purchase',  '{company}',                   'normal',    true,  false, 'perm.purchase.inbox.match', '1.0'),
  -- ماژول کدی بی‌اسکیمای packs (05:CR-C02، 01 §۵-۱ L7؛ RV-ARCH-11): پیش‌نمایش/فهرست و نصب/ارتقا/حذف/ترمیم بستهٔ صنفی
  ('packs.pack.read',              'packs',     '{company}',                   'normal',    true,  false, 'perm.packs.pack.read', '1.0'),
  ('packs.pack.manage',            'packs',     '{company}',                   'critical',  false, false, 'perm.packs.pack.manage', '1.0')
ON CONFLICT (code) DO NOTHING;

INSERT INTO core.role_template_permission (template_code, permission_code)
SELECT 'warehouse_keeper', code FROM core.permission WHERE code IN
  ('inventory.warehouse.read','inventory.stock.read','inventory.doc.create','inventory.doc.post','inventory.count.manage',
   'inventory.serial.manage','sales.delivery.post','purchase.receipt.post','purchase.order.create')
UNION ALL SELECT 'sales_clerk', code FROM core.permission WHERE code IN
  ('inventory.stock.read','sales.pricing.read','sales.order.create','sales.order.confirm','sales.invoice.read','sales.invoice.create',
   'sales.invoice.post','sales.return.post','sales.discount.manual','sales.delivery.post')
UNION ALL SELECT 'cashier', code FROM core.permission WHERE code IN
  ('inventory.stock.read','sales.pricing.read','sales.invoice.read','sales.invoice.create','sales.invoice.post','sales.return.post',
   'sales.discount.manual')
UNION ALL SELECT 'purchaser', code FROM core.permission WHERE code IN
  ('inventory.stock.read','purchase.order.create','purchase.receipt.post','purchase.invoice.read','purchase.invoice.create',
   'purchase.invoice.post','purchase.return.post','purchase.inbox.import','purchase.inbox.match')
UNION ALL SELECT 'accountant', code FROM core.permission WHERE module IN ('inventory','sales','purchase')
   AND code NOT IN ('inventory.policy.manage','sales.credit.override','sales.invoice.cancel','purchase.invoice.cancel',
                    'purchase.consignment.cancel')
UNION ALL SELECT 'auditor', code FROM core.permission WHERE code IN
  ('inventory.warehouse.read','inventory.stock.read','inventory.cost.read','sales.pricing.read','sales.invoice.read','sales.report.read',
   'sales.commission.read','purchase.invoice.read','packs.pack.read')
UNION ALL SELECT 'admin', code FROM core.permission WHERE module IN ('inventory','sales','purchase','packs')
ON CONFLICT DO NOTHING;

INSERT INTO core.field_guard (resource, field, read_permission, write_permission, mask_style, is_secret) VALUES
  ('inventory.stock', 'unit_cost',        'inventory.cost.read', 'inventory.cost.adjust', 'omit', false),
  ('inventory.stock', 'value',            'inventory.cost.read', 'inventory.cost.adjust', 'omit', false),
  ('sales.invoice_line', 'cost_amount',   'inventory.cost.read', 'inventory.cost.adjust', 'omit', false),
  ('sales.invoice_line', 'margin_amount', 'inventory.cost.read', 'inventory.cost.adjust', 'omit', false)
ON CONFLICT DO NOTHING;
-- ستون‌های بها و بدهی امانی بی مجوز inventory.cost.read حذف می‌شوند (FLOW-12؛ همان قاعدهٔ بهای کالای خود فروشگاه، ۰۵ §۶): بهای توافقی
-- و بدهی به امانت‌گذار بهای خرید فروشگاه است؛ صندوقدار و فروشنده فقط مقدار و قیمت فروش را می‌بینند
INSERT INTO core.field_guard (resource, field, read_permission, write_permission, mask_style, is_secret) VALUES
  ('inventory.consignment_agreement_line', 'agreed_unit_cost',  'inventory.cost.read', 'inventory.consignment.manage', 'omit', false),
  ('inventory.consigned_stock',            'agreed_unit_cost',  'inventory.cost.read', NULL, 'omit', false),
  ('inventory.consigned_stock',            'memo_value',        'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_statement',       'liability_base',    'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_statement',       'settle_amount',     'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_statement',       'commission_base',   'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_aging',           'unsettled_total',   'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_settlement',      'accrued_total',     'inventory.cost.read', NULL, 'omit', false),
  ('purchase.consignment_settlement',      'payable_amount',    'inventory.cost.read', NULL, 'omit', false),
  ('sales.consignee_stock',                'unit_cost',         'inventory.cost.read', NULL, 'omit', false),
  ('sales.consignee_stock',                'value',             'inventory.cost.read', NULL, 'omit', false)
ON CONFLICT DO NOTHING;

INSERT INTO core.setting_def (key, module, value_type, enum_values, min_value, max_value, allowed_levels, default_value,
                              read_permission, write_permission, description_key, introduced_in) VALUES
  ('inventory.expired_batch_sale',            'inventory', 'enum', '{warn,block}', NULL, NULL, '{tenant,company,branch}', '"warn"', NULL, 'inventory.policy.manage', 'setting.inventory.expired_batch_sale', '1.0'),
  ('inventory.repost.inline_limit',           'inventory', 'int', NULL, 0, 10000, '{tenant,company}', '200', NULL, 'inventory.policy.manage', 'setting.inventory.repost.inline_limit', '1.0'),
  ('inventory.fefo.enforce',                  'inventory', 'bool', NULL, NULL, NULL, '{tenant,company,branch}', 'false', NULL, 'inventory.policy.manage', 'setting.inventory.fefo.enforce', '1.0'),
  ('sales.discount.max_manual_percent',       'sales', 'decimal', NULL, 0, 100, '{tenant,company,branch}', '"10"', NULL, 'sales.pricing.manage', 'setting.sales.discount.max_manual_percent', '1.0'),
  ('sales.credit.check_on',                   'sales', 'enum', '{order,invoice,both}', NULL, NULL, '{tenant,company}', '"both"', NULL, 'sales.pricing.manage', 'setting.sales.credit.check_on', '1.0'),
  ('sales.cash_rounding.increment',           'sales', 'decimal', NULL, 0, 1000000, '{tenant,company,branch}', '"0"', NULL, 'sales.pricing.manage', 'setting.sales.cash_rounding.increment', '1.0'),
  ('sales.below_cost',                        'sales', 'enum', '{allow,warn,block}', NULL, NULL, '{tenant,company,branch}', '"warn"', NULL, 'sales.pricing.manage', 'setting.sales.below_cost', '1.0'),
  ('sales.invoice.max_backdate_days',         'sales', 'int', NULL, 0, 365, '{tenant,company}', '7', NULL, 'sales.pricing.manage', 'setting.sales.invoice.max_backdate_days', '1.0'),
  ('sales.return.window_days',                'sales', 'int', NULL, 0, 3650, '{tenant,company}', '0', NULL, 'sales.pricing.manage', 'setting.sales.return.window_days', '1.0'),
  ('purchase.receipt.over_receipt_percent',   'purchase', 'decimal', NULL, 0, 100, '{tenant,company}', '"0"', NULL, 'purchase.order.approve', 'setting.purchase.receipt.over_receipt_percent', '1.0'),
  ('purchase.invoice.price_tolerance_percent','purchase', 'decimal', NULL, 0, 100, '{tenant,company}', '"0"', NULL, 'purchase.order.approve', 'setting.purchase.invoice.price_tolerance_percent', '1.0')
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.event_subscriber (subscriber, ordered, max_attempts, requires_webhook_endpoint, introduced_in) VALUES
  ('inventory.party_merge',  true,  25, false, '1.0'),
  ('sales.party_merge',      true,  25, false, '1.0'),
  ('purchase.party_merge',   true,  25, false, '1.0'),
  ('inventory.year_close',   true,  25, false, '1.0'),
  ('inventory.pos_waste',    true,  25, false, '1.0')
ON CONFLICT DO NOTHING;
-- نام رویدادها همان نام منتشرشدهٔ مالک است (core.outbox_fanout تطبیق دقیق دارد): ledger.fiscal_year.closed (۰۳ §۵-۱۳؛ RV-LEDGER-10)،
-- pos.order.line_wasted (۰۶ §۵-۲۱؛ RV-TP-14). نام نادرست قدیمی پاک می‌شود.
DELETE FROM core.event_subscription WHERE event_type = 'ledger.year.closed' AND subscriber = 'inventory.year_close';
INSERT INTO core.event_subscription (event_type, subscriber) VALUES
  ('parties.party.merged',       'inventory.party_merge'),
  ('parties.party.merged',       'sales.party_merge'),
  ('parties.party.merged',       'purchase.party_merge'),
  ('ledger.fiscal_year.closed',  'inventory.year_close'),
  ('ledger.fiscal_year.reopened','inventory.year_close'),
  ('pos.order.line_wasted',      'inventory.pos_waste')
ON CONFLICT DO NOTHING;

-- ---------- مدل‌های چاپ نوع‌دار این بخش (RV-X3-05؛ ModuleSpec.print_models، ۰۲ §قالب چاپ) ----------
-- sales.invoice: فاکتور فروش A4/A5 (SalesPrintService مدل را از سرسند، سطرها، core.company و core.letterhead می‌سازد؛ مبالغ
-- قالب‌بندی‌شده و QR صورتحساب به‌صورت data URI تا قالب html_v1 هیچ منبع بیرونی نداشته باشد). چیدمان رسمی صورتحساب الکترونیکی
-- قالب is_official است که نسخه‌اش را پارامتر قواعد tax.moadian.instruction_version تعیین می‌کند (⚠ پیوست ۸ تاریخ‌دار؛ مستأجر آن را
-- نسخه نمی‌زند، HK_PRINT_OFFICIAL). inventory.warranty_card: کارت گارانتی سریال فروخته‌شده (بستهٔ کالای برق).
INSERT INTO core.print_model AS m (code, module, schema_version, json_schema, allowed_papers, read_permission, description_key)
VALUES
  ('sales.invoice', 'sales', 1, $js${
    "type": "object", "additionalProperties": false,
    "required": ["seller", "buyer", "header", "lines", "totals"],
    "properties": {
      "seller": {"type": "object", "additionalProperties": false, "required": ["name"],
                 "properties": {"name": {"type": "string"}, "economic_code": {"type": ["string", "null"]},
                                "national_id": {"type": ["string", "null"]}, "branch_code": {"type": ["string", "null"]},
                                "address": {"type": ["string", "null"]}, "postal_code": {"type": ["string", "null"]},
                                "phone": {"type": ["string", "null"]}, "registration_no": {"type": ["string", "null"]},
                                "logo": {"type": ["string", "null"], "pattern": "^data:image/(png|svg\\+xml);base64,"}}},
      "buyer": {"type": "object", "additionalProperties": false, "required": ["name"],
                "properties": {"name": {"type": "string"}, "person_type": {"type": ["string", "null"]},
                               "economic_code": {"type": ["string", "null"]}, "national_id": {"type": ["string", "null"]},
                               "postal_code": {"type": ["string", "null"]}, "address": {"type": ["string", "null"]},
                               "phone": {"type": ["string", "null"]}}},
      "header": {"type": "object", "additionalProperties": false, "required": ["doc_no", "doc_date", "doc_kind"],
                 "properties": {"doc_no": {"type": "string"}, "doc_date": {"type": "string"},
                                "doc_kind": {"enum": ["invoice", "return", "correction"]},
                                "original_doc_no": {"type": ["string", "null"]}, "taxid": {"type": ["string", "null"]},
                                "moadian_type": {"type": ["integer", "null"]}, "moadian_pattern": {"type": ["integer", "null"]},
                                "settlement": {"type": ["string", "null"]}, "currency": {"type": "string"},
                                "notes": {"type": ["string", "null"]}}},
      "lines": {"type": "array", "minItems": 1, "maxItems": 5000, "items": {
        "type": "object", "additionalProperties": false,
        "required": ["line_no", "description", "qty", "uom", "unit_price", "gross", "discount", "net", "vat", "line_total"],
        "properties": {"line_no": {"type": "integer"}, "sstid": {"type": ["string", "null"]}, "description": {"type": "string"},
                       "serials": {"type": "array", "items": {"type": "string"}},
                       "qty": {"type": "string"}, "uom": {"type": "string"}, "unit_price": {"type": "string"},
                       "gross": {"type": "string"}, "discount": {"type": "string"}, "net": {"type": "string"},
                       "vat_rate": {"type": ["string", "null"]}, "vat": {"type": "string"},
                       "other_tax": {"type": ["string", "null"]}, "line_total": {"type": "string"}}}},
      "totals": {"type": "object", "additionalProperties": false, "required": ["gross", "discount", "net", "vat", "total", "total_text"],
                 "properties": {"gross": {"type": "string"}, "discount": {"type": "string"}, "net": {"type": "string"},
                                "vat": {"type": "string"}, "other_tax": {"type": ["string", "null"]}, "total": {"type": "string"},
                                "total_text": {"type": "string"}, "cash": {"type": ["string", "null"]},
                                "credit": {"type": ["string", "null"]}}},
      "qr": {"type": ["string", "null"], "pattern": "^data:image/svg\\+xml;base64,"}}}$js$::jsonb,
   '{a4,a5}', 'sales.invoice.read', 'print.sales.invoice'),
  ('inventory.warranty_card', 'inventory', 1, $js${
    "type": "object", "additionalProperties": false,
    "required": ["seller", "item", "serial_no", "warranty"],
    "properties": {
      "seller": {"type": "object", "additionalProperties": false, "required": ["name"],
                 "properties": {"name": {"type": "string"}, "address": {"type": ["string", "null"]},
                                "phone": {"type": ["string", "null"]}}},
      "item": {"type": "object", "additionalProperties": false, "required": ["name"],
               "properties": {"name": {"type": "string"}, "sku_code": {"type": ["string", "null"]},
                              "brand_model": {"type": ["string", "null"]}}},
      "serial_no": {"type": "string"},
      "buyer_name": {"type": ["string", "null"]},
      "invoice_no": {"type": ["string", "null"]},
      "warranty": {"type": "object", "additionalProperties": false, "required": ["days", "basis"],
                   "properties": {"days": {"type": "integer", "minimum": 1}, "basis": {"enum": ["sale_date", "activation"]},
                                  "start": {"type": ["string", "null"]}, "end": {"type": ["string", "null"]},
                                  "provider": {"type": ["string", "null"]}, "terms": {"type": ["string", "null"]}}},
      "barcode_image": {"type": ["string", "null"], "pattern": "^data:image/svg\\+xml;base64,"}}}$js$::jsonb,
   '{card,a5,a4}', 'inventory.stock.read', 'print.inventory.warranty_card')
ON CONFLICT (code) DO UPDATE
  SET module = EXCLUDED.module, schema_version = EXCLUDED.schema_version, json_schema = EXCLUDED.json_schema,
      allowed_papers = EXCLUDED.allowed_papers, read_permission = EXCLUDED.read_permission, description_key = EXCLUDED.description_key
  WHERE (m.module, m.schema_version, m.json_schema, m.allowed_papers, m.read_permission, m.description_key)
        IS DISTINCT FROM (EXCLUDED.module, EXCLUDED.schema_version, EXCLUDED.json_schema, EXCLUDED.allowed_papers,
                          EXCLUDED.read_permission, EXCLUDED.description_key);

INSERT INTO core.print_template_def AS d (code, model_code, paper, body, is_official, rules_param_key, introduced_in) VALUES
  ('sales.invoice.official_a4', 'sales.invoice', 'a4', $b$<style>@page{size:A4;margin:10mm}body{direction:rtl;font-size:9pt}table{width:100%;border-collapse:collapse}td,th{border:1px solid #000;padding:2px}.h{font-weight:bold;text-align:center}</style>
<div class="h">صورتحساب فروش کالا و خدمات</div>
<table><tr><th colspan="4">مشخصات فروشنده</th></tr><tr><td>نام: {{ seller.name }}</td><td>شمارهٔ اقتصادی: {{ seller.economic_code }}</td><td>شناسهٔ ملی: {{ seller.national_id }}</td><td>کد شعبه: {{ seller.branch_code }}</td></tr><tr><td colspan="2">نشانی: {{ seller.address }}</td><td>کد پستی: {{ seller.postal_code }}</td><td>تلفن: {{ seller.phone }}</td></tr></table>
<table><tr><th colspan="4">مشخصات خریدار</th></tr><tr><td>نام: {{ buyer.name }}</td><td>شمارهٔ اقتصادی: {{ buyer.economic_code }}</td><td>شناسهٔ ملی: {{ buyer.national_id }}</td><td>کد پستی: {{ buyer.postal_code }}</td></tr><tr><td colspan="4">نشانی: {{ buyer.address }}</td></tr></table>
<table><tr><td>شماره: {{ header.doc_no }}</td><td>تاریخ: {{ header.doc_date }}</td><td>شمارهٔ منحصربه‌فرد مالیاتی: {{ header.taxid }}</td><td>روش تسویه: {{ header.settlement }}</td></tr></table>
<table><tr><th>ردیف</th><th>شناسهٔ کالا/خدمت</th><th>شرح</th><th>مقدار</th><th>واحد</th><th>مبلغ واحد</th><th>مبلغ کل</th><th>تخفیف</th><th>پس از تخفیف</th><th>ارزش افزوده</th><th>جمع</th></tr>
{% for l in lines %}<tr><td>{{ l.line_no }}</td><td>{{ l.sstid }}</td><td>{{ l.description }}</td><td>{{ l.qty }}</td><td>{{ l.uom }}</td><td>{{ l.unit_price }}</td><td>{{ l.gross }}</td><td>{{ l.discount }}</td><td>{{ l.net }}</td><td>{{ l.vat }}</td><td>{{ l.line_total }}</td></tr>{% endfor %}
<tr><td colspan="6">جمع کل ({{ totals.total_text }})</td><td>{{ totals.gross }}</td><td>{{ totals.discount }}</td><td>{{ totals.net }}</td><td>{{ totals.vat }}</td><td>{{ totals.total }}</td></tr></table>
{% if qr %}<img src="{{ qr }}" alt="QR" style="height:25mm">{% endif %}$b$,
   true, 'tax.moadian.instruction_version', '1.0'),
  ('sales.invoice.store_a5', 'sales.invoice', 'a5', $b$<style>@page{size:A5;margin:6mm}body{direction:rtl;font-size:8pt}table{width:100%;border-collapse:collapse}td,th{border-bottom:1px solid #999;padding:1px}</style>
<div><b>{{ seller.name }}</b> — {{ seller.address }} — {{ seller.phone }}</div>
<div>فاکتور {{ header.doc_no }} — {{ header.doc_date }} — خریدار: {{ buyer.name }}</div>
<table><tr><th>شرح</th><th>مقدار</th><th>فی</th><th>تخفیف</th><th>مالیات</th><th>جمع</th></tr>
{% for l in lines %}<tr><td>{{ l.description }}{% for s in l.serials %} [{{ s }}]{% endfor %}</td><td>{{ l.qty }} {{ l.uom }}</td><td>{{ l.unit_price }}</td><td>{{ l.discount }}</td><td>{{ l.vat }}</td><td>{{ l.line_total }}</td></tr>{% endfor %}</table>
<div><b>جمع: {{ totals.total }}</b> ({{ totals.total_text }})</div>$b$,
   false, NULL, '1.0'),
  ('inventory.warranty_card.basic', 'inventory.warranty_card', 'card', $b$<style>@page{size:85mm 54mm;margin:3mm}body{direction:rtl;font-size:7pt}.t{font-weight:bold;text-align:center}img{height:8mm;max-width:75mm}</style>
<div class="t">کارت گارانتی — {{ seller.name }}</div>
<div>کالا: {{ item.name }} {{ item.brand_model }}</div><div>سریال: {{ serial_no }}</div>
{% if barcode_image %}<img src="{{ barcode_image }}" alt="{{ serial_no }}">{% endif %}
<div>خریدار: {{ buyer_name }} — فاکتور: {{ invoice_no }}</div>
<div>گارانتی {{ warranty.days }} روز {% if warranty.start %}از {{ warranty.start }} تا {{ warranty.end }}{% else %}از تاریخ فعال‌سازی{% endif %}{% if warranty.provider %} — ضامن: {{ warranty.provider }}{% endif %}</div>$b$,
   false, NULL, '1.0')
ON CONFLICT (code) DO UPDATE
  SET model_code = EXCLUDED.model_code, paper = EXCLUDED.paper, body = EXCLUDED.body,
      is_official = EXCLUDED.is_official, rules_param_key = EXCLUDED.rules_param_key
  WHERE (d.model_code, d.paper, d.body, d.is_official, d.rules_param_key)
        IS DISTINCT FROM (EXCLUDED.model_code, EXCLUDED.paper, EXCLUDED.body, EXCLUDED.is_official, EXCLUDED.rules_param_key);

INSERT INTO core.custom_field_entity (entity_type, module, table_name, json_column, max_fields, description_key) VALUES
  ('sales.invoice', 'sales', 'sales.invoice',   'custom', 50, 'custom_field.entity.sales.invoice'),
  ('sales.order',   'sales', 'sales."order"',   'custom', 50, 'custom_field.entity.sales.order')
ON CONFLICT (entity_type) DO NOTHING;

INSERT INTO core.export_table_registry (schema_name, table_name, module, mode, export_order, pii_columns, secret_columns, note) VALUES
  ('inventory','company_policy',        'inventory', 'rows', 500, '{}', '{}', NULL),
  ('inventory','warehouse',             'inventory', 'rows', 502, '{}', '{}', NULL),
  ('inventory','location',              'inventory', 'rows', 504, '{}', '{}', NULL),
  ('inventory','branch_default',        'inventory', 'rows', 506, '{}', '{}', NULL),
  ('inventory','reorder_rule',          'inventory', 'rows', 508, '{}', '{}', NULL),
  ('inventory','batch',                 'inventory', 'rows', 510, '{}', '{}', NULL),
  ('inventory','serial',                'inventory', 'rows', 512, '{}', '{}', 'state columns re-verified by inventory.verify_derived after import'),
  ('inventory','tracking_bundle',       'inventory', 'rows', 514, '{}', '{}', NULL),
  ('inventory','tracking_bundle_entry', 'inventory', 'rows', 516, '{}', '{}', NULL),
  ('inventory','count_session',         'inventory', 'rows', 518, '{}', '{}', NULL),
  ('inventory','stock_doc',             'inventory', 'rows', 520, '{}', '{}', NULL),
  ('inventory','stock_doc_line',        'inventory', 'rows', 522, '{}', '{}', NULL),
  ('inventory','cost_pool',             'inventory', 'rows', 524, '{}', '{}', 'derived numbers; recomputed by inventory.rebuild_derived in the import hook'),
  ('inventory','repost_run',            'inventory', 'rows', 526, '{}', '{}', NULL),
  ('inventory','stock_move',            'inventory', 'rows', 528, '{}', '{}', 'verbatim; import hook calls setval(inventory.posting_seq) and rebuild_derived'),
  ('inventory','serial_move',           'inventory', 'rows', 530, '{}', '{}', NULL),
  ('inventory','valuation_layer',       'inventory', 'rows', 532, '{}', '{}', 'verbatim; replay must reproduce it (HK_INV_REBUILD_MISMATCH otherwise)'),
  ('inventory','move_cost_state',       'inventory', 'rows', 533, '{}', '{}', 'verbatim; replay must reproduce each move''s current cost status'),
  ('inventory','fifo_layer',            'inventory', 'skip', 0,   '{}', '{}', 'derived; rebuilt by inventory.rebuild_derived'),
  ('inventory','pool_checkpoint',       'inventory', 'skip', 0,   '{}', '{}', 'derived; recreated by the checkpoint job'),
  ('inventory','stock_balance',         'inventory', 'skip', 0,   '{}', '{}', 'derived; rebuilt by inventory.rebuild_derived'),
  ('inventory','stock_exception',       'inventory', 'rows', 534, '{}', '{}', NULL),
  ('inventory','count_line',            'inventory', 'rows', 536, '{}', '{}', NULL),
  ('inventory','count_entry',           'inventory', 'rows', 538, '{}', '{}', NULL),
  ('inventory','periodic_close',        'inventory', 'rows', 540, '{}', '{}', NULL),
  ('inventory','periodic_close_line',   'inventory', 'rows', 542, '{}', '{}', NULL),
  ('sales','pricing_rule',              'sales', 'rows', 600, '{}', '{}', NULL),
  ('sales','pricing_rule_tier',         'sales', 'rows', 602, '{}', '{}', NULL),
  ('sales','order',                     'sales', 'rows', 604, '{}', '{}', NULL),
  ('sales','order_line',                'sales', 'rows', 606, '{}', '{}', NULL),
  ('sales','delivery',                  'sales', 'rows', 608, '{}', '{}', NULL),
  ('sales','delivery_line',             'sales', 'rows', 610, '{}', '{}', NULL),
  ('sales','gl_batch',                  'sales', 'rows', 612, '{}', '{}', NULL),
  ('sales','credit_check',              'sales', 'rows', 614, '{}', '{}', NULL),
  ('sales','invoice',                   'sales', 'rows', 616, '{buyer_name,buyer_national_id,buyer_postal_code,buyer_passport_no}', '{}', NULL),
  ('sales','invoice_line',              'sales', 'rows', 618, '{}', '{}', NULL),
  ('sales','invoice_line_discount',     'sales', 'rows', 620, '{}', '{}', NULL),
  ('sales','invoice_salesperson',       'sales', 'rows', 622, '{}', '{}', NULL),
  ('sales','invoice_installment',       'sales', 'rows', 624, '{}', '{}', NULL),
  ('sales','commission_plan',           'sales', 'rows', 626, '{}', '{}', NULL),
  ('sales','commission_rule',           'sales', 'rows', 628, '{}', '{}', NULL),
  ('sales','commission_assignment',     'sales', 'rows', 630, '{}', '{}', NULL),
  ('sales','commission_entry',          'sales', 'rows', 632, '{}', '{}', NULL),
  ('purchase','order',                  'purchase', 'rows', 700, '{}', '{}', NULL),
  ('purchase','order_line',             'purchase', 'rows', 702, '{}', '{}', NULL),
  ('purchase','receipt',                'purchase', 'rows', 704, '{}', '{}', NULL),
  ('purchase','receipt_line',           'purchase', 'rows', 706, '{}', '{}', NULL),
  ('purchase','invoice',                'purchase', 'rows', 708, '{}', '{}', NULL),
  ('purchase','invoice_line',           'purchase', 'rows', 710, '{}', '{}', NULL),
  ('purchase','invoice_charge',         'purchase', 'rows', 712, '{}', '{}', NULL),
  ('purchase','landed_cost_voucher',    'purchase', 'rows', 714, '{}', '{}', NULL),
  ('purchase','landed_cost_line',       'purchase', 'rows', 716, '{}', '{}', NULL),
  ('purchase','cost_allocation',        'purchase', 'rows', 718, '{}', '{}', NULL),
  ('purchase','moadian_inbox_batch',    'purchase', 'rows', 722, '{}', '{}', NULL),
  ('purchase','moadian_inbox_invoice',  'purchase', 'rows', 724, '{}', '{}', NULL)
ON CONFLICT DO NOTHING;
