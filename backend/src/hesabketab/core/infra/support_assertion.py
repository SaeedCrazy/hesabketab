"""ادعای یک‌بارمصرف صفحهٔ کنترل برای ورود پشتیبانی: JWS فشردهٔ Ed25519 (۰۲ §۵.۵، INV-IMP-03؛ ADR 0018).

TLS دوطرفه می‌گوید چه ماشینی تماس گرفته است و این امضا می‌گوید کدام کارمند، با چه دلیلی، برای کدام کسب‌وکار. تا امضا درست
نباشد هیچ بخشی از محتوا خوانده نمی‌شود. سرآیند فقط همین سه فیلد را دارد: `crit`، `jwk` یا الگوریتم دیگر رد می‌شود، پس
فرستنده کلید یا روش سنجش را انتخاب نمی‌کند.
"""

from __future__ import annotations

import binascii
import re
from base64 import urlsafe_b64decode
from datetime import timedelta
from typing import Final, Self
from uuid import UUID

from pydantic import ValidationError

from hesabketab.contracts.control.v1 import SupportAssertion
from hesabketab.core.infra.tenancy_documents import keyring_store
from hesabketab.kernel.security.signing import (
    KeyringStore,
    Refusal,
    SigningPurpose,
    UntrustedDocumentError,
    strict_json,
    verify_with_key,
)
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["ASSERTION_TYPE", "LONGEST_LIFE", "MAX_ASSERTION", "SupportAssertions"]

ASSERTION_TYPE: Final = "hk-support+jwt"  # ادعا به‌جای هیچ JWT دیگری نمی‌نشیند و برعکس
LONGEST_LIFE = timedelta(seconds=60)
CLOCK_SKEW = timedelta(seconds=30)  # میان صفحهٔ کنترل و سلول؛ تکرار را `jti` می‌بندد، نه زمان
_FRESH_FACTOR = timedelta(minutes=15)  # عامل دوم کارمند، همان که از کاربر برای کار حساس خواسته می‌شود
MAX_ASSERTION = 8 * 1024
_COMPACT_RE = re.compile(r"([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)", re.ASCII)
_TYPE = "assertion"


class SupportAssertions:
    def __init__(self, keyrings: KeyringStore, clock: Clock | None = None) -> None:
        self._keyrings = keyrings
        self._clock = clock or SystemClock()

    @classmethod
    def from_settings(cls, settings: Settings, clock: Clock | None = None) -> Self:
        return cls(keyring_store(settings), clock)

    def open(self, assertion: str, *, tenant_id: UUID, cell_id: str) -> SupportAssertion:
        """ادعای درستِ همین سلول و همین کسب‌وکار. یک‌بارمصرف بودنش را درج نشست می‌سنجد (UNIQUE `assertion_jti`)."""
        parts = _COMPACT_RE.fullmatch(assertion) if len(assertion) <= MAX_ASSERTION else None
        if parts is None:
            raise UntrustedDocumentError(Refusal.MALFORMED, "this is not a compact JWS")
        header = strict_json(_decode(parts[1]))
        if not isinstance(header, dict) or header.keys() != {"alg", "kid", "typ"}:
            raise UntrustedDocumentError(Refusal.MALFORMED, "the header has exactly alg, kid and typ")
        if (header["alg"], header["typ"]) != ("EdDSA", ASSERTION_TYPE):
            raise UntrustedDocumentError(Refusal.WRONG_KIND, f"expected an EdDSA {ASSERTION_TYPE}")
        now = self._clock.now()
        keyring = self._keyrings.load()
        if keyring is None:
            raise UntrustedDocumentError(Refusal.UNKNOWN_KEY, "no keyring is installed; it comes with the documents")
        key = keyring.key(str(header["kid"]), SigningPurpose.CONTROL, at=now)
        verify_with_key(f"{parts[1]}.{parts[2]}".encode(), _decode(parts[3]), key.public)
        try:
            claims = SupportAssertion.model_validate(strict_json(_decode(parts[2])))
        except ValidationError as exc:
            where = ", ".join(".".join(map(str, e["loc"])) or _TYPE for e in exc.errors(include_input=False)[:3])
            raise UntrustedDocumentError(Refusal.MALFORMED, f"invalid assertion: {where}") from None
        if claims.aud != cell_id or claims.tenant_id != tenant_id:
            raise UntrustedDocumentError(Refusal.WRONG_TARGET, "the assertion is for another cell or workspace")
        _check_times(claims, now.timestamp())
        return claims


def _check_times(claims: SupportAssertion, now: float) -> None:
    skew = CLOCK_SKEW.total_seconds()
    if not 0 < claims.exp - claims.iat <= LONGEST_LIFE.total_seconds():
        raise UntrustedDocumentError(Refusal.MALFORMED, "an assertion lives at most 60 seconds")
    if claims.iat > now + skew:
        raise UntrustedDocumentError(Refusal.NOT_YET_VALID, "the assertion is dated in the future")
    if claims.exp + skew <= now:
        raise UntrustedDocumentError(Refusal.EXPIRED, "the assertion has expired")
    if not 0 <= claims.iat - claims.staff_mfa_at <= _FRESH_FACTOR.total_seconds():
        raise UntrustedDocumentError(Refusal.EXPIRED, "the second factor of the staff member is not recent")


def _decode(part: str) -> bytes:
    try:
        return urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError):
        raise UntrustedDocumentError(Refusal.MALFORMED, "a part is not base64url") from None
