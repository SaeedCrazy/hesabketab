"""ماژول `ledger` — دفتر کل: PostingRequest، کدینگ و ابعاد، سند، سال و دوره، تسعیر ارز، مقادیر کنترلی.

لایهٔ L3؛ سند طراحی: ۰۳؛ ساخت: فاز ۱ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="ledger",
    schema="ledger",
    layer=3,
    depends_on=frozenset({"core", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("دفتر کل: PostingRequest، کدینگ و ابعاد، سند، سال و دوره، تسعیر ارز، مقادیر کنترلی"),
)
