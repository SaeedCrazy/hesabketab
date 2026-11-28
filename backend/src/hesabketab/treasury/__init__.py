"""ماژول `treasury` — صندوق، بانک، چک صیادی، کارتخوان، درگاه، تنخواه، مغایرت، اقلام باز اشخاص.

لایهٔ L4؛ سند طراحی: ۰۶؛ ساخت: فاز ۴ (docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت
زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="treasury",
    schema="treasury",
    layer=4,
    depends_on=frozenset({"core", "integrations", "ledger", "parties", "ref", "rules", "tax"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.SCHEDULER, Role.MIGRATE}),
    summary=("صندوق، بانک، چک صیادی، کارتخوان، درگاه، تنخواه، مغایرت، اقلام باز اشخاص"),
)
