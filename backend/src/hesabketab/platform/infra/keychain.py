"""زنجیرهٔ کلید توسعه و ردیف keyring برای مراسم ریشه (۰۱ D-13؛ ADR 0018)."""

from __future__ import annotations

import json
from base64 import b64encode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.security.signers import FileSigner
from hesabketab.kernel.security.signing import DEVELOPMENT_PREFIX, SigningPurpose
from hesabketab.kernel.time.clock import SystemClock, utc_iso

__all__ = ["DevelopmentChain", "development_chain", "keyring_entry"]

_LIFETIME = timedelta(days=400)
_ROOTS = 3
_PURPOSES = (SigningPurpose.CONTROL, SigningPurpose.EXPORT, SigningPurpose.RULES)


@dataclass(frozen=True, slots=True)
class DevelopmentChain:
    signers: tuple[FileSigner, ...]
    roots: bytes  # `roots.json`: کلیدهای عمومی ریشه (HK_SIGNING__DEVELOPMENT_ROOTS_FILE)
    keyring: bytes  # `keyring.json`: keyring و امضای هر سه ریشه، همان شکل FileKeyringStore


def _entry(signer: FileSigner, now: datetime) -> dict[str, str]:
    return {
        "kid": signer.kid,
        "alg": "Ed25519",
        "purpose": signer.purpose.value,
        "pub": b64encode(signer.public).decode(),
        "not_before": utc_iso(now - timedelta(days=1)),
        "not_after": utc_iso(now + _LIFETIME),
    }


def keyring_entry(signer: FileSigner) -> str:
    """بخش عمومی کلید تازه برای keyring بعدی. تاریخ‌ها پیشنهادند و مراسم ریشه آن‌ها را تعیین می‌کند."""
    return json.dumps(_entry(signer, SystemClock().now()), indent=2)


def development_chain() -> DevelopmentChain:
    """سه ریشهٔ یک‌بارمصرف که keyring را امضا می‌کنند و دور ریخته می‌شوند. نام همه با `dev-` آغاز می‌شود، پس نصب واقعی
    هیچ‌کدام را نمی‌پذیرد."""
    now = SystemClock().now().astimezone(UTC)
    signers = tuple(FileSigner.generate(f"{DEVELOPMENT_PREFIX}{p.value}-1", p) for p in _PURPOSES)
    roots = {f"{DEVELOPMENT_PREFIX}root-{n}": Ed25519PrivateKey.generate() for n in range(1, _ROOTS + 1)}
    document = jcs(
        {
            "format": "hk-keyring/1",
            "version": 1,
            "issued_at": utc_iso(now),
            "keys": [_entry(s, now) for s in signers],
            "revoked": [],
        }
    )
    signatures = {"signatures": [{"root": n, "sig": b64encode(k.sign(document)).decode()} for n, k in roots.items()]}
    public = {"roots": [{"name": n, "pub": k.public_key().public_bytes_raw().hex()} for n, k in roots.items()]}
    keyring = {
        "keyring": b64encode(document).decode(),
        "signatures": b64encode(json.dumps(signatures).encode()).decode(),
    }
    return DevelopmentChain(signers, json.dumps(public, indent=2).encode(), json.dumps(keyring).encode())
