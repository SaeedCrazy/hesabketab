#!/usr/bin/env bash
# =====================================================================
# حساب‌کتاب — spike ریسک R-08: cosign و cert-manager با OpenBao (۰۱ §۱۱؛ ADR 0009)
#
# همه‌چیز محلی و بی‌اینترنت: OpenBao در حالت dev (حافظه‌ای)، رجیستری OCI حافظه‌ای (go-containerregistry)، cosign.
# بررسی‌ها (هرکدام PASS/FAIL در جدول پایان):
#   kms-*    cosign با کلید Transit در OpenBao از راه URI «hashivault://» (KMS طراحی؛ ۰۱ §۵-۱۵-۳)
#   file-*   پشتیبان طراحی: کلید فایل‌دار cosign (رمزدار) برای ایمیج و blob (SBOM)
#   neg-*    منفی‌ها: ایمیج تازه زیر همان tag بی امضا، کلید نادرست، blob دست‌کاری‌شده
#   pki-*    همان فراخوانی issuer نوع Vault در cert-manager: امضای CSR با موتور PKI روی OpenBao، زنجیره و SAN
# استفاده: tools/spikes/r08_signing.sh <bin-dir>   (bin-dir: bao، cosign، crane، registry)
# =====================================================================
set -uo pipefail

BIN="${1:?usage: r08_signing.sh <dir with bao, cosign, crane, registry>}"
BIN="$(cd "$BIN" && pwd)"
export PATH="$BIN:$PATH"
WORK="$(mktemp -d)"
BAO_PORT="${R08_BAO_PORT:-18209}"
REG_PORT="${R08_REG_PORT:-15009}"
REG="127.0.0.1:${REG_PORT}"
export VAULT_ADDR="http://127.0.0.1:${BAO_PORT}" BAO_ADDR="http://127.0.0.1:${BAO_PORT}"
VAULT_TOKEN="$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
export VAULT_TOKEN BAO_TOKEN="$VAULT_TOKEN"
export TRANSIT_SECRET_ENGINE_PATH=transit
export COSIGN_PASSWORD="r08-spike-only"
export COSIGN_YES=true
unset HTTPS_PROXY https_proxy HTTP_PROXY http_proxy   # همه‌چیز روی 127.0.0.1

declare -a NAMES=() RESULTS=()
check() {  # name cmd...  (PASS اگر کد ۰)
  local name="$1"; shift
  if "$@" >"$WORK/$name.log" 2>&1; then RESULTS+=(PASS); else RESULTS+=(FAIL); fi
  NAMES+=("$name")
}
check_fails() {  # name cmd...  (PASS اگر شکست بخورد)
  local name="$1"; shift
  if "$@" >"$WORK/$name.log" 2>&1; then RESULTS+=(FAIL); else RESULTS+=(PASS); fi
  NAMES+=("$name")
}
cleanup() { kill "${BAO_PID:-0}" "${REG_PID:-0}" 2>/dev/null; rm -rf "$WORK"; }
trap cleanup EXIT

bao server -dev -dev-root-token-id="$VAULT_TOKEN" -dev-listen-address="127.0.0.1:${BAO_PORT}" >"$WORK/bao.log" 2>&1 &
BAO_PID=$!
registry -port "$REG_PORT" >"$WORK/registry.log" 2>&1 &
REG_PID=$!
for _ in $(seq 1 50); do bao status >/dev/null 2>&1 && curl -fs "http://$REG/v2/" >/dev/null && break; sleep 0.2; done

echo "== versions"; bao version; cosign version 2>&1 | grep -E 'GitVersion'; crane version

# ---------------------------------------------------------------- ایمیج آزمایشی (دو نسخه برای آزمون منفی)
printf 'hesabketab r08 spike v1\n' > "$WORK/a.txt"; tar -C "$WORK" -cf "$WORK/l1.tar" a.txt
printf 'hesabketab r08 spike v2\n' > "$WORK/a.txt"; tar -C "$WORK" -cf "$WORK/l2.tar" a.txt
crane append -f "$WORK/l1.tar" -t "$REG/hk/r08:1" --insecure >/dev/null
DIGEST="$(crane digest --insecure "$REG/hk/r08:1")"
IMG="$REG/hk/r08@$DIGEST"
echo "== image $IMG"

# ---------------------------------------------------------------- Transit در OpenBao + cosign (hashivault://)
check kms-transit-key bash -c 'bao secrets enable transit && bao write -f transit/keys/hk-cosign type=ecdsa-p256'
check kms-public-key bash -c "cosign public-key --key hashivault://hk-cosign > '$WORK/kms.pub' && grep -q 'BEGIN PUBLIC KEY' '$WORK/kms.pub'"
check kms-sign-image cosign sign --key hashivault://hk-cosign --tlog-upload=false --allow-http-registry "$IMG"
check kms-verify-image-pubkey cosign verify --key "$WORK/kms.pub" --insecure-ignore-tlog --allow-http-registry "$IMG"
check kms-verify-image-uri cosign verify --key hashivault://hk-cosign --insecure-ignore-tlog --allow-http-registry "$IMG"
echo '{"bomFormat":"CycloneDX","specVersion":"1.6","version":1}' > "$WORK/sbom.cdx.json"
check kms-sign-blob cosign sign-blob --key hashivault://hk-cosign --tlog-upload=false --bundle "$WORK/kms.bundle" "$WORK/sbom.cdx.json"
check kms-verify-blob cosign verify-blob --key "$WORK/kms.pub" --insecure-ignore-tlog --bundle "$WORK/kms.bundle" "$WORK/sbom.cdx.json"

