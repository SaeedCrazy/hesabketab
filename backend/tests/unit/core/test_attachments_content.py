"""نوع واقعی فایل، نام امن و رمز تکه‌تکه (۰۲ §۵.۱۱): هر بارگذاری دشمن فرض می‌شود."""

from __future__ import annotations

import struct
import warnings
import zipfile
from collections.abc import Callable
from io import BytesIO
from uuid import uuid4

import pytest
from tests.support.attachments import CSV, HTML, JPEG, OLE, PDF, PNG, SVG, archive, pieces, workbook

from hesabketab.core.domain.attachments import (
    ContentInspector,
    FileCipher,
    FileDamagedError,
    FileRefusal,
    FileRefusedError,
    clean_file_name,
    named_for,
)
from hesabketab.kernel.text.normalize import fa_normalize_text

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def inspect(body: bytes, step: int = 1 << 16) -> str:
    inspector = ContentInspector()
    for piece in pieces(body, step):
        inspector.feed(piece)
    return inspector.finish().content_type


@pytest.mark.parametrize("step", [1, 7, 4096, 1 << 16])
@pytest.mark.parametrize(
    ("body", "type_"),
    [
        (PDF, "application/pdf"),
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (b"GIF89a" + bytes(10), "image/gif"),
        (b"RIFF\x10\x00\x00\x00WEBPVP8 " + bytes(8), "image/webp"),
        (b"\x00\x00\x00\x18ftypheic" + bytes(8), "image/heic"),
        (CSV, "text/csv"),
        (b"\xef\xbb\xbf" + CSV, "text/csv"),
        ("کد,نام\r\n".encode("utf-16"), "text/csv"),
        ("کد,نام\r\nپ,چ\r\n".encode("cp1256"), "text/csv"),
        (b"a,b\n" * 5000, "text/csv"),
    ],
)
def test_the_type_comes_from_the_content(body: bytes, type_: str, step: int) -> None:
    assert inspect(body, step) == type_


def test_a_workbook_is_known_by_its_directory() -> None:
    assert inspect(workbook()) == XLSX
    many = {f"xl/worksheets/sheet{n}.xml": b"x" * 200 for n in range(2, 900)}
    assert inspect(workbook(**many), 1000) == XLSX


@pytest.mark.parametrize(
    "body",
    [
        HTML,
        SVG,
        b"\n\t  " + HTML,
        b"\xef\xbb\xbf" + SVG,
        "<html>".encode("utf-16"),
        b"MZ\x90\x00\x03\x00" + bytes(64),
        b"\x7fELF" + bytes(64),
        b"a,b\n" * 5000 + b"\x00",
        "a,b\n\x01".encode("utf-16"),
        b"\xff\xfe\x00\xd8",  # نیمهٔ جاماندهٔ UTF-16
        b" " + PDF[:4] + b"\x00",
        OLE + "Workbook".encode("utf-16-le") + "_VBA_PROJECT_CUR".encode("utf-16-le"),
        OLE + "WordDocument".encode("utf-16-le"),
        OLE + "MsiPackage".encode("utf-16-le"),
    ],
    ids=lambda body: repr(body[:12]),
)
def test_markup_and_programs_are_refused(body: bytes) -> None:
    with pytest.raises(FileRefusedError) as refused:
        inspect(body)
    assert refused.value.reason is FileRefusal.TYPE


@pytest.mark.parametrize("body", [b"", b" \r\n\t ", b"\xef\xbb\xbf", b"\xff\xfe"])
def test_nothing_is_not_a_file(body: bytes) -> None:
    with pytest.raises(FileRefusedError) as refused:
        inspect(body)
    assert refused.value.reason is FileRefusal.EMPTY


def _twice() -> bytes:
    out = BytesIO(workbook())
    with warnings.catch_warnings(), zipfile.ZipFile(out, "a") as target:
        warnings.simplefilter("ignore")
        target.writestr("xl/workbook.xml", b"<other/>")
    return out.getvalue()


def _patched(offset: int, value: bytes) -> bytes:
    """تغییر رکورد پایان بایگانی."""
    body = bytearray(workbook())
    at = body.rfind(b"PK\x05\x06") + offset
    body[at : at + len(value)] = value
    return bytes(body)


def _encrypted() -> bytes:
    body = bytearray(workbook())
    at = body.find(b"PK\x01\x02") + 8
    body[at] |= 1
    return bytes(body)


@pytest.mark.parametrize(
    "make",
    [
        lambda: archive({"a.txt": b"zip"}),
        lambda: workbook(**{"xl/workbook.xml": None}),
        lambda: workbook(**{"[Content_Types].xml": None}),
        lambda: workbook(**{"xl/vbaProject.bin": b"macro"}),
        lambda: workbook(**{"xl/VBAPROJECT.BIN": b"macro"}),
        lambda: workbook(**{"../../etc/passwd": b"x"}),
        lambda: workbook(**{"/etc/passwd": b"x"}),
        lambda: workbook(**{"xl\\..\\x": b"x"}),
        _twice,
        lambda: workbook(**{"XL/Workbook.xml": b"x"}),
        lambda: workbook() + b"\x00",
        lambda: workbook() + HTML,
        lambda: workbook()[:-1],
        lambda: workbook()[:200],
        lambda: _patched(10, struct.pack("<H", 0xFFFF)),
        lambda: _patched(8, struct.pack("<HH", 9, 9)),
        lambda: _patched(12, struct.pack("<L", 0xFFFFFFFF)),
        lambda: _patched(4, struct.pack("<H", 1)),
        _encrypted,
    ],
    ids=range(19),
)
def test_a_strange_archive_is_not_a_workbook(make: Callable[[], bytes]) -> None:
    with pytest.raises(FileRefusedError) as refused:
        inspect(make())
    assert refused.value.reason is FileRefusal.TYPE


