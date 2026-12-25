"""فایل پیش‌نویس سندها: معنی خانه‌ها، ایراد با ردیف و ستون، و فایل‌های بدخواه (INV-LED-41).

هیچ چیز حدس زده نمی‌شود: واحد مبلغ، جای جداکنندهٔ هزارگان، سال دورقمی و ستون ناشناخته.
"""

from __future__ import annotations

import asyncio
import io
import signal
import zipfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import ValidationError

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.time.jalali import to_jalali
from hesabketab.ledger.api.journal_import import ImportDraftsIn
from hesabketab.ledger.domain.journal_import import Cell, Faults, ImportedVoucher, SheetReader, read_columns
from hesabketab.ledger.infra import sheet_parser
from hesabketab.ledger.infra.sheet_parser import RefusedSheetError, encoded
from hesabketab.ledger.infra.spreadsheet import MAX_FILE, Row, SheetLimits, read_sheet

HEAD = ("شماره سند", "تاریخ", "کد حساب", "بدهکار", "بستانکار", "شرح")
KINDS = {"cost_center": "مرکز هزینه", "project": "پروژه"}


def xlsx(*rows: Sequence[Any], prepare: Callable[[Any], None] | None = None) -> bytes:
    book = Workbook()
    sheet = book.active
    assert isinstance(sheet, Worksheet)
    for row in rows:
        sheet.append(list(row))
    if prepare is not None:
        prepare(book)
    out = io.BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def read(*rows: Sequence[Any], head: Sequence[Cell] = HEAD) -> tuple[list[ImportedVoucher], list[tuple[Any, ...]]]:
    """سندها و ایرادها به شکل (ردیف، ستون، کد). عدد پایتون مثل عدد اکسل است."""
    cells = [[Decimal(cell) if type(cell) is int else cell for cell in row] for row in rows]
    faults = Faults()
    columns = read_columns(1, head, KINDS, faults)
    reader = SheetReader(columns, faults)
    if not faults.count:
        reader.read(enumerate(cells, start=2))
    return list(reader.vouchers.values()), [(item.row, item.column, item.code) for item in faults.items]


def rows_of(content: bytes, limits: SheetLimits | None = None) -> list[Row]:
    """همهٔ ردیف‌ها، از ردیف عنوان."""
    sheet = asyncio.run(read_sheet(content, limits))
    below = [row for chunk in sheet.chunks() for row in chunk]
    assert len(below) == sheet.total
    return [sheet.head, *below] if sheet.head is not None else below


def refusal(content: bytes, limits: SheetLimits | None = None) -> tuple[ErrorCode, Any]:
    with pytest.raises(ProblemError) as caught:
        rows_of(content, limits)
    return caught.value.code, next(iter(caught.value.params.values()))


# ---------------------------------------------------------------- واحد مبلغ


@pytest.mark.inv("INV-LED-41")
def test_inv_led_41_the_user_always_says_the_unit() -> None:
    """بی واحد مبلغ درخواست پذیرفته نیست و مقدار پیش‌فرضی هم ندارد."""
    ids = {"company_id": uuid7(), "attachment_id": uuid7()}
    with pytest.raises(ValidationError):
        ImportDraftsIn.model_validate(ids)
    for wrong in ("rial", "تومان", "", None):
        with pytest.raises(ValidationError):
            ImportDraftsIn.model_validate(ids | {"amount_unit": wrong})
    assert ImportDraftsIn.model_fields["amount_unit"].is_required()


# ---------------------------------------------------------------- خانه‌ها


@pytest.mark.parametrize(
    ("written", "amount"),
    [
        ("۱٬۲۳۴٬۵۶۷", 1234567),
        ("١٬٢٣٤٬٥٦٧", 1234567),  # رقم عربی
        ("1,234,567", 1234567),
        ("۱،۲۳۴،۵۶۷", 1234567),
        ("1234567", 1234567),
        ("۱۲۳۴٫۵", "1234.5"),
        ("1,234.50", "1234.50"),
        (" ۵۰۰ ", 500),
        ("\u200f500\u200e", 500),
        (Decimal(750), 750),
    ],
)
def test_amounts_as_people_write_them(written: Cell, amount: int | str) -> None:
    [voucher], faults = read((1, "1405/09/01", 1305, written, None, None))
    assert faults == []
    assert voucher.lines[0].debit == Decimal(amount)


