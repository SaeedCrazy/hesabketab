"""زنجیرهٔ کلید امضا: ریشه‌های آفلاین ← keyring ← کلید برخط (۰۱ D-13، §۵-۲۱، INV-OPS-07).

سه کلید ریشهٔ Ed25519 آفلاین‌اند و فقط `keyring.json` را امضا می‌کنند؛ دست‌کم دو امضای درست از سه ریشه لازم است.
keyring کلیدهای برخط را با کاربرد و بازهٔ اعتبارشان می‌آورد و نسخه‌اش هرگز کم نمی‌شود: keyring کهنه می‌تواند کلید
باطل‌شده را زنده کند. امضا روی بایت‌های دقیق سند است، نه روی بازنویسی آن؛ پس سند پیش از راستی‌آزمایی تجزیه نمی‌شود.
"""

from __future__ import annotations

import binascii
import json
import re
from base64 import b64decode, b64encode
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, override

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from hesabketab.kernel.security._files import exclusive, replace_file
from hesabketab.kernel.time.clock import Clock, SystemClock, to_utc

__all__ = [
    "ROOT_THRESHOLD",
    "FileKeyringStore",
    "Keyring",
    "KeyringStore",
    "Refusal",
    "RootKey",
    "SigningKey",
    "SigningPurpose",
    "UntrustedDocumentError",
    "strict_json",
    "verify_detached",
    "verify_with_key",
]

ROOT_THRESHOLD = 2
DEVELOPMENT_PREFIX = "dev-"
_PUBLIC_KEY_BYTES = 32
_SIGNATURE_BYTES = 64
_KID_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{1,79}")
_MAX_KEYRING_BYTES = 256 * 1024
_MAX_SIGNATURES = 32  # هر امضا یک سنجش روی کل سند است و این فهرست را هر کسی می‌نویسد


class SigningPurpose(StrEnum):
    """کاربرد کلید برخط (`keyring.json`). کلید هر کاربرد فقط همان نوع سند را امضا می‌کند."""

    RELEASE = "release"
    LICENSE = "license"
    RULES = "rules"
    CONTROL = "control"
    EXPORT = "export"


class Refusal(StrEnum):
    """دلیل رد؛ برای پیام CLI، لاگ و آزمون. به کلاینت بیرونی گفته نمی‌شود."""

    MALFORMED = "malformed"
    BAD_SIGNATURE = "bad_signature"
    TOO_FEW_ROOTS = "too_few_roots"
    ROLLBACK = "rollback"
    DEVELOPMENT_KEY = "development_key"
    UNKNOWN_KEY = "unknown_key"
    REVOKED = "revoked"
    WRONG_PURPOSE = "wrong_purpose"
    NOT_YET_VALID = "not_yet_valid"
    EXPIRED = "expired"
    WRONG_KIND = "wrong_kind"
    WRONG_TARGET = "wrong_target"  # سند درستِ سلول یا کسب‌وکار دیگر
    UNSAFE_ARCHIVE = "unsafe_archive"
    CONTENT_MISMATCH = "content_mismatch"


