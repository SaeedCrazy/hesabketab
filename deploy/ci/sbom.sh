#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — تولید SBOM (CycloneDX 1.6 JSON) برای هر artifact (۰۱ §۵-۱۵-۳؛ job «sbom» در §۵-۱۶؛ ADR 0008 §۵)
#
# خروجی (commit نمی‌شود؛ out/ در .gitignore است): ${HK_SBOM_DIR:-out/ci/sbom}/
#   backend-image.cdx.json   وابستگی‌های زمان اجرای backend از uv.lock (scope: backend-image، onprem-bundle، edge)
#   backend-dev.cdx.json     گروه dev منهای زمان اجرا (scope: test، ci-tools)
#   ci-tools.cdx.json        ابزار deploy/ci (scope: ci-tools)
#   web-assets.cdx.json      آنچه به مرورگر می‌رسد: prod برنامه‌ها + bundle (sourcemap) + [shipped_extra]
#   frontend-build.cdx.json  بقیهٔ قفل pnpm (scope: ci-tools، test)
#   hesabketab.cdx.json      SBOM تجمیعی نسخه (هر جزء با hk:scopes)
#
# پیش‌نیاز: uv (و cache یا میرور devpi)، و برای فرانت `pnpm install --frozen-lockfile` در frontend/.
# همه‌چیز آفلاین ممکن است: UV_OFFLINE=1 (یا --offline) از cache uv می‌خواند و فرانت فقط node_modules را می‌خواند.
# استفاده: deploy/ci/sbom.sh [--offline] [--out DIR] [--only backend|frontend]
# =====================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${HK_SBOM_DIR:-$ROOT/out/ci/sbom}"
ONLY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --offline) export UV_OFFLINE=1 ;;
    --out) OUT="$2"; shift ;;
    --only) ONLY="$2"; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "sbom.sh: unknown argument $1" >&2; exit 2 ;;
  esac
  shift
done
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
WORK="$OUT/.work"
rm -rf "$WORK"; mkdir -p "$WORK"
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT" log -1 --format=%ct 2>/dev/null || date +%s)}"

CI_PY=(uv run --project "$ROOT/deploy/ci" --frozen --no-dev --quiet python)
CDX=(uv run --project "$ROOT/deploy/ci" --frozen --no-dev --quiet cyclonedx-py)
step() { printf '\n== sbom: %s\n' "$*"; }
# محیط جدای هر SBOM از uv.lock. حالت میرور (HK_UV_MIRROR=1، مثل tools/ci/run-local.sh): خروجی قفل با hash و
# `uv pip sync --require-hashes` از UV_DEFAULT_INDEX، چون sync --frozen نشانی‌های PyPI درون قفل را می‌خواهد.
sync_env() {  # <project> <venv> [uv export/sync flags...]
  local p="$1" v="$2"; shift 2
  if [[ "${HK_UV_MIRROR:-0}" == 1 ]]; then
    local req="$WORK/req-${v##*/}.txt"
    uv export --project "$p" --frozen --format requirements-txt --no-emit-project --quiet "$@" -o "$req"
    uv venv --quiet "$v"
    uv pip sync --quiet --python "$v/bin/python" --require-hashes "$req"
  else
    UV_PROJECT_ENVIRONMENT="$v" uv sync --project "$p" --frozen --no-install-project --quiet "$@"
  fi
}

if [[ -z "$ONLY" || "$ONLY" == backend ]]; then
  step "backend runtime (uv.lock, --no-dev)"
  sync_env "$ROOT/backend" "$WORK/venv-backend" --no-dev
  "${CDX[@]}" environment --sv 1.6 --of JSON --output-reproducible --pyproject "$ROOT/backend/pyproject.toml" \
    -o "$WORK/backend-image.raw.json" "$WORK/venv-backend/bin/python"
  "${CI_PY[@]}" "$ROOT/deploy/ci/sbom_meta.py" tag "$WORK/backend-image.raw.json" "$OUT/backend-image.cdx.json" \
    --artifact backend-image --scopes backend-image,onprem-bundle,edge

  step "backend dev group (uv.lock, all groups minus runtime)"
  sync_env "$ROOT/backend" "$WORK/venv-backend-dev"
  "${CDX[@]}" environment --sv 1.6 --of JSON --output-reproducible --pyproject "$ROOT/backend/pyproject.toml" \
    -o "$WORK/backend-dev.raw.json" "$WORK/venv-backend-dev/bin/python"
  "${CI_PY[@]}" "$ROOT/deploy/ci/sbom_meta.py" tag "$WORK/backend-dev.raw.json" "$OUT/backend-dev.cdx.json" \
    --artifact backend-dev --scopes test,ci-tools --exclude "$OUT/backend-image.cdx.json"

  step "deploy/ci tools (uv.lock)"
  sync_env "$ROOT/deploy/ci" "$WORK/venv-ci"
  "${CDX[@]}" environment --sv 1.6 --of JSON --output-reproducible --pyproject "$ROOT/deploy/ci/pyproject.toml" \
    -o "$WORK/ci-tools.raw.json" "$WORK/venv-ci/bin/python"
  "${CI_PY[@]}" "$ROOT/deploy/ci/sbom_meta.py" tag "$WORK/ci-tools.raw.json" "$OUT/ci-tools.cdx.json" \
    --artifact ci-tools --scopes ci-tools
fi

if [[ -z "$ONLY" || "$ONLY" == frontend ]]; then
  FE="$ROOT/frontend"
  [[ -d "$FE/node_modules/.pnpm" ]] || { echo "sbom.sh: run 'pnpm install --frozen-lockfile' in frontend/ first" >&2; exit 2; }
  step "frontend: sourcemap builds (bundle provenance; outside dist/)"
  (cd "$FE/apps/web" && pnpm exec vite build --logLevel error --sourcemap hidden --emptyOutDir --outDir "$WORK/sm/web")
  (cd "$FE/apps/pos" && pnpm exec vite build --logLevel error --mode compat --sourcemap hidden --emptyOutDir --outDir "$WORK/sm/pos-compat")
  (cd "$FE/apps/pos" && pnpm exec vite build --logLevel error --mode modern --sourcemap hidden --emptyOutDir --outDir "$WORK/sm/pos-modern")
  step "frontend: pnpm-lock.yaml + node_modules"
  "${CI_PY[@]}" "$ROOT/deploy/ci/sbom_pnpm.py" --lockfile "$FE/pnpm-lock.yaml" --node-modules "$FE/node_modules" \
    --policy "$ROOT/deploy/ci/license-policy.toml" --app apps/web --app apps/pos \
    --sourcemaps "$WORK/sm/web" --sourcemaps "$WORK/sm/pos-compat" --sourcemaps "$WORK/sm/pos-modern" \
    --shipped-out "$OUT/web-assets.cdx.json" --build-out "$OUT/frontend-build.cdx.json"
fi

if [[ -z "$ONLY" ]]; then
  step "aggregate"
  version="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/backend/pyproject.toml" | head -1)"
  "${CI_PY[@]}" "$ROOT/deploy/ci/sbom_meta.py" merge "$OUT/hesabketab.cdx.json" \
    "$OUT/backend-image.cdx.json" "$OUT/web-assets.cdx.json" "$OUT/backend-dev.cdx.json" \
    "$OUT/frontend-build.cdx.json" "$OUT/ci-tools.cdx.json" --name hesabketab --version "$version"
fi
rm -rf "$WORK"
echo "sbom.sh: SBOMs in $OUT"
