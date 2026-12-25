"""بدل‌های درون حافظه برای آزمون واحد کارگر، رله و زمان‌بند: همان قراردادها، بی پایگاه داده."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any, cast, override
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs.spec import JobResult, QueueName
from hesabketab.kernel.jobs.store import LEASE, ClaimedJob, JobStore, SettledStatus

TENANT = TenantRef(tenant_id=uuid4(), slug="t-a", cell_id="local", status=TenantStatus.ACTIVE)


def claimed(kind: str = "core.test.note", **changes: Any) -> ClaimedJob:
    base = ClaimedJob(
        id=uuid4(),
        tenant_id=TENANT.tenant_id,
        queue="default",
        kind=kind,
        attempts=1,
        max_attempts=3,
        dedupe_key=None,
        lock_token=uuid4(),
        backoff_base_s=10,
        backoff_cap_s=600,
        request_id="req-1",
        created_by=None,
        payload={"text": "سلام"},
    )
    return replace(base, **changes)


@dataclass
class Tx:
    """یک تراکنش که باز شد: با چه زمینه‌ای و به کجا رسید."""

    ctx: RequestContext
    mode: TxMode
    scope: WriteScope | None
    timeout: timedelta | None
    committed: bool = False


class FakeUow:
    def __init__(self, ctx: RequestContext, session: Any) -> None:
        self.ctx = ctx
        self.session = session
        self.wakes = 0
        self._complete: list[Callable[[], Awaitable[None]]] = []

    @property
    def tenant_id(self) -> UUID:
        assert self.ctx.tenant is not None
        return self.ctx.tenant.tenant_id

    def on_complete(self, hook: Callable[[], Awaitable[None]]) -> None:
        self._complete.append(hook)

    def request_wake(self) -> None:
        self.wakes += 1

    async def finish(self) -> None:
        for hook in self._complete:
            await hook()


class FakeUows:
    """جای `unit_of_work`؛ `open` شمار تراکنش‌های باز همین لحظه است."""

    def __init__(self, session: Any = None) -> None:
        self.opened: list[Tx] = []
        self.open = 0
        self._session = session

    @asynccontextmanager
    async def __call__(
        self,
        ctx: RequestContext,
        mode: TxMode,
        *,
        statement_timeout: timedelta | None = None,
        write_scope: WriteScope | None = None,
    ) -> AsyncIterator[UnitOfWork]:
        tx = Tx(ctx, mode, write_scope, statement_timeout)
        self.opened.append(tx)
        self.open += 1
        try:
            uow = FakeUow(ctx, self._session)
            yield cast("UnitOfWork", uow)
            await uow.finish()
            tx.committed = True
        finally:
            self.open -= 1


@dataclass
class Settled:
    status: SettledStatus
    error: Mapping[str, Any]
    delay: timedelta
    refund: bool


@asynccontextmanager
async def _connection() -> AsyncIterator[AsyncConnection]:
    yield cast("AsyncConnection", object())


class FakeJobStore(JobStore):
    """صف درون حافظه: هر `claim` از `waiting` برمی‌دارد؛ `owned=False` یعنی lease از دست رفته است."""

    def __init__(self, *waiting: ClaimedJob, lease: timedelta = LEASE) -> None:
        super().__init__(cast("AsyncEngine", None), lease=lease)
        self.waiting = list(waiting)
        self.claims: list[tuple[tuple[QueueName, ...], int]] = []
        self.settled: list[Settled] = []
        self.results: list[JobResult] = []
        self.progressed: list[tuple[int, int]] = []
        self.lost: set[UUID] = set()  # شناسهٔ کارهایی که کارگر دیگری برداشته است
        self.beats = 0
        self.held: set[UUID] = set()  # توکن‌های آخرین heartbeat
        self.taken: list[ClaimedJob] = []
        self.owned = self.completes = self.allowed = True
        self.trouble: list[Exception] = []  # خطاهای نوبت بعدی claim، heartbeat یا settle

    @override
    def begin(self) -> Any:
        return _connection()

    def _maybe_fail(self) -> None:
        if self.trouble:
            raise self.trouble.pop(0)

    @override
    async def claim(self, queues: Sequence[QueueName], *, worker: str, limit: int) -> list[ClaimedJob]:
        self.claims.append((tuple(queues), limit))
        self._maybe_fail()
        taken = [job for job in self.waiting if job.queue in queues][:limit]
        self.waiting = [job for job in self.waiting if job not in taken]
        self.taken += taken
        return taken

    @override
    async def heartbeat(self, held: Mapping[UUID, UUID]) -> set[UUID]:
        self.beats += 1
        self.held = set(held)
        self._maybe_fail()
        return {token for token, job_id in held.items() if job_id in self.lost}

    @override
    async def executor_allowed(self, conn: AsyncConnection, executor: str, name: str, status: str) -> bool:
        return self.allowed

    @override
    async def lock(self, uow: UnitOfWork, job: ClaimedJob) -> bool:
        return self.owned

    @override
    async def succeed(self, uow: UnitOfWork, job: ClaimedJob, result: JobResult) -> bool:
        self.results.append(result)
        return self.completes

    @override
    async def progress(self, uow: UnitOfWork, job: ClaimedJob, done: int, total: int) -> bool:
        self._maybe_fail()
        self.progressed.append((done, total))
        return self.owned

    @override
    async def settle(
        self,
        uow: UnitOfWork,
        job: ClaimedJob,
        status: SettledStatus,
        *,
        error: Mapping[str, Any],
        delay: timedelta = timedelta(0),
        refund: bool = False,
    ) -> bool:
        self._maybe_fail()
        self.settled.append(Settled(status, error, delay, refund))
        return self.owned


class FakeTenants:
    def __init__(self, tenant: TenantRef | None = TENANT) -> None:
        self.tenant = tenant

    async def find(self, conn: AsyncConnection, tenant_id: UUID, *, cell_id: str) -> TenantRef | None:
        return self.tenant

    async def delivery_limits(self, conn: AsyncConnection) -> Mapping[str, int]:
        return {"core.audit_feed": 3}


@dataclass
class Script:
    """اتصال یا session با پاسخ‌های آماده: تکه‌ای از متن SQL ← پاسخ‌های پشت سر هم (استثنا پرتاب می‌شود)."""

    answers: dict[str, list[Any]]
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _answer(self, statement: Any, params: Any) -> Any:
        sql = str(statement)
        self.asked.append((sql, dict(params or {})))
        for part, answers in self.answers.items():
            if part in sql:
                answer = answers.pop(0) if len(answers) > 1 else answers[0]
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected SQL: {sql}")

    async def scalar(self, statement: Any, params: Any = None) -> Any:
        return self._answer(statement, params)

    async def execute(self, statement: Any, params: Any = None) -> Any:
        return self._answer(statement, params)

    async def scalars(self, statement: Any, params: Any = None) -> Any:
        return Rows(self._answer(statement, params))

    def params(self, part: str) -> list[dict[str, Any]]:
        return [params for sql, params in self.asked if part in sql]


class Rows:
    def __init__(self, rows: Sequence[Any]) -> None:
        self._rows = list(rows)

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> Rows:
        return self

    def one(self) -> Any:
        [row] = self._rows
        return row

    def __iter__(self) -> Any:
        return iter(self._rows)


class ScriptedEngine:
    """`AsyncEngine.begin()` روی یک `Script`."""

    def __init__(self, script: Script) -> None:
        self.script = script

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[Script]:
        yield self.script


def engine(answers: dict[str, list[Any]]) -> tuple[AsyncEngine, Script]:
    script = Script(answers)
    return cast("AsyncEngine", ScriptedEngine(script)), script


async def soon(check: Callable[[], object], timeout_s: float = 3.0) -> None:
    async with asyncio.timeout(timeout_s):
        while not check():  # noqa: ASYNC110 — شرط‌ها رویداد ندارند
            await asyncio.sleep(0.002)
