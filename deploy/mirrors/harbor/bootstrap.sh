#!/usr/bin/env bash
# حساب‌کتاب — ساخت پروژه‌ها، سیاست tag تغییرناپذیر و robotهای Harbor از projects.json (یک‌بار پس از نصب؛ idempotent)
# استفاده: HARBOR_URL=https://harbor.<ops> HARBOR_USER=admin HARBOR_PASSWORD_FILE=/run/secrets/harbor deploy/mirrors/harbor/bootstrap.sh
# robot tokenها فقط یک‌بار در خروجی می‌آیند و باید مستقیم در OpenBao نوشته شوند (هرگز در مخزن یا لاگ CI).
set -euo pipefail
: "${HARBOR_URL:?}" "${HARBOR_USER:?}" "${HARBOR_PASSWORD_FILE:?}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
api() { curl -fsS -u "${HARBOR_USER}:$(cat "$HARBOR_PASSWORD_FILE")" -H 'Content-Type: application/json' "$@"; }
jq -c '.projects[]' "$DIR/projects.json" | while read -r p; do
  name="$(jq -r .project_name <<<"$p")"
  if api -o /dev/null "$HARBOR_URL/api/v2.0/projects?project_name=$name" -I 2>/dev/null; then
    echo "project $name exists"
  else
    api -X POST "$HARBOR_URL/api/v2.0/projects" -d "$(jq '{project_name, public, metadata}' <<<"$p")"
    echo "project $name created"
  fi
  api -X PUT "$HARBOR_URL/api/v2.0/projects/$name" -d "$(jq '{metadata}' <<<"$p")"
  jq -r '.immutable_tags[]' <<<"$p" | while read -r pattern; do
    api -X POST "$HARBOR_URL/api/v2.0/projects/$name/immutabletagrules" \
      -d "$(jq -n --arg p "$pattern" '{action:"immutable",template:"immutable_template",tag_selectors:[{kind:"doublestar",decoration:"matches",pattern:$p}],scope_selectors:{repository:[{kind:"doublestar",decoration:"repoMatches",pattern:"**"}]}}')" \
      || echo "immutable rule $pattern on $name: already present?"
  done
done
echo "robots: create in the UI/API per projects.json .robots and store each secret in OpenBao kv/ci/harbor/<robot>"
