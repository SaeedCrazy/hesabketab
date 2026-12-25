"""فرستادن پیامک و ایمیل اعلان (۰۲ §۵.۱۳، INV-NTF-03) و پاک‌سازی روزانهٔ پیامک‌های مانده.

کار را تریگر پایگاه داده با هر ردیف پیامک یا ایمیل می‌سازد و payload آن فقط شناسهٔ اعلان است. پیش از تماس، ردیف
`sending` می‌شود و بخش‌هایش از اعتبار کم؛ پس دو کار هم‌زمان همان اعتبار را خرج نمی‌کنند و اگر فرایند میان راه کشته شود
تلاش بعدی می‌داند که شاید پیام رفته باشد و اول می‌پرسد.

کلید یکتای پیام شناسهٔ همان اعلان است و هرگز عوض نمی‌شود.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

import structlog
from sqlalchemy import func

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.events.core import SmsSent
from hesabketab.core.api.notifications import NotificationService, ResourceRef
from hesabketab.core.domain.messages import Phrase
from hesabketab.core.domain.notifications import PARTS_KEY, Channel, sms_parts
from hesabketab.core.infra.identity_sms import SmsLookup, SmsOutcomeUnknownError, SmsRefusedError
from hesabketab.core.infra.notifications import NotificationRepository, SendRow
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobQueue, JobResult, JobSpec, QueueName
from hesabketab.kernel.jobs.schedules import ScheduleService
from hesabketab.kernel.time.clock import SystemClock, business_date

__all__ = [
    "NOTIFICATION_CLEANUP",
    "NOTIFICATION_SEND",
    "Outgoing",
    "SendIn",
    "SendJob",
    "SendResult",
    "clean_up",
    "ensure_notification_schedules",
    "tell_owners_of_support",
]

log = structlog.get_logger(__name__)
MAX_SENDS = 8
_FIRST_WAIT_S, _LONGEST_WAIT_S = 30, 3600
_LOST_AFTER = timedelta(days=1)  # بسیار بیش از فاصلهٔ دو تلاش
type Outcome = Literal["sent", "refused", "unknown", "asking", "withdrawn"]


class SendIn(Dto):
    notification_id: UUID


@dataclass(frozen=True, slots=True)
class Outgoing:
    id: UUID
    channel: Channel
    to: str = field(repr=False)
    subject: str = field(repr=False)
    text: str = field(repr=False)
    pattern: str | None
    params: dict[str, str] = field(repr=False)
    parts: int
    is_security: bool
    attempts: int
    doubtful: bool  # تلاش پیشین نتیجه‌اش را ثبت نکرده است
    withdrawn: bool = False  # مهلتش گذشته یا گیرنده دیگر عضو فعال نیست: فقط می‌پرسیم، نمی‌فرستیم


@dataclass(frozen=True, slots=True)
class SendResult:
    outcome: Outcome
    provider: str | None = None
    message_id: str | None = None


class SendJob:
    """`TwoPhaseJob`: هیچ تراکنشی منتظر سرویس‌دهنده نمی‌ماند."""

    def __init__(self) -> None:
        self._rows = NotificationRepository()
        self._notices = NotificationService(self._rows)

    async def prepare(self, uow: UnitOfWork, payload: SendIn, job: JobContext) -> Outgoing | None:
        row = await self._rows.lock_for_send(uow, payload.notification_id)
        if row is None or row.channel is Channel.IN_APP or row.status not in {"pending", "sending"}:
            return None  # پیش‌تر رفته، نگه داشته یا لغو شده است
        doubtful, withdrawn = row.status == "sending", await self._too_late(uow, row)
        if withdrawn and not doubtful:
            await self._rows.update(uow, row.id, {"status": "cancelled"})
            return None
        to = row.recipient_address
        if row.recipient_user_id is not None:
            to = await self._rows.address(uow, row.recipient_user_id, row.channel)
        if to is None or row.rendered_body is None:
            await self._fail(uow, row.id, "no_address" if to is None else "no_text")
            return None
        parts = 0
        if row.channel is Channel.SMS:
            parts = sms_parts(row.rendered_body, service_runtime().sms_limits)
            if not doubtful and not row.is_security and not await self._reserve(uow, row, parts):
                return None
        params = {**row.params, PARTS_KEY: parts} if parts else dict(row.params)
        await self._rows.update(uow, row.id, {"status": "sending", "attempts": row.attempts + 1, "params": params})
        templates = await self._rows.templates(uow, row.template_code)
        template = templates.get((row.channel, row.locale))
        return Outgoing(
            id=row.id,
            channel=row.channel,
            to=to,
            subject=row.rendered_subject or "",
            text=row.rendered_body,
            pattern=template.sms_pattern_code if template is not None else None,
            params={name: str(value) for name, value in row.params.items() if name != PARTS_KEY},
            parts=parts,
            is_security=row.is_security,
            attempts=row.attempts + 1,
            doubtful=doubtful,
            withdrawn=withdrawn,
        )

    async def _too_late(self, uow: UnitOfWork, row: SendRow) -> bool:
        if row.expires_at is not None and row.expires_at <= SystemClock().now():
            return True
        who = row.recipient_user_id
        return who is not None and not await self._rows.members(uow, [who])

    async def _reserve(self, uow: UnitOfWork, row: SendRow, parts: int) -> bool:
        """بخش‌های این پیام از اعتبار جا می‌گیرد؟ وگرنه پیام می‌ماند و کار بی‌خطا تمام می‌شود."""
        await self._rows.lock_credit(uow)
        credit = await self._rows.credit(uow, prepaid=service_runtime().prepaid_sms)
        if credit.allows(parts):
            return True
        await self._rows.update(uow, row.id, {"status": "held", "held_reason": "sms_credit_exhausted"})
        await self._notices.warn_no_credit(uow, credit)
        return False

    async def call(self, prepared: Outgoing, job: JobContext) -> SendResult:
        """هر پایان یک نتیجهٔ ثبت‌شده است. خطایی که فرستنده قولش را نداده یعنی «معلوم نیست رفته یا نه»: نوبت بعد اول
        می‌پرسد و پس از هشت نوبت پیام `failed` است، نه `sending` ابدی با اعتبار خرج‌شده."""
        key = str(prepared.id)
        try:
            if prepared.doubtful:
                found = await self._find(prepared, key)
                if found is not None:
                    return found
                if prepared.withdrawn:
                    return SendResult("withdrawn")
            return await self._send(prepared, key)
        except SmsRefusedError:
            return SendResult("refused")
        except Exception as exc:  # noqa: BLE001 — متن خطا شاید شماره داشته باشد؛ فقط نوعش می‌آید
            if not isinstance(exc, SmsOutcomeUnknownError):
                log.error("notification_sender_fault", notification_id=key, reason=type(exc).__name__)
            final = isinstance(exc, SmsOutcomeUnknownError) and exc.final
            return SendResult("unknown" if final or prepared.attempts >= MAX_SENDS else "asking")

    @staticmethod
    async def _find(prepared: Outgoing, key: str) -> SendResult | None:
        sms: object = service_runtime().sms
        if prepared.channel is not Channel.SMS or not isinstance(sms, SmsLookup):
            raise SmsOutcomeUnknownError("this channel cannot look up a message", final=True)
        found = await sms.find(key)
        return SendResult("sent", found.provider, found.message_id) if found is not None else None

    @staticmethod
    async def _send(prepared: Outgoing, key: str) -> SendResult:
        runtime = service_runtime()
        if prepared.channel is Channel.EMAIL:
            if runtime.email is None:
                raise SmsRefusedError("e-mail is off")
            message_id = await runtime.email.send(prepared.to, prepared.subject, prepared.text, key)
            return SendResult("sent", "email", message_id)
        if runtime.sms is None:
            raise SmsRefusedError("this process has no SMS sender")
        if prepared.pattern is not None:
            sent = await runtime.sms.send_pattern(prepared.to, prepared.pattern, prepared.params, key)
        else:
            sent = await runtime.sms.send_text(prepared.to, prepared.text, key)
        return SendResult("sent", sent.provider, sent.message_id)

    async def finish(
        self, uow: UnitOfWork, payload: SendIn, prepared: Outgoing, result: SendResult, job: JobContext
    ) -> JobResult:
        row = await self._rows.lock_for_send(uow, prepared.id)
        if row is None or row.status != "sending":
            return {"outcome": "superseded"}
        if result.outcome == "sent":
            values = {"status": "sent", "sent_at": func.now(), "provider": result.provider, "last_error": None}
            await self._rows.update(uow, row.id, {**values, "provider_message_id": result.message_id})
            if prepared.channel is Channel.SMS:
                await self._count(uow, prepared)
        elif result.outcome == "asking":
            await self._again(uow, prepared)  # ردیف `sending` می‌ماند؛ تلاش بعدی اول می‌پرسد
        elif result.outcome == "unknown":
            await self._fail(uow, row.id, "outcome_unknown")
            await self._tell_owners(uow, prepared)
        else:  # پیام نرفته است و بخش‌هایش آزاد می‌شود
            unspent = {name: value for name, value in row.params.items() if name != PARTS_KEY}
            again = result.outcome == "refused" and prepared.attempts < MAX_SENDS
            status = "pending" if again else "cancelled" if result.outcome == "withdrawn" else "sending"
            await self._rows.update(uow, row.id, {"status": status, "params": unspent})
            if again:
                await self._again(uow, prepared)
            elif result.outcome == "refused":
                await self._fail(uow, row.id, "refused")
                await self._tell_owners(uow, prepared)
        return {"outcome": result.outcome}

    async def _count(self, uow: UnitOfWork, prepared: Outgoing) -> None:
        uow.record_event(
            SmsSent(notification_id=prepared.id, parts=prepared.parts, security=prepared.is_security),
            aggregate_type="core.notification",
            aggregate_id=prepared.id,
        )
        if not prepared.is_security:
            credit = await self._rows.credit(uow, prepaid=service_runtime().prepaid_sms)
            await self._notices.warn_low_credit(uow, credit)

    async def _again(self, uow: UnitOfWork, prepared: Outgoing) -> None:
        """کار تازه برای همان اعلان؛ کلید هر نوبت جداست، چون کار همین نوبت هنوز در حال اجراست."""
        wait = timedelta(seconds=min(_FIRST_WAIT_S * 4 ** (prepared.attempts - 1), _LONGEST_WAIT_S))
        await JobQueue().enqueue(
            uow,
            NOTIFICATION_SEND,
            SendIn(notification_id=prepared.id),
            run_after=SystemClock().now() + wait,
            dedupe_key=f"ntf:{prepared.id}:{prepared.attempts}",
        )

    async def _fail(self, uow: UnitOfWork, notification_id: UUID, code: str) -> None:
        await self._rows.update(uow, notification_id, {"status": "failed", "last_error": {"code": code}})
        log.warning("notification_failed", notification_id=str(notification_id), reason=code)

    async def _tell_owners(self, uow: UnitOfWork, prepared: Outgoing) -> None:
        """روزی یک خبر، نه یکی برای هر پیام: سرویس‌دهندهٔ خراب صدها پیام ناموفق دارد."""
        kind = Phrase(f"core.work.{prepared.channel.value}")
        day = business_date(SystemClock())
        await self._notices.notify_owners(
            uow,
            category="core.system",
            template_code="core.job_dead",
            params={"kind": kind, "attempts": prepared.attempts},
            resource=ResourceRef("core.notification", prepared.id),
            dedupe_key=f"core.notification_failed:{prepared.channel.value}:{day.isoformat()}",
        )


NOTIFICATION_SEND = JobSpec(
    kind="core.notification.send",
    queue=QueueName.NOTIFY,
    payload_model=SendIn,
    handler=SendJob(),
    max_attempts=MAX_SENDS,
    read_only_tenant="write",
)


class CleanUpIn(Dto):
    """بی ورودی."""


async def clean_up(uow: UnitOfWork, payload: CleanUpIn, job: JobContext) -> dict[str, Any]:
    lost = await NotificationRepository().give_up_lost(uow, older_than=_LOST_AFTER)
    return {"released": await NotificationService().release_held(uow), "lost": lost}


NOTIFICATION_CLEANUP = JobSpec(
    kind="core.notification.cleanup", queue=QueueName.MAINTENANCE, payload_model=CleanUpIn, handler=clean_up
)


async def ensure_notification_schedules(uow: UnitOfWork) -> None:
    """زمان‌بندی سامانه‌ای هر مستأجر. ساخت مستأجر آن را صدا می‌زند؛ تکرارش بی‌اثر است."""
    await ScheduleService().ensure(
        uow, code="core.notification.cleanup", kind=NOTIFICATION_CLEANUP.kind, cron="20 5 * * *", payload={},
        is_system=True,
    )  # fmt: skip


async def tell_owners_of_support(uow: UnitOfWork, event: EventEnvelope) -> None:
    """مشترک `core.notification.impersonation_notice`: کانال‌های دیگرِ همان خبری که تریگر پایگاه داده درون‌برنامه نوشته است
    (۰۲ §۵.۱۵). کلید همان است، پس خبر درون‌برنامه دو بار نمی‌آید."""
    session = await NotificationRepository().support_session(uow, event.aggregate_id)
    if session is None:
        return
    said = {"staff": session.staff_display_name, "until": session.expires_at}
    # الگوی ثبت‌شدهٔ پیامک متن آزاد نمی‌پذیرد و دلیل کارمند جای پیامک را چند برابر می‌کند؛ دلیل در خبر درون‌برنامه است
    for params, channels in (
        (said | {"reason": session.reason}, {Channel.IN_APP, Channel.EMAIL}),
        (said, {Channel.SMS}),
    ):
        await NotificationService().notify_owners(
            uow,
            category="core.support",
            template_code="core.impersonation_start",
            params=params,
            channels=channels,
            dedupe_key=f"core.impersonation_start:{event.aggregate_id}",
        )
