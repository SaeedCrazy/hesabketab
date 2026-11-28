"""ماژول `catalog` — کالا و خدمت، variant و SKU، واحد، بارکد، فهرست قیمت، BOM.

لایهٔ L2؛ سند طراحی: ۰۴؛ ساخت: فاز ۲ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="catalog",
    schema="catalog",
    layer=2,
    depends_on=frozenset({"core", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE}),
    summary=("کالا و خدمت، variant و SKU، واحد، بارکد، فهرست قیمت، BOM"),
)
