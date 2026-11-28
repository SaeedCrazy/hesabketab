"""ماژول `platform` — صفحهٔ کنترل (پایگاه دادهٔ جدای platform): مستأجر، پلن، صورتحساب، لایسنس، انتشار قواعد،
پشتیبانی.

صفحهٔ کنترل؛ سند طراحی: ۰۹؛ ساخت: فاز ۱ (حداقلی، CLI)، فاز ۸ (کامل) (docs/design/11-roadmap.md). فاز ۰ فقط
شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Plane, Role

SPEC = ModuleSpec(
    name="platform",
    schema="platform",
    layer=0,
    depends_on=frozenset(),
    enabled_in_roles=frozenset({Role.PLATFORM_API, Role.PLATFORM_WORKER, Role.MIGRATE}),
    plane=Plane.CONTROL,
    summary=("صفحهٔ کنترل (پایگاه دادهٔ جدای platform): مستأجر، پلن، صورتحساب، لایسنس، انتشار قواعد، پشتیبانی"),
)
