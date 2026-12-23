"""`hk migrations lint`: قواعد فاز و head (INV-OPS-06) و نوشتن SQL آفلاین برای squawk."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Annotated

import typer

from hesabketab.cli._base import fail, group
from hesabketab.cli._source import repo_root
from hesabketab.kernel.modules import Plane

__all__ = ["register"]


def _oldest_supported() -> str | None:
    """قدیمی‌ترین نسخهٔ پشتیبانی‌شدهٔ On-prem؛ تا نخستین انتشار فایل وجود ندارد و migration نوع contract مجاز نیست."""
    path = repo_root() / "deploy" / "support-matrix.toml"
    if not path.is_file():
        return None
    value = tomllib.loads(path.read_text(encoding="utf-8")).get("onprem", {}).get("oldest_supported")
    return str(value) if value else None


def migrations_lint(
    sql_dir: Annotated[
        Path | None, typer.Option(help="write the offline SQL of every revision after the baseline here (for squawk)")
    ] = None,
) -> None:
    """One head per plane, file names, hk_meta and phase rules of every revision (INV-OPS-06)."""
    from hesabketab.kernel.db.migration_lint import lint_revisions, load_revisions
    from hesabketab.registry import load_specs

    modules = {spec.name for spec in load_specs()}
    problems: list[str] = []
    for plane in Plane:
        revisions, heads = load_revisions(plane)
        problems += [
            f"{plane}: {p}" if "head" in p else p
            for p in lint_revisions(revisions, heads, modules=modules, oldest_supported=_oldest_supported())
        ]
        typer.echo(f"{plane}: {len(revisions)} revision(s), head {', '.join(heads)}")
        for item in revisions:
            if sql_dir is not None and item.down_revision is not None:
                sql_dir.mkdir(parents=True, exist_ok=True)
                (sql_dir / f"{plane}_{item.filename.removesuffix('.py')}.sql").write_text(item.sql, encoding="utf-8")
    if problems:
        fail("\n".join(problems))


def register(app: typer.Typer) -> None:
    group(app, "migrations").command("lint")(migrations_lint)
