"""پیام‌هایی که هویت می‌فرستد (درزهای §S04): شمار بخش پیامک مستقیم، اعلان ورود تازه و دعوت.

کد ورود و پیوند دعوت پس از COMMIT و بیرون از صف کار می‌روند و هرگز در پایگاه داده نیستند؛ این‌جا فقط مصرفشان می‌ماند.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func

from hesabketab.contracts.events.core import SmsSent
from hesabketab.core.api.notifications import NotificationService, Recipient
from hesabketab.core.domain.messages import CATALOGUE, Phrase
from hesabketab.core.domain.notifications import PARTS_KEY, Channel, sms_parts
from hesabketab.core.infra.identity_sms import SmsOutcomeUnknownError, SmsRefusedError
from hesabketab.core.infra.notifications import NotificationRepository
from hesabketab.core.infra.notifications_runtime import service_runtime, service_runtime_or_none
from hesabketab.kernel.context import RequestContext, TenantRef, TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.time.clock import SystemClock

__all__ = [
    "announce_login",
    "count_login_code",
    "email_available",
    "reserve_invitation_sms",
    "send_invitation_email",
    "settle_invitation_sms",
]

log = structlog.get_logger(__name__)
_OTP_TEMPLATE = ("core.otp", Channel.SMS, "fa-IR")
_INVITATION_WORDS = 40  # متن ثابت الگوی دعوت نزد سرویس‌دهنده؛ پیوند آن بیشتر جا می‌گیرد


async def count_login_code(tenant: TenantRef, reference: UUID, code: str) -> None:
    """مصرف پیامک کدی که رفته است، در تراکنش خود سامانه: گیرندهٔ کد شاید هنوز عضو این کسب‌وکار نباشد. از سهمیهٔ پلتفرم است
    و از اعتبار مشتری کم نمی‌شود (D3-5)؛ `code` فقط طول پیام را می‌گوید."""
    runtime = service_runtime_or_none()
    if runtime is None or not tenant.status.writable:
        return
    async with unit_of_work(_system(tenant, reference), TxMode.WRITE) as uow:
        name, channel, locale = _OTP_TEMPLATE
        template = (await NotificationRepository().templates(uow, name)).get((channel, locale))
        text = template.body.replace("{code}", code) if template is not None else code
        _record_sent(uow, reference, sms_parts(text, runtime.sms_limits), security=True)


async def reserve_invitation_sms(uow: UnitOfWork, invitation_id: UUID, link: str, *, recipient: UUID) -> None:
    """بخش‌های پیامک دعوت در همان تراکنش دعوت از اعتبار کم می‌شود. اعتبار نیست: دعوت ساخته نمی‌شود و دعوت‌کننده همان لحظه
    می‌داند. پیامی که پیوندش در پایگاه داده نیست نمی‌تواند مثل پیامک‌های دیگر منتظر شارژ بماند."""
    runtime, rows = service_runtime_or_none(), NotificationRepository()
    if runtime is None:
        return
    parts = sms_parts("\N{ARABIC LETTER BEH}" * _INVITATION_WORDS + link, runtime.sms_limits)
    await rows.lock_credit(uow)
    if not (await rows.credit(uow, prepaid=runtime.prepaid_sms)).allows(parts):
        raise ProblemError(ErrorCode.NOTIFICATION_SMS_CREDIT_EXHAUSTED)
    row = {
        "id": uuid7(),
        "category": "core.system",
        "template_code": "core.invitation",
        "channel": Channel.SMS.value,
        "recipient_user_id": recipient,
        "params": {PARTS_KEY: parts},  # نه پیوند و نه شماره
        "status": "sending",
        "attempts": 1,
        "dedupe_key": _invitation_key(invitation_id),
    }
    await rows.add(uow, [row])


async def settle_invitation_sms(tenant: TenantRef, invitation_id: UUID, *, sent: bool) -> None:
    """نتیجهٔ همان پیامک. نرفته بود، بخش‌هایش به اعتبار برمی‌گردد. اگر فرایند پیش از این کشته شود، کار روزانهٔ پاک‌سازی
    تکلیف ردیف را روشن می‌کند."""
    runtime, rows = service_runtime_or_none(), NotificationRepository()
    if runtime is None or not tenant.status.writable:
        return
    async with unit_of_work(_system(tenant, invitation_id), TxMode.WRITE) as uow:
        key = _invitation_key(invitation_id)
        reserved = (await rows.by_dedupe(uow, [key])).get(key)
        row = await rows.lock_for_send(uow, reserved) if reserved is not None else None
        if row is None or row.status != "sending":
            return
        if not sent:
            failed: dict[str, Any] = {"status": "failed", "params": {}, "last_error": {"code": "refused"}}
            await rows.update(uow, row.id, failed)
            return
        await rows.update(uow, row.id, {"status": "sent", "sent_at": func.now()})
        _record_sent(uow, invitation_id, row.params[PARTS_KEY], security=False)
        await NotificationService(rows).warn_low_credit(uow, await rows.credit(uow, prepaid=runtime.prepaid_sms))


def _invitation_key(invitation_id: UUID) -> str:
    return f"core.invitation:{invitation_id}"


def _system(tenant: TenantRef, reference: UUID) -> RequestContext:
    return RequestContext.system(tenant, request_id=str(reference))


def _record_sent(uow: UnitOfWork, reference: UUID, parts: int, *, security: bool) -> None:
    event = SmsSent(parts=parts, security=security)
    uow.record_event(event, aggregate_type="core.notification", aggregate_id=reference)


async def announce_login(context: RequestContext, session_id: UUID, *, client: str) -> None:
    """خبر «ورود جدید» به خود کاربر، در تراکنش جدای پس از نشست: توکن پیش از این ساخته شده و شکست این خبر نباید آن را از
    کاربر بگیرد. در مستأجر فقط‌خواندنی رویداد امنیتی `login_succeeded` می‌ماند."""
    user_id, tenant = context.principal.user_id, context.tenant
    if user_id is None or tenant is None or not tenant.status.writable:
        return
    name = f"core.client.{client}"
    try:
        async with unit_of_work(context, TxMode.WRITE) as uow:
            await NotificationService().notify(
                uow,
                category="core.security",
                template_code="core.new_login",
                params={
                    "client": Phrase(name if name in CATALOGUE else "core.client.web"),
                    "time": SystemClock().now(),
                },
                recipients=[Recipient(user_id=user_id)],
                dedupe_key=f"core.new_login:{session_id}",
            )
    except Exception as exc:  # noqa: BLE001 — نشست کاربر commit شده است
        log.error("login_notice_failed", session_id=str(session_id), reason=type(exc).__name__)


def email_available() -> bool:
    runtime = service_runtime_or_none()
    return runtime is not None and runtime.email is not None


async def send_invitation_email(address: str, link: str, invitation_id: UUID, *, locale: str) -> bool:
    """پس از COMMIT، به زبان کسب‌وکار دعوت‌کننده: گیرنده هنوز حساب و زبانی ندارد. پیوند فقط در همین تابع است؛ شکست در لاگ
    بی نشانی و بی پیوند می‌آید."""
    email = service_runtime().email
    if email is None:
        return False
    subject, body = (Phrase(f"core.invitation.{part}").say(locale) for part in ("subject", "body"))
    try:
        await email.send(address, subject, body.replace("{link}", link), str(invitation_id))
    except (SmsRefusedError, SmsOutcomeUnknownError) as exc:
        log.warning("invitation_email_failed", invitation_id=str(invitation_id), reason=type(exc).__name__)
        return False
    return True
