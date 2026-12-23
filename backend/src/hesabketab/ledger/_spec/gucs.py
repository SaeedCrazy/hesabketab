"""GUC دفتر کل (R-GUC؛ ۰۲ §۵.۱۸)."""

from hesabketab.kernel.modules import GucSpec, SpecFragment

FRAGMENT = SpecFragment(
    gucs=(
        # فقط فرمان حذف صفر پول ملی (03:C-L09)
        GucSpec("hk.redenomination", "on"),
    )
)
