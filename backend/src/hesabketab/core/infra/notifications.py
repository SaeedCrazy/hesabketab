"""خواندن و نوشتن اعلان، قالب، ترجیح و اعتبار پیامک."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import BigInteger, Integer, Row, Select, and_, delete, func, not_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB, insert

from hesabketab.core.domain.notifications import CREDIT_KEY, PARTS_KEY, Channel, SmsCredit
from hesabketab.core.infra.tables_identity import LOGIN_IDENTIFIER, MEMBERSHIP
from hesabketab.core.infra.tables_notifications import (
    DESIRED_STATE,
    NOTIFICATION,
    NOTIFICATION_CATEGORY,
    NOTIFICATION_PREFERENCE,
    NOTIFICATION_TEMPLATE,
    NOTIFICATION_TEMPLATE_DEF,
)
from hesabketab.core.infra.tables_retention import SMS_USAGE
from hesabketab.core.infra.tables_support import IMPERSONATION_SESSION
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["CategoryRow", "NotificationRepository", "SendRow", "TemplateDef", "TemplateKey"]

_N = NOTIFICATION.c
_D = NOTIFICATION_TEMPLATE_DEF.c
_T = NOTIFICATION_TEMPLATE.c
_CREDIT_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('core.sms_credit:' || :tenant, 0))")

type TemplateKey = tuple[Channel, str]  # کانال و زبان


@dataclass(frozen=True, slots=True)
class CategoryRow:
    code: str
    is_mandatory: bool
    is_security: bool
    default_channels: frozenset[Channel]


@dataclass(frozen=True, slots=True)
class TemplateDef:
    """قالب مؤثر: متن بازنویسی‌شدهٔ کسب‌وکار، یا متن خود برنامه."""

    code: str
    category: str
    channel: Channel
    locale: str
    subject: str | None
    body: str
    sms_pattern_code: str | None
    variables: tuple[str, ...]
    runtime_variables: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SendRow:
    """اعلانی که کار ارسال قفلش را دارد."""

    id: UUID
    category: str
    is_security: bool
    template_code: str
    channel: Channel
    status: str
    locale: str
    recipient_user_id: UUID | None
    recipient_address: str | None = field(repr=False)
    params: Mapping[str, Any] = field(repr=False)
    rendered_subject: str | None = field(repr=False)
    rendered_body: str | None = field(repr=False)
    attempts: int
    expires_at: datetime | None


class NotificationRepository:
    # ------------------------------------------------------------ کاتالوگ

    async def category(self, uow: UnitOfWork, code: str) -> CategoryRow | None:
        c = NOTIFICATION_CATEGORY.c
        stmt = select(c.code, c.is_mandatory, c.is_security, c.default_channels).where(c.code == code)
        row = (await uow.session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return CategoryRow(row.code, row.is_mandatory, row.is_security, frozenset(map(Channel, row.default_channels)))

    async def categories(self, uow: UnitOfWork) -> Sequence[Mapping[Any, Any]]:
        c = NOTIFICATION_CATEGORY.c
        stmt = select(c.code, c.is_mandatory, c.default_channels, c.description_key).order_by(c.code)
        return (await uow.session.execute(stmt)).mappings().all()

    async def templates(self, uow: UnitOfWork, code: str) -> dict[TemplateKey, TemplateDef]:
        """قالب‌های یک کد با متن مؤثر. بازنویسی خاموش اثری ندارد."""
        own = and_(_T.code == _D.code, _T.channel == _D.channel, _T.locale == _D.locale, _T.is_active)
        stmt = (
            select(
                _D.code,
                _D.category,
                _D.channel,
                _D.locale,
                func.coalesce(_T.subject, _D.subject).label("subject"),
                func.coalesce(_T.body, _D.body).label("body"),
                _D.sms_pattern_code,
                _D.variables,
                _D.runtime_variables,
            )
            .select_from(NOTIFICATION_TEMPLATE_DEF.outerjoin(NOTIFICATION_TEMPLATE, own))
            .where(_D.code == code)
        )
        rows = (await uow.session.execute(stmt)).mappings()
        found = {}
        for row in rows:
            values = {**row, "channel": Channel(row["channel"])}
            lists = {name: tuple(row[name]) for name in ("variables", "runtime_variables")}
            found[Channel(row["channel"]), str(row["locale"])] = TemplateDef(**{**values, **lists})
        return found

    # ------------------------------------------------------------ گیرنده

    async def owners(self, uow: UnitOfWork) -> list[UUID]:
        m = MEMBERSHIP.c
        stmt = select(m.user_id).where(m.tenant_id == uow.tenant_id, m.is_owner, m.status == "active")
        return list((await uow.session.execute(stmt.order_by(m.user_id))).scalars())

    async def members(self, uow: UnitOfWork, user_ids: Collection[UUID]) -> set[UUID]:
        """از این کاربرها کدام عضو فعال همین کسب‌وکار است. به عضو معلق هیچ خبر کسب‌وکار نمی‌رسد."""
        m = MEMBERSHIP.c
        stmt = select(m.user_id).where(m.tenant_id == uow.tenant_id, m.user_id.in_(user_ids), m.status == "active")
        return set((await uow.session.execute(stmt)).scalars())

    async def address(self, uow: UnitOfWork, user_id: UUID, channel: Channel) -> str | None:
        """شمارهٔ موبایل یا ایمیل تأییدشدهٔ عضو؛ همیشه هنگام ارسال خوانده می‌شود و در ردیف اعلان نمی‌ماند."""
        i = LOGIN_IDENTIFIER.c
        kind = "phone" if channel is Channel.SMS else "email"
        stmt = (
            select(i.value)
            .where(i.user_id == user_id, i.kind == kind, i.verified_at.is_not(None))
            .order_by(i.is_primary.desc(), i.created_at)
            .limit(1)
        )
        return cast("str | None", await uow.session.scalar(stmt))

    async def choices(
        self, uow: UnitOfWork, category: str, user_ids: Collection[UUID]
    ) -> dict[UUID, dict[Channel, bool]]:
        p = NOTIFICATION_PREFERENCE.c
        stmt = select(p.user_id, p.channel, p.enabled).where(p.category == category, p.user_id.in_(user_ids))
        found: dict[UUID, dict[Channel, bool]] = {}
        for row in await uow.session.execute(stmt):
            found.setdefault(row.user_id, {})[Channel(row.channel)] = row.enabled
        return found

    async def own_choices(self, uow: UnitOfWork, user_id: UUID) -> dict[tuple[str, Channel], bool]:
        p = NOTIFICATION_PREFERENCE.c
        rows = await uow.session.execute(select(p.category, p.channel, p.enabled).where(p.user_id == user_id))
        return {(row.category, Channel(row.channel)): row.enabled for row in rows}

    async def choose(self, uow: UnitOfWork, user_id: UUID, category: str, channel: Channel, *, enabled: bool) -> None:
        stmt = insert(NOTIFICATION_PREFERENCE).values(
            tenant_id=uow.tenant_id, user_id=user_id, category=category, channel=channel.value, enabled=enabled
        )
        key = [NOTIFICATION_PREFERENCE.c[name] for name in ("tenant_id", "user_id", "category", "channel")]
        stmt = stmt.on_conflict_do_update(index_elements=key, set_={"enabled": stmt.excluded.enabled})
        await uow.session.execute(stmt)

    # ------------------------------------------------------------ اعلان

    async def add(self, uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> dict[str | None, UUID]:
        """ردیف‌های تازه به ترتیب کلید تکرار. ردیفی که کلیدش هست نوشته نمی‌شود."""
        added: dict[str | None, UUID] = {}
        for row in rows:
            stmt = (
                insert(NOTIFICATION)
                .values(tenant_id=uow.tenant_id, **row)
                .on_conflict_do_nothing(index_elements=[_N.tenant_id, _N.dedupe_key])
                .returning(_N.id)
            )
            created = await uow.session.scalar(stmt)
            if created is not None:
                added[row["dedupe_key"] or str(created)] = created
        return added

    async def by_dedupe(self, uow: UnitOfWork, keys: Collection[str]) -> dict[str, UUID]:
        stmt = select(_N.dedupe_key, _N.id).where(_N.tenant_id == uow.tenant_id, _N.dedupe_key.in_(keys))
        return {row.dedupe_key: row.id for row in await uow.session.execute(stmt)}

    def inbox(self, tenant_id: UUID, user_id: UUID) -> Select[Any]:
        """اعلان‌های درون‌برنامهٔ خود کاربر. ردیفی که تریگر پایگاه داده ساخته متن ندارد و با قالب خوانده می‌شود."""
        template = and_(_D.code == _N.template_code, _D.channel == _N.channel, _D.locale == _N.locale)
        return (
            select(
                _N.id,
                _N.category,
                _N.template_code,
                _N.locale,
                _N.params,
                _N.rendered_subject,
                _N.rendered_body,
                _D.subject.label("template_subject"),
                _D.body.label("template_body"),
                _D.variables,
                _N.resource_type,
                _N.resource_id,
                _N.created_at,
                _N.read_at,
            )
            .select_from(NOTIFICATION.outerjoin(NOTIFICATION_TEMPLATE_DEF, template))
            .where(
                _N.tenant_id == tenant_id, _N.recipient_user_id == user_id, _N.channel == "in_app",
                _N.status != "cancelled",
            )
        )  # fmt: skip

    async def mark_read(self, uow: UnitOfWork, user_id: UUID, ids: Collection[UUID] | None) -> int:
        """`ids=None` یعنی همه."""
        mine = [_N.tenant_id == uow.tenant_id, _N.recipient_user_id == user_id, _N.channel == "in_app"]
        unread = [_N.read_at.is_(None), _N.status.in_(("pending", "sent", "delivered"))]
        which = [] if ids is None else [_N.id.in_(ids)]
        stmt = update(NOTIFICATION).where(*mine, *unread, *which).values(status="read", read_at=func.now())
        return len((await uow.session.execute(stmt.returning(_N.id))).all())

    # ------------------------------------------------------------ ارسال

    async def lock_for_send(self, uow: UnitOfWork, notification_id: UUID) -> SendRow | None:
        c = NOTIFICATION_CATEGORY.c
        names = SendRow.__dataclass_fields__
        columns = [c.is_security if name == "is_security" else _N[name] for name in names]
        stmt = (
            select(*columns)
            .join_from(NOTIFICATION, NOTIFICATION_CATEGORY, c.code == _N.category)
            .where(_N.tenant_id == uow.tenant_id, _N.id == notification_id)
            .with_for_update(of=NOTIFICATION)
        )
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        return SendRow(**{**row, "channel": Channel(row["channel"])}) if row is not None else None

    async def update(self, uow: UnitOfWork, notification_id: UUID, values: Mapping[str, Any]) -> None:
        await uow.session.execute(
            update(NOTIFICATION).where(_N.tenant_id == uow.tenant_id, _N.id == notification_id).values(dict(values))
        )

    async def support_session(self, uow: UnitOfWork, session_id: UUID) -> Row[Any] | None:
        i = IMPERSONATION_SESSION.c
        stmt = select(i.staff_display_name, i.reason, i.expires_at)
        return (await uow.session.execute(stmt.where(i.tenant_id == uow.tenant_id, i.id == session_id))).one_or_none()

    # ------------------------------------------------------------ اعتبار پیامک

    async def lock_credit(self, uow: UnitOfWork) -> None:
        """دو کار هم‌زمان همان آخرین بخش‌های اعتبار را خرج نکنند. تا پایان همین تراکنش کوتاه."""
        await uow.session.execute(_CREDIT_LOCK, {"tenant": str(uow.tenant_id)})

    async def credit(self, uow: UnitOfWork, *, prepaid: bool) -> SmsCredit:
        """مصرف از خود ردیف‌های اعلان شمرده می‌شود: هر پیامک غیرامنیتی که راهی شده بخش‌هایش را در `params` دارد. بخش‌های
        ردیف‌هایی که پس از دورهٔ نگهداری پاک شده‌اند در `core.sms_usage` مانده است؛ پس پاک‌سازی اعتبار نمی‌سازد.

        کسب‌وکاری که اعتبارش در حالت مطلوب نیامده و پیامک پیش‌خرید می‌خواهد سقف صفر دارد: پیامک عادی‌اش می‌ماند، نه این‌که
        بی پول فرستاده شود.
        """
        s = DESIRED_STATE.c
        granted = func.cast(s.document, JSONB)["credit"][CREDIT_KEY].astext.cast(BigInteger)
        row = (await uow.session.execute(select(s.version, granted.label("cap")))).one_or_none()
        cap = row.cap if row is not None else None
        if cap is None and prepaid:
            cap = 0
        used = 0
        if cap is not None:
            c = NOTIFICATION_CATEGORY.c
            secure = select(c.code).where(c.is_security)
            parts = _N.params[PARTS_KEY].astext.cast(Integer)
            stmt = select(func.coalesce(func.sum(parts), 0)).where(
                _N.tenant_id == uow.tenant_id, _N.channel == "sms", not_(_N.category.in_(secure))
            )
            purged = select(func.coalesce(func.sum(SMS_USAGE.c.purged_parts), 0)).where(
                SMS_USAGE.c.tenant_id == uow.tenant_id
            )
            # یک دستور، یک snapshot: پاک‌سازی هم‌زمان نمی‌گذارد بخشی دو بار یا هیچ بار شمرده شود
            both = select(stmt.scalar_subquery() + purged.scalar_subquery())
            used = int(await uow.session.scalar(both) or 0)
        return SmsCredit(cap=cap, used=used, document=row.version if row is not None else 0)

    async def held(self, uow: UnitOfWork, limit: int) -> Sequence[Mapping[Any, Any]]:
        stmt = (
            select(_N.id, _N.rendered_body)
            .where(_N.tenant_id == uow.tenant_id, _N.status == "held")
            .order_by(_N.created_at, _N.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return (await uow.session.execute(stmt)).mappings().all()

    async def give_up_lost(self, uow: UnitOfWork, *, older_than: timedelta) -> int:
        """`sending` که هیچ کاری دیگر سراغش نمی‌آید: فرایند پیش از ثبت نتیجه کشته شده است. بخش‌هایش مصرف‌شده می‌ماند."""
        stmt = (
            update(NOTIFICATION)
            .where(_N.tenant_id == uow.tenant_id, _N.status == "sending", _N.updated_at < func.now() - older_than)
            .values(status="failed", last_error={"code": "outcome_unknown"})
            .returning(_N.id)
        )
        return len((await uow.session.execute(stmt)).all())

    async def count_held(self, uow: UnitOfWork) -> int:
        stmt = select(func.count(_N.id)).where(_N.tenant_id == uow.tenant_id, _N.status == "held")
        return int(await uow.session.scalar(stmt) or 0)

    async def cancel_expired(self, uow: UnitOfWork) -> int:
        stmt = (
            update(NOTIFICATION)
            .where(_N.tenant_id == uow.tenant_id, _N.status == "held", _N.expires_at <= func.now())
            .values(status="cancelled", held_reason=None)
            .returning(_N.id)
        )
        return len((await uow.session.execute(stmt)).all())

    # ------------------------------------------------------------ قالب کسب‌وکار

    def listing(self) -> Select[Any]:
        own = and_(_T.code == _D.code, _T.channel == _D.channel, _T.locale == _D.locale)
        return select(
            _D.id,
            _D.code,
            _D.category,
            _D.channel,
            _D.locale,
            _D.variables,
            _D.tenant_overridable,
            _D.subject.label("default_subject"),
            _D.body.label("default_body"),
            _T.subject,
            _T.body,
            _T.is_active,
            _T.row_version,
        ).select_from(NOTIFICATION_TEMPLATE_DEF.outerjoin(NOTIFICATION_TEMPLATE, own))

    async def template(self, uow: UnitOfWork, code: str, channel: str, locale: str) -> Mapping[Any, Any] | None:
        stmt = self.listing().where(_D.code == code, _D.channel == channel, _D.locale == locale)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def write_template(
        self, uow: UnitOfWork, key: Mapping[str, str], values: Mapping[str, Any], *, expected_version: int | None
    ) -> bool:
        """`expected_version=None` یعنی هنوز بازنویسی نیست. False: نسخهٔ دیگری هست."""
        if expected_version is None:
            created = insert(NOTIFICATION_TEMPLATE).values(tenant_id=uow.tenant_id, **key, **values)
            columns = [_T.tenant_id, _T.code, _T.channel, _T.locale]
            stmt = created.on_conflict_do_nothing(index_elements=columns).returning(_T.id)
            return await uow.session.scalar(stmt) is not None
        changed = update(NOTIFICATION_TEMPLATE).where(*self._own(uow, key), _T.row_version == expected_version)
        return await uow.session.scalar(changed.values(dict(values)).returning(_T.id)) is not None

    async def drop_template(self, uow: UnitOfWork, key: Mapping[str, str], expected_version: int) -> bool:
        stmt = delete(NOTIFICATION_TEMPLATE).where(*self._own(uow, key), _T.row_version == expected_version)
        return await uow.session.scalar(stmt.returning(_T.id)) is not None

    @staticmethod
    def _own(uow: UnitOfWork, key: Mapping[str, str]) -> list[Any]:
        return [_T.tenant_id == uow.tenant_id, *(_T[name] == value for name, value in key.items())]
