"""نوع واقعی فایل، نام امن و قالب رمز پیوست (۰۲ §۵.۱۱؛ ADR 0015 §۷). هیچ چیز از ادعای فرستنده باور نمی‌شود.

همهٔ بررسی‌ها جریانی‌اند: از فایل فقط چند کیلوبایت آغاز و، برای اکسل، فهرست پایان آن در حافظه می‌ماند.
"""

from __future__ import annotations

import codecs
import re
import struct
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hesabketab.kernel.text.normalize import fa_normalize_text

__all__ = [
    "ContentInspector",
    "FileCipher",
    "FileDamagedError",
    "FileKind",
    "FileRefusal",
    "FileRefusedError",
    "clean_file_name",
    "named_for",
]


class FileRefusal(StrEnum):
    EMPTY = "empty"
    TYPE = "type"  # بیرون از فهرست سفید: HTML، SVG، برنامه، بایگانی، اکسل ماکرودار و اکسل قدیمی
    MISMATCH = "mismatch"  # پسوند یا نوع اعلام‌شده با محتوا نمی‌خواند


class FileRefusedError(ValueError):
    def __init__(self, reason: FileRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class FileKind:
    content_type: str
    extensions: tuple[str, ...]
    declared: frozenset[str] = frozenset()  # نام‌های دیگری که مرورگرها برای همین نوع می‌فرستند


_ZIP_TYPES = frozenset({"application/zip", "application/x-zip-compressed"})
_PDF = FileKind("application/pdf", ("pdf",))
_PNG = FileKind("image/png", ("png",))
_JPEG = FileKind("image/jpeg", ("jpg", "jpeg", "jfif"), frozenset({"image/jpg", "image/pjpeg"}))
_GIF = FileKind("image/gif", ("gif",))
_WEBP = FileKind("image/webp", ("webp",))
_HEIC = FileKind("image/heic", ("heic", "heif"), frozenset({"image/heif"}))
_XLSX = FileKind("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ("xlsx",), _ZIP_TYPES)
# ویندوزی که اکسل دارد، CSV را «application/vnd.ms-excel» معرفی می‌کند
_CSV = FileKind(
    "text/csv", ("csv",), frozenset({"text/plain", "application/csv", "text/x-csv", "application/vnd.ms-excel"})
)
_UNDECLARED = frozenset({"", "application/octet-stream", "binary/octet-stream"})
_HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"})
_MAGIC = (
    (b"%PDF-", _PDF),
    (b"\x89PNG\r\n\x1a\n", _PNG),
    (b"\xff\xd8\xff", _JPEG),
    (b"GIF87a", _GIF),
    (b"GIF89a", _GIF),
    (b"PK\x03\x04", _XLSX),
)
# قالب OLE در این فهرست نیست: اکسل و ورد قدیمی و نصب‌کنندهٔ ویندوز همه با یک امضا آغاز می‌شوند و ماکرو در دل آن پنهان است.
# جدا کردنشان یعنی خواندن یک قالب پیچیده روی دادهٔ دشمن؛ کاربر همان فایل را به شکل xlsx ذخیره می‌کند.
_HEAD = 4096


def _sniff(head: bytes) -> FileKind:
    for magic, kind in _MAGIC:
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return _WEBP
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return _HEIC
    return _CSV


class ContentInspector:
    """محتوا را تکه‌تکه می‌بیند و در پایان نوع واقعی را می‌گوید؛ محتوای نپذیرفته همان‌جا `FileRefusedError` است."""

    def __init__(self) -> None:
        self._head = b""
        self._kind: FileKind | None = None
        self._text = _TextCheck()
        self._tail = b""

    def feed(self, chunk: bytes) -> None:
        if self._kind is None:
            self._head += chunk
            if len(self._head) >= _HEAD:
                self._decide()
        else:
            self._watch(chunk)

    def finish(self) -> FileKind:
        if self._kind is None:
            if not self._head:
                raise FileRefusedError(FileRefusal.EMPTY)
            self._decide()
        kind = self._kind
        if kind is None:  # pragma: no cover — `_decide` همیشه نوع می‌گذارد
            raise FileRefusedError(FileRefusal.TYPE)
        if kind is _CSV:
            self._text.finish()
        elif kind is _XLSX:
            _check_workbook(self._tail)
        return kind

    def _decide(self) -> None:
        self._kind = _sniff(self._head)
        head, self._head = self._head, b""
        self._watch(head)

    def _watch(self, chunk: bytes) -> None:
        if self._kind is _CSV:
            self._text.feed(chunk)
        elif self._kind is _XLSX:
            self._tail = (self._tail + chunk)[-_MAX_DIRECTORY:]


class _TextCheck:
    """CSV متن ساده است: نه نویسهٔ کنترلی دارد (فایل دودویی) و نه با «<» آغاز می‌شود (HTML، SVG و XML).

    رمزگذاری UTF-8، UTF-16 با BOM یا windows-1256 است؛ خروجی سامانه‌های قدیمی ایرانی همین آخری است.
    """

    _CONTROL_BYTES = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
    _CONTROL_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

    def __init__(self) -> None:
        self._started = False
        self._utf16: codecs.IncrementalDecoder | None = None
        self._seen_text = False

    def feed(self, chunk: bytes) -> None:
        if not self._started:
            self._started = True
            if chunk.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                self._utf16 = codecs.getincrementaldecoder("utf-16")()
            else:
                chunk = chunk.removeprefix(codecs.BOM_UTF8)
        if self._utf16 is None:
            self._check(chunk.decode("latin-1") if not self._seen_text else "", raw=chunk)
        else:
            self._check(self._decoded(chunk))

    def finish(self) -> None:
        if self._utf16 is not None:
            self._decoded(b"", final=True)
        if not self._seen_text:
            raise FileRefusedError(FileRefusal.EMPTY)

    def _decoded(self, chunk: bytes, *, final: bool = False) -> str:
        if self._utf16 is None:
            raise FileRefusedError(FileRefusal.TYPE)
        try:
            return self._utf16.decode(chunk, final)
        except UnicodeDecodeError:
            raise FileRefusedError(FileRefusal.TYPE) from None

    def _check(self, text: str, *, raw: bytes | None = None) -> None:
        control = self._CONTROL_BYTES.search(raw) if raw is not None else self._CONTROL_TEXT.search(text)
        if control is not None:
            raise FileRefusedError(FileRefusal.TYPE)
        if not self._seen_text and (shown := text.lstrip()):
            self._seen_text = True
            if shown.startswith("<"):
                raise FileRefusedError(FileRefusal.TYPE)


# ---------------------------------------------------------------- اکسل (ZIP)

_MAX_DIRECTORY = 1 << 20  # فهرست مرکزی چند هزار برگه هم از این کوچک‌تر است
_END, _ENTRY = struct.Struct("<4s4H2LH"), struct.Struct("<4s6H3L5H2L")
_MAX_COMMENT = 65_535
_ENCRYPTED = 0x1
_NEEDED = frozenset({"[Content_Types].xml", "xl/workbook.xml"})


def _check_workbook(tail: bytes) -> None:
    """فهرست پایان ZIP: کارپوشهٔ اکسل بی ماکرو، بی رمز، بی نام تکراری یا مسیر بیرون‌زده. خود بایگانی هرگز باز نمی‌شود."""
    names = list(_entry_names(tail))
    folded = [name.casefold() for name in names]
    unsafe = any(n.startswith("/") or "\\" in n or ".." in n.split("/") for n in names)
    macros = any(n.endswith("vbaproject.bin") for n in folded)
    if unsafe or macros or len(set(folded)) != len(folded) or not names or not set(names) >= _NEEDED:
        raise FileRefusedError(FileRefusal.TYPE)


def _entry_names(tail: bytes) -> Iterator[str]:
    refused = FileRefusedError(FileRefusal.TYPE)
    at = tail.rfind(b"PK\x05\x06", max(0, len(tail) - _END.size - _MAX_COMMENT))
    if at < 0 or at + _END.size > len(tail):
        raise refused
    _, disk, first_disk, here, total, size, _, comment = _END.unpack_from(tail, at)
    start = at - size
    if disk or first_disk or here != total or start < 0 or at + _END.size + comment != len(tail):
        raise refused  # چندتکه، ZIP64، فهرستی بزرگ‌تر از سقف یا چیزی پس از پایان بایگانی
    for _ in range(total):
        if start + _ENTRY.size > at:
            raise refused
        found = _ENTRY.unpack_from(tail, start)
        signature, flags = found[0], found[3]
        name_size, extra_size, note_size = found[10:13]
        name = tail[start + _ENTRY.size : start + _ENTRY.size + name_size]
        start += _ENTRY.size + name_size + extra_size + note_size
        if signature != b"PK\x01\x02" or flags & _ENCRYPTED or start > at:
            raise refused
        yield name.decode("utf-8", "replace")
    if start != at:
        raise refused


# ---------------------------------------------------------------- نام فایل

_MAX_NAME = 200
_FORBIDDEN = re.compile(r'[<>:"|?*]')  # ویندوز این‌ها را در نام نمی‌پذیرد
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?", re.IGNORECASE)
_ZWNJ = "\N{ZERO WIDTH NON-JOINER}"
_EDGE = " ." + _ZWNJ
_NAMELESS = "file"


def clean_file_name(raw: str) -> str:
    """نامی که روی هر سیستم‌عاملی امن است: بی مسیر، بی نویسهٔ کنترلی و وارونه‌ساز جهت، بی نام رزرو ویندوز.

    نرمال‌سازی اول می‌آید: NFKC از نویسه‌های بی‌آزاری مثل «℀» و «／» خط مورب می‌سازد و پس از آن باید بریده شود.
    """
    name = re.split(r"[/\\]", fa_normalize_text(raw))[-1]
    name = "".join(c for c in name if c == _ZWNJ or unicodedata.category(c) not in _HIDDEN)
    name = _FORBIDDEN.sub("_", name).strip(_EDGE)
    if _RESERVED.fullmatch(name):
        name = f"_{name}"
    if len(name) > _MAX_NAME:
        stem, dot, extension = name.rpartition(".")
        keep = f".{extension}" if dot and len(extension) <= _MAX_EXTENSION else ""
        name = (stem if keep else name)[: _MAX_NAME - len(keep)].rstrip(_EDGE) + keep
    return fa_normalize_text(name) or _NAMELESS


_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_MAX_EXTENSION = 10


def named_for(kind: FileKind, name: str, declared: str | None) -> str:
    """نام و نوع اعلام‌شده باید با محتوا بخواند؛ نامی که پسوند ندارد پسوند همان نوع را می‌گیرد."""
    told = (declared or "").partition(";")[0].strip().lower()
    if told not in _UNDECLARED and told != kind.content_type and told not in kind.declared:
        raise FileRefusedError(FileRefusal.MISMATCH)
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem:
        return f"{name}.{kind.extensions[0]}"
    if extension.lower() not in kind.extensions:
        raise FileRefusedError(FileRefusal.MISMATCH)
    return name


# ---------------------------------------------------------------- رمز محتوا


class FileDamagedError(ValueError):
    """محتوای ذخیره‌شده دست خورده، بریده یا مال پیوست دیگری است."""


class FileCipher:
    """AES-256-GCM تکه‌تکه (ساخت STREAM): هر تکه برچسب خودش را دارد، پس هیچ بایتی پیش از سنجش بیرون نمی‌رود.

    شمارهٔ تکه و نشان «آخرین تکه» در nonce است، پس جابه‌جا کردن، تکرار و بریدن تکه‌ها کشف می‌شود. کلید برای هر فایل
    تازه است؛ مستأجر و شناسهٔ پیوست در AAD است تا فایل دو ردیف جای هم ننشیند.
    """

    SEGMENT = 256 * 1024
    KEY_BYTES = 32
    _TAG = 16
    SEALED = SEGMENT + _TAG

    def __init__(self, key: bytes, *, tenant_id: UUID, attachment_id: UUID) -> None:
        self._aead = AESGCM(key)
        self._aad = b"hk.attachment.v1\x00" + tenant_id.bytes + attachment_id.bytes

    @staticmethod
    def _nonce(index: int, *, last: bool) -> bytes:
        return index.to_bytes(11) + (b"\x01" if last else b"\x00")

    def seal(self, index: int, segment: bytes, *, last: bool) -> bytes:
        return self._aead.encrypt(self._nonce(index, last=last), segment, self._aad)

    def open(self, index: int, sealed: bytes, *, last: bool) -> bytes:
        try:
            return self._aead.decrypt(self._nonce(index, last=last), sealed, self._aad)
        except InvalidTag:
            raise FileDamagedError(f"segment {index} of the stored file does not verify") from None
