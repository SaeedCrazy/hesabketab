"""زمان‌بندی مستأجر: ثبت بی‌اثر در تکرار و ویرایش (۰۲ §۵.۱۲؛ INV-JOB-05، INV-JOB-07)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import text

from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.jobs.cron import JalaliFilter, cron_next
from hesabketab.kernel.jobs.registry import JobRegistry, job_kinds
from hesabketab.kernel.jobs.spec import JobSpec
from hesabketab.kernel.time.clock import TEHRAN

__all__ = ["USER_CODE_PREFIX", "ScheduleService"]

USER_CODE_PREFIX = "user."  # کدهایی که مدیر مستأجر می‌سازد؛ ماژول‌ها از آن استفاده نمی‌کنند

_NOW = text("SELECT now()")
_BY_CODE = text("""
  SELECT id, cron, timezone, next_fire_at, last_fired_at, is_system, is_enabled FROM core.job_schedule
   WHERE tenant_id = core.current_tenant_id() AND code = :code FOR UPDATE""")
_INSERT = text("""
  INSERT INTO core.job_schedule
         (tenant_id, code, kind, queue, cron, timezone, jalali_filter, payload, next_fire_at, max_attempts, is_system,
          created_by)
  VALUES (core.current_tenant_id(), :code, :kind, :queue, :cron, :timezone, :jalali_filter, CAST(:payload AS jsonb),
          :next_fire_at, :max_attempts, :is_system, CAST(:created_by AS uuid))
  ON CONFLICT (tenant_id, code) DO NOTHING
  RETURNING id""")
_UPDATE = text("""
  UPDATE core.job_schedule SET
         kind = :kind, queue = :queue, cron = :cron, timezone = :timezone, jalali_filter = :jalali_filter,
         payload = CAST(:payload AS jsonb), next_fire_at = :next_fire_at, max_attempts = :max_attempts,
         is_system = :is_system, is_enabled = :is_enabled
   WHERE tenant_id = core.current_tenant_id() AND id = :id
     AND (kind, queue, cron, timezone, jalali_filter, payload, max_attempts, is_system, is_enabled)
         IS DISTINCT FROM (:kind, :queue, :cron, :timezone, :jalali_filter, CAST(:payload AS jsonb),
                           CAST(:max_attempts AS integer), CAST(:is_system AS boolean),
                           CAST(:is_enabled AS boolean))""")


def next_turn(cron: str, timezone: str, *, now: datetime, last_fired_at: datetime | None) -> datetime:
    """نوبت بعدی پس از ویرایش: پس از اکنون و پس از آخرین نوبت اجراشده، تا نوبتی دو بار اجرا نشود."""
    return cron_next(cron, timezone, now if last_fired_at is None else max(now, last_fired_at))


class ScheduleService:
    """زمان‌بندی‌هایی که خود ماژول‌ها می‌سازند (`ensure`). ویرایش کاربر از `/core/schedules` است."""

    def __init__(self, kinds: JobRegistry | None = None) -> None:
        self._kinds = kinds

    def spec(self, kind: str) -> JobSpec[Any]:
        return (self._kinds or job_kinds.get()).get(kind)

    async def ensure(
        self,
        uow: UnitOfWork,
        *,
        code: str,
        kind: str,
        cron: str,
        timezone: str = TEHRAN,
        jalali_filter: JalaliFilter | None = None,
        payload: Mapping[str, Any] | None = None,
        is_system: bool,
    ) -> UUID:
        """زمان‌بندی `code` را همین می‌کند؛ تکرارش اثری ندارد و نوبت بعدی را جابه‌جا نمی‌کند.

        خاموش بودنی که مدیر خواسته دست نمی‌خورد. نوبت فقط وقتی از نو حساب می‌شود که cron یا منطقهٔ زمانی عوض شود.

        `is_system=True` یعنی مدیر مستأجر آن را نمی‌بیند و خاموش نمی‌کند؛ پس اگر ردیف تا کنون مال مدیر بوده، روشن هم می‌شود
        و ممیزی می‌ماند. وگرنه زمان‌بندی خاموشی می‌ماند که هیچ‌کس آن را نمی‌بیند.
        """
        if code.startswith(USER_CODE_PREFIX):
            raise ValueError(f"schedule code {code!r} belongs to the tenant administrator")
        spec = self.spec(kind)
        body = spec.payload_model.model_validate(dict(payload or {})).model_dump(mode="json")
        values: dict[str, Any] = {
            "code": code,
            "kind": kind,
            "queue": spec.queue.value,
            "cron": " ".join(cron.split()),
            "timezone": timezone,
            "jalali_filter": jalali_filter,
            "payload": canonical_json(body),
            "max_attempts": spec.max_attempts,
            "is_system": is_system,
        }
        now = cast("datetime", await uow.session.scalar(_NOW))
        first = cron_next(cron, timezone, now)
        created = await uow.session.scalar(
            _INSERT, values | {"next_fire_at": first, "created_by": uow.ctx.principal.user_id}
        )
        if created is not None:
            return cast("UUID", created)
        row = (await uow.session.execute(_BY_CODE, {"code": code})).mappings().one()
        moved = (row["cron"], row["timezone"]) != (values["cron"], timezone)
        taken = is_system and not row["is_system"]
        woken = taken and not row["is_enabled"]
        turn = row["next_fire_at"]
        if moved or woken:
            turn = next_turn(cron, timezone, now=now, last_fired_at=row["last_fired_at"])
        del values["code"]
        change = {"id": row["id"], "next_fire_at": turn, "is_enabled": row["is_enabled"] or taken}
        await uow.session.execute(_UPDATE, values | change)
        if taken:
            details = {"code": code, "taken_by_system": True, "was_enabled": row["is_enabled"]}
            uow.record_audit(
                AuditEntry(
                    action="core.schedule.manage",
                    resource_type="core.job_schedule",
                    resource_id=row["id"],
                    details=details,
                )
            )
        return cast("UUID", row["id"])
