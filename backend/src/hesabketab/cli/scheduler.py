"""`hk scheduler`: زمان‌بندی‌های مستأجران و کارهای سامانه (۰۱ §۵-۶). چند نسخهٔ هم‌زمان بی‌خطر است."""

from __future__ import annotations

import typer

from hesabketab.cli.worker import start
from hesabketab.kernel.modules import Role

__all__ = ["register"]


def scheduler() -> None:
    """Fire schedules and run system tasks (lease reaper, clean-up, lag and clock checks)."""
    start(Role.SCHEDULER, worker=None, scheduler=True)


def register(app: typer.Typer) -> None:
    app.command()(scheduler)
