"""ماژول `platform_link` — پیوند بی‌حالت سلول با صفحهٔ کنترل: PlatformSync، مشترک uplink، لنگر ممیزی، ادعای ورود
به‌جای کاربر.

لایهٔ L1؛ سند طراحی: ۰۱ §۵-۱۱؛ ساخت: فاز ۱ (حداقلی)، فاز ۸ (کامل) (docs/design/11-roadmap.md). فاز ۰ فقط
شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="platform_link",
    schema=None,
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER}),
    summary=("پیوند بی‌حالت سلول با صفحهٔ کنترل: PlatformSync، مشترک uplink، لنگر ممیزی، ادعای ورود به‌جای کاربر"),
)
