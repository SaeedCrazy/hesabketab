"""درون‌ریزی بستهٔ `.hkx` (۰۲ §۵.۱۵، R-IMPORT؛ ADR 0018). فقط ابزار نگهداری (`hk hkx`)؛ API و worker این راه را ندارند.

گذر نخست هیچ پایگاه داده‌ای نمی‌خواهد: امضا، سپس manifest، سپس hash، اندازه و شمار همهٔ پرونده‌ها. گذر دوم یک تراکنش است؛
مستأجر، همهٔ ردیف‌ها، قلاب ماژول‌ها، جمع‌های کنترلی و `core.import_verify` یا همه با هم می‌مانند یا هیچ‌کدام. مستأجر یا شخص
موجود هرگز بازنویسی نمی‌شود.

بسته باید از همان نسخهٔ ساختار پایگاه داده باشد. تبدیل ردیف قدیمی وقتی می‌آید که نخستین نسخهٔ شکل‌عوض‌کن بیاید.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import IO, Any, Final, Self
from uuid import UUID

import structlog
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from hesabketab.core.api.export_hooks import ExportHook, HookFile, HookInput, ImportContext, ImportReport
from hesabketab.core.domain.hkx import (
    ATTACHED_ROOT,
    FILE_INDEX,
    MAX_FILES,
    SECRETS,
    ExportManifest,
    HkxError,
    HookInfo,
    LineDecoder,
    SecretBox,
    TableInfo,
    attached_file,
    hook_file,
    schema_revision,
    table_file,
)
from hesabketab.core.infra.export import CatalogTable
from hesabketab.core.infra.export_import import ImportWriter
from hesabketab.kernel.canonical import json_ready
from hesabketab.kernel.db.maintenance import replica_transaction
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.installed import InstalledModules, installed_modules
from hesabketab.kernel.security.hksb import HksbArchive, HksbFile, HksbKind, HksbLimits
from hesabketab.kernel.security.signing import Keyring
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["HkxError", "HkxImporter", "HkxPackage", "ImportResult"]

log = structlog.get_logger(__name__)

_CONTROL_ENTRIES: Final = 10_000  # جدول‌ها، قلاب‌ها، manifest؛ کنار پیوست‌ها
_MAX_SECRETS: Final = 256 << 20
DEFAULT_MAX_BYTES: Final = 200 << 30


class HkxPackage:
    """یک بسته پس از راستی‌آزمایی کامل. خواندن هر پرونده بعداً هم دوباره با همان hash سنجیده می‌شود."""

    def __init__(
        self,
        source: IO[bytes],
        keyring: Keyring,
        *,
        clock: Clock | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        limits = HksbLimits(entries=MAX_FILES + _CONTROL_ENTRIES, total_bytes=max_bytes)
        self._archive = HksbArchive(source, keyring, kind=HksbKind.EXPORT, limits=limits, clock=clock)
        try:
            self.manifest = ExportManifest.model_validate_json(json.dumps(dict(self._archive.manifest)))
        except ValidationError as exc:
            places = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors(include_input=False)})
            raise HkxError(f"the manifest is not of a form this version knows: {', '.join(places[:5])}") from None
        self.attached = self._check_layout()
        for path in self._archive.files:
            for _ in self._archive.stream(path):
                pass
        for name, info in self._listed().items():
            for _ in self._decoded(name, info):
                pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._archive.__exit__(*exc)

    @property
    def raw_manifest(self) -> Mapping[str, Any]:
        return self._archive.manifest

    @property
    def manifest_sha256(self) -> bytes:
        return self._archive.manifest_sha256

    @property
    def kid(self) -> str:
        return self._archive.signer.kid

    def lines(self, info: TableInfo | HookInfo) -> Iterator[str]:
        if info.file is not None:
            for line in self._decoded(info.file, info):
                yield line.decode()

    async def read(self, path: str) -> AsyncIterator[bytes]:
        for chunk in self._archive.stream(path):
            yield chunk

    def secrets(self, private: X25519PrivateKey) -> dict[str, list[Mapping[str, Any]]]:
        info = self.manifest.secrets
        if info is None:
            raise HkxError("this package has no secrets; run the command without a recipient key")
        if info.bytes > _MAX_SECRETS:
            raise HkxError(f"the secrets take more than {_MAX_SECRETS} bytes")
        box = SecretBox.open_with(private, info, self.manifest.export_id)
        opened = b"".join(box.open(self._archive.stream(SECRETS)))
        lines = opened.splitlines()
        if (len(lines), len(opened)) != (info.rows, info.bytes):
            raise HkxError("the secrets are not as many as the manifest says")
        by_hook: dict[str, list[Mapping[str, Any]]] = {}
        for line in lines:
            entry = json.loads(line)
            by_hook.setdefault(entry["hook"], []).append(entry["secret"])
        return by_hook

    def _decoded(self, path: str, info: TableInfo | HookInfo) -> Iterator[bytes]:
        return LineDecoder(path, rows=info.rows, size=info.bytes).lines(self._archive.stream(path))

    def _listed(self) -> dict[str, TableInfo | HookInfo]:
        """پرونده‌های ردیف‌دار. نام پرونده از نام جدول یا قلاب ساخته می‌شود و هیچ نام دیگری پذیرفته نیست."""
        found: dict[str, TableInfo | HookInfo] = {}
        entries: list[tuple[str, TableInfo | HookInfo]] = [(table_file(t.name), t) for t in self.manifest.tables]
        entries.extend((hook_file(h.name), h) for h in self.manifest.hooks)
        for path, info in entries:
            if path in found:
                raise HkxError(f"{path} is listed twice")
            if (info.file, bool(info.rows)) not in {(path, True), (None, False)}:
                raise HkxError(f"{path}: the manifest names another file or a wrong count")
            if info.file is not None:
                found[path] = info
        return found

    def _check_layout(self) -> dict[str, dict[str, HksbFile]]:
        """هر پروندهٔ بسته صاحبی در manifest دارد و هیچ‌کدام کم یا زیاد نیست."""
        expected = set(self._listed())
        if self.manifest.file_index is not None:
            expected.add(FILE_INDEX)
        if self.manifest.secrets is not None:
            expected.add(SECRETS)
        own = {info.name: attached_file(info.name, "") for info in self.manifest.hooks}
        attached: dict[str, dict[str, HksbFile]] = {info.name: {} for info in self.manifest.hooks}
        for path, file in self._archive.files.items():
            if not path.startswith(ATTACHED_ROOT) or path == FILE_INDEX:
                if path not in expected:
                    raise HkxError(f"{path} belongs to no table and no hook")
                expected.discard(path)
                continue
            # پیشوند دقیق‌تر برنده است؛ پیوست‌های عادی مستقیم زیر `files/` هستند
            owner = max((n for n, root in own.items() if path.startswith(root)), key=lambda n: len(own[n]), default="")
            name = path.removeprefix(own.get(owner, ""))
            if not owner or "/" in name:
                raise HkxError(f"{path} belongs to no hook")
            attached[owner][name] = file
        if expected:
            raise HkxError(f"{min(expected)} is missing from the package")
        for info in self.manifest.hooks:
            files = attached[info.name].values()
            if (len(files), sum(f.size for f in files)) != (info.files, info.file_bytes):
                raise HkxError(f"{info.name}: the package has {len(files)} files, the manifest says {info.files}")
        return attached


@dataclass(frozen=True, slots=True)
class ImportResult:
    import_id: UUID
    tenant_id: UUID
    slug: str
    report: ImportReport
    secrets_restored: bool
    committed: bool


class _CheckedOnlyError(Exception):
    """پایان اجرای آزمایشی: همه‌چیز درست بود و هیچ چیزی نمی‌ماند."""


@dataclass(slots=True)
class _Progress:
    undo: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    complete: bool = False  # بدنهٔ تراکنش تمام شده و فقط COMMIT مانده است


class HkxImporter:
    def __init__(self, dsn: str, *, clock: Clock | None = None, modules: InstalledModules | None = None) -> None:
        self._dsn = dsn
        self._clock = clock or SystemClock()
        self._modules = modules or installed_modules()

    async def import_(
        self,
        package: HkxPackage,
        *,
        check: bool = False,
        unseal_with: X25519PrivateKey | None = None,
        staff_id: UUID | None = None,
    ) -> ImportResult:
        """`check=True` همهٔ مرحله‌ها را روی پایگاه دادهٔ واقعی اجرا و سپس برمی‌گرداند.

        مستأجر در مقصد `provisioning` می‌ماند تا سند امضاشدهٔ حالت مطلوب برسد (`hk tenant apply-state`).
        """
        manifest = package.manifest
        secrets = package.secrets(unseal_with) if unseal_with is not None else None
        import_id = uuid7()
        context = ImportContext(import_id, manifest.tenant.id, package.raw_manifest, manifest.purpose, check)
        progress = _Progress()
        started = self._clock.now()
        report = ImportReport()
        try:
            async with replica_transaction(
                self._dsn, tenant_id=manifest.tenant.id, request_id=f"import-{import_id}"
            ) as conn:
                writer = ImportWriter(conn, manifest.tenant.id)
                report = await self._run(writer, package, context, secrets, progress)
                details = {
                    "rows": sum(report.rows.values()),
                    "files": report.files,
                    "secrets": secrets is not None,
                    "conflicts": [{"code": c.code, "subject": str(c.subject)} for c in report.conflicts],
                    "control_totals": sorted(manifest.control_totals),
                }
                await writer.add_import(
                    {
                        "id": import_id,
                        "source_export_id": manifest.export_id,
                        "source_deployment": manifest.source.deployment,
                        "mode": "new_tenant",
                        "manifest": json_ready(package.raw_manifest),
                        "manifest_sha256": package.manifest_sha256,
                        "signing_key_id": package.kid,
                        "signature_verified_at": started,
                        "status": "completed",
                        "verification": details,
                        "performed_by_staff_id": staff_id,
                        "started_at": started,
                        "completed_at": self._clock.now(),
                    }
                )
                if check:
                    raise _CheckedOnlyError
                progress.complete = True
        except _CheckedOnlyError:
            pass
        except BaseException as exc:
            await self._cleanup(progress)
            if isinstance(exc, DBAPIError):
                state = getattr(exc.orig, "sqlstate", None)
                message = str(exc.orig).partition("\n")[0] if state == "P0001" else f"SQLSTATE {state}"
                if progress.complete:
                    message += "; the outcome is unknown, look at `hk tenant status` before you repeat the command"
                raise HkxError(f"the database refused the import: {message}") from None
            if isinstance(exc, KeyError | TypeError | ValueError | AttributeError) and not isinstance(exc, HkxError):
                raise HkxError(f"the package has a row of a wrong form ({type(exc).__name__})") from exc
            raise
        return ImportResult(
            import_id, manifest.tenant.id, manifest.tenant.slug, report, secrets is not None, committed=not check
        )

    async def _cleanup(self, progress: _Progress) -> None:
        if progress.complete:
            return  # COMMIT شاید انجام شده باشد؛ شیء بی‌صاحب بی‌ضرر است ولی پیوست گم‌شده نه
        for action in reversed(progress.undo):
            try:
                await action()
            except Exception as exc:  # noqa: BLE001 — یک شیء پاک‌نشده نباید دلیل اصلی شکست را بپوشاند
                log.warning("import_cleanup_failed", reason=type(exc).__name__)

    async def _run(
        self,
        writer: ImportWriter,
        package: HkxPackage,
        context: ImportContext,
        secrets: Mapping[str, Sequence[Mapping[str, Any]]] | None,
        progress: _Progress,
    ) -> ImportReport:
        manifest = package.manifest
        target = await writer.facts()
        if (source := schema_revision(manifest)) != target.schema_head:
            raise HkxError(
                f"the package has database structure {source} and this installation has {target.schema_head};"
                " bring both to the same version of the program and export again"
            )
        if reason := await writer.taken(manifest.tenant.slug):
            raise HkxError(reason)
        await writer.add_tenant(
            {
                "slug": manifest.tenant.slug,
                "display_name": manifest.tenant.display_name,
                "deployment": _deployment(target.profile, manifest.source.deployment),
                "locale": manifest.tenant.locale,
                "timezone": manifest.tenant.timezone,
            }
        )
        catalog = await writer.catalog()
        _match(manifest, catalog)
        report = ImportReport()
        for info in sorted(manifest.tables, key=lambda t: (t.order, t.name)):
            columns = [column.name for column in info.columns]
            count = await writer.insert(
                catalog[info.name], package.lines(info), columns=columns, withheld=info.withheld
            )
            report = report.plus(ImportReport({info.name: count}))
        for hook, input_ in self._inputs(package, secrets, progress):
            report = report.plus(await hook.import_(writer.conn, context, input_))
        for spec in self._modules:
            if spec.import_hook is not None:
                await self._modules.resolve(spec.import_hook)().verify(writer.conn, context)
        await self._check_totals(writer, manifest)
        if findings := await writer.verify():
            first = "; ".join(f"{f.object}: {f.problem}" for f in findings[:10])
            raise HkxError(f"{len(findings)} problems after the import: {first}")
        return report

    def _inputs(
        self,
        package: HkxPackage,
        secrets: Mapping[str, Sequence[Mapping[str, Any]]] | None,
        progress: _Progress,
    ) -> Iterator[tuple[ExportHook, HookInput]]:
        hooks: dict[str, ExportHook] = {}
        for spec in self._modules:
            for ref in spec.export_hooks:
                hook = self._modules.resolve(ref)()
                hooks[hook.name] = hook
        infos = {info.name: info for info in package.manifest.hooks}
        if unknown := sorted((infos.keys() | (secrets or {}).keys()) - hooks.keys()):
            raise HkxError(f"this version does not know the part {unknown[0]} of the package")
        for name, hook in hooks.items():
            yield hook, _input(package, infos.get(name), name, secrets, progress)

    async def _check_totals(self, writer: ImportWriter, manifest: ExportManifest) -> None:
        totals = [self._modules.resolve(ref)() for spec in self._modules for ref in spec.control_totals]
        known = {total.key for total in totals}
        if odd := sorted(known ^ manifest.control_totals.keys()):
            raise HkxError(f"the control total {odd[0]} is not known to both sides")
        for total in totals:
            here = json_ready(await total.compute(writer.conn, manifest.tenant.id))
            if here != manifest.control_totals[total.key]:
                raise HkxError(f"the control total {total.key} differs from the source")


def _input(
    package: HkxPackage,
    info: HookInfo | None,
    name: str,
    secrets: Mapping[str, Sequence[Mapping[str, Any]]] | None,
    progress: _Progress,
) -> HookInput:
    files = {n: HookFile(n, f.size, f.sha256) for n, f in package.attached.get(name, {}).items()}
    return HookInput(
        lines=lambda: package.lines(info) if info is not None else iter(()),
        files=files,
        read=lambda file: package.read(attached_file(name, file)),
        secrets=None if secrets is None else secrets.get(name, ()),
        undo=progress.undo.append,
    )


def _deployment(profile: str, source: str) -> str:
    """نوع نصب مقصد؛ آنچه بسته دربارهٔ مبدأ می‌گوید این‌جا فقط در محیط آزمون و میان دو نصب ابری معنا دارد."""
    if profile in {"onprem", "edge"}:
        return "onprem"
    return "saas_shared" if profile == "saas" and source == "onprem" else source


def _match(manifest: ExportManifest, catalog: Mapping[str, CatalogTable]) -> None:
    """نسخهٔ ساختار یکی است، پس هر تفاوتی یعنی بسته را برنامهٔ دیگری ساخته یا کسی به پایگاه داده دست زده است."""
    here = {name: table for name, table in catalog.items() if table.mode == "rows"}
    there = {info.name: info for info in manifest.tables}
    if odd := sorted(here.keys() ^ there.keys()):
        raise HkxError(f"the table {odd[0]} is not on both sides")
    for name, info in there.items():
        table = here[name]
        if [(c.name, c.type) for c in info.columns] != [(c.name, c.type) for c in table.stored]:
            raise HkxError(f"{name}: the columns differ from this database")
        if unknown := sorted(set(info.withheld) - set(table.secret_columns)):
            raise HkxError(f"{name}: {unknown[0]} is not a secret column here")
