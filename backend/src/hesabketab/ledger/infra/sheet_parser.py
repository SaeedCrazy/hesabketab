"""تجزیهٔ فایل اکسل و CSV در یک فرایند جدا، با سقف حافظه و زمان پردازنده.

فایل را کاربر داده و قابل اعتماد نیست. فایلی چندده‌کیلوبایتی می‌تواند هنگام تجزیه چند گیگابایت حافظه بگیرد یا پردازنده را
دقیقه‌ها نگه دارد و کار همهٔ کسب‌وکارهای همان کارگر را بخواباند. برای همین `spreadsheet.py` این فایل را مستقل اجرا می‌کند:
سیستم‌عامل سقف‌ها را نگه می‌دارد، محیطش هیچ رازی ندارد، و مرگ آن فقط پاسخ همان فایل است.

پس این‌جا فقط کتابخانهٔ استاندارد و `openpyxl` می‌آید. ورودی خود فایل است و خروجی سطرهای JSON: نخست خلاصه (`rows`، `head`)
یا دلیل رد شدن (`refused`)، سپس تکه‌های ردیف. هر خانه متنی است که حرف نخستش نوع آن را می‌گوید.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import resource
import sys
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from numbers import Real
from typing import Any, Final, Literal, override
from xml.etree.ElementTree import ParseError

from openpyxl.reader.excel import ExcelReader
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet._reader import WorkSheetParser

__all__ = ["BAD", "DAY", "FORMULA", "NUMBER", "TEXT", "RefusedSheetError", "SheetLimits", "encoded"]

TEXT, NUMBER, DAY, FORMULA, BAD = "t", "n", "d", "f", "b"  # حرف نخست هر خانه
type Cell = str | None
type Row = tuple[int, Sequence[Cell]]


@dataclass(frozen=True, slots=True)
class SheetLimits:
    unpacked: int = 64 << 20  # بایت؛ جمع همهٔ عضوهای بازشدهٔ بایگانی
    entries: int = 1000
    rows: int = 50_000  # ردیف پر، بی سطر عنوان
    columns: int = 50
    output: int = 64 << 20  # بایت؛ متن مشترک اکسل می‌تواند در میلیون‌ها خانه تکرار شود
    memory: int = 512 << 20  # بایت؛ فضای نشانی فرایند
    cpu: int = 60  # ثانیه


class RefusedSheetError(Exception):
    """فایل پذیرفته نیست: `kind` می‌گوید خوانا نیست یا از سقف گذشته و `detail` دلیل یا همان سقف است."""

    def __init__(self, kind: Literal["unreadable", "too_large"], detail: str) -> None:
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail


_ZIP: Final = b"PK\x03\x04"
_READ: Final = 1 << 16
_CHUNK: Final = 2000  # ردیف در هر سطر خروجی
_LAST_ROW: Final = 1 << 20  # آخرین ردیف اکسل
_DECLARATION: Final = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_PRECISE: Final = 10**15  # عدد اعشاری اکسل تا ۱۵ رقم دقیق است
_DELIMITERS: Final = "\t;,|"
_NO_MEMORY: Final = 1  # XML_ERROR_NO_MEMORY در expat
_BROKEN: Final = (
    AttributeError, EOFError, IndexError, InvalidFileException, KeyError, NotImplementedError, OSError, OverflowError,
    ParseError, RuntimeError, TypeError, ValueError, zipfile.BadZipFile, zlib.error,
)  # fmt: skip


def encoded(content: bytes, limits: SheetLimits) -> list[bytes]:
    """سطرهای خروجی برای نخستین برگهٔ پیدا: خلاصه و سپس تکه‌ها. نخستین ردیف پر، عنوان‌هاست."""
    try:
        rows = _workbook(content, limits) if content.startswith(_ZIP) else _delimited(content)
        return _encoded(_filled(rows, limits), limits)
    except _BROKEN as exc:
        if isinstance(exc, ParseError) and exc.code == _NO_MEMORY:
            raise RefusedSheetError("too_large", "memory") from exc
        raise RefusedSheetError("unreadable", "damaged") from exc


def _encoded(rows: Iterator[Row], limits: SheetLimits) -> list[bytes]:
    """ردیف‌ها همان‌جا که خوانده می‌شوند به بایت می‌رسند؛ شیء پایتونی همهٔ خانه‌ها با هم در حافظه نمی‌ماند."""
    head = next(rows, None)
    out: list[bytes] = [b""]
    chunk: list[Row] = []
    count, left = 0, limits.output
    for row in rows:
        chunk.append(row)
        count += 1
        if len(chunk) == _CHUNK:
            left = _write(out, chunk, left, limits)
            chunk = []
    if chunk:
        left = _write(out, chunk, left, limits)
    out[0] = json.dumps({"head": head, "rows": count}).encode()
    return out


def _write(out: list[bytes], rows: Sequence[Row], left: int, limits: SheetLimits) -> int:
    line = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    if len(line) > left:
        raise RefusedSheetError("too_large", f"{limits.output >> 20} MiB of text")
    out.append(line)
    return left - len(line)


def _filled(rows: Iterator[Row], limits: SheetLimits) -> Iterator[Row]:
    found = 0
    for number, cells in rows:
        if all(cell is None for cell in cells):
            continue
        if len(cells) > limits.columns and any(cell is not None for cell in cells[limits.columns :]):
            raise RefusedSheetError("too_large", f"{limits.columns} columns")
        if found > limits.rows:
            raise RefusedSheetError("too_large", f"{limits.rows} rows")
        found += 1
        yield number, cells[: limits.columns]


# ---------------------------------------------------------------- اکسل


class _Archive(zipfile.ZipFile):
    """بایگانی‌ای که هر عضو را پیش از رسیدن به تجزیه‌گر می‌سنجد، با هر نامی که دارد.

    نام و نوع عضوها را خود فایل می‌گوید؛ سنجش از روی پسوند دور زده می‌شد. `read` هم از همین `open` می‌گذرد. تصویر SVG که
    کسی آن را تجزیه نمی‌کند می‌تواند اعلان داشته باشد.
    """

    @override
    def open(self, name: str | zipfile.ZipInfo, mode: Any = "r", *args: Any, **kwargs: Any) -> Any:
        with super().open(name) as stream:
            content = stream.read()
        # صفرهای UTF-16 برداشته می‌شود تا اعلان در آن رمزگذاری هم دیده شود. expat رمزگذاری دیگری را که حروف لاتینش جای
        # دیگری باشد نمی‌پذیرد.
        if _DECLARATION.search(content.replace(b"\x00", b"")):
            raise RefusedSheetError("unreadable", "declaration")
        return io.BytesIO(content)


def _workbook(content: bytes, limits: SheetLimits) -> Iterator[Row]:
    _inspect(content, limits)
    reader: Any = ExcelReader(io.BytesIO(content), read_only=True, keep_links=False)
    reader.archive = _Archive(io.BytesIO(content))  # `load_workbook` بایگانی خودش را باز می‌کند و راه دیگری ندارد
    reader.read()
    book = reader.wb
    sheet = next((sheet for sheet in book.worksheets if sheet.sheet_state == "visible"), None)
    if sheet is None:
        raise RefusedSheetError("unreadable", "no_sheet")
    with sheet._get_source() as source:
        yield from _rows(_parser(book, sheet, source), limits)


def _parser(book: Any, sheet: Any, source: Any) -> WorkSheetParser:
    """خود تجزیه‌گر openpyxl، نه `iter_rows`: آن یکی به محدودهٔ نوشته‌شده در فایل اعتماد می‌کند و ردیف و ستون بیرون از
    آن را بی‌خبر کنار می‌گذارد، و تا شمارهٔ ردیفی که فایل ادعا کند ردیف خالی می‌سازد."""
    return WorkSheetParser(
        source, sheet._shared_strings,
        epoch=book.epoch, date_formats=book._date_formats, timedelta_formats=book._timedelta_formats,
    )  # fmt: skip


def _rows(parser: WorkSheetParser, limits: SheetLimits) -> Iterator[Row]:
    last = 0
    for number, cells in parser.parse():
        if not last < number <= _LAST_ROW:  # ردیف تکراری یا وارونه: اکسل هم چنین فایلی را خراب می‌داند
            raise RefusedSheetError("unreadable", "damaged")
        last = number
        row: list[Cell] = [None] * limits.columns
        for cell in cells:
            value, column = _cell(cell["value"], cell["data_type"]), cell["column"]
            if value is None:
                continue
            if column > limits.columns:
                raise RefusedSheetError("too_large", f"{limits.columns} columns")
            if row[column - 1] is not None:
                raise RefusedSheetError("unreadable", "damaged")
            row[column - 1] = value
        yield number, row


def _inspect(content: bytes, limits: SheetLimits) -> None:
    """پیش از تجزیه: هر عضو واقعاً باز و شمرده می‌شود، چون اندازهٔ نوشته‌شده در سرآیند می‌تواند دروغ باشد."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = archive.infolist()
        if len(members) > limits.entries:
            raise RefusedSheetError("too_large", f"{limits.entries} parts")
        left = limits.unpacked
        for member in members:
            if member.flag_bits & 1:
                raise RefusedSheetError("unreadable", "encrypted")
            if member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                raise RefusedSheetError("unreadable", "compression")
            with archive.open(member) as stream:
                while chunk := stream.read(_READ):
                    left -= len(chunk)
                    if left < 0:
                        raise RefusedSheetError("too_large", f"{limits.unpacked >> 20} MiB unpacked")


