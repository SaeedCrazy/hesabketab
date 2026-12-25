"""قالب بستهٔ `.hkx` (۰۲ §۵.۱۵؛ ADR 0018): manifest، جریان JSONL فشرده و جعبهٔ رازها. نه پایگاه داده می‌شناسد و نه پرونده.

ظرف بسته `HksbWriter` و `HksbArchive` است؛ امضا، امنیت zip و hash هر پرونده آن‌جاست. این فایل فقط محتوا را می‌داند:

- `data/<schema>.<table>.jsonl.gz`: هر خط یک ردیف به شکل `to_jsonb`، مرتب بر کلید اصلی. جدول خالی فقط در manifest است.
- `hooks/<name>.jsonl.gz`: خروجی قلاب یک ماژول، با شکل خود همان قلاب.
- `files/<name>`: محتوای باز پیوست‌ها. فهرستشان `files/index.jsonl` است تا manifest کوچک بماند.
- `secrets.enc`: فقط وقتی کلید عمومی گیرنده داده شده است. بی آن، بسته هیچ رازی ندارد؛ ردیفی که رازش جا مانده همان ستون
  را اصلاً ندارد (نه `null`) تا درون‌ریز «نبود» را با «خالی» اشتباه نکند.

طرح ۰۲ فشرده‌سازی zstd می‌خواست؛ gzip جای آن آمده تا وابستگی تازه‌ای نیاید.
"""

from __future__ import annotations

import hashlib
import secrets
import zlib
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import Field, StrictInt, StringConstraints

from hesabketab.contracts.control import DRAINED, ExportPurpose
from hesabketab.contracts.dto import Dto

__all__ = [
    "ATTACHED_ROOT",
    "DRAINED",
    "FILE_INDEX",
    "FORMAT",
    "MAX_FILES",
    "MAX_LINE",
    "SECRETS",
    "ColumnInfo",
    "ExportManifest",
    "FileEntry",
    "Generator",
    "HkxError",
    "HookInfo",
    "LineDecoder",
    "LineEncoder",
    "PackageRecipient",
    "SealedSecrets",
    "SecretBox",
    "SignatureInfo",
    "SnapshotInfo",
    "SourceInfo",
    "TableInfo",
    "TenantInfo",
    "attached_file",
    "hook_file",
    "public_fingerprint",
    "schema_revision",
    "table_file",
]

FORMAT: Final = "hkx/1"
FILE_INDEX: Final = "files/index.jsonl"
ATTACHED_ROOT: Final = "files/"
SECRETS: Final = "secrets.enc"
SEAL_ALG: Final = "X25519-HKDF-SHA256-AES256GCM"
X25519_BYTES: Final = 32
# ردیف بزرگ‌تر از این را نه می‌نویسیم و نه می‌خوانیم؛ پس حافظهٔ درون‌ریز به دست سازندهٔ بسته نیست
MAX_LINE: Final = 64 << 20
# فهرست zip در حافظه است؛ صادرکننده و درون‌ریز همین سقف را دارند
MAX_FILES: Final = 1_000_000
_CHUNK = 256 << 10
_REVISION = "alembic:"

Hex32 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
HookName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$", max_length=80)]
Label = Annotated[str, StringConstraints(max_length=200)]
Count = Annotated[StrictInt, Field(ge=0)]


class HkxError(RuntimeError):
    """بسته پذیرفته نشد. متن انگلیسی برای اجراکنندهٔ فرمان است و محتوای هیچ ردیفی را ندارد."""


# ---------------------------------------------------------------- manifest


class Generator(Dto):
    app: Literal["hesabketab"] = "hesabketab"
    app_version: Label
    schema_version: Annotated[str, StringConstraints(pattern=r"^alembic:[A-Za-z0-9_]{1,64}$")]
    normalizer: Label
    audit_format: Label


class SourceInfo(Dto):
    deployment: Literal["saas_shared", "saas_dedicated", "onprem"]
    realm_id: UUID  # شناسهٔ نصب مبدأ (`core.deployment_info.install_id`)
    placement: Label


class TenantInfo(Dto):
    id: UUID
    slug: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
    display_name: Label
    locale: Label
    timezone: Label


class SnapshotInfo(Dto):
    isolation: Literal["serializable_read_only_deferrable"] = "serializable_read_only_deferrable"
    pg_version: Label
    txid_snapshot: Annotated[str, StringConstraints(max_length=100_000)]


class ColumnInfo(Dto):
    name: Name
    type: Label


class TableInfo(Dto):
    """یک جدول `rows` رجیستری. `withheld` ستون‌های رازی است که دست‌کم یک ردیفش مقدار داشت و آن مقدار در بسته نیست."""

    schema_: Name = Field(alias="schema")
    table: Name
    module: Name
    order: Count
    file: str | None  # None: جدول ردیفی ندارد
    rows: Count
    bytes: Count  # اندازهٔ باز؛ درون‌ریز بیشتر از آن باز نمی‌کند
    columns: Annotated[list[ColumnInfo], Field(max_length=2000)]
    withheld: Annotated[list[Name], Field(max_length=100)] = Field(default_factory=list)

    @property
    def name(self) -> str:
        return f"{self.schema_}.{self.table}"


class HookInfo(Dto):
    name: HookName
    module: Name
    tables: Annotated[list[Label], Field(max_length=100)]
    file: str | None
    rows: Count
    bytes: Count
    files: Count = 0
    file_bytes: Count = 0


class SealedSecrets(Dto):
    """`secrets.enc`. کلید عمومی یک‌بارمصرف فرستنده این‌جاست؛ بی کلید خصوصی گیرنده به کاری نمی‌آید."""

    file: Literal["secrets.enc"] = SECRETS
    alg: Literal["X25519-HKDF-SHA256-AES256GCM"] = SEAL_ALG
    recipient_fingerprint: Label
    ephemeral_public: Hex32
    rows: Count
    bytes: Count


class SignatureInfo(Dto):
    alg: Literal["Ed25519"] = "Ed25519"
    key_id: Label
    file: Literal["manifest.sig"] = "manifest.sig"


class FileEntry(Dto):
    path: Annotated[str, StringConstraints(max_length=512)]
    bytes: Count
    sha256: Hex32


class ExportManifest(Dto):
    """`manifest.json`. فیلد ناشناخته رد می‌شود: نسخهٔ تازه‌تر شاید چیزی دارد که نباید بی‌صدا از دست برود."""

    format: Literal["hkx/1"] = FORMAT
    generator: Generator
    export_id: UUID
    purpose: ExportPurpose
    exported_at: datetime
    signed_at: datetime  # کلید امضا باید در همین لحظه معتبر بوده باشد
    source: SourceInfo
    tenant: TenantInfo
    snapshot: SnapshotInfo
    compression: Literal["gzip"] = "gzip"
    tables: Annotated[list[TableInfo], Field(max_length=5000)]
    hooks: Annotated[list[HookInfo], Field(max_length=500)]
    control_totals: Annotated[dict[HookName, list[dict[str, Any]]], Field(max_length=500)]
    secrets: SealedSecrets | None = None
    signature: SignatureInfo
    file_index: Literal["files/index.jsonl"] | None = None
    files: Annotated[list[FileEntry], Field(max_length=10_000)] = Field(default_factory=list)


def table_file(name: str) -> str:
    return f"data/{name}.jsonl.gz"


def hook_file(name: str) -> str:
    return f"hooks/{name}.jsonl.gz"


def attached_file(hook: str, name: str) -> str:
    """پیوست‌های عادی مستقیم زیر `files/` هستند (۰۲ §۵.۱۵) و پروندهٔ هر قلاب دیگر در پوشهٔ خودش."""
    return f"{ATTACHED_ROOT}{name}" if hook == "core.attachment" else f"{ATTACHED_ROOT}{hook}/{name}"


def schema_revision(manifest: ExportManifest) -> str:
    return manifest.generator.schema_version.removeprefix(_REVISION)


# ---------------------------------------------------------------- JSONL فشرده


class LineEncoder:
    """خط‌ها ← gzip. شمار ردیف و اندازهٔ باز را هم می‌شمارد. سرآیند gzip زمان ندارد: همان ردیف‌ها همان بایت‌ها را می‌دهند."""

    def __init__(self) -> None:
        self.rows = 0
        self.bytes = 0
        self._zip = zlib.compressobj(level=6, wbits=31)

    def feed(self, line: str) -> bytes:
        raw = line.encode()
        if len(raw) > MAX_LINE:
            raise HkxError(f"one row takes {len(raw)} bytes; the format allows {MAX_LINE}")
        self.rows += 1
        self.bytes += len(raw) + 1
        return self._zip.compress(raw + b"\n")

    def finish(self) -> bytes:
        return self._zip.flush()


