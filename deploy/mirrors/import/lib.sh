#!/usr/bin/env bash
# حساب‌کتاب — توابع مشترک ایستگاه واردات (۰۱ §۵-۱۵-۱): گزارش JSONL هر واردات و امضای آن با cosign.
# هر ردیف: نوع، نام، نسخه، منبع، sha256 و اندازه. امضا: COSIGN_KEY (hashivault://hk-import در OpenBao؛ پشتیبان: فایل)
# با `cosign sign-blob --bundle`؛ مصرف‌کننده با `cosign verify-blob --key <pub>` می‌سنجد (ADR 0009).
set -euo pipefail
HK_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
IMPORT_OUT="${IMPORT_OUT:-$PWD/import-$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$IMPORT_OUT"
REPORT="$IMPORT_OUT/report.jsonl"

lock_field() {  # <toml path dotted> → مقدار از deploy/versions.lock.toml
  python3 - "$HK_ROOT/deploy/versions.lock.toml" "$1" <<'PY'
import sys, tomllib
node = tomllib.load(open(sys.argv[1], "rb"))
for part in sys.argv[2].split("."):
    node = node.get(part, {}) if isinstance(node, dict) else {}
print(node if isinstance(node, str) else "")
PY
}

report_add() {  # kind name version source file
  local sha size
  sha="$(sha256sum "$5" | cut -d' ' -f1)"; size="$(stat -c %s "$5")"
  printf '{"kind":"%s","name":"%s","version":"%s","source":"%s","sha256":"%s","size":%s}\n' \
    "$1" "$2" "$3" "$4" "$sha" "$size" >> "$REPORT"
}

report_sign() {
  [[ -s "$REPORT" ]] || { echo "import: empty report" >&2; return 1; }
  if [[ -n "${COSIGN_KEY:-}" ]]; then
    cosign sign-blob --yes --key "$COSIGN_KEY" --tlog-upload=false --bundle "$REPORT.bundle" "$REPORT"
    echo "import: signed $REPORT ($REPORT.bundle)"
  else
    echo "import: COSIGN_KEY not set; report is NOT signed (dry run)" >&2
  fi
}
