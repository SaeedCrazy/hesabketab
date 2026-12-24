#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — نصب ابزارهای باینری CI از «خزانهٔ ابزار» با sha256 پین‌شده (۰۱ §۵-۱۵-۱؛ ADR 0008 §۳ و §۸)
#
# منبع نسخه و checksum: deploy/versions.lock.toml بخش [tools.<name>] (version، asset، sha256، upstream).
# منبع دانلود، به ترتیب:
#   ۱. HK_TOOL_VAULT_URL  → <vault>/<name>/<version>/<asset>   (CI بی‌اینترنت؛ bucket فقط‌خواندنی خزانه)
#   ۲. upstream ثبت‌شده در قفل، فقط اگر HK_TOOL_ALLOW_UPSTREAM=1 (ماشین توسعه یا ایستگاه واردات)
# sha256 همیشه سنجیده می‌شود، برای ابزارِ از پیش نصب‌شده هم: خود asset کنار ابزار نگه داشته می‌شود، در هر اجرا با sha256
# قفل سنجیده و محتوای نصب‌شده بایت‌به‌بایت با محتوای همان asset مقایسه می‌شود. ناهم‌خوانی یا نبود asset یعنی نصب دوباره
# (و در --check شکست)؛ پس باینری دست‌کاری‌شده در cache پایدار runner پذیرفته نمی‌شود. ابزار با "TODO-pin" نصب نمی‌شود.
# مقصد: ${HK_CI_TOOLS_DIR:-$HOME/.cache/hk-ci-tools}/bin (run-local.sh همین را به PATH می‌افزاید).
#
# استفاده: tools/ci/install-tools.sh [gitleaks actionlint cosign osv-scanner squawk-cli oasdiff uv pnpm node]
#            (بی‌آرگومان: شش ابزار نخست؛ uv، pnpm و node فقط برای runnerهای CI، با نام صریح)
#          tools/ci/install-tools.sh --check [ابزارها]    فقط سنجش نصب‌بودن، نسخه و sha256؛ چیزی نصب نمی‌کند
# =====================================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCK="$ROOT/deploy/versions.lock.toml"
DEST="${HK_CI_TOOLS_DIR:-$HOME/.cache/hk-ci-tools}"
DEFAULT_TOOLS=(gitleaks actionlint cosign osv-scanner squawk-cli oasdiff)
CHECK_ONLY=0
TOOLS=()
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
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

unpack() {  # <tool> <asset file> <empty dir>: محتوای نصب‌شدنی asset را در dir می‌سازد
  local tool="$1" file="$2" dir="$3" raw
  case "$tool" in
    # درخت کامل: node (bin، lib) و بستهٔ npm خود pnpm
    node) tar -xf "$file" -C "$dir" --strip-components=1 --no-same-owner; return ;;
    pnpm) tar -xf "$file" -C "$dir" --strip-components=1 --no-same-owner && chmod +x "$dir"/bin/*.cjs; return ;;
  esac
  raw="$(mktemp -d)"
  case "$file" in
    *.tar.gz|*.tgz) tar -xzf "$file" -C "$raw" --no-same-owner ;;
    *.zip) unzip -q "$file" -d "$raw" ;;
    *) cp "$file" "$raw/$tool" ;;
  esac
  if [[ "$tool" == uv ]]; then install -m 0755 "$raw"/uv-*/uv "$raw"/uv-*/uvx "$dir/"
  else install -m 0755 "$raw/$tool" "$dir/$tool"; fi
  rm -rf "$raw"
}

binaries() {  # نام پیوند در bin/ = مسیر درون درخت نصب
  case "$1" in
    node) printf '%s\n' node=bin/node npm=bin/npm npx=bin/npx ;;
    pnpm) printf '%s\n' pnpm=bin/pnpm.cjs pnpx=bin/pnpx.cjs ;;
    uv) printf '%s\n' uv=uv uvx=uvx ;;
    squawk-cli) printf '%s\n' squawk=squawk-cli ;;
    *) printf '%s\n' "$1=$1" ;;
  esac
}

link_binaries() {  # <tool> <tree>: پیوند با rename اتمی (اجرای هم‌زمان دیگری همان bin را می‌خواند)
  local pair
  while IFS= read -r pair; do
    ln -sfn "$2/${pair#*=}" "$DEST/bin/.${pair%%=*}.$$"
    mv -fT "$DEST/bin/.${pair%%=*}.$$" "$DEST/bin/${pair%%=*}"
  done < <(binaries "$1")
}

