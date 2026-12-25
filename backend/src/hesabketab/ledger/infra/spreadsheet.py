"""خواندن امن فایل اکسل و CSV به ردیف‌هایی از خانه‌های ساده.

خود تجزیه در فرایند جدای `sheet_parser.py` است: حافظه و زمان پردازنده‌اش سقف سخت دارد، محیطش هیچ رازی ندارد و حلقهٔ رویداد
کارگر پشت آن نمی‌ایستد. فرمول و ماکرو هرگز اجرا نمی‌شود و پیوند بیرونی باز نمی‌شود.
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.domain.journal_import import Cell, Mark
from hesabketab.ledger.infra import sheet_parser
from hesabketab.ledger.infra.sheet_parser import BAD, DAY, FORMULA, NUMBER, TEXT, SheetLimits

__all__ = ["MAX_FILE", "Row", "Sheet", "SheetLimits", "read_sheet"]

MAX_FILE: Final = 10 << 20
_PATIENCE_S: Final = 300  # ماشینی که چنین کند است کار را بعداً دوباره انجام می‌دهد
_REFUSALS: Final = {
    "unreadable": (ErrorCode.LEDGER_IMPORT_FILE_UNREADABLE, "reason"),
    "too_large": (ErrorCode.LEDGER_IMPORT_FILE_TOO_LARGE, "limit"),
}
_STOPPED: Final = {-signal.SIGTERM, -signal.SIGINT, -signal.SIGHUP}  # خاموش شدن کارگر؛ فایل تقصیری ندارد
_CRASHED: Final = {-signal.SIGSEGV, -signal.SIGABRT, -signal.SIGBUS, -signal.SIGILL, -signal.SIGFPE}

type Row = tuple[int, Sequence[Cell]]


@dataclass(frozen=True, slots=True)
class Sheet:
    """نخستین برگهٔ پیدا. ردیف‌ها تا وقتی لازم نشده‌اند به شکل بایت می‌مانند."""

    head: Row | None  # نخستین ردیف پر: عنوان‌ها
    total: int  # ردیف‌های پرِ زیر آن
    packed: Sequence[bytes]

    def chunks(self) -> Iterator[list[Row]]:
        """ردیف‌ها با شمارهٔ خودشان در فایل."""
        for line in self.packed:
            yield [_row(raw) for raw in json.loads(line)]


async def read_sheet(content: bytes, limits: SheetLimits | None = None) -> Sheet:
    """فایل نادرست یا بیش از اندازه سنگین `ProblemError` است و تکرار ندارد؛ خطای خود ماشین هر استثنای دیگری."""
    if len(content) > MAX_FILE:
        raise _refusal("too_large", f"{MAX_FILE >> 20} MiB")
    lines = (await _parsed(content, limits or SheetLimits())).splitlines()
    summary: dict[str, Any] = json.loads(lines[0])
    if "refused" in summary:
        raise _refusal(*summary["refused"])
    head = summary["head"]
    return Sheet(None if head is None else _row(head), summary["rows"], lines[1:])


async def _parsed(content: bytes, limits: SheetLimits) -> bytes:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", sheet_parser.__file__, json.dumps(asdict(limits)),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={}, start_new_session=True,
    )  # fmt: skip
    try:
        output, _ = await asyncio.wait_for(process.communicate(content), _PATIENCE_S)
    finally:
        if process.returncode is None:  # مهلت گذشت یا خود کار لغو شد
            with suppress(ProcessLookupError):
                process.kill()
            await asyncio.shield(process.wait())
    code = process.returncode or 0
    if code == 0:
        return output
    if code in _CRASHED:
        raise _refusal("unreadable", "damaged")
    if code < 0 and code not in _STOPPED:  # سقف پردازنده، یا سیستم‌عامل برای حافظه
        raise _refusal("too_large", "processing")
    raise RuntimeError(f"the sheet parser stopped with {code}")


def _row(raw: Sequence[Any]) -> Row:
    number, cells = raw
    return number, [_cell(cell) for cell in cells]


def _cell(raw: str | None) -> Cell:
    if raw is None:
        return None
    match raw[0]:
        case kind if kind == TEXT:
            return raw[1:]
        case kind if kind == NUMBER:
            return Decimal(raw[1:])
        case kind if kind == DAY:
            return date.fromisoformat(raw[1:])
        case kind if kind == FORMULA:
            return Mark.FORMULA
        case kind if kind == BAD:
            return Mark.BAD
    raise RuntimeError("the sheet parser wrote an unknown cell")


def _refusal(kind: str, detail: str) -> ProblemError:
    code, name = _REFUSALS[kind]
    return ProblemError(code, params={name: detail})
