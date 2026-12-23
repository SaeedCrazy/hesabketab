"""`hk config check`: پیکربندی مؤثر، فقط با ارجاع راز."""

from __future__ import annotations

import json

import typer

from hesabketab.cli._base import group, load_settings

__all__ = ["register"]


def config_check() -> None:
    """Load and validate configuration from defaults, TOML and HK_* (secret references only, never values)."""
    settings = load_settings()
    typer.echo(json.dumps(settings.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True))


def register(app: typer.Typer) -> None:
    group(app, "config").command("check")(config_check)