# ---------------------------------------------------------------- پشتیبان: کلید فایل‌دار
check file-generate-key bash -c "cd '$WORK' && cosign generate-key-pair --output-key-prefix file"
check file-sign-image cosign sign --key "$WORK/file.key" --tlog-upload=false --allow-http-registry "$IMG"
check file-verify-image cosign verify --key "$WORK/file.pub" --insecure-ignore-tlog --allow-http-registry "$IMG"
check file-sign-blob cosign sign-blob --key "$WORK/file.key" --tlog-upload=false --bundle "$WORK/file.bundle" "$WORK/sbom.cdx.json"
check file-verify-blob cosign verify-blob --key "$WORK/file.pub" --insecure-ignore-tlog --bundle "$WORK/file.bundle" "$WORK/sbom.cdx.json"

# ---------------------------------------------------------------- منفی‌ها
crane append -f "$WORK/l2.tar" -t "$REG/hk/r08:1" --insecure >/dev/null    # همان tag، digest تازه و بی امضا
check_fails neg-unsigned-retag cosign verify --key "$WORK/kms.pub" --insecure-ignore-tlog --allow-http-registry "$REG/hk/r08:1"
check_fails neg-wrong-key bash -c "cd '$WORK' && cosign generate-key-pair --output-key-prefix other >/dev/null && cosign verify --key '$WORK/other.pub' --insecure-ignore-tlog --allow-http-registry '$IMG'"
cp "$WORK/sbom.cdx.json" "$WORK/sbom.tampered.json"; echo ' ' >> "$WORK/sbom.tampered.json"
check_fails neg-tampered-blob cosign verify-blob --key "$WORK/kms.pub" --insecure-ignore-tlog --bundle "$WORK/kms.bundle" "$WORK/sbom.tampered.json"

# ---------------------------------------------------------------- PKI: همان API که issuer نوع Vault در cert-manager صدا می‌زند
check pki-intermediate bash -c '
  bao secrets enable -path=pki_int pki && bao secrets tune -max-lease-ttl=8760h pki_int &&
  bao write -field=certificate pki_int/root/generate/internal common_name="HK Internal Test CA" ttl=8760h > '"$WORK"'/ca.pem &&
  bao write pki_int/roles/hk-internal allowed_domains=hk.internal allow_subdomains=true max_ttl=720h key_type=ec key_bits=256'
check pki-sign-csr bash -c '
  openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout '"$WORK"'/svc.key \
    -subj "/CN=api.cell1.hk.internal" -addext "subjectAltName=DNS:api.cell1.hk.internal" -out '"$WORK"'/svc.csr 2>/dev/null &&
  csr=$(jq -Rs . < '"$WORK"'/svc.csr) &&
  curl -fsS -H "X-Vault-Token: $VAULT_TOKEN" -X POST "$VAULT_ADDR/v1/pki_int/sign/hk-internal" \
    -d "{\"csr\": $csr, \"common_name\": \"api.cell1.hk.internal\", \"ttl\": \"72h\"}" > '"$WORK"'/signed.json &&
  jq -r .data.certificate '"$WORK"'/signed.json > '"$WORK"'/svc.pem &&
  openssl verify -CAfile '"$WORK"'/ca.pem '"$WORK"'/svc.pem &&
  openssl x509 -in '"$WORK"'/svc.pem -noout -ext subjectAltName | grep -q "DNS:api.cell1.hk.internal"'
check_fails pki-deny-foreign-domain bash -c '
  openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout '"$WORK"'/x.key -subj "/CN=evil.example.com" \
    -out '"$WORK"'/x.csr 2>/dev/null && csr=$(jq -Rs . < '"$WORK"'/x.csr) &&
  curl -fsS -H "X-Vault-Token: $VAULT_TOKEN" -X POST "$VAULT_ADDR/v1/pki_int/sign/hk-internal" \
    -d "{\"csr\": $csr, \"common_name\": \"evil.example.com\"}"'
check pki-health-endpoint curl -fsS "$VAULT_ADDR/v1/sys/health"
check pki-kubernetes-auth-available bao auth enable kubernetes

echo
printf '%-32s %s\n' CHECK RESULT
rc=0
for i in "${!NAMES[@]}"; do
  printf '%-32s %s\n' "${NAMES[$i]}" "${RESULTS[$i]}"
  if [[ "${RESULTS[$i]}" == FAIL ]]; then rc=1; sed 's/^/    | /' "$WORK/${NAMES[$i]}.log" | tail -5; fi
done
exit $rc