@pytest.mark.parametrize(
    "written",
    [
        "1,23", "12,34,567", "1.234.567", "۱۲/۵", "ده هزار", "-500", "5e3", "1 000 ریال", "(500)",
        "1." + "0" * 90 + "1", Decimal("1e-300"),  # بیش از دقت محاسبه: گرد نمی‌شود، رد می‌شود
    ],
)  # fmt: skip
def test_an_amount_that_can_be_read_two_ways_is_refused(written: Cell) -> None:
    vouchers, faults = read((1, "1405/09/01", 1305, written, None, None))
    assert faults == [(2, "بدهکار", ErrorCode.VALIDATION_INVALID.value)]
    assert all(not voucher.lines for voucher in vouchers)


@given(number=st.integers(1, 10**19), style=st.sampled_from(("fa", "ar", "latin")), grouped=st.booleans())
def test_every_way_of_writing_a_whole_number_is_the_same_number(number: int, style: str, grouped: bool) -> None:
    text = f"{number:,}" if grouped else str(number)
    digits = {"fa": "۰۱۲۳۴۵۶۷۸۹", "ar": "٠١٢٣٤٥٦٧٨٩", "latin": "0123456789"}[style]
    text = text.translate(str.maketrans("0123456789,", digits + ("," if style == "latin" else "٬")))
    [voucher], faults = read((1, "1405/09/01", 1305, None, text, None))
    assert faults == []
    assert voucher.lines[0].credit == number


@pytest.mark.parametrize(
    ("written", "day"),
    [
        ("1405/09/01", date(2026, 11, 22)),
        ("۱۴۰۵/۹/۱", date(2026, 11, 22)),
        ("1405-09-01", date(2026, 11, 22)),
        ("۱۴۰۵۰۹۰۱", date(2026, 11, 22)),
        (Decimal(14050901), date(2026, 11, 22)),
        ("1403/12/30", date(2025, 3, 20)),  # سال کبیسه
        ("2026-11-22", date(2026, 11, 22)),
        (date(2026, 11, 22), date(2026, 11, 22)),
    ],
)
def test_dates_are_jalali_or_gregorian_by_their_year(written: Cell, day: date) -> None:
    [voucher], faults = read((1, written, 1305, 5, None, None))
    assert (faults, voucher.on) == ([], day)


@pytest.mark.parametrize(
    "written",
    [
        "05/09/01", "1405/13/01", "1405/12/30", "1404/12/30", "01/09/1405", "1405/9", "1600/01/01",
        date(1405, 9, 1),  # خانهٔ تاریخ اکسل میلادی است؛ سال ۱۴۰۵ در آن یعنی برنامه‌ای شمسی را بی تبدیل نوشته
    ],
)  # fmt: skip
def test_a_date_is_never_guessed(written: Cell) -> None:
    """سال دورقمی، ۳۰ اسفند سال غیرکبیسه، ترتیب وارونه و خانهٔ تاریخ با سال شمسی ایراد دارد."""
    _, faults = read((1, written, 1305, 5, None, None))
    assert faults == [(2, "تاریخ", ErrorCode.VALIDATION_INVALID.value)]


@given(day=st.dates(date(1990, 1, 1), date(2050, 1, 1)))
def test_every_jalali_day_is_read_back(day: date) -> None:
    [voucher], faults = read((1, to_jalali(day).isoformat(), 1305, 5, None, None))
    assert (faults, voucher.on) == ([], day)


# ---------------------------------------------------------------- ستون‌ها و ردیف‌ها


