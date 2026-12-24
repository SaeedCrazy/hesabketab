"""پروندهٔ وضعیت کوچکی که چند فرایند همین ماشین می‌خوانند و می‌نویسند: قفل میان فرایندها و جایگزینی اتمی."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["exclusive", "replace_file"]


@contextmanager
def exclusive(path: Path) -> Iterator[None]:
    """قفل انحصاری برای «بخوان، بسنج، بنویس». بی آن، نویسندهٔ کندتر نسخهٔ تازه‌تر را پاک می‌کند."""
    fd = os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # بستن، قفل را هم رها می‌کند


def replace_file(path: Path, content: bytes) -> None:
    """جایگزینی اتمی و ماندگار: قطع برق نه پروندهٔ نیمه‌نوشته می‌گذارد و نه نسخهٔ پیشین را برمی‌گرداند."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    if sys.platform != "win32":  # نام تازه در خود پوشه است؛ ویندوز پوشه را برای fsync باز نمی‌کند
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
