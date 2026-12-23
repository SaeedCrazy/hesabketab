#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — کلاینت PostgreSQL 18 و PgBouncer از apt.postgresql.org روی runner میزبانی‌شده (ADR 0008 §۲)
#
# کلید امضای مخزن فقط با اثر انگشت کامل [apt.pgdg] در deploy/versions.lock.toml پذیرفته می‌شود و PgBouncer با نسخهٔ
# runtime.pgbouncer همان قفل نصب می‌شود (کف امنیتی C-06). در Forgejo این اسکریپت به کار نمی‌آید: ایمیج runner بسته‌ها را
# از snapshot امضاشدهٔ aptly دارد (deploy/mirrors/forgejo-runner).
#
# استفاده: tools/ci/install-pgdg.sh                 نصب (با sudo اگر root نیست؛ Ubuntu یا Debian)
#          tools/ci/install-pgdg.sh --verify-key F  فقط سنجش اثر انگشت فایل کلید F
# HK_VERSIONS_LOCK: قفل دیگر (فقط آزمون).
# =====================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCK="${HK_VERSIONS_LOCK:-$ROOT/deploy/versions.lock.toml}"

lock_value() {  # مسیر نقطه‌ای در versions.lock.toml
  python3 - "$LOCK" "$1" <<'PY'
import sys, tomllib
value = tomllib.load(open(sys.argv[1], "rb"))
for part in sys.argv[2].split("."):
    value = value[part]
print(value)
PY
}

verify_key() {  # <فایل کلید>: دقیقاً یک کلید اصلی و همان اثر انگشت قفل
  local want got home
  want="$(lock_value apt.pgdg.key_fingerprint)"
  command -v gpg >/dev/null || { echo "install-pgdg: gpg is required to verify the repository key" >&2; return 1; }
  home="$(mktemp -d)"
  got="$(GNUPGHOME="$home" gpg --batch --quiet --show-keys --with-colons "$1" 2>/dev/null |
    awk -F: '$1 == "pub" { primary = 1; next } $1 == "fpr" && primary { print $10; primary = 0 }')" || true
  rm -rf "$home"
  if [[ -z "$got" || "$got" != "$want" ]]; then
    echo "install-pgdg: repository key fingerprint is '${got//$'\n'/ }', pinned $want; refusing" >&2
    return 1
  fi
  echo "install-pgdg: repository key fingerprint ok ($want)"
}

if [[ "${1:-}" == --verify-key ]]; then verify_key "${2:?key file}"; exit; fi

SUDO=(); [[ $(id -u) -eq 0 ]] || SUDO=(sudo)
keyring=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
pgbouncer="$(lock_value runtime.pgbouncer)"
key="$(mktemp)"
trap 'rm -f "$key"' EXIT
curl -fsSL --retry 4 --retry-all-errors -o "$key" "$(lock_value apt.pgdg.key_url)"
verify_key "$key"
"${SUDO[@]}" install -D -m 0644 "$key" "$keyring"
# shellcheck source=/dev/null
codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"
echo "deb [signed-by=$keyring] $(lock_value apt.pgdg.repository) ${codename}-pgdg main" |
  "${SUDO[@]}" tee /etc/apt/sources.list.d/pgdg.list >/dev/null
"${SUDO[@]}" apt-get update -qq
"${SUDO[@]}" apt-get install -y -qq --allow-downgrades postgresql-client-18 "pgbouncer=${pgbouncer}-*"
pgbouncer --version | head -1