def test_rows_with_one_number_are_one_voucher() -> None:
    """ردیف‌های بعدی سند تاریخ و شرح را خالی می‌گذارند یا همان را تکرار می‌کنند، ولی عوض نمی‌کنند."""
    head = (*HEAD, "شرح سند", "مرکز هزینه", "کد شعبه", "ارز", "نرخ ارز", "تعداد")
    vouchers, faults = read(
        ("۱۲", "1405/09/01", "7202", 100, None, "اجاره", "اجارهٔ آذر", "CC1", "b1", None, None, "۲"),
        (12, None, "1102", None, "۰٫۰۱", None, None, None, None, "usd", "10000", None),
        (13, "1405/09/02", "1305", 1, None, None, None, None, None, None, None, None),
        (12, "1405/09/01", "1305", None, 5, None, "اجارهٔ آذر", None, "B1", None, None, None),
        head=head,
    )
    assert faults == [(5, "کد شعبه", ErrorCode.LEDGER_IMPORT_VOUCHER_MIXED.value)]
    first, second = vouchers
    assert (first.number, first.row, first.branch, first.description) == ("12", 2, "b1", "اجارهٔ آذر")
    assert (len(first.lines), len(second.lines)) == (2, 1)
    line = first.lines[1]
    assert (line.currency, line.rate, line.credit, line.row) == ("USD", Decimal(10000), Decimal("0.01"), 3)
    assert first.lines[0].dimensions == {"cost_center": "CC1"}
    assert first.lines[0].quantity == 2


def test_every_wrong_cell_has_its_row_and_column() -> None:
    _, faults = read(
        (None, "1405/09/01", 1305, 5, None, None),
        (1, None, 1305, 5, None, None),
        (2, "1405/09/01", None, 5, None, None),
        (3, "1405/09/01", 1305, 5, 6, None),
        (4, "1405/09/01", 1305, None, None, None),
        (5, "1405/09/01", 1305, "x", "y", "ش" * 501),
        (6, "1405/09/01", 1305, 5, None, None, "زیر هیچ عنوانی نیست"),
    )
    missing, invalid = ErrorCode.VALIDATION_MISSING.value, ErrorCode.VALIDATION_INVALID.value
    assert faults == [
        (2, "شماره سند", missing),
        (3, "تاریخ", missing),
        (4, "کد حساب", missing),
        (5, "بستانکار", invalid),
        (6, "بدهکار", missing),
        (7, "بدهکار", invalid),
        (7, "بستانکار", invalid),
        (7, "شرح", invalid),
        (8, None, ErrorCode.LEDGER_IMPORT_COLUMN_INVALID.value),
    ]


def test_columns_are_known_or_refused() -> None:
    """عنوان انگلیسی، نیم‌فاصله و «ي» عربی شناخته می‌شود؛ ستون اشتباه‌نوشته بی‌خبر جا نمی‌ماند."""
    english = ("Voucher", "DATE", "account", "Debit", "credit", "Account Name")
    vouchers, faults = read((1, "2026-11-22", 1305, 5, None, "هر چه"), head=english)
    assert (faults, len(vouchers)) == ([], 1)
    arabic = ("شماره‌سند", "تاريخ", "كد حساب", "بدهکار", "بستانکار", "کد مرکز هزینه")
    assert read((1, "1405/09/01", 1305, 5, None, "CC1"), head=arabic)[1] == []
    _, faults = read(head=("شماره سند", "تاریخ", "بدهکار", "بدهکار", "پروژهء", "مبلغ"))
    invalid, missing = ErrorCode.LEDGER_IMPORT_COLUMN_INVALID.value, ErrorCode.LEDGER_IMPORT_COLUMN_MISSING.value
    assert faults == [
        (1, "بدهکار", invalid), (1, "پروژهء", invalid), (1, "مبلغ", invalid),
        (1, "کد حساب", missing), (1, "بستانکار", missing),
    ]  # fmt: skip


def test_a_file_without_a_header_row_is_told_so() -> None:
    """نخستین ردیف، سطر داده است یا عنوان گزارش: تاریخ و عدد واقعی اکسل ستون ناشناخته است، نه خرابی کار."""
    unknown = ErrorCode.LEDGER_IMPORT_COLUMN_INVALID.value
    for head in ((1, date(2026, 11, 22), 1305, 5, None, None), ("گزارش", date(2026, 11, 22))):
        rows = rows_of(xlsx(head, HEAD, (1, "1405/09/01", 1305, 5, None, None)))
        faults = Faults()
        read_columns(*rows[0], KINDS, faults)
        assert (1, "2026-11-22", unknown) in [(item.row, item.column, item.code) for item in faults.items]


