"""`hk tenant sync-roles`: رساندن مجوزهای تازهٔ قالب‌ها به نقش‌های سیستمی مستأجران موجود (۰۲ §۵.۳، ADR 0016)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, group, load_settings
from hesabketab.kernel.modules import Role

__all__ = ["register", "sync"]


def sync(dsn: str, tenant: UUID | None = None) -> None:
    """بدنهٔ مشترک این فرمان و گام پایانی `hk migrate`."""
    from hesabketab.core.api.authz_roles import sync_system_roles
    from hesabketab.kernel.db.engine import migrate_engine

    engine = migrate_engine(dsn)
    try:
        changed = sync_system_roles(engine, tenant)
    except LookupError as exc:
        fail(str(exc))
    finally:
        engine.dispose()
    typer.echo(f"system roles: {changed} permission row(s) changed")


def sync_roles(
    tenant: Annotated[UUID | None, typer.Option(help="only this tenant; without it, every tenant")] = None,
) -> None:
    """Give the system roles of existing tenants the permissions of their templates (direct connection, migrator role).

    `hk migrate` does the same at the end of every upgrade. Each tenant has its own short transaction, so running it
    again after an interruption finishes the rest and changes nothing twice. Every tenant that did change gets one audit
    row and one `core.authz.changed` event."""
    from hesabketab.kernel.settings import SecretResolutionError

    settings = load_settings(role=Role.MIGRATE)
    try:
        dsn = settings.migrate_dsn()
    except (ValueError, SecretResolutionError) as exc:
        fail(f"invalid migrate connection: {exc}", EXIT_CONFIG)
    sync(dsn, tenant)


def register(app: typer.Typer) -> None:
    group(app, "tenant").command("sync-roles")(sync_roles)
