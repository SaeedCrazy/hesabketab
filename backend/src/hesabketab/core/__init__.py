"""ماژول `core` — مستأجر، شرکت، شعبه، هویت، مجوز، نشست، ممیزی، شماره‌گذاری، تنظیمات، فایل، job، outbox، webhook،
اعلان، دستگاه.

لایهٔ L0؛ سند طراحی: ۰۲؛ ساخت: فاز ۱ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="core",
    schema="core",
    layer=0,
    depends_on=frozenset({"ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE, Role.ASSISTANT}),
    summary=(
        "مستأجر، شرکت، شعبه، هویت، مجوز، نشست، ممیزی، شماره‌گذاری، تنظیمات، فایل، job، outbox، webhook، اعلان، دستگاه"
    ),
)
