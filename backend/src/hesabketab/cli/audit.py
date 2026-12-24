"""`hk verify audit`: راستی‌آزمایی مستقل زنجیرهٔ ممیزی (۰۲ §۵.۷؛ INV-AUD-04).

فقط ردیف‌ها، سر زنجیره و checkpointها را می‌خواند و همه را در پایتون از نو حساب می‌کند؛ هیچ تابع راستی‌آزمایی پایگاه داده را
صدا نمی‌زند. با `--file` فایل خروجی ممیزی را بی هیچ اتصالی می‌سنجد، پس حسابرس بیرونی هم می‌تواند آن را اجرا کند.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from uuid import UUID, uuid4

import typer

from hesabketab.cli._base import EXIT_CONFIG, EXIT_LINT, err, fail, group, load_settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hesabketab.core.api.audit import Verdict
    from hesabketab.kernel.settings import Settings

__all__ = ["register"]

_SHOWN = 20


def _report(verdict: Verdict) -> bool:
    """یک سطر برای زنجیره و سپس ناهمخوانی‌های نخست؛ آیا سالم است."""
    found = verdict.problems
    state = "ok" if not found else f"BROKEN ({len(found)} problems)"
    typer.echo(f"tenant {verdict.tenant_id}: {state}, rows {verdict.rows}, seq {verdict.from_seq}..{verdict.last_seq}")
    for problem in found[:_SHOWN]:
        err(f"  seq {problem.seq}: {problem.problem}")
    if len(found) > _SHOWN:
        err(f"  and {len(found) - _SHOWN} more")
    return not found


async def _verify_tenants(settings: Settings, tenants: Sequence[UUID]) -> bool:
    from hesabketab.core.api.audit import audited_tenants, verify_stored
    from hesabketab.kernel.context import RequestContext, TxMode
    from hesabketab.kernel.db.engine import DbRouter
    from hesabketab.kernel.db.uow import configure_db_router, unit_of_work
    from hesabketab.kernel.observability.logging import redact_text

    router = DbRouter(settings)
    previous = configure_db_router(router)
    try:
        found = await audited_tenants(router.dispatcher, cell_id=router.cell_id)
        if unknown := sorted(set(tenants) - {ref.tenant_id for ref in found}):
            fail(f"unknown tenant: {', '.join(map(str, unknown))}", EXIT_CONFIG)
        healthy = True
        for ref in found:
            if tenants and ref.tenant_id not in tenants:
                continue
            context = RequestContext.system(ref, request_id=f"verify-audit-{uuid4()}")
            try:
                async with unit_of_work(context, TxMode.READ) as uow:
                    verdict = await verify_stored(uow)
            except Exception as exc:  # noqa: BLE001 — خطای یک مستأجر جلوی سنجش بقیه را نمی‌گیرد و کد خروج را ناسالم می‌کند
                err(f"tenant {ref.tenant_id}: NOT VERIFIED: {redact_text(f'{type(exc).__name__}: {exc}')}")
                healthy = False
                continue
            healthy = _report(verdict) and healthy
        return healthy
    finally:
        configure_db_router(previous)
        await router.dispose()


def _verify_file(file: Path) -> bool:
    from hesabketab.core.api.audit import ExportFileError, verify_file

    try:
        with file.open("rb") as lines:
            return _report(verify_file(lines))
    except (OSError, ExportFileError) as exc:
        fail(f"{file}: {exc}", EXIT_CONFIG)


def audit(
    tenant: Annotated[list[UUID] | None, typer.Option(help="tenant id; repeat it for more than one")] = None,
    all_tenants: Annotated[bool, typer.Option("--all-tenants", help="every tenant of this cell")] = False,
    file: Annotated[Path | None, typer.Option(help="an audit export file; needs no database")] = None,
) -> None:
    """Recompute the audit hash chain without the database functions. Exit code 1: a chain is broken or unreadable."""
    if [bool(tenant), all_tenants, file is not None].count(True) != 1:
        fail("give exactly one of --tenant, --all-tenants and --file", EXIT_CONFIG)
    if file is not None:
        healthy = _verify_file(file)
    else:
        from hesabketab.kernel.modules import Plane, Role

        # همان دو اتصال worker: هر دو نقش پایگاه لازم است و مدیر نباید نقش فرایندی را نام ببرد
        settings = load_settings(plane=Plane.DATA, role=Role.WORKER)
        healthy = asyncio.run(_verify_tenants(settings, tenant or []))
    if not healthy:
        raise typer.Exit(EXIT_LINT)


def register(app: typer.Typer) -> None:
    group(app, "verify").command()(audit)
