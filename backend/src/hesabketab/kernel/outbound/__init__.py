"""کلاینت خروجی HTTP با فهرست میزبان مجاز و نگهبان SSRF (۰۱ §۵-۹، D-19، INV-ARCH-10، INV-SEC-04)."""

from hesabketab.kernel.outbound.client import OutboundError, OutboundHttpClient, OutboundResponse
from hesabketab.kernel.outbound.policy import EgressDeniedError, EgressPolicy, EgressRefusal

__all__ = [
    "EgressDeniedError",
    "EgressPolicy",
    "EgressRefusal",
    "OutboundError",
    "OutboundHttpClient",
    "OutboundResponse",
]