def test_a_long_title_is_cut_in_the_answer() -> None:
    faults = Faults()
    read_columns(1, ("ش" * 32_000,), KINDS, faults)
    assert (len(faults.items[0].column or ""), faults.items[0].params["column"]) == (100, faults.items[0].column)


def test_a_file_full_of_mistakes_makes_a_short_answer() -> None:
    faults = Faults()
    reader = SheetReader(read_columns(1, HEAD, KINDS, faults), faults)
    reader.read((number, ("x",) * 6) for number in range(2, 5002))
    assert len(faults.items) == 200
    assert faults.count >= 5000


def test_a_voucher_is_not_longer_than_a_draft() -> None:
    rows = [(1, "1405/09/01", 1305, 1, None, None)] * 2005
    _, faults = read(*rows)
    assert faults == [(2002, "شماره سند", ErrorCode.LEDGER_JOURNAL_TOO_MANY_LINES.value)]


# ---------------------------------------------------------------- فایل


def test_an_excel_file_keeps_its_row_numbers() -> None:
    """ردیف خالی رد می‌شود ولی شماره‌ها همان شمارهٔ ردیف در اکسل می‌ماند؛ عدد و تاریخ واقعی اکسل هم خوانده می‌شود."""
    content = xlsx(
        HEAD,
        (),
        (1, date(2026, 11, 22), 1305, 0.1, None, "متن"),
        (1, time(10, 30), True, 1e20, None, None),
    )
    rows = rows_of(content)
    assert [number for number, _ in rows] == [1, 3, 4]
    assert rows[1][1][:4] == [Decimal(1), date(2026, 11, 22), Decimal(1305), Decimal("0.1")]
    vouchers, faults = read(*[cells for _, cells in rows[1:]])
    assert vouchers[0].lines[0].debit == Decimal("0.1")
    assert [column for _, column, _ in faults] == ["کد حساب", "بدهکار", "تاریخ"]


def test_a_formula_is_reported_and_never_calculated() -> None:
    """نه فرمول و نه مقدار ذخیره‌شده‌اش پذیرفته می‌شود؛ متنی که در CSV با «=» آغاز شود هم فرمول است."""
    rows = rows_of(xlsx(HEAD, (1, "1405/09/01", 1305, "=SUM(1,2)", None, '=HYPERLINK("http://x","y")')))
    _, faults = read(rows[1][1])
    formula = ErrorCode.LEDGER_IMPORT_FORMULA_CELL.value
    assert faults == [(2, "بدهکار", formula), (2, "شرح", formula)]
    text = "شماره سند,تاریخ,کد حساب,بدهکار,بستانکار,شرح\n1,1405/09/01,1305,5,,=cmd|'/c calc'!A1\n"
    _, faults = read(rows_of(text.encode())[1][1])
    assert faults == [(2, "شرح", formula)]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1256"])
@pytest.mark.parametrize("mark", [",", ";", "\t"])
def test_a_text_file_in_the_usual_encodings(encoding: str, mark: str) -> None:
    text = mark.join(HEAD) + "\r\n" + mark.join(("1", "1405/09/01", "1305", '"1,000"', "", '"دو\nخط"')) + "\r\n"
    if encoding == "cp1256":
        text = text.replace("ی", "ي")  # فارسی ویندوز قدیمی «ی» ندارد
    rows = rows_of(text.encode(encoding))
    [voucher], faults = read(rows[1][1])
    assert faults == []
    assert (voucher.lines[0].debit, voucher.lines[0].description) == (Decimal(1000), "دو خط")


def test_only_the_first_visible_sheet_is_read() -> None:
    def hide(book: Any) -> None:
        book.active.sheet_state = "hidden"
        second = book.create_sheet("پیدا")
        second.append(list(HEAD))

    assert len(rows_of(xlsx(("پنهان",), ("پنهان",), prepare=hide))) == 1


# ---------------------------------------------------------------- فایل بدخواه


