"""ماژول `pos` — صندوق فروشگاهی و رستوران، شیفت، دستگاه، دریافت فرمان همگام‌سازی آفلاین.

لایهٔ L6؛ سند طراحی: ۰۶؛ ساخت: فاز ۴ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="pos",
    layer=6,
    depends_on=frozenset(
        {"catalog", "core", "integrations", "inventory", "parties", "ref", "rules", "sales", "tax", "treasury"}
    ),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE}),
    summary=("صندوق فروشگاهی و رستوران، شیفت، دستگاه، دریافت فرمان همگام‌سازی آفلاین"),
)
