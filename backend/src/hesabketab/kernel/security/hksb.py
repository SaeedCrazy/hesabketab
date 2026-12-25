"""بستهٔ امضاشدهٔ HK، نسخهٔ یک (HKSB v1؛ ۰۱ D-13، C-07، INV-OPS-07): یک قالب و یک راستی‌آزما برای همهٔ پرونده‌های قابل
نصب.

zip با `manifest.json`، `manifest.sig` (۶۴ بایت Ed25519 روی بایت‌های دقیق manifest)، `keyring.json` و `keyring.sig`، و
پرونده‌های بار. manifest نام، اندازه و sha256 هر پروندهٔ بار را دارد؛ پس امضای آن همهٔ بسته را می‌پوشاند. پرونده‌ای که
در فهرست نیست، نیست، یا محتوایش فرق دارد یعنی رد کل بسته.

بستهٔ پرپرونده (`.hkx` با صدها هزار پیوست) فهرست پرونده‌های زیر `files/` را در `file_index` دارد: یک پروندهٔ JSONL که
خودش در manifest امضاشده آمده است. پس manifest کوچک می‌ماند و امضا باز هم همهٔ بسته را می‌پوشاند. `HksbWriter` بسته را
جریانی می‌سازد؛ manifest آخر نوشته می‌شود، چون hash هر پرونده پس از نوشتن آن معلوم است.

ترتیب بررسی: امنیت zip ← keyring (دو ریشه، بی برگشت) ← امضای manifest ← نوع بسته ← فهرست پرونده‌ها ← hash هر پرونده.
هیچ بایتی از بار پیش از امضا به فراخوان نمی‌رسد. همهٔ این کار همگام است: از coroutine در `asyncio.to_thread` یا در یک job
باز می‌شود.

لنگر اعتماد: معمولاً keyring. پرونده‌ای که خود نصب On-prem می‌سازد (`signer.kind = installation`) با کلید نصبِ درون
لایسنس، و `hif` با کلید نشست عامل سنجیده می‌شود؛ آن‌ها فقط فرستنده را ثابت می‌کنند و `trusted=False` دارند.
"""

from __future__ import annotations

import hashlib
import io
import re
import stat
import struct
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import IO, Any, Literal, Self, override

from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.security.signing import (
    Keyring,
    Refusal,
    SigningPurpose,
    UntrustedDocumentError,
    strict_json,
    verify_detached,
    verify_with_key,
)
from hesabketab.kernel.time.clock import Clock, SystemClock, to_utc

__all__ = [
    "HksbArchive",
    "HksbContent",
    "HksbFile",
    "HksbKind",
    "HksbLimits",
    "HksbSigner",
    "HksbWriter",
    "TrustAnchor",
    "open_hksb",
    "write_hksb",
]

FORMAT = "hksb/1"
MANIFEST, MANIFEST_SIG = "manifest.json", "manifest.sig"
KEYRING, KEYRING_SIG = "keyring.json", "keyring.sig"
_CONTROL_ENTRIES = frozenset({MANIFEST, MANIFEST_SIG, KEYRING, KEYRING_SIG})
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1 << 20
_PARSED_UNSIGNED = 64 << 10  # manifest بزرگ‌تر از این، پیش از تجزیه باید امضای یک کلید شناخته را داشته باشد
_RATIO_FLOOR = 1 << 20  # پروندهٔ کوچک پرتکرار (JSON) نسبت بالایی دارد و خطری ندارد
_MAX_NAME_BYTES = 512
_INDEXED_ROOT = "files/"
_MAX_INDEX_LINE = 4 << 10
# کتابخانهٔ zip برای پروندهٔ خراب هرکدام از این‌ها را می‌دهد (NotImplementedError زیرنوع RuntimeError است)
_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, struct.error, EOFError, OSError, ValueError, RuntimeError)
# زمان ثابت: همان ورودی همان بایت‌ها را می‌دهد
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


class HksbKind(StrEnum):
    INSTALL = "install"
    UPDATE = "update"
    RULES = "rules"
    EXPORT = "export"
    LICENSE = "license"
    STATE = "state"
    HIF = "hif"


