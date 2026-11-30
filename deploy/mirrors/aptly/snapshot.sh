#!/usr/bin/env bash
# حساب‌کتاب — snapshot تاریخ‌دار Debian 13 (trixie) و PGDG برای ایمیج‌ها و runnerها (aptly؛ ۰۱ §۵-۱۵-۱)
# روی ایستگاه واردات: mirror update از بالادست با کلید GPG رسمی (gpgDisableVerify=false)، snapshot با تاریخ، و publish با
# کلید امضای داخلی. کلاینت‌ها فقط snapshot منتشرشده را با کلید داخلی می‌بینند (deb [signed-by=...] .../hk/<date> trixie).
# بسته‌های لازم فاز ۰: postgresql-client-18، pgbouncer، shellcheck، ca-certificates، git، curl، jq.
set -euo pipefail
: "${APTLY_GPG_KEY:?id of the internal signing key}"
DATE="$(date -u +%Y%m%d)"
FILTER='postgresql-client-18 | pgbouncer | shellcheck | ca-certificates | git | curl | jq | tar | gzip | unzip | openssl | libpq5'
aptly mirror show debian-trixie >/dev/null 2>&1 || aptly mirror create -architectures=amd64 -filter="$FILTER" \
  -filter-with-deps debian-trixie https://deb.debian.org/debian trixie main
aptly mirror show pgdg-trixie >/dev/null 2>&1 || aptly mirror create -architectures=amd64 -filter="$FILTER" \
  -filter-with-deps pgdg-trixie https://apt.postgresql.org/pub/repos/apt trixie-pgdg main
aptly mirror update debian-trixie
aptly mirror update pgdg-trixie
aptly snapshot create "debian-trixie-$DATE" from mirror debian-trixie
aptly snapshot create "pgdg-trixie-$DATE" from mirror pgdg-trixie
aptly snapshot merge -latest "hk-trixie-$DATE" "debian-trixie-$DATE" "pgdg-trixie-$DATE"
aptly publish snapshot -gpg-key="$APTLY_GPG_KEY" -distribution=trixie "hk-trixie-$DATE" "filesystem:hk:$DATE"
echo "published filesystem:hk:$DATE (record the snapshot name in the import report)"
