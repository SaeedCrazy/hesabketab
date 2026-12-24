#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — run_all.sh : هارنس یکپارچه‌سازی SQL طراحی (مالک: یکپارچه‌ساز)
#
# چه می‌کند:
#   (a) برای هر بخش دارای SQL یک پایگاه تازهٔ <PREFIX>_<key> می‌سازد، زنجیرهٔ مستقل
#       همان بخش را اعمال و فایل آزمونش را اجرا می‌کند. platform تنها و روی پایگاه جدا
#       (پایگاه کنترل؛ بدون 00_foundation) اعمال می‌شود.
#   (b) پایگاه یکپارچهٔ صفحهٔ داده <PREFIX>_all: 00,10,20,25,30,40,50,60,80 سپس 99_cross_fk.sql،
#       سپس core.security_lint() (+ lint تکمیلی هارنس) و tests/99_integration_test.sql (lint سراسری، نشت
#       بین‌مستأجری، جریان‌های سرتاسری؛ مالک: یکپارچه‌ساز بخش ۲). گام d روی همین پایگاه و با دادهٔ همین آزمون اجرا می‌شود.
#   (c) همان زنجیره با ترتیب دوم (00,10,25,20,30,40,50,60,80,99) روی <PREFIX>_all2.
#   (d) اعمال دوبارهٔ همهٔ فایل‌ها روی <PREFIX>_all (اثبات idempotency) و lint دوباره.
#   (e) جدول نهایی PASS/FAIL با مسیر لاگ‌ها؛ کد خروج ≠ ۰ اگر چیزی شکست؛ حذف پایگاه‌ها مگر KEEP_DBS=1.
#   (f) فقط با درخواست صریح (گام mutation یا mutation:<بخش>؛ کار جدای CI طبق R-QUALITY، RV-CORE-10، RV-TP-12):
#       «جهش نگهبان». هر محل خطای فایل بخش یکی‌یکی بی‌اثر می‌شود: «PERFORM core.raise_hk(» و «PERFORM ledger|migration.raise_error(»
#       به pg_catalog.concat و «RAISE EXCEPTION 'HK_…» به RAISE DEBUG (جز پیش‌شرط‌های نصب: HK_ENCODING، HK_PREREQ، HK_MIG_PREREQ).
#       فایل جهش‌یافته روی پایگاه تازه (کپی پایگاه قالبِ زنجیرهٔ پیش‌نیاز همان بخش) اعمال و آزمون همان بخش اجرا می‌شود و باید
#       شکست بخورد. هر جهش کلید پایدار <کد خطا>#<شمارهٔ رخداد همان کد در فایل> دارد (مستقل از شمارهٔ سطر؛ شکل RAISE شمارش جدا و
#       نشان «!» دارد: <کد خطا>!<شماره>). بازماندهٔ مجاز فقط با دلیل مستند (MUT_ALLOW)؛ هر بازماندهٔ دیگر، جهشی که اعمال نمی‌شود
#       (BROKEN) یا بخش بی هیچ محل، گام را قرمز می‌کند. اجرای موازی: MUTATION_JOBS (پیش‌فرض ۴). هیچ فایل بخشی نقش نمی‌سازد، پس
#       اجرای موازی با ALTER ROLE برخورد ندارد (R-QUALITY).
#
# ترتیب‌های الزامی (مستند؛ HK_PREREQ در خود فایل‌ها):
#   - 00_foundation همیشه اول (پایگاه UTF8؛ HK_ENCODING).
#   - 30_commerce، 40_treasury_pos، 50_compliance پیش‌نیاز 10، 20 و 25 را دارند.
#   - 60_migration و 80_assistant به 10 (و 60 به 20 و 25) نیاز دارند.
#   - 20_ledger و 25_masterdata نسبت به هم مستقل‌اند (ترتیب دوم همین را می‌سنجد). هر دو پیش‌نیاز 10 را دارند
#     (R-ORDER؛ HK_PREREQ در خود فایل‌ها): ثبت در کاتالوگ‌های core و FKهای کنشگر/ارجاع به core در خود 20 و 25 است
#     (04:CR-03 و آشتی نهایی: ۲۰ FK ledger → core از بند ۲ فایل 99 به 20 رفت؛ فقط FK ledger → parties در 99 ماند).
#   - (بخش ۱۱ گزارش و داشبورد: 55_reports.sql پس از 50 و پیش از 60، با زنجیرهٔ 00 → 10 → 20 → 25 → 30 → 40 → 50 → 55؛ هنوز
#     فایلی نیست — RV-X3-06، 01 §5-26/D-35؛ مالک: مالک بخش ۰۳. با آمدن فایل، CHAIN[reports] و DATA_PLANE_ORDER* خودکار افزوده می‌شوند.)
#   - 30 پیش از 40 و 50 در زنجیرهٔ یکپارچه می‌آید چون 40/50 در غیاب 30 هم اعمال می‌شوند ولی
#     FKهای مشترک فقط در 99 ساخته می‌شوند؛ ترتیب 30/40/50/60/80 بین خودشان آزموده نمی‌شود.
#   - 99_cross_fk.sql همیشه آخر و پیش از هر دادهٔ آزمون (FKهای کنشگر به عضویت؛ C-L18).
#   - 70_platform فقط روی پایگاه جدای کنترل (HK_PLT_WRONG_DATABASE روی پایگاه داده).
#
# استفاده:
#   PREFIX=hk_it docs/design/sql/run_all.sh                 # همه
#   PREFIX=hk_it docs/design/sql/run_all.sh core ledger     # فقط این بخش‌ها
#   PREFIX=hk_it docs/design/sql/run_all.sh mutation         # جهش نگهبان MUT_SECTIONS (core، ledger، treasury_pos و commerce)
#   گام‌های قابل انتخاب: core ledger masterdata commerce treasury_pos compliance migration
#                        platform assistant integrated order2 idempotency mutation mutation:<بخش>
#   (idempotency به integrated نیاز دارد و با آن اجرا می‌شود. mutation هرگز جزء اجرای بی‌آرگومان نیست.)
# متغیرها: PGHOST PGPORT PGUSER PGPASSWORD PREFIX KEEP_DBS=1 LOG_ROOT
#          INTEGRATED_TESTS=1 (اختیاری: آزمون هر بخش روی کپی پایگاه یکپارچه پس از 99)
#          MUTATION_JOBS (موازی‌سازی جهش؛ پیش‌فرض ۴)
# =====================================================================
set -euo pipefail

