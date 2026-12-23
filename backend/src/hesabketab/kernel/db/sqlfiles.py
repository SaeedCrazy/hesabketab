"""فایل‌های SQL طراحی (`docs/design/sql`) و ترتیب اعمال آن‌ها (R-ORDER؛ همان ترتیب `run_all.sh`).

baseline دو زنجیرهٔ Alembic این فایل‌ها را **در زمان اجرا** از مخزن می‌خواند و کپی نمی‌کند (ADR 0003). مسیر پیش‌فرض
نسبت به ریشهٔ backend است (`<backend>/../docs/design/sql`) و با `HK_DESIGN_SQL_DIR` عوض می‌شود؛ ایمیج backend همین
چیدمان را زیر `/opt/hesabketab` دارد.

فایل‌ها برای psql نوشته شده‌اند. تنها فرمان psql مجاز `\\set ON_ERROR_STOP …` است که اثرش را خود تراکنش Alembic دارد؛
هر فرمان بک‌اسلشی دیگر (مثل `\\if` در dev_roles.sql) رد می‌شود تا رفتار psql و درایور هرگز از هم جدا نشود.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from hesabketab.kernel.modules import Plane

__all__ = [
    "CONTROL_PLANE_ORDER",
    "DATA_PLANE_ORDER",
    "PsqlMetaCommandError",
    "SqlFile",
    "apply_sql_files",
    "backend_root",
    "design_sql_dir",
    "load_sql",
    "plane_order",
    "read_files",
]

# R-ORDER (change-requests.md؛ run_all.sh: DATA_PLANE_ORDER1). 55_reports.sql با آمدنش پس از 50 افزوده می‌شود.
DATA_PLANE_ORDER: tuple[str, ...] = (
    "00_foundation",
    "10_core",
    "20_ledger",
    "25_masterdata",
    "30_commerce",
    "40_treasury_pos",
    "50_compliance",
    "60_migration",
    "80_assistant",
    "99_cross_fk",
)
CONTROL_PLANE_ORDER: tuple[str, ...] = ("70_platform",)
_OPTIONAL_DATA_FILES: tuple[tuple[str, str], ...] = (("55_reports", "50_compliance"),)

_ALLOWED_META = re.compile(r"^\\set\s+ON_ERROR_STOP\s+(1|on|true)\s*$", re.IGNORECASE)


class PsqlMetaCommandError(ValueError):
    """فایل SQL فرمان psql دارد که درایور نمی‌تواند اجرا کند."""


@dataclass(frozen=True, slots=True)
class SqlFile:
    name: str
    path: Path
    text: str
    sha256: str


def backend_root() -> Path:
    """ریشهٔ backend (alembic.ini، migrations/، platform_migrations/). `HK_BACKEND_ROOT` در ایمیج."""
    override = os.environ.get("HK_BACKEND_ROOT")
    if override:
        return Path(override)
    # backend/src/hesabketab/kernel/db/sqlfiles.py → backend/
    return Path(__file__).resolve().parents[4]


def design_sql_dir() -> Path:
    override = os.environ.get("HK_DESIGN_SQL_DIR")
    if override:
        return Path(override)
    return backend_root().parent / "docs" / "design" / "sql"


def plane_order(plane: Plane, sql_dir: Path) -> tuple[str, ...]:
    if plane is Plane.CONTROL:
        return CONTROL_PLANE_ORDER
    order = list(DATA_PLANE_ORDER)
    for name, after in _OPTIONAL_DATA_FILES:
        if (sql_dir / f"{name}.sql").is_file():
            order.insert(order.index(after) + 1, name)
    return tuple(order)


def load_sql(path: Path) -> str:
    """متن فایل را برای اجرا با درایور آماده می‌کند (فرمان‌های psql مجاز به توضیح تبدیل می‌شوند).

    جز همان سطرها هیچ نویسه‌ای عوض نمی‌شود، وگرنه شمای ساختهٔ Alembic با شمای psql فرق می‌کند. پس جداکنندهٔ سطر فقط
    «\\n» است (نه `str.splitlines` که روی U+2028 و U+0085 هم می‌شکند؛ این نویسه‌ها در الگوهای regex طراحی هستند) و
    `newline=""` تبدیل CRLF را خاموش می‌کند.
    """
    with path.open(encoding="utf-8", newline="") as source:
        lines = source.read().split("\n")
    for index, line in enumerate(lines):
        if not line.startswith("\\"):
            continue
        if not _ALLOWED_META.match(line.strip()):
            raise PsqlMetaCommandError(f"{path.name}:{index + 1}: psql meta-command not supported here: {line.strip()}")
        lines[index] = f"-- (psql) {line.strip()}"
    return "\n".join(lines)


def read_files(plane: Plane, sql_dir: Path | None = None) -> list[SqlFile]:
    base = sql_dir or design_sql_dir()
    files: list[SqlFile] = []
    for name in plane_order(plane, base):
        path = base / f"{name}.sql"
        if not path.is_file():
            raise FileNotFoundError(f"design SQL file missing: {path}")
        text = load_sql(path)
        files.append(SqlFile(name, path, text, hashlib.sha256(path.read_bytes()).hexdigest()))
    return files


def apply_sql_files(execute: Callable[[bytes], None], files: Iterable[SqlFile]) -> Sequence[SqlFile]:
    """هر فایل را با یک فراخوانی (پروتکل ساده؛ چند دستور) اجرا می‌کند. تراکنش مال صدازننده است."""
    applied: list[SqlFile] = []
    for file in files:
        execute(file.text.encode("utf-8"))
        applied.append(file)
    return applied