_PURPOSE: Mapping[HksbKind, SigningPurpose] = {
    HksbKind.INSTALL: SigningPurpose.RELEASE,
    HksbKind.UPDATE: SigningPurpose.RELEASE,
    HksbKind.RULES: SigningPurpose.RULES,
    HksbKind.EXPORT: SigningPurpose.EXPORT,
    HksbKind.LICENSE: SigningPurpose.LICENSE,
    HksbKind.STATE: SigningPurpose.CONTROL,
}
# قالب‌هایی که نوعشان را فقط با `format` می‌گویند (۰۲ §۵.۱۵، ۰۸ §۵-۲)
_KIND_OF_FORMAT = {"hkx/1": HksbKind.EXPORT, "hif/1": HksbKind.HIF}
_INSTALLATION_KINDS = frozenset({HksbKind.STATE, HksbKind.EXPORT})
_PAYLOAD_ROOTS: Mapping[HksbKind, tuple[str, ...]] = {
    HksbKind.EXPORT: ("payload/", "data/", "hooks/", "files/", "secrets.enc"),
}


@dataclass(frozen=True, slots=True)
class HksbLimits:
    """سقف‌های ضد بمب zip. بستهٔ بزرگ (`.hkx`) سقف خودش را می‌دهد."""

    entries: int = 10_000
    total_bytes: int = 512 << 20
    ratio: int = 200
    manifest_bytes: int | None = None  # None: یک مبی‌بایت، و شانزده برای بسته‌های پرپروندهٔ `export` و `hif`

    def manifest_cap(self, kind: HksbKind) -> int:
        if self.manifest_bytes is not None:
            return self.manifest_bytes
        return 16 << 20 if kind in {HksbKind.EXPORT, HksbKind.HIF} else 1 << 20


@dataclass(frozen=True, slots=True)
class TrustAnchor:
    """کلید عمومی‌ای که فراخوان از راه دیگری ثابت کرده است: کلید نصب از لایسنس، یا کلید نشست عامل مهاجرت."""

    kind: Literal["installation", "session"]
    kid: str
    public: bytes
    not_after: datetime | None = None


@dataclass(frozen=True, slots=True)
class HksbSigner:
    kind: Literal["online", "installation", "session"]
    kid: str


@dataclass(frozen=True, slots=True)
class HksbFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class HksbContent:
    """محتوای راستی‌آزمایی‌شده. `trusted=False` یعنی فقط هویت فرستنده ثابت شده است و محتوا هنوز ادعاست."""

    kind: HksbKind
    manifest: Mapping[str, Any]
    files: Mapping[str, bytes] = field(repr=False)
    signer: HksbSigner
    trusted: bool
    keyring: Keyring  # keyring درون بسته اگر تازه‌تر بود؛ فراخوان آن را در KeyringStore می‌گذارد


