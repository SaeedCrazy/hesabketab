"""ماژول `platform_link` — پیوند بی‌حالت سلول با صفحهٔ کنترل: PlatformSync، مشترک uplink، لنگر ممیزی، ادعای ورود
به‌جای کاربر.

لایهٔ L1؛ سند طراحی: ۰۱ §۵-۱۱؛ ساخت: فاز ۱ (حداقلی)، فاز ۸ (کامل) (docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema=None,
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER}),
    summary=("پیوند بی‌حالت سلول با صفحهٔ کنترل: PlatformSync، مشترک uplink، لنگر ممیزی، ادعای ورود به‌جای کاربر"),
)
