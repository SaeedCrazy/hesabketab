"""باز کردن سند امضاشدهٔ کنترل: امضا ← درهم‌ساز ← محتوا ← زمان (INV-TEN-12؛ ۰۱ §۵-۱۱، ADR 0018).

پایگاه داده Ed25519 را نمی‌سنجد، پس این تنها سد است. تا امضا درست نباشد هیچ بخشی از متن سند خوانده نمی‌شود. بازهٔ اعتبار
کلید با زمان ساخت سند سنجیده می‌شود، نه زمان خواندن: آخرین نمای سالم پس از پایان عمر کلیدش هم باید کار کند، و کلید
لورفته را فهرست ابطال می‌بندد.
"""

from __future__ import annotations

import binascii
from base64 import b64decode
from datetime import timedelta
from hashlib import sha256
from typing import Self

from pydantic import ValidationError

from hesabketab.contracts.control.v1 import ControlBody, SignedDoc
from hesabketab.kernel.security.roots import accepts_development_keys, trusted_roots
from hesabketab.kernel.security.signing import (
    FileKeyringStore,
    Keyring,
    KeyringStore,
    Refusal,
    SigningPurpose,
    UntrustedDocumentError,
    strict_json,
    verify_with_key,
)
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["CLOCK_SKEW", "ControlDocuments", "keyring_store", "parse_signed", "signature_bytes"]

CLOCK_SKEW = timedelta(minutes=10)


def keyring_store(settings: Settings) -> KeyringStore:
    """keyring نصب‌شدهٔ همین فرایند. ریشه‌ها در خود برنامه‌اند و کلید توسعه فقط در dev و test پذیرفته است."""
    roots = trusted_roots(settings.deployment, settings.signing.development_roots_file)
    development = accepts_development_keys(settings.deployment)
    return FileKeyringStore(settings.signing.keyring_file, roots=roots, allow_development=development)


def parse_signed(raw: bytes) -> SignedDoc:
    """پاکت سند از پرونده یا کانال؛ هنوز هیچ اعتمادی به آن نیست."""
    try:
        return SignedDoc.model_validate(strict_json(raw))
    except ValidationError:
        raise UntrustedDocumentError(Refusal.MALFORMED, "this is not a signed control document") from None


def signature_bytes(doc: SignedDoc) -> bytes:
    try:
        return b64decode(doc.signature, validate=True)
    except (binascii.Error, ValueError):
        raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, "the signature is not base64") from None


class ControlDocuments:
    def __init__(self, keyrings: KeyringStore, clock: Clock | None = None) -> None:
        self._keyrings = keyrings
        self._clock = clock or SystemClock()

    @classmethod
    def from_settings(cls, settings: Settings, clock: Clock | None = None) -> Self:
        return cls(keyring_store(settings), clock)

    def keyring(self) -> Keyring | None:
        """keyring کنونی همین نصب. نسخهٔ تازه‌اش می‌تواند داوری دربارهٔ سند دیده‌شده را عوض کند."""
        return self._keyrings.load()

    def open[T: ControlBody](self, doc: SignedDoc, model: type[T]) -> T:
        if doc.format != model.FORMAT:
            raise UntrustedDocumentError(Refusal.WRONG_KIND, f"expected a {model.FORMAT} document")
        keyring = self._keyrings.load()
        if keyring is None:
            raise UntrustedDocumentError(Refusal.UNKNOWN_KEY, "no keyring is installed; it comes with the documents")
        found = keyring.keys.get(doc.kid)
        # ابطال، کاربرد و وجود کلید پیش از متن؛ بازهٔ اعتبار پس از آن، چون زمان ساخت درون متن است
        key = keyring.key(doc.kid, SigningPurpose.CONTROL, at=found.not_before if found else self._clock.now())
        raw = doc.body.encode()
        verify_with_key(raw, signature_bytes(doc), key.public)
        if sha256(raw).hexdigest() != doc.sha256:
            raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, "the digest does not match the document")
        content = strict_json(raw)
        if not isinstance(content, dict) or (content.get("format"), content.get("version")) != (
            doc.format,
            doc.version,
        ):
            raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, "the envelope names another document")
        try:
            body = model.model_validate(content)
        except ValidationError as exc:
            where = ", ".join(".".join(map(str, e["loc"])) or "document" for e in exc.errors(include_input=False)[:3])
            raise UntrustedDocumentError(Refusal.MALFORMED, f"invalid {model.FORMAT} document: {where}") from None
        keyring.key(doc.kid, SigningPurpose.CONTROL, at=body.made_at)
        if body.made_at > self._clock.now() + CLOCK_SKEW:
            raise UntrustedDocumentError(Refusal.NOT_YET_VALID, "the document is dated in the future")
        return body

    def trust(self, bundle: bytes) -> Keyring:
        """keyring تازه‌تر که همراه سندها آمده است؛ امضای ریشه‌ها و جلو رفتن نسخه را خود نگهدارنده می‌سنجد."""
        saved = strict_json(bundle)
        try:
            document = b64decode(saved["keyring"], validate=True)
            signatures = b64decode(saved["signatures"], validate=True)
        except (KeyError, TypeError, ValueError):
            raise UntrustedDocumentError(Refusal.MALFORMED, "this is not a keyring file") from None
        return self._keyrings.accept(document, signatures)