class HksbArchive:
    """بستهٔ بازشده روی یک پروندهٔ جست‌وجوپذیر، پس از راستی‌آزمایی manifest. محتوای هر پرونده هنگام خواندن سنجیده
    می‌شود.
    """

    kind: HksbKind
    manifest: Mapping[str, Any]
    manifest_sha256: bytes
    signer: HksbSigner
    trusted: bool
    keyring: Keyring
    files: Mapping[str, HksbFile]

    def __init__(
        self,
        source: IO[bytes],
        keyring: Keyring,
        *,
        kind: str,
        anchor: TrustAnchor | None = None,
        limits: HksbLimits | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._limits = limits or HksbLimits()
        self._clock = clock or SystemClock()
        try:
            self._zip = zipfile.ZipFile(source)
        except _ZIP_ERRORS as exc:
            raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, "the file is not a readable zip archive") from exc
        self._entries = self._check_archive()
        wanted = HksbKind(kind)
        cap = self._limits.manifest_cap(wanted)
        self.keyring = self._embedded_keyring(keyring, cap)
        raw = self._read_entry(MANIFEST, cap)
        self.manifest, self.kind, self.signer = self._verified_manifest(raw, wanted, anchor)
        self.manifest_sha256 = hashlib.sha256(raw).digest()
        self.trusted = self.signer.kind == "online"
        self.files = self._check_listing()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self._zip.close()

    def read(self, path: str) -> bytes:
        return b"".join(self.stream(path))

    def stream(self, path: str) -> Iterator[bytes]:
        """بایت‌های یک پرونده. اندازه و hash فقط در پایان معلوم است؛ مصرف‌کننده تا پایان جریان نتیجه را نهایی نکند."""
        expected = self.files[path]
        digest, size = hashlib.sha256(), 0
        for chunk in self._chunks(path, expected.size):
            digest.update(chunk)
            size += len(chunk)
            yield chunk
        if size != expected.size or digest.hexdigest() != expected.sha256:
            raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, f"{path!r} differs from the signed manifest")

    def _check_archive(self) -> dict[str, zipfile.ZipInfo]:
        infos = self._zip.infolist()
        if len(infos) > self._limits.entries:
            raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, "the archive has too many entries")
        entries: dict[str, zipfile.ZipInfo] = {}
        folded: set[str] = set()
        total = 0
        for info in infos:
            _check_entry(info, self._limits)
            if info.filename.casefold() in folded:
                raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, "the archive names a file twice")
            folded.add(info.filename.casefold())
            entries[info.filename] = info
            total += info.file_size
        if total > self._limits.total_bytes:
            raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, "the archive is larger than allowed")
        return entries

    def _embedded_keyring(self, known: Keyring, cap: int) -> Keyring:
        present = {KEYRING, KEYRING_SIG} & self._entries.keys()
        if not present:
            return known
        if len(present) == 1:
            raise UntrustedDocumentError(Refusal.TOO_FEW_ROOTS, "the archive holds a keyring without its signatures")
        return known.successor(self._read_entry(KEYRING, cap), self._read_entry(KEYRING_SIG, cap))

    def _verified_manifest(
        self, raw: bytes, kind: HksbKind, anchor: TrustAnchor | None
    ) -> tuple[Mapping[str, Any], HksbKind, HksbSigner]:
        signature = self._read_entry(MANIFEST_SIG, 1024)
        if len(raw) > _PARSED_UNSIGNED and not self._signed_by_a_known_key(raw, signature, anchor):
            raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, "no known key has signed the manifest")
        # شناسهٔ کلید درون سند است؛ پس سند کوچک پیش از امضا خوانده می‌شود، ولی فقط برای همین یک فیلد
        manifest = strict_json(raw)
        if not isinstance(manifest, dict):
            raise UntrustedDocumentError(Refusal.MALFORMED, "manifest.json is not an object")
        signer = _signer(manifest, kind)
        if signer.kind == "online":
            verify_detached(
                raw, signature, signer.kid, self.keyring, purpose=_PURPOSE[kind], at=self._signed_at(manifest)
            )
        else:
            self._check_anchor(signer, anchor)
            assert anchor is not None  # noqa: S101 — `_check_anchor` همین را ثابت کرد
            verify_with_key(raw, signature, anchor.public)
        declared = _declared_kind(manifest)
        if declared != kind:
            raise UntrustedDocumentError(Refusal.WRONG_KIND, f"this is a {declared!s} package, not {kind}")
        return MappingProxyType(manifest), kind, signer

    def _signed_by_a_known_key(self, raw: bytes, signature: bytes, anchor: TrustAnchor | None) -> bool:
        """آیا این بایت‌ها امضای درست یکی از کلیدهای شناخته را دارند؟ JSON بزرگ ده‌ها برابر حجمش حافظه می‌گیرد و
        فرستندهٔ ناشناس نباید آن را رایگان به سرور تحمیل کند. اینکه کلید همان کلید درست است، پس از تجزیه سنجیده
        می‌شود.
        """
        known = [key.public for key in self.keyring.keys.values()]
        for public in [*known, *([anchor.public] if anchor is not None else [])]:
            try:
                verify_with_key(raw, signature, public)
            except UntrustedDocumentError:
                continue
            return True
        return False

    def _signed_at(self, manifest: Mapping[str, Any]) -> datetime:
        value = manifest.get("signed_at")
        if value is None:
            return self._clock.now()
        try:
            return to_utc(datetime.fromisoformat(str(value)))
        except (ValueError, OverflowError):  # Overflow: سال ۱ یا ۹۹۹۹ با اختلاف ساعت
            raise UntrustedDocumentError(Refusal.MALFORMED, "signed_at is not a UTC time") from None

    def _check_anchor(self, signer: HksbSigner, anchor: TrustAnchor | None) -> None:
        if anchor is None or anchor.kind != signer.kind or anchor.kid != signer.kid:
            raise UntrustedDocumentError(Refusal.UNKNOWN_KEY, f"no {signer.kind} key {signer.kid!r} is registered")
        if anchor.not_after is not None and self._clock.now() >= anchor.not_after:
            raise UntrustedDocumentError(Refusal.EXPIRED, f"the {signer.kind} key {signer.kid!r} has expired")

    def _check_listing(self) -> Mapping[str, HksbFile]:
        listed = self.manifest.get("files", [])
        if not isinstance(listed, list) or not all(isinstance(entry, dict) for entry in listed):
            raise UntrustedDocumentError(Refusal.MALFORMED, "manifest.files must be a list of objects")
        roots = _PAYLOAD_ROOTS.get(self.kind, ("payload/",))
        files: dict[str, HksbFile] = {}
        self._add_listed(files, listed, roots)
        index = self.manifest.get("file_index")
        if index is not None:
            if self.kind is not HksbKind.EXPORT or not isinstance(index, str) or index not in files:
                raise UntrustedDocumentError(Refusal.MALFORMED, "manifest.file_index does not name a listed file")
            self.files = MappingProxyType({index: files[index]})  # خود فهرست با همان راه هر پرونده سنجیده می‌شود
            self._check_size(files[index])
            self._add_listed(files, self._index_lines(index), (_INDEXED_ROOT,))
        stored = self._entries.keys() - _CONTROL_ENTRIES
        if stored != files.keys():
            odd = sorted(stored ^ files.keys())[0]
            raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, f"{odd!r} is not both listed and stored")
        for file in files.values():
            self._check_size(file)
        return MappingProxyType(files)

    def _check_size(self, file: HksbFile) -> None:
        stored = self._entries.get(file.path)
        if stored is None or stored.file_size != file.size:
            raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, f"{file.path!r} differs from the signed manifest")

    @staticmethod
    def _add_listed(files: dict[str, HksbFile], listed: Iterable[Mapping[str, Any]], roots: tuple[str, ...]) -> None:
        for entry in listed:
            file = _listed_file(entry)
            if file.path in files or not file.path.startswith(roots):
                raise UntrustedDocumentError(Refusal.MALFORMED, f"the file list has a wrong entry {file.path!r}")
            files[file.path] = file

    def _index_lines(self, index: str) -> Iterator[Mapping[str, Any]]:
        pending = b""
        for chunk in self.stream(index):
            *lines, pending = (pending + chunk).split(b"\n")
            if any(len(line) > _MAX_INDEX_LINE for line in (*lines, pending)):
                raise UntrustedDocumentError(Refusal.MALFORMED, "the file index has an overlong line")
            for line in lines:
                entry = strict_json(line)
                if not isinstance(entry, dict):
                    raise UntrustedDocumentError(Refusal.MALFORMED, "the file index has a wrong line")
                yield entry
        if pending:
            raise UntrustedDocumentError(Refusal.MALFORMED, "the file index is cut short")

    def _read_entry(self, name: str, cap: int) -> bytes:
        if name not in self._entries:
            raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, f"the archive has no {name}")
        if self._entries[name].file_size > cap:
            raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, f"{name} is too large")
        return b"".join(self._chunks(name, cap))

    def _chunks(self, name: str, cap: int) -> Iterator[bytes]:
        """خواندن با سقف واقعی: اندازهٔ اعلام‌شده در zip قابل جعل است."""
        size = 0
        try:
            with self._zip.open(self._entries[name]) as source:
                while chunk := source.read(_CHUNK):
                    size += len(chunk)
                    if size > cap:
                        raise UntrustedDocumentError(Refusal.CONTENT_MISMATCH, f"{name!r} is larger than declared")
                    yield chunk
        except _ZIP_ERRORS as exc:
            raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, f"{name!r} cannot be read") from exc


