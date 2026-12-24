"""ریشه‌ها، keyring و بستهٔ امضاشدهٔ آزمون. همهٔ کلیدها هر بار تازه ساخته می‌شوند و هیچ‌جا ذخیره نمی‌شوند."""

from __future__ import annotations

import io
import json
import zipfile
from base64 import b64encode
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.security.hksb import HksbKind, HksbSigner, write_hksb
from hesabketab.kernel.security.signing import Keyring, RootKey, SigningPurpose

NOW = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
FILES = {"payload/rules.json": b'{"a":1}', "payload/fa/متن.txt": "سلام".encode()}


class KeyPair:
    def __init__(self) -> None:
        self._private = Ed25519PrivateKey.generate()
        self.public = self._private.public_key().public_bytes_raw()

    def sign(self, message: bytes) -> bytes:
        return self._private.sign(message)


@dataclass(frozen=True)
class Online:
    kid: str
    purpose: SigningPurpose
    pair: KeyPair
    not_before: str = "2026-01-01"
    not_after: str = "2027-12-31"

    def entry(self) -> dict[str, Any]:
        return {
            "kid": self.kid,
            "purpose": self.purpose,
            "alg": "Ed25519",
            "pub": b64encode(self.pair.public).decode(),
            "not_before": self.not_before,
            "not_after": self.not_after,
        }


class Authority:
    """سه ریشه و یک کلید برخط برای هر کاربرد."""

    def __init__(self, *, prefix: str = "root") -> None:
        self.pairs = {f"{prefix}-{n}": KeyPair() for n in (1, 2, 3)}
        self.roots = tuple(RootKey(name, pair.public) for name, pair in self.pairs.items())
        self.online = {p: Online(f"{p.value}-2026-a", p, KeyPair()) for p in SigningPurpose}

    def document(self, version: int = 1, **changes: Any) -> bytes:
        body: dict[str, Any] = {
            "format": "hk-keyring/1",
            "version": version,
            "issued_at": "2026-01-01T00:00:00Z",
            "keys": [key.entry() for key in self.online.values()],
            "revoked": [],
        }
        return jcs(body | changes)

    def signatures(self, document: bytes, signers: Sequence[str] | None = None) -> bytes:
        names = signers if signers is not None else list(self.pairs)[:2]
        listed = [{"root": n, "sig": b64encode(self.pairs[n].sign(document)).decode()} for n in names]
        return json.dumps({"signatures": listed}).encode()

    def keyring(self, version: int = 1, **changes: Any) -> Keyring:
        document = self.document(version, **changes)
        return Keyring.verify(document, self.signatures(document), roots=self.roots)

    def package(
        self,
        kind: HksbKind = HksbKind.RULES,
        files: Mapping[str, bytes] | None = None,
        *,
        purpose: SigningPurpose = SigningPurpose.RULES,
        **options: Any,
    ) -> bytes:
        key = self.online[purpose]
        target = io.BytesIO()
        values: dict[str, Any] = {
            "signer": HksbSigner("online", key.kid),
            "sign": key.pair.sign,
            "signed_at": NOW,
            "files": FILES if files is None else files,
        }
        write_hksb(target, kind=kind, **(values | options))
        return target.getvalue()


def rezip(blob: bytes, changes: Mapping[str, bytes | None], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    """همان بسته با پرونده‌های عوض‌شده، افزوده یا (با None) برداشته‌شده؛ امضا دست نمی‌خورد."""
    with zipfile.ZipFile(io.BytesIO(blob)) as source:
        entries: dict[str, bytes | None] = {name: source.read(name) for name in source.namelist()}
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression) as out:
        for name, content in (entries | dict(changes)).items():
            if content is not None:
                out.writestr(name, content)
    return target.getvalue()
