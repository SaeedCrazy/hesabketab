#!/usr/bin/env bash
# حساب‌کتاب — واردات ایمیج‌ها: هر [images.*] با digest در versions.lock.toml با `crane copy` (فهرست چندمعماری، همان
# digest) به Harbor پروژهٔ upstream. نگاشت: docker.io/<x> → upstream/<x>؛ R/<x> → upstream/R/<x>
# (deploy/mirrors/client/containerd-registries.yaml). ایمیج با TODO-pin رد می‌شود. سپس trivy با پایگاه همان روز.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
: "${HARBOR:?harbor.<ops>}"
python3 - "$HK_ROOT/deploy/versions.lock.toml" <<'PY' > "$IMPORT_OUT/images.tsv"
import sys, tomllib
for name, img in tomllib.load(open(sys.argv[1], "rb")).get("images", {}).items():
    if "/" in img.get("ref", "") and str(img.get("digest", "")).startswith("sha256:"):
        print(f"{name}\t{img['ref']}\t{img['digest']}")
PY
while IFS=$'\t' read -r name ref digest; do
  registry="${ref%%/*}"; path="${ref#*/}"
  if [[ "$registry" == docker.io ]]; then target="$HARBOR/upstream/$path"; else target="$HARBOR/upstream/$registry/$path"; fi
  crane copy "${ref%:*}@$digest" "$target"
  got="$(crane digest "$target")"
  [[ "$got" == "$digest" ]] || { echo "import: digest changed for $name: $got != $digest" >&2; exit 1; }
  crane manifest "$target" > "$IMPORT_OUT/$name.manifest.json"
  report_add image "$name" "$digest" "$ref" "$IMPORT_OUT/$name.manifest.json"
done < "$IMPORT_OUT/images.tsv"
report_sign
