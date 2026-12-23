"""`hk migrate`: ارتقای اسکیما با Alembic."""

from __future__ import annotations

from typing import Annotated

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, load_settings
from hesabketab.kernel.modules import Plane, Role

__all__ = ["register"]


def migrate(
    plane: Annotated[Plane, typer.Option(help="data (version table core.alembic_version) or control")] = Plane.DATA,
    revision: Annotated[str, typer.Option(help="target revision")] = "head",
    sql: Annotated[bool, typer.Option("--sql", help="print SQL instead of executing (offline)")] = False,
) -> None:
    """Upgrade the schema (direct connection, never PgBouncer). There is no downgrade (D-14)."""
    from alembic import command

    from hesabketab.kernel.db.engine import migrate_engine
    from hesabketab.kernel.db.migrate import alembic_config, current_revision, upgrade

    if sql:
        command.upgrade(alembic_config(plane), revision, sql=True)
        return
    from hesabketab.kernel.observability.logging import configure_logging
    from hesabketab.kernel.settings import SecretResolutionError

    settings = load_settings(plane=plane, role=Role.MIGRATE)
    configure_logging(settings.log_level, settings.log_format)
    try:
        dsn = settings.migrate_dsn()
    except (ValueError, SecretResolutionError) as exc:
        fail(f"invalid migrate connection: {exc}", EXIT_CONFIG)
    upgrade(plane, dsn, deployment=settings.deployment, cell_id=settings.cell_id, revision=revision)
    engine = migrate_engine(dsn)
    try:
        with engine.connect() as conn:
            typer.echo(f"{plane} plane at revision {current_revision(conn, plane)}")
    finally:
        engine.dispose()


def register(app: typer.Typer) -> None:
    app.command()(migrate)
