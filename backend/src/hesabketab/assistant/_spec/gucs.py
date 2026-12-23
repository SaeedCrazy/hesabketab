"""GUC دستیار (R-GUC؛ ۰۲ §۵.۱۸، 10:C-AS-20)."""

from hesabketab.kernel.modules import GucSpec, SpecFragment

FRAGMENT = SpecFragment(
    gucs=(
        # فقط قلاب صدور؛ سه مقدار دیگر را بند SET خود توابع SQL می‌گذارد
        GucSpec("hk.assistant_system", "placement_move:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"),
    )
)
