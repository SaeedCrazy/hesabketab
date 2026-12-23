"""ماژول `platform` — صفحهٔ کنترل (پایگاه دادهٔ جدای platform): مستأجر، پلن، صورتحساب، لایسنس، انتشار قواعد،
پشتیبانی.

صفحهٔ کنترل؛ سند طراحی: ۰۹؛ ساخت: فاز ۱ (حداقلی، CLI)، فاز ۸ (کامل) (docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Plane, Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="platform",
    layer=0,
    depends_on=frozenset(),
    enabled_in_roles=frozenset({Role.PLATFORM_API, Role.PLATFORM_WORKER, Role.MIGRATE}),
    plane=Plane.CONTROL,
    summary=("صفحهٔ کنترل (پایگاه دادهٔ جدای platform): مستأجر، پلن، صورتحساب، لایسنس، انتشار قواعد، پشتیبانی"),
)
