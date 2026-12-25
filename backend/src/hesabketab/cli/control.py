"""`hk control`: صفحهٔ کنترل حداقلی فاز ۱ (ADR 0018). سند می‌سازد، امضا می‌کند و در یک پوشه می‌گذارد.

به هیچ پایگاه داده‌ای وصل نمی‌شود و پیکربندی صفحهٔ داده را نمی‌خواند. کلید خصوصی `control` فقط روی همین ماشین است؛ پوشهٔ
خروجی کلیدی ندارد و همان را به سلول می‌برند. هر تغییر حالت یا ساخت مستأجر، نمای مسیریابی را هم از نو می‌سازد.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, NoReturn, cast
from uuid import UUID

import typer
from pydantic import ValidationError

from hesabketab.cli._base import EXIT_CONFIG, fail, group
from hesabketab.contracts.control import ExportPurpose

if TYPE_CHECKING:
    from hesabketab.contracts.control import SignedDoc
    from hesabketab.contracts.control.v1 import ControlBody, EntitlementView
    from hesabketab.contracts.fiscal import FirstFiscalYear
    from hesabketab.platform.api.control_min import ControlFolder, StateChange

__all__ = ["register"]

KeyFile = Annotated[Path, typer.Option("--key", exists=True, dir_okay=False, help="private `control` key file")]
OutDir = Annotated[Path, typer.Option("--out", file_okay=False, help="folder of signed documents")]
Slug = Annotated[str, typer.Argument(help="host name label of the business")]
Status = Literal["active", "read_only", "suspended", "exporting", "archived"]
Discard = Annotated[bool, typer.Option("--discard-scheduled", help="replace the states that have not taken effect yet")]
Deployment = Literal["saas_shared", "saas_dedicated", "onprem"]
_MODES = {"saas_shared": "shared", "saas_dedicated": "dedicated", "onprem": "onprem"}


def keygen(
    out: Annotated[Path, typer.Option("--out", file_okay=False, help="new, empty folder for the keys")],
    purpose: Annotated[str, typer.Option(help="control, export, rules, license or release")] = "control",
    kid: Annotated[str | None, typer.Option(help="name of the key, for example control-2027-1")] = None,
    dev: Annotated[
        bool, typer.Option("--dev", help="a full development chain: three roots, a keyring and online keys")
    ] = False,
) -> None:
    """Create a signing key. The private part is written once, with mode 0600, and never shown."""
    from hesabketab.kernel.security.signers import FileSigner, write_signing_key
    from hesabketab.kernel.security.signing import SigningPurpose
    from hesabketab.platform.api.control_min import development_chain, keyring_entry

    try:
        if dev:
            chain = development_chain()
            out.mkdir(parents=True, exist_ok=True)
            for signer in chain.signers:
                write_signing_key(out / f"{signer.kid}.key", signer)
            _create(out / "roots.json", chain.roots)
            _create(out / "keyring.json", chain.keyring)
            typer.echo(f"development chain written to {out}; the root keys were used once and thrown away")
            return
        if kid is None or purpose not in set(SigningPurpose):
            fail("give --kid and one of the purposes: " + ", ".join(SigningPurpose), EXIT_CONFIG)
        if kid.startswith("dev-"):
            fail("names that start with dev- are for --dev", EXIT_CONFIG)
        signer = FileSigner.generate(kid, SigningPurpose(purpose))
        write_signing_key(out / f"{kid}.key", signer)
        typer.echo("add this entry to the keyring in the next root ceremony:")
        typer.echo(keyring_entry(signer))
    except FileExistsError as exc:
        fail(f"{exc.filename} already exists; keys are never replaced", EXIT_CONFIG)
    except OSError as exc:
        fail(f"cannot write the key: {exc.strerror}", EXIT_CONFIG)


def provision_new(
    slug: Slug,
    out: OutDir,
    key: KeyFile,
    owner_mobile: Annotated[str, typer.Option(help="verified mobile number of the owner, 09xxxxxxxxx")],
    owner_name: Annotated[str, typer.Option()],
    company_name: Annotated[str, typer.Option()],
    display_name: Annotated[str | None, typer.Option(help="name of the business; default: the company name")] = None,
    company_code: Annotated[str, typer.Option()] = "main",
    deployment: Annotated[Deployment, typer.Option()] = "saas_shared",
    cell: Annotated[str, typer.Option(help="cell of the business; `local` without cells")] = "local",
    locale: Annotated[Literal["fa-IR", "en-US"], typer.Option()] = "fa-IR",
    pack: Annotated[list[str] | None, typer.Option(help="industry pack; repeat for more")] = None,
    first_year: Annotated[
        str | None,
        typer.Option(help="first fiscal year, YYYY-MM-DD:YYYY-MM-DD; default: the current Jalali year"),
    ] = None,
    valid_days: Annotated[int, typer.Option(min=1, max=90, help="the command cannot start after this")] = 7,
) -> None:
    """Order a new business: a signed `tenant.provision` command."""
    from datetime import timedelta
    from uuid import uuid4

    from hesabketab.contracts.control import TenantProvisionCommand
    from hesabketab.kernel.time.clock import SystemClock

    def build(folder: ControlFolder) -> tuple[ControlBody, Callable[[SignedDoc], Path]]:
        if folder.command(slug) is not None or folder.latest_state(slug) is not None:
            fail(f"{slug} already exists in {folder.root}")
        now = SystemClock().now()
        command = TenantProvisionCommand(
            command_id=uuid4(),
            tenant_id=uuid4(),
            cell_id=cell,
            issued_at=now,
            expires_at=now + timedelta(days=valid_days),
            slug=slug,
            display_name=display_name or company_name,
            owner_mobile=owner_mobile,
            owner_name=owner_name,
            company_code=company_code,
            company_name=company_name,
            locale=locale,
            deployment=deployment,
            industry_packs=tuple(pack or ()),
            first_fiscal_year=_first_year(first_year),
        )
        return command, lambda doc: folder.add_command(str(command.command_id), doc)

    _publish(out, key, build)


def state_new(
    slug: Slug,
    out: OutDir,
    key: KeyFile,
    entitlement: Annotated[
        list[str] | None, typer.Option(help="KEY, KEY=LIMIT or KEY=LIMIT:soft; repeat for more")
    ] = None,
    disable: Annotated[list[str] | None, typer.Option(help="entitlement key to switch off")] = None,
    drop: Annotated[list[str] | None, typer.Option(help="entitlement key to remove")] = None,
    credit: Annotated[
        list[str] | None, typer.Option(help="KEY=TOTAL, the total bought so far, for example credit.sms_parts=5000")
    ] = None,
    effective_at: Annotated[datetime | None, typer.Option(help="default: now", formats=["%Y-%m-%dT%H:%M:%S%z"])] = None,
    discard_scheduled: Discard = False,
) -> None:
    """Sign the next state of a business. The first one makes it active."""
    from hesabketab.contracts.control.v1 import EntitlementView
    from hesabketab.platform.api.control_min import StateChange

    entitlements = [_entitlement(text) for text in entitlement or ()]
    entitlements += [EntitlementView(key=name, enabled=False) for name in disable or ()]
    change = StateChange(
        entitlements=entitlements,
        dropped=frozenset(drop or ()),
        credit=dict(_number(text) for text in credit or ()),
        effective_at=effective_at,
    )
    _next_state(slug, out, key, change, discard_scheduled=discard_scheduled)


def set_status(
    slug: Slug,
    status: Annotated[Status, typer.Argument()],
    out: OutDir,
    key: KeyFile,
    reason: Annotated[str | None, typer.Option(help="short machine-readable reason, for example unpaid")] = None,
    discard_scheduled: Discard = False,
) -> None:
    """Sign a state that changes only the status."""
    from hesabketab.platform.api.control_min import StateChange

    change = StateChange(status=status, status_reason=reason)
    _next_state(slug, out, key, change, discard_scheduled=discard_scheduled)


def export_new(
    slug: Slug,
    purpose: Annotated[ExportPurpose, typer.Argument(help="why; a move or an offboarding needs `exporting` next")],
    out: OutDir,
    key: KeyFile,
    staff_id: Annotated[UUID, typer.Option("--staff-id", help="who orders it; written in the audit log")],
    recipient: Annotated[
        Path | None,
        typer.Option("--recipient", exists=True, dir_okay=False, help="public key file of the target; adds secrets"),
    ] = None,
    valid_days: Annotated[int, typer.Option(min=1, max=30, help="how long the job waits for `exporting`")] = 7,
) -> None:
    """Order the package of a business: a signed `tenant.export` command. Its id is the id of the export."""
    from datetime import timedelta
    from uuid import uuid4

    from hesabketab.contracts.control import DRAINED, TenantExportCommand
    from hesabketab.kernel.time.clock import SystemClock

    def build(folder: ControlFolder) -> tuple[ControlBody, Callable[[SignedDoc], Path]]:
        now = SystemClock().now()
        state = folder.state_at(slug, now)
        if state is None:
            fail(f"{slug} has no state in {folder.root} yet")
        command = TenantExportCommand(
            command_id=uuid4(),
            tenant_id=state.tenant_id,
            cell_id=state.placement.cell_id,
            issued_at=now,
            expires_at=now + timedelta(days=valid_days),
            purpose=purpose,
            drain=purpose in DRAINED,
            requested_by_staff_id=staff_id,
            recipient_public_key=None if recipient is None else recipient.read_text("ascii", "replace").strip(),
        )
        return command, lambda doc: folder.add_command(str(command.command_id), doc)

    _publish(out, key, build)
    if purpose in DRAINED:
        typer.echo(f"next: `hk control state set-status {slug} exporting`; the package is built after that state")


def route_build(out: OutDir, key: KeyFile) -> None:
    """Build and sign the routing snapshot again."""

    def build(_: ControlFolder) -> None:
        return None

    _publish(out, key, build)


def _next_state(slug: str, out: Path, key: Path, change: StateChange, *, discard_scheduled: bool) -> None:
    from dataclasses import replace

    from hesabketab.contracts.control.v1 import PlacementView
    from hesabketab.kernel.time.clock import SystemClock
    from hesabketab.platform.api.control_min import DesiredStateBuilder, TenantIdentity

    def build(folder: ControlFolder) -> tuple[ControlBody, Callable[[SignedDoc], Path]]:
        latest, known = folder.latest_state(slug), change
        previous = folder.state_at(slug, SystemClock().now()) if discard_scheduled else latest
        if latest is None:
            command = folder.command(slug)
            if command is None:
                fail(f"{slug} is unknown in {folder.root}; start with `hk control provision new`")
            mode = cast("Any", _MODES[command.deployment])
            placement = PlacementView(cell_id=command.cell_id, mode=mode)
            known = replace(change, identity=TenantIdentity(command.tenant_id, slug, placement))
        elif previous is None:  # خود سند نخست زمان‌دار بود و هیچ سند مؤثری نیست
            known = replace(change, identity=TenantIdentity(latest.tenant_id, slug, latest.placement))
        document = DesiredStateBuilder().next(previous, known, issued=latest.version if latest else None)
        return document, lambda doc: folder.add_state(slug, doc)

    _publish(out, key, build)


def _publish(
    out: Path, key: Path, build: Callable[[ControlFolder], tuple[ControlBody, Callable[[SignedDoc], Path]] | None]
) -> None:
    from hesabketab.contracts.control import TenantDesiredState
    from hesabketab.kernel.security.signers import FileSigner, SigningKeyError
    from hesabketab.kernel.security.signing import SigningPurpose, UntrustedDocumentError
    from hesabketab.kernel.time.clock import SystemClock
    from hesabketab.platform.api.control_min import (
        ControlDocumentError,
        ControlFolder,
        KeyedDocumentSigner,
        RoutingSnapshotBuilder,
        sign_document,
    )

    try:
        signer = KeyedDocumentSigner([FileSigner.load(key, purpose=SigningPurpose.CONTROL)])
        folder = ControlFolder(out)
        built, now = build(folder), SystemClock().now()
        document = None
        if built is not None:
            document, save = built
            typer.echo(save(sign_document(signer, document)))
        snapshot = RoutingSnapshotBuilder().next(folder.routing(), folder.route_entries(now))
        path = folder.replace_routing(sign_document(signer, snapshot))
        typer.echo(f"{path} (version {snapshot.version}, {len(snapshot.entries)} businesses)")
        if isinstance(document, TenantDesiredState) and document.effective_at > now:
            typer.echo(
                f"version {document.version} takes effect at {document.effective_at.isoformat()}; run"
                " `hk control route build` after that, so the routing snapshot follows"
            )
    except SigningKeyError as exc:
        fail(str(exc), EXIT_CONFIG)
    except ValidationError as exc:
        _invalid(exc)
    except ControlDocumentError as exc:
        fail(str(exc))
    except UntrustedDocumentError as exc:
        fail(f"a document in {out} is damaged: {exc}")
    except OSError as exc:
        fail(f"cannot write to {out}: {exc.strerror}", EXIT_CONFIG)


def _invalid(exc: ValidationError) -> NoReturn:
    """فقط نام فیلد و دلیل؛ مقدار ورودی ممکن است شمارهٔ تلفن باشد."""
    problems = exc.errors(include_input=False, include_url=False, include_context=False)
    fail("\n".join(f"{'.'.join(map(str, e['loc'])) or 'document'}: {e['msg']}" for e in problems), EXIT_CONFIG)


def _first_year(text: str | None) -> FirstFiscalYear | None:
    from hesabketab.contracts.fiscal import FirstFiscalYear

    if text is None:
        return None
    start, _, end = text.partition(":")
    return FirstFiscalYear.model_validate({"start_date": start, "end_date": end})


def _number(text: str) -> tuple[str, int]:
    name, _, number = text.partition("=")
    if not (number.isascii() and number.isdigit()):
        fail(f"{text!r} is not KEY=NUMBER", EXIT_CONFIG)
    return name, int(number)


def _entitlement(text: str) -> EntitlementView:
    from hesabketab.contracts.control.v1 import EntitlementView

    head, _, enforcement = text.partition(":")
    if enforcement not in {"", "soft", "hard"}:
        fail(f"{text!r} is not KEY, KEY=LIMIT or KEY=LIMIT:soft", EXIT_CONFIG)
    name, limit = _number(head) if "=" in head else (head, None)
    try:
        return EntitlementView(key=name, limit=limit, enforcement=cast("Any", enforcement or "hard"))
    except ValidationError as exc:
        _invalid(exc)


def _create(path: Path, content: bytes) -> None:
    with path.open("xb") as out:
        out.write(content)


def register(app: typer.Typer) -> None:
    control = group(app, "control")
    control.command("keygen")(keygen)
    state = group(control, "state")
    state.command("new")(state_new)
    state.command("set-status")(set_status)
    group(control, "route").command("build")(route_build)
    group(control, "provision").command("new")(provision_new)
    group(control, "export").command("new")(export_new)