class LineDecoder:
    """gzip ← خط‌ها، با سقف اندازهٔ باز و شمار ردیفی که manifest امضاشده گفته است. بیشتر از آن حتی باز هم نمی‌شود."""

    def __init__(self, name: str, *, rows: int, size: int) -> None:
        self._name, self._rows, self._size = name, rows, size

    def lines(self, chunks: Iterable[bytes]) -> Iterator[bytes]:
        unzip = zlib.decompressobj(wbits=31)
        pending = bytearray()
        rows = size = 0
        for chunk in chunks:
            data = chunk
            while data:
                try:
                    opened = unzip.decompress(data, _CHUNK)
                except zlib.error:
                    raise HkxError(f"{self._name}: the compressed data is damaged") from None
                data = unzip.unconsumed_tail
                size += len(opened)
                if size > self._size:
                    raise HkxError(f"{self._name}: it opens to more than the {self._size} bytes of the manifest")
                pending += opened
                whole: list[bytes] = []
                if b"\n" in opened:
                    *whole, rest = bytes(pending).split(b"\n")
                    pending = bytearray(rest)
                if max(map(len, (pending, *whole))) > MAX_LINE:
                    raise HkxError(f"{self._name}: one row is longer than {MAX_LINE} bytes")
                rows += len(whole)
                yield from whole
                if unzip.eof and (data or unzip.unused_data):
                    raise HkxError(f"{self._name}: there is data after the end of the compressed stream")
        if not unzip.eof or pending:
            raise HkxError(f"{self._name}: the compressed data is cut short")
        if (rows, size) != (self._rows, self._size):
            raise HkxError(f"{self._name}: it has {rows} rows, the manifest says {self._rows}")


# ---------------------------------------------------------------- جعبهٔ رازها


def public_fingerprint(public: bytes) -> str:
    return "sha256:" + hashlib.sha256(public).hexdigest()


@dataclass(frozen=True, slots=True)
class PackageRecipient:
    """کلید عمومی X25519 گیرنده؛ فقط دارندهٔ کلید خصوصی آن رازهای بسته را باز می‌کند."""

    public: bytes

    def __post_init__(self) -> None:
        if len(self.public) != X25519_BYTES:
            raise ValueError("a recipient key has 32 bytes")

    @property
    def fingerprint(self) -> str:
        return public_fingerprint(self.public)


class SecretBox:
    """AES-256-GCM تکه‌تکه با کلیدی که فقط از این بسته و این گیرنده به دست می‌آید.

    شمارهٔ تکه و نشان «آخرین» در nonce است (ساخت STREAM)، پس بریدن و جابه‌جایی تکه‌ها کشف می‌شود. شناسهٔ صدور در اشتقاق کلید
    است: `secrets.enc` بستهٔ دیگری در این بسته باز نمی‌شود.
    """

    SEGMENT: Final = 64 << 10
    _TAG: Final = 16

    def __init__(self, shared: bytes, *, ephemeral: bytes, recipient: bytes, export_id: UUID) -> None:
        self.ephemeral = ephemeral
        info = b"hk:hkx:secrets:v1\x00" + export_id.bytes
        kdf = HKDF(algorithm=SHA256(), length=32, salt=ephemeral + recipient, info=info)
        self._aead = AESGCM(kdf.derive(shared))

    @classmethod
    def seal_for(cls, recipient: PackageRecipient, export_id: UUID) -> SecretBox:
        own = X25519PrivateKey.generate()
        shared = own.exchange(X25519PublicKey.from_public_bytes(recipient.public))
        ephemeral = own.public_key().public_bytes_raw()
        return cls(shared, ephemeral=ephemeral, recipient=recipient.public, export_id=export_id)

    @classmethod
    def open_with(cls, private: X25519PrivateKey, info: SealedSecrets, export_id: UUID) -> SecretBox:
        recipient = private.public_key().public_bytes_raw()
        if not secrets.compare_digest(public_fingerprint(recipient), info.recipient_fingerprint):
            raise HkxError("the secrets of this package are for another recipient key")
        ephemeral = bytes.fromhex(info.ephemeral_public)
        try:
            shared = private.exchange(X25519PublicKey.from_public_bytes(ephemeral))
        except ValueError:
            raise HkxError("the package has an invalid sender key") from None
        return cls(shared, ephemeral=ephemeral, recipient=recipient, export_id=export_id)

    @staticmethod
    def _nonce(index: int, *, last: bool) -> bytes:
        return index.to_bytes(11) + (b"\x01" if last else b"\x00")

    async def seal(self, content: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
        held, index = bytearray(), 0
        async for chunk in content:
            held += chunk
            while len(held) > self.SEGMENT:
                yield self._aead.encrypt(self._nonce(index, last=False), bytes(held[: self.SEGMENT]), None)
                del held[: self.SEGMENT]
                index += 1
        yield self._aead.encrypt(self._nonce(index, last=True), bytes(held), None)

    def open(self, chunks: Iterable[bytes]) -> Iterator[bytes]:
        size, held, index = self.SEGMENT + self._TAG, bytearray(), 0
        for chunk in chunks:
            held += chunk
            while len(held) > size:
                yield self._opened(index, bytes(held[:size]), last=False)
                del held[:size]
                index += 1
        yield self._opened(index, bytes(held), last=True)

    def _opened(self, index: int, sealed: bytes, *, last: bool) -> bytes:
        try:
            return self._aead.decrypt(self._nonce(index, last=last), sealed, None)
        except InvalidTag:
            raise HkxError("the secrets of this package do not open with this key") from None
