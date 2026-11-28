"""ماژول `reports` — داشبورد، نمای ذخیره‌شده و Pivot، خروجی ناهمگام Excel و PDF، Applier بخش reports بستهٔ صنفی.

لایهٔ L7؛ سند طراحی: ۰۱ §۵-۲۶؛ ساخت: فاز ۶ (پس از طراحی بخش ۱۱) (docs/design/11-roadmap.md). فاز ۰ فقط
شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="reports",
    schema="reports",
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
    summary=("داشبورد، نمای ذخیره‌شده و Pivot، خروجی ناهمگام Excel و PDF، Applier بخش reports بستهٔ صنفی"),
)
