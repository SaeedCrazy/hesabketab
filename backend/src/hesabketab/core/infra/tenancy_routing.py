"""مسیریابی مستأجر از نمای امضاشدهٔ `hkroute/1` (INV-ARCH-14؛ ۰۱ §۵-۱۱، ADR 0018).

نما را زمان‌بند سلول (`platform_link`) می‌گیرد، می‌سنجد و در پروندهٔ محلی و Valkey می‌گذارد. هر فرایند API هر ۳۰ ثانیه هر دو
را می‌خواند، امضا را خودش دوباره می‌سنجد و بالاترین نسخهٔ درست را در حافظه نگه می‌دارد. پاسخ به میزبان ناشناخته فقط از همین
حافظه است؛ هیچ درخواستی به صفحهٔ کنترل نمی‌رود. نمای نادرست، کهنه‌تر، یا همان نسخه با محتوای دیگر آخرین نمای سالم را عوض
نمی‌کند.

«سالم» با keyring کنونی سنجیده می‌شود: با هر keyring تازه نمای درون حافظه هم دوباره سنجیده می‌شود، وگرنه نمایی که با کلید
لورفته ساخته شده تا راه‌اندازی دوبارهٔ فرایند می‌ماند. بالاترین نسخهٔ پذیرفته‌شده در پروندهٔ جدایی هم هست تا خراب شدن خود نما
راه نمای کهنه را باز نکند.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Final, Self, override

import structlog
import valkey.asyncio as valkey
from fastapi import FastAPI
from valkey.exceptions import ValkeyError

from hesabketab.contracts.control import RoutingSnapshot, SignedDoc
from hesabketab.core.infra.tenancy_documents import ControlDocuments, parse_signed
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.db.engine import LOCAL_CELL
from hesabketab.kernel.http.tenancy import ReportsRouting, RoutingHealth, TenantRouter, slug_of, tenant_router
from hesabketab.kernel.security._files import exclusive, replace_file
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError, strict_json
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["MAX_AGE", "RoutingStore", "RoutingTable", "SharedSnapshot", "SignedTenantRouter", "routing_lifespan"]

MAX_AGE: Final = timedelta(minutes=10)
REFRESH_S: Final = 30.0
SNAPSHOT_KEY: Final = "routing:snapshot"
_MAX_BYTES: Final = 64 * 1024 * 1024
_TIMEOUT_S: Final = 2.0
_JUMP: Final = 1_000_000  # هر تغییر صفحهٔ کنترل یک نسخه است؛ سلولی که سال‌ها قطع بوده هم به این جهش نمی‌رسد
log = structlog.get_logger("hesabketab.routing")


@dataclass(frozen=True, slots=True)
class RoutingTable:
    """یک نمای راستی‌آزمایی‌شده، فقط با ردیف‌های همین سلول."""

    version: int
    sha256: str
    kid: str
    generated_at: datetime
    entries: Mapping[str, TenantRef]
    raw: bytes = field(repr=False)

    @classmethod
    def verify(cls, raw: bytes, documents: ControlDocuments, cell_id: str) -> Self:
        if len(raw) > _MAX_BYTES:
            raise UntrustedDocumentError(Refusal.MALFORMED, "the routing snapshot is too large")
        doc: SignedDoc = parse_signed(raw)
        snapshot = documents.open(doc, RoutingSnapshot)
        entries = {
            slug: TenantRef(entry.tenant_id, slug, cell_id, TenantStatus(entry.status))
            for slug, entry in snapshot.entries.items()
            if entry.cell_id == cell_id
        }
        return cls(snapshot.version, doc.sha256, doc.kid, snapshot.generated_at, entries, raw)

    def replaces(self, current: RoutingTable | None) -> bool:
        """فقط نسخهٔ بالاتر؛ همان نسخه با محتوای دیگر دستکاری یا اشتباه صفحهٔ کنترل است و خطاست."""
        if current is None or self.version > current.version:
            return True
        if self.version == current.version and self.sha256 != current.sha256:
            raise UntrustedDocumentError(
                Refusal.ROLLBACK, f"routing version {self.version} is known with other content"
            )
        return False


class SharedSnapshot:
    """همان نما در Valkey. نبودش یا قطعی Valkey بی‌اثر است: هر ماشین پروندهٔ خودش را دارد."""

    def __init__(self, url: str) -> None:
        self._client = valkey.Valkey.from_url(
            url, socket_timeout=_TIMEOUT_S, socket_connect_timeout=_TIMEOUT_S, protocol=3
        )

    async def get(self) -> bytes | None:
        try:
            value = await self._client.get(SNAPSHOT_KEY)
        except (ValkeyError, OSError, TimeoutError) as exc:
            log.warning("routing_snapshot_unavailable", error=type(exc).__name__)
            return None
        return value if isinstance(value, bytes) else None

    async def put(self, raw: bytes) -> None:
        """کلید پس از `MAX_AGE` می‌رود: بودنش یعنی زمان‌بند همین تازگی همین نسخه را از صفحهٔ کنترل گرفته است."""
        try:
            await self._client.set(SNAPSHOT_KEY, raw, ex=MAX_AGE)
        except (ValkeyError, OSError, TimeoutError) as exc:
            log.warning("routing_snapshot_not_shared", error=type(exc).__name__)

    async def drop(self) -> None:
        try:
            await self._client.delete(SNAPSHOT_KEY)
        except (ValkeyError, OSError, TimeoutError) as exc:
            log.warning("routing_snapshot_not_dropped", error=type(exc).__name__)

    async def aclose(self) -> None:
        await self._client.aclose()


class RoutingStore:
    """پروندهٔ محلی آخرین نمای پذیرفته‌شده. زمان تغییر پرونده آخرین باری است که همین نسخه تأیید شد.

    کنارش `<نام>.floor` است: بالاترین نسخهٔ پذیرفته‌شده با هر کلید. کلید باطل‌شده در آن به حساب نمی‌آید تا نسخهٔ ساختگی یک
    کلید لورفته جلوی نماهای درست بعدی را نگیرد."""

    def __init__(self, path: Path, documents: ControlDocuments, *, cell_id: str) -> None:
        self._path = path
        self._floor = path.with_name(path.name + ".floor")
        self._documents = documents
        self._cell_id = cell_id

    def keyring_version(self) -> int | None:
        keyring = self._documents.keyring()
        return None if keyring is None else keyring.version

    def verify(self, raw: bytes) -> RoutingTable:
        return RoutingTable.verify(raw, self._documents, self._cell_id)

    def examine(self, raw: bytes) -> RoutingTable:
        """`verify` به‌علاوهٔ اینکه این ماشین نمای تازه‌تری را پیش‌تر نپذیرفته باشد."""
        table = self.verify(raw)
        self._not_below_floor(table)
        return table

    def read(self) -> tuple[bytes, datetime] | None:
        try:
            with self._path.open("rb") as file:
                confirmed = datetime.fromtimestamp(os.fstat(file.fileno()).st_mtime, tz=UTC)
                return file.read(_MAX_BYTES + 1), confirmed
        except FileNotFoundError:
            return None

    def accept(self, raw: bytes) -> tuple[RoutingTable, bool]:
        """نمای رسیده را می‌سنجد و اگر تازه‌تر است می‌نشاند؛ (نمای جاری، عوض شد؟). نسخهٔ کمتر بی‌صدا کنار می‌رود."""
        table = self.verify(raw)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(self._path):
            current = self._current()
            if table.replaces(current):
                self._not_below_floor(table)
                replace_file(self._path, raw)
                self._raise_floor(table)
                return table, True
            if current is not None and current.version == table.version:
                os.utime(self._path)
                self._raise_floor(current)
            return current or table, False

    def forget(self) -> None:
        """فقط به دستور اپراتور، وقتی صفحهٔ کنترل خودش از نسخهٔ یک آغاز کرده است."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(self._path):
            self._path.unlink(missing_ok=True)
            self._floor.unlink(missing_ok=True)

    def _current(self) -> RoutingTable | None:
        saved = self.read()
        if saved is None:
            return None
        try:
            return self.verify(saved[0])
        except UntrustedDocumentError as exc:
            log.error("routing_file_refused", reason=exc.reason.value)  # پروندهٔ خراب جلوی نمای درست را نمی‌گیرد
            return None

    # ---------------------------------------------------------------- کف نسخه

    def _not_below_floor(self, table: RoutingTable) -> None:
        version, digest = max(self._accepted().values(), default=(0, ""))
        if table.version < version:
            raise UntrustedDocumentError(
                Refusal.ROLLBACK, f"routing version {table.version} is older than the accepted version {version}"
            )
        if table.version == version and table.sha256 != digest:
            raise UntrustedDocumentError(Refusal.ROLLBACK, f"routing version {version} is known with other content")
        if version and table.version - version > _JUMP:
            log.error("routing_version_jump", version=table.version, previous=version, kid=table.kid)

    def _raise_floor(self, table: RoutingTable) -> None:
        accepted = self._accepted()
        if accepted.get(table.kid, (0, ""))[0] < table.version:
            replace_file(self._floor, json.dumps(accepted | {table.kid: (table.version, table.sha256)}).encode())

    def _accepted(self) -> dict[str, tuple[int, str]]:
        """کلید ← (بالاترین نسخه، درهم‌ساز آن)، بی کلیدهای باطل‌شده."""
        try:
            saved = strict_json(self._floor.read_bytes())
            accepted = {str(kid): (int(version), str(digest)) for kid, (version, digest) in saved.items()}
        except FileNotFoundError:
            return {}
        except (UntrustedDocumentError, AttributeError, TypeError, ValueError) as exc:
            log.error("routing_floor_unreadable", error=type(exc).__name__)
            return {}
        keyring = self._documents.keyring()
        revoked = keyring.revoked if keyring is not None else frozenset()
        return {kid: known for kid, known in accepted.items() if kid not in revoked}


