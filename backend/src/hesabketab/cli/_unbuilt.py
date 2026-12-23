"""فرمان‌هایی که طراحی دارد و برش دیگری از فاز ۱ می‌سازد (docs/implementation/phase-1-plan.md).

تا فایل `cli/<area>.py` آن‌ها نیامده، با پیام روشن و کد خروج 69 تمام می‌شوند تا هیچ اسکریپتی بی‌صدا از آن‌ها رد نشود.
فرمانی که ساخته شد خودکار جای این را می‌گیرد؛ این فهرست ویرایش نمی‌خواهد.
"""

from __future__ import annotations

from collections.abc import Callable

import typer

from hesabketab.cli._base import EXIT_NOT_IMPLEMENTED, fail, group

__all__ = ["UNBUILT", "register_unbuilt"]

UNBUILT: tuple[tuple[str, ...], ...] = (
    ("worker",),
    ("scheduler",),
    ("backfill",),
    ("verify",),
    ("tenant",),
    ("lint", "routes"),
    ("lint", "events"),
)


def _refuse(path: tuple[str, ...]) -> Callable[[], None]:
    def command() -> None:
        fail(f"hk {' '.join(path)}: not built yet (docs/implementation/phase-1-plan.md)", EXIT_NOT_IMPLEMENTED)

    command.__doc__ = "Not built yet."
    return command


def register_unbuilt(root: typer.Typer) -> None:
    for path in UNBUILT:
        parent = group(root, path[0]) if len(path) > 1 else root
        name = path[-1]
        taken = {c.name or getattr(c.callback, "__name__", "") for c in parent.registered_commands}
        if name not in taken | {g.name for g in parent.registered_groups}:
            parent.command(name)(_refuse(path))