linked() {  # <tool> <tree>: هر پیوند bin/ دقیقاً به باینری همین درخت است (نه فایل یا پیوند دیگر)
  local pair
  while IFS= read -r pair; do
    [[ -L "$DEST/bin/${pair%%=*}" && "$(readlink "$DEST/bin/${pair%%=*}")" == "$2/${pair#*=}" ]] || return 1
  done < <(binaries "$1")
}

verified() {  # <tool> <home> <asset> <sha256>: asset نگه‌داشته‌شده با قفل می‌خواند و درخت نصب‌شده همان محتواست
  local fresh rc=0
  [[ -f "$2/$3" && -d "$2/tree" && "$(sha256_of "$2/$3")" == "$4" ]] || return 1
  fresh="$(mktemp -d)"
  { unpack "$1" "$2/$3" "$fresh" && diff -r --no-dereference -q "$fresh" "$2/tree" >/dev/null; } || rc=1
  rm -rf "$fresh"
  return $rc
}

mkdir -p "$DEST/bin"
rc=0
for tool in "${TOOLS[@]}"; do
  version="$(field "$tool" version)"; asset="$(field "$tool" asset)"; sum="$(field "$tool" sha256)"
  upstream="$(field "$tool" upstream)"
  if [[ -z "$version" || -z "$asset" ]]; then echo "install-tools: [tools.$tool] has no version/asset in $LOCK" >&2; rc=2; continue; fi
  if [[ ! "$sum" =~ ^[0-9a-f]{64}$ ]]; then echo "install-tools: $tool sha256 is '$sum' (not pinned); refusing" >&2; rc=2; continue; fi
  home="$DEST/$tool-$version"
  if verified "$tool" "$home" "$asset" "$sum" && { [[ $CHECK_ONLY -eq 0 ]] || linked "$tool" "$home/tree"; }; then
    [[ $CHECK_ONLY -eq 1 ]] || link_binaries "$tool" "$home/tree"
    echo "install-tools: $tool $version present ($home, sha256 ok)"
    continue
  fi
  if [[ $CHECK_ONLY -eq 1 ]]; then
    if [[ -e "$home" ]]; then echo "install-tools: $tool $version UNVERIFIED: $home or its link does not match the pinned sha256" >&2
    else echo "install-tools: $tool $version MISSING"; fi
    rc=1; continue
  fi
  [[ ! -e "$home" ]] || echo "install-tools: $tool $version in $home does not match the pinned sha256; reinstalling" >&2
  if [[ -n "${HK_TOOL_VAULT_URL:-}" ]]; then
    url="${HK_TOOL_VAULT_URL%/}/$tool/$version/$asset"
  elif [[ "${HK_TOOL_ALLOW_UPSTREAM:-0}" == 1 && -n "$upstream" ]]; then
    url="${upstream%/}/$asset"
  else
    echo "install-tools: $tool: set HK_TOOL_VAULT_URL (CI) or HK_TOOL_ALLOW_UPSTREAM=1 (dev machine)" >&2
    rc=2; continue
  fi
  echo "install-tools: $tool $version ← $url"
  staging="$(mktemp -d "$DEST/.staging.XXXXXX")"; chmod 755 "$staging"; mkdir "$staging/tree"
  if ! curl -fsSL --retry 4 --retry-all-errors -o "$staging/$asset" "$url"; then
    echo "install-tools: download failed: $url" >&2; rm -rf "$staging"; rc=2; continue
  fi
  got="$(sha256_of "$staging/$asset")"
  if [[ "$got" != "$sum" ]]; then
    echo "install-tools: $tool sha256 mismatch: got $got, pinned $sum" >&2; rm -rf "$staging"; rc=2; continue
  fi
  if ! unpack "$tool" "$staging/$asset" "$staging/tree"; then
    echo "install-tools: $tool: cannot unpack $asset" >&2; rm -rf "$staging"; rc=2; continue
  fi
  rm -rf "$home"; mv "$staging" "$home"
  link_binaries "$tool" "$home/tree"
  echo "install-tools: $tool $version installed (sha256 ok)"
done
echo "install-tools: add to PATH: $DEST/bin"
exit $rc
