"""رویدادهای ماژول core. هر ناحیه رویداد خودش را این‌جا می‌افزاید؛ درون یک `VERSION` فقط فیلد اختیاری اضافه می‌شود."""

from __future__ import annotations

from typing import ClassVar, Literal
from uuid import UUID

from hesabketab.contracts.dto import Dto, IsoTimestamp
from hesabketab.contracts.events import DomainEvent

__all__ = [
    "ApprovalApproved",
    "ApprovalCancelled",
    "ApprovalExpired",
    "ApprovalRejected",
    "ApprovalRequested",
    "AttachmentScanned",
    "AuditChainBroken",
    "AuditCheckpointCreated",
    "AuthzChanged",
    "DataRequestCompleted",
    "DeviceActivated",
    "DeviceRevoked",
    "ExportCompleted",
    "ExportFailed",
    "ImpersonationEnded",
    "ImpersonationStarted",
    "JobDeadLettered",
    "MemberInvited",
    "MemberJoined",
    "MemberRemoved",
    "MemberSuspended",
    "NumberReservationClosed",
    "SettingChanged",
    "SmsSent",
    "SupportAccessGranted",
    "SupportAccessRevoked",
    "TenantDesiredStateApplied",
    "TenantProvisioned",
    "WebhookEndpointDisabled",
    "WebhookEndpointTested",
]


class JobDeadLettered(DomainEvent):
    """کاری پس از آخرین تلاش `dead` شد. aggregate همان کار است."""

    EVENT_TYPE: ClassVar[str] = "core.job.dead_lettered"

    job_id: UUID
    kind: str
    attempts: int


class AuditCheckpointCreated(DomainEvent):
    """نتیجهٔ راستی‌آزمایی زنجیرهٔ ممیزی ثبت شد. aggregate همان checkpoint است و لنگر بیرونی از همین ساخته می‌شود."""

    EVENT_TYPE: ClassVar[str] = "core.audit.checkpoint_created"

    chain_no: int
    seq: int
    hash: str  # hash ردیف seq، شانزده‌شانزدهی
    result: Literal["ok", "broken"]


class AuditChainBroken(DomainEvent):
    """زنجیرهٔ ممیزی ناهمخوانی دارد؛ هشدار بحرانی. aggregate خود مستأجر است.

    بی checkpoint هم می‌آید: اگر آخرین ردیف‌ها حذف شده باشند، ردیفی برای checkpoint نمانده است.
    """

    EVENT_TYPE: ClassVar[str] = "core.audit.chain_broken"

    chain_no: int
    seq: int  # نخستین جای ناهمخوان
    hash: str | None  # hash سر زنجیره هنگام راستی‌آزمایی؛ None یعنی سر زنجیره حذف شده است
    result: Literal["broken"] = "broken"
    problem: str  # نخستین ناهمخوانی، مثل row_hash_mismatch
    problem_count: int


class NumberReservationClosed(DomainEvent):
    """بازهٔ شمارهٔ یک دستگاه بسته شد و شماره‌های مصرف‌نشده باطل شدند. aggregate همان رزرو است."""

    EVENT_TYPE: ClassVar[str] = "core.number.reservation_closed"

    reservation_id: UUID
    series_id: UUID
    voided_count: int


class SettingChanged(DomainEvent):
    """مقدار یک تنظیم در یک سطح عوض یا برداشته شد. مقدار در رویداد نیست؛ گیرنده آن را می‌خواند."""

    EVENT_TYPE: ClassVar[str] = "core.setting.changed"

    key: str
    level: Literal["tenant", "company", "branch", "user"]
    company_id: UUID | None = None
    branch_id: UUID | None = None
    user_id: UUID | None = None
    version: int


class MemberInvited(DomainEvent):
    """aggregate رویدادهای عضو همان عضویت است. نام و شماره در رویداد نیست؛ گیرنده آن‌ها را با شناسه می‌خواند.

    شناسهٔ کاربر هم نیست: تا پذیرش دعوت، کسب‌وکار نباید بفهمد این شماره از پیش حساب داشته است.
    """

    EVENT_TYPE: ClassVar[str] = "core.member.invited"

    membership_id: UUID


