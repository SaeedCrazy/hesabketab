"""رویدادهای ماژول core. هر ناحیه رویداد خودش را این‌جا می‌افزاید؛ درون یک `VERSION` فقط فیلد اختیاری اضافه می‌شود."""

from __future__ import annotations

from typing import ClassVar, Literal
from uuid import UUID

from hesabketab.contracts.events import DomainEvent

__all__ = [
    "AuditChainBroken",
    "AuditCheckpointCreated",
    "AuthzChanged",
    "DeviceActivated",
    "DeviceRevoked",
    "JobDeadLettered",
    "MemberInvited",
    "MemberJoined",
    "MemberRemoved",
    "MemberSuspended",
    "NumberReservationClosed",
    "SettingChanged",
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