def test_a_huge_directory_is_refused_without_holding_it() -> None:
    """فهرست پایان بایگانی سقف دارد؛ ده‌ها هزار مدخل حافظه نمی‌گیرد."""
    many = {f"xl/{'n' * 200}{n}.xml": b"" for n in range(6_000)}
    with pytest.raises(FileRefusedError):
        inspect(workbook(**many))


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("فاکتور ۱۲.pdf", "فاکتور ۱۲.pdf"),
        ("كتاب.pdf", "کتاب.pdf"),
        ("می‌شود.csv", "می‌شود.csv"),
        ("C:\\Users\\x\\a.pdf", "a.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a／b.pdf", "b.pdf"),
        ("x℀b.pdf", "c b.pdf"),
        ("invoice\u202efdp.exe", "invoicefdp.exe"),
        ("a\r\nSet-Cookie: x.pdf", "aSet-Cookie_ x.pdf"),
        ('a"; filename="b.exe', "a_; filename=_b.exe"),
        ("nul.pdf", "_nul.pdf"),
        ("COM1", "_COM1"),
        ("a.pdf. . ", "a.pdf"),
        (".htaccess", "htaccess"),
        ("...", "file"),
        ("", "file"),
        ("\x00\x07", "file"),
        ("ب" * 300 + ".pdf", "ب" * 196 + ".pdf"),
        ("x" * 300, "x" * 200),
        ("a." + "x" * 300, "a." + "x" * 198),
    ],
)
def test_a_name_is_safe_on_every_system(raw: str, name: str) -> None:
    cleaned = clean_file_name(raw)
    if raw == "x℀b.pdf":  # NFKC خودش خط مورب می‌سازد
        assert "/" not in cleaned
        assert cleaned.endswith("b.pdf")
        return
    assert cleaned == name
    assert fa_normalize_text(cleaned) == cleaned


@pytest.mark.parametrize(
    ("name", "declared", "stored"),
    [
        ("a.PDF", "application/pdf", "a.PDF"),
        ("a.pdf", None, "a.pdf"),
        ("a.pdf", "application/octet-stream", "a.pdf"),
        ("a.pdf", "Application/PDF; charset=binary", "a.pdf"),
        ("scan", None, "scan.pdf"),
    ],
)
def test_a_name_that_fits_the_content(name: str, declared: str | None, stored: str) -> None:
    inspector = ContentInspector()
    inspector.feed(PDF)
    assert named_for(inspector.finish(), name, declared) == stored


@pytest.mark.parametrize(
    ("name", "declared"), [("a.html", None), ("a.pdf", "text/html"), ("a.pdf.exe", None), ("a.png", "image/png")]
)
def test_a_name_or_type_that_lies_is_refused(name: str, declared: str | None) -> None:
    inspector = ContentInspector()
    inspector.feed(PDF)
    with pytest.raises(FileRefusedError) as refused:
        named_for(inspector.finish(), name, declared)
    assert refused.value.reason is FileRefusal.MISMATCH


# ---------------------------------------------------------------- رمز


def _sealed(cipher: FileCipher, *segments: bytes) -> list[bytes]:
    last = len(segments) - 1
    return [cipher.seal(n, segment, last=n == last) for n, segment in enumerate(segments)]


def test_segments_open_only_in_their_own_place() -> None:
    key, tenant, file = bytes(32), uuid4(), uuid4()
    cipher = FileCipher(key, tenant_id=tenant, attachment_id=file)
    first, second, third = _sealed(cipher, b"a" * 10, b"b" * 10, b"c")
    assert cipher.open(1, second, last=False) == b"b" * 10
    wrong: list[Callable[[], bytes]] = [
        lambda: cipher.open(0, second, last=False),  # جابه‌جا
        lambda: cipher.open(1, second, last=True),  # فایل بریده که تکهٔ میانی را آخر جا می‌زند
        lambda: cipher.open(2, third, last=False),  # چیزی پس از پایان
        lambda: cipher.open(0, first[:-1] + bytes([first[-1] ^ 1]), last=False),
        lambda: cipher.open(0, b"", last=True),
        lambda: FileCipher(key, tenant_id=uuid4(), attachment_id=file).open(0, first, last=False),
        lambda: FileCipher(key, tenant_id=tenant, attachment_id=uuid4()).open(0, first, last=False),
        lambda: FileCipher(b"\x01" * 32, tenant_id=tenant, attachment_id=file).open(0, first, last=False),
    ]
    for attempt in wrong:
        with pytest.raises(FileDamagedError):
            attempt()
