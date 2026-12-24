"""`hk keys`: کلید اصلی نصب On-prem و کلید مستأجرها (۰۱ §۵-۲۱). هیچ فرمانی کلید را چاپ نمی‌کند."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, group
from hesabketab.kernel.security.keys import KeyManagerError
from hesabketab.kernel.security.local_keys import DEFAULT_MASTER_KEY_FILE, LocalKeyManager, create_master_key

__all__ = ["register"]

MasterKeyFile = Annotated[
    Path, typer.Option(envvar="HK_KMS__MASTER_KEY_FILE", help="master key file of this installation")
]
Tenant = Annotated[UUID, typer.Argument(help="tenant id")]


def _open(file: Path) -> LocalKeyManager:
    try:
        return LocalKeyManager.from_file(file)
    except (KeyManagerError, OSError) as exc:
        fail(str(exc), EXIT_CONFIG)


def _run(action: Callable[[LocalKeyManager], Coroutine[Any, Any, object]], file: Path) -> None:
    keys = _open(file)
    try:
        asyncio.run(action(keys))
    except (KeyManagerError, OSError) as exc:
        fail(str(exc))


def init_master(file: MasterKeyFile = DEFAULT_MASTER_KEY_FILE) -> None:
    """Create the master key (mode 0600). An existing key is never replaced; keep an offline copy of it."""
    try:
        create_master_key(file)
    except (KeyManagerError, OSError) as exc:
        fail(str(exc), EXIT_CONFIG)
    typer.echo(f"master key written to {file}; copy it to a safe offline place, a backup is unreadable without it")


def verify(file: MasterKeyFile = DEFAULT_MASTER_KEY_FILE) -> None:
    """Check that the master key opens and has safe permissions."""
    _open(file)
    typer.echo(f"{file}: ok")


def rotate_tenant(tenant: Tenant, file: MasterKeyFile = DEFAULT_MASTER_KEY_FILE) -> None:
    """Seal new secrets of the tenant under a new key version. Old secrets stay readable."""
    _run(lambda keys: keys.rotate_tenant_kek(tenant), file)
    typer.echo(f"tenant {tenant}: new key version")


def destroy_tenant(
    tenant: Tenant,
    confirm: Annotated[str, typer.Option(help="repeat the tenant id; every sealed secret of it is lost for good")],
    file: MasterKeyFile = DEFAULT_MASTER_KEY_FILE,
) -> None:
    """Make every sealed secret of the tenant unreadable (after the tenant is purged)."""
    if confirm != str(tenant):
        fail("--confirm does not repeat the tenant id; nothing was destroyed", EXIT_CONFIG)
    _run(lambda keys: keys.destroy_tenant_kek(tenant), file)
    typer.echo(f"tenant {tenant}: keys destroyed")


def register(app: typer.Typer) -> None:
    keys = group(app, "keys")
    for name, command in (
        ("init-master", init_master),
        ("verify", verify),
        ("rotate-tenant", rotate_tenant),
        ("destroy-tenant", destroy_tenant),
    ):
        keys.command(name)(command)
