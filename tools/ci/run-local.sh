#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — اجرای محلی همهٔ jobهای CI (۰۱ §۵-۱۶ «اجرای محلی»؛ ADR 0008)
#
# تنها فرمان بازبین‌ها و تنها منطق CI: workflowهای Forgejo و GitHub هر job را با همین اسکریپت اجرا می‌کنند
# (`tools/ci/run-local.sh --ci <job>`)، پس نتیجهٔ محلی و CI یکی است. jobها به ترتیب اجرا می‌شوند، خروجی هر job در
# out/ci/logs/<job>.log است و در پایان جدول PASS/FAIL/SKIP چاپ می‌شود؛ هر FAIL کد خروج ۱ می‌دهد.
#
# استفاده:
#   tools/ci/run-local.sh                      همهٔ jobها (بی جهش)؛ SQL روی snapshot از HEAD
#   tools/ci/run-local.sh backend sql-harness  فقط این jobها یا گروه‌ها
#   tools/ci/run-local.sh --mutation           به‌اضافهٔ جهش نگهبان (core، ledger، treasury_pos و commerce)
#   tools/ci/run-local.sh --list               فهرست jobها
# گزینه‌ها:
#   --sql-ref REF     snapshot فایل‌های SQL طراحی (و deploy/ci) از این commit (پیش‌فرض HEAD)
#   --sql-in-place    هارنس و آزمون‌ها روی docs/design/sql درخت کاری، بی snapshot
#   --mutation        job «sql-mutation» را هم اجرا کن (در اجرای بی‌آرگومان)
#   --offline         هیچ دسترسی شبکه: UV_OFFLINE=1 و pnpm --offline (از cache گرم)
#   --db-prefix P     پیشوند همهٔ پایگاه‌های آزمون (پیش‌فرض hkci_ یا HK_CI_DB_PREFIX)
#   --fail-fast       با اولین FAIL بایست
#   --ci              حالت CI: ابزار نبود = FAIL (نه SKIP)، HYPOTHESIS_PROFILE=ci، خلاصه در GITHUB_STEP_SUMMARY
#   --keep-dbs        پایگاه‌های ساخته‌شده حذف نشوند (اشکال‌زدایی)
# محیط: PGHOST PGPORT PGUSER PGPASSWORD (پیش‌فرض localhost:5433، postgres)، HK_CI_OUT (پیش‌فرض out/ci)،
#       HK_CI_TOOLS_DIR (ابزارهای tools/ci/install-tools.sh)، HK_OSV_DB_DIR (پایگاه OSV آفلاین)، MUTATION_JOBS،
#       HK_MUTATION_SECTIONS (پیش‌فرض «mutation»؛ مثلاً «mutation:masterdata mutation:compliance»؛ nightly هر بخش را جدا).
# =====================================================================
# jobها با نام (job_<name>) غیرمستقیم فراخوانده می‌شوند
# shellcheck disable=SC2317
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

ALL_JOBS=(lock-check offline-build secrets ci-self sql-harness sql-mutation lint-py type-py arch-py migrations-lint
          test-py openapi api-contract uplink-catalog lint-fe type-fe unit-fe build-fe e2e lighthouse license vuln-scan)
declare -A JOB_GROUPS=(
  [backend]="lint-py type-py arch-py migrations-lint test-py openapi api-contract uplink-catalog"
  [frontend]="lint-fe type-fe unit-fe build-fe e2e"
  [sql]="sql-harness sql-mutation"
  [supply-chain]="lock-check offline-build secrets license vuln-scan"
)
declare -A DESC=(
  [lock-check]="uv lock --check, pnpm install --frozen-lockfile, versions.lock.toml parity"
  [offline-build]="fresh venvs + pnpm workspace from warm caches with the network blocked; web build"
  [secrets]="gitleaks: git history + working tree (tracked and unignored files)"
  [ci-self]="deploy/ci python (ruff, mypy, pytest), actionlint on workflows, bash -n"
  [sql-harness]="docs/design/sql/run_all.sh (78 steps) on the SQL snapshot"
  [sql-mutation]="run_all.sh mutation (core + ledger + treasury_pos + commerce guard mutants)"
  [lint-py]="ruff check + ruff format --check (backend)"
  [type-py]="mypy --strict (backend)"
  [arch-py]="lint-imports, hk lint arch|modules|errors|gucs|routes|events, generated files up to date, INV coverage report"
  [migrations-lint]="hk migrations lint + squawk on the offline SQL of every revision after the baseline"
  [test-py]="pytest: unit tests with -n auto, DB tests on PostgreSQL 18 with 3 workers, then the serial ones (HYPOTHESIS_PROFILE=ci)"
  [openapi]="hk openapi export --check, then breaking changes since the last release tag (oasdiff)"
  [api-contract]="schemathesis on the running API with PostgreSQL 18 and 3 workers: every operation against its OpenAPI document"
  [uplink-catalog]="uplink event names: cell subscriptions against the catalogue of the control plane (both databases)"
  [lint-fe]="pnpm -r lint (eslint + prettier --check)"
  [type-fe]="pnpm -r typecheck (vue-tsc / tsc)"
  [unit-fe]="pnpm -r test (vitest + coverage; SQL parity on PostgreSQL)"
  [build-fe]="pnpm -r build (incl. Chromium 88 scan) + size-limit budgets"
  [e2e]="Playwright + axe (fa-IR, RTL, CSP, offline POS); the web app on a live installation (PostgreSQL 18, API, worker)"
  [lighthouse]="Lighthouse CI + INP of the web app on a live installation (LCP, CLS and INP budgets)"
  [license]="SBOM (CycloneDX 1.6) + license gate (license-policy.toml)"
  [vuln-scan]="osv-scanner on lockfiles + vuln-waivers.toml"
)

