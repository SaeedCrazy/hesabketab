"""`hk tenant`: ساخت مستأجر و رساندن سند امضاشده بی صفحهٔ کنترل (On-prem و نصب نخستین؛ برنامهٔ فاز ۱ §S08).

همان سرویس‌های `platform_link` با همان وارسی امضا اجرا می‌شوند. این فرمان راه میان‌بری برای سند بی‌امضا ندارد.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, group, load_settings
from hesabketab.kernel.modules import Plane, Role

if TYPE_CHECKING:
    from hesabketab.contracts.control import SignedDoc
    from hesabketab.core.api.tenancy_state import ControlDocuments
    from hesabketab.kernel.settings import Settings

__all__ = ["register"]

_MAX_DOCUMENT = 64 * 1024 * 1024  # نمای مسیریابی یک سلول پر
type Work[T] = Callable[[Settings, ControlDocuments], Awaitable[T]]


def _signed_file(help: str) -> typer.models.OptionInfo:
    option: typer.models.OptionInfo = typer.Option(exists=True, dir_okay=False, readable=True, help=help)
    return option


def bootstrap(
    command: Annotated[Path, _signed_file("signed order from `hk control provision new`")],
    state: Annotated[Path, _signed_file("signed first state from `hk control state new`")],
    keyring: Annotated[
        Path | None, _signed_file("keyring that came with the documents; needed once on a new installation")
    ] = None,
) -> None:
    """Create a business and make it active. Safe to repeat: a finished step is never done twice."""
    from hesabketab.contracts.control import TenantProvisionCommand
    from hesabketab.core.api.tenancy_state import DesiredStateApplier, TenantProvisioningService

    order, first = _document(command), _document(state)

    async def work(_: Settings, documents: ControlDocuments) -> None:
        if keyring is not None:
            documents.trust(_read(keyring))
        opened = documents.open(order, TenantProvisionCommand)
        ack = await TenantProvisioningService().handle(opened)
        typer.echo(f"{opened.slug}: {'created' if ack.created else 'already complete'} (tenant {ack.tenant_id})")
        outcome = await DesiredStateApplier(documents).apply(first)
        typer.echo(f"{opened.slug}: state version {first.version} {outcome}")

    _run(work)


def apply_state(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="signed state or routing snapshot")],
) -> None:
    """Apply a signed state, or install a signed routing snapshot."""
    from hesabketab.contracts.control import RoutingSnapshot
    from hesabketab.core.api.tenancy_routes import RoutingStore
    from hesabketab.core.api.tenancy_state import DesiredStateApplier
    from hesabketab.kernel.db.engine import LOCAL_CELL

    raw = _read(file)
    document = _document(file)

    async def work(settings: Settings, documents: ControlDocuments) -> None:
        if document.format != RoutingSnapshot.FORMAT:
            outcome = await DesiredStateApplier(documents).apply(document)
            typer.echo(f"state version {document.version} {outcome}")
            return
        if settings.routing_file is None:
            fail("this installation reads its tenants from the database; set HK_CONTROL__ROUTING_FILE", EXIT_CONFIG)
        store = RoutingStore(settings.routing_file, documents, cell_id=settings.cell_id or LOCAL_CELL)
        table, changed = await asyncio.to_thread(store.accept, raw)
        typer.echo(f"routing version {table.version} {'installed' if changed else 'was already installed'}")

    _run(work)


def forget_routing(
    yes: Annotated[bool, typer.Option("--yes", help="the control plane really started again from version 1")] = False,
) -> None:
    """Forget the accepted routing version, after the control plane lost its folder. Stop the services first; the next
    signed snapshot is then accepted whatever its version is."""
    from hesabketab.core.api.tenancy_routes import RoutingStore, SharedSnapshot
    from hesabketab.kernel.db.engine import LOCAL_CELL

    if not yes:
        fail("an older snapshot can bring back an old address or state of a business; add --yes to go on", EXIT_CONFIG)

    async def work(settings: Settings, documents: ControlDocuments) -> None:
        if settings.routing_file is None:
            fail("this installation reads its tenants from the database", EXIT_CONFIG)
        store = RoutingStore(settings.routing_file, documents, cell_id=settings.cell_id or LOCAL_CELL)
        await asyncio.to_thread(store.forget)
        if settings.valkey_url is not None:
            shared = SharedSnapshot(settings.valkey_url.resolve())
            try:
                await shared.drop()
            finally:
                await shared.aclose()
        typer.echo("forgotten; give the new snapshot to `hk tenant apply-state` and start the services")

    _run(work)


def status(
    slug: Annotated[str | None, typer.Argument(help="only this business")] = None,
) -> None:
    """Show the state of every business of this installation (direct connection, migrator role)."""
    from sqlalchemy.exc import SQLAlchemyError

    from hesabketab.core.api.tenancy_overview import tenant_overview
    from hesabketab.kernel.db.engine import migrate_engine
    from hesabketab.kernel.settings import SecretResolutionError

    settings = load_settings(role=Role.MIGRATE)
    try:
        engine = migrate_engine(settings.migrate_dsn())
    except (ValueError, SecretResolutionError) as exc:
        fail(f"invalid migrate connection: {exc}", EXIT_CONFIG)
    try:
        rows = tenant_overview(engine, slug)
    except SQLAlchemyError as exc:
        fail(f"the database refused: {str(getattr(exc, 'orig', None) or exc).splitlines()[0]}")
    finally:
        engine.dispose()
    if slug is not None and not rows:
        fail(f"there is no business {slug}")
    for row in rows:
        version = "none" if row.state_version is None else str(row.state_version)
        failed = f", step {row.failed_step} failed ({row.failed_code})" if row.failed_step else ""
        typer.echo(f"{row.slug}  {row.status}  state {version}  provisioning {row.provisioning or 'none'}{failed}")


def _read(file: Path) -> bytes:
    try:
        if file.stat().st_size > _MAX_DOCUMENT:
            fail(f"{file.name} is too large for a signed document")
        return file.read_bytes()
    except OSError as exc:
        fail(f"cannot read {file.name}: {exc.strerror}", EXIT_CONFIG)


def _document(file: Path) -> SignedDoc:
    from hesabketab.core.api.tenancy_state import parse_signed
    from hesabketab.kernel.security.signing import UntrustedDocumentError

    try:
        return parse_signed(_read(file))
    except UntrustedDocumentError as exc:
        fail(f"{file.name} refused ({exc.reason}): {exc}")


def _run[T](work: Work[T]) -> T:
    """نقش زمان‌بند: همان فرایندی که در سلول این سندها را می‌گیرد، با همان ماژول‌ها و همان نقش پایگاه داده."""
    from sqlalchemy.exc import SQLAlchemyError

    from hesabketab.core.api.tenancy_state import ControlDocuments, ControlNotReadyError
    from hesabketab.kernel.http.errors import ProblemError
    from hesabketab.kernel.observability.logging import configure_logging
    from hesabketab.kernel.security.signing import UntrustedDocumentError
    from hesabketab.kernel.settings import SecretResolutionError

    settings: Settings = load_settings(plane=Plane.DATA, role=Role.SCHEDULER)
    configure_logging(settings.log_level, settings.log_format)
    try:
        documents = ControlDocuments.from_settings(settings)
    except (UntrustedDocumentError, OSError) as exc:
        fail(f"cannot read the trusted keys: {exc}", EXIT_CONFIG)
    try:
        return asyncio.run(_with_services(settings, documents, work))
    except UntrustedDocumentError as exc:
        fail(f"refused ({exc.reason}): {exc}")
    except ControlNotReadyError as exc:
        fail(f"not yet: {exc}")
    except ProblemError as exc:
        fail(f"failed ({exc.code}); run the same command again after the cause is fixed")
    except SecretResolutionError as exc:
        fail(f"invalid configuration: {exc}", EXIT_CONFIG)
    except SQLAlchemyError as exc:
        fail(f"the database refused: {str(getattr(exc, 'orig', None) or exc).splitlines()[0]}")
    except (OSError, RuntimeError) as exc:
        fail(f"failed: {exc}")


async def _with_services[T](settings: Settings, documents: ControlDocuments, work: Work[T]) -> T:
    from hesabketab.app import modules_for
    from hesabketab.core.api import configure_services, open_services
    from hesabketab.kernel.db.engine import DbRouter
    from hesabketab.kernel.db.uow import configure_db_router
    from hesabketab.registry import wire

    wire(modules_for(Plane.DATA, Role.SCHEDULER))
    router = DbRouter(settings)
    previous, outer = configure_db_router(router), configure_services(open_services(settings))
    try:
        return await work(settings, documents)
    finally:
        configure_services(outer)
        configure_db_router(previous)
        await router.dispose()


def register(app: typer.Typer) -> None:
    tenant = group(app, "tenant")
    tenant.command("bootstrap")(bootstrap)
    tenant.command("apply-state")(apply_state)
    tenant.command("status")(status)
    tenant.command("forget-routing")(forget_routing)
