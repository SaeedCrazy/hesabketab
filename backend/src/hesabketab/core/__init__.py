"""ماژول `core` — مستأجر، شرکت، شعبه، هویت، مجوز، نشست، ممیزی، شماره‌گذاری، تنظیمات، فایل، job، outbox، webhook،
اعلان، دستگاه.

لایهٔ L0؛ سند طراحی: ۰۲؛ ساخت: فاز ۱ (docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="core",
    layer=0,
    depends_on=frozenset({"ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.EDGE, Role.MIGRATE, Role.ASSISTANT}),
    summary=(
        "مستأجر، شرکت، شعبه، هویت، مجوز، نشست، ممیزی، شماره‌گذاری، تنظیمات، فایل، job، outbox، webhook، اعلان، دستگاه"
    ),
)
