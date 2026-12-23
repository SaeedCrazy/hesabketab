"""GUC کاتالوگ کالا (R-GUC؛ ۰۲ §۵.۱۸)."""

from hesabketab.kernel.modules import GucSpec, SpecFragment

FRAGMENT = SpecFragment(
    gucs=(
        # فقط درج تاریخچه در UoW مهاجرت با مجوز catalog.price.backdate (04:CR-10)
        GucSpec("hk.catalog_allow_backdate", "on"),
    )
)
