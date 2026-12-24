"""رمزنگاری پاکتی رازها (۰۱ §۵-۲۱، INV-SEC-03).

هر راز با یک کلید داده (DEK) تصادفی و AES-256-GCM رمز می‌شود و DEK با کلید مستأجر (KEK) پیچیده می‌شود. جای راز در
پایگاه داده (مستأجر، جدول، ردیف، ستون) و کاربردش دادهٔ احراز‌شدهٔ هر دو لایه است؛ پس رمزنوشته‌ای که به ردیف، ستون یا
مستأجر دیگری کپی شود باز نمی‌شود. اینجا فقط قالب و قرارداد است؛ نگهدارندهٔ کلید در `local_keys` است و آداپتر OpenBao
همین `KeyManager` را پیاده می‌کند.
"""

from __future__ import annotations

import binascii
import json
import re
from base64 import b64decode, b64encode
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, Self, cast, get_args
from uuid import UUID

from hesabketab.kernel.canonical import jcs

__all__ = [
    "KeyDestroyedError",
    "KeyManager",
    "KeyManagerError",
    "KeyPurpose",
    "KmsKind",
    "SealAad",
    "SealedBlob",
    "Signer",
    "UnsealError",
]

KmsKind = Literal["openbao", "local", "dpapi"]
SignatureAlg = Literal["RS256", "PS256", "EdDSA"]
NONCE_BYTES = 12
_BLOB_FORMAT = 1
_KEY_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?")


class KeyPurpose(StrEnum):
    """کاربرد راز مهرشده. کاربرد کلیدهای امضا مجموعهٔ جداست: `signing.SigningPurpose`."""

    MOADIAN_PRIVATE_KEY = "moadian_pk"
    GATEWAY_CREDENTIAL = "gateway_cred"
    SMS_CREDENTIAL = "sms_cred"
    WEBHOOK_SECRET = "webhook_secret"  # noqa: S105 — نام کاربرد است، نه راز
    BANK_TOKEN = "bank_token"  # noqa: S105 — نام کاربرد است، نه راز
    LLM_API_KEY = "llm_api_key"
    GENERIC = "generic"


class KeyManagerError(RuntimeError):
    """نگهدارندهٔ کلید در دسترس یا درست پیکربندی نشده است."""


class UnsealError(KeyManagerError):
    """رمزنوشته با این کلید، جا یا کاربرد باز نمی‌شود. پیام نمی‌گوید کدام یک نادرست بود."""


class KeyDestroyedError(KeyManagerError):
    """KEK مستأجر نابود شده است: رازهایش دیگر باز نمی‌شوند و راز تازه‌ای هم مهر نمی‌شود."""


@dataclass(frozen=True, slots=True)
class SealAad:
    """جای راز؛ مانع جابه‌جایی رمزنوشته میان ردیف‌ها و مستأجرها."""

    tenant_id: UUID | None
    table: str
    row_id: UUID
    column: str

    def __post_init__(self) -> None:
        if not _IDENTIFIER_RE.fullmatch(self.table) or not _IDENTIFIER_RE.fullmatch(self.column):
            raise ValueError("SealAad needs a table and a column name")

    def bind(self, purpose: KeyPurpose, *, kms: KmsKind, key_id: str, key_version: int) -> bytes:
        """بایت‌های AAD هر دو لایه. کلید و نسخه هم هستند تا سرآیند رمزنوشته بی‌صدا عوض نشود."""
        return jcs(
            {
                "tenant_id": self.tenant_id,
                "table": self.table,
                "row_id": self.row_id,
                "column": self.column,
                "purpose": purpose,
                "kms": kms,
                "key_id": key_id,
                "key_version": key_version,
            }
        )


@dataclass(frozen=True, slots=True)
class SealedBlob:
    kms: KmsKind
    key_id: str  # مثل hk-tenant-<uuid>
    key_version: int
    alg: Literal["AES-256-GCM"]
    nonce: bytes
    wrapped_dek: bytes
    ciphertext: bytes

    def __post_init__(self) -> None:
        if self.kms not in get_args(KmsKind) or self.alg != "AES-256-GCM":
            raise ValueError("unsupported sealed blob")
        if not _KEY_ID_RE.fullmatch(self.key_id) or self.key_version < 1 or len(self.nonce) != NONCE_BYTES:
            raise ValueError("malformed sealed blob")

    def dump(self) -> bytes:
        """بایت‌های ستون `*_sealed`: JSON کوچک نسخه‌دار، بی هیچ متن ساده."""
        return jcs(
            {
                "v": _BLOB_FORMAT,
                "kms": self.kms,
                "key_id": self.key_id,
                "key_version": self.key_version,
                "alg": self.alg,
                "nonce": b64encode(self.nonce).decode(),
                "wrapped_dek": b64encode(self.wrapped_dek).decode(),
                "ciphertext": b64encode(self.ciphertext).decode(),
            }
        )

    @classmethod
    def load(cls, raw: bytes) -> Self:
        try:
            doc = json.loads(raw)
            if not isinstance(doc, dict) or doc.pop("v", None) != _BLOB_FORMAT:
                raise UnsealError("unsupported sealed blob format")
            return cls(
                kms=cast("KmsKind", doc["kms"]),
                key_id=str(doc["key_id"]),
                key_version=int(doc["key_version"]),
                alg=doc["alg"],
                nonce=b64decode(doc["nonce"], validate=True),
                wrapped_dek=b64decode(doc["wrapped_dek"], validate=True),
                ciphertext=b64decode(doc["ciphertext"], validate=True),
            )
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            raise UnsealError("malformed sealed blob") from exc


class KeyManager(Protocol):
    """نگهدارندهٔ KEKها. `tenant_id=None` راز خود نصب است (مثل اعتبارنامهٔ پیامک پلتفرم)."""

    async def seal(self, tenant_id: UUID | None, purpose: KeyPurpose, plaintext: bytes, aad: SealAad) -> SealedBlob: ...

    async def unseal(self, tenant_id: UUID | None, purpose: KeyPurpose, blob: SealedBlob, aad: SealAad) -> bytes: ...

    async def rotate_tenant_kek(self, tenant_id: UUID) -> int:
        """نسخهٔ تازهٔ KEK برای رازهای بعدی. رازهای پیشین با نسخهٔ خودشان باز می‌شوند."""
        ...

    async def destroy_tenant_kek(self, tenant_id: UUID) -> None:
        """بازگشت‌ناپذیر؛ فقط پس از مدت نگهداری قانونی."""
        ...


class Signer(Protocol):
    """امضای بیرون از مرز برنامه (JWS مؤدیان): کلید خصوصی هرگز به فراخوان نمی‌رسد."""

    async def sign(self, key_ref: str, message: bytes, alg: SignatureAlg) -> bytes: ...
