"""ماژول `rules` — بسته‌های قواعد و پارامترهای قانونی تاریخ‌دار، snapshot نسخه، دروازهٔ آزمون طلایی.

لایهٔ L1؛ سند طراحی: ۰۷؛ ساخت: فاز ۱ (پایه)، فاز ۵ (بسته‌های ۱۴۰۵) (docs/design/11-roadmap.md). فاز ۰ فقط
شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="rules",
    schema="rules",
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE}),
    summary=("بسته‌های قواعد و پارامترهای قانونی تاریخ‌دار، snapshot نسخه، دروازهٔ آزمون طلایی"),
)
