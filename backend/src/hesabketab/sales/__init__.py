"""ماژول `sales` — پیش‌فاکتور، فاکتور، برگشت، قیمت و تخفیف، فروش اقساطی.

لایهٔ L5؛ سند طراحی: ۰۵؛ ساخت: فاز ۳ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="sales",
    schema="sales",
    layer=5,
    depends_on=frozenset(
        {
            "catalog",
            "core",
            "integrations",
            "inventory",
            "ledger",
            "parties",
            "platform_link",
            "ref",
            "rules",
            "tax",
            "treasury",
        }
    ),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("پیش‌فاکتور، فاکتور، برگشت، قیمت و تخفیف، فروش اقساطی"),
)
