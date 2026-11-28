"""ماژول `payroll` — حقوق و دستمزد، بیمه و مالیات حقوق، فایل‌های دولتی.

لایهٔ L5؛ سند طراحی: ۰۷؛ ساخت: فاز ۵ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="payroll",
    schema="payroll",
    layer=5,
    depends_on=frozenset({"core", "integrations", "ledger", "parties", "ref", "rules", "treasury"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("حقوق و دستمزد، بیمه و مالیات حقوق، فایل‌های دولتی"),
)
