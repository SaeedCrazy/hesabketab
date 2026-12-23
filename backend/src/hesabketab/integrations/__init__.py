"""ماژول `integrations` — درگاه و آداپتر بی‌حالت: SmsSender، PaymentGateway، MoadianTransport،
BankStatementFormat، RemoteSigner و llm.

لایهٔ L1؛ سند طراحی: ۰۱ §۵-۱؛ ساخت: فاز ۱ (پیامک OTP)، ۴ (پرداخت و بانک)، ۵ (مؤدیان)، ۹ (llm)
(docs/design/11-roadmap.md). `SPEC` از هویت
ماژول و تکه‌های `_spec/<area>.py` ساخته می‌شود؛ این فایل با افزودن ناحیهٔ تازه عوض نمی‌شود.
"""

from hesabketab.kernel.modules import Role, compose_spec

SPEC = compose_spec(
    __name__,
    schema=None,
    layer=1,
    depends_on=frozenset({"core", "ref"}),
    enabled_in_roles=frozenset({Role.API, Role.WORKER, Role.ASSISTANT}),
    summary=(
        "درگاه و آداپتر بی‌حالت: SmsSender، PaymentGateway، MoadianTransport، BankStatementFormat، RemoteSigner و llm"
    ),
)
