"""ماژول `ledger` — دفتر کل: PostingRequest، کدینگ و ابعاد، سند، سال و دوره، تسعیر ارز، مقادیر کنترلی.

لایهٔ L3؛ سند طراحی: ۰۳؛ ساخت: فاز ۱ (docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema="ledger",
    layer=3,
    depends_on=frozenset({"core", "parties", "ref", "rules"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("دفتر کل: PostingRequest، کدینگ و ابعاد، سند، سال و دوره، تسعیر ارز، مقادیر کنترلی"),
)
