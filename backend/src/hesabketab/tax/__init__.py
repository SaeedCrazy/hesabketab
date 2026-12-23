"""ماژول `tax` — ارزش افزوده، سامانهٔ مؤدیان، گزارش‌های قانونی، دفاتر الکترونیکی.

لایهٔ L4؛ سند طراحی: ۰۷؛ ساخت: فاز ۳ (ماشین‌حساب)، فاز ۵ (مؤدیان) (docs/design/11-roadmap.md). فاز ۰ فقط
شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="tax",
    layer=4,
    depends_on=frozenset({"catalog", "core", "integrations", "ledger", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("ارزش افزوده، سامانهٔ مؤدیان، گزارش‌های قانونی، دفاتر الکترونیکی"),
)
