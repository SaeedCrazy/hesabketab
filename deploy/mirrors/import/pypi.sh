#!/usr/bin/env bash
# حساب‌کتاب — واردات PyPI: wheelhouse از uv.lock هر پروژه با hash قفل (--require-hashes) و بارگذاری در devpi hk/staging.
# روی ایستگاه واردات (خروجی اینترنت یا میرور ایرانی PyPI با PIP_INDEX_URL). hash از قفل می‌آید، پس منبع مهم نیست.
# استفاده: deploy/mirrors/import/pypi.sh [--upload]   (بی --upload فقط wheelhouse و گزارش؛ DEVPI_URL لازم برای upload)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
WHEELS="$IMPORT_OUT/wheelhouse"; mkdir -p "$WHEELS"
PLATFORM=(--python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none
          --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64
          --platform linux_x86_64 --only-binary=:all:)
for project in backend deploy/ci; do
  req="$IMPORT_OUT/requirements-${project//\//-}.txt"
  uv export --project "$HK_ROOT/$project" --frozen --format requirements-txt --no-emit-project --quiet -o "$req"
  python3 -m pip download --quiet --require-hashes --no-deps "${PLATFORM[@]}" -r "$req" -d "$WHEELS"
done
# build backend پروژه (build-system.requires؛ در uv.lock نیست) با نسخهٔ قفل
uv_build="$(lock_field python.build.uv_build)"
python3 -m pip download --quiet --no-deps "${PLATFORM[@]}" "uv_build==$uv_build" -d "$WHEELS"
for whl in "$WHEELS"/*.whl; do
  name="$(basename "$whl")"
  report_add pypi "${name%%-*}" "$(cut -d- -f2 <<<"$name")" "pypi" "$whl"
done
echo "import: $(ls "$WHEELS" | wc -l) wheels in $WHEELS"
if [[ "${1:-}" == --upload ]]; then
  : "${DEVPI_URL:?}"
  devpi use "$DEVPI_URL/hk/staging"
  devpi upload --from-dir "$WHEELS"
fi
report_sign