class MemberJoined(DomainEvent):
    """عضو فعال شد: دعوت را پذیرفت، از تعلیق برگشت یا حساب سرویس ساخته شد."""

    EVENT_TYPE: ClassVar[str] = "core.member.joined"

    membership_id: UUID
    user_id: UUID


class MemberSuspended(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.member.suspended"

    membership_id: UUID
    user_id: UUID


class MemberRemoved(DomainEvent):
    """عضو حذف شد، یا دعوتی که هنوز پذیرفته نشده بود پس گرفته شد؛ در حالت دوم `user_id` تهی است."""

    EVENT_TYPE: ClassVar[str] = "core.member.removed"

    membership_id: UUID
    user_id: UUID | None


class AuthzChanged(DomainEvent):
    """دسترسی مؤثر کسانی عوض شد؛ کش مجوز باید دور ریخته شود. `ids` شناسهٔ نقش‌ها، انتساب‌ها یا عضویت‌هاست."""

    EVENT_TYPE: ClassVar[str] = "core.authz.changed"

    scope: Literal["role", "assignment", "membership"]
    ids: tuple[UUID, ...]


class _ApprovalRef(Dto):
    """فیلدهای مشترک رویدادهای درخواست تأیید. aggregate همان درخواست است؛ ماژول صاحب سند `subject_type` را می‌خواند."""

    request_id: UUID
    subject_type: str
    subject_id: UUID
    company_id: UUID


class ApprovalRequested(_ApprovalRef, DomainEvent):
    """یک گام تأیید باز شد: گام ۱ با ساخت درخواست و هر گام بعد با پر شدن حد نصاب گام پیش. تأییدکنندگانش خبر می‌شوند."""

    EVENT_TYPE: ClassVar[str] = "core.approval.requested"

    step_no: int = 1


class ApprovalApproved(_ApprovalRef, DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.approval.approved"


class ApprovalRejected(_ApprovalRef, DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.approval.rejected"


class ApprovalCancelled(_ApprovalRef, DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.approval.cancelled"


class ApprovalExpired(_ApprovalRef, DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.approval.expired"


class DeviceActivated(DomainEvent):
    """دستگاه کلیدش را ثبت کرد. aggregate همان دستگاه است."""

    EVENT_TYPE: ClassVar[str] = "core.device.activated"

    device_id: UUID
    kind: str
    branch_id: UUID | None


class DeviceRevoked(DomainEvent):
    """دستگاه باطل یا گم شد؛ نشست‌ها و توکن‌هایش همان لحظه مرده‌اند. aggregate همان دستگاه است."""

    EVENT_TYPE: ClassVar[str] = "core.device.revoked"

    device_id: UUID
    kind: str
    branch_id: UUID | None
    status: Literal["revoked", "lost"]


class SmsSent(DomainEvent):
    """یک پیامک خط پلتفرم رفت؛ مصرف برای صفحهٔ کنترل (۰۹ §۵-۱۱). شماره و متن در آن نیست. aggregate خود اعلان است، و
    برای کد ورود چالش همان کد."""

    EVENT_TYPE: ClassVar[str] = "core.sms.sent"

    notification_id: UUID | None = None
    parts: int
    security: bool  # از سهمیهٔ پلتفرم؛ از اعتبار مشتری کم نمی‌شود (D3-5)


class AttachmentScanned(DomainEvent):
    """بررسی ضدویروس یک پیوست تمام شد. نام و نوع فایل در آن نیست. aggregate همان پیوست است."""

    EVENT_TYPE: ClassVar[str] = "core.attachment.scanned"

    attachment_id: UUID
    status: Literal["clean", "infected", "scan_failed"]


class WebhookEndpointDisabled(DomainEvent):
    """مقصد webhook یک هفته پیوسته جواب نداد و خاموش شد. aggregate همان endpoint است."""

    EVENT_TYPE: ClassVar[str] = "core.webhook_endpoint.disabled"

    endpoint_id: UUID
    reason: str


class WebhookEndpointTested(DomainEvent):
    """پیام آزمایشی به خواست مدیر؛ فقط به همان endpoint می‌رود و در فهرست رویدادهای انتخابی نیست."""

    EVENT_TYPE: ClassVar[str] = "core.webhook_endpoint.tested"
    SUBSCRIBABLE: ClassVar[bool] = False

    endpoint_id: UUID


class TenantProvisioned(DomainEvent):
    """همهٔ ماژول‌ها کسب‌وکار تازه را راه انداختند؛ پاسخ فرمان `tenant.provision` به صفحهٔ کنترل همین است. aggregate خود
    مستأجر است."""

    EVENT_TYPE: ClassVar[str] = "core.tenant.provisioned"

    command_id: UUID
    tenant_id: UUID
    owner_user_id: UUID
    company_id: UUID


class TenantDesiredStateApplied(DomainEvent):
    """نسخهٔ تازهٔ سند `hkstate/1` اعمال شد. aggregate خود مستأجر است؛ جزئیات تغییر حق استفاده در ممیزی است."""

    EVENT_TYPE: ClassVar[str] = "core.tenant.desired_state_applied"

    version: int
    status: str
    kid: str


class SupportAccessGranted(DomainEvent):
    """مدیر کسب‌وکار اجازهٔ ورود پشتیبانی داد. صفحهٔ کنترل رضایت را از همین آینه می‌کند (۰۹ §۵-۱۳)؛ متن دلیل فقط در خود
    کسب‌وکار می‌ماند. aggregate همان رضایت است."""

    EVENT_TYPE: ClassVar[str] = "core.support_access.granted"

    grant_id: UUID
    grantee_kind: Literal["platform_support", "reseller"]
    access_mode: Literal["read_only", "read_write"]
    max_session_minutes: int
    starts_at: IsoTimestamp
    expires_at: IsoTimestamp
    revoked_at: IsoTimestamp | None


class SupportAccessRevoked(SupportAccessGranted):
    """همان رضایت پس از پس گرفتن؛ payload یکی است تا ترتیب رسیدن دو رویداد مهم نباشد."""

    EVENT_TYPE: ClassVar[str] = "core.support_access.revoked"


class ImpersonationStarted(DomainEvent):
    """پشتیبانی با رضایت وارد شد. خبر مالکان و پاسخ به صفحهٔ کنترل از همین است. aggregate خود جلسه است."""

    EVENT_TYPE: ClassVar[str] = "core.impersonation.started"

    session_id: UUID
    grant_id: UUID
    staff_id: UUID
    mode: Literal["read_only", "read_write"]
    reason: str


class ImpersonationEnded(DomainEvent):
    """جلسهٔ پشتیبانی تمام شد؛ `reason` می‌گوید چرا: پایان کار، تمام شدن مهلت یا پس گرفتن رضایت."""

    EVENT_TYPE: ClassVar[str] = "core.impersonation.ended"

    session_id: UUID
    grant_id: UUID
    staff_id: UUID
    mode: Literal["read_only", "read_write"]
    reason: str


class ExportCompleted(DomainEvent):
    """بستهٔ `.hkx` ساخته، امضا و نگه داشته شد. محتوا، اندازه و کلید در ردیف خود صدور است، نه در رویداد."""

    EVENT_TYPE: ClassVar[str] = "core.export.completed"

    export_id: UUID
    purpose: str


class ExportFailed(DomainEvent):
    """ساخت بسته پس از همهٔ تلاش‌ها شکست خورد؛ `code` از کاتالوگ خطاست."""

    EVENT_TYPE: ClassVar[str] = "core.export.failed"

    export_id: UUID
    purpose: str
    code: str


class DataRequestCompleted(DomainEvent):
    """درخواست دادهٔ شخصی اجرا شد. شخص موضوع درخواست در رویداد نیست؛ فقط شناسهٔ درخواست."""

    EVENT_TYPE: ClassVar[str] = "core.data_request.completed"

    request_id: UUID
    request_type: Literal["access", "export", "erase", "rectify"]
