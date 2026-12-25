"""گردش تأیید روی پایگاه دادهٔ واقعی: درخواست، تصمیم، مسابقه، بستن و سیاست (INV-APR-01، 03، 04، 05؛ ۰۲ §۵.۴)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from structlog.testing import capture_logs
from tests.support.approvals import (
    APPROVALS,
    APPROVER,
    POLICIES,
    SUBJECT,
    Documents,
    add_company,
    approver_role,
    decide,
    holder,
    make_policy,
    overdue,
    owned_documents,
    read_request,
    step,
    subject,
    submit,
)
from tests.support.authz import assign, new_role, take_back
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import serving
from tests.support.identity import Person, person
from tests.support.problems import raises_problem
from tests.support.runtime import bench, rows
from tests.support.tenants import SeedTenant, ctx_for, set_status

from hesabketab.core.api import approvals
from hesabketab.core.api.approvals import ApprovalRequestOut, DecisionIn, content_fingerprint
from hesabketab.core.api.approvals_policies import ApprovalPolicyPatch
from hesabketab.core.api.authz_roles import RoleService
from hesabketab.core.jobs.approvals import APPROVAL_EXPIRE, ensure_approval_schedules
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobQueue
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]


@pytest.fixture
def documents() -> Iterator[Documents]:
    with owned_documents() as found:
        yield found


def request_row(db: Database, request_id: UUID) -> dict[str, Any]:
    [row] = rows(db, "SELECT * FROM core.approval_request WHERE id = %s", request_id)
    return row


def events(db: Database, request_id: UUID) -> list[tuple[str, int | None]]:
    found = rows(
        db,
        "SELECT event_type, payload FROM core.outbox_event WHERE aggregate_id = %s ORDER BY seq",
        request_id,
    )
    return [(row["event_type"], row["payload"].get("step_no")) for row in found]


# ---------------------------------------------------------------- گام‌ها


@pytest.mark.inv("INV-APR-01")
async def test_inv_apr_01_a_request_starts_at_step_one_with_the_steps_of_the_policy(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    first, second, boss = holder(db, tenant_a, role), holder(db, tenant_a, role), holder(db, tenant_a, role)
    policy = await make_policy(tenant_a, step(role, 2), step(boss), expires_after_hours=48)
    clerk, document = person(db, tenant_a), subject(tenant_a)
    request_id = await submit(clerk.member, document)

    row = request_row(db, request_id)
    assert (row["status"], row["current_step"], row["policy_version"]) == ("pending", 1, policy.version)
    assert [(s["step_no"], s["approver_kind"], s["min_approvals"]) for s in row["steps_snapshot"]] == [
        (1, "role", 2),
        (2, "user", 1),
    ]
    assert (row["expires_at"] - row["created_at"]).total_seconds() == 48 * 3600
    assert (row["requested_by"], row["amount"], row["currency"]) == (clerk.user_id, Decimal(1000), "IRR")

    assert (await decide(first.member, request_id)).current_step == 1  # حد نصاب گام ۱ دو نفر است
    assert documents.closed == []
    after = await decide(second.member, request_id)
    assert (after.status, after.current_step, len(after.decisions)) == ("pending", 2, 2)
    done = await decide(boss.member, request_id, step_no=2, comment="بررسی شد")
    assert (done.status, done.subject_id) == ("approved", document.subject_id)
    assert (documents.closed, documents.actors) == ([done], [boss.user_id])
    assert events(db, request_id) == [
        ("core.approval.requested", 1),
        ("core.approval.requested", 2),
        ("core.approval.approved", None),
    ]
    actions = [r["action"] for r in rows(db, "SELECT action FROM core.audit_log WHERE tenant_id = %s", tenant_a.id)]
    assert (actions.count("core.approval.decided"), actions.count("core.approval.approved")) == (3, 1)


@pytest.mark.inv("INV-APR-01")
async def test_a_policy_nobody_can_finish_is_refused_at_the_request(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """درخواستی که هیچ‌وقت تمام نمی‌شود ساخته نمی‌شود: نه با گام خالی، نه با یک تأییدکننده برای دو گام."""
    role, other = approver_role(db, tenant_a), approver_role(db, tenant_a)
    only = holder(db, tenant_a, role)
    policy = await make_policy(tenant_a, step(role), step(only), priority=1)
    with raises_problem(ErrorCode.APPROVAL_NO_APPROVER) as caught:
        await submit(tenant_a.owner, subject(tenant_a))
    assert caught.value.params == {"step": 2, "policy": policy.name}
    assert rows(db, "SELECT 1 FROM core.approval_request WHERE tenant_id = %s", tenant_a.id) == []

    # تأییدکنندهٔ دوم گام نخست را آزاد می‌کند؛ گام نقشی که هیچ‌کس ندارد باز هم بن‌بست است
    holder(db, tenant_a, role)
    await submit(tenant_a.owner, subject(tenant_a))
    await make_policy(tenant_a, step(role), step(other), priority=2)
    with raises_problem(ErrorCode.APPROVAL_NO_APPROVER):
        await submit(tenant_a.owner, subject(tenant_a))
    # خود درخواست‌دهنده و سازندهٔ سند شمرده نمی‌شوند
    with raises_problem(ErrorCode.APPROVAL_NO_APPROVER):
        await submit(only.member, subject(tenant_a, company_id=tenant_a.company_id))


# ---------------------------------------------------------------- درخواست بسته


@pytest.mark.inv("INV-APR-03")
@pytest.mark.parametrize("closing", ["approve", "reject", "cancel", "expire"])
async def test_inv_apr_03_a_closed_request_never_changes(
    db: Database, tenant_a: SeedTenant, documents: Documents, closing: str
) -> None:
    role = approver_role(db, tenant_a)
    first, second = holder(db, tenant_a, role), holder(db, tenant_a, role)
    clerk = person(db, tenant_a)
    await make_policy(tenant_a, step(role), expires_after_hours=1)
    request_id = await submit(clerk.member, subject(tenant_a))
    if closing in {"approve", "reject"}:
        closed = await decide(first.member, request_id, closing)  # type: ignore[arg-type]
    elif closing == "cancel":
        async with unit_of_work(ctx_for(clerk.member), TxMode.WRITE) as uow:
            closed = await APPROVALS.cancel(uow, request_id, "سند اشتباه بود")
        assert closed.cancel_reason == "سند اشتباه بود"
    else:
        overdue(db, request_id)
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert await APPROVALS.expire_overdue(uow) == 1
        closed = await read_request(first.member, request_id)
    status = {"approve": "approved", "reject": "rejected", "cancel": "cancelled", "expire": "expired"}[closing]
    assert (closed.status, [c.status for c in documents.closed]) == (status, [status])
    assert closed.decided_at is not None

    before = request_row(db, request_id)
    for attempt in ("approve", "reject"):
        with raises_problem(ErrorCode.APPROVAL_CLOSED):
            await decide(second.member, request_id, attempt)
    with raises_problem(ErrorCode.APPROVAL_CLOSED):
        async with unit_of_work(ctx_for(clerk.member), TxMode.WRITE) as uow:
            await APPROVALS.cancel(uow, request_id, "دیر شد")
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.expire_overdue(uow) == 0
        assert await APPROVALS.withdraw(uow, SUBJECT, closed.subject_id, "سند عوض شد") is None
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        with pytest.raises(psycopg.DatabaseError, match="HK_APPROVAL_CLOSED"):
            conn.execute("UPDATE core.approval_request SET current_step = 1 WHERE id = %s", (request_id,))
    assert request_row(db, request_id) == before
    assert len(documents.closed) == 1


@pytest.mark.inv("INV-APR-03")
async def test_only_the_eligible_approver_of_the_current_step_decides(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, documents: Documents
) -> None:
    role, special = approver_role(db, tenant_a), approver_role(db, tenant_a, "core.setting.manage")
    first, last = holder(db, tenant_a, role), holder(db, tenant_a, special)
    clerk = person(db, tenant_a)
    await make_policy(tenant_a, step(first), step("core.setting.manage"))
    request_id = await submit(clerk.member, subject(tenant_a))

    with raises_problem(ErrorCode.APPROVAL_NOT_ELIGIBLE):
        await decide(last.member, request_id)  # تأییدکنندهٔ گام ۲ هنوز نوبتش نیست
    with raises_problem(ErrorCode.APPROVAL_WRONG_STEP):
        await decide(last.member, request_id, step_no=2)
    nobody = person(db, tenant_a)
    with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        await decide(nobody.member, request_id)  # چیزی که نمی‌بیند برایش نیست
    reader = holder(db, tenant_a, new_role(db, tenant_a, APPROVER[0]))
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        await decide(reader.member, request_id)  # می‌بیند و تصمیم با او نیست
    with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        await decide(tenant_b.owner, request_id)
    with raises_problem(ErrorCode.VALIDATION_FAILED):
        async with unit_of_work(ctx_for(first.member), TxMode.WRITE) as uow:
            await APPROVALS.decide(uow, request_id, DecisionIn(step_no=1, decision="reject"))  # رد توضیح می‌خواهد

    assert (await decide(first.member, request_id)).current_step == 2
    with raises_problem(ErrorCode.APPROVAL_WRONG_STEP):
        await decide(last.member, request_id, step_no=1)  # صفحهٔ کهنه تصمیم گام بعد نمی‌شود
    assert (await decide(last.member, request_id, step_no=2)).status == "approved"
    assert len(rows(db, "SELECT 1 FROM core.approval_decision WHERE request_id = %s", request_id)) == 2


@pytest.mark.inv("INV-APR-03")
async def test_an_approver_limited_to_a_company_does_not_decide_for_another(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    second_company = add_company(db, tenant_a)
    role = approver_role(db, tenant_a)
    local = holder(db, tenant_a, role, company=[second_company])
    everywhere = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    here = await submit(tenant_a.owner, subject(tenant_a))
    there = await submit(tenant_a.owner, subject(tenant_a, company_id=second_company))
    with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        await decide(local.member, here)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert await APPROVALS.approvers(uow, here) == [everywhere.user_id]
        assert await APPROVALS.approvers(uow, there) == sorted([everywhere.user_id, local.user_id])
    assert (await decide(local.member, there)).status == "approved"


@pytest.mark.inv("INV-APR-03")
async def test_the_role_of_a_step_counts_only_where_it_was_given(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """اجازهٔ تصمیم را همه‌جا دارد، ولی نقشی که گام می‌خواهد را فقط در شرکت دوم. پایگاه داده فقط داشتن نقش را می‌سنجد، پس
    این مرز را همین کد نگه می‌دارد."""
    second_company = add_company(db, tenant_a)
    role = new_role(db, tenant_a, APPROVER[0], name="مدیر مالی")
    judge = holder(db, tenant_a, new_role(db, tenant_a, *APPROVER))
    assign(db, tenant_a, judge.membership_id, role, company=[second_company])
    other = holder(db, tenant_a, approver_role(db, tenant_a))
    assign(db, tenant_a, other.membership_id, role)
    await make_policy(tenant_a, step(role))
    here = await submit(tenant_a.owner, subject(tenant_a))
    there = await submit(tenant_a.owner, subject(tenant_a, company_id=second_company))
    with raises_problem(ErrorCode.APPROVAL_NOT_ELIGIBLE):
        await decide(judge.member, here)
    async with unit_of_work(ctx_for(judge.member), TxMode.READ) as uow:
        assert await APPROVALS.approvers(uow, here) == [other.user_id]
        assert judge.user_id in await APPROVALS.approvers(uow, there)
        stmt = await APPROVALS.requests(uow, inbox=True)
        assert [row["id"] for row in (await uow.session.execute(stmt)).mappings()] == [there]
    assert (await decide(judge.member, there)).status == "approved"


# ---------------------------------------------------------------- هم‌زمانی


@pytest.mark.inv("INV-APR-04")
async def test_inv_apr_04_two_requests_at_once_open_one(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    people = [person(db, tenant_a) for _ in range(5)]
    document = subject(tenant_a)
    found = await race(5, lambda n: submit(people[n].member, document))
    codes = [f.code for f in failures(found) if isinstance(f, ProblemError)]
    assert codes == [ErrorCode.APPROVAL_ALREADY_PENDING] * 4, found
    [row] = rows(db, "SELECT id, status FROM core.approval_request WHERE subject_id = %s", document.subject_id)
    assert row["id"] in found
    # پس از بسته شدن، سند اصلاح‌شده دوباره فرستاده می‌شود
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.withdraw(uow, SUBJECT, document.subject_id, "اصلاح") == row["id"]
    assert await submit(people[0].member, document) != row["id"]


@pytest.mark.inv("INV-APR-04")
@pytest.mark.parametrize("quorum", [1, 2])
async def test_two_approvers_at_once_finish_the_request_exactly_once(
    db: Database, tenant_a: SeedTenant, documents: Documents, quorum: int
) -> None:
    """با حد نصاب ۱ نفر دوم «بسته شده» می‌گیرد و با ۲ هر دو می‌رسند؛ در هر دو حال ماژول سند یک بار خبر می‌شود."""
    role = approver_role(db, tenant_a)
    pair = [holder(db, tenant_a, role), holder(db, tenant_a, role)]
    await make_policy(tenant_a, step(role, quorum))
    for _ in range(4):
        documents.closed.clear()
        request_id = await submit(tenant_a.owner, subject(tenant_a))

        async def approve(n: int, request_id: UUID = request_id) -> ApprovalRequestOut:
            return await decide(pair[n].member, request_id)

        found = await race(2, approve)
        refused = [f.code for f in failures(found) if isinstance(f, ProblemError)]
        assert refused == [ErrorCode.APPROVAL_CLOSED] * (2 - quorum), found
        assert [c.status for c in documents.closed] == ["approved"]
        assert events(db, request_id).count(("core.approval.approved", None)) == 1


@pytest.mark.inv("INV-APR-04")
async def test_a_double_click_does_not_decide_the_next_step(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """بی `distinct_approvers` یک نفر هر دو گام را تأیید می‌کند، ولی دو کلیک هم‌زمان فقط همان گامی را که می‌دید."""
    role = approver_role(db, tenant_a)
    one = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role), step(role), distinct_approvers=False)
    request_id = await submit(tenant_a.owner, subject(tenant_a))
    found = await race(3, lambda _: decide(one.member, request_id))
    codes = [f.code for f in failures(found) if isinstance(f, ProblemError)]
    assert codes == [ErrorCode.APPROVAL_WRONG_STEP] * 2, found
    assert request_row(db, request_id)["current_step"] == 2
    assert (await decide(one.member, request_id, step_no=2)).status == "approved"


async def test_an_approval_and_a_cancellation_at_once_leave_one_result(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge, clerk = holder(db, tenant_a, role), person(db, tenant_a)
    await make_policy(tenant_a, step(role))

    async def cancel(request_id: UUID) -> ApprovalRequestOut:
        async with unit_of_work(ctx_for(clerk.member), TxMode.WRITE) as uow:
            return await APPROVALS.cancel(uow, request_id, "پشیمان شدم")

    for _ in range(5):
        documents.closed.clear()
        request_id = await submit(clerk.member, subject(tenant_a))

        async def either(n: int, request_id: UUID = request_id) -> ApprovalRequestOut:
            return await (decide(judge.member, request_id) if n else cancel(request_id))

        found = await race(2, either)
        assert [f.code for f in failures(found) if isinstance(f, ProblemError)] == [ErrorCode.APPROVAL_CLOSED], found
        [winner] = [f for f in found if isinstance(f, ApprovalRequestOut)]
        assert [c.status for c in documents.closed] == [winner.status] == [request_row(db, request_id)["status"]]


# ---------------------------------------------------------------- سند پس از درخواست عوض می‌شود


@pytest.mark.inv("INV-APR-05")
async def test_inv_apr_05_only_the_approved_request_of_this_very_document_counts(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    document = subject(tenant_a, "5000")

    async def approved(*, who: SeedTenant = tenant_a, **changed: Any) -> UUID:
        """سند، همان‌طور که هنگام قطعی‌کردن هست."""
        async with unit_of_work(ctx_for(who.owner), TxMode.WRITE) as uow:
            return await APPROVALS.require_approved(uow, document.model_copy(update=changed))

    async def refused(**changed: Any) -> None:
        with raises_problem(ErrorCode.APPROVAL_REQUIRED):
            await approved(**changed)

    await refused()
    request_id = await submit(tenant_a.owner, document)
    await refused()  # باز است و هنوز تأیید نشده
    await decide(judge.member, request_id)
    assert await approved() == request_id
    assert await approved(amount_base=Decimal("5000.00"), subject_ref="نام تازه") == request_id
    # پس از تأیید گیرنده عوض شده و مبلغ همان است: ماژولی که `withdraw` را صدا نزده یا دیر زده هم نمی‌تواند قطعی کند
    await refused(fingerprint=content_fingerprint({"payee": "دیگری", "amount": "5000"}))
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.withdraw(uow, SUBJECT, document.subject_id, "گیرنده عوض شد") is None
    await refused(amount_base=Decimal(5001))
    await refused(currency="USD")
    await refused(company_id=uuid4())
    await refused(subject_id=uuid4())
    await refused(subject_type="sales.order")
    await refused(who=tenant_b)

    # درخواست تازهٔ همان سند، تأیید پیشین را از اعتبار می‌اندازد
    again = await submit(tenant_a.owner, document)
    await refused()
    await decide(judge.member, again, "reject")
    await refused()


@pytest.mark.inv("INV-APR-05")
def test_the_fingerprint_holds_every_agreed_field() -> None:
    """ترتیب کلید و صفر پایانی مبلغ مهم نیست، ترتیب ردیف‌ها و هر مقداری هست؛ اعشاری دودویی پذیرفته نیست."""
    lines = [{"account": uuid4(), "debit": Decimal("10.50")}, {"account": uuid4(), "debit": Decimal(0)}]
    base = content_fingerprint({"payee": "الف", "lines": lines})
    same = [{"debit": Decimal("10.5"), "account": lines[0]["account"]}, lines[1]]
    assert content_fingerprint({"lines": same, "payee": "الف"}) == base
    assert content_fingerprint({"payee": "الف", "lines": lines[::-1]}) != base
    assert content_fingerprint({"payee": "ب", "lines": lines}) != base
    with pytest.raises(TypeError):
        content_fingerprint({"amount": 1.5})


@pytest.mark.inv("INV-APR-05")
async def test_inv_apr_05_a_policy_changing_at_the_same_moment_is_never_mixed(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """میان خواندن سیاست و خواندن گام‌ها، دیگری هر دو را عوض می‌کند. درخواست یا همه‌اش نسخهٔ پیشین است یا همه‌اش تازه؛
    «گام‌های تازه با تفکیک وظیفهٔ پیشین» را هیچ‌کس ننوشته بود."""
    role = approver_role(db, tenant_a)
    holder(db, tenant_a, role)
    policy = await make_policy(tenant_a, step(role))
    insert = (
        "INSERT INTO core.approval_request (tenant_id, company_id, subject_type, subject_id, requested_by, policy_id,"
        " policy_version, steps_snapshot, enforce_sod, distinct_approvers)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, '[]', true, true)"
        " RETURNING policy_version, enforce_sod, jsonb_array_length(steps_snapshot)"
    )
    values = (tenant_a.id, tenant_a.company_id, SUBJECT, uuid4(), tenant_a.owner.user_id, policy.id)

    def submitting() -> tuple[Any, ...]:
        with db.connect("hk_app") as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            row = conn.execute(insert, values).fetchone()
        assert row is not None
        return tuple(row)

    with db.admin() as other, other.transaction():
        other.execute("LOCK TABLE core.approval_policy_step IN ACCESS EXCLUSIVE MODE")
        sent = asyncio.create_task(asyncio.to_thread(submitting))
        await waiting_for_a_lock(db, "approval_policy_step")
        other.execute(
            "INSERT INTO core.approval_policy_step (tenant_id, policy_id, step_no, approver_kind, role_id)"
            " VALUES (%s, %s, 2, 'role', %s)",
            (tenant_a.id, policy.id, role),
        )
        other.execute("UPDATE core.approval_policy SET enforce_sod = false WHERE id = %s", (policy.id,))
    found = await sent
    [now] = rows(db, "SELECT version FROM core.approval_policy WHERE id = %s", policy.id)
    assert found in {(policy.version, True, 1), (now["version"], False, 2)}


async def waiting_for_a_lock(db: Database, table: str) -> None:
    sql = (
        "SELECT 1 FROM pg_locks l JOIN pg_database d ON d.oid = l.database"
        " WHERE d.datname = current_database() AND NOT l.granted AND l.relation = %s::regclass"
    )
    for _ in range(500):
        if rows(db, sql, f"core.{table}"):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"nobody waits for {table}")


@pytest.mark.inv("INV-APR-05")
async def test_inv_apr_05_the_database_writes_the_snapshot_and_the_open_request_keeps_it(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role, stranger = approver_role(db, tenant_a), person(db, tenant_a)
    judge = holder(db, tenant_a, role)
    policy = await make_policy(tenant_a, step(role), expires_after_hours=5)
    forged = [{"step_no": 1, "approver_kind": "user", "user_id": str(stranger.user_id), "min_approvals": 1}]
    request_id, document = uuid4(), uuid4()
    with db.connect("hk_app") as conn:  # برنامه‌ای که snapshot خودش را می‌فرستد
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute(
            "INSERT INTO core.approval_request (id, tenant_id, company_id, subject_type, subject_id, requested_by,"
            " policy_id, policy_version, steps_snapshot, enforce_sod, distinct_approvers, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, 99, %s, false, false, now() + interval '9 years')",
            (
                request_id,
                tenant_a.id,
                tenant_a.company_id,
                SUBJECT,
                document,
                stranger.user_id,
                policy.id,
                Jsonb(forged),
            ),
        )
    row = request_row(db, request_id)
    assert [(s["approver_kind"], s["role_id"]) for s in row["steps_snapshot"]] == [("role", str(role))]
    assert (row["policy_version"], row["enforce_sod"], row["distinct_approvers"]) == (policy.version, True, True)
    assert (row["expires_at"] - row["created_at"]).total_seconds() == 5 * 3600

    # سیاست عوض می‌شود: درخواست باز همان گام‌های خودش را می‌خواهد و درخواست بعدی گام‌های تازه را
    given = assign(db, tenant_a, stranger.membership_id, role)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        patch = ApprovalPolicyPatch.model_validate({"steps": [step(stranger)], "enforce_sod": False})
        changed = await POLICIES.update(uow, policy.id, patch, expected_version=policy.row_version)
    assert changed.version > policy.version
    still = await read_request(tenant_a.owner, request_id)
    assert (still.policy_version, still.enforce_sod, still.steps[0].role_id) == (policy.version, True, role)
    assert (await decide(judge.member, request_id)).status == "approved"
    # `stranger` گام تازه است ولی نقشش را گرفته‌اند، پس تا دوباره نگیرد درخواستی هم ساخته نمی‌شود
    take_back(db, given)
    with raises_problem(ErrorCode.APPROVAL_NO_APPROVER):
        await submit(tenant_a.owner, subject(tenant_a))
    assign(db, tenant_a, stranger.membership_id, role)
    later = await submit(tenant_a.owner, subject(tenant_a))
    assert (await read_request(tenant_a.owner, later)).steps[0].user_id == stranger.user_id


@pytest.mark.inv("INV-APR-05")
async def test_a_changed_document_takes_its_open_request_back(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    document = subject(tenant_a)
    request_id = await submit(tenant_a.owner, document)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.withdraw(uow, SUBJECT, document.subject_id, "مبلغ عوض شد") == request_id
    with raises_problem(ErrorCode.APPROVAL_CLOSED):
        await decide(judge.member, request_id)
    row = request_row(db, request_id)
    assert (row["status"], row["cancel_reason"]) == ("cancelled", "مبلغ عوض شد")
    assert documents.closed == []  # ماژول سند خودش خواسته بود
    assert events(db, request_id)[-1] == ("core.approval.cancelled", None)


async def test_when_the_owner_of_the_document_refuses_nothing_of_the_decision_stays(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role), expires_after_hours=1)
    document = subject(tenant_a)
    documents.refuses.add(document.subject_id)
    request_id = await submit(tenant_a.owner, document)
    with raises_problem(ErrorCode.STATE_INVALID_TRANSITION):
        await decide(judge.member, request_id)
    row = request_row(db, request_id)
    assert (row["status"], row["row_version"]) == ("pending", 1)
    assert rows(db, "SELECT 1 FROM core.approval_decision WHERE request_id = %s", request_id) == []
    assert events(db, request_id) == [("core.approval.requested", 1)]
    effect = "SELECT 1 FROM core.audit_log WHERE tenant_id = %s AND action LIKE 'core.test.document%%'"
    assert rows(db, effect, tenant_a.id) == []


@pytest.mark.inv("INV-APR-05")
async def test_a_later_request_wins_even_when_its_transaction_began_first(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """`created_at` آغاز تراکنش است. کار درازی که زودتر باز شده و درخواست دوم را می‌سازد، نباید تأیید نخست را تازه‌ترین
    نشان دهد."""
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    document = subject(tenant_a)
    began, go_on = asyncio.Event(), asyncio.Event()

    async def long_job() -> UUID:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await APPROVALS.requirement(uow, document)
            began.set()
            await go_on.wait()
            return await APPROVALS.request(uow, document)

    job = asyncio.create_task(long_job())
    await began.wait()
    first = await submit(tenant_a.owner, document)
    await decide(judge.member, first)
    go_on.set()
    second = await job
    await decide(judge.member, second, "reject")
    assert request_row(db, second)["created_at"] < request_row(db, first)["created_at"]
    with raises_problem(ErrorCode.APPROVAL_REQUIRED):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await APPROVALS.require_approved(uow, document)


# ---------------------------------------------------------------- مهلت


async def test_overdue_requests_expire_one_by_one(db: Database, tenant_a: SeedTenant, documents: Documents) -> None:
    """سندی که ماژولش آزادش نمی‌کند جلوی بقیه را نمی‌گیرد، و تا بسته نشده هم کسی دیگر تأییدش نمی‌کند."""
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role), expires_after_hours=1)
    stuck, plain, fresh = (subject(tenant_a) for _ in range(3))
    ids = [await submit(tenant_a.owner, document) for document in (stuck, plain, fresh)]
    documents.refuses.add(stuck.subject_id)
    for request_id in ids[:2]:
        overdue(db, request_id)
    with raises_problem(ErrorCode.APPROVAL_EXPIRED):
        await decide(judge.member, ids[1])
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.expire_overdue(uow) == 1
    assert [request_row(db, i)["status"] for i in ids] == ["pending", "expired", "pending"]
    assert events(db, ids[1])[-1] == ("core.approval.expired", None)
    assert events(db, ids[0]) == [("core.approval.requested", 1)]
    documents.refuses.clear()
    with db.admin() as conn, conn.transaction(), capture_logs() as logs:
        conn.execute("SELECT 1 FROM core.approval_request WHERE id = %s FOR UPDATE", (ids[0],))
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert await APPROVALS.expire_overdue(uow) == 0
    # همین حالا در دست کس دیگری است: صف نمی‌ایستد تا قفل پایان یابد و خطایش را بنویسد
    assert [entry for entry in logs if entry["event"] == "approval_expire_refused"] == []
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await APPROVALS.expire_overdue(uow) == 1


async def test_a_faulty_module_does_not_hold_the_expiry_of_the_others(
    db: Database, tenant_a: SeedTenant, documents: Documents, monkeypatch: pytest.MonkeyPatch
) -> None:
    """خطای برنامه‌نویسی ماژول صاحب سند، و دسته‌ای پر از سندهای آزادنشدنی، هیچ‌کدام صف را نگه نمی‌دارند."""
    role = approver_role(db, tenant_a)
    holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role), expires_after_hours=1)
    waiting = [subject(tenant_a) for _ in range(5)]
    ids = [await submit(tenant_a.owner, document) for document in waiting]
    moment = SystemClock().now() - timedelta(hours=1)
    for request_id in ids:
        overdue(db, request_id, moment)  # هم‌زمان: ترتیب با شناسه است
    documents.refuses.add(waiting[0].subject_id)
    documents.breaks.update({waiting[1].subject_id, waiting[2].subject_id})
    monkeypatch.setattr(approvals, "_EXPIRE_BATCH", 2)

    async def run() -> int:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            return await APPROVALS.expire_overdue(uow)

    with capture_logs() as logs:
        assert await run() == 2
    assert [request_row(db, i)["status"] for i in ids] == ["pending"] * 3 + ["expired"] * 2
    failed = [entry for entry in logs if entry["event"] == "approval_expire_failed"]
    assert [entry["request_id"] for entry in failed] == [str(ids[1]), str(ids[2])]
    assert all((entry["log_level"], entry["subject_type"]) == ("error", SUBJECT) for entry in failed)
    documents.breaks.clear()
    documents.refuses.clear()
    assert (await run(), await run(), await run()) == (2, 1, 0)  # هر نوبت یک دسته


# ---------------------------------------------------------------- تأییدکننده‌ای که دیگر نیست


async def test_a_member_removed_while_being_the_only_approver(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    only, clerk, manager = holder(db, tenant_a, role), person(db, tenant_a), person(db, tenant_a, owner=True)
    await make_policy(tenant_a, step(role), enforce_sod=False)
    request_id = await submit(clerk.member, subject(tenant_a))
    remove(db, only)
    with raises_problem(ErrorCode.AUTH_UNAUTHENTICATED):
        await decide(only.member, request_id)
    async with unit_of_work(ctx_for(manager.member), TxMode.READ) as uow:
        assert await APPROVALS.approvers(uow, request_id) == []
    with raises_problem(ErrorCode.APPROVAL_NOT_ELIGIBLE):
        await decide(manager.member, request_id)  # مالک همه‌چیز را دارد ولی نقش تأییدکننده را نه
    # دو راه بیرون: کس دیگری نقش بگیرد، یا درخواست پس گرفته شود
    heir = holder(db, tenant_a, role)
    assert (await decide(heir.member, request_id)).status == "approved"
    second = await submit(clerk.member, subject(tenant_a))
    async with unit_of_work(ctx_for(manager.member), TxMode.WRITE) as uow:
        assert (await APPROVALS.cancel(uow, second, "تأییدکننده رفته است")).status == "cancelled"


def remove(db: Database, who: Person) -> None:
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = granted_by WHERE membership_id = %s",
            (who.membership_id,),
        )
        conn.execute("UPDATE core.tenant_membership SET status = 'removed' WHERE id = %s", (who.membership_id,))


async def test_only_the_requester_or_a_policy_manager_cancels(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge, clerk, stranger = holder(db, tenant_a, role), person(db, tenant_a), person(db, tenant_a)
    await make_policy(tenant_a, step(role))
    request_id = await submit(clerk.member, subject(tenant_a))
    for who, code in ((stranger, ErrorCode.RESOURCE_NOT_FOUND), (judge, ErrorCode.AUTH_FORBIDDEN)):
        with raises_problem(code):
            async with unit_of_work(ctx_for(who.member), TxMode.WRITE) as uow:
                await APPROVALS.cancel(uow, request_id, "نمی‌خواهم")
    assert request_row(db, request_id)["status"] == "pending"


# ---------------------------------------------------------------- انتخاب سیاست


async def test_the_policy_of_a_document(db: Database, tenant_a: SeedTenant, documents: Documents) -> None:
    """مبلغ از کف (با خودش) تا سقف (بی خودش)؛ سیاست پرتقدم می‌برد و سند بی مبلغ از سیاست مبلغ‌دار رد نمی‌شود."""
    role = approver_role(db, tenant_a)
    holder(db, tenant_a, role)
    other = add_company(db, tenant_a)
    small = await make_policy(tenant_a, step(role), name="کوچک", min_amount="100", max_amount="1000", priority=10)
    big = await make_policy(tenant_a, step(role), name="بزرگ", min_amount="1000", priority=20)
    local = await make_policy(tenant_a, step(role), name="شرکت", company_id=str(other), priority=5)

    async def chosen(amount: str | None, **values: Any) -> str | None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            found = await APPROVALS.requirement(uow, subject(tenant_a, amount, **values))
        return found.name if found else None

    assert await chosen("99.99") is None
    assert (await chosen("100"), await chosen("999.99")) == (small.name, small.name)
    assert (await chosen("1000"), await chosen("90000000000000")) == (big.name, big.name)
    assert await chosen(None) == big.name
    assert await chosen("5", company_id=other) == local.name
    assert await chosen("5000", subject_type="sales.order") is None
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        off = ApprovalPolicyPatch(is_active=False)
        assert (await POLICIES.update(uow, big.id, off, expected_version=big.row_version)).version == big.version
    assert await chosen("1000") is None

    # تقدم برابر: سیاست خود شرکت از سیاست همهٔ کسب‌وکار پیش است، هرچند کهنه‌تر؛ و میان دو هم‌ردیف تازه‌تر می‌برد
    for name in ("همه", "همهٔ تازه"):
        await make_policy(tenant_a, step(role), name=name, priority=5)
        assert (await chosen("5"), await chosen("5", company_id=other)) == (name, local.name)


async def test_a_policy_names_only_what_exists(db: Database, tenant_a: SeedTenant, documents: Documents) -> None:
    """نوع سندی که هیچ ماژولی صاحبش نیست، شرکت ناشناس و نقش خاموش: سیاستی که بی‌صدا کاری نمی‌کند ساخته نمی‌شود."""
    dead = approver_role(db, tenant_a)
    with db.admin() as conn:
        conn.execute("UPDATE core.role SET is_active = false WHERE id = %s", (dead,))
    with raises_problem(ErrorCode.VALIDATION_FAILED) as caught:
        await make_policy(tenant_a, step(dead), subject_type="sales.order", company_id=str(uuid4()))
    pointers = [error.pointer for error in caught.value.errors or ()]
    assert sorted(pointers) == ["/company_id", "/steps/0/role_id", "/subject_type"]


async def test_a_policy_names_only_those_who_can_decide(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """گامی که هیچ‌کس نمی‌تواند تأییدش کند همان وقت ساختن سیاست گفته می‌شود، نه هنگام فرستادن نخستین سند."""
    second = add_company(db, tenant_a)
    title, bystander = new_role(db, tenant_a, "ledger.journal.read", name="مدیر مالی"), person(db, tenant_a)
    here = holder(db, tenant_a, approver_role(db, tenant_a), company=[tenant_a.company_id])

    async def refused(who: UUID | Person, company: UUID | None = None) -> list[tuple[str, str]]:
        try:
            made = await make_policy(tenant_a, step(who), company_id=company)
        except ProblemError as problem:
            return [(error.pointer, error.code) for error in problem.errors or ()]
        patch = ApprovalPolicyPatch.model_validate({"steps": [step(who)], "name": "دوباره"})
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await POLICIES.update(uow, made.id, patch, expected_version=made.row_version)
        return []

    stuck = ErrorCode.APPROVAL_CANNOT_DECIDE
    assert await refused(bystander) == [("/steps/0/user_id", stuck)]
    assert await refused(title) == [("/steps/0/role_id", stuck)]
    assert await refused(here) == []
    assert await refused(here, tenant_a.company_id) == []
    assert await refused(here, second) == [("/steps/0/user_id", stuck)]
    # نقشی که مجوز تصمیم ندارد هم به کار می‌آید، اگر دارنده‌اش آن مجوز را از نقش دیگری دارد
    assign(db, tenant_a, here.membership_id, title)
    assert await refused(title) == []
    assert await refused(title, second) == [("/steps/0/role_id", stuck)]
    # نقش تأییدکننده‌ای که هنوز به کسی داده نشده پذیرفته است
    assert await refused(approver_role(db, tenant_a), second) == []

    made = await make_policy(tenant_a, step(here))
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        with raises_problem(ErrorCode.VALIDATION_FAILED) as caught:
            patch = ApprovalPolicyPatch.model_validate({"steps": [step(here), step(bystander)]})
            await POLICIES.update(uow, made.id, patch, expected_version=made.row_version)
    assert [(e.pointer, e.code) for e in caught.value.errors or ()] == [("/steps/1/user_id", stuck)]


async def test_a_policy_and_the_end_of_its_role_at_once(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """هر دو قفل کسب‌وکار را می‌گیرند: سیاست تازه نقشی را که همان لحظه حذف می‌شود گام خود نمی‌کند."""
    role = approver_role(db, tenant_a)
    deleted = asyncio.Event()

    async def either(n: int) -> object:
        if n:
            await deleted.wait()
            return await make_policy(tenant_a, step(role))
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await RoleService().delete(uow, role, expected_version=1)
            deleted.set()
            await asyncio.sleep(0.3)
        return None

    [_, refused] = await race(2, either)
    assert isinstance(refused, ProblemError), refused
    assert [error.pointer for error in refused.errors or ()] == ["/steps/0/role_id"]


async def test_a_request_without_policy_or_owner_module_is_refused(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    with raises_problem(ErrorCode.APPROVAL_POLICY_MISMATCH):
        await submit(tenant_a.owner, subject(tenant_a))
    with raises_problem(ErrorCode.INTERNAL_PORT_MISSING):
        await submit(tenant_a.owner, subject(tenant_a, subject_type="sales.order"))
    with pytest.raises(ValueError, match="without its sign"):
        subject(tenant_a, "-1")
    with pytest.raises(ValueError, match="needs its currency"):
        subject(tenant_a, currency=None)


async def test_the_inbox_holds_what_waits_for_me_now(db: Database, tenant_a: SeedTenant, documents: Documents) -> None:
    role, clerk = approver_role(db, tenant_a), person(db, tenant_a)
    first, second = holder(db, tenant_a, role), holder(db, tenant_a, role)
    reader = holder(db, tenant_a, new_role(db, tenant_a, APPROVER[0]))
    await make_policy(tenant_a, step(first), step(role), distinct_approvers=True)
    request_id = await submit(clerk.member, subject(tenant_a))

    async def inbox(who: Person) -> list[UUID]:
        async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
            stmt = await APPROVALS.requests(uow, inbox=True)
            return [row["id"] for row in (await uow.session.execute(stmt)).mappings()]

    assert (await inbox(first), await inbox(second), await inbox(reader)) == ([request_id], [], [])
    await decide(first.member, request_id)
    assert (await inbox(first), await inbox(second)) == ([], [request_id])
    await decide(second.member, request_id, step_no=2)
    assert await inbox(second) == []

    # درخواست خودم و درخواستی که مهلتش گذشته منتظر من نیست
    third = holder(db, tenant_a, role)
    mine = await submit(second.member, subject(tenant_a))
    await decide(first.member, mine)
    assert (await inbox(second), await inbox(third)) == ([], [mine])
    overdue(db, mine)
    assert await inbox(third) == []


async def test_the_audit_of_a_refused_decision_survives_the_rollback(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    request_id = await submit(judge.member, subject(tenant_a))
    with raises_problem(ErrorCode.SOD_VIOLATION):
        await decide(judge.member, request_id)
    [row] = rows(db, "SELECT * FROM core.audit_log WHERE tenant_id = %s AND action = 'core.sod.violation'", tenant_a.id)
    assert (row["outcome"], row["actor_user_id"], row["company_id"]) == ("denied", judge.user_id, tenant_a.company_id)
    assert json.loads(row["details"])["request_id"] == str(request_id)


@pytest.mark.fresh_db
async def test_the_schedule_and_its_job_close_what_is_overdue(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, db_router: DbRouter
) -> None:
    """کار پس‌زمینه با هویت سامانه؛ کسب‌وکار فقط‌خواندنی تا بازگشتش منتظر می‌ماند."""
    async with serving(app_settings):  # فهرست کارهای محصول را می‌بندد
        with owned_documents() as documents:
            await overdue_everywhere(db, tenant_a, tenant_b, documents, db_router)


async def overdue_everywhere(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, documents: Documents, db_router: DbRouter
) -> None:
    for _ in range(2):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await ensure_approval_schedules(uow)
    [schedule] = rows(db, "SELECT * FROM core.job_schedule WHERE code = 'core.approval.expire'")
    assert (schedule["tenant_id"], schedule["kind"], schedule["is_system"]) == (tenant_a.id, APPROVAL_EXPIRE.kind, True)
    late = []
    for tenant in (tenant_a, tenant_b):
        role = approver_role(db, tenant)
        holder(db, tenant, role)
        await make_policy(tenant, step(role), expires_after_hours=1)
        late.append(await submit(tenant.owner, subject(tenant)))
        overdue(db, late[-1])
        async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
            await JobQueue().enqueue(uow, APPROVAL_EXPIRE, APPROVAL_EXPIRE.payload_model())
    set_status(db, tenant_b, TenantStatus.READ_ONLY)
    [run] = await bench(db, db_router, APPROVAL_EXPIRE).work()
    assert (run.job.tenant_id, run.outcome) == (tenant_a.id, Outcome.SUCCEEDED)
    state = {r["id"]: r["status"] for r in rows(db, "SELECT id, status FROM core.approval_request")}
    assert state == {late[0]: "expired", late[1]: "pending"}
    assert [(d.id, d.status) for d in documents.closed] == [(late[0], "expired")]
    [closed] = rows(db, "SELECT * FROM core.audit_log WHERE action = 'core.approval.expired'")
    assert (closed["actor_kind"], closed["tenant_id"]) == ("system", tenant_a.id)
