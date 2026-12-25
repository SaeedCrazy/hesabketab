"""UnitOfWork: یک درخواست، یک مستأجر، یک تراکنش (۰۱ §۵-۵، ۰۲ §۵.۱؛ R-TX، R-GUC).

تنها جای تنظیم زمینهٔ مستأجر در پایگاه داده است. سرویس‌ها `uow` را آرگومان نخست می‌گیرند، زمینه را از `uow.ctx` می‌خوانند و
هرگز تراکنش باز یا commit نمی‌کنند. ترتیب پایان: رویدادها، قلاب تکمیل (ردیف idempotency)، ممیزی (قفل سر زنجیره آخرین قفل
است)، `pg_notify`، COMMIT و سپس کارهای پس از COMMIT. تریگرهای deferred در COMMIT اجرا می‌شوند، پس خطای COMMIT هم مثل خطای
دستور به کد کاتالوگ نگاشت می‌شود.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from functools import lru_cache
from typing import Any
from uuid import UUID
from weakref import WeakSet

import psycopg
import structlog
from psycopg.pq import TransactionStatus
from sqlalchemy import TextClause, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import Isolation, RequestContext, TxMode, WriteScope
from hesabketab.kernel.db.audit import AuditEntry, insert_audit
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.guc import GUC_OPTION, UOW_TOKEN, check_guc, module_gucs
from hesabketab.kernel.db.outbox import WAKE_CHANNEL, PendingEvent, insert_events, pending_event
from hesabketab.kernel.db.retry import will_be_retried
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "AuditEntry",
    "NestedUnitOfWorkError",
    "UnitOfWork",
    "configure_db_router",
    "current_db_router",
    "record_audit_apart",
    "unit_of_work",
]

_DEFAULT_TIMEOUT = {
    TxMode.READ: timedelta(seconds=15),
    TxMode.WRITE: timedelta(seconds=15),
    TxMode.REPORT: timedelta(seconds=60),
}
_LOCK_TIMEOUT = "5000ms"
_UOW_STATEMENT: dict[str, Any] = {GUC_OPTION: UOW_TOKEN}
# UnicodeEncodeError: متنی با جانشین تنها که درایور نمی‌تواند به UTF-8 بفرستد
_DB_ERRORS = (DBAPIError, psycopg.Error, PoolTimeoutError, UnicodeEncodeError)
log = structlog.get_logger("hesabketab.db")

_SET_CONTEXT = """
  SELECT set_config('app.tenant_id', :tenant_id, true),
         set_config('app.user_id', :user_id, true),
         set_config('app.request_id', :request_id, true),
         set_config('app.actor_via', :actor_via, true),
         set_config('app.impersonation_session_id', :impersonation_session_id, true),
         set_config('hk.tenant_write_scope', :write_scope, true),
         set_config('app.job_lock_token', :job_lock_token, true),
         set_config('app.worker_id', :worker_id, true),
         set_config('statement_timeout', :statement_timeout, true),
         set_config('lock_timeout', :lock_timeout, true),
         set_config('app.system_role_sync', '', true)"""
_SET_ONE = text("SELECT set_config(:name, :value, true)").execution_options(**_UOW_STATEMENT)
_AUDIT_APART = WriteScope.route("core.audit.append")
_IMPERSONATION_CHECK = text("SELECT core.impersonation_check(CAST(:session_id AS uuid))")
_NOTIFY = text("SELECT pg_notify(:channel, :cell)")


@lru_cache(maxsize=8)
def _context_statement(flags: tuple[str, ...]) -> TextClause:
    """همهٔ زمینه با یک رفت‌وبرگشت. پرچم‌های ماژول‌ها خالی می‌شوند تا مقدار جاماندهٔ اتصال به تراکنش بعدی نرسد؛ `RESET ALL`
    هنگام بازگشت اتصال همین را با یک رفت‌وبرگشت بیشتر می‌داد و پشت PgBouncer به همان backend هم نمی‌رسید.
    """
    cleared = "".join(f",\n         set_config(:flag{i}, '', true)" for i in range(len(flags)))
    values = {f"flag{i}": name for i, name in enumerate(flags)}
    return text(_SET_CONTEXT + cleared).bindparams(**values).execution_options(**_UOW_STATEMENT)


class NestedUnitOfWorkError(RuntimeError):
    """در یک task فقط یک UnitOfWork باز است: تراکنش دوم با تراکنش بیرونی بن‌بست می‌سازد و اتمی بودن را می‌شکند."""


class _HkSession(Session):
    """نشستی که فقط UnitOfWork تراکنشش را آغاز می‌کند."""


@event.listens_for(_HkSession, "after_begin")
def _require_context(session: Session, transaction: object, connection: object) -> None:
    if "hk_ctx" not in session.info:
        raise RuntimeError("a transaction may start only inside unit_of_work()")


_router: DbRouter | None = None
_active_tasks: WeakSet[asyncio.Task[Any]] = WeakSet()


def configure_db_router(router: DbRouter | None) -> DbRouter | None:
    """engineهای این فرایند را به UnitOfWork می‌دهد (lifespan یا آغاز worker) و مقدار پیشین را برمی‌گرداند."""
    global _router
    previous, _router = _router, router
    return previous


def current_db_router() -> DbRouter:
    if _router is None:
        raise RuntimeError("configure_db_router() has not run in this process")
    return _router


@dataclass(slots=True)
class _Frame:
    """بافر یک سطح: تراکنش یا یک savepoint."""

    events: list[PendingEvent] = field(default_factory=list)
    audit: list[AuditEntry] = field(default_factory=list)
    callbacks: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    wake: bool = False

    def absorb(self, inner: _Frame) -> None:
        self.events += inner.events
        self.audit += inner.audit
        self.callbacks += inner.callbacks
        self.wake = self.wake or inner.wake


class UnitOfWork:
    """دستگیرهٔ تراکنش جاری. سازنده‌اش فقط `unit_of_work()` است."""

    ctx: RequestContext
    session: AsyncSession
    mode: TxMode
    writable: bool  # False: تراکنش READ ONLY است (حالت خواندن یا مستأجر غیرفعال)

    def __init__(
        self,
        ctx: RequestContext,
        session: AsyncSession,
        mode: TxMode,
        *,
        writable: bool,
        write_scope: WriteScope | None = None,
    ) -> None:
        self.ctx = ctx
        self.session = session
        self.mode = mode
        self.writable = writable
        self._scope = write_scope
        self._frames = [_Frame()]
        self._apart: list[AuditEntry] = []
        self._completion: Callable[[], Awaitable[None]] | None = None

    @property
    def tenant_id(self) -> UUID:
        if self.ctx.tenant is None:
            raise RuntimeError("this unit of work has no tenant")
        return self.ctx.tenant.tenant_id

    def record_event(
        self, event: DomainEvent, *, aggregate_type: str, aggregate_id: UUID, company_id: UUID | None = None
    ) -> None:
        """رویداد دامنه؛ فقط اگر تراکنش (و savepoint دربرگیرنده) commit شود منتشر می‌شود."""
        self._require_write("record_event")
        self._frames[-1].events.append(
            pending_event(event, aggregate_type=aggregate_type, aggregate_id=aggregate_id, company_id=company_id)
        )

    def record_audit(self, entry: AuditEntry) -> None:
        """ردیف ممیزی. موفق: همراه همین تراکنش. رد و شکست: اگر تراکنش برگردد، در تراکنش کوتاه جدا ثبت می‌شود."""
        if entry.outcome != "success" and self.ctx.tenant is not None:
            self._apart.append(entry)
            return
        self._require_write("record_audit")
        self._frames[-1].audit.append(entry)

    def run_after_commit(self, fn: Callable[[], Awaitable[None]]) -> None:
        """کار بهترین‌تلاش پس از COMMIT (بی‌اعتبارسازی کش، SSE). شکستش فقط لاگ می‌شود؛ اثر حتمی از outbox می‌رود."""
        self._frames[-1].callbacks.append(fn)

    def request_wake(self) -> None:
        """بیدار کردن worker پس از COMMIT (ثبت کار در صف). رویداد خودش این را دارد."""
        self._require_write("request_wake")
        self._frames[-1].wake = True

    def on_complete(self, fn: Callable[[], Awaitable[None]]) -> None:
        """دستور پایانی تراکنش، فقط یک بار: تکمیل ردیف idempotency یا خود کار و تحویل.

        پاسخ idempotency پیش از ممیزی نوشته می‌شود تا قفل زنجیرهٔ ممیزی آخرین قفل باشد. کار و تحویل پس از ممیزی تمام
        می‌شوند، چون در مستأجر غیرفعال حصار نوشتن فقط تا وقتی کار `running` است نوشتن را می‌پذیرد.
        """
        if self._completion is not None:
            raise RuntimeError("the unit of work already has a completion step")
        self._completion = fn

    async def set_registered_guc(self, name: str, value: str) -> None:
        """پرچم تراکنشی ماژول که در `ModuleSpec.gucs` ثبت است (مثل `hk.redenomination`)."""
        check_guc(name, value)
        await self.session.execute(_SET_ONE, {"name": name, "value": value})

    async def refuse_swallowed_error(self) -> None:
        """خطای پنهان‌شده بیرون savepoint تراکنش را در PostgreSQL باطل کرده است: COMMIT آن بی‌صدا ROLLBACK می‌شود.

        بی این بررسی، سرویس موفق برمی‌گشت، کارهای پس از commit اجرا می‌شد و هیچ چیز ذخیره نشده بود.
        """
        connection = await (await self.session.connection()).get_raw_connection()
        driver = connection.driver_connection
        if driver is not None and driver.info.transaction_status == TransactionStatus.INERROR:
            raise RuntimeError("a database error was swallowed outside uow.savepoint(); nothing can be committed")

    @asynccontextmanager
    async def savepoint(self) -> AsyncIterator[None]:
        """SAVEPOINT همراه قاب بافر: با برگشت آن، رویداد، ممیزی موفق و کار پس از commit همان قاب دور ریخته می‌شود."""
        frame = _Frame()
        self._frames.append(frame)
        try:
            async with self.session.begin_nested():
                yield
                await self.refuse_swallowed_error()
        except _DB_ERRORS as exc:
            self._pop(frame)
            raise map_db_error(exc) from exc
        except BaseException:
            self._pop(frame)
            raise
        self._pop(frame)
        self._frames[-1].absorb(frame)

    def _pop(self, frame: _Frame) -> None:
        if self._frames.pop() is not frame:
            raise RuntimeError("savepoints must close in reverse order of opening")

    def _require_write(self, what: str) -> None:
        if self.mode is not TxMode.WRITE:
            raise RuntimeError(f"{what} needs a WRITE unit of work")
        if self.ctx.tenant is None:
            raise RuntimeError(f"{what} needs a tenant")

    async def _finish(self, cell_id: str) -> None:
        frame = self._frames[0]
        if frame.events:
            causation = self._scope.event_id if self._scope else None
            await insert_events(self.session, self.ctx, frame.events, causation_id=causation)
        completes_executor = self._scope is not None and self._scope.kind in ("job", "delivery")
        if self._completion is not None and not completes_executor:
            await self._completion()
        audit = [*frame.audit, *self._apart] if self.writable else frame.audit
        if audit:
            await insert_audit(self.session, self.ctx, audit)
        if self._completion is not None and completes_executor:
            await self._completion()
        if frame.wake and not frame.events:  # رویداد خودش worker را بیدار می‌کند
            await self.session.execute(_NOTIFY, {"channel": WAKE_CHANNEL, "cell": cell_id})

    async def _run_callbacks(self) -> None:
        for fn in self._frames[0].callbacks:
            try:
                await fn()
            except Exception:  # noqa: BLE001 — COMMIT انجام شده است؛ شکست این کارها پاسخ را عوض نمی‌کند
                log.warning("after_commit_failed", callback=getattr(fn, "__qualname__", repr(fn)), exc_info=True)


def _is_read_only(ctx: RequestContext, mode: TxMode, scope: WriteScope | None) -> bool:
    if mode is not TxMode.WRITE or (ctx.impersonation is not None and ctx.impersonation.mode == "read_only"):
        return True
    status = ctx.tenant.status if ctx.tenant else None
    return status is not None and not status.writable and not (scope is not None and scope.allows(status))


def _milliseconds(limit: timedelta) -> str:
    """مقدار `statement_timeout`. صفر در PostgreSQL یعنی «بی سقف»، پس سقف زیر یک میلی‌ثانیه یک می‌شود و صفر خطاست."""
    if limit <= timedelta(0):
        raise ValueError(f"statement_timeout must be positive, not {limit}")
    return f"{math.ceil(limit / timedelta(milliseconds=1))}ms"


async def _enter(
    session: AsyncSession,
    ctx: RequestContext,
    *,
    isolation: Isolation,
    read_only: bool,
    limit: timedelta,
    scope: WriteScope | None,
) -> None:
    # SET TRANSACTION باید نخستین دستور تراکنش باشد
    await session.execute(text(f"SET TRANSACTION ISOLATION LEVEL {isolation.value}{' READ ONLY' if read_only else ''}"))
    await session.execute(
        _context_statement(module_gucs()),
        {
            "tenant_id": str(ctx.tenant.tenant_id) if ctx.tenant else "",
            "user_id": str(ctx.principal.user_id or ""),
            "request_id": ctx.request_id,
            "actor_via": ctx.actor_via,
            "impersonation_session_id": str(ctx.impersonation.session_id) if ctx.impersonation else "",
            "write_scope": scope.guc if scope else "",
            "job_lock_token": str(scope.lock_token) if scope and scope.lock_token else "",
            "worker_id": scope.worker_id if scope and scope.worker_id else "",
            "statement_timeout": _milliseconds(limit),
            "lock_timeout": _LOCK_TIMEOUT,
        },
    )
    if ctx.impersonation is not None:
        # هر تراکنش دوباره می‌سنجد: لغو رضایت همان لحظه جلسه را می‌بندد
        granted = await session.scalar(_IMPERSONATION_CHECK, {"session_id": ctx.impersonation.session_id})
        if granted == "read_only" and not read_only:
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)


@asynccontextmanager
async def _transaction(
    ctx: RequestContext,
    mode: TxMode,
    *,
    isolation: Isolation,
    limit: timedelta,
    scope: WriteScope | None,
) -> AsyncIterator[UnitOfWork]:
    router = current_db_router()
    cell_id = ctx.tenant.cell_id if ctx.tenant else router.cell_id
    read_only = _is_read_only(ctx, mode, scope)
    try:
        async with AsyncSession(
            router.engine(cell_id, mode), expire_on_commit=False, autoflush=False, sync_session_class=_HkSession
        ) as session:
            session.info["hk_ctx"] = ctx
            async with session.begin():
                await _enter(session, ctx, isolation=isolation, read_only=read_only, limit=limit, scope=scope)
                uow = UnitOfWork(ctx, session, mode, writable=not read_only, write_scope=scope)
                yield uow
                await uow.refuse_swallowed_error()
                await uow._finish(cell_id)
                await uow.refuse_swallowed_error()  # قلاب تکمیل هم کد ماژول است
    except _DB_ERRORS as exc:
        raise map_db_error(exc) from exc


@asynccontextmanager
async def unit_of_work(
    ctx: RequestContext,
    mode: TxMode,
    *,
    isolation: Isolation = Isolation.READ_COMMITTED,
    statement_timeout: timedelta | None = None,
    write_scope: WriteScope | None = None,
) -> AsyncIterator[UnitOfWork]:
    """یک تراکنش با زمینهٔ `ctx`. خروج عادی یعنی COMMIT؛ هر استثنا یا لغو یعنی ROLLBACK و اتصال پاک به استخر."""
    task = asyncio.current_task()
    if task is None:
        raise RuntimeError("unit_of_work() needs a running asyncio task")
    if task in _active_tasks:
        raise NestedUnitOfWorkError("a unit of work is already open in this task; pass `uow` to the service instead")
    _active_tasks.add(task)
    uow: UnitOfWork | None = None
    try:
        async with _transaction(
            ctx,
            mode,
            isolation=isolation,
            limit=_DEFAULT_TIMEOUT[mode] if statement_timeout is None else statement_timeout,
            scope=write_scope,
        ) as uow:
            yield uow
    except Exception as exc:
        if uow is not None and not will_be_retried(exc):
            # خطای اصلی درخواست مهم‌تر است و پنهان نمی‌شود
            await _write_apart(ctx, uow._apart)
        raise
    finally:
        _active_tasks.discard(task)
    if not uow.writable and not await _write_apart(ctx, uow._apart) and ctx.impersonation is not None:
        # کار پشتیبانی که ردش ثبت نشد پاسخی هم نمی‌گیرد (INV-IMP-05)
        raise ProblemError(ErrorCode.INTERNAL_INVARIANT)
    await uow._run_callbacks()


async def _write_apart(ctx: RequestContext, entries: Sequence[AuditEntry]) -> bool:
    """ردیف‌های رد و شکست در تراکنش جدا. شکست خودش خطا نمی‌شود، ولی لاگ آن جای ردیف گم‌شده را می‌گیرد: چه کسی، کجا، چه."""
    if not entries:
        return True
    try:
        await record_audit_apart(ctx, entries)
    except Exception as exc:  # noqa: BLE001 — هیچ شکست ممیزی خطای اصلی درخواست را عوض نمی‌کند
        support = ctx.impersonation
        log.error(
            "audit_apart_failed",
            code=exc.code.value if isinstance(exc, ProblemError) else type(exc).__name__,
            actions=[e.action for e in entries],
            outcomes=[e.outcome for e in entries],
            resource_ids=[str(e.resource_id) for e in entries if e.resource_id],
            request_id=ctx.request_id,
            tenant_id=str(ctx.tenant.tenant_id) if ctx.tenant else None,
            user_id=str(ctx.principal.user_id) if ctx.principal.user_id else None,
            impersonation_session_id=str(support.session_id) if support else None,
            act_staff_id=str(support.staff_id) if support else None,
        )
        return False
    return True


async def record_audit_apart(ctx: RequestContext, entries: Sequence[AuditEntry]) -> None:
    """ممیزی در تراکنش کوتاه خودش: رد مجوز، شکست فرمان و ردیف هر درخواست پشتیبانی.

    در کسب‌وکار `read_only` یا `suspended` حصار نوشتن تصمیم می‌گیرد: تا بازبینی دونفره ردیف `route core.audit.append` را
    به `core.tenant_write_allowlist` نیفزاید، پایگاه داده آن را رد می‌کند (برنامهٔ فاز ۱ §۴.۲، ADR 0018).

    شکست آن خطاست. فراخوانی که ردیف درخواست پشتیبانی را می‌نویسد نباید آن را بگیرد: درخواستی که ممیزی نشود پاسخ نمی‌گیرد.
    """
    writable = RequestContext(
        request_id=ctx.request_id,
        tenant=ctx.tenant,
        principal=ctx.principal,
        session_id=ctx.session_id,
        ip=ctx.ip,
        user_agent=ctx.user_agent,
    )
    async with _transaction(
        writable,
        TxMode.WRITE,
        isolation=Isolation.READ_COMMITTED,
        limit=_DEFAULT_TIMEOUT[TxMode.WRITE],
        scope=_AUDIT_APART,
    ) as uow:
        await insert_audit(uow.session, ctx, entries)
