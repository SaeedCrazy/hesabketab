#!/usr/bin/env bash
# حساب‌کتاب — واردات npm: Verdaccio موقت با uplink (config.import.yaml)، نصب `pnpm install --frozen-lockfile` فضای
# کاری فرانت از آن (integrity قفل هر tarball را می‌سنجد؛ هیچ اسکریپت نصب اجرا نمی‌شود)، سپس بستهٔ storage برای Verdaccio
# داخلی. نسخهٔ Verdaccio از versions.lock.toml.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
VERSION="$(lock_field tools.verdaccio.version)"
WORK="$IMPORT_OUT/verdaccio"; mkdir -p "$WORK"
cp "$HK_ROOT/deploy/mirrors/verdaccio/config.import.yaml" "$WORK/config.yaml"
(cd "$WORK" && npx --yes "verdaccio@$VERSION" --config ./config.yaml >"$WORK/verdaccio.log" 2>&1 &)
for _ in $(seq 1 60); do curl -fs http://127.0.0.1:4874/-/ping >/dev/null && break; sleep 1; done
COPY="$IMPORT_OUT/frontend"; mkdir -p "$COPY"
(cd "$HK_ROOT/frontend" && tar --exclude=node_modules --exclude=dist --exclude=dist-modern -cf - .) | tar -xf - -C "$COPY"
(cd "$COPY" && npm_config_registry=http://127.0.0.1:4874/ pnpm install --frozen-lockfile --ignore-scripts \
   --store-dir "$IMPORT_OUT/pnpm-store")
pkill -f "verdaccio@$VERSION" || true
tar -C "$WORK" -czf "$IMPORT_OUT/verdaccio-storage.tar.gz" storage
report_add npm verdaccio-storage "$(date -u +%F)" "registry.npmjs.org" "$IMPORT_OUT/verdaccio-storage.tar.gz"
report_add npm pnpm-lock "$(sha256sum "$HK_ROOT/frontend/pnpm-lock.yaml" | cut -c1-12)" "repo" "$HK_ROOT/frontend/pnpm-lock.yaml"
report_sign
echo "import: copy verdaccio-storage.tar.gz into /verdaccio/storage of the internal mirror"
