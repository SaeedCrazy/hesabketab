"""اجرای یک کار برداشته‌شده تا پایان (۰۱ §۵-۶؛ INV-OPS-03، INV-JOB-02، INV-JOB-04، INV-JOB-08).

اثر handler و `succeeded` در یک COMMIT ثبت می‌شوند؛ پس کشتن فرایند در هر لحظه یا هر دو را نگه می‌دارد یا هیچ‌کدام را.
کارگری که lease را از دست داده در نخستین دستور تراکنش یا در نوشتن پایان می‌ایستد و هیچ اثری نمی‌گذارد. تغییر وضعیت
مستأجر وسط اجرا «مکث» است: کار بی شمردن تلاش به صف برمی‌گردد و هرگز از این راه `dead` نمی‌شود.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

import structlog
from pydantic import BaseModel, ValidationError

from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.db_errors import database_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs.backoff import retry_delay
from hesabketab.kernel.jobs.failures import loggable
from hesabketab.kernel.jobs.loop import is_cancelled
from hesabketab.kernel.jobs.registry import JobRegistry, UnknownJobKindError
from hesabketab.kernel.jobs.spec import (
    SCHEDULED_FOR,
    JobContext,
    JobFailed,
    JobResult,
    JobSpec,
    ProgressReport,
    Retryable,
    TwoPhaseJob,
)
from hesabketab.kernel.jobs.store import ClaimedJob, JobStore, SettledStatus
from hesabketab.kernel.jobs.tenants import TenantDirectory
from hesabketab.kernel.time.clock import Clock, SystemClock, utc_iso

__all__ = ["JobRunner", "LeaseLostError", "Outcome", "UowFactory", "is_pause", "problem_code"]

log = structlog.get_logger("hesabketab.jobs")
_READ_ONLY_TRANSACTION = "25006"
_REPORT_S = 1.0
_PROGRESS_EVERY_S = 1.0  # بیشتر از این صفحه را نو نمی‌کند، فقط پایگاه داده را مشغول می‌کند


class UowFactory(Protocol):
    def __call__(
        self,
        ctx: RequestContext,
        mode: TxMode,
        *,
        statement_timeout: timedelta | None = None,
        write_scope: WriteScope | None = None,
    ) -> AbstractAsyncContextManager[UnitOfWork]: ...


class LeaseLostError(Exception):
    """این کارگر دیگر صاحب کار نیست؛ کارگر دیگری آن را برداشته یا درو به صف برگردانده است."""


class _InvalidPayloadError(Exception):
    """payload ذخیره‌شده با مدل این نسخه نمی‌خواند."""


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"
    RETRY = "retry"
    PAUSED = "paused"
    FAILED = "failed"
    DEAD = "dead"
    LOST = "lost"

    @property
    def final(self) -> bool:
        return self in {Outcome.SUCCEEDED, Outcome.FAILED, Outcome.DEAD}


_STATUS: Mapping[Outcome, SettledStatus] = {
    Outcome.RETRY: "queued",
    Outcome.PAUSED: "queued",
    Outcome.FAILED: "failed",
    Outcome.DEAD: "dead",
}


def problem_code(exc: BaseException) -> str:
    """کد پایدار شکست برای `last_error`. متن استثنا ذخیره نمی‌شود، چون ممکن است دادهٔ شخصی داشته باشد."""
    if isinstance(exc, ProblemError):
        return exc.code.value
    if isinstance(exc, (JobFailed, Retryable)):
        return exc.code
    if isinstance(exc, UnknownJobKindError):
        return ErrorCode.JOB_KIND_UNKNOWN.value
    if isinstance(exc, _InvalidPayloadError):
        return ErrorCode.JOB_PAYLOAD_INVALID.value
    return ErrorCode.INTERNAL_UNEXPECTED.value


def _sqlstate(exc: BaseException) -> str | None:
    current: BaseException | None = exc
    while current is not None:
        if (error := database_error(current)) is not None:
            return error.sqlstate
        current = current.__cause__
    return None


def is_pause(exc: BaseException) -> bool:
    """حصار نوشتن یا تراکنش READ ONLY: مستأجر دیگر نوشتنی نیست، نه اینکه کار شکست خورده باشد."""
    return _sqlstate(exc) == _READ_ONLY_TRANSACTION or (
        isinstance(exc, ProblemError) and exc.code is ErrorCode.TENANT_READ_ONLY
    )


@dataclass(slots=True)
class _Run:
    """آنچه یک اجرا دربارهٔ کارش می‌داند."""

    job: ClaimedJob
    spec: JobSpec[Any]
    payload: BaseModel
    context: RequestContext
    facts: JobContext
    read_only: bool  # ردهٔ read در مستأجر غیرفعال: handler فقط می‌خواند

    @property
    def scope(self) -> WriteScope:
        return WriteScope.job(self.job.id, self.job.lock_token)


class JobRunner:
    """`report` در آغاز هر اجرا (با `None`) و پس از ثبت هر نتیجه صدا زده می‌شود (SSE). کندی یا شکستش کار را معطل یا
    نتیجه را عوض نمی‌کند.
    """

    def __init__(
        self,
        registry: JobRegistry,
        store: JobStore,
        tenants: TenantDirectory,
        *,
        worker_id: str,
        cell_id: str,
        uow: UowFactory = unit_of_work,
        report: Callable[[ClaimedJob, Outcome | None], Awaitable[None]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._registry = registry
        self._store = store
        self._tenants = tenants
        self._worker_id = worker_id
        self._cell_id = cell_id
        self._uow = uow
        self._report = report
        self._clock = clock or SystemClock()

    async def run(self, job: ClaimedJob) -> Outcome:
        """هرگز برای شکست خود کار استثنا نمی‌دهد. خطای پایگاه داده هنگام ثبت شکست بالا می‌رود و درو کار را
        برمی‌گرداند.
        """
        started = asyncio.create_task(self._tell(job, None))
        try:
            outcome = await self._attempt(job)
            await started
        finally:
            started.cancel()
        if outcome is not Outcome.LOST:
            log.info("job_finished", job_id=str(job.id), kind=job.kind, attempt=job.attempts, outcome=outcome.value)
            await self._tell(job, outcome)
        return outcome

    async def _attempt(self, job: ClaimedJob) -> Outcome:
        try:
            return await self._execute(job)
        except LeaseLostError:
            log.warning("job_lease_lost", job_id=str(job.id), kind=job.kind, attempt=job.attempts)
            return Outcome.LOST
        except asyncio.CancelledError as exc:
            if is_cancelled():  # خاموشی کارگر یا lease از دست رفته
                raise
            return await self._settle_failure(job, exc)
        except Exception as exc:  # noqa: BLE001 — هر شکست handler یک گذار ثبت‌شده می‌شود
            return await self._settle_failure(job, exc)

    async def release(self, job: ClaimedJob) -> Outcome:
        """خاموشی کارگر وسط کار: بی شمردن تلاش و بی backoff به صف برمی‌گردد تا کارگر دیگری فوری آن را بردارد."""
        tenant, _ = await self._look_up(job)
        return await self._settle(job, tenant, Outcome.PAUSED, code=ErrorCode.JOB_INTERRUPTED.value)

    # ---------------------------------------------------------------- اجرا

    async def _execute(self, job: ClaimedJob) -> Outcome:
        tenant, allowed = await self._look_up(job)
        if tenant is None:
            raise LeaseLostError  # RLS و کلید خارجی این را ناممکن کرده‌اند؛ درو تصمیم می‌گیرد
        if not allowed:
            return await self._settle(job, tenant, Outcome.PAUSED, code=f"tenant_{tenant.status}")
        run = self._prepare_run(job, tenant)
        handler = run.spec.handler
        if isinstance(handler, TwoPhaseJob):
            await self._run_two_phase(run, handler)
        elif run.read_only:

            async def read() -> JobResult:
                async with self._reading(run) as uow:
                    return await handler(uow, run.payload, run.facts)

            result = await run_with_retry(read, retry_safe=True)

            async def save() -> None:
                async with self._locked(run) as uow:
                    self._complete(run, uow, result)

            await run_with_retry(save, retry_safe=True)
        else:

            async def once() -> None:
                async with self._locked(run) as uow:
                    self._complete(run, uow, await handler(uow, run.payload, run.facts))

            await run_with_retry(once, retry_safe=True)  # بن‌بست و شکست سریالی همان لحظه، نه پس از backoff
        return Outcome.SUCCEEDED

    async def _look_up(self, job: ClaimedJob) -> tuple[TenantRef | None, bool]:
        async with self._store.begin() as conn:
            tenant = await self._tenants.find(conn, job.tenant_id, cell_id=self._cell_id)
            if tenant is None:
                return None, False
            return tenant, await self._store.executor_allowed(conn, "job", job.kind, tenant.status.value)

    def _prepare_run(self, job: ClaimedJob, tenant: TenantRef) -> _Run:
        spec = self._registry.get(job.kind)
        body = dict(job.payload)
        scheduled_for = body.pop(SCHEDULED_FOR, None)
        try:
            payload = spec.payload_model.model_validate(body)
            due = datetime.fromisoformat(scheduled_for) if isinstance(scheduled_for, str) else None
        except (ValidationError, ValueError) as exc:
            raise _InvalidPayloadError(job.kind) from exc
        if not tenant.status.writable and spec.read_only_tenant == "pause":
            raise RuntimeError(f"{job.kind} is in core.tenant_write_allowlist but its JobSpec says pause")
        return _Run(
            job=job,
            spec=spec,
            payload=payload,
            context=RequestContext.system(tenant, request_id=job.request_id or f"job-{job.id}"),
            facts=JobContext(
                job.id,
                job.tenant_id,
                job.attempts,
                job.max_attempts,
                job.dedupe_key,
                due,
                self._progress_of(job, tenant),
            ),
            read_only=not tenant.status.writable and spec.read_only_tenant == "read",
        )

    def _progress_of(self, job: ClaimedJob, tenant: TenantRef) -> ProgressReport:
        """خبر پیشرفت در تراکنش کوتاه خودش، حداکثر یکی در ثانیه. خبری که ثبت نشود کار را خراب نمی‌کند؛ ولی کارگری که کار
        را از دست داده همین‌جا می‌فهمد و ادامه نمی‌دهد."""
        context = RequestContext.system(tenant, request_id=job.request_id or f"job-{job.id}")
        scope = WriteScope.job(job.id, job.lock_token)
        last = -math.inf

        async def report(done: int, total: int) -> None:
            nonlocal last
            now = time.monotonic()
            if done < total and now - last < _PROGRESS_EVERY_S:
                return
            last = now
            try:
                async with self._uow(context, TxMode.WRITE, write_scope=scope) as uow:
                    held = await self._store.progress(uow, job, done, total)
            except ProblemError as exc:
                log.warning("job_progress_failed", job_id=str(job.id), code=exc.code.value)
                return
            if not held:
                raise LeaseLostError
            await self._tell(job, None)

        return report

    @asynccontextmanager
    async def _locked(self, run: _Run) -> AsyncIterator[UnitOfWork]:
        """تراکنش نوشتنی که نخستین دستورش قفل همان کار با توکن همین کارگر است."""
        limit = run.spec.statement_timeout
        async with self._uow(run.context, TxMode.WRITE, statement_timeout=limit, write_scope=run.scope) as uow:
            if not await self._store.lock(uow, run.job):
                raise LeaseLostError
            yield uow

    def _reading(self, run: _Run) -> AbstractAsyncContextManager[UnitOfWork]:
        return self._uow(run.context, TxMode.READ, statement_timeout=run.spec.statement_timeout)

    def _complete(self, run: _Run, uow: UnitOfWork, result: JobResult) -> None:
        async def complete() -> None:
            if not await self._store.succeed(uow, run.job, result):
                raise LeaseLostError

        uow.on_complete(complete)

    async def _run_two_phase(self, run: _Run, handler: TwoPhaseJob[Any, Any, Any]) -> None:
        """هر تراکنش جدا تکرار می‌شود؛ بن‌بست `finish` نباید تماس بیرونی را از نو بفرستد."""

        async def prepare() -> Any:
            if run.read_only:
                async with self._reading(run) as uow:
                    return await handler.prepare(uow, run.payload, run.facts)
            async with self._locked(run) as uow:
                prepared = await handler.prepare(uow, run.payload, run.facts)
                if prepared is None:
                    self._complete(run, uow, None)
                return prepared

        async def finish() -> None:
            async with self._locked(run) as uow:
                outcome = None
                if prepared is not None:
                    outcome = await handler.finish(uow, run.payload, prepared, result, run.facts)
                self._complete(run, uow, outcome)

        prepared = await run_with_retry(prepare, retry_safe=True)
        if prepared is None and not run.read_only:
            return
        result = None if prepared is None else await handler.call(prepared, run.facts)
        await run_with_retry(finish, retry_safe=True)

    # ---------------------------------------------------------------- پایان ناموفق

    async def _settle_failure(self, job: ClaimedJob, exc: BaseException) -> Outcome:
        code = problem_code(exc)
        if isinstance(exc, ProblemError) and exc.code is ErrorCode.JOB_LEASE_LOST:
            log.warning("job_lease_lost", job_id=str(job.id), kind=job.kind, attempt=job.attempts)
            return Outcome.LOST
        tenant, allowed = await self._look_up(job)
        if is_pause(exc) and (not allowed or self._pauses(job)):
            status = tenant.status.value if tenant else "unknown"
            return await self._settle(job, tenant, Outcome.PAUSED, code=f"tenant_{status}")
        if isinstance(exc, JobFailed):
            return await self._settle(job, tenant, Outcome.FAILED, code=code, params=exc.params)
        if isinstance(exc, Retryable) and not exc.counted:
            log.info("job_waits", job_id=str(job.id), kind=job.kind, code=code)
            wait = exc.after or timedelta(seconds=self._registry.get(job.kind).backoff_base_s)
            return await self._settle(job, tenant, Outcome.PAUSED, code=code, delay=wait)
        log.warning(
            "job_attempt_failed",
            job_id=str(job.id),
            kind=job.kind,
            attempt=job.attempts,
            max_attempts=job.max_attempts,
            code=code,
            exc_info=loggable(exc),
        )
        if job.attempts >= job.max_attempts:
            return await self._settle(job, tenant, Outcome.DEAD, code=code, error=type(exc).__name__)
        # کار زمان‌بندی‌شده را `core.schedule_fire` با backoff پیش‌فرض ستون‌ها می‌سازد؛ مرجع، شناسنامهٔ کار است
        spec = self._registry.get(job.kind) if job.kind in self._registry else job
        delay = retry_delay(job.attempts, base_s=spec.backoff_base_s, cap_s=spec.backoff_cap_s)
        if isinstance(exc, Retryable) and exc.after is not None:
            delay = exc.after
        return await self._settle(job, tenant, Outcome.RETRY, code=code, error=type(exc).__name__, delay=delay)

    def _pauses(self, job: ClaimedJob) -> bool:
        return job.kind in self._registry and self._registry.get(job.kind).read_only_tenant == "pause"

    async def _settle(
        self,
        job: ClaimedJob,
        tenant: TenantRef | None,
        outcome: Outcome,
        *,
        code: str,
        params: Mapping[str, str] | None = None,
        error: str | None = None,
        delay: timedelta = timedelta(0),
    ) -> Outcome:
        """گذار در تراکنش جدا، چون تراکنش handler برگشته است."""
        if tenant is None or tenant.status is TenantStatus.ARCHIVED:
            # هیچ نقشی در مستأجر بایگانی‌شده نمی‌نویسد جز درو با hk_dispatcher، پس از پایان lease
            log.info("job_left_to_reaper", job_id=str(job.id), kind=job.kind, code=code)
            return Outcome.LOST
        detail = {"code": code, "worker": self._worker_id, "at": utc_iso(self._clock.now()), "attempt": job.attempts}
        if params:
            detail["params"] = dict(params)
        if error:
            detail["error"] = error
        context = RequestContext.system(tenant, request_id=job.request_id or f"job-{job.id}")

        async def settle() -> bool:
            async with self._uow(context, TxMode.WRITE, write_scope=WriteScope.job(job.id, job.lock_token)) as uow:
                return await self._store.settle(
                    uow, job, _STATUS[outcome], error=detail, delay=delay, refund=outcome is Outcome.PAUSED
                )

        if not await run_with_retry(settle, retry_safe=True):
            log.warning("job_lease_lost", job_id=str(job.id), kind=job.kind, attempt=job.attempts)
            return Outcome.LOST
        return outcome

    async def _tell(self, job: ClaimedJob, outcome: Outcome | None) -> None:
        if self._report is None:
            return
        try:
            async with asyncio.timeout(_REPORT_S):
                await self._report(job, outcome)
        except Exception as exc:  # noqa: BLE001 — نتیجه پیش‌تر ثبت شده است
            log.warning("job_report_failed", job_id=str(job.id), exc_info=loggable(exc))
