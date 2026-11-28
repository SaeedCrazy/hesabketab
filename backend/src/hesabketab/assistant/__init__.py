"""ماژول `assistant` — دستیار هوشمند اختیاری: ابزارهای فقط‌خواندنی و فقط پیشنهاد با تأیید انسانی؛ تنها
مصرف‌کنندهٔ integrations.llm.

لایهٔ L8؛ سند طراحی: ۱۰؛ ساخت: فاز ۹ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="assistant",
    schema="assistant",
    layer=8,
    depends_on=frozenset(
        {
            "assets",
            "catalog",
            "core",
            "integrations",
            "inventory",
            "ledger",
            "migration",
            "packs",
            "parties",
            "payroll",
            "platform_link",
            "pos",
            "purchase",
            "ref",
            "reports",
            "rules",
            "sales",
            "tax",
            "treasury",
        }
    ),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.ASSISTANT, Role.MIGRATE}),
    summary=(
        "دستیار هوشمند اختیاری: ابزارهای فقط‌خواندنی و فقط پیشنهاد با تأیید انسانی؛ تنها مصرف‌کنندهٔ integrations.llm"
    ),
)