class UntrustedDocumentError(ValueError):
    """سند، keyring یا بسته پذیرفته نیست. `reason` دلیل ماشین‌خوان است."""

    def __init__(self, reason: Refusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RootKey:
    name: str
    public: bytes

    def __post_init__(self) -> None:
        if not _KID_RE.fullmatch(self.name) or len(self.public) != _PUBLIC_KEY_BYTES:
            raise ValueError("a root key is a name and a 32-byte Ed25519 public key")

    @property
    def is_development(self) -> bool:
        return self.name.startswith(DEVELOPMENT_PREFIX)


@dataclass(frozen=True, slots=True)
class SigningKey:
    kid: str
    purpose: SigningPurpose
    public: bytes
    not_before: datetime
    not_after: datetime  # پایان انحصاری


@dataclass(frozen=True, slots=True)
class Keyring:
    """keyring راستی‌آزمایی‌شده. سازنده‌اش فقط `verify` است؛ `document` و `signatures` برای ذخیره و بازبینی
    دوباره‌اند.
    """

    version: int
    issued_at: datetime
    keys: Mapping[str, SigningKey]
    revoked: frozenset[str]
    roots: tuple[RootKey, ...]
    allow_development: bool
    document: bytes = field(repr=False)
    signatures: bytes = field(repr=False)

    @classmethod
    def verify(
        cls, document: bytes, signatures: bytes, *, roots: Sequence[RootKey], allow_development: bool = False
    ) -> Keyring:
        """`document`: بایت‌های `keyring.json`؛ `signatures`: بایت‌های `keyring.sig`. کلید توسعه فقط با پرچم صریح
        پذیرفته است.
        """
        if len(document) > _MAX_KEYRING_BYTES or len(signatures) > _MAX_KEYRING_BYTES:
            raise UntrustedDocumentError(Refusal.MALFORMED, "the keyring is too large")
        _check_roots(roots, allow_development=allow_development)
        valid = _valid_roots(document, signatures, roots)
        if len(valid) < ROOT_THRESHOLD:
            raise UntrustedDocumentError(
                Refusal.TOO_FEW_ROOTS,
                f"the keyring has {len(valid)} valid root signatures, {ROOT_THRESHOLD} are needed",
            )
        # تجزیه فقط پس از امضای درست
        version, issued_at, keys, revoked = _parse_keyring(document)
        if not allow_development and any(kid.startswith(DEVELOPMENT_PREFIX) for kid in keys):
            raise UntrustedDocumentError(Refusal.DEVELOPMENT_KEY, "development keys are not accepted here")
        return cls(
            version=version,
            issued_at=issued_at,
            keys=MappingProxyType(keys),
            revoked=revoked,
            roots=tuple(roots),
            allow_development=allow_development,
            document=document,
            signatures=signatures,
        )

    def successor(self, document: bytes, signatures: bytes) -> Keyring:
        """keyring تازه‌تر با همان ریشه‌ها. نسخهٔ کمتر، یا همان نسخه با محتوای دیگر، برگشت است و رد می‌شود."""
        candidate = Keyring.verify(document, signatures, roots=self.roots, allow_development=self.allow_development)
        if candidate.version < self.version or (candidate.version == self.version and document != self.document):
            raise UntrustedDocumentError(
                Refusal.ROLLBACK, f"keyring version {candidate.version} does not follow version {self.version}"
            )
        return self if candidate.version == self.version else candidate

    def key(self, kid: str, purpose: SigningPurpose, *, at: datetime) -> SigningKey:
        found = self.keys.get(kid)
        if kid in self.revoked:
            raise UntrustedDocumentError(Refusal.REVOKED, f"key {kid!r} has been revoked")
        if found is None:
            raise UntrustedDocumentError(Refusal.UNKNOWN_KEY, f"key {kid!r} is not in the keyring")
        if found.purpose is not purpose:
            raise UntrustedDocumentError(
                Refusal.WRONG_PURPOSE, f"key {kid!r} signs {found.purpose} documents, not {purpose}"
            )
        moment = to_utc(at)
        if moment < found.not_before:
            raise UntrustedDocumentError(Refusal.NOT_YET_VALID, f"key {kid!r} is not valid yet")
        if moment >= found.not_after:
            raise UntrustedDocumentError(Refusal.EXPIRED, f"key {kid!r} has expired")
        return found


def verify_detached(
    document: bytes,
    signature: bytes,
    kid: str,
    keyring: Keyring,
    *,
    purpose: SigningPurpose,
    at: datetime | None = None,
    clock: Clock | None = None,
) -> None:
    """امضای جدا روی بایت‌های دقیق سند. `at` زمان امضا در خود سند است (بسته‌ای که دیر نصب می‌شود)؛ بی آن، اکنون."""
    key = keyring.key(kid, purpose, at=at or (clock or SystemClock()).now())
    verify_with_key(document, signature, key.public)


def verify_with_key(document: bytes, signature: bytes, public: bytes) -> None:
    """امضای Ed25519 با کلیدی که فراخوان از راه دیگری به آن اعتماد دارد (ریشه، نصب، نشست عامل)."""
    if len(signature) != _SIGNATURE_BYTES:
        raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, "an Ed25519 signature is 64 bytes")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, document)
    except (InvalidSignature, ValueError):
        raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, "the signature does not match the document") from None


def _check_roots(roots: Sequence[RootKey], *, allow_development: bool) -> None:
    if len({r.name for r in roots}) != len(roots) or len({r.public for r in roots}) != len(roots):
        raise ValueError("root keys must be distinct")
    if len(roots) < ROOT_THRESHOLD:
        raise UntrustedDocumentError(Refusal.TOO_FEW_ROOTS, "this build trusts too few root keys")
    if not allow_development and any(r.is_development for r in roots):
        raise UntrustedDocumentError(Refusal.DEVELOPMENT_KEY, "development root keys are not accepted here")


def _valid_roots(document: bytes, signatures: bytes, roots: Iterable[RootKey]) -> set[str]:
    """نام ریشه‌هایی که سند را درست امضا کرده‌اند؛ دو امضا از یک ریشه یکی شمرده می‌شود."""
    by_name = {r.name: r for r in roots}
    entries = strict_json(signatures)
    listed = entries.get("signatures") if isinstance(entries, dict) else None
    if not isinstance(listed, list) or not all(isinstance(e, dict) for e in listed) or len(listed) > _MAX_SIGNATURES:
        raise UntrustedDocumentError(Refusal.MALFORMED, "keyring.sig is malformed")
    valid: set[str] = set()
    for entry in listed:
        root = by_name.get(str(entry.get("root")))
        if root is None:
            continue
        try:
            verify_with_key(document, _base64(entry.get("sig")), root.public)
        except UntrustedDocumentError:
            continue
        valid.add(root.name)
    return valid


