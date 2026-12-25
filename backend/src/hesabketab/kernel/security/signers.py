"""امضاکننده: کلید خصوصی Ed25519 در پرونده‌ای که فقط مالکش می‌خواند (۰۱ §۵-۲۱؛ ADR 0018).

هر امضاکننده یک کاربرد دارد. کلید `control` فقط در صفحهٔ کنترل است و هیچ تنظیم صفحهٔ داده به آن اشاره نمی‌کند؛ تنها کلید
خصوصی صفحهٔ داده کلید `export` خود نصب است که مانیفست `.hkx` را امضا می‌کند. کلید در `repr`، لاگ و متن خطا نمی‌آید.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, Self

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hesabketab.kernel.security.signing import SigningPurpose, UntrustedDocumentError, strict_json

__all__ = ["FileSigner", "Signer", "SigningKeyError", "write_signing_key"]

_SEED_BYTES = 32


class SigningKeyError(RuntimeError):
    """پروندهٔ کلید امضا نیست، ناامن است یا برای کار دیگری است. متنش محتوای پرونده را ندارد."""


class Signer(Protocol):
    @property
    def kid(self) -> str: ...

    @property
    def purpose(self) -> SigningPurpose: ...

    def sign(self, message: bytes) -> bytes: ...


@dataclass(frozen=True, slots=True)
class FileSigner:
    kid: str
    purpose: SigningPurpose
    _pair: Ed25519PrivateKey = field(repr=False)

    @property
    def public(self) -> bytes:
        return self._pair.public_key().public_bytes_raw()

    def sign(self, message: bytes) -> bytes:
        return self._pair.sign(message)

    @classmethod
    def generate(cls, kid: str, purpose: SigningPurpose) -> Self:
        return cls(kid, purpose, Ed25519PrivateKey.generate())

    @classmethod
    def load(cls, path: Path, *, purpose: SigningPurpose) -> Self:
        """پرونده‌ای که گروه یا دیگران بخوانند، یا کلید کاربرد دیگری، پذیرفته نیست."""
        try:
            with path.open("rb") as source:
                if sys.platform != "win32" and stat.S_IMODE(os.fstat(source.fileno()).st_mode) & 0o077:
                    raise SigningKeyError(f"{path} is readable by others; run chmod 600")
                doc = strict_json(source.read(4096))
        except OSError as exc:
            raise SigningKeyError(f"cannot read the signing key file {path}: {exc.strerror}") from None
        except UntrustedDocumentError:
            raise SigningKeyError(f"{path} is not a signing key file") from None
        try:
            kid, found, seed = doc["kid"], SigningPurpose(doc["purpose"]), bytes.fromhex(doc["seed"])
            if doc["alg"] != "Ed25519" or not isinstance(kid, str) or len(seed) != _SEED_BYTES:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise SigningKeyError(f"{path} is not a signing key file") from None
        if found is not purpose:
            raise SigningKeyError(f"{path} signs {found} documents, not {purpose}")
        return cls(kid, found, Ed25519PrivateKey.from_private_bytes(seed))


def write_signing_key(path: Path, signer: FileSigner) -> None:
    """کلید تازه با دسترسی 0600. کلید موجود هرگز جایگزین نمی‌شود."""
    content = {
        "alg": "Ed25519",
        "kid": signer.kid,
        "purpose": signer.purpose.value,
        "seed": signer._pair.private_bytes_raw().hex(),
    }
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(content, out)
        out.flush()
        os.fsync(out.fileno())
