"""اعلان (۰۲ §۵.۱۳): نوشتن در تراکنش فراخوان، صندوق کاربر، ترجیح‌ها، قالب کسب‌وکار و اعتبار پیامک.

`notify` چیزی نمی‌فرستد. ردیف پیامک و ایمیل با تریگر پایگاه داده در همان تراکنش یک کار ارسال می‌سازد؛ پس اگر فرمان
برگردد پیامی هم نمی‌رود. کد ورود از این راه نمی‌آید (تصمیم §S04): کد هرگز در پایگاه داده نیست.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from hashlib import sha256
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, field_validator, model_validator
from sqlalchemy import Select, func

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.identity_sessions import actor_id
from hesabketab.core.api.settings import SettingKey, SettingsService
from hesabketab.core.domain.notifications import (
    Channel,
    DisplayUnit,
    Locale,
    ParamValue,
    SmsCredit,
    TemplateFaultError,
    channels_for,
    check_template,
    render,
    sms_parts,
    stored_param,
)
from hesabketab.core.infra.notifications import CategoryRow, NotificationRepository, TemplateDef
from hesabketab.core.infra.notifications_email import EmailSender, EmailSenderFactory, email_senders
from hesabketab.core.infra.notifications_runtime import (
    configure_services,
    open_services,
    service_runtime,
    service_runtime_or_none,
)
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Money
from hesabketab.kernel.sse import SseEvent, current_sse_hub
from hesabketab.kernel.text import fa_normalize_text

__all__ = [
    "Channel",
    "EmailSender",
    "EmailSenderFactory",
    "NotificationMarkIn",
    "NotificationMarkOut",
    "NotificationOut",
    "NotificationPreferenceIn",
    "NotificationPreferenceOut",
    "NotificationPreferencesIn",
    "NotificationPreferencesOut",
    "NotificationService",
    "NotificationTemplateIn",
    "NotificationTemplateOut",
    "NotificationTemplateService",
    "Recipient",
    "ResourceRef",
    "business_locale",
    "configure_services",
    "email_senders",
    "open_services",
]

SSE_TOPIC = "notification"
SELF = "core.notification.self"
MANAGE_TEMPLATES = "core.notification.template.manage"
_LOCALE = SettingKey.enum("core.locale", Locale)
_UNIT = SettingKey.enum("core.amount_display_unit", DisplayUnit)
_SMS_ENABLED = SettingKey.boolean("core.notification.sms_enabled")
_WARN_PERCENT = SettingKey.integer("core.notification.sms_credit_warn_percent")
_RELEASE_BATCH = 500


@dataclass(frozen=True, slots=True)
class Recipient:
    """عضو کسب‌وکار، یا نشانی کسی که حساب ندارد (موبایل یا ایمیل). نشانی عضو هرگز در ردیف اعلان نوشته نمی‌شود."""

    user_id: UUID | None = None
    address: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.user_id is None) == (self.address is None):
            raise ValueError("a recipient is either a member or an address")


@dataclass(frozen=True, slots=True)
class ResourceRef:
    """چیزی که اعلان دربارهٔ آن است؛ صفحه از روی آن پیوند می‌سازد."""

    type: str  # "sales.invoice"
    id: UUID


class NotificationOut(Dto):
    id: UUID
    category: str
    template_code: str
    title: str | None
    body: str
    resource_type: str | None
    resource_id: UUID | None
    created_at: AwareDatetime
    read_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        title, body = row["rendered_subject"], row["rendered_body"]
        if body is None:
            title, body = _late_text(row)
        kept = {name: row[name] for name in cls.model_fields if name not in {"title", "body"}}
        return cls(**kept, title=title, body=body)


def _late_text(row: Mapping[Any, Any]) -> tuple[str | None, str]:
    """متن ردیفی که پایگاه داده ساخته است. قالبی که دیگر نیست خود کدش را نشان می‌دهد، نه خطای صفحه."""
    params = {name: value for name, value in row["params"].items() if isinstance(value, str | int)}
    variables, locale = row["variables"] or (), row["locale"]
    try:
        title = render(row["template_subject"] or "", params, variables, locale=locale) or None
        return title, render(row["template_body"] or row["template_code"], params, variables, locale=locale)
    except TemplateFaultError:
        return row["template_subject"], row["template_code"]


class NotificationMarkIn(Dto):
    """`all` یا فهرست شناسه."""

    all: StrictBool = False
    ids: list[UUID] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _one_choice(self) -> Self:
        if self.all == bool(self.ids):
            raise ValueError("give either all or ids")
        return self


class NotificationMarkOut(Dto):
    marked: int = Field(description="Notifications that were unread before.")


class NotificationPreferenceOut(Dto):
    category: str
    description_key: str
    channel: Channel
    enabled: bool
    mandatory: bool = Field(description="True: this category is always sent and its channels are fixed.")


class NotificationPreferencesOut(Dto):
    data: list[NotificationPreferenceOut]


class NotificationPreferenceIn(Dto):
    category: str = Field(max_length=100)
    channel: Channel
    enabled: StrictBool


class NotificationPreferencesIn(Dto):
    data: list[NotificationPreferenceIn] = Field(min_length=1, max_length=100)


class NotificationTemplateIn(Dto):
    subject: str | None = Field(default=None, min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
    is_active: StrictBool = True

    @field_validator("subject", "body")
    @classmethod
    def _visible(cls, value: str | None) -> str | None:
        if value is not None and not fa_normalize_text(value).strip():  # نویسهٔ پنهان هم متن نیست
            raise ValueError("the text is empty")
        return value


class NotificationTemplateOut(Dto):
    code: str
    category: str
    channel: Channel
    locale: str
    variables: list[str]
    overridable: bool
    default_subject: str | None
    default_body: str
    subject: str | None = Field(description="Text of this workspace; null: the built-in text applies.")
    body: str | None
    is_active: bool | None
    row_version: int | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        values = {name: row[name] for name in cls.model_fields if name != "overridable"}
        return cls(**values, overridable=row["tenant_overridable"])


class NotificationService:
    def __init__(self, repository: NotificationRepository | None = None) -> None:
        self._rows = repository or NotificationRepository()
        self._settings = SettingsService()

    # ------------------------------------------------------------ نوشتن

    async def notify(
        self,
        uow: UnitOfWork,
        *,
        category: str,
        template_code: str,
        params: Mapping[str, ParamValue],
        recipients: Sequence[Recipient],
        resource: ResourceRef | None = None,
        dedupe_key: str | None = None,
        channels: Collection[Channel] | None = None,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        expires_in: timedelta | None = None,
    ) -> list[UUID]:
        """یک ردیف برای هر گیرنده و کانال؛ شناسه‌ها به همان ترتیب. با `dedupe_key` تکرار همان خبر ردیف تازه نمی‌سازد و
        شناسه‌های پیشین برمی‌گردد. گیرنده‌ای که عضو کسب‌وکار نیست یا هیچ کانالی ندارد ردیف ندارد.

        `company_id` و `branch_id` تنظیم پیامک همان شرکت و شعبه را می‌خواند. `expires_in` مهلت پیامک است: پس از آن، چه بی
        اعتبار مانده باشد و چه بی پاسخ، دیگر فرستاده نمی‌شود.
        """
        kind = await self._rows.category(uow, category)
        if kind is None:
            raise LookupError(f"notification category {category!r} does not exist")
        templates = await self._rows.templates(uow, template_code)
        if not templates:
            raise LookupError(f"notification template {template_code!r} does not exist")
        for template in templates.values():
            if template.category != category:
                raise ValueError(f"template {template_code} belongs to {template.category}, not {category}")
            if template.runtime_variables:
                raise ValueError(f"template {template_code} needs a secret that is never stored; it has its own sender")
        wanted = list(dict.fromkeys(recipients))
        users = [r.user_id for r in wanted if r.user_id is not None]
        members = await self._rows.members(uow, users) if users else set()
        # کانال‌های دستهٔ اجباری ثابت است و ترجیح ندارد
        choices = await self._rows.choices(uow, category, members) if members and not kind.is_mandatory else {}
        texting = await self._may_text(uow, kind, company_id, branch_id)
        rows: list[dict[str, Any]] = []
        for recipient in wanted:
            if recipient.user_id is not None and recipient.user_id not in members:
                continue
            offered = await self._offered(uow, recipient, templates, texting=texting)
            # مشتری بیرون از کسب‌وکار ترجیحی ندارد؛ شکل نشانی او کانال را می‌گوید
            member = recipient.user_id
            picked = channels_for(
                offered=offered,
                default=kind.default_channels,
                mandatory=kind.is_mandatory,
                chosen=choices.get(member, {}) if member is not None else dict.fromkeys(offered, True),
                asked=channels,
            )
            for channel in picked:
                text = await self._text(uow, offered[channel], params, recipient, company_id)
                key = _dedupe(dedupe_key, recipient, channel)
                place = {"resource_type": resource.type, "resource_id": resource.id} if resource is not None else {}
                rows.append({**text, **place, "category": category, "dedupe_key": key, **_state(channel, expires_in)})
        return await self._store(uow, rows)

    async def notify_owners(self, uow: UnitOfWork, **notice: Any) -> list[UUID]:
        """همان `notify` برای مالکان فعال کسب‌وکار."""
        owners = [Recipient(user_id=user_id) for user_id in await self._rows.owners(uow)]
        return await self.notify(uow, recipients=owners, **notice)

    async def _may_text(
        self, uow: UnitOfWork, kind: CategoryRow, company_id: UUID | None, branch_id: UUID | None
    ) -> bool:
        """تنظیم «پیامک نفرست» پیام امنیتی را نگه نمی‌دارد (INV-NTF-03)."""
        return kind.is_security or await self._settings.get(
            uow, _SMS_ENABLED, company_id=company_id, branch_id=branch_id
        )

    async def _offered(
        self, uow: UnitOfWork, recipient: Recipient, templates: Mapping[Any, TemplateDef], *, texting: bool
    ) -> dict[Channel, TemplateDef]:
        """کانال‌هایی که برای این گیرنده هم قالب دارند و هم راه. زبان کاربر، وگرنه فارسی."""
        locale = await self._settings.get(uow, _LOCALE, user_id=recipient.user_id)
        found: dict[Channel, TemplateDef] = {}
        for channel in Channel:
            template = templates.get((channel, locale)) or templates.get((channel, Locale.FA))
            if template is None or (channel is Channel.SMS and not texting and template.sms_pattern_code is None):
                continue
            if await self._reachable(uow, recipient, channel):
                found[channel] = template
        return found

    async def _reachable(self, uow: UnitOfWork, recipient: Recipient, channel: Channel) -> bool:
        if channel is Channel.IN_APP:
            return recipient.user_id is not None
        if channel is Channel.EMAIL:
            runtime = service_runtime_or_none()
            if runtime is None or runtime.email is None:
                return False
        if recipient.user_id is not None:
            return await self._rows.address(uow, recipient.user_id, channel) is not None
        return ("@" in (recipient.address or "")) == (channel is Channel.EMAIL)

    async def _text(
        self,
        uow: UnitOfWork,
        template: TemplateDef,
        params: Mapping[str, ParamValue],
        recipient: Recipient,
        company_id: UUID | None,
    ) -> dict[str, Any]:
        unit = DisplayUnit.IRR
        if any(isinstance(value, Money) for value in params.values()):
            unit = await self._settings.get(uow, _UNIT, company_id=company_id, user_id=recipient.user_id)
        if unknown := sorted(params.keys() - set(template.variables)):
            raise ValueError(f"template {template.code} has no variables {', '.join(unknown)}")
        say = partial(render, params=params, variables=template.variables, locale=template.locale, unit=unit)
        return {
            "template_code": template.code,
            "channel": template.channel.value,
            "locale": template.locale,
            "recipient_user_id": recipient.user_id,
            "recipient_address": recipient.address,
            "params": {name: stored_param(value) for name, value in params.items()},
            "rendered_subject": say(template.subject) if template.subject else None,
            "rendered_body": say(template.body),
        }

    async def _store(self, uow: UnitOfWork, rows: Sequence[dict[str, Any]]) -> list[UUID]:
        if not rows:
            return []
        added = await self._rows.add(uow, [{"id": uuid7(), **row} for row in rows])
        fresh = set(added.values())
        keyed = [row["dedupe_key"] for row in rows if row["dedupe_key"] is not None]
        known = await self._rows.by_dedupe(uow, keyed) if len(added) < len(rows) else {}
        # کلید تکرار یا برای همهٔ ردیف‌هاست یا برای هیچ‌کدام
        ids = [(added | known)[key] for key in keyed] if keyed else list(added.values())
        if any(row["channel"] != Channel.IN_APP.value for row in rows) and fresh:
            uow.request_wake()
        for user_id in {row["recipient_user_id"] for row in rows if row["channel"] == Channel.IN_APP.value}:
            _announce(uow, user_id)
        return ids

    # ------------------------------------------------------------ صندوق

    def inbox(self, uow: UnitOfWork) -> Select[Any]:
        """اعلان‌های خود کاربر؛ صفحه‌بندی و فیلتر با مسیر است."""
        return self._rows.inbox(uow.tenant_id, actor_id(uow))

    async def mark_read(self, uow: UnitOfWork, ids: Sequence[UUID] | Literal["all"]) -> int:
        """شمار اعلان‌هایی که تا حالا خوانده نشده بودند. شناسهٔ کس دیگر بی‌اثر است."""
        user_id = _own(uow)
        marked = await self._rows.mark_read(uow, user_id, None if ids == "all" else ids)
        if marked:
            uow.record_audit(AuditEntry(action="core.notification.read", details={"count": marked}))
            _announce(uow, user_id)  # زبانه‌های دیگر همان کاربر
        return marked

    # ------------------------------------------------------------ ترجیح

    async def preferences(self, uow: UnitOfWork) -> NotificationPreferencesOut:
        chosen = await self._rows.own_choices(uow, actor_id(uow))
        found = []
        for row in await self._rows.categories(uow):
            for channel in Channel:
                fixed, default = row["is_mandatory"], channel.value in row["default_channels"]
                found.append(
                    NotificationPreferenceOut(
                        category=row["code"],
                        description_key=row["description_key"],
                        channel=channel,
                        enabled=default if fixed else chosen.get((row["code"], channel), default),
                        mandatory=fixed,
                    )
                )
        return NotificationPreferencesOut(data=found)

    async def prefer(self, uow: UnitOfWork, cmd: NotificationPreferencesIn) -> NotificationPreferencesOut:
        """فقط چیزی نوشته می‌شود که واقعاً عوض شده است؛ پس فرستادن همان فهرستی که `preferences` داد بی‌اثر است.

        کانال دستهٔ اجباری نه خاموش می‌شود و نه اضافه: پایگاه داده خاموش کردن دوباره‌اش را نمی‌پذیرد
        (`notification_preference_guard`) و چیزی که برگشت ندارد پیشنهاد نمی‌شود."""
        user_id = _own(uow)
        now = {(row.category, row.channel): row for row in (await self.preferences(uow)).data}
        changes: dict[tuple[str, Channel], bool] = {}
        for index, item in enumerate(cmd.data):
            current = now.get((item.category, item.channel))
            if current is None:
                error = FieldError(pointer=f"/data/{index}/category", code=ErrorCode.REFERENCE_NOT_FOUND)
                raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
            if current.mandatory and item.enabled != current.enabled:
                raise ProblemError(ErrorCode.NOTIFICATION_CATEGORY_MANDATORY)
            changes[item.category, item.channel] = item.enabled
        changes = {key: enabled for key, enabled in changes.items() if enabled != now[key].enabled}
        if not changes:
            return NotificationPreferencesOut(data=list(now.values()))
        for (category, channel), enabled in sorted(changes.items()):  # ترتیب ثابت قفل
            await self._rows.choose(uow, user_id, category, channel, enabled=enabled)
        said = {
            f"{category}:{channel.value}": [not enabled, enabled] for (category, channel), enabled in changes.items()
        }
        uow.record_audit(AuditEntry(action="core.notification.preference.changed", details=said))
        return await self.preferences(uow)

    # ------------------------------------------------------------ اعتبار پیامک

    async def warn_low_credit(self, uow: UnitOfWork, credit: SmsCredit) -> None:
        """در هر سند اعتبار، از هر آستانه یک خبر به مالکان (D3-5). خود این خبر پیامک نمی‌شود."""
        threshold = credit.warning(await self._settings.get(uow, _WARN_PERCENT))
        if threshold is None:
            return
        await self.notify_owners(
            uow,
            category="core.billing",
            template_code="core.sms_credit_low",
            params={"percent": credit.percent, "remaining": credit.remaining or 0},
            dedupe_key=f"core.sms_credit_low:{credit.document}:{threshold}",
        )

    async def warn_no_credit(self, uow: UnitOfWork, credit: SmsCredit) -> None:
        await self.notify_owners(
            uow,
            category="core.billing",
            template_code="core.sms_credit_exhausted",
            params={"held": await self._rows.count_held(uow)},
            dedupe_key=f"core.sms_credit_exhausted:{credit.document}",
        )

    async def release_held(self, uow: UnitOfWork) -> int:
        """پیامک‌های مانده را به ترتیب ساخت، تا جایی که اعتبار هست، دوباره در صف می‌گذارد. اعمال حالت مطلوب پس از شارژ
        آن را صدا می‌زند؛ پاک‌سازی روزانه هم."""
        await self._rows.cancel_expired(uow)
        runtime = service_runtime()
        await self._rows.lock_credit(uow)
        credit = await self._rows.credit(uow, prepaid=runtime.prepaid_sms)
        room, released = credit.remaining, 0
        for row in await self._rows.held(uow, _RELEASE_BATCH):
            parts = sms_parts(row["rendered_body"] or "", runtime.sms_limits)
            if room is not None:
                if parts > room:
                    break
                room -= parts
            await self._rows.update(uow, row["id"], {"status": "pending", "held_reason": None})
            released += 1
        if released:
            uow.request_wake()
        return released


class NotificationTemplateService:
    """متن اعلان این کسب‌وکار. قالبی که الگوی ثبت‌شدهٔ پیامک است یا امنیتی است عوض نمی‌شود."""

    def __init__(self, repository: NotificationRepository | None = None) -> None:
        self._rows = repository or NotificationRepository()

    def list_templates(self) -> Select[Any]:
        return self._rows.listing()

    async def get(self, uow: UnitOfWork, code: str, channel: Channel, locale: str) -> NotificationTemplateOut:
        row = await self._rows.template(uow, code, channel.value, locale)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return NotificationTemplateOut.from_row(row)

    async def put(
        self,
        uow: UnitOfWork,
        code: str,
        channel: Channel,
        locale: str,
        cmd: NotificationTemplateIn,
        expected_version: int | None,
    ) -> NotificationTemplateOut:
        """`expected_version=None` یعنی هنوز متن خودش را ندارد."""
        before = await self.get(uow, code, channel, locale)
        if not before.overridable:
            raise ProblemError(ErrorCode.NOTIFICATION_TEMPLATE_FIXED)
        for pointer, text in (("/subject", cmd.subject), ("/body", cmd.body)):
            try:
                check_template(text or "", before.variables)
            except TemplateFaultError:
                error = FieldError(pointer=pointer, code=ErrorCode.NOTIFICATION_TEMPLATE_VARIABLE)
                raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error]) from None
        key = {"code": code, "channel": channel.value, "locale": locale}
        values = {**cmd.model_dump(), "updated_by": uow.ctx.principal.user_id, "updated_at": func.now()}
        if not await self._rows.write_template(uow, key, values, expected_version=expected_version):
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        after = await self.get(uow, code, channel, locale)
        _audit(uow, key, before, after)
        return after

    async def reset(self, uow: UnitOfWork, code: str, channel: Channel, locale: str, expected_version: int) -> None:
        """بازگشت به متن خود برنامه."""
        before = await self.get(uow, code, channel, locale)
        if before.row_version is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        key = {"code": code, "channel": channel.value, "locale": locale}
        if not await self._rows.drop_template(uow, key, expected_version):
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        _audit(uow, key, before, None)


def _audit(
    uow: UnitOfWork, key: Mapping[str, str], before: NotificationTemplateOut, after: NotificationTemplateOut | None
) -> None:
    """پیش و پس متن خود کسب‌وکار؛ `null` یعنی متن خود برنامه."""

    def own(text: NotificationTemplateOut | None) -> dict[str, Any] | None:
        if text is None or text.row_version is None:
            return None
        return {"subject": text.subject, "body": text.body, "is_active": text.is_active}

    details = {**key, "before": own(before), "after": own(after)}
    uow.record_audit(AuditEntry(action=MANAGE_TEMPLATES, resource_type="core.notification_template", details=details))


async def business_locale(uow: UnitOfWork) -> str:
    """زبان خود کسب‌وکار؛ برای گیرنده‌ای که هنوز حساب ندارد."""
    return (await SettingsService().get(uow, _LOCALE)).value


def _own(uow: UnitOfWork) -> UUID:
    """کاربری که صندوق و ترجیح خودش را عوض می‌کند. پشتیبانِ واردشده به‌جای او می‌بیند ولی چیزی را از چشم او پنهان نمی‌کند؛
    خبر «پشتیبانی وارد شد» هم همین‌جاست (D4-2)."""
    if uow.ctx.impersonation is not None:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    return actor_id(uow)


def _dedupe(key: str | None, recipient: Recipient, channel: Channel) -> str | None:
    """`<خبر>:<کاربر>` برای درون‌برنامه، همان شکلی که تریگر پایگاه داده می‌نویسد؛ کانال دیگر نامش را هم دارد. نشانی با
    hash می‌آید: شماره در کلید نمی‌ماند."""
    if key is None:
        return None
    who = str(recipient.user_id) if recipient.user_id is not None else _digest(recipient.address or "")
    return f"{key}:{who}" if channel is Channel.IN_APP else f"{key}:{who}:{channel.value}"


def _digest(address: str) -> str:
    return sha256(address.encode()).hexdigest()[:32]


def _state(channel: Channel, expires_in: timedelta | None) -> dict[str, Any]:
    state: dict[str, Any] = {"expires_at": func.now() + expires_in} if expires_in is not None else {}
    return {**state, "status": "sent", "sent_at": func.now()} if channel is Channel.IN_APP else state


def _announce(uow: UnitOfWork, user_id: UUID) -> None:
    """پس از COMMIT به صفحه‌های باز همین کاربر می‌گوید صندوقش عوض شده است؛ متن در پیام نیست."""
    tenant_id = uow.tenant_id

    async def publish() -> None:
        await current_sse_hub().publish(tenant_id, SSE_TOPIC, SseEvent(key=str(user_id), user_id=user_id))

    uow.run_after_commit(publish)