def open_hksb(
    blob: bytes,
    keyring: Keyring,
    *,
    kind: str,
    anchor: TrustAnchor | None = None,
    limits: HksbLimits | None = None,
    clock: Clock | None = None,
) -> HksbContent:
    """همهٔ بسته را راستی‌آزمایی و در حافظه باز می‌کند. پروندهٔ بزرگ با `HksbArchive` خوانده می‌شود."""
    with HksbArchive(io.BytesIO(blob), keyring, kind=kind, anchor=anchor, limits=limits, clock=clock) as archive:
        return HksbContent(
            kind=archive.kind,
            manifest=archive.manifest,
            files=MappingProxyType({path: archive.read(path) for path in archive.files}),
            signer=archive.signer,
            trusted=archive.trusted,
            keyring=archive.keyring,
        )


def write_hksb(
    target: IO[bytes],
    *,
    kind: HksbKind,
    signer: HksbSigner,
    files: Mapping[str, bytes],
    sign: Callable[[bytes], bytes],
    signed_at: datetime,
    keyring: Keyring | None = None,
    attributes: Mapping[str, Any] | None = None,
) -> None:
    """بستهٔ تازه. کلید خصوصی به اینجا نمی‌آید: `sign` امضای بایت‌های manifest را از نگهدارندهٔ کلید می‌گیرد."""
    manifest = dict(attributes or {})
    manifest |= {
        "format": manifest.get("format", FORMAT),
        "kind": kind,
        "signer": {"kind": signer.kind, "kid": signer.kid},
        "signed_at": signed_at,
        "files": [
            {"path": path, "bytes": len(files[path]), "sha256": hashlib.sha256(files[path]).hexdigest()}
            for path in sorted(files)
        ],
    }
    raw = jcs(manifest)
    entries = {MANIFEST: raw, MANIFEST_SIG: sign(raw)}
    if keyring is not None:
        entries |= {KEYRING: keyring.document, KEYRING_SIG: keyring.signatures}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in [*entries.items(), *((path, files[path]) for path in sorted(files))]:
            info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, content)