def repacked(content: bytes, **changes: bytes) -> bytes:
    """همان فایل با عضوهای دیگر یا عوض‌شده (نام با `__` به جای `/`)."""
    out = io.BytesIO()
    entries = {name.replace("__", "/"): body for name, body in changes.items()}
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for member in source.infolist():
            if member.filename not in entries:
                target.writestr(member, source.read(member))
        for name, body in entries.items():
            target.writestr(name, body)
    return out.getvalue()


def test_a_zip_bomb_is_counted_not_believed() -> None:
    """چند صد کیلوبایت که هفتاد مگابایت می‌شود: پیش از هر تجزیه‌ای رد می‌شود، حتی اگر عضو بی‌ربطی باشد."""
    bomb = repacked(xlsx(HEAD), **{"xl/media/a.bin": bytes(70 << 20)})
    assert len(bomb) < 1 << 20
    assert refusal(bomb) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "64 MiB unpacked")
    many = repacked(xlsx(HEAD), **{f"x/{number}.bin": b"" for number in range(1001)})
    assert refusal(many) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "1000 parts")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_an_entity_bomb_is_refused_before_parsing(encoding: str) -> None:
    lines = [
        '<?xml version="1.0"?>',
        '<!DOCTYPE a [<!ENTITY a "a"><!ENTITY b "&a;&a;">]>',
        "<worksheet>&b;</worksheet>",
    ]
    evil = repacked(xlsx(HEAD), **{"xl/worksheets/sheet1.xml": "".join(lines).encode(encoding)})
    assert refusal(evil) == (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, "declaration")
    padded = (" " * 65530 + '<!DOCTYPE a SYSTEM "file:///etc/passwd">').encode(encoding)  # میان دو تکهٔ خواندن
    assert refusal(repacked(xlsx(HEAD), **{"xl/worksheets/sheet1.xml": padded}))[1] == "declaration"


def test_a_declaration_is_found_whatever_the_part_is_called() -> None:
    """نام عضوها را خود فایل می‌گوید: برگه‌ای به نام `sheet1.dat` هم تجزیه می‌شود، پس همان‌قدر سنجیده می‌شود. تصویری که
    کسی تجزیه‌اش نمی‌کند می‌تواند اعلان داشته باشد."""
    base = xlsx(HEAD)
    evil = f'<!DOCTYPE a [<!ENTITY a "{"x" * 1000}">]>{WORKSHEET}<row/></sheetData></worksheet>'.encode()
    with zipfile.ZipFile(io.BytesIO(base)) as archive:
        named = {
            name: archive.read(name).replace(b"sheet1.xml", b"sheet1.dat")
            for name in ("[Content_Types].xml", "xl/_rels/workbook.xml.rels")
        }
    renamed = repacked(base, **named, **{"xl/worksheets/sheet1.dat": evil})
    assert refusal(renamed) == (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, "declaration")
    for part in ("xl/styles.xml", "docProps/core.xml", "xl/theme/theme1.xml"):
        body = b"<!DOCTYPE a><a/>"
        assert refusal(repacked(base, **{part: body}))[1] == "declaration", part
    picture = repacked(base, **{"xl/media/logo.svg": b"<!DOCTYPE svg><svg/>"})
    assert len(rows_of(picture)) == 1


def test_a_huge_sheet_is_refused_at_its_limit() -> None:
    small = SheetLimits(rows=3, columns=6)
    rows = [(1, "1405/09/01", 1305, 1, None, None)] * 4
    assert len(rows_of(xlsx(HEAD, *rows[:3]), small)) == 4
    assert refusal(xlsx(HEAD, *rows), small) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "3 rows")
    assert refusal(xlsx((*HEAD, "پروژه")), small) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "6 columns")
    assert refusal(bytes(MAX_FILE + 1)) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "10 MiB")


def sheet_xml(change: Callable[[str], str], *rows: Sequence[Any]) -> bytes:
    """فایلی که متن برگه‌اش پس از ساخت دست‌کاری شده است."""
    content, name = xlsx(HEAD, *rows), "xl/worksheets/sheet1.xml"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        body = archive.read(name).decode()
    changed = change(body)
    assert changed != body
    return repacked(content, **{name: changed.encode()})


