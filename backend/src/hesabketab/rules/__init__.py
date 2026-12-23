"""ماژول `rules` — بسته‌های قواعد و پارامترهای قانونی تاریخ‌دار، snapshot نسخه، دروازهٔ آزمون طلایی.

لایهٔ L1؛ سند طراحی: ۰۷؛ ساخت: فاز ۱ (پایه)، فاز ۵ (بسته‌های ۱۴۰۵) (docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="rules",
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE}),
    summary=("بسته‌های قواعد و پارامترهای قانونی تاریخ‌دار، snapshot نسخه، دروازهٔ آزمون طلایی"),
)
