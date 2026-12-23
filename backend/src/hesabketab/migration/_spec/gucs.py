"""GUCهای مهاجرت داده (R-GUC؛ ۰۲ §۵.۱۸)."""

from hesabketab.kernel.modules import GucSpec, SpecFragment

FRAGMENT = SpecFragment(
    gucs=(
        # فقط سرویس پاک‌سازی مهاجرت
        GucSpec("hk.migration_purge", "on"),
        # تراکنشی که آن را دارد هرگز commit نمی‌شود (08:CR-MG23)
        GucSpec("hk.migration_dry_run", "on"),
    )
)
