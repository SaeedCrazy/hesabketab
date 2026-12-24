"""ماشین حالت تأیید روی پایگاه دادهٔ واقعی، روبه‌روی یک الگوی سادهٔ پایتون (INV-APR-02؛ ۰۲ §۵.۴).

`approved` اگر و فقط اگر همهٔ گام‌ها به حد نصاب رسیده‌اند و ردی نیست؛ `rejected` اگر و فقط اگر ردی هست؛ گام فقط پس از حد
نصاب و یکی‌یکی جلو می‌رود. هر دنباله‌ای از تصمیم‌ها، با هر سیاستی.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import combinations, count, product
from typing import Any
from uuid import UUID

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.approvals import (
    APPROVALS,
    Documents,
    approver_role,
    decide,
    make_policy,
    owned_documents,
    read_request,
    step,
    subject,
    submit,
)
from tests.support.authz import assign
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.authz import AuthzService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import configure_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-APR-02")]
PEOPLE = 6  # ۰ تا ۳ تأییدکننده، ۴ درخواست‌دهنده، ۵ سازندهٔ سند؛ هر شش نفر نقش تأییدکننده هم دارند
REQUESTER, CREATOR = 4, 5
HOLDERS = {"A": {0, 1, 3, 4, 5}, "B": {1, 2, 3, 4, 5}}
_priority = count(1)


@dataclass(frozen=True)
class Shape:
    """سیاست: هر گام تأییدکننده (نقش A یا B، یا شمارهٔ یک نفر) و حد نصاب."""

    steps: tuple[tuple[str | int, int], ...]
    sod: bool
    distinct: bool

    def eligible(self, step_no: int) -> set[int]:
        who, _ = self.steps[step_no - 1]
        found = HOLDERS[who] if isinstance(who, str) else {who}
        return found - {REQUESTER, CREATOR} if self.sod else set(found)

    def stuck_at(self) -> int | None:
        """نخستین گامی که با گام‌های پیش از خود شدنی نیست؛ با آزمودن همهٔ انتخاب‌ها."""
        for n in range(1, len(self.steps) + 1):
            crews = [list(combinations(sorted(self.eligible(i)), self.steps[i - 1][1])) for i in range(1, n + 1)]
            if not any(
                not self.distinct or len({p for crew in choice for p in crew}) == sum(map(len, choice))
                for choice in product(*crews)
            ):
                return n
        return None


@dataclass
class Model:
    shape: Shape
    status: str = "pending"
    current: int = 1
    decisions: list[tuple[int, int, str]] = field(default_factory=list)

    def decide(self, who: int, step_no: int, decision: str) -> ErrorCode | None:
        if self.status != "pending":
            return ErrorCode.APPROVAL_CLOSED
        if self.shape.sod and who in {REQUESTER, CREATOR}:
            return ErrorCode.SOD_VIOLATION
        if step_no != self.current:
            return ErrorCode.APPROVAL_WRONG_STEP
        if who not in self.shape.eligible(step_no):
            return ErrorCode.APPROVAL_NOT_ELIGIBLE
        if any(p == who and (self.shape.distinct or n == step_no) for n, p, _ in self.decisions):
            return ErrorCode.APPROVAL_DUPLICATE_APPROVER
        self.decisions.append((step_no, who, decision))
        if decision == "reject":
            self.status = "rejected"
        elif sum(n == step_no for n, _, _ in self.decisions) == self.shape.steps[step_no - 1][1]:
            if step_no == len(self.shape.steps):
                self.status = "approved"
            else:
                self.current += 1
        return None


quorum = st.integers(1, 2)
stages = st.tuples(st.sampled_from(["A", "B"]), quorum) | st.tuples(st.integers(0, 5), st.just(1))
shapes = st.builds(Shape, st.lists(stages, min_size=1, max_size=3).map(tuple), st.booleans(), st.booleans())
# گام نسبت به گام جاری: بیشتر وقت‌ها درست، گاهی صفحهٔ کهنه یا جلوتر
moves = st.lists(
    st.tuples(
        st.integers(0, PEOPLE - 1),
        st.sampled_from([0, 0, 0, 0, -1, 1]),
        st.sampled_from(["approve", "approve", "approve", "approve", "reject"]),
    ),
    max_size=12,
)


@pytest.fixture
def documents() -> Iterator[Documents]:
    previous = configure_authorizer(AuthzService())
    with owned_documents() as found:
        yield found
    configure_authorizer(previous)


@pytest.fixture
def cast(db: Database, tenant_a: SeedTenant) -> tuple[dict[str, UUID], list[Person]]:
    roles = {name: approver_role(db, tenant_a) for name in HOLDERS}
    base = approver_role(db, tenant_a)
    people = [person(db, tenant_a) for _ in range(PEOPLE)]
    for index, who in enumerate(people):
        for role in [base, *(roles[name] for name, held in HOLDERS.items() if index in held)]:
            assign(db, tenant_a, who.membership_id, role)
    return roles, people


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(shape=shapes, script=moves)
async def test_inv_apr_02_approved_if_and_only_if_every_step_reached_its_quorum(
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    documents: Documents,
    cast: tuple[dict[str, UUID], list[Person]],
    shape: Shape,
    script: list[tuple[int, int, str]],
) -> None:
    roles, people = cast
    documents.closed.clear()
    steps = [step(roles[who] if isinstance(who, str) else people[who], least) for who, least in shape.steps]
    await make_policy(
        tenant_a, *steps, enforce_sod=shape.sod, distinct_approvers=shape.distinct, priority=next(_priority)
    )
    document = subject(tenant_a, created_by=people[CREATOR].user_id)
    if (stuck := shape.stuck_at()) is not None:
        with pytest.raises(ProblemError) as refused:
            await submit(people[REQUESTER].member, document)
        assert (refused.value.code, refused.value.params["step"]) == (ErrorCode.APPROVAL_NO_APPROVER, stuck)
        return
    request_id = await submit(people[REQUESTER].member, document)

    model = Model(shape)
    for who, ahead, decision in script:
        step_no = min(max(model.current + ahead, 1), 10)
        expected = model.decide(who, step_no, decision)
        assert await outcome(people[who], request_id, step_no, decision) is expected, (who, step_no, decision)
        now = await read_request(tenant_a.owner, request_id)
        assert (now.status, now.current_step) == (model.status, model.current)
        numbers = {p.user_id: n for n, p in enumerate(people)}
        assert [(d.step_no, numbers[d.decided_by], d.decision) for d in now.decisions] == model.decisions
        assert (await approvers(tenant_a, request_id)) == waiting(model, people)
        for forged in {"approved", "rejected", "next"} - {model.status}:
            refuses(db, tenant_a, request_id, forged)
    assert [c.status for c in documents.closed] == ([model.status] if model.status != "pending" else [])


async def outcome(who: Person, request_id: UUID, step_no: int, decision: str) -> ErrorCode | None:
    try:
        await decide(who.member, request_id, decision, step_no=step_no)  # type: ignore[arg-type]
    except ProblemError as exc:
        return exc.code
    return None


def waiting(model: Model, people: list[Person]) -> list[UUID]:
    if model.status != "pending":
        return []
    done = {p for n, p, _ in model.decisions if model.shape.distinct or n == model.current}
    return sorted(people[i].user_id for i in model.shape.eligible(model.current) - done)


async def approvers(tenant: SeedTenant, request_id: UUID) -> list[UUID]:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.READ) as uow:
        return await APPROVALS.approvers(uow, request_id)


def refuses(db: Database, tenant: SeedTenant, request_id: UUID, forged: str) -> None:
    """برنامه‌ای که وضعیت یا گام را بی تصمیم بنویسد از پایگاه داده خطا می‌گیرد."""
    sql = "UPDATE core.approval_request SET status = %s, decided_at = now() WHERE id = %s"
    params: tuple[Any, ...] = (forged, request_id)
    if forged == "next":
        sql, params = "UPDATE core.approval_request SET current_step = current_step + 1 WHERE id = %s", (request_id,)
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))
        with pytest.raises(psycopg.DatabaseError, match="HK_APPROVAL_"):
            conn.execute(sql, params)