SQL_REF="HEAD"; SQL_IN_PLACE=0; WITH_MUTATION=0; OFFLINE=0; FAIL_FAST=0; CI_MODE=0; KEEP_DBS=0
DB_PREFIX="${HK_CI_DB_PREFIX:-hkci_}"
REQUESTED=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --sql-ref) SQL_REF="$2"; shift ;;
    --sql-in-place) SQL_IN_PLACE=1 ;;
    --mutation) WITH_MUTATION=1 ;;
    --offline) OFFLINE=1 ;;
    --db-prefix) DB_PREFIX="$2"; shift ;;
    --fail-fast) FAIL_FAST=1 ;;
    --ci) CI_MODE=1 ;;
    --keep-dbs) KEEP_DBS=1 ;;
    --list)
      for j in "${ALL_JOBS[@]}"; do printf '%-16s %s\n' "$j" "${DESC[$j]}"; done
      for g in "${!JOB_GROUPS[@]}"; do printf '%-16s = %s\n' "$g" "${JOB_GROUPS[$g]}"; done
      exit 0 ;;
    -h|--help) sed -n '2,27p' "$0"; exit 0 ;;
    -*) echo "run-local: unknown option $1" >&2; exit 2 ;;
    *) REQUESTED+=("$1") ;;
  esac
  shift
done
[[ "$DB_PREFIX" =~ ^[a-z][a-z0-9_]*_$ ]] || { echo "run-local: --db-prefix must look like 'abc_'" >&2; exit 2; }

