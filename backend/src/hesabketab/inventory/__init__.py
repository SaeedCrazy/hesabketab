"""ماژول `inventory` — انبار، دفتر موجودی فقط‌افزودنی، موتور ارزیابی، سریال و بچ.

لایهٔ L4؛ سند طراحی: ۰۵؛ ساخت: فاز ۳ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="inventory",
    schema="inventory",
    layer=4,
    depends_on=frozenset({"catalog", "core", "ledger", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("انبار، دفتر موجودی فقط‌افزودنی، موتور ارزیابی، سریال و بچ"),
)
