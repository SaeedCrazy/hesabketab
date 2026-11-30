#!/usr/bin/env bash
# حساب‌کتاب — ساخت کاربر و ایندکس‌های devpi (یک‌بار؛ idempotent). هیچ ایندکسی bases=root/pypi ندارد: فقط wheelهایی که
# ایستگاه واردات با hash قفل آورده (import/pypi.sh) قابل نصب‌اند. رمزها از فایل (OpenBao)، نه آرگومان.
#   hk/staging  مقصد بارگذاری ایستگاه؛ پس از گزارش مجوز و آسیب‌پذیری با `devpi push` به hk/prod
#   hk/prod     ایندکس CI و توسعه (UV_DEFAULT_INDEX=https://devpi.<ops>/hk/prod/+simple/)
set -euo pipefail
: "${DEVPI_URL:?https://devpi.<ops>}" "${DEVPI_ROOT_PASSWORD_FILE:?}" "${DEVPI_IMPORT_PASSWORD_FILE:?}"
devpi use "$DEVPI_URL"
devpi login root --password "$(cat "$DEVPI_ROOT_PASSWORD_FILE")"
devpi user -c import-station password="$(cat "$DEVPI_IMPORT_PASSWORD_FILE")" 2>/dev/null || echo "user import-station exists"
devpi user -c hk password="$(head -c 32 /dev/urandom | base64)" 2>/dev/null || echo "user hk exists"
devpi index -c hk/staging bases= volatile=False acl_upload=import-station 2>/dev/null || echo "hk/staging exists"
devpi index -c hk/prod bases= volatile=False acl_upload=import-station mirror_whitelist= 2>/dev/null || echo "hk/prod exists"
devpi index hk/prod volatile=False   # هیچ نسخهٔ منتشرشده‌ای بازنویسی نمی‌شود
devpi logoff
