"""ماژول `edge` — سیم‌کشی نقش edge: کلاینت همگام‌سازی بالادستی، رلهٔ فرمان، پیکربندی پل (سرور لبه v2).

سیم‌کشی نقش edge (لایهٔ ۹)؛ سند طراحی: ۰۱ §۵-۱۳؛ ساخت: v2 (فاز ۱۵)؛ پروتکل از فاز ۴ سازگار
(docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema=None,
    layer=9,
    depends_on=frozenset({"catalog", "core", "pos"}),
    enabled_in_roles=frozenset({Role.EDGE}),
    summary=("سیم‌کشی نقش edge: کلاینت همگام‌سازی بالادستی، رلهٔ فرمان، پیکربندی پل (سرور لبه v2)"),
)
