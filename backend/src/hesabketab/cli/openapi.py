"""`hk openapi export`: قرارداد OpenAPI commitشده."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from hesabketab.cli._base import fail, group
from hesabketab.kernel.modules import Plane, Role

__all__ = ["openapi_document", "register"]


def openapi_document(plane: Plane) -> str:
    from hesabketab.app import create_app

    role = Role.API if plane is Plane.DATA else Role.PLATFORM_API
    document = create_app(plane, role).openapi()
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def openapi_export(
    plane: Annotated[Plane, typer.Option()] = Plane.DATA,
    output: Annotated[Path | None, typer.Option(help="write to this file instead of stdout")] = None,
    check: Annotated[Path | None, typer.Option(help="fail if this committed file differs")] = None,
) -> None:
    """Export the OpenAPI 3.1 document (CI job openapi)."""
    document = openapi_document(plane)
    if check is not None:
        if not check.is_file() or check.read_text(encoding="utf-8") != document:
            fail(f"{check} is stale: run `hk openapi export --plane {plane} --output {check}`")
        return
    if output is not None:
        output.write_text(document, encoding="utf-8")
    else:
        sys.stdout.write(document)


def register(app: typer.Typer) -> None:
    group(app, "openapi").command("export")(openapi_export)
