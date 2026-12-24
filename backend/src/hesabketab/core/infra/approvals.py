"""خواندن و نوشتن سیاست، درخواست و تصمیم تأیید در زمینهٔ مستأجر. درستی گذرها را تریگرهای پایگاه داده هم می‌سنجند."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from types import NoneType
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    RowMapping,
    Select,
    Text,
    Uuid,
    and_,
    any_,
    cast,
    delete,
    exists,
    false,
    func,
    insert,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert as pg_insert

from hesabketab.core.domain.authz import EffectivePermissions
from hesabketab.core.infra.authz import ScopeColumns, in_scope
from hesabketab.core.infra.tables_approvals import (
    APPROVAL_DECISION,
    APPROVAL_POLICY,
    APPROVAL_POLICY_STEP,
    APPROVAL_REQUEST,
)
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = [
    "REQUEST_SCOPE",
    "add_decision",
    "assert_approved",
    "decisions_of",
    "find_request",
    "insert_policy",
    "insert_request",
    "is_overdue",
    "latest_request",
    "lowest_workspace_priority",
    "matching_policy",
    "overdue_requests",
    "policy_listing",
    "replace_steps",
    "request_listing",
    "set_request",
    "step_approvals",
    "waiting_for",
]

_P, _S, _R, _D = APPROVAL_POLICY.c, APPROVAL_POLICY_STEP.c, APPROVAL_REQUEST.c, APPROVAL_DECISION.c
REQUEST_SCOPE = ScopeColumns(company_id=_R.company_id)
_ASSERT_APPROVED = DbFn(
    "core.approval_assert_approved",
    {"p_request": Uuid(), "p_subject_type": Text(), "p_subject_id": Uuid()},
    returns=NoneType,
)


# ---------------------------------------------------------------- سیاست


def _steps() -> ColumnElement[Any]:
    item = func.jsonb_build_object(
        *("approver_kind", _S.approver_kind, "role_id", _S.role_id, "user_id", _S.user_id),
        *("permission", _S.permission_code, "min_approvals", _S.min_approvals),
    )
    steps = select(func.jsonb_agg(aggregate_order_by(item, _S.step_no)))
    return steps.where(_S.tenant_id == _P.tenant_id, _S.policy_id == _P.id).correlate(APPROVAL_POLICY).scalar_subquery()


def policy_listing(tenant_id: UUID) -> Select[Any]:
    return select(APPROVAL_POLICY, _steps().label("steps")).where(_P.tenant_id == tenant_id)


async def insert_policy(uow: UnitOfWork, values: Mapping[str, Any]) -> UUID:
    stmt = insert(APPROVAL_POLICY).values(tenant_id=uow.tenant_id, **values).returning(_P.id)
    policy_id: UUID = (await uow.session.execute(stmt)).scalar_one()
    return policy_id


async def replace_steps(uow: UnitOfWork, policy_id: UUID, steps: Sequence[Mapping[str, Any]]) -> None:
    """درخواست‌های باز snapshot خود را دارند و عوض نمی‌شوند؛ تریگر نسخهٔ سیاست را بالا می‌برد."""
    await uow.session.execute(
        delete(APPROVAL_POLICY_STEP).where(_S.tenant_id == uow.tenant_id, _S.policy_id == policy_id)
    )
    rows = [
        {"tenant_id": uow.tenant_id, "policy_id": policy_id, "step_no": number, **step}
        for number, step in enumerate(steps, start=1)
    ]
    await uow.session.execute(insert(APPROVAL_POLICY_STEP).values(rows))


async def lowest_workspace_priority(uow: UnitOfWork, subject_type: str) -> int | None:
    """پایین‌ترین تقدم میان سیاست‌های فعالی که این نوع سند را در همهٔ شرکت‌ها می‌گیرند. مبلغ شمرده نمی‌شود: سند بی مبلغ از
    کف و سقف هیچ سیاستی رد نمی‌شود، پس دو بازهٔ جدا هم به هم می‌رسند."""
    stmt = select(func.min(_P.priority)).where(
        _P.tenant_id == uow.tenant_id, _P.is_active, _P.subject_type == subject_type, _P.company_id.is_(None)
    )
    lowest: int | None = await uow.session.scalar(stmt)
    return lowest


async def matching_policy(
    uow: UnitOfWork, subject_type: str, company_id: UUID, amount: Decimal | None
) -> RowMapping | None:
    """سیاست حاکم: بالاترین اولویت، سپس خاص همین شرکت، سپس تازه‌تر.

    سندی که مبلغ ندارد با کف و سقف مبلغ از تأیید بیرون نمی‌ماند: مبلغ نامعلوم یعنی تأیید لازم است.
    """
    stmt = policy_listing(uow.tenant_id).where(
        _P.is_active, _P.subject_type == subject_type, or_(_P.company_id == company_id, _P.company_id.is_(None))
    )
    if amount is not None:
        stmt = stmt.where(
            or_(_P.min_amount.is_(None), _P.min_amount <= amount), or_(_P.max_amount.is_(None), _P.max_amount > amount)
        )
    stmt = stmt.order_by(_P.priority.desc(), _P.company_id.is_(None), _P.created_at.desc(), _P.id.desc()).limit(1)
    return (await uow.session.execute(stmt)).mappings().one_or_none()


# ---------------------------------------------------------------- درخواست


def request_listing(tenant_id: UUID) -> Select[Any]:
    return select(APPROVAL_REQUEST).where(_R.tenant_id == tenant_id)


async def insert_request(uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping | None:
    """None: همین سند درخواست بازی دارد. snapshot، نسخه و مهلت را تریگر از خود سیاست می‌سازد."""
    placeholder = {"policy_version": 0, "steps_snapshot": [], "enforce_sod": True, "distinct_approvers": True}
    stmt = pg_insert(APPROVAL_REQUEST).values(tenant_id=uow.tenant_id, **placeholder, **values)
    stmt = stmt.on_conflict_do_nothing(
        index_elements=["tenant_id", "subject_type", "subject_id"], index_where=_R.status == "pending"
    )
    return (await uow.session.execute(stmt.returning(*_R))).mappings().one_or_none()


async def find_request(uow: UnitOfWork, request_id: UUID, *, lock: bool = False) -> RowMapping:
    stmt = request_listing(uow.tenant_id).where(_R.id == request_id)
    row = (await uow.session.execute(stmt.with_for_update() if lock else stmt)).mappings().one_or_none()
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return row


async def latest_request(
    uow: UnitOfWork, subject_type: str, subject_id: UUID, *, lock: bool = False
) -> RowMapping | None:
    """تازه‌ترین درخواست سند. درخواست باز همیشه تازه‌ترین است: تا بسته نشود دومی ساخته نمی‌شود.

    میان بسته‌ها شناسه ترتیب را می‌گوید، نه `created_at`: uuidv7 هنگام درج ساخته می‌شود ولی `created_at` آغاز تراکنش است، و
    تراکنشی که زودتر باز شده شاید دیرتر درج کند.
    """
    stmt = (
        request_listing(uow.tenant_id)
        .where(_R.subject_type == subject_type, _R.subject_id == subject_id)
        .order_by((_R.status == "pending").desc(), _R.id.desc())
        .limit(1)
    )
    return (await uow.session.execute(stmt.with_for_update() if lock else stmt)).mappings().one_or_none()


async def set_request(uow: UnitOfWork, request_id: UUID, values: Mapping[str, Any]) -> RowMapping:
    stmt = update(APPROVAL_REQUEST).where(_R.tenant_id == uow.tenant_id, _R.id == request_id).values(dict(values))
    return (await uow.session.execute(stmt.returning(*_R))).mappings().one()


async def is_overdue(uow: UnitOfWork, request: RowMapping) -> bool:
    """مهلتش با ساعت پایگاه داده گذشته است، هرچند کار ده‌دقیقه‌ای هنوز نبسته باشد."""
    return request["expires_at"] is not None and bool(
        await uow.session.scalar(select(func.now() >= request["expires_at"]))
    )


async def overdue_requests(uow: UnitOfWork, limit: int, *, after: RowMapping | None = None) -> list[RowMapping]:
    """درخواست‌های بازی که مهلتشان گذشته است، پس از `after`. آن که همین حالا دست تأییدکننده است به نوبت بعد می‌ماند."""
    place = tuple_(_R.expires_at, _R.id)
    stmt = (
        request_listing(uow.tenant_id)
        .where(_R.status == "pending", _R.expires_at <= func.now())
        .where(true() if after is None else place > tuple_(after["expires_at"], after["id"]))
        .order_by(_R.expires_at, _R.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list((await uow.session.execute(stmt)).mappings())


async def assert_approved(uow: UnitOfWork, request_id: UUID, subject_type: str, subject_id: UUID) -> None:
    values = {"p_request": request_id, "p_subject_type": subject_type, "p_subject_id": subject_id}
    await call_one(uow, _ASSERT_APPROVED, **values)


# ---------------------------------------------------------------- تصمیم


async def add_decision(uow: UnitOfWork, request_id: UUID, values: Mapping[str, Any]) -> None:
    await uow.session.execute(
        insert(APPROVAL_DECISION).values(tenant_id=uow.tenant_id, request_id=request_id, **values)
    )


async def decisions_of(uow: UnitOfWork, request_id: UUID) -> list[RowMapping]:
    stmt = (
        select(APPROVAL_DECISION)
        .where(_D.tenant_id == uow.tenant_id, _D.request_id == request_id)
        .order_by(_D.decided_at, _D.id)
    )
    return list((await uow.session.execute(stmt)).mappings())


async def step_approvals(uow: UnitOfWork, request_id: UUID, step_no: int) -> int:
    stmt = select(func.count()).where(
        _D.tenant_id == uow.tenant_id, _D.request_id == request_id, _D.step_no == step_no, _D.decision == "approve"
    )
    return (await uow.session.execute(stmt)).scalar_one()


async def waiting_for(uow: UnitOfWork, stmt: Select[Any], person: EffectivePermissions) -> Select[Any]:
    """فقط درخواست‌هایی از `stmt` که همین حالا منتظر تصمیم همین شخص‌اند؛ همان قاعدهٔ `Step.accepts` در SQL."""
    now = _R.steps_snapshot[_R.current_step - 1]
    waiting = and_(_R.status == "pending", or_(_R.expires_at.is_(None), _R.expires_at > func.now()))
    codes = select(now["permission_code"].astext).where(_R.tenant_id == uow.tenant_id, waiting).distinct()
    kind, me = now["approver_kind"].astext, person.user_id

    def held(role_id: UUID | None, companies: frozenset[UUID] | None) -> ColumnElement[bool]:
        inside = true() if companies is None else _R.company_id.in_(sorted(companies))
        return and_(cast(now["role_id"].astext, Uuid) == role_id, inside)

    def permitted(code: str) -> ColumnElement[bool]:
        limits = person.scope_filter(code)
        return (
            false() if limits is None else and_(now["permission_code"].astext == code, in_scope(limits, REQUEST_SCOPE))
        )

    mine = or_(
        and_(kind == "user", cast(now["user_id"].astext, Uuid) == me),
        and_(kind == "role", or_(false(), *(held(g.role_id, g.scopes.get("company")) for g in person.grants))),
        *(and_(kind == "permission", permitted(code)) for code in await uow.session.scalars(codes) if code),
    )
    party = or_(
        _R.requested_by == me, func.coalesce(_R.subject_created_by == me, false()), literal(me) == any_(_R.key_makers)
    )
    own = and_(_R.enforce_sod, party)
    decided = exists().where(
        _D.tenant_id == _R.tenant_id,
        _D.request_id == _R.id,
        _D.decided_by == me,
        or_(_R.distinct_approvers, _D.step_no == _R.current_step),
    )
    return stmt.where(waiting, mine, ~own, ~decided)
