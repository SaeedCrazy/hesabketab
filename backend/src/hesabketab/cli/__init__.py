"""فرمان `hk` (۰۱ §۵-۲۵، §۵-۵-ب).

هر `cli/<area>.py` تابع `register(app)` دارد و خودکار پیدا می‌شود؛ افزودن فرمان یعنی افزودن یک فایل. نام‌های آغازشده با
«_» کمکی‌اند. کدهای خروج: 0 موفق؛ 1 نقض lint یا ناهمخوانی؛ 2 پیکربندی یا آرگومان نامعتبر؛ 69 فرمانی که هنوز ساخته نشده
است؛ 70 خطای پیش‌بینی‌نشده.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
import traceback

import typer

from hesabketab.cli._base import EXIT_CONFIG, EXIT_LINT, EXIT_NOT_IMPLEMENTED, EXIT_UNEXPECTED, err
from hesabketab.cli._unbuilt import register_unbuilt

__all__ = ["EXIT_CONFIG", "EXIT_LINT", "EXIT_NOT_IMPLEMENTED", "EXIT_UNEXPECTED", "app", "main"]

# چاپگر traceback خود typer خاموش است: متغیر محلی می‌تواند DSN با رمز باشد و سطر DETAIL پایگاه داده مقدار سطرها را دارد
app = typer.Typer(
    name="hk",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    pretty_exceptions_show_locals=False,
    help="Hesabketab backend command line.",
)

for _info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
    if not _info.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_info.name}").register(app)
register_unbuilt(app)


def main() -> None:
    """ورودی فرمان `hk`. خطای پیش‌بینی‌نشدهٔ هر فرمان فقط پس از پوشاندن دادهٔ شخصی و راز چاپ می‌شود (INV-SEC-02): خروجی
    `hk migrate` به لاگ استقرار و به پشتیبانی می‌رسد."""
    try:
        app()
    except Exception as exc:  # noqa: BLE001 — مرز فرایند؛ چیزی پنهان نمی‌ماند، فقط پوشانده چاپ می‌شود
        from hesabketab.kernel.observability.logging import redact_text

        err(redact_text("".join(traceback.format_exception(exc))))
        sys.exit(EXIT_UNEXPECTED)