ROW = (1, "1405/09/01", 1305, 1, None, None)


def test_a_wrong_size_in_the_file_hides_no_row() -> None:
    """برخی برنامه‌ها محدودهٔ برگه را غلط می‌نویسند؛ ردیفی که بیرون از آن باشد هم خوانده می‌شود، نه این که بی‌خبر بیفتد."""
    lying = sheet_xml(lambda body: body.replace('ref="A1:F3"', 'ref="A1:C2"'), ROW, ROW)
    assert [(number, cells[3]) for number, cells in rows_of(lying)] == [(1, "بدهکار"), (2, 1), (3, 1)]


def test_a_far_cell_costs_nothing_and_is_not_lost() -> None:
    """یک خانه در آخرین ردیف یا ستون اکسل: جای خالی میانش ساخته نمی‌شود، ولی خودش هم بی‌خبر کنار نمی‌رود."""
    far = sheet_xml(lambda body: body.replace('<row r="3"', '<row r="1048576"').replace('"A3"', '"A1048576"'), ROW, ROW)
    assert [number for number, _ in rows_of(far)] == [1, 2, 1048576]
    wide = sheet_xml(lambda body: body.replace('"A3"', '"XFD3"'), ROW, ROW)
    assert refusal(wide) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "50 columns")


@pytest.mark.parametrize("number", ["1048577", "999999999999", "2", "1", "0", "-5"])
def test_a_row_number_nobody_could_write_is_damage(number: str) -> None:
    evil = sheet_xml(lambda body: body.replace('<row r="3"', f'<row r="{number}"'), ROW, ROW)
    assert refusal(evil) == (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, "damaged")


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"PK\x03\x04garbage", "damaged"),
        (xlsx(HEAD)[:2000], "damaged"),
        (repacked(xlsx(HEAD), **{"xl/worksheets/sheet1.xml": b"<worksheet><broken>"}), "damaged"),
        (repacked(xlsx(HEAD), **{"xl/workbook.xml": b"not xml"}), "damaged"),
        (b"\x00\x01\x02\x03", "binary"),
        (b'a,"b\n', "csv"),
    ],
    ids=["not-a-zip", "cut", "broken-sheet", "broken-workbook", "binary", "open-quote"],
)
def test_a_broken_file_is_a_clear_answer(content: bytes, reason: str) -> None:
    assert refusal(content) == (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, reason)


def test_an_encrypted_member_is_refused() -> None:
    content = bytearray(xlsx(HEAD))
    with zipfile.ZipFile(io.BytesIO(bytes(content))) as archive:
        member = archive.infolist()[0]
    directory = content.index(b"PK\x01\x02")
    content[directory + 8] |= 1
    content[member.header_offset + 6] |= 1
    assert refusal(bytes(content)) == (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, "encrypted")


@given(st.binary(max_size=300))
def test_random_bytes_never_crash_the_reader(content: bytes) -> None:
    """یا ردیف می‌دهد یا خطای همین فهرست؛ هیچ خطای دیگری بیرون نمی‌آید."""
    for body in (content, b"PK\x03\x04" + content):
        with suppress(RefusedSheetError):
            encoded(body, SheetLimits())


# ---------------------------------------------------------------- فرایند جدا

WORKSHEET = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
HEAVY = repacked(
    xlsx(HEAD), **{"xl/worksheets/sheet1.xml": f"{WORKSHEET}{'<a/>' * (15 << 20)}</sheetData></worksheet>".encode()}
)  # کم‌تر از صد کیلوبایت که در حافظه چند گیگابایت می‌شود


@pytest.mark.parametrize("part", ["xl/worksheets/sheet1.xml", "xl/styles.xml"])
def test_a_small_file_cannot_take_the_memory_of_the_worker(part: str) -> None:
    """سقف حافظه را سیستم‌عامل برای فرایند جدا نگه می‌دارد؛ پاسخ روشن است و کار دوباره تکرار نمی‌شود."""
    with zipfile.ZipFile(io.BytesIO(HEAVY)) as archive:
        bomb = repacked(xlsx(HEAD), **{part: archive.read("xl/worksheets/sheet1.xml")})
    assert len(bomb) < 100_000
    small = SheetLimits(memory=192 << 20)
    assert len(rows_of(xlsx(HEAD), small)) == 1
    assert refusal(bomb, small) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "memory")