def _cell(value: object, data_type: str) -> Cell:  # noqa: PLR0911 — یک شاخه برای هر نوع خانه
    if value is None:
        return None
    if data_type == "f":
        return FORMULA
    if data_type == "e":
        return BAD
    match value:
        case str() as text:
            return TEXT + text if text.strip() else None
        case bool():
            return BAD
        case int() as number:
            return f"{NUMBER}{number}"
        case datetime() as moment:
            return DAY + moment.date().isoformat()
        case date() as day:
            return DAY + day.isoformat()
        case Real() as number if abs(number) < _PRECISE:  # type: ignore[operator]
            return NUMBER + format(Decimal(f"{number:.15g}"), "f")
        case _:
            return BAD


# ---------------------------------------------------------------- متن جداشده


def _delimited(content: bytes) -> Iterator[Row]:
    text = _decoded(content)
    first = next((line for line in io.StringIO(text) if line.strip()), "")
    delimiter = max(_DELIMITERS, key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        for number, cells in enumerate(reader, start=1):
            yield number, [_written(cell) for cell in cells]
    except csv.Error as exc:
        raise RefusedSheetError("unreadable", "csv") from exc


def _decoded(content: bytes) -> str:
    """UTF-8 و UTF-16 با نشانهٔ آغاز فایل، UTF-8 بی نشانه، و وگرنه رمزگذاری فارسی ویندوز."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = content.decode("utf-16")
    else:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1256")
    if "\x00" in text:
        raise RefusedSheetError("unreadable", "binary")
    return text


def _written(cell: str) -> Cell:
    text = cell.strip()
    if text.startswith("="):  # اکسل هنگام باز کردن همین متن را فرمول می‌خواند
        return FORMULA
    return TEXT + text if text else None


# ---------------------------------------------------------------- فرایند


def _confine(limits: SheetLimits) -> None:
    """پیش از خواندن نخستین بایت. سقف سخت را خود فرایند هم بالا نمی‌برد و فایلی نمی‌سازد."""
    os.nice(10)  # کارهای دیگر همین ماشین جلوترند
    for kind, limit in (
        (resource.RLIMIT_AS, limits.memory),
        (resource.RLIMIT_CPU, limits.cpu),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),
    ):
        resource.setrlimit(kind, (limit, limit))


def main() -> None:
    limits = SheetLimits(**json.loads(sys.argv[1]))
    _confine(limits)
    answer, refused = [], ("too_large", "memory")
    try:
        answer = encoded(sys.stdin.buffer.read(), limits)
    except RefusedSheetError as exc:
        refused = (exc.kind, exc.detail)
    except MemoryError:
        pass  # تا پایان این بلوک هنوز همهٔ حافظه در دست خطاست؛ پاسخ پس از آن ساخته می‌شود
    for line in answer or [json.dumps({"refused": refused}).encode()]:
        sys.stdout.buffer.write(line + b"\n")
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