class SignedTenantRouter(TenantRouter, ReportsRouting):
    """درگاه `tenant_router` محصول. تا `configure` نشود هیچ میزبانی را نمی‌شناسد."""

    def __init__(self) -> None:
        self._table: RoutingTable | None = None
        self._confirmed_at: datetime | None = None
        self._app_domain = ""
        self._store: RoutingStore | None = None
        self._shared: SharedSnapshot | None = None
        self._clock: Clock = SystemClock()
        self._watched = True
        self._seen: dict[str, bytes] = {}  # منبع ← درهم‌ساز آخرین بایت‌های سنجیده؛ نمای بی‌تغییر دوباره سنجیده نمی‌شود
        self._keyring: int | None = None  # نسخه‌ای که نمای حافظه و `_seen` با آن سنجیده شده‌اند

    def configure(
        self,
        store: RoutingStore,
        *,
        app_domain: str,
        shared: SharedSnapshot | None = None,
        watched: bool = True,
        clock: Clock | None = None,
    ) -> None:
        """`watched=False`: نصب On-prem نما را با پروندهٔ مجوز می‌گیرد و کهنه شدنش خبری از قطعی نیست."""
        self._store, self._app_domain, self._shared = store, app_domain, shared
        self._watched, self._clock = watched, clock or SystemClock()

    @override
    async def by_host(self, host: str) -> TenantRef | None:
        slug = slug_of(host, self._app_domain) if self._app_domain else None
        return self._table.entries.get(slug) if slug is not None and self._table is not None else None

    @override
    def routing_health(self) -> RoutingHealth:
        if self._table is None:
            return RoutingHealth("missing", None)
        return RoutingHealth("stale" if self._is_stale() else "ok", self._table.version)

    def _is_stale(self) -> bool:
        confirmed = self._confirmed_at
        return self._watched and confirmed is not None and self._clock.now() - confirmed > MAX_AGE

    async def refresh(self) -> None:
        """یک دور خواندن همهٔ منبع‌ها. خطای یک منبع دیگری را نگه نمی‌دارد و هیچ خطایی بالا نمی‌رود."""
        if self._store is None:
            raise RuntimeError("the tenant router is not configured")
        await self._recheck(self._store)
        saved = await asyncio.to_thread(self._store.read)
        if saved is not None:
            await self._offer("file", saved[0], confirmed_at=saved[1])
        shared = await self._shared.get() if self._shared is not None else None
        if shared is not None and await self._offer("valkey", shared, confirmed_at=self._clock.now()):
            await self._keep(shared)
        if self._table is None:
            log.error("routing_snapshot_missing")
        elif self._is_stale():
            log.warning("routing_snapshot_stale", version=self._table.version, confirmed_at=str(self._confirmed_at))

    async def _recheck(self, store: RoutingStore) -> None:
        """keyring تازه: همهٔ داوری‌ها از نو. نمایی که دیگر پذیرفته نیست کنار می‌رود و منبع‌ها نمای درست را می‌آورند؛ اگر
        keyring خوانده نشود آخرین نما می‌ماند، چون چیزی علیه آن معلوم نشده است."""
        try:
            keyring = await asyncio.to_thread(store.keyring_version)
        except (OSError, UntrustedDocumentError) as exc:
            log.error("routing_keyring_unreadable", error=type(exc).__name__)
            return
        if keyring == self._keyring:
            return
        if keyring is not None and self._table is not None:
            try:
                await asyncio.to_thread(store.verify, self._table.raw)
            except UntrustedDocumentError as exc:
                log.error("routing_snapshot_dropped", version=self._table.version, reason=exc.reason.value)
                self._table = self._confirmed_at = None
        self._seen.clear()
        self._keyring = keyring

    async def _offer(self, source: str, raw: bytes, *, confirmed_at: datetime) -> bool:
        """نمای منبع را اگر تازه‌تر است می‌گذارد؛ True یعنی عوض شد."""
        store = self._store
        digest = await asyncio.to_thread(lambda: sha256(raw).digest())
        if store is None or self._seen.get(source) == digest:
            if store is not None and self._table is not None and self._table.raw == raw:
                self._confirm(confirmed_at)
            return False
        try:
            # Valkey را هر ماشینی می‌نویسد، پس نمای کهنه از آن پذیرفته نیست؛ پروندهٔ همین ماشین خودش از کف نسخه گذشته است
            table = await asyncio.to_thread(store.verify if source == "file" else store.examine, raw)
            changed = table.replaces(self._table)
        except UntrustedDocumentError as exc:
            log.error("routing_snapshot_refused", source=source, reason=exc.reason.value)
            if exc.reason is not Refusal.NOT_YET_VALID:  # دلیل‌های دیگر فقط با keyring تازه عوض می‌شوند
                self._seen[source] = digest
            return False
        self._seen[source] = digest
        if changed:
            self._table, self._confirmed_at = table, None
            log.info("routing_snapshot", source=source, version=table.version, tenants=len(table.entries))
        if self._table is not None and self._table.version == table.version:
            self._confirm(max(confirmed_at, table.generated_at))
        return changed

    def _confirm(self, at: datetime) -> None:
        self._confirmed_at = at if self._confirmed_at is None else max(self._confirmed_at, at)

    async def _keep(self, raw: bytes) -> None:
        """نمای رسیده از Valkey روی دیسک هم می‌ماند تا راه‌اندازی دوباره بی Valkey هم کار کند."""
        if self._store is None:
            return
        try:
            await asyncio.to_thread(self._store.accept, raw)
        except (OSError, UntrustedDocumentError) as exc:
            log.warning("routing_snapshot_not_saved", error=type(exc).__name__)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(REFRESH_S)
            try:
                await self.refresh()
            except Exception:
                log.exception("routing_refresh_failed")


@asynccontextmanager
async def routing_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """lifespan روتر tenancy. وقتی برنامه مسیریاب صریح دارد (dev، test) کاری نمی‌کند."""
    settings: Settings = app.state.hk_settings
    router = tenant_router.bound()
    path = settings.routing_file
    if app.state.hk_http.tenant_router is not None or path is None or not isinstance(router, SignedTenantRouter):
        yield
        return
    if settings.public.app_domain is None:
        raise RuntimeError("HK_PUBLIC__APP_DOMAIN is required: tenants are found by their host name")
    store = RoutingStore(path, ControlDocuments.from_settings(settings), cell_id=settings.cell_id or LOCAL_CELL)
    shared = SharedSnapshot(settings.valkey_url.resolve()) if settings.valkey_url is not None else None
    watched = settings.deployment not in {"onprem", "edge"}
    router.configure(store, app_domain=settings.public.app_domain, shared=shared, watched=watched)
    await router.refresh()
    task = asyncio.create_task(router.run(), name="routing-refresh")
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if shared is not None:
            await shared.aclose()
