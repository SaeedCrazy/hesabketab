"""ماژول `migration` — انتقال داده از هلو، سپیدار، حسابفا و Excel با بستهٔ HIF، staging، تطبیق و دروازهٔ go-live.

لایهٔ L7؛ سند طراحی: ۰۸؛ ساخت: فاز ۷ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="migration",
    schema="migration",
    layer=7,
    depends_on=frozenset(
        {
            "assets",
            "catalog",
            "core",
            "integrations",
            "inventory",
            "ledger",
            "parties",
            "payroll",
            "platform_link",
            "pos",
            "purchase",
            "ref",
            "rules",
            "sales",
            "tax",
            "treasury",
        }
    ),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("انتقال داده از هلو، سپیدار، حسابفا و Excel با بستهٔ HIF، staging، تطبیق و دروازهٔ go-live"),
)
