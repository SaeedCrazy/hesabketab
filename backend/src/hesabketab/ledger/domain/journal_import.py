"""فایل پیش‌نویس‌ها: معنی ستون‌ها و خانه‌ها، و گروه‌کردن سطرها به سند (INV-LED-41).

این فایل نه پایگاه داده را می‌شناسد و نه قالب فایل را: `infra/spreadsheet.py` هر ردیف را به خانه‌های ساده می‌رساند. هیچ
مقداری حدس زده نمی‌شود: جداکنندهٔ هزارگان باید سر جایش باشد، سال تاریخ چهار رقم دارد و واحد مبلغ را کاربر می‌گوید.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Final, NamedTuple

from pydantic import Field, JsonValue, StrictInt

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.http.error_codes import ErrorCode
from hesabketab.kernel.text import fa_normalize_text, fa_search_key, to_latin_digits
from hesabketab.kernel.time.jalali import from_jalali

__all__ = [
    "Cell",
    "Columns",
    "ImportedLine",
    "ImportedVoucher",
    "Mark",
    "RowProblem",
    "SheetReader",
    "read_columns",
]

MAX_VOUCHER_LINES: Final = 2000  # همان سقف پیش‌نویس
MAX_PROBLEMS: Final = 200
_MAX_TITLE: Final = 100  # عنوان در هر ایراد تکرار می‌شود؛ خانهٔ اکسل تا ۳۲ هزار نویسه جا دارد


class Mark(Enum):
    """خانه‌ای که مقدار خوانا ندارد."""

    FORMULA = "formula"  # فرمول هرگز حساب نمی‌شود
    BAD = "bad"  # خطای اکسل، مقدار منطقی یا ساعت


type Cell = str | Decimal | date | Mark | None


class RowProblem(Dto):
    """یک ایراد فایل. `row` شمارهٔ همان ردیف در اکسل است؛ null یعنی ایراد از خود فایل است."""

    row: StrictInt | None
    column: str | None = Field(description="Title of the column as written in the file.")
    code: str
    params: dict[str, JsonValue] = Field(default_factory=dict)


class Faults:
    """ایرادها با شمار کل. فقط تعداد محدودی نگه داشته می‌شود تا فایل نادرست، پاسخ چندمگابایتی نسازد."""

    def __init__(self) -> None:
        self.items: list[RowProblem] = []
        self.count = 0

    def add(self, row: int | None, column: str | None, code: ErrorCode, /, **params: Any) -> None:
        self.count += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(RowProblem(row=row, column=column, code=code.value, params=params))


# ---------------------------------------------------------------- ستون‌ها

VOUCHER, DATE, ACCOUNT, DEBIT, CREDIT = "voucher", "date", "account", "debit", "credit"
VOUCHER_TEXT, LINE_TEXT, BRANCH = "voucher_description", "description", "branch"
CURRENCY, RATE, QUANTITY = "currency", "exchange_rate", "quantity"
_IGNORED: Final = "ignored"

# نخستین نام هر ستون همان است که در خطای «ستون نیست» می‌آید
_TITLES: Final[Mapping[str, tuple[str, ...]]] = {
    VOUCHER: ("شماره سند", "سند", "voucher", "voucher number"),
    DATE: ("تاریخ", "تاریخ سند", "date"),
    ACCOUNT: ("کد حساب", "حساب", "account", "account code"),
    DEBIT: ("بدهکار", "مبلغ بدهکار", "debit"),
    CREDIT: ("بستانکار", "مبلغ بستانکار", "credit"),
    VOUCHER_TEXT: ("شرح سند", "voucher description"),
    LINE_TEXT: ("شرح", "شرح ردیف", "شرح سطر", "description", "line description"),
    BRANCH: ("کد شعبه", "شعبه", "branch", "branch code"),
    CURRENCY: ("ارز", "کد ارز", "currency"),
    RATE: ("نرخ ارز", "نرخ", "exchange rate", "rate"),
    QUANTITY: ("تعداد", "مقدار", "quantity"),
    # خروجی نرم‌افزارها این دو را هم دارد؛ حساب را فقط کدش معین می‌کند
    _IGNORED: ("نام حساب", "ردیف", "account name", "row"),
}
_REQUIRED: Final = (VOUCHER, DATE, ACCOUNT, DEBIT, CREDIT)


def _title_key(value: str) -> str:
    """فاصله، نیم‌فاصله و زیرخط در عنوان اثری ندارد."""
    return "".join(fa_search_key(re.sub("[_\u200c]", " ", value)).split())


_KNOWN: Final = {_title_key(title): name for name, titles in _TITLES.items() for title in titles}


@dataclass(frozen=True, slots=True)
class Columns:
    """جای هر ستون شناخته‌شده در ردیف، با عنوانی که کاربر نوشته است."""

    places: Mapping[str, int]
    dimensions: Mapping[str, int]  # کد نوع بُعد ← جای ستون
    titles: Mapping[int, str]

    def cell(self, cells: Sequence[Cell], name: str) -> Cell:
        place = self.places.get(name)
        return None if place is None or place >= len(cells) else cells[place]

    def title(self, name: str) -> str:
        place = self.places.get(name)
        return _TITLES[name][0] if place is None else self.titles[place]


def read_columns(row: int, cells: Sequence[Cell], dimension_types: Mapping[str, str], faults: Faults) -> Columns:
    """عنوان‌ها را می‌شناسد. `dimension_types`: کد نوع بُعد ← نام آن نزد همین کسب‌وکار.

    ستون ناشناخته خطاست، نه نادیده: وگرنه ستون «پروژه» با یک غلط املایی بی‌خبر جا می‌ماند.
    """
    named = {_title_key(code): code for code in dimension_types}
    named |= {_title_key(prefix + name): code for code, name in dimension_types.items() for prefix in ("", "کد ")}
    places: dict[str, int] = {}
    dimensions: dict[str, int] = {}
    titles: dict[int, str] = {}
    for place, cell in enumerate(cells):
        if cell is None:
            continue
        written = _shown(cell)
        titles[place] = title = written if len(written) <= _MAX_TITLE else written[: _MAX_TITLE - 1] + "…"
        key = _title_key(written)
        kind = _KNOWN.get(key)
        code = named.get(key) if kind is None else None
        if kind is None and code is None:
            faults.add(row, title, ErrorCode.LEDGER_IMPORT_COLUMN_INVALID, column=title, reason="unknown")
        elif kind != _IGNORED:
            target, name = (places, kind) if kind is not None else (dimensions, code)
            if name in target:
                faults.add(row, title, ErrorCode.LEDGER_IMPORT_COLUMN_INVALID, column=title, reason="repeated")
            target[name or ""] = place
    for name in _REQUIRED:
        if name not in places:
            faults.add(row, _TITLES[name][0], ErrorCode.LEDGER_IMPORT_COLUMN_MISSING, column=_TITLES[name][0])
    return Columns(places, dimensions, titles)


# ---------------------------------------------------------------- خانه‌ها

_THOUSANDS: Final = ",،٬"
_SPACES: Final = re.compile("[\\s\u200c\u200e\u200f\u202a-\u202e\u2066-\u2069]+")
_NUMBER: Final = re.compile(r"(\d+|\d{1,3}(?:,\d{3})+)(?:\.(\d+))?")
_DATE: Final = re.compile(r"(\d{4})([/.-])(\d{1,2})\2(\d{1,2})|(\d{4})(\d{2})(\d{2})")
_JALALI_YEARS: Final = range(1300, 1500)
_GREGORIAN_YEARS: Final = range(1921, 2121)  # همان بازهٔ تقویم شمسی پشتیبانی‌شده
_MAX_CODE: Final = 100
_MAX_FRACTION: Final = 30  # رقم اعشار؛ بیش از گنجایش همهٔ ستون‌ها، و کم‌تر از دقت محاسبه تا هیچ رقمی بی‌صدا نیفتد


def _shown(cell: Cell) -> str:
    """آنچه کاربر در ردیف عنوان می‌بیند. فایل بی ردیف عنوان همین‌جا عدد و تاریخ می‌دهد؛ ستون ناشناخته است، نه خطا."""
    if isinstance(cell, Mark):
        return cell.value
    if isinstance(cell, date):
        return cell.isoformat()
    return " ".join(_text(cell).split())


def _text(cell: Cell) -> str:
    """متن خانه. کد حساب و شمارهٔ سندی که اکسل عدد کرده، همان رقم‌هاست."""
    match cell:
        case None:
            return ""
        case str():
            return cell
        case Decimal():
            return format(cell, "f")
        case _:
            raise ValueError("no text")


def _code(cell: Cell) -> str | None:
    value = to_latin_digits(_SPACES.sub("", _text(cell)))
    if len(value) > _MAX_CODE:
        raise ValueError("too long")
    return value or None


def _voucher_number(cell: Cell) -> str | None:
    value = to_latin_digits(" ".join(fa_normalize_text(_text(cell)).split()))
    if len(value) > _MAX_CODE:
        raise ValueError("too long")
    return value or None


def _description(limit: int) -> Callable[[Cell], str | None]:
    def read(cell: Cell) -> str | None:
        value = " ".join(_text(cell).split())
        if len(value) > limit:
            raise ValueError("too long")
        return value or None

    return read


def _currency(cell: Cell) -> str | None:
    value = _text(cell).strip().upper()
    if value and not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError("not a currency code")
    return value or None


def _number(cell: Cell) -> Decimal | None:
    """عدد نامنفی. رقم فارسی و عربی، جداکنندهٔ هزارگان در جای درستش و ممیز «٫» پذیرفته است؛ «۱۲/۵» و «۱,۲۳» نه."""
    if cell is None or isinstance(cell, Decimal):
        value = cell
    else:
        written = to_latin_digits(_SPACES.sub("", _text(cell))).replace("٫", ".")
        for mark in _THOUSANDS:
            written = written.replace(mark, ",")
        if written in {"", "-"}:  # قالب حسابداری اکسل صفر را «-» می‌نویسد
            return None
        match = _NUMBER.fullmatch(written)
        if match is None:
            raise ValueError("not a number")
        try:
            value = Decimal(f"{match[1].replace(',', '')}.{match[2] or '0'}")
        except InvalidOperation:
            raise ValueError("not a number") from None
    if value is None:
        return None
    if value < 0:
        raise ValueError("negative")
    if -int(value.as_tuple().exponent) > _MAX_FRACTION:
        raise ValueError("too precise")
    return value


def _day(cell: Cell) -> date | None:
    """تاریخ شمسی یا میلادی. سال چهاررقمی خودش می‌گوید کدام است؛ سال دورقمی حدس زده نمی‌شود.

    خانهٔ تاریخ همیشه میلادی است. سال ۱۴۰۵ در آن یعنی برنامه‌ای تاریخ شمسی را بی تبدیل نوشته است؛ معنایش را نمی‌دانیم.
    """
    if isinstance(cell, date) and cell.year not in _GREGORIAN_YEARS:
        raise ValueError("not a year")
    if cell is None or isinstance(cell, date):
        return cell
    written = to_latin_digits(_SPACES.sub("", _text(cell)))
    if not written:
        return None
    match = _DATE.fullmatch(written)
    if match is None:
        raise ValueError("not a date")
    year, month, day = (int(part) for part in (match.group(1, 3, 4) if match[1] else match.group(5, 6, 7)))
    if year in _JALALI_YEARS:
        return from_jalali(year, month, day)
    if year in _GREGORIAN_YEARS:
        return date(year, month, day)
    raise ValueError("not a year")


# ---------------------------------------------------------------- سطر و سند


@dataclass(frozen=True, slots=True)
class ImportedLine:
    """یک سطر فایل. مبلغ هنوز به همان واحدی است که کاربر گفته و کدها هنوز به چیزی نرسیده‌اند."""

    row: int
    account: str
    debit: Decimal
    credit: Decimal
    currency: str | None
    rate: Decimal | None
    quantity: Decimal | None
    description: str | None
    dimensions: Mapping[str, str]  # کد نوع بُعد ← کد تفصیلی


@dataclass(slots=True)
class ImportedVoucher:
    number: str
    row: int
    on: date
    branch: str | None
    description: str | None
    lines: list[ImportedLine] = field(default_factory=list)


class _Row(NamedTuple):
    """خواننده‌های یک ردیف؛ هر ایراد با ستون خودش ثبت می‌شود."""

    number: int
    cells: Sequence[Cell]
    columns: Columns
    faults: Faults

    def read[T](self, name: str, reader: Callable[[Cell], T | None], *, required: bool = False) -> T | None:
        return self.at(self.columns.cell(self.cells, name), self.columns.title(name), reader, required=required)

    def at[T](self, cell: Cell, title: str, reader: Callable[[Cell], T | None], *, required: bool = False) -> T | None:
        if cell is Mark.FORMULA:
            self.faults.add(self.number, title, ErrorCode.LEDGER_IMPORT_FORMULA_CELL)
            return None
        try:
            value = reader(cell) if cell is not Mark.BAD else self._bad()
        except ValueError:
            self.faults.add(self.number, title, ErrorCode.VALIDATION_INVALID)
            return None
        if value is None and required:
            self.faults.add(self.number, title, ErrorCode.VALIDATION_MISSING)
        return value

    @staticmethod
    def _bad() -> None:
        raise ValueError("an error or logical cell")


class SheetReader:
    """ردیف‌ها را یکی‌یکی می‌گیرد و سندها را می‌سازد. ردیف نادرست کنار می‌رود و خواندن ادامه می‌یابد تا همهٔ ایرادها دیده
    شود؛ ولی با حتی یک ایراد، هیچ پیش‌نویسی ساخته نمی‌شود."""

    def __init__(self, columns: Columns, faults: Faults) -> None:
        self.vouchers: dict[str, ImportedVoucher] = {}
        self.rows = 0
        self._columns = columns
        self._faults = faults

    def read(self, rows: Iterable[tuple[int, Sequence[Cell]]]) -> None:
        for number, cells in rows:
            self.rows += 1
            self._add(_Row(number, cells, self._columns, self._faults))

    def _add(self, row: _Row) -> None:
        before = self._faults.count
        self._stray(row)
        number = row.read(VOUCHER, _voucher_number, required=True)
        line = self._line(row)
        head = (
            row.read(DATE, _day),
            row.read(BRANCH, _code),
            row.read(VOUCHER_TEXT, _description(1000)),
        )
        if number is None:
            return
        voucher = self._voucher(row, number, *head)
        if voucher is None or line is None or self._faults.count > before:
            return
        voucher.lines.append(line)
        if len(voucher.lines) == MAX_VOUCHER_LINES + 1:
            code = ErrorCode.LEDGER_JOURNAL_TOO_MANY_LINES
            self._faults.add(row.number, self._columns.title(VOUCHER), code, max=MAX_VOUCHER_LINES)

    def _stray(self, row: _Row) -> None:
        """مقداری زیر ستون بی‌عنوان: نمی‌دانیم چیست، پس بی‌خبر کنارش نمی‌گذاریم."""
        for place, cell in enumerate(row.cells):
            if cell is not None and place not in self._columns.titles:
                self._faults.add(
                    row.number, None, ErrorCode.LEDGER_IMPORT_COLUMN_INVALID, column=str(place + 1), reason="no_title"
                )
                return

    def _voucher(
        self, row: _Row, number: str, on: date | None, branch: str | None, text: str | None
    ) -> ImportedVoucher | None:
        """سند این ردیف. ردیف‌های بعدی می‌توانند تاریخ، شعبه و شرح سند را تکرار کنند یا خالی بگذارند، ولی نه عوض."""
        found = self.vouchers.get(number)
        if found is None:
            if on is None:
                if self._columns.cell(row.cells, DATE) is None:
                    self._faults.add(row.number, self._columns.title(DATE), ErrorCode.VALIDATION_MISSING)
                return None
            self.vouchers[number] = found = ImportedVoucher(number, row.number, on, branch, text)
            return found
        given = {DATE: (on, found.on), BRANCH: (branch, found.branch), VOUCHER_TEXT: (text, found.description)}
        for name, (value, first) in given.items():
            if value is not None and value != first:
                self._faults.add(row.number, self._columns.title(name), ErrorCode.LEDGER_IMPORT_VOUCHER_MIXED)
        return found

    def _line(self, row: _Row) -> ImportedLine | None:
        account = row.read(ACCOUNT, _code, required=True)
        debit, credit = row.read(DEBIT, _number), row.read(CREDIT, _number)
        rate, quantity = row.read(RATE, _number), row.read(QUANTITY, _number)
        currency = row.read(CURRENCY, _currency)
        text = row.read(LINE_TEXT, _description(500))
        dimensions = {}
        for code, place in self._columns.dimensions.items():
            cell = row.cells[place] if place < len(row.cells) else None
            value = row.at(cell, self._columns.titles[place], _code)
            if value is not None:
                dimensions[code] = value
        if debit and credit:
            self._faults.add(row.number, self._columns.title(CREDIT), ErrorCode.VALIDATION_INVALID)
        elif not debit and not credit and self._readable(row, DEBIT) and self._readable(row, CREDIT):
            self._faults.add(row.number, self._columns.title(DEBIT), ErrorCode.VALIDATION_MISSING)
        if rate is not None and not rate:
            self._faults.add(row.number, self._columns.title(RATE), ErrorCode.VALIDATION_INVALID)
        if account is None:
            return None
        zero = Decimal(0)
        return ImportedLine(
            row.number, account, debit or zero, credit or zero, currency, rate, quantity, text, dimensions
        )

    def _readable(self, row: _Row, name: str) -> bool:
        """آیا این خانه پیش‌تر ایراد گرفته است؟ برای یک خانه دو ایراد گزارش نمی‌شود."""
        cell = self._columns.cell(row.cells, name)
        if isinstance(cell, Mark):
            return False
        try:
            _number(cell)
        except ValueError:
            return False
        return True
