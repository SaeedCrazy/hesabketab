"""همهٔ SQL صف کار (۰۱ §۴-۳ و §۵-۶).

برداشتن، تمدید و درو روی اتصال `hk_dispatcher` است و در یک تراکنش کوتاه تمام می‌شود. قفل اجرا، پایان و شکست کار درون
`unit_of_work` با نقش `hk_app` و `WriteScope.job` است، تا حصار پایگاه داده (`core.job_guard`) توکن قفل را بسنجد.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.db_errors import database_error
from hesabketab.kernel.jobs.functions import EXECUTOR_ALLOWED, REAP_EXPIRED, on_connection
from hesabketab.kernel.jobs.spec import JobResult, QueueName

__all__ = ["LEASE", "ClaimedJob", "JobStore", "SettledStatus"]

LEASE = timedelta(seconds=60)
_KEY_CONFLICTS = {"23505", "40P01"}  # ایندکس یکتای concurrency_key؛ دو برداشت با ترتیب وارونه بن‌بست می‌شوند
SettledStatus = Literal["queued", "failed", "dead"]


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """ردیف برداشته‌شده. `lock_token` با هر برداشت عوض می‌شود و کارگر پیشین را از نوشتن بازمی‌دارد."""

    id: UUID
    tenant_id: UUID
    queue: str
    kind: str
    attempts: int
    max_attempts: int
    dedupe_key: str | None
    lock_token: UUID
    backoff_base_s: int
    backoff_cap_s: int
    request_id: str | None
    created_by: UUID | None
    payload: Mapping[str, Any] = field(repr=False)  # دادهٔ کسب‌وکار؛ در لاگ و استثنا نمی‌آید


_CLAIM = text("""
  SELECT id, tenant_id, queue, kind, attempts, max_attempts, dedupe_key, lock_token, backoff_base_s, backoff_cap_s,
         request_id, created_by, payload
    FROM core.job_claim(CAST(:queues AS text[]), :worker, :n, :lease_s)""")
# کاری که handler خودش قفل کرده تمدید نمی‌خواهد: درو هم از همان قفل رد می‌شود
_HEARTBEAT = text("""
  UPDATE core.job j SET lease_expires_at = now() + CAST(:lease AS interval)
   WHERE j.id IN (SELECT x.id FROM core.job x
                    JOIN unnest(CAST(:ids AS uuid[]), CAST(:tokens AS uuid[])) AS held(id, token)
                      ON held.id = x.id AND held.token = x.lock_token
                   WHERE x.status = 'running' FOR UPDATE OF x SKIP LOCKED)""")
_LOST = text("""
  SELECT held.token FROM unnest(CAST(:ids AS uuid[]), CAST(:tokens AS uuid[])) AS held(id, token)
    LEFT JOIN core.job x ON x.id = held.id
   WHERE x.id IS NULL OR (x.status <> 'succeeded' AND x.lock_token IS DISTINCT FROM held.token)""")
_LOCK = text("""
  SELECT 1 FROM core.job
   WHERE tenant_id = core.current_tenant_id() AND id = :id AND status = 'running' AND lock_token = :token
     FOR UPDATE""")
_SUCCEED = text("""
  UPDATE core.job SET
         status = 'succeeded', result = CAST(:result AS jsonb), finished_at = now(), last_error = NULL,
         lock_token = NULL, lease_owner = NULL, lease_expires_at = NULL
   WHERE tenant_id = core.current_tenant_id() AND id = :id AND status = 'running' AND lock_token = :token
  RETURNING 1""")
_SETTLE = text("""
  UPDATE core.job SET
         status = :status, attempts = attempts - :refund, last_error = CAST(:error AS jsonb),
         run_after = CASE WHEN :status = 'queued' THEN now() + CAST(:delay AS interval) ELSE run_after END,
         finished_at = CASE WHEN :status <> 'queued' THEN now() END,
         progress = CASE WHEN :status = 'queued' THEN NULL ELSE progress END,
         lock_token = NULL, lease_owner = NULL, lease_expires_at = NULL
   WHERE tenant_id = core.current_tenant_id() AND id = :id AND status = 'running' AND lock_token = :token
  RETURNING 1""")
# بی قفل: کاری که همین لحظه پایان می‌گیرد مهم‌تر از یک خبر است
_PROGRESS = text("""
  UPDATE core.job SET progress = jsonb_build_object('done', CAST(:done AS bigint), 'total', CAST(:total AS bigint))
   WHERE tenant_id = core.current_tenant_id() AND id = :id AND status = 'running' AND lock_token = :token
  RETURNING 1""")
_LAG = text("""
  SELECT queue, count(*) AS waiting, min(run_after) AS oldest FROM core.job
   WHERE status = 'queued' AND run_after <= now() GROUP BY queue""")


class JobStore:
    """`dispatcher` همان engine نقش `hk_dispatcher` است."""

    def __init__(self, dispatcher: AsyncEngine, *, lease: timedelta = LEASE) -> None:
        self._engine = dispatcher
        self.lease = lease

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            yield conn

    async def claim(self, queues: Sequence[QueueName], *, worker: str, limit: int) -> list[ClaimedJob]:
        """تا `limit` کار. برخورد دو کارگر روی `concurrency_key` کل تراکنش را برمی‌گرداند؛ پس یک بار با یک کار."""
        for n in dict.fromkeys((limit, 1)):
            try:
                async with self.begin() as conn:
                    rows = await conn.execute(
                        _CLAIM,
                        {
                            "queues": [q.value for q in queues],
                            "worker": worker,
                            "n": n,
                            "lease_s": int(self.lease.total_seconds()),
                        },
                    )
                    return [ClaimedJob(**row) for row in rows.mappings()]
            except DBAPIError as exc:
                error = database_error(exc)
                if error is None or error.sqlstate not in _KEY_CONFLICTS:
                    raise
        return []

    async def heartbeat(self, held: Mapping[UUID, UUID]) -> set[UUID]:
        """lease کارهای در دست (توکن ← کار) را تمدید می‌کند و توکن‌هایی را که دیگر صاحب کارشان نیستند برمی‌گرداند.

        کلید، توکن است نه کار: همین کارگر می‌تواند کاری را که از دست داده دوباره برداشته باشد.
        """
        params = {"ids": list(held.values()), "tokens": list(held)}
        async with self.begin() as conn:
            await conn.execute(_HEARTBEAT, params | {"lease": self.lease})
            return set((await conn.scalars(_LOST, params)).all())

    async def reap(self, limit: int = 500) -> int:
        """کار و تحویلی که کارگرشان مرده است. ردیفی که هنوز handler زنده قفلش کرده دست نمی‌خورد."""
        async with self.begin() as conn:
            return await on_connection(conn, REAP_EXPIRED, p_limit=limit) or 0

    async def lag(self) -> list[tuple[str, int, datetime]]:
        async with self.begin() as conn:
            return [(q, int(n), oldest) for q, n, oldest in await conn.execute(_LAG)]

    async def executor_allowed(self, conn: AsyncConnection, executor: str, name: str, status: str) -> bool:
        """پاسخ پایگاه داده: آیا این کار یا مشترک در این وضعیت مستأجر اجرا می‌شود؟"""
        allowed = await on_connection(conn, EXECUTOR_ALLOWED, p_kind=executor, p_name=name, p_status=status)
        return bool(allowed)

    # ---------------------------------------------------------------- درون UnitOfWork (hk_app)

    async def lock(self, uow: UnitOfWork, job: ClaimedJob) -> bool:
        """نخستین دستور تراکنش اجرا؛ False یعنی lease از دست رفته و هیچ اثری نباید ثبت شود."""
        found = await uow.session.scalar(_LOCK, {"id": job.id, "token": job.lock_token})
        return found is not None

    async def succeed(self, uow: UnitOfWork, job: ClaimedJob, result: JobResult) -> bool:
        body = None if result is None else canonical_json(dict(result))
        done = await uow.session.scalar(_SUCCEED, {"id": job.id, "token": job.lock_token, "result": body})
        return done is not None

    async def progress(self, uow: UnitOfWork, job: ClaimedJob, done: int, total: int) -> bool:
        params = {"id": job.id, "token": job.lock_token, "done": done, "total": total}
        return await uow.session.scalar(_PROGRESS, params) is not None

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
        """پایان ناموفق یا بازگشت به صف. `refund` همان تلاش را نمی‌شمارد (مکث مستأجر، خاموشی کارگر)."""
        done = await uow.session.scalar(
            _SETTLE,
            {
                "id": job.id,
                "token": job.lock_token,
                "status": status,
                "refund": int(refund),
                "error": canonical_json(dict(error)),
                "delay": delay,
            },
        )
        return done is not None
