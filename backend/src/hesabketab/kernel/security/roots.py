"""کلیدهای عمومی ریشه (۰۱ D-13). فقط بخش عمومی در کد است؛ کلید خصوصی ریشه‌ها آفلاین و با Shamir ۳ از ۵ نگه داشته
می‌شود.

تا مراسم ساخت کلید ریشه (پیش از نخستین نصب واقعی) فهرست خالی است و نصب saas، onprem و edge هیچ بسته‌ای را نمی‌پذیرد.
کلید توسعه را `hk control keygen --dev` می‌سازد، نامش با `dev-` آغاز می‌شود و فقط در استقرار dev و test پذیرفته است.
"""

from __future__ import annotations

from pathlib import Path

from hesabketab.kernel.security.signing import Refusal, RootKey, UntrustedDocumentError, strict_json
from hesabketab.kernel.settings import Deployment

__all__ = ["PRODUCTION_ROOTS", "accepts_development_keys", "read_roots", "trusted_roots"]

PRODUCTION_ROOTS: tuple[RootKey, ...] = ()


def accepts_development_keys(deployment: Deployment) -> bool:
    return deployment in {"dev", "test"}


def trusted_roots(deployment: Deployment, development: Path | None = None) -> tuple[RootKey, ...]:
    """ریشه‌هایی که این استقرار می‌پذیرد. پروندهٔ ریشهٔ توسعه بیرون از dev و test خطاست، نه نادیده."""
    if development is None:
        return PRODUCTION_ROOTS
    if not accepts_development_keys(deployment):
        raise UntrustedDocumentError(Refusal.DEVELOPMENT_KEY, f"{deployment} trusts only the built-in root keys")
    return read_roots(development)


def read_roots(path: Path) -> tuple[RootKey, ...]:
    """`{"roots": [{"name": "dev-root-1", "pub": "<64 hex digits>"}]}`: کلیدهای عمومی، نه خصوصی."""
    doc = strict_json(path.read_bytes())
    try:
        return tuple(RootKey(entry["name"], bytes.fromhex(entry["pub"])) for entry in doc["roots"])
    except (KeyError, TypeError, ValueError) as exc:
        raise UntrustedDocumentError(Refusal.MALFORMED, "the root key file is malformed") from exc
