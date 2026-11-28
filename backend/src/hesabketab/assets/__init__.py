"""ماژول `assets` — دارایی ثابت با دو دفتر.

لایهٔ L4؛ سند طراحی: ۰۷؛ ساخت: فاز ۵ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="assets",
    schema="assets",
    layer=4,
    depends_on=frozenset({"core", "ledger", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("دارایی ثابت با دو دفتر"),
)
