"""نگهبان INV-ARCH-08 در زمان آزمون: هر `INSERT/UPDATE/DELETE/COPY` را با ماژولی که دستور را ساخته می‌سنجد.

ماژول جاری نزدیک‌ترین قاب پشته در بستهٔ `hesabketab.<module>` است؛ سرویس چیزی اعلام نمی‌کند، پس فراموش هم نمی‌شود.
SQLAlchemy ناهمگام دستور را در greenlet جدا اجرا می‌کند، برای همین پشتهٔ greenlet والد هم خوانده می‌شود. کد آزمون آزاد است.

تنها استثنا درون‌ریز `.hkx` است (R-IMPORT، ADR 0018): ردیف همهٔ ماژول‌ها را بی تغییر برمی‌گرداند، پس همان یک فایل روی اتصال
نگهداری که `replica_transaction` ساخته آزاد است. همان فایل روی اتصال دیگر و هر فایل دیگر روی همان اتصال رد می‌شود.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from types import FrameType
from typing import Any

import greenlet
from sqlalchemy import event
from sqlalchemy.engine import Engine
from tests.support.source import written_tables

from hesabketab.kernel.db.maintenance import MAINTENANCE
from hesabketab.registry import specs_by_name

__all__ = ["KERNEL_TABLES", "CrossModuleWriteError", "check_write", "install"]

# برنامهٔ فاز ۱ §۱.۱: تنها جدول‌هایی که SQL خام هسته به آن‌ها دست می‌زند
KERNEL_TABLES = frozenset(
    {
        "idempotency_key",
        "outbox_event",
        "outbox_delivery",
        "audit_log",
        "job_queue",
        "job",
        "job_schedule",
        "job_tenant_state",
        "system_task_run",
        "rate_limit_counter",
        "deployment_info",
    }
)


VERBATIM_IMPORT = "hesabketab.core.infra.export_import"


class CrossModuleWriteError(AssertionError):
    """یک ماژول در اسکیمای ماژول دیگر نوشت (INV-ARCH-08)."""


def _frames() -> Iterator[FrameType]:
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        yield frame
        frame = frame.f_back
    parent = greenlet.getcurrent().parent
    frame = parent.gr_frame if parent is not None else None
    while frame is not None:
        yield frame
        frame = frame.f_back


def _current_module(*, maintenance: bool = False) -> str | None:
    """ماژول نویسنده، یا None برای کدی که محدود نیست."""
    for frame in _frames():
        name = str(frame.f_globals.get("__name__", ""))
        if name == __name__:
            continue
        if name.startswith(("tests.", "alembic.")):  # آزمون و خود مهاجرت همهٔ اسکیماها را می‌نویسند
            return None
        if maintenance and name == VERBATIM_IMPORT:
            return None
        if name.startswith("hesabketab.") and not name.startswith("hesabketab.kernel.db."):
            return name.split(".")[1]
    return "kernel"


def check_write(module: str | None, statement: str) -> None:
    if module is None:
        return
    if module == "kernel":
        allowed = {("core", t) for t in KERNEL_TABLES}
        foreign = [w for w in written_tables(statement) if w not in allowed]
    else:
        spec = specs_by_name().get(module)
        schema = spec.schema if spec else None
        foreign = [w for w in written_tables(statement) if w[0] != schema]
    if foreign:
        raise CrossModuleWriteError(f"{module} writes to {', '.join('.'.join(w) for w in foreign)}")


def _before_cursor_execute(conn: Any, _cur: Any, statement: str, _p: Any, _ctx: Any, _many: bool) -> None:
    if written_tables(statement):
        maintenance = bool(conn.get_execution_options().get(MAINTENANCE))
        check_write(_current_module(maintenance=maintenance), statement)


def install() -> None:
    """یک بار برای کل نشست pytest؛ همهٔ engineها، پس همهٔ آزمون‌ها، را پوشش می‌دهد."""
    if not event.contains(Engine, "before_cursor_execute", _before_cursor_execute):
        event.listen(Engine, "before_cursor_execute", _before_cursor_execute)
