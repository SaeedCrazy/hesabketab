"""ماژول `packs` — نصب‌کنندهٔ بستهٔ صنفی (hkpack/1): هر بخش مانیفست به PackApplier ماژول مالکش سپرده می‌شود.

لایهٔ L7؛ سند طراحی: ۰۵؛ ساخت: فاز ۳ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="packs",
    schema=None,
    layer=7,
    depends_on=frozenset(
        {
            "assets",
            "catalog",
            "core",
            "integrations",
            "inventory",
            "ledger",
            "parties",
            "payroll",
            "platform_link",
            "pos",
            "purchase",
            "ref",
            "reports",
            "rules",
            "sales",
            "tax",
            "treasury",
        }
    ),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("نصب‌کنندهٔ بستهٔ صنفی (hkpack/1): هر بخش مانیفست به PackApplier ماژول مالکش سپرده می‌شود"),
)
