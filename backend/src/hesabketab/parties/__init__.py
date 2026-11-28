"""ماژول `parties` — اشخاص، نقش‌ها و شناسه‌های قانونی، تکراری‌یابی و ادغام.

لایهٔ L2؛ سند طراحی: ۰۴؛ ساخت: فاز ۲ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="parties",
    schema="parties",
    layer=2,
    depends_on=frozenset({"core", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE}),
    summary=("اشخاص، نقش‌ها و شناسه‌های قانونی، تکراری‌یابی و ادغام"),
)
