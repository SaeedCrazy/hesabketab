"""خواندن و نوشتن رضایت پشتیبانی و جلسهٔ آن. قواعد در تریگرهای `support_grant_guard`، `support_grant_cascade` و
`impersonation_guard` است؛ ممیزی آغاز و پایان و خبر درون‌برنامهٔ مالکان را `impersonation_effects` می‌نویسد."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, and_, case, exists, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from hesabketab.core.domain.support import EndReason, GrantState, SessionState
from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.core.infra.tables_support import IMPERSONATION_SESSION, SUPPORT_GRANT
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["SupportRepository"]

_G, _S, _M = SUPPORT_GRANT.c, IMPERSONATION_SESSION.c, MEMBERSHIP.c

# وضعیت از ساعت پایگاه داده می‌آید، همان که `impersonation_check` هر درخواست را با آن می‌سنجد
_GRANT_STATE = case(
    (_G.revoked_at.is_not(None), GrantState.REVOKED.value),
    (_G.expires_at <= func.now(), GrantState.EXPIRED.value),
    else_=GrantState.ACTIVE.value,
).label("state")
_SESSION_STATE = case(
    (_S.ended_at.is_not(None), SessionState.ENDED.value),
    (_S.expires_at <= func.now(), SessionState.EXPIRED.value),
    else_=SessionState.ACTIVE.value,
).label("state")
_GRANT = (*(c for c in _G if c.name != "tenant_id"), _GRANT_STATE)
_SESSION = (*(c for c in _S if c.name not in {"tenant_id", "token_hash", "assertion_jti"}), _SESSION_STATE)


class SupportRepository:
    def grants(self, uow: UnitOfWork) -> Select[Any]:
        return select(*_GRANT).where(_G.tenant_id == uow.tenant_id)

    def sessions(self, uow: UnitOfWork) -> Select[Any]:
        return select(*_SESSION).where(_S.tenant_id == uow.tenant_id)

    async def add_grant(self, uow: UnitOfWork, values: Mapping[str, Any], *, hours: int) -> RowMapping:
        stmt = insert(SUPPORT_GRANT).values(
            tenant_id=uow.tenant_id, starts_at=func.now(), expires_at=func.now() + timedelta(hours=hours), **values
        )
        return (await uow.session.execute(stmt.returning(*_GRANT))).mappings().one()

    async def grant(self, uow: UnitOfWork, grant_id: UUID, *, lock: bool = False) -> RowMapping | None:
        stmt = self.grants(uow).where(_G.id == grant_id)
        if lock:
            stmt = stmt.with_for_update()
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def beyond(
        self, uow: UnitOfWork, grant_id: UUID, *, kinds: Collection[str], hours: int, minutes: int
    ) -> bool:
        """رضایت به کسی است که طرح امروز نمی‌پذیرد، یا جلسه‌ای که اکنون آغاز شود از `hours` پس از رضایت می‌گذرد. نبودن
        رضایت، پنجرهٔ خود آن و یکی بودنش با ادعا را پایگاه داده می‌سنجد."""
        limit = _G.starts_at + timedelta(hours=hours)
        late = and_(limit < _G.expires_at, func.now() + timedelta(minutes=minutes) > limit)
        verdict = select(or_(_G.grantee_kind.not_in(kinds), late))
        return bool(await uow.session.scalar(verdict.where(_G.tenant_id == uow.tenant_id, _G.id == grant_id)))

    async def revoke(self, uow: UnitOfWork, grant_id: UUID, by: UUID) -> RowMapping:
        stmt = update(SUPPORT_GRANT).where(_G.tenant_id == uow.tenant_id, _G.id == grant_id)
        stmt = stmt.values(revoked_at=func.now(), revoked_by=by)
        return (await uow.session.execute(stmt.returning(*_GRANT))).mappings().one()

    async def ended_by_revocation(self, uow: UnitOfWork, grant_id: UUID) -> Sequence[RowMapping]:
        """جلسه‌هایی که لغو همین تراکنش بست."""
        stmt = self.sessions(uow).where(_S.grant_id == grant_id, _S.ended_at == func.now())
        stmt = stmt.where(_S.end_reason == EndReason.GRANT_REVOKED.value).order_by(_S.id)
        return (await uow.session.execute(stmt)).mappings().all()

    async def is_member(self, uow: UnitOfWork, user_id: UUID) -> bool:
        active = exists().where(_M.tenant_id == uow.tenant_id, _M.user_id == user_id, _M.status == "active")
        return bool(await uow.session.scalar(select(active)))

    async def add_session(self, uow: UnitOfWork, values: Mapping[str, Any], *, minutes: int) -> RowMapping | None:
        """`None` یعنی این ادعا پیش‌تر خرج شده است."""
        stmt = pg_insert(IMPERSONATION_SESSION).values(
            tenant_id=uow.tenant_id, started_at=func.now(), expires_at=func.now() + timedelta(minutes=minutes), **values
        )
        stmt = stmt.on_conflict_do_nothing(index_elements=[_S.tenant_id, _S.assertion_jti])
        return (await uow.session.execute(stmt.returning(*_SESSION))).mappings().one_or_none()

    async def session(self, uow: UnitOfWork, session_id: UUID) -> RowMapping | None:
        stmt = self.sessions(uow).where(_S.id == session_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def session_of(self, uow: UnitOfWork, token_hash: bytes) -> RowMapping | None:
        """جلسهٔ این توکن در همین کسب‌وکار، بازمانده یا تمام‌شده."""
        stmt = self.sessions(uow).where(_S.token_hash == token_hash)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def end(self, uow: UnitOfWork, session_id: UUID, reason: EndReason) -> RowMapping | None:
        """`None` یعنی جلسه پیش‌تر تمام شده است. دلیل `expired` فقط برای جلسه‌ای است که مهلتش گذشته باشد."""
        stmt = update(IMPERSONATION_SESSION).where(
            _S.tenant_id == uow.tenant_id, _S.id == session_id, _S.ended_at.is_(None)
        )
        if reason is EndReason.EXPIRED:
            stmt = stmt.where(_S.expires_at <= func.now())
        stmt = stmt.values(ended_at=func.now(), end_reason=reason.value)
        return (await uow.session.execute(stmt.returning(*_SESSION))).mappings().one_or_none()