def test_a_small_file_cannot_take_the_processor_of_the_worker() -> None:
    assert refusal(HEAVY, SheetLimits(cpu=1)) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "processing")


def test_a_shared_text_is_counted_every_time_it_is_used() -> None:
    """یک متن بلند که هزار خانه به آن اشاره کند، در فایل یک بار است و در خروجی هزار بار."""
    row = "<row>" + '<c t="s"><v>0</v></c>' * 50 + "</row>"
    strings = (
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>{"x" * 5000}</t></si></sst>'
    )
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
    base = xlsx(HEAD)
    with zipfile.ZipFile(io.BytesIO(base)) as archive:
        types = archive.read("[Content_Types].xml").decode()
    if "sharedStrings" not in types:
        types = types.replace("</Types>", f'<Override PartName="/xl/sharedStrings.xml" ContentType="{kind}"/></Types>')
    content = repacked(
        base,
        **{
            "[Content_Types].xml": types.encode(),
            "xl/sharedStrings.xml": strings.encode(),
            "xl/worksheets/sheet1.xml": f"{WORKSHEET}{row * 200}</sheetData></worksheet>".encode(),
        },
    )
    assert len(rows_of(content)) == 200
    assert refusal(content, SheetLimits(output=1 << 20)) == (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "1 MiB of text")


async def test_reading_a_heavy_file_does_not_stop_the_other_jobs() -> None:
    """حلقهٔ رویداد در همهٔ این مدت می‌چرخد، و کاری که لغو شود فرایندش هم نمی‌ماند."""
    started: list[asyncio.subprocess.Process] = []
    original = asyncio.create_subprocess_exec

    async def spy(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        started.append(await original(*args, **kwargs))
        return started[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(asyncio, "create_subprocess_exec", spy)
        reading = asyncio.create_task(read_sheet(HEAVY))
        clock, longest = asyncio.get_running_loop().time, 0.0
        until = clock() + 1
        while clock() < until:
            before = clock()
            await asyncio.sleep(0.01)
            longest = max(longest, clock() - before)
        assert not reading.done()
        assert longest < 1
        reading.cancel()
        with suppress(asyncio.CancelledError):
            await reading
    assert started[0].returncode == -signal.SIGKILL


@pytest.mark.parametrize(
    ("ending", "code"),
    [
        ("SIGKILL", ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE),
        ("SIGSEGV", ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE),
        ("SIGTERM", None),
    ],
)
def test_how_the_process_ends_is_the_answer(
    ending: str, code: ErrorCode | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """کشته شدن به دست سیستم‌عامل یا شکستن تجزیه‌گر تقصیر فایل است؛ خاموش شدن کارگر نه، و آن کار دوباره انجام می‌شود."""
    script = tmp_path / "parser.py"
    script.write_text(f"import os, signal\nos.kill(os.getpid(), signal.{ending})\n")
    monkeypatch.setattr(sheet_parser, "__file__", str(script))
    if code is not None:
        assert refusal(xlsx(HEAD))[0] is code
    else:
        with pytest.raises(RuntimeError, match="the sheet parser stopped"):
            rows_of(xlsx(HEAD))


def test_the_process_gets_no_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """محیط کارگر کلید و رمز پایگاه داده دارد؛ تجزیه‌گر فایل ناشناس هیچ‌کدام را نمی‌بیند و بستهٔ برنامه را هم ندارد."""
    script = tmp_path / "parser.py"
    script.write_text(
        "import json, os\nprint(json.dumps({'refused': ['unreadable', ' '.join(set(os.environ) - {'LC_CTYPE'})]}))\n"
    )
    monkeypatch.setenv("HK_EXAMPLE", "x")
    monkeypatch.setattr(sheet_parser, "__file__", str(script))
    assert refusal(xlsx(HEAD))[1] == ""
    assert "hesabketab" not in Path(sheet_parser.__spec__.origin or "").read_text().split('"""', 2)[2]
