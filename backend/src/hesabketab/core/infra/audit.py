"""دسترسی به دادهٔ ممیزی: فهرست در دامنهٔ مجاز، جریان ردیف‌های زنجیره، checkpoint و راستی‌آزمایی SQL."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Collection, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    ColumnElement,
    RowMapping,
    Select,
    SmallInteger,
    Text,
    Time,
    and_,
    case,
    cast,
    column,
    extract,
    false,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from hesabketab.core.domain.audit import AuditRow, ChainHead, ChainProblem
from hesabketab.core.infra.tables_audit import AUDIT_ANCHOR, AUDIT_CHAIN_HEAD, AUDIT_CHECKPOINT, AUDIT_LOG, TENANT_REF
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter
from hesabketab.kernel.time.clock import TEHRAN

__all__ = ["AuditRepository", "CheckpointRow", "HoursRule", "SqlVerdict", "outside_hours", "scope_clause"]

_L = AUDIT_LOG.c
# زمان دست‌کاری‌شدهٔ بیرون از تقویم پایتون (infinity، سال ۱۲۰۰۰) باید ناهمخوانی hash شود، نه خطای خواندن
_READABLE = (datetime(1, 1, 2, tzinfo=UTC), datetime(9999, 12, 30, tzinfo=UTC))
_CHAIN_COLUMNS = tuple(
    case((_L[f.name].between(*_READABLE), _L[f.name]), else_=_READABLE[0]).label(f.name)
    if f.name in {"occurred_at", "recorded_at"}
    else _L[f.name]
    for f in fields(AuditRow)
)
_FETCH = 1000  # ردیف در هر رفت‌وبرگشت مکان‌نمای سمت سرور


@dataclass(frozen=True, slots=True)
class CheckpointRow:
    """خروجی `core.audit_checkpoint_create`؛ زنجیرهٔ خالی یک ردیف سراسر NULL می‌دهد."""

    tenant_id: UUID | None
    id: UUID | None
    chain_no: int | None
    seq: int | None
    row_hash: bytes | None
    verified_from_seq: int | None
    result: str | None
    problems: list[Any] | None
    verified_at: datetime | None


CHECKPOINT_CREATE = DbFn("core.audit_checkpoint_create", {"p_full": Boolean()}, returns=CheckpointRow)


def scope_clause(scope: ScopeFilter, **columns: ColumnElement[Any]) -> ColumnElement[bool]:
    """شرط دامنهٔ مجاز روی ستون‌های یک فهرست؛ نام‌ها همان فیلدهای `ScopeRef` است.

    بُعدی که انتساب محدود کرده و این جدول ندارد (یا در ردیف خالی است) بیرون از دامنه است (fail-closed).
    """
    if scope.is_unrestricted:
        return true()
    grants = [
        and_(*(columns[dim].in_(sorted(allowed)) if dim in columns else false() for dim, allowed in grant.items()))
        for grant in scope.grants
    ]
    return or_(false(), *grants)


@dataclass(frozen=True, slots=True)
class HoursRule:
    """ساعت کاری یک دامنه. `company_id` و `branch_id` خالی یعنی قاعدهٔ همهٔ مستأجر."""

    start: time
    end: time
    weekend: Collection[int]  # شمارهٔ ISO روزهای تعطیل هفته (۵ = جمعه)
    company_id: UUID | None = None
    branch_id: UUID | None = None


def outside_hours(rules: Sequence[HoursRule], default: HoursRule) -> ColumnElement[bool]:
    """رخداد بیرون از ساعت کاری شعبه، وگرنه شرکت، وگرنه مستأجر؛ به وقت تهران.

    شیفتی که از نیمه‌شب می‌گذرد مال روز آغازش است: ۰۱:۰۰ جمعه دنبالهٔ پنجشنبه است، نه جمعهٔ تعطیل.
    """
    local = func.timezone(TEHRAN, _L.occurred_at)
    clock = cast(local, Time)

    def outside(rule: HoursRule) -> ColumnElement[bool]:
        def closed(day: ColumnElement[Any]) -> ColumnElement[bool]:
            return extract("isodow", day).in_(sorted(rule.weekend))

        if rule.start == rule.end:  # همهٔ روز باز است
            return closed(local)
        before, after = clock < rule.start, clock >= rule.end
        if rule.start < rule.end:
            return or_(closed(local), before, after)
        shift_day = case((clock < rule.end, local - timedelta(days=1)), else_=local)  # شیفت شب: ۱۸:۰۰ تا ۰۲:۰۰
        return or_(closed(shift_day), and_(before, after))

    branches = [(_L.branch_id == r.branch_id, outside(r)) for r in rules if r.branch_id is not None]
    companies = [
        (_L.company_id == r.company_id, outside(r)) for r in rules if r.branch_id is None and r.company_id is not None
    ]
    fallback = next((r for r in rules if r.branch_id is None and r.company_id is None), default)
    cases = [*branches, *companies]
    return case(*cases, else_=outside(fallback)) if cases else outside(fallback)


@dataclass(frozen=True, slots=True)
class SqlVerdict:
    """نتیجهٔ `core.audit_verify`: شمار همهٔ ناهمخوانی‌ها و چند تای نخست."""

    count: int
    first: tuple[ChainProblem, ...]


class AuditRepository:
    def entries(self, scope: ScopeFilter) -> Select[Any]:
        """فهرست بی متن `details` و بی hash؛ آن‌ها در نمای یک ردیف می‌آیند."""
        shown = [c for c in AUDIT_LOG.c if c.name not in {"tenant_id", "chain_no", "details", "details_sha256"}]
        columns = [c for c in shown if c.name not in {"prev_hash", "row_hash", "session_id"}]
        return select(*columns).where(scope_clause(scope, company_id=_L.company_id, branch_id=_L.branch_id))

    async def get(self, uow: UnitOfWork, entry_id: UUID, scope: ScopeFilter) -> RowMapping | None:
        inside = scope_clause(scope, company_id=_L.company_id, branch_id=_L.branch_id)
        stmt = select(AUDIT_LOG).where(_L.id == entry_id, inside)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    def checkpoints(self) -> Select[Any]:
        """checkpointها با لنگرهای بیرونی هر کدام."""
        anchor = AUDIT_ANCHOR.c
        item = func.jsonb_build_object(
            "target", anchor.target, "anchor_ref", anchor.anchor_ref, "published_at", anchor.published_at
        )
        anchors = (
            select(
                func.coalesce(func.jsonb_agg(aggregate_order_by(item, anchor.published_at)), func.jsonb_build_array())
            )
            .where(anchor.checkpoint_id == AUDIT_CHECKPOINT.c.id)
            .scalar_subquery()
        )
        return select(AUDIT_CHECKPOINT, anchors.label("anchors"))

    # ------------------------------------------------------------ زنجیره

    async def chain(
        self,
        session: AsyncSession,
        *,
        from_seq: int = 1,
        to_seq: int | None = None,
        limit: int | None = None,
        chain_no: int = 0,
    ) -> AsyncGenerator[tuple[ChainHead, AuditRow | None]]:
        """ردیف‌های زنجیره به ترتیب seq، هر کدام با سر زنجیره در همان snapshot؛ بازهٔ خالی یک بار با ردیف None می‌آید.

        یک دستور است تا نوشتن هم‌زمان میان خواندن سر و خواندن ردیف‌ها ناهمخوانی دروغین نسازد. مکان‌نمای سمت سرور است و
        زنجیرهٔ بلند در حافظه جمع نمی‌شود.
        """
        wanted = select(*_CHAIN_COLUMNS).where(_L.chain_no == chain_no, _L.seq >= from_seq)
        if to_seq is not None:
            wanted = wanted.where(_L.seq <= to_seq)
        rows = wanted.order_by(_L.seq).limit(limit).subquery("r")
        head = AUDIT_CHAIN_HEAD.c
        one = select(literal(1).label("one")).subquery("one")
        stmt = (
            select(
                select(head.last_seq).where(head.chain_no == chain_no).scalar_subquery(),
                select(head.last_hash).where(head.chain_no == chain_no).scalar_subquery(),
                *(rows.c[column.name] for column in _CHAIN_COLUMNS),
            )
            .select_from(one.outerjoin(rows, true()))
            .order_by(rows.c.seq)
            .execution_options(yield_per=_FETCH)
        )
        result = await session.stream(stmt)
        try:
            async for last_seq, last_hash, *values in result:
                row = None if values[0] is None else AuditRow(*values)
                yield ChainHead(last_seq or 0, last_hash), row
        finally:
            await result.close()

    async def row_hash(self, session: AsyncSession, seq: int, chain_no: int = 0) -> bytes | None:
        value: bytes | None = await session.scalar(select(_L.row_hash).where(_L.chain_no == chain_no, _L.seq == seq))
        return value

    async def head(self, session: AsyncSession, chain_no: int = 0) -> ChainHead:
        columns = AUDIT_CHAIN_HEAD.c
        stmt = select(columns.last_seq, columns.last_hash).where(columns.chain_no == chain_no)
        row = (await session.execute(stmt)).one_or_none()
        return ChainHead(0, None) if row is None else ChainHead(row.last_seq, row.last_hash)

    async def checkpoint_hashes(
        self, session: AsyncSession, *, from_seq: int = 0, chain_no: int = 0
    ) -> list[tuple[int, bytes]]:
        columns = AUDIT_CHECKPOINT.c
        stmt = (
            select(columns.seq, columns.row_hash)
            .where(columns.chain_no == chain_no, columns.seq >= from_seq)
            .order_by(columns.seq)
            .distinct()
        )
        return [(row.seq, row.row_hash) for row in await session.execute(stmt)]

    async def verify(
        self, uow: UnitOfWork, *, chain_no: int, from_seq: int, to_seq: int | None, limit: int
    ) -> SqlVerdict:
        """`core.audit_verify`. زنجیرهٔ سراسر خراب میلیون‌ها سطر می‌دهد، پس فقط چند تای نخست خوانده می‌شود."""
        found = func.core.audit_verify(
            cast(chain_no, SmallInteger), cast(from_seq, BigInteger), cast(to_seq, BigInteger)
        ).table_valued(column("seq", BigInteger), column("problem", Text), name="found")
        stmt = (
            select(found.c.seq, found.c.problem, func.count().over().label("total"))
            .order_by(found.c.seq, found.c.problem)
            .limit(limit)
        )
        rows = (await uow.session.execute(stmt)).all()
        problems = tuple(ChainProblem(row.seq, row.problem) for row in rows)
        return SqlVerdict(count=rows[0].total if rows else 0, first=problems)

    async def create_checkpoint(self, uow: UnitOfWork, *, full: bool) -> CheckpointRow | None:
        row = await call_one(uow, CHECKPOINT_CREATE, p_full=full)
        return None if row.id is None else row

    async def tenants(self, conn: AsyncConnection, *, cell_id: str) -> list[TenantRef]:
        """همهٔ مستأجرها، روی اتصال `hk_dispatcher`."""
        stmt = select(TENANT_REF.c.id, TENANT_REF.c.slug, TENANT_REF.c.status).order_by(TENANT_REF.c.slug)
        return [TenantRef(r.id, r.slug, cell_id, TenantStatus(r.status)) for r in await conn.execute(stmt)]
