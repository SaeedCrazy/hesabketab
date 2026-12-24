"""`hk rules`: نصب، کنار گذاشتن و آزمون بستهٔ قواعد (۰۷ §۵-۳؛ ADR 0015 §۳). همیشه با نقش `hk_migrator` و بی شبکه."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from hesabketab.cli._base import EXIT_CONFIG, EXIT_LINT, err, fail, group, load_settings
from hesabketab.kernel.modules import Plane, Role

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from hesabketab.kernel.settings import Settings
    from hesabketab.rules.api.installer import GoldenRunOut, HkrulesPayload, RulePackageInstaller

__all__ = ["register", "rerun_after_upgrade"]

PackageFile = Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True, help="a .hkrules file")]
type Work[T] = Callable[[RulePackageInstaller, AsyncEngine], Awaitable[T]]


def _open() -> tuple[Settings, RulePackageInstaller]:
    from hesabketab.kernel.observability.logging import configure_logging

    settings: Settings = load_settings(plane=Plane.DATA, role=Role.MIGRATE)
    installer = _installer(settings)
    configure_logging(settings.log_level, settings.log_format)
    return settings, installer


def _installer(settings: Settings) -> RulePackageInstaller:
    """نصب‌کننده با ماشین‌حساب‌های همهٔ ماژول‌های فعال."""
    from hesabketab.app import modules_for
    from hesabketab.kernel.security.signing import UntrustedDocumentError
    from hesabketab.registry import wire
    from hesabketab.rules.api.installer import RulePackageInstaller

    wire(modules_for(Plane.DATA, Role.MIGRATE))
    try:
        return RulePackageInstaller.from_settings(settings)
    except (UntrustedDocumentError, OSError) as exc:
        fail(f"cannot read the trusted keys: {exc}", EXIT_CONFIG)


async def _with_engine[T](settings: Settings, installer: RulePackageInstaller, work: Work[T]) -> T:
    from hesabketab.kernel.db.engine import async_engine

    engine = async_engine(settings.migrate_dsn(), prepare_threshold=None, pool_size=1, application_name="hk-rules")
    try:
        return await work(installer, engine)
    finally:
        await engine.dispose()


def _run[T](settings: Settings, installer: RulePackageInstaller, work: Work[T]) -> T:
    from sqlalchemy.exc import SQLAlchemyError

    from hesabketab.kernel.settings import SecretResolutionError
    from hesabketab.rules.api.installer import PackageRefusedError

    try:
        return asyncio.run(_with_engine(settings, installer, work))
    except PackageRefusedError as exc:
        fail(f"refused ({exc.reason}): {exc}")
    except (ValueError, SecretResolutionError) as exc:
        fail(f"invalid migrate connection: {exc}", EXIT_CONFIG)
    except SQLAlchemyError as exc:
        fail(f"the database refused: {str(getattr(exc, 'orig', None) or exc).splitlines()[0]}")


def _verified(installer: RulePackageInstaller, file: Path) -> HkrulesPayload:
    from hesabketab.kernel.security.signing import UntrustedDocumentError
    from hesabketab.rules.api.installer import MAX_PACKAGE_BYTES, PackageRefusedError

    try:
        if file.stat().st_size > MAX_PACKAGE_BYTES:
            fail(f"refused (malformed): {file.name} is too large for a rules package")
        return installer.verify(file.read_bytes())
    except UntrustedDocumentError as exc:
        fail(f"refused ({exc.reason}): {exc}")
    except PackageRefusedError as exc:
        fail(f"refused ({exc.reason}): {exc}")
    except OSError as exc:
        fail(f"cannot read the package or store the keyring: {exc}", EXIT_CONFIG)


def _describe(payload: HkrulesPayload) -> str:
    c = payload.content
    origin = " [development keys: test package]" if payload.development else ""
    return (
        f"{c.code} {c.version} (seq {c.seq}), covers {c.covers_from}..{c.covers_to or 'open'}, "
        f"{len(c.values)} values, {len(c.golden_tests)} golden tests, signed by {payload.signer_kid}{origin}"
    )


def _report(runs: Sequence[GoldenRunOut]) -> bool:
    for run in runs:
        result = f"{run.total - run.failed} of {run.total} golden tests passed"
        typer.echo(f"{run.code} {run.version} on {run.engine_version}: {result}")
        for failure in run.failures:
            err(f"  {_line(failure)}")
    return all(run.ok for run in runs)


def _line(failure: Any) -> str:
    outcome = failure.get("error") or f"expected {failure.get('expected')}, got {failure.get('actual')}"
    return f"{failure['code']} ({failure['calculator']}): {outcome}"


def verify(file: PackageFile) -> None:
    """Check the signatures and the content of a package. Nothing is installed."""
    payload = _verified(_open()[1], file)
    typer.echo(f"ok: {_describe(payload)}")


def apply(file: PackageFile) -> None:
    """Verify, install, test, activate and announce a package. Safe to repeat after an interruption."""
    settings, installer = _open()
    payload = _verified(installer, file)
    typer.echo(_describe(payload))
    applied = _run(settings, installer, lambda i, engine: i.apply(engine, payload))
    if applied.golden is not None:
        _report([applied.golden])
    if not applied.active:
        fail(f"{applied.code} {applied.version} was rejected; the package that was active before stays in force")
    delivered = _run(settings, installer, lambda i, engine: i.announce(engine))
    state = "active" if applied.golden is not None else "already active"
    typer.echo(f"{applied.code} {applied.version} is {state}; {delivered} announcements sent to businesses")


def announce() -> None:
    """Tell every business that has not heard yet about the active packages. Finishes an interrupted `apply`."""
    settings, installer = _open()
    delivered = _run(settings, installer, lambda i, engine: i.announce(engine))
    typer.echo(f"{delivered} announcements sent to businesses")


def withdraw(
    code: Annotated[str, typer.Argument(help="package code, for example ir.payroll")],
    reason: Annotated[str, typer.Option(help="why; at least 10 characters")],
) -> None:
    """Withdraw the active package of a code. Calculations that need it stop with an error until the next package."""
    settings, installer = _open()
    version = _run(settings, installer, lambda i, engine: i.withdraw_code(engine, code, reason))
    typer.echo(f"{code} {version} is withdrawn; nothing falls back to an older version")


def golden(
    code: Annotated[str | None, typer.Argument(help="package code")] = None,
    all_active: Annotated[bool, typer.Option("--all", help="every active package")] = False,
) -> None:
    """Run the signed tests of active packages on this software again."""
    if (code is None) != all_active:
        fail("name one package code, or give --all", EXIT_CONFIG)
    settings, installer = _open()
    runs = _run(settings, installer, lambda i, engine: i.golden_active(engine, runner="manual", code=code))
    if not runs:
        typer.echo("no active package")
    if not _report(runs):
        raise typer.Exit(EXIT_LINT)


def rerun_after_upgrade(settings: Settings) -> None:
    """گام آخر `hk migrate`: بسته‌های فعال روی نسخهٔ تازهٔ برنامه آزموده می‌شوند (INV-CMP-08).

    شکست، ارتقا را برنمی‌گرداند (اسکیما بالا رفته است)؛ پایگاه داده تأیید حقوق و فعال‌سازی را تا اجرای موفق بسته نگه
    می‌دارد، اپراتور پیام روشن می‌گیرد و مالکان کسب‌وکارها اعلان. خبر نیمه‌کارهٔ نصب پیشین هم همین‌جا تمام می‌شود.
    """
    installer = _installer(settings)
    runs = _run(settings, installer, lambda i, engine: i.golden_active(engine, runner="upgrade", only_missing=True))
    _run(settings, installer, lambda i, engine: i.announce(engine))
    if not _report(runs):
        err(
            "WARNING: golden tests of an active rules package failed on this version. Calculations that depend on it "
            "stay closed until a corrected package is applied (hk rules apply)."
        )


def register(app: typer.Typer) -> None:
    rules = group(app, "rules")
    rules.command("verify")(verify)
    rules.command("apply")(apply)
    rules.command("announce")(announce)
    rules.command("withdraw")(withdraw)
    rules.command("golden")(golden)