def _parse_keyring(document: bytes) -> tuple[int, datetime, dict[str, SigningKey], frozenset[str]]:
    doc = strict_json(document)
    try:
        if not isinstance(doc, dict):
            raise TypeError("not an object")
        version = doc["version"]
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("version must be a positive integer")
        if not isinstance(doc["keys"], list):
            raise TypeError("keys must be a list")
        keys: dict[str, SigningKey] = {}
        for entry in doc["keys"]:
            key = _parse_key(entry)
            if keys.setdefault(key.kid, key) is not key:
                raise ValueError(f"duplicate kid {key.kid!r}")
        revoked = doc.get("revoked", [])
        if not isinstance(revoked, list) or not all(isinstance(k, str) for k in revoked):
            raise ValueError("revoked must be a list of kids")
        return version, _moment(doc["issued_at"]), keys, frozenset(revoked)
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:  # Overflow: سال ۹۹۹۹ به‌علاوهٔ یک روز
        if isinstance(exc, UntrustedDocumentError):
            raise
        raise UntrustedDocumentError(Refusal.MALFORMED, f"keyring.json is malformed: {exc}") from exc


def _parse_key(entry: Mapping[str, Any]) -> SigningKey:
    kid = entry["kid"]
    if not isinstance(kid, str) or not _KID_RE.fullmatch(kid):
        raise ValueError("invalid kid")
    if entry["alg"] != "Ed25519":
        raise ValueError(f"key {kid!r} has an unsupported algorithm")
    public = _base64(entry["pub"])
    if len(public) != _PUBLIC_KEY_BYTES:
        raise ValueError(f"key {kid!r} is not a 32-byte Ed25519 public key")
    not_before, not_after = _moment(entry["not_before"]), _moment(entry["not_after"], end=True)
    if not_before >= not_after:
        raise ValueError(f"key {kid!r} has an empty validity range")
    return SigningKey(kid, SigningPurpose(entry["purpose"]), public, not_before, not_after)


def _moment(value: object, *, end: bool = False) -> datetime:
    """تاریخ (کل آن روز UTC) یا لحظهٔ UTC. تاریخ پایان خود آن روز را هم در بر دارد."""
    if not isinstance(value, str):
        raise TypeError("a date must be text")
    if len(value) == len("2027-01-10"):
        day = datetime.combine(date.fromisoformat(value), time.min, tzinfo=UTC)
        return day + timedelta(days=1) if end else day
    return to_utc(datetime.fromisoformat(value))


def _base64(value: object) -> bytes:
    if not isinstance(value, str):
        raise UntrustedDocumentError(Refusal.MALFORMED, "expected base64 text")
    try:
        return b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise UntrustedDocumentError(Refusal.MALFORMED, "invalid base64") from None


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def strict_json(raw: bytes) -> Any:
    """JSON بی کلید تکراری و بی NaN: دو تجزیه‌گر نباید از یک سند امضاشده دو چیز بخوانند."""
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except (ValueError, RecursionError) as exc:
        raise UntrustedDocumentError(Refusal.MALFORMED, "the document is not valid JSON") from exc


class KeyringStore(Protocol):
    """نگهدارندهٔ آخرین keyring دیده‌شده؛ بی آن حفاظت از برگشت فقط تا پایان فرایند است."""

    def load(self) -> Keyring | None: ...

    def accept(self, document: bytes, signatures: bytes) -> Keyring: ...


class FileKeyringStore(KeyringStore):
    """آخرین keyring در یک پروندهٔ محلی. هر بار خواندن امضای ریشه‌ها دوباره بررسی می‌شود؛ پروندهٔ دستکاری‌شده رد
    می‌شود.
    """

    def __init__(self, path: Path, *, roots: Sequence[RootKey], allow_development: bool = False) -> None:
        self._path = path
        self._roots = tuple(roots)
        self._allow_development = allow_development

    @override
    def load(self) -> Keyring | None:
        try:
            saved = strict_json(self._path.read_bytes())
        except FileNotFoundError:
            return None
        if not isinstance(saved, dict):
            raise UntrustedDocumentError(Refusal.MALFORMED, "the stored keyring is malformed")
        return self._verify(_base64(saved.get("keyring")), _base64(saved.get("signatures")))

    @override
    def accept(self, document: bytes, signatures: bytes) -> Keyring:
        """keyring همراه یک بسته یا کانال کنترل. فقط نسخهٔ بالاتر ذخیره می‌شود و نسخهٔ پایین‌تر خطاست.

        خواندن، سنجش و نوشتن زیر یک قفل است: دو پذیرش هم‌زمان نباید نسخهٔ کهنه را بنشانند و کلید باطل‌شده را زنده کنند.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(self._path):
            current = self.load()
            if current is None:
                accepted = self._verify(document, signatures)
            else:
                accepted = current.successor(document, signatures)
            if accepted is not current:
                self._save(accepted)
        return accepted

    def _verify(self, document: bytes, signatures: bytes) -> Keyring:
        return Keyring.verify(document, signatures, roots=self._roots, allow_development=self._allow_development)

    def _save(self, keyring: Keyring) -> None:
        content = json.dumps(
            {
                "keyring": b64encode(keyring.document).decode(),
                "signatures": b64encode(keyring.signatures).decode(),
            }
        )
        replace_file(self._path, content.encode())
