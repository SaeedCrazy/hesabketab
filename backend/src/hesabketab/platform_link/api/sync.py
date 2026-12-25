"""`PlatformSync`: کشیدن سندهای کانال کنترل و رساندن هر کدام به سرویس خودش (۰۱ §۵-۱۱؛ INV-ARCH-11، ADR 0018).

ترتیب هر دور: keyring، نمای مسیریابی، فرمان‌ها، حالت‌ها. هیچ سند یا پرونده‌ای بقیه را نگه نمی‌دارد. سند نادرست تا خودش یا
keyring عوض نشود دوباره سنجیده نمی‌شود، ولی هر دور شمرده می‌شود تا هشدارش خاموش نماند. سند درستی که وقتش نرسیده یا پایگاه
داده جوابش را نداده، دور بعد دوباره می‌آید. تکرار هیچ سندی اثر دوباره ندارد، پس حافظهٔ این فرایند فقط برای نکردن کار
بیهوده است.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Final
from uuid import UUID

import structlog

from hesabketab.contracts.control import TenantDesiredState, TenantExportCommand, TenantProvisionCommand
from hesabketab.core.api.export import ExportService
from hesabketab.core.api.tenancy_routes import RoutingStore, SharedSnapshot
from hesabketab.core.api.tenancy_state import (
    ControlDocuments,
    ControlNotReadyError,
    DesiredStateApplier,
    NotYetEffectiveError,
    TenantProvisioningService,
    parse_signed,
)
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError
from hesabketab.platform_link.infra.control_inbox import ControlItem, ControlSource

__all__ = ["PlatformSync", "SyncReport"]

log = structlog.get_logger("hesabketab.platform_sync")
_LEAVING: Final = frozenset({"exporting", "archived"})  # پس از این‌ها دیگر هیچ فرمانی در کسب‌وکار ثبت نمی‌شود


@dataclass(slots=True)
class SyncReport:
    routing_version: int | None = None
    applied: int = 0
    provisioned: int = 0
    exports: int = 0
    waiting: int = 0
    refused: int = 0  # هر سند نادرستی که هنوز در کانال است، نه فقط آن‌ها که تازه رسیده‌اند

    def as_detail(self) -> Mapping[str, int]:
        found = {name: getattr(self, name) for name in self.__slots__}
        return {name: value for name, value in found.items() if value is not None}


class _Fate(Enum):
    SETTLED = auto()
    REFUSED = auto()
    EARLY = auto()  # سند درست است و زمانش یا وضعیت کسب‌وکار هنوز اجازه نمی‌دهد
    FAILED = auto()  # کار انجام نشد و دلیلش خود سند نیست


@dataclass(frozen=True, slots=True)
class _Verdict:
    token: str
    refused: bool
    keyring: int | None  # نسخه‌ای که رد شدن با آن سنجیده شد؛ کلید تازه می‌تواند همان سند را درست کند


@dataclass(slots=True)
class _Round:
    report: SyncReport = field(default_factory=SyncReport)
    keyring: int | None = None
    command_of: UUID | None = None  # کسب‌وکار فرمانی که همین حالا در دست است
    held: set[UUID | None] = field(default_factory=set)  # فرمان انجام‌نشده دارند؛ None: معلوم نیست مال کدام است


def _fate_of(exc: Exception) -> tuple[_Fate, str]:
    """نتیجهٔ سندی که انجام نشد و دلیلش برای لاگ. فقط دلیلی که با زمان عوض نمی‌شود سند را «رد» می‌کند."""
    match exc:
        case NotYetEffectiveError():
            return _Fate.EARLY, str(exc)
        case ControlNotReadyError():
            return _Fate.FAILED, str(exc)
        case UntrustedDocumentError():  # ساعت عقب این ماشین درست می‌شود و همین سند پذیرفته می‌شود
            return _Fate.EARLY if exc.reason is Refusal.NOT_YET_VALID else _Fate.REFUSED, exc.reason.value
        case ProblemError(code=ErrorCode.TENANT_READ_ONLY):  # با سند `active` بعدی انجام می‌شود، یا با پایان مهلتش رد
            return _Fate.EARLY, exc.code.value
        case ProblemError():
            passing = CATALOG[exc.code].retryable or CATALOG[exc.code].status >= 500  # noqa: PLR2004
            return _Fate.FAILED if passing else _Fate.REFUSED, exc.code.value
        case _:
            return _Fate.FAILED, type(exc).__name__


type _Handler = Callable[[bytes, _Round], Awaitable[None]]


@dataclass(slots=True)
class PlatformSync:
    source: ControlSource
    documents: ControlDocuments
    provisioning: TenantProvisioningService
    applier: DesiredStateApplier
    exports: ExportService = field(default_factory=ExportService)
    routing: RoutingStore | None = None  # None: dev و test مستأجر را از خود پایگاه داده می‌خوانند
    shared: SharedSnapshot | None = None
    _known: dict[str, _Verdict] = field(default_factory=dict)  # نام سند ← آخرین نتیجه‌اش

    async def pull(self) -> SyncReport:
        now = _Round(keyring=await self._keyring_version())
        keyring = await self._found("keyring.json", self.source.keyring, now)
        if keyring is not None:
            await self._settle(keyring, self._trust, now)
            now.keyring = await self._keyring_version()
        await self._route(now)
        await self._commands(now)
        await self._states(now)
        return now.report

    async def _commands(self, now: _Round) -> None:
        commands: Iterable[ControlItem] | None = await self._found("commands", self.source.commands, now)
        if commands is None:
            now.held.add(None)
        for item in commands or ():
            now.command_of = None
            if await self._settle(item, self._command, now) is _Fate.FAILED:
                now.held.add(now.command_of)

    async def _states(self, now: _Round) -> None:
        """از تازه‌ترین سند هر کسب‌وکار تا نخستین سندی که به نتیجه برسد؛ سند زمان‌دار یا نادرست جلوی پیشین را نمی‌گیرد."""
        for versions in await self._found("states", self.source.states, now) or ():
            while (item := await asyncio.to_thread(next, versions, None)) is not None:
                if await self._settle(item, self._state, now) in {_Fate.SETTLED, _Fate.FAILED}:
                    break

    async def _keyring_version(self) -> int | None:
        try:
            keyring = await asyncio.to_thread(self.documents.keyring)
        except (OSError, UntrustedDocumentError) as exc:
            log.error("control_keyring_unreadable", error=type(exc).__name__)
            return None
        return None if keyring is None else keyring.version

    async def _found[T](self, name: str, look: Callable[[], T | None], now: _Round) -> T | None:
        """نگاه کردن به یک جای کانال. پوشه یا پرونده‌ای که خوانده نمی‌شود فقط خودش را از این دور بیرون می‌گذارد."""
        try:
            return await asyncio.to_thread(look)
        except OSError as exc:
            now.report.waiting += 1
            log.error("control_source_unreadable", document=name, error=type(exc).__name__)
            return None

    async def _settle(self, item: ControlItem, handle: _Handler, now: _Round) -> _Fate:
        known, report = self._known.get(item.name), now.report
        if known is not None and known.token == item.token and (not known.refused or known.keyring == now.keyring):
            report.refused += known.refused
            return _Fate.REFUSED if known.refused else _Fate.SETTLED
        try:
            await handle(await asyncio.to_thread(self.source.read, item), now)
        except Exception as exc:  # noqa: BLE001 — هر شکستی به نتیجهٔ همین سند تبدیل می‌شود و بقیه را نگه نمی‌دارد
            return self._not_settled(item, exc, now)
        self._known[item.name] = _Verdict(item.token, refused=False, keyring=now.keyring)
        return _Fate.SETTLED

    def _not_settled(self, item: ControlItem, exc: Exception, now: _Round) -> _Fate:
        fate, reason = _fate_of(exc)
        if fate is _Fate.REFUSED:
            now.report.refused += 1
            log.error("control_document_refused", document=item.name, reason=reason)
            self._known[item.name] = _Verdict(item.token, refused=True, keyring=now.keyring)
            return fate
        now.report.waiting += 1
        if isinstance(exc, ControlNotReadyError):
            log.info("control_document_waits", document=item.name, reason=reason)
        elif fate is _Fate.EARLY:
            log.warning("control_document_waits", document=item.name, reason=reason)
        elif isinstance(exc, ProblemError):
            log.warning("control_document_failed", document=item.name, code=reason)
        else:
            # گام یک ماژول یا خواندن پرونده؛ دور بعد از همان گام ادامه می‌دهد و مستأجرهای دیگر معطل نمی‌مانند
            log.error("control_document_failed", document=item.name, error=reason, exc_info=exc)
        return fate

    async def _trust(self, raw: bytes, _: _Round) -> None:
        keyring = await asyncio.to_thread(self.documents.trust, raw)
        log.info("control_keyring", version=keyring.version)

    async def _route(self, now: _Round) -> None:
        """نما هر دور خوانده می‌شود، چون همان نسخه هم خبر است: صفحهٔ کنترل هنوز همین را می‌گوید و نما کهنه نیست."""
        if self.routing is None or (item := await self._found("routing.json", self.source.routing, now)) is None:
            return
        try:
            raw = await asyncio.to_thread(self.source.read, item)
            table, changed = await asyncio.to_thread(self.routing.accept, raw)
        except UntrustedDocumentError as exc:
            now.report.refused += 1
            log.error("control_document_refused", document=item.name, reason=exc.reason.value)
            return
        except Exception as exc:
            # پروندهٔ خوانده‌نشده یا دیسک پر نباید تعلیق یا فرمان یک کسب‌وکار را نگه دارد
            now.report.waiting += 1
            log.exception("control_document_failed", document=item.name, error=type(exc).__name__)
            return
        now.report.routing_version = table.version
        if self.shared is not None:
            await self.shared.put(table.raw)
        if changed:
            log.info("routing_snapshot", version=table.version, tenants=len(table.entries))

    async def _command(self, raw: bytes, now: _Round) -> None:
        doc = parse_signed(raw)
        if doc.format == TenantExportCommand.FORMAT:
            order = self.documents.open(doc, TenantExportCommand)
            now.command_of = order.tenant_id
            now.report.exports += await self.exports.order(order)
            return
        command = self.documents.open(doc, TenantProvisionCommand)
        now.command_of = command.tenant_id
        ack = await self.provisioning.handle(command)
        now.report.provisioned += ack.created

    async def _state(self, raw: bytes, now: _Round) -> None:
        doc = parse_signed(raw)
        if now.held:
            state = self.documents.open(doc, TenantDesiredState)
            if state.status in _LEAVING and not now.held.isdisjoint({None, state.tenant_id}):
                # سند `exporting` همراه فرمان صدور می‌آید؛ اگر پیش از آن بنشیند فرمان پشت حصار می‌ماند
                raise NotYetEffectiveError("a command for this business has not been carried out yet")
        if await self.applier.apply(doc) == "applied":
            now.report.applied += 1
