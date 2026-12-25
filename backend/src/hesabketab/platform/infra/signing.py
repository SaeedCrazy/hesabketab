"""امضای سندهای کانال کنترل (۰۹ §۵-۶؛ ADR 0018). کلید در پرونده است؛ نگهدارندهٔ راز (OpenBao) همین Protocol را دارد."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Iterable
from hashlib import sha256
from typing import Protocol, override

from hesabketab.contracts.control.v1 import ControlBody, SignedDoc
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.security.signers import Signer
from hesabketab.kernel.security.signing import SigningPurpose, strict_json

__all__ = ["DocumentSigner", "KeyedDocumentSigner", "body_bytes"]


class DocumentSigner(Protocol):
    def sign(self, body: bytes, purpose: SigningPurpose) -> SignedDoc:
        """`body` متن JCS سند است و دقیقاً همان بایت‌ها امضا می‌شود."""
        ...


def body_bytes(document: ControlBody) -> bytes:
    """متن امضاشدنی یک سند؛ `mode="json"` تا زمان‌ها و شناسه‌ها همان متنی باشند که گیرنده می‌خواند."""
    return jcs(document)


class KeyedDocumentSigner(DocumentSigner):
    """برای هر کاربرد یک کلید."""

    def __init__(self, signers: Iterable[Signer]) -> None:
        self._signers = {s.purpose: s for s in signers}

    @override
    def sign(self, body: bytes, purpose: SigningPurpose) -> SignedDoc:
        signer = self._signers.get(purpose)
        if signer is None:
            raise LookupError(f"there is no signing key for {purpose} documents")
        head = strict_json(body)
        return SignedDoc(
            format=head["format"],
            version=head["version"],
            body=body.decode(),
            sha256=sha256(body).hexdigest(),
            signature=b64encode(signer.sign(body)).decode(),
            kid=signer.kid,
        )
