"""نوشتن فایل اکسل (`.xlsx`) به شکل جریانی: ردیف‌ها یکی‌یکی می‌آیند و هیچ‌وقت همهٔ گزارش در حافظه نیست.

چرا نویسندهٔ خودمان و نه `openpyxl` (ADR 0022): فایل دفاتر الکترونیکی باید با همان داده همیشه بایت به بایت همان باشد، ولی
`openpyxl` زمان ساخت را در فایل می‌گذارد؛ عدد را هم با `%.16g` می‌نویسد و مبلغ هفده‌رقمی را گرد می‌کند.

قاعده‌های خانه:
- عدد همیشه عدد است. اکسل بیش از ۱۵ رقم معنی‌دار را بی‌صدا گرد می‌کند، پس چنین عددی متن می‌شود تا رقم‌هایش دست‌نخورده بماند.
- متن همیشه متن است (`inlineStr`). متنی که با `=`، `+`، `-`، `@`، Tab یا CR آغاز شود «نشان نقل» هم می‌گیرد تا با ویرایش
  همان خانه هم فرمول نشود.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal
from enum import IntEnum
from types import TracebackType
from typing import IO, Final, Self
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

__all__ = ["MAX_ROWS", "SheetFullError", "SheetWriter", "TableCell"]

type TableCell = str | int | Decimal | None

MAX_ROWS: Final = 1_048_576  # سقف خود اکسل برای یک برگه
_MAX_TEXT: Final = 32_767  # سقف خود اکسل برای یک خانه
_EXACT_DIGITS: Final = 15
_RISKY: Final = ("=", "+", "-", "@", "\t", "\r")
_MOMENT: Final = (1980, 1, 1, 0, 0, 0)  # کمترین تاریخ zip؛ زمان ساخت نباید فایل را عوض کند
# نویسه‌هایی که XML نمی‌پذیرد، و `_x0041_` که اکسل آن را کد نویسه می‌خواند
_FORBIDDEN: Final = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CODED: Final = re.compile(r"_(?=x[0-9A-Fa-f]{4}_)")
_HEAD: Final = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_MAIN: Final = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE: Final = "http://schemas.openxmlformats.org/package/2006"


class _Style(IntEnum):
    """شمارهٔ `xf` در `_STYLES`، به همان ترتیب."""

    TEXT = 0
    QUOTED = 1
    WHOLE = 2
    CENTS = 3
    PLAIN = 4
    BOLD = 5
    BOLD_QUOTED = 6
    BOLD_WHOLE = 7
    BOLD_CENTS = 8
    BOLD_PLAIN = 9


_BOLD: Final = _Style.BOLD - _Style.TEXT


def _formats() -> str:
    kinds = ('numFmtId="0"', 'numFmtId="0" quotePrefix="1"', 'numFmtId="3" applyNumberFormat="1"',
             'numFmtId="4" applyNumberFormat="1"', 'numFmtId="0"')  # fmt: skip
    return "".join(
        f'<xf {kind} fontId="{font}" fillId="0" borderId="0" xfId="0"/>' for font in (0, 1) for kind in kinds
    )


_STYLES: Final = (
    f'{_HEAD}<styleSheet xmlns="{_MAIN}">'
    '<fonts count="2"><font><sz val="11"/><name val="Tahoma"/></font>'
    '<font><b/><sz val="11"/><name val="Tahoma"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    f'<cellXfs count="10">{_formats()}</cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'
)
_PARTS: Final = (
    (
        "[Content_Types].xml",
        f'{_HEAD}<Types xmlns="{_PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
    ),
    (
        "_rels/.rels",
        f'{_HEAD}<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    ),
    (
        "xl/_rels/workbook.xml.rels",
        f'{_HEAD}<Relationships xmlns="{_PACKAGE}/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/></Relationships>',
    ),
    ("xl/styles.xml", _STYLES),
)


class SheetFullError(Exception):
    """ردیف‌ها از جای یک برگهٔ اکسل بیشتر شد."""


class SheetWriter:
    """یک برگهٔ راست‌به‌چپ. همهٔ کارش پردازنده و دیسک است؛ در حلقهٔ رویداد با `asyncio.to_thread` صدا زده می‌شود.

    `frozen`: چند ردیف نخست هنگام پیمایش سر جایشان می‌مانند (عنوان گزارش و ستون‌ها).
    """

    def __init__(self, target: IO[bytes], *, title: str, widths: Sequence[int], frozen: int = 0) -> None:
        self._zip = ZipFile(target, "w", ZIP_DEFLATED)
        for name, content in _PARTS:
            self._zip.writestr(_entry(name), content)
        self._zip.writestr(_entry("xl/workbook.xml"), _workbook(title))
        self._sheet = self._zip.open(_entry("xl/worksheets/sheet1.xml"), "w", force_zip64=True)
        self.count = 0
        self._sheet.write(_opening(widths, frozen).encode())

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        self.close()

    def add(self, rows: Iterable[Sequence[TableCell]], *, bold: bool = False) -> None:
        text = []
        for cells in rows:
            self.count += 1
            if self.count > MAX_ROWS:
                raise SheetFullError
            inside = "".join(_cell(value, _name(at) + str(self.count), bold) for at, value in enumerate(cells))
            text.append(f'<row r="{self.count}">{inside}</row>')
        self._sheet.write("".join(text).encode())

    def close(self) -> None:
        if not self._sheet.closed:
            self._sheet.write(b'</sheetData><pageSetup paperSize="9" orientation="landscape"/></worksheet>')
            self._sheet.close()
            self._zip.close()


def _entry(name: str) -> ZipInfo:
    info = ZipInfo(name, _MOMENT)
    info.compress_type, info.external_attr = ZIP_DEFLATED, 0o600 << 16
    return info


def _workbook(title: str) -> str:
    # نام برگه دست‌بالا ۳۱ نویسه است و چند نویسه را نمی‌پذیرد
    name = re.sub(r"[\[\]:*?/\\']", " ", _clean(title)).strip()[:31] or "Sheet1"
    quoted = escape(name, {'"': "&quot;"})
    return (
        f'{_HEAD}<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><bookViews><workbookView/></bookViews>'
        f'<sheets><sheet name="{quoted}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )


def _opening(widths: Sequence[int], frozen: int) -> str:
    pane = (
        f'<pane ySplit="{frozen}" topLeftCell="A{frozen + 1}" activePane="bottomLeft" state="frozen"/>'
        if frozen
        else ""
    )
    columns = "".join(
        f'<col min="{at}" max="{at}" width="{width}" customWidth="1"/>' for at, width in enumerate(widths, start=1)
    )
    widths_of = f"<cols>{columns}</cols>" if columns else ""
    return (
        f'{_HEAD}<worksheet xmlns="{_MAIN}"><sheetViews><sheetView rightToLeft="1" workbookViewId="0">{pane}'
        f'</sheetView></sheetViews><sheetFormatPr defaultRowHeight="15"/>{widths_of}<sheetData>'
    )


def _cell(value: TableCell, at: str, bold: bool) -> str:
    shift = _BOLD if bold else 0
    if value is None or value == "":
        return ""
    if isinstance(value, int | Decimal):
        number = Decimal(value)
        if len(number.normalize().as_tuple().digits) <= _EXACT_DIGITS:
            return f'<c r="{at}" s="{_number_style(number) + shift}"><v>{number:f}</v></c>'
        value = f"{number:f}"
    style = _Style.QUOTED if value.startswith(_RISKY) else _Style.TEXT
    text = escape(_clean(value)[:_MAX_TEXT])
    return f'<c r="{at}" s="{style + shift}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _number_style(number: Decimal) -> _Style:
    places = -int(number.normalize().as_tuple().exponent)
    if places <= 0:
        return _Style.WHOLE
    return _Style.CENTS if places <= 2 else _Style.PLAIN  # noqa: PLR2004 — دو رقم اعشار ارزهای رایج


def _clean(text: str) -> str:
    return _CODED.sub("_x005F_", _FORBIDDEN.sub("", text))


def _name(at: int) -> str:
    """شمارهٔ ستون از صفر ← نام آن: A تا Z، سپس AA."""
    letters = ""
    at += 1
    while at:
        at, rest = divmod(at - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters
