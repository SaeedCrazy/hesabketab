"""پایهٔ مشترک فرمان‌های `hk`: کد خروج، چاپ خطا، گروه فرمان و خواندن پیکربندی."""

from __future__ import annotations

from tomllib import TOMLDecodeError
from typing import Any, NoReturn

import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError

__all__ = [
    "EXIT_CONFIG",
    "EXIT_LINT",
    "EXIT_NOT_IMPLEMENTED",
    "EXIT_UNEXPECTED",
    "err",
    "fail",
    "group",
    "load_settings",
]

EXIT_LINT = 1
EXIT_CONFIG = 2
EXIT_NOT_IMPLEMENTED = 69  # EX_UNAVAILABLE
EXIT_UNEXPECTED = 70  # EX_SOFTWARE

_GROUP_HELP = {
    "lint": "Static checks (CI job arch-py).",
    "openapi": "OpenAPI contract.",
    "config": "Configuration.",
    "migrations": "Migration tooling.",
    "tenant": "Tenant maintenance.",
    "control": "Minimal control plane: build and sign the documents that a cell reads.",
    "state": "Desired state of a business.",
    "route": "Routing snapshot.",
    "provision": "Orders for new businesses.",
    "hkx": "Export, check and import packages of one business.",
}


def err(message: str) -> None:
    typer.echo(message, err=True)


def fail(message: str, code: int = EXIT_LINT) -> NoReturn:
    err(message)
    raise typer.Exit(code)


def group(root: typer.Typer, name: str) -> typer.Typer:
    """گروه `hk <name> …`؛ چند ناحیه می‌توانند به یک گروه فرمان بیفزایند (مثل lint)."""
    for info in root.registered_groups:
        if info.name == name and info.typer_instance is not None:
            return info.typer_instance
    created = typer.Typer(no_args_is_help=True, help=_GROUP_HELP.get(name))
    root.add_typer(created, name=name)
    return created


def load_settings(**overrides: Any) -> Any:
    from hesabketab.kernel.settings import Settings

    try:
        return Settings(**overrides)
    except ValidationError as exc:
        # فقط مسیر فیلد، پیام و نوع خطا؛ مقدار ورودی ممکن است خود راز باشد
        problems = exc.errors(include_input=False, include_url=False, include_context=False)
        lines = [f"  {'.'.join(str(p) for p in e['loc']) or 'settings'}: {e['msg']} [{e['type']}]" for e in problems]
        fail("\n".join(["invalid configuration:", *lines]), EXIT_CONFIG)
    except (SettingsError, TOMLDecodeError) as exc:  # HK_DB که JSON نیست، یا فایل TOML خراب؛ متن خطا مقدار ندارد
        fail(f"invalid configuration: {exc}", EXIT_CONFIG)