class _Sink(io.RawIOBase):
    """خروجی zip که جابه‌جا نمی‌شود: هرچه نوشته شد همان لحظه برداشته می‌شود و در حافظه نمی‌ماند."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    @override
    def writable(self) -> bool:
        return True

    @override
    def write(self, data: Any) -> int:
        part = bytes(data)
        self._parts.append(part)
        return len(part)

    def take(self) -> bytes:
        taken = b"".join(self._parts)
        self._parts.clear()
        return taken


class HksbWriter:
    """ساخت جریانی بسته: `open`، چند `write` و `close` برای هر پرونده، و در پایان `finish`. پس از هر گام `take()`
    بایت‌های آمادهٔ همان لحظه را می‌دهد. در حافظه فقط نام، اندازه و hash پرونده‌ها می‌ماند.
    """

    def __init__(self) -> None:
        self._sink = _Sink()
        self._zip = zipfile.ZipFile(self._sink, "w", zipfile.ZIP_STORED, allowZip64=True)
        self._out: IO[bytes] | None = None
        self._path = ""
        self._digest = hashlib.sha256()
        self._size = 0
        self._listed: list[HksbFile] = []

    def take(self) -> bytes:
        return self._sink.take()

    def open(self, path: str) -> None:
        if self._out is not None or path in _CONTROL_ENTRIES or _name_problem(path) is not None:
            raise ValueError(f"cannot start {path!r} in this archive")
        self._path, self._digest, self._size = path, hashlib.sha256(), 0
        self._out = self._zip.open(_entry(path), "w", force_zip64=True)

    def write(self, data: bytes) -> None:
        if self._out is None:
            raise ValueError("no file is open in this archive")
        self._digest.update(data)
        self._size += len(data)
        self._out.write(data)

    def close(self, *, listed: bool = True) -> HksbFile:
        """پایان پروندهٔ جاری. `listed=False`: پرونده در `file_index` آمده است، نه در خود manifest."""
        if self._out is None:
            raise ValueError("no file is open in this archive")
        self._out.close()
        self._out = None
        file = HksbFile(self._path, self._size, self._digest.hexdigest())
        if listed:
            self._listed.append(file)
        return file

    def discard(self) -> None:
        """بستهٔ نیمه‌کاره رها می‌شود؛ آنچه مانده است بیرون نمی‌آید."""
        if self._out is not None:
            self._out.close()
            self._out = None
        self._zip.close()
        self._sink.take()

    def finish(self, manifest: Mapping[str, Any], sign: Callable[[bytes], bytes]) -> tuple[bytes, bytes]:
        """manifest با فهرست پرونده‌ها، امضا و پایان zip. بایت‌های manifest و امضایش را برمی‌گرداند."""
        raw = jcs(
            dict(manifest) | {"files": [{"path": f.path, "bytes": f.size, "sha256": f.sha256} for f in self._listed]}
        )
        signature = sign(raw)
        self._zip.writestr(_entry(MANIFEST), raw)
        self._zip.writestr(_entry(MANIFEST_SIG), signature)
        self._zip.close()
        return raw, signature


def _entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    return info


def _signer(manifest: Mapping[str, Any], kind: HksbKind) -> HksbSigner:
    signer, signature = manifest.get("signer"), manifest.get("signature")
    source = signer if isinstance(signer, dict) else {}
    kid = source.get("kid") or (signature.get("key_id") if isinstance(signature, dict) else None)
    if not isinstance(kid, str) or not kid:
        raise UntrustedDocumentError(Refusal.BAD_SIGNATURE, "the manifest does not name its signing key")
    declared = source.get("kind", "session" if kind is HksbKind.HIF else "online")
    allowed: list[Literal["online", "installation", "session"]] = ["session"] if kind is HksbKind.HIF else ["online"]
    if kind in _INSTALLATION_KINDS:
        allowed.append("installation")
    for name in allowed:  # مقایسه، نه جست‌وجو در مجموعه: `declared` هنوز هر JSONی می‌تواند باشد
        if declared == name:
            return HksbSigner(name, kid)
    raise UntrustedDocumentError(Refusal.WRONG_PURPOSE, f"a {kind} package cannot be signed by {declared!r}")


def _declared_kind(manifest: Mapping[str, Any]) -> object:
    """نوعی که سند برای خودش می‌گوید. قالبی که این نسخه نمی‌شناسد رد می‌شود: شاید فیلدی دارد که نباید نادیده بماند.
    شمارهٔ فرعی (`hif/1.2`) سازگار است.
    """
    written = manifest.get("format")
    major = written.partition(".")[0] if isinstance(written, str) else None
    if major != FORMAT and major not in _KIND_OF_FORMAT:
        raise UntrustedDocumentError(Refusal.MALFORMED, "the manifest has an unknown format")
    own = _KIND_OF_FORMAT.get(major)
    claimed = manifest.get("kind", own)
    if own is not None and claimed != own:
        raise UntrustedDocumentError(Refusal.WRONG_KIND, f"a {written} manifest cannot be a {claimed!s} package")
    return claimed


def _listed_file(entry: Mapping[str, Any]) -> HksbFile:
    # `hif/1` دو hash دارد؛ آنچه در zip است رمزنوشته است
    path, size, sha256 = entry.get("path"), entry.get("bytes"), entry.get("sha256", entry.get("sha256_cipher"))
    if not isinstance(path, str) or not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise UntrustedDocumentError(Refusal.MALFORMED, "manifest.files has a wrong entry")
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        raise UntrustedDocumentError(Refusal.MALFORMED, "manifest.files has a wrong sha256")
    return HksbFile(path, size, sha256)


def _check_entry(info: zipfile.ZipInfo, limits: HksbLimits) -> None:
    name = info.orig_filename
    problem = _name_problem(name)
    mode = info.external_attr >> 16
    if problem is None and stat.S_IFMT(mode) not in {0, stat.S_IFREG}:  # صفر: ابزاری که نوع را ننوشته است
        problem = "is not a regular file"
    if problem is None and info.flag_bits & 0x1:
        problem = "is encrypted"
    if problem is None and info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        problem = "uses an unsupported compression"
    if problem is None and info.file_size > max(_RATIO_FLOOR, info.compress_size * limits.ratio):
        problem = "is compressed too strongly"
    if problem is not None:
        raise UntrustedDocumentError(Refusal.UNSAFE_ARCHIVE, f"archive entry {name!r} {problem}")


def _name_problem(name: str) -> str | None:
    """نامی که روی هیچ سامانه‌ای بیرون از پوشهٔ مقصد نوشته نشود (zip slip) و دو جا یکسان خوانده شود."""
    if not name or len(name.encode("utf-8", "replace")) > _MAX_NAME_BYTES:
        return "has a wrong name length"
    if not name.isprintable() or any(c in name for c in '\\:*?"<>|'):
        return "has an unsafe character in its name"
    segments = name.split("/")
    if any(s in {"", ".", ".."} or s != s.strip() or s.endswith(".") for s in segments):
        return "has an unsafe path"
    return None
