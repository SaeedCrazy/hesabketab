"""`hk hkx`: بستهٔ کامل یک کسب‌وکار (۰۲ §۵.۱۵، ADR 0018): ساخت، برداشتن، وارسی و درون‌ریزی.

درون‌ریزی و حالت آزمایشی آن با نقش `hk_migrator` و اتصال مستقیم کار می‌کنند و فقط برای پنجرهٔ نگهداری‌اند. کلید خصوصی گیرنده
هرگز از خط فرمان نمی‌آید؛ فقط از پروندهٔ 0600.
"""

from __future__ import annotations

import asyncio
import os
import stat
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn
from uuid import UUID

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, group, load_settings
from hesabketab.contracts.control import ExportPurpose
from hesabketab.kernel.modules import Plane, Role

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    from hesabketab.core.api.export_import import HkxPackage
    from hesabketab.kernel.security.signing import Keyring
    from hesabketab.kernel.settings import Settings

__all__ = ["register"]

KeyringFile = Annotated[
    Path | None,
    typer.Option("--keyring", exists=True, dir_okay=False, help="keyring that came with the package; needed once"),
]
Package = Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True, help="the .hkx package")]
MaxSize = Annotated[int, typer.Option("--max-gb", min=1, max=10_000, help="refuse a package that is larger")]


def export(
    tenant: Annotated[str, typer.Option("--tenant", help="host name label of the business")],
    out: Annotated[Path, typer.Option("--out", dir_okay=False, help="new file; an existing one is never replaced")],
    purpose: Annotated[
        ExportPurpose, typer.Option(help="a move needs the business in the state `exporting`")
    ] = "backup",
    recipient: Annotated[
        Path | None,
        typer.Option("--recipient", exists=True, dir_okay=False, help="public key file of the target; adds secrets"),
    ] = None,
) -> None:
    """Build a signed package of one business. Without --recipient it contains no password hashes and no keys."""
    from hesabketab.core.api.export_package import PackageRecipient
    from hesabketab.core.api.export_run import export_to_file

    try:
        public = None if recipient is None else PackageRecipient(bytes.fromhex(recipient.read_text("ascii").strip()))
    except ValueError:
        fail("the recipient file must hold one public key of 64 hexadecimal characters", EXIT_CONFIG)

    async def work(_: Settings) -> None:
        built = await export_to_file(tenant, out, purpose=purpose, recipient=public)
        typer.echo(f"{out}: {built.size} bytes, sha256 {built.sha256.hex()}, signed by {built.kid}")

    _run(Role.WORKER, work)


def fetch(
    tenant: Annotated[str, typer.Option("--tenant", help="host name label of the business")],
    export_id: Annotated[
        UUID, typer.Option("--export", help="id of the export; for an ordered one, the id of the command")
    ],
    out: Annotated[Path, typer.Option("--out", dir_okay=False, help="new file; an existing one is never replaced")],
) -> None:
    """Take a finished package out of the object store. It is the only way to get one that was built for a recipient."""
    from hesabketab.core.api.export_run import fetch_to_file

    async def work(_: Settings) -> None:
        got = await fetch_to_file(tenant, export_id, out)
        typer.echo(f"{out}: {got.size} bytes, sha256 {got.sha256.hex()}")

    _run(Role.WORKER, work)


def verify(package: Package, keyring: KeyringFile = None, max_gb: MaxSize = 200) -> None:
    """Check the signature, every hash and every count. It needs no database."""
    settings = load_settings(role=Role.MIGRATE)
    with _opened(package, _keyring(settings, keyring), max_gb) as opened:
        _describe(opened)


def import_(
    package: Package,
    check: Annotated[bool, typer.Option("--check", help="do everything and roll back")] = False,
    key: Annotated[
        Path | None, typer.Option("--key", exists=True, dir_okay=False, help="private key of `hk hkx keygen`")
    ] = None,
    keyring: KeyringFile = None,
    max_gb: MaxSize = 200,
) -> None:
    """Import a package as a new business. It never replaces a business or a person that is already here."""
    from hesabketab.core.api.export_import import HkxImporter
    from hesabketab.kernel.settings import SecretResolutionError

    private = None if key is None else _private_key(key)
    settings = load_settings(plane=Plane.DATA, role=Role.MIGRATE)
    try:
        dsn = settings.migrate_dsn()
    except (ValueError, SecretResolutionError) as exc:
        fail(f"invalid migrate connection: {exc}", EXIT_CONFIG)

    with _opened(package, _keyring(settings, keyring), max_gb) as opened:
        _describe(opened)

        async def work(_: Settings) -> None:
            result = await HkxImporter(dsn).import_(opened, check=check, unseal_with=private)
            rows = sum(result.report.rows.values())
            typer.echo(f"{result.slug}: {rows} rows, {result.report.files} files")
            for conflict in result.report.conflicts:
                typer.echo(f"  {conflict.code}: person {conflict.subject} must be invited again", err=True)
            if not result.secrets_restored:
                typer.echo("  without secrets: members set a new password; API keys and webhooks must be made again")
            if not result.committed:
                typer.echo("check only: everything was rolled back")
            else:
                typer.echo("next: apply the signed state of this business with `hk tenant apply-state`")

        _run(Role.MIGRATE, work, settings=settings)


