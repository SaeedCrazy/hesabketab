#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — نصب ابزارهای باینری CI از «خزانهٔ ابزار» با sha256 پین‌شده (۰۱ §۵-۱۵-۱؛ ADR 0008 §۳)
#
# منبع نسخه و checksum: deploy/versions.lock.toml بخش [tools.<name>] (version، asset، sha256، upstream).
# منبع دانلود، به ترتیب:
#   ۱. HK_TOOL_VAULT_URL  → <vault>/<name>/<version>/<asset>   (CI بی‌اینترنت؛ bucket فقط‌خواندنی خزانه)
#   ۲. upstream ثبت‌شده در قفل، فقط اگر HK_TOOL_ALLOW_UPSTREAM=1 (ماشین توسعه یا ایستگاه واردات)
# sha256 همیشه سنجیده می‌شود؛ ابزار با "TODO-pin" نصب نمی‌شود.
# مقصد: ${HK_CI_TOOLS_DIR:-$HOME/.cache/hk-ci-tools}/bin (run-local.sh همین را به PATH می‌افزاید).
#
# استفاده: tools/ci/install-tools.sh [gitleaks actionlint cosign osv-scanner]   (بی‌آرگومان: همه)
#          tools/ci/install-tools.sh --check    فقط گزارش نصب‌بودن و نسخه
# =====================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCK="$ROOT/deploy/versions.lock.toml"
DEST="${HK_CI_TOOLS_DIR:-$HOME/.cache/hk-ci-tools}"
DEFAULT_TOOLS=(gitleaks actionlint cosign osv-scanner)
CHECK_ONLY=0
TOOLS=()
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) TOOLS+=("$a") ;;
  esac
done
[[ ${#TOOLS[@]} -gt 0 ]] || TOOLS=("${DEFAULT_TOOLS[@]}")

field() {  # tool key → مقدار از versions.lock.toml (python3 ≥ 3.11 با tomllib)
  python3 - "$LOCK" "$1" "$2" <<'PY'
import sys, tomllib
lock = tomllib.load(open(sys.argv[1], "rb"))
print(lock.get("tools", {}).get(sys.argv[2], {}).get(sys.argv[3], ""))
PY
}

sha256_of() { sha256sum "$1" | cut -d' ' -f1; }

mkdir -p "$DEST/bin"
rc=0
for tool in "${TOOLS[@]}"; do
  version="$(field "$tool" version)"; asset="$(field "$tool" asset)"; sum="$(field "$tool" sha256)"
  upstream="$(field "$tool" upstream)"
  if [[ -z "$version" || -z "$asset" ]]; then echo "install-tools: [tools.$tool] has no version/asset in $LOCK" >&2; rc=2; continue; fi
  home="$DEST/$tool-$version"
  if [[ -x "$home/$tool" ]]; then
    ln -sf "$home/$tool" "$DEST/bin/$tool"
    echo "install-tools: $tool $version present ($home)"
    continue
  fi
  if [[ $CHECK_ONLY -eq 1 ]]; then echo "install-tools: $tool $version MISSING"; rc=1; continue; fi
  if [[ ! "$sum" =~ ^[0-9a-f]{64}$ ]]; then echo "install-tools: $tool sha256 is '$sum' (not pinned); refusing" >&2; rc=2; continue; fi
  tmp="$(mktemp -d)"
  if [[ -n "${HK_TOOL_VAULT_URL:-}" ]]; then
    url="${HK_TOOL_VAULT_URL%/}/$tool/$version/$asset"
  elif [[ "${HK_TOOL_ALLOW_UPSTREAM:-0}" == 1 && -n "$upstream" ]]; then
    url="${upstream%/}/$asset"
  else
    echo "install-tools: $tool: set HK_TOOL_VAULT_URL (CI) or HK_TOOL_ALLOW_UPSTREAM=1 (dev machine)" >&2
    rm -rf "$tmp"; rc=2; continue
  fi
  echo "install-tools: $tool $version ← $url"
  if ! curl -fsSL --retry 4 --retry-all-errors -o "$tmp/$asset" "$url"; then echo "install-tools: download failed: $url" >&2; rm -rf "$tmp"; rc=2; continue; fi
  got="$(sha256_of "$tmp/$asset")"
  if [[ "$got" != "$sum" ]]; then
    echo "install-tools: $tool sha256 mismatch: got $got, pinned $sum" >&2; rm -rf "$tmp"; rc=2; continue
  fi
  mkdir -p "$home"
  case "$asset" in
    *.tar.gz|*.tgz) tar -xzf "$tmp/$asset" -C "$tmp" && install -m 0755 "$tmp/$tool" "$home/$tool" ;;
    *.zip) (cd "$tmp" && unzip -q "$asset") && install -m 0755 "$tmp/$tool" "$home/$tool" ;;
    *) install -m 0755 "$tmp/$asset" "$home/$tool" ;;
  esac
  printf '%s  %s\n' "$sum" "$asset" > "$home/SHA256SUM"
  ln -sf "$home/$tool" "$DEST/bin/$tool"
  rm -rf "$tmp"
  echo "install-tools: $tool $version installed (sha256 ok)"
done
echo "install-tools: add to PATH: $DEST/bin"
exit $rc
