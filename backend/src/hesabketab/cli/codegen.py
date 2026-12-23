"""`hk codegen <نام>|all [--check]`: فایل‌های تولیدی مخزن (tools/codegen/codegen.py)."""

from __future__ import annotations

from typing import Annotated

import typer

from hesabketab.cli._base import EXIT_CONFIG, err, fail
from hesabketab.cli._source import load_tool, repo_root

__all__ = ["register"]


def codegen(
    name: Annotated[str, typer.Argument(help="generator name, or `all`")],
    check: Annotated[bool, typer.Option("--check", help="write nothing; exit 1 if a file is stale")] = False,
) -> None:
    """Regenerate committed generated files (error codes, .importlinter, module api packages, OpenAPI)."""
    engine = load_tool("tools/codegen/codegen.py")
    if name != "all" and name not in engine.generators():
        fail(f"unknown generator {name!r}; known: all, {', '.join(engine.generators())}", EXIT_CONFIG)
    changed = engine.run(name, check=check)
    for path in changed:
        err(f"{'stale' if check else 'written'}: {path.relative_to(repo_root())}")
    if check and changed:
        fail(f"run `hk codegen {name}` and commit the result")


def register(app: typer.Typer) -> None:
    app.command()(codegen)
