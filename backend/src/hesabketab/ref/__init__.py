"""ماژول `ref` — پرس‌وجوی دادهٔ مرجع بیرونی: ارز، واحد سنجش مؤدیان، بانک، تقسیمات کشوری، تقویم، snapshot کاتالوگ
sstid.

لایهٔ L0؛ سند طراحی: ۰۴؛ ساخت: فاز ۲ (ref.currency از فاز ۱) (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ
ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="ref",
    layer=0,
    depends_on=frozenset(),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE, Role.ASSISTANT}),
    summary=("پرس‌وجوی دادهٔ مرجع بیرونی: ارز، واحد سنجش مؤدیان، بانک، تقسیمات کشوری، تقویم، snapshot کاتالوگ sstid"),
)