JOBS=()
if [[ ${#REQUESTED[@]} -eq 0 ]]; then
  for j in "${ALL_JOBS[@]}"; do
    [[ "$j" == sql-mutation && $WITH_MUTATION -eq 0 ]] && continue
    JOBS+=("$j")
  done
else
  for r in "${REQUESTED[@]}"; do
    if [[ -n "${JOB_GROUPS[$r]:-}" ]]; then
      for j in ${JOB_GROUPS[$r]}; do
        [[ "$r" == sql && "$j" == sql-mutation && $WITH_MUTATION -eq 0 ]] && continue
        JOBS+=("$j")
      done
    elif [[ -n "${DESC[$r]:-}" ]]; then JOBS+=("$r")
    else echo "run-local: unknown job or group '$r' (see --list)" >&2; exit 2; fi
  done
fi

# ---------------------------------------------------------------- محیط مشترک
OUT="${HK_CI_OUT:-$ROOT/out/ci}"
mkdir -p "$OUT/logs"
OUT="$(cd "$OUT" && pwd)"
TOOLS_BIN="${HK_CI_TOOLS_DIR:-$HOME/.cache/hk-ci-tools}/bin"
export PATH="$TOOLS_BIN:$PATH"
: "${PGHOST:=localhost}"; : "${PGPORT:=5433}"; : "${PGUSER:=postgres}"; : "${PGPASSWORD:=postgres}"
export PGHOST PGPORT PGUSER PGPASSWORD
export HK_TEST_PG_DSN="${HK_TEST_PG_DSN:-postgresql://${PGUSER}:${PGPASSWORD}@${PGHOST}:${PGPORT}/postgres}"
export HYPOTHESIS_PROFILE="${HYPOTHESIS_PROFILE:-ci}"
export PYTHONDONTWRITEBYTECODE=1
if [[ $OFFLINE -eq 1 ]]; then export UV_OFFLINE=1; PNPM_NET=(--offline); else PNPM_NET=(); fi
[[ $CI_MODE -eq 1 ]] && export CI="${CI:-true}"
# حالت میرور: محیط‌ها را ensure_py می‌سازد و `uv run` نباید از نشانی‌های قفل دوباره نصب کند
[[ "${HK_UV_MIRROR:-0}" == 1 ]] && export UV_NO_SYNC=1
SNAP_DIR=""

log() { printf '%s\n' "$*"; }
run() { printf '+ %s\n' "$*"; "$@"; }
have() { command -v "$1" >/dev/null 2>&1; }
skip_or_fail() {  # پیام؛ در CI نبود ابزار شکست است
  log "MISSING: $*"
  if [[ $CI_MODE -eq 1 ]]; then return 1; fi
  return 77
}
pg_ready() { psql -X -q -d postgres -c 'SELECT 1' >/dev/null 2>&1; }
need_pg() {
  have psql || { log "psql not found (install postgresql-client-18)"; return 1; }
  pg_ready || { log "cannot connect to PostgreSQL at $PGHOST:$PGPORT as $PGUSER (local: pg_ctlcluster 18 hk start)"; return 1; }
}

# snapshot فایل‌های SQL و deploy/ci از یک commit (آزمون یکپارچه فهرست‌های deploy/ci را نسبت به ریشه می‌خواند و آزمون
# رجیستری GUC جدول ۰۲ را کنار همان SQL)؛
# یک بار پیش از jobها ساخته می‌شود تا ویرایش هم‌زمان docs/design/sql در درخت کاری نتیجه را خراب نکند.
make_snapshot() {
  SNAP_DIR="$OUT/sql-snapshot"
  rm -rf "$SNAP_DIR"; mkdir -p "$SNAP_DIR"
  git -C "$ROOT" archive "$SQL_REF" docs/design/sql docs/design/02-core-platform.md deploy/ci | tar -x -C "$SNAP_DIR" || return 1
  git -C "$ROOT" rev-parse "$SQL_REF" > "$SNAP_DIR/REF"
}
sql_root() {
  if [[ $SQL_IN_PLACE -eq 1 ]]; then echo "$ROOT"; return 0; fi
  [[ -n "$SNAP_DIR" && -d "$SNAP_DIR/docs/design/sql" ]] || { log "SQL snapshot missing"; return 1; }
  echo "$SNAP_DIR"
}

drop_prefixed_dbs() {  # فقط پایگاه‌های همین پیشوند
  local like="${1//_/\\_}%"
  psql -X -At -d postgres -v ON_ERROR_STOP=1 -c \
    "SELECT format('DROP DATABASE IF EXISTS %I WITH (FORCE);', datname) FROM pg_database WHERE datname LIKE '$like'" \
    | psql -X -q -d postgres >/dev/null 2>&1 || true
}

# ---------------------------------------------------------------- jobها
# محیط Python یک پروژهٔ uv. پیش‌فرض: `uv sync --frozen` (اینترنت، یا cache گرم با --offline). حالت میرور
# (HK_UV_MIRROR=1؛ Forgejo با devpi): uv.lock نشانی files.pythonhosted.org را پین کرده و `sync --frozen` همان را
# می‌خواهد، پس از قفل خروجی requirements با hash گرفته و با `uv pip sync --require-hashes` از UV_DEFAULT_INDEX نصب
# می‌شود (ADR 0008 §۳).
py_install() {  # <project-dir> <venv> [--package]
  local p="$1" venv="$2"
  if [[ "${HK_UV_MIRROR:-0}" != 1 ]]; then
    run env UV_PROJECT_ENVIRONMENT="$venv" uv sync --frozen --project "$p" --quiet; return
  fi
  local req; req="$(mktemp)"
  run uv export --project "$p" --frozen --format requirements-txt --no-emit-project --quiet -o "$req"
  [[ -x "$venv/bin/python" ]] || run uv venv --quiet "$venv"
  run uv pip sync --python "$venv/bin/python" --require-hashes "$req"
  [[ "${3:-}" != --package ]] || run uv pip install --python "$venv/bin/python" --no-deps -e "$p"
  rm -f "$req"
}
# مسیر venv مطلق است: uv مسیر نسبی UV_PROJECT_ENVIRONMENT را نسبت به پوشهٔ پروژه حل می‌کند
ensure_py() { py_install "$1" "$ROOT/$1/.venv" "${2:-}"; }  # <project-dir> [--package]

job_lock-check() {
  # بررسی سازگاری قفل بی شبکه (مسیر سریع uv؛ قفل ناهم‌خوان با pyproject شکست می‌خورد) و مستقل از میرور
  run env -u UV_DEFAULT_INDEX -u UV_INDEX_URL uv lock --check --offline --project backend ||
    { log "backend/uv.lock is stale: run 'uv lock' in backend/"; return 1; }
  run env -u UV_DEFAULT_INDEX -u UV_INDEX_URL uv lock --check --offline --project deploy/ci ||
    { log "deploy/ci/uv.lock is stale: run 'uv lock' in deploy/ci/"; return 1; }
  ensure_py backend --package
  ensure_py deploy/ci
  run pnpm --dir frontend install --frozen-lockfile "${PNPM_NET[@]}"
  run uv run --project deploy/ci --frozen --no-dev python deploy/ci/lock_check.py
}

job_secrets() {
  have gitleaks || { skip_or_fail "gitleaks (tools/ci/install-tools.sh gitleaks)"; return; }
  run gitleaks version
  # تاریخچهٔ commitشده (CI: checkout با fetch-depth 0)
  run gitleaks git --config .gitleaks.toml --redact --no-banner --ignore-gitleaks-allow --exit-code 1 \
    --report-format json --report-path "$OUT/gitleaks-git.json" .
  # درخت کاری: فقط فایل‌های ردیابی‌شده و ردیابی‌نشدهٔ نادیده‌گرفته‌نشده (نه node_modules، cache یا خروجی build)
  local tree="$OUT/.gitleaks-tree"
  rm -rf "$tree"; mkdir -p "$tree"
  git ls-files -z --cached --others --exclude-standard | while IFS= read -r -d '' f; do
    if [[ -f "$f" && ! -L "$f" ]]; then printf '%s\0' "$f"; fi
  done | xargs -0 -r cp --parents -t "$tree"
  local rc=0
  (cd "$tree" && run gitleaks dir --config "$ROOT/.gitleaks.toml" --redact --no-banner --ignore-gitleaks-allow --exit-code 1 \
     --report-format json --report-path "$OUT/gitleaks-tree.json" .) || rc=$?
  rm -rf "$tree"
  return $rc
}

job_ci-self() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py deploy/ci
  run uv run --project deploy/ci --frozen ruff check deploy/ci
  run uv run --project deploy/ci --frozen ruff format --check deploy/ci
  (cd deploy/ci && run uv run --frozen mypy)
  # در CI نبود gitleaks برای آزمون پیکربندی‌اش شکست است، نه skip
  (cd deploy/ci && HK_CI_REQUIRE_TOOLS="$CI_MODE" run uv run --frozen pytest -q)
  local f scripts=(tools/ci/*.sh tools/spikes/*.sh deploy/ci/*.sh deploy/mirrors/*/*.sh)
  for f in "${scripts[@]}" docs/design/sql/run_all.sh; do run bash -n "$f" || return 1; done
  if have shellcheck; then
    run shellcheck -S warning -x "${scripts[@]}"
  else
    skip_or_fail "shellcheck (apt-get install shellcheck)"; return
  fi
  if have actionlint; then
    run actionlint -no-color .github/workflows/*.yml .forgejo/workflows/*.yml
  else
    skip_or_fail "actionlint (tools/ci/install-tools.sh actionlint)"; return
  fi
}

job_sql-harness() {
  need_pg || return 1
  local root; root="$(sql_root)" || return 1
  log "SQL root: $root (ref $(cat "$root/REF" 2>/dev/null || echo working-tree))"
  (cd "$root" && PREFIX="${DB_PREFIX}sql_" LOG_ROOT="$OUT/harness" KEEP_DBS="$KEEP_DBS" \
     run bash docs/design/sql/run_all.sh)
}

job_sql-mutation() {
  need_pg || return 1
  local root; root="$(sql_root)" || return 1
  log "SQL root: $root"
  # پیش‌فرض: «mutation» = core، ledger، treasury_pos و commerce (MUT_SECTIONS هارنس)؛ nightly بخش‌های دیگر را با HK_MUTATION_SECTIONS می‌دهد
  local -a sections
  read -r -a sections <<< "${HK_MUTATION_SECTIONS:-mutation}"
  (cd "$root" && PREFIX="${DB_PREFIX}mut_" LOG_ROOT="$OUT/harness" MUTATION_JOBS="${MUTATION_JOBS:-4}" \
     run bash docs/design/sql/run_all.sh "${sections[@]}")
}

job_lint-py() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  (cd backend && run uv run --frozen ruff check && run uv run --frozen ruff format --check)
}

job_type-py() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  (cd backend && run uv run --frozen mypy)
}

job_arch-py() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  (cd backend && run uv run --frozen lint-imports && run uv run --frozen hk lint arch &&
    run uv run --frozen hk lint modules && run uv run --frozen hk lint errors &&
    run uv run --frozen hk lint gucs && run uv run --frozen hk lint routes && run uv run --frozen hk lint events &&
    run uv run --frozen hk codegen all --check)
  # پوشش قاعده‌های INV فقط گزارش است تا پایان فاز ۱: کد خروج ۰ حتی با قاعدهٔ بی آزمون
  (cd backend && run uv run --frozen hk lint invariants)
}

job_migrations-lint() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  have squawk || { skip_or_fail "squawk (tools/ci/install-tools.sh squawk-cli)"; return; }
  local sql="$OUT/migrations-sql" files
  rm -rf "$sql"; mkdir -p "$sql"
  (cd backend && run uv run --frozen hk migrations lint --sql-dir "$sql")
  shopt -s nullglob; files=("$sql"/*.sql); shopt -u nullglob
  # baseline نصب تازه است و قفل زنده ندارد؛ squawk فقط revisionهای پس از آن را می‌سنجد
  [[ ${#files[@]} -gt 0 ]] || { log "no revision after the baseline; nothing for squawk"; return 0; }
  run squawk --config deploy/ci/squawk.toml "${files[@]}"
}

# ورود توسعه‌ای نقش‌ها روی خوشه‌ای که هنوز آماده نیست: خوشهٔ غیرمحلی (service container در Forgejo) همیشه، و خوشهٔ محلی
# فقط وقتی نقش hk_app ندارد (خوشهٔ تازه؛ service container در GitHub روی localhost است و PgBouncer پیش از fixtureها
# با hk_app وصل می‌شود). روی خوشهٔ محلی آماده، fixtureها خودشان ALTER ROLE می‌کنند (backend/tests/support/database.py).
prepare_dev_roles() {
  local root="$1" db="${DB_PREFIX}roles"
  case "$PGHOST" in
    ""|localhost|127.0.0.1|::1|/*)
      [[ "$(psql -X -At -d postgres -c "SELECT count(*) FROM pg_roles WHERE rolname = 'hk_app'")" == 0 ]] || return 0
      log "new cluster without the hk roles: preparing dev logins (dev_roles.sql)" ;;
    *) log "non-local cluster $PGHOST: preparing dev logins (dev_roles.sql) — CI service containers only" ;;
  esac
  psql -X -q -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" \
    -c "CREATE DATABASE \"$db\" ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'" || return 1
  local rc=0 ctl="${DB_PREFIX}roles_ctl"
  psql -X -q -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"$ctl\" WITH (FORCE)" \
    -c "CREATE DATABASE \"$ctl\" ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'" || rc=$?
  # نقش‌های صفحهٔ داده (00_foundation) و صفحهٔ کنترل (70_platform، پایگاه جدا)، سپس رمز توسعه
  { psql -X -q -v ON_ERROR_STOP=1 -d "$db" -f "$root/docs/design/sql/00_foundation.sql" >/dev/null &&
    psql -X -q -v ON_ERROR_STOP=1 -d "$ctl" -f "$root/docs/design/sql/70_platform.sql" >/dev/null &&
    psql -X -q -v ON_ERROR_STOP=1 -v hk_dev_ok=1 -d "$db" -f "$root/docs/design/sql/dev_roles.sql" >/dev/null; } || rc=$?
  psql -X -q -d postgres -c "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" -c "DROP DATABASE IF EXISTS \"$ctl\" WITH (FORCE)" >/dev/null
  return $rc
}

# PgBouncer محلی در حالت transaction برای آزمون‌های R-07 (job «db-py[pgbouncer]» در ۰۱ §۵-۱۶)؛ همان
# deploy/postgres/pgbouncer.ini با نشانی خوشهٔ آزمون. بی باینری pgbouncer: در --ci شکست؛ محلی بقیهٔ آزمون‌ها اجرا و job
# با نتیجهٔ SKIP تمام می‌شود، نه PASS.
PGB_DIR=""
start_pgbouncer() {
  # چند اجرا روی یک ماشین (دو برش، دو کپی) درگاه مشترک ندارند: درگاه آزاد تصادفی زیر بازهٔ موقت هسته؛ اگر در همین فاصله
  # گرفته شد، یکی دیگر. HK_CI_PGBOUNCER_PORT درگاه ثابت می‌گذارد
  local fixed="${HK_CI_PGBOUNCER_PORT:-}" port rc attempt
  for attempt in 1 2 3 4 5; do
    port="${fixed:-$((20000 + RANDOM % 10000))}"; rc=0
    try_pgbouncer "$port" || rc=$?
    [[ $rc -eq 0 ]] && return 0
    [[ $rc -eq 2 && -z "$fixed" ]] || break
    log "port $port is in use (attempt $attempt); trying another one"
    stop_pgbouncer
  done
  log "pgbouncer does not answer on 127.0.0.1:$port"; cat "$PGB_DIR/pgbouncer.log" 2>/dev/null
  return 1
}
# کد ۲: درگاه در دست دیگری است
try_pgbouncer() {
  local port="$1"
  # با root، PgBouncer با کاربر postgres اجرا می‌شود و باید به پوشه دسترسی داشته باشد؛ پس /tmp، نه out/
  PGB_DIR="$(mktemp -d /tmp/hk-pgbouncer.XXXXXX)"; chmod 755 "$PGB_DIR"
  local dir="$PGB_DIR"
  { sed -e "s#^\* = host=postgres port=5432#* = host=${PGHOST} port=${PGPORT}#" \
      -e "s#^listen_addr = .*#listen_addr = 127.0.0.1#" -e "s#^listen_port = .*#listen_port = ${port}#" \
      -e "s#^auth_file = .*#auth_file = ${dir}/userlist.txt#" deploy/postgres/pgbouncer.ini > "$dir/pgbouncer.ini" &&
    printf 'pidfile = %s/pgbouncer.pid\nlogfile = %s/pgbouncer.log\n' "$dir" "$dir" >> "$dir/pgbouncer.ini" &&
    cp deploy/compose/pgbouncer/userlist.txt "$dir/userlist.txt"; } || return 1
  local as=()
  if [[ $(id -u) -eq 0 ]]; then chown -R postgres: "$dir" && as=(-u postgres); fi  # PgBouncer با root اجرا نمی‌شود
  pgbouncer -d "${as[@]}" "$dir/pgbouncer.ini" || return 1
  local i ready=0
  for i in $(seq 1 50); do
    # `-d` پیش از گرفتن درگاه برمی‌گردد؛ درگاه گرفته‌شده فقط در لاگ دیده می‌شود و پاسخ آن درگاه از PgBouncer ما نیست
    grep -qs 'cannot listen on .*in use' "$dir/pgbouncer.log" && return 2
    # رمز خود hk_app، نه PGPASSWORD ابرکاربر
    PGPASSWORD=hk_app psql -X -q -h 127.0.0.1 -p "$port" -U hk_app -d postgres -c 'SELECT 1' >/dev/null 2>&1 &&
      { ready=1; break; }
    sleep 0.2
  done
  grep -qs 'cannot listen on .*in use' "$dir/pgbouncer.log" && return 2
  [[ $ready -eq 1 ]] || return 1
  export HK_TEST_PGBOUNCER_DSN="postgresql://hk_app:hk_app@127.0.0.1:${port}/postgres"
  log "pgbouncer $(pgbouncer --version | head -1) on 127.0.0.1:$port (transaction mode)"
}
stop_pgbouncer() {
  [[ -n "$PGB_DIR" ]] || return 0
  [[ -f "$PGB_DIR/pgbouncer.pid" ]] && kill "$(cat "$PGB_DIR/pgbouncer.pid")" 2>/dev/null
  cp "$PGB_DIR/pgbouncer.log" "$OUT/logs/pgbouncer.log" 2>/dev/null || true
  rm -rf "$PGB_DIR"
}

job_test-py() {
  need_pg || return 1
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  local root; root="$(sql_root)" || return 1
  local missing="" no_valkey=""
  if ! have pgbouncer; then
    missing="pgbouncer (apt-get install pgbouncer): R-07 tests (marker pgbouncer) not run"
    [[ $CI_MODE -eq 0 ]] || { skip_or_fail "$missing"; return; }
    log "$missing; running the rest"
  fi
  if ! have valkey-server && ! have redis-server && [[ -z "${HK_TEST_VALKEY_URL:-}" ]]; then
    no_valkey="valkey-server (apt-get install valkey-server, or HK_TEST_VALKEY_URL): tests on a real Valkey not run"
    [[ $CI_MODE -eq 0 ]] || { skip_or_fail "$no_valkey"; return; }
    log "$no_valkey; running the rest"
  fi
  prepare_dev_roles "$root" || return 1
  if [[ -z "$missing" ]]; then
    PGPASSWORD=hk_app psql -X -q -h "$PGHOST" -p "$PGPORT" -U hk_app -d postgres -c 'SELECT 1' >/dev/null 2>&1 ||
      psql -X -q -d postgres -c "ALTER ROLE hk_app LOGIN PASSWORD 'hk_app'" >/dev/null 2>&1 || true
    start_pgbouncer || { stop_pgbouncer; return 1; }
    trap stop_pgbouncer EXIT
  fi
  local env_py=(HK_DESIGN_SQL_DIR="$root/docs/design/sql" HK_TEST_DB_PREFIX="${DB_PREFIX}py_")
  # بی پایگاه: موازی (unit-py)؛ پایگاه‌دار: چند کارگر، هر کدام با کپی خودش از یک الگوی مشترک، و پس از آن‌ها آزمون‌های
  # `serial` (نقش‌های خوشه، کل SQL طراحی، سنجش زمان) تنها (ADR 0008 §۱)
  # بخش بی‌پایگاه پوشش kernel را هم می‌سنجد: کمینه و دامنه در [tool.coverage] از backend/pyproject.toml (۰۱ §۵-۱۶)
  mkdir -p "$OUT/coverage" || return 1
  (cd backend && export COVERAGE_FILE="$OUT/coverage/kernel" && run uv run --frozen coverage erase &&
    run env "${env_py[@]}" uv run --frozen coverage run -m pytest -p no:cacheprovider -m "not db" -n auto &&
    run uv run --frozen coverage combine -q && run uv run --frozen coverage report)
  # آزمون‌های schemathesis و uplink در job خودشان اجرا می‌شوند، نه دو بار
  local db_tests=(env "${env_py[@]}" uv run --frozen pytest -p no:cacheprovider
    --ignore=tests/contract/test_schemathesis.py --ignore=tests/contract/test_uplink_event_catalog.py)
  local workers="${HK_CI_PYTEST_DB_WORKERS:-3}" failed=0
  if [[ "$workers" == 0 ]]; then
    (cd backend && run "${db_tests[@]}" -m db) || failed=1
  else
    (cd backend && run "${db_tests[@]}" -m "db and not serial" -n "$workers" --dist worksteal) || failed=1
    (cd backend && run "${db_tests[@]}" -m "db and serial") || failed=1
  fi
  [[ $failed -eq 0 ]] || return 1
  local note
  for note in "$missing" "$no_valkey"; do [[ -z "$note" ]] || skip_or_fail "$note" || true; done
  [[ -z "$missing$no_valkey" ]] || return 77
}

# قرارداد commitشده همان برنامه است و با انتشار پیش سازگار می‌ماند (۰۱ §۵-۲۲-۱؛ ADR 0012). خود دروازه با تغییرهای ناسازگار
# کاشته‌شده سنجیده می‌شود، چون پیش از نخستین tag انتشار چیزی برای مقایسه نیست.
job_openapi() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  (cd backend && run uv run --frozen hk openapi export --check) || return 1
  have oasdiff || { skip_or_fail "oasdiff (tools/ci/install-tools.sh oasdiff)"; return; }
  (cd backend && HK_CI_REQUIRE_TOOLS=1 run uv run --frozen pytest -p no:cacheprovider -q tests/contract/test_openapi_breaking.py &&
    run uv run --frozen hk openapi breaking)
}

job_api-contract() {
  need_pg || return 1
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  local root; root="$(sql_root)" || return 1
  prepare_dev_roles "$root" || return 1
  # همان کارگرهای test-py: هر کارگر پایگاه خودش را دارد. شمار مثال‌ها و seed (نمایهٔ ci) با اجرای یکی‌یکی یکی است
  local workers="${HK_CI_PYTEST_DB_WORKERS:-3}" parallel=()
  [[ "$workers" == 0 ]] || parallel=(-n "$workers" --dist worksteal)
  (cd backend && run env HK_DESIGN_SQL_DIR="$root/docs/design/sql" HK_TEST_DB_PREFIX="${DB_PREFIX}api_" \
     uv run --frozen pytest -p no:cacheprovider "${parallel[@]}" tests/contract/test_schemathesis.py)
}

# رویدادی که صفحهٔ کنترل نمی‌شناسد بی‌صدا نادیده گرفته می‌شود؛ پس دو پایگاه این‌جا با هم سنجیده می‌شوند (INV-OPS-17)
job_uplink-catalog() {
  need_pg || return 1
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py backend --package
  local root; root="$(sql_root)" || return 1
  prepare_dev_roles "$root" || return 1
  (cd backend && run env HK_DESIGN_SQL_DIR="$root/docs/design/sql" HK_TEST_DB_PREFIX="${DB_PREFIX}upl_" \
     uv run --frozen pytest -p no:cacheprovider tests/contract/test_uplink_event_catalog.py)
}

job_lint-fe() { run pnpm --dir frontend -r lint; }
job_type-fe() { run pnpm --dir frontend -r typecheck; }

job_unit-fe() {
  local env_db=() missing=""
  if pg_ready; then
    local root; root="$(sql_root)" || return 1
    env_db=(HK_DESIGN_SQL_DIR="$root/docs/design/sql" HK_TEST_DB_PREFIX="${DB_PREFIX}fe_")
  else
    missing="PostgreSQL at $PGHOST:$PGPORT: SQL parity test (packages/text) not run"
    [[ $CI_MODE -eq 0 ]] || { skip_or_fail "$missing"; return; }
    log "$missing; running the rest"
    unset HK_TEST_PG_DSN
  fi
  run env "${env_db[@]}" pnpm --dir frontend -r test
  if [[ -n "$missing" ]]; then skip_or_fail "$missing"; fi
}

# «&&» و نه تکیه بر set -e: bash در تابعی که درون شرط (||، &&، if) صدا زده شود set -e را خاموش می‌کند
job_build-fe() {
  run pnpm --dir frontend -r build && run pnpm --dir frontend size
}

# آزمون مرورگر روی نصب زنده: frontend/e2e/stack خودش پایگاه دادهٔ خالی می‌سازد، `hk migrate` می‌زند، نقش‌های خوشهٔ تازه را
# باز می‌کند، API و worker و scheduler همین درخت را بالا می‌آورد و در پایان همه را جمع می‌کند.
prepare_browser_tests() {
  need_pg || return 1
  ensure_py backend --package || return 1
  [[ -f frontend/apps/web/dist/index.html && -f frontend/apps/pos/dist/index.html ]] || job_build-fe
}

job_e2e() {
  prepare_browser_tests || return 1
  run env HK_E2E_DB_PREFIX="${DB_PREFIX}e2e_" pnpm --dir frontend e2e
}

job_lighthouse() {
  prepare_browser_tests || return 1
  run env HK_E2E_DB_PREFIX="${DB_PREFIX}lh_" pnpm --dir frontend lighthouse
}

job_license() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py deploy/ci
  local sbom="$OUT/sbom"
  local net=(); [[ $OFFLINE -eq 1 ]] && net=(--offline)
  run bash deploy/ci/sbom.sh --out "$sbom" "${net[@]}" || return 1
  run uv run --project deploy/ci --frozen --no-dev python deploy/ci/license_gate.py \
    --policy deploy/ci/license-policy.toml --report "$OUT/license-report.json" --summary "$OUT/license-summary.md" \
    "$sbom/backend-image.cdx.json" "$sbom/web-assets.cdx.json" "$sbom/backend-dev.cdx.json" \
    "$sbom/frontend-build.cdx.json" "$sbom/ci-tools.cdx.json"
}

job_vuln-scan() {
  [[ "${HK_UV_MIRROR:-0}" == 1 ]] && ensure_py deploy/ci
  run uv run --project deploy/ci --frozen --no-dev python deploy/ci/vuln_gate.py --waivers deploy/ci/vuln-waivers.toml \
    --check-waivers-only || return 1
  have osv-scanner || { skip_or_fail "osv-scanner (tools/ci/install-tools.sh osv-scanner)"; return; }
  local mode=()
  if [[ -n "${HK_OSV_DB_DIR:-}" ]]; then
    export OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY="$HK_OSV_DB_DIR"
    mode=(--offline-vulnerabilities)
  elif [[ $OFFLINE -eq 1 ]]; then
    skip_or_fail "offline vulnerability DB (set HK_OSV_DB_DIR to the OSV mirror copy)"; return
  fi
  # کد خروج osv-scanner با یافته ۱ است؛ داوری با vuln_gate.py
  local rc=0
  run osv-scanner scan source "${mode[@]}" --format json --output-file "$OUT/osv.json" \
    -L backend/uv.lock -L deploy/ci/uv.lock -L frontend/pnpm-lock.yaml || rc=$?
  [[ $rc -le 1 && -s "$OUT/osv.json" ]] || { log "osv-scanner failed (exit $rc)"; return 1; }
  run uv run --project deploy/ci --frozen --no-dev python deploy/ci/vuln_gate.py --waivers deploy/ci/vuln-waivers.toml \
    --summary "$OUT/vuln-summary.md" "$OUT/osv.json"
}

# معیار خروج فاز ۰: build آفلاین از cache گرم. شبکه با پروکسی مرده و registry بی‌پاسخ بسته می‌شود؛ venvها و یک کپی تازهٔ
# فضای کاری pnpm (بی node_modules) فقط از cache uv و store pnpm ساخته می‌شوند و build وب و آزمون بی‌پایگاه اجرا می‌شود.
job_offline-build() {
  local work="$OUT/offline-build"
  rm -rf "$work"; mkdir -p "$work"
  # شبکه بسته: پروکسی مرده و registry بی‌پاسخ؛ uv فقط از cache (در حالت میرور: cache پاسخ‌های همان میرور)
  export HTTPS_PROXY=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 \
         http_proxy=http://127.0.0.1:9 npm_config_registry=http://127.0.0.1:9/ UV_OFFLINE=1
  py_install backend "$work/venv-backend" --package
  py_install deploy/ci "$work/venv-ci"
  (cd backend && run "$work/venv-backend/bin/python" -m pytest -q -p no:cacheprovider -m "not db" tests/unit)
  # همان چیدمان مخزن: بردارهای طلایی از docs/design/sql/tests و testdata (پیوندهایش دنبال می‌شوند) خوانده می‌شوند
  mkdir -p "$work/repo/frontend" "$work/repo/docs/design/sql/tests"
  (cd frontend && tar --exclude=node_modules --exclude=dist --exclude=dist-modern --exclude=test-results \
     --exclude=coverage -cf - .) | tar -xf - -C "$work/repo/frontend"
  cp docs/design/sql/tests/*.json "$work/repo/docs/design/sql/tests/"
  cp -rL testdata "$work/repo/testdata"
  (cd "$work/repo/frontend" && run pnpm install --frozen-lockfile --offline &&
     run pnpm --filter @hk/web build && run pnpm --filter @hk/money test)
  rm -rf "$work"
}

# ---------------------------------------------------------------- اجرا و گزارش
main() {
declare -a R_JOB=() R_STATUS=() R_SECS=() R_LOG=()
any_fail=0
printf 'run-local: %d job(s): %s\n' "${#JOBS[@]}" "${JOBS[*]}"
printf 'run-local: PostgreSQL %s:%s, db prefix %s, SQL %s, logs %s\n' "$PGHOST" "$PGPORT" "$DB_PREFIX" \
  "$([[ $SQL_IN_PLACE -eq 1 ]] && echo 'in place' || echo "snapshot of $SQL_REF")" "$OUT/logs"
SNAP_ERR=0
if [[ $SQL_IN_PLACE -eq 0 ]]; then
  for j in "${JOBS[@]}"; do
    case "$j" in sql-harness|sql-mutation|test-py|api-contract|uplink-catalog|unit-fe) make_snapshot || SNAP_ERR=1; break ;; esac
  done
  [[ $SNAP_ERR -eq 0 ]] || echo "run-local: cannot snapshot $SQL_REF (git archive failed)" >&2
fi
for job in "${JOBS[@]}"; do
  logf="$OUT/logs/$job.log"
  printf '\n=== %-16s %s\n' "$job" "${DESC[$job]}"
  start=$SECONDS
  # هر job در subshell با set -e: اولین فرمان ناموفق job را می‌شکند (77 = SKIP)
  ( set -eo pipefail; "job_$job" ) >"$logf" 2>&1
  rc=$?
  secs=$((SECONDS - start))
  case $rc in
    0) status=PASS ;;
    77) status=SKIP ;;
    *) status=FAIL; any_fail=1 ;;
  esac
  printf '    %s in %ss (log: %s)\n' "$status" "$secs" "$logf"
  if [[ $status == FAIL ]]; then
    # نام آزمون شکست‌خورده شاید بالاتر از ۲۵ خط پایانی باشد: test-py پس از دور موازی، آزمون‌های serial را هم می‌زند
    grep -E '^(FAILED|ERROR) ' "$logf" | head -n 40 | cut -c1-300 | sed 's/^/    ! /' || true
    tail -n 25 "$logf" | sed 's/^/    | /'
  fi
  if [[ $status == SKIP ]]; then grep '^MISSING:' "$logf" | sed 's/^/    | /'; fi
  R_JOB+=("$job"); R_STATUS+=("$status"); R_SECS+=("$secs"); R_LOG+=("$logf")
  [[ $any_fail -eq 1 && $FAIL_FAST -eq 1 ]] && break
done

# فقط پایگاه‌های jobهای همین اجرا (اجرای هم‌زمان دیگری با همان پیشوند و job دیگر دست نمی‌خورد)
if [[ $KEEP_DBS -eq 0 ]] && have psql && pg_ready; then
  for job in "${R_JOB[@]}"; do
    case "$job" in
      sql-harness) drop_prefixed_dbs "${DB_PREFIX}sql_" ;;
      sql-mutation) drop_prefixed_dbs "${DB_PREFIX}mut_" ;;
      test-py) drop_prefixed_dbs "${DB_PREFIX}py_"; drop_prefixed_dbs "${DB_PREFIX}roles" ;;
      api-contract) drop_prefixed_dbs "${DB_PREFIX}api_"; drop_prefixed_dbs "${DB_PREFIX}roles" ;;
      uplink-catalog) drop_prefixed_dbs "${DB_PREFIX}upl_"; drop_prefixed_dbs "${DB_PREFIX}roles" ;;
      unit-fe) drop_prefixed_dbs "${DB_PREFIX}fe_" ;;
      e2e) drop_prefixed_dbs "${DB_PREFIX}e2e_" ;;
      lighthouse) drop_prefixed_dbs "${DB_PREFIX}lh_" ;;
    esac
  done
fi

{
  echo
  printf '%-16s %-6s %8s  %s\n' JOB RESULT SECONDS LOG
  printf '%-16s %-6s %8s  %s\n' --- ------ ------- ---
  for i in "${!R_JOB[@]}"; do
    printf '%-16s %-6s %8s  %s\n' "${R_JOB[$i]}" "${R_STATUS[$i]}" "${R_SECS[$i]}" "${R_LOG[$i]#"$ROOT/"}"
  done
} | tee "$OUT/summary.txt"
npass=0; nfail=0; nskip=0
for s in "${R_STATUS[@]}"; do
  case $s in PASS) npass=$((npass+1)) ;; FAIL) nfail=$((nfail+1)) ;; SKIP) nskip=$((nskip+1)) ;; esac
done
echo
echo "run-local: PASS=$npass FAIL=$nfail SKIP=$nskip"
if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "| job | result | seconds |"; echo "|---|---|---|"
    for i in "${!R_JOB[@]}"; do echo "| ${R_JOB[$i]} | ${R_STATUS[$i]} | ${R_SECS[$i]} |"; done
    for f in "$OUT/license-summary.md" "$OUT/vuln-summary.md"; do [[ -f "$f" ]] && cat "$f"; done
  } >> "$GITHUB_STEP_SUMMARY"
fi
[[ $nskip -gt 0 ]] && echo "run-local: skipped jobs need tools: tools/ci/install-tools.sh (see docs/runbooks/ci.md)"
return $any_fail
}

# کل اسکریپت پیش از اجرا خوانده می‌شود (ویرایش هم‌زمان فایل، اجرای جاری را خراب نمی‌کند)
main; exit $?
