"""`hk worker`: اجرای کارها و رساندن رویدادها؛ در نصب کوچک همراه زمان‌بند (۰۱ §۵-۵، §۵-۶، §۵-۷)."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import secrets
import signal
import socket
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Any

import structlog
import typer

from hesabketab.cli._base import EXIT_CONFIG, fail, load_settings
from hesabketab.kernel.modules import ModuleSpec, Plane, Role

if TYPE_CHECKING:
    from hesabketab.kernel.db.engine import DbRouter
    from hesabketab.kernel.jobs.store import JobStore
    from hesabketab.kernel.jobs.system_tasks import SystemTask
    from hesabketab.kernel.jobs.wake import Wake
    from hesabketab.kernel.settings import Settings
    from hesabketab.kernel.sse import SseHub

__all__ = ["WorkerOptions", "register", "run_process", "start"]

log = structlog.get_logger("hesabketab.ops")


@dataclass(frozen=True, slots=True)
class WorkerOptions:
    queues: tuple[str, ...]
    concurrency: int = 10
    heavy_cap: int = 4
    grace: timedelta = timedelta(seconds=20)


def _worker_id() -> str:
    """نام یکتای همین فرایند. اجرای دوبارهٔ همان کانتینر (همان میزبان و pid) نباید lease فرایند مرده را مال خود بداند."""
    return f"{socket.gethostname()[:40]}-{os.getpid()}-{secrets.token_hex(4)}"


async def run_process(settings: Settings, role: Role, *, worker: WorkerOptions | None, scheduler: bool) -> None:
    """بخش‌های خواسته‌شده را تا SIGTERM یا SIGINT اجرا می‌کند.

    با سیگنال هیچ کار تازه‌ای برداشته نمی‌شود و کارهای در جریان مهلت پایان دارند. اگر بخشی خراب شود بقیه هم به همان شکل
    بسته می‌شوند و فرایند با خطا تمام می‌شود تا ناظر آن را دوباره بالا بیاورد.
    """
    from hesabketab.app import modules_for
    from hesabketab.core.api import configure_services, open_services
    from hesabketab.kernel.db.engine import DbRouter
    from hesabketab.kernel.db.uow import configure_db_router
    from hesabketab.kernel.jobs.scheduler import Scheduler
    from hesabketab.kernel.jobs.store import JobStore
    from hesabketab.kernel.jobs.wake import Wake, listen
    from hesabketab.kernel.sse import configure_sse_hub, sse_hub_of
    from hesabketab.registry import wire

    db = settings.database
    if worker is not None:  # هر کار، هر تحویل و کارهای جانبی یک اتصال؛ وگرنه کار منتظر استخر می‌ماند و ناموفق می‌شود
        settings = _with_pool(settings, worker.concurrency + _RELAY_CONNECTIONS)
    modules = modules_for(Plane.DATA, role)
    wire(modules)
    # کار پیامک، ایمیل، پیوست و webhook؛ workerِ نصب واقعی بی سرویس‌دهندهٔ پیامک همین‌جا بالا نمی‌آید. زمان‌بند پیامک
    # نمی‌فرستد (ماژول `integrations` را ندارد) ولی اعتبار تازهٔ حالت مطلوب را می‌سنجد و پیام‌های مانده را آزاد می‌کند
    outer = configure_services(open_services(settings))
    router = DbRouter(settings)
    previous = configure_db_router(router)
    stop, wake, worker_id = asyncio.Event(), Wake(), _worker_id()

    def shut_down() -> None:
        stop.set()
        wake.notify()

    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, shut_down)
    # از این‌جا به بعد SIGTERM آرام است؛ پیش از آن هنوز هیچ کاری در دست نیست
    log.info(
        "process_started",
        role=role.value,
        worker_id=worker_id,
        queues=list(worker.queues) if worker is not None else [],
        scheduler=scheduler,
    )
    store, hub = JobStore(router.dispatcher), sse_hub_of(settings)
    quiet = configure_sse_hub(hub)  # handlerها هم با همین مرکز خبر می‌دهند
    parts: list[Coroutine[Any, Any, None]] = []
    background: list[asyncio.Task[None]] = []
    if worker is not None:
        parts += _worker_parts(modules, router, store, hub, worker, wake, worker_id, stop)
        # LISTEN از PgBouncer رد نمی‌شود؛ بی اتصال مستقیم، پرس‌وجوی هر دو ثانیه همهٔ کارها را پیدا می‌کند
        direct = db.url_direct or (None if db.via_pgbouncer else db.url_primary)
        if direct is not None:
            listening = listen(settings.resolve_dsn(direct), wake, cell_id=router.cell_id, stop=stop)
            background.append(asyncio.create_task(listening, name="wake"))
    if scheduler:
        parts.append(Scheduler(store, _system_tasks(modules, settings), worker_id=worker_id).run(stop))
    try:
        await _run_all(parts, shut_down)
    finally:
        await _settle(loop, background)
        configure_db_router(previous)
        configure_services(outer)
        configure_sse_hub(quiet)
        await hub.aclose()
        await router.dispose()


def _system_tasks(modules: Sequence[ModuleSpec], settings: Settings) -> list[SystemTask]:
    from hesabketab.kernel.jobs.system_tasks import kernel_tasks
    from hesabketab.registry import resolve_ref

    delivered = {s.subscriber for module in modules for s in module.event_subscriptions}
    own = [resolve_ref(ref)(settings) for module in modules for ref in module.system_tasks]
    return [*kernel_tasks(settings.deployment, delivered=delivered), *own]


async def _settle(loop: asyncio.AbstractEventLoop, background: list[asyncio.Task[None]]) -> None:
    for task in background:
        task.cancel()
    await asyncio.gather(*background, return_exceptions=True)
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.remove_signal_handler(number)


_RELAY_CONNECTIONS = 10


def _with_pool(settings: Settings, size: int) -> Settings:
    database = settings.database.model_copy(update={"pool_size": max(settings.database.pool_size, size)})
    return settings.model_copy(update={"db": database})


async def _run_all(parts: list[Coroutine[Any, Any, None]], shut_down: Callable[[], None]) -> None:
    async def guarded(part: Coroutine[Any, Any, None]) -> None:
        try:
            await part
        finally:
            shut_down()

    results = await asyncio.gather(*(guarded(p) for p in parts), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


def _worker_parts(
    modules: Sequence[ModuleSpec],
    router: DbRouter,
    store: JobStore,
    hub: SseHub,
    options: WorkerOptions,
    wake: Wake,
    worker_id: str,
    stop: asyncio.Event,
) -> list[Coroutine[Any, Any, None]]:
    from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry
    from hesabketab.kernel.jobs import JobRegistry, QueueName
    from hesabketab.kernel.jobs.runner import JobRunner, Outcome
    from hesabketab.kernel.jobs.store import ClaimedJob
    from hesabketab.kernel.jobs.tenants import tenant_directory
    from hesabketab.kernel.jobs.worker import Worker
    from hesabketab.kernel.sse import SseEvent
    from hesabketab.registry import resolve_ref

    tenants = tenant_directory.get()

    async def report(job: ClaimedJob, outcome: Outcome | None) -> None:
        """آغاز (`None`) و پایان هر اجرا، فقط به سازندهٔ کار؛ کار زمان‌بندی‌شده و سیستمی شنونده ندارد."""
        if job.created_by is not None:
            await hub.publish(job.tenant_id, "jobs", SseEvent(key=str(job.id), user_id=job.created_by))

    registry = JobRegistry.from_modules(modules, resolve_ref)
    runner = JobRunner(registry, store, tenants, worker_id=worker_id, cell_id=router.cell_id, report=report)
    worker = Worker(
        store,
        runner,
        worker_id=worker_id,
        queues=[QueueName(q) for q in options.queues],
        concurrency=options.concurrency,
        heavy_cap=options.heavy_cap,
        grace=options.grace,
        wake=wake,
    )
    relay = Relay(
        DeliveryStore(router.dispatcher, worker=worker_id),
        SubscriberRegistry.from_modules(modules, resolve_ref),
        tenants,
        cell_id=router.cell_id,
        wake=wake,
    )
    return [worker.run(stop), relay.run(stop)]


def start(role: Role, *, worker: WorkerOptions | None, scheduler: bool) -> None:
    settings = load_settings(plane=Plane.DATA, role=role)
    if settings.database.url_dispatcher is None:
        fail("db.url_dispatcher is required: jobs are claimed with the hk_dispatcher role", EXIT_CONFIG)
    from hesabketab.kernel.observability.logging import configure_logging

    configure_logging(settings.log_level, settings.log_format)
    factory = None
    if importlib.util.find_spec("uvloop"):
        import uvloop

        factory = uvloop.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(run_process(settings, role, worker=worker, scheduler=scheduler))


def _queues(text: str) -> tuple[str, ...]:
    from hesabketab.kernel.jobs import QueueName

    known = [q.value for q in QueueName]
    chosen = tuple(q.strip() for q in text.split(",") if q.strip()) or tuple(known)
    unknown = sorted(set(chosen) - set(known))
    if unknown:
        raise typer.BadParameter(f"unknown queue {', '.join(unknown)}; known: {', '.join(known)}")
    return chosen


def worker(
    queues: Annotated[str, typer.Option(help="comma separated queue names; empty: every queue")] = "",
    concurrency: Annotated[int, typer.Option(min=1, max=64, help="jobs that run at the same time")] = 10,
    heavy_cap: Annotated[int, typer.Option(min=1, max=64, help="of those, jobs of the heavy queue")] = 4,
    grace: Annotated[int, typer.Option(min=0, max=600, help="seconds a running job gets after SIGTERM")] = 20,
    with_scheduler: Annotated[bool, typer.Option(help="also run the scheduler (on-prem)")] = False,
    role: Annotated[Role, typer.Option(help="worker, or edge on a branch server")] = Role.WORKER,
) -> None:
    """Run background jobs and deliver outbox events."""
    if role not in {Role.WORKER, Role.EDGE}:
        fail(f"hk worker does not run role {role}", EXIT_CONFIG)
    options = WorkerOptions(_queues(queues), concurrency, heavy_cap, timedelta(seconds=grace))
    start(role, worker=options, scheduler=with_scheduler)


def register(app: typer.Typer) -> None:
    app.command()(worker)
