"""شناسنامهٔ کار پس‌زمینه و قرارداد handler (۰۱ §۵-۶، ۰۲ §۵.۱۲؛ برنامهٔ فاز ۱ §۱.۱۰).

handler در UnitOfWork همان مستأجر اجرا می‌شود و اثرش با پایان کار در یک COMMIT ثبت می‌شود؛ پس اثر پایگاه داده‌ای
دقیقاً یک بار است. کاری که شبکه می‌خواهد `TwoPhaseJob` است تا هیچ تراکنشی منتظر سرویس بیرونی نماند. اثر بیرونی دست‌کم
یک بار است و handler آن را با شناسهٔ کار (`JobContext.job_id`) تکرارپذیر می‌کند.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal, NamedTuple, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel

from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "JobContext",
    "JobFailed",
    "JobHandler",
    "JobResult",
    "JobSpec",
    "ProgressReport",
    "QueueName",
    "Retryable",
    "TenantClass",
    "TwoPhaseJob",
]

SCHEDULED_FOR = "scheduled_for"  # نوبت را `core.schedule_fire` با همین نام به payload می‌افزاید
KIND_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z0-9_.]+")
_MAX_ATTEMPTS, _MAX_BASE_S, _MAX_CAP_S = 100, 3600, 86400  # همان CHECKهای core.job

type JobResult = Mapping[str, Any] | None
# رفتار در مستأجر غیرفعال (۰۱ §۴-۵-ج): صبر، فقط خواندن، یا نوشتن طبق فهرست مجاز پایگاه داده
TenantClass = Literal["pause", "read", "write"]


class QueueName(StrEnum):
    """ردیف‌های ثابت `core.job_queue`؛ سقف هم‌روندی هر مستأجر همان‌جاست."""

    DEFAULT = "default"
    HEAVY = "heavy"
    REPORT = "report"
    MOADIAN = "moadian"
    NOTIFY = "notify"
    SYNC = "sync"
    MIGRATION = "migration"
    WEBHOOK = "webhook"
    MAINTENANCE = "maintenance"


type ProgressReport = Callable[[int, int], Awaitable[None]]


async def _unreported(done: int, total: int) -> None:
    """handler بیرون از کارگر (آزمون، CLI) جایی برای نشان دادن پیشرفت ندارد."""


class JobContext(NamedTuple):
    job_id: UUID
    tenant_id: UUID
    attempt: int  # از یک
    max_attempts: int
    dedupe_key: str | None
    scheduled_for: datetime | None  # نوبت زمان‌بندی‌ای که این کار را ساخت
    # پیشرفت کار طولانی: `await job.report(done, total)`. فقط در `call` کار دومرحله‌ای، چون تراکنش کوتاه خودش را
    # باز می‌کند
    report: ProgressReport = _unreported


class JobFailed(Exception):  # noqa: N818 — نام منتشرشده در برنامهٔ فاز ۱
    """شکست تجاری: کار بی تکرار `failed` می‌شود. `code` در `last_error` می‌ماند و به کاربر نشان داده می‌شود."""

    def __init__(self, code: str, params: Mapping[str, str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.params = dict(params or {})


class Retryable(Exception):  # noqa: N818 — نام قرارداد ۰۲ §۵.۱۲
    """شکست موقتی که handler می‌شناسد. `after` فاصلهٔ خواستهٔ سرویس بیرونی است (`Retry-After`) و جای backoff می‌نشیند.

    `counted=False` فقط برای کار پس‌زمینه است: کار شکست نخورده و منتظر چیزی بیرون از خودش است (مثلاً وضعیت مستأجر). تلاش
    شمرده نمی‌شود، پس سقف تلاش آن را نمی‌بندد و پایان انتظار با خود handler است.
    """

    def __init__(self, code: str, *, after: timedelta | None = None, counted: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.after = after
        self.counted = counted


@runtime_checkable
class TwoPhaseJob[P: BaseModel, A, R](Protocol):
    """کاری که شبکه را صدا می‌زند: `prepare` در یک تراکنش می‌خواند، `call` بی تراکنش تماس می‌گیرد، `finish` نتیجه را
    همراه پایان کار ثبت می‌کند.

    میان `call` و `finish` ممکن است فرایند کشته شود؛ پس `call` در اجرای دوباره باید همان کلید idempotency را بفرستد یا
    اول استعلام کند. `prepare` با `None` می‌گوید کاری نمانده است و کار همان‌جا تمام می‌شود.
    """

    async def prepare(self, uow: UnitOfWork, payload: P, job: JobContext) -> A | None: ...

    async def call(self, prepared: A, job: JobContext) -> R: ...

    async def finish(self, uow: UnitOfWork, payload: P, prepared: A, result: R, job: JobContext) -> JobResult: ...


type JobHandler[P: BaseModel] = Callable[[UnitOfWork, P, JobContext], Awaitable[JobResult]] | TwoPhaseJob[P, Any, Any]


@dataclass(frozen=True, slots=True)
class JobSpec[P: BaseModel]:
    kind: str
    queue: QueueName
    payload_model: type[P]
    handler: JobHandler[P]
    max_attempts: int = 10
    backoff_base_s: int = 15
    backoff_cap_s: int = 21600
    read_only_tenant: TenantClass = "pause"
    statement_timeout: timedelta | None = None  # سقف هر دستور SQL؛ None = پیش‌فرض UnitOfWork
    schedulable: bool = False  # کاربر مجاز می‌تواند از `/core/schedules` برایش زمان‌بندی بسازد

    def __post_init__(self) -> None:
        if not KIND_RE.fullmatch(self.kind):
            raise ValueError(f"invalid job kind {self.kind!r}")
        if not 1 <= self.max_attempts <= _MAX_ATTEMPTS:
            raise ValueError(f"{self.kind}: max_attempts must be between 1 and {_MAX_ATTEMPTS}")
        if not (1 <= self.backoff_base_s <= _MAX_BASE_S and self.backoff_base_s <= self.backoff_cap_s <= _MAX_CAP_S):
            raise ValueError(f"{self.kind}: invalid backoff")
        fields = self.payload_model.model_fields
        if SCHEDULED_FOR in fields or SCHEDULED_FOR in {f.alias for f in fields.values()}:
            raise ValueError(f"{self.kind}: the payload field {SCHEDULED_FOR!r} is reserved; use JobContext")
