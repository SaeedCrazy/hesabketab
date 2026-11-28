"""ماژول `integrations` — درگاه و آداپتر بی‌حالت: SmsSender، PaymentGateway، MoadianTransport،
BankStatementFormat، RemoteSigner و llm.

لایهٔ L1؛ سند طراحی: ۰۱ §۵-۱؛ ساخت: فاز ۱ (پیامک OTP)، ۴ (پرداخت و بانک)، ۵ (مؤدیان)، ۹ (llm)
(docs/design/11-roadmap.md). فاز ۰ فقط شناسنامهٔ ماژول (`SPEC`) و اسکلت زیربسته‌ها را دارد.
"""

from hesabketab.kernel.modules import ModuleSpec, Role

SPEC = ModuleSpec(
    name="integrations",
    schema=None,
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.ASSISTANT}),
    summary=(
        "درگاه و آداپتر بی‌حالت: SmsSender، PaymentGateway، MoadianTransport، BankStatementFormat، RemoteSigner و llm"
    ),
)