def keygen(out: Annotated[Path, typer.Option("--out", file_okay=False, help="folder for the key pair")]) -> None:
    """Create the key pair of a target installation. Give `recipient.pub` to the exporting side and keep the other."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    private = X25519PrivateKey.generate()
    try:
        out.mkdir(parents=True, exist_ok=True)
        for name, content, mode in (
            ("recipient.key", private.private_bytes_raw(), 0o600),
            ("recipient.pub", private.public_key().public_bytes_raw(), 0o644),
        ):
            with os.fdopen(os.open(out / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w") as file:
                file.write(content.hex() + "\n")
    except FileExistsError as exc:
        fail(f"{exc.filename} already exists; keys are never replaced", EXIT_CONFIG)
    except OSError as exc:
        fail(f"cannot write the key: {exc.strerror}", EXIT_CONFIG)
    typer.echo(f"recipient.key and recipient.pub written to {out}")


def _private_key(path: Path) -> X25519PrivateKey:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            fail(f"{path.name} can be read by others; set its mode to 0600", EXIT_CONFIG)
        return X25519PrivateKey.from_private_bytes(bytes.fromhex(path.read_text("ascii").strip()))
    except ValueError:
        fail(f"{path.name} is not a private key of `hk hkx keygen`", EXIT_CONFIG)
    except OSError as exc:
        fail(f"cannot read {path.name}: {exc.strerror}", EXIT_CONFIG)


def _keyring(settings: Settings, bundle: Path | None) -> Keyring:
    from hesabketab.core.api.tenancy_state import trusted_keyring
    from hesabketab.kernel.security.signing import UntrustedDocumentError

    try:
        return trusted_keyring(settings, None if bundle is None else bundle.read_bytes())
    except (UntrustedDocumentError, OSError) as exc:
        fail(f"cannot read the trusted keys: {exc}", EXIT_CONFIG)


def _opened(path: Path, keyring: Keyring, max_gb: int) -> HkxPackage:
    from hesabketab.core.api.export_import import HkxError, HkxPackage
    from hesabketab.kernel.security.signing import UntrustedDocumentError

    try:
        return HkxPackage(path.open("rb"), keyring, max_bytes=max_gb << 30)
    except UntrustedDocumentError as exc:
        fail(f"{path.name} refused ({exc.reason}): {exc}")
    except HkxError as exc:
        fail(f"{path.name} refused: {exc}")
    except OSError as exc:
        fail(f"cannot read {path.name}: {exc.strerror}", EXIT_CONFIG)


def _describe(package: HkxPackage) -> None:
    manifest = package.manifest
    rows = sum(t.rows for t in manifest.tables) + sum(h.rows for h in manifest.hooks)
    files = sum(h.files for h in manifest.hooks)
    typer.echo(f"{manifest.tenant.slug} (tenant {manifest.tenant.id}), exported {manifest.exported_at.isoformat()}")
    typer.echo(f"signed by {package.kid}; {rows} rows, {files} files, secrets: {'yes' if manifest.secrets else 'no'}")


def _run(role: Role, work: Callable[[Settings], Awaitable[None]], *, settings: Any = None) -> None:
    from sqlalchemy.exc import SQLAlchemyError

    from hesabketab.core.api.export_import import HkxError
    from hesabketab.kernel.http.errors import CATALOG, ProblemError
    from hesabketab.kernel.observability.logging import configure_logging
    from hesabketab.kernel.settings import SecretResolutionError

    known: Settings = settings or load_settings(plane=Plane.DATA, role=role)
    configure_logging(known.log_level, known.log_format)

    def stop(message: str, code: int = 1) -> NoReturn:
        fail(message, code)

    try:
        asyncio.run(_with_services(known, role, work))
    except HkxError as exc:
        stop(f"refused: {exc}")
    except ProblemError as exc:
        stop(f"failed ({exc.code}): {CATALOG[exc.code].title('en')}")
    except SecretResolutionError as exc:
        stop(f"invalid configuration: {exc}", EXIT_CONFIG)
    except SQLAlchemyError as exc:
        stop(f"the database refused: {str(getattr(exc, 'orig', None) or exc).splitlines()[0]}")
    except FileExistsError:
        stop("the output file already exists; packages are never replaced", EXIT_CONFIG)
    except OSError as exc:
        stop(f"failed: {exc}")


async def _with_services(settings: Settings, role: Role, work: Callable[[Settings], Awaitable[None]]) -> None:
    from hesabketab.app import modules_for
    from hesabketab.core.api import configure_services, open_services
    from hesabketab.kernel.db.engine import DbRouter
    from hesabketab.kernel.db.uow import configure_db_router
    from hesabketab.registry import wire

    wire(modules_for(Plane.DATA, role))
    router = DbRouter(settings) if role is not Role.MIGRATE else None
    previous, outer = configure_db_router(router), configure_services(open_services(settings))
    try:
        await work(settings)
    finally:
        configure_services(outer)
        configure_db_router(previous)
        if router is not None:
            await router.dispose()


def register(app: typer.Typer) -> None:
    hkx = group(app, "hkx")
    hkx.command("export")(export)
    hkx.command("fetch")(fetch)
    hkx.command("verify")(verify)
    hkx.command("import")(import_)
    hkx.command("keygen")(keygen)
