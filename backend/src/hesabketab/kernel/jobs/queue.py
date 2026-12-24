"""ثبت کار در صف، درون همان تراکنش فرمان (۰۱ §۵-۶، INV-JOB-01 و INV-JOB-05)."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import text

from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs.spec import JobSpec

__all__ = ["DEFAULT_PRIORITY", "JobQueue"]

DEFAULT_PRIORITY = 100

# ON CONFLICT بی هدف: هر دو نمایهٔ یکتای جزئی «کار فعال» را می‌پوشاند
_ENQUEUE = text("""
  INSERT INTO core.job
         (tenant_id, queue, kind, payload, priority, run_after, max_attempts, dedupe_key, concurrency_key,
          created_by, request_id, correlation_id, backoff_base_s, backoff_cap_s)
  VALUES (core.current_tenant_id(), :queue, :kind, CAST(:payload AS jsonb), :priority,
          coalesce(CAST(:run_after AS timestamptz), now()), :max_attempts, :dedupe_key, :concurrency_key,
          CAST(:created_by AS uuid), :request_id, :request_id, :backoff_base_s, :backoff_cap_s)
  ON CONFLICT DO NOTHING
  RETURNING id""")


class JobQueue:
    async def enqueue[P: BaseModel](
        self,
        uow: UnitOfWork,
        spec: JobSpec[P],
        payload: P,
        *,
        run_after: datetime | None = None,
        dedupe_key: str | None = None,
        concurrency_key: str | None = None,
        priority: int = DEFAULT_PRIORITY,
    ) -> UUID | None:
        """شناسهٔ کار، یا None وقتی کاری با همین نوع و `dedupe_key` در صف یا در حال اجراست.

        کار همراه تراکنش فراخوان ثبت می‌شود: اگر فرمان برگردد کاری هم در صف نیست.
        """
        if not isinstance(payload, spec.payload_model):
            raise TypeError(f"{spec.kind} takes {spec.payload_model.__name__}, not {type(payload).__name__}")
        if run_after is not None and run_after.tzinfo is None:
            raise ValueError("run_after needs a time zone")
        job_id = await uow.session.scalar(
            _ENQUEUE,
            {
                "queue": spec.queue.value,
                "kind": spec.kind,
                "payload": canonical_json(payload.model_dump(mode="json")),
                "priority": priority,
                "run_after": run_after,
                "max_attempts": spec.max_attempts,
                "dedupe_key": dedupe_key,
                "concurrency_key": concurrency_key,
                "created_by": uow.ctx.principal.user_id,
                "request_id": uow.ctx.request_id,
                "backoff_base_s": spec.backoff_base_s,
                "backoff_cap_s": spec.backoff_cap_s,
            },
        )
        if job_id is not None:
            uow.request_wake()
        return cast("UUID | None", job_id)
