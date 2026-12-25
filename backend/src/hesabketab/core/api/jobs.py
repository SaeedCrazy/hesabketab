"""کار پس‌زمینه و زمان‌بندی از دید کاربر (۰۲ §۵.۱۲، §۷): دیدن، لغو، اجرای دوباره و زمان‌بندی."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, StrictBool, StrictInt, ValidationError
from sqlalchemy import RowMapping, Select

from hesabketab.contracts.dto import Dto
from hesabketab.core.infra.jobs import JobRepository, ScheduleRepository, announce_job
from hesabketab.core.infra.tables_jobs import JOB_SCHEDULE
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.jobs.cron import CronError, JalaliFilter, cron_next, fires_too_often
from hesabketab.kernel.jobs.registry import JobRegistry, UnknownJobKindError, job_kinds
from hesabketab.kernel.jobs.schedules import USER_CODE_PREFIX
from hesabketab.kernel.jobs.spec import JobSpec
from hesabketab.kernel.time.clock import TEHRAN

__all__ = [
    "JobError",
    "JobOut",
    "JobProgress",
    "JobService",
    "JobStatus",
    "ScheduleAdminService",
    "ScheduleIn",
    "ScheduleOut",
    "SchedulePatch",
]

READ_ALL = "core.job.read_all"
# پیشوند ثابت: مستأجر نمی‌تواند کد زمان‌بندی ماژول‌ها (`core.audit.verify`) را از پیش بگیرد و آن را خاموش نگه دارد
_CODE = rf"^{USER_CODE_PREFIX.replace('.', '[.]')}[a-z0-9_.]{{1,75}}$"
# یک مستأجر نباید نوبت زمان‌بند را که میان همهٔ مستأجرهای سلول مشترک است پر کند
MAX_ENABLED_SCHEDULES = 50
MIN_INTERVAL = timedelta(minutes=15)


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DEAD = "dead"
    CANCELLED = "cancelled"


class JobError(Dto):
    """دلیل شکست یا توقف. `code` همیشه از کاتالوگ خطاست، پس صفحه برای هر کد متن فارسی و انگلیسی دارد."""

    code: str
    params: dict[str, JsonValue] = Field(default_factory=dict)

    @classmethod
    def of(cls, stored: Mapping[str, Any]) -> Self:
        code, params = str(stored.get("code")), dict(stored.get("params", {}))
        if code.startswith("tenant_"):  # مکث؛ از کارگر یا درو
            status = code.removeprefix("tenant_")
            known = ErrorCode.TENANT_ARCHIVED if status == "archived" else ErrorCode.TENANT_READ_ONLY
            return cls(code=known.value, params={"status": status})
        if code == "lease_expired":  # کد ثابت `core.job_reap_expired`
            return cls(code=ErrorCode.JOB_WORKER_LOST.value)
        if code not in ErrorCode:
            return cls(code=ErrorCode.INTERNAL_UNEXPECTED.value)
        return cls(code=code, params=params)


class JobProgress(Dto):
    """پیشرفت کار طولانی؛ واحدش را خود کار می‌داند (جدول، پرونده). کاری که خبر نمی‌دهد `null` است."""

    done: StrictInt
    total: StrictInt


class JobOut(Dto):
    id: UUID
    kind: str
    queue: str
    status: JobStatus
    # فقط برای کار در صف: `tenant_<status>` یعنی تا فعال شدن مستأجر اجرا نمی‌شود
    blocked_reason: str | None
    attempts: int
    max_attempts: int
    run_after: AwareDatetime
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    created_by: UUID | None
    schedule_id: UUID | None
    error: JobError | None
    result: dict[str, JsonValue] | None
    progress: JobProgress | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        values = dict(row)
        stored = values.pop("last_error")
        return cls(**values, error=JobError.of(stored) if stored else None)


class JobService:
    def __init__(self, repository: JobRepository | None = None) -> None:
        self._jobs = repository or JobRepository()

    async def visible(self, uow: UnitOfWork) -> Select[Any]:
        """کارهای خود کاربر، یا همهٔ کارهای مستأجر با `core.job.read_all`."""
        return self._jobs.select_visible(await self._owner(uow))

    async def get(self, uow: UnitOfWork, job_id: UUID) -> JobOut:
        row = await self._jobs.get(uow, job_id, await self._owner(uow))
        if row is None:
            raise ProblemError(ErrorCode.JOB_NOT_FOUND)
        return JobOut.from_row(row)

    async def cancel(self, uow: UnitOfWork, job_id: UUID) -> JobOut:
        """لغو کار منتظر، ناموفق یا مرده. لغو دوبارهٔ همان کار بی‌اثر است."""
        job = await self.get(uow, job_id)
        if job.status is JobStatus.CANCELLED:
            return job
        if not await self._jobs.cancel(uow, job_id):
            raise ProblemError(ErrorCode.JOB_STATE_INVALID)
        self._audit(uow, "core.job.cancel", job)
        announce_job(uow, job.id, job.created_by)
        return await self.get(uow, job_id)

    async def requeue(self, uow: UnitOfWork, job_id: UUID) -> JobOut:
        """اجرای دوبارهٔ کار ناموفق یا مرده با شمارش تلاش از صفر.

        اگر همین کار با همان کلید یکتایی دوباره ساخته شده و منتظر است، پاسخ `core.job.already_queued` است.
        """
        job = await self.get(uow, job_id)
        if not await self._jobs.requeue(uow, job_id):
            raise ProblemError(ErrorCode.JOB_STATE_INVALID)
        uow.request_wake()
        self._audit(uow, "core.job.requeue", job)
        announce_job(uow, job.id, job.created_by)
        return await self.get(uow, job_id)

    async def _owner(self, uow: UnitOfWork) -> UUID | None:
        """None یعنی مجوز دیدن همهٔ کارها؛ هرگز به معنای «کاربر ناشناس» نیست."""
        if await current_authorizer().holds(uow, READ_ALL):
            return None
        owner = uow.ctx.principal.user_id
        if owner is None:  # گواهی بی کاربر کار خودی ندارد
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        return owner

    @staticmethod
    def _audit(uow: UnitOfWork, action: str, job: JobOut) -> None:
        details = {"kind": job.kind, "from": job.status.value}
        uow.record_audit(AuditEntry(action=action, resource_type="core.job", resource_id=job.id, details=details))


class ScheduleIn(Dto):
    code: str = Field(pattern=_CODE, description="Starts with `user.`.", examples=["user.month_end_report"])
    kind: str = Field(max_length=120)
    cron: str = Field(max_length=100, description="Five fields, in `timezone`.", examples=["0 6 * * *"])
    timezone: str = Field(default=TEHRAN, max_length=64)
    jalali_filter: JalaliFilter | None = Field(default=None, description="Run only on matching Jalali days.")
    payload: dict[str, JsonValue] = Field(default_factory=dict, max_length=50)
    is_enabled: StrictBool = True


class SchedulePatch(Dto):
    """فقط فیلدهای آمده عوض می‌شوند."""

    cron: str = Field(default="", max_length=100)
    timezone: str = Field(default="", max_length=64)
    jalali_filter: JalaliFilter | None = None
    payload: dict[str, JsonValue] = Field(default_factory=dict, max_length=50)
    is_enabled: StrictBool = True


class ScheduleOut(Dto):
    id: UUID
    code: str | None
    kind: str
    cron: str
    timezone: str
    jalali_filter: JalaliFilter | None
    payload: dict[str, JsonValue]
    is_enabled: bool
    next_fire_at: AwareDatetime
    last_fired_at: AwareDatetime | None
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any] | RowMapping) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


def _invalid(pointer: str, code: ErrorCode) -> ProblemError:
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])


class ScheduleAdminService:
    """زمان‌بندی‌هایی که مدیر مستأجر می‌سازد؛ فقط برای کارهایی که `JobSpec.schedulable` دارند."""

    def __init__(self, repository: ScheduleRepository | None = None, kinds: JobRegistry | None = None) -> None:
        self._schedules = repository or ScheduleRepository()
        self._kinds = kinds

    def listing(self) -> Select[Any]:
        return self._schedules.select()

    async def create(self, uow: UnitOfWork, body: ScheduleIn) -> ScheduleOut:
        spec = self._spec(body.kind)
        cron = " ".join(body.cron.split())
        now = await self._schedules.now(uow)
        next_fire_at = self._next(cron, body.timezone, now)
        if body.is_enabled:
            await self._check_limit(uow)
        values = {
            "code": body.code,
            "kind": spec.kind,
            "queue": spec.queue.value,
            "cron": cron,
            "timezone": body.timezone,
            "jalali_filter": body.jalali_filter,
            "payload": self._payload(spec, body.payload),
            "next_fire_at": next_fire_at,
            "max_attempts": spec.max_attempts,
            "is_enabled": body.is_enabled,
        }
        created = ScheduleOut.from_row(await self._schedules.insert(uow, values))
        self._audit(uow, created, {"created": {"kind": created.kind, "cron": created.cron}})
        return created

    async def update(
        self, uow: UnitOfWork, schedule_id: UUID, body: SchedulePatch, *, expected_version: int
    ) -> ScheduleOut:
        row = await self._schedules.get_for_update(uow, schedule_id)
        if row is None:
            raise ProblemError(ErrorCode.SCHEDULE_NOT_FOUND)
        current = ScheduleOut.from_row(row)
        given = body.model_dump(include=body.model_fields_set)
        if "cron" in given:
            given["cron"] = " ".join(body.cron.split())
        if "payload" in given:
            given["payload"] = self._payload(self._spec(current.kind), body.payload)
        changes = {k: v for k, v in given.items() if v != getattr(current, k)}
        if not changes:
            if expected_version != current.row_version:
                raise ProblemError(ErrorCode.CONCURRENCY_STALE)
            return current
        if changes != {"is_enabled": False}:  # خاموش کردن همیشه ممکن است، حتی وقتی این نسخه نوع کار را ندارد
            self._spec(current.kind)
        if changes.get("is_enabled"):
            await self._check_limit(uow, besides=schedule_id)
        if changes.keys() & {"cron", "timezone"} or changes.get("is_enabled"):
            # زمان‌بندی‌ای که دوباره روشن می‌شود نوبت‌های زمان خاموشی را اجرا نمی‌کند
            cron, zone = changes.get("cron", current.cron), changes.get("timezone", current.timezone)
            moment = await self._schedules.now(uow)
            after = moment if current.last_fired_at is None else max(moment, current.last_fired_at)
            changes["next_fire_at"] = self._next(cron, zone, after)
        updated = ScheduleOut.from_row(
            await update_versioned(
                uow,
                JOB_SCHEDULE,
                id=schedule_id,
                expected_version=expected_version,
                values=changes,
                not_found=ErrorCode.SCHEDULE_NOT_FOUND,
            )
        )
        self._audit(uow, updated, {"changes": {k: [getattr(current, k), getattr(updated, k)] for k in changes}})
        return updated

    async def _check_limit(self, uow: UnitOfWork, *, besides: UUID | None = None) -> None:
        if await self._schedules.count_enabled(uow, besides=besides) >= MAX_ENABLED_SCHEDULES:
            raise ProblemError(ErrorCode.SCHEDULE_LIMIT_REACHED, params={"limit": MAX_ENABLED_SCHEDULES})

    def _spec(self, kind: str) -> JobSpec[Any]:
        try:
            spec = (self._kinds or job_kinds.get()).get(kind)
        except UnknownJobKindError:
            raise _invalid("/kind", ErrorCode.SCHEDULE_KIND_INVALID) from None
        if not spec.schedulable:
            raise _invalid("/kind", ErrorCode.SCHEDULE_KIND_INVALID)
        return spec

    @staticmethod
    def _next(cron: str, timezone: str, after: datetime) -> datetime:
        try:
            following = cron_next(cron, timezone, after)
            crowded = fires_too_often(cron, timezone, after, minimum=MIN_INTERVAL)
        except CronError as exc:
            raise _invalid("/cron", ErrorCode.SCHEDULE_CRON_INVALID) from exc
        if crowded:
            raise _invalid("/cron", ErrorCode.SCHEDULE_TOO_FREQUENT)
        return following

    @staticmethod
    def _payload(spec: JobSpec[Any], payload: Mapping[str, JsonValue]) -> dict[str, Any]:
        """همان مدلی که handler می‌خواند؛ خطا همین‌جا دیده می‌شود، نه نیمه‌شب هنگام اجرا."""
        try:
            return dict(spec.payload_model.model_validate(dict(payload)).model_dump(mode="json"))
        except ValidationError as exc:
            errors = [
                FieldError(pointer="/".join(["/payload", *map(str, e["loc"])]), code=ErrorCode.VALIDATION_INVALID)
                for e in exc.errors(include_input=False, include_url=False, include_context=False)
            ]
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=errors) from None

    @staticmethod
    def _audit(uow: UnitOfWork, schedule: ScheduleOut, details: Mapping[str, Any]) -> None:
        uow.record_audit(
            AuditEntry(
                action="core.schedule.manage",
                resource_type="core.job_schedule",
                resource_id=schedule.id,
                details={"code": schedule.code, **details},
            )
        )
