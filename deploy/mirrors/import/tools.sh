#!/usr/bin/env bash
# حساب‌کتاب — واردات «خزانهٔ ابزار»: هر [tools.*] با asset و sha256 پین‌شده در versions.lock.toml از upstream دانلود، با
# sha256 سنجیده و در چیدمان خزانه (<tool>/<version>/<asset>) گذاشته می‌شود؛ همان مسیری که tools/ci/install-tools.sh با
# HK_TOOL_VAULT_URL می‌خواند. ابزار با "TODO-pin" گزارش می‌شود و وارد نمی‌شود.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
VAULT="${VAULT_DIR:-$IMPORT_OUT/vault}"
python3 - "$HK_ROOT/deploy/versions.lock.toml" <<'PY' > "$IMPORT_OUT/tools.tsv"
import sys, tomllib
for name, t in tomllib.load(open(sys.argv[1], "rb")).get("tools", {}).items():
    print("\t".join([name, t.get("version", ""), t.get("asset", ""), t.get("sha256", ""), t.get("upstream", "")]))
PY
skipped=0
while IFS=$'\t' read -r name version asset sha upstream; do
  if [[ -z "$asset" || ! "$sha" =~ ^[0-9a-f]{64}$ ]]; then echo "import: skip $name $version (sha256 $sha)"; skipped=$((skipped+1)); continue; fi
  dest="$VAULT/$name/$version"; mkdir -p "$dest"
  curl -fsSL --retry 4 --retry-all-errors -o "$dest/$asset" "${upstream%/}/$asset"
  echo "$sha  $dest/$asset" | sha256sum -c --quiet
  report_add tool "$name" "$version" "${upstream%/}/$asset" "$dest/$asset"
done < "$IMPORT_OUT/tools.tsv"
echo "import: vault at $VAULT ($skipped tools still TODO-pin)"
report_sign