: "${PGHOST:=localhost}"
: "${PGPORT:=5433}"
: "${PGUSER:=postgres}"
: "${PGPASSWORD:=postgres}"
export PGHOST PGPORT PGUSER PGPASSWORD
PREFIX="${PREFIX:-hk_it}"
DBP="${PREFIX%_}"                       # PREFIX=it_ → it_core ، PREFIX=hk_it → hk_it_core
KEEP_DBS="${KEEP_DBS:-0}"
INTEGRATED_TESTS="${INTEGRATED_TESTS:-0}"

SQL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SQL_DIR/../../.." && pwd)"
LOG_ROOT="${LOG_ROOT:-${TMPDIR:-/tmp}/hk-harness-logs}"
LOG_DIR="$LOG_ROOT/$PREFIX"
mkdir -p "$LOG_DIR"
rm -f "$LOG_DIR"/*.log

# آزمون‌ها مسیر فایل‌های بردار را نسبت به ریشهٔ مخزن می‌خوانند.
cd "$REPO_ROOT"
REL_SQL="${SQL_DIR#"$REPO_ROOT"/}"

PSQL=(psql -X -q -v ON_ERROR_STOP=1)

# ---------- زنجیره‌ها ----------
declare -A CHAIN TEST
CHAIN[core]="00_foundation 10_core";                                   TEST[core]=10_core_test
CHAIN[ledger]="00_foundation 10_core 20_ledger";                       TEST[ledger]=20_ledger_test
CHAIN[masterdata]="00_foundation 10_core 25_masterdata";               TEST[masterdata]=25_masterdata_test
CHAIN[commerce]="00_foundation 10_core 20_ledger 25_masterdata 30_commerce";         TEST[commerce]=30_commerce_test
CHAIN[treasury_pos]="00_foundation 10_core 20_ledger 25_masterdata 40_treasury_pos"; TEST[treasury_pos]=40_treasury_pos_test
CHAIN[compliance]="00_foundation 10_core 20_ledger 25_masterdata 50_compliance";     TEST[compliance]=50_compliance_test
CHAIN[migration]="00_foundation 10_core 20_ledger 25_masterdata 60_migration";       TEST[migration]=60_migration_test
CHAIN[platform]="70_platform";                                         TEST[platform]=70_platform_test
CHAIN[assistant]="00_foundation 10_core 20_ledger 25_masterdata 80_assistant";       TEST[assistant]=80_assistant_test
SECTIONS=(core ledger masterdata commerce treasury_pos compliance migration platform assistant)

DATA_PLANE_ORDER1="00_foundation 10_core 20_ledger 25_masterdata 30_commerce 40_treasury_pos 50_compliance 60_migration 80_assistant 99_cross_fk"
DATA_PLANE_ORDER2="00_foundation 10_core 25_masterdata 20_ledger 30_commerce 40_treasury_pos 50_compliance 60_migration 80_assistant 99_cross_fk"
# بخش ۱۱ گزارش و داشبورد (RV-X3-06؛ R-ORDER: پس از 50): با آمدن فایل خودکار به زنجیره‌ها افزوده می‌شود
if [[ -f "$SQL_DIR/55_reports.sql" ]]; then
  CHAIN[reports]="00_foundation 10_core 20_ledger 25_masterdata 30_commerce 40_treasury_pos 50_compliance 55_reports"
  TEST[reports]=55_reports_test
  SECTIONS+=(reports)
  DATA_PLANE_ORDER1="${DATA_PLANE_ORDER1/50_compliance /50_compliance 55_reports }"
  DATA_PLANE_ORDER2="${DATA_PLANE_ORDER2/50_compliance /50_compliance 55_reports }"
fi

# ---------- جهش نگهبان (گام f) ----------
MUT_SECTIONS=(core ledger treasury_pos commerce)
MUTATION_JOBS="${MUTATION_JOBS:-4}"
# بازماندهٔ مجاز: "بخش|کلید جهش|دلیل" — فقط با اثبات دسترس‌ناپذیری یا لایهٔ دوم همان کد (R-QUALITY؛ ۰۲ §۹.۱).
# کلید = <کد خطا>#<شمارهٔ رخداد آن کد در فایل> (شکل RAISE با «!» به‌جای «#»)؛ با جابه‌جایی سطرها ثابت می‌ماند، با افزودن رخداد تازهٔ همان کد پیش از آن نه.
MUT_ALLOW=(
  # ۰۲ §۹.۱ (RV-CORE-10): ۱۹۷ از ۲۰۵ کشته؛ این ۸ بازمانده یا دسترس‌ناپذیرند یا لایهٔ دوم همان کد را می‌دهد
  "core|HK_APPROVAL_INVALID#7|snapshot را خود پایگاه داده از گام‌های دارای CHECK نوع تأییدکننده می‌سازد"
  "core|HK_NUM_RESERVATION#1|number_close_reservation: تریگر number_reservation_guard همان کد را می‌دهد"
  "core|HK_SCHEDULE_NEXT#1|schedule_fire: تریگر job_schedule_guard همان کد را می‌دهد"
  "core|HK_TENANT_CONTEXT_MISSING#5|import_verify: audit_verify درونی همان کد را می‌دهد"
  "core|HK_CORE_IMMUTABLE_FIELD#25|deployment_info جز max_seen_at: هیچ نقش زمان اجرا GRANT آن ستون‌ها را ندارد"
  "core|HK_CORE_PRIVILEGED_ONLY#1|import_verify: EXECUTE فقط برای نقش ممتاز است"
  "core|HK_CORE_PRIVILEGED_ONLY#2|purge_tenant: EXECUTE فقط برای نقش ممتاز است"
  "core|HK_CORE_PURGE_DANGLING#1|پشتیبان نهایی پس از حذف همهٔ ارجاع‌های شناخته‌شده"
  # ۰۸ §۹-۷ (RV-MG-11، RV-MG-10): ۱۶۵ از ۱۷۰ کشته؛ اثبات دسترس‌ناپذیری هر پنج در همان بند (بخش گزارشی، نه دروازه)
  "migration|HK_MIG_PARTITION_POLICY#1|گیت validated: staged_record_guard و partition_policy_guard سند بی‌سیاست را ناممکن می‌کنند"
  "migration|HK_MIG_UNIT_UNCONFIRMED#2|گیت previewed: تنها ورود از validated است و تأیید واحد از آنجا منجمد است"
  "migration|HK_MIG_UNIT_UNCONFIRMED#3|گیت committing: تنها ورود از previewed است و تأیید واحد منجمد است"
  "migration|HK_MIG_STAGED_FROZEN#4|تداوم مؤدیان: ردیف committed در وضعیت staged یا mapping وجود ندارد"
  "migration|HK_MIG_REHEARSAL_PURGE_DANGLING#1|اثبات پایانی پاک‌سازی پس از بستار همهٔ FKها"
)

# ---------- allowlist یافته‌های core.security_lint() ----------
# قالب: "object|problem|دلیل". فقط با دلیل صریح و شناسهٔ یافته/تصمیم.
LINT_ALLOW=(
)

# ---------- ثبت نتیجه ----------
R_NAME=(); R_STATUS=(); R_LOG=()
record() { R_NAME+=("$1"); R_STATUS+=("$2"); R_LOG+=("$3"); }
ANY_FAIL=0
CREATED_DBS=()

# نام گام «:» دارد و artifact در GitHub نام فایل دونقطه‌دار را نمی‌پذیرد
log_for() { echo "$LOG_DIR/${1//:/.}.log"; }

# اجرای یک فرمان؛ خروجی در لاگ؛ PASS اگر کد ۰
run_cmd() {   # name logfile cmd...
  local name="$1" log="$2"; shift 2
  if "$@" >"$log" 2>&1; then record "$name" PASS "$log"; return 0
  else record "$name" FAIL "$log"; ANY_FAIL=1; return 1; fi
}

skip() { record "$1" SKIP "-"; }

create_db() {  # db logfile
  local db="$1" log="$2"
  {
    psql -X -q -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" &&
    psql -X -q -d postgres -v ON_ERROR_STOP=1 \
      -c "CREATE DATABASE \"$db\" ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'"
  } >"$log" 2>&1
  local rc=$?
  [[ $rc -eq 0 ]] && CREATED_DBS+=("$db")
  return $rc
}

clone_db() {  # src dst logfile
  local src="$1" dst="$2" log="$3"
  {
    psql -X -q -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"$dst\" WITH (FORCE)" &&
    psql -X -q -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$dst\" TEMPLATE \"$src\""
  } >"$log" 2>&1
  local rc=$?
  [[ $rc -eq 0 ]] && CREATED_DBS+=("$dst")
  return $rc
}

apply_file() {  # db file(base name w/o .sql) stepname
  local db="$1" f="$2" step="$3"
  local log; log="$(log_for "$step")"
  run_cmd "$step" "$log" "${PSQL[@]}" -d "$db" -f "$REL_SQL/$f.sql"
}

# ANALYZE پیش از آزمون همان کاری است که `hk migrate` پس از نصب تازه می‌کند (ADR 0010 §۸)؛ بی آن آزمون دفتر کل ۴ برابر کندتر است
run_test() {  # db testbase stepname
  local db="$1" t="$2" step="$3"
  local log; log="$(log_for "$step")"
  local rc=0
  "${PSQL[@]}" -d "$db" -c ANALYZE -f "$REL_SQL/tests/$t.sql" >"$log" 2>&1 || rc=$?
  if [[ $rc -eq 0 ]] && grep -q "TESTS PASSED" "$log" && ! grep -q "TEST FAILED" "$log"; then
    record "$step" PASS "$log"; return 0
  fi
  echo "[harness] exit=$rc" >>"$log"
  record "$step" FAIL "$log"; ANY_FAIL=1; return 1
}

# lint: core.security_lint() + بررسی تکمیلی هارنس روی همهٔ اسکیماهای غیرسیستمی
# (security_lint فهرست ثابت اسکیما دارد و مثلاً assistant را نمی‌بیند؛ یافتهٔ C-AS-04)
lint_db() {  # db stepname
  local db="$1" step="$2"
  local log; log="$(log_for "$step")"
  local rc=0
  {
    echo "== core.security_lint()"
    psql -X -At -d "$db" -v ON_ERROR_STOP=1 -c "SELECT object || '|' || problem FROM core.security_lint() ORDER BY 1" \
      > "$log.rows" || rc=$?
    cat "$log.rows"
    echo "== harness_lint (all non-system schemas)"
    psql -X -At -d "$db" -v ON_ERROR_STOP=1 >> "$log.rows" <<'SQL' || rc=$?
WITH sch AS (
  SELECT n.oid, n.nspname FROM pg_namespace n
   WHERE n.nspname NOT IN ('pg_catalog','information_schema','public','pg_toast')
     AND n.nspname NOT LIKE 'pg\_%'
), tt AS (
  SELECT c.oid, c.oid::regclass::text AS name, c.relrowsecurity, c.relforcerowsecurity
    FROM pg_class c JOIN sch ON sch.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
   WHERE c.relkind IN ('r','p')
)
SELECT name || '|harness:rls_not_enabled_or_forced' FROM tt WHERE NOT relrowsecurity OR NOT relforcerowsecurity
UNION ALL
SELECT name || '|harness:rls_no_policy' FROM tt WHERE NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = tt.oid)
UNION ALL
SELECT c.oid::regclass::text || '|harness:view_without_security_invoker'
  FROM pg_class c JOIN sch ON sch.oid = c.relnamespace
 WHERE c.relkind = 'v'
   AND NOT EXISTS (SELECT 1 FROM unnest(coalesce(c.reloptions, '{}')) o
                    WHERE lower(o) IN ('security_invoker=true','security_invoker=on','security_invoker=1'))
UNION ALL
SELECT r.rolname || '|harness:runtime_role_privileged' FROM pg_roles r
 WHERE r.rolname IN ('hk_app','hk_readonly','hk_dispatcher','hk_reports','hk_audit_writer','hk_core_definer',
                     'hk_ledger_definer','hk_inventory_definer','hk_stats_reader')
   AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolcreatedb)
UNION ALL
SELECT c.oid::regclass::text || '|harness:runtime_role_owns_relation'
  FROM pg_class c JOIN sch ON sch.oid = c.relnamespace JOIN pg_roles r ON r.oid = c.relowner
 WHERE r.rolname IN ('hk_app','hk_readonly','hk_dispatcher','hk_reports')
ORDER BY 1
SQL
    sed -n '/harness:/p' "$log.rows"
  } >"$log" 2>&1
  if [[ $rc -ne 0 ]]; then record "$step" FAIL "$log"; ANY_FAIL=1; rm -f "$log.rows"; return 1; fi
  local bad=0 line allowed a
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    allowed=0
    for a in "${LINT_ALLOW[@]+"${LINT_ALLOW[@]}"}"; do
      [[ "${a%|*}" == "$line" ]] && allowed=1 && break
    done
    if [[ $allowed -eq 1 ]]; then echo "ALLOWED: $line" >>"$log"; else echo "NOT ALLOWED: $line" >>"$log"; bad=$((bad+1)); fi
  done < "$log.rows"
  rm -f "$log.rows"
  echo "[harness] lint findings not on allowlist: $bad" >>"$log"
  if [[ $bad -eq 0 ]]; then record "$step" PASS "$log"; return 0; fi
  record "$step" FAIL "$log"; ANY_FAIL=1; return 1
}

apply_chain() {  # db "files" label  → returns 1 at first failure (rest SKIP)
  local db="$1" files="$2" label="$3" f failed=0
  for f in $files; do
    if [[ $failed -eq 1 ]]; then skip "$label:$f"; continue; fi
    if [[ ! -f "$SQL_DIR/$f.sql" ]]; then record "$label:$f" FAIL "(missing $f.sql)"; ANY_FAIL=1; failed=1; continue; fi
    apply_file "$db" "$f" "$label:$f" || failed=1
  done
  return $failed
}

# جهش نگهبان یک بخش (گام f). نتیجه: یک ردیف PASS/FAIL «mutation:<بخش>» با شمارش و فهرست بازمانده‌ها در لاگ.
mutation_section() {  # section
  local s="$1" files target pre tpl wdir log f rc=0 n_all n_k n_s n_b bad=0 line key res a allowed
  files="${CHAIN[$s]}"; target="${files##* }"; pre="${files% *}"
  [[ "$pre" == "$files" ]] && pre=""
  tpl="${DBP}_mt_${s}"
  wdir="$LOG_DIR/mut_$s"; mkdir -p "$wdir"; rm -f "$wdir"/*
  log="$(log_for "mutation:$s")"
  if ! create_db "$tpl" "$log"; then record "mutation:$s" FAIL "$log"; ANY_FAIL=1; return 1; fi
  for f in $pre; do
    if ! "${PSQL[@]}" -d "$tpl" -f "$REL_SQL/$f.sql" >>"$log" 2>&1; then
      echo "[harness] template $f failed" >>"$log"; record "mutation:$s" FAIL "$log"; ANY_FAIL=1; return 1
    fi
  done
  # محل‌ها: «شمارهٔ سطر<TAB>کلید»
  awk '/PERFORM (core\.raise_hk|[a-z_]+\.raise_error)\(/ {
         code = "dyn"; if (match($0, /raise_(hk|error)\(\047[A-Z0-9_]+\047/)) { code = substr($0, RSTART, RLENGTH - 1); sub(/^[^\047]*\047/, "", code) }
         n[code]++; print NR "\t" code "#" n[code]; next }
       match($0, /RAISE EXCEPTION \047HK_[A-Z0-9_]+/) {
         code = substr($0, RSTART + 17, RLENGTH - 17); if (code ~ /^HK_(ENCODING|PREREQ|MIG_PREREQ)$/) next;
         r[code]++; print NR "\t" code "!" r[code] }' "$SQL_DIR/$target.sql" > "$wdir/sites.tsv"
  if [[ ! -s "$wdir/sites.tsv" ]]; then
    echo "[harness] no mutation site in $target.sql: the patterns above do not know how this file raises errors" >>"$log"
    record "mutation:$s" FAIL "$log"; ANY_FAIL=1; return 1
  fi
  cat > "$wdir/worker.sh" <<'WORKER'
#!/usr/bin/env bash
# worker.sh <rel_sql_dir> <target> <test> <template_db> <workdir> <line> <key>
set -u
SQL="$1"; TGT="$2"; TST="$3"; TPL="$4"; W="$5"; L="$6"; K="$7"; D="${TPL}_${L}"
# pg_catalog.concat هر آرگومانی را می‌پذیرد و برای هر نقشی اجراپذیر است، پس جهش هیچ خطای تازه‌ای نمی‌سازد که «کشته» شمرده شود
awk -v L="$L" 'NR == L { sub(/PERFORM (core\.raise_hk|[a-z_]+\.raise_error)\(/, "PERFORM pg_catalog.concat(") || sub(/RAISE EXCEPTION/, "RAISE DEBUG") } { print }' "$SQL/$TGT.sql" > "$W/m$L.sql"
if cmp -s "$SQL/$TGT.sql" "$W/m$L.sql"; then echo "$K $L ERROR"; exit 0; fi
psql -X -q -d postgres -c "DROP DATABASE IF EXISTS \"$D\" WITH (FORCE)" >/dev/null 2>&1
if ! psql -X -q -d postgres -c "CREATE DATABASE \"$D\" TEMPLATE \"$TPL\"" >"$W/create_$L.err" 2>&1; then echo "$K $L ERROR"; exit 0; fi
if ! psql -X -q -v ON_ERROR_STOP=1 -d "$D" -f "$W/m$L.sql" -c ANALYZE >/dev/null 2>"$W/apply_$L.err"; then RES=BROKEN
elif psql -X -q -v ON_ERROR_STOP=1 -d "$D" -f "$SQL/tests/$TST.sql" >"$W/test_$L.log" 2>&1 \
     && grep -q "TESTS PASSED" "$W/test_$L.log" && ! grep -q "TEST FAILED" "$W/test_$L.log"; then RES=SURVIVED
else RES=KILLED; fi
psql -X -q -d postgres -c "DROP DATABASE IF EXISTS \"$D\" WITH (FORCE)" >/dev/null 2>&1
if [[ "$RES" == KILLED ]]; then rm -f "$W/m$L.sql" "$W/test_$L.log" "$W/apply_$L.err" "$W/create_$L.err"; fi
echo "$K $L $RES"
WORKER
  chmod +x "$wdir/worker.sh"
  : > "$wdir/results.txt"
  tr '\t' ' ' < "$wdir/sites.tsv" \
    | xargs -P "$MUTATION_JOBS" -L 1 "$wdir/worker.sh" "$REL_SQL" "$target" "${TEST[$s]}" "$tpl" "$wdir" \
    >> "$wdir/results.txt" 2>>"$log" || rc=$?
  psql -X -q -d postgres -c "DROP DATABASE IF EXISTS \"$tpl\" WITH (FORCE)" >/dev/null 2>&1 || true
  n_all=$(wc -l < "$wdir/sites.tsv"); n_k=$(grep -c ' KILLED$' "$wdir/results.txt" || true)
  n_s=$(grep -c ' SURVIVED$' "$wdir/results.txt" || true); n_b=$(grep -Ec ' (BROKEN|ERROR)$' "$wdir/results.txt" || true)
  {
    echo "== mutation:$s target=$target.sql sites=$n_all killed=$n_k survived=$n_s broken/error=$n_b results=$(wc -l < "$wdir/results.txt")"
    sort "$wdir/results.txt" | grep -v ' KILLED$' || true
  } >>"$log"
  [[ "$(wc -l < "$wdir/results.txt")" -ne "$n_all" ]] && { echo "[harness] missing mutant results" >>"$log"; bad=$((bad+1)); }
  while read -r key line res; do
    [[ "$res" == KILLED ]] && continue
    allowed=0
    if [[ "$res" == SURVIVED ]]; then
      for a in "${MUT_ALLOW[@]+"${MUT_ALLOW[@]}"}"; do
        [[ "$a" == "$s|$key|"* ]] && allowed=1 && break
      done
    fi
    if [[ $allowed -eq 1 ]]; then echo "ALLOWED SURVIVOR: $key (line $line)" >>"$log"
    else echo "NOT ALLOWED: $key (line $line) $res" >>"$log"; bad=$((bad+1)); fi
  done < "$wdir/results.txt"
  echo "[harness] mutation findings not on allowlist: $bad" >>"$log"
  if [[ $bad -eq 0 && $rc -eq 0 ]]; then record "mutation:$s" PASS "$log"; return 0; fi
  record "mutation:$s" FAIL "$log"; ANY_FAIL=1; return 1
}

# ---------- انتخاب گام‌ها ----------
declare -A WANT
declare -a WANT_MUT=()
if [[ $# -eq 0 ]]; then
  for s in "${SECTIONS[@]}" integrated order2 idempotency; do WANT[$s]=1; done
else
  for a in "$@"; do
    case "$a" in
      core|ledger|masterdata|commerce|treasury_pos|compliance|migration|platform|assistant|integrated|order2) WANT[$a]=1 ;;
      reports) [[ -n "${CHAIN[reports]:-}" ]] || { echo "no 55_reports.sql yet (RV-X3-06)" >&2; exit 2; }; WANT[$a]=1 ;;
      idempotency) WANT[integrated]=1; WANT[idempotency]=1 ;;
      mutation) WANT_MUT+=("${MUT_SECTIONS[@]}") ;;
      mutation:*)
        m="${a#mutation:}"
        if [[ -z "${TEST[$m]:-}" || "$m" == platform ]]; then echo "unknown mutation section: $m" >&2; exit 2; fi
        WANT_MUT+=("$m") ;;
      *) echo "unknown step: $a" >&2; exit 2 ;;
    esac
  done
fi

psql -X -q -d postgres -c "SELECT 1" >/dev/null || { echo "cannot connect to $PGHOST:$PGPORT as $PGUSER" >&2; exit 2; }

# ---------- (a) هر بخش جدا ----------
for s in "${SECTIONS[@]}"; do
  [[ -n "${WANT[$s]:-}" ]] || continue
  db="${DBP}_${s}"
  echo ">> section $s → $db"
  if ! create_db "$db" "$(log_for "$s:createdb")"; then record "$s:createdb" FAIL "$(log_for "$s:createdb")"; ANY_FAIL=1; continue; fi
  if apply_chain "$db" "${CHAIN[$s]}" "$s"; then
    run_test "$db" "${TEST[$s]}" "$s:test" || true
    if [[ "$s" == "platform" ]]; then
      apply_file "$db" 70_platform "platform:reapply(idempotency)" || true
    fi
  else
    skip "$s:test"
  fi
done

# ---------- (b) + (d) پایگاه یکپارچه ----------
if [[ -n "${WANT[integrated]:-}" ]]; then
  db="${DBP}_all"
  echo ">> integrated → $db"
  if create_db "$db" "$(log_for "all:createdb")"; then
    if apply_chain "$db" "$DATA_PLANE_ORDER1" "all"; then
      lint_db "$db" "all:security_lint" || true
      if [[ "$INTEGRATED_TESTS" == "1" ]]; then
        for s in "${SECTIONS[@]}"; do
          [[ "$s" == platform ]] && continue
          c="${DBP}_all_t_${s}"
          if clone_db "$db" "$c" "$(log_for "all+test:$s:clone")"; then
            run_test "$c" "${TEST[$s]}" "all+test:$s" || true
          else record "all+test:$s" FAIL "$(log_for "all+test:$s:clone")"; ANY_FAIL=1; fi
        done
      fi
      if [[ -f "$SQL_DIR/tests/99_integration_test.sql" ]]; then
        run_test "$db" 99_integration_test "all:99_integration_test" || true
      fi
      if [[ -n "${WANT[idempotency]:-}" ]]; then
        echo ">> idempotency (re-apply on $db)"
        for f in $DATA_PLANE_ORDER1; do apply_file "$db" "$f" "idem:$f" || true; done
        lint_db "$db" "idem:security_lint" || true
      fi
    fi
  else
    record "all:createdb" FAIL "$(log_for "all:createdb")"; ANY_FAIL=1
  fi
fi

# ---------- (c) ترتیب دوم ----------
if [[ -n "${WANT[order2]:-}" ]]; then
  db="${DBP}_all2"
  echo ">> order2 → $db"
  if create_db "$db" "$(log_for "order2:createdb")"; then
    if apply_chain "$db" "$DATA_PLANE_ORDER2" "order2"; then
      lint_db "$db" "order2:security_lint" || true
    fi
  else
    record "order2:createdb" FAIL "$(log_for "order2:createdb")"; ANY_FAIL=1
  fi
fi

# ---------- (f) جهش نگهبان (فقط با درخواست صریح) ----------
for s in "${WANT_MUT[@]+"${WANT_MUT[@]}"}"; do
  echo ">> mutation $s (jobs=$MUTATION_JOBS)"
  mutation_section "$s" || true
done

# ---------- (e) گزارش ----------
echo
printf '%-44s %-6s %s\n' "STEP" "RESULT" "LOG"
printf '%-44s %-6s %s\n' "----" "------" "---"
for i in "${!R_NAME[@]}"; do
  printf '%-44s %-6s %s\n' "${R_NAME[$i]}" "${R_STATUS[$i]}" "${R_LOG[$i]}"
done
npass=0; nfail=0; nskip=0
for st in "${R_STATUS[@]}"; do
  case "$st" in PASS) npass=$((npass+1));; FAIL) nfail=$((nfail+1));; SKIP) nskip=$((nskip+1));; esac
done
echo
echo "PASS=$npass FAIL=$nfail SKIP=$nskip  (logs: $LOG_DIR)"
# خلاصهٔ شکست آزمون یکپارچه (هر بررسی با شناسهٔ یافته و مسئول؛ جدول کامل در لاگ همان گام)
for i in "${!R_NAME[@]}"; do
  if [[ "${R_NAME[$i]}" == "all:99_integration_test" && "${R_STATUS[$i]}" == "FAIL" ]]; then
    echo
    grep -o 'TEST FAILED: .*' "${R_LOG[$i]}" | head -1 | sed -e 's/ failed: / failed:\n  - /' -e 's/; /\n  - /g'
  fi
done

if [[ "$KEEP_DBS" != "1" ]]; then
  for db in "${CREATED_DBS[@]+"${CREATED_DBS[@]}"}"; do
    psql -X -q -d postgres -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" >/dev/null 2>&1 || true
  done
else
  echo "KEEP_DBS=1: kept ${CREATED_DBS[*]+"${CREATED_DBS[*]}"}"
fi

if [[ $ANY_FAIL -ne 0 || $nskip -ne 0 ]]; then exit 1; fi
exit 0
